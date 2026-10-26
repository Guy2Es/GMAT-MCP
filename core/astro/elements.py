# core/astro/elements.py
"""Orbital element conversions (two-body)."""
import math

from .constants import EARTH_MU_KM3_S2


def cartesian_to_keplerian(state, mu=EARTH_MU_KM3_S2):
    """
    Converts a cartesian state [rx, ry, rz, vx, vy, vz] (km, km/s)
    to Keplerian orbital elements. Standard two-body formulas.
    """
    rx, ry, rz, vx, vy, vz = state
    r_vec = (rx, ry, rz)
    v_vec = (vx, vy, vz)

    r = math.sqrt(rx**2 + ry**2 + rz**2)
    v = math.sqrt(vx**2 + vy**2 + vz**2)

    # Angular momentum
    hx = ry * vz - rz * vy
    hy = rz * vx - rx * vz
    hz = rx * vy - ry * vx
    h = math.sqrt(hx**2 + hy**2 + hz**2)

    # Line of nodes
    nx, ny, nz = -hy, hx, 0.0
    n = math.sqrt(nx**2 + ny**2)

    # Eccentricity vector
    rv_dot = rx * vx + ry * vy + rz * vz
    ex = (1 / mu) * ((v**2 - mu / r) * rx - rv_dot * vx)
    ey = (1 / mu) * ((v**2 - mu / r) * ry - rv_dot * vy)
    ez = (1 / mu) * ((v**2 - mu / r) * rz - rv_dot * vz)
    ecc = math.sqrt(ex**2 + ey**2 + ez**2)

    # Semi-major axis (via specific energy). For an escape orbit
    # (ecc >= 1, energy >= 0) the sma is negative (hyperbola) or infinite
    # (parabola): we leave it as-is rather than returning a misleading
    # positive value, and we classify the orbit type for the caller.
    energy = v**2 / 2 - mu / r
    if abs(energy) < 1e-12:
        sma = float("inf")  # parabola: semi-major axis undefined
        orbit_type = "parabolic"
    else:
        sma = -mu / (2 * energy)
        orbit_type = "hyperbolic" if ecc >= 1.0 else "elliptical"

    # Inclination
    inc = math.degrees(math.acos(max(-1.0, min(1.0, hz / h))))

    # RAAN
    if n > 1e-10:
        raan = math.degrees(math.acos(max(-1.0, min(1.0, nx / n))))
        if ny < 0:
            raan = 360 - raan
    else:
        raan = 0.0  # equatorial orbit, RAAN undefined

    # Argument of periapsis
    if n > 1e-10 and ecc > 1e-10:
        aop = math.degrees(math.acos(max(-1.0, min(1.0, (nx * ex + ny * ey) / (n * ecc)))))
        if ez < 0:
            aop = 360 - aop
    else:
        aop = 0.0

    # True anomaly
    if ecc > 1e-10:
        ta = math.degrees(math.acos(max(-1.0, min(1.0, (ex * rx + ey * ry + ez * rz) / (ecc * r)))))
        if rv_dot < 0:
            ta = 360 - ta
    else:
        ta = 0.0  # circular orbit, true anomaly classically undefined

    return {
        "sma_km": sma,
        "ecc": ecc,
        "inc_deg": inc,
        "raan_deg": wrap360(raan),
        "aop_deg": wrap360(aop),
        "ta_deg": wrap360(ta),
        "orbit_type": orbit_type,
    }


def wrap360(angle_deg: float) -> float:
    """Wraps to [0, 360), so that numerical noise (360 - 1e-14) reads as 0."""
    angle_deg %= 360.0
    return 0.0 if angle_deg > 360.0 - 1e-9 else angle_deg
