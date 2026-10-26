# tools/mission_planner.py
"""
MCP orbital-calculation tools (two-body) complementing the space-mechanics
skill — no call to the GMAT API or the session, just formulas, to eliminate
the risk of arithmetic error on the most common calculations (Hohmann,
escape velocity, feasibility).
"""
from core import astro


def register_mission_planner_tools(mcp):

    @mcp.tool()
    def suggest_hohmann_transfer(from_sma_km: float, to_sma_km: float) -> dict:
        """
        Computes a Hohmann transfer between two coplanar circular orbits
        (radii from the center of the Earth, not altitudes).

        Args:
            from_sma_km: Radius of the departure circular orbit, in km.
            to_sma_km: Radius of the arrival circular orbit, in km.
        """
        return astro.hohmann(from_sma_km, to_sma_km)

    @mcp.tool()
    def calculate_escape_velocity(alt_km: float) -> dict:
        """
        Computes the escape velocity and the reference circular velocity at
        a given altitude above the Earth.

        Args:
            alt_km: Altitude above the Earth's surface, in km.
        """
        return astro.escape_velocity(alt_km)

    @mcp.tool()
    def validate_orbit(sma_km: float, ecc: float, inc_deg: float) -> dict:
        """
        Checks the simple physical feasibility of an orbit (basic Keplerian
        guardrails: periapsis above the atmosphere, closed-orbit
        eccentricity, valid inclination).

        Args:
            sma_km: Semi-major axis, in km.
            ecc: Orbit eccentricity.
            inc_deg: Inclination, in degrees.
        """
        return astro.validate_orbit(sma_km, ecc, inc_deg)
