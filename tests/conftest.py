# tests/conftest.py
"""
Shared fixtures.

- `tools`: the MCP tool functions, collected through a stand-in for FastMCP
  (they are closures defined inside register_*_tools()).
- `mcp_session`: a fresh MCP session. It never loads GMAT in the test
  process: each run happens in a worker process, so a GMAT crash fails one
  run, not the whole test session.
"""
import os
import sys

import pytest

PROJECT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, PROJECT_DIR)
# The server's session is saved to disk; tests must neither read nor write the real one.
os.environ["GMCP_SESSION_FILE"] = ""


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
def mcp_session(tmp_path_factory):
    """A fresh MCP session whose runs go to a folder of their own."""
    from gmat_session import GmatSession
    return GmatSession(jobs_dir=str(tmp_path_factory.mktemp("jobs")))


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
