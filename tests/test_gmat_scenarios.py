# tests/test_gmat_scenarios.py
"""
End-to-end scenarios through the MCP session: every state comes from a
compiled mission run in a GMAT worker. Each one pins down a bug found
during the audit, or a fidelity guarantee.
"""
import math

import pytest

from core.astro import EARTH_MU_KM3_S2, GMAT_THRUSTER_G0_M_S2
from core.compiler import compile_mission
from core.runner import run_mission

pytestmark = pytest.mark.gmat

TLE_ISS = (
    "1 25544U 98067A   26001.50000000  .00016717  00000-0  10270-3 0  9005",
    "2 25544  51.6400 208.9163 0006317  69.9862  25.2906 15.49560000400000",
)


def test_several_spacecraft_and_propagators(mcp_session):
    # Used to segfault: every gmat.Initialize() invalidated existing handles.
    s = mcp_session
    s.create_spacecraft("Sat1", 7000, 0.001, 28.5)
    s.create_propagator("Sat1")
    s.propagate("Prop_Sat1", 600)
    s.create_spacecraft("Sat2", 8000, 0.0, 50)
    s.create_propagator("Sat2", gravity_degree=4)
    s.create_spacecraft_from_tle("ISS", *TLE_ISS)
    ta = s.propagate("Prop_Sat1", 600)["ta_deg"]
    s.propagate("Prop_Sat2", 600)
    # 1200 s on a ~97 min orbit, continuing from where the first run stopped.
    assert ta == pytest.approx(74.23, abs=0.05)
    assert s.get_spacecraft_state("Sat1")["epoch"] == "01 Jan 2026 00:20:00.000"


def test_spacecraft_state_is_current_after_propagation(mcp_session):
    s = mcp_session
    s.create_spacecraft("Sat1", 7000, 0.001, 28.5)
    s.create_propagator("Sat1")
    s.propagate("Prop_Sat1", 600)
    runs = len(s._cache)
    res = s.get_spacecraft_state("Sat1")
    assert len(s._cache) == runs                      # read from the cache
    assert res["ta_deg"] == pytest.approx(37.13, abs=0.05)
    assert res["epoch"] == "01 Jan 2026 00:10:00.000"
    assert res["raan_deg"] == pytest.approx(0.0, abs=1e-9)


def test_one_period_returns_to_initial_state(mcp_session):
    s = mcp_session
    s.create_spacecraft("E", 20000, 0.6, 10)
    s.create_propagator("E", step_size_sec=3000)
    res = s.propagate("Prop_E", 2 * math.pi * math.sqrt(20000**3 / EARTH_MU_KM3_S2))
    assert res["sma_km"] == pytest.approx(20000, abs=1e-6)
    assert res["ta_deg"] == pytest.approx(0.0, abs=1e-6) or \
        res["ta_deg"] == pytest.approx(360.0, abs=1e-6)


def test_time_to_apsis_and_ground_track(mcp_session):
    s = mcp_session
    s.create_spacecraft("E", 8000, 0.1, 40)
    s.create_propagator("E")
    s.propagate("Prop_E", 600)
    apo = s.time_to_apsis("Prop_E", "apoapsis")
    track = s.get_ground_track("Prop_E")
    period = 2 * math.pi * math.sqrt(8000**3 / EARTH_MU_KM3_S2)
    assert apo["propagator_name"] == "Prop_E"
    assert apo["time_to_apsis_sec"] == pytest.approx(period / 2 - 600, abs=1e-3)
    assert [p["elapsed_sec"] for p in track] == [60.0 * i for i in range(11)]
    assert track[0]["lat_deg"] == pytest.approx(0.0, abs=1e-9)   # starts at the node
    assert max(abs(p["lat_deg"]) for p in track) <= 40
    assert all(-180 <= p["lon_deg"] < 180 for p in track)


def test_negative_duration_rejected(mcp_session):
    s = mcp_session
    s.create_spacecraft("Sat1", 7000, 0.001, 28.5)
    s.create_propagator("Sat1")
    with pytest.raises(ValueError):
        s.propagate("Prop_Sat1", -100)
    assert s.mission().sequence == [] and s.propagators["Prop_Sat1"]["timeline"] == []


def test_finite_burn_stops_when_tank_is_empty(mcp_session):
    # Used to overestimate the delta-v by 65 % on the exhausting segment.
    s = mcp_session
    s.create_spacecraft("FB", 7000, 0.0, 28.5)
    s.create_propagator("FB")
    s.create_thruster("FB", thrust_n=440, isp_s=320, fuel_mass_kg=10)
    res = s.apply_finite_burn("Prop_FB", 2000)
    g0 = GMAT_THRUSTER_G0_M_S2   # 9.81: the g0 GMAT burns propellant with
    assert res["delta_v_total_km_s"] == pytest.approx(320 * 9.80665 * math.log(860 / 850) / 1000,
                                                      rel=1e-3)
    assert res["duration_sec"] == pytest.approx(10 / (440 / (320 * g0)), rel=1e-6)   # 71.3455 s
    assert res["fuel_remaining_kg"] == pytest.approx(0, abs=1e-6)
    assert res["final_mass_kg"] == pytest.approx(850, abs=1e-6)
    assert "warning" in res
    with pytest.raises(ValueError, match="empty"):
        s.apply_finite_burn("Prop_FB", 10)


def test_targeting_raises_and_lowers_apoapsis(mcp_session):
    s = mcp_session
    s.create_spacecraft("Sat1", 7000, 0.001, 28.5)
    s.create_propagator("Sat1")
    up = s.target_maneuver("Prop_Sat1", "apoapsis_radius_km", 20000)
    down = s.target_maneuver("Prop_Sat1", "apoapsis_radius_km", 9000)
    assert up["converged"] and up["delta_v_km_s"] > 0
    assert down["converged"] and down["delta_v_km_s"] < 0
    assert down["achieved_value"] == pytest.approx(9000, abs=1e-2)
    assert [m["burn_name"] for m in s.get_report()["propagators"][0]["maneuvers"]] == \
        ["Burn_Prop_Sat1_1", "Burn_Prop_Sat1_2"]


def test_unreachable_target_changes_nothing(mcp_session):
    s = mcp_session
    s.create_spacecraft("Sat1", 7000, 0.001, 28.5)
    s.create_propagator("Sat1")
    s.propagate("Prop_Sat1", 600)
    before = s.get_mission_spec()
    # An apoapsis below the current periapsis cannot be reached prograde.
    res = s.target_maneuver("Prop_Sat1", "apoapsis_radius_km", 5000, max_iterations=5)
    assert res["converged"] is False and "error" in res
    assert s.get_mission_spec() == before


def test_event_stops_backward_and_any_quantity(mcp_session):
    s = mcp_session
    s.create_spacecraft("Sat1", 7000, 0.05, 28.5)
    s.create_propagator("Sat1")
    apo = s.propagate("Prop_Sat1", stop_apsis="apoapsis")
    period = 2 * math.pi * math.sqrt(7000**3 / EARTH_MU_KM3_S2)
    assert apo["duration_sec"] == pytest.approx(period / 2, abs=1e-2)
    assert apo["ta_deg"] == pytest.approx(180, abs=1e-6)
    node = s.propagate("Prop_Sat1", stop_quantity="latitude_deg", stop_value=0)
    assert node["duration_sec"] < period / 2
    values = s.get_parameters("Sat1", ["latitude_deg", "ta_deg", "radius_km@Moon", "epoch_utc"])
    assert abs(values["values"]["latitude_deg"]) < 1e-6
    assert values["values"]["ta_deg"] == pytest.approx(wrap(node["ta_deg"]), abs=1e-6)
    assert 3.5e5 < values["values"]["radius_km@Luna"] < 4.1e5
    assert values["values"]["epoch_utc"] == values["epoch"] == node["epoch"]
    back = s.propagate("Prop_Sat1", stop_epoch="01 Jan 2026 00:00:00.000", backward=True)
    assert back["epoch"] == "01 Jan 2026 00:00:00.000"
    assert back["duration_sec"] == pytest.approx(-(apo["duration_sec"] + node["duration_sec"]),
                                                 abs=1e-3)
    # The commands restart from epochs rounded to the ms (after the apsis and node stops): 1e-4 deg.
    assert back["ta_deg"] == pytest.approx(0, abs=1e-4) or back["ta_deg"] == pytest.approx(360, abs=1e-4)
    # A plane change, targeted on the inclination with a normal delta-v.
    plane = s.target_maneuver("Prop_Sat1", "inc_deg", 30.0, control="normal",
                              initial_guess_km_s=0.1)
    assert plane["converged"] and plane["inc_deg"] == pytest.approx(30.0, abs=1e-5)


def wrap(angle):
    return angle % 360.0


def test_tle_state_is_converted_by_gmat(mcp_session):
    res = mcp_session.create_spacecraft_from_tle("ISS", *TLE_ISS)
    assert res["norad_id"] == 25544 and res["epoch"] == "01 Jan 2026 12:00:00.000"
    assert res["inc_deg"] == pytest.approx(51.64, abs=0.1)   # TEME and J2000 differ slightly
    assert 6700 < res["sma_km"] < 6800


def _replay_sma(mission, tmp_path) -> dict:
    """Runs a spec on its own (no session, no history report)."""
    mr = run_mission(mission, tmp_path / "replay", backend="local")
    assert mr.run.ok, mr.run.log_tail
    return {name: f.sma_km for name, f in mr.results.final.items()}


def test_exported_script_is_the_script_that_ran(mcp_session, tmp_path):
    # The .script export is the reproducibility guarantee: it is the very
    # script of the runs, finite burns and targeting included.
    s = mcp_session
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

    exported = s.export_script(str(tmp_path / "mission.script"))
    text = (tmp_path / "mission.script").read_text(encoding="utf-8")
    assert text == compile_mission(s.mission()).script
    for block in ("Target ", "Vary ", "Achieve ", "BeginFiniteBurn ", "EndFiniteBurn "):
        assert block in text
    assert exported["spec_hash"] == compile_mission(s.mission()).spec_hash

    replay = _replay_sma(s.mission(), tmp_path)
    for sat in ("Sat1", "Sat2"):
        assert replay[sat] == pytest.approx(s.get_spacecraft_state(sat)["sma_km"], rel=1e-9)


def test_exported_full_force_model_replays(mcp_session, tmp_path):
    # Harmonics + drag need Earth as a primary body: the script used to be
    # rejected as soon as a third body was listed, and drag without harmonics
    # was refused by the API itself.
    s = mcp_session
    s.create_spacecraft("Low", 6778, 0.001, 97.5)
    s.create_propagator("Low", gravity_degree=20, third_bodies=["Luna", "Sun"],
                        enable_drag=True, enable_srp=True)
    s.create_spacecraft("Low2", 6778, 0.001, 97.5)
    s.create_propagator("Low2", enable_drag=True, atmosphere_model="JacchiaRoberts")
    mcp = {"Low": s.propagate("Prop_Low", 21600)["sma_km"],
           "Low2": s.propagate("Prop_Low2", 21600)["sma_km"]}
    replay = _replay_sma(s.mission(), tmp_path)
    for sat, sma in mcp.items():
        assert sma < 6778                      # drag does lower the orbit
        assert replay[sat] == pytest.approx(sma, rel=1e-9)


def test_lunar_orbit_through_the_session(mcp_session, tmp_path):
    # A 100 km circular lunar orbit with the LP165P field, driven tool by tool.
    s = mcp_session
    s.set_mission("Lunar", base_path=str(tmp_path), central_body="Luna")
    s.create_spacecraft("Orbiter", sma_km=1838.2, ecc=0.0, inc_deg=90)
    s.create_propagator("Orbiter", gravity_degree=20, gravity_file="LP165P",
                        third_bodies=["Earth", "Sun"])
    out = s.propagate("Prop_Orbiter", 3600)
    assert out["duration_sec"] == 3600
    assert out["sma_km"] == pytest.approx(1838.2, abs=15)   # osculating, mascons at degree 20
    history = s.get_history("Prop_Orbiter")
    altitudes = [h["altitude_km"] for h in history]
    assert 70 < min(altitudes) and max(altitudes) < 130      # ~100 km above the Moon
    # the same orbit seen from the Earth would be 1838.2 - 6378 below the surface
    assert s.get_parameters("Orbiter", ["radius_km", "radius_km@Earth"])["values"][
        "radius_km@Earth"] > 300000
    with pytest.raises(ValueError, match="only computed around the Earth"):
        s.get_ground_track("Prop_Orbiter")


def test_a_slow_run_is_joined_by_the_same_call(tmp_path):
    # A client that only waits a fraction of a second: the first call ends with
    # RunPending, GMAT goes on, and asking again returns the real result.
    from gmat_session import GmatSession, RunPending
    s = GmatSession(jobs_dir=str(tmp_path), wait_s=0.2)
    s.set_mission("Slow", base_path=str(tmp_path))
    s.create_spacecraft("Sat1", 7000, 0.001, 28.5)
    s.create_propagator("Sat1")
    out = None
    for _ in range(300):
        try:
            out = s.propagate("Prop_Sat1", 3600)
            break
        except RunPending:
            continue
    assert out is not None and out["duration_sec"] == 3600
    assert out["sma_km"] == pytest.approx(7000, abs=15)
    assert len(s.jobs()) == 1 or all(j["status"] != "running" for j in s.jobs())


def _whole_mission_final(s, tmp_path):
    """The final states of the session's mission, replayed from the start in one run."""
    import json
    from core.spec import load_mission
    job = tmp_path / f"whole{len(list(tmp_path.glob('whole*')))}"
    mr = run_mission(load_mission(json.loads(s.get_mission_spec())), job, backend="local")
    assert mr.run.ok, mr.run.log_tail
    return mr.results.final


def _assert_same_final(s, tmp_path, pos_tol_km, vel_tol_km_s=1e-6, name="Sat1"):
    whole = _whole_mission_final(s, tmp_path)[name]
    fast = s._current_final()[name]
    assert fast.epoch_utc == whole.epoch_utc
    assert fast.position_km == pytest.approx(whole.position_km, abs=pos_tol_km)
    assert fast.velocity_km_s == pytest.approx(whole.velocity_km_s, abs=vel_tol_km_s)
    assert fast.total_mass_kg == pytest.approx(whole.total_mass_kg, rel=1e-9)


def test_chained_commands_equal_the_whole_mission(mcp_session, tmp_path):
    # Each command runs alone from the previous final state; the result must be the
    # one of the whole mission replayed in one run.
    s = mcp_session
    s.set_mission("Chain", base_path=str(tmp_path))
    s.create_spacecraft("Sat1", 7000, 0.001, 28.5)
    s.create_thruster("Sat1", fuel_mass_kg=100)
    s.create_propagator("Sat1", gravity_degree=4, third_bodies=["Sun", "Luna"],
                        enable_srp=True)
    s.propagate("Prop_Sat1", 3600)
    s.propagate("Prop_Sat1", 7200)
    _assert_same_final(s, tmp_path, pos_tol_km=1e-4)             # whole seconds: exact
    s.apply_impulsive_burn("Prop_Sat1", 0.05)
    s.apply_finite_burn("Prop_Sat1", 30)
    s.propagate("Prop_Sat1", 3000)
    s.target_maneuver("Prop_Sat1", "apoapsis_radius_km", 8000)
    _assert_same_final(s, tmp_path, pos_tol_km=1e-4)
    s.propagate("Prop_Sat1", stop_apsis="periapsis")
    _assert_same_final(s, tmp_path, pos_tol_km=0.02)             # an event: epoch to the ms
    assert s.get_parameters("Sat1", ["radius_km"])["values"]["radius_km"] == pytest.approx(
        math.hypot(*s._current_final()["Sat1"].position_km), rel=1e-9)


def test_chained_lunar_commands_equal_the_whole_mission(mcp_session, tmp_path):
    s = mcp_session
    s.set_mission("ChainMoon", base_path=str(tmp_path), central_body="Luna")
    s.create_spacecraft("Sat1", 1843.2, 0.04, 90, aop_deg=270)
    s.create_propagator("Sat1", gravity_degree=20, gravity_file="LP165P",
                        third_bodies=["Earth", "Sun"])
    s.propagate("Prop_Sat1", 7200)
    s.propagate("Prop_Sat1", 7200)
    _assert_same_final(s, tmp_path, pos_tol_km=1e-4)


def test_stop_epoch_reaches_a_date_beyond_the_default_max_days(mcp_session, tmp_path):
    s = mcp_session
    s.set_mission("Epoch", base_path=str(tmp_path))
    s.create_spacecraft("Sat1", 7000, 0.001, 28.5)
    s.create_propagator("Sat1", step_size_sec=300)
    out = s.propagate("Prop_Sat1", stop_epoch="15 Mar 2026 00:00:00.000")   # 73 days
    assert out["epoch"] == "15 Mar 2026 00:00:00.000" and "warning" not in out
    assert out["duration_sec"] == pytest.approx(73 * 86400, abs=0.01)


def test_a_duration_horizon_with_an_event_is_not_cut_by_the_bound(mcp_session, tmp_path):
    # Benchmark trap: "60 days or until impact" used to stop at 30 days, the
    # default bound, with a warning in last position.
    s = mcp_session
    s.set_mission("Horizon", base_path=str(tmp_path))
    s.create_spacecraft("Sat1", 7000, 0.001, 28.5)
    s.create_propagator("Sat1", step_size_sec=300)
    out = s.propagate("Prop_Sat1", duration_sec=35 * 86400,
                      stop_quantity="periapsis_radius_km", stop_value=6400)   # never reached
    assert out["stop_met"] and out["stop_reason"] == "duration"
    assert out["duration_sec"] == pytest.approx(35 * 86400, abs=1)
    assert out["elapsed_total_sec"] == pytest.approx(35 * 86400, abs=1)
    cut = s.propagate("Prop_Sat1", stop_quantity="periapsis_radius_km", stop_value=6400,
                      max_days=1)
    assert cut["stop_met"] is False and cut["stop_reason"] == "max_days"
    assert cut["elapsed_total_sec"] == pytest.approx(36 * 86400, abs=1)


def test_plots_use_a_decimated_history_that_keeps_the_burns(mcp_session, tmp_path):
    s = mcp_session
    s.set_mission("Decimate", base_path=str(tmp_path))
    s.create_spacecraft("Sat1", 7000, 0.001, 28.5)
    s.create_propagator("Sat1", step_size_sec=10)
    s.propagate("Prop_Sat1", 3000)
    s.apply_impulsive_burn("Prop_Sat1", 0.01)
    s.propagate("Prop_Sat1", 3000)
    full = s.get_history("Prop_Sat1")
    few = s.get_history("Prop_Sat1", max_points=100)
    assert len(few) <= 110 and len(full) > 500
    assert few[0] == full[0] and few[-1] == full[-1]
    burn_t = s.propagators["Prop_Sat1"]["timeline"][1]["at_elapsed_sec"]
    assert max(p["elapsed_sec"] for p in few if p["elapsed_sec"] <= burn_t) == max(
        p["elapsed_sec"] for p in full if p["elapsed_sec"] <= burn_t)
