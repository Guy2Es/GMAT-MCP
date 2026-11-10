# tests/test_session.py
"""The MCP session builds a Mission Spec; runs go through a fake runner (no GMAT)."""
import json
import threading
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest

from core.compiler import compile_mission
from core.results import FinalState, MissionResults, ReportSeries
from core.runner import JobStatus
from core.spec import dump_mission
from gmat_session import GmatSession, RunPending


class FakeRunner:
    """Records the missions it is given; every spacecraft ends on the same orbit."""

    def __init__(self, status=JobStatus.OK):
        self.status = status
        self.missions = []

    def __call__(self, mission, job_dir, backend=None, timeout_s=None):
        self.missions.append(mission)
        ok = self.status == JobStatus.OK
        run = SimpleNamespace(ok=ok, status=self.status, reason=None if ok else "boom",
                              job_dir=job_dir, log_tail="line 1\nGMAT says no\n")
        # A one-row report "at the end" holds 1.0 in every column.
        reports = {o.name: ReportSeries(name=o.name, spacecraft=o.spacecraft, file=o.filename,
                                        columns={f: [1.0] for f in o.fields})
                   for o in mission.outputs if o.type == "report" and o.at == "end"}
        results = MissionResults(
            spec_hash="x", targets=[], reports=reports, ephemerides={}, warnings=[],
            final={sc.name: FinalState(
                spacecraft=sc.name, epoch_utc="01 Jan 2026 00:10:00.000",
                position_km=[7000.0, 0.0, 0.0], velocity_km_s=[0.0, 7.546, 0.0],
                sma_km=7000.0, ecc=0.0, inc_deg=0.0, raan_deg=0.0, aop_deg=0.0, ta_deg=0.0,
                total_mass_kg=850.0, fuel_kg={}) for sc in mission.spacecraft}) if ok else None
        return SimpleNamespace(run=run, results=results)


@pytest.fixture
def fake():
    return FakeRunner()


@pytest.fixture
def s(fake, tmp_path):
    return GmatSession(runner=fake, jobs_dir=str(tmp_path))


def spec(s) -> dict:
    return json.loads(s.get_mission_spec())


def test_tools_build_the_spec(s, fake):
    s.create_spacecraft("Sat1", 7000, 0.001, 28.5)
    s.create_propagator("Sat1", gravity_degree=4, third_bodies=["Moon"], enable_drag=True, cd=2.0)
    s.create_thruster("Sat1", fuel_mass_kg=50)
    assert fake.missions == []                    # nothing to run yet
    d = spec(s)
    sat = d["spacecraft"][0]
    assert sat["state"] == {"type": "keplerian", "sma_km": 7000, "ecc": 0.001, "inc_deg": 28.5}
    assert sat["cd"] == 2.0 and sat["tanks"] == [{"name": "Tank_Sat1", "fuel_mass_kg": 50}]
    assert d["force_models"][0] == {"name": "FM_Prop_Sat1", "gravity": {"degree": 4, "order": 4},
                                    "third_bodies": ["Luna"], "drag": {}}
    # The maximum step is the step size: the history is sampled that often.
    assert d["propagators"][0] == {"name": "Prop_Sat1", "force_model": "FM_Prop_Sat1",
                                   "max_step_s": 60.0}

    s.propagate("Prop_Sat1", 600)
    s.apply_impulsive_burn("Prop_Sat1", 0.1)
    assert spec(s)["sequence"] == [
        {"type": "propagate", "propagator": "Prop_Sat1", "spacecraft": ["Sat1"],
         "stop": {"type": "duration", "seconds": 600}},
        {"type": "impulsive_burn", "name": "Burn_Prop_Sat1_1", "spacecraft": "Sat1",
         "delta_v_km_s": [0.1, 0.0, 0.0]},
    ]
    # The runs add the history report; the session's own spec does not have it.
    assert [o.name for o in fake.missions[-1].outputs] == ["History_Sat1"]
    assert "outputs" not in spec(s)


def test_propagate_until_events(s, fake):
    s.create_spacecraft("Sat1", 7000, 0.001, 28.5)
    s.create_propagator("Sat1", integrator="RungeKutta89")
    s.propagate("Prop_Sat1", 600)
    res = s.propagate("Prop_Sat1", stop_quantity="latitude_deg", stop_value=0,
                      stop_apsis="apoapsis", max_days=2)
    s.propagate("Prop_Sat1", 300, backward=True)
    assert res["epoch"] == "01 Jan 2026 00:10:00.000" and res["duration_sec"] == 0
    d = spec(s)
    assert d["propagators"][0]["integrator"] == "RungeKutta89"
    assert d["sequence"][1:] == [
        {"type": "propagate", "propagator": "Prop_Sat1", "spacecraft": ["Sat1"],
         "stop": [{"type": "parameter", "quantity": "latitude_deg", "value": 0},
                  {"type": "apsis", "apsis": "apoapsis"}], "max_days": 2},
        {"type": "propagate", "propagator": "Prop_Sat1", "spacecraft": ["Sat1"],
         "stop": {"type": "duration", "seconds": 300}, "direction": "backward"},
    ]
    assert [t["duration_sec"] for t in s.propagators["Prop_Sat1"]["timeline"]] == [600, 0, -300]
    with pytest.raises(ValueError, match="stop condition"):
        s.propagate("Prop_Sat1")
    with pytest.raises(ValueError, match="Unknown quantity"):
        s.propagate("Prop_Sat1", stop_quantity="lat", stop_value=0)
    assert len(spec(s)["sequence"]) == 3


def test_get_parameters_adds_a_report_to_the_run_only(s, fake):
    s.create_spacecraft("Sat1", 7000, 0.001, 28.5)
    s.create_propagator("Sat1")
    s.propagate("Prop_Sat1", 600)
    res = s.get_parameters("Sat1", ["beta_angle_deg", "radius_km@Moon"])
    assert res == {"name": "Sat1", "epoch": "01 Jan 2026 00:10:00.000",
                   "values": {"beta_angle_deg": 1.0, "radius_km@Luna": 1.0}}
    query = fake.missions[-1].outputs[-1]
    assert query.name == "Query_Sat1" and query.at == "end"
    assert "outputs" not in spec(s)
    with pytest.raises(ValueError, match="Unknown quantity"):
        s.get_parameters("Sat1", ["nope"])


def test_invalid_input_leaves_the_session_unchanged(s):
    s.create_spacecraft("Sat1", 7000, 0.001, 28.5)
    with pytest.raises(ValueError, match="exceeds the maximum"):
        s.create_propagator("Sat1", gravity_degree=100)
    assert spec(s).get("propagators") is None and s.propagators == {}
    with pytest.raises(ValueError, match="already exists"):
        s.create_spacecraft("Sat1", 8000, 0.0, 0)
    with pytest.raises(ValueError):
        s.create_spacecraft("Bad name", 8000, 0.0, 0)
    assert s.list_spacecraft() == ["Sat1"]


def test_failed_run_keeps_nothing_and_shows_the_log(tmp_path):
    s = GmatSession(runner=FakeRunner(JobStatus.FAILED), jobs_dir=str(tmp_path))
    s.create_spacecraft("Sat1", 7000, 0.001, 28.5)
    s.create_propagator("Sat1")
    with pytest.raises(RuntimeError, match="GMAT run failed \\(boom\\)(.|\n)*GMAT says no"):
        s.propagate("Prop_Sat1", 600)
    assert spec(s).get("sequence") is None
    assert s.propagators["Prop_Sat1"]["timeline"] == []


def test_same_spec_runs_once(s, fake):
    s.create_spacecraft("Sat1", 7000, 0.001, 28.5)
    s.create_propagator("Sat1")
    s.propagate("Prop_Sat1", 600)
    s.get_spacecraft_state("Sat1")
    s.time_to_apsis("Prop_Sat1")
    assert len(fake.missions) == 2      # the empty mission, then the propagation: states are free
    s.get_report()
    s.get_report()
    assert len(fake.missions) == 3      # the whole mission once, for its history


def test_reset_clears_the_mission(s):
    s.create_spacecraft("Sat1", 7000, 0.001, 28.5)
    s.create_propagator("Sat1")
    assert s.reset()["spacecraft_cleared"] == 1
    with pytest.raises(ValueError, match="No spacecraft"):
        s.get_mission_spec()
    s.create_spacecraft("Sat1", 7000, 0.001, 28.5)   # the name is free again


def test_exports_are_the_compiled_mission(s, tmp_path):
    s.create_spacecraft("Sat1", 7000, 0.001, 28.5)
    s.create_propagator("Sat1")
    s.propagate("Prop_Sat1", 600)
    out = s.export_script(str(tmp_path / "m.script"))
    assert (tmp_path / "m.script").read_text(encoding="utf-8") == \
        compile_mission(s.mission()).script
    assert out["satellites_exported"] == ["Sat1"] and out["propagators_exported"] == ["Prop_Sat1"]
    assert s.get_mission_spec() == dump_mission(s.mission())
    s.export_python(str(tmp_path / "m.py"))
    py = (tmp_path / "m.py").read_text(encoding="utf-8")
    compile(py, "m.py", "exec")
    assert "LoadScript" in py and "Propagate Prop_Sat1(Sat1)" in py


def test_finite_burn_on_an_empty_tank_is_refused_before_running(s, fake):
    s.create_spacecraft("FB", 7000, 0.0, 28.5)
    s.create_propagator("FB")
    with pytest.raises(ValueError, match="create_thruster"):
        s.apply_finite_burn("Prop_FB", 10)
    assert fake.missions == []


# --- Central body ---------------------------------------------------------------------

def test_set_mission_can_pick_the_central_body(s, tmp_path):
    assert s.central_body == "Earth" and "central_body" not in spec_draft(s)
    info = s.set_mission("Orbit around the Moon", base_path=str(tmp_path), central_body="Moon")
    assert info["central_body"] == "Luna" and s.central_body == "Luna"
    s.create_spacecraft("LRO", 1843.2, 0.04, 90, aop_deg=270)
    d = spec(s)
    assert d["central_body"] == "Luna"
    assert d["spacecraft"][0]["state"]["sma_km"] == 1843.2


def test_central_body_cannot_change_once_the_mission_has_spacecraft(s, tmp_path):
    s.set_mission("M", base_path=str(tmp_path), central_body="Luna")
    with pytest.raises(ValueError, match="Unknown central body"):
        s.set_mission("M", base_path=str(tmp_path), central_body="Mars")
    s.create_spacecraft("Sat1", 1843.2, 0.04, 90)
    s.set_mission("M", base_path=str(tmp_path), central_body="Luna")   # same body: fine
    with pytest.raises(ValueError, match="reset_session"):
        s.set_mission("M", base_path=str(tmp_path), central_body="Earth")
    # reset keeps the central body, like the name; set_mission can then change it
    assert s.reset()["central_body"] == "Luna" and s.central_body == "Luna"
    s.set_mission("M", base_path=str(tmp_path), central_body="Earth")
    assert s.central_body == "Earth" and "central_body" not in spec_draft(s)


def test_gravity_file_defaults_to_the_central_bodys_model(s, tmp_path):
    s.create_spacecraft("Sat1", 7000, 0.001, 28.5)
    assert s.create_propagator("Sat1", gravity_degree=4)["force_model"]["gravity_file"] == "JGM3"
    s.reset()
    s.set_mission("M", base_path=str(tmp_path), central_body="Luna")
    s.create_spacecraft("Sat1", 1843.2, 0.04, 90)
    with pytest.raises(ValueError, match="gravity_file is required around Luna"):
        s.create_propagator("Sat1", gravity_degree=50, third_bodies=["Earth", "Sun"])
    assert s.propagators == {}
    made = s.create_propagator("Sat1", gravity_degree=50, gravity_file="GRGM900C",
                               third_bodies=["Earth", "Sun"])
    assert made["force_model"]["gravity_file"] == "GRGM900C"
    assert spec(s)["force_models"][0]["gravity"] == {"degree": 50, "order": 50,
                                                     "file": "GRGM900C"}
    with pytest.raises(ValueError, match="JGM3 model is not a Luna model"):
        s.create_propagator("Sat1", propagator_name="P2", gravity_degree=4, gravity_file="JGM3")
    assert [p["name"] for p in spec(s)["propagators"]] == ["Prop_Sat1"]   # nothing was kept


def test_orbital_elements_are_computed_with_the_central_bodys_mu(s, tmp_path):
    # The fake runner ends every spacecraft at 7000 km, 7.546 km/s: a circular
    # orbit around the Earth, an escape trajectory around the Moon.
    s.create_spacecraft("Sat1", 7000, 0.001, 28.5)
    s.create_propagator("Sat1")
    assert s.propagate("Prop_Sat1", 600)["sma_km"] == pytest.approx(7000, rel=1e-3)
    s.reset()
    s.set_mission("M", base_path=str(tmp_path), central_body="Luna")
    s.create_spacecraft("Sat1", 1843.2, 0.04, 90)
    s.create_propagator("Sat1")
    out = s.propagate("Prop_Sat1", 600)
    assert out["sma_km"] < 0 and out["ecc"] > 1


def test_ground_track_is_for_the_earth_only(s, tmp_path):
    s.set_mission("M", base_path=str(tmp_path), central_body="Luna")
    s.create_spacecraft("Sat1", 1843.2, 0.04, 90)
    s.create_propagator("Sat1")
    with pytest.raises(ValueError, match="only computed around the Earth"):
        s.get_ground_track("Prop_Sat1")


def spec_draft(s) -> dict:
    return s._draft


# --- Long runs and the saved session ----------------------------------------------------

class SlowRunner(FakeRunner):
    """Like FakeRunner, but blocks until released: a run longer than the client waits."""

    def __init__(self, status=JobStatus.OK):
        super().__init__(status)
        self.release = threading.Event()

    def __call__(self, *args, **kwargs):
        self.release.wait(10)
        return super().__call__(*args, **kwargs)


def primed(runner, s):
    """The first run of a mission (its states) is done: the next ones are the slow ones."""
    runner.release.set()
    s.get_spacecraft_state("Sat1")
    runner.release.clear()


def slow_session(tmp_path, status=JobStatus.OK, **kwargs):
    runner = SlowRunner(status)
    return runner, GmatSession(runner=runner, jobs_dir=str(tmp_path), wait_s=0.2, **kwargs)


def test_a_long_run_goes_on_in_the_background_and_the_same_call_joins_it(tmp_path):
    runner, s = slow_session(tmp_path)
    s.create_spacecraft("Sat1", 7000, 0.001, 28.5)
    s.create_propagator("Sat1")
    primed(runner, s)
    with pytest.raises(RunPending, match="Repeat exactly the same call"):
        s.propagate("Prop_Sat1", 600)
    assert s.jobs()[0]["status"] == "running"
    with pytest.raises(RunPending):                      # asked again too early: same run
        s.propagate("Prop_Sat1", 600)
    assert s.propagators["Prop_Sat1"]["total_propagated_sec"] == 0   # nothing adopted yet
    runner.release.set()
    out = s.propagate("Prop_Sat1", 600)
    assert out["duration_sec"] == 600
    assert len(runner.missions) == 2                     # the priming, then one run for three calls
    assert [j["status"] for j in s.jobs()][0] == "done"


def test_a_run_finished_while_nobody_waited_is_cached(tmp_path):
    runner, s = slow_session(tmp_path)
    s.create_spacecraft("Sat1", 7000, 0.001, 28.5)
    s.create_propagator("Sat1")
    primed(runner, s)
    with pytest.raises(RunPending):
        s.propagate("Prop_Sat1", 600)
    runner.release.set()
    s._pool.shutdown(wait=True)                          # the run ends, unobserved
    s.propagate("Prop_Sat1", 600)
    assert len(runner.missions) == 2


def test_a_failed_run_is_reported_once_then_run_again(tmp_path):
    runner, s = slow_session(tmp_path, status=JobStatus.FAILED)
    s.create_spacecraft("Sat1", 7000, 0.001, 28.5)
    s.create_propagator("Sat1")
    with pytest.raises(RunPending):
        s.propagate("Prop_Sat1", 600)
    runner.release.set()
    s._pool.shutdown(wait=True)
    s._pool = ThreadPoolExecutor(max_workers=1)
    with pytest.raises(RuntimeError, match="GMAT run failed"):    # the failure of the first run
        s.propagate("Prop_Sat1", 600)
    assert [j["status"] for j in s.jobs()] == ["failed"]
    with pytest.raises(RuntimeError, match="GMAT run failed"):    # a new run, a new failure
        s.propagate("Prop_Sat1", 600)
    assert len(runner.missions) == 2


def test_the_run_gets_the_worker_timeout(tmp_path):
    seen = {}

    def runner(mission, job_dir, backend=None, timeout_s=None):
        seen["timeout_s"] = timeout_s
        return FakeRunner()(mission, job_dir)
    s = GmatSession(runner=runner, jobs_dir=str(tmp_path))
    s.create_spacecraft("Sat1", 7000, 0.001, 28.5)
    s.get_spacecraft_state("Sat1")
    assert seen["timeout_s"] == 900


def test_the_session_survives_a_restart(fake, tmp_path):
    state = str(tmp_path / "state" / "session.json")
    s1 = GmatSession(runner=fake, jobs_dir=str(tmp_path), state_file=state)
    s1.set_mission("LRO", base_path=str(tmp_path), central_body="Luna")
    s1.create_spacecraft("LRO1", 1843.2, 0.04, 90, aop_deg=270)
    s1.create_propagator("LRO1", gravity_degree=20, gravity_file="LP165P",
                         third_bodies=["Earth", "Sun"])
    s1.propagate("Prop_LRO1", 600)

    s2 = GmatSession(runner=fake, jobs_dir=str(tmp_path), state_file=state)   # new process
    assert s2.restored and s2.mission_name == "LRO" and s2.central_body == "Luna"
    assert s2.list_spacecraft() == ["LRO1"]
    assert spec(s2) == spec(s1)
    assert s2.propagators["Prop_LRO1"]["total_propagated_sec"] == 600
    s2.propagate("Prop_LRO1", 600)                       # and it keeps going
    assert s2.propagators["Prop_LRO1"]["total_propagated_sec"] == 1200


def test_a_reset_is_saved_and_a_broken_state_file_is_ignored(fake, tmp_path):
    state = tmp_path / "session.json"
    s1 = GmatSession(runner=fake, jobs_dir=str(tmp_path), state_file=str(state))
    s1.create_spacecraft("Sat1", 7000, 0.001, 28.5)
    s1.reset()
    assert GmatSession(runner=fake, state_file=str(state)).list_spacecraft() == []
    state.write_text("{ not json", encoding="utf-8")
    s3 = GmatSession(runner=fake, state_file=str(state))
    assert not s3.restored and s3.list_spacecraft() == []


def test_an_unsaved_session_is_not_restored(fake, tmp_path):
    s = GmatSession(runner=fake, jobs_dir=str(tmp_path))
    s.create_spacecraft("Sat1", 7000, 0.001, 28.5)
    assert not s.restored and not list(tmp_path.glob("*.json"))


# --- Fast path: only the new command runs ----------------------------------------------

class ChainRunner(FakeRunner):
    """Every run ends where it was told to, or 100 km further along x than where it began."""

    def __call__(self, mission, job_dir, backend=None, timeout_s=None):
        out = super().__call__(mission, job_dir)
        for sc in mission.spacecraft:
            f = out.results.final[sc.name]
            x0 = sc.state.position_km[0] if sc.state.type == "cartesian" else 7000.0
            moved = x0 + 100.0 * len([c for c in mission.sequence if c.type == "propagate"])
            tanks = {t.name: t.fuel_mass_kg for t in sc.tanks}
            out.results.final[sc.name] = f.model_copy(update={
                "position_km": [moved, 0.0, 0.0], "fuel_kg": tanks,
                "total_mass_kg": sc.dry_mass_kg + sum(tanks.values()),
                "epoch_utc": f"01 Jan 2026 00:{len(self.missions) % 60:02d}:00.000"})
        return out


@pytest.fixture
def chain(tmp_path):
    runner = ChainRunner()
    return runner, GmatSession(runner=runner, jobs_dir=str(tmp_path))


def test_a_command_runs_alone_from_the_final_state(chain):
    runner, s = chain
    s.create_spacecraft("Sat1", 7000, 0.001, 28.5)
    s.create_thruster("Sat1", fuel_mass_kg=50)
    s.create_propagator("Sat1")
    s.propagate("Prop_Sat1", 600)
    s.propagate("Prop_Sat1", 600)
    last = runner.missions[-1]
    assert [c.type for c in last.sequence] == ["propagate"]        # one command, not two
    sat = last.spacecraft[0]
    assert sat.state.type == "cartesian"
    assert sat.state.position_km == [7100.0, 0.0, 0.0]            # where the first one ended
    assert sat.dry_mass_kg == pytest.approx(850.0) and sat.tanks[0].fuel_mass_kg == 50
    assert sat.epoch == "01 Jan 2026 00:02:00.000"               # the epoch it ended
    # ... while the exported mission is the whole one
    assert [c["type"] for c in spec(s)["sequence"]] == ["propagate", "propagate"]


def test_the_history_needs_the_whole_mission(chain):
    runner, s = chain
    s.create_spacecraft("Sat1", 7000, 0.001, 28.5)
    s.create_propagator("Sat1")
    s.propagate("Prop_Sat1", 600)
    s.propagate("Prop_Sat1", 600)
    n = len(runner.missions)
    s.get_report()
    whole = runner.missions[-1]
    assert len(runner.missions) == n + 1
    assert [c.type for c in whole.sequence] == ["propagate", "propagate"]
    assert whole.spacecraft[0].state.type == "keplerian"            # from the initial state


def test_an_empty_tank_or_elapsed_time_falls_back_to_the_whole_mission(chain):
    runner, s = chain
    s.create_spacecraft("Sat1", 7000, 0.001, 28.5)
    s.create_propagator("Sat1")
    s.propagate("Prop_Sat1", 600)
    s.propagate("Prop_Sat1", stop_quantity="elapsed_s", stop_value=5000)
    assert [c.type for c in runner.missions[-1].sequence] == ["propagate", "propagate"]
    assert runner.missions[-1].spacecraft[0].state.type == "keplerian"


def test_the_final_states_survive_a_restart(chain, tmp_path):
    runner, s = chain
    state = str(tmp_path / "session.json")
    s1 = GmatSession(runner=runner, jobs_dir=str(tmp_path), state_file=state)
    s1.create_spacecraft("Sat1", 7000, 0.001, 28.5)
    s1.create_propagator("Sat1")
    s1.propagate("Prop_Sat1", 600)
    n = len(runner.missions)
    s2 = GmatSession(runner=runner, jobs_dir=str(tmp_path), state_file=state)
    s2.get_spacecraft_state("Sat1")                    # no run: the states were saved
    s2.propagate("Prop_Sat1", 600)
    assert len(runner.missions) == n + 1
    assert [c.type for c in runner.missions[-1].sequence] == ["propagate"]


def test_stop_epoch_is_not_cut_by_the_default_max_days(chain):
    runner, s = chain
    s.create_spacecraft("Sat1", 7000, 0.001, 28.5)
    s.create_propagator("Sat1")
    s.propagate("Prop_Sat1", stop_epoch="01 Mar 2026 00:00:00.000")      # 59 days away
    cmd = runner.missions[-1].sequence[0]
    assert cmd.max_days == pytest.approx(60, abs=0.01)
    with pytest.raises(ValueError, match="not after"):
        s.propagate("Prop_Sat1", stop_epoch="01 Jan 2020 00:00:00.000")
    with pytest.raises(ValueError, match="not before"):
        s.propagate("Prop_Sat1", stop_epoch="01 Jan 2030 00:00:00.000", backward=True)


def test_a_propagation_cut_by_max_days_says_so(chain):
    runner, s = chain
    s.create_spacecraft("Sat1", 7000, 0.001, 28.5)
    s.create_propagator("Sat1")
    s.propagate("Prop_Sat1", 600)
    # the fake run ends 60 s after the start: pretend the guard was one minute
    out = s.propagate("Prop_Sat1", stop_apsis="periapsis", max_days=60 / 86400)
    assert out["stop_met"] is False and out["stop_reason"] == "max_days"
    assert list(out)[:2] == ["stop_met", "stop_reason"]          # read first, not last
    assert "NOT MET" in out["warning"] and "max_days" in out["warning"]
    assert out["elapsed_total_sec"] == pytest.approx(600 + out["duration_sec"])
    met = s.propagate("Prop_Sat1", stop_apsis="periapsis", max_days=30)
    assert met["stop_met"] and met["stop_reason"] == "stop_apsis" and "warning" not in met


# --- Traps found by the benchmark replay ------------------------------------------------

def test_a_duration_with_an_event_is_the_horizon_not_the_default_bound(chain):
    runner, s = chain
    s.create_spacecraft("Sat1", 7000, 0.001, 28.5)
    s.create_propagator("Sat1")
    out = s.propagate("Prop_Sat1", duration_sec=60 * 86400,
                      stop_quantity="periapsis_radius_km", stop_value=6500)
    assert runner.missions[-1].sequence[0].max_days == pytest.approx(61)
    assert out["stop_met"] and out["stop_reason"] == "stop_quantity"
    s.propagate("Prop_Sat1", stop_apsis="apoapsis")
    assert runner.missions[-1].sequence[0].max_days == 60     # the default bound


def test_the_answer_says_the_total_time_flown(s):
    s.create_spacecraft("Sat1", 7000, 0.001, 28.5, epoch="01 Jan 2026 00:00:00.000")
    s.create_propagator("Sat1")
    s.propagate("Prop_Sat1", 600)
    out = s.propagate("Prop_Sat1", 900)
    assert out["duration_sec"] == 900 and out["elapsed_total_sec"] == 1500
    assert out["initial_epoch"] == "01 Jan 2026 00:00:00.000"
    assert out["stop_met"] and out["stop_reason"] == "duration"


def test_a_spacecraft_name_stands_for_its_only_propagator(s):
    s.create_spacecraft("Sat1", 7000, 0.001, 28.5)
    s.create_propagator("Sat1")
    assert s.propagate("Sat1", 600)["propagator_name"] == "Prop_Sat1"
    assert s.time_to_apsis("Sat1")["propagator_name"] == "Prop_Sat1"
    with pytest.raises(ValueError, match="Did you mean 'Prop_Sat1'"):
        s.propagate("Prop_Sat", 600)
    s.create_propagator("Sat1", propagator_name="Fine")
    with pytest.raises(ValueError, match="several propagators: Prop_Sat1, Fine"):
        s.propagate("Sat1", 600)


def test_the_same_creation_twice_is_reused(s):
    s.create_spacecraft("Sat1", 7000, 0.001, 28.5)
    s.create_propagator("Sat1", gravity_degree=4)
    s.propagate("Prop_Sat1", 600)
    again = s.create_spacecraft("Sat1", 7000, 0.001, 28.5)
    assert again["reused"] and again["sma_km"] == 7000
    prop = s.create_propagator("Sat1", gravity_degree=4)
    assert prop["reused"] and prop["propagator_name"] == "Prop_Sat1"
    assert len(spec(s)["sequence"]) == 1                     # nothing was undone
    with pytest.raises(ValueError, match="replace=True"):
        s.create_propagator("Sat1", gravity_degree=8)
    with pytest.raises(ValueError, match="replace=True"):
        s.create_spacecraft("Sat1", 8000, 0.0, 0)


def test_replace_starts_the_spacecraft_again(s):
    s.create_spacecraft("Sat1", 7000, 0.001, 28.5)
    s.create_spacecraft("Sat2", 8000, 0.0, 50)
    s.create_propagator("Sat1")
    s.create_propagator("Sat2")
    s.propagate("Prop_Sat1", 600)
    s.apply_impulsive_burn("Prop_Sat1", 0.1)
    s.propagate("Prop_Sat2", 600)

    out = s.create_propagator("Sat1", gravity_degree=8, replace=True)
    assert out["replaced"] and out["commands_removed"] == 2
    assert spec(s)["force_models"][-1]["gravity"]["degree"] == 8
    assert [c["propagator"] for c in spec(s)["sequence"]] == ["Prop_Sat2"]   # Sat2 untouched
    assert s.propagators["Prop_Sat1"]["total_propagated_sec"] == 0
    s.propagate("Prop_Sat1", 600)
    assert s.apply_impulsive_burn("Prop_Sat1", 0.1)["burn_name"] == "Burn_Prop_Sat1_1"

    out = s.create_spacecraft("Sat1", 7100, 0.0, 28.5, replace=True)
    assert out["replaced"] and out["propagators_removed"] == ["Prop_Sat1"]
    assert out["commands_removed"] == 2
    assert "Prop_Sat1" not in s.propagators and s.list_spacecraft() == ["Sat2", "Sat1"]
    assert [p["name"] for p in spec(s)["propagators"]] == ["Prop_Sat2"]
    s.create_propagator("Sat1")                               # the name is free again
    assert "replaced" not in s.create_spacecraft("Sat3", 7000, 0.0, 0, replace=True)


def test_the_epoch_is_a_quantity_too(s):
    s.create_spacecraft("Sat1", 7000, 0.001, 28.5)
    res = s.get_parameters("Sat1", ["epoch", "sma_km"])
    assert set(res["values"]) == {"epoch_utc", "sma_km"}


def test_an_unwritable_base_path_falls_back_to_the_default_folder(s, tmp_path, monkeypatch):
    import gmat_session
    monkeypatch.setattr(gmat_session, "PROJECT_DIR", str(tmp_path / "project"))
    blocker = tmp_path / "a_file"
    blocker.write_text("not a folder", encoding="utf-8")
    out = s.set_mission("M", base_path=str(blocker))
    assert out["output_dir"] == str(tmp_path / "project" / "output" / "M")
    assert "cannot be used" in out["warning"]
    assert "warning" not in s.set_mission("M", base_path=str(tmp_path))


def test_a_long_run_answers_running_through_the_tools(tmp_path):
    from tools.running import answers_while_running
    runner, s = slow_session(tmp_path)
    s.create_spacecraft("Sat1", 7000, 0.001, 28.5)
    s.create_propagator("Sat1")
    primed(runner, s)
    propagate = answers_while_running(s.propagate)
    out = propagate("Prop_Sat1", 600)
    assert out["status"] == "running" and out["retry_same_call"] is True
    assert "Not an error" in out["message"] and out["job_id"]
    runner.release.set()
    assert propagate("Prop_Sat1", 600)["duration_sec"] == 600
