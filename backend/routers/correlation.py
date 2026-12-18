from __future__ import annotations

from dataclasses import asdict
from typing import Annotated, Dict, List, Literal, Optional, Tuple

import numpy as np
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, FiniteFloat, StringConstraints
from sqlalchemy.orm import Session

try:
    from acl import require_well_access
    from database import get_db
except Exception:  # pragma: no cover
    from backend.acl import require_well_access
    from backend.database import get_db

try:
    from models import (
        CorrelationMarker,
        CorrelationProfile,
        CurveData,
        FormationTop,
        LogRun,
        Well,
    )
except Exception:  # pragma: no cover
    from backend.models import (
        CorrelationMarker,
        CorrelationProfile,
        CurveData,
        FormationTop,
        LogRun,
        Well,
    )


try:
    from crosswell_top_projection import ProjectionMarker, ProjectionPreview, SurveyTvdss, TopMarker, WellGammaRay, preview_project_tops
    from deps import get_well_log_run
except ImportError:  # pragma: no cover
    from backend.crosswell_top_projection import ProjectionMarker, ProjectionPreview, SurveyTvdss, TopMarker, WellGammaRay, preview_project_tops
    from backend.deps import get_well_log_run


router = APIRouter(prefix="/api/correlation", tags=["correlation"])

_CROSS_WELL_PREVIEW_SUBPATH = "/project-tops-preview"
CROSS_WELL_PREVIEW_PATH = router.prefix + _CROSS_WELL_PREVIEW_SUBPATH
_MAX_PREVIEW_POINTS = 250_000
_ReportID = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128)]
_RowID = Annotated[int, Field(strict=True, ge=1, le=2**31 - 1)]


class _PreviewInput(BaseModel):
    model_config = ConfigDict(extra="forbid")


class _PreviewSurvey(_PreviewInput):
    survey_id: _ReportID
    vertical_datum_id: _ReportID
    md_unit: Literal["m", "ft"]
    # The caller attests that this log's selected depth curve (and source
    # markers, if applicable) shares the survey's measured-depth registration.
    md_registration_verified: Literal[True]
    stations: list[tuple[FiniteFloat, FiniteFloat]] = Field(min_length=2, max_length=4096)

    def trajectory(self) -> SurveyTvdss:
        md, tvdss_m = zip(*self.stations)
        return SurveyTvdss(self.survey_id, self.vertical_datum_id, self.md_unit, md, tvdss_m)


class _PreviewWell(_PreviewInput):
    well_id: _RowID
    log_run_id: _RowID
    md_mnemonic: Literal["DEPT", "DEPTH", "MD"] = "DEPT"
    survey: _PreviewSurvey | None = None


class _PreviewMarker(_PreviewInput):
    marker_id: _ReportID
    source_md: FiniteFloat


class _ProjectionRequest(_PreviewInput):
    source: _PreviewWell
    target: _PreviewWell
    source_tops: list[_PreviewMarker] = Field(min_length=1, max_length=64)
    target_search_tvdss_m: tuple[FiniteFloat, FiniteFloat]


class _ProjectionResponse(BaseModel):
    preview_only: Literal[True] = True
    survey_provenance: Literal["caller_supplied"] = "caller_supplied"
    source_log_run_id: int
    target_log_run_id: int
    projection: ProjectionPreview


def _preview_curves(db: Session, run: LogRun, spec: _PreviewWell) -> WellGammaRay | None:
    if spec.survey is None or not 2 <= (run.num_points or 0) <= _MAX_PREVIEW_POINTS:
        return None
    rows = db.query(CurveData).filter(
        CurveData.log_run_id == run.id, CurveData.mnemonic.in_((spec.md_mnemonic, "GR"))
    ).limit(3).all()
    curves = {row.mnemonic: row for row in rows}
    if len(rows) != 2 or set(curves) != {spec.md_mnemonic, "GR"}:
        return None
    md, gr = curves[spec.md_mnemonic], curves["GR"]
    if (md.unit or "").strip().lower() != spec.survey.md_unit or (gr.unit or "").strip().lower() not in {"gapi", "api"}:
        return None
    nbytes = run.num_points * np.dtype(np.float64).itemsize
    if any(row.num_points != run.num_points or len(row.data_binary or b"") != nbytes for row in (md, gr)):
        return None
    measured_depth = np.frombuffer(md.data_binary, dtype=np.float64)
    gamma = np.frombuffer(gr.data_binary, dtype=np.float64)
    if run.null_value is not None:
        gamma = np.where(gamma == run.null_value, np.nan, gamma)
        measured_depth = np.where(measured_depth == run.null_value, np.nan, measured_depth)
    if measured_depth[0] > measured_depth[-1]:
        measured_depth, gamma = measured_depth[::-1], gamma[::-1]
    return WellGammaRay(measured_depth, gamma, spec.survey.trajectory())


@router.post(_CROSS_WELL_PREVIEW_SUBPATH, response_model=_ProjectionResponse)
def project_tops_preview(payload: _ProjectionRequest, request: Request, db: Session = Depends(get_db)):
    """Preview source markers on selected target GR without reading target formation picks or saving anything."""
    a, b = payload.source, payload.target
    if a.well_id == b.well_id:
        raise HTTPException(400, "Source and target wells must be different")
    require_well_access(db, request, a.well_id)
    require_well_access(db, request, b.well_id)
    # Resolve both selected runs under the authorized well before loading any curves.
    run_a = get_well_log_run(db, a.well_id, a.log_run_id)
    run_b = get_well_log_run(db, b.well_id, b.log_run_id)
    markers = [TopMarker(p.marker_id, p.source_md) for p in payload.source_tops]
    if a.survey is None or b.survey is None:
        reason = "missing_or_invalid_trajectory"
    elif a.survey.vertical_datum_id != b.survey.vertical_datum_id:
        reason = "incompatible_vertical_datum"
    else:
        source, target = _preview_curves(db, run_a, a), _preview_curves(db, run_b, b)
        reason = "missing_or_invalid_measured_gr" if source is None or target is None else None
    if reason is not None:
        projection = ProjectionPreview(
            "abstained", tuple(ProjectionMarker(p.marker_id, reason) for p in markers), reason
        )
    else:
        try:
            projection = preview_project_tops(source, target, markers, payload.target_search_tvdss_m)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
    return {"source_log_run_id": run_a.id, "target_log_run_id": run_b.id, "projection": asdict(projection)}


def _to_safe_value(v):
    if v is None:
        return None
    try:
        fv = float(v)
    except Exception:
        return None
    if not np.isfinite(fv):
        return None
    return fv


def _to_safe_list(arr: np.ndarray) -> List[Optional[float]]:
    if arr is None:
        return []
    if not isinstance(arr, np.ndarray):
        arr = np.asarray(arr, dtype=np.float32)
    out: List[Optional[float]] = []
    for v in arr:
        out.append(_to_safe_value(v))
    return out


def _norm_name(name: str) -> str:
    return str(name or "").strip().lower()


def _depth_of_top(t: FormationTop) -> Optional[float]:
    return _to_safe_value(getattr(t, "top_depth", None) if getattr(t, "top_depth", None) is not None else getattr(t, "depth", None))


def _load_curve(db: Session, well_id: int, curve: str) -> Tuple[Optional[LogRun], Optional[np.ndarray], Optional[np.ndarray], Optional[str]]:
    lr = db.query(LogRun).filter(LogRun.well_id == well_id).order_by(LogRun.id.desc()).first()
    if not lr:
        return None, None, None, None
    if not lr.num_points or lr.num_points <= 1 or lr.start_depth is None or lr.stop_depth is None:
        return lr, None, None, None

    depth_cd = db.query(CurveData).filter(
        CurveData.log_run_id == lr.id,
        CurveData.mnemonic.in_(["DEPT", "DEPTH", "MD", "TVD"]),
    ).first()
    if depth_cd and depth_cd.data_binary:
        depth = np.frombuffer(depth_cd.data_binary, dtype=np.float64).copy()
    else:
        depth = np.linspace(float(lr.start_depth), float(lr.stop_depth), int(lr.num_points))
    if depth.size <= 1:
        return lr, None, None, None
    cd = db.query(CurveData).filter(CurveData.log_run_id == lr.id, CurveData.mnemonic == curve).first()
    if not cd or not cd.data_binary:
        return lr, depth, None, None

    arr = np.frombuffer(cd.data_binary, dtype=np.float64)
    n = min(len(arr), len(depth))
    if n <= 1:
        return lr, depth, None, cd.unit or ""
    return lr, depth[:n], arr[:n], cd.unit or ""


def _interp_at(depth_arr: np.ndarray, val_arr: np.ndarray, sample_depths: np.ndarray) -> np.ndarray:
    if depth_arr is None or val_arr is None or len(depth_arr) < 2 or len(val_arr) < 2:
        return np.full_like(sample_depths, np.nan, dtype=np.float32)
    order = np.argsort(depth_arr)
    x = depth_arr[order]
    y = val_arr[order]
    finite = np.isfinite(y)
    if finite.sum() < 2:
        return np.full_like(sample_depths, np.nan, dtype=np.float32)
    x = x[finite]
    y = y[finite]
    return np.interp(sample_depths, x, y, left=np.nan, right=np.nan).astype(np.float32)


def _shape_score(gr_a_depth: np.ndarray, gr_a: np.ndarray, top_a: float,
                 gr_b_depth: np.ndarray, gr_b: np.ndarray, top_b: float,
                 window: float = 20.0, samples: int = 81) -> float:
    rel = np.linspace(-window, window, samples, dtype=np.float32)
    sa = _interp_at(gr_a_depth, gr_a, top_a + rel)
    sb = _interp_at(gr_b_depth, gr_b, top_b + rel)
    mask = np.isfinite(sa) & np.isfinite(sb)
    if mask.sum() < max(8, samples // 8):
        return -1e6
    sa = sa[mask]
    sb = sb[mask]
    sa_std = float(np.std(sa))
    sb_std = float(np.std(sb))
    if sa_std < 1e-9 or sb_std < 1e-9:
        return -1e6
    sa = (sa - float(np.mean(sa))) / sa_std
    sb = (sb - float(np.mean(sb))) / sb_std
    mse = float(np.mean((sa - sb) ** 2))
    corr = float(np.corrcoef(sa, sb)[0, 1]) if len(sa) > 2 else -1.0
    if not np.isfinite(corr):
        corr = -1.0
    return (1.0 - mse) + corr


@router.get("/cross-section")
def get_cross_section(well_ids: str, request: Request, curve: str = "GR", db: Session = Depends(get_db)):
    ids: List[int] = []
    for x in (well_ids or "").split(","):
        x = x.strip()
        if not x:
            continue
        try:
            ids.append(int(x))
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"Invalid well_id: {x}") from exc

    ids = list(dict.fromkeys(ids))
    if len(ids) < 2:
        raise HTTPException(status_code=400, detail="Provide at least two well IDs")
    if len(ids) > 20:
        raise HTTPException(status_code=400, detail="At most 20 wells allowed in cross-section")

    wells_payload = []
    global_min = None
    global_max = None

    for wid in ids:
        well = db.query(Well).filter(Well.id == wid).first()
        if not well:
            continue
        require_well_access(db, request, wid)
        lr, depth, values, unit = _load_curve(db, wid, curve)
        tops = db.query(FormationTop).filter(FormationTop.well_id == wid).order_by(FormationTop.depth.asc()).all()
        tops_payload = []
        for t in tops:
            d = _depth_of_top(t)
            if d is None:
                continue
            tops_payload.append({
                "id": t.id,
                "formation_name": t.formation_name,
                "depth": d,
                "color": t.color or "#888888",
            })

        if depth is not None and len(depth) > 1:
            dmin = float(np.nanmin(depth))
            dmax = float(np.nanmax(depth))
            global_min = dmin if global_min is None else min(global_min, dmin)
            global_max = dmax if global_max is None else max(global_max, dmax)

        wells_payload.append({
            "well_id": wid,
            "well_name": well.name,
            "curve": curve,
            "unit": unit or "",
            "depth": _to_safe_list(depth if depth is not None else np.array([], dtype=np.float32)),
            "values": _to_safe_list(values if values is not None else np.array([], dtype=np.float32)),
            "tops": tops_payload,
        })

    if len(wells_payload) < 2:
        raise HTTPException(status_code=404, detail="Insufficient well data for cross-section")

    return {
        "curve": curve,
        "depth_range": {
            "min": _to_safe_value(global_min),
            "max": _to_safe_value(global_max),
        },
        "wells": wells_payload,
    }


@router.get("/tie-lines")
def get_tie_lines(well_a_id: int, well_b_id: int, request: Request, include_top_matches: bool = True, db: Session = Depends(get_db)):
    require_well_access(db, request, well_a_id)
    require_well_access(db, request, well_b_id)
    rows = db.query(CorrelationMarker).filter(
        ((CorrelationMarker.well_a_id == well_a_id) & (CorrelationMarker.well_b_id == well_b_id)) |
        ((CorrelationMarker.well_a_id == well_b_id) & (CorrelationMarker.well_b_id == well_a_id))
    ).order_by(CorrelationMarker.id.asc()).all()

    ties = []
    for r in rows:
        if r.well_a_id == well_a_id:
            a_depth = _to_safe_value(r.a_depth)
            b_depth = _to_safe_value(r.b_depth)
        else:
            a_depth = _to_safe_value(r.b_depth)
            b_depth = _to_safe_value(r.a_depth)
        if a_depth is None or b_depth is None:
            continue
        ties.append({
            "id": r.id,
            "label": r.label or "",
            "well_a_id": well_a_id,
            "well_b_id": well_b_id,
            "a_depth": a_depth,
            "b_depth": b_depth,
            "source": "marker",
        })

    if include_top_matches:
        tops_a = db.query(FormationTop).filter(FormationTop.well_id == well_a_id).all()
        tops_b = db.query(FormationTop).filter(FormationTop.well_id == well_b_id).all()
        by_name_b: Dict[str, FormationTop] = {_norm_name(t.formation_name): t for t in tops_b if _norm_name(t.formation_name)}
        for ta in tops_a:
            key = _norm_name(ta.formation_name)
            tb = by_name_b.get(key)
            if not tb:
                continue
            ad = _depth_of_top(ta)
            bd = _depth_of_top(tb)
            if ad is None or bd is None:
                continue
            ties.append({
                "id": f"top-{ta.id}-{tb.id}",
                "label": ta.formation_name,
                "well_a_id": well_a_id,
                "well_b_id": well_b_id,
                "a_depth": ad,
                "b_depth": bd,
                "source": "formation_top",
                "color": ta.color or tb.color or "#8b949e",
            })

    return {
        "well_a_id": well_a_id,
        "well_b_id": well_b_id,
        "tie_lines": ties,
    }


@router.post("/auto-correlate")
def auto_correlate(payload: dict, request: Request, db: Session = Depends(get_db)):
    well_a_id = int(payload.get("well_a_id", 0) or 0)
    well_b_id = int(payload.get("well_b_id", 0) or 0)
    curve = str(payload.get("curve", "GR") or "GR")
    depth_tolerance = float(payload.get("depth_tolerance", 50.0) or 50.0)
    window = float(payload.get("window", 20.0) or 20.0)

    if not well_a_id or not well_b_id:
        raise HTTPException(status_code=400, detail="well_a_id and well_b_id are required")
    if well_a_id == well_b_id:
        raise HTTPException(status_code=400, detail="well_a_id and well_b_id must be different")

    require_well_access(db, request, well_a_id, write=True)
    require_well_access(db, request, well_b_id, write=True)
    _, da, ga, _ = _load_curve(db, well_a_id, curve)
    _, dbb, gb, _ = _load_curve(db, well_b_id, curve)

    tops_a = db.query(FormationTop).filter(FormationTop.well_id == well_a_id).order_by(FormationTop.depth.asc()).all()
    tops_b = db.query(FormationTop).filter(FormationTop.well_id == well_b_id).order_by(FormationTop.depth.asc()).all()
    if not tops_a or not tops_b:
        return {"matches": [], "count": 0, "curve": curve}

    b_candidates = []
    for tb in tops_b:
        d = _depth_of_top(tb)
        if d is None:
            continue
        b_candidates.append((tb, d, _norm_name(tb.formation_name)))

    matches = []
    used_b = set()

    for ta in tops_a:
        a_depth = _depth_of_top(ta)
        if a_depth is None:
            continue
        name_key = _norm_name(ta.formation_name)
        local = []
        for tb, b_depth, b_name in b_candidates:
            if tb.id in used_b:
                continue
            if abs(a_depth - b_depth) > depth_tolerance:
                continue
            depth_score = max(0.0, 1.0 - (abs(a_depth - b_depth) / max(depth_tolerance, 1e-6)))
            name_bonus = 0.5 if (name_key and name_key == b_name) else 0.0
            shape = 0.0
            if da is not None and ga is not None and dbb is not None and gb is not None:
                shape = _shape_score(da, ga, a_depth, dbb, gb, b_depth, window=window)
            total = (1.5 * depth_score) + name_bonus + shape
            local.append((total, depth_score, shape, tb, b_depth))

        if not local:
            continue

        local.sort(key=lambda x: x[0], reverse=True)
        total, depth_score, shape, best_tb, best_b_depth = local[0]
        used_b.add(best_tb.id)
        matches.append({
            "well_a_id": well_a_id,
            "well_b_id": well_b_id,
            "a_top_id": ta.id,
            "b_top_id": best_tb.id,
            "formation_a": ta.formation_name,
            "formation_b": best_tb.formation_name,
            "a_depth": _to_safe_value(a_depth),
            "b_depth": _to_safe_value(best_b_depth),
            "depth_delta": _to_safe_value(best_b_depth - a_depth),
            "depth_score": _to_safe_value(depth_score),
            "shape_score": _to_safe_value(shape),
            "total_score": _to_safe_value(total),
            "label": ta.formation_name or best_tb.formation_name or "Auto",
        })

    matches.sort(key=lambda m: (m.get("a_depth") if m.get("a_depth") is not None else 1e12))

    # Optional profile hint from matched tops.
    profile_hint = None
    if matches:
        deltas = np.array([m["depth_delta"] for m in matches if m.get("depth_delta") is not None], dtype=np.float32)
        if len(deltas) > 0:
            shift = float(np.nanmedian(deltas))
            profile_hint = {
                "depth_shift": _to_safe_value(shift),
                "stretch": 1.0,
                "snap_to_tops": 1,
                "curve": curve,
            }

    # Return current profile as reference.
    current_profile = db.query(CorrelationProfile).filter(
        ((CorrelationProfile.well_a_id == well_a_id) & (CorrelationProfile.well_b_id == well_b_id)) |
        ((CorrelationProfile.well_a_id == well_b_id) & (CorrelationProfile.well_b_id == well_a_id))
    ).first()

    return {
        "well_a_id": well_a_id,
        "well_b_id": well_b_id,
        "curve": curve,
        "count": len(matches),
        "matches": matches,
        "profile_hint": profile_hint,
        "current_profile": {
            "depth_shift": _to_safe_value(current_profile.depth_shift) if current_profile else 0.0,
            "stretch": _to_safe_value(current_profile.stretch) if current_profile else 1.0,
            "snap_to_tops": int(current_profile.snap_to_tops) if current_profile else 1,
            "curve": current_profile.curve if current_profile else curve,
        },
    }
