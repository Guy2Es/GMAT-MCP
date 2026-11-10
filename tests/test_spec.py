# tests/test_spec.py
"""Mission Spec v1: validation, round trips, warnings, fuel budget, schema."""
import copy
import glob
import json
import math
import os

import pytest
from pydantic import ValidationError

from core.astro import tle_state_teme
from core.spec import check, dump_mission, fuel_plan, load_mission, spec_hash
from core.spec.schema import SCHEMA_PATH, render_schema

EXAMPLES = sorted(glob.glob(os.path.join(os.path.dirname(SCHEMA_PATH), "examples", "*.json")))

TLE_ISS = (
    "1 25544U 98067A   26001.50000000  .00016717  00000-0  10270-3 0  9005",
    "2 25544  51.6400 208.9163 0006317  69.9862  25.2906 15.49560000400000",
)

BASE = {
    "name": "Base",
    "spacecraft": [{
        "name": "Sat1",
        "state": {"type": "keplerian", "sma_km": 7000, "ecc": 0.001, "inc_deg": 28.5},
        "tanks": [{"name": "Tank1", "fuel_mass_kg": 10}],
        "thrusters": [{"name": "Thr1", "tank": "Tank1"}],
    }],
    "force_models": [{"name": "FM"}],
    "propagators": [{"name": "Prop", "force_model": "FM"}],
    "sequence": [
        {"type": "propagate", "propagator": "Prop", "spacecraft": ["Sat1"],
         "stop": {"type": "duration", "seconds": 600}},
    ],
}


def mission(**patch):
    data = copy.deepcopy(BASE)
    data.update(patch)
    return data


def sat(**patch):
    data = copy.deepcopy(BASE["spacecraft"][0])
    data.update(patch)
    return data


def rejected(data, match):
    with pytest.raises(ValidationError, match=match):
        load_mission(data)


# --- Examples and round trips -----------------------------------------------------

def test_examples_exist():
    assert len(EXAMPLES) >= 4


@pytest.mark.parametrize("path", EXAMPLES, ids=os.path.basename)
def test_example_round_trips(path):
    with open(path, encoding="utf-8") as f:
        m = load_mission(f.read())
    again = load_mission(dump_mission(m))
    assert again == m
    assert spec_hash(again) == spec_hash(m)


def test_hash_changes_with_a_value():
    a = load_mission(mission())
    b = load_mission(mission(spacecraft=[sat(dry_mass_kg=851)]))
    assert spec_hash(a) != spec_hash(b)
    assert spec_hash(a) == spec_hash(load_mission(mission()))


def test_unnamed_commands_get_stable_names():
    seq = BASE["sequence"] + [
        {"type": "impulsive_burn", "spacecraft": "Sat1", "delta_v_km_s": [0.1, 0, 0]},
        {"type": "impulsive_burn", "name": "Burn1", "spacecraft": "Sat1",
         "delta_v_km_s": [0.1, 0, 0]},
        {"type": "finite_burn", "spacecraft": "Sat1", "thruster": "Thr1",
         "propagator": "Prop", "duration_s": 10},
    ]
    m = load_mission(mission(sequence=seq))
    assert [getattr(c, "name", None) for c in m.sequence] == [None, "Burn2", "Burn1",
                                                              "FiniteBurn1"]


def test_epoch_is_canonicalized_and_inherited():
    m = load_mission(mission(epoch="15 Mar 2026 06:30:00"))
    assert m.epoch == "15 Mar 2026 06:30:00.000"
    assert m.spacecraft[0].resolve_state(m.epoch)["epoch"] == m.epoch


def test_unsupported_version():
    with pytest.raises(ValueError, match="spec_version"):
        load_mission(mission(spec_version="2"))


# --- One rejection per rule -------------------------------------------------------

@pytest.mark.parametrize("data, match", [
    (mission(spacecraft=[sat(drymass_kg=100)]), "Extra inputs"),
    (mission(spacecraft=[sat(name="Sat 1")]), "Invalid name"),
    (mission(spacecraft=[sat(name="Earth")]), "reserved"),
    (mission(spacecraft=[sat(name="gmcp_Sat")]), "prefix 'GMCP_' is reserved"),
    (mission(outputs=[{"type": "report", "name": "R", "spacecraft": "Sat1",
                       "file": "GMCP_final.txt"}]), "prefix 'GMCP_' is reserved"),
    (mission(force_models=[{"name": "Sat1"}],
             propagators=[{"name": "Prop", "force_model": "Sat1"}]), "already used"),
    (mission(propagators=[{"name": "Prop", "force_model": "FM_X"}]), "unknown force model"),
    (mission(sequence=[{"type": "propagate", "propagator": "Prop", "spacecraft": ["Sat9"],
                        "stop": {"type": "duration", "seconds": 1}}]), "unknown spacecraft"),
    (mission(force_models=[{"name": "FM", "gravity": {"degree": 4, "order": 5}}]),
     "cannot exceed"),
    (mission(force_models=[{"name": "FM", "gravity": {"degree": 100, "file": "JGM3"}}]),
     "exceeds the maximum"),
    (mission(spacecraft=[sat(state={"type": "keplerian", "sma_km": 7000, "ecc": 1.0,
                                    "inc_deg": 0})]), "parabola"),
    (mission(spacecraft=[sat(state={"type": "keplerian", "sma_km": 7000, "ecc": 1.5,
                                    "inc_deg": 0})]), "sma_km < 0"),
    (mission(spacecraft=[sat(state={"type": "keplerian", "sma_km": 7000, "ecc": 0,
                                    "inc_deg": 181})]), "less than or equal to 180"),
    (mission(epoch="2026-01-01T00:00:00"), "Invalid epoch"),
    (mission(epoch="31 Feb 2026 00:00:00.000"), "no such UTC date"),
    (mission(spacecraft=[sat(state={"type": "keplerian", "sma_km": math.nan, "ecc": 0,
                                    "inc_deg": 0})]), "finite number"),
    (mission(spacecraft=[sat(state={"type": "tle", "line1": "1 garbage",
                                    "line2": "2 garbage"})]), "TLE"),
    (mission(spacecraft=[sat(epoch="01 Jan 2026 00:00:00.000",
                             state={"type": "tle", "line1": TLE_ISS[0],
                                    "line2": TLE_ISS[1]})]), "own epoch"),
    (mission(spacecraft=[sat(thrusters=[{"name": "Thr1", "tank": "NoTank"}])]),
     "unknown tank"),
    (mission(sequence=[{"type": "target",
                        "body": [{"type": "impulsive_burn", "name": "B1",
                                  "spacecraft": "Sat1", "delta_v_km_s": [0, 0, 0]}],
                        "vary": [{"burn": "B2"}],
                        "achieve": [{"spacecraft": "Sat1", "quantity": "sma_km",
                                     "value": 8000}]}]), "not a named impulsive burn"),
    (mission(outputs=[{"type": "report", "name": "R", "spacecraft": "Sat1",
                       "file": "../escape.txt"}]), "Invalid file name"),
    (mission(sequence=[{"type": "finite_burn", "spacecraft": "Sat1", "thruster": "Thr9",
                        "propagator": "Prop", "duration_s": 10}]), "unknown thruster"),
    (mission(sequence=[{"type": "teleport", "spacecraft": "Sat1"}]), "teleport"),
])
def test_rejections(data, match):
    rejected(data, match)


def test_third_body_aliases_are_normalized():
    m = load_mission(mission(force_models=[{"name": "FM", "third_bodies": ["Moon", "SUN",
                                                                           "pluto"]}]))
    assert m.force_models[0].third_bodies == ["Luna", "Sun", "Pluto"]


# --- Quantities -------------------------------------------------------------------

def report(*fields):
    return mission(outputs=[{"type": "report", "name": "R", "spacecraft": "Sat1",
                             "fields": list(fields)}])


def stop(**condition):
    return mission(sequence=[{"type": "propagate", "propagator": "Prop", "spacecraft": ["Sat1"],
                              "stop": condition}])


def test_quantities_are_canonicalized():
    m = load_mission(report("sma_km@Earth", "radius_km@moon", "raan_deg@EarthMJ2000Eq",
                            "inc_deg@EarthFixed", "fuel_kg@Tank1", "epoch_tdb"))
    assert m.outputs[0].fields == ["sma_km", "radius_km@Luna", "raan_deg", "inc_deg@EarthFixed",
                                   "fuel_kg@Tank1", "epoch_tdb"]


@pytest.mark.parametrize("data, match", [
    (report("sma"), "Unknown quantity 'sma'"),
    (report("sma_km@Vulcan"), "unknown body 'Vulcan'"),
    (report("x_km@Luna"), "unknown coordinate system 'Luna'"),
    (report("ecc@Luna", "elapsed_s@Earth"), "takes no body"),
    (report("fuel_kg"), "say which tank"),
    (report("fuel_kg@Tank9"), r"outputs\[0\].fields\[0\]: unknown tank of 'Sat1' 'Tank9'"),
    (report("periapsis_altitude_km"), "can only be targeted"),
    (stop(type="parameter", quantity="epoch_utc", value=0), "text epoch"),
    (stop(type="parameter", quantity="apoapsis_altitude_km", value=0), "can only be targeted"),
    (stop(type="parameter", quantity="fuel_kg@Tank9", value=0),
     r"sequence\[0\].stop.quantity: unknown tank"),
    (stop(type="epoch", epoch="01 Jan 2026"), "Invalid epoch"),
    (mission(sequence=[{"type": "propagate", "propagator": "Prop", "spacecraft": ["Sat1"],
                        "stop": []}]), "at least one"),
    (mission(sequence=[{"type": "target",
                        "body": [{"type": "impulsive_burn", "name": "B1",
                                  "spacecraft": "Sat1", "delta_v_km_s": [0, 0, 0]}],
                        "vary": [{"burn": "B1"}],
                        "achieve": [{"spacecraft": "Sat1", "quantity": "epoch_utc",
                                     "value": 1}]}]), "text epoch"),
])
def test_quantity_rejections(data, match):
    rejected(data, match)


def test_achieve_tolerance_defaults_by_unit():
    goals = [{"spacecraft": "Sat1", "quantity": q, "value": 1}
             for q in ("sma_km", "ecc", "raan_deg@EarthFixed", "period_sec", "fuel_kg@Tank1")]
    m = load_mission(mission(sequence=[{
        "type": "target", "body": [{"type": "impulsive_burn", "name": "B1", "spacecraft": "Sat1",
                                    "delta_v_km_s": [0, 0, 0]}],
        "vary": [{"burn": "B1"}], "achieve": goals}]))
    assert [g.effective_tolerance for g in m.sequence[0].achieve] == [1e-3, 1e-7, 1e-5, 1e-2, 1e-6]


def test_several_stops_and_backward():
    m = load_mission(mission(sequence=[{
        "type": "propagate", "propagator": "Prop", "spacecraft": ["Sat1"], "direction": "backward",
        "stop": [{"type": "epoch", "epoch": "31 Dec 2025 23:00:00"},
                 {"type": "apsis", "apsis": "periapsis", "body": "Moon"}]}]))
    cmd = m.sequence[0]
    assert [s.type for s in cmd.stops] == ["epoch", "apsis"]
    assert cmd.stops[0].epoch == "31 Dec 2025 23:00:00.000" and cmd.stops[1].body == "Luna"
    assert load_mission(dump_mission(m)) == m


def test_error_message_lists_known_names():
    with pytest.raises(ValidationError) as exc:
        load_mission(mission(propagators=[{"name": "Prop", "force_model": "FM_X"}]))
    assert "propagators[0].force_model" in str(exc.value) and "['FM']" in str(exc.value)


# --- Warnings and fuel budget -----------------------------------------------------

def test_fuel_plan_truncates_the_burn_that_empties_the_tank():
    burn = {"type": "finite_burn", "spacecraft": "Sat1", "thruster": "Thr1",
            "propagator": "Prop", "duration_s": 10}
    m = load_mission(mission(sequence=[burn, dict(burn, duration_s=2000), burn]))
    plan = fuel_plan(m)
    mdot = 440 / (320 * 9.81)
    assert plan[0]["effective_s"] == 10
    assert plan[1]["effective_s"] == pytest.approx(10 / mdot - 10)
    assert plan[2]["effective_s"] == 0 and plan[2]["fuel_left_kg"] == 0
    warnings = check(m)
    assert len(warnings) == 2 and "runs dry" in warnings[0] and "already empty" in warnings[1]


def test_low_periapsis_warning():
    low = sat(state={"type": "keplerian", "sma_km": 6400, "ecc": 0.01, "inc_deg": 0})
    assert "below the surface" in check(load_mission(mission(spacecraft=[low])))[0]
    assert check(load_mission(mission())) == []


# --- TLE and schema -------------------------------------------------------------

def test_tle_state_resolves_to_teme_at_tle_epoch():
    m = load_mission(mission(spacecraft=[sat(state={"type": "tle", "line1": TLE_ISS[0],
                                                    "line2": TLE_ISS[1]})]))
    st = m.spacecraft[0].resolve_state(m.epoch)
    ref = tle_state_teme(*TLE_ISS)
    assert st["frame"] == "TEME" and st["epoch"] == "01 Jan 2026 12:00:00.000"
    assert st["position_km"] == ref["position_km"]
    assert 6700 < math.hypot(*st["position_km"]) < 6800


def test_tle_state_is_computed_at_the_rounded_epoch():
    # 26001.12345678 is 0.2 ms off a whole millisecond (1.6 m in LEO): the
    # state must match the epoch written in the script, not the TLE epoch.
    from sgp4.api import Satrec
    from core.astro import epoch_to_jd
    line1 = TLE_ISS[0].replace("26001.50000000", "26001.12345678")
    st = tle_state_teme(line1, TLE_ISS[1])
    sat = Satrec.twoline2rv(line1, TLE_ISS[1])
    jd = epoch_to_jd(st["epoch"])
    _, r, _ = sat.sgp4(int(jd), jd - int(jd))
    _, r_exact, _ = sat.sgp4(sat.jdsatepoch, sat.jdsatepochF)
    assert st["epoch"] == "01 Jan 2026 02:57:46.666"
    assert math.dist(st["position_km"], r) < 5e-4 < 1e-3 < math.dist(r_exact, r)


def test_schema_file_is_up_to_date():
    with open(SCHEMA_PATH, encoding="utf-8") as f:
        assert f.read() == render_schema(), "run: python -m core.spec.schema"
    assert json.loads(render_schema())["title"] == "Mission"


# --- Central body -------------------------------------------------------------------

LUNA_STATE = {"type": "keplerian", "sma_km": 1843.2, "ecc": 0.04, "inc_deg": 90}


def lunar(**patch):
    """BASE around the Moon: a lunar orbit, the LP165P field, no drag."""
    data = mission(central_body="Luna", spacecraft=[sat(state=LUNA_STATE)],
                   force_models=[{"name": "FM", "gravity": {"degree": 50, "file": "LP165P"},
                                  "third_bodies": ["Earth", "Sun"]}])
    data.update(patch)
    return data


def test_central_body_defaults_to_earth_and_accepts_the_moon_alias():
    assert load_mission(mission()).central_body == "Earth"
    assert load_mission(lunar(central_body="Moon")).central_body == "Luna"


def test_lunar_gravity_model_is_chosen_by_the_central_body():
    g = load_mission(lunar()).force_models[0].gravity
    assert g.model_for("Luna") == "LP165P" and g.potential_file("Luna") == "LP165P.cof"
    assert load_mission(mission(force_models=[{"name": "FM", "gravity": {"degree": 4}}]))         .force_models[0].gravity.model_for("Earth") == "JGM3"
    # around the Moon a field must name its model: the two differ by weeks of lifetime
    point_mass = load_mission(lunar(force_models=[{"name": "FM"}])).force_models[0].gravity
    assert point_mass.model_for("Luna") == "LP165P"
    with pytest.raises(ValueError, match="gravity_file is required around Luna.*GRGM900C"):
        load_mission(lunar(force_models=[{"name": "FM", "gravity": {"degree": 2}}]))
    fm = {"name": "FM", "gravity": {"degree": 360, "file": "GRGM900C"}}
    grail = load_mission(lunar(force_models=[fm])).force_models[0].gravity
    assert grail.potential_file("Luna") == "grgm900c.cof"


@pytest.mark.parametrize("data, match", [
    (lunar(force_models=[{"name": "FM", "gravity": {"degree": 4, "file": "JGM3"}}]),
     r"force_models\[0\].gravity: The JGM3 model is not a Luna model"),
    (mission(force_models=[{"name": "FM", "gravity": {"degree": 4, "file": "LP165P"}}]),
     "not a Earth model"),
    (lunar(force_models=[{"name": "FM", "gravity": {"degree": 166, "file": "LP165P"}}]),
     "exceeds the maximum"),
    (lunar(force_models=[{"name": "FM", "third_bodies": ["Luna"]}]),
     "Luna is the central body"),
    (mission(force_models=[{"name": "FM", "third_bodies": ["Earth"]}]),
     "Earth is the central body"),
    (lunar(force_models=[{"name": "FM", "drag": {}}]), "only modelled around the Earth"),
    (lunar(spacecraft=[sat(state={"type": "tle", "line1": TLE_ISS[0], "line2": TLE_ISS[1]})]),
     "TLE describes an Earth orbit"),
    (lunar(spacecraft=[sat(state={"type": "cartesian", "position_km": [1900, 0, 0],
                                  "velocity_km_s": [0, 1.6, 0], "frame": "EarthMJ2000Eq"})]),
     "does not belong to the central body Luna"),
    (mission(spacecraft=[sat(state={"type": "cartesian", "position_km": [7000, 0, 0],
                                    "velocity_km_s": [0, 7.5, 0], "frame": "LunaMJ2000Eq"})]),
     "does not belong to the central body Earth"),
    (mission(central_body="Mars"), "central_body"),
])
def test_central_body_rejections(data, match):
    rejected(data, match)


def test_cartesian_frame_defaults_to_the_central_bodys_inertial_frame():
    state = {"type": "cartesian", "position_km": [1900, 0, 0], "velocity_km_s": [0, 1.6, 0]}
    m = load_mission(lunar(spacecraft=[sat(state=state)]))
    assert m.spacecraft[0].resolve_state(m.epoch, m.central_body)["frame"] == "LunaMJ2000Eq"
    e = load_mission(mission(spacecraft=[sat(state=state)]))
    assert e.spacecraft[0].resolve_state(e.epoch)["frame"] == "EarthMJ2000Eq"


def test_quantities_default_to_the_central_body():
    fields = ["sma_km@Luna", "sma_km@Earth", "inc_deg@LunaMJ2000Eq", "inc_deg@EarthMJ2000Eq",
              "inc_deg@LunaFixed"]
    out = load_mission(lunar(outputs=report(*fields)["outputs"])).outputs[0].fields
    assert out == ["sma_km", "sma_km@Earth", "inc_deg", "inc_deg@EarthMJ2000Eq",
                   "inc_deg@LunaFixed"]
    # a bare name is the same quantity as its explicit central-body spelling
    rejected(lunar(outputs=report("sma_km", "sma_km@Luna")["outputs"]), "duplicate fields")
    # The same strings around the Earth keep their meaning...
    assert load_mission(report("sma_km@Earth", "sma_km@Luna")).outputs[0].fields == [
        "sma_km", "sma_km@Luna"]
    # ...and a lunar frame is not available there.
    rejected(report("inc_deg@LunaFixed"), "unknown coordinate system 'LunaFixed'")


def test_lunar_mission_round_trips_and_hashes_apart_from_the_earth_one():
    m = load_mission(lunar(outputs=report("sma_km", "radius_km@Earth")["outputs"]))
    assert load_mission(dump_mission(m)) == m
    assert spec_hash(m) != spec_hash(load_mission(mission()))


def test_periapsis_below_the_lunar_surface_is_flagged():
    low = {"type": "keplerian", "sma_km": 1800, "ecc": 0.1, "inc_deg": 90}
    warnings = check(load_mission(lunar(spacecraft=[sat(state=low)])))
    assert any("hits the Luna" in w for w in warnings)
    assert check(load_mission(lunar())) == []   # no "reentry" notion around the Moon


def test_lunar_cartesian_periapsis_uses_the_lunar_mu():
    # A circular orbit at 1838 km: the Moon's mu makes it about 1.63 km/s.
    state = {"type": "cartesian", "position_km": [1838.2, 0, 0], "velocity_km_s": [0, 1.633, 0]}
    assert check(load_mission(lunar(spacecraft=[sat(state=state)]))) == []
