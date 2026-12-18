"""Synthetic version-1 preview contract; no databases, field logs, or target picks."""

from dataclasses import replace

import numpy as np
import pytest

from backend.crosswell_top_projection import SurveyTvdss, TopMarker, WellGammaRay, preview_project_tops


def _motif(x):
    return (
        19 * np.exp(-(((x + 1.9) / 0.65) ** 2))
        - 14 * np.exp(-(((x - 0.2) / 0.8) ** 2))
        + 8 * np.exp(-(((x - 1.8) / 0.75) ** 2))
    )


def _different_motif(x):
    return 21 * np.exp(-(((x + 0.8) / 0.95) ** 2)) - 18 * np.exp(-(((x - 1.2) / 0.55) ** 2))


def _well(survey_id, motifs, *, offset, step=0.25, md_unit="m", depth_factor=1.0):
    tvd = np.arange(100, 180 + step / 2, step)
    value = sum([np.zeros_like(tvd) + 65] + [amp * shape(tvd - top) for top, shape, amp in motifs])
    md_per_m = depth_factor / (0.3048 if md_unit == "ft" else 1.0)
    traj = SurveyTvdss(survey_id, "SYNTHETIC:COMMON_MSL:v1", md_unit, [offset, offset + 100 * md_per_m], [90, 190])
    return WellGammaRay(offset + (tvd - 90) * md_per_m, value, traj)


def _source():
    return _well("source:s1", [(125, _motif, 1.0)], offset=4), [TopMarker("top1", 39)]


def _preview(source, targets, markers=None, window=(116, 168)):
    return preview_project_tops(source, targets, markers if markers is not None else [TopMarker("top1", 39)], window)


def test_known_mixed_unit_shift_and_amplitude_scale_without_target_top_labels():
    source = _well("source:s1", [(125, _motif, 1.0), (140, _different_motif, 1.0)], offset=4)
    targets = _well(
        "target:s2",
        [(133, _motif, 1.7), (148, _different_motif, 0.7)],
        offset=20,
        step=0.4,
        md_unit="ft",
        depth_factor=1.12,
    )
    result = _preview(source, targets, [TopMarker("top1", 39), TopMarker("top2", 54)])
    assert result.method == "gr_shape_tvdss_v1"
    assert result.status == "preview"
    assert (result.source_survey_id, result.target_survey_id, result.vertical_datum_id) == (
        "source:s1",
        "target:s2",
        "SYNTHETIC:COMMON_MSL:v1",
    )
    assert [p.status for p in result.markers] == ["candidate", "candidate"]
    assert [p.target_tvdss_m for p in result.markers] == pytest.approx([133, 148], abs=0.5)
    expected_md = [20 + (tvd - 90) * 1.12 / 0.3048 for tvd in [133, 148]]
    assert [p.target_md for p in result.markers] == pytest.approx(expected_md, abs=2.0)
    assert [p.target_md_unit for p in result.markers] == ["ft", "ft"]


def test_identical_separated_motifs_are_ambiguous():
    source, _ = _source()
    targets = _well("target:s2", [(133, _motif, 1.0), (149, _motif, 1.0)], offset=20)
    [result] = _preview(source, targets).markers
    assert result.status == "ambiguous_peaks"
    assert result.target_md is None and result.target_tvdss_m is None


@pytest.mark.parametrize("remove", [True, False])
def test_target_coverage_gap_not_interpolated(remove):
    source, _ = _source()
    target = _well("target:s2", [(133, _motif, 1.0)], offset=20)
    hole = (target.md < 61) | (target.md > 65)
    if remove:
        target = replace(target, md=target.md[hole], gr_gapi=target.gr_gapi[hole])
    else:
        target = replace(target, gr_gapi=np.where(hole, target.gr_gapi, np.nan))
    [result] = _preview(source, target, window=(132, 134)).markers
    assert result.status == "target_coverage_gap"
    assert result.target_md is None


def test_flat_source_gr_abstains_not_zero_depth():
    source = _well("source:s1", [], offset=4)
    targets = _well("target:s2", [(133, _motif, 1.0)], offset=20)
    assert _preview(source, targets).markers[0].status == "flat_source_gr"


@pytest.mark.parametrize("what", ["missing", "unmatched", "duplicate_stations", "reverse_survey", "unknown_unit"])
def test_reference_and_trajectory_are_mandatory_and_compatible(what):
    source, _ = _source()
    target = _well("target:s2", [(133, _motif, 1.0)], offset=20)
    trajectory = target.trajectory
    if what == "missing":
        trajectory = None
    elif what == "unmatched":
        trajectory = replace(trajectory, vertical_datum_id="DIFFERENT_DATUM")
    elif what == "duplicate_stations":
        trajectory = replace(trajectory, md=[20, 20])
    elif what == "reverse_survey":
        trajectory = replace(trajectory, tvdss_m=[190, 90])
    else:
        trajectory = replace(trajectory, md_unit="yd")
    result = _preview(source, replace(target, trajectory=trajectory))
    assert result.status == "abstained"
    assert result.markers[0].target_md is None


def test_source_marker_outside_survey_stations_is_not_extrapolated():
    source, _ = _source()
    targets = _well("target:s2", [(133, _motif, 1.0)], offset=20)
    assert _preview(source, targets, [TopMarker("top1", 110)]).markers[0].status == "source_coverage_gap"


@pytest.mark.parametrize("second_depth", [133, 127])
def test_distinct_order_checks_never_reassign_unsafe_candidates(second_depth):
    second_motif = _motif if second_depth == 133 else _different_motif
    source = _well("source:s1", [(125, _motif, 1.0), (140, second_motif, 1.0)], offset=4)
    motifs = [(133, _motif, 1.0)]
    if second_depth != 133:
        motifs.append((second_depth, second_motif, 1.0))
    targets = _well("target:s2", motifs, offset=20)
    results = _preview(source, targets, [TopMarker("top1", 39), TopMarker("top2", 54)]).markers
    assert [p.status for p in results] == ["unordered_or_reused_candidate"] * 2
    assert all(p.target_md is None for p in results)


def test_otherwise_good_peak_rejected_when_range_has_uninspected_gap():
    source, _ = _source()
    target = _well("target:s2", [(133, _motif, 1.0)], offset=20)
    values = target.gr_gapi.copy()
    # One explicitly missing raw sample between 0.5 m grid positions.
    values[target.md == 90.25] = np.nan
    result = _preview(source, replace(target, gr_gapi=values))
    assert result.status == "abstained" and result.reason == "target_coverage_gap"
    assert result.markers[0].target_md is None


def test_target_search_edge_is_not_presented_as_unambiguous():
    source, _ = _source()
    target = _well("target:s2", [(133, _motif, 1.0)], offset=20)
    assert _preview(source, target, window=(133, 166)).markers[0].status == "search_boundary"


def test_no_alternative_is_invented_for_unmatched_target_gr():
    source, _ = _source()
    target = _well("target:s2", [], offset=20)
    assert _preview(source, target).markers[0].status == "no_similar_target_gr"


def test_survey_will_not_accept_depth_conversion_faster_than_hole_distance():
    source, _ = _source()
    target = _well("target:s2", [], offset=20)
    counterfeit_trajectory = replace(target.trajectory, tvdss_m=[88, 199])
    result = _preview(source, replace(target, trajectory=counterfeit_trajectory))
    assert result.reason == "missing_or_invalid_trajectory"


def test_duplicate_source_depth_refused():
    source, _ = _source()
    target = _well("target:s2", [(133, _motif, 1.0)], offset=20)
    with pytest.raises(ValueError, match="depths must be distinct"):
        _preview(source, target, [TopMarker("top1", 39), TopMarker("top2", 39)])
