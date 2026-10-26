# tools/astro_utils.py
"""
Analytic MCP tools (pure Python, no GMAT): transfers, plane change,
Lambert, maneuver timing, time conversions, equinoctial elements,
Tsiolkovsky, gravitational parameters.
"""
from core import astro
from gmat_session import session


def register_astro_tools(mcp):

    @mcp.tool()
    def suggest_bielliptic_transfer(r1_km: float, r2_km: float, rb_km: float) -> dict:
        """
        Computes a bi-elliptic transfer (3 impulses) between two coplanar
        circular orbits of radii r1 and r2, passing through an intermediate
        radius rb (common apoapsis, rb >= r2). Automatically compares it to
        the Hohmann transfer to tell which is more economical.

        Args:
            r1_km: Radius of the departure orbit (km, from the center).
            r2_km: Radius of the arrival orbit (km).
            rb_km: Intermediate apoapsis radius (km, typically > r2).
        """
        return astro.bielliptic(r1_km, r2_km, rb_km)

    @mcp.tool()
    def combined_plane_change(r_km: float, delta_inc_deg: float,
                              sma_target_km: float = None) -> dict:
        """
        Delta-v of a plane change for a circular orbit of radius r_km. If
        sma_target_km is provided, also computes the cost of a COMBINED
        maneuver (plane change + velocity change at the same point) and
        compares it to the split sequence.

        Args:
            r_km: Orbital radius at the maneuver point (km).
            delta_inc_deg: Desired inclination change (degrees).
            sma_target_km: Semi-major axis of the targeted transfer orbit (km),
                if the maneuver also changes the energy.
        """
        return astro.plane_change(r_km, delta_inc_deg, sma_target_km)

    @mcp.tool()
    def solve_lambert(r1_km: list, r2_km: list, tof_sec: float,
                      mu_km3_s2: float = astro.EARTH_MU_KM3_S2,
                      prograde: bool = True) -> dict:
        """
        Solves Lambert's problem (universal variables): finds the transfer
        orbit connecting two position vectors in a given time of flight.
        Returns the velocity vectors at departure (v1) and arrival (v2).

        Args:
            r1_km: Departure position vector [x, y, z] in km (inertial frame).
            r2_km: Arrival position vector [x, y, z] in km.
            tof_sec: Time of flight in seconds.
            mu_km3_s2: Gravitational parameter of the central body (default Earth).
            prograde: True for a prograde transfer (default), False retrograde.
        """
        return astro.lambert(r1_km, r2_km, tof_sec, mu_km3_s2, prograde)

    @mcp.tool()
    def time_to_apsis(propagator_name: str, apsis: str = "periapsis") -> dict:
        """
        Time remaining (from the propagator's current state) until the next
        passage at periapsis, apoapsis, ascending node or descending node.
        Useful to position a maneuver at the right place.

        Args:
            propagator_name: Name of the propagator (already propagated at least once).
            apsis: "periapsis" (default), "apoapsis", "ascending_node" or
                "descending_node".
        """
        return session.time_to_apsis(propagator_name, apsis)

    @mcp.tool()
    def convert_time(epoch_utc: str, to_scale: str = "TT") -> dict:
        """
        Converts a UTC epoch (GMAT format "01 Jan 2026 00:00:00.000") to
        another time scale: TAI or TT.

        Offsets: TAI = UTC + ΔAT (37 s since 2017), TT = TAI + 32.184 s.

        Args:
            epoch_utc: UTC epoch in UTCGregorian format.
            to_scale: "TT" (default) or "TAI".
        """
        return astro.convert_time(epoch_utc, to_scale)

    @mcp.tool()
    def keplerian_to_equinoctial(sma_km: float, ecc: float, inc_deg: float,
                                 raan_deg: float, aop_deg: float,
                                 ta_deg: float) -> dict:
        """
        Converts Keplerian elements to equinoctial elements (a, h, k, p, q,
        lambda), which are more robust near singularities (e≈0 or i≈0).
        """
        return astro.keplerian_to_equinoctial(sma_km, ecc, inc_deg, raan_deg, aop_deg, ta_deg)

    @mcp.tool()
    def equinoctial_to_keplerian(sma_km: float, h: float, k: float, p: float,
                                 q: float, mean_lon_deg: float) -> dict:
        """
        Converts equinoctial elements (a, h, k, p, q, lambda) back to
        classical Keplerian elements.
        """
        return astro.equinoctial_to_keplerian(sma_km, h, k, p, q, mean_lon_deg)

    @mcp.tool()
    def tsiolkovsky(delta_v_km_s: float = None, isp_s: float = 300.0,
                    mass_initial_kg: float = None, mass_final_kg: float = None,
                    propellant_kg: float = None) -> dict:
        """
        Tsiolkovsky equation. Solves the missing quantity from the others
        (delta-v, masses, propellant) for a given Isp. WARNING: the delta-v
        is in km/s on input but converted to m/s in the exponential.

        Args:
            delta_v_km_s: Delta-v in km/s (provided, or to compute if None).
            isp_s: Specific impulse in seconds (default 300 s).
            mass_initial_kg: Initial (wet) mass in kg.
            mass_final_kg: Final (dry) mass in kg.
            propellant_kg: Propellant mass in kg.
        """
        return astro.tsiolkovsky(delta_v_km_s, isp_s, mass_initial_kg, mass_final_kg,
                                 propellant_kg)

    @mcp.tool()
    def get_gravitational_parameters() -> dict:
        """
        Table of gravitational parameters μ (km³/s²) and equatorial radii
        (km) of the main bodies of the solar system, to choose the central
        body or size an interplanetary transfer.
        """
        return {
            "mu_km3_s2": dict(astro.MU),
            "radius_km": dict(astro.BODY_RADIUS_KM),
            "g0_m_s2": astro.STANDARD_GRAVITY_M_S2,
        }
