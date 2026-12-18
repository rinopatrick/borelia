"""Acceptance for the offline Volve workflow and exact-depth scoring."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from scripts.benchmark_volve_vsh import compare_vsh


def test_scores_exact_depths_and_counts_gaps():
    score = compare_vsh(
        ["100.1", "100.2", "100.3", "100.4", None],
        [0.2, 0.3, None, 0.6, 0.1],
        [100.1, 100.2, 100.3, 100.5, None],
        [0.25, None, 0.45, 0.1, 0.2],
    )
    assert score["matched_depths"] == 3
    assert score["compared_rows"] == 1
    assert score["reference_depths_absent_from_prediction"] == 1
    assert score["predicted_depths_absent_from_reference"] == 1
    assert score["missing_reference_depth"] == score["missing_prediction_depth"] == 1
    assert score["missing_reference_values_at_matched_depth"] == 1
    assert score["missing_prediction_values_at_matched_depth"] == 1
    assert score["coverage_of_all_reference_rows"] == pytest.approx(0.2)
    assert score["mae"] == pytest.approx(0.05)
    assert score["mean_signed_error"] == pytest.approx(0.05)


def test_duplicate_depth_is_rejected_instead_of_overwritten():
    with pytest.raises(ValueError, match="Duplicate depth"):
        compare_vsh([100], [0.2], [100, 100.0], [0.25, 0.3])


def test_no_overlap_emits_null_errors_instead_of_perfect_score():
    score = compare_vsh([100], [0.2], [100.0001], [0.2])
    assert score["coverage_of_all_reference_rows"] == 0
    assert score["mae"] is None
    assert score["rmse"] is None


def test_cli_runs_full_flow_without_touching_inherited_database(tmp_path):
    outside = tmp_path / "configured.db"
    root = Path(__file__).resolve().parents[1]
    result = subprocess.run(
        [sys.executable, str(root / "scripts" / "benchmark_volve_vsh.py")],
        cwd=tmp_path,
        env={**os.environ, "BORELIA_DATABASE_URL": f"sqlite:///{outside}"},
        capture_output=True,
        check=True,
        text=True,
        timeout=60,
    )
    assert not outside.exists()
    report = json.loads(result.stdout)
    assert report["passed"] is True
    assert report["import"]["accepted_rows"] == 200
    assert report["import"]["warnings"] == []
    assert report["qc"] == {"gr_valid": 200, "gr_missing": 0}
    assert report["comparisons"]["route_defaults"]["mae"] == pytest.approx(0.015049)
    calibrated = report["comparisons"]["interval_calibrated"]
    assert calibrated["coverage_of_all_reference_rows"] == 1
    assert calibrated["mae"] == pytest.approx(0.0000315)
