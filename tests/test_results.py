# tests/test_results.py
"""Result parsers, on hand-written files and on a real Hohmann job (no GMAT)."""
import json
import math
import os

import pytest

from core.astro import EARTH_MU_KM3_S2
from core.results import (
    ResultFileError, load_results, parse_final, parse_oem, parse_report, parse_targets,
)

FIXTURE = os.path.join(os.path.dirname(__file__), "fixtures", "hohmann")


def test_report_skips_the_header_and_types_the_columns():
    text = ("S.UTCGregorian,S.Earth.SMA,S.Earth.ECC\n"
            "01 Jan 2026 00:00:00.000,7000,0.001\n"
            "01 Jan 2026 00:01:00.000,7000.5,1e-3\n")
    cols = parse_report(text, ["epoch_utc", "sma_km", "ecc"])
    assert cols == {"epoch_utc": ["01 Jan 2026 00:00:00.000", "01 Jan 2026 00:01:00.000"],
                    "sma_km": [7000.0, 7000.5], "ecc": [0.001, 0.001]}


@pytest.mark.parametrize("text, match", [
    ("A,B\n1,2\n", "header has 2 columns, the manifest 3"),
    ("A,B,C\n1,2,3\n1,2\n", "line 3: 2 values, expected 3"),
    ("A,B,C\n1,x,3\n", "line 2"),
    ("", "empty"),
])
def test_report_mismatch_is_a_clear_error(text, match):
    with pytest.raises(ResultFileError, match=match):
        parse_report(text, ["sma_km", "ecc", "inc_deg"], "R.txt")


OEM = """CCSDS_OEM_VERS = 1.0
CREATION_DATE  = 2026-10-26T23:23:14
ORIGINATOR     = GMAT USER

META_START
OBJECT_NAME          = S
REF_FRAME            = EME2000
TIME_SYSTEM          = UTC
META_STOP

COMMENT a comment
2026-01-01T00:00:00.000   7.0e+03   0.0e+00   0.0e+00   0.0e+00   7.5e+00   0.0e+00
2026-01-01T00:01:00.000   6.9e+03   4.5e+02   0.0e+00  -0.5e+00   7.4e+00   0.0e+00

META_START
OBJECT_NAME          = S
META_STOP
2026-01-01T01:00:00.000   1 2 3 4 5 6 0.1 0.2 0.3
COVARIANCE_START
EPOCH = 2026-01-01T01:00:00.000
1.0
COVARIANCE_STOP
"""


def test_oem_segments_metadata_and_states():
    header, segments = parse_oem(OEM)
    assert header["CCSDS_OEM_VERS"] == "1.0"
    assert [len(s.epochs) for s in segments] == [2, 1]
    assert segments[0].metadata["REF_FRAME"] == "EME2000"
    assert segments[0].states[1] == [6900.0, 450.0, 0.0, -0.5, 7.4, 0.0]
    assert segments[1].states == [[1.0, 2.0, 3.0, 4.0, 5.0, 6.0]]   # accelerations dropped


def test_oem_without_metadata_is_rejected():
    with pytest.raises(ResultFileError, match="not an OEM"):
        parse_oem("CCSDS_OEM_VERS = 1.0\n")


def test_report_without_header_keeps_epochs_as_text():
    cols = parse_report("01 Jan 2026 00:00:00.000,31041.5,02 Jan 2026 00:01:09.184,12.5\n",
                        ["epoch_utc", "mjd_utc", "epoch_tdb", "latitude_deg@Luna"], header=False)
    assert cols == {"epoch_utc": ["01 Jan 2026 00:00:00.000"], "mjd_utc": [31041.5],
                    "epoch_tdb": ["02 Jan 2026 00:01:09.184"], "latitude_deg@Luna": [12.5]}


FINAL_COLUMNS = ["epoch_utc", "x_km", "y_km", "z_km", "vx_km_s", "vy_km_s", "vz_km_s",
                 "sma_km", "ecc", "inc_deg", "raan_deg", "aop_deg", "ta_deg", "total_mass_kg"]


def test_final_state_with_several_tanks():
    rows = [{"spacecraft": "A", "columns": FINAL_COLUMNS + ["fuel_kg@T1", "fuel_kg@T2"]},
            {"spacecraft": "B", "columns": FINAL_COLUMNS}]
    text = ("02 Jan 2026 00:00:00.000,1,2,3,4,5,6,7000,0.01,28.5,10,20,30,900,40,10\n"
            "02 Jan 2026 00:00:00.000,1,2,3,4,5,6,8000,0,50,0,0,0,850\n")
    final = parse_final(text, rows)
    assert final["A"].position_km == [1, 2, 3] and final["A"].velocity_km_s == [4, 5, 6]
    assert final["A"].fuel_kg == {"T1": 40, "T2": 10} and final["A"].total_mass_kg == 900
    assert final["B"].sma_km == 8000 and final["B"].fuel_kg == {}
    with pytest.raises(ResultFileError, match="one per spacecraft"):
        parse_final(text.splitlines()[0], rows)


def target_row(value, tolerance=0.001):
    return {"target": "DC", "columns": ["vary:B1.1", "vary:B1.2", "achieve:0"],
            "achieve": [{"spacecraft": "S", "quantity": "sma_km", "value": value,
                         "tolerance": tolerance}]}


def test_target_convergence_is_checked_against_the_tolerance():
    (ok,) = parse_targets("0.5,0.01,9000.0004\n", [target_row(9000)])
    assert ok.controls == {"B1.1": 0.5, "B1.2": 0.01}
    assert ok.converged and ok.goals[0].reached == 9000.0004
    (missed,) = parse_targets("0.5,0.01,8990\n", [target_row(9000)])
    assert not missed.converged and not missed.goals[0].converged


def test_load_results_from_a_real_hohmann_job():
    with open(os.path.join(FIXTURE, "manifest.json"), encoding="utf-8") as f:
        manifest = json.load(f)
    res = load_results(FIXTURE, manifest, ["a spec warning"])
    assert res.spec_hash == manifest["spec_hash"]
    transfer, circularize = res.targets
    assert transfer.converged and circularize.converged
    r1, r2, mu = 6778.137, 42164.0, EARTH_MU_KM3_S2
    at = (r1 + r2) / 2
    assert transfer.controls["TOI.1"] == pytest.approx(
        math.sqrt(mu * (2 / r1 - 1 / at)) - math.sqrt(mu / r1), abs=1e-6)
    geo = res.final["GeoSat"]
    assert geo.sma_km == pytest.approx(42164, abs=1e-3) and geo.epoch_utc.startswith("02 Jan 2026")
    oem = res.ephemerides["GeoSat_OEM"]
    assert len(oem.segments) == 2 and oem.segments[-1].states[-1][:3] == geo.position_km
    series = res.reports["Transfer"].columns
    assert len(set(map(len, series.values()))) == 1 and len(series["epoch_utc"]) > 10
    assert res.warnings == ["a spec warning"]
    assert json.loads(res.model_dump_json())["final"]["GeoSat"]["sma_km"] == geo.sma_km


def test_unconverged_target_adds_a_warning(tmp_path):
    (tmp_path / "GMCP_targets.txt").write_text("0.5,0.01,8990\n")
    manifest = {"spec_hash": "h", "files": [
        {"kind": "targets", "file": "GMCP_targets.txt", "rows": [target_row(9000)]}]}
    res = load_results(tmp_path, manifest)
    assert len(res.warnings) == 1 and "did not converge" in res.warnings[0]


def test_missing_file_is_reported(tmp_path):
    manifest = {"spec_hash": "h", "files": [{"kind": "final", "file": "GMCP_final.txt",
                                             "rows": []}]}
    with pytest.raises(ResultFileError, match="did not write GMCP_final.txt"):
        load_results(tmp_path, manifest)
