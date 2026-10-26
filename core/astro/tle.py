# core/astro/tle.py
"""Two-line element sets, read with SGP4 (pure Python, no GMAT)."""
import math

from .constants import EARTH_MU_KM3_S2
from .timescales import epoch_to_jd, jd_to_gregorian


def _satrec(line1: str, line2: str):
    from sgp4.api import Satrec
    try:
        return Satrec.twoline2rv(line1.strip(), line2.strip())
    except Exception as exc:  # sgp4 raises ValueError/IndexError on bad lines
        raise ValueError(f"Unreadable TLE: {exc}") from None


def parse_tle(line1: str, line2: str) -> dict:
    """
    Reads a TLE (2 lines) and returns its mean elements (SGP4), without
    creating anything in GMAT. The semi-major axis is derived from the
    mean motion.
    """
    sat = _satrec(line1, line2)

    n_rad_min = sat.no_kozai      # mean motion (rad/min)
    n_rad_s = n_rad_min / 60.0
    sma_km = (EARTH_MU_KM3_S2 / n_rad_s**2) ** (1.0 / 3.0)
    period_sec = 2 * math.pi / n_rad_s

    jd_epoch = sat.jdsatepoch + sat.jdsatepochF
    return {
        "norad_id": sat.satnum,
        "epoch_utc": jd_to_gregorian(jd_epoch),
        "epoch_jd": jd_epoch,
        "inc_deg": math.degrees(sat.inclo),
        "raan_deg": math.degrees(sat.nodeo),
        "ecc": sat.ecco,
        "aop_deg": math.degrees(sat.argpo),
        "mean_anomaly_deg": math.degrees(sat.mo),
        "mean_motion_rev_day": n_rad_min * 1440.0 / (2 * math.pi),
        "sma_km": sma_km,
        "period_sec": period_sec,
        "bstar": sat.bstar,
    }


def tle_state_teme(line1: str, line2: str) -> dict:
    """
    SGP4 state at the TLE epoch, in the TEME frame (km, km/s). The frame
    change to EarthMJ2000Eq is left to GMAT, which knows TEME exactly.

    The epoch is given to the millisecond: the state is computed at that
    rounded epoch, so that the two match (the exact TLE epoch would put the
    state up to ~4 m off in LEO).
    """
    sat = _satrec(line1, line2)
    jd, fr = sat.jdsatepoch, sat.jdsatepochF
    epoch = jd_to_gregorian(jd + fr)
    err, r, v = sat.sgp4(jd, fr + (epoch_to_jd(epoch) - (jd + fr)))
    if err != 0:
        raise ValueError(f"SGP4 propagation failed (code {err}) at the TLE epoch.")
    return {
        "epoch": epoch,
        "position_km": list(r),
        "velocity_km_s": list(v),
        "norad_id": sat.satnum,
    }
