# tests/test_session.py
"""The MCP session builds a Mission Spec; runs go through a fake runner (no GMAT)."""
import json
from types import SimpleNamespace

import pytest

from core.compiler import compile_mission
from core.results import FinalState, MissionResults, ReportSeries
from core.runner import JobStatus
from core.spec import dump_mission
from gmat_session import GmatSession


class FakeRunner:
    """Records the missions it is given; every spacecraft ends on the same orbit."""

    def __init__(self, status=JobStatus.OK):
        self.status = status
        self.missions = []

    def __call__(self, mission, job_dir, backend=None):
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
    s.get_report()
    s.time_to_apsis("Prop_Sat1")
    assert len(fake.missions) == 1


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
