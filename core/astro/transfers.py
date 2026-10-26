# core/astro/transfers.py
"""Two-body transfers: Hohmann, bi-elliptic, plane change, escape, Lambert."""
import math

from .constants import EARTH_MU_KM3_S2, EARTH_RADIUS_KM


def hohmann(r1_km: float, r2_km: float) -> dict:
    """Hohmann transfer between two coplanar circular orbits (radii, not altitudes)."""
    r1, r2 = r1_km, r2_km
    mu = EARTH_MU_KM3_S2

    if min(r1, r2) <= EARTH_RADIUS_KM:
        raise ValueError(
            f"Radius below the Earth's radius ({EARTH_RADIUS_KM} km): these look "
            f"like altitudes. Pass radii = altitude + {EARTH_RADIUS_KM}."
        )

    a_transfer = (r1 + r2) / 2

    v_circ1 = math.sqrt(mu / r1)
    v_transfer_p = math.sqrt(mu * (2 / r1 - 1 / a_transfer))
    delta_v1 = abs(v_transfer_p - v_circ1)

    v_circ2 = math.sqrt(mu / r2)
    v_transfer_a = math.sqrt(mu * (2 / r2 - 1 / a_transfer))
    delta_v2 = abs(v_circ2 - v_transfer_a)

    transfer_time_sec = math.pi * math.sqrt(a_transfer**3 / mu)

    return {
        "from_sma_km": r1,
        "to_sma_km": r2,
        "transfer_sma_km": a_transfer,
        "delta_v1_km_s": delta_v1,
        "delta_v2_km_s": delta_v2,
        "delta_v_total_km_s": delta_v1 + delta_v2,
        "transfer_time_sec": transfer_time_sec,
    }


def bielliptic(r1_km: float, r2_km: float, rb_km: float) -> dict:
    """Bi-elliptic transfer through apoapsis rb (>= r2), compared to the Hohmann."""
    mu = EARTH_MU_KM3_S2
    if rb_km < r2_km:
        raise ValueError("rb_km must be >= r2_km for a bi-elliptic transfer.")
    a1 = (r1_km + rb_km) / 2.0
    a2 = (rb_km + r2_km) / 2.0
    vc1 = math.sqrt(mu / r1_km)
    vc2 = math.sqrt(mu / r2_km)
    vp1 = math.sqrt(mu * (2.0 / r1_km - 1.0 / a1))
    va1 = math.sqrt(mu * (2.0 / rb_km - 1.0 / a1))
    vp2 = math.sqrt(mu * (2.0 / rb_km - 1.0 / a2))
    va2 = math.sqrt(mu * (2.0 / r2_km - 1.0 / a2))
    dv1 = vp1 - vc1
    dv2 = vp2 - va1
    dv3 = va2 - vc2  # negative = braking at arrival
    total = abs(dv1) + abs(dv2) + abs(dv3)

    # Reference Hohmann for comparison.
    ah = (r1_km + r2_km) / 2.0
    vph = math.sqrt(mu * (2.0 / r1_km - 1.0 / ah))
    vah = math.sqrt(mu * (2.0 / r2_km - 1.0 / ah))
    hohmann_total = abs(vph - vc1) + abs(vc2 - vah)

    return {
        "delta_v1_km_s": dv1,
        "delta_v2_km_s": dv2,
        "delta_v3_km_s": dv3,
        "total_delta_v_km_s": total,
        "hohmann_total_delta_v_km_s": hohmann_total,
        "recommended": "bielliptic" if total < hohmann_total else "hohmann",
        "savings_km_s": hohmann_total - total,
    }


def plane_change(r_km: float, delta_inc_deg: float, sma_target_km: float = None) -> dict:
    """
    Plane change on a circular orbit; with sma_target_km, also the combined
    maneuver (plane + energy at the same point) against the split sequence.
    """
    mu = EARTH_MU_KM3_S2
    di = math.radians(delta_inc_deg)
    v1 = math.sqrt(mu / r_km)
    pure_plane_dv = 2.0 * v1 * math.sin(di / 2.0)
    result = {
        "orbital_velocity_km_s": v1,
        "pure_plane_change_dv_km_s": pure_plane_dv,
    }
    if sma_target_km is not None:
        v2 = math.sqrt(mu * (2.0 / r_km - 1.0 / sma_target_km))
        combined = math.sqrt(v1**2 + v2**2 - 2.0 * v1 * v2 * math.cos(di))
        sequential = abs(v2 - v1) + pure_plane_dv
        result.update({
            "transfer_velocity_km_s": v2,
            "combined_dv_km_s": combined,
            "sequential_dv_km_s": sequential,
            "recommended": "combined" if combined < sequential else "sequential",
            "savings_km_s": sequential - combined,
        })
    return result


def escape_velocity(alt_km: float) -> dict:
    """Escape and circular velocities at an altitude above the Earth."""
    r = EARTH_RADIUS_KM + alt_km
    mu = EARTH_MU_KM3_S2

    return {
        "alt_km": alt_km,
        "radius_km": r,
        "escape_velocity_km_s": math.sqrt(2 * mu / r),
        "circular_velocity_km_s": math.sqrt(mu / r),
    }


def _stumpff(psi):
    if psi > 1e-6:
        sq = math.sqrt(psi)
        c2 = (1 - math.cos(sq)) / psi
        c3 = (sq - math.sin(sq)) / (sq**3)
    elif psi < -1e-6:
        sq = math.sqrt(-psi)
        c2 = (1 - math.cosh(sq)) / psi
        c3 = (math.sinh(sq) - sq) / (sq**3)
    else:
        c2, c3 = 0.5, 1.0 / 6.0
    return c2, c3


def lambert(r1_km, r2_km, tof_sec: float, mu_km3_s2: float = EARTH_MU_KM3_S2,
            prograde: bool = True) -> dict:
    """
    Lambert's problem (universal variables, single revolution): the transfer
    joining two positions in a time of flight, as departure / arrival velocities.
    """
    mu = mu_km3_s2
    r1 = list(map(float, r1_km))
    r2 = list(map(float, r2_km))
    r1n = math.sqrt(sum(c*c for c in r1))
    r2n = math.sqrt(sum(c*c for c in r2))
    cz = r1[0]*r2[1] - r1[1]*r2[0]
    cos_dnu = max(-1.0, min(1.0, (r1[0]*r2[0]+r1[1]*r2[1]+r1[2]*r2[2])/(r1n*r2n)))
    dnu = math.acos(cos_dnu)
    if prograde:
        if cz < 0:
            dnu = 2*math.pi - dnu
    else:
        if cz >= 0:
            dnu = 2*math.pi - dnu

    A = math.sin(dnu) * math.sqrt(r1n * r2n / (1 - math.cos(dnu)))
    if abs(A) < 1e-12:
        raise ValueError("Degenerate geometry (A≈0): Lambert unsolvable.")

    psi = 0.0
    c2, c3 = 0.5, 1.0/6.0
    psi_up, psi_low = 4*math.pi**2, -4*math.pi
    tof_calc = 0.0
    y = r1n + r2n
    for _ in range(1000):
        y = r1n + r2n + A * (psi*c3 - 1) / math.sqrt(c2)
        if A > 0 and y < 0:
            # raise psi_low until y >= 0
            while y < 0:
                psi_low += 0.1
                psi = psi_low
                c2, c3 = _stumpff(psi)
                y = r1n + r2n + A * (psi*c3 - 1) / math.sqrt(c2)
        chi = math.sqrt(y / c2)
        tof_calc = (chi**3 * c3 + A * math.sqrt(y)) / math.sqrt(mu)
        if abs(tof_calc - tof_sec) < 1e-6 * max(1.0, tof_sec):
            break
        if tof_calc <= tof_sec:
            psi_low = psi
        else:
            psi_up = psi
        psi = (psi_up + psi_low) / 2.0
        c2, c3 = _stumpff(psi)
    else:
        # Single-revolution solver only: a time of flight it cannot reach
        # must not come back as a silently wrong solution.
        raise ValueError(
            f"Lambert did not converge (achieved tof {tof_calc:.3f} s vs "
            f"{tof_sec:.3f} s requested); multi-revolution transfers are "
            f"not supported."
        )

    f = 1 - y / r1n
    g = A * math.sqrt(y / mu)
    gdot = 1 - y / r2n
    v1 = [(r2[i] - f*r1[i]) / g for i in range(3)]
    v2 = [(gdot*r2[i] - r1[i]) / g for i in range(3)]
    return {
        "v1_km_s": v1,
        "v2_km_s": v2,
        "v1_mag_km_s": math.sqrt(sum(c*c for c in v1)),
        "v2_mag_km_s": math.sqrt(sum(c*c for c in v2)),
        "transfer_angle_deg": math.degrees(dnu),
        "tof_achieved_sec": tof_calc,
    }
