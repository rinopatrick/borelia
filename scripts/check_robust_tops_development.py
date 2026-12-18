#!/usr/bin/env python
"""Opt-in Fensfjord/Fram development-only comparison. Never evaluates Astero."""

import argparse
import hashlib
import json
import os
import sys
import tempfile
from functools import lru_cache
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
SOURCE_COMMIT = "c8d01ee92c1c8e1ecba36f96cca6ea7b689338a1"
SOURCE_BLOB = "9dd940556531e729b691b84373e34a96bca9e067"
SOURCE_URL = (
    f"https://github.com/bolgebrygg/Force-2020-Machine-Learning-competition/blob/{SOURCE_COMMIT}"
    "/lithology_competition/data/las_files_Lithostrat_data/35_11-10.las"
)
TOPS_URL = "https://factpages.sodir.no/en/wellbore/pageview/exploration/with/pressureplots/3042"
DATUM_REPORT_URL = "https://factpages.sodir.no/pbl/geochemical_pdfs/3042_1.pdf#page=6"
RKB_ELEVATION_M = 22.0
# Read only for checking coordinate agreement after predictions, never input to the detector.
DATUM_ANCHORS = [(2648, 2647.6), (2654, 2653.6), (2724, 2723.5), (2747.5, 2746.9), (2798, 2797.3), (2833.5, 2832.8)]
WINDOW = (2640.0, 2840.0)
TOLERANCE_M = 1.5
REF = [(2648, "Ness"), (2718, "Etive"), (2728, "Rannoch"), (2746, "Oseberg"), (2801, "Drake"), (2818, "Cook")]
SETTINGS = {
    "legacy_gradient": {"threshold": 1.5, "min_gap": 6.096},
    "robust_step": {"method": "robust_step", "window_ft": 5.0, "min_gap_ft": 20.0, "min_snr": 3.0},
}


def comparison(picks, reference):
    predicted, expected = sorted(picks), sorted(depth for depth, _ in reference)
    n, m = len(predicted), len(expected)

    @lru_cache(maxsize=None)
    def best(i, j):
        if i == n or j == m:
            return 0, 0.0
        choices = [best(i + 1, j), best(i, j + 1)]
        distance = abs(predicted[i] - expected[j])
        if distance <= TOLERANCE_M:
            count, cost = best(i + 1, j + 1)
            choices.append((count + 1, cost + distance))
        return min(choices, key=lambda item: (-item[0], item[1]))

    count, cost = best(0, 0)
    return {"candidates": n, "reference_count": m, "matches": count,
            "matched_mae_m": cost / count if count else None,
            "precision_vs_published_subset": count / n if n else None,
            "recall": count / m if m else None}


def checked(response):
    if not response.is_success:
        raise RuntimeError(f"HTTP {response.status_code}: {response.text[:280]}")
    return response.json()


def run(client, upload):
    project = checked(client.post("/api/projects/", json={"name": "Fensfjord development benchmark"}))
    well = checked(client.post("/api/wells/", json={
        "name": "35/11-10 GR only", "project_id": project["id"], "depth_unit": "M", "unit_system": "si",
    }))
    path = f"/api/wells/{well['id']}"
    accepted = checked(client.post(f"{path}/upload-las", files={
        "file": ("fensfjord-gr.las", upload, "text/plain"),
    }))
    if accepted["curves"] != ["DEPT", "GR"] or accepted["import_receipt"]["depth"]["unit"] != "M":
        raise ValueError("Expected the reprojected GR-only log and native metre axis")
    qc = checked(client.get(f"{path}/advanced-qc"))
    if qc["log_run_id"] != accepted["log_run_id"]:
        raise ValueError("QC run does not match the GR-only upload")
    raw_picks = {}
    for method, params in SETTINGS.items():
        result = checked(client.post(f"{path}/auto-pick-tops", json={
            "curve": "GR", "log_run_id": accepted["log_run_id"], **params,
        }))
        raw_picks[method] = [pick["depth"] for pick in result["picks"]]
    # Official tops are used only in scoring, never in the prediction requests.
    return {"accepted": accepted["num_points"], "gr_qc_missing": qc["curve_stats"]["GR"]["missing_points"],
            "warnings": accepted["warnings"],
            "comparisons": {method: comparison(picks, REF) for method, picks in raw_picks.items()}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("local_las", type=Path, help="pinned local organizer 35_11-10.las; never downloaded")
    args = parser.parse_args()
    with args.local_las.open("rb") as handle:
        raw = handle.read(9_500_001)
    if len(raw) > 9_500_000:
        raise ValueError("LAS exceeds the development input size limit")
    git_blob = hashlib.sha1(f"blob {len(raw)}\0".encode() + raw, usedforsecurity=False).hexdigest()
    if git_blob != SOURCE_BLOB:
        raise ValueError("Not the pinned 35/11-10 LAS Git object")

    sys.path.insert(0, str(ROOT))
    from backend.las_parser import LASParser

    las = LASParser.parse_string(raw.decode("utf-8-sig"))
    units = {curve.mnemonic: curve.unit.upper() for curve in las.curves}
    if units.get(las.depth_key) != "M" or units.get("GR") != "GAPI":
        raise ValueError("Expected metre measured-depth and measured GR in gAPI")
    include = (las.depth >= WINDOW[0]) & (las.depth <= WINDOW[1])
    md, gr = las.depth[include], las.data["GR"][include]
    if len(md) < 3 or not np.all(np.diff(md) > 0):
        raise ValueError("Expected strictly ascending measured depth in the development window")
    las_gr_only = (
        "~V\nVERS. 2.0 : version\nWRAP. NO : unwrapped\n"
        f"~W\nSTRT.M {md[0]} : start\nSTOP.M {md[-1]} : stop\nSTEP.M 0.152 : spacing\n"
        "NULL. -999.25 : missing\n~C\nDEPT.M : measured depth\nGR.GAPI : measured GR\n~A\n"
        + "".join(f"{d:.10g} {g if np.isfinite(g) else -999.25:.10g}\n" for d, g in zip(md, gr, strict=True))
    ).encode()
    if {"backend.main", "backend.database", "database"} & sys.modules.keys():
        raise RuntimeError("Run the development benchmark in a fresh process")
    with tempfile.TemporaryDirectory(prefix="borelia-fensfjord-develop-") as scratch:
        for key in list(os.environ):
            if key.startswith(("BORELIA_", "AUTH_", "OTEL_")):
                del os.environ[key]
        os.environ.update({
            "BORELIA_DB_PATH": str(Path(scratch) / "dev.db"),
            "BORELIA_ARTIFACT_DIR": str(Path(scratch) / "artifacts"),
            "AUTH_MODE": "header", "BORELIA_ENV": "test",
        })
        from fastapi.testclient import TestClient
        from backend.database import engine
        from backend.main import app

        try:
            with TestClient(app, headers={"X-User-Role": "admin"}) as client:
                output = run(client, las_gr_only)
        finally:
            engine.dispose()

    # The pressure worksheet gives TVD RKB. The organizer's negative z_loc
    # is compared against TVD MSL after subtracting the published 22 m RKB.
    finite = np.isfinite(las.depth) & np.isfinite(las.data["Z_LOC"])
    anchor_md, anchor_tvd_rkb = np.asarray(DATUM_ANCHORS, dtype=float).T
    deltas = -np.interp(anchor_md, las.depth[finite], las.data["Z_LOC"][finite]) - (anchor_tvd_rkb - RKB_ELEVATION_M)
    max_anchor_difference_m = float(np.max(np.abs(deltas)))
    if max_anchor_difference_m > 0.15:
        raise ValueError("Fensfjord datum anchor difference exceeds the verified local bound")

    print(json.dumps({
        "scope": "Fensfjord 35/11-10 development comparison only; no Astero use, no accuracy claim",
        "sources": {"las": SOURCE_URL, "tops": TOPS_URL, "datum_report": DATUM_REPORT_URL, "las_git_blob": git_blob,
                    "las_sha256": hashlib.sha256(raw).hexdigest()},
        "window_m_md": WINDOW, "tolerance_m": TOLERANCE_M, "settings": SETTINGS,
        "max_anchor_difference_m": max_anchor_difference_m,
        **output,
    }, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
