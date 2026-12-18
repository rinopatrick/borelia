"""Experimental local GR break salience; candidate depths, not named formations."""

from bisect import bisect_left, insort

import numpy as np

FEET_TO_METRES = 0.3048
_DISTANCE_UNIT_SCALES = {
    "m": 1.0, "metre": 1.0, "meter": 1.0, "metres": 1.0, "meters": 1.0,
    "ft": FEET_TO_METRES, "f": FEET_TO_METRES, "foot": FEET_TO_METRES, "feet": FEET_TO_METRES,
}


def robust_step_picks(depth, gr, *, depth_unit, window_ft=5.0, min_gap_ft=20.0, min_snr=3.0):
    """Rank neighboring-window GR median shifts; all settings expressed in physical feet."""
    scale = _DISTANCE_UNIT_SCALES.get((depth_unit or "").strip().lower())
    if scale is None:
        raise ValueError("Robust picks require the imported depth unit to be metres or feet")
    if not all(np.isfinite(p) and p > 0 for p in (window_ft, min_gap_ft, min_snr)):
        raise ValueError("Robust window, minimum gap, and noise threshold must be positive and finite")

    axis = np.asarray(depth, dtype=float)
    values = np.asarray(gr, dtype=float)
    if axis.ndim != 1 or axis.shape != values.shape or not np.isfinite(axis).all():
        raise ValueError("Robust picks require aligned one-dimensional GR and finite depths")
    if len(axis) < 6:
        return []

    delta = np.diff(axis)
    if np.all(delta < 0):
        axis, values = axis[::-1], values[::-1]
    elif np.any(delta <= 0):
        raise ValueError("Robust picks require strictly monotone measured depth")
    metre_axis = (axis - axis[0]) * scale
    spacing = np.diff(metre_axis)
    maximum_gap_m = 2.5 * float(np.median(spacing))
    window_m = window_ft * FEET_TO_METRES
    gap_m = min_gap_ft * FEET_TO_METRES
    finite = np.isfinite(values)
    good_edges = finite[:-1] & finite[1:] & (spacing <= maximum_gap_m)
    if np.count_nonzero(good_edges) < 5:
        return []

    derivative = values[1:][good_edges] - values[:-1][good_edges]
    mad = float(np.median(np.abs(derivative - np.median(derivative))))
    signal_size = float(np.subtract(*np.percentile(values[finite], [95, 5])))
    noise = max(1.4826 * mad / np.sqrt(2.0), 0.02 * signal_size, 1e-9)
    centers = (metre_axis[:-1] + metre_axis[1:]) / 2
    left = np.searchsorted(metre_axis, centers - window_m)
    right = np.searchsorted(metre_axis, centers + window_m, side="right")
    holes = np.r_[0, np.cumsum(spacing > maximum_gap_m)]
    ranked = []

    for i in np.flatnonzero(good_edges):
        a, b = left[i], right[i]
        # Refuse holes or truncated windows rather than compare across missing coverage.
        if (
            holes[b - 1] != holes[a]
            or centers[i] - metre_axis[a] < 0.5 * window_m
            or metre_axis[b - 1] - centers[i] < 0.5 * window_m
        ):
            continue
        lower = values[a : i + 1][finite[a : i + 1]]
        upper = values[i + 1 : b][finite[i + 1 : b]]
        if len(lower) < max(3, 0.75 * (i + 1 - a)) or len(upper) < max(3, 0.75 * (b - i - 1)):
            continue
        lo_q1, lo_med, lo_q3 = np.percentile(lower, [25, 50, 75])
        hi_q1, hi_med, hi_q3 = np.percentile(upper, [25, 50, 75])
        shift = float(hi_med - lo_med)
        within = float((lo_q3 - lo_q1) + (hi_q3 - hi_q1))
        score = (abs(shift) - within) / noise
        if score >= min_snr:
            # A sharp adjacent change wins a flat window-score plateau.
            ranked.append((-score, -abs(float(values[i + 1] - values[i])), int(i), shift))

    accepted = []
    picks = []
    for negative_score, _, i, shift in sorted(ranked):
        position = float(centers[i])
        at = bisect_left(accepted, position)
        if at > 0 and position - accepted[at - 1] < gap_m:
            continue
        if at < len(accepted) and accepted[at] - position < gap_m:
            continue
        insort(accepted, position)
        picks.append({
            "depth": float((axis[i] + axis[i + 1]) / 2),
            "score": float(-negative_score),
            "gr_change": shift,
        })
    return sorted(picks, key=lambda x: x["depth"])
