# tools/session.py
"""
MCP session-management tools: mission name and output folder.
"""

from gmat_session import session


def register_session_tools(mcp):

    @mcp.tool()
    def set_mission(name: str, base_path: str = None, central_body: str = None) -> dict:
        """
        Sets the current mission name. All subsequent exports
        (export_script, export_python, export_data, plot_*) will
        automatically go into <base_path or project folder>/output/<name>/,
        without having to repeat the mission name on every call.

        Call once at the start of the session, with a name derived from the
        user request (e.g. "Hohmann_LEO_GEO", "Transfert_Terre_Lune").

        Args:
            name: Mission name (used as folder name).
            base_path: Optional base folder (default: project folder). Best
                left out; an unwritable folder falls back to the default with
                a "warning".
            central_body: Body the whole mission orbits: "Earth" (default) or
                "Luna" ("Moon" accepted). Elements, gravity field, altitudes
                and burn frames are relative to it, so set it before creating
                spacecraft (reset_session() first to change it). Around Luna,
                create_propagator needs gravity_file "GRGM900C" or "LP165P" for
                any field (gravity_degree >= 2); the Earth then belongs in
                third_bodies. No drag or TLE around the Moon.
        """
        return session.set_mission(name, base_path, central_body)

    @mcp.tool()
    def get_mission_info() -> dict:
        """
        Returns the active mission name, output folder (if set), central body and
        spacecraft. restored_from_disk is true when the server was restarted and
        took the mission back from its saved state.
        """
        return {"mission_name": session.mission_name, "output_dir": session.output_dir,
                "central_body": session.central_body,
                "spacecraft": session.list_spacecraft(),
                "restored_from_disk": session.restored}

    @mcp.tool()
    def get_job_status() -> list:
        """
        Lists the latest GMAT runs, newest first: id, mission, status
        (running / done / failed), elapsed seconds and job folder.

        A propagation, burn or target that takes more than ~45 s does not make
        the call wait for the client's 60 s limit: it answers {"status": "running",
        "retry_same_call": true} and the run continues in the background (up to 15 min). Repeat the same call to
        get the result. This tool tells whether such a run is still going,
        without starting anything.
        """
        return session.jobs()

    @mcp.tool()
    def reset_session() -> dict:
        """
        Resets the session: removes all spacecraft, propagators, force
        models and maneuvers to start from scratch, without restarting the
        server. The mission name, output folder and central body are kept.

        Useful to reuse an already-taken name, or to chain a new mission
        within the same process. To redo a single spacecraft or propagator
        instead, call create_spacecraft / create_propagator with replace=True.
        """
        return session.reset()
