# tests/test_astro.py
"""Pure-Python calculations: time, element conversions, analytic tools."""
import math

import pytest

import gmat_session as gs
from tools.analysis import _decimate

MU = gs.EARTH_MU_KM3_S2


# --- Time -------------------------------------------------------------------

def test_j2000_epoch():
    assert gs._epoch_to_jd("01 Jan 2000 12:00:00.000") == pytest.approx(2451545.0, abs=1e-9)


@pytest.mark.parametrize("epoch", [
    "01 Jan 2026 00:00:00.000", "29 Feb 2024 13:45:12.345", "31 Dec 1999 23:59:59.000",
])
def test_gregorian_round_trip(epoch):
    assert gs._jd_to_gregorian(gs._epoch_to_jd(epoch)) == epoch


def test_gregorian_never_prints_60_seconds():
    assert gs._jd_to_gregorian(gs._epoch_to_jd("01 Jan 2026 23:59:59.9999")) == \
        "02 Jan 2026 00:00:00.000"


def test_convert_time_uses_leap_second_table(tools):
    assert tools["convert_time"]("01 Jan 2010 00:00:00.000", "TAI")["offset_sec"] == 34.0
    assert tools["convert_time"]("01 Jan 2026 00:00:00.000", "TT")["offset_sec"] == \
        pytest.approx(69.184)
    with pytest.raises(ValueError):
        tools["convert_time"]("01 Jan 1970 00:00:00.000", "TAI")


# --- Element conversions ----------------------------------------------------

def test_cartesian_to_keplerian_circular():
    r = 7000.0
    kep = gs._cartesian_to_keplerian([r, 0, 0, 0, math.sqrt(MU / r), 0])
    assert kep["sma_km"] == pytest.approx(r)
    assert kep["ecc"] == pytest.approx(0.0, abs=1e-12)
    assert kep["inc_deg"] == pytest.approx(0.0, abs=1e-12)
    assert kep["orbit_type"] == "elliptical"


def test_cartesian_to_keplerian_escape():
    r = 7000.0
    kep = gs._cartesian_to_keplerian([r, 0, 0, 0, 1.2 * math.sqrt(2 * MU / r), 0])
    assert kep["orbit_type"] == "hyperbolic"
    assert kep["sma_km"] < 0


def test_wrap360_folds_numerical_noise():
    assert gs._wrap360(360.0 - 1e-14) == 0.0
    assert gs._wrap360(-90.0) == 270.0
    assert gs._wrap360(359.5) == 359.5


def test_equinoctial_round_trip(tools):
    eq = tools["keplerian_to_equinoctial"](7000, 0.1, 30, 40, 50, 60)
    kep = tools["equinoctial_to_keplerian"](**eq)
    for key, expected in [("ecc", 0.1), ("inc_deg", 30), ("raan_deg", 40),
                          ("aop_deg", 50), ("ta_deg", 60)]:
        assert kep[key] == pytest.approx(expected, abs=1e-9)


# --- Names --------------------------------------------------------------------

@pytest.mark.parametrize("name", ["Sat 1", "1Sat", "Sat-1", ""])
def test_invalid_names_rejected(name):
    with pytest.raises(ValueError):
        gs._check_identifier(name)


def test_valid_name_accepted():
    gs._check_identifier("Sat_1")


# --- Analytic tools -----------------------------------------------------------

def test_hohmann_leo_geo(tools):
    res = tools["suggest_hohmann_transfer"](6778.137, 42164.0)
    assert res["delta_v_total_km_s"] == pytest.approx(3.854, abs=1e-3)
    assert res["transfer_time_sec"] / 3600 == pytest.approx(5.29, abs=0.01)


def test_hohmann_rejects_altitudes(tools):
    with pytest.raises(ValueError, match="altitudes"):
        tools["suggest_hohmann_transfer"](400, 35786)


def test_lambert_quarter_circular_orbit(tools):
    r = 7000.0
    vc = math.sqrt(MU / r)
    period = 2 * math.pi * math.sqrt(r**3 / MU)
    res = tools["solve_lambert"]([r, 0, 0], [0, r, 0], period / 4)
    assert res["v1_km_s"] == pytest.approx([0.0, vc, 0.0], abs=1e-9)
    assert res["v2_km_s"] == pytest.approx([-vc, 0.0, 0.0], abs=1e-9)


def test_lambert_unreachable_tof_raises(tools):
    with pytest.raises(ValueError, match="did not converge"):
        tools["solve_lambert"]([7000, 0, 0], [0, 7000, 0], 1.0)


def test_tsiolkovsky_from_masses(tools):
    res = tools["tsiolkovsky"](isp_s=320, mass_initial_kg=860, mass_final_kg=850)
    assert res["delta_v_m_s"] == pytest.approx(320 * 9.80665 * math.log(860 / 850))


def test_bielliptic_beats_hohmann_for_large_ratio(tools):
    r1 = 7000.0
    res = tools["suggest_bielliptic_transfer"](r1, 16 * r1, 40 * r1)
    assert res["recommended"] == "bielliptic"


# --- Plot decimation ------------------------------------------------------------

def test_decimate_bounds_and_keeps_last():
    samples = list(range(43201))
    out = _decimate(samples, 5000)
    assert len(out) <= 5001
    assert out[0] == 0 and out[-1] == 43200
    assert _decimate(samples[:10], 5000) == samples[:10]
