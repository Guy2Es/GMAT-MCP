# core/runner/worker.py
"""
Child process of the runner: runs <job_dir>/mission.script once and writes
<job_dir>/result.json. Standard library only, no import of `core`: the
Docker image runs this file as is.

    python worker.py <job_dir>

GMAT is loaded from $GMAT_INSTALL (the Docker image sets it); without it,
from the local load_gmat.py of a development checkout (on PYTHONPATH).
A missing result.json means the process died: the runner reports a crash.

GMCP_WORKER_FAULT=abort|hang|alloc simulates a crash, a hang or a memory
blow-up, so that the runner can be tested without a real GMAT bug.
"""
import json
import os
import sys
import time


def load_gmat():
    install = os.environ.get("GMAT_INSTALL")
    if not install:
        from load_gmat import gmat
        return gmat
    gmat_bin = os.path.join(install, "bin")
    startup = os.path.join(gmat_bin, "api_startup_file.txt")
    if not os.path.exists(startup):
        raise ImportError(f"GMAT API startup file not found: {startup}")
    sys.path.insert(1, gmat_bin)
    import gmatpy as gmat
    gmat.Setup(startup)
    return gmat


def fault(kind: str):
    if kind == "abort":
        os.abort()
    elif kind == "hang":
        while True:
            time.sleep(1)
    elif kind == "alloc":
        hog = []
        while True:
            hog.append(bytearray(64 * 1024 * 1024))
            hog[-1][::4096] = b"x" * len(hog[-1][::4096])   # touch the pages


def write_result(job_dir: str, result: dict):
    tmp = os.path.join(job_dir, "result.json.tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(result, f)
    os.replace(tmp, os.path.join(job_dir, "result.json"))


def main(job_dir: str):
    job_dir = os.path.abspath(job_dir)
    result = {"loaded": False, "ran": False, "error": None}
    t0 = time.perf_counter()
    try:
        gmat = load_gmat()
    except Exception as exc:   # bad install: a failure, not a crash
        result["error"] = f"GMAT setup failed: {exc}"
        write_result(job_dir, result)
        return
    result["setup_s"] = round(time.perf_counter() - t0, 3)
    result["gmat_version"] = gmat.GmatGlobal.Instance().GetGmatVersion()
    if os.environ.get("GMCP_WORKER_FAULT"):
        fault(os.environ["GMCP_WORKER_FAULT"])

    gmat.UseLogFile(os.path.join(job_dir, "GmatLog.txt"))
    t1 = time.perf_counter()
    result["loaded"] = bool(gmat.LoadScript(os.path.join(job_dir, "mission.script")))
    if result["loaded"]:
        result["ran"] = bool(gmat.RunScript())
    result["run_s"] = round(time.perf_counter() - t1, 3)
    write_result(job_dir, result)


if __name__ == "__main__":
    main(sys.argv[1])
