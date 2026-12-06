"""Well router for Borelia.

The largest route group: ingest (LAS/DLIS/LIS/CSV), formation tops, zones, DST and
RFT, completion and production data, petrophysics, curve editing, deviation,
seismic tie, image logs, zonation, snapshots and delivery bundles.

Locks, snapshots and template signatures live in backend/well_state.py because the
RBAC middleware reads the well lock on every write.
"""

from __future__ import annotations

import csv
import datetime
import io
import json
import uuid
import zipfile

import numpy as np
from fastapi import APIRouter, Depends, File, HTTPException, Request, UploadFile
from sqlalchemy.orm import Session
from starlette.responses import StreamingResponse

try:
    from timeutils import utcnow
except ImportError:
    from backend.timeutils import utcnow

try:
    from curve_corrections import (
        DEFAULT_DRHO_LIMIT,
        DEFAULT_WASHOUT_INCHES,
        apply_mask,
        bad_hole_mask,
        density_porosity,
        qc_summary,
    )
    from acl import MEMBER_ROLES, can_access_well, membership_role, request_role, request_subject, well_membership_role
    from audit import log_audit as _log_audit
    from database import SessionLocal, get_db
    from deps import SafeJSONResponse, require_admin, require_interpreter
    from http_utils import csv_safe_cell, sanitize_filename
    from dlis_lis_parser import parse_dlis_content, parse_lis_content
    from jobs import (
        register_handler as _register_handler,
        submit_job as _submit_job,
        update_job as _update_job,
    )
    from las_parser import LASParser
    from semantics import apply_run_semantics, piecewise_linear
    from uploads import read_upload
    from models import (
        Annotation,
        CompletionData,
        CurveAlias,
        CurveData,
        DeviationSurvey,
        DSTTest,
        FormationTop,
        LogRun,
        PetroParams,
        ProductionData,
        Project,
        RFTPoint,
        Well,
        Zone,
    )
    from well_state import (
        default_template_lock as _default_template_lock,
        delete_well_data as _delete_well_data,
        get_template_lock as _get_template_lock,
        get_well_lock as _get_well_lock,
        load_snapshots as _load_snapshots,
        mutate_snapshots as _mutate_snapshots,
        set_template_lock as _set_template_lock,
        set_well_lock as _set_well_lock,
        snapshot_template_signature as _snapshot_template_signature,
    )
    from validation import (
        optional_float,
        optional_str,
        pick_typed,
        require_float,
        require_int,
        require_str,
    )
except ImportError:
    from backend.curve_corrections import (
        DEFAULT_DRHO_LIMIT,
        DEFAULT_WASHOUT_INCHES,
        apply_mask,
        bad_hole_mask,
        density_porosity,
        qc_summary,
    )
    from backend.acl import MEMBER_ROLES, can_access_well, membership_role, request_role, request_subject, well_membership_role
    from backend.audit import log_audit as _log_audit
    from backend.database import SessionLocal, get_db
    from backend.deps import SafeJSONResponse, require_admin, require_interpreter
    from backend.http_utils import csv_safe_cell, sanitize_filename
    from backend.dlis_lis_parser import parse_dlis_content, parse_lis_content
    from backend.jobs import (
        register_handler as _register_handler,
        submit_job as _submit_job,
        update_job as _update_job,
    )
    from backend.las_parser import LASParser
    from backend.semantics import apply_run_semantics, piecewise_linear
    from backend.uploads import read_upload
    from backend.models import (
        WellMember,
        Annotation,
        CompletionData,
        CurveAlias,
        CurveData,
        DeviationSurvey,
        DSTTest,
        FormationTop,
        LogRun,
        PetroParams,
        ProductionData,
        Project,
        RFTPoint,
        Well,
        Zone,
    )
    from backend.well_state import (
        default_template_lock as _default_template_lock,
        delete_well_data as _delete_well_data,
        get_template_lock as _get_template_lock,
        get_well_lock as _get_well_lock,
        load_snapshots as _load_snapshots,
        mutate_snapshots as _mutate_snapshots,
        set_template_lock as _set_template_lock,
        set_well_lock as _set_well_lock,
        snapshot_template_signature as _snapshot_template_signature,
    )
    from backend.validation import (
        optional_float,
        optional_str,
        pick_typed,
        require_float,
        require_int,
        require_str,
    )

COMPLETION_COMPONENT_TYPES = [
    "casing", "liner", "tubing", "packer", "perforation", "screen",
    "cement", "plug", "christmas_tree", "other",
]


# NumPy 2 removed np.trapz; 1.x has only trapz. Use whichever exists.
_trapezoid = getattr(np, "trapezoid", None) or getattr(np, "trapz")



try:
    from routers.wells import (
        _to_float_or_none, _extract_las_coordinates, _build_petro_summary,
        _semantic_curves, _first_curve, _aligned, _safe_float,
        _persist_non_las_runs, _parse_iso_date, _fit_exponential_decline,
        _fit_hyperbolic_decline, _compute_eur, _hilbert_transform,
        _require_well_admin,
    )
except ImportError:
    from backend.routers.wells import (
        _to_float_or_none, _extract_las_coordinates, _build_petro_summary,
        _semantic_curves, _first_curve, _aligned, _safe_float,
        _persist_non_las_runs, _parse_iso_date, _fit_exponential_decline,
        _fit_hyperbolic_decline, _compute_eur, _hilbert_transform,
        _require_well_admin,
    )

router = APIRouter(prefix="/api/wells", tags=["wells"])


@router.get("/{wid}/export-package")
def export_package(wid: int, db: Session = Depends(get_db)):
    well = db.query(Well).filter(Well.id == wid).first()
    if not well:
        raise HTTPException(404, "Well not found")
    well_dict = {c.name: getattr(well, c.name) for c in Well.__table__.columns}
    tops = [{c.name: getattr(t, c.name) for c in FormationTop.__table__.columns}
            for t in db.query(FormationTop).filter(FormationTop.well_id == wid).order_by(FormationTop.depth).all()]
    zones = [{c.name: getattr(z, c.name) for c in Zone.__table__.columns}
             for z in db.query(Zone).filter(Zone.well_id == wid).order_by(Zone.sort_order.asc()).all()]
    runs = [{c.name: getattr(lr, c.name) for c in LogRun.__table__.columns}
            for lr in db.query(LogRun).filter(LogRun.well_id == wid).all()]
    return {"well": well_dict, "formation_tops": tops, "zones": zones, "log_runs": runs}


@router.get("/{wid}/delivery-bundle")
def delivery_bundle(wid: int, db: Session = Depends(get_db)):
    well = db.query(Well).filter(Well.id == wid).first()
    if not well:
        raise HTTPException(404, "Well not found")

    package = export_package(wid, db)
    snaps = _load_snapshots(wid)
    manifest = {
        "well_id": wid,
        "well_name": well.name,
        "generated_at": utcnow().isoformat() + "Z",
        "files": [
            "well.json",
            "tops.json",
            "zones.json",
            "log_runs.json",
            "snapshots.json",
            "manifest.json",
        ],
    }

    mem = io.BytesIO()
    with zipfile.ZipFile(mem, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("well.json", json.dumps(package.get("well", {}), indent=2, default=str))
        zf.writestr("tops.json", json.dumps(package.get("formation_tops", []), indent=2, default=str))
        zf.writestr("zones.json", json.dumps(package.get("zones", []), indent=2, default=str))
        zf.writestr("log_runs.json", json.dumps(package.get("log_runs", []), indent=2, default=str))
        zf.writestr("snapshots.json", json.dumps(snaps, indent=2, default=str))
        zf.writestr("manifest.json", json.dumps(manifest, indent=2, default=str))

    mem.seek(0)
    fname = sanitize_filename(f"{well.name or 'well'}_delivery_bundle.zip", default="delivery_bundle.zip")
    return StreamingResponse(
        mem,
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{fname}"'},
    )


@router.get("/{wid}/report")
def generate_report(wid: int, db: Session = Depends(get_db)):
    """Generate structured data for print report."""
    well = db.query(Well).filter(Well.id == wid).first()
    if not well:
        raise HTTPException(404, "Well not found")
    tops = [{c.name: getattr(t, c.name) for c in FormationTop.__table__.columns}
            for t in db.query(FormationTop).filter(FormationTop.well_id == wid).order_by(FormationTop.depth).all()]
    zones = [{c.name: getattr(z, c.name) for c in Zone.__table__.columns}
             for z in db.query(Zone).filter(Zone.well_id == wid).order_by(Zone.sort_order).all()]
    runs = db.query(LogRun).filter(LogRun.well_id == wid).order_by(LogRun.run_number).all()
    curve_summary = []
    for lr in runs:
        cds = db.query(CurveData).filter(CurveData.log_run_id == lr.id).all()
        for cd in cds:
            arr = np.frombuffer(cd.data_binary, dtype=np.float64)
            valid = arr[~np.isnan(arr)]
            curve_summary.append({
                "run": lr.run_number, "mnemonic": cd.mnemonic, "unit": cd.unit,
                "count": int(len(valid)),
                "min": round(float(np.min(valid)), 4) if len(valid) else None,
                "max": round(float(np.max(valid)), 4) if len(valid) else None,
                "mean": round(float(np.mean(valid)), 4) if len(valid) else None,
            })
    pp = db.query(PetroParams).filter(PetroParams.well_id == wid).first()
    petro = {c.name: getattr(pp, c.name) for c in PetroParams.__table__.columns} if pp else None
    return {
        "well": {c.name: getattr(well, c.name) for c in Well.__table__.columns},
        "formation_tops": tops, "zones": zones,
        "curve_summary": curve_summary, "petro_params": petro,
        "generated_at": utcnow().isoformat(),
    }


@router.get("/{wid}/tops-petrel")
def export_tops_petrel(wid: int, db: Session = Depends(get_db)):
    """Export well tops in Petrel-compatible CSV format."""
    well = db.query(Well).filter(Well.id == wid).first()
    if not well:
        raise HTTPException(404, "Well not found")

    tops = (
        db.query(FormationTop)
        .filter(FormationTop.well_id == wid)
        .order_by(FormationTop.depth.asc(), FormationTop.id.asc())
        .all()
    )

    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow([
        "WELL", "UWI", "HORIZON", "MD", "TVD", "X_OFFSET", "Y_OFFSET", "LATITUDE", "LONGITUDE", "COMMENTS"
    ])

    survey = (
        db.query(DeviationSurvey)
        .filter(DeviationSurvey.well_id == wid)
        .order_by(DeviationSurvey.md.asc())
        .all()
    )
    survey_rows = [s for s in survey if s.md is not None and s.tvd is not None]
    s_md = np.array([float(s.md) for s in survey_rows], dtype=np.float64)
    s_tvd = np.array([float(s.tvd) for s in survey_rows], dtype=np.float64)
    s_east = np.array([float(s.easting or 0.0) for s in survey_rows], dtype=np.float64)
    s_north = np.array([float(s.northing or 0.0) for s in survey_rows], dtype=np.float64)

    for t in tops:
        depth_val = t.depth if t.depth is not None else t.top_depth
        if depth_val is not None and s_md.size > 0:
            md_arr = np.array([float(depth_val)], dtype=np.float64)
            tvd_val = round(float(piecewise_linear(md_arr, s_md, s_tvd)[0]), 4)
            if s_md.size >= 2:
                x_off = round(float(piecewise_linear(md_arr, s_md, s_east)[0]), 4)
                y_off = round(float(piecewise_linear(md_arr, s_md, s_north)[0]), 4)
            else:
                x_off = round(float(s_east[0]), 4)
                y_off = round(float(s_north[0]), 4)
        else:
            tvd_val = depth_val
            x_off = ""
            y_off = ""
        writer.writerow([
            csv_safe_cell(well.name or ""),
            csv_safe_cell(well.uwi or ""),
            csv_safe_cell(t.formation_name or ""),
            csv_safe_cell(depth_val) if depth_val is not None else "",
            csv_safe_cell(tvd_val) if tvd_val is not None else "",
            csv_safe_cell(x_off) if x_off != "" else "",
            csv_safe_cell(y_off) if y_off != "" else "",
            csv_safe_cell(well.latitude) if well.latitude is not None else "",
            csv_safe_cell(well.longitude) if well.longitude is not None else "",
            csv_safe_cell(t.notes or ""),
        ])

    csv_text = out.getvalue()
    out.close()
    fname = sanitize_filename(f"well_{wid}_tops_petrel.csv")
    headers = {"Content-Disposition": f'attachment; filename="{fname}"'}
    return StreamingResponse(iter([csv_text]), media_type="text/csv", headers=headers)


def _render_las(well: Well, lr: LogRun, curves: list[CurveData]) -> tuple[str, str]:
    """Serialize a log run to LAS 2.0 with consistent curve order, depth unit and finite null handling."""
    depth_mnems = ("DEPT", "DEPTH", "MD", "TVD")
    depth_curve = None
    for candidate in depth_mnems:
        depth_curve = next((c for c in curves if (c.mnemonic or "").strip().upper() == candidate), None)
        if depth_curve is not None:
            break
    ordered = ([depth_curve] + [c for c in curves if c.id != depth_curve.id]) if depth_curve is not None else list(curves)
    depth_unit = ((depth_curve.unit if depth_curve is not None and depth_curve.unit else "") or well.depth_unit or "FT").strip() or "FT"
    null_val = float(lr.null_value) if lr.null_value is not None and np.isfinite(lr.null_value) else -999.25

    lines = [
        "~Version Information",
        "VERS.                  2.0:   CWLS Log ASCII Standard - VERSION 2.0",
        "WRAP.                  NO:    One line per depth step",
        "~Well Information",
        "#MNEM.UNIT       DATA                   DESCRIPTION",
        "#----.----      -----                   -----------",
        f"WELL.                 {well.name or 'Well'}:    Well Name",
        f"UWI.                  {well.uwi or 'N/A'}:    Unique Well Identifier",
        f"COMP.                 {well.operator or 'N/A'}:    Company",
        f"FLD.                  {well.field_name or 'N/A'}:    Field",
        "SRVC.                 Borelia:    Service Company",
        f"DATE.                 {utcnow().strftime('%Y-%m-%d')}:    Date",
        f"STRT.{depth_unit:<8s}         {float(lr.start_depth or 0.0):.4f}:    START DEPTH",
        f"STOP.{depth_unit:<8s}         {float(lr.stop_depth or 0.0):.4f}:    STOP DEPTH",
        f"STEP.{depth_unit:<8s}         {float(lr.step if lr.step is not None else 0.5):.4f}:    STEP",
        f"NULL.                {null_val:.2f}:    NULL VALUE",
        "~Curve Information",
    ]
    for c in ordered:
        lines.append(f"{(c.mnemonic or ''):8s}.{(c.unit or ''):6s}:   {c.description or c.mnemonic or ''}")
    lines.append("~Ascii")

    arrays = [
        np.frombuffer(c.data_binary, dtype=np.float64) if c.data_binary else np.array([], dtype=np.float64)
        for c in ordered
    ]
    n = len(arrays[0]) if arrays else 0
    aligned = []
    for arr in arrays:
        if len(arr) >= n:
            aligned.append(arr[:n])
        else:
            padded = np.full(n, null_val, dtype=np.float64)
            if len(arr) > 0:
                padded[: len(arr)] = arr
            aligned.append(padded)

    null_str = f"{null_val:12.4f}"
    for i in range(n):
        row = []
        for arr in aligned:
            v = float(arr[i])
            row.append(f"{v:12.4f}" if np.isfinite(v) else null_str)
        lines.append("  ".join(row))

    return "\n".join(lines) + "\n", depth_unit


@router.get("/{wid}/export-las")
def export_las(wid: int, db: Session = Depends(get_db)):
    """Export well data as LAS 2.0 format string."""
    well = db.query(Well).filter(Well.id == wid).first()
    if not well:
        raise HTTPException(404, "Well not found")

    lr = db.query(LogRun).filter(LogRun.well_id == wid).order_by(LogRun.num_points.desc()).first()
    if not lr:
        raise HTTPException(404, "No log run")

    curves = db.query(CurveData).filter(CurveData.log_run_id == lr.id).order_by(CurveData.id).all()
    las, _ = _render_las(well, lr, curves)

    fname = sanitize_filename(f"{well.name or 'well'}.las", default="well.las")
    headers = {"Content-Disposition": f'attachment; filename="{fname}"'}
    return StreamingResponse(iter([las]), media_type="text/plain", headers=headers)


@router.get("/{wid}/export-bundle")
def export_client_bundle(wid: int, db: Session = Depends(get_db)):
    """Export a ZIP bundle with LAS, tops, zones, params, and summary report."""
    well = db.query(Well).filter(Well.id == wid).first()
    if not well:
        raise HTTPException(404, "Well not found")

    lr = db.query(LogRun).filter(LogRun.well_id == wid).order_by(LogRun.num_points.desc()).first()
    tops = db.query(FormationTop).filter(FormationTop.well_id == wid).order_by(FormationTop.depth).all()
    zones = db.query(Zone).filter(Zone.well_id == wid).order_by(Zone.top_depth).all()
    params = db.query(PetroParams).filter(PetroParams.well_id == wid).first()
    depth_unit = (well.depth_unit or "FT").strip() or "FT"

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w', zipfile.ZIP_DEFLATED) as zf:
        # 1. LAS file
        if lr:
            cds = db.query(CurveData).filter(CurveData.log_run_id == lr.id).order_by(CurveData.id).all()
            las_text, depth_unit = _render_las(well, lr, cds)
            las_entry = f"{sanitize_filename(well.name or 'well', default='well')}.las"
            zf.writestr(las_entry, las_text)

        # 2. Tops CSV
        if tops:
            tops_out = io.StringIO()
            tops_writer = csv.writer(tops_out)
            tops_writer.writerow(["depth", "formation_name", "color", "lithology"])
            for t in tops:
                tops_writer.writerow([
                    csv_safe_cell(t.depth),
                    csv_safe_cell(t.formation_name or ""),
                    csv_safe_cell(t.color or ""),
                    csv_safe_cell(t.lithology or ""),
                ])
            zf.writestr("tops.csv", tops_out.getvalue())

        # 3. Zones CSV
        if zones:
            zones_out = io.StringIO()
            zones_writer = csv.writer(zones_out)
            zones_writer.writerow(["name", "top_depth", "bottom_depth", "color"])
            for z in zones:
                zones_writer.writerow([
                    csv_safe_cell(z.name or ""),
                    csv_safe_cell(z.top_depth),
                    csv_safe_cell(z.bottom_depth),
                    csv_safe_cell(z.color or ""),
                ])
            zf.writestr("zones.csv", zones_out.getvalue())

        # 4. Petro params JSON
        if params:
            p = {k: getattr(params, k) for k in ['saturation_model', 'a', 'm', 'n', 'rw', 'vsh_cutoff', 'phie_cutoff', 'sw_cutoff', 'template'] if hasattr(params, k)}
            zf.writestr("petro_params.json", json.dumps(p, indent=2))

        # 5. Summary report
        report = f"# Borelia Export Report\nWell: {well.name}\nDate: {utcnow().isoformat()}Z\n\n"
        report += f"## Log Runs\n- Depth range: {lr.start_depth} - {lr.stop_depth} {depth_unit}\n- Points: {lr.num_points}\n\n" if lr else ""
        report += f"## Formation Tops ({len(tops)} entries)\n"
        for t in tops:
            report += f"- {t.depth:.1f} {depth_unit}: {t.formation_name or ''}\n"
        report += f"\n## Zones ({len(zones)} entries)\n"
        for z in zones:
            report += f"- {z.name or ''}: {z.top_depth:.1f} - {z.bottom_depth:.1f} {depth_unit}\n"
        zf.writestr("report.md", report)

    buf.seek(0)
    bundle_fname = sanitize_filename(f"{well.name or 'well'}_bundle.zip", default="well_bundle.zip")
    return StreamingResponse(buf, media_type="application/zip", headers={
        "Content-Disposition": f'attachment; filename="{bundle_fname}"'
    })
