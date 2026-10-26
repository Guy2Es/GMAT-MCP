# core/runner/run.py
"""
Runs a GMAT script in an isolated worker process and says how it went:

  ok       the script loaded and ran to the end;
  failed   GMAT refused the script or stopped on an error (see log_tail);
  timeout  killed after timeout_s;
  crashed  the process died (segfault, abort, out of memory...).

Whatever happens to the worker, the caller is not touched.
"""
import json
import os
import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Optional

from core.compiler import CompiledMission, compile_mission
from core.results import MissionResults, load_results
from core.spec import Mission, dump_mission, load_mission
from .backends import get_backend

SCRIPT_FILE = "mission.script"
LOG_LINES = 40


class JobStatus(str, Enum):
    OK = "ok"
    FAILED = "failed"
    TIMEOUT = "timeout"
    CRASHED = "crashed"


@dataclass
class RunResult:
    status: JobStatus
    reason: Optional[str]
    returncode: int
    duration_s: float
    backend: str
    job_dir: str
    limits_enforced: dict = field(default_factory=dict)
    log_tail: str = ""
    worker: Optional[dict] = None   # result.json, None when the worker died

    @property
    def ok(self) -> bool:
        return self.status == JobStatus.OK


@dataclass
class MissionRun:
    compiled: CompiledMission
    run: RunResult
    results: Optional[MissionResults]   # only when run.ok


def _prepare(job_dir) -> str:
    job_dir = os.path.abspath(job_dir)
    os.makedirs(job_dir, exist_ok=True)
    if os.listdir(job_dir):
        raise ValueError(f"Job folder is not empty: {job_dir}")
    return job_dir


def _write(job_dir: str, name: str, text: str):
    with open(os.path.join(job_dir, name), "w", encoding="utf-8", newline="\n") as f:
        f.write(text)


def _tail(job_dir: str) -> str:
    for name in ("GmatLog.txt", "stderr.txt"):
        path = os.path.join(job_dir, name)
        if os.path.exists(path) and os.path.getsize(path):
            with open(path, encoding="utf-8", errors="replace") as f:
                return "".join(f.readlines()[-LOG_LINES:])
    return ""


def _crash_reason(code: int, backend: str) -> str:
    if code < 0:
        return f"signal {-code}"
    if backend == "docker" and code > 128:   # the container's shell convention
        return f"signal {code - 128}"
    if code >= 0xC0000000:                    # Windows NTSTATUS, e.g. 0xC0000005
        return f"exit 0x{code:08X}"
    return f"exit {code}"


def _classify(exit, worker, backend: str, timeout_s):
    if exit.timed_out:
        return JobStatus.TIMEOUT, f"killed after {timeout_s} s"
    if exit.oom_killed:
        return JobStatus.CRASHED, "oom"
    if worker is None:
        return JobStatus.CRASHED, _crash_reason(exit.returncode, backend)
    if not worker.get("loaded"):
        return JobStatus.FAILED, worker.get("error") or "GMAT could not load the script"
    if not worker.get("ran"):
        return JobStatus.FAILED, "GMAT stopped during the run"
    return JobStatus.OK, None


def _execute(job_dir: str, backend, timeout_s, mem_mb, fault) -> RunResult:
    t0 = time.perf_counter()
    exit = backend.run(job_dir, timeout_s, mem_mb, fault)
    duration = round(time.perf_counter() - t0, 3)
    worker = None
    path = os.path.join(job_dir, "result.json")
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            worker = json.load(f)
    status, reason = _classify(exit, worker, backend.name, timeout_s)
    return RunResult(status, reason, exit.returncode, duration, backend.name, job_dir,
                     exit.limits_enforced, _tail(job_dir), worker)


def run_script(script: str, job_dir, *, backend=None, timeout_s: float = 600,
               mem_mb: int = 2048, fault=None) -> RunResult:
    """
    Runs a script in a new, empty job folder. The script's output paths must
    point into it: compile with output_dir=backend.output_dir(job_dir).
    `fault` is for tests (see worker.py).
    """
    backend = get_backend(backend) if backend is None or isinstance(backend, str) else backend
    job_dir = _prepare(job_dir)
    _write(job_dir, SCRIPT_FILE, script)
    return _execute(job_dir, backend, timeout_s, mem_mb, fault)


def run_mission(mission, job_dir, *, backend=None, timeout_s: float = 600,
                mem_mb: int = 2048, fault=None) -> MissionRun:
    """
    Validates (a Mission, a dict or JSON text), compiles for the backend,
    runs and, on success, reads the results. The job folder keeps the spec,
    the script and the manifest next to what GMAT wrote.
    """
    m = mission if isinstance(mission, Mission) else load_mission(mission)
    backend = get_backend(backend) if backend is None or isinstance(backend, str) else backend
    job_dir = _prepare(job_dir)
    compiled = compile_mission(m, output_dir=backend.output_dir(job_dir))
    _write(job_dir, "spec.json", dump_mission(m))
    _write(job_dir, "manifest.json", json.dumps(compiled.manifest, indent=2))
    _write(job_dir, SCRIPT_FILE, compiled.script)
    run = _execute(job_dir, backend, timeout_s, mem_mb, fault)
    results = load_results(job_dir, compiled.manifest, compiled.warnings) if run.ok else None
    return MissionRun(compiled, run, results)
