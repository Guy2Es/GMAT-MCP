# core/astro/__init__.py
"""Pure astrodynamics helpers: no GMAT import, safe anywhere (API, UI, tests)."""
from .bodies import BODY_RADIUS_KM, MU
from .checks import validate_orbit
from .constants import (
    EARTH_MU_KM3_S2, EARTH_RADIUS_KM, EARTH_ROTATION_RAD_S, GMAT_THRUSTER_G0_M_S2,
    STANDARD_GRAVITY_M_S2,
)
from .elements import (
    APSES, cartesian_to_keplerian, equinoctial_to_keplerian, keplerian_to_equinoctial,
    time_to_event, wrap360,
)
from .names import check_identifier
from .propulsion import tsiolkovsky
from .timescales import (
    LEAP_SECONDS, convert_time, epoch_to_jd, gmst_rad, jd_to_gregorian, subpoint,
)
from .tle import parse_tle, tle_state_teme
from .transfers import bielliptic, escape_velocity, hohmann, lambert, plane_change
