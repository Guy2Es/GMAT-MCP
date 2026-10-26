# core/astro/timescales.py
"""UTCGregorian epochs, Julian dates and sidereal time."""
import math

_MONTHS = {"Jan": 1, "Feb": 2, "Mar": 3, "Apr": 4, "May": 5, "Jun": 6,
           "Jul": 7, "Aug": 8, "Sep": 9, "Oct": 10, "Nov": 11, "Dec": 12}


def epoch_to_jd(epoch: str) -> float:
    """
    Converts a GMAT UTCGregorian epoch ('01 Jan 2026 00:00:00.000')
    to a Julian date. Manual parsing rather than strptime('%b') so as not
    to depend on the process locale (GMAT months always in English).
    """
    day_s, month_s, year_s, time_s = epoch.strip().split()
    day, month, year = int(day_s), _MONTHS[month_s], int(year_s)
    hh, mm, ss = time_s.split(":")
    day_frac = (int(hh) + int(mm) / 60 + float(ss) / 3600) / 24

    # Standard Gregorian -> JD algorithm (Meeus)
    if month <= 2:
        year -= 1
        month += 12
    a = year // 100
    b = 2 - a + a // 4
    jd0 = int(365.25 * (year + 4716)) + int(30.6001 * (month + 1)) + day + b - 1524.5
    return jd0 + day_frac


def jd_to_gregorian(jd: float) -> str:
    """
    Converts a Julian date to a GMAT UTCGregorian string
    ('01 Jan 2026 00:00:00.000'). Inverse of epoch_to_jd (Meeus algorithm).
    """
    jd += 0.5
    z = int(jd)
    # Round to the millisecond BEFORE splitting into h/m/s, otherwise
    # 59.9999 s is printed as "60.000" -- an epoch GMAT rejects.
    ms = round((jd - z) * 86400000.0)
    if ms >= 86400000:
        z += 1
        ms -= 86400000
    if z < 2299161:
        a = z
    else:
        alpha = int((z - 1867216.25) / 36524.25)
        a = z + 1 + alpha - alpha // 4
    b = a + 1524
    c = int((b - 122.1) / 365.25)
    d = int(365.25 * c)
    e = int((b - d) / 30.6001)
    day = b - d - int(30.6001 * e)
    month = e - 1 if e < 14 else e - 13
    year = c - 4716 if month > 2 else c - 4715

    hh, rem = divmod(ms, 3600000)
    mm, rem = divmod(rem, 60000)
    ss = rem / 1000.0
    month_name = [k for k, v in _MONTHS.items() if v == month][0]
    return f"{day:02d} {month_name} {year} {hh:02d}:{mm:02d}:{ss:06.3f}"


def gmst_rad(jd_ut1: float) -> float:
    """
    Greenwich mean sidereal time (IAU 1982 formula, cf. Vallado).
    UTC is treated as UT1 (difference < 0.9 s, negligible here).
    """
    t = (jd_ut1 - 2451545.0) / 36525.0
    gmst_sec = (67310.54841
                + (876600.0 * 3600 + 8640184.812866) * t
                + 0.093104 * t**2
                - 6.2e-6 * t**3)
    return math.radians((gmst_sec % 86400.0) / 240.0)


def subpoint(position_km, theta_rad: float):
    """
    Geocentric (lat, lon) in degrees under an inertial position, the Earth
    being rotated by theta (GMST); lon in [-180, 180).
    """
    rx, ry, rz = position_km[:3]
    r = math.sqrt(rx**2 + ry**2 + rz**2)
    lon = math.degrees(math.atan2(ry, rx) - theta_rad)
    lon = (lon + 180.0) % 360.0 - 180.0  # normalize to ±180°
    return math.degrees(math.asin(rz / r)), lon


# TAI - UTC (s) from each date on (IERS Bulletin C; unchanged since 2017).
LEAP_SECONDS = [
    ("01 Jan 1972", 10.0), ("01 Jul 1972", 11.0), ("01 Jan 1973", 12.0),
    ("01 Jan 1974", 13.0), ("01 Jan 1975", 14.0), ("01 Jan 1976", 15.0),
    ("01 Jan 1977", 16.0), ("01 Jan 1978", 17.0), ("01 Jan 1979", 18.0),
    ("01 Jan 1980", 19.0), ("01 Jul 1981", 20.0), ("01 Jul 1982", 21.0),
    ("01 Jul 1983", 22.0), ("01 Jul 1985", 23.0), ("01 Jan 1988", 24.0),
    ("01 Jan 1990", 25.0), ("01 Jan 1991", 26.0), ("01 Jul 1992", 27.0),
    ("01 Jul 1993", 28.0), ("01 Jul 1994", 29.0), ("01 Jan 1996", 30.0),
    ("01 Jul 1997", 31.0), ("01 Jan 1999", 32.0), ("01 Jan 2006", 33.0),
    ("01 Jan 2009", 34.0), ("01 Jul 2012", 35.0), ("01 Jul 2015", 36.0),
    ("01 Jan 2017", 37.0),
]


def convert_time(epoch_utc: str, to_scale: str = "TT") -> dict:
    """UTC epoch to TAI (UTC + ΔAT) or TT (TAI + 32.184 s)."""
    scale = to_scale.upper()
    if scale not in ("TT", "TAI"):
        raise ValueError("to_scale must be 'TT' or 'TAI'.")
    jd_utc = epoch_to_jd(epoch_utc)
    delta_at = None
    for start, value in LEAP_SECONDS:
        if jd_utc >= epoch_to_jd(f"{start} 00:00:00.000"):
            delta_at = value
    if delta_at is None:
        raise ValueError("Epochs before 01 Jan 1972 (pre leap-second UTC) are not supported.")
    offset = delta_at if scale == "TAI" else delta_at + 32.184
    jd_out = jd_utc + offset / 86400.0
    return {
        "epoch_utc": epoch_utc,
        "scale": scale,
        "offset_sec": offset,
        "epoch_converted": jd_to_gregorian(jd_out),
        "jd_converted": jd_out,
    }
