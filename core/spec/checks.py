# core/spec/checks.py
"""
Warnings that do not invalidate a spec (it is still runnable), and the
propellant budget the compiler needs: GMAT refuses a negative tank mass,
so a finite burn has to stop when its tank runs dry.
"""
from core.astro import EARTH_RADIUS_KM, MU, cartesian_to_keplerian, parse_tle
from .mission import Mission, iter_commands
from .quantities import GMAT_RADIUS_KM


def fuel_plan(mission: Mission) -> list:
    """
    Walks the top-level finite burns in order, draining each tank by
    mass_flow * duration. Returns one entry per burn:
    {"path", "name", "tank", "requested_s", "effective_s", "fuel_left_kg"}.
    """
    fuel = {(sc.name, t.name): t.fuel_mass_kg for sc in mission.spacecraft for t in sc.tanks}
    plan = []
    for path, cmd in iter_commands(mission.sequence):
        if cmd.type != "finite_burn":
            continue
        thr = mission.spacecraft_named(cmd.spacecraft).thruster(cmd.thruster)
        key = (cmd.spacecraft, thr.tank)
        effective = min(cmd.duration_s, fuel[key] / thr.mass_flow_kg_s)
        fuel[key] = max(0.0, fuel[key] - effective * thr.mass_flow_kg_s)
        plan.append({"path": path, "name": cmd.name, "tank": thr.tank,
                     "requested_s": cmd.duration_s, "effective_s": effective,
                     "fuel_left_kg": fuel[key]})
    return plan


def _periapsis_radius_km(sc, mu) -> float:
    st = sc.state
    if st.type == "keplerian":
        return st.sma_km * (1 - st.ecc)
    if st.type == "tle":
        tle = parse_tle(st.line1, st.line2)
        return tle["sma_km"] * (1 - tle["ecc"])
    # TEME and MJ2000Eq differ by a rotation of a fraction of a degree:
    # irrelevant for a periapsis radius.
    kep = cartesian_to_keplerian(st.position_km + st.velocity_km_s, mu)
    return kep["sma_km"] * (1 - kep["ecc"])


def check(mission: Mission) -> list:
    """Human-readable warnings: suspicious but valid inputs."""
    warnings = []
    body = mission.central_body
    radius = EARTH_RADIUS_KM if body == "Earth" else GMAT_RADIUS_KM[body]
    mu = MU["Earth" if body == "Earth" else "Moon"]
    for i, sc in enumerate(mission.spacecraft):
        rp = _periapsis_radius_km(sc, mu)
        if rp < radius:
            warnings.append(f"spacecraft[{i}] '{sc.name}': periapsis {rp - radius:.1f} km "
                            f"below the surface — the orbit hits the {body}.")
        elif body == "Earth" and rp < radius + 100:
            warnings.append(f"spacecraft[{i}] '{sc.name}': periapsis altitude "
                            f"{rp - radius:.1f} km, below 100 km (reentry).")

    for entry in fuel_plan(mission):
        if entry["effective_s"] < entry["requested_s"]:
            if entry["effective_s"] == 0:
                what = "the tank is already empty, the burn does nothing"
            else:
                what = f"it stops after {entry['effective_s']:.2f} s"
            warnings.append(f"{entry['path']} '{entry['name']}': tank '{entry['tank']}' runs dry "
                            f"— {what} instead of {entry['requested_s']:g} s.")

    for path, cmd in iter_commands(mission.sequence):
        if cmd.type == "impulsive_burn":
            dv = sum(c * c for c in cmd.delta_v_km_s) ** 0.5
            if dv > 10:
                warnings.append(f"{path} '{cmd.name}': delta-v {dv:.2f} km/s — km/s, not m/s?")
    return warnings
