# tests/test_compiler_gmat.py
"""Compiled scripts run in GMAT and land on the expected numbers."""
import copy
import json
import math
import os
from datetime import datetime

import pytest

from core.astro import EARTH_MU_KM3_S2, MU, tle_state_teme
from core.compiler import compile_mission
from core.compiler.__main__ import EXAMPLES_DIR
from core.spec import load_mission

pytestmark = pytest.mark.gmat

EXAMPLES = sorted(f[:-5] for f in os.listdir(EXAMPLES_DIR) if f.endswith(".json"))


def example(name: str) -> dict:
    with open(os.path.join(EXAMPLES_DIR, f"{name}.json"), encoding="utf-8") as f:
        return json.load(f)


def run(gmat_script, tmp_path, spec: dict):
    """Compiles and runs a spec; returns (compiled, files) after checking the run."""
    c = compile_mission(load_mission(spec), output_dir=tmp_path)
    res = gmat_script(c.script)
    log = res["files"].get("GmatLog.txt", "")
    assert res["loaded"] and res["ran"], log[-3000:]
    return c, res["files"]


def rows(c, files, kind: str) -> list:
    """Rows of an internal file as dicts, with the columns of the manifest."""
    entry = next(f for f in c.manifest["files"] if f["kind"] == kind)
    lines = files[entry["file"]].strip().splitlines()
    assert len(lines) == len(entry["rows"])
    out = []
    for meta, line in zip(entry["rows"], lines):
        values = [v.strip() for v in line.split(",")]
        if kind == "final":   # the epoch, then numbers
            row = dict(zip(meta["columns"], [values[0]] + [float(v) for v in values[1:]]))
            row["spacecraft"] = meta["spacecraft"]
        else:
            row = dict(zip(meta["columns"], map(float, values)))
        out.append(row)
    return out


def report(files, name: str) -> list:
    lines = files[name].strip().splitlines()
    header = [h.strip() for h in lines[0].split(",")]
    return [dict(zip(header, (v.strip() for v in line.split(",")))) for line in lines[1:]]


# SMA (km) reached by the export of the former API-driven session (before the
# MCP became a client of the compiler), replayed by GMAT on commit bd8d4da.
OLD_EXPORT_SMA = {
    # the scenario of two_sats_finite_burns, through the former MCP tools
    "Sat1": 8069.705232233376, "Sat2": 8076.249706737262,
    # the scenario of leo_full_forces
    "Low": 6770.361537241425, "Low2": 6777.837019104621,
}


@pytest.mark.parametrize("name", EXAMPLES)
def test_examples_run(gmat_script, tmp_path, name):
    c, files = run(gmat_script, tmp_path, example(name))
    final = rows(c, files, "final")
    assert [r["spacecraft"] for r in final] == [sc["name"] for sc in example(name)["spacecraft"]]
    radius = {"Earth": 6378, "Luna": 1738}[example(name).get("central_body", "Earth")]
    assert all(r["sma_km"] > radius for r in final)
    for f in c.manifest["files"]:
        assert f["file"] in files


def test_finite_burns_match_the_former_export(gmat_script, tmp_path):
    old = OLD_EXPORT_SMA
    c, files = run(gmat_script, tmp_path, example("two_sats_finite_burns"))
    sat1, sat2 = rows(c, files, "final")
    # Sat1: same burns, only the targeted delta-v differs (1e-3 km tolerance).
    assert sat1["sma_km"] == pytest.approx(old["Sat1"], rel=1e-6)
    # Sat2: the old export stops the burn at 71.32 s (g0 = 9.80665), GMAT empties
    # the tank at 71.35 s (g0 = 9.81): 0.025 s more thrust, ~3e-6 on the SMA.
    assert sat2["sma_km"] == pytest.approx(old["Sat2"], rel=1e-5)
    mdot = 440 / (320 * 9.81)
    assert sat1["fuel_kg@Tank_Sat1"] == pytest.approx(100 - 120 * mdot, abs=1e-9)
    # Empty, give or take the overshoot of the stop (~1e-7 kg).
    assert sat2["fuel_kg@Tank_Sat2"] == pytest.approx(0, abs=1e-6)
    assert sat2["total_mass_kg"] == pytest.approx(850, abs=1e-6)
    (raise_,) = rows(c, files, "targets")
    assert raise_["achieve:0"] == pytest.approx(9000, abs=1e-3)


def test_full_force_model_matches_the_former_export(gmat_script, tmp_path):
    old = OLD_EXPORT_SMA
    c, files = run(gmat_script, tmp_path, example("leo_full_forces"))
    for row in rows(c, files, "final"):
        assert row["sma_km"] == pytest.approx(old[row["spacecraft"]], abs=1e-6)
    low2 = report(files, "Low2_Report.txt")
    assert float(low2[-1]["Low2.Earth.SMA"]) < float(low2[0]["Low2.Earth.SMA"])  # drag


def test_hohmann_targets_converge_on_the_analytic_transfer(gmat_script, tmp_path):
    c, files = run(gmat_script, tmp_path, example("hohmann_leo_geo_target"))
    transfer, circularize = rows(c, files, "targets")
    r1, r2, mu = 6778.137, 42164.0, EARTH_MU_KM3_S2
    at = (r1 + r2) / 2
    dv1 = math.sqrt(mu * (2 / r1 - 1 / at)) - math.sqrt(mu / r1)
    dv2 = math.sqrt(mu / r2) - math.sqrt(mu * (2 / r2 - 1 / at))
    assert transfer["vary:TOI.1"] == pytest.approx(dv1, abs=1e-6)
    assert circularize["vary:GOI.1"] == pytest.approx(dv2, abs=1e-6)
    assert transfer["achieve:0"] == pytest.approx(42164, abs=1e-3)
    (geo,) = rows(c, files, "final")
    assert geo["sma_km"] == pytest.approx(42164, abs=1e-3) and geo["ecc"] < 1e-7
    assert "CCSDS_OEM_VERS" in files["GeoSat_OEM.oem"]


def test_tle_state_is_converted_by_gmat(gmat_script, tmp_path):
    spec = example("iss_from_tle")
    spec["outputs"] = [{"type": "report", "name": "R", "spacecraft": "ISS",
                        "fields": ["epoch_utc", "x_km", "y_km", "z_km"]}]
    _, files = run(gmat_script, tmp_path, spec)
    first = report(files, "R.txt")[0]
    st = spec["spacecraft"][0]["state"]
    teme = tle_state_teme(st["line1"], st["line2"])
    assert first["ISS.UTCGregorian"] == teme["epoch"]
    r_j2000 = [float(first[f"ISS.EarthMJ2000Eq.{a}"]) for a in "XYZ"]
    # A rotation keeps the norm; the frames differ by ~0.3 deg of precession.
    assert math.hypot(*r_j2000) == pytest.approx(math.hypot(*teme["position_km"]), abs=1e-6)
    assert 1 < math.dist(r_j2000, teme["position_km"]) < 100


BASE = {
    "name": "Stops",
    "spacecraft": [{"name": "S", "state": {"type": "keplerian", "sma_km": 7000, "ecc": 0.05,
                                           "inc_deg": 28.5}}],
    "force_models": [{"name": "FM"}],
    "propagators": [{"name": "P", "force_model": "FM"}],
    "outputs": [{"type": "report", "name": "R", "spacecraft": "S",
                 "fields": ["epoch_utc", "ta_deg", "altitude_km"]}],
}


@pytest.mark.parametrize("stop, check", [
    ({"type": "apsis", "apsis": "apoapsis"},
     lambda last: float(last["S.Earth.TA"]) == pytest.approx(180, abs=1e-5)),
    ({"type": "altitude", "altitude_km": 600},
     lambda last: float(last["S.Earth.Altitude"]) == pytest.approx(600, abs=1e-6)),
    ({"type": "altitude", "altitude_km": 50},            # never reached: the guard stops
     lambda last: last["S.UTCGregorian"] == "01 Jan 2026 01:12:00.000"),
])
def test_stop_conditions(gmat_script, tmp_path, stop, check):
    spec = dict(BASE, sequence=[{"type": "propagate", "propagator": "P", "spacecraft": ["S"],
                                 "stop": stop, "max_days": 0.05}])
    _, files = run(gmat_script, tmp_path, spec)
    assert check(report(files, "R.txt")[-1])


@pytest.mark.parametrize("stop, check", [
    ({"type": "parameter", "quantity": "latitude_deg", "value": 0},
     lambda last: abs(float(last["S.Earth.Latitude"])) < 1e-6),
    ({"type": "parameter", "quantity": "ta_deg", "value": 90},
     lambda last: float(last["S.Earth.TA"]) == pytest.approx(90, abs=1e-6)),
    ({"type": "epoch", "epoch": "01 Jan 2026 00:30:00.000"},
     lambda last: last["S.UTCGregorian"] == "01 Jan 2026 00:30:00.000"),
    # The first condition met wins: TA 90 comes before the apoapsis.
    ([{"type": "apsis", "apsis": "apoapsis"},
      {"type": "parameter", "quantity": "ta_deg", "value": 90}],
     lambda last: float(last["S.Earth.TA"]) == pytest.approx(90, abs=1e-6)),
])
def test_new_stop_conditions(gmat_script, tmp_path, stop, check):
    spec = dict(BASE, outputs=[{"type": "report", "name": "R", "spacecraft": "S",
                                "fields": ["epoch_utc", "ta_deg", "latitude_deg"]}],
                sequence=[{"type": "propagate", "propagator": "P", "spacecraft": ["S"],
                           "stop": stop, "max_days": 0.5}])
    _, files = run(gmat_script, tmp_path, spec)
    assert check(report(files, "R.txt")[-1])


def test_backward_propagation_returns_to_the_start(gmat_script, tmp_path):
    prop = {"type": "propagate", "propagator": "P", "spacecraft": ["S"]}
    spec = dict(BASE, sequence=[
        dict(prop, stop={"type": "duration", "seconds": 3000}),
        dict(prop, direction="backward", stop={"type": "duration", "seconds": 1000}),
        dict(prop, direction="backward", stop={"type": "epoch", "epoch": "01 Jan 2026 00:00:00"}),
    ])
    c, files = run(gmat_script, tmp_path, spec)
    (final,) = rows(c, files, "final")
    assert final["epoch_utc"] == "01 Jan 2026 00:00:00.000"
    start = load_mission(spec).spacecraft[0].state
    assert final["sma_km"] == pytest.approx(start.sma_km, rel=1e-9)
    assert final["ta_deg"] == pytest.approx(start.ta_deg, abs=1e-6)


def test_every_reportable_quantity_is_a_gmat_parameter(gmat_script, tmp_path):
    from core.spec.quantities import QUANTITIES
    fields = [("fuel_kg@T" if q.depends == "tank" else name)
              for name, q in QUANTITIES.items() if not q.derived]
    fields += ["radius_km@Luna", "radius_km@Sun", "latitude_deg@Mars", "x_km@EarthFixed",
               "raan_deg@EarthMJ2000Ec", "inc_deg@EarthICRF", "sma_km@Pluto"]
    spec = dict(BASE, spacecraft=[dict(BASE["spacecraft"][0], tanks=[{"name": "T",
                                                                      "fuel_mass_kg": 5}])],
                sequence=[{"type": "propagate", "propagator": "P", "spacecraft": ["S"],
                           "stop": {"type": "duration", "seconds": 600}}],
                outputs=[{"type": "report", "name": "R", "spacecraft": "S", "fields": fields},
                         {"type": "report", "name": "End", "spacecraft": "S", "fields": fields,
                          "at": "end"}])
    c, files = run(gmat_script, tmp_path, spec)
    from core.results import load_results
    res = load_results(tmp_path, c.manifest)
    steps, end = res.reports["R"].columns, res.reports["End"].columns
    assert list(end) == fields and all(len(v) == 1 for v in end.values())
    # The step report's last row is the end of the propagation, the end of the sequence.
    for f in fields:
        assert end[f][0] == steps[f][-1], f
    assert end["elapsed_s"][0] == pytest.approx(600, abs=1e-6)
    assert end["radius_km"][0] == pytest.approx(math.dist([0, 0, 0], [end[a][0] for a in
                                                         ("x_km", "y_km", "z_km")]), rel=1e-12)
    assert end["epoch_tai"][0] == "01 Jan 2026 00:10:37.000"   # TAI - UTC = 37 s
    assert end["fuel_kg@T"][0] == 5 and end["total_mass_kg"][0] == 855


@pytest.mark.parametrize("integrator", ["RungeKutta68", "RungeKutta56", "PrinceDormand45",
                                        "PrinceDormand853", "AdamsBashforthMoulton"])
def test_every_integrator_lands_on_the_two_body_orbit(gmat_script, tmp_path, integrator):
    spec = dict(BASE, propagators=[{"name": "P", "force_model": "FM", "integrator": integrator}],
                sequence=[{"type": "propagate", "propagator": "P", "spacecraft": ["S"],
                           "stop": {"type": "duration", "seconds": 6000}}])
    c, files = run(gmat_script, tmp_path, spec)
    (final,) = rows(c, files, "final")
    assert final["sma_km"] == pytest.approx(7000, rel=1e-8)


def test_every_third_body(gmat_script, tmp_path):
    from core.spec.common import BODIES
    spec = dict(BASE, force_models=[{"name": "FM", "third_bodies": list(BODIES[1:])}],
                sequence=[{"type": "propagate", "propagator": "P", "spacecraft": ["S"],
                           "stop": {"type": "duration", "seconds": 600}}])
    c, files = run(gmat_script, tmp_path, spec)
    assert "Mercury, Venus, Mars, Jupiter, Saturn, Uranus, Neptune, Pluto};" in c.script


def test_target_a_qualified_quantity(gmat_script, tmp_path):
    spec = dict(BASE, sequence=[{
        "type": "target",
        "body": [{"type": "impulsive_burn", "name": "B", "spacecraft": "S",
                  "delta_v_km_s": [0, 0, 0]}],
        "vary": [{"burn": "B", "initial_km_s": 0.5}],
        "achieve": [{"spacecraft": "S", "quantity": "c3_km2_s2", "value": -20}]}])
    c, files = run(gmat_script, tmp_path, spec)
    (goal,) = rows(c, files, "targets")
    assert goal["achieve:0"] == pytest.approx(-20, abs=1e-6)
    (final,) = rows(c, files, "final")
    assert -EARTH_MU_KM3_S2 / final["sma_km"] == pytest.approx(-20, abs=1e-5)


def test_awkward_sequence_runs_and_reports_no_solver_pass(gmat_script, tmp_path):
    # Finite burn first, a target whose body starts with a burn, back-to-back
    # burns, a burn last: each used to break the fixed-step ephemeris or the tank.
    spec = dict(BASE)
    spec["spacecraft"] = [dict(BASE["spacecraft"][0], tanks=[{"name": "T", "fuel_mass_kg": 5}],
                               thrusters=[{"name": "Th", "tank": "T"}])]
    prop = {"type": "propagate", "propagator": "P", "spacecraft": ["S"],
            "stop": {"type": "duration", "seconds": 600}}
    kick = {"type": "impulsive_burn", "spacecraft": "S", "delta_v_km_s": [0.01, 0, 0]}
    spec["sequence"] = [
        {"type": "finite_burn", "spacecraft": "S", "thruster": "Th", "propagator": "P",
         "duration_s": 30},
        {"type": "target", "body": [
            {"type": "impulsive_burn", "name": "B1", "spacecraft": "S", "delta_v_km_s": [0, 0, 0]},
            dict(prop, stop={"type": "apsis", "apsis": "apoapsis"})],
         "vary": [{"burn": "B1"}],
         "achieve": [{"spacecraft": "S", "quantity": "apoapsis_altitude_km", "value": 2000}]},
        kick, kick, prop, kick,
    ]
    spec["outputs"] = BASE["outputs"] + [
        {"type": "ephemeris", "name": "E", "spacecraft": "S", "step_s": 60},
        {"type": "ephemeris", "name": "EI", "spacecraft": "S"}]
    c, files = run(gmat_script, tmp_path, spec)
    (goal,) = rows(c, files, "targets")
    assert goal["achieve:0"] == pytest.approx(2000, abs=1e-3)
    epochs = [datetime.strptime(r["S.UTCGregorian"], "%d %b %Y %H:%M:%S.%f")
              for r in report(files, "R.txt")]
    assert epochs == sorted(epochs)
    assert files["E.oem"].count("META_START") >= 3 and "CCSDS_OEM_VERS" in files["EI.oem"]
    (final,) = rows(c, files, "final")
    assert final["fuel_kg@T"] == pytest.approx(5 - 30 * 440 / (320 * 9.81), abs=1e-9)


# --- Central body: the Moon ------------------------------------------------------------

LUNAR = {
    "name": "Lunar", "central_body": "Luna",
    "spacecraft": [{"name": "L", "state": {"type": "keplerian", "sma_km": 1843.2, "ecc": 0.04,
                                           "inc_deg": 90, "aop_deg": 270}}],
    "force_models": [{"name": "FM"}],
    "propagators": [{"name": "P", "force_model": "FM", "max_step_s": 300}],
}


def lunar(**patch) -> dict:
    return dict(copy.deepcopy(LUNAR), **patch)


def utc(text: str) -> datetime:
    return datetime.strptime(text, "%d %b %Y %H:%M:%S.%f")


def test_lunar_point_mass_uses_the_moons_mu(gmat_script, tmp_path):
    # From the apoapsis to the next periapsis: half a Keplerian period around the Moon.
    state = dict(LUNAR["spacecraft"][0]["state"], ta_deg=180)
    spec = lunar(spacecraft=[{"name": "L", "state": state}],
                 sequence=[{"type": "propagate", "propagator": "P", "spacecraft": ["L"],
                            "stop": {"type": "apsis", "apsis": "periapsis"}}])
    c, files = run(gmat_script, tmp_path, spec)
    (final,) = rows(c, files, "final")
    flown = (utc(final["epoch_utc"]) - utc("01 Jan 2026 00:00:00.000")).total_seconds()
    assert flown == pytest.approx(math.pi * math.sqrt(1843.2 ** 3 / MU["Moon"]), rel=1e-6)
    # Elements are lunar: the same orbit around the Earth would be a different radius.
    assert final["sma_km"] == pytest.approx(1843.2, abs=1e-6)
    assert math.hypot(final["x_km"], final["y_km"], final["z_km"]) == pytest.approx(
        1843.2 * (1 - 0.04), abs=1e-3)


def test_lunar_gravity_field_perturbs_the_orbit(gmat_script, tmp_path):
    sat = LUNAR["spacecraft"][0]
    spec = lunar(
        spacecraft=[dict(sat, name="Point"), dict(sat, name="Field")],
        force_models=[{"name": "FMp"}, {"name": "FMf", "gravity": {"degree": 50, "file": "LP165P"}}],
        propagators=[{"name": "Pp", "force_model": "FMp", "max_step_s": 300},
                     {"name": "Pf", "force_model": "FMf", "max_step_s": 300}],
        sequence=[{"type": "propagate", "propagator": "Pp", "spacecraft": ["Point"],
                   "stop": {"type": "elapsed_days", "days": 1}},
                  {"type": "propagate", "propagator": "Pf", "spacecraft": ["Field"],
                   "stop": {"type": "elapsed_days", "days": 1}}])
    c, files = run(gmat_script, tmp_path, spec)
    point, field = rows(c, files, "final")
    assert point["aop_deg"] == pytest.approx(270, abs=1e-6)
    assert abs(field["aop_deg"] - 270) > 0.1   # the mascons turn the line of apsides
    assert abs(field["ecc"] - 0.04) > 1e-4


def test_lunar_body_fixed_frame_and_quantities(gmat_script, tmp_path):
    fields = ["elapsed_s", "latitude_deg", "longitude_deg", "radius_km", "inc_deg@LunaFixed"]
    spec = lunar(
        sequence=[{"type": "propagate", "propagator": "P", "spacecraft": ["L"],
                   "stop": {"type": "duration", "seconds": 7200}}],
        outputs=[{"type": "report", "name": "R", "spacecraft": "L", "fields": fields},
                 {"type": "ephemeris", "name": "E", "spacecraft": "L"}])
    c, files = run(gmat_script, tmp_path, spec)
    rs = report(files, "R.txt")
    assert len(rs) > 10
    for r in rs:
        assert -90 <= float(r["L.Luna.Latitude"]) <= 90
        assert 1843.2 * 0.96 - 1e-6 <= float(r["L.Luna.RMAG"]) <= 1843.2 * 1.04 + 1e-6
        assert 0 <= float(r["L.LunaFixed.INC"]) <= 180
    # GMAT names the axes EME2000 in an OEM; what matters is the Moon-centered origin.
    assert "CENTER_NAME          = Moon" in files["E.oem"]


def test_lunar_target_with_a_local_burn_and_the_lunar_radius(gmat_script, tmp_path):
    r1, goal_alt = 1838.2, 200.0
    circular = {"type": "keplerian", "sma_km": r1, "ecc": 0, "inc_deg": 90}
    spec = lunar(
        spacecraft=[{"name": "L", "state": circular}],
        sequence=[{"type": "target", "name": "DC",
                   "body": [{"type": "impulsive_burn", "name": "B", "spacecraft": "L",
                             "delta_v_km_s": [0, 0, 0]}],
                   "vary": [{"burn": "B", "initial_km_s": 0.05}],
                   "achieve": [{"spacecraft": "L", "quantity": "apoapsis_altitude_km",
                                "value": goal_alt}]}])
    c, files = run(gmat_script, tmp_path, spec)
    (target,) = rows(c, files, "targets")
    assert target["achieve:0"] == pytest.approx(goal_alt, abs=1e-3)
    r2 = 1738.2 + goal_alt   # the altitude is above the Moon's radius, not the Earth's
    at = (r1 + r2) / 2
    dv = math.sqrt(MU["Moon"] * (2 / r1 - 1 / at)) - math.sqrt(MU["Moon"] / r1)
    assert target["vary:B.1"] == pytest.approx(dv, abs=2e-6)
    (final,) = rows(c, files, "final")
    assert final["sma_km"] == pytest.approx(at, abs=2e-3)
