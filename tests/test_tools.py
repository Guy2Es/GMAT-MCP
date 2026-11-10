# tests/test_tools.py
"""The MCP tool layer: analytic tools delegate to core.astro; plot helpers."""
import pytest

from core import astro
from tools.analysis import _answer, _decimate

DELEGATIONS = [
    ("suggest_hohmann_transfer", (6778.137, 42164.0), astro.hohmann),
    ("calculate_escape_velocity", (400,), astro.escape_velocity),
    ("validate_orbit", (6500, 0.0, 30), astro.validate_orbit),
    ("suggest_bielliptic_transfer", (7000, 112000, 280000), astro.bielliptic),
    ("combined_plane_change", (42164, 28.5, 30000), astro.plane_change),
    ("solve_lambert", ([7000, 100, 50], [-2000, 8000, 300], 3000), astro.lambert),
    ("convert_time", ("15 Mar 2026 12:34:56.789", "TAI"), astro.convert_time),
    ("keplerian_to_equinoctial", (7000, 0.1, 30, 40, 50, 60), astro.keplerian_to_equinoctial),
    ("equinoctial_to_keplerian", (7000, 0.05, -0.02, 0.1, 0.2, 123.0),
     astro.equinoctial_to_keplerian),
    ("tsiolkovsky", (0.5, 320, 900), astro.tsiolkovsky),
]


@pytest.mark.parametrize("tool, args, fn", DELEGATIONS, ids=[d[0] for d in DELEGATIONS])
def test_analytic_tool_returns_the_core_result(tools, tool, args, fn):
    assert tools[tool](*args) == fn(*args)


def test_gravitational_parameters(tools):
    res = tools["get_gravitational_parameters"]()
    assert res["mu_km3_s2"]["Earth"] == astro.EARTH_MU_KM3_S2
    assert res["radius_km"] == astro.BODY_RADIUS_KM and res["g0_m_s2"] == 9.80665


def test_decimate_bounds_and_keeps_last():
    samples = list(range(43201))
    out = _decimate(samples, 5000)
    assert len(out) <= 5001
    assert out[0] == 0 and out[-1] == 43200
    assert _decimate(samples[:10], 5000) == samples[:10]


def test_plots_can_answer_without_an_image(monkeypatch, tmp_path):
    png = tmp_path / "p.png"
    png.write_bytes(b"\x89PNG")
    monkeypatch.delenv("GMCP_PLOT_IMAGES", raising=False)
    image, summary = _answer(str(png), {"png": str(png)})
    assert type(image).__name__ == "Image" and '"png"' in summary
    monkeypatch.setenv("GMCP_PLOT_IMAGES", "0")
    assert _answer(str(png), {"png": str(png)}) == {"png": str(png), "image_returned": False}
