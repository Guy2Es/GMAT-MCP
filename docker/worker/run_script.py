# docker/worker/run_script.py
"""
Spike worker: runs one GMAT .script through the Python API and prints the
final state of the requested spacecraft as JSON on the last stdout line.

    run_script.py mission.script Sat1 Sat2
"""
import json
import os
import sys
import time

t0 = time.perf_counter()
GMAT_BIN = os.path.join(os.environ["GMAT_INSTALL"], "bin")
sys.path.insert(1, GMAT_BIN)
import gmatpy as gmat  # noqa: E402

gmat.Setup(os.path.join(GMAT_BIN, "api_startup_file.txt"))
t_setup = time.perf_counter() - t0

script, sats = os.path.abspath(sys.argv[1]), sys.argv[2:]
loaded = bool(gmat.LoadScript(script))
ran = bool(gmat.RunScript()) if loaded else False
state = {}
if ran:
    for sat in sats:
        obj = gmat.GetRuntimeObject(sat)
        state[sat] = {f: float(obj.GetField(f)) for f in ("SMA", "ECC", "INC", "TA")}
print("RESULT:" + json.dumps({
    "loaded": loaded, "ran": ran, "state": state,
    "setup_s": round(t_setup, 3), "total_s": round(time.perf_counter() - t0, 3),
}))
