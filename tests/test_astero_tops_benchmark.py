"""Scoring and leakage controls; real LAS is only tested with an opt-in local copy."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from scripts.benchmark_astero_tops import blind_las, datum_residuals, project_columns, score_boundaries


def test_projection_strips_non_measured_features_and_interpretation():
    source = (
        "~C\nDEPT.M : depth\nZ_LOC._ : location\nLITH._ : labels\nCONF._ : confidence\nGR.GAPI : ray\n~A\n"
        "2925.0 -2900 99 50 45.0\n3268.0 -3240 98 69 60.0\n"
    )
    rows = project_columns(source, [("DEPT", "M"), ("GR", "GAPI")])
    assert rows == [(2925.0, 45.0), (3268.0, 60.0)]
    projected = blind_las(rows).decode()
    assert "~C\nDEPT.M : measured depth\nGR.GAPI : measured gamma ray\n" in projected
    assert not any(key in projected for key in ("Z_LOC", "LITH", "CONF", "-2900"))
    with pytest.raises(ValueError, match="Unexpected unit"):
        project_columns(source.replace("DEPT.M", "DEPT.FT"), [("DEPT", "M"), ("GR", "GAPI")])


def test_score_is_one_to_one_and_counts_missing_even_for_duplicate_formation_names():
    report = score_boundaries([100.6, 130], [(100.0, "Heather"), (101.0, "Heather")])
    assert report["matches"] == 1
    assert report["matched"][0]["reference_m"] == 101.0
    assert report["matched"][0]["signed_error_m"] == pytest.approx(-0.4)
    assert report["matched_mae_m"] == pytest.approx(0.4)
    assert report["precision_vs_published_subset"] == report["recall"] == 0.5
    assert report["unconfirmed_prediction_depths_m"] == [130]
    assert report["missed_reference"] == [{"reference_m": 100.0, "reference_name": "Heather"}]


def test_score_prefers_maximum_matches_over_greedy_nearest():
    report = score_boundaries([100.0, 101.9], [(101.4, "A"), (102.0, "B")])
    assert report["matches"] == 2
    assert [p["reference_name"] for p in report["matched"]] == ["A", "B"]


def test_missed_score_does_not_report_zero_mae():
    report = score_boundaries([101.6], [(100.0, "Top")])
    assert report["matches"] == 0
    assert report["matched_mae_m"] is None
    assert report["recall"] == 0


def test_datum_tie_interpolates_tvdss_only_for_comparison():
    rows = [(3000.0, -2975.1), (3000.152, -2975.25)]
    assert datum_residuals(rows, [(3000.076, 2975.175)])[0]["difference_m"] == pytest.approx(0)
    with pytest.raises(ValueError, match="anchor outside"):
        datum_residuals(rows, [(3001.0, 2976)])


def test_pinned_las_real_run_when_available(tmp_path):
    local_las = os.environ.get("BORELIA_ASTERO_LAS")
    if not local_las:
        pytest.skip("Opt-in local Astero LAS is not vendored")
    inherited_db = tmp_path / "do-not-create.db"
    root = Path(__file__).resolve().parents[1]
    result = subprocess.run(
        [sys.executable, str(root / "scripts/benchmark_astero_tops.py"), local_las],
        cwd=tmp_path,
        env={**os.environ, "BORELIA_DATABASE_URL": f"sqlite:///{inherited_db}"},
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
    )
    report = json.loads(result.stdout)
    assert not inherited_db.exists()
    assert report["datum_tie"]["aligned"] is True
    assert report["import_qc"]["gr_valid"] == 2257
    assert report["import_qc"]["gr_missing"] == 0
    assert report["score"]["predictions"] == 48
    assert report["score"]["reference_boundaries"] == 3
    assert report["score"]["matches"] == 0
