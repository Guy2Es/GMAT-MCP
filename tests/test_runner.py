# tests/test_runner.py
"""The isolated runner: statuses, limits, and local / Docker parity."""
import json
import math
import os
import shutil
import subprocess
import sys

import pytest

from core.astro import EARTH_MU_KM3_S2
from core.compiler.__main__ import EXAMPLES_DIR
from core.runner import DockerBackend, JobStatus, run_mission, run_script

EXAMPLES = sorted(f[:-5] for f in os.listdir(EXAMPLES_DIR) if f.endswith(".json"))


def example(name: str) -> dict:
    with open(os.path.join(EXAMPLES_DIR, f"{name}.json"), encoding="utf-8") as f:
        return json.load(f)


SIMPLE = {
    "name": "Simple",
    "spacecraft": [{"name": "S", "state": {"type": "keplerian", "sma_km": 7000, "ecc": 0.001,
                                           "inc_deg": 28.5}}],
    "force_models": [{"name": "FM"}],
    "propagators": [{"name": "P", "force_model": "FM"}],
    "sequence": [{"type": "propagate", "propagator": "P", "spacecraft": ["S"],
                  "stop": {"type": "duration", "seconds": 600}}],
}


def test_non_empty_job_folder_is_refused(tmp_path):
    (tmp_path / "old.txt").write_text("x")
    with pytest.raises(ValueError, match="not empty"):
        run_mission(SIMPLE, tmp_path)


# --- Local backend ---------------------------------------------------------------

@pytest.mark.gmat
@pytest.mark.parametrize("name", EXAMPLES)
def test_examples_run_and_give_results(tmp_path, name):
    job = run_mission(example(name), tmp_path / "job")
    assert job.run.ok, job.run.log_tail
    assert job.run.worker["gmat_version"].startswith("R")
    assert list(job.results.final) == [sc["name"] for sc in example(name)["spacecraft"]]
    for f in ("spec.json", "manifest.json", "mission.script", "GmatLog.txt"):
        assert (tmp_path / "job" / f).exists()


@pytest.mark.gmat
def test_hohmann_results(tmp_path):
    job = run_mission(example("hohmann_leo_geo_target"), tmp_path)
    transfer, circularize = job.results.targets
    r1, r2, mu = 6778.137, 42164.0, EARTH_MU_KM3_S2
    at = (r1 + r2) / 2
    assert transfer.controls["TOI.1"] == pytest.approx(
        math.sqrt(mu * (2 / r1 - 1 / at)) - math.sqrt(mu / r1), abs=1e-6)
    assert circularize.controls["GOI.1"] == pytest.approx(
        math.sqrt(mu / r2) - math.sqrt(mu * (2 / r2 - 1 / at)), abs=1e-6)
    assert transfer.converged and circularize.converged and job.results.warnings == []


@pytest.mark.gmat
def test_invalid_script_fails_with_the_gmat_log(tmp_path):
    res = run_script("Create Spacecraft S;\nBeginMissionSequence;\nPropagate Nope(S);\n",
                     tmp_path)
    assert res.status == JobStatus.FAILED and "load" in res.reason
    assert "Nope" in res.log_tail


@pytest.mark.gmat
def test_bad_gmat_install_is_a_failure(tmp_path, monkeypatch):
    monkeypatch.setenv("GMAT_INSTALL", str(tmp_path / "no_gmat"))
    res = run_script("BeginMissionSequence;\n", tmp_path / "job")
    assert res.status == JobStatus.FAILED and "setup failed" in res.reason


@pytest.mark.gmat
@pytest.mark.skipif(sys.platform != "win32", reason="OS only matters on Windows")
def test_run_without_the_os_variable(tmp_path, monkeypatch):
    # MCP clients start the server with a reduced environment that drops OS.
    monkeypatch.delenv("OS", raising=False)
    job = run_mission(SIMPLE, tmp_path)
    assert job.run.ok, job.run.log_tail
    assert job.results.final["S"].sma_km > 6378


@pytest.mark.gmat
def test_hang_is_killed_by_the_timeout(tmp_path):
    res = run_mission(SIMPLE, tmp_path, timeout_s=5, fault="hang")
    assert res.run.status == JobStatus.TIMEOUT and res.results is None
    assert res.run.duration_s < 10


@pytest.mark.gmat
def test_crash_only_affects_its_job(tmp_path):
    crashed = run_mission(SIMPLE, tmp_path / "a", fault="abort")
    assert crashed.run.status == JobStatus.CRASHED and crashed.run.worker is None
    assert crashed.run.reason.startswith(("exit", "signal"))
    after = run_mission(SIMPLE, tmp_path / "b")
    assert after.run.ok and after.results.final["S"].sma_km > 6378


@pytest.mark.gmat
def test_unreachable_target_runs_but_is_not_converged(tmp_path):
    spec = dict(SIMPLE, sequence=[{
        "type": "target", "max_iterations": 5,
        "body": [{"type": "impulsive_burn", "name": "B1", "spacecraft": "S",
                  "delta_v_km_s": [0, 0, 0]},
                 {"type": "propagate", "propagator": "P", "spacecraft": ["S"],
                  "stop": {"type": "apsis", "apsis": "apoapsis"}}],
        # 1 m/s at most cannot raise the apoapsis by 2000 km.
        "vary": [{"burn": "B1", "initial_km_s": 0, "lower_km_s": 0, "upper_km_s": 0.001}],
        "achieve": [{"spacecraft": "S", "quantity": "apoapsis_radius_km", "value": 9000}],
    }])
    job = run_mission(spec, tmp_path)
    assert job.run.ok, job.run.log_tail
    (target,) = job.results.targets
    assert not target.converged and target.controls["B1.1"] <= 0.001 + 1e-12
    assert any("did not converge" in w for w in job.results.warnings)


# --- Docker backend ---------------------------------------------------------------

def _docker_image_ready() -> bool:
    if not shutil.which("docker"):
        return False
    probe = subprocess.run(["docker", "image", "inspect", DockerBackend().image],
                           capture_output=True)
    return probe.returncode == 0


docker = pytest.mark.skipif(not _docker_image_ready(), reason="docker or the worker image missing")


@pytest.mark.docker
@docker
@pytest.mark.parametrize("name", ["two_sats_finite_burns", "hohmann_leo_geo_target",
                                  "sso_events_and_parameters"])
def test_docker_matches_local(tmp_path, name):
    local = run_mission(example(name), tmp_path / "local", backend="local")
    box = run_mission(example(name), tmp_path / "docker", backend="docker")
    assert local.run.ok and box.run.ok, box.run.log_tail
    assert box.run.limits_enforced == {"timeout": True, "memory": True}
    for sc, a in local.results.final.items():
        b = box.results.final[sc]
        # Relative to the vector norm: Sat2 drifts ~5 mm along track after its
        # finite burn (6.5e-10), a component alone can look worse.
        for k in ("position_km", "velocity_km_s"):
            u, v = getattr(a, k), getattr(b, k)
            assert math.dist(u, v) <= 1e-9 * math.hypot(*u)
        assert b.sma_km == pytest.approx(a.sma_km, rel=1e-9)
        assert b.fuel_kg == pytest.approx(a.fuel_kg, rel=1e-9, abs=1e-9)
    for a, b in zip(local.results.targets, box.results.targets):
        assert b.controls == pytest.approx(a.controls, rel=1e-9)


def _containers() -> str:
    return subprocess.run(["docker", "ps", "-a", "--filter", "name=gmcp-", "-q"],
                          capture_output=True, text=True).stdout.strip()


@pytest.mark.docker
@docker
def test_docker_memory_limit_kills_the_job(tmp_path):
    job = run_mission(SIMPLE, tmp_path, backend="docker", mem_mb=256, fault="alloc")
    assert job.run.status == JobStatus.CRASHED and job.run.reason == "oom"
    assert _containers() == ""


@pytest.mark.docker
@docker
def test_docker_timeout_removes_the_container(tmp_path):
    job = run_mission(SIMPLE, tmp_path, backend="docker", timeout_s=8, fault="hang")
    assert job.run.status == JobStatus.TIMEOUT
    assert _containers() == ""
