"""Core, SCAL, flow-unit and saturation-height router."""

from __future__ import annotations

import csv
import hashlib
import io
import json
import uuid
from pathlib import Path
from typing import Any

import numpy as np
from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from sqlalchemy.orm import Session

try:
    from acl import request_subject
    from database import get_db
    from http_utils import ensure_within_dir
    from models import (
        CapillaryPressure,
        Contact,
        CoreDataset,
        CoreDepthMatch,
        CoreMeasurement,
        CorePhoto,
        CorePlug,
        FlowUnit,
        LogRun,
        RelativePerm,
        RockType,
        SaturationHeightModel,
        ThinSection,
        Well,
        Zone,
    )
    from rock_typing import class_color, classify_plug
    from semantics import apply_run_semantics
    from timeutils import utcnow
    from uploads import read_upload
    from well_state import ARTIFACT_DIR
    from saturation_height import apply_model, default_sigma_cos, fit_model, normalize_model_type
except ImportError:
    from backend.acl import request_subject
    from backend.database import get_db
    from backend.http_utils import ensure_within_dir
    from backend.models import (
        CapillaryPressure,
        Contact,
        CoreDataset,
        CoreDepthMatch,
        CoreMeasurement,
        CorePhoto,
        CorePlug,
        FlowUnit,
        LogRun,
        RelativePerm,
        RockType,
        SaturationHeightModel,
        ThinSection,
        Well,
        Zone,
    )
    from backend.rock_typing import class_color, classify_plug
    from backend.semantics import apply_run_semantics
    from backend.timeutils import utcnow
    from backend.uploads import read_upload
    from backend.well_state import ARTIFACT_DIR
    from backend.saturation_height import apply_model, default_sigma_cos, fit_model, normalize_model_type

router = APIRouter(prefix="/api/wells/{wid}", tags=["core"])

def _well(db: Session, wid: int) -> Well:
    well = db.query(Well).filter(Well.id == wid).first()
    if not well:
        raise HTTPException(404, "Well not found")
    return well

def _dataset(db: Session, wid: int, dataset_id: int | None = None, create: bool = False) -> CoreDataset | None:
    if dataset_id is not None:
        ds = db.query(CoreDataset).filter(CoreDataset.id == dataset_id, CoreDataset.well_id == wid).first()
        if not ds:
            raise HTTPException(404, "Core dataset not found")
        return ds
    ds = (
        db.query(CoreDataset)
        .filter(CoreDataset.well_id == wid, CoreDataset.status == "draft")
        .order_by(CoreDataset.version.desc())
        .first()
    )
    if ds is None and create:
        latest = (
            db.query(CoreDataset)
            .filter(CoreDataset.well_id == wid)
            .order_by(CoreDataset.version.desc())
            .first()
        )
        ds = CoreDataset(well_id=wid, version=(latest.version + 1) if latest else 1, status="draft", source="api")
        db.add(ds)
        db.flush()
    return ds

def _plug(db: Session, wid: int, plug_id: int) -> CorePlug:
    plug = db.query(CorePlug).filter(CorePlug.id == plug_id, CorePlug.well_id == wid).first()
    if not plug:
        raise HTTPException(404, "Core plug not found")
    return plug

def _draft_guard(ds: CoreDataset | None):
    if ds is not None and ds.status != "draft":
        raise HTTPException(423, "Core dataset is approved and immutable")

def _float(value, key: str, required: bool = False):
    if value is None or value == "":
        if required:
            raise HTTPException(400, f"{key} is required")
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        raise HTTPException(400, f"{key} must be a number")

def _points(value: Any, key: str, width: int) -> list[list[float]]:
    if not isinstance(value, list):
        raise HTTPException(400, f"{key} must be a list")
    out = []
    for i, point in enumerate(value):
        if isinstance(point, dict):
            point = list(point.values())
        if not isinstance(point, (list, tuple)) or len(point) != width:
            raise HTTPException(400, f"{key}[{i}] must have {width} numbers")
        try:
            out.append([float(v) for v in point])
        except (TypeError, ValueError):
            raise HTTPException(400, f"{key}[{i}] must be numeric")
    return out

def _plug_dict(plug: CorePlug) -> dict:
    return {
        "id": plug.id,
        "dataset_id": plug.dataset_id,
        "well_id": plug.well_id,
        "rock_type_id": plug.rock_type_id,
        "plug_name": plug.plug_name,
        "depth_md": plug.depth_md,
        "depth_tvd": plug.depth_tvd,
        "matched_log_md": plug.matched_log_md,
        "formation": plug.formation or "",
        "lithology": plug.lithology or "",
        "porosity": plug.porosity,
        "perm_air": plug.perm_air,
        "perm_klin": plug.perm_klin,
        "grain_density": plug.grain_density,
        "fluid_saturation": plug.fluid_saturation,
        "plug_type": plug.plug_type or "",
        "source": plug.source or "",
        "notes": plug.notes or "",
        "measurements": len(plug.measurements or []),
        "capillary_pressure": len(plug.capillary_pressure or []),
        "relative_perm": len(plug.relative_perm or []),
        "photos": len(plug.photos or []),
        "thin_sections": len(plug.thin_sections or []),
    }

def _apply_plug_fields(plug: CorePlug, data: dict, db: Session | None = None):
    for key in ("plug_name", "formation", "lithology", "plug_type", "source", "notes"):
        if key in data and data[key] is not None:
            setattr(plug, key, str(data[key]))
    if "depth_md" in data:
        plug.depth_md = _float(data.get("depth_md"), "depth_md", True)
    for key in ("depth_tvd", "porosity", "perm_air", "perm_klin", "grain_density", "fluid_saturation"):
        if key in data:
            setattr(plug, key, _float(data.get(key), key))
    if "rock_type_id" in data:
        raw_rt = data["rock_type_id"]
        if raw_rt in (None, ""):
            plug.rock_type_id = None
        else:
            try:
                rt_id = int(raw_rt)
            except (TypeError, ValueError):
                raise HTTPException(400, "rock_type_id must be an integer")
            if db is not None:
                found = db.query(RockType.id).filter(RockType.id == rt_id, RockType.well_id == plug.well_id).first()
                if found is None:
                    raise HTTPException(404, "Rock type not found")
            plug.rock_type_id = rt_id

@router.get("/core/datasets")
def list_core_datasets(wid: int, db: Session = Depends(get_db)):
    _well(db, wid)
    rows = db.query(CoreDataset).filter(CoreDataset.well_id == wid).order_by(CoreDataset.version.desc()).all()
    return [
        {
            "id": r.id, "version": r.version, "status": r.status, "source": r.source,
            "imported_at": r.imported_at.isoformat() if r.imported_at else "",
            "approved_by": r.approved_by or "",
            "approved_at": r.approved_at.isoformat() if r.approved_at else "",
            "input_hash": r.input_hash, "plugs": len(r.plugs or []),
        }
        for r in rows
    ]

@router.post("/core/datasets/{dataset_id}/approve")
def approve_core_dataset(wid: int, dataset_id: int, request: Request, db: Session = Depends(get_db)):
    _well(db, wid)
    ds = _dataset(db, wid, dataset_id)
    if ds.status == "approved":
        raise HTTPException(409, "Core dataset is already approved")
    ds.status = "approved"
    ds.approved_by = request_subject(request) or "local"
    ds.approved_at = utcnow()
    db.commit()
    return {
        "status": "ok",
        "dataset_id": ds.id,
        "version": ds.version,
        "approved_by": ds.approved_by,
        "approved_at": ds.approved_at.isoformat() if ds.approved_at else "",
    }

@router.get("/core/plugs")
def list_core_plugs(wid: int, dataset_id: int = None, db: Session = Depends(get_db)):
    _well(db, wid)
    q = db.query(CorePlug).filter(CorePlug.well_id == wid)
    if dataset_id is not None:
        q = q.filter(CorePlug.dataset_id == dataset_id)
    return [_plug_dict(p) for p in q.order_by(CorePlug.depth_md.asc()).all()]

@router.post("/core/plugs", status_code=201)
def create_core_plug(wid: int, data: dict, db: Session = Depends(get_db)):
    _well(db, wid)
    ds = _dataset(db, wid, data.get("dataset_id"), create=True)
    _draft_guard(ds)
    plug = CorePlug(
        dataset_id=ds.id,
        well_id=wid,
        plug_name=str(data.get("plug_name") or "").strip(),
        depth_md=0.0,
        depth_tvd=None,
    )
    if not plug.plug_name:
        raise HTTPException(400, "plug_name is required")
    _apply_plug_fields(plug, data, db)
    if data.get("depth_md") is None:
        raise HTTPException(400, "depth_md is required")
    existing = db.query(CorePlug).filter(
        CorePlug.well_id == wid, CorePlug.plug_name == plug.plug_name, CorePlug.depth_md == plug.depth_md
    ).first()
    if existing:
        raise HTTPException(409, "Core plug already exists at this name/depth")
    db.add(plug)
    db.commit()
    db.refresh(plug)
    return _plug_dict(plug)

@router.get("/core/plugs/{plug_id}")
def get_core_plug(wid: int, plug_id: int, db: Session = Depends(get_db)):
    _well(db, wid)
    plug = _plug(db, wid, plug_id)
    out = _plug_dict(plug)
    out["measurement_rows"] = [
        {"id": m.id, "type": m.measurement_type, "method": m.method, "value": m.value, "unit": m.unit}
        for m in (plug.measurements or [])
    ]
    out["pc_rows"] = [
        {"id": p.id, "test_type": p.test_type, "sigma": p.sigma, "cos_theta": p.cos_theta,
         "points": json.loads(p.points_json or "[]")}
        for p in (plug.capillary_pressure or [])
    ]
    return out

@router.put("/core/plugs/{plug_id}")
def update_core_plug(wid: int, plug_id: int, data: dict, db: Session = Depends(get_db)):
    _well(db, wid)
    plug = _plug(db, wid, plug_id)
    _draft_guard(plug.dataset)
    _apply_plug_fields(plug, data, db)
    db.commit()
    db.refresh(plug)
    return _plug_dict(plug)

@router.delete("/core/plugs/{plug_id}", status_code=204)
def delete_core_plug(wid: int, plug_id: int, db: Session = Depends(get_db)):
    _well(db, wid)
    plug = _plug(db, wid, plug_id)
    _draft_guard(plug.dataset)
    db.delete(plug)
    db.commit()

@router.post("/core/plugs/{plug_id}/measurements", status_code=201)
def add_core_measurement(wid: int, plug_id: int, data: dict, db: Session = Depends(get_db)):
    _well(db, wid)
    plug = _plug(db, wid, plug_id)
    _draft_guard(plug.dataset)
    row = CoreMeasurement(
        plug_id=plug.id,
        measurement_type=str(data.get("measurement_type") or "").strip(),
        method=str(data.get("method") or ""),
        value=_float(data.get("value"), "value", True),
        unit=str(data.get("unit") or ""),
        quality=str(data.get("quality") or ""),
        lab=str(data.get("lab") or ""),
        sample_date=str(data.get("sample_date") or ""),
    )
    if not row.measurement_type:
        raise HTTPException(400, "measurement_type is required")
    db.add(row)
    db.commit()
    db.refresh(row)
    return {"id": row.id, "plug_id": row.plug_id, "type": row.measurement_type, "value": row.value}

@router.post("/core/plugs/{plug_id}/capillary-pressure", status_code=201)
def add_capillary_pressure(wid: int, plug_id: int, data: dict, db: Session = Depends(get_db)):
    _well(db, wid)
    plug = _plug(db, wid, plug_id)
    _draft_guard(plug.dataset)
    points = _points(data.get("points"), "points", 2)
    if len(points) < 2:
        raise HTTPException(400, "at least two Pc/Sw points are required")
    test_type = str(data.get("test_type") or "drainage")
    def_sigma, def_cos = default_sigma_cos(test_type)
    sigma_raw = data.get("sigma")
    cos_raw = data.get("cos_theta")
    row = CapillaryPressure(
        plug_id=plug.id,
        test_type=test_type,
        sigma=float(sigma_raw) if sigma_raw not in (None, "") else def_sigma,
        cos_theta=float(cos_raw) if cos_raw not in (None, "") else def_cos,
        points_json=json.dumps(points),
        quality=str(data.get("quality") or ""),
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return {"id": row.id, "plug_id": row.plug_id, "points": len(points)}

@router.post("/core/plugs/{plug_id}/relative-perm", status_code=201)
def add_relative_perm(wid: int, plug_id: int, data: dict, db: Session = Depends(get_db)):
    _well(db, wid)
    plug = _plug(db, wid, plug_id)
    _draft_guard(plug.dataset)
    points = _points(data.get("points"), "points", 3)
    row = RelativePerm(
        plug_id=plug.id,
        points_json=json.dumps(points),
        method=str(data.get("method") or ""),
        quality=str(data.get("quality") or ""),
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return {"id": row.id, "plug_id": row.plug_id, "points": len(points)}

@router.post("/core/plugs/{plug_id}/photos", status_code=201)
def add_core_photo(wid: int, plug_id: int, data: dict, db: Session = Depends(get_db)):
    _well(db, wid)
    plug = _plug(db, wid, plug_id)
    _draft_guard(plug.dataset)
    raw_path = str(data.get("file_path") or "").strip()
    if not raw_path:
        raise HTTPException(400, "file_path is required")
    try:
        ensure_within_dir(raw_path, ARTIFACT_DIR)
    except ValueError:
        raise HTTPException(400, "Invalid file_path")
    row = CorePhoto(
        plug_id=plug.id, file_path=raw_path, caption=str(data.get("caption") or ""),
        scale=str(data.get("scale") or ""), orientation=str(data.get("orientation") or ""),
        checksum=str(data.get("checksum") or ""),
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return {"id": row.id, "plug_id": row.plug_id, "file_path": row.file_path}

@router.post("/core/plugs/{plug_id}/thin-sections", status_code=201)
def add_thin_section(wid: int, plug_id: int, data: dict, db: Session = Depends(get_db)):
    _well(db, wid)
    plug = _plug(db, wid, plug_id)
    _draft_guard(plug.dataset)
    raw_path = str(data.get("file_path") or "").strip()
    if not raw_path:
        raise HTTPException(400, "file_path is required")
    try:
        ensure_within_dir(raw_path, ARTIFACT_DIR)
    except ValueError:
        raise HTTPException(400, "Invalid file_path")
    row = ThinSection(
        plug_id=plug.id, file_path=raw_path, caption=str(data.get("caption") or ""),
        description=str(data.get("description") or ""), checksum=str(data.get("checksum") or ""),
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return {"id": row.id, "plug_id": row.plug_id, "file_path": row.file_path}


def _read_import_rows(content: bytes, filename: str) -> list[dict]:
    """Read CSV or XLSX/XLSM rows into a list of dicts with lower-case headers."""
    name = (filename or "").lower()
    if name.endswith((".xlsx", ".xlsm")):
        try:
            from openpyxl import load_workbook
        except ImportError:
            raise HTTPException(501, "openpyxl is required for Excel import")
        wb = load_workbook(io.BytesIO(content), read_only=True, data_only=True)
        ws = wb.active
        iterator = ws.iter_rows(values_only=True)
        try:
            header = next(iterator)
        except StopIteration:
            return []
        keys = [str(v).strip().lower() if v is not None else "" for v in header]
        rows = []
        for values in iterator:
            if all(v is None or str(v).strip() == "" for v in values):
                continue
            rows.append({k: v for k, v in zip(keys, values) if k})
        wb.close()
        return rows
    text = content.decode("utf-8", errors="replace")
    return list(csv.DictReader(io.StringIO(text)))


CORE_IMAGE_EXT = {".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp"}
CORE_IMAGE_MAX = 50 * 1024 * 1024

def _save_core_image(wid: int, plug_id: int, upload: UploadFile, content: bytes) -> tuple[str, str]:
    ext = Path(upload.filename or "").suffix.lower()
    if ext not in CORE_IMAGE_EXT:
        raise HTTPException(400, "unsupported image extension")
    if len(content) > CORE_IMAGE_MAX:
        raise HTTPException(413, "image exceeds 50 MB")
    root = Path(ARTIFACT_DIR).resolve() / "core" / str(wid) / str(plug_id)
    root.mkdir(parents=True, exist_ok=True)
    path = root / f"{uuid.uuid4().hex}{ext}"
    path.write_bytes(content)
    return str(path), hashlib.sha256(content).hexdigest()

@router.post("/core/plugs/{plug_id}/photos/upload", status_code=201)
async def upload_core_photo(
    wid: int,
    plug_id: int,
    file: UploadFile = File(...),
    caption: str = Form(""),
    scale: str = Form(""),
    orientation: str = Form(""),
    db: Session = Depends(get_db),
):
    _well(db, wid)
    plug = _plug(db, wid, plug_id)
    _draft_guard(plug.dataset)
    content = await read_upload(file, max_bytes=CORE_IMAGE_MAX)
    if not content:
        raise HTTPException(400, "Empty image")
    path, checksum = _save_core_image(wid, plug.id, file, content)
    row = CorePhoto(
        plug_id=plug.id, file_path=path, caption=caption,
        scale=scale, orientation=orientation, checksum=checksum,
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return {"id": row.id, "plug_id": plug.id, "file_path": path, "checksum": checksum}

@router.post("/core/plugs/{plug_id}/thin-sections/upload", status_code=201)
async def upload_thin_section(
    wid: int,
    plug_id: int,
    file: UploadFile = File(...),
    caption: str = Form(""),
    description: str = Form(""),
    db: Session = Depends(get_db),
):
    _well(db, wid)
    plug = _plug(db, wid, plug_id)
    _draft_guard(plug.dataset)
    content = await read_upload(file, max_bytes=CORE_IMAGE_MAX)
    if not content:
        raise HTTPException(400, "Empty image")
    path, checksum = _save_core_image(wid, plug.id, file, content)
    row = ThinSection(
        plug_id=plug.id, file_path=path, caption=caption,
        description=description, checksum=checksum,
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return {"id": row.id, "plug_id": plug.id, "file_path": path, "checksum": checksum}

@router.get("/core/plugs/{plug_id}/depth-matches")
def list_depth_matches(wid: int, plug_id: int, db: Session = Depends(get_db)):
    _well(db, wid)
    plug = _plug(db, wid, plug_id)
    rows = db.query(CoreDepthMatch).filter(CoreDepthMatch.plug_id == plug.id).order_by(CoreDepthMatch.id.desc()).all()
    return [
        {"id": r.id, "plug_id": r.plug_id, "log_run_id": r.log_run_id,
         "core_md": r.core_md, "log_md": r.log_md, "shift": r.shift,
         "residual": r.residual, "method": r.method, "status": r.status,
         "notes": r.notes, "created_at": r.created_at.isoformat() if r.created_at else ""}
        for r in rows
    ]

@router.post("/core/plugs/{plug_id}/depth-match", status_code=201)
def create_depth_match(wid: int, plug_id: int, data: dict, db: Session = Depends(get_db)):
    _well(db, wid)
    plug = _plug(db, wid, plug_id)
    _draft_guard(plug.dataset)
    log_run_id = data.get("log_run_id")
    if log_run_id is None:
        raise HTTPException(400, "log_run_id is required")
    lr = db.query(LogRun).filter(LogRun.id == int(log_run_id), LogRun.well_id == wid).first()
    if not lr:
        raise HTTPException(404, "Log run not found")
    core_md = float(plug.depth_md)
    if data.get("log_md") is not None:
        log_md = _float(data.get("log_md"), "log_md", True)
    else:
        log_md = core_md + _float(data.get("shift", 0.0), "shift", True)
    shift = log_md - core_md
    row = CoreDepthMatch(
        well_id=wid, plug_id=plug.id, log_run_id=lr.id, core_md=core_md,
        log_md=log_md, shift=shift, residual=shift, method=str(data.get("method") or "manual_shift"),
        status="proposed", notes=str(data.get("notes") or ""),
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return {"id": row.id, "plug_id": plug.id, "log_run_id": lr.id,
            "core_md": row.core_md, "log_md": row.log_md, "shift": row.shift,
            "status": row.status}

@router.post("/core/depth-matches/{match_id}/apply")
def apply_depth_match(wid: int, match_id: int, db: Session = Depends(get_db)):
    _well(db, wid)
    row = db.query(CoreDepthMatch).filter(
        CoreDepthMatch.id == match_id, CoreDepthMatch.well_id == wid
    ).first()
    if not row:
        raise HTTPException(404, "Depth match not found")
    plug = _plug(db, wid, row.plug_id)
    _draft_guard(plug.dataset)
    plug.matched_log_md = row.log_md
    row.status = "applied"
    db.commit()
    return {"status": "ok", "id": row.id, "plug_id": plug.id,
            "matched_log_md": plug.matched_log_md}

@router.post("/core/import")
async def import_core_csv(
    wid: int,
    file: UploadFile = File(...),
    dry_run: bool = False,
    update: bool = False,
    db: Session = Depends(get_db),
):
    _well(db, wid)
    content = await read_upload(file)
    if not content:
        raise HTTPException(400, "Empty file")
    rows = _read_import_rows(content, file.filename or "")
    if not rows:
        raise HTTPException(400, "File has no data rows")

    ds = None if dry_run else _dataset(db, wid, create=True)
    imported = 0
    conflicts = []
    errors = []
    for line_no, raw in enumerate(rows, start=2):
        row = {(k or "").strip().lower(): v for k, v in raw.items()}
        name = str(row.get("plug_name") or row.get("plug") or "").strip()
        depth = _float(row.get("depth_md") or row.get("depth"), "depth_md")
        if not name or depth is None:
            errors.append({"line": line_no, "error": "plug_name and depth_md are required"})
            continue
        existing = db.query(CorePlug).filter(
            CorePlug.well_id == wid, CorePlug.plug_name == name, CorePlug.depth_md == depth
        ).first()
        if existing and not update:
            conflicts.append({"line": line_no, "plug_name": name, "depth_md": depth, "action": "skipped"})
            continue
        if dry_run:
            imported += 1
            continue
        _draft_guard(ds)
        if existing:
            _draft_guard(existing.dataset)
        plug = existing or CorePlug(dataset_id=ds.id, well_id=wid, plug_name=name, depth_md=depth)
        if not existing:
            db.add(plug)
        _apply_plug_fields(plug, {
            "plug_name": name, "depth_md": depth,
            "depth_tvd": row.get("depth_tvd"),
            "formation": row.get("formation"), "lithology": row.get("lithology"),
            "porosity": row.get("porosity"), "perm_air": row.get("perm_air"),
            "perm_klin": row.get("perm_klin"), "grain_density": row.get("grain_density"),
            "fluid_saturation": row.get("fluid_saturation"),
            "plug_type": row.get("plug_type"), "source": row.get("source"), "notes": row.get("notes"),
        }, db)
        imported += 1

    if dry_run:
        db.rollback()
        return {"dry_run": True, "rows": len(rows), "would_import": imported,
                "conflicts": conflicts, "errors": errors}
    ds.input_hash = hashlib.sha256(content).hexdigest()
    db.commit()
    return {"dry_run": False, "dataset_id": ds.id, "version": ds.version, "imported": imported,
            "conflicts": conflicts, "errors": errors}

@router.get("/core/rock-types")
def list_rock_types(wid: int, db: Session = Depends(get_db)):
    _well(db, wid)
    return [
        {"id": r.id, "name": r.name, "color": r.color, "description": r.description}
        for r in db.query(RockType).filter(RockType.well_id == wid).all()
    ]

@router.post("/core/rock-types", status_code=201)
def create_rock_type(wid: int, data: dict, db: Session = Depends(get_db)):
    _well(db, wid)
    name = str(data.get("name") or "").strip()
    if not name:
        raise HTTPException(400, "name is required")
    row = RockType(well_id=wid, name=name, color=str(data.get("color") or "#58a6ff"),
                   description=str(data.get("description") or ""))
    db.add(row)
    db.commit()
    db.refresh(row)
    return {"id": row.id, "name": row.name, "color": row.color}

@router.get("/core/contacts")
def list_contacts(wid: int, db: Session = Depends(get_db)):
    _well(db, wid)
    return [
        {"id": c.id, "zone_id": c.zone_id, "type": c.contact_type, "depth": c.depth,
         "source": c.source, "confidence": c.confidence}
        for c in db.query(Contact).filter(Contact.well_id == wid).order_by(Contact.depth).all()
    ]

@router.post("/core/contacts", status_code=201)
def create_contact(wid: int, data: dict, db: Session = Depends(get_db)):
    _well(db, wid)
    ctype = str(data.get("contact_type") or data.get("type") or "FWL").upper()
    if ctype not in {"FWL", "OWC", "GOC"}:
        raise HTTPException(400, "contact_type must be FWL, OWC or GOC")
    raw_zone = data.get("zone_id")
    zone_id = None
    if raw_zone not in (None, ""):
        try:
            zone_id = int(raw_zone)
        except (TypeError, ValueError):
            raise HTTPException(400, "zone_id must be an integer")
        if db.query(Zone.id).filter(Zone.id == zone_id, Zone.well_id == wid).first() is None:
            raise HTTPException(404, "Zone not found")
    row = Contact(well_id=wid, zone_id=zone_id, contact_type=ctype,
                  depth=_float(data.get("depth"), "depth", True),
                  source=str(data.get("source") or ""), confidence=str(data.get("confidence") or ""))
    db.add(row)
    db.commit()
    db.refresh(row)
    return {"id": row.id, "type": row.contact_type, "depth": row.depth}

@router.delete("/core/contacts/{contact_id}", status_code=204)
def delete_contact(wid: int, contact_id: int, db: Session = Depends(get_db)):
    _well(db, wid)
    row = db.query(Contact).filter(Contact.id == contact_id, Contact.well_id == wid).first()
    if not row:
        raise HTTPException(404, "Contact not found")
    db.delete(row)
    db.commit()

@router.get("/core/flow-units")
def list_flow_units(wid: int, db: Session = Depends(get_db)):
    _well(db, wid)
    return [
        {"id": u.id, "version": u.version, "cluster_index": u.cluster_index,
         "fzi_min": u.fzi_min, "fzi_max": u.fzi_max, "stats": json.loads(u.stats_json or "{}")}
        for u in db.query(FlowUnit).filter(FlowUnit.well_id == wid).order_by(FlowUnit.version.desc(), FlowUnit.cluster_index).all()
    ]

@router.post("/core/flow-units/cluster")
def cluster_flow_units(wid: int, data: dict, db: Session = Depends(get_db)):
    _well(db, wid)
    k = max(2, min(int(data.get("k", 3) or 3), 10))
    plugs = db.query(CorePlug).filter(CorePlug.well_id == wid).all()
    values = []
    for p in plugs:
        phi = float(p.porosity) if p.porosity else None
        perm = float(p.perm_air) if p.perm_air else None
        if not phi or not perm or phi <= 0 or phi >= 1 or perm <= 0:
            continue
        fzi = 0.0314 * np.sqrt(perm / phi) / (phi / (1.0 - phi))
        if np.isfinite(fzi) and fzi > 0:
            values.append((p, fzi))
    if len(values) < k:
        raise HTTPException(400, f"need at least {k} plugs with positive porosity and perm_air")
    values.sort(key=lambda item: item[1])
    groups = [(0, len(values))]
    while len(groups) < k:
        best = None
        for gi, (a, b) in enumerate(groups):
            if b - a < 2:
                continue
            for i in range(a + 1, b):
                gap = np.log(values[i][1]) - np.log(values[i - 1][1])
                if best is None or gap > best[0]:
                    best = (gap, gi, i)
        if best is None:
            break
        _, gi, split = best
        a, b = groups[gi]
        groups[gi:gi + 1] = [(a, split), (split, b)]

    latest = db.query(FlowUnit).filter(FlowUnit.well_id == wid).order_by(FlowUnit.version.desc()).first()
    version = (latest.version + 1) if latest else 1
    created = []
    for idx, (a, b) in enumerate(groups):
        chunk = [item[1] for item in values[a:b]]
        row = FlowUnit(
            well_id=wid, version=version, cluster_index=idx,
            fzi_min=float(min(chunk)), fzi_max=float(max(chunk)),
            stats_json=json.dumps({"count": len(chunk), "mean": float(np.mean(chunk)),
                                   "median": float(np.median(chunk))}),
        )
        db.add(row)
        created.append({"cluster_index": idx, "count": len(chunk),
                        "fzi_min": row.fzi_min, "fzi_max": row.fzi_max})
    db.commit()
    return {"version": version, "k": len(groups), "clusters": created}

@router.post("/core/rock-types/classify")
def classify_rock_types(wid: int, data: dict = None, db: Session = Depends(get_db)):
    """Classify plugs with Winland R35, RQI and FZI; optionally assign rock types."""
    _well(db, wid)
    payload = data or {}
    q = db.query(CorePlug).filter(CorePlug.well_id == wid)
    dataset_id = payload.get("dataset_id")
    if dataset_id is not None:
        _dataset(db, wid, int(dataset_id))
        q = q.filter(CorePlug.dataset_id == int(dataset_id))
    plugs = q.all()
    groups: dict[str, list[tuple[CorePlug, dict]]] = {}
    results = []
    for plug in plugs:
        metrics = classify_plug(plug.porosity, plug.perm_air)
        if metrics is None:
            continue
        class_name = str(metrics["winland_class"])
        groups.setdefault(class_name, []).append((plug, metrics))
        results.append(
            {
                "plug_id": plug.id,
                "plug_name": plug.plug_name,
                "depth_md": plug.depth_md,
                **metrics,
                "rock_type": f"Winland {class_name.capitalize()}",
            }
        )
    if not results:
        raise HTTPException(400, "no plugs with positive porosity and air permeability")
    assign = bool(payload.get("assign", True))
    if assign:
        for _, members in groups.items():
            for plug, _ in members:
                _draft_guard(plug.dataset)
    classes = []
    for class_name, members in sorted(groups.items()):
        display = f"Winland {class_name.capitalize()}"
        color = class_color(class_name)
        rock = (
            db.query(RockType)
            .filter(RockType.well_id == wid, RockType.name == display)
            .first()
        )
        if rock is None:
            rock = RockType(well_id=wid, name=display, color=color, description="Winland R35 classification")
            db.add(rock)
            db.flush()
        if assign:
            for plug, _ in members:
                plug.rock_type_id = rock.id
        r35_values = [m["r35"] for _, m in members]
        fzi_values = [m["fzi"] for _, m in members]
        classes.append(
            {
                "name": display,
                "class": class_name,
                "color": color,
                "count": len(members),
                "r35_min": float(min(r35_values)),
                "r35_max": float(max(r35_values)),
                "fzi_mean": float(sum(fzi_values) / len(fzi_values)),
                "rock_type_id": rock.id,
            }
        )
    db.commit()
    return {
        "well_id": wid,
        "assigned": assign,
        "classes": classes,
        "plugs": sorted(results, key=lambda row: row["depth_md"]),
    }


def _model_params(row: SaturationHeightModel) -> dict:
    return json.loads(row.parameters_json or "{}")

@router.post("/core/saturation-height/fit")
def fit_saturation_height(wid: int, data: dict, db: Session = Depends(get_db)):
    _well(db, wid)
    model_type = normalize_model_type(data.get("model_type") or "j_function")
    if model_type not in {"j_function", "brooks_corey", "lambda", "thomeer", "skelt_harrison"}:
        raise HTTPException(400, "unsupported saturation-height model")
    rock_type_id = data.get("rock_type_id")
    contact_id_raw = data.get("contact_id")
    contact_id = None
    if contact_id_raw not in (None, ""):
        try:
            contact_id = int(contact_id_raw)
        except (TypeError, ValueError):
            raise HTTPException(400, "contact_id must be an integer")
        if db.query(Contact.id).filter(Contact.id == contact_id, Contact.well_id == wid).first() is None:
            raise HTTPException(404, "Contact not found")
    q = (
        db.query(CapillaryPressure)
        .join(CorePlug, CapillaryPressure.plug_id == CorePlug.id)
        .filter(CorePlug.well_id == wid)
    )
    if rock_type_id is not None:
        q = q.filter(CorePlug.rock_type_id == int(rock_type_id))
    rows = q.all()
    if not rows:
        raise HTTPException(400, "no capillary-pressure data for this selection")
    pc_vals, sw_vals, j_vals, sigma_cos_vals = [], [], [], []
    for row in rows:
        plug = db.query(CorePlug).filter(CorePlug.id == row.plug_id).first()
        if not plug or not plug.porosity or not plug.perm_air or plug.porosity <= 0 or plug.perm_air <= 0:
            continue
        def_sigma, def_cos = default_sigma_cos(row.test_type)
        sigma = float(row.sigma) if row.sigma is not None else def_sigma
        cos_theta = float(row.cos_theta) if row.cos_theta is not None else def_cos
        lab_sigma_cos = max(abs(sigma * cos_theta), 1e-9)
        for point in json.loads(row.points_json or "[]"):
            try:
                pc, sw = float(point[0]), float(point[1])
            except (TypeError, ValueError, IndexError):
                continue
            if pc <= 0 or sw <= 0 or sw >= 1:
                continue
            j = (pc * np.sqrt(plug.perm_air / plug.porosity)) / lab_sigma_cos
            pc_vals.append(pc)
            sw_vals.append(sw)
            j_vals.append(j)
            sigma_cos_vals.append(lab_sigma_cos)
    try:
        fitted = fit_model(model_type, np.array(pc_vals), np.array(sw_vals), np.array(j_vals))
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    params = dict(fitted["parameters"])
    if sigma_cos_vals:
        params["lab_sigma_cos"] = round(float(np.median(sigma_cos_vals)), 6)
    r2 = fitted["r2"]
    ss_res = fitted["residual"]
    latest = db.query(SaturationHeightModel).filter(SaturationHeightModel.well_id == wid).order_by(SaturationHeightModel.version.desc()).first()
    version = (latest.version + 1) if latest else 1
    payload = {"model_type": model_type, "rock_type_id": rock_type_id, "params": params, "n": fitted["n"]}
    row = SaturationHeightModel(
        well_id=wid, rock_type_id=int(rock_type_id) if rock_type_id is not None else None,
        model_type=model_type, version=version, status="draft",
        parameters_json=json.dumps(params), r2=float(r2), residual=float(ss_res),
        input_hash=hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest(),
        contact_id=contact_id, created_by="api",
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return {"id": row.id, "model_type": model_type, "version": version, "parameters": params,
            "r2": row.r2, "residual": row.residual, "points": fitted["n"]}

@router.get("/core/saturation-height/models")
def list_saturation_height_models(wid: int, db: Session = Depends(get_db)):
    _well(db, wid)
    rows = db.query(SaturationHeightModel).filter(SaturationHeightModel.well_id == wid).order_by(SaturationHeightModel.version.desc()).all()
    return [
        {"id": r.id, "model_type": r.model_type, "version": r.version, "status": r.status,
         "parameters": _model_params(r), "r2": r.r2, "residual": r.residual,
         "contact_id": r.contact_id,
         "approved_by": r.approved_by or "",
         "approved_at": r.approved_at.isoformat() if r.approved_at else ""}
        for r in rows
    ]

@router.post("/core/saturation-height/models/{model_id}/approve")
def approve_saturation_height(wid: int, model_id: int, request: Request, db: Session = Depends(get_db)):
    _well(db, wid)
    row = db.query(SaturationHeightModel).filter(
        SaturationHeightModel.id == model_id, SaturationHeightModel.well_id == wid
    ).first()
    if not row:
        raise HTTPException(404, "Saturation-height model not found")
    if row.status == "approved":
        raise HTTPException(409, "Saturation-height model is already approved")
    row.status = "approved"
    row.approved_by = request_subject(request) or "local"
    row.approved_at = utcnow()
    db.commit()
    return {
        "status": "ok",
        "id": row.id,
        "approved_by": row.approved_by,
        "approved_at": row.approved_at.isoformat() if row.approved_at else "",
    }

@router.post("/core/saturation-height/apply")
def apply_saturation_height(wid: int, data: dict, db: Session = Depends(get_db)):
    _well(db, wid)
    model = db.query(SaturationHeightModel).filter(
        SaturationHeightModel.id == data.get("model_id"), SaturationHeightModel.well_id == wid
    ).first()
    if not model:
        raise HTTPException(404, "Saturation-height model not found")
    contact = (
        db.query(Contact).filter(Contact.id == model.contact_id, Contact.well_id == wid).first()
        if model.contact_id
        else None
    )
    if contact is None:
        contact = db.query(Contact).filter(Contact.well_id == wid).order_by(Contact.depth.desc()).first()
    if contact is None:
        raise HTTPException(400, "a contact/FWL is required")
    lr = db.query(LogRun).filter(LogRun.well_id == wid).order_by(LogRun.num_points.desc()).first()
    if not lr:
        raise HTTPException(404, "No log run")
    sem = apply_run_semantics(db, lr, as_arrays=True)
    md = np.asarray(sem["depth"], dtype=np.float64)
    tvd = np.asarray(sem.get("tvd", md), dtype=np.float64)
    by_name = {}
    for meta in sem["metadata"]["aliases"]:
        arr = sem["curves"].get(meta["name"])
        if arr is not None:
            by_name[str(meta["name"]).upper()] = arr
            by_name[str(meta["raw"]).upper()] = arr
    phie = by_name.get("PHIE")
    if phie is None:
        phie = by_name.get("PHIT")
    perm = by_name.get("PERM")
    if perm is None:
        perm = by_name.get("K")
    if phie is None or perm is None:
        raise HTTPException(400, "PHIE/PHIT and PERM curves are required")
    n = min(len(md), len(tvd), len(phie), len(perm))
    md = md[:n]
    tvd = tvd[:n]
    phie, perm = np.asarray(phie[:n], dtype=float), np.asarray(perm[:n], dtype=float)
    params = _model_params(model)

    meta = sem.get("metadata", {}) or {}
    depth_unit_to = str(meta.get("depth_unit_to") or "").lower()
    unit_system = str(meta.get("unit_system") or "").lower()
    ft_scale = 3.280839895 if (unit_system == "si" or depth_unit_to in {"m", "meter", "meters", "metre", "metres"}) else 1.0

    height = np.maximum(float(contact.depth) - tvd, 0.0)
    height_ft = height * ft_scale

    fluid_raw = str(data.get("fluid_type") or "").strip().lower()
    if not fluid_raw:
        ctype = str(contact.contact_type or "").upper()
        fluid_raw = "gas_water" if "GOC" in ctype or "GAS" in ctype else "oil_water"

    if data.get("buoyancy_gradient") not in (None, ""):
        buoyancy_grad = float(data["buoyancy_gradient"])
    else:
        water_grad = float(data.get("water_gradient", 0.433) or 0.433)
        if data.get("hc_gradient") not in (None, ""):
            hc_grad = float(data["hc_gradient"])
        elif data.get("hc_density") not in (None, ""):
            hc_grad = float(data["hc_density"]) * 0.4335
        else:
            hc_grad = 0.10 if "gas" in fluid_raw else 0.346
        buoyancy_grad = water_grad - hc_grad
    if not np.isfinite(buoyancy_grad) or buoyancy_grad <= 0:
        raise HTTPException(400, "buoyancy_gradient (water_gradient - hc_gradient) must be positive")

    pc_res = height_ft * buoyancy_grad

    def_sigma, def_cos = default_sigma_cos(fluid_raw)
    if data.get("sigma_cos") not in (None, ""):
        res_sigma_cos = float(data["sigma_cos"])
    else:
        sigma_res = float(data["sigma"]) if data.get("sigma") not in (None, "") else def_sigma
        cos_res = float(data["cos_theta"]) if data.get("cos_theta") not in (None, "") else def_cos
        res_sigma_cos = sigma_res * cos_res
    if not np.isfinite(res_sigma_cos) or res_sigma_cos <= 0:
        raise HTTPException(400, "reservoir sigma_cos must be positive")

    kind = normalize_model_type(model.model_type)
    lab_sigma_cos = float(params["lab_sigma_cos"]) if params.get("lab_sigma_cos") else res_sigma_cos
    pc_eval = pc_res if kind == "j_function" else (pc_res * (lab_sigma_cos / res_sigma_cos))
    with np.errstate(divide="ignore", invalid="ignore"):
        j = (pc_res * np.sqrt(np.clip(perm, 1e-12, None) / np.clip(phie, 1e-6, 1.0))) / res_sigma_cos
        sw = apply_model(kind, params, pc_eval, j)
        sw = np.where(height_ft <= 0.0, 1.0, sw)
    return {
        "model_id": model.id, "contact_id": contact.id, "contact_depth": contact.depth,
        "depth": [round(float(v), 4) for v in md],
        "tvd": [round(float(v), 4) for v in tvd],
        "height": [round(float(v), 4) for v in height],
        "buoyancy_gradient": round(float(buoyancy_grad), 6),
        "sigma_cos": round(float(res_sigma_cos), 6),
        "sw": [None if not np.isfinite(v) else round(float(v), 6) for v in sw],
        "params": params,
    }
