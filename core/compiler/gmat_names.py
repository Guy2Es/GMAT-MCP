# core/compiler/gmat_names.py
"""
How each spec quantity is spelled in a GMAT script. Parameters are always
qualified (central body or coordinate system) so that a script never
depends on the spacecraft's own coordinate system, which is TEME for a TLE.
"""

# Report fields -> GMAT parameter, "{s}" being the spacecraft.
REPORT_PARAMS = {
    "epoch_utc": "{s}.UTCGregorian",
    "elapsed_s": "{s}.ElapsedSecs",
    "x_km": "{s}.EarthMJ2000Eq.X",
    "y_km": "{s}.EarthMJ2000Eq.Y",
    "z_km": "{s}.EarthMJ2000Eq.Z",
    "vx_km_s": "{s}.EarthMJ2000Eq.VX",
    "vy_km_s": "{s}.EarthMJ2000Eq.VY",
    "vz_km_s": "{s}.EarthMJ2000Eq.VZ",
    "sma_km": "{s}.Earth.SMA",
    "ecc": "{s}.Earth.ECC",
    "inc_deg": "{s}.EarthMJ2000Eq.INC",
    "raan_deg": "{s}.EarthMJ2000Eq.RAAN",
    "aop_deg": "{s}.EarthMJ2000Eq.AOP",
    "ta_deg": "{s}.Earth.TA",
    "altitude_km": "{s}.Earth.Altitude",
    "total_mass_kg": "{s}.TotalMass",
}

# Columns of the final-state row written for every spacecraft (then one
# "fuel_kg:<tank>" column per tank).
FINAL_FIELDS = [
    "epoch_utc", "x_km", "y_km", "z_km", "vx_km_s", "vy_km_s", "vz_km_s",
    "sma_km", "ecc", "inc_deg", "raan_deg", "aop_deg", "ta_deg", "total_mass_kg",
]

# Achieve quantities that are a GMAT parameter as such.
TARGET_PARAMS = {
    "apoapsis_radius_km": "{s}.Earth.RadApo",
    "periapsis_radius_km": "{s}.Earth.RadPer",
    "sma_km": "{s}.Earth.SMA",
    "ecc": "{s}.Earth.ECC",
    "period_sec": "{s}.Earth.OrbitPeriod",
    "inc_deg": "{s}.EarthMJ2000Eq.INC",
}

# Equatorial radius of GMAT's Earth (not WGS-84's 6378.137 km). The script
# cannot read Earth.EquatorialRadius in an expression, hence the constant.
GMAT_EARTH_RADIUS_KM = 6378.1363

# Altitudes have no GMAT parameter: a variable is computed from the radius.
ALTITUDE_GOALS = {
    "apoapsis_altitude_km": f"{{s}}.Earth.RadApo - {GMAT_EARTH_RADIUS_KM}",
    "periapsis_altitude_km": f"{{s}}.Earth.RadPer - {GMAT_EARTH_RADIUS_KM}",
}

# Bounds written when a Vary gives none: GMAT's default Lower is 0, which
# would forbid a negative delta-v.
UNBOUNDED = 1e30


def fmt(value) -> str:
    """Shortest exact spelling of a number (repr round-trips a float)."""
    if isinstance(value, bool):
        raise TypeError("booleans are not numbers in a GMAT script")
    if isinstance(value, int):
        return str(value)
    return repr(float(value))


def stop_condition(stop, default_sc: str, max_days: float) -> str:
    """Body of the braces of a Propagate command."""
    s = getattr(stop, "spacecraft", None) or default_sc
    if stop.type == "duration":
        return f"{s}.ElapsedSecs = {fmt(stop.seconds)}"
    if stop.type == "elapsed_days":
        return f"{s}.ElapsedDays = {fmt(stop.days)}"
    # Event stops: GMAT stops on the first condition met, the elapsed-days
    # guard bounds an event that never happens.
    guard = f"{s}.ElapsedDays = {fmt(max_days)}"
    if stop.type == "apsis":
        return f"{s}.{'Apoapsis' if stop.apsis == 'apoapsis' else 'Periapsis'}, {guard}"
    if stop.type == "altitude":
        return f"{s}.Earth.Altitude = {fmt(stop.altitude_km)}, {guard}"
    raise ValueError(f"Unknown stop condition '{stop.type}'.")
