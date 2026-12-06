"""DLIS/LIS parsers for Borelia using dlisio."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List
import os
import tempfile
import numpy as np

try:
    from dlisio import dlis as dlis_mod
except Exception:
    dlis_mod = None

try:
    from dlisio import lis as lis_mod
except Exception:
    lis_mod = None

try:
    from las_parser import CURVE_ALIASES
except Exception:
    from backend.las_parser import CURVE_ALIASES


@dataclass
class ParsedCurve:
    mnemonic: str
    unit: str = ""
    description: str = ""


@dataclass
class ParsedRun:
    source_format: str
    run_name: str
    version: str
    start_depth: float
    stop_depth: float
    step: float
    null_value: float
    curves: List[ParsedCurve] = field(default_factory=list)
    data: Dict[str, np.ndarray] = field(default_factory=dict)
    parameters: List[dict] = field(default_factory=list)
    depth_key: str = "DEPT"

    @property
    def depth(self) -> np.ndarray:
        return self.data.get(self.depth_key, np.array([], dtype=np.float64))


@dataclass
class ParsedFile:
    source_format: str
    well_name: str
    uwi: str
    runs: List[ParsedRun]
    warnings: List[str] = field(default_factory=list)


DEPTH_KEYS = ("DEPT", "DEPTH", "MD", "TDEP", "TVD")


def _canon(m: str) -> str:
    key = (m or "").strip().upper()
    return CURVE_ALIASES.get(key, key)


def _to_float_array(values) -> np.ndarray:
    out = []
    for v in values:
        try:
            fv = float(v)
            if np.isfinite(fv):
                out.append(fv)
            else:
                out.append(np.nan)
        except Exception:
            out.append(np.nan)
    return np.array(out, dtype=np.float64)


def _choose_depth_key(keys: List[str]) -> str:
    keyset = {k.upper() for k in keys}
    for k in DEPTH_KEYS:
        if k in keyset:
            return k
    return keys[0] if keys else "DEPT"


def _derive_step(depth: np.ndarray) -> float:
    if depth.size < 2:
        return 0.0
    d = np.diff(depth)
    d = d[np.isfinite(d)]
    if d.size == 0:
        return 0.0
    return float(np.nanmedian(d))


def _as_string(value) -> str:
    if value is None:
        return ""
    try:
        return str(value).strip()
    except Exception:
        return ""


def parse_dlis_content(content: bytes, filename: str = "upload.dlis") -> ParsedFile:
    if dlis_mod is None:
        raise RuntimeError(f"dlisio is not installed; cannot parse DLIS file '{filename}'")
    try:
        return _parse_dlis_dlisio(content, filename)
    except Exception as exc:
        raise ValueError(f"Failed to parse DLIS file '{filename}': {exc}") from exc


def parse_lis_content(content: bytes, filename: str = "upload.lis") -> ParsedFile:
    if lis_mod is None:
        raise RuntimeError(f"dlisio is not installed; cannot parse LIS file '{filename}'")
    try:
        return _parse_lis_dlisio(content, filename)
    except Exception as exc:
        raise ValueError(f"Failed to parse LIS file '{filename}': {exc}") from exc


def _parse_dlis_dlisio(content: bytes, filename: str) -> ParsedFile:
    runs: List[ParsedRun] = []
    well_name = ""
    uwi = ""

    tf = tempfile.NamedTemporaryFile(suffix=".dlis", delete=False)
    tf.write(content)
    tf.flush()
    tf.close()
    try:
        with dlis_mod.load(tf.name) as physical:
            for lf_idx, logical in enumerate(physical):
                if not well_name:
                    for origin in getattr(logical, "origins", []) or []:
                        wn = _as_string(getattr(origin, "well_name", ""))
                        if wn:
                            well_name = wn
                        uv = _as_string(getattr(origin, "uwi", "")) or _as_string(getattr(origin, "well_id", ""))
                        if uv:
                            uwi = uv

                for frame_idx, frame in enumerate(getattr(logical, "frames", []) or []):
                    try:
                        arr = frame.curves()
                    except Exception:
                        continue
                    if arr is None or len(arr) == 0 or not getattr(arr, "dtype", None):
                        continue

                    names = list(arr.dtype.names or [])
                    if not names:
                        continue

                    data: Dict[str, np.ndarray] = {}
                    curves: List[ParsedCurve] = []
                    used = set()

                    frame_channels = {(_as_string(getattr(ch, "name", "")) or _as_string(getattr(ch, "mnemonic", ""))).upper(): ch for ch in (getattr(frame, "channels", []) or [])}

                    for raw_name in names:
                        canon = _canon(raw_name)
                        if canon in used:
                            suffix = 2
                            while f"{canon}_{suffix}" in used:
                                suffix += 1
                            canon = f"{canon}_{suffix}"
                        used.add(canon)

                        col = arr[raw_name]
                        if getattr(col, "dtype", None) is not None and col.dtype.fields:
                            flat = []
                            for row in col:
                                try:
                                    vals = [float(x) for x in row.tolist()]
                                    flat.append(float(np.nanmean(vals)))
                                except Exception:
                                    flat.append(np.nan)
                            data[canon] = np.array(flat, dtype=np.float64)
                        else:
                            data[canon] = _to_float_array(col)

                        unit = ""
                        desc = _as_string(raw_name)
                        ch = frame_channels.get(_as_string(raw_name).upper())
                        if ch is not None:
                            unit = _as_string(getattr(ch, "units", ""))
                            desc = _as_string(getattr(ch, "long_name", "")) or _as_string(getattr(ch, "name", "")) or desc

                        curves.append(ParsedCurve(mnemonic=canon, unit=unit, description=desc))

                    depth_key = _choose_depth_key(list(data.keys()))
                    depth = data.get(depth_key, np.array([], dtype=np.float64))
                    finite = depth[np.isfinite(depth)] if depth.size else np.array([], dtype=np.float64)
                    start = float(finite[0]) if finite.size else 0.0
                    stop = float(finite[-1]) if finite.size else 0.0
                    step = _derive_step(depth)

                    run_name = f"LF{lf_idx+1}_FRAME{frame_idx+1}"
                    runs.append(ParsedRun(
                        source_format="DLIS",
                        run_name=run_name,
                        version="DLIS",
                        start_depth=start,
                        stop_depth=stop,
                        step=step,
                        null_value=-999.25,
                        curves=curves,
                        data=data,
                        parameters=[{"mnemonic": "FRAME", "unit": "", "value": run_name}],
                        depth_key=depth_key,
                    ))

    finally:
        try:
            os.unlink(tf.name)
        except OSError:
            pass

    if not runs:
        raise ValueError("No frame data found in DLIS")

    return ParsedFile(
        source_format="DLIS",
        well_name=well_name or filename.rsplit('.', 1)[0],
        uwi=uwi,
        runs=runs,
    )


class _ResizableArray(np.ndarray):
    """NumPy 2.x workaround allowing C-extension array resize when dlisio owns a view."""

    def resize(self, *new_shape, refcheck=False, **kwargs):
        return super().resize(*new_shape, refcheck=False, **kwargs)


def _read_lis_curves(logical, dfsr, strict: bool = False):
    try:
        return lis_mod.curves(logical, dfsr, strict=strict)
    except ValueError as exc:
        if "cannot resize" not in str(exc).lower():
            raise
    from dlisio import core as dlisio_core, lis as dlisio_lis

    if not dlisio_lis.uniform_sampling(dfsr):
        raise RuntimeError(
            "Multiple sampling rates in file, please explicitly specify which to read"
        )
    sample_rate = 1
    dlisio_lis.validate_dfsr(dfsr)
    mode = dfsr.depth_mode
    spacing = dfsr.directional_spacing() if mode == 1 else 0
    idx, fmt = dlisio_lis.dfsr_fmtstr(dfsr, sample_rate=sample_rate)
    dtype = dlisio_lis.dfsr_dtype(dfsr, sample_rate=sample_rate, strict=strict)
    config = dlisio_core.frameconfig(idx, fmt, sample_rate, mode, spacing, dtype.itemsize)
    alloc = lambda size: _ResizableArray(shape=size, dtype=dtype)
    return dlisio_core.read_data_records(logical.io, logical.index, dfsr.info, config, alloc)


def _parse_lis_dlisio(content: bytes, filename: str) -> ParsedFile:
    runs: List[ParsedRun] = []
    well_name = ""
    uwi = ""

    tf = tempfile.NamedTemporaryFile(suffix=".lis", delete=False)
    tf.write(content)
    tf.flush()
    tf.close()
    try:
        with lis_mod.load(tf.name) as physical:
            for lf_idx, logical in enumerate(physical):
                header = getattr(logical, "header", None)
                if callable(header):
                    header = header()
                if header is not None and not well_name:
                    well_name = _as_string(getattr(header, "well_name", "")) or _as_string(getattr(header, "file_name", ""))
                    uwi = _as_string(getattr(header, "well_id", ""))

                specs = getattr(logical, "data_format_specs", [])
                if callable(specs):
                    specs = specs()
                for dfs_idx, dfsr in enumerate(specs or []):
                    try:
                        arr = _read_lis_curves(logical, dfsr, strict=False)
                        meta = lis_mod.curves_metadata(dfsr, strict=False)
                    except Exception:
                        continue
                    if arr is None or len(arr) == 0:
                        continue

                    names = list(arr.dtype.names or [])
                    if not names:
                        continue

                    data: Dict[str, np.ndarray] = {}
                    curves: List[ParsedCurve] = []
                    used = set()

                    for raw_name in names:
                        canon = _canon(raw_name)
                        if canon in used:
                            suffix = 2
                            while f"{canon}_{suffix}" in used:
                                suffix += 1
                            canon = f"{canon}_{suffix}"
                        used.add(canon)

                        data[canon] = _to_float_array(arr[raw_name])

                        md = (meta or {}).get(raw_name)
                        unit = _as_string(getattr(md, "units", "")) if md is not None else ""
                        desc = (_as_string(getattr(md, "name", "")) or _as_string(getattr(md, "mnemonic", ""))) if md is not None else _as_string(raw_name)
                        curves.append(ParsedCurve(mnemonic=canon, unit=unit, description=desc))

                    depth_key = _choose_depth_key(list(data.keys()))
                    depth = data.get(depth_key, np.array([], dtype=np.float64))
                    finite = depth[np.isfinite(depth)] if depth.size else np.array([], dtype=np.float64)
                    start = float(finite[0]) if finite.size else 0.0
                    stop = float(finite[-1]) if finite.size else 0.0
                    step = _derive_step(depth)

                    run_name = f"LIS_LF{lf_idx+1}_SET{dfs_idx+1}"
                    runs.append(ParsedRun(
                        source_format="LIS",
                        run_name=run_name,
                        version="LIS79",
                        start_depth=start,
                        stop_depth=stop,
                        step=step,
                        null_value=-999.25,
                        curves=curves,
                        data=data,
                        parameters=[{"mnemonic": "SET", "unit": "", "value": run_name}],
                        depth_key=depth_key,
                    ))

    finally:
        try:
            os.unlink(tf.name)
        except OSError:
            pass

    if not runs:
        raise ValueError("No data records found in LIS")

    return ParsedFile(
        source_format="LIS",
        well_name=well_name or filename.rsplit('.', 1)[0],
        uwi=uwi,
        runs=runs,
    )
