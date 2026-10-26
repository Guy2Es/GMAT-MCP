# core/astro/constants.py
"""Physical constants shared by the astro core, the spec and the compiler."""

EARTH_MU_KM3_S2 = 398600.4415  # Earth's standard gravitational parameter
EARTH_RADIUS_KM = 6378.137  # Earth's equatorial radius
EARTH_ROTATION_RAD_S = 7.2921158553e-5  # Earth's rotation rate (rad/s)
STANDARD_GRAVITY_M_S2 = 9.80665  # g0, for Isp -> exhaust velocity
# GMAT's chemical thrusters turn Isp into a mass flow with g0 = 9.81 (measured
# on R2026a): fuel budgets meant to match a GMAT run must use this one.
GMAT_THRUSTER_G0_M_S2 = 9.81
