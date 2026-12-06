"""Stationary Gaussian random fields for laterally correlated simulation.

Circulant-embedding FFT synthesis with an isotropic exponential covariance:
exact up to the periodic embedding, fast enough for screening grids.
The field is standardised to the requested mean/std so the correlation
structure (range) is decoupled from the marginal scale.
"""

from __future__ import annotations

import numpy as np


def _embedding_size(n: int) -> int:
    size = 1
    while size < 2 * n:
        size *= 2
    return size


def _validate_field_params(
    rows: int,
    cols: int,
    mean: float,
    std: float,
    range_cells: float,
) -> None:
    if not isinstance(rows, int) or isinstance(rows, bool) or rows <= 0:
        raise ValueError("rows must be a positive integer")
    if not isinstance(cols, int) or isinstance(cols, bool) or cols <= 0:
        raise ValueError("cols must be a positive integer")
    if not np.isfinite(std) or std <= 0:
        raise ValueError("std must be positive finite")
    if not np.isfinite(range_cells) or range_cells <= 0:
        raise ValueError("range_cells must be positive finite")
    if not np.isfinite(mean):
        raise ValueError("mean must be finite")


def covariance_sqrt_spectrum(rows: int, cols: int, range_cells: float) -> np.ndarray:
    """Precompute the square-root circulant-embedding 2D rFFT covariance spectrum once per grid."""
    _validate_field_params(rows, cols, 0.0, 1.0, range_cells)
    size_r, size_c = _embedding_size(rows), _embedding_size(cols)
    ii, jj = np.meshgrid(np.arange(size_r), np.arange(size_c), indexing="ij")
    lag = np.sqrt(np.minimum(ii, size_r - ii) ** 2 + np.minimum(jj, size_c - jj) ** 2)
    cov = np.exp(-3.0 * lag / float(range_cells))
    spectrum = np.real(np.fft.rfft2(cov))
    return np.sqrt(np.clip(spectrum, 0.0, None))


def simulate_gaussian_fields(
    rows: int,
    cols: int,
    count: int,
    mean: float = 0.0,
    std: float = 1.0,
    range_cells: float = 5.0,
    seed: int | None = None,
) -> np.ndarray:
    """Synthesize ``count`` stationary Gaussian fields reusing one precomputed covariance FFT."""
    _validate_field_params(rows, cols, mean, std, range_cells)
    if not isinstance(count, int) or isinstance(count, bool) or count <= 0:
        raise ValueError("count must be a positive integer")
    size_r, size_c = _embedding_size(rows), _embedding_size(cols)
    sqrt_spec = covariance_sqrt_spectrum(rows, cols, range_cells)
    rng = np.random.default_rng(seed)
    out = np.empty((count, rows, cols), dtype=float)
    batch_size = 64
    for start in range(0, count, batch_size):
        batch = min(batch_size, count - start)
        noise = rng.standard_normal((batch, size_r, size_c))
        raw = np.fft.irfft2(
            np.fft.rfft2(noise, axes=(-2, -1)) * sqrt_spec[None, :, :],
            s=(size_r, size_c),
            axes=(-2, -1),
        )[:, :rows, :cols]
        means = np.mean(raw, axis=(1, 2), keepdims=True)
        stds = np.std(raw, axis=(1, 2), keepdims=True)
        safe_stds = np.where(stds >= 1e-12, stds, 1.0)
        out[start : start + batch] = np.where(
            stds >= 1e-12,
            (raw - means) / safe_stds * float(std) + float(mean),
            float(mean),
        )
    return out


def simulate_gaussian_field(
    rows: int,
    cols: int,
    mean: float = 0.0,
    std: float = 1.0,
    range_cells: float = 5.0,
    seed: int | None = None,
) -> np.ndarray:
    return simulate_gaussian_fields(
        rows,
        cols,
        1,
        mean=mean,
        std=std,
        range_cells=range_cells,
        seed=seed,
    )[0]
