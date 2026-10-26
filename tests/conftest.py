# tests/conftest.py
"""
Shared fixtures.

- `tools`: the MCP tool functions, collected through a stand-in for FastMCP
  (they are closures defined inside register_*_tools()).
- `gmat_run`: runs a scenario in a FRESH Python process. The GMAT engine is a
  process-wide singleton and a misuse segfaults the interpreter: in-process,
  one bad scenario would kill the whole test run and leak state between tests.
"""
import json
import os
import subprocess
import sys
import textwrap

import pytest

PROJECT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, PROJECT_DIR)


def pytest_configure(config):
    config.addinivalue_line(
        "markers", "gmat: scenario driving the GMAT engine (slow, one process each)"
    )
    config.addinivalue_line(
        "markers", "docker: runs the worker image (skipped without docker or the image)"
    )


class _ToolCollector:
    def __init__(self):
        self.tools = {}

    def tool(self):
        def decorator(fn):
            self.tools[fn.__name__] = fn
            return fn
        return decorator


@pytest.fixture(scope="session")
def tools():
    from tools.astro_utils import register_astro_tools
    from tools.mission_planner import register_mission_planner_tools

    collector = _ToolCollector()
    register_astro_tools(collector)
    register_mission_planner_tools(collector)
    return collector.tools


@pytest.fixture
def gmat_run(tmp_path_factory):
    """
    gmat_run(body) executes `body` with `s` (the session), `gs` (the
    gmat_session module), `gmat` and `math` in scope, in a folder of its own
    (tmp_path stays empty for gmat_script) as cwd.
    The body must assign a JSON-serializable `result`, which is returned.
    """
    cwd = tmp_path_factory.mktemp("session")

    def run(body: str) -> dict:
        script = (
            "import json, math\n"
            "import gmat_session as gs\n"
            "from load_gmat import gmat\n"
            "s = gs.session\n"
            + textwrap.dedent(body)
            + "\nprint('RESULT:' + json.dumps(result))\n"
        )
        env = dict(os.environ, PYTHONPATH=PROJECT_DIR)
        proc = subprocess.run(
            [sys.executable, "-c", script], cwd=cwd, env=env,
            capture_output=True, text=True, timeout=600,
        )
        assert proc.returncode == 0, (
            f"GMAT scenario failed (exit {proc.returncode}):\n"
            f"{proc.stdout[-2000:]}\n{proc.stderr[-2000:]}"
        )
        line = [l for l in proc.stdout.splitlines() if l.startswith("RESULT:")][-1]
        return json.loads(line[len("RESULT:"):])
    return run


@pytest.fixture
def gmat_script(tmp_path):
    """
    gmat_script(text) runs a .script with the local runner, in tmp_path (pass
    tmp_path as the compiler's output_dir). Returns {"loaded", "ran",
    "files": {name: text}} with every file the run wrote, GmatLog.txt included.
    """
    from core.runner import JobStatus, run_script

    def run(script: str) -> dict:
        res = run_script(script, tmp_path, backend="local")
        assert res.status in (JobStatus.OK, JobStatus.FAILED), (
            f"GMAT run {res.status.value} ({res.reason}):\n{res.log_tail}")
        result = {"loaded": res.worker["loaded"], "ran": res.worker["ran"]}
        result["files"] = {p.name: p.read_text(encoding="utf-8", errors="replace")
                           for p in tmp_path.iterdir() if p.name != "mission.script"}
        return result
    return run
