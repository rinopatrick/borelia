"""Project-level router for Borelia.

Covers project CRUD and the cross-well views: comparison, cross-section, strip
log, formation matrix, tops export, summary, locations, crossplot matrix,
well analogs and batch petrophysics. Extracted from backend/main.py.
"""

from __future__ import annotations

import csv
import io

import numpy as np
from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.orm import Session
from starlette.responses import StreamingResponse

try:
    from acl import (
        MEMBER_ROLES,
        can_access_well,
        membership_role,
        request_role,
        request_subject,
        require_well_access,
        visible_project_ids,
    )
    from database import SessionLocal, get_db
    from deps import require_interpreter, require_viewer
    from http_utils import csv_safe_cell, sanitize_filename, unlink_artifact_files
    from validation import optional_str, require_str
    from jobs import (
        register_handler as _register_handler,
        submit_job as _submit_job,
        update_job as _update_job,
    )
    from models import (
        CorePhoto,
        CorePlug,
        CurveData,
        FormationTop,
        ImageAsset,
        LogRun,
        PetroParams,
        Project,
        ProjectMember,
        SeismicLine,
        SeismicMigration,
        ThinSection,
        Well,
        Zone,
    )
    from petro_deterministic import porosity_blend as _porosity_blend
    from saturation import saturation as _saturation
    from well_state import (
        ARTIFACT_DIR,
        delete_well_data as _delete_well_data,
        delete_well_state as _delete_well_state,
        get_template_lock as _get_template_lock,
        get_well_lock as _get_well_lock,
    )
except ImportError:
    from backend.acl import (
        MEMBER_ROLES,
        can_access_well,
        membership_role,
        request_role,
        request_subject,
        require_well_access,
        visible_project_ids,
    )
    from backend.database import SessionLocal, get_db
    from backend.deps import require_interpreter, require_viewer
    from backend.http_utils import csv_safe_cell, sanitize_filename, unlink_artifact_files
    from backend.validation import optional_str, require_str
    from backend.jobs import (
        register_handler as _register_handler,
        submit_job as _submit_job,
        update_job as _update_job,
    )
    from backend.models import (
        CorePhoto,
        CorePlug,
        CurveData,
        FormationTop,
        ImageAsset,
        LogRun,
        PetroParams,
        Project,
        ProjectMember,
        SeismicLine,
        SeismicMigration,
        ThinSection,
        Well,
        Zone,
    )
    from backend.petro_deterministic import porosity_blend as _porosity_blend
    from backend.saturation import saturation as _saturation
    from backend.well_state import (
        ARTIFACT_DIR,
        delete_well_data as _delete_well_data,
        delete_well_state as _delete_well_state,
        get_template_lock as _get_template_lock,
        get_well_lock as _get_well_lock,
    )

router = APIRouter(prefix="/api/projects", tags=["projects"])


def _accessible_project_wells(db: Session, request: Request, pid: int, *, write: bool = False, order_by=None):
    subject = request_subject(request)
    role = request_role(request)
    q = db.query(Well).filter(Well.project_id == pid)
    if order_by is not None:
        q = q.order_by(order_by)
    return [w for w in q.all() if can_access_well(db, w.id, subject, role, write=write)]


@router.get("/")
def list_projects(request: Request, db: Session = Depends(get_db)):
    projects = db.query(Project).all()
    visible = visible_project_ids(
        db, request_subject(request), request_role(request), [p.id for p in projects]
    )
    if visible is not None:
        projects = [p for p in projects if p.id in visible]
    result = []
    for p in projects:
        d = {c.name: getattr(p, c.name) for c in Project.__table__.columns}
        d["well_count"] = len(p.wells)
        result.append(d)
    return result


@router.post("/", status_code=201)
def create_project(data: dict, request: Request, db: Session = Depends(get_db)):
    # Was Project(**data): mass assignment, so a client could choose the primary
    # key and any unknown key raised TypeError -> 500.
    p = Project(
        name=require_str(data, "name"),
        description=optional_str(data, "description"),
        field_name=optional_str(data, "field_name"),
        operator=optional_str(data, "operator"),
        country=optional_str(data, "country"),
    )
    db.add(p)
    db.commit()
    db.refresh(p)
    # The creator becomes the project admin, so a new project is restricted by
    # default and nobody else can read it until they are added.
    db.add(ProjectMember(project_id=p.id, subject=request_subject(request), role="admin"))
    db.commit()
    return {c.name: getattr(p, c.name) for c in Project.__table__.columns}


def _require_project_admin(db: Session, pid: int, request: Request) -> None:
    if request_role(request) == "admin":
        return
    if membership_role(db, pid, request_subject(request)) != "admin":
        raise HTTPException(403, "project admin role required")


@router.get("/{pid}/members")
def list_project_members(
    pid: int,
    db: Session = Depends(get_db),
    _role: str = Depends(require_viewer),
):
    rows = (
        db.query(ProjectMember)
        .filter(ProjectMember.project_id == pid)
        .order_by(ProjectMember.id.asc())
        .all()
    )
    return [
        {
            "id": row.id,
            "project_id": row.project_id,
            "subject": row.subject,
            "role": row.role,
            "created_at": row.created_at.isoformat() if row.created_at else "",
        }
        for row in rows
    ]


@router.post("/{pid}/members", status_code=201)
def add_project_member(
    pid: int,
    data: dict,
    request: Request,
    db: Session = Depends(get_db),
    _role: str = Depends(require_interpreter),
):
    if not db.query(Project.id).filter(Project.id == pid).first():
        raise HTTPException(404, "Project not found")
    _require_project_admin(db, pid, request)
    subject = str(data.get("subject") or "").strip()
    if not subject:
        raise HTTPException(400, "subject is required")
    role = str(data.get("role") or "viewer").strip().lower()
    if role not in MEMBER_ROLES:
        raise HTTPException(400, "role must be viewer, interpreter or admin")
    existing = (
        db.query(ProjectMember)
        .filter(ProjectMember.project_id == pid, ProjectMember.subject == subject)
        .first()
    )
    if existing:
        existing.role = role
        db.commit()
        return {"id": existing.id, "project_id": pid, "subject": subject, "role": role}
    row = ProjectMember(project_id=pid, subject=subject, role=role)
    db.add(row)
    db.commit()
    db.refresh(row)
    return {"id": row.id, "project_id": pid, "subject": subject, "role": row.role}


@router.delete("/{pid}/members/{subject}", status_code=204)
def remove_project_member(
    pid: int,
    subject: str,
    request: Request,
    force: bool = False,
    db: Session = Depends(get_db),
    _role: str = Depends(require_interpreter),
):
    _require_project_admin(db, pid, request)
    row = (
        db.query(ProjectMember)
        .filter(ProjectMember.project_id == pid, ProjectMember.subject == subject)
        .first()
    )
    if not row:
        raise HTTPException(404, "Member not found")
    remaining = (
        db.query(ProjectMember)
        .filter(ProjectMember.project_id == pid, ProjectMember.id != row.id)
        .count()
    )
    if remaining == 0 and not force:
        raise HTTPException(
            400,
            "cannot remove the last member; pass force=true to reopen the project",
        )
    db.delete(row)
    db.commit()


@router.delete("/{pid}", status_code=204)
def delete_project(pid: int, db: Session = Depends(get_db)):
    p = db.query(Project).filter(Project.id == pid).first()
    if not p:
        raise HTTPException(404, "Project not found")
    well_ids = [w.id for w in p.wells]
    artifact_paths: list[str] = []
    if well_ids:
        artifact_paths.extend(
            r[0] for r in db.query(ImageAsset.file_path).filter(ImageAsset.well_id.in_(well_ids)).all() if r[0]
        )
        artifact_paths.extend(
            r[0]
            for r in db.query(CorePhoto.file_path)
            .join(CorePlug, CorePhoto.plug_id == CorePlug.id)
            .filter(CorePlug.well_id.in_(well_ids))
            .all()
            if r[0]
        )
        artifact_paths.extend(
            r[0]
            for r in db.query(ThinSection.file_path)
            .join(CorePlug, ThinSection.plug_id == CorePlug.id)
            .filter(CorePlug.well_id.in_(well_ids))
            .all()
            if r[0]
        )
    lines = db.query(SeismicLine.id, SeismicLine.file_path, SeismicLine.trace_headers_path).filter(
        SeismicLine.project_id == pid
    ).all()
    line_ids = [r[0] for r in lines]
    for _, sgy_path, idx_path in lines:
        if sgy_path:
            artifact_paths.append(sgy_path)
        if idx_path:
            artifact_paths.append(idx_path)
    if line_ids:
        artifact_paths.extend(
            r[0]
            for r in db.query(SeismicMigration.file_path)
            .filter(SeismicMigration.line_id.in_(line_ids))
            .all()
            if r[0]
        )
    for wid in well_ids:
        _delete_well_data(db, wid)
    db.delete(p)
    db.commit()
    for wid in well_ids:
        _delete_well_state(wid)
    unlink_artifact_files(artifact_paths, ARTIFACT_DIR)


@router.get("/{pid}/well-comparison")
def well_comparison(pid: int, request: Request, db: Session = Depends(get_db)):
    """Return side-by-side stats for all wells in a project."""
    wells = _accessible_project_wells(db, request, pid)
    result = []
    for w in wells:
        lr = db.query(LogRun).filter(LogRun.well_id == w.id).order_by(LogRun.id.desc()).first()
        curves = []
        if lr:
            cds = db.query(CurveData).filter(CurveData.log_run_id == lr.id).all()
            for cd in cds:
                arr = np.frombuffer(cd.data_binary, dtype=np.float64)
                valid = arr[~np.isnan(arr)]
                curves.append({
                    "mnemonic": cd.mnemonic,
                    "unit": cd.unit,
                    "count": int(len(valid)),
                    "min": round(float(np.min(valid)), 4) if len(valid) else None,
                    "max": round(float(np.max(valid)), 4) if len(valid) else None,
                    "mean": round(float(np.mean(valid)), 4) if len(valid) else None,
                })
        tops = db.query(FormationTop).filter(FormationTop.well_id == w.id).order_by(FormationTop.depth).all()
        zones = db.query(Zone).filter(Zone.well_id == w.id).order_by(Zone.sort_order).all()
        result.append({
            "well_id": w.id,
            "name": w.name,
            "uwi": w.uwi,
            "operator": w.operator,
            "total_depth": w.total_depth,
            "depth_unit": w.depth_unit,
            "log_run_count": db.query(LogRun).filter(LogRun.well_id == w.id).count(),
            "curve_count": len(curves),
            "top_count": len(tops),
            "zone_count": len(zones),
            "curves": curves,
        })
    return {"project_id": pid, "wells": result}


@router.get("/{pid}/strip-log-data")
def strip_log_data(pid: int, request: Request, curve: str = "GR", db: Session = Depends(get_db)):
    """Return data for multi-well strip log: depth + curve + tops for all wells in project."""
    wells = _accessible_project_wells(db, request, pid, order_by=Well.id)
    result = {"wells": [], "formation_names": set()}
    for w in wells:
        lr = db.query(LogRun).filter(LogRun.well_id == w.id).order_by(LogRun.id.desc()).first()
        if not lr:
            continue
        cd = db.query(CurveData).filter(CurveData.log_run_id == lr.id, CurveData.mnemonic == curve).first()
        dept_cd = db.query(CurveData).filter(CurveData.log_run_id == lr.id, CurveData.mnemonic.in_(["DEPT", "DEPTH"])).first()
        if not cd or not dept_cd:
            continue
        depth = np.frombuffer(dept_cd.data_binary, dtype=np.float64)
        values = np.frombuffer(cd.data_binary, dtype=np.float64)
        # Subsample for performance (max 500 pts per well)
        step = max(1, len(depth) // 500)
        idx = list(range(0, len(depth), step))
        tops = db.query(FormationTop).filter(FormationTop.well_id == w.id).order_by(FormationTop.depth).all()
        tops_data = []
        for t in tops:
            tops_data.append({"name": t.formation_name, "depth": t.depth, "color": t.color or "#888888"})
            result["formation_names"].add(t.formation_name)
        result["wells"].append({
            "well_id": w.id, "name": w.name, "uwi": w.uwi,
            "depth_unit": w.depth_unit or "FT",
            "depth": [round(float(depth[i]), 1) for i in idx],
            "values": [round(float(values[i]), 3) if not np.isnan(values[i]) else None for i in idx],
            "tops": tops_data,
        })
    result["formation_names"] = sorted(result["formation_names"])
    return result


@router.get("/{pid}/cross-section")
def project_cross_section(pid: int, request: Request, well_ids: str = "", curve: str = "GR", db: Session = Depends(get_db)):
    """Return well-to-well cross-section payload: per-well depth/curve/tops and relative X positions."""
    all_wells = _accessible_project_wells(db, request, pid, order_by=Well.id.asc())
    if not all_wells:
        return {"project_id": pid, "curve": (curve or "GR").upper(), "wells": []}

    selected_ids = []
    if well_ids:
        for tok in str(well_ids).split(","):
            tok = tok.strip()
            if not tok:
                continue
            try:
                selected_ids.append(int(tok))
            except ValueError:
                continue

    if selected_ids:
        id_set = set(selected_ids)
        wells = [w for w in all_wells if w.id in id_set]
        wells.sort(key=lambda w: selected_ids.index(w.id) if w.id in selected_ids else 10**9)
    else:
        wells = all_wells

    if not wells:
        return {"project_id": pid, "curve": (curve or "GR").upper(), "wells": []}

    have_coords = all((w.latitude is not None and w.longitude is not None) for w in wells)
    if have_coords:
        lats = [float(w.latitude) for w in wells]
        lons = [float(w.longitude) for w in wells]
        lat0 = float(np.mean(lats))
        km_per_deg_lat = 111.32
        km_per_deg_lon = 111.32 * float(np.cos(np.radians(lat0)))
        xs_km = [(lon - lons[0]) * km_per_deg_lon for lon in lons]
        ys_km = [(lat - lats[0]) * km_per_deg_lat for lat in lats]
        x_positions = [0.0]
        for i in range(1, len(wells)):
            dx = xs_km[i] - xs_km[i - 1]
            dy = ys_km[i] - ys_km[i - 1]
            x_positions.append(x_positions[-1] + float(np.hypot(dx, dy)))
    else:
        x_positions = [float(i) for i in range(len(wells))]

    mn = (curve or "GR").upper()
    result_wells = []
    formation_names = set()
    for i, w in enumerate(wells):
        lr = db.query(LogRun).filter(LogRun.well_id == w.id).order_by(LogRun.id.desc()).first()
        if not lr:
            continue
        dept_cd = db.query(CurveData).filter(CurveData.log_run_id == lr.id, CurveData.mnemonic.in_(["DEPT", "DEPTH"])).first()
        if not dept_cd:
            continue
        cd = db.query(CurveData).filter(CurveData.log_run_id == lr.id, CurveData.mnemonic == mn).first()

        depth = np.frombuffer(dept_cd.data_binary, dtype=np.float64)
        values = np.frombuffer(cd.data_binary, dtype=np.float64) if cd else np.full_like(depth, np.nan)

        step = max(1, len(depth) // 700)
        idx = list(range(0, len(depth), step))

        tops = db.query(FormationTop).filter(FormationTop.well_id == w.id).order_by(FormationTop.depth.asc()).all()
        tops_data = []
        for t in tops:
            top_name = t.formation_name or "Top"
            formation_names.add(top_name)
            tops_data.append({
                "name": top_name,
                "depth": round(float(t.depth), 2),
                "color": t.color or "#888888",
                "lithology": t.lithology or "",
            })

        result_wells.append({
            "well_id": w.id,
            "name": w.name,
            "uwi": w.uwi,
            "x": round(float(x_positions[i]), 4),
            "depth_unit": w.depth_unit or "FT",
            "lat": float(w.latitude) if w.latitude is not None else None,
            "lon": float(w.longitude) if w.longitude is not None else None,
            "curve": mn,
            "depth": [round(float(depth[j]), 2) for j in idx],
            "values": [round(float(values[j]), 4) if not np.isnan(values[j]) else None for j in idx],
            "tops": tops_data,
        })

    return {
        "project_id": pid,
        "curve": mn,
        "x_unit": "km" if have_coords else "index",
        "has_coordinates": have_coords,
        "formation_names": sorted(formation_names),
        "wells": result_wells,
    }


@router.get("/{pid}/tops-export")
def export_project_tops(pid: int, request: Request, db: Session = Depends(get_db)):
    project = db.query(Project).filter(Project.id == pid).first()
    if not project:
        raise HTTPException(404, "Project not found")

    accessible_ids = [w.id for w in _accessible_project_wells(db, request, pid)]
    tops = (
        db.query(FormationTop, Well)
        .join(Well, FormationTop.well_id == Well.id)
        .filter(Well.project_id == pid, Well.id.in_(accessible_ids))
        .order_by(Well.name.asc(), FormationTop.depth.asc())
        .all()
        if accessible_ids
        else []
    )

    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(["well_name", "uwi", "formation_name", "depth", "top_depth", "base_depth", "color", "lithology", "notes"])
    for top, well in tops:
        writer.writerow([
            csv_safe_cell(well.name),
            csv_safe_cell(well.uwi),
            csv_safe_cell(top.formation_name),
            csv_safe_cell(top.depth),
            csv_safe_cell(top.top_depth),
            csv_safe_cell(top.base_depth),
            csv_safe_cell(top.color),
            csv_safe_cell(top.lithology),
            csv_safe_cell(top.notes),
        ])

    csv_text = out.getvalue()
    out.close()
    fname = sanitize_filename(f"project_{pid}_tops.csv")
    headers = {"Content-Disposition": f'attachment; filename="{fname}"'}
    return StreamingResponse(iter([csv_text]), media_type="text/csv", headers=headers)


@router.get("/{pid}/formation-matrix")
def formation_matrix(pid: int, request: Request, db: Session = Depends(get_db)):
    project = db.query(Project).filter(Project.id == pid).first()
    if not project:
        raise HTTPException(404, "Project not found")

    wells = _accessible_project_wells(db, request, pid, order_by=Well.name.asc())
    formation_names = set()
    well_rows = []

    for w in wells:
        tops = db.query(FormationTop).filter(FormationTop.well_id == w.id).order_by(FormationTop.depth.asc()).all()
        tops_map = {}
        for t in tops:
            if t.formation_name not in tops_map:
                tops_map[t.formation_name] = round(float(t.depth), 3) if t.depth is not None else None
            formation_names.add(t.formation_name)
        well_rows.append({"name": w.name, "uwi": w.uwi, "tops": tops_map})

    return {
        "formations": sorted(formation_names),
        "wells": well_rows,
    }


def _enforce_batch_locks(wells: list[Well], data: dict, *, allow_locked_override: bool = False) -> None:
    if allow_locked_override:
        return
    for w in wells:
        if _get_well_lock(w.id).get("locked", False):
            raise HTTPException(423, f"Well {w.id} is locked by approved snapshot")
        if "template" in data and _get_template_lock(w.id).get("locked", False):
            raise HTTPException(423, f"Template is locked for well {w.id}")


def _apply_batch_petro(db: Session, wells: list[Well], data: dict, *, allow_locked_override: bool = False) -> dict:
    _enforce_batch_locks(wells, data, allow_locked_override=allow_locked_override)
    fields = ["saturation_model", "a", "m", "n", "rw", "vsh_cutoff", "phie_cutoff", "sw_cutoff", "template"]
    numeric_fields = {"a", "m", "n", "rw", "vsh_cutoff", "phie_cutoff", "sw_cutoff"}

    updated_wells = []
    for w in wells:
        existing = db.query(PetroParams).filter(PetroParams.well_id == w.id).first()
        if existing:
            for f in fields:
                if f in data:
                    val = float(data[f]) if f in numeric_fields and data[f] is not None else data[f]
                    setattr(existing, f, val)
        else:
            kwargs = {"well_id": w.id}
            for f in fields:
                if f in data:
                    kwargs[f] = float(data[f]) if f in numeric_fields and data[f] is not None else data[f]
            db.add(PetroParams(**kwargs))
        updated_wells.append(w.name)

    db.commit()
    return {"updated": len(updated_wells), "wells": updated_wells}


@router.post("/{pid}/batch-petro")
def batch_petro_params(pid: int, data: dict, request: Request, db: Session = Depends(get_db)):
    project = db.query(Project).filter(Project.id == pid).first()
    if not project:
        raise HTTPException(404, "Project not found")

    wells = _accessible_project_wells(db, request, pid, write=True)
    return _apply_batch_petro(
        db,
        wells,
        data,
        allow_locked_override=(request_role(request) == "admin"),
    )


def _well_persisted_net_pay(db: Session, well: Well, zones: list[Zone]) -> float:
    """Compute true cutoff-filtered net pay thickness across persisted zones (never gross thickness)."""
    if not zones:
        return 0.0
    lr = (
        db.query(LogRun)
        .filter(LogRun.well_id == well.id)
        .order_by(LogRun.num_points.desc(), LogRun.id.desc())
        .first()
    )
    if not lr:
        return 0.0
    curves = db.query(CurveData).filter(CurveData.log_run_id == lr.id).all()
    cmap = {str(c.mnemonic).upper(): c for c in curves if c.data_binary}

    def _arr(names: tuple[str, ...]) -> np.ndarray | None:
        for mn in names:
            cd = cmap.get(mn)
            if cd is not None:
                return np.frombuffer(cd.data_binary, dtype=np.float64).copy()
        return None

    depth = _arr(("DEPT", "DEPTH", "MD", "TVD"))
    if depth is None or len(depth) < 2:
        return 0.0

    pp = db.query(PetroParams).filter(PetroParams.well_id == well.id).first()
    vsh_cut = float(pp.vsh_cutoff) if pp and pp.vsh_cutoff is not None else 0.35
    phie_cut = float(pp.phie_cutoff) if pp and pp.phie_cutoff is not None else 0.10
    sw_cut = float(pp.sw_cutoff) if pp and pp.sw_cutoff is not None else 0.60
    a_val = float(pp.a) if pp and pp.a is not None else 1.0
    m_val = float(pp.m) if pp and pp.m is not None else 2.0
    n_val = float(pp.n) if pp and pp.n is not None else 2.0
    rw_val = float(pp.rw) if pp and pp.rw is not None else 0.1

    vsh = _arr(("VSH", "VCL", "VSH_GR", "VSH_LARIONOV"))
    phie = _arr(("PHIE", "PHID", "PHI_E"))
    sw = _arr(("SW", "SWE"))

    n_samples = len(depth)
    if phie is None:
        rhob = _arr(("RHOB", "RHOZ", "ZDEN", "DEN"))
        nphi = _arr(("NPHI", "NPHI_LS"))
        if rhob is not None or nphi is not None:
            r_in = rhob[:n_samples] if rhob is not None and len(rhob) >= n_samples else np.full(n_samples, np.nan)
            n_in = nphi[:n_samples] if nphi is not None and len(nphi) >= n_samples else np.full(n_samples, np.nan)
            v_in = vsh[:n_samples] if vsh is not None and len(vsh) >= n_samples else np.zeros(n_samples)
            phie = _porosity_blend(n_in, r_in, np.nan_to_num(v_in, nan=0.0))

    if sw is None and phie is not None:
        rt = _arr(("RT", "RESD", "RILD", "ILD", "RILM", "RMED"))
        if rt is not None:
            ln = min(len(rt), len(phie))
            sw = _saturation("archie", rt[:ln], phie[:ln], 0.0, a=a_val, m=m_val, n=n_val, rw=rw_val)

    if vsh is None or phie is None or sw is None:
        return 0.0

    ln = min(len(depth), len(vsh), len(phie), len(sw))
    depth, vsh, phie, sw = depth[:ln], vsh[:ln], phie[:ln], sw[:ln]
    d_diffs = np.diff(depth)
    d_diffs = d_diffs[np.isfinite(d_diffs)]
    global_step = float(np.median(np.abs(d_diffs))) if len(d_diffs) else 0.0

    net_total = 0.0
    for z in zones:
        if z.top_depth is None or z.bottom_depth is None:
            continue
        top = float(z.top_depth)
        bottom = float(z.bottom_depth)
        gross = abs(bottom - top)
        if gross <= 0.0:
            continue
        zmask = np.isfinite(depth) & (depth >= min(top, bottom)) & (depth <= max(top, bottom))
        if not np.any(zmask):
            continue
        dz = np.diff(depth[zmask])
        dz = dz[np.isfinite(dz)]
        step = float(np.median(np.abs(dz))) if len(dz) else global_step
        if step <= 0.0:
            continue
        pay_mask = (
            np.isfinite(vsh[zmask])
            & np.isfinite(phie[zmask])
            & np.isfinite(sw[zmask])
            & (vsh[zmask] < vsh_cut)
            & (phie[zmask] > phie_cut)
            & (sw[zmask] < sw_cut)
        )
        zone_net = min(float(np.count_nonzero(pay_mask)) * step, gross)
        net_total += zone_net
    return float(net_total)


@router.get("/{pid}/summary")
def project_summary(pid: int, request: Request, db: Session = Depends(get_db)):
    project = db.query(Project).filter(Project.id == pid).first()
    if not project:
        raise HTTPException(404, "Project not found")

    wells = _accessible_project_wells(db, request, pid, order_by=Well.name.asc())

    total_log_runs = 0
    total_tops = 0
    total_zones = 0
    total_curves = 0
    unique_formations = set()
    well_rows = []

    for w in wells:
        log_runs = db.query(LogRun).filter(LogRun.well_id == w.id).all()
        tops = db.query(FormationTop).filter(FormationTop.well_id == w.id).all()
        zones = db.query(Zone).filter(Zone.well_id == w.id).all()

        log_runs_count = len(log_runs)
        tops_count = len(tops)
        zones_count = len(zones)

        curve_count = 0
        for lr in log_runs:
            curve_count += db.query(CurveData).filter(CurveData.log_run_id == lr.id).count()

        for t in tops:
            if t.formation_name:
                unique_formations.add(t.formation_name)

        gross_ft = 0.0
        for z in zones:
            if z.top_depth is not None and z.bottom_depth is not None:
                gross_ft += abs(float(z.bottom_depth) - float(z.top_depth))

        net_ft = min(_well_persisted_net_pay(db, w, zones), gross_ft)


        total_log_runs += log_runs_count
        total_tops += tops_count
        total_zones += zones_count
        total_curves += curve_count

        well_rows.append({
            "name": w.name,
            "uwi": w.uwi,
            "lat": float(w.latitude) if w.latitude is not None else None,
            "lon": float(w.longitude) if w.longitude is not None else None,
            "elevation": float(w.elevation) if w.elevation is not None else None,
            "total_depth": float(w.total_depth) if w.total_depth is not None else None,
            "log_runs": log_runs_count,
            "tops": tops_count,
            "zones": zones_count,
            "curves": curve_count,
            "gross_ft": round(float(gross_ft), 3),
            "net_ft": round(float(net_ft), 3),
        })

    return {
        "project": {
            "name": project.name,
            "field_name": project.field_name,
            "operator": project.operator,
            "country": project.country,
        },
        "total_wells": len(wells),
        "total_log_runs": total_log_runs,
        "total_tops": total_tops,
        "total_zones": total_zones,
        "total_curves": total_curves,
        "unique_formations": sorted(unique_formations),
        "wells": well_rows,
    }


@router.get("/{pid}/well-locations")
def project_well_locations(pid: int, request: Request, db: Session = Depends(get_db)):
    project = db.query(Project).filter(Project.id == pid).first()
    if not project:
        raise HTTPException(404, "Project not found")

    wells = [
        w
        for w in _accessible_project_wells(db, request, pid, order_by=Well.name.asc())
        if w.latitude is not None and w.longitude is not None
    ]

    return {
        "wells": [
            {
                "id": w.id,
                "name": w.name,
                "uwi": w.uwi,
                "lat": float(w.latitude),
                "lon": float(w.longitude),
            }
            for w in wells
        ]
    }


@router.get("/{pid}/crossplot-matrix")
def crossplot_matrix(pid: int, request: Request, curve_x: str = "GR", curve_y: str = "RT",
                     db: Session = Depends(get_db)):
    """Return X/Y scatter data for all wells in a project."""
    wells = _accessible_project_wells(db, request, pid)
    series = []
    for w in wells:
        lr = db.query(LogRun).filter(LogRun.well_id == w.id).order_by(LogRun.num_points.desc()).first()
        if not lr:
            continue
        cd_x = db.query(CurveData).filter(CurveData.log_run_id == lr.id, CurveData.mnemonic == curve_x).first()
        cd_y = db.query(CurveData).filter(CurveData.log_run_id == lr.id, CurveData.mnemonic == curve_y).first()
        if not cd_x or not cd_y:
            continue
        x_arr = np.frombuffer(cd_x.data_binary, dtype=np.float64)
        y_arr = np.frombuffer(cd_y.data_binary, dtype=np.float64)
        n = min(len(x_arr), len(y_arr))
        x_arr = x_arr[:n]
        y_arr = y_arr[:n]
        valid = np.isfinite(x_arr) & np.isfinite(y_arr)
        x_valid = x_arr[valid]
        y_valid = y_arr[valid]
        m = len(x_valid)
        if m > 2000:
            idx = np.linspace(0, m - 1, 2000, dtype=int)
            x_valid = x_valid[idx]
            y_valid = y_valid[idx]
        xs = x_valid.tolist()
        ys = y_valid.tolist()
        series.append({"well_name": w.name, "well_id": w.id, "x": xs, "y": ys, "count": len(xs)})
    return {"curve_x": curve_x, "curve_y": curve_y, "wells": series}


@router.post("/{pid}/batch-petro-async", status_code=202)
def batch_petro_async(pid: int, data: dict, request: Request, db: Session = Depends(get_db), _role: str = Depends(require_interpreter)):
    """Queue batch petrophysics in background job."""
    if not db.query(Project.id).filter(Project.id == pid).first():
        raise HTTPException(404, "Project not found")
    wells = _accessible_project_wells(db, request, pid, write=True)
    allow_override = request_role(request) == "admin"
    _enforce_batch_locks(wells, data, allow_locked_override=allow_override)
    job_id = _submit_job(
        "batch-petro",
        {
            "pid": pid,
            "data": data,
            "allowed_well_ids": [w.id for w in wells],
            "allow_locked_override": allow_override,
        },
    )
    return {"job_id": job_id, "status": "queued"}


@router.get("/{pid}/well-analogs")
def well_analogs(pid: int, reference_well_id: int, request: Request, db: Session = Depends(get_db)):
    """Find offset wells most similar to reference well based on curve statistics.
    Compares mean/std of GR, RT, NPHI, RHOB across wells.
    """
    ref_well = db.query(Well).filter(Well.id == reference_well_id).first()
    if not ref_well or ref_well.project_id != pid:
        raise HTTPException(404, "Reference well not found in this project")
    require_well_access(db, request, reference_well_id)

    wells = _accessible_project_wells(db, request, pid)
    compare_curves = ["GR", "RT", "NPHI", "RHOB"]

    # Get reference well stats
    ref_lr = db.query(LogRun).filter(LogRun.well_id == reference_well_id).order_by(LogRun.num_points.desc()).first()
    if not ref_lr:
        raise HTTPException(404, "No log run in reference well")

    ref_stats = {}
    for cn in compare_curves:
        cd = db.query(CurveData).filter(CurveData.log_run_id == ref_lr.id, CurveData.mnemonic == cn).first()
        if cd:
            arr = np.frombuffer(cd.data_binary, dtype=np.float64)
            valid = arr[~np.isnan(arr)]
            if len(valid) > 10:
                ref_stats[cn] = {"mean": float(np.mean(valid)), "std": float(np.std(valid))}

    if not ref_stats:
        raise HTTPException(400, "Reference well has no valid curves for comparison")

    # Compare with other wells
    analogs = []
    for w in wells:
        if w.id == reference_well_id:
            continue
        lr = db.query(LogRun).filter(LogRun.well_id == w.id).order_by(LogRun.num_points.desc()).first()
        if not lr:
            continue

        well_stats = {}
        for cn in compare_curves:
            cd = db.query(CurveData).filter(CurveData.log_run_id == lr.id, CurveData.mnemonic == cn).first()
            if cd:
                arr = np.frombuffer(cd.data_binary, dtype=np.float64)
                valid = arr[~np.isnan(arr)]
                if len(valid) > 10:
                    well_stats[cn] = {"mean": float(np.mean(valid)), "std": float(np.std(valid))}

        # Compute similarity (Euclidean distance in normalized stats space)
        dist = 0
        n_curves = 0
        for cn in ref_stats:
            if cn in well_stats:
                # Normalize by reference std to give equal weight
                ref_m = ref_stats[cn]["mean"]
                ref_s = ref_stats[cn]["std"] if ref_stats[cn]["std"] > 0 else 1
                well_m = well_stats[cn]["mean"]
                dist += ((well_m - ref_m) / ref_s) ** 2
                n_curves += 1

        if n_curves > 0:
            similarity = 1 / (1 + np.sqrt(dist))
            analogs.append({
                "well_id": w.id, "well_name": w.name,
                "similarity": round(float(similarity), 4),
                "matching_curves": n_curves,
                "stats": well_stats,
            })

    analogs.sort(key=lambda x: x["similarity"], reverse=True)
    return {"reference_well": ref_well.name, "ref_stats": ref_stats, "analogs": analogs}



def _run_batch_petro_job(payload: dict, job_id: str):
    db = SessionLocal()
    try:
        _update_job(job_id, progress=10)
        pid = int(payload["pid"])
        project = db.query(Project).filter(Project.id == pid).first()
        if not project:
            raise HTTPException(404, "Project not found")
        q = db.query(Well).filter(Well.project_id == pid)
        if "allowed_well_ids" in payload:
            allowed_ids = [int(x) for x in (payload.get("allowed_well_ids") or [])]
            wells = q.filter(Well.id.in_(allowed_ids)).all() if allowed_ids else []
        else:
            wells = q.all()
        return _apply_batch_petro(
            db,
            wells,
            payload.get("data") or {},
            allow_locked_override=bool(payload.get("allow_locked_override")),
        )
    finally:
        db.close()


_register_handler("batch-petro", _run_batch_petro_job)
