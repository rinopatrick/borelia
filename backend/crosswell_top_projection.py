"""Pure, opt-in prototype for source-top projection to measured target GR.

Inputs must share one externally verified vertical datum realization. The caller
supplies trusted, surveyed TVDSS (metres, positive down) and lineage identifiers;
this module validates numerical compatibility, not the truth of that lineage.
Nothing is read from or written to external storage. This is not field validated.
"""

from collections.abc import Sequence
from dataclasses import dataclass, replace
from typing import Literal

import numpy as np

METHOD = "gr_shape_tvdss_v1"
_GRID_M = 0.5
_HALF_WINDOW_M = 4.0
_MAX_RAW_GAP_M = 1.5
_MAX_SEARCH_M = 400.0
_MIN_GR_RMS_GAPI = 1.0
_MIN_SIMILARITY = 0.85
_COMPETING_PEAK_DELTA = 0.08
_DISTINCT_M = 3.0
_OFFSETS = np.arange(-_HALF_WINDOW_M, _HALF_WINDOW_M + _GRID_M, _GRID_M)
_UNIT_METRES = {"m": 1.0, "ft": 0.3048}
Samples = Sequence[float] | np.ndarray


@dataclass(frozen=True)
class SurveyTvdss:
    survey_id: str  # versioned identifier; never substitute an inferred datum
    vertical_datum_id: str
    md_unit: Literal["m", "ft"]
    md: Samples
    tvdss_m: Samples  # metres below the shared vertical datum; negative is above it


@dataclass(frozen=True)
class WellGammaRay:
    md: Samples  # in the corresponding survey's MD unit, origin, and depth registration
    gr_gapi: Samples
    trajectory: SurveyTvdss | None


@dataclass(frozen=True)
class TopMarker:
    marker_id: str
    source_md: float


@dataclass(frozen=True)
class ProjectionMarker:
    marker_id: str
    status: str
    target_tvdss_m: float | None = None
    target_md: float | None = None
    target_md_unit: str | None = None
    similarity: float | None = None


@dataclass(frozen=True)
class ProjectionPreview:
    status: Literal["preview", "abstained"]
    markers: tuple[ProjectionMarker, ...]
    reason: str | None = None
    source_survey_id: str | None = None
    target_survey_id: str | None = None
    vertical_datum_id: str | None = None
    method: str = METHOD


@dataclass(frozen=True)
class _Trace:
    gr: np.ndarray
    tvd: np.ndarray
    invalid_samples: np.ndarray
    invalid_segments: np.ndarray

    def coverage_slice(self, lo: float, hi: float) -> slice | None:
        left = int(np.searchsorted(self.tvd, lo, side="right")) - 1
        right = int(np.searchsorted(self.tvd, hi, side="left"))
        if left < 0 or right >= len(self.tvd):
            return None
        if self.invalid_samples[right + 1] != self.invalid_samples[left]:
            return None
        if self.invalid_segments[right] != self.invalid_segments[left]:
            return None
        return slice(left, right + 1)

    def window(self, center: float) -> np.ndarray | None:
        x = center + _OFFSETS
        covered = self.coverage_slice(x[0], x[-1])
        if covered is None:
            return None
        return np.interp(x, self.tvd[covered], self.gr[covered])


def _vector(values: Samples) -> np.ndarray:
    return np.asarray(values, dtype=float)


def _increasing_finite(values: np.ndarray) -> bool:
    return (
        values.ndim == 1
        and values.size >= 2
        and bool(np.all(np.isfinite(values)))
        and bool(np.all(np.diff(values) > 0))
    )


def _survey_stations(survey: SurveyTvdss | None) -> tuple[np.ndarray, np.ndarray] | None:
    if not survey or not survey.survey_id.strip() or not survey.vertical_datum_id.strip():
        return None
    if survey.md_unit not in _UNIT_METRES:
        return None
    md = _vector(survey.md)
    tvd = _vector(survey.tvdss_m)
    if not (_increasing_finite(md) and _increasing_finite(tvd) and md.shape == tvd.shape):
        return None
    # Depth cannot increase faster than distance along the hole (allow round-off).
    if np.any(np.diff(tvd) > np.diff(md) * _UNIT_METRES[survey.md_unit] + 0.001):
        return None
    return md, tvd


def _trace(well: WellGammaRay, stations: tuple[np.ndarray, np.ndarray], md_unit: str) -> _Trace | None:
    md, gr = _vector(well.md), _vector(well.gr_gapi)
    if not _increasing_finite(md) or md.shape != gr.shape:
        return None
    survey_md, survey_tvd = stations
    covered = (md >= survey_md[0]) & (md <= survey_md[-1])
    md, gr = md[covered], gr[covered]
    if len(md) < 2:
        return None
    tvd = np.interp(md, survey_md, survey_tvd)
    invalid_samples = np.r_[0, np.cumsum(~np.isfinite(gr))]
    invalid_segments = np.r_[0, np.cumsum(np.diff(md) * _UNIT_METRES[md_unit] > _MAX_RAW_GAP_M)]
    return _Trace(gr, tvd, invalid_samples, invalid_segments)


def _shape(values: np.ndarray) -> np.ndarray | None:
    centered = values - np.mean(values)
    norm = float(np.linalg.norm(centered))
    if not np.isfinite(norm) or norm < np.sqrt(values.size) * _MIN_GR_RMS_GAPI:
        return None
    return centered / norm


def _find_candidate(
    source_shape: np.ndarray,
    depths: np.ndarray,
    target_shapes: np.ndarray,
    marker_id: str,
    stations: tuple[np.ndarray, np.ndarray],
    target_md_unit: str,
) -> ProjectionMarker:
    scores = np.where(np.isfinite(target_shapes[:, 0]), target_shapes @ source_shape, -np.inf)
    best = int(np.argmax(scores))
    if scores[best] < _MIN_SIMILARITY:
        return ProjectionMarker(marker_id, "no_similar_target_gr")
    if best == 0 or best == len(depths) - 1:
        return ProjectionMarker(marker_id, "search_boundary")
    # Compare separated local peaks, not adjacent samples of the same peak.
    peaks = (scores >= np.r_[-np.inf, scores[:-1]]) & (scores >= np.r_[scores[1:], -np.inf])
    # A narrow isolated sample cannot establish a peak's shape.
    if not (np.isfinite(scores[best - 1]) and np.isfinite(scores[best + 1])):
        return ProjectionMarker(marker_id, "no_similar_target_gr")
    competitors = (
        peaks & (np.abs(depths - depths[best]) >= _DISTINCT_M) & (scores >= scores[best] - _COMPETING_PEAK_DELTA)
    )
    if competitors.any():
        return ProjectionMarker(marker_id, "ambiguous_peaks")
    target_md, target_tvd = stations
    return ProjectionMarker(
        marker_id,
        "candidate",
        float(depths[best]),
        float(np.interp(depths[best], target_tvd, target_md)),
        target_md_unit,
        float(np.clip(scores[best], -1, 1)),
    )


def preview_project_tops(
    source: WellGammaRay,
    target: WellGammaRay,
    source_tops: Sequence[TopMarker],
    target_search_tvdss_m: tuple[float, float],
) -> ProjectionPreview:
    """Return ordered, distinct review candidates or explicit reasons to abstain.

    The fixed ±4 m measured-GR shape is compared on a 0.5 m grid. Provide a
    predeclared target window with independent geological justification, not a
    window chosen from known target picks. Scores are similarities, not
    probabilities. No target top labels, automatic naming, or saving.
    """
    if len(source_tops) > 64 or len({p.marker_id for p in source_tops}) != len(source_tops):
        raise ValueError("Use at most 64 source markers with unique IDs")
    if not all(np.isfinite(item.source_md) for item in source_tops):
        raise ValueError("Source marker depths must be finite")
    if len({p.source_md for p in source_tops}) != len(source_tops):
        raise ValueError("Source marker depths must be distinct")
    lo, hi = target_search_tvdss_m
    if not (np.isfinite(lo) and np.isfinite(hi) and 2 * _GRID_M <= hi - lo <= _MAX_SEARCH_M):
        raise ValueError("Target search window must be finite and span 1–400 m TVDSS")

    def blocked(reason: str) -> ProjectionPreview:
        return ProjectionPreview("abstained", tuple(ProjectionMarker(p.marker_id, reason) for p in source_tops), reason)

    source_reference, target_reference = source.trajectory, target.trajectory
    s_stations, t_stations = _survey_stations(source_reference), _survey_stations(target_reference)
    if source_reference is None or target_reference is None or s_stations is None or t_stations is None:
        return blocked("missing_or_invalid_trajectory")
    if source_reference.vertical_datum_id != target_reference.vertical_datum_id:
        return blocked("incompatible_vertical_datum")
    s_trace = _trace(source, s_stations, source_reference.md_unit)
    t_trace = _trace(target, t_stations, target_reference.md_unit)
    if s_trace is None or t_trace is None:
        return blocked("invalid_gr_depth_grid")

    # Do not select a weaker surviving peak when the search cannot rule out a
    # competing match inside a hole elsewhere in the predeclared target range.
    if t_trace.coverage_slice(lo - _HALF_WINDOW_M, hi + _HALF_WINDOW_M) is None:
        return blocked("target_coverage_gap")

    depths = lo + np.arange(int(np.floor((hi - lo) / _GRID_M)) + 1) * _GRID_M
    shapes = np.full((len(depths), len(_OFFSETS)), np.nan)
    for i, depth in enumerate(depths):
        window = t_trace.window(depth)
        if window is not None:
            normalized = _shape(window)
            if normalized is not None:
                shapes[i] = normalized

    source_md, source_tvd = s_stations
    result = []
    seen: list[tuple[int, float]] = []
    conflicting = set()
    for item in sorted(source_tops, key=lambda marker: marker.source_md):
        if not (source_md[0] <= item.source_md <= source_md[-1]):
            result.append(ProjectionMarker(item.marker_id, "source_coverage_gap"))
            continue
        depth = float(np.interp(item.source_md, source_md, source_tvd))
        window = s_trace.window(depth)
        if window is None:
            result.append(ProjectionMarker(item.marker_id, "source_coverage_gap"))
            continue
        normalized = _shape(window)
        if normalized is None:
            result.append(ProjectionMarker(item.marker_id, "flat_source_gr"))
            continue
        candidate = _find_candidate(normalized, depths, shapes, item.marker_id, t_stations, target_reference.md_unit)
        index = len(result)
        result.append(candidate)
        if candidate.target_tvdss_m is not None:
            overlaps = {j for j, earlier in seen if candidate.target_tvdss_m - earlier < _DISTINCT_M}
            if overlaps:
                conflicting.update(overlaps | {index})
            seen.append((index, candidate.target_tvdss_m))

    for i in conflicting:
        result[i] = replace(
            result[i],
            status="unordered_or_reused_candidate",
            target_md=None,
            target_tvdss_m=None,
            target_md_unit=None,
            similarity=None,
        )
    return ProjectionPreview(
        "preview",
        tuple(result),
        source_survey_id=source_reference.survey_id,
        target_survey_id=target_reference.survey_id,
        vertical_datum_id=source_reference.vertical_datum_id,
    )
