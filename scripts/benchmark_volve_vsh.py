#!/usr/bin/env python
"""Offline Borelia upload → QC → calibrated VSH reference check (Volve F-1)."""

from __future__ import annotations

import csv
import hashlib
import json
import math
import os
import sys
import tempfile
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "test_data" / "volve_f1"
FIXTURE_SHA256 = {
    "input.csv": "6a6daa098af93b61d7e9e41fb369e75c8e82913f87340f718ce38d661b44839c",
    "reference_output.csv": "edd535f20ce20b3fe567f010bea0994026a62ceec7222d7c73d78822b02d8f09",
}
CALIBRATED_MAE_MAX = 0.001


def _read_checked_csv(name):
    path = FIXTURE / name
    if hashlib.sha256(path.read_bytes()).hexdigest() != FIXTURE_SHA256[name]:
        raise ValueError(f"Fixture hash mismatch: {name}")
    with path.open(encoding="utf-8", newline="") as handle:
        return list(csv.DictReader(handle))


def _finite(value):
    if value is None or value == "":
        return None
    result = float(value)
    return result if math.isfinite(result) else None


def _depth_index(depths, values):
    if len(depths) != len(values):
        raise ValueError("Depth and interpretation lengths differ")
    result = {}
    unlocated = 0
    for depth, value in zip(depths, values, strict=True):
        if _finite(depth) is None:
            unlocated += 1
            continue
        key = Decimal(str(depth))
        if key in result:
            raise ValueError(f"Duplicate depth: {key}")
        result[key] = _finite(value)
    return result, unlocated


def compare_vsh(reference_depths, reference_values, prediction_depths, prediction_values):
    """Compare exact decimal MD keys (m), never interpolate or drop missing silently."""
    ref, ref_no_depth = _depth_index(reference_depths, reference_values)
    pred, pred_no_depth = _depth_index(prediction_depths, prediction_values)
    overlap = ref.keys() & pred.keys()
    deltas = [
        pred[md] - ref[md]
        for md in sorted(overlap)
        if ref[md] is not None and pred[md] is not None
    ]
    n = len(deltas)
    return {
        "reference_rows": len(reference_depths),
        "prediction_rows": len(prediction_depths),
        "matched_depths": len(overlap),
        "compared_rows": n,
        "missing_reference_depth": ref_no_depth,
        "missing_prediction_depth": pred_no_depth,
        "missing_reference_values_at_matched_depth": sum(ref[md] is None for md in overlap),
        "missing_prediction_values_at_matched_depth": sum(pred[md] is None for md in overlap),
        "reference_depths_absent_from_prediction": len(ref.keys() - pred.keys()),
        "predicted_depths_absent_from_reference": len(pred.keys() - ref.keys()),
        "coverage_of_all_reference_rows": n / len(reference_depths) if reference_depths else 0.0,
        "mae": math.fsum(abs(err) for err in deltas) / n if n else None,
        "rmse": math.sqrt(math.fsum(err * err for err in deltas) / n) if n else None,
        "mean_signed_error": math.fsum(deltas) / n if n else None,
        "max_absolute_error": max(map(abs, deltas)) if n else None,
    }


def _as_las(rows):
    # Project this CSV extract to the two curves used by IGR; no numeric conversion.
    headers = (
        "~V\nVERS. 2.0 : LAS version\nWRAP. NO : one sample per line\n"
        "~W\nWELL. 15/9-F-1 : well identification\nNULL. -999.25 : null sentinel\n"
        f"STRT.M {rows[0]['DEPTH']} : start MD\nSTOP.M {rows[-1]['DEPTH']} : stop MD\n"
        "STEP.M 0.1 : sample spacing\n"
        "~C\nDEPT.M : measured depth\nGR.GAPI : gamma ray\n~A\n"
    )
    return (headers + "".join(f"{row['DEPTH']} {row['GR'] or '-999.25'}\n" for row in rows)).encode()


def _read_response(response, stage):
    if not response.is_success:
        raise RuntimeError(f"{stage} failed (HTTP {response.status_code}): {response.text[:300]}")
    return response.json()


def run_benchmark(client):
    raw = _read_checked_csv("input.csv")
    reference = _read_checked_csv("reference_output.csv")
    ref_depths = [row["DEPTH"] for row in reference]
    ref_values = [row["VSH"] for row in reference]

    project = _read_response(client.post("/api/projects/", json={"name": "Volve benchmark"}), "setup project")
    well = _read_response(
        client.post("/api/wells/", json={
            "project_id": project["id"], "name": "Volve 15/9-F-1", "depth_unit": "M", "unit_system": "si",
        }),
        "setup well",
    )
    path = f"/api/wells/{well['id']}"
    uploaded = _read_response(
        client.post(f"{path}/upload-las", files={"file": ("volve-f1-gr.las", _as_las(raw), "text/plain")}),
        "LAS upload",
    )
    receipt = uploaded["import_receipt"]
    if receipt["depth"]["unit"] != "M":
        raise ValueError("Expected the imported measured-depth unit to be M")
    qc = _read_response(client.get(f"{path}/advanced-qc"), "advanced QC")
    if qc["log_run_id"] != uploaded["log_run_id"]:
        raise ValueError("QC did not evaluate the uploaded log run")

    comparisons = {}
    for label, params in (
        ("route_defaults", {}),
        ("interval_calibrated", {"gr_clean": 15.0, "gr_shale": 135.0}),
    ):
        result = _read_response(
            client.post(f"{path}/vcl-models", json={"log_run_id": uploaded["log_run_id"], **params}),
            f"VSH calculation ({label})",
        )
        values = result["results"]
        comparisons[label] = {
            "parameters": result["params"],
            **compare_vsh(ref_depths, ref_values, values["depth"], values["igr"]),
        }
    qc_gr = qc["curve_stats"]["GR"]
    calibrated = comparisons["interval_calibrated"]
    ok = (
        len(raw) == receipt["samples_imported"] == qc_gr["total_points"] == calibrated["compared_rows"]
        and not receipt["warnings"]
        and qc_gr["missing_points"] == 0
        and calibrated["coverage_of_all_reference_rows"] == 1
        and calibrated["prediction_rows"] == calibrated["compared_rows"]
        and calibrated["mae"] is not None
        and calibrated["mae"] < CALIBRATED_MAE_MAX
    )
    return {
        "fixture": "Equinor Volve 15/9-F-1, 3400–3419.9 m MD",
        "source": "https://www.equinor.com/energy/volve-data-sharing",
        "attribution": "Equinor, ExxonMobil Exploration & Production Norway AS, and Bayerngas Norge AS",
        "licence_notice": "test_data/volve_f1/NOTICE.md",
        "licence_terms": "https://cdn.equinor.com/files/h61q9gi9/global/de6532f6134b9a953f6c41bac47a0c055a3712d3.pdf",
        "fixture_sha256": FIXTURE_SHA256,
        "scope": "VSH (IGR), fraction v/v; calibrated on this interval, not held out",
        "import": {
            "input_rows": len(raw),
            "accepted_rows": receipt["samples_imported"],
            "depth_unit": receipt["depth"]["unit"],
            "warnings": receipt["warnings"],
        },
        "qc": {"gr_valid": qc_gr["valid_points"], "gr_missing": qc_gr["missing_points"]},
        "comparisons": comparisons,
        "calibrated_mae_threshold": CALIBRATED_MAE_MAX,
        "passed": ok,
    }


def main():
    if {"backend.main", "backend.database", "database"} & sys.modules.keys():
        raise RuntimeError("Run the benchmark as a fresh command, not inside an already configured Borelia process")
    sys.path.insert(0, str(ROOT))
    with tempfile.TemporaryDirectory(prefix="borelia-volve-vsh-") as scratch:
        # No inherited production DB, auth, state-store, or tracing configuration.
        for key in list(os.environ):
            if key.startswith(("BORELIA_", "GEOLOG_", "AUTH_", "OTEL_")):
                del os.environ[key]
        os.environ.update({
            "BORELIA_DB_PATH": str(Path(scratch) / "benchmark.db"),
            "BORELIA_ARTIFACT_DIR": str(Path(scratch) / "artifacts"),
            "BORELIA_ENV": "test",
            "AUTH_MODE": "header",
        })
        from fastapi.testclient import TestClient

        from backend.database import engine
        from backend.main import app
        from backend.version import __version__

        try:
            with TestClient(app, headers={"X-User-Role": "admin"}) as client:
                report = run_benchmark(client)
        finally:
            engine.dispose()

    report["borelia_version"] = __version__
    print(json.dumps(report, indent=2, allow_nan=False))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
