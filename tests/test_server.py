# tests/test_server.py
"""The real MCP server over stdio, as Claude Desktop launches it."""
import asyncio
import json
import os
import subprocess
import sys

import pytest

from core.astro import hohmann
from core.runner import run_mission
from core.spec import load_mission

PROJECT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def test_importing_the_server_does_not_load_gmat():
    code = ("import sys, server; "
            "print([m for m in sys.modules if m.startswith(('gmatpy', 'load_gmat'))])")
    out = subprocess.run([sys.executable, "-c", code], cwd=PROJECT_DIR, capture_output=True,
                         text=True, timeout=120, check=True).stdout
    assert out.strip() == "[]"


def mcp_client(scenario, env=None):
    """Starts server.py over stdio and runs `scenario(session)` (a coroutine)."""
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    async def main():
        params = StdioServerParameters(command=sys.executable, args=["server.py"],
                                       cwd=PROJECT_DIR, env={**os.environ, **(env or {})})
        async with stdio_client(params) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                return await scenario(session)
    return asyncio.run(main())


async def call(session, tool, **args) -> dict:
    res = await session.call_tool(tool, args)
    assert not res.isError, res.content[0].text
    return json.loads(res.content[0].text)


def test_the_server_lists_its_tools():
    async def scenario(session):
        return {t.name: t for t in (await session.list_tools()).tools}
    tools = mcp_client(scenario)
    assert len(tools) == 38
    assert {"get_mission_spec", "run_mission", "target_maneuver", "export_script",
            "list_parameters", "get_parameters", "get_job_status"} <= set(tools)
    # the "running" wrapper keeps every tool's own arguments
    props = tools["create_propagator"].inputSchema["properties"]
    assert {"spacecraft_name", "propagator_name", "gravity_file", "replace"} <= set(props)
    assert "replace" in tools["create_spacecraft"].inputSchema["properties"]
    assert tools["propagate"].inputSchema["properties"]["max_days"]["default"] == 60.0


@pytest.mark.gmat
def test_hohmann_leo_to_geo_by_targeting(tmp_path):
    r1, r2 = 6778.137, 42164.0
    analytic = hohmann(r1, r2)

    async def scenario(session):
        await call(session, "create_spacecraft", name="Sat", sma_km=r1, ecc=0.0, inc_deg=0.0)
        await call(session, "create_propagator", spacecraft_name="Sat")
        toi = await call(session, "target_maneuver", propagator_name="Prop_Sat",
                         goal_type="apoapsis_radius_km", goal_value=r2)
        await call(session, "propagate", propagator_name="Prop_Sat",
                   duration_sec=analytic["transfer_time_sec"])
        # Not periapsis_radius_km: past the circularization delta-v the current
        # point becomes the periapsis, so any larger delta-v "reaches" r2 too.
        goi = await call(session, "target_maneuver", propagator_name="Prop_Sat",
                         goal_type="sma_km", goal_value=r2, initial_guess_km_s=1.0)
        spec = await call(session, "get_mission_spec")
        exported = await call(session, "export_script", filename=str(tmp_path / "geo.script"))
        return toi, goi, spec, exported

    toi, goi, spec, exported = mcp_client(scenario, {"GMCP_JOBS_DIR": str(tmp_path / "jobs")})
    assert toi["converged"] and goi["converged"]
    assert toi["delta_v_km_s"] == pytest.approx(analytic["delta_v1_km_s"], abs=1e-3)
    assert goi["delta_v_km_s"] == pytest.approx(analytic["delta_v2_km_s"], abs=1e-3)
    assert goi["sma_km"] == pytest.approx(r2, abs=1e-2)
    assert os.path.exists(exported["filename"])

    # The spec the server returns replays on its own to the same orbit.
    mr = run_mission(load_mission(spec), tmp_path / "replay", backend="local")
    assert mr.run.ok and mr.results.final["Sat"].sma_km == pytest.approx(goi["sma_km"], rel=1e-9)
