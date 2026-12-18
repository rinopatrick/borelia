#!/usr/bin/env python
"""Offline, fixed-setting GR boundary localization check for Astero 35/11-13."""

import argparse
import bisect
import hashlib
import json
import math
import os
import sys
import tempfile
from functools import lru_cache
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SOURCE_COMMIT = "c8d01ee92c1c8e1ecba36f96cca6ea7b689338a1"
SOURCE_BLOB = "7a87c8d8443c5bd8951255b58e8dade43e747f75"
SOURCE_SHA256 = "0ca937d7223ab946131afa2bcad1cfbdbf5bd334e5db68e3f4cc65ac505ef8f1"
SOURCE_URL = (
    f"https://github.com/bolgebrygg/Force-2020-Machine-Learning-competition/blob/{SOURCE_COMMIT}"
    "/lithology_competition/data/las_files_Lithostrat_data/35_11-13.las"
)
TOPS_URL = "https://factpages.sodir.no/en/wellbore/PageView/With/WellLogs/5063"
REPORT_URL = "https://factpages.sodir.no/pbl/wellbore_documents/5063_35_11_13_COMPLETION_REPORT.pdf"
COMPLETION_LOG_URL = "https://factpages.sodir.no/pbl/wellbore_documents/5063_35_11_13_COMPLETION_LOG.pdf"
WINDOW_M = (2925.0, 3268.0)
THRESHOLD = 1.5
MIN_GAP_M = 20 * 0.3048
TOLERANCE_M = 1.5
NULL = -999.25
# Reference values are not passed into LAS, QC, or the picker.
REFERENCE = [(3013.0, "Heather"), (3096.0, "Intra Heather sandstone"), (3206.0, "Heather")]
DATUM_ANCHORS = [(3098.5, 3073.1), (3120.75, 3095.35), (3138.0, 3112.6)]


def project_columns(text, required):
    """Only extract the requested columns of a pinned single-line LAS2."""
    columns, selected, section, indices = [], [], "", None
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("~"):
            section = line[1:2].upper()
            continue
        if section == "C":
            mnemonic, _, tail = line.partition(".")
            unit = tail.split(":", 1)[0].split()
            columns.append((mnemonic.strip().upper(), unit[0].upper() if unit else ""))
        elif section == "A":
            if indices is None:
                indices = []
                for name, expected_unit in required:
                    matches = [i for i, col in enumerate(columns) if col[0] == name]
                    if len(matches) != 1:
                        raise ValueError(f"Expected exactly one {name} column")
                    index = matches[0]
                    if expected_unit is not None and columns[index][1] != expected_unit:
                        raise ValueError(f"Unexpected unit for {name}: {columns[index][1]}")
                    indices.append(index)
            row = line.split()
            if len(row) != len(columns):
                raise ValueError("Expected an unwrapped row with declared columns")
            values = tuple(float(row[i]) for i in indices)
            if WINDOW_M[0] <= values[0] <= WINDOW_M[1]:
                selected.append(values)
    if len(selected) < 2 or any(b[0] <= a[0] for a, b in zip(selected, selected[1:])):
        raise ValueError("Expected ascending unique MD in the scoring window")
    if selected[0][0] - WINDOW_M[0] > 0.2 or WINDOW_M[1] - selected[-1][0] > 0.2:
        raise ValueError("LAS does not cover the declared scoring window")
    return selected


def blind_las(rows):
    """Fresh LAS with measured depth and gamma ray only."""
    return (
        "~V\nVERS. 2.0 : version\nWRAP. NO : unwrapped\n"
        f"~W\nSTRT.M {rows[0][0]} : start\nSTOP.M {rows[-1][0]} : stop\n"
        f"STEP.M 0.152 : nominal spacing\nNULL. {NULL} : missing\n"
        "~C\nDEPT.M : measured depth\nGR.GAPI : measured gamma ray\n~A\n"
        + "".join(f"{md} {gr if math.isfinite(gr) else NULL}\n" for md, gr in rows)
    ).encode("ascii")


def datum_residuals(rows, anchors):
    md = [row[0] for row in rows]
    result = []
    for point, hydro_tvd in anchors:
        j = bisect.bisect_left(md, point)
        if not 0 < j < len(rows):
            raise ValueError("Datum anchor outside LAS coverage")
        a_md, a_z = rows[j - 1]
        b_md, b_z = rows[j]
        if b_md - a_md > 0.2 or any(not math.isfinite(z) or z == NULL for z in (a_z, b_z)):
            raise ValueError("Datum anchor lacks two usable bracketing samples")
        tvd = -(a_z + (b_z - a_z) * (point - a_md) / (b_md - a_md))
        result.append({"md_rkb_m": point, "report_tvd_msl_m": hydro_tvd,
                       "las_tvd_msl_m": tvd, "difference_m": tvd - hydro_tvd})
    return result


def score_boundaries(predictions, reference, tolerance_m=TOLERANCE_M):
    """Maximize one-to-one match count, then minimize total absolute residual."""
    predicted, expected = sorted(predictions), sorted(reference)
    n, m = len(predicted), len(expected)

    @lru_cache(maxsize=None)
    def best(i, j):
        if i == n or j == m:
            return 0, 0.0, ()
        choices = [best(i + 1, j), best(i, j + 1)]
        error = abs(predicted[i] - expected[j][0])
        if error <= tolerance_m:
            count, total, pairs = best(i + 1, j + 1)
            choices.append((count + 1, total + error, ((i, j),) + pairs))
        return min(choices, key=lambda x: (-x[0], x[1], x[2]))

    count, total, pairs = best(0, 0)
    used_preds, used_refs = {i for i, _ in pairs}, {j for _, j in pairs}
    return {
        "tolerance_m": tolerance_m,
        "predictions": n,
        "reference_boundaries": m,
        "matches": count,
        "precision_vs_published_subset": count / n if n else None,
        "recall": count / m if m else None,
        "f1_vs_published_subset": 2 * count / (n + m) if n + m else None,
        "matched_mae_m": total / count if count else None,
        "matched": [{"pick_m": predicted[i], "reference_m": expected[j][0],
                     "reference_name": expected[j][1], "signed_error_m": predicted[i] - expected[j][0]}
                    for i, j in pairs],
        "unconfirmed_prediction_depths_m": [d for i, d in enumerate(predicted) if i not in used_preds],
        "missed_reference": [{"reference_m": d, "reference_name": n}
                             for j, (d, n) in enumerate(expected) if j not in used_refs],
    }


def checked(response, stage):
    if not response.is_success:
        raise RuntimeError(f"{stage} failed ({response.status_code}): {response.text[:280]}")
    return response.json()


def predict(client, gr_rows):
    project = checked(client.post("/api/projects/", json={"name": "Astero benchmark"}), "project")
    well = checked(client.post("/api/wells/", json={
        "project_id": project["id"], "name": "Astero 35/11-13", "depth_unit": "M", "unit_system": "si",
    }), "well")
    path = f"/api/wells/{well['id']}"
    uploaded = checked(client.post(
        f"{path}/upload-las", files={"file": ("astero-depth-gr.las", blind_las(gr_rows), "text/plain")},
    ), "LAS upload")
    receipt = uploaded["import_receipt"]
    if receipt["depth"]["unit"] != "M" or uploaded["curves"] != ["DEPT", "GR"]:
        raise ValueError("Blind input must contain only metre-depth and GR")
    qc = checked(client.get(f"{path}/advanced-qc"), "QC")
    if qc["log_run_id"] != uploaded["log_run_id"] or receipt["samples_imported"] != len(gr_rows):
        raise ValueError("QC or accepted samples do not match the requested run")
    gr = qc["curve_stats"]["GR"]
    result = checked(client.post(f"{path}/auto-pick-tops", json={
        "log_run_id": uploaded["log_run_id"], "curve": "GR", "threshold": THRESHOLD, "min_gap": MIN_GAP_M,
    }), "auto-pick")
    return {
        "accepted_rows": receipt["samples_imported"], "warnings": receipt["warnings"],
        "gr_valid": gr["valid_points"], "gr_missing": gr["missing_points"],
    }, [p["depth"] for p in result["picks"]]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("local_las", type=Path, help="pinned organizer LAS; never auto-downloaded")
    args = parser.parse_args()
    with args.local_las.open("rb") as file:
        raw = file.read(6_000_001)
    if len(raw) > 6_000_000 or hashlib.sha256(raw).hexdigest() != SOURCE_SHA256:
        raise ValueError("Astero input does not match the pinned LAS size and SHA-256")
    source = raw.decode("utf-8-sig")
    rows = project_columns(source, [("DEPT", "M"), ("GR", "GAPI")])
    if {"backend.main", "backend.database", "database"} & sys.modules.keys():
        raise RuntimeError("Run the benchmark in a fresh process")
    sys.path.insert(0, str(ROOT))
    with tempfile.TemporaryDirectory(prefix="borelia-astero-tops-") as scratch:
        for key in list(os.environ):
            if key.startswith(("BORELIA_", "AUTH_", "OTEL_")):
                del os.environ[key]
        os.environ.update({
            "BORELIA_DB_PATH": str(Path(scratch) / "benchmark.db"),
            "BORELIA_ARTIFACT_DIR": str(Path(scratch) / "artifacts"),
            "BORELIA_ENV": "test", "AUTH_MODE": "header",
        })
        from fastapi.testclient import TestClient

        from backend.database import engine
        from backend.main import app
        from backend.version import __version__

        try:
            with TestClient(app, headers={"X-User-Role": "admin"}) as client:
                qc, predictions = predict(client, rows)
        finally:
            engine.dispose()

    # Coordinates and official reference depths are used only after predictions.
    ties = datum_residuals(project_columns(source, [("DEPT", "M"), ("Z_LOC", None)]), DATUM_ANCHORS)
    aligned = all(abs(x["difference_m"]) <= 0.03 for x in ties)
    report = {
        "well": "Astero 35/11-13 (Sodir 5063)",
        "app_version": __version__,
        "scope": "one-well localization of anonymous GR breaks; no formation naming or equivalence",
        "sources": {"las": SOURCE_URL, "las_git_blob": SOURCE_BLOB, "las_sha256": SOURCE_SHA256,
                    "tops": TOPS_URL, "datum_report": REPORT_URL, "wireline_completion_log": COMPLETION_LOG_URL},
        "parameters": {"window_m_md_rkb": WINDOW_M, "curve": "GR", "threshold": THRESHOLD,
                       "min_gap_m": MIN_GAP_M, "comparison_tolerance_m": TOLERANCE_M},
        "import_qc": qc,
        "datum_tie": {"aligned": aligned, "max_allowed_offset_m": 0.03, "anchors": ties},
        "picks_m_md": predictions,
        "score": score_boundaries(predictions, REFERENCE) if aligned else None,
        "interpretation": "Unconfirmed picks need not be false geological boundaries.",
    }
    print(json.dumps(report, indent=2, allow_nan=False))
    return 0 if aligned else 1


if __name__ == "__main__":
    raise SystemExit(main())
