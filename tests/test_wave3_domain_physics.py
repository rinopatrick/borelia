"""Wave 3 (#210) domain physics, volumetrics, geomechanics, petrophysics & log-parser tests."""

from __future__ import annotations

import numpy as np
import pytest
from fastapi.testclient import TestClient

from backend.main import app

client = TestClient(app)
ADMIN = {"X-User-Role": "admin"}
INTERPRETER = {"X-User-Role": "interpreter"}


# ---------------------------------------------------------------------------
# Slice 3.1: Volumetrics, Portfolio, Cell Maps, Compartments & Prod Economics
# ---------------------------------------------------------------------------


def test_oil_prospect_recoverable_boe_converts_m3_to_bbl():
    """Oil recoverable_boe must apply BBL_PER_M3=6.2898 matching recoverable.*_bbl."""
    from backend.volumetrics import BBL_PER_M3, calculate_prospect

    res = calculate_prospect(
        depth_grid=[[1900.0, 1900.0], [1900.0, 1900.0]],
        contact_depth_m=2000.0,
        inline_spacing_m=100.0,
        crossline_spacing_m=100.0,
        inlines=[100, 101],
        crosslines=[200, 201],
        porosity={"low": 0.15, "mode": 0.20, "high": 0.25},
        water_saturation=0.25,
        recovery_factor={"low": 0.30, "mode": 0.40, "high": 0.50},
        net_to_gross=1.0,
        bo=1.2,
        fluid_type="oil",
        iterations=500,
        seed=42,
    )
    rec = res["recoverable"]
    boe = res["recoverable_boe"]
    assert boe["p90_bbl"] == pytest.approx(rec["p90_m3"] * BBL_PER_M3, abs=0.05)
    assert boe["p50_bbl"] == pytest.approx(rec["p50_m3"] * BBL_PER_M3, abs=0.05)
    assert boe["p10_bbl"] == pytest.approx(rec["p10_m3"] * BBL_PER_M3, abs=0.05)
    assert boe["mean_bbl"] == pytest.approx(rec["mean_m3"] * BBL_PER_M3, abs=0.05)
    assert boe["p90_bbl"] == rec["p90_bbl"]
    assert boe["p50_bbl"] == rec["p50_bbl"]
    assert boe["p10_bbl"] == rec["p10_bbl"]


def test_portfolio_monte_carlo_preserves_tails_beyond_p90_and_p10():
    """Single-prospect portfolio volume sampling must preserve downside (<P90) and upside (>P10) tails."""
    from backend.portfolio import _sample_volume_from_quantiles, build_portfolio

    # Exact symmetric lognormal quantiles: P90=100, P50=200, P10=400 -> P10/P50 == P50/P90 == 2.
    z = np.linspace(-3.0, 3.0, 61)
    draws = _sample_volume_from_quantiles(z, 100.0, 200.0, 400.0)
    assert np.min(draws) < 100.0
    assert np.max(draws) > 400.0
    # Right-skewed lognormal mean strictly exceeds median P50.
    prospect = {
        "id": 1,
        "name": "Lognormal-A",
        "fluid_type": "oil",
        "result": {
            "fluid_type": "oil",
            "risk": {"probability": 1.0},
            "recoverable_boe": {
                "p90_bbl": 100_000.0,
                "p50_bbl": 200_000.0,
                "p10_bbl": 400_000.0,
                "mean_bbl": 225_000.0,
            },
        },
    }
    port = build_portfolio([prospect], iterations=10000, seed=7)["portfolio"]
    assert port["mean_boe"] > port["total_boe_p50"]
    assert port["total_boe_p90"] == pytest.approx(100_000.0, rel=0.06)
    assert port["total_boe_p50"] == pytest.approx(200_000.0, rel=0.06)
    assert port["total_boe_p10"] == pytest.approx(400_000.0, rel=0.06)


def test_portfolio_pre_drill_capex_always_reduces_emv_below_success_capex():
    """When chance < 1, pre-drill capex reduces EMV by (1 - chance) * capex vs success-only capex."""
    from backend.portfolio import build_portfolio

    p = {
        "id": 10,
        "name": "CapexCheck",
        "fluid_type": "oil",
        "result": {
            "fluid_type": "oil",
            "risk": {"probability": 0.7},
            "recoverable_boe": {
                "p90_bbl": 1000.0,
                "p50_bbl": 1000.0,
                "p10_bbl": 1000.0,
                "mean_bbl": 1000.0,
            },
        },
    }
    res_succ = build_portfolio([p], price_per_boe=60.0, opex_per_boe=10.0, capex=10_000.0, dry_hole_cost=5_000.0, capex_timing="success", seed=1)
    res_pre = build_portfolio([p], price_per_boe=60.0, opex_per_boe=10.0, capex=10_000.0, dry_hole_cost=5_000.0, capex_timing="pre_drill", seed=1)
    expected_diff = (1.0 - 0.7) * 10_000.0
    assert res_succ["portfolio"]["total_emv"] - res_pre["portfolio"]["total_emv"] == pytest.approx(expected_diff)
    assert res_pre["prospects"][0]["success_net"] == res_succ["prospects"][0]["success_net"] == 40_000.0
    assert res_pre["prospects"][0]["dry_net"] == -15_000.0


def test_cell_maps_precomputes_covariance_fft_once_in_lateral_mode(monkeypatch):
    """Lateral mode must compute the covariance spectrum FFT once per call, not once per iteration."""
    from backend import spatial
    from backend.cell_maps import cell_posterior_maps

    calls = 0
    orig = spatial.covariance_sqrt_spectrum

    def _spy(rows, cols, range_cells):
        nonlocal calls
        calls += 1
        return orig(rows, cols, range_cells)

    monkeypatch.setattr(spatial, "covariance_sqrt_spectrum", _spy)
    grid = [[2000.0] * 6 for _ in range(6)]
    out = cell_posterior_maps(
        grid,
        contact_depth_m=2100.0,
        inline_spacing_m=25.0,
        crossline_spacing_m=25.0,
        porosity=0.2,
        water_saturation=0.3,
        net_to_gross={"low": 0.5, "mode": 0.8, "high": 1.0},
        iterations=250,
        seed=5,
        correlation="lateral",
        correlation_range_cells=4.0,
    )
    assert calls == 1
    p90 = np.asarray(out["p90_column_m"])
    p50 = np.asarray(out["p50_column_m"])
    p10 = np.asarray(out["p10_column_m"])
    assert np.all(p90 <= p50) and np.all(p50 <= p10)


def test_compartment_allocation_uses_requested_depth_surface():
    """Allocation with surface_id must read compartments built from that depth surface."""
    p = client.post("/api/projects/", json={"name": "SurfaceAllocProj"}, headers=ADMIN)
    assert p.status_code in (200, 201), p.text
    pid = p.json()["id"]

    # Build a 4-cell seismic surface split in half by a sealing fault along inline 1 -> crosslines 0 vs 1.
    from backend.main import SessionLocal
    from backend.models import SeismicLine, SeismicSurface
    import json

    db = SessionLocal()
    try:
        line = SeismicLine(project_id=pid, name="ALLOC-3D", file_path="unused.sgy")
        db.add(line)
        db.flush()
        # Deeper closure on side 0 (column 30m) vs side 1 (column 10m) at contact 2050m.
        surf = SeismicSurface(
            line_id=line.id,
            name="TopRes",
            inline_spacing_m=50.0,
            crossline_spacing_m=50.0,
            inlines_json=json.dumps([10, 11]),
            crosslines_json=json.dumps([20, 21]),
            grid_json=json.dumps([[2020.0, 2040.0], [2020.0, 2040.0]]),
            compartments_json=json.dumps({
                "compartments": [
                    {"id": 1, "key": "west", "cells": 2, "area_m2": 5000.0, "grv_m3": 150000.0, "mean_column_m": 30.0},
                    {"id": 2, "key": "east", "cells": 2, "area_m2": 5000.0, "grv_m3": 50000.0, "mean_column_m": 10.0},
                ]
            }),
        )
        empty_surf = SeismicSurface(
            line_id=line.id,
            name="Unbuilt",
            compartments_json="[]",
        )
        db.add_all([surf, empty_surf])
        db.commit()
        sid, empty_sid = surf.id, empty_surf.id
    finally:
        db.close()

    # Empty compartments ("[]") must fail with 400.
    bad = client.post(
        f"/api/projects/{pid}/production-allocation",
        json={"total_rate_bpd": 1000.0, "surface_id": empty_sid},
        headers=ADMIN,
    )
    assert bad.status_code == 400

    # Allocate directly from built surface compartments (30m vs 10m -> 750 vs 250 bpd).
    r = client.post(
        f"/api/projects/{pid}/production-allocation",
        json={"total_rate_bpd": 1000.0, "surface_id": sid, "permeability_md": 100.0},
        headers=ADMIN,
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["surface_id"] == sid
    assert body["allocated_bpd"] == pytest.approx(1000.0)
    allocs = {a["key"]: a for a in body["allocations"]}
    assert allocs["west"]["grv_m3"] == 150000.0
    assert allocs["west"]["rate_bpd"] == pytest.approx(750.0)
    assert allocs["east"]["rate_bpd"] == pytest.approx(250.0)


def test_production_economics_honors_explicit_zeros(make_well):
    """Explicit 0 uncertainty, seed=0, and iterations=0 must not be replaced via falsy `or`."""
    wid = make_well("ECON-ZERO", {"DEPT": np.arange(1000.0, 1005.0, 1.0), "GR": np.full(5, 50.0)})
    rates = [1000, 820, 680, 560, 470, 390, 330, 280]
    for i, rate in enumerate(rates):
        r = client.post(
            f"/api/wells/{wid}/production",
            json={"date": f"2026-{i + 1:02d}-01", "oil_rate": rate},
            headers=INTERPRETER,
        )
        assert r.status_code == 201, r.text

    r = client.post(
        f"/api/wells/{wid}/production/economics",
        json={
            "qi_uncertainty_pct": 0,
            "di_uncertainty_pct": 0,
            "b_uncertainty": 0,
            "seed": 0,
            "iterations": 0,
        },
        headers=INTERPRETER,
    )
    assert r.status_code == 200, r.text
    body = r.json()
    prob = body["probabilistic"]
    assert prob["seed"] == 0
    assert prob["iterations"] == 50  # clamped to 50 min, not falsy fallback 500
    assert prob["eur_bbl"]["p90"] == pytest.approx(body["base"]["eur_bbl"], rel=1e-9)
    assert prob["eur_bbl"]["p10"] == pytest.approx(body["base"]["eur_bbl"], rel=1e-9)
    assert prob["npv"]["p90"] == pytest.approx(body["base"]["npv"], rel=1e-9)
    assert prob["npv"]["p10"] == pytest.approx(body["base"]["npv"], rel=1e-9)


# ---------------------------------------------------------------------------
# Slice 3.2: Structure IDW, Fault Depth Conversion, Migration, Velocity, Wedge, Tie & Image
# ---------------------------------------------------------------------------


def _build_mini_segy(n_inlines: int = 2, n_crosslines: int = 2, ns: int = 100, dt_us: int = 2000) -> bytes:
    textual = b" " * 3200
    binary = bytearray(400)
    binary[16:18] = int(dt_us).to_bytes(2, "big")
    binary[20:22] = int(ns).to_bytes(2, "big")
    binary[24:26] = (5).to_bytes(2, "big")
    chunks = [textual, bytes(binary)]
    for il in range(100, 100 + n_inlines):
        for xl in range(200, 200 + n_crosslines):
            hdr = bytearray(240)
            hdr[114:116] = int(ns).to_bytes(2, "big")
            hdr[188:192] = int(il).to_bytes(4, "big", signed=True)
            hdr[192:196] = int(xl).to_bytes(4, "big", signed=True)
            trace = np.zeros(ns, dtype=">f4")
            if ns > 80:
                trace[80] = 5.0  # deep reflector beyond typical small max_samples
            else:
                trace[-1] = 2.0
            chunks.append(bytes(hdr))
            chunks.append(trace.tobytes())
    return b"".join(chunks)


def test_fault_surface_idw_broadcasts_for_arbitrary_point_and_crossline_counts():
    """IDW fault gridding must work for N != M and M == 1 without crashing or transposing."""
    from backend.structure import build_fault_surface

    # 5 points (N=5), 1 crossline (M=1), vertical dipping fault in sample index
    pts_m1 = [
        {"inline": 100, "crossline": 200, "sample": 100},
        {"inline": 101, "crossline": 200, "sample": 110},
        {"inline": 102, "crossline": 200, "sample": 120},
        {"inline": 103, "crossline": 200, "sample": 130},
        {"inline": 104, "crossline": 200, "sample": 140},
    ]
    out_m1 = build_fault_surface(pts_m1, sample_interval_ms=2.0, method="idw")
    assert len(out_m1["inlines"]) == 5
    assert len(out_m1["crosslines"]) == 1
    assert np.asarray(out_m1["grid"]).shape == (5, 1)
    assert out_m1["grid"][0][0] == pytest.approx(200.0, abs=1e-2)
    assert out_m1["grid"][4][0] == pytest.approx(280.0, abs=1e-2)

    # N=5 points, M=2 crosslines -> previously raised ValueError: shapes (5,2) and (1,5)
    pts_nm = [
        {"inline": 100, "crossline": 200, "sample": 50},
        {"inline": 100, "crossline": 202, "sample": 70},
        {"inline": 101, "crossline": 200, "sample": 60},
        {"inline": 101, "crossline": 202, "sample": 80},
        {"inline": 102, "crossline": 200, "sample": 70},
    ]
    out_nm = build_fault_surface(pts_nm, sample_interval_ms=4.0, method="idw")
    assert np.asarray(out_nm["grid"]).shape == (3, 2)
    assert out_nm["grid"][0][0] == pytest.approx(200.0, abs=1e-2)
    assert out_nm["grid"][0][1] == pytest.approx(280.0, abs=1e-2)


def test_fault_geometry_layered_depth_conversion_uses_milliseconds():
    """_link_geometry must convert sample indices to ms before layered time-depth lookup."""
    from backend.seismic import _link_geometry

    # sample=600 at dt=2ms is 1200 ms (in layer 2: 3000 m/s), NOT 600 ms (in layer 1: 2000 m/s).
    layers = [
        {"top_ms": 0.0, "velocity_m_s": 2000.0},
        {"top_ms": 1000.0, "velocity_m_s": 3000.0},
    ]
    pts = [
        {"inline": 0, "crossline": 0, "sample": 600},
        {"inline": 0, "crossline": 1, "sample": 600},
        {"inline": 1, "crossline": 0, "sample": 610},
        {"inline": 1, "crossline": 1, "sample": 610},
    ]
    segs = [{"sample": 600, "throw": {"lag_ms": 20.0, "throw_ms": 20.0}}]
    geom, _ = _link_geometry(pts, segs, sample_interval_ms=2.0, inline_spacing_m=25.0, crossline_spacing_m=25.0, layers=layers)
    # 10 samples * 2ms = 20 ms/line inside 3000 m/s layer => 3000 * 20 / 2000 = 30.0 m/line.
    assert geom["dip_inline_m_per_line"] == pytest.approx(30.0, rel=1e-4)
    # 20 ms lag inside 3000 m/s layer => 30.0 m throw (would have been 20.0 m in layer 1!).
    assert geom["throw_m"] == pytest.approx(30.0, rel=1e-4)


def test_migration_volume_cube_decimates_instead_of_truncating():
    """volume_cube must decimate samples across the whole trace and scale sample_interval_ms."""
    from backend.migration3d import volume_cube
    from backend.seismic import index_segy

    raw = _build_mini_segy(n_inlines=2, n_crosslines=2, ns=100, dt_us=2000)
    idx = index_segy(raw)
    vol = volume_cube(raw, idx, max_inlines=8, max_crosslines=8, max_samples=20)
    assert vol["sample_step"] == 5
    assert vol["sample_interval_ms"] == pytest.approx(10.0)
    assert vol["samples"] == 20
    # Reflector at raw index 80 (80 / 5 = decimated index 16) is preserved!
    assert float(vol["cube"][0, 0, 16]) == pytest.approx(5.0)
    assert float(np.max(vol["cube"])) == pytest.approx(5.0)


def test_velocity_inversion_nonzero_top_twt_saves_cleanly():
    """Checkshots starting below datum (twt[0] > 0) must invert with valid top_ms=0 for save=True."""
    p = client.post("/api/projects/", json={"name": "InvCheckshotProj"}, headers=ADMIN)
    assert p.status_code in (200, 201), p.text
    pid = p.json()["id"]

    # Overburden 0..400ms at 2500 m/s (depth=500m at 400ms), then 2000 m/s and 3000 m/s layers.
    pts = [
        {"twt_ms": 400.0, "depth": 500.0},
        {"twt_ms": 600.0, "depth": 700.0},
        {"twt_ms": 800.0, "depth": 900.0},
        {"twt_ms": 1000.0, "depth": 1200.0},
        {"twt_ms": 1200.0, "depth": 1500.0},
    ]
    r = client.post(
        f"/api/projects/{pid}/velocity-models/invert-checkshot",
        json={"checkshot": pts, "holdout": [{"twt_ms": 700.0, "depth": 800.0}], "n_layers": 2, "save": True},
        headers=ADMIN,
    )
    assert r.status_code == 201, r.text
    inv = r.json()["inversion"]
    assert inv["layers"][0]["top_ms"] == 0.0
    assert r.json()["saved_model"] is not None
    assert inv["holdout_rmse_m"] == pytest.approx(0.0, abs=0.5)


def test_wedge_sweep_single_gather_call_and_validation(monkeypatch):
    """POST /api/seismic/wedge-model rejects 1 freq and invokes wedge_gather once per frequency."""
    from backend import wedge as wedge_mod

    calls = 0
    orig = wedge_mod.wedge_gather

    def _spy(*args, **kwargs):
        nonlocal calls
        calls += 1
        return orig(*args, **kwargs)

    monkeypatch.setattr(wedge_mod, "wedge_gather", _spy)
    bad = client.post(
        "/api/seismic/wedge-model",
        json={"ai_top": 6000, "ai_reservoir": 4500, "ai_base": 7000, "freqs_hz": [30.0], "thickness_m": [0.0, 20.0]},
        headers=INTERPRETER,
    )
    assert bad.status_code == 400

    good = client.post(
        "/api/seismic/wedge-model",
        json={"ai_top": 6000, "ai_reservoir": 4500, "ai_base": 7000, "freqs_hz": [20.0, 40.0], "thickness_m": [0.0, 10.0, 20.0]},
        headers=INTERPRETER,
    )
    assert good.status_code == 200, good.text
    assert calls == 2


def test_segy_streaming_avoids_unbounded_file_reads(tmp_path):
    """index_segy and read_indexed_traces must seek/read small chunks rather than reading whole files."""
    from backend.seismic import index_segy, read_indexed_traces

    raw = _build_mini_segy(n_inlines=3, n_crosslines=4, ns=50)
    segy_path = tmp_path / "stream_test.sgy"
    segy_path.write_bytes(raw)

    read_sizes: list[int] = []

    class _SpyFile:
        def __init__(self, f):
            self._f = f

        def seek(self, *args):
            return self._f.seek(*args)

        def tell(self):
            return self._f.tell()

        def read(self, n: int = -1):
            assert n != -1 and n >= 0, "unbounded .read() must never be called"
            data = self._f.read(n)
            read_sizes.append(len(data))
            return data

    with open(segy_path, "rb") as f:
        idx = index_segy(_SpyFile(f))
        assert idx["trace_count"] == 12
    assert sum(read_sizes) == 400 + 12 * 240  # headers only, zero sample payload reads!

    read_sizes.clear()
    with open(segy_path, "rb") as f:
        traces = read_indexed_traces(_SpyFile(f), idx, [0, 11])
        assert traces.shape == (2, 50)
    assert sum(read_sizes) == 2 * 50 * 4


def test_legacy_seismic_tie_and_synthetic_image_log_flags(make_well):
    """Legacy /seismic-tie uses time-domain convolution and 1D image-log endpoints always report synthetic=True."""
    n = 120
    depth_ft = np.linspace(5000.0, 5000.0 + (n - 1) * 1.0, n)
    dt_us_ft = np.full(n, 80.0)
    rhob = np.where(depth_ft < 5060.0, 2.2, 2.55)
    wid_ft = make_well(
        "TIE-LEGACY-FT",
        {"DEPT": depth_ft, "DT": dt_us_ft, "RHOB": rhob, "FMI": np.linspace(1.0, 100.0, n), "RT": np.full(n, 20.0)},
    )
    # Identical physical well in metres (1 ft = 0.3048 m, US/M = US/F / 0.3048).
    wid_m = make_well(
        "TIE-LEGACY-M",
        {"DEPT": depth_ft * 0.3048, "DT": dt_us_ft / 0.3048, "RHOB": rhob},
    )
    from backend.main import SessionLocal
    from backend.models import CurveData, LogRun, Well
    db = SessionLocal()
    try:
        db.query(Well).filter(Well.id == wid_ft).update({"depth_unit": "FT"})
        lr_ft = db.query(LogRun).filter(LogRun.well_id == wid_ft).first()
        db.query(CurveData).filter(CurveData.log_run_id == lr_ft.id, CurveData.mnemonic == "DT").update({"unit": "US/F"})
        db.query(Well).filter(Well.id == wid_m).update({"depth_unit": "M"})
        lr_m = db.query(LogRun).filter(LogRun.well_id == wid_m).first()
        db.query(CurveData).filter(CurveData.log_run_id == lr_m.id, CurveData.mnemonic == "DEPT").update({"unit": "M"})
        db.query(CurveData).filter(CurveData.log_run_id == lr_m.id, CurveData.mnemonic == "DT").update({"unit": "US/M"})
        db.commit()
    finally:
        db.close()

    r_ft = client.post(f"/api/wells/{wid_ft}/seismic-tie", json={"frequency_hz": 30.0}, headers=INTERPRETER)
    r_m = client.post(f"/api/wells/{wid_m}/seismic-tie", json={"frequency_hz": 30.0}, headers=INTERPRETER)
    assert r_ft.status_code == 200, r_ft.text
    assert r_m.status_code == 200, r_m.text
    assert r_ft.json()["stats"]["twt_max_s"] == pytest.approx(r_m.json()["stats"]["twt_max_s"], rel=1e-4)
    assert np.max(np.abs(np.asarray(r_ft.json()["synthetic"]))) == pytest.approx(
        np.max(np.abs(np.asarray(r_m.json()["synthetic"]))),
        rel=1e-3,
    )

    img_get = client.get(f"/api/wells/{wid_ft}/image-log", headers=INTERPRETER)
    assert img_get.status_code == 200, img_get.text
    assert img_get.json()["curve_used"] == "FMI"
    assert img_get.json()["synthetic"] is True

    img_post = client.post(f"/api/wells/{wid_ft}/image-log", json={"curve": "RT"}, headers=INTERPRETER)
    assert img_post.status_code == 200, img_post.text
    assert img_post.json()["synthetic"] is True


# ---------------------------------------------------------------------------
# Slice 3.3: Geomechanics Engine
# ---------------------------------------------------------------------------


def _geomech_sem(depth_ft=10000.0, dt_us_ft=75.0, n=10, unit_system="field"):
    d0 = depth_ft if unit_system == "field" else depth_ft / 3.280839895
    step = 1.0 if unit_system == "field" else 1.0 / 3.280839895
    depth = d0 + np.arange(n, dtype=float) * step
    rhob = np.full(n, 2.35 if unit_system == "field" else 2350.0)
    dt = np.full(n, dt_us_ft if unit_system == "field" else dt_us_ft / 0.3048)
    return {
        "depth": depth,
        "tvd": depth.copy(),
        "curves": {"RHOB": rhob, "DT": dt, "GR": np.full(n, 85.0)},
        "metadata": {
            "unit_system": unit_system,
            "aliases": [
                {"name": "RHOB", "raw": "RHOB"},
                {"name": "DT", "raw": "DT"},
                {"name": "GR", "raw": "GR"},
            ],
        },
    }


def test_geomech_bowers_pore_pressure_uses_effective_stress_and_fts():
    """Bowers Pp = Sv - ((Vp_fts - v0)/a)^(1/b): slower DT=110 yields higher Pp than fast DT=75."""
    from backend.geomechanics import compute as geomech_compute

    norm_out = geomech_compute(_geomech_sem(10000.0, 75.0), {"pore_pressure_method": "bowers"}, None)
    over_out = geomech_compute(_geomech_sem(10000.0, 110.0), {"pore_pressure_method": "bowers"}, None)
    pp_norm = norm_out["curves"]["PP"][-1]
    pp_over = over_out["curves"]["PP"][-1]
    sv_over = over_out["curves"]["SV"][-1]
    # Exact analytical check at DT=110 us/ft -> Vp=9090.91 ft/s, v0=5000, a=20, b=0.7
    expected_eff = ((1_000_000.0 / 110.0 - 5000.0) / 20.0) ** (1.0 / 0.7)
    assert pp_over == pytest.approx(sv_over - expected_eff, rel=1e-3)
    assert pp_over > pp_norm + 1500.0


def test_geomech_unhalved_kirsch_frac_gradient_and_forward_collapse_parity():
    """Kirsch tensile breakdown & shear collapse must not halve wellbore pressure."""
    from backend.geomechanics import compute as geomech_compute

    params = {
        "pore_pressure_method": "hydrostatic",
        "shmin_gradient": 0.72,
        "shmax_gradient": 0.78,
        "biot": 0.9,
        "ucs": 5000.0,
        "tensile_strength": 100.0,
    }
    out = geomech_compute(_geomech_sem(10000.0, 75.0), params, None)
    c = out["curves"]
    _sv, pp, shmin, shmax = c["SV"][0], c["PP"][0], c["SHMIN"][0], c["SHMAX"][0]
    tvd = c["TVD"][0]
    expected_mw_max = (3.0 * shmin - shmax - 0.9 * pp + 100.0) / (0.052 * tvd)
    expected_mw_min = max(0.0, (3.0 * shmax - shmin - 0.9 * pp - 5000.0) / (0.052 * tvd))
    assert c["MW_MAX"][0] == pytest.approx(expected_mw_max, rel=1e-3)
    assert c["MW_MIN"][0] == pytest.approx(expected_mw_min, rel=1e-3)
    assert c["MW_MAX"][0] > c["MW_MIN"][0]


def test_geomech_fault_slip_normal_oriented_along_dip_direction():
    """Normal-faulting Andersonian fault striking parallel to SHmax (N-S) must slip before E-W fault."""
    from backend.geomechanics import _far_field_tensor, _plane_slip

    # SHmax oriented North (azimuth=0): S_N = SHmax = 8000, S_E = Shmin = 5000, S_V = 10000 psi.
    # Optimal Andersonian normal fault strikes North (strike=0, dip_dir=East=90, dip=60).
    # Non-optimal E-W fault strikes East (strike=90, dip_dir=South=180, dip=60) has lower shear stress.
    tensor = _far_field_tensor(np.array([8000.0]), np.array([5000.0]), np.array([10000.0]), 0.0)
    pp = np.array([4500.0])
    # Optimal plane normal lies in (S_V, Shmin) plane -> highest normal difference (Sv - Shmin=5000), tau ~2165
    # Non-optimal plane normal lies in (S_V, SHmax) plane -> lower contrast (Sv - SHmax=2000), tau ~866
    # Wait: compute threshold mu=0.6 on effective normal -> NS slips at pp=4500 while EW requires higher pp.
    # Let's pick pp such that tau_ns > 0.6*(sigma_n_ns - pp) while tau_ew < 0.6*(sigma_n_ew - pp):
    # NS: n=[sin60,0,cos60], sigma_n = 5000*0.75 + 10000*0.25 = 6250, tau = 5000*sqrt(3)/4 = 2165
    # EW: n=[0,-sin60,cos60], sigma_n = 8000*0.75 + 10000*0.25 = 8500, tau = 2000*sqrt(3)/4 = 866
    slip_ns = _plane_slip(tensor, [{"strike": 0.0, "dip": 60.0}], pp, mu=0.6, cohesion=0.0)
    slip_ew = _plane_slip(tensor, [{"strike": 90.0, "dip": 60.0}], pp, mu=0.6, cohesion=0.0)
    assert bool(slip_ns[0]) is True
    assert bool(slip_ew[0]) is False


def test_geomech_normal_compaction_trend_stays_positive_at_great_depth():
    """NCT fallback must remain physical (>40 us/ft) even at 25,000 ft TVD."""
    from backend.geomechanics import _normal_trend, compute as geomech_compute

    deep_ft = np.linspace(15000.0, 25000.0, 6)
    trend = _normal_trend(deep_ft, np.full(6, 90.0), None)
    assert np.all(trend >= 40.0) and np.all(np.isfinite(trend))

    # End-to-end Eaton compute with few points (<8 forces fallback) at 20,000 ft must not hit lithostatic limit.
    out = geomech_compute(_geomech_sem(20000.0, 90.0, n=5), {"pore_pressure_method": "eaton"}, None)
    assert all(pp < 0.9 * sv for pp, sv in zip(out["curves"]["PP"], out["curves"]["SV"]))


def test_geomech_effective_principal_stresses_and_reverse_faulting():
    """SIGV_EFF, SIGHMIN_EFF, SIGHMAX_EFF must map to physical axes in strike-slip & reverse regimes."""
    from backend.geomechanics import compute as geomech_compute

    # Default strike-slip: SHmax (1.20) > Sv (~1.02) > Shmin (0.70)
    ss = geomech_compute(_geomech_sem(10000.0, 75.0), {"pore_pressure_method": "hydrostatic"}, None)["curves"]
    sv, shmin, shmax, pp = ss["SV"][0], ss["SHMIN"][0], ss["SHMAX"][0], ss["PP"][0]
    assert shmax > sv > shmin
    assert ss["SIGV_EFF"][0] == pytest.approx(sv - 0.9 * pp, rel=1e-4)
    assert ss["SIGHMAX_EFF"][0] == pytest.approx(shmax - 0.9 * pp, rel=1e-4)
    assert ss["SIGHMIN_EFF"][0] == pytest.approx(shmin - 0.9 * pp, rel=1e-4)

    # Reverse faulting: SHmax (1.60) > Shmin (1.20) > Sv (~1.02)
    rev = geomech_compute(
        _geomech_sem(10000.0, 75.0),
        {"pore_pressure_method": "hydrostatic", "shmin_gradient": 1.20, "shmax_gradient": 1.60},
        None,
    )["curves"]
    assert rev["SHMIN"][0] > rev["SV"][0]  # Not clipped to SV!
    assert rev["SIGHMIN_EFF"][0] > rev["SIGV_EFF"][0]
    assert rev["SIGV_EFF"][0] == pytest.approx(rev["SV"][0] - 0.9 * rev["PP"][0], rel=1e-4)


def test_geomech_elastic_moduli_guards_vp_equal_vs_without_warning():
    """_elastic must handle Vp == Vs cleanly with NaN NU/E and zero warnings."""
    import warnings
    from backend.geomechanics import _elastic

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        out = _elastic(np.array([3000.0, 4500.0]), np.array([3000.0, 2500.0]), np.array([2.4, 2.4]))
    div_warns = [w for w in caught if issubclass(w.category, RuntimeWarning)]
    assert div_warns == []
    assert np.isnan(out["NU"][0]) and np.isnan(out["E"][0]) and np.isfinite(out["G"][0])
    assert np.isfinite(out["NU"][1]) and 0.0 < out["NU"][1] < 0.5


def test_geomech_breakout_calibration_normalizes_si_depth_to_feet(make_well):
    """Breakout calibration on an SI (metre-depth) well must match an identical field-unit well."""

    # 1525 m ≈ 5003.28 ft; compare identical physical well in FIELD vs SI units.
    n = 11
    depth_m = np.linspace(1524.0, 1527.0, n)
    depth_ft = depth_m * 3.280839895
    dt_ft = np.full(n, 90.0)
    dts_ft = np.full(n, 170.0)
    rhob_ft = np.full(n, 2.35)

    wid_ft = make_well("BO-FIELD", {"DEPT": depth_ft, "GR": np.full(n, 80.0), "RHOB": rhob_ft, "DT": dt_ft, "DTS": dts_ft})
    wid_si = make_well(
        "BO-SI",
        {
            "DEPT": depth_m,
            "GR": np.full(n, 80.0),
            "RHOB": rhob_ft * 1000.0,
            "DT": dt_ft / 0.3048,
            "DTS": dts_ft / 0.3048,
        },
    )
    from backend.main import SessionLocal
    from backend.models import CurveData, LogRun, Well
    db = SessionLocal()
    try:
        db.query(Well).filter(Well.id == wid_si).update({"depth_unit": "M", "unit_system": "si"})
        lr_si = db.query(LogRun).filter(LogRun.well_id == wid_si).first()
        db.query(CurveData).filter(CurveData.log_run_id == lr_si.id, CurveData.mnemonic == "DEPT").update({"unit": "M"})
        db.query(CurveData).filter(CurveData.log_run_id == lr_si.id, CurveData.mnemonic == "RHOB").update({"unit": "KG/M3"})
        db.query(CurveData).filter(CurveData.log_run_id == lr_si.id, CurveData.mnemonic.in_(["DT", "DTS"])).update({"unit": "US/M"})
        db.commit()
    finally:
        db.close()

    m_ft = client.post(
        f"/api/wells/{wid_ft}/geomechanics/models",
        headers=INTERPRETER,
        json={"params": {"ucs": 2500.0, "biot": 0.9, "pore_pressure_method": "hydrostatic"}},
    ).json()["id"]
    m_si = client.post(
        f"/api/wells/{wid_si}/geomechanics/models",
        headers=INTERPRETER,
        json={"params": {"ucs": 2500.0, "biot": 0.9, "pore_pressure_method": "hydrostatic"}},
    ).json()["id"]

    cal_ft = client.post(
        f"/api/wells/{wid_ft}/geomechanics/breakout-calibration",
        headers=INTERPRETER,
        json={"model_id": m_ft, "breakouts": [{"depth": float(depth_ft[5]), "width_deg": 35.0, "mud_weight": 12.0}]},
    )
    cal_si = client.post(
        f"/api/wells/{wid_si}/geomechanics/breakout-calibration",
        headers=INTERPRETER,
        json={"model_id": m_si, "breakouts": [{"depth": float(depth_m[5]), "width_deg": 35.0, "mud_weight": 12.0}], "save": True},
    )
    assert cal_ft.status_code == 200, cal_ft.text
    assert cal_si.status_code == 200, cal_si.text
    assert cal_si.json()["average_shmax"] == pytest.approx(cal_ft.json()["average_shmax"], rel=1e-2)


# ---------------------------------------------------------------------------
# Slice 3.4: Zonation, Petrophysics Unification & Saturation-Height/SCAL
# ---------------------------------------------------------------------------


def test_zonation_ntg_cutoff_filtering_and_project_net_pay(make_well):
    """NTG must be Net/Gross <= 1.0, per-zone net pay cutoff-filtered, and project summary true net pay."""
    n = 21
    depth = np.linspace(1000.0, 1020.0, n)  # step = 1 ft, gross = 20 ft
    # 5 pay ft + 2 non-pay gap ft + 4 pay ft + rest non-pay -> total 9 pay samples inside merged Zone_1
    vsh = np.full(n, 0.80)
    phie = np.full(n, 0.02)
    sw = np.full(n, 0.90)
    pay_idx = [2, 3, 4, 5, 6, 8, 9, 10, 11]  # 1 ft gap at index 7 (depth 1007) merged when gap_merge_ft=2
    vsh[pay_idx] = 0.10
    phie[pay_idx] = 0.22
    sw[pay_idx] = 0.25

    wid = make_well("ZON-NTG", {"DEPT": depth, "VSH": vsh, "PHIE": phie, "SW": sw})
    r = client.post(
        f"/api/wells/{wid}/auto-zone",
        json={"vsh_max": 0.35, "phie_min": 0.10, "sw_max": 0.60, "gap_merge_ft": 2.0},
        headers=INTERPRETER,
    )
    assert r.status_code == 200, r.text
    body = r.json()
    z0 = body["zones"][0]
    assert z0["gross_ft"] == pytest.approx(9.0)  # depths 1002..1011
    assert z0["net_pay_ft"] == pytest.approx(9.0)  # 9 pay samples, min(9*1, 9) == 9 -> wait: check gap exclusion with gap=1007 non-pay inside!
    assert 0.0 < z0["ntg"] <= 1.0
    assert body["summary"]["overall_ntg"] <= 1.0

    # Explicitly test merged non-pay gap exclusion: add non-pay indices 7,8 inside a 3 ft gap with gap_merge_ft=4.0
    vsh2 = np.full(n, 0.80)
    phie2 = np.full(n, 0.02)
    sw2 = np.full(n, 0.90)
    pay2 = [1, 2, 3, 6, 7, 8]  # indices 4,5 are 2 non-pay samples inside depths 1001..1008 (gross 7 ft, pay 6 ft)
    vsh2[pay2] = 0.10
    phie2[pay2] = 0.22
    sw2[pay2] = 0.25
    wid2 = make_well("ZON-GAP", {"DEPT": depth, "VSH": vsh2, "PHIE": phie2, "SW": sw2})
    r2 = client.post(
        f"/api/wells/{wid2}/auto-zone",
        json={"vsh_max": 0.35, "phie_min": 0.10, "sw_max": 0.60, "gap_merge_ft": 4.0},
        headers=INTERPRETER,
    )
    assert r2.status_code == 200, r2.text
    z2 = r2.json()["zones"][0]
    assert z2["gross_ft"] == pytest.approx(7.0)
    assert z2["net_pay_ft"] == pytest.approx(6.0)
    assert z2["ntg"] == pytest.approx(6.0 / 7.0, rel=1e-4)
    assert r2.json()["summary"]["overall_ntg"] == pytest.approx(6.0 / 7.0, rel=1e-4)

    # Persisted zone covering 1000..1020 (gross 20 ft) in wid2 -> true net pay = 6.0 ft, NOT 20.0 ft!
    pz = client.post(
        f"/api/wells/{wid2}/zones",
        json={"zones": [{"name": "PayZone", "top_depth": 1000.0, "bottom_depth": 1020.0}]},
        headers=INTERPRETER,
    )
    assert pz.status_code in (200, 201), pz.text
    from backend.main import SessionLocal
    from backend.models import Well
    db = SessionLocal()
    try:
        pid = db.query(Well.project_id).filter(Well.id == wid2).first()[0]
    finally:
        db.close()
    summary = client.get(f"/api/projects/{pid}/summary", headers=INTERPRETER)
    assert summary.status_code == 200, summary.text
    row = next(w for w in summary.json()["wells"] if w["name"] == "ZON-GAP")
    assert row["gross_ft"] == pytest.approx(20.0)
    assert row["net_ft"] == pytest.approx(6.0)
    assert row["net_ft"] < row["gross_ft"]


def test_rw_estimation_sp_ro_and_hingle_analytic(make_well):
    """SP sign & K constant, Ro tortuosity a, and Hingle Rt^(-1/m) slope must match textbooks."""
    # Exact water zone following Archie: Rt = a * Rw / (phi^m * Sw^n), Sw = 1.0, a=0.81, m=2.0, Rw=0.08
    phi = np.linspace(0.05, 0.30, 30)
    rt = (0.81 * 0.08) / (phi ** 2.0)
    wid = make_well("RW-ANALYTIC", {"DEPT": np.arange(30, dtype=float) + 2000.0, "RT": rt, "NPHI": phi, "RHOB": 2.65 - 1.65 * phi})

    r = client.post(
        f"/api/wells/{wid}/rw-estimation",
        json={
            "method": "all",
            "a": 0.81,
            "m": 2.0,
            "rmf": 1.0,
            "ssp": -80.0,
            "temperature": 150.0,
            "temperature_unit": "F",
            "rt_clean": float(rt[-1]),
            "phi_clean": float(phi[-1]),
            "rt_curve": "RT",
            "phi_curve": "NPHI",
        },
        headers=INTERPRETER,
    )
    assert r.status_code == 200, r.text
    m = r.json()["methods"]
    # SP: K = 61 + 0.133*150 = 80.95; Rw = 1.0 * 10^(-80 / 80.95)
    expected_sp_rw = 1.0 * (10.0 ** (-80.0 / (61.0 + 0.133 * 150.0)))
    assert m["sp"]["rw"] == pytest.approx(expected_sp_rw, rel=1e-5)
    assert m["sp"]["rw"] < 0.2  # saline formation (would be ~9.7 under broken -ssp and ~1.0 under K*T!)
    # Ro: Rw = Rt * phi^m / a = 0.08
    assert m["ro"]["rw"] == pytest.approx(0.08, rel=1e-5)
    # Hingle: y = Rt^(-1/2) = phi / sqrt(a*Rw) -> slope = 1/sqrt(0.81*0.08) -> Rw = 0.08
    assert m["hingle"]["rw"] == pytest.approx(0.08, rel=1e-4)
    assert m["hingle"]["r2"] == pytest.approx(1.0, abs=1e-6)

    # /hingle endpoint uses phi(RHOB) and Rt^(-1/m) -> recovers Rw=0.08 linearly!
    hp = client.post(f"/api/wells/{wid}/hingle", json={"rt_curve": "RT", "phie_curve": "RHOB", "a": 0.81, "m": 2.0, "rw": 0.08}, headers=INTERPRETER)
    assert hp.status_code == 200, hp.text
    assert hp.json()["rw_line"]["rw"] == pytest.approx(0.08, rel=1e-4)


def test_moi_water_vs_oil_zone(make_well):
    """MOI = Sw / Sxo = ((Rxo * Rw) / (Rt * Rmf))^(1/n): 1.0 in water zone, < 0.7 in oil zone."""
    # Sample 0: 100% water (Sw=Sxo=1.0 -> Rxo/Rt = Rmf/Rw = 10 -> MOI=1.0)
    # Sample 1: flushed oil (Sw=0.25, Sxo=0.75 -> MOI=1/3, Rxo/Rt = 10 * (1/3)^2 = 10/9)
    wid = make_well(
        "MOI-TEST",
        {
            "DEPT": np.array([3000.0, 3001.0]),
            "RT": np.array([1.0, 9.0]),
            "RXO": np.array([10.0, 10.0]),
            "PHIE": np.array([0.25, 0.25]),
        },
    )
    r = client.post(
        f"/api/wells/{wid}/moveable-oil",
        json={"rt_curve": "RT", "rxo_curve": "RXO", "phie_curve": "PHIE", "rw": 0.05, "rmf": 0.50, "n": 2.0},
        headers=INTERPRETER,
    )
    assert r.status_code == 200, r.text
    moi = r.json()["moi"]
    assert moi[0] == pytest.approx(1.0, abs=1e-3)
    assert moi[1] == pytest.approx(1.0 / 3.0, abs=1e-3)


def test_waxman_smits_dual_water_porosity_blend_and_endpoints_agree(make_well):
    """Shaly conductivity must lower Sw below Archie, Dual-Water endpoints must match, and porosity_blend must use rho_ma/rho_f."""
    from backend.petro_deterministic import porosity_blend
    from backend.saturation import saturation

    # 1. Custom limestone matrix rho_ma=2.71 vs default 2.65
    pb_ls = porosity_blend(np.array([0.20]), np.array([2.37]), np.array([0.0]), rho_ma=2.71, rho_f=1.0)
    expected_d_ls = (2.71 - 2.37) / 1.71
    assert pb_ls[0] == pytest.approx((expected_d_ls + 0.20) / 2.0, rel=1e-5)

    # 2. Waxman-Smits & Dual-Water monotonically below Archie when clay Qv > 0 or Rwb < Rw
    sw_ar = saturation("archie", 10.0, 0.20, 0.25, a=1.0, m=2.0, n=2.0, rw=0.1)
    sw_ws = saturation("waxman_smits", 10.0, 0.20, 0.25, a=1.0, m=2.0, n=2.0, rw=0.1, qv=0.8)
    sw_dw = saturation("dual_water", 5.0, 0.18, 0.25, a=1.0, m=2.0, n=2.0, rw=0.1, rwb=0.03, phi_sh=0.30)
    sw_ar_low = saturation("archie", 5.0, 0.18, 0.25, a=1.0, m=2.0, n=2.0, rw=0.1)
    assert 0.0 < sw_ws < sw_ar
    assert 0.0 < sw_dw < sw_ar_low

    # 3. Endpoint parity between /compute-sw (model="dual_water") and /dual-water
    wid = make_well(
        "SHALY-PARITY",
        {
            "DEPT": np.array([4000.0, 4001.0, 4002.0]),
            "GR": np.array([20.0, 45.0, 80.0]),
            "RT": np.array([25.0, 8.0, 3.0]),
            "NPHI": np.array([0.22, 0.24, 0.28]),
            "RHOB": np.array([2.28, 2.32, 2.38]),
        },
    )
    req = {"model": "dual_water", "a": 1.0, "m": 2.0, "n": 2.0, "rw": 0.1, "rwb": 0.03, "phi_sh": 0.30}
    r1 = client.post(f"/api/wells/{wid}/compute-sw", json=req, headers=INTERPRETER)
    r2 = client.post(f"/api/wells/{wid}/dual-water", json=req, headers=INTERPRETER)
    assert r1.status_code == 200 and r2.status_code == 200
    assert r1.json()["sw"] == r2.json()["sw"]

    # 4. compute-sw honors custom rho_ma=2.71 (carbonate)
    r_carb = client.post(f"/api/wells/{wid}/compute-sw", json={"rho_ma": 2.71, "rho_f": 1.0}, headers=INTERPRETER)
    r_sand = client.post(f"/api/wells/{wid}/compute-sw", json={"rho_ma": 2.65, "rho_f": 1.0}, headers=INTERPRETER)
    assert r_carb.json()["phie"][0] > r_sand.json()["phie"][0]


def test_permeability_multi_coates_timur_fzi_and_nmr_only_sdr(make_well):
    """FZI must use 1014 scaling matching rock_typing.fzi inverse; SDR runs only with NMR T2GM."""
    from backend.rock_typing import fzi as calc_fzi

    # 21% clean quartz sand (rho = 2.65 - 0.21*1.65 = 2.3035)
    wid = make_well("PERM-FZI-CHECK", {"DEPT": [1000.0], "GR": [15.0], "RHOB": [2.3035], "NPHI": [0.21]})
    r = client.post(f"/api/wells/{wid}/permeability-multi", json={"c_coates": 10000.0, "fzi": 10.0}, headers=INTERPRETER)
    assert r.status_code == 200, r.text
    res = r.json()
    assert res["sdr_available"] is False and res["k_sdr"] is None
    # Round-trip FZI check: calc_fzi(phie, k_fzi) == 10.0!
    assert calc_fzi(res["phie"][0], res["k_fzi"][0]) == pytest.approx(10.0, rel=1e-2)

    # With NMR T2GM=50ms -> k_sdr = 4 * phi^4 * 50^2
    wid_nmr = make_well("PERM-NMR-CHECK", {"DEPT": [1000.0], "GR": [15.0], "RHOB": [2.3035], "NPHI": [0.21], "T2GM": [50.0]})
    r_nmr = client.post(f"/api/wells/{wid_nmr}/permeability-multi", json={}, headers=INTERPRETER)
    assert r_nmr.status_code == 200, r_nmr.text
    assert r_nmr.json()["sdr_available"] is True
    assert r_nmr.json()["k_sdr"][0] == pytest.approx(4.0 * (0.21 ** 4) * (50.0 ** 2), rel=1e-2)


def test_multimineral_wyllie_and_dip_plot_borehole_plunge(make_well):
    """Wyllie solver recovers 25%-porosity clean quartz sand; /dip-plot labels borehole trajectory plunge."""
    # Pure quartz sand: phi=0.25, Vcl=0, Vq=0.75
    # RHOB = 0.75*2.65 + 0.25*1.0 = 2.2375, NPHI=0.25 (or slight gas? No, equal 0.25 -> phi_n == phi_d -> vsh_est=0 with GR=10), DT = 0.75*55.5 + 0.25*189 = 88.875
    wid = make_well(
        "WYLLIE-QTZ",
        {"DEPT": [2000.0, 2001.0], "GR": [10.0, 10.0], "RHOB": [2.2375, 2.2375], "NPHI": [0.25, 0.25], "DT": [88.875, 88.875]},
    )
    r = client.post(f"/api/wells/{wid}/multimineral", json={}, headers=INTERPRETER)
    assert r.status_code == 200, r.text
    res = r.json()
    assert res["v_quartz"][0] == pytest.approx(0.75, abs=0.02)
    assert res["v_calcite"][0] == pytest.approx(0.0, abs=0.02)
    assert res["phi_e"][0] == pytest.approx(0.25, abs=0.01)

    # Deviation trajectory for /dip-plot -> vertical segment has borehole_plunge == 90.0 and never structural dip
    traj = client.post(
        f"/api/wells/{wid}/trajectory",
        json={"points": [{"md": 0.0, "inc": 0.0, "azi": 0.0}, {"md": 100.0, "inc": 0.0, "azi": 0.0}, {"md": 200.0, "inc": 30.0, "azi": 90.0}]},
        headers=INTERPRETER,
    )
    assert traj.status_code == 200, traj.text
    dp = client.post(f"/api/wells/{wid}/dip-plot", json={"dip_type": "structural"}, headers=INTERPRETER)
    assert dp.status_code == 200, dp.text
    body = dp.json()
    assert body["measurement_type"] == "borehole_trajectory"
    assert "apparent_dip" not in body
    assert body["borehole_plunge"][1] == pytest.approx(90.0, abs=0.1)


def test_saturation_height_tvd_buoyancy_and_micp_scaling(make_well):
    """Saturation-height must use TVD (not MD), buoyancy gradient, and lab/fluid sigma_cos."""
    # Deviated well (inc=60 deg from surface): MD=2000 -> TVD=1000; FWL=1100 TVD -> HAFWL=100 ft TVD!
    wid = make_well("SHF-DEV", {"DEPT": [1800.0, 1900.0, 2000.0], "PHIE": [0.20, 0.20, 0.20], "PERM": [100.0, 100.0, 100.0]})
    traj = client.post(
        f"/api/wells/{wid}/trajectory",
        json={"points": [{"md": 0.0, "inc": 60.0, "azi": 0.0, "tvd": 0.0}, {"md": 2000.0, "inc": 60.0, "azi": 0.0}]},
        headers=INTERPRETER,
    )
    assert traj.status_code == 200, traj.text
    plug_r = client.post(
        f"/api/wells/{wid}/core/plugs",
        json={"plug_name": "P1", "depth_md": 1900.0, "porosity": 0.20, "perm_air": 100.0},
        headers=INTERPRETER,
    )
    assert plug_r.status_code in (200, 201), plug_r.text
    plug = plug_r.json()
    # Add MICP Pc without explicit sigma -> defaults to mercury (480, 0.766044 -> ~367.7 dynes/cm)
    pc_r = client.post(
        f"/api/wells/{wid}/core/plugs/{plug['id']}/capillary-pressure",
        json={"test_type": "micp", "points": [[10, 0.9], [50, 0.7], [150, 0.5], [400, 0.3], [1000, 0.15]]},
        headers=INTERPRETER,
    )
    assert pc_r.status_code == 201, pc_r.text
    contact = client.post(f"/api/wells/{wid}/core/contacts", json={"contact_type": "OWC", "depth": 1100.0}, headers=INTERPRETER).json()
    fit = client.post(f"/api/wells/{wid}/core/saturation-height/fit", json={"model_type": "j_function", "contact_id": contact["id"]}, headers=INTERPRETER)
    assert fit.status_code == 200, fit.text
    assert fit.json()["parameters"]["lab_sigma_cos"] == pytest.approx(480.0 * 0.766044, rel=1e-3)

    applied = client.post(f"/api/wells/{wid}/core/saturation-height/apply", json={"model_id": fit.json()["id"]}, headers=INTERPRETER)
    assert applied.status_code == 200, applied.text
    res = applied.json()
    # MD=2000 is above FWL=1100 ONLY in TVD (TVD=1000 < 1100 => height=100; raw MD would give height=0!)
    assert res["tvd"][2] == pytest.approx(1000.0, abs=1.0)
    assert res["height"][2] == pytest.approx(100.0, abs=1.0)
    assert res["buoyancy_gradient"] == pytest.approx(0.433 - 0.346, rel=1e-4)
    assert res["sigma_cos"] == pytest.approx(30.0, rel=1e-4)
    assert res["sw"][2] < 1.0


def test_trajectory_nonzero_first_station_tie_in_and_finite_validation(make_well):
    """First station MD>0, explicit tie-in TVD, and finite validation must work."""
    wid = make_well("TRJ-35", {"DEPT": [1000.0, 2000.0], "GR": [50.0, 60.0]})

    # Non-zero MD at station 0 without explicit tvd computes TVD from surface (1000, not 0)
    r1 = client.post(
        f"/api/wells/{wid}/trajectory",
        json={"points": [{"md": 1000.0, "inc": 0.0, "azi": 0.0}, {"md": 2000.0, "inc": 60.0, "azi": 90.0}]},
        headers=INTERPRETER,
    )
    assert r1.status_code == 200, r1.text
    assert r1.json()["tvd_range"][0] == pytest.approx(1000.0, abs=0.1)
    assert r1.json()["tvd_range"][1] > 1700.0

    # Explicit tie-in tvd at station 0 is honored
    r2 = client.post(
        f"/api/wells/{wid}/trajectory",
        json={"points": [{"md": 1000.0, "inc": 0.0, "azi": 0.0, "tvd": 950.0}, {"md": 2000.0, "inc": 0.0, "azi": 0.0}]},
        headers=INTERPRETER,
    )
    assert r2.status_code == 200, r2.text
    assert r2.json()["tvd_range"] == [pytest.approx(950.0), pytest.approx(1950.0)]

    # Non-finite string ("nan") rejected with 400
    r_bad = client.post(
        f"/api/wells/{wid}/trajectory",
        json={"points": [{"md": "nan", "inc": 0.0, "azi": 0.0}]},
        headers=INTERPRETER,
    )
    assert r_bad.status_code == 400


def test_petrel_tops_export_interpolates_deviation_survey(make_well):
    """Petrel tops export must interpolate TVD and X/Y offsets from DeviationSurvey."""
    import csv as _csv
    import io as _io
    from backend.main import SessionLocal
    from backend.models import FormationTop

    wid = make_well("PTRL-DEV", {"DEPT": [0.0, 500.0, 1000.0], "GR": [40.0, 50.0, 60.0]})
    traj = client.post(
        f"/api/wells/{wid}/trajectory",
        json={"points": [{"md": 0.0, "inc": 60.0, "azi": 90.0, "tvd": 0.0}, {"md": 1000.0, "inc": 60.0, "azi": 90.0}]},
        headers=INTERPRETER,
    )
    assert traj.status_code == 200, traj.text
    db = SessionLocal()
    try:
        db.add(FormationTop(well_id=wid, formation_name="TargetSand", depth=500.0, top_depth=500.0, base_depth=550.0))
        db.commit()
    finally:
        db.close()

    resp = client.get(f"/api/wells/{wid}/tops-petrel", headers=INTERPRETER)
    assert resp.status_code == 200, resp.text
    rows = list(_csv.reader(_io.StringIO(resp.text)))
    assert rows[1][2] == "TargetSand"
    assert float(rows[1][3]) == pytest.approx(500.0)
    assert float(rows[1][4]) == pytest.approx(250.0, abs=0.5)
    assert float(rows[1][5]) == pytest.approx(433.01, abs=1.0)


def test_las_export_and_bundle_preserve_depth_unit_and_order(make_well):
    """LAS export & bundle must place depth first, honor metric unit M, and render null sentinels."""
    import zipfile as _zip
    import io as _io
    from backend.main import SessionLocal
    from backend.models import CurveData, LogRun, Well

    wid = make_well("EXP-METRIC", {"GR": [50.0, float("nan"), 70.0], "DEPT": [100.0, 101.0, 102.0]})
    db = SessionLocal()
    try:
        w = db.query(Well).filter(Well.id == wid).first()
        w.depth_unit = "M"
        lr = db.query(LogRun).filter(LogRun.well_id == wid).first()
        lr.start_depth = 100.0
        lr.stop_depth = 102.0
        lr.step = 1.0
        dept_cd = db.query(CurveData).filter(CurveData.log_run_id == lr.id, CurveData.mnemonic == "DEPT").first()
        dept_cd.unit = "M"
        db.commit()
    finally:
        db.close()

    las_r = client.get(f"/api/wells/{wid}/export-las", headers=INTERPRETER)
    assert las_r.status_code == 200, las_r.text
    text = las_r.text
    assert "STRT.M" in text
    assert "-999.2500" in text
    curve_section = text.split("~Curve Information\n", 1)[1].split("~Ascii\n", 1)[0].strip().splitlines()
    assert curve_section[0].strip().startswith("DEPT")
    ascii_first_row = text.split("~Ascii\n", 1)[1].strip().splitlines()[0].split()
    assert float(ascii_first_row[0]) == pytest.approx(100.0)
    assert float(ascii_first_row[1]) == pytest.approx(50.0)

    bundle_r = client.get(f"/api/wells/{wid}/export-bundle", headers=INTERPRETER)
    assert bundle_r.status_code == 200, bundle_r.text
    with _zip.ZipFile(_io.BytesIO(bundle_r.content), "r") as zf:
        assert "report.md" in zf.namelist()
        report_md = zf.read("report.md").decode("utf-8")
        assert "100.0 - 102.0 M" in report_md
        las_names = [n for n in zf.namelist() if n.endswith(".las")]
        assert las_names
        assert "STRT.M" in zf.read(las_names[0]).decode("utf-8")


def test_las_export_preserves_custom_null_marker_and_measured_zero(make_well):
    """A missing sample and a short curve must survive an export/import round trip."""
    import io
    import zipfile

    from backend.las_parser import LASParser
    from backend.main import SessionLocal
    from backend.models import CurveData, LogRun

    sentinel = -999.1234567
    wid = make_well("EXPORT-NULL", {"DEPT": [100., 101., 102.], "GR": [0., np.nan, 42.]})
    with SessionLocal() as db:
        run = db.query(LogRun).filter_by(well_id=wid).one()
        run.null_value = sentinel
        curve = db.query(CurveData).filter_by(log_run_id=run.id, mnemonic="GR").one()
        curve.data_binary = np.asarray([0., np.nan], dtype=np.float64).tobytes()
        curve.num_points = 2
        db.commit()

    direct = client.get(f"/api/wells/{wid}/export-las", headers=INTERPRETER)
    bundle = client.get(f"/api/wells/{wid}/export-bundle", headers=INTERPRETER)
    assert direct.status_code == bundle.status_code == 200
    with zipfile.ZipFile(io.BytesIO(bundle.content)) as archive:
        bundled = archive.read(next(name for name in archive.namelist() if name.endswith(".las"))).decode()

    for text in (direct.text, bundled):
        parsed = LASParser.parse_string(text)
        assert parsed.well.null == sentinel
        assert parsed.data["GR"][0] == 0.
        assert np.isnan(parsed.data["GR"][1:]).tolist() == [True, True]


def test_normalize_units_si_target_and_apply(make_well):
    """normalize-units must support target='si' and apply=True conversion on CurveData."""
    from backend.main import SessionLocal
    from backend.models import CurveData, LogRun, Well

    wid = make_well("UNIT-CONV", {"DEPT": [100.0, 200.0], "RHOB": [2.5, 2.6], "DT": [100.0, 80.0]})
    db = SessionLocal()
    try:
        lr = db.query(LogRun).filter(LogRun.well_id == wid).first()
        units_map = {"DEPT": "FT", "RHOB": "G/CC", "DT": "US/FT"}
        for cd in db.query(CurveData).filter(CurveData.log_run_id == lr.id).all():
            cd.unit = units_map[cd.mnemonic]
        db.commit()
    finally:
        db.close()

    preview = client.post(f"/api/wells/{wid}/normalize-units", json={"target": "si", "apply": False}, headers=INTERPRETER)
    assert preview.status_code == 200, preview.text
    assert preview.json()["applied"] is False
    convs = {c["mnemonic"]: c for c in preview.json()["conversions"]}
    assert convs["DEPT"]["to_unit"] == "m"
    assert convs["RHOB"]["to_unit"] == "kg/m3"
    assert convs["DT"]["to_unit"] == "us/m"

    applied = client.post(f"/api/wells/{wid}/normalize-units", json={"target": "si", "apply": True}, headers=INTERPRETER)
    assert applied.status_code == 200, applied.text
    assert applied.json()["applied"] is True
    db = SessionLocal()
    try:
        w = db.query(Well).filter(Well.id == wid).first()
        assert w.depth_unit == "M"
        lr = db.query(LogRun).filter(LogRun.well_id == wid).first()
        by_mn = {c.mnemonic: c for c in db.query(CurveData).filter(CurveData.log_run_id == lr.id).all()}
        assert by_mn["DEPT"].unit == "m"
        assert np.allclose(np.frombuffer(by_mn["DEPT"].data_binary, dtype=np.float64), [30.48, 60.96])
        assert by_mn["RHOB"].unit == "kg/m3"
        assert np.allclose(np.frombuffer(by_mn["RHOB"].data_binary, dtype=np.float64), [2500.0, 2600.0])
        assert by_mn["DT"].unit == "us/m"
    finally:
        db.close()


def test_las_parser_wrap_header_wrapped_multirows_and_section_scope():
    """~A comments must not force wrap=True; true WRAP YES handles multi-record lines and ~C units update."""
    from backend.las_parser import LASParser

    non_wrap_with_yes_in_a = (
        "~V\nVERS. 2.0:\nWRAP. NO:\n"
        "~W\nCOMP. OIL-CORP:\n"
        "~C\nDEPT.FT:\nNPHI.PERC:\n"
        "~A YES THIS CONTAINS WRAP WORD\n"
        "1000.0 25.0\n1001.0 30.0\n"
    )
    p1 = LASParser.parse_string(non_wrap_with_yes_in_a)
    assert len(p1.data["DEPT"]) == 2
    assert p1.well.operator == "OIL-CORP"
    assert p1.data["NPHI"][0] == pytest.approx(0.25)
    assert next(c for c in p1.curves if c.mnemonic == "NPHI").unit == "V/V"

    wrapped_multi = (
        "~V\nVERS. 2.0:\nWRAP. YES:\n"
        "~W\nSTRT.FT 1000.0:\nSTOP.FT 1001.0:\nSTEP.FT 1.0:\n"
        "~C\nDEPT.FT:\nGR.GAPI:\n"
        "~A\n"
        "1000.0 50.0 1001.0 60.0\n"
    )
    p2 = LASParser.parse_string(wrapped_multi)
    assert list(p2.data["DEPT"]) == [1000.0, 1001.0]
    assert list(p2.data["GR"]) == [50.0, 60.0]


def test_geostat_unclipped_variogram_and_ordinary_kriging_variance(monkeypatch):
    """Exponential/Gaussian variograms extend past h=1; gamma(0)=0; OK variance matches Lagrange formula."""
    from backend.geostat import _variogram, krige_grid

    assert _variogram(0.0, range_m=10.0, sill=4.0, nugget=1.0, model="spherical") == pytest.approx(0.0)
    g1 = _variogram(10.0, range_m=10.0, sill=4.0, nugget=0.0, model="exponential")
    g2 = _variogram(20.0, range_m=10.0, sill=4.0, nugget=0.0, model="exponential")
    assert g2 > g1

    pts = np.array([[0.0, 0.0, 10.0], [10.0, 0.0, 12.0], [0.0, 10.0, 11.0]])
    _, info_at = krige_grid(pts, [0.0], [0.0], range_m=15.0, sill=4.0, nugget=0.0, variogram_model="spherical")
    assert info_at["mean_kriging_variance"] == pytest.approx(0.0, abs=1e-5)

    _, info_far = krige_grid(pts, [50.0], [0.0], range_m=15.0, sill=4.0, nugget=0.0, variogram_model="spherical")
    assert info_far["mean_kriging_variance"] > 4.0

    def _boom(*_a, **_kw):
        raise np.linalg.LinAlgError("singular")

    monkeypatch.setattr(np.linalg, "solve", _boom)
    _, info_sing = krige_grid(pts, [5.0], [5.0], range_m=15.0, sill=4.0, nugget=0.0, variogram_model="spherical")
    assert info_sing["mean_kriging_variance"] == pytest.approx(4.0)


def test_decline_low_rate_hyperbolic_geomspace():
    """Hyperbolic fitter resolves low decline rates cleanly with geomspace grid."""
    from backend.decline import fit_hyperbolic

    t = np.arange(0.0, 120.0, 1.0)
    qi_true, di_true, b_true = 1000.0, 0.002, 0.4
    q = qi_true * np.power(1.0 + b_true * di_true * t, -1.0 / b_true)
    fit = fit_hyperbolic(t, q)
    assert fit is not None
    assert abs(fit["di"] - di_true) < 0.001
    assert np.max(np.abs(fit["qhat"] - q) / q) < 0.01


def test_source_rock_schmoker_no_rt_rhoz_and_kg_m3(make_well):
    """Schmoker TOC works without RT, accepts RHOZ, and auto-converts kg/m3 density."""
    from backend.main import SessionLocal
    from backend.models import CurveData

    wid = make_well("TOC-SCHM", {"DEPT": [1000.0, 1001.0, 1002.0, 1003.0], "RHOZ": [2200.0, 2300.0, 2400.0, 2500.0]})
    r = client.post(f"/api/wells/{wid}/source-rock", json={"method": "schmoker"}, headers=INTERPRETER)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["method"] == "schmoker"
    assert body["curves"]["toc"] == "TOC"
    # At 2.2 g/cc: 154.497/2.2 - 57.261 ~ 12.965 wt%
    assert body["stats"]["toc"]["max"] == pytest.approx(154.497 / 2.2 - 57.261, rel=1e-3)
    db = SessionLocal()
    try:
        toc_cd = db.query(CurveData).filter(CurveData.log_run_id == body["log_run_id"], CurveData.mnemonic == "TOC").first()
        toc_arr = np.frombuffer(toc_cd.data_binary, dtype=np.float64)
        assert toc_arr[0] == pytest.approx(154.497 / 2.2 - 57.261, rel=1e-3)
    finally:
        db.close()


def test_crossplot_matrix_samples_full_depth_range(make_well):
    """Crossplot matrix must decimate evenly across all N points (> 2000), not truncate [:2000]."""
    from backend.main import SessionLocal
    from backend.models import Well

    n = 3000
    gr = np.linspace(10.0, 150.0, n)
    rt = np.linspace(1.0, 100.0, n)
    wid = make_well("XPLT-FULL", {"DEPT": np.arange(n, dtype=float), "GR": gr, "RT": rt})
    db = SessionLocal()
    try:
        pid = db.query(Well.project_id).filter(Well.id == wid).first()[0]
    finally:
        db.close()

    r = client.get(f"/api/projects/{pid}/crossplot-matrix?curve_x=GR&curve_y=RT", headers=INTERPRETER)
    assert r.status_code == 200, r.text
    row = next(w for w in r.json()["wells"] if w["well_id"] == wid)
    assert row["count"] == 2000
    assert row["x"][0] == pytest.approx(10.0)
    assert row["x"][-1] == pytest.approx(150.0)


def test_approval_governance_snapshot_core_geomech_and_image_logs(make_well):
    """Verify snapshot diff bottom_depth, double-approval 409, timestamps, and approved immutability."""
    import struct as _struct
    import zlib as _zlib

    def _minimal_png() -> bytes:
        def chunk(tag, data):
            return _struct.pack(">I", len(data)) + tag + data + _struct.pack(">I", _zlib.crc32(tag + data) & 0xFFFFFFFF)
        ihdr = _struct.pack(">IIBBBBB", 2, 2, 8, 0, 0, 0, 0)
        idat = _zlib.compress(b"\x00\x10\x20\x00\x30\x40")
        return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", idat) + chunk(b"IEND", b"")

    wid = make_well("GOV-35", {"DEPT": [1000.0, 1010.0, 1020.0], "GR": [40.0, 50.0, 60.0], "PHIE": [0.2, 0.2, 0.2], "PERM": [50.0, 50.0, 50.0], "RHOB": [2.3, 2.35, 2.4], "DT": [80.0, 82.0, 85.0]})

    # 1. Snapshot diff detects zone bottom_depth change & double-approval returns 409
    assert client.post(f"/api/wells/{wid}/zones", json={"zones": [{"name": "Z1", "top_depth": 1000.0, "bottom_depth": 1010.0}]}, headers=INTERPRETER).status_code == 201
    s1 = client.post(f"/api/wells/{wid}/snapshots", json={"label": "s1"}, headers=INTERPRETER).json()
    assert client.post(f"/api/wells/{wid}/zones", json={"zones": [{"name": "Z1", "top_depth": 1000.0, "bottom_depth": 1018.0}]}, headers=INTERPRETER).status_code == 201
    s2 = client.post(f"/api/wells/{wid}/snapshots", json={"label": "s2"}, headers=INTERPRETER).json()
    diff = client.get(f"/api/wells/{wid}/snapshots/{s1['snapshot_id']}/diff/{s2['snapshot_id']}", headers=INTERPRETER).json()
    assert len(diff["added_zones"]) == 1 and len(diff["removed_zones"]) == 1

    assert client.post(f"/api/wells/{wid}/snapshots/{s1['snapshot_id']}/approve", json={"expected_version": 1}, headers=INTERPRETER).status_code == 200
    assert client.post(f"/api/wells/{wid}/snapshots/{s1['snapshot_id']}/approve", json={}, headers=INTERPRETER).status_code == 409
    assert client.post(f"/api/wells/{wid}/unlock", json={}, headers={"X-User-Role": "admin"}).status_code == 200

    # 2. Core dataset + CSV update guard + rock-types classify assign guard + SHF approval
    p_res = client.post(f"/api/wells/{wid}/core/plugs", json={"plug_name": "P-GOV", "depth_md": 1010.0, "porosity": 0.20, "perm_air": 50.0}, headers=INTERPRETER)
    assert p_res.status_code == 201
    plug_id = p_res.json()["id"]
    did = p_res.json()["dataset_id"]
    assert client.post(
        f"/api/wells/{wid}/core/plugs/{plug_id}/capillary-pressure",
        json={"test_type": "drainage", "points": [[10, 0.9], [50, 0.7], [150, 0.5], [400, 0.3], [1000, 0.15]]},
        headers=INTERPRETER,
    ).status_code == 201
    contact = client.post(f"/api/wells/{wid}/core/contacts", json={"contact_type": "FWL", "depth": 1050.0}, headers=INTERPRETER).json()
    shf = client.post(f"/api/wells/{wid}/core/saturation-height/fit", json={"model_type": "j_function", "contact_id": contact["id"]}, headers=INTERPRETER).json()

    app_ds = client.post(f"/api/wells/{wid}/core/datasets/{did}/approve", headers=INTERPRETER)
    assert app_ds.status_code == 200 and app_ds.json()["approved_at"]
    assert client.post(f"/api/wells/{wid}/core/datasets/{did}/approve", headers=INTERPRETER).status_code == 409

    csv_bytes = b"plug_name,depth_md,porosity,perm_air\nP-GOV,1010.0,0.22,60.0\n"
    imp_locked = client.post(
        f"/api/wells/{wid}/core/import?update=true",
        files={"file": ("plugs.csv", csv_bytes, "text/csv")},
        headers=INTERPRETER,
    )
    assert imp_locked.status_code == 423
    cls_locked = client.post(f"/api/wells/{wid}/core/rock-types/classify", json={"dataset_id": did, "assign": True}, headers=INTERPRETER)
    assert cls_locked.status_code == 423

    app_shf = client.post(f"/api/wells/{wid}/core/saturation-height/models/{shf['id']}/approve", headers=INTERPRETER)
    assert app_shf.status_code == 200 and app_shf.json()["approved_at"]
    assert client.post(f"/api/wells/{wid}/core/saturation-height/models/{shf['id']}/approve", headers=INTERPRETER).status_code == 409

    # 3. Geomechanics approval timestamps + double-approval 409
    gm = client.post(f"/api/wells/{wid}/geomechanics/models", json={"params": {}}, headers=INTERPRETER).json()
    app_gm = client.post(f"/api/wells/{wid}/geomechanics/models/{gm['id']}/approve", headers=INTERPRETER)
    assert app_gm.status_code == 200 and app_gm.json()["approved_at"] and app_gm.json()["approved_by"]
    assert client.post(f"/api/wells/{wid}/geomechanics/models/{gm['id']}/approve", headers=INTERPRETER).status_code == 409
    assert client.get(f"/api/wells/{wid}/geomechanics/models/{gm['id']}", headers=INTERPRETER).json()["approved_at"]

    # 4. Image asset & dip pick immutability + double-approval 409
    up_img = client.post(
        f"/api/wells/{wid}/image-assets",
        data={"depth_top": "1000", "depth_bottom": "1020"},
        files={"file": ("img.png", _minimal_png(), "image/png")},
        headers=INTERPRETER,
    )
    assert up_img.status_code == 201, up_img.text
    aid = up_img.json()["id"]
    dip = client.post(f"/api/wells/{wid}/image-assets/{aid}/dips", json={"depth": 1010.0, "dip_angle": 15.0, "dip_azimuth": 90.0}, headers=INTERPRETER).json()
    app_dip = client.post(f"/api/wells/{wid}/image-assets/{aid}/dips/{dip['id']}/approve", headers=INTERPRETER)
    assert app_dip.status_code == 200 and app_dip.json()["approved_at"]
    assert client.post(f"/api/wells/{wid}/image-assets/{aid}/dips/{dip['id']}/approve", headers=INTERPRETER).status_code == 409
    assert client.delete(f"/api/wells/{wid}/image-assets/{aid}/dips/{dip['id']}", headers={"X-User-Role": "admin"}).status_code == 423

    app_asset = client.put(f"/api/wells/{wid}/image-assets/{aid}", json={"status": "approved"}, headers=INTERPRETER)
    assert app_asset.status_code == 200 and app_asset.json()["approved_at"]
    assert client.put(f"/api/wells/{wid}/image-assets/{aid}", json={"status": "draft"}, headers=INTERPRETER).status_code == 423
    assert client.post(f"/api/wells/{wid}/image-assets/{aid}/dips", json={"depth": 1012.0, "dip_angle": 10.0, "dip_azimuth": 45.0}, headers=INTERPRETER).status_code == 423
    assert client.delete(f"/api/wells/{wid}/image-assets/{aid}", headers={"X-User-Role": "admin"}).status_code == 423




