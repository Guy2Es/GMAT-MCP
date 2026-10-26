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
def gmat_run(tmp_path):
    """
    gmat_run(body) executes `body` with `s` (the session), `gs` (the
    gmat_session module), `gmat` and `math` in scope, in tmp_path as cwd.
    The body must assign a JSON-serializable `result`, which is returned.
    """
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
            [sys.executable, "-c", script], cwd=tmp_path, env=env,
            capture_output=True, text=True, timeout=600,
        )
        assert proc.returncode == 0, (
            f"GMAT scenario failed (exit {proc.returncode}):\n"
            f"{proc.stdout[-2000:]}\n{proc.stderr[-2000:]}"
        )
        line = [l for l in proc.stdout.splitlines() if l.startswith("RESULT:")][-1]
        return json.loads(line[len("RESULT:"):])
    return run


_RUN_SCRIPT = """
import json, os
from load_gmat import gmat
gmat.UseLogFile(os.path.abspath("GmatLog.txt"))
loaded = bool(gmat.LoadScript(os.path.abspath("mission.script")))
ran = bool(gmat.RunScript()) if loaded else False
print("RESULT:" + json.dumps({"loaded": loaded, "ran": ran}))
"""


@pytest.fixture
def gmat_script(tmp_path):
    """
    gmat_script(text) runs a .script in a fresh process, in tmp_path (pass
    tmp_path as the compiler's output_dir). Returns {"loaded", "ran",
    "files": {name: text}} with every file the run wrote, GmatLog.txt included.
    """
    def run(script: str) -> dict:
        (tmp_path / "mission.script").write_text(script, encoding="utf-8")
        env = dict(os.environ, PYTHONPATH=PROJECT_DIR)
        proc = subprocess.run(
            [sys.executable, "-c", _RUN_SCRIPT], cwd=tmp_path, env=env,
            capture_output=True, text=True, timeout=600,
        )
        assert proc.returncode == 0, (
            f"GMAT run crashed (exit {proc.returncode}):\n{proc.stderr[-2000:]}"
        )
        line = [l for l in proc.stdout.splitlines() if l.startswith("RESULT:")][-1]
        result = json.loads(line[len("RESULT:"):])
        result["files"] = {p.name: p.read_text(encoding="utf-8", errors="replace")
                           for p in tmp_path.iterdir() if p.name != "mission.script"}
        return result
    return run
