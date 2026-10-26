# core/astro/propulsion.py
"""Rocket equation."""
import math

from .constants import STANDARD_GRAVITY_M_S2


def tsiolkovsky(delta_v_km_s=None, isp_s=300.0, mass_initial_kg=None,
                mass_final_kg=None, propellant_kg=None) -> dict:
    """
    Solves the missing quantity (delta-v or a mass) from the others for a
    given Isp. The delta-v is in km/s, converted to m/s in the exponential.
    """
    ve = isp_s * STANDARD_GRAVITY_M_S2  # m/s
    mi, mf, mp = mass_initial_kg, mass_final_kg, propellant_kg
    if mi is not None and mp is not None and mf is None:
        mf = mi - mp
    elif mf is not None and mp is not None and mi is None:
        mi = mf + mp

    if delta_v_km_s is None:
        if mi is None or mf is None:
            raise ValueError("Provide two of the three masses to compute the delta-v.")
        dv = ve * math.log(mi / mf) / 1000.0
        return {"delta_v_km_s": dv, "delta_v_m_s": dv*1000,
                "mass_initial_kg": mi, "mass_final_kg": mf,
                "propellant_kg": mi - mf, "isp_s": isp_s}
    dv_ms = delta_v_km_s * 1000.0
    ratio = math.exp(dv_ms / ve)  # mi/mf
    if mi is not None:
        mf = mi / ratio
    elif mf is not None:
        mi = mf * ratio
    else:
        raise ValueError("Provide at least one mass (initial or final).")
    return {"delta_v_km_s": delta_v_km_s, "mass_ratio": ratio,
            "mass_initial_kg": mi, "mass_final_kg": mf,
            "propellant_kg": mi - mf, "isp_s": isp_s}
