# core/compiler/gmat_names.py
"""
How each spec quantity is spelled in a GMAT script. Parameters are always
qualified (central body or coordinate system) so that a script never
depends on the spacecraft's own coordinate system, which is TEME for a TLE.
"""
from core.astro import epoch_to_jd
from core.spec.quantities import GMAT_RADIUS_KM, parse_quantity
from core.spec.sequence import EVENT_STOPS

# Columns of the final-state row written for every spacecraft (then one
# "fuel_kg@<tank>" column per tank).
FINAL_FIELDS = [
    "epoch_utc", "x_km", "y_km", "z_km", "vx_km_s", "vy_km_s", "vz_km_s",
    "sma_km", "ecc", "inc_deg", "raan_deg", "aop_deg", "ta_deg", "total_mass_kg",
]

# GMAT's modified Julian date is JD - 2430000 (not the usual JD - 2400000.5).
GMAT_MJD_OFFSET = 2430000.0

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


def parameter(quantity: str, s: str, central: str = "Earth") -> str:
    """
    GMAT parameter (or expression, for a derived quantity) of spacecraft s;
    a quantity with no body or coordinate system is relative to `central`.
    """
    ref = parse_quantity(quantity, central)
    q = ref.quantity
    if q.derived:
        return q.gmat.format(s=s, body=central, radius=GMAT_RADIUS_KM[central])
    if q.depends:
        return f"{s}.{ref.qualifier}.{q.gmat}"
    return f"{s}.{q.gmat}"


def gmat_mjd(epoch: str) -> float:
    """
    UTCGregorian epoch -> GMAT UTCModJulian. Midnight is exact in a double,
    the time of day is added after the offset to keep the sub-millisecond.
    """
    date, time = epoch.rsplit(" ", 1)
    hh, mm, ss = time.split(":")
    midnight = epoch_to_jd(f"{date} 00:00:00.000") - GMAT_MJD_OFFSET
    return midnight + (int(hh) * 3600 + int(mm) * 60 + float(ss)) / 86400.0


def _stop(stop, s: str, sign: str, central: str) -> str:
    if stop.type == "duration":
        return f"{s}.ElapsedSecs = {sign}{fmt(stop.seconds)}"
    if stop.type == "elapsed_days":
        return f"{s}.ElapsedDays = {sign}{fmt(stop.days)}"
    if stop.type == "apsis":
        event = "Apoapsis" if stop.apsis == "apoapsis" else "Periapsis"
        body = stop.body or central
        # GMAT's bare Apoapsis/Periapsis is the Earth's, whatever the mission's
        # central body: any other body has to be named.
        return f"{s}.{event}" if body == "Earth" else f"{s}.{body}.{event}"
    if stop.type == "altitude":
        return f"{s}.{central}.Altitude = {fmt(stop.altitude_km)}"
    if stop.type == "parameter":
        return f"{parameter(stop.quantity, s, central)} = {fmt(stop.value)}"
    if stop.type == "epoch":
        return f"{s}.UTCModJulian = {fmt(gmat_mjd(stop.epoch))}"
    raise ValueError(f"Unknown stop condition '{stop.type}'.")


def stop_condition(cmd, central: str = "Earth") -> str:
    """Body of the braces of a Propagate command: GMAT stops on the first one met."""
    sign = "-" if cmd.direction == "backward" else ""
    whose = [getattr(stop, "spacecraft", None) or cmd.spacecraft[0] for stop in cmd.stops]
    stops = [_stop(stop, s, sign, central) for stop, s in zip(cmd.stops, whose)]
    # An event may never happen: the elapsed-days guard bounds the propagation.
    if any(stop.type in EVENT_STOPS for stop in cmd.stops):
        stops.append(f"{whose[0]}.ElapsedDays = {sign}{fmt(cmd.max_days)}")
    return ", ".join(stops)
