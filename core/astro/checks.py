# core/astro/checks.py
"""Basic Keplerian feasibility guardrails."""
from .constants import EARTH_RADIUS_KM


def validate_orbit(sma_km: float, ecc: float, inc_deg: float) -> dict:
    """Periapsis above the atmosphere, closed-orbit eccentricity, valid inclination."""
    issues = []
    warnings = []

    perigee_km = sma_km * (1 - ecc)
    perigee_alt_km = perigee_km - EARTH_RADIUS_KM

    if perigee_alt_km <= 0:
        issues.append(
            f"Periapsis ({perigee_alt_km:.1f} km altitude) below the Earth's surface — impossible orbit."
        )
    elif perigee_alt_km < 150:
        warnings.append(
            f"Low periapsis ({perigee_alt_km:.1f} km altitude) — the orbit decays quickly (drag)."
        )

    if not (0 <= ecc < 1):
        issues.append(f"ECC={ecc} out of [0, 1) — non-closed orbit, not handled by the project propagator.")

    if not (0 <= inc_deg <= 180):
        issues.append(f"INC={inc_deg}° out of [0, 180°].")

    return {
        "sma_km": sma_km,
        "ecc": ecc,
        "inc_deg": inc_deg,
        "perigee_alt_km": perigee_alt_km,
        "feasible": len(issues) == 0,
        "issues": issues,
        "warnings": warnings,
    }
