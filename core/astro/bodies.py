# core/astro/bodies.py
"""Solar-system bodies: gravitational parameters and equatorial radii."""
from .constants import EARTH_MU_KM3_S2, EARTH_RADIUS_KM

# Standard gravitational parameters (km^3/s^2) and equatorial radii (km).
MU = {
    "Sun": 1.32712440018e11,
    "Mercury": 22032.09,
    "Venus": 324858.592,
    "Earth": EARTH_MU_KM3_S2,
    "Moon": 4902.8005821478,
    "Mars": 42828.375214,
    "Jupiter": 126712764.8,
    "Saturn": 37940585.2,
    "Uranus": 5794548.6,
    "Neptune": 6836527.10058,
}
BODY_RADIUS_KM = {
    "Sun": 696000.0, "Mercury": 2439.7, "Venus": 6051.8, "Earth": EARTH_RADIUS_KM,
    "Moon": 1737.4, "Mars": 3396.19, "Jupiter": 71492.0, "Saturn": 60268.0,
    "Uranus": 25559.0, "Neptune": 24764.0,
}
