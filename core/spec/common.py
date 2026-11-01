# core/spec/common.py
"""
Base model and the constrained scalar types every part of the spec shares.

The spec is written by people and by LLMs: unknown fields are rejected (a
typo must fail loudly, not silently fall back to a default), and NaN/inf
never get through.
"""
import re
from typing import Annotated

from pydantic import AfterValidator, BaseModel, ConfigDict, Field

from core.astro import check_identifier, epoch_to_jd, jd_to_gregorian


class BaseSpec(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


# Names that already denote a built-in GMAT object or a script keyword:
# declaring an object with one of them breaks the compiled script.
RESERVED_NAMES = frozenset(name.casefold() for name in (
    "Earth", "Luna", "Moon", "Sun", "Mercury", "Venus", "Mars", "Jupiter",
    "Saturn", "Uranus", "Neptune", "Pluto", "SolarSystem", "SolarSystemBarycenter",
    "EarthMJ2000Eq", "EarthMJ2000Ec", "EarthFixed", "EarthICRF", "TEME",
    "LunaMJ2000Eq", "LunaFixed",
    "DefaultDC", "DefaultProp", "DefaultSC",
    "Create", "GMAT", "BeginMissionSequence", "Propagate", "Maneuver",
    "BeginFiniteBurn", "EndFiniteBurn", "Target", "EndTarget", "Vary",
    "Achieve", "Optimize", "EndOptimize", "Report", "Toggle", "If", "EndIf",
    "While", "EndWhile", "For", "EndFor", "Global", "Stop",
))

# Prefix of the objects and files the compiler adds on its own.
RESERVED_PREFIX = "GMCP_"


def _check_name(name: str) -> str:
    check_identifier(name)
    if name.casefold() in RESERVED_NAMES:
        raise ValueError(f"'{name}' is reserved by GMAT, pick another name (e.g. '{name}_1').")
    if name.casefold().startswith(RESERVED_PREFIX.casefold()):
        raise ValueError(f"'{name}': the prefix '{RESERVED_PREFIX}' is reserved for the "
                         f"objects the compiler adds.")
    return name


Name = Annotated[str, Field(max_length=64), AfterValidator(_check_name)]

_EPOCH_RE = re.compile(
    r"\d{2} (Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec) \d{4} "
    r"\d{2}:\d{2}:\d{2}(\.\d{1,3})?"
)


def _check_epoch(epoch: str) -> str:
    """UTCGregorian, as GMAT writes it; returned with exactly 3 decimals."""
    if not _EPOCH_RE.fullmatch(epoch):
        raise ValueError(
            f"Invalid epoch '{epoch}': expected UTC 'DD Mon YYYY HH:MM:SS.sss', "
            f"e.g. '01 Jan 2026 00:00:00.000'."
        )
    day, mon, year, hms = epoch.split()
    hh, mm, ss = hms.split(":")
    canonical = f"{day} {mon} {year} {hh}:{mm}:{float(ss):06.3f}"
    # Round trip through the Julian date catches 31 Feb, 25:00, 61 s...
    if not 1950 <= int(year) <= 2100 or jd_to_gregorian(epoch_to_jd(canonical)) != canonical:
        raise ValueError(f"Invalid epoch '{epoch}': no such UTC date/time (1950-2100).")
    return canonical


Epoch = Annotated[str, AfterValidator(_check_epoch)]

DEFAULT_EPOCH = "01 Jan 2026 00:00:00.000"


def _check_file(name: str) -> str:
    """Output files stay inside the job folder: a bare file name only."""
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", name) or ".." in name:
        raise ValueError(
            f"Invalid file name '{name}': a bare name such as 'report.txt' "
            f"(letters, digits, '_', '-', '.'; no folders)."
        )
    if name.casefold().startswith(RESERVED_PREFIX.casefold()):
        raise ValueError(f"Invalid file name '{name}': the prefix '{RESERVED_PREFIX}' is "
                         f"reserved for the files the compiler adds.")
    return name


RelFile = Annotated[str, Field(max_length=64), AfterValidator(_check_file)]

Vec3 = Annotated[list[float], Field(min_length=3, max_length=3)]

# Bodies of GMAT's default solar system (planetary ephemeris DE405).
BODIES = ("Earth", "Luna", "Sun", "Mercury", "Venus", "Mars", "Jupiter", "Saturn",
          "Uranus", "Neptune", "Pluto")

# Bodies a mission can orbit: the whole mission is centered on one of them.
CENTRAL_BODIES = ("Earth", "Luna")
DEFAULT_CENTRAL_BODY = "Earth"

# Usual spellings (LLMs write "Moon" or "SUN") mapped to GMAT body names.
BODY_ALIASES = {"MOON": "Luna", "SOL": "Sun", **{b.upper(): b for b in BODIES}}


def normalize_body(body):
    if isinstance(body, str):
        return BODY_ALIASES.get(body.strip().upper(), body)
    return body
