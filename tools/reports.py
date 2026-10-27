# tools/reports.py
"""
MCP tools related to session reports and exports.
"""

from gmat_session import session


def register_report_tools(mcp):

    @mcp.tool()
    def get_report() -> dict:
        """
        Returns a structured summary of everything created in the current
        session: spacecraft (with their current orbital elements, propagated
        if applicable), and propagators.
        """
        return session.get_report()

    @mcp.tool()
    def export_script(filename: str) -> dict:
        """
        Exports the current mission as a GMAT .script file: the very script
        the session runs (Target/Vary/Achieve and finite burns included),
        directly openable in desktop GMAT (full GUI).

        If set_mission() was called, only the file name is used (no path) —
        the file goes into the current mission's folder.

        Args:
            filename: Name of the .script file to create (e.g. "mission.script").
        """
        return session.export_script(filename)

    @mcp.tool()
    def export_python(filename: str) -> dict:
        """
        Exports the current mission as a standalone Python script that
        replays it entirely through the GMAT API (load_gmat): it embeds the
        compiled .script, runs it and prints the final SMA of each spacecraft.

        If set_mission() was called, only the file name is used (no path) —
        the file goes into the current mission's folder.

        Args:
            filename: Name of the .py file to create (e.g. "mission.py").
        """
        return session.export_python(filename)