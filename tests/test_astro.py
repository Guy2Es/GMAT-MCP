# tests/test_astro.py
"""Pure-Python calculations (core.astro): time, elements, transfers. No GMAT import."""
import math

import pytest

from core import astro

MU = astro.EARTH_MU_KM3_S2


# --- Time -------------------------------------------------------------------

def test_j2000_epoch():
    assert astro.epoch_to_jd("01 Jan 2000 12:00:00.000") == pytest.approx(2451545.0, abs=1e-9)


@pytest.mark.parametrize("epoch", [
    "01 Jan 2026 00:00:00.000", "29 Feb 2024 13:45:12.345", "31 Dec 1999 23:59:59.000",
])
def test_gregorian_round_trip(epoch):
    assert astro.jd_to_gregorian(astro.epoch_to_jd(epoch)) == epoch


def test_gregorian_never_prints_60_seconds():
    assert astro.jd_to_gregorian(astro.epoch_to_jd("01 Jan 2026 23:59:59.9999")) == \
        "02 Jan 2026 00:00:00.000"


def test_convert_time_uses_leap_second_table():
    assert astro.convert_time("01 Jan 2010 00:00:00.000", "TAI")["offset_sec"] == 34.0
    assert astro.convert_time("01 Jan 2026 00:00:00.000", "TT")["offset_sec"] == \
        pytest.approx(69.184)
    with pytest.raises(ValueError):
        astro.convert_time("01 Jan 1970 00:00:00.000", "TAI")
    with pytest.raises(ValueError, match="to_scale"):
        astro.convert_time("01 Jan 2026 00:00:00.000", "UT1")


@pytest.mark.parametrize("position, theta, expected", [
    ([7000, 0, 0], 0.0, (0.0, 0.0)),
    ([7000, 0, 0], math.pi / 2, (0.0, -90.0)),
    ([-7000, 0, 0], 0.0, (0.0, -180.0)),
    ([0, 0, 7000], 0.0, (90.0, 0.0)),
])
def test_subpoint(position, theta, expected):
    assert astro.subpoint(position, theta) == pytest.approx(expected, abs=1e-12)


# --- Element conversions ----------------------------------------------------

def test_cartesian_to_keplerian_circular():
    r = 7000.0
    kep = astro.cartesian_to_keplerian([r, 0, 0, 0, math.sqrt(MU / r), 0])
    assert kep["sma_km"] == pytest.approx(r)
    assert kep["ecc"] == pytest.approx(0.0, abs=1e-12)
    assert kep["inc_deg"] == pytest.approx(0.0, abs=1e-12)
    assert kep["orbit_type"] == "elliptical"


def test_cartesian_to_keplerian_escape():
    r = 7000.0
    kep = astro.cartesian_to_keplerian([r, 0, 0, 0, 1.2 * math.sqrt(2 * MU / r), 0])
    assert kep["orbit_type"] == "hyperbolic"
    assert kep["sma_km"] < 0


def test_wrap360_folds_numerical_noise():
    assert astro.wrap360(360.0 - 1e-14) == 0.0
    assert astro.wrap360(-90.0) == 270.0
    assert astro.wrap360(359.5) == 359.5


def test_equinoctial_round_trip():
    eq = astro.keplerian_to_equinoctial(7000, 0.1, 30, 40, 50, 60)
    kep = astro.equinoctial_to_keplerian(**eq)
    for key, expected in [("ecc", 0.1), ("inc_deg", 30), ("raan_deg", 40),
                          ("aop_deg", 50), ("ta_deg", 60)]:
        assert kep[key] == pytest.approx(expected, abs=1e-9)


def test_time_to_apsis_from_periapsis():
    a, e = 8000.0, 0.1
    rp = a * (1 - e)
    state = [rp, 0, 0, 0, math.sqrt(MU * (2 / rp - 1 / a)), 0]
    period = 2 * math.pi * math.sqrt(a**3 / MU)
    apo = astro.time_to_event(state, "apoapsis")
    assert apo["period_sec"] == pytest.approx(period)
    assert apo["time_to_apsis_sec"] == pytest.approx(period / 2)
    assert astro.time_to_event(state, "periapsis")["time_to_apsis_sec"] == \
        pytest.approx(0.0, abs=1e-6)


def test_time_to_nodes_on_an_inclined_circular_orbit():
    r, inc = 7000.0, math.radians(45)
    v = math.sqrt(MU / r)
    state = [r, 0, 0, 0, v * math.cos(inc), v * math.sin(inc)]   # at the ascending node
    period = 2 * math.pi * math.sqrt(r**3 / MU)
    assert astro.time_to_event(state, "descending_node")["time_to_apsis_sec"] == \
        pytest.approx(period / 2)
    assert astro.time_to_event(state, "ascending_node")["time_to_apsis_sec"] == \
        pytest.approx(0.0, abs=1e-6)


def test_time_to_apsis_rejects_unbound_orbits_and_unknown_events():
    r = 7000.0
    with pytest.raises(ValueError, match="Unbound"):
        astro.time_to_event([r, 0, 0, 0, 1.2 * math.sqrt(2 * MU / r), 0])
    with pytest.raises(ValueError, match="unknown"):
        astro.time_to_event([r, 0, 0, 0, math.sqrt(MU / r), 0], "perigee")


# --- Names --------------------------------------------------------------------

@pytest.mark.parametrize("name", ["Sat 1", "1Sat", "Sat-1", ""])
def test_invalid_names_rejected(name):
    with pytest.raises(ValueError):
        astro.check_identifier(name)


def test_valid_name_accepted():
    astro.check_identifier("Sat_1")


# --- Transfers and propulsion ---------------------------------------------------

def test_hohmann_leo_geo():
    res = astro.hohmann(6778.137, 42164.0)
    assert res["delta_v_total_km_s"] == pytest.approx(3.854, abs=1e-3)
    assert res["transfer_time_sec"] / 3600 == pytest.approx(5.29, abs=0.01)


def test_hohmann_rejects_altitudes():
    with pytest.raises(ValueError, match="altitudes"):
        astro.hohmann(400, 35786)


def test_lambert_quarter_circular_orbit():
    r = 7000.0
    vc = math.sqrt(MU / r)
    period = 2 * math.pi * math.sqrt(r**3 / MU)
    res = astro.lambert([r, 0, 0], [0, r, 0], period / 4)
    assert res["v1_km_s"] == pytest.approx([0.0, vc, 0.0], abs=1e-9)
    assert res["v2_km_s"] == pytest.approx([-vc, 0.0, 0.0], abs=1e-9)


def test_lambert_unreachable_tof_raises():
    with pytest.raises(ValueError, match="did not converge"):
        astro.lambert([7000, 0, 0], [0, 7000, 0], 1.0)


def test_tsiolkovsky_from_masses():
    res = astro.tsiolkovsky(isp_s=320, mass_initial_kg=860, mass_final_kg=850)
    assert res["delta_v_m_s"] == pytest.approx(320 * 9.80665 * math.log(860 / 850))


def test_bielliptic_beats_hohmann_for_large_ratio():
    r1 = 7000.0
    res = astro.bielliptic(r1, 16 * r1, 40 * r1)
    assert res["recommended"] == "bielliptic"


def test_plane_change():
    r = 7000.0
    res = astro.plane_change(r, 60)
    assert res["pure_plane_change_dv_km_s"] == pytest.approx(math.sqrt(MU / r))   # 2 v sin 30°
    combined = astro.plane_change(r, 10, sma_target_km=9000)
    assert combined["recommended"] == "combined" and combined["savings_km_s"] > 0


def test_escape_velocity_is_sqrt2_circular():
    res = astro.escape_velocity(400)
    assert res["radius_km"] == astro.EARTH_RADIUS_KM + 400
    assert res["escape_velocity_km_s"] == pytest.approx(math.sqrt(2) * res["circular_velocity_km_s"])


def test_validate_orbit():
    assert astro.validate_orbit(7000, 0.001, 51.6)["feasible"]
    low = astro.validate_orbit(6500, 0.0, 30)
    assert low["feasible"] and "Low periapsis" in low["warnings"][0]
    bad = astro.validate_orbit(6000, 1.2, 200)
    assert not bad["feasible"] and len(bad["issues"]) == 3
