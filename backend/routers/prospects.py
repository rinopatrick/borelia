"""Prospect volumetrics and risking."""

from __future__ import annotations

import csv
import io
import json

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from sqlalchemy.orm import Session

try:
    from acl import require_project_access
    from database import get_db
    from http_utils import csv_safe_cell, sanitize_filename
    from models import Project, Prospect, ProspectPortfolio, SeismicLine, SeismicSurface
    from portfolio import build_portfolio
    from volumetrics import calculate_prospect
    from cell_maps import cell_posterior_maps
    from allocation import allocate_production
except ImportError:
    from backend.acl import require_project_access
    from backend.database import get_db
    from backend.http_utils import csv_safe_cell, sanitize_filename
    from backend.models import Project, Prospect, ProspectPortfolio, SeismicLine, SeismicSurface
    from backend.portfolio import build_portfolio
    from backend.volumetrics import calculate_prospect
    from backend.cell_maps import cell_posterior_maps
    from backend.allocation import allocate_production

router = APIRouter(prefix="/api", tags=["prospects"])


def _serialized(row: Prospect, include_result: bool = True) -> dict:
    payload = {
        "id": row.id,
        "project_id": row.project_id,
        "line_id": row.line_id,
        "surface_id": row.surface_id,
        "base_surface_id": row.base_surface_id,
        "name": row.name,
        "fluid_type": row.fluid_type or "oil",
        "contact_depth_m": row.contact_depth_m,
        "grv_m3": row.grv_m3,
        "area_m2": row.area_m2,
        "created_at": row.created_at.isoformat() if row.created_at else "",
    }
    if include_result:
        try:
            payload["result"] = json.loads(row.result_json or "{}")
        except json.JSONDecodeError:
            payload["result"] = {}
    return payload


def _portfolio_serialized(row: ProspectPortfolio) -> dict:
    try:
        inputs = json.loads(row.inputs_json or "{}")
    except json.JSONDecodeError:
        inputs = {}
    try:
        result = json.loads(row.result_json or "{}")
    except json.JSONDecodeError:
        result = {}
    return {
        "id": row.id,
        "project_id": row.project_id,
        "name": row.name,
        "inputs": inputs,
        "result": result,
        "created_at": row.created_at.isoformat() if row.created_at else "",
    }


@router.post("/projects/{pid}/prospect-portfolios", status_code=201)
def create_prospect_portfolio(pid: int, data: dict, request: Request, db: Session = Depends(get_db)):
    if not db.query(Project.id).filter(Project.id == pid).first():
        raise HTTPException(404, "Project not found")
    require_project_access(db, request, pid, write=True)
    name = str(data.get("name") or "").strip()
    if not name:
        raise HTTPException(400, "name is required")
    query = db.query(Prospect).filter(Prospect.project_id == pid)
    ids = data.get("prospect_ids")
    if ids:
        try:
            query = query.filter(Prospect.id.in_([int(value) for value in ids]))
        except (TypeError, ValueError):
            raise HTTPException(400, "prospect_ids must be integers")
    rows = query.order_by(Prospect.id.asc()).all()
    if not rows:
        raise HTTPException(400, "no prospects selected")
    payloads = []
    for row in rows:
        try:
            result = json.loads(row.result_json or "{}")
        except json.JSONDecodeError:
            result = {}
        payloads.append({
            "id": row.id,
            "name": row.name,
            "fluid_type": row.fluid_type or "oil",
            "result": result,
        })
    try:
        result = build_portfolio(
            payloads,
            price_per_boe=data.get("price_per_boe", 60.0),
            opex_per_boe=data.get("opex_per_boe", 10.0),
            capex=data.get("capex", 0.0),
            dry_hole_cost=data.get("dry_hole_cost", 0.0),
            correlation=data.get("correlation", 0.0),
            risk_correlation=data.get("risk_correlation", 0.0),
            correlation_matrix=data.get("correlation_matrix"),
            risk_correlation_matrix=data.get("risk_correlation_matrix"),
            capex_timing=data.get("capex_timing", "success"),
            iterations=data.get("iterations", 2000),
            seed=data.get("seed"),
        )
    except (TypeError, ValueError) as exc:
        raise HTTPException(400, str(exc))
    item = ProspectPortfolio(
        project_id=pid,
        name=name,
        inputs_json=json.dumps(result["inputs"]),
        result_json=json.dumps(result),
    )
    db.add(item)
    db.commit()
    db.refresh(item)
    return _portfolio_serialized(item)


@router.get("/projects/{pid}/prospect-portfolios")
def list_prospect_portfolios(pid: int, request: Request, db: Session = Depends(get_db)):
    if not db.query(Project.id).filter(Project.id == pid).first():
        raise HTTPException(404, "Project not found")
    require_project_access(db, request, pid)
    rows = (
        db.query(ProspectPortfolio)
        .filter(ProspectPortfolio.project_id == pid)
        .order_by(ProspectPortfolio.id.desc())
        .all()
    )
    return [_portfolio_serialized(row) for row in rows]


@router.get("/projects/{pid}/prospect-portfolios/{portfolio_id}")
def get_prospect_portfolio(pid: int, portfolio_id: int, request: Request, db: Session = Depends(get_db)):
    if not db.query(Project.id).filter(Project.id == pid).first():
        raise HTTPException(404, "Project not found")
    require_project_access(db, request, pid)
    item = (
        db.query(ProspectPortfolio)
        .filter(ProspectPortfolio.id == portfolio_id, ProspectPortfolio.project_id == pid)
        .first()
    )
    if not item:
        raise HTTPException(404, "Portfolio not found")
    return _portfolio_serialized(item)


@router.get("/projects/{pid}/prospect-portfolios/{portfolio_id}/export.csv")
def export_prospect_portfolio(pid: int, portfolio_id: int, request: Request, db: Session = Depends(get_db)):
    if not db.query(Project.id).filter(Project.id == pid).first():
        raise HTTPException(404, "Project not found")
    require_project_access(db, request, pid)
    item = (
        db.query(ProspectPortfolio)
        .filter(ProspectPortfolio.id == portfolio_id, ProspectPortfolio.project_id == pid)
        .first()
    )
    if not item:
        raise HTTPException(404, "Portfolio not found")
    payload = _portfolio_serialized(item)
    out = io.StringIO()
    writer = csv.writer(out)
    cols = ("rank", "name", "fluid_type", "chance", "boe_p90", "boe_p50", "boe_p10", "net_revenue", "emv")
    writer.writerow(cols)
    for prospect in payload["result"].get("prospects", []):
        writer.writerow([csv_safe_cell(prospect.get(key, "")) for key in cols])
    fname = sanitize_filename(f"portfolio_{item.id}.csv")
    return Response(
        out.getvalue(),
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{fname}"'},
    )


@router.delete("/projects/{pid}/prospect-portfolios/{portfolio_id}", status_code=204)
def delete_prospect_portfolio(pid: int, portfolio_id: int, request: Request, db: Session = Depends(get_db)):
    if not db.query(Project.id).filter(Project.id == pid).first():
        raise HTTPException(404, "Project not found")
    require_project_access(db, request, pid, write=True)
    item = (
        db.query(ProspectPortfolio)
        .filter(ProspectPortfolio.id == portfolio_id, ProspectPortfolio.project_id == pid)
        .first()
    )
    if not item:
        raise HTTPException(404, "Portfolio not found")
    db.delete(item)
    db.commit()


@router.get("/projects/{pid}/prospects")
def list_prospects(pid: int, request: Request, db: Session = Depends(get_db)):
    if not db.query(Project.id).filter(Project.id == pid).first():
        raise HTTPException(404, "Project not found")
    require_project_access(db, request, pid)
    rows = (
        db.query(Prospect)
        .filter(Prospect.project_id == pid)
        .order_by(Prospect.id.desc())
        .all()
    )
    return [_serialized(row, include_result=False) for row in rows]


@router.post("/projects/{pid}/prospects", status_code=201)
def create_prospect(pid: int, data: dict, request: Request, db: Session = Depends(get_db)):
    if not db.query(Project.id).filter(Project.id == pid).first():
        raise HTTPException(404, "Project not found")
    require_project_access(db, request, pid, write=True)
    name = str(data.get("name") or "").strip()
    if not name:
        raise HTTPException(400, "name is required")
    try:
        surface_id = int(data.get("surface_id"))
    except (TypeError, ValueError):
        raise HTTPException(400, "surface_id is required")
    surface = (
        db.query(SeismicSurface)
        .join(SeismicLine, SeismicLine.id == SeismicSurface.line_id)
        .filter(SeismicSurface.id == surface_id, SeismicLine.project_id == pid)
        .first()
    )
    if not surface:
        raise HTTPException(404, "Surface not found in this project")
    if not surface.velocity_model_id or not surface.depth_grid_json or surface.depth_grid_json == "[]":
        raise HTTPException(400, "surface must be depth-converted first")
    if not surface.inline_spacing_m or not surface.crossline_spacing_m:
        raise HTTPException(400, "surface needs inline/crossline spacing")
    base_surface = None
    if data.get("base_surface_id") is not None:
        try:
            base_id = int(data["base_surface_id"])
        except (TypeError, ValueError):
            raise HTTPException(400, "base_surface_id must be an integer")
        base_surface = (
            db.query(SeismicSurface)
            .filter(SeismicSurface.id == base_id, SeismicSurface.line_id == surface.line_id)
            .first()
        )
        if not base_surface:
            raise HTTPException(404, "Base surface not found on this line")
        if not base_surface.depth_grid_json or base_surface.depth_grid_json == "[]":
            raise HTTPException(400, "base surface must be depth-converted first")
    try:
        contact = float(data.get("contact_depth_m"))
    except (TypeError, ValueError):
        raise HTTPException(400, "contact_depth_m is required")
    try:
        result = calculate_prospect(
            depth_grid=json.loads(surface.depth_grid_json),
            contact_depth_m=contact,
            inline_spacing_m=surface.inline_spacing_m,
            crossline_spacing_m=surface.crossline_spacing_m,
            inlines=json.loads(surface.inlines_json or "[]"),
            crosslines=json.loads(surface.crosslines_json or "[]"),
            base_depth_grid=json.loads(base_surface.depth_grid_json) if base_surface else None,
            porosity=data.get("porosity", 0.2),
            water_saturation=data.get("water_saturation", 0.3),
            recovery_factor=data.get("recovery_factor", 0.35),
            net_to_gross=data.get("net_to_gross", 1.0),
            bo=data.get("bo", 1.2),
            risk=data.get("risk", 1.0),
            risks=data.get("risks"),
            iterations=data.get("iterations", 1000),
            seed=data.get("seed"),
            fluid_type=data.get("fluid_type", "oil"),
            bg=data.get("bg", 0.005),
            condensate_yield=data.get("condensate_yield", 30.0),
        )
    except (TypeError, ValueError, json.JSONDecodeError) as exc:
        raise HTTPException(400, str(exc))
    item = Prospect(
        project_id=pid,
        line_id=surface.line_id,
        surface_id=surface.id,
        base_surface_id=base_surface.id if base_surface else None,
        name=name,
        fluid_type=result["fluid_type"],
        contact_depth_m=contact,
        grv_m3=result["grv"]["grv_m3"],
        area_m2=result["grv"]["area_m2"],
        result_json=json.dumps(result),
    )
    db.add(item)
    db.commit()
    db.refresh(item)
    return _serialized(item)


@router.get("/projects/{pid}/prospects/{prospect_id}")
def get_prospect(pid: int, prospect_id: int, request: Request, db: Session = Depends(get_db)):
    if not db.query(Project.id).filter(Project.id == pid).first():
        raise HTTPException(404, "Project not found")
    require_project_access(db, request, pid)
    item = (
        db.query(Prospect)
        .filter(Prospect.id == prospect_id, Prospect.project_id == pid)
        .first()
    )
    if not item:
        raise HTTPException(404, "Prospect not found")
    return _serialized(item)


@router.delete("/projects/{pid}/prospects/{prospect_id}", status_code=204)
def delete_prospect(pid: int, prospect_id: int, request: Request, db: Session = Depends(get_db)):
    if not db.query(Project.id).filter(Project.id == pid).first():
        raise HTTPException(404, "Project not found")
    require_project_access(db, request, pid, write=True)
    item = (
        db.query(Prospect)
        .filter(Prospect.id == prospect_id, Prospect.project_id == pid)
        .first()
    )
    if not item:
        raise HTTPException(404, "Prospect not found")
    db.delete(item)
    db.commit()
    return Response(status_code=204)

@router.post("/projects/{pid}/prospect-maps", status_code=200)
def prospect_maps(pid: int, data: dict, request: Request, db: Session = Depends(get_db)):
    """Per-cell P10/P50/P90 hydrocarbon column + probability for a surface."""
    if not db.query(Project.id).filter(Project.id == pid).first():
        raise HTTPException(404, "Project not found")
    require_project_access(db, request, pid)
    try:
        surface_id = int(data.get("surface_id"))
    except (TypeError, ValueError):
        raise HTTPException(400, "surface_id is required")
    surface = (
        db.query(SeismicSurface)
        .join(SeismicLine, SeismicLine.id == SeismicSurface.line_id)
        .filter(SeismicSurface.id == surface_id, SeismicLine.project_id == pid)
        .first()
    )
    if not surface:
        raise HTTPException(404, "Surface not found in this project")
    if not surface.depth_grid_json or surface.depth_grid_json == "[]":
        raise HTTPException(400, "surface must be depth-converted first")
    if not surface.inline_spacing_m or not surface.crossline_spacing_m:
        raise HTTPException(400, "surface needs inline/crossline spacing")
    base_surface = None
    if data.get("base_surface_id") is not None:
        try:
            base_id = int(data["base_surface_id"])
        except (TypeError, ValueError):
            raise HTTPException(400, "base_surface_id must be an integer")
        base_surface = (
            db.query(SeismicSurface)
            .filter(SeismicSurface.id == base_id, SeismicSurface.line_id == surface.line_id)
            .first()
        )
        if not base_surface:
            raise HTTPException(404, "Base surface not found on this line")
        if not base_surface.depth_grid_json or base_surface.depth_grid_json == "[]":
            raise HTTPException(400, "base surface must be depth-converted first")
    try:
        contact = float(data.get("contact_depth_m"))
    except (TypeError, ValueError):
        raise HTTPException(400, "contact_depth_m is required")
    iterations = data.get("iterations", 1000)
    try:
        iterations = int(iterations)
    except (TypeError, ValueError):
        raise HTTPException(400, "iterations must be an integer")
    seed = data.get("seed")
    if seed is not None:
        try:
            seed = int(seed)
        except (TypeError, ValueError):
            raise HTTPException(400, "seed must be an integer")
    correlation = str(data.get("correlation", "none") or "none").lower()
    if correlation not in ("none", "lateral"):
        raise HTTPException(400, "correlation must be 'none' or 'lateral'")
    correlation_range = data.get("correlation_range_cells", 8.0)
    try:
        correlation_range = float(correlation_range)
    except (TypeError, ValueError):
        raise HTTPException(400, "correlation_range_cells must be a number")
    try:
        maps = cell_posterior_maps(
            depth_grid=json.loads(surface.depth_grid_json),
            contact_depth_m=contact,
            inline_spacing_m=surface.inline_spacing_m,
            crossline_spacing_m=surface.crossline_spacing_m,
            porosity=data.get("porosity", 0.2),
            water_saturation=data.get("water_saturation", 0.3),
            net_to_gross=data.get("net_to_gross", 1.0),
            base_depth_grid=json.loads(base_surface.depth_grid_json) if base_surface else None,
            iterations=iterations,
            seed=seed,
            correlation=correlation,
            correlation_range_cells=correlation_range,
        )
    except (TypeError, ValueError, json.JSONDecodeError) as exc:
        raise HTTPException(400, str(exc))
    return {
        "surface_id": surface.id,
        "base_surface_id": base_surface.id if base_surface else None,
        "inlines": json.loads(surface.inlines_json or "[]"),
        "crosslines": json.loads(surface.crosslines_json or "[]"),
        **maps,
    }

@router.post("/projects/{pid}/production-allocation", status_code=200)
def production_allocation(pid: int, data: dict, request: Request, db: Session = Depends(get_db)):
    """Split a total rate across compartments by kh transmissibility."""
    if not db.query(Project.id).filter(Project.id == pid).first():
        raise HTTPException(404, "Project not found")
    require_project_access(db, request, pid)
    try:
        total = float(data.get("total_rate_bpd"))
    except (TypeError, ValueError):
        raise HTTPException(400, "total_rate_bpd is required")
    seed = data.get("seed")
    if seed is not None:
        try:
            seed = int(seed)
        except (TypeError, ValueError):
            raise HTTPException(400, "seed must be an integer")

    perm_raw = data.get("permeability_md")
    if perm_raw is not None:
        try:
            perm_default = float(perm_raw)
        except (TypeError, ValueError):
            raise HTTPException(400, "permeability_md must be a finite non-negative number")
        if not perm_default >= 0 or perm_default == float("inf"):
            raise HTTPException(400, "permeability_md must be a finite non-negative number")
    else:
        perm_default = 1.0

    compartments = data.get("compartments")
    surface_id = data.get("surface_id")
    if surface_id is not None:
        try:
            surface_id = int(surface_id)
        except (TypeError, ValueError):
            raise HTTPException(400, "surface_id must be an integer")
        surface = (
            db.query(SeismicSurface)
            .join(SeismicLine, SeismicLine.id == SeismicSurface.line_id)
            .filter(SeismicSurface.id == surface_id, SeismicLine.project_id == pid)
            .first()
        )
        if not surface:
            raise HTTPException(404, "Surface not found in this project")
        try:
            stored = json.loads(surface.compartments_json or "[]")
        except (TypeError, ValueError):
            stored = []
        stored_list = stored.get("compartments") if isinstance(stored, dict) else stored
        if not isinstance(stored_list, list) or not stored_list:
            raise HTTPException(400, "surface has no compartments; build them first")

        by_key = {str(sc["key"]): sc for sc in stored_list if isinstance(sc, dict) and sc.get("key") is not None}
        by_id = {str(sc["id"]): sc for sc in stored_list if isinstance(sc, dict) and sc.get("id") is not None}

        def _merge_surface_comp(sc: dict, ov: dict | None = None) -> dict:
            ov = ov or {}
            if ov.get("kh_md_m") is not None:
                kh_val = ov["kh_md_m"]
            elif sc.get("kh_md_m") is not None and ov.get("permeability_md") is None:
                kh_val = sc["kh_md_m"]
            else:
                k_src = (
                    ov["permeability_md"]
                    if ov.get("permeability_md") is not None
                    else (sc["permeability_md"] if sc.get("permeability_md") is not None else perm_default)
                )
                k_val = float(k_src)
                if not k_val >= 0 or k_val == float("inf"):
                    raise ValueError("permeability_md must be non-negative finite")
                h_src = sc.get("mean_column_m") if sc.get("mean_column_m") is not None else sc.get("grv_m3")
                h_val = float(h_src) if h_src is not None else 0.0
                kh_val = k_val * h_val
            merged = {
                "id": sc.get("id") if sc.get("id") is not None else ov.get("id"),
                "key": sc.get("key") if sc.get("key") is not None else ov.get("key"),
                "grv_m3": sc.get("grv_m3") if sc.get("grv_m3") is not None else ov.get("grv_m3"),
                "mean_column_m": sc.get("mean_column_m"),
                "kh_md_m": kh_val,
            }
            return merged

        try:
            if compartments is None:
                resolved = [_merge_surface_comp(sc) for sc in stored_list if isinstance(sc, dict)]
            else:
                if not isinstance(compartments, list) or not compartments:
                    raise HTTPException(400, "compartments must be a non-empty list")
                resolved = []
                for ov in compartments:
                    if not isinstance(ov, dict):
                        raise HTTPException(400, "each compartment must be an object")
                    match = None
                    if ov.get("key") is not None:
                        match = by_key.get(str(ov["key"]))
                    if match is None and ov.get("id") is not None:
                        match = by_id.get(str(ov["id"]))
                    if match is None:
                        ident = ov.get("key", ov.get("id"))
                        raise HTTPException(400, f"Compartment {ident!r} not found on surface {surface.id}")
                    resolved.append(_merge_surface_comp(match, ov))
            result = allocate_production(total, resolved, seed=seed)
        except (TypeError, ValueError) as exc:
            raise HTTPException(400, str(exc))
        result["surface_id"] = surface.id
        return result

    if not isinstance(compartments, list) or not compartments:
        raise HTTPException(400, "compartments must be a non-empty list")
    try:
        result = allocate_production(total, compartments, seed=seed)
    except (TypeError, ValueError) as exc:
        raise HTTPException(400, str(exc))
    return result
