# tools/mission.py
"""
MCP tools on the Mission Spec itself: read the session's spec, or run a
complete spec written by hand (or by the LLM) without going tool by tool.
"""
import json

from core.spec import load_mission
from gmat_session import LOG_LINES, session


def register_mission_tools(mcp):

    @mcp.tool()
    def get_mission_spec() -> dict:
        """
        Returns the current session as a Mission Spec (JSON): spacecraft,
        force models, propagators and the command sequence built by the
        previous tool calls. It is exactly what export_script compiles, and
        a valid input for run_mission.
        """
        return json.loads(session.get_mission_spec())

    @mcp.tool()
    def run_mission(spec: dict) -> dict:
        """
        Validates and runs a complete Mission Spec (same format as
        get_mission_spec: spec_version "1", spacecraft, force_models,
        propagators, sequence with propagate / impulsive_burn / finite_burn /
        target commands, outputs with report / ephemeris files), in an
        isolated GMAT worker. Independent of the session: nothing is added to it.

        Returns the run status, its job folder (where the reports and
        ephemerides are written), the final state of every spacecraft, the
        targets with their convergence, and the warnings. Report and
        ephemeris contents are not returned, only their file and row count.

        A run still going after ~45 s is not waited for any longer (the client
        gives up at 60 s): the call returns {"status": "running",
        "retry_same_call": true} (not an error) and the run goes on in the
        background, up to 15 min. Repeat exactly the same call to get the
        result, and see get_job_status.

        Minimal spec (a 1-hour flight, point-mass Earth; names are free):
        {"spec_version": "1", "name": "Demo",
         "spacecraft": [{"name": "Sat", "epoch": "01 Jan 2026 00:00:00.000",
            "state": {"type": "keplerian", "sma_km": 7000, "ecc": 0.001, "inc_deg": 28.5}}],
         "force_models": [{"name": "FM", "gravity": {"degree": 4}}],
         "propagators": [{"name": "Prop", "force_model": "FM"}],
         "sequence": [{"type": "propagate", "propagator": "Prop", "spacecraft": ["Sat"],
            "stop": {"type": "duration", "seconds": 3600}}]}
        Around the Moon add "central_body": "Luna" and a gravity "file"
        ("GRGM900C" or "LP165P"). The easiest way to get a valid spec is to
        build the mission with the tools and read get_mission_spec.

        Args:
            spec: The Mission Spec, as a JSON object.
        """
        mission = load_mission(spec)
        mr = session.run_spec(mission)
        out = {
            "status": mr.run.status.value,
            "reason": mr.run.reason,
            "duration_s": mr.run.duration_s,
            "job_dir": mr.run.job_dir,
            "spec_hash": mr.compiled.spec_hash,
            "warnings": mr.compiled.warnings,
        }
        if not mr.run.ok:
            out["log_tail"] = "\n".join(mr.run.log_tail.splitlines()[-LOG_LINES:])
            return out
        res = mr.results
        out["final"] = {name: f.model_dump() for name, f in res.final.items()}
        out["targets"] = [t.model_dump() for t in res.targets]
        out["warnings"] = res.warnings
        out["files"] = (
            [{"name": r.name, "file": r.file,
              "rows": len(next(iter(r.columns.values()), []))} for r in res.reports.values()]
            + [{"name": e.name, "file": e.file,
                "rows": sum(len(s.epochs) for s in e.segments)} for e in res.ephemerides.values()]
        )
        return out
