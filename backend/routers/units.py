"""Unit Normalization + Alias Resolution router for Borelia."""
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session
import numpy as np
import math
import json

try:
    from database import get_db
    from models import CurveAlias, CurveData, LogRun, Well
    from semantics import _TARGET_UNITS, _UNIT_DEFS, convert_array, curve_family, normalize_unit
    from timeutils import utcnow
except ImportError:
    from backend.database import get_db
    from backend.models import CurveAlias, CurveData, LogRun, Well
    from backend.semantics import _TARGET_UNITS, _UNIT_DEFS, convert_array, curve_family, normalize_unit
    from backend.timeutils import utcnow

router = APIRouter(prefix="/api", tags=["units"])


# ── Conversion Rules ──────────────────────────────────────────
UNIT_CONVERSIONS = {
    "resistivity": {
        "from": "ohm.m", "to": "ohm-ft", "factor": 3.28084,
        "mnemonics": ["RT", "RILD", "RILM", "RMED", "RXO", "RES", "AHT90", "AT90", "RLA1"],
    },
    "resistivity_inv": {
        "from": "ohm-ft", "to": "ohm.m", "factor": 1/3.28084,
        "mnemonics": [],
    },
    "sonic": {
        "from": "us/ft", "to": "us/m", "factor": 3.28084,
        "mnemonics": ["DT", "DTC", "AC", "SONIC", "DTS"],
    },
    "sonic_inv": {
        "from": "us/m", "to": "us/ft", "factor": 1/3.28084,
        "mnemonics": [],
    },
    "density": {
        "from": "g/cc", "to": "kg/m3", "factor": 1000,
        "mnemonics": ["RHOB", "ZDEN", "DEN", "BULK", "RHOZ"],
    },
    "density_inv": {
        "from": "kg/m3", "to": "g/cc", "factor": 0.001,
        "mnemonics": [],
    },
    "depth_ft_to_m": {
        "from": "ft", "to": "m", "factor": 0.3048,
        "mnemonics": ["DEPT", "DEPTH"],
    },
    "depth_m_to_ft": {
        "from": "m", "to": "ft", "factor": 1/0.3048,
        "mnemonics": [],
    },
    "porosity_pct": {
        "from": "v/v", "to": "%", "factor": 100,
        "mnemonics": ["PHIE", "PHID", "PHIN", "PHI_E", "NPHI", "NPOR"],
    },
    "porosity_frac": {
        "from": "%", "to": "v/v", "factor": 0.01,
        "mnemonics": [],
    },
}

# ── Canonical Alias Map ───────────────────────────────────────
CANONICAL_ALIASES = {
    "GR": ["GAMMA", "GR_API", "HCGR", "CGR", "SGR", "GRC", "GR1", "GR2"],
    "RT": ["RILD", "RILM", "RMED", "RES", "AHT90", "AT90", "RLA1", "RT_HRLT"],
    "RHOB": ["ZDEN", "DEN", "BULK", "RHOZ", "RHOB_CAL"],
    "NPHI": ["NPOR", "NEUTRON", "TNPH", "NPHI_LIM"],
    "DT": ["DTC", "AC", "SONIC", "DTS", "DTCO", "DTSM"],
    "CALI": ["CAL", "C1", "C2", "HCAL", "LCAL"],
    "SP": ["SPONT", "SSP"],
    "PEF": ["PE", "PEFZ"],
}


def _sanitize(v):
    if v is None:
        return None
    if isinstance(v, (np.floating, float)):
        fv = float(v)
        return None if (math.isnan(fv) or math.isinf(fv)) else fv
    if isinstance(v, (np.integer, int)):
        return int(v)
    return v


@router.get("/unit-conversions")
def list_unit_conversions():
    """Return all available conversion rules."""
    rules = []
    for key, conv in UNIT_CONVERSIONS.items():
        if key.endswith("_inv"):
            continue
        rules.append({
            "id": key,
            "from_unit": conv["from"],
            "to_unit": conv["to"],
            "factor": conv["factor"],
            "mnemonics": conv["mnemonics"],
        })
    return {"conversions": rules, "canonical_aliases": CANONICAL_ALIASES}


def _canonical_name(mn: str) -> str:
    mn_upper = (mn or "").strip().upper()
    for canon, aliases in CANONICAL_ALIASES.items():
        if mn_upper == canon or mn_upper in aliases:
            return canon
    return mn_upper


def _load_run_curves(db: Session, lr: LogRun) -> tuple[list[CurveData], list[dict]]:
    rows = db.query(CurveData).filter(CurveData.log_run_id == lr.id).order_by(CurveData.id.asc()).all()
    if rows:
        meta = [{"mnemonic": c.mnemonic or "", "unit": c.unit or "", "description": c.description or ""} for c in rows]
        return rows, meta
    try:
        meta = json.loads(lr.curves_json) if lr.curves_json else []
    except json.JSONDecodeError:
        meta = []
    return [], meta if isinstance(meta, list) else []


def _conversion_factor(src_norm: str, dst_norm: str) -> float | None:
    if src_norm == dst_norm:
        return 1.0
    for units_map in _UNIT_DEFS.values():
        if src_norm in units_map and dst_norm in units_map:
            return units_map[src_norm] / units_map[dst_norm]
    return None


@router.get("/wells/{wid}/unit-map")
def get_unit_map(wid: int, db: Session = Depends(get_db)):
    """Return current unit mapping per curve for the latest log run."""
    lr = db.query(LogRun).filter(LogRun.well_id == wid).order_by(LogRun.id.desc()).first()
    if not lr:
        raise HTTPException(404, "No log run found")

    _, curves = _load_run_curves(db, lr)
    unit_map = []
    for c in curves:
        mn = c.get("mnemonic", "")
        unit = c.get("unit", "")
        canonical = _canonical_name(mn)
        family = curve_family(mn) or curve_family(canonical)
        category = family or "unknown"
        possible_conversions = []
        src_norm = normalize_unit(unit)
        if family and family in _UNIT_DEFS:
            for u in _UNIT_DEFS[family]:
                if u != src_norm:
                    factor = _conversion_factor(src_norm, u) if src_norm in _UNIT_DEFS[family] else None
                    possible_conversions.append({"to_unit": u, "factor": factor})
        else:
            for key, conv in UNIT_CONVERSIONS.items():
                if key.endswith("_inv"):
                    continue
                if mn.upper() in conv["mnemonics"] or any(mn.upper().startswith(alias) for alias in conv["mnemonics"]):
                    if category == "unknown":
                        category = key
                    possible_conversions.append({
                        "to_unit": conv["to"],
                        "factor": conv["factor"],
                    })

        unit_map.append({
            "mnemonic": mn,
            "unit": unit,
            "canonical": canonical,
            "category": category,
            "possible_conversions": possible_conversions,
        })

    return {"well_id": wid, "log_run_id": lr.id, "curves": unit_map}


@router.post("/wells/{wid}/normalize-units")
def normalize_units(wid: int, data: dict, db: Session = Depends(get_db)):
    """Auto-detect and normalize curve units to standard SI/field conventions."""
    well = db.query(Well).filter(Well.id == wid).first()
    if not well:
        raise HTTPException(404, "Well not found")
    lr = db.query(LogRun).filter(LogRun.well_id == wid).order_by(LogRun.id.desc()).first()
    if not lr:
        raise HTTPException(404, "No log run found")

    target_system = str((data or {}).get("target") or "field").strip().lower()
    if target_system not in _TARGET_UNITS:
        raise HTTPException(400, "target must be 'field' or 'si'")
    apply_changes = bool((data or {}).get("apply", False))

    curve_rows, curve_meta = _load_run_curves(db, lr)
    pairs: list[tuple[CurveData | None, dict]] = (
        [(cd, {"mnemonic": cd.mnemonic or "", "unit": cd.unit or "", "description": cd.description or ""}) for cd in curve_rows]
        if curve_rows
        else [(None, m) for m in curve_meta]
    )

    conversion_log = []
    any_modified = False
    for cd, c in pairs:
        mn = c.get("mnemonic", "")
        unit = (cd.unit if cd is not None else c.get("unit", "")) or ""
        canonical = _canonical_name(mn)
        family = curve_family(mn) or curve_family(canonical)
        if not family:
            continue
        target_unit = _TARGET_UNITS[target_system].get(family)
        if not target_unit:
            continue
        src = normalize_unit(unit)
        dst = normalize_unit(target_unit)
        if not src:
            conversion_log.append({
                "mnemonic": mn,
                "detected_unit": "(empty)",
                "action": "skipped — unit unknown, cannot auto-convert",
            })
            continue
        if src == dst:
            continue

        factor = _conversion_factor(src, dst)
        if apply_changes and cd is not None and cd.data_binary:
            arr = np.frombuffer(cd.data_binary, dtype=np.float64).copy()
            converted, warn = convert_array(arr, src, dst)
            if warn:
                conversion_log.append({
                    "mnemonic": mn,
                    "from_unit": src,
                    "to_unit": dst,
                    "factor": factor,
                    "action": f"skipped — {warn}",
                })
                continue
            cd.data_binary = np.asarray(converted, dtype=np.float64).tobytes()
            cd.unit = target_unit
            finite = converted[np.isfinite(converted)]
            cd.min_value = float(np.min(finite)) if finite.size else None
            cd.max_value = float(np.max(finite)) if finite.size else None
            c["unit"] = target_unit
            if family == "length" and mn.strip().upper() in {"DEPT", "DEPTH", "MD"}:
                well.depth_unit = target_unit.upper()
                if factor is not None:
                    if lr.start_depth is not None:
                        lr.start_depth = float(lr.start_depth) * factor
                    if lr.stop_depth is not None:
                        lr.stop_depth = float(lr.stop_depth) * factor
                    if lr.step is not None:
                        lr.step = float(lr.step) * factor
            any_modified = True
            conversion_log.append({
                "mnemonic": mn,
                "from_unit": src,
                "to_unit": dst,
                "factor": factor,
                "action": "converted",
            })
        else:
            conversion_log.append({
                "mnemonic": mn,
                "from_unit": src,
                "to_unit": dst,
                "factor": factor,
                "action": "conversion available",
            })

    if any_modified:
        if curve_rows:
            lr.curves_json = json.dumps([
                {"mnemonic": r.mnemonic, "unit": r.unit or "", "description": r.description or ""}
                for r in curve_rows
            ])
        lr.updated_at = utcnow()
        db.commit()

    return {
        "well_id": wid,
        "log_run_id": lr.id,
        "target_system": target_system,
        "applied": bool(apply_changes and any_modified),
        "conversions": conversion_log,
        "note": "Unit normalization applied." if any_modified else "Unit normalization metadata returned. Pass apply=true to convert stored curves.",
    }


@router.post("/wells/{wid}/resolve-aliases")
def resolve_aliases(wid: int, data: dict, db: Session = Depends(get_db)):
    """Resolve vendor mnemonics to canonical names."""
    lr = db.query(LogRun).filter(LogRun.well_id == wid).order_by(LogRun.id.desc()).first()
    if not lr:
        raise HTTPException(404, "No log run found")

    curves = json.loads(lr.curves_json) if lr.curves_json else []
    auto = data.get("auto", True)  # auto-save aliases

    resolved = []
    alias_map = {}
    for c in curves:
        mn = c.get("mnemonic", "")
        mn_upper = mn.upper()
        canonical = mn_upper
        for canon, aliases in CANONICAL_ALIASES.items():
            if mn_upper == canon or mn_upper in [a.upper() for a in aliases]:
                canonical = canon
                break
        resolved.append({
            "original": mn,
            "canonical": canonical,
            "is_alias": canonical != mn_upper,
        })
        if canonical != mn_upper:
            alias_map[mn] = canonical

    if auto and alias_map:
        # Save to CurveAlias table
        for orig, canon in alias_map.items():
            existing = db.query(CurveAlias).filter(
                CurveAlias.well_id == wid,
                CurveAlias.original_mnemonic == orig,
            ).first()
            if not existing:
                db.add(CurveAlias(
                    well_id=wid,
                    original_mnemonic=orig,
                    alias_mnemonic=canon,
                ))
        db.commit()

    return {
        "well_id": wid,
        "resolved": resolved,
        "alias_count": len(alias_map),
        "auto_saved": auto,
    }
