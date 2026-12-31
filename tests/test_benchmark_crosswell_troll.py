"""Offline tests for the frozen Troll West cross-well projection benchmark harness."""

import hashlib
import math

import numpy as np
import pytest
from fastapi.testclient import TestClient

from backend.crosswell_top_projection import SurveyTvdss, TopMarker, WellGammaRay, preview_project_tops
from backend.main import app
from scripts.benchmark_crosswell_troll import (
    FROZEN_HASHES,
    MAX_DATUM_ANCHOR_DIFF_M,
    TARGET_SEARCH_TVDSS_M,
    blind_las,
    datum_alignment,
    datum_residuals,
    min_curv_tvdss,
    reference_tvdss,
    run_pair_preview,
    score_projection,
    survey_stations,
    symmetry_check,
    verify_frozen_hashes,
    verify_las_file,
)


def test_min_curv_tvdss_vertical_and_inclined_analytical_values():
    vertical = min_curv_tvdss([(100.0, 0.0, 0.0), (200.0, 0.0, 0.0)], kb_m=25.0)
    assert vertical == [(100.0, 75.0), (200.0, 175.0)]

    inclined = min_curv_tvdss([(100.0, 60.0, 0.0)], kb_m=25.0)
    # One build interval from the vertical surface origin to MD 100 at 60 deg.
    expected_inclined = 0.5 * 100.0 * (1.0 + 0.5) * (2.0 / math.radians(60.0)) * math.tan(math.radians(60.0) / 2.0)
    assert inclined[0][0] == 100.0
    assert inclined[0][1] == pytest.approx(expected_inclined - 25.0)

    # A dogleg is integrated with the minimum-curvature radius factor, not chord.
    bent = min_curv_tvdss([(100.0, 0.0, 0.0), (200.0, 90.0, 0.0)], kb_m=0.0)
    r = (100.0 / math.radians(90.0)) * math.tan(math.radians(90.0) / 2.0)
    expected_tvd = 100.0 * math.cos(0.0) + r * (math.sin(math.radians(90.0)) - math.sin(0.0))
    assert bent[-1][0] == 200.0
    assert bent[-1][1] == pytest.approx(expected_tvd)

    with pytest.raises(ValueError, match="strictly increasing"):
        min_curv_tvdss([(100.0, 0.0, 0.0), (100.0, 0.0, 0.0)], kb_m=0.0)


def test_datum_residuals_and_alignment_pass_and_fail_closed():
    las_rows = [(1200.0, -1180.0), (1200.1, -1180.1), (1200.2, -1180.2)]
    shell = [(1200.15, 1180.15)]
    rows = datum_residuals(las_rows, shell, min_md_m=0.0)
    assert rows[0]["difference_m"] == pytest.approx(0.0)

    # Stations below 1100 m are excluded from the datum tie by protocol.
    assert datum_residuals([(100.0, -80.0), (100.1, -80.1)], [(100.05, 80.05)]) == []
    assert datum_residuals(las_rows, [(1200.15, 1180.15)], min_md_m=1100.0)[0]["difference_m"] == pytest.approx(0.0)

    with pytest.raises(ValueError, match="outside LAS coverage"):
        datum_residuals(las_rows, [(200.0, 180.0)], min_md_m=0.0)
    gapped = [(1200.0, -1180.0), (1200.5, -1180.5)]
    with pytest.raises(ValueError, match="bracketing"):
        datum_residuals(gapped, [(1200.2, 1180.2)], min_md_m=0.0)
    with pytest.raises(ValueError, match="bracketing"):
        datum_residuals([(1200.0, -1180.0), (1200.1, -999.25)], [(1200.05, 1180.05)], min_md_m=0.0)

    aligned = datum_alignment(las_rows, shell, max_diff_m=0.05)
    assert aligned["aligned"] is True and aligned["max_abs_difference_m"] == pytest.approx(0.0)
    off = datum_alignment(las_rows, [(1200.15, 1180.23)], max_diff_m=0.05)
    assert off["aligned"] is False and off["max_abs_difference_m"] == pytest.approx(0.08)
    assert datum_alignment(las_rows, [(200.0, 180.0)], max_diff_m=0.05)["aligned"] is False
    assert datum_alignment([(1200.0, -1180.0), (1200.1, -1180.1)], [(1200.0, 1180.0)], max_diff_m=0.05)["aligned"] is False
    assert datum_alignment([(100.0, -80.0), (100.1, -80.1)], [(100.05, 80.05)], max_diff_m=0.05)["aligned"] is False
    assert MAX_DATUM_ANCHOR_DIFF_M == 0.05


def test_verify_frozen_hashes_passes_on_repo_and_raises_on_tamper(tmp_path):
    verify_frozen_hashes()
    for path, expected in FROZEN_HASHES.items():
        assert hashlib.sha256(path.read_bytes()).hexdigest() == expected

    tampered = tmp_path / "tampered.py"
    tampered.write_text("print('changed')\n", encoding="utf-8")
    with pytest.raises(ValueError, match="Freeze hash mismatch"):
        verify_frozen_hashes({tampered: "0" * 64})


def test_verify_las_file_checks_size_sha256_and_git_blob(tmp_path):
    payload = b"~V\nVERS. 2.0 : version\n"
    blob = hashlib.sha1(f"blob {len(payload)}\0".encode("ascii") + payload).hexdigest()
    spec = {
        "las_name": "fake.las",
        "size": len(payload),
        "sha256": hashlib.sha256(payload).hexdigest(),
        "git_blob": blob,
    }
    path = tmp_path / "fake.las"
    path.write_bytes(payload)
    assert verify_las_file(path, spec) == payload
    with pytest.raises(ValueError, match="size and SHA-256"):
        verify_las_file(path, {**spec, "size": len(payload) + 1})
    with pytest.raises(ValueError, match="size and SHA-256"):
        verify_las_file(path, {**spec, "sha256": "0" * 64})
    with pytest.raises(ValueError, match="git blob"):
        verify_las_file(path, {**spec, "git_blob": "0" * 40})


def test_score_projection_all_four_buckets_and_exact_boundary():
    markers = [
        {"marker_id": "exact_boundary", "status": "candidate", "target_tvdss_m": 101.5, "similarity": 0.91},
        {"marker_id": "inside", "status": "candidate", "target_tvdss_m": 118.6, "similarity": 0.9},
        {"marker_id": "too_far", "status": "candidate", "target_tvdss_m": 125.0, "similarity": 0.95},
        {"marker_id": "flat", "status": "flat_source_gr"},
        {"marker_id": "ambiguous", "status": "ambiguous_peaks"},
        {"marker_id": "unconfirmed_extra", "status": "candidate", "target_tvdss_m": 140.0, "similarity": 0.88},
        {"marker_id": "absent_extra", "status": "search_boundary"},
    ]
    reference = {
        "exact_boundary": 100.0,
        "inside": 120.0,
        "too_far": 130.0,
        "flat": 110.0,
        "ambiguous": 112.0,
    }
    score = score_projection(markers, reference, tolerance_m=1.5)

    assert score["total_source_markers"] == 7
    assert score["scorable_reference_markers"] == 5
    assert score["candidate_count"] == 4
    assert score["matched_count"] == 2
    assert score["mismatched_count"] == 1
    assert score["abstained_count"] == 2
    assert score["not_in_target_reference_count"] == 2
    assert score["abstention_reasons"] == {"ambiguous_peaks": 1, "flat_source_gr": 1}

    matched = {row["marker_id"]: row for row in score["matched"]}
    assert matched["exact_boundary"]["abs_error_m"] == pytest.approx(1.5)
    assert matched["inside"]["signed_error_m"] == pytest.approx(-1.4)
    assert score["matched_mae_m"] == pytest.approx((1.5 + 1.4) / 2)
    assert score["matched_rmse_m"] == pytest.approx(math.sqrt((1.5**2 + 1.4**2) / 2))
    assert score["matched_signed_bias_m"] == pytest.approx((1.5 - 1.4) / 2)

    [mismatch] = score["mismatched"]
    assert mismatch["marker_id"] == "too_far"
    assert mismatch["abs_error_m"] == pytest.approx(5.0)
    assert score["mismatched_mae_m"] == pytest.approx(5.0)
    assert {row["marker_id"]: row["reason"] for row in score["abstained"]} == {
        "flat": "flat_source_gr",
        "ambiguous": "ambiguous_peaks",
    }
    categories = {row["marker_id"]: row["category"] for row in score["not_in_target_reference"]}
    assert categories == {
        "unconfirmed_extra": "unconfirmed_candidate",
        "absent_extra": "abstained_absent_formation",
    }


def test_score_projection_empty_sets_do_not_report_zero_error():
    score = score_projection([], {})
    assert score["matched_count"] == score["mismatched_count"] == 0
    assert score["matched_mae_m"] is None
    assert score["matched_rmse_m"] is None
    assert score["matched_signed_bias_m"] is None
    assert score["mismatched_mae_m"] is None


def test_reference_tvdss_and_survey_stations_are_bracketed_and_ordered():
    coords = [(100.0, -80.0), (100.1, -80.1), (100.2, -80.2)]
    assert reference_tvdss(coords, [("Top", 100.15)]) == {"Top": pytest.approx(80.15)}
    with pytest.raises(ValueError, match="outside LAS coverage"):
        reference_tvdss(coords, [("Top", 200.0)])
    with pytest.raises(ValueError, match="bracketing"):
        reference_tvdss([(100.0, -80.0), (100.5, -80.5)], [("Top", 100.2)])

    stations = survey_stations([(100.0, -80.0), (100.1, -80.1), (100.2, -80.2)])
    assert stations == [(100.0, 80.0), (100.1, 80.1), (100.2, 80.2)]
    with pytest.raises(ValueError, match="strictly increasing"):
        survey_stations([(100.0, -80.0), (100.1, -80.0)])
    with pytest.raises(ValueError, match="strictly increasing|cannot increase faster"):
        survey_stations([(100.0, -80.0), (100.1, -79.5)])
    # A TVDSS step larger than the MD step (e.g. -80 -> -82 over 0.1 m) is impossible.
    with pytest.raises(ValueError, match="cannot increase faster"):
        survey_stations([(100.0, -80.0), (100.1, -82.0)])
    # Downsampling keeps both endpoints and stays below the API cap.
    many = [(100.0 + 0.1 * i, -(80.0 + 0.1 * i)) for i in range(5000)]
    capped = survey_stations(many)
    assert len(capped) == 4096
    assert capped[0] == (100.0, 80.0) and capped[-1] == pytest.approx((599.9, 579.9))


def _motif(md, center, width=1.2, amp=1.0):
    return amp * (30 * np.exp(-(((md - center) / width) ** 2)) - 28 * np.exp(-(((md - (center + 3.0)) / width) ** 2)))


def _synthetic_well(rows, stations, survey_id):
    return {
        "key": rows["key"],
        "label": rows["label"],
        "rows": rows["rows"],
        "stations": stations,
        "survey_id": survey_id,
    }


def _synthetic_case(
    wrong_channel=False, source_obs=150.0, target_expected=165.0
):
    md = 100.0 + 0.1 * np.arange(1201)  # 100..220 m MD, 0.1 m samples
    tvdss = md - 25.0
    stations = [(float(m), float(t)) for m, t in zip(md, tvdss)]

    src = np.full_like(md, 70.0)
    src += _motif(md, source_obs)
    tgt = np.full_like(md, 65.0)
    tgt += _motif(md, target_expected, amp=0.9)

    if wrong_channel:
        # Flat GR everywhere: no source marker can be a candidate, and a normal
        # offset family still round-trips abstentions.
        src = np.full_like(md, 70.0)
        tgt = np.full_like(md, 65.0)

    rows_src = [(float(m), float(g)) for m, g in zip(md, src)]
    rows_tgt = [(float(m), float(g)) for m, g in zip(md, tgt)]
    return (
        _synthetic_well({"key": "src", "label": "Synthetic Source", "rows": rows_src},
                        stations, "src_zloc_verified"),
        _synthetic_well({"key": "tgt", "label": "Synthetic Target", "rows": rows_tgt},
                        stations, "tgt_zloc_verified"),
    )


def test_run_pair_preview_end_to_end_round_trip_is_read_only():
    source, target = _synthetic_case()
    window = (110.0, 180.0)
    # Flat markers sit where the whole ±4 m window is flat; 105 is clear of 150's motif.
    forward_tops = [("Matched Fm", 150.0), ("Flat Fm", 105.0)]
    reverse_tops = [("Matched Fm", 165.0), ("Flat Fm", 105.0)]

    with TestClient(app, headers={"X-User-Role": "admin"}) as client:
        run = run_pair_preview(
            client, source, target, forward_tops, reverse_tops, target_search_tvdss_m=window,
            project_name="Synthetic Troll benchmark",
        )

    assert run["source"]["import_receipt"]["samples_imported"] == 1201
    assert run["source"]["qc"] == {"log_run_id": run["source"]["log_run_id"], "gr_valid": 1201, "gr_missing": 0}
    assert run["target"]["qc"] == {"log_run_id": run["target"]["log_run_id"], "gr_valid": 1201, "gr_missing": 0}
    assert run["formation_tops_after_preview"] == {"source": 0, "target": 0}

    forward = run["forward"]["response"]
    reverse = run["reverse"]["response"]
    for body in (forward, reverse):
        assert body["preview_only"] is True
        assert body["survey_provenance"] == "caller_supplied"
        assert body["projection"]["method"] == "gr_shape_tvdss_v1"
        assert body["projection"]["status"] == "preview"

    forward_markers = {m["marker_id"]: m for m in forward["projection"]["markers"]}
    reverse_markers = {m["marker_id"]: m for m in reverse["projection"]["markers"]}
    assert forward_markers["Matched Fm"]["status"] == "candidate"
    assert forward_markers["Matched Fm"]["target_tvdss_m"] == pytest.approx(140.0)
    assert forward_markers["Flat Fm"]["status"] == "flat_source_gr"
    assert forward_markers["Flat Fm"]["target_tvdss_m"] is None
    assert reverse_markers["Matched Fm"]["status"] == "candidate"
    assert reverse_markers["Matched Fm"]["target_tvdss_m"] == pytest.approx(125.0)
    assert reverse_markers["Flat Fm"]["status"] == "flat_source_gr"

    forward_score = score_projection(
        forward["projection"]["markers"],
        {"Matched Fm": 140.0, "Flat Fm": 80.0},
    )
    reverse_score = score_projection(
        reverse["projection"]["markers"],
        {"Matched Fm": 125.0, "Flat Fm": 80.0},
        )
    assert forward_score["matched_count"] == 1
    assert forward_score["abstained"] == [{"marker_id": "Flat Fm", "reason": "flat_source_gr", "reference_tvdss_m": 80.0}]
    assert reverse_score["matched_count"] == 1
    symmetry = symmetry_check(forward_score, reverse_score)
    assert symmetry["compared_markers"] == 2
    assert symmetry["same_outcome_count"] == 2
    assert symmetry["same_outcome_fraction"] == 1.0
    assert symmetry["outcome_counts"] == {
        "matched": {"forward": 1, "reverse": 1},
        "mismatched": {"forward": 0, "reverse": 0},
        "abstained": {"forward": 1, "reverse": 1},
        "not_in_target_reference": {"forward": 0, "reverse": 0},
    }
    formations = {row["marker_id"]: row for row in symmetry["formations"]}
    assert formations["Matched Fm"]["forward"] == "matched"
    assert formations["Matched Fm"]["reverse"] == "matched"
    assert formations["Matched Fm"]["forward_target_tvdss_m"] == pytest.approx(140.0)
    assert formations["Matched Fm"]["reverse_target_tvdss_m"] == pytest.approx(125.0)
    assert formations["Flat Fm"]["forward"] == formations["Flat Fm"]["reverse"] == "abstained"
    assert formations["Flat Fm"]["forward_target_tvdss_m"] is None


def test_run_pair_preview_preserves_abstention_when_no_candidate_exists():
    source, target = _synthetic_case(wrong_channel=True)
    with TestClient(app, headers={"X-User-Role": "admin"}) as client:
        run = run_pair_preview(
            client, source, target,
            [("A Fm", 130.0), ("B Fm", 140.0)],
            [("A Fm", 130.0), ("B Fm", 140.0)],
            target_search_tvdss_m=(110.0, 180.0),
            project_name="Synthetic abstention benchmark",
        )
    for body in (run["forward"]["response"], run["reverse"]["response"]):
        assert body["preview_only"] is True
        assert [m["status"] for m in body["projection"]["markers"]] == ["flat_source_gr", "flat_source_gr"]
    assert run["formation_tops_after_preview"] == {"source": 0, "target": 0}


def test_preview_module_contract_matches_blind_synthetic_shape():
    # Guard against accidental target-reference leakage into the projection inputs:
    # the pure module only receives caller-supplied marker IDs and source depths.
    source, target = _synthetic_case()
    md = np.array([row[0] for row in source["rows"]])
    src_gr = np.array([row[1] for row in source["rows"]])
    tgt_gr = np.array([row[1] for row in target["rows"]])
    stations = source["stations"]
    s_md = np.array([s[0] for s in stations])
    s_tvd = np.array([s[1] for s in stations])
    result = preview_project_tops(
        WellGammaRay(md, src_gr, SurveyTvdss(source["survey_id"], "SYN:MSL:v1", "m", s_md, s_tvd)),
        WellGammaRay(md, tgt_gr, SurveyTvdss(target["survey_id"], "SYN:MSL:v1", "m", s_md, s_tvd)),
        [TopMarker("Matched Fm", 150.0)],
        (110.0, 180.0),
    )
    assert result.status == "preview"
    assert result.markers[0].status == "candidate"
    assert result.markers[0].target_tvdss_m == pytest.approx(140.0)
    assert blind_las([(1230.0, 50.0), (1230.152, 51.0)]).startswith(b"~V\n")
    assert TARGET_SEARCH_TVDSS_M == (1235.0, 1620.0)
