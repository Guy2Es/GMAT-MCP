# tests/test_gmat_scenarios.py
"""
End-to-end scenarios against the real GMAT engine (one process each).
Each one pins down a bug found during the audit, or a fidelity guarantee.
"""
import math

import pytest

pytestmark = pytest.mark.gmat

TLE_ISS = (
    "1 25544U 98067A   26001.50000000  .00016717  00000-0  10270-3 0  9005",
    "2 25544  51.6400 208.9163 0006317  69.9862  25.2906 15.49560000400000",
)


def test_several_spacecraft_and_propagators_do_not_crash(gmat_run):
    # Used to segfault: every gmat.Initialize() invalidated existing handles.
    res = gmat_run(f"""
        s.create_spacecraft("Sat1", 7000, 0.001, 28.5)
        s.create_propagator("Sat1")
        s.propagate("Prop_Sat1", 600)
        s.create_spacecraft("Sat2", 8000, 0.0, 50)
        s.create_propagator("Sat2", gravity_degree=4)
        s.create_spacecraft_from_tle("ISS", {TLE_ISS[0]!r}, {TLE_ISS[1]!r})
        ta = s.propagate("Prop_Sat1", 600)["ta_deg"]
        s.propagate("Prop_Sat2", 600)
        result = {{"ta": ta, "epoch": s.get_spacecraft_state("Sat1")["epoch"]}}
    """)
    # 1200 s on a ~97 min orbit, continuing from where the first run stopped.
    assert res["ta"] == pytest.approx(74.23, abs=0.05)
    assert res["epoch"] == "01 Jan 2026 00:20:00.000"


def test_spacecraft_state_is_current_after_propagation(gmat_run):
    res = gmat_run("""
        s.create_spacecraft("Sat1", 7000, 0.001, 28.5)
        s.create_propagator("Sat1")
        s.propagate("Prop_Sat1", 600)
        result = s.get_spacecraft_state("Sat1")
    """)
    assert res["ta_deg"] == pytest.approx(37.13, abs=0.05)
    assert res["epoch"] == "01 Jan 2026 00:10:00.000"
    assert res["raan_deg"] == 0.0


def test_one_period_returns_to_initial_state(gmat_run):
    # Step() must advance exactly the requested time, even with a large step.
    res = gmat_run("""
        s.create_spacecraft("E", 20000, 0.6, 10)
        s.create_propagator("E", step_size_sec=3000)
        period = 2 * math.pi * math.sqrt(20000**3 / gs.EARTH_MU_KM3_S2)
        result = s.propagate("Prop_E", period)
    """)
    assert res["sma_km"] == pytest.approx(20000, abs=1e-6)
    assert res["ta_deg"] == pytest.approx(0.0, abs=1e-6) or \
        res["ta_deg"] == pytest.approx(360.0, abs=1e-6)


def test_time_to_apsis_and_ground_track_from_the_session(gmat_run):
    res = gmat_run("""
        s.create_spacecraft("E", 8000, 0.1, 40)
        s.create_propagator("E")
        s.propagate("Prop_E", 600)
        track = s.get_ground_track("Prop_E")
        result = {"apo": s.time_to_apsis("Prop_E", "apoapsis"),
                  "lats": [p["lat_deg"] for p in track],
                  "lons": [p["lon_deg"] for p in track]}
    """)
    period = 2 * math.pi * math.sqrt(8000**3 / 398600.4415)
    assert res["apo"]["propagator_name"] == "Prop_E"
    assert res["apo"]["time_to_apsis_sec"] == pytest.approx(period / 2 - 600, abs=1e-3)
    assert res["lats"][0] == pytest.approx(0.0, abs=1e-9)   # starts at the node
    assert max(map(abs, res["lats"])) <= 40 and all(-180 <= x < 180 for x in res["lons"])


def test_negative_duration_rejected(gmat_run):
    res = gmat_run("""
        s.create_spacecraft("Sat1", 7000, 0.001, 28.5)
        s.create_propagator("Sat1")
        try:
            s.propagate("Prop_Sat1", -100)
            result = {"raised": False}
        except ValueError:
            result = {"raised": True,
                      "total": s.propagators["Prop_Sat1"].get("total_propagated_sec", 0.0)}
    """)
    assert res == {"raised": True, "total": 0.0}


def test_finite_burn_stops_when_tank_is_empty(gmat_run):
    # Used to overestimate the delta-v by 65 % on the exhausting segment.
    res = gmat_run("""
        s.create_spacecraft("FB", 7000, 0.0, 28.5)
        s.create_propagator("FB")
        s.create_thruster("FB", thrust_n=440, isp_s=320, fuel_mass_kg=10)
        result = s.apply_finite_burn("Prop_FB", 2000)
    """)
    g0 = 9.80665
    expected_dv = 320 * g0 * math.log(860 / 850) / 1000
    assert res["delta_v_total_km_s"] == pytest.approx(expected_dv, rel=1e-3)
    assert res["duration_sec"] == pytest.approx(10 / (440 / (320 * g0)), rel=1e-6)
    assert "warning" in res


def test_targeting_raises_and_lowers_apoapsis(gmat_run):
    res = gmat_run("""
        s.create_spacecraft("Sat1", 7000, 0.001, 28.5)
        s.create_propagator("Sat1")
        up = s.target_maneuver("Prop_Sat1", "apoapsis_radius_km", 20000)
        down = s.target_maneuver("Prop_Sat1", "apoapsis_radius_km", 9000)
        result = {"up": up, "down": down}
    """)
    assert res["up"]["converged"] and res["up"]["delta_v_km_s"] > 0
    assert res["down"]["converged"] and res["down"]["delta_v_km_s"] < 0
    assert res["down"]["achieved_value"] == pytest.approx(9000, abs=1e-2)


def test_exported_script_replays_identically_in_gmat(gmat_run):
    # The .script export is the reproducibility guarantee: replayed by GMAT's
    # own script engine, it must land on the same final orbits.
    res = gmat_run("""
        import os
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
        s.apply_finite_burn("Prop_Sat2", 2000)   # empties the tank
        s.propagate("Prop_Sat2", 600)
        mcp = {sat: s.propagators["Prop_" + sat]["last_keplerian_state"]["sma_km"]
               for sat in ("Sat1", "Sat2")}
        path = os.path.abspath("mission.script")
        s.export_script(path)
        gmat.Clear()
        loaded = bool(gmat.LoadScript(path))
        ran = bool(gmat.RunScript()) if loaded else False
        replay = {sat: float(gmat.GetRuntimeObject(sat).GetField("SMA"))
                  for sat in ("Sat1", "Sat2")} if ran else {}
        result = {"loaded": loaded, "ran": ran, "mcp": mcp, "replay": replay}
    """)
    assert res["loaded"] and res["ran"]
    for sat in ("Sat1", "Sat2"):
        # Finite burns are discretized on the MCP side: ~0.1 % budget on SMA.
        assert res["replay"][sat] == pytest.approx(res["mcp"][sat], rel=1e-3)


def test_exported_full_force_model_replays_in_gmat(gmat_run):
    # Harmonics + drag need Earth as a primary body: the script used to be
    # rejected as soon as a third body was listed, and drag without harmonics
    # was refused by the API itself.
    res = gmat_run("""
        import os
        s.create_spacecraft("Low", 6778, 0.001, 97.5)
        s.create_propagator("Low", gravity_degree=20, third_bodies=["Luna", "Sun"],
                            enable_drag=True, enable_srp=True)
        s.create_spacecraft("Low2", 6778, 0.001, 97.5)
        s.create_propagator("Low2", enable_drag=True, atmosphere_model="JacchiaRoberts")
        mcp = {"Low": s.propagate("Prop_Low", 21600)["sma_km"],
               "Low2": s.propagate("Prop_Low2", 21600)["sma_km"]}
        path = os.path.abspath("full.script")
        s.export_script(path)
        gmat.Clear()
        loaded = bool(gmat.LoadScript(path))
        ran = bool(gmat.RunScript()) if loaded else False
        replay = {sat: float(gmat.GetRuntimeObject(sat).GetField("SMA"))
                  for sat in mcp} if ran else {}
        result = {"loaded": loaded, "ran": ran, "mcp": mcp, "replay": replay}
    """)
    assert res["loaded"] and res["ran"]
    for sat, sma in res["mcp"].items():
        assert sma < 6778                      # drag does lower the orbit
        assert res["replay"][sat] == pytest.approx(sma, abs=1e-3)
