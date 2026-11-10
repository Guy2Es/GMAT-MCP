# core/spec/quantities.py
"""
The quantities a spec can report, stop on or target, and the GMAT parameter
behind each one.

A quantity is written as a string, "<name>[@<qualifier>]":
  - a quantity that depends on a body (sma_km, altitude_km, radius_km...)
    takes a body, the mission's central body by default: "radius_km@Luna" is
    the distance to the Moon's center;
  - one that depends on a frame (x_km, inc_deg, raan_deg...) takes a
    coordinate system, the central body's MJ2000Eq by default:
    "raan_deg@EarthFixed";
  - fuel_kg takes the name of a tank of the spacecraft: "fuel_kg@Tank1".
The canonical spelling (aliases resolved, default qualifier dropped) is also
the name of the column in the results. What the default is depends on the
central body, which a quantity learns from the validation context
({"central_body": ...}, set by load_mission); without one it is the Earth.
"""
from dataclasses import dataclass
from typing import Annotated, Optional

from pydantic import AfterValidator, Field, ValidationInfo

from core.astro import check_identifier
from .common import BODIES, DEFAULT_CENTRAL_BODY, normalize_body

EARTH_FRAMES = ("EarthMJ2000Eq", "EarthMJ2000Ec", "EarthFixed", "EarthICRF")
LUNA_FRAMES = ("LunaMJ2000Eq", "LunaFixed")   # defined by the compiler for a lunar mission
FRAMES = EARTH_FRAMES + LUNA_FRAMES
DEFAULT_BODY = DEFAULT_CENTRAL_BODY
DEFAULT_FRAME = f"{DEFAULT_BODY}MJ2000Eq"

# Equatorial radius of GMAT's bodies (Earth is not WGS-84's 6378.137 km). The
# script cannot read Earth.EquatorialRadius in an expression, hence the constants.
GMAT_EARTH_RADIUS_KM = 6378.1363
GMAT_RADIUS_KM = {"Earth": GMAT_EARTH_RADIUS_KM, "Luna": 1738.2}


def default_frame(central_body: str) -> str:
    return f"{central_body}MJ2000Eq"


def frames_for(central_body: str) -> tuple:
    """Coordinate systems a script can use: the Earth ones are built into GMAT."""
    return FRAMES if central_body == "Luna" else EARTH_FRAMES

# Achieve tolerance when none is given, by unit.
_TOLERANCES = {"km": 1e-3, "km/s": 1e-6, "deg": 1e-5, "": 1e-7, "s": 1e-2, "days": 1e-7,
               "kg": 1e-6, "km2/s2": 1e-6, "km2/s": 1e-3, "rad/s": 1e-12}


@dataclass(frozen=True)
class Quantity:
    name: str
    gmat: str            # parameter name; for a derived quantity, an expression of {s}
    depends: str         # "body", "frame", "tank" or "" (none)
    unit: str
    description: str
    text: bool = False   # a Gregorian epoch: reported, never stopped on or targeted
    derived: bool = False   # no GMAT parameter: can only be targeted (via a variable)

    @property
    def tolerance(self) -> Optional[float]:
        return None if self.text else _TOLERANCES[self.unit]


_Q = Quantity
QUANTITIES = {q.name: q for q in (
    # Time
    _Q("epoch_utc", "UTCGregorian", "", "", "UTC epoch, 'DD Mon YYYY HH:MM:SS.sss'", text=True),
    _Q("epoch_tai", "TAIGregorian", "", "", "TAI epoch", text=True),
    _Q("epoch_tt", "TTGregorian", "", "", "TT epoch", text=True),
    _Q("epoch_tdb", "TDBGregorian", "", "", "TDB epoch", text=True),
    _Q("mjd_utc", "UTCModJulian", "", "days", "UTC modified Julian date (GMAT: JD - 2430000)"),
    _Q("mjd_tai", "TAIModJulian", "", "days", "TAI modified Julian date (GMAT: JD - 2430000)"),
    _Q("mjd_tt", "TTModJulian", "", "days", "TT modified Julian date (GMAT: JD - 2430000)"),
    _Q("mjd_tdb", "TDBModJulian", "", "days", "TDB modified Julian date (GMAT: JD - 2430000)"),
    _Q("elapsed_s", "ElapsedSecs", "", "s", "time since the initial epoch"),
    _Q("elapsed_days", "ElapsedDays", "", "days", "time since the initial epoch"),
    # Cartesian state
    _Q("x_km", "X", "frame", "km", "position X"),
    _Q("y_km", "Y", "frame", "km", "position Y"),
    _Q("z_km", "Z", "frame", "km", "position Z"),
    _Q("vx_km_s", "VX", "frame", "km/s", "velocity X"),
    _Q("vy_km_s", "VY", "frame", "km/s", "velocity Y"),
    _Q("vz_km_s", "VZ", "frame", "km/s", "velocity Z"),
    _Q("speed_km_s", "VMAG", "frame", "km/s", "velocity magnitude"),
    # Orbit
    _Q("sma_km", "SMA", "body", "km", "semi-major axis"),
    _Q("ecc", "ECC", "body", "", "eccentricity"),
    _Q("inc_deg", "INC", "frame", "deg", "inclination"),
    _Q("raan_deg", "RAAN", "frame", "deg", "right ascension of the ascending node"),
    _Q("aop_deg", "AOP", "frame", "deg", "argument of periapsis"),
    _Q("ta_deg", "TA", "body", "deg", "true anomaly"),
    _Q("ma_deg", "MA", "body", "deg", "mean anomaly"),
    _Q("ea_deg", "EA", "body", "deg", "eccentric anomaly"),
    _Q("period_sec", "OrbitPeriod", "body", "s", "orbital period"),
    _Q("mean_motion_rad_s", "MM", "body", "rad/s", "mean motion"),
    _Q("apoapsis_radius_km", "RadApo", "body", "km", "apoapsis radius"),
    _Q("periapsis_radius_km", "RadPer", "body", "km", "periapsis radius"),
    _Q("apoapsis_altitude_km", "{s}.{body}.RadApo - {radius}", "", "km",
       "apoapsis altitude above the central body's equatorial radius", derived=True),
    _Q("periapsis_altitude_km", "{s}.{body}.RadPer - {radius}", "", "km",
       "periapsis altitude above the central body's equatorial radius", derived=True),
    _Q("apoapsis_speed_km_s", "VelApoapsis", "body", "km/s", "speed at apoapsis"),
    _Q("periapsis_speed_km_s", "VelPeriapsis", "body", "km/s", "speed at periapsis"),
    _Q("semilatus_rectum_km", "SemilatusRectum", "body", "km", "semi-latus rectum"),
    _Q("radius_km", "RMAG", "body", "km", "distance to the body's center"),
    _Q("energy_km2_s2", "Energy", "body", "km2/s2", "specific orbital energy"),
    _Q("c3_km2_s2", "C3Energy", "body", "km2/s2", "characteristic energy C3"),
    _Q("angular_momentum_km2_s", "HMAG", "body", "km2/s", "specific angular momentum"),
    _Q("fpa_deg", "FPA", "frame", "deg", "flight path angle (from the local vertical)"),
    _Q("azimuth_deg", "AZI", "frame", "deg", "velocity azimuth"),
    _Q("ra_deg", "RA", "frame", "deg", "right ascension of the position"),
    _Q("dec_deg", "DEC", "frame", "deg", "declination of the position"),
    _Q("rav_deg", "RAV", "frame", "deg", "right ascension of the velocity"),
    _Q("decv_deg", "DECV", "frame", "deg", "declination of the velocity"),
    # Above the body
    _Q("altitude_km", "Altitude", "body", "km", "altitude above the body's ellipsoid"),
    _Q("latitude_deg", "Latitude", "body", "deg", "geodetic latitude"),
    _Q("longitude_deg", "Longitude", "body", "deg", "longitude, body-fixed"),
    _Q("lst_deg", "LST", "body", "deg", "local sidereal time"),
    _Q("beta_angle_deg", "BetaAngle", "body", "deg", "Sun beta angle of the orbit plane"),
    # Mass
    _Q("total_mass_kg", "TotalMass", "", "kg", "dry mass plus every tank"),
    _Q("dry_mass_kg", "DryMass", "", "kg", "dry mass"),
    _Q("fuel_kg", "FuelMass", "tank", "kg", "fuel left in a tank (fuel_kg@<tank>)"),
)}
# Spellings models use for a quantity of another name (the canonical one is kept).
ALIASES = {"epoch": "epoch_utc"}


@dataclass(frozen=True)
class QuantityRef:
    """A parsed quantity string."""
    quantity: Quantity
    qualifier: str       # body, frame or tank; "" when the quantity takes none
    central_body: str = DEFAULT_CENTRAL_BODY

    @property
    def name(self) -> str:
        """Canonical spelling: the central body's default body or frame is left out."""
        default = {"body": self.central_body,
                   "frame": default_frame(self.central_body)}.get(self.quantity.depends, "")
        if self.qualifier == default:
            return self.quantity.name
        return f"{self.quantity.name}@{self.qualifier}"


def parse_quantity(text: str, central_body: str = DEFAULT_CENTRAL_BODY) -> QuantityRef:
    """'raan_deg@EarthFixed' -> QuantityRef; ValueError with the choices otherwise."""
    if not isinstance(text, str):
        raise ValueError("A quantity is a string such as 'sma_km' or 'radius_km@Luna'.")
    name, sep, qualifier = text.strip().partition("@")
    name = ALIASES.get(name, name)
    q = QUANTITIES.get(name)
    if q is None:
        raise ValueError(f"Unknown quantity '{name}' (known: {', '.join(QUANTITIES)}).")
    if q.depends == "body":
        qualifier = normalize_body(qualifier) if sep else central_body
        if qualifier not in BODIES:
            raise ValueError(f"'{text}': unknown body '{qualifier}' (bodies: {', '.join(BODIES)}).")
    elif q.depends == "frame":
        qualifier = qualifier if sep else default_frame(central_body)
        if qualifier not in frames_for(central_body):
            raise ValueError(f"'{text}': unknown coordinate system '{qualifier}' "
                             f"(coordinate systems: {', '.join(frames_for(central_body))}).")
    elif q.depends == "tank":
        if not sep:
            raise ValueError(f"'{text}': say which tank, e.g. 'fuel_kg@Tank1'.")
        check_identifier(qualifier)
    elif sep:
        raise ValueError(f"'{text}': {name} takes no body, coordinate system or tank.")
    return QuantityRef(q, qualifier if q.depends else "", central_body)


def _canonical(context: str):
    def check(text: str, info: ValidationInfo) -> str:
        ref = parse_quantity(text, (info.context or {}).get("central_body", DEFAULT_CENTRAL_BODY))
        q = ref.quantity
        if q.text and context != "report":
            raise ValueError(f"'{text}' is a text epoch: use mjd_utc (or elapsed_s) to "
                             f"{context} on time.")
        if q.derived and context != "achieve":
            raise ValueError(f"'{text}' has no GMAT parameter, it can only be targeted "
                             f"(use apoapsis_radius_km / periapsis_radius_km here).")
        return ref.name
    return check


_DESCRIPTION = ("Quantity name, optionally '@' a body (default: the mission's central "
                "body), a coordinate system (default: its MJ2000Eq, e.g. EarthMJ2000Eq) "
                "or a tank, e.g. 'sma_km', "
                "'radius_km@Luna', 'raan_deg@EarthFixed', 'fuel_kg@Tank1'.")

ReportQuantity = Annotated[str, Field(max_length=100, description=_DESCRIPTION),
                           AfterValidator(_canonical("report"))]
StopQuantity = Annotated[str, Field(max_length=100, description=_DESCRIPTION),
                         AfterValidator(_canonical("stop"))]
TargetQuantity = Annotated[str, Field(max_length=100, description=_DESCRIPTION),
                           AfterValidator(_canonical("achieve"))]


def describe_quantities() -> list:
    """The registry as plain data (list_parameters tool, docs)."""
    takes = {"body": "body (default: the central body)",
             "frame": "coordinate system (default: the central body's MJ2000Eq)",
             "tank": "tank (required)", "": None}
    return [{"name": q.name, "unit": q.unit, "description": q.description,
             "qualifier": takes[q.depends],
             "report": not q.derived, "stop": not (q.text or q.derived), "target": not q.text,
             "default_tolerance": q.tolerance} for q in QUANTITIES.values()]
