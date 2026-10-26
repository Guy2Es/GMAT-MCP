# tests/test_compiler_gmat.py
"""Compiled scripts run in GMAT and land on the expected numbers."""
import json
import math
import os
from datetime import datetime

import pytest

from core.astro import EARTH_MU_KM3_S2, tle_state_teme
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


def old_export_sma(gmat_run, body: str, sats) -> dict:
    """SMA of the current session export (gmat_session.export_script) replayed."""
    return gmat_run(body + f"""
        import os
        path = os.path.abspath("old.script")
        s.export_script(path)
        gmat.Clear()
        assert gmat.LoadScript(path) and gmat.RunScript()
        result = {{sat: float(gmat.GetRuntimeObject(sat).GetField("SMA")) for sat in {list(sats)}}}
    """)


@pytest.mark.parametrize("name", EXAMPLES)
def test_examples_run(gmat_script, tmp_path, name):
    c, files = run(gmat_script, tmp_path, example(name))
    final = rows(c, files, "final")
    assert [r["spacecraft"] for r in final] == [sc["name"] for sc in example(name)["spacecraft"]]
    assert all(r["sma_km"] > 6378 for r in final)
    for f in c.manifest["files"]:
        assert f["file"] in files


def test_finite_burns_match_the_current_export(gmat_script, tmp_path, gmat_run):
    old = old_export_sma(gmat_run, """
        s.create_spacecraft("Sat1", 7000, 0.001, 28.5)
        s.create_propagator("Sat1")
        s.create_spacecraft("Sat2", 8000, 0.0, 50)
        s.create_propagator("Sat2", gravity_degree=4)
        s.propagate("Prop_Sat1", 600)
        s.propagate("Prop_Sat2", 600)
        s.target_maneuver("Prop_Sat1", "apoapsis_radius_km", 9000)
        s.create_thruster("Sat1", fuel_mass_kg=100)
        s.create_thruster("Sat2", fuel_mass_kg=10)
        s.apply_finite_burn("Prop_Sat1", 60)
        s.propagate("Prop_Sat1", 600)
        s.apply_finite_burn("Prop_Sat1", 60, direction="normal")
        s.propagate("Prop_Sat1", 600)
        s.apply_finite_burn("Prop_Sat2", 2000)
        s.propagate("Prop_Sat2", 600)
    """, ("Sat1", "Sat2"))
    c, files = run(gmat_script, tmp_path, example("two_sats_finite_burns"))
    sat1, sat2 = rows(c, files, "final")
    # Sat1: same burns, only the targeted delta-v differs (1e-3 km tolerance).
    assert sat1["sma_km"] == pytest.approx(old["Sat1"], rel=1e-6)
    # Sat2: the old export stops the burn at 71.32 s (g0 = 9.80665), GMAT empties
    # the tank at 71.35 s (g0 = 9.81): 0.025 s more thrust, ~3e-6 on the SMA.
    assert sat2["sma_km"] == pytest.approx(old["Sat2"], rel=1e-5)
    mdot = 440 / (320 * 9.81)
    assert sat1["fuel_kg:Tank_Sat1"] == pytest.approx(100 - 120 * mdot, abs=1e-9)
    # Empty, give or take the overshoot of the stop (~1e-7 kg).
    assert sat2["fuel_kg:Tank_Sat2"] == pytest.approx(0, abs=1e-6)
    assert sat2["total_mass_kg"] == pytest.approx(850, abs=1e-6)
    (raise_,) = rows(c, files, "targets")
    assert raise_["achieve:0"] == pytest.approx(9000, abs=1e-3)


def test_full_force_model_matches_the_current_export(gmat_script, tmp_path, gmat_run):
    old = old_export_sma(gmat_run, """
        s.create_spacecraft("Low", 6778, 0.001, 97.5)
        s.create_propagator("Low", gravity_degree=20, third_bodies=["Luna", "Sun"],
                            enable_drag=True, enable_srp=True)
        s.create_spacecraft("Low2", 6778, 0.001, 97.5)
        s.create_propagator("Low2", enable_drag=True, atmosphere_model="JacchiaRoberts")
        s.propagate("Prop_Low", 21600)
        s.propagate("Prop_Low2", 21600)
    """, ("Low", "Low2"))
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
    assert final["fuel_kg:T"] == pytest.approx(5 - 30 * 440 / (320 * 9.81), abs=1e-9)
