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


def keplerian_to_equinoctial(sma_km, ecc, inc_deg, raan_deg, aop_deg, ta_deg) -> dict:
    """Equinoctial elements (a, h, k, p, q, mean longitude), regular at e≈0 and i≈0."""
    inc = math.radians(inc_deg)
    raan = math.radians(raan_deg)
    aop = math.radians(aop_deg)
    ta = math.radians(ta_deg)
    # mean anomaly
    E = math.atan2(math.sqrt(1-ecc**2)*math.sin(ta), ecc + math.cos(ta))
    M = E - ecc*math.sin(E)
    h = ecc * math.sin(aop + raan)
    k = ecc * math.cos(aop + raan)
    p = math.tan(inc/2.0) * math.sin(raan)
    q = math.tan(inc/2.0) * math.cos(raan)
    lam = math.degrees((raan + aop + M) % (2*math.pi))
    return {"sma_km": sma_km, "h": h, "k": k, "p": p, "q": q,
            "mean_lon_deg": lam}


def equinoctial_to_keplerian(sma_km, h, k, p, q, mean_lon_deg) -> dict:
    """Inverse of keplerian_to_equinoctial."""
    ecc = math.sqrt(h**2 + k**2)
    inc = 2.0 * math.atan(math.sqrt(p**2 + q**2))
    raan = math.atan2(p, q)
    aop_raan = math.atan2(h, k)
    aop = aop_raan - raan
    M = math.radians(mean_lon_deg) - aop_raan
    # Kepler: M -> E -> ta
    E = M
    for _ in range(50):
        E = E - (E - ecc*math.sin(E) - M) / (1 - ecc*math.cos(E))
    ta = math.atan2(math.sqrt(1-ecc**2)*math.sin(E), math.cos(E) - ecc)
    return {
        "sma_km": sma_km,
        "ecc": ecc,
        "inc_deg": math.degrees(inc),
        "raan_deg": math.degrees(raan) % 360.0,
        "aop_deg": math.degrees(aop) % 360.0,
        "ta_deg": math.degrees(ta) % 360.0,
    }


APSES = ("periapsis", "apoapsis", "ascending_node", "descending_node")


def time_to_event(state, apsis="periapsis", mu=EARTH_MU_KM3_S2) -> dict:
    """
    Two-body time from a cartesian state [km, km/s] to the next periapsis,
    apoapsis, ascending or descending node.
    """
    if apsis not in APSES:
        raise ValueError(f"apsis '{apsis}' unknown — expected one of {sorted(APSES)}.")
    kep = cartesian_to_keplerian(state, mu)
    sma = kep["sma_km"]
    ecc = kep["ecc"]
    if sma <= 0:
        raise ValueError("Unbound orbit (escape): time to apsis undefined.")

    n = math.sqrt(mu / sma**3)  # mean motion (rad/s)
    period = 2 * math.pi / n
    two_pi = 2 * math.pi

    def ta_to_mean(ta_rad):
        E = 2 * math.atan2(math.sqrt(1 - ecc) * math.sin(ta_rad / 2),
                           math.sqrt(1 + ecc) * math.cos(ta_rad / 2))
        return (E - ecc * math.sin(E)) % two_pi

    m_cur = ta_to_mean(math.radians(kep["ta_deg"]))

    if apsis == "periapsis":
        m_target = 0.0
    elif apsis == "apoapsis":
        m_target = math.pi
    else:
        # Nodes: argument of latitude u = aop + ta = 0 (ascending) or π.
        aop = math.radians(kep["aop_deg"])
        u_target = 0.0 if apsis == "ascending_node" else math.pi
        m_target = ta_to_mean((u_target - aop) % two_pi)

    return {
        "apsis": apsis,
        "time_to_apsis_sec": ((m_target - m_cur) % two_pi) / n,
        "period_sec": period,
        "current_ta_deg": kep["ta_deg"],
        "sma_km": sma,
        "ecc": ecc,
    }
