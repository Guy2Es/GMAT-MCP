# tools/propagation.py
"""
MCP tools related to orbital propagation.
"""

from gmat_session import session


def register_propagation_tools(mcp):

    @mcp.tool()
    def create_propagator(
        spacecraft_name: str,
        propagator_name: str = None,
        step_size_sec: float = 60.0,
        integrator: str = "PrinceDormand78",
        gravity_degree: int = 0,
        gravity_order: int = None,
        gravity_file: str = None,
        third_bodies: list = None,
        enable_drag: bool = False,
        atmosphere_model: str = "MSISE90",
        enable_srp: bool = False,
        dry_mass_kg: float = 850.0,
        cd: float = 2.2,
        drag_area_m2: float = 15.0,
        cr: float = 1.8,
        srp_area_m2: float = 1.0,
        replace: bool = False,
    ) -> dict:
        """
        Creates a propagator (force model + integrator) for an
        already-created spacecraft.

        By default the model is a simple point-mass (2-body) of the mission's
        central body (set_mission), Earth by default,
        consistent with the analytic calculations. Enrich the model according
        to the mission: J2+ harmonics mandatory for SSO/frozen orbits,
        third-bodies for GEO and interplanetary, drag for orbital lifetime in
        low orbit. A common realistic value is gravity_degree=8.

        The answer gives the propagator's name (Prop_<spacecraft> by default):
        pass it to propagate (the spacecraft's name is also accepted when it
        has a single propagator). Example: create_propagator(spacecraft_name=
        "Sat", gravity_degree=50, gravity_file="GRGM900C", third_bodies=["Earth"]).

        Args:
            spacecraft_name: Name of the existing spacecraft to propagate.
            propagator_name: Optional name (default "Prop_<spacecraft_name>").
            step_size_sec: Integration step in seconds (default 60s).
            integrator: "PrinceDormand78" (default), "RungeKutta89",
                "RungeKutta68", "RungeKutta56", "PrinceDormand45",
                "PrinceDormand853" or "AdamsBashforthMoulton".
            gravity_degree: Degree of the central body's spherical harmonics.
                0 (default) = simple point-mass; >=2 enables the field (J2 at
                degree=2). On Earth, gravity_degree alone is enough (order =
                degree, model JGM3). Earth: max 70 (JGM2/JGM3) or 360 (EGM96). Luna: max
                165 (LP165P) or 360 (GRGM900C, GRAIL); the lunar mascons need
                degree 50 or more.
            gravity_order: Order of the harmonics (default = gravity_degree).
                Set 0 to keep only the zonal terms (J2, J3...).
            gravity_file: Potential model. Earth: "JGM3" (default), "JGM2" or
                "EGM96". Luna: REQUIRED when gravity_degree >= 2, "GRGM900C"
                (GRAIL, up to 360) or "LP165P" (up to 165).
            third_bodies: List of perturbers (never the central body) among Earth
                (around Luna), Luna, Sun, Mercury, Venus,
                Mars, Jupiter, Saturn, Uranus, Neptune, Pluto, e.g.
                ["Luna", "Sun"] ("Moon" accepted as an alias of "Luna").
            enable_drag: Enables atmospheric drag (lifetime / re-entry).
            atmosphere_model: "MSISE90" (default), "JacchiaRoberts" or
                "Exponential". Constant solar/geomagnetic flux (F10.7=150).
            enable_srp: Enables solar radiation pressure (dominant in GEO).
            dry_mass_kg: Spacecraft dry mass (used if drag/SRP).
            cd: Drag coefficient (~2.2 typical).
            drag_area_m2: Drag area in m².
            cr: SRP reflectivity coefficient (~1.8).
            srp_area_m2: Area exposed to SRP in m².
            replace: The same call made twice returns the existing propagator
                ("reused"). With different values it fails unless
                replace=True, which recreates it: every command that flew the
                spacecraft is removed, and the spacecraft starts again from its
                creation state.
        """
        return session.create_propagator(
            spacecraft_name,
            propagator_name=propagator_name,
            step_size_sec=step_size_sec,
            integrator=integrator,
            gravity_degree=gravity_degree,
            gravity_order=gravity_order,
            gravity_file=gravity_file,
            third_bodies=third_bodies,
            enable_drag=enable_drag,
            atmosphere_model=atmosphere_model,
            enable_srp=enable_srp,
            dry_mass_kg=dry_mass_kg,
            cd=cd,
            drag_area_m2=drag_area_m2,
            cr=cr,
            srp_area_m2=srp_area_m2,
            replace=replace,
        )

    @mcp.tool()
    def propagate(
        propagator_name: str,
        duration_sec: float = None,
        stop_quantity: str = None,
        stop_value: float = None,
        stop_apsis: str = None,
        stop_epoch: str = None,
        backward: bool = False,
        max_days: float = 60.0,
    ) -> dict:
        """
        Propagates an orbit from the spacecraft's CURRENT state (each call
        continues where the previous one ended) until a stopping condition,
        and returns its final orbital state. Give one or several conditions:
        GMAT stops on the first one met.

        The answer starts with stop_met (False when the max_days safety
        bound ended the flight before any condition was met) and stop_reason.
        duration_sec is the time flown by THIS call; elapsed_total_sec is the
        total since the spacecraft's creation (initial_epoch), epoch the date
        reached. To start over, create_spacecraft(..., replace=True) or
        reset_session.

        Examples: duration_sec=3600; stop_quantity="latitude_deg",
        stop_value=0 (next equator crossing); stop_apsis="periapsis";
        stop_epoch="02 Jan 2026 00:00:00.000"; stop_quantity="radius_km@Luna",
        stop_value=66000 (entering the Moon's sphere of influence).

        Long propagations (weeks around the Moon with a high-degree field)
        take minutes, more than the client waits. After ~45 s the call
        returns {"status": "running", "retry_same_call": true}: this is not
        an error, the run continues in the background and repeating exactly
        the same call returns its result. Do not change the arguments or
        start another propagation meanwhile.

        Args:
            propagator_name: Name of the propagator (created via create_propagator,
                e.g. "Prop_Sat"); the spacecraft's name works if it has only one.
            duration_sec: Propagation duration in seconds (> 0, also backward).
                With a stop condition too, it is the horizon: stop at the event,
                or at duration_sec if the event does not happen.
            stop_quantity: Any quantity of list_parameters, e.g. "ta_deg",
                "altitude_km", "beta_angle_deg", "mjd_utc".
            stop_value: Value at which stop_quantity stops the propagation.
            stop_apsis: "apoapsis" or "periapsis" (the next one).
            stop_epoch: UTC epoch 'DD Mon YYYY HH:MM:SS.sss' (backward=True
                to reach an earlier one).
            backward: Propagates back in time.
            max_days: Safety bound (default 60) for conditions that may never
                happen (apsis, quantity). duration_sec and stop_epoch raise it by
                themselves to reach their horizon. If it cuts the propagation,
                the answer has stop_met=false, stop_reason="max_days" and a
                "warning"; the spacecraft stays where it was cut.
        """
        return session.propagate(
            propagator_name, duration_sec=duration_sec, stop_quantity=stop_quantity,
            stop_value=stop_value, stop_apsis=stop_apsis, stop_epoch=stop_epoch,
            backward=backward, max_days=max_days,
        )