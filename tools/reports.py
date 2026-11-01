# tools/reports.py
"""
MCP tools related to session reports and exports.
"""

from core.spec.quantities import BODIES, FRAMES, describe_quantities
from gmat_session import session


def register_report_tools(mcp):

    @mcp.tool()
    def list_parameters() -> dict:
        """
        Lists the GMAT quantities the tools accept (get_parameters, the
        stop_quantity of propagate, the goal_type of target_maneuver), with
        their unit and what they can be used for.

        A quantity that depends on a body takes "@<body>" (default: the mission's
        central body):
        "radius_km@Luna" is the distance to the Moon's center. One that
        depends on a frame takes "@<coordinate system>" (default: the
        central body's MJ2000Eq, e.g. EarthMJ2000Eq or LunaMJ2000Eq): "raan_deg@EarthFixed". fuel_kg takes "@<tank>".
        """
        return {"quantities": describe_quantities(), "bodies": list(BODIES),
                "coordinate_systems": list(FRAMES)}

    @mcp.tool()
    def get_parameters(spacecraft_name: str, quantities: list) -> dict:
        """
        Returns the values of any GMAT quantities for a spacecraft at the
        end of the current mission, computed by GMAT itself (see
        list_parameters for the names).

        Example: quantities=["latitude_deg", "longitude_deg", "altitude_km",
        "beta_angle_deg", "radius_km@Luna", "epoch_tdb"].

        Args:
            spacecraft_name: Name of an existing spacecraft.
            quantities: Quantity names, optionally "@" a body, frame or tank.
        """
        return session.get_parameters(spacecraft_name, quantities)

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