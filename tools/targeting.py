# tools/targeting.py
"""
MCP targeting tools (GMAT differential corrector, Target/Vary/Achieve): find
the delta-v that drives an orbital quantity to a target value.
"""

from gmat_session import session


def register_targeting_tools(mcp):

    @mcp.tool()
    def target_maneuver(
        propagator_name: str,
        goal_type: str,
        goal_value: float,
        control: str = "prograde",
        initial_guess_km_s: float = 0.1,
        tolerance: float = None,
        max_iterations: int = 60,
    ) -> dict:
        """
        Automatically searches for the delta-v that drives an orbital
        quantity, right after the burn, to a target value, with GMAT's
        differential corrector (a native Target/Vary/Achieve sequence, VNB
        frame), then applies the converged maneuver. The Target sequence is
        kept in the mission and in the exported .script. If it does not
        converge, nothing is applied and an "error" is returned. If the run
        is still going after ~45 s, repeat the same call to get its result
        (see propagate).

        Example: from a circular LEO orbit, target
        goal_type="apoapsis_radius_km", goal_value=42164 to find the prograde
        delta-v of the first stage of a Hohmann transfer.

        Args:
            propagator_name: Name of the propagator (created via create_propagator).
            goal_type: Quantity to target — any numeric quantity of
                list_parameters, e.g. "apoapsis_radius_km",
                "periapsis_altitude_km", "sma_km", "ecc", "period_sec",
                "inc_deg", "c3_km2_s2", "radius_km@Luna".
            goal_value: Target value, in the unit of the quantity.
            control: Delta-v control axis — "prograde" (default, raises the
                apoapsis), "normal" or "binormal" (VNB frame).
            initial_guess_km_s: First delta-v trial (km/s); the corrector may
                move to the opposite sign (e.g. to lower an apoapsis).
            tolerance: Tolerance on the residual (same unit as goal_value);
                defaults by unit (km: 1e-3, deg: 1e-5, ecc: 1e-7, s: 1e-2).
            max_iterations: Maximum number of iterations (default 60).
        """
        return session.target_maneuver(
            propagator_name, goal_type, goal_value, control=control,
            initial_guess_km_s=initial_guess_km_s, tolerance=tolerance,
            max_iterations=max_iterations,
        )
