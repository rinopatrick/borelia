"""Zonation + Net Pay Report router for Borelia."""
from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session
import numpy as np
import io
import csv
import math
from xml.sax.saxutils import escape as _xml_escape

try:
    from timeutils import utcnow
except ImportError:
    from backend.timeutils import utcnow

try:
    from database import get_db
    from http_utils import csv_safe_cell, sanitize_filename
    from models import Well, LogRun, CurveData, FormationTop, Zone, PetroParams
    from petro_deterministic import porosity_blend as _porosity_blend
    from semantics import convert_array, normalize_unit
    from saturation import saturation as _saturation
except ImportError:
    from backend.database import get_db
    from backend.http_utils import csv_safe_cell, sanitize_filename
    from backend.models import Well, LogRun, CurveData, FormationTop, Zone, PetroParams
    from backend.petro_deterministic import porosity_blend as _porosity_blend
    from backend.semantics import convert_array, normalize_unit
    from backend.saturation import saturation as _saturation

router = APIRouter(prefix="/api/wells/{wid}", tags=["zonation"])


def _get_latest_run(wid: int, db: Session):
    return db.query(LogRun).filter(LogRun.well_id == wid).order_by(LogRun.id.desc()).first()


def _extract_curve(db, lr_id, mnemonics):
    """Try mnemonics in order, return (array, mnemonic) or (None, None)."""
    if isinstance(mnemonics, str):
        mnemonics = [mnemonics]
    for mn in mnemonics:
        cd = db.query(CurveData).filter(
            CurveData.log_run_id == lr_id, CurveData.mnemonic == mn
        ).first()
        if cd and cd.data_binary:
            arr = np.frombuffer(cd.data_binary, dtype=np.float64).copy()
            if len(arr) > 0:
                return arr, mn
    return None, None


def _sanitize(v):
    """Convert numpy/NaN to JSON-safe value."""
    if v is None:
        return None
    if isinstance(v, (np.floating, float)):
        fv = float(v)
        return None if (math.isnan(fv) or math.isinf(fv)) else fv
    if isinstance(v, (np.integer, int)):
        return int(v)
    return v


def _find_pay_intervals(pay_mask, depth, gap_merge_ft=2.0):
    """Find contiguous True runs in pay_mask, merge within gap tolerance."""
    if len(pay_mask) == 0:
        return []
    intervals = []
    in_zone = False
    start_idx = 0
    for i, val in enumerate(pay_mask):
        if val and not in_zone:
            in_zone = True
            start_idx = i
        elif not val and in_zone:
            in_zone = False
            intervals.append((start_idx, i - 1))
    if in_zone:
        intervals.append((start_idx, len(pay_mask) - 1))

    # Merge intervals within gap_merge_ft
    if not intervals or gap_merge_ft <= 0:
        return intervals
    merged = [intervals[0]]
    for s, e in intervals[1:]:
        prev_s, prev_e = merged[-1]
        gap = abs(depth[s] - depth[prev_e])
        if gap <= gap_merge_ft:
            merged[-1] = (prev_s, e)
        else:
            merged.append((s, e))
    return merged


def _compute_zone_stats(
    intervals,
    depth,
    vsh,
    phie,
    sw,
    step,
    pay_mask=None,
    vsh_max: float = 0.35,
    phie_min: float = 0.10,
    sw_max: float = 0.60,
    feet_per_depth_unit: float = 1.0,
):
    """Compute per-zone statistics using cutoff-filtered net pay and NTG = net / gross <= 1.0."""
    zones = []
    for i, (s, e) in enumerate(intervals):
        top = float(depth[s])
        base = float(depth[e])
        gross = abs(base - top)
        npts = e - s + 1

        vsh_slice = vsh[s:e+1] if vsh is not None else None
        phie_slice = phie[s:e+1] if phie is not None else None
        sw_slice = sw[s:e+1] if sw is not None else None

        if pay_mask is not None:
            pay_slice = np.asarray(pay_mask[s:e+1], dtype=bool)
            pay_in_zone = int(np.sum(pay_slice))
            net_pay = min(pay_in_zone * step, gross) if gross > 0 else 0.0
        elif vsh_slice is not None and phie_slice is not None and sw_slice is not None:
            valid_mask = (
                ~np.isnan(vsh_slice)
                & ~np.isnan(phie_slice)
                & ~np.isnan(sw_slice)
                & (vsh_slice < vsh_max)
                & (phie_slice > phie_min)
                & (sw_slice < sw_max)
            )
            pay_in_zone = int(np.sum(valid_mask))
            net_pay = min(pay_in_zone * step, gross) if gross > 0 else 0.0
        else:
            net_pay = gross

        ntg = min(1.0, max(0.0, net_pay / gross)) if gross > 0 else 0.0

        def _avg(arr_slice):
            if arr_slice is None:
                return None
            valid = arr_slice[~np.isnan(arr_slice)]
            return float(np.mean(valid)) if len(valid) > 0 else None

        zones.append({
            "name": f"Zone_{i+1}",
            "top_depth": _sanitize(top),
            "bottom_depth": _sanitize(base),
            "gross_ft": _sanitize(gross * feet_per_depth_unit),
            "net_pay_ft": _sanitize(net_pay * feet_per_depth_unit),
            "ntg": _sanitize(ntg),
            "avg_phie": _avg(phie_slice),
            "avg_sw": _avg(sw_slice),
            "avg_vsh": _avg(vsh_slice),
            "num_points": npts,
        })
    return zones


def _find_gr_valleys(values: np.ndarray, distance: int = 100, prominence: float = 0.0, max_count: int = 10):
    """Local minima in a smoothed GR curve, spaced at least `distance` samples apart."""
    vals = np.asarray(values, dtype=np.float64)
    if vals.size < 3:
        return []
    kernel = np.ones(21) / 21
    smooth = np.convolve(vals, kernel, mode="same")
    candidates = np.where((smooth[1:-1] <= smooth[:-2]) & (smooth[1:-1] <= smooth[2:]))[0] + 1
    candidates = candidates[np.isfinite(smooth[candidates])]
    if candidates.size == 0:
        return []

    half = max(1, int(distance) // 2)
    accepted: list[int] = []
    for idx in candidates[np.argsort(smooth[candidates])]:
        idx = int(idx)
        if any(abs(idx - other) < distance for other in accepted):
            continue
        lo = max(0, idx - half)
        hi = min(vals.size, idx + half + 1)
        local_max = np.nanmax(smooth[lo:hi])
        if np.isfinite(local_max) and local_max - smooth[idx] >= prominence:
            accepted.append(idx)
        if len(accepted) >= max_count:
            break
    return sorted(accepted)

@router.post("/auto-zone")
def auto_zone(wid: int, data: dict, db: Session = Depends(get_db)):
    """Auto-generate zones from petrophysical cutoffs."""
    lr = _get_latest_run(wid, db)
    if not lr:
        raise HTTPException(404, "No log run found for well")
    if not lr.num_points or lr.num_points < 2:
        raise HTTPException(400, "Log run has insufficient data")

    depth_cd = db.query(CurveData).filter(
        CurveData.log_run_id == lr.id,
        CurveData.mnemonic.in_(["DEPT", "DEPTH", "MD", "TVD"]),
    ).first()
    if depth_cd and depth_cd.data_binary:
        depth = np.frombuffer(depth_cd.data_binary, dtype=np.float64).copy()
    else:
        depth = np.linspace(float(lr.start_depth), float(lr.stop_depth), int(lr.num_points))
    # Bounds stay on the native depth axis for the viewer, while gap, gross
    # and net thickness explicitly promise feet. Prefer actual curve metadata.
    depth_unit = normalize_unit(depth_cd.unit if depth_cd and depth_cd.data_binary else None)
    depth_unit = depth_unit or normalize_unit(lr.well.depth_unit) or "ft"
    unit_scale, warning = convert_array(np.array([1.0]), depth_unit, "ft")
    if warning:
        raise HTTPException(400, f"Cannot express zonation thickness in feet: {warning}")
    feet_per_depth_unit = float(unit_scale[0])
    step = abs(float(depth[1] - depth[0])) if len(depth) > 1 else 1.0

    # Cutoffs from request or saved PetroParams
    vsh_max = float(data.get("vsh_max", 0.35))
    phie_min = float(data.get("phie_min", 0.10))
    sw_max = float(data.get("sw_max", 0.60))
    gap_merge_ft = float(data.get("gap_merge_ft", 2.0))

    # Extract curves with fallback chains
    vsh_arr, vsh_mn = _extract_curve(db, lr.id, ["VSH", "VCL", "VSH_GR", "VSH_LARIONOV"])
    phie_arr, phie_mn = _extract_curve(db, lr.id, ["PHIE", "PHID", "PHI_E"])
    sw_arr, sw_mn = _extract_curve(db, lr.id, ["SW", "SWE"])

    # Fallback: compute PHIE from RHOB/NPHI via shared kernel if missing
    if phie_arr is None:
        rhob_arr, _ = _extract_curve(db, lr.id, ["RHOB", "RHOZ", "ZDEN", "DEN"])
        nphi_arr, _ = _extract_curve(db, lr.id, ["NPHI", "NPHI_LS"])
        if rhob_arr is not None or nphi_arr is not None:
            ln = len(depth)
            r_in = rhob_arr[:ln] if rhob_arr is not None and len(rhob_arr) >= ln else np.full(ln, np.nan)
            n_in = nphi_arr[:ln] if nphi_arr is not None and len(nphi_arr) >= ln else np.full(ln, np.nan)
            v_in = vsh_arr[:ln] if vsh_arr is not None and len(vsh_arr) >= ln else np.zeros(ln)
            phie_arr = _porosity_blend(n_in, r_in, np.nan_to_num(v_in, nan=0.0))
            phie_mn = "PHIE_from_RHOB"

    # Fallback: compute SW via shared Archie kernel if missing
    if sw_arr is None and phie_arr is not None:
        rt_arr, _ = _extract_curve(db, lr.id, ["RT", "RILD", "RILM", "RMED", "RES"])
        if rt_arr is not None:
            params = db.query(PetroParams).filter(PetroParams.well_id == wid).first()
            a = params.a if params and params.a is not None else 1.0
            m = params.m if params and params.m is not None else 2.0
            n = params.n if params and params.n is not None else 2.0
            rw = params.rw if params and params.rw is not None else 0.1
            ln = min(len(rt_arr), len(phie_arr))
            sw_arr = _saturation("archie", rt_arr[:ln], phie_arr[:ln], 0.0, a=a, m=m, n=n, rw=rw)
            sw_mn = "SW_from_Archie"

    if vsh_arr is None:
        raise HTTPException(400, "No VSH/VCL curve found — cannot compute zones")
    if phie_arr is None:
        raise HTTPException(400, "No PHIE/PHID/RHOB curve found — cannot compute zones")
    if sw_arr is None:
        raise HTTPException(400, "No SW/RT curve found — cannot compute zones")

    # Build pay mask. Curves loaded from disk may have different lengths;
    # align them to the shortest array and the stored depth.
    n = min(len(depth), len(vsh_arr), len(phie_arr), len(sw_arr))
    depth = depth[:n]
    vsh_arr = vsh_arr[:n]
    phie_arr = phie_arr[:n]
    sw_arr = sw_arr[:n]
    pay_mask = (
        (vsh_arr < vsh_max) &
        (phie_arr > phie_min) &
        (sw_arr < sw_max) &
        ~np.isnan(vsh_arr) &
        ~np.isnan(phie_arr) &
        ~np.isnan(sw_arr)
    )

    intervals = _find_pay_intervals(pay_mask, depth, gap_merge_ft / feet_per_depth_unit)
    zones = _compute_zone_stats(
        intervals,
        depth,
        vsh_arr,
        phie_arr,
        sw_arr,
        step,
        pay_mask=pay_mask,
        vsh_max=vsh_max,
        phie_min=phie_min,
        sw_max=sw_max,
        feet_per_depth_unit=feet_per_depth_unit,
    )

    # Overall summary
    total_gross = sum(z["gross_ft"] for z in zones)
    total_net = sum(z["net_pay_ft"] for z in zones)
    overall_ntg = min(1.0, max(0.0, total_net / total_gross)) if total_gross > 0 else 0.0

    # Weighted averages
    def _wavg(zones, key, weight_key="net_pay_ft"):
        vals = [(z[key], z[weight_key]) for z in zones if z[key] is not None and z[weight_key] and z[weight_key] > 0]
        if not vals:
            return None
        total_w = sum(w for _, w in vals)
        return sum(v * w for v, w in vals) / total_w if total_w > 0 else None

    return {
        "well_id": wid,
        "depth_unit": depth_unit,
        "cutoffs": {"vsh_max": vsh_max, "phie_min": phie_min, "sw_max": sw_max, "gap_merge_ft": gap_merge_ft},
        "curves_used": {"vsh": vsh_mn, "phie": phie_mn, "sw": sw_mn},
        "zones": zones,
        "summary": {
            "num_zones": len(zones),
            "total_gross_ft": _sanitize(total_gross),
            "total_net_pay_ft": _sanitize(total_net),
            "overall_ntg": _sanitize(overall_ntg),
            "avg_phie": _wavg(zones, "avg_phie"),
            "avg_sw": _wavg(zones, "avg_sw"),
            "avg_vsh": _wavg(zones, "avg_vsh"),
        },
    }


@router.post("/auto-zone-from-tops")
def auto_zone_from_tops(wid: int, db: Session = Depends(get_db)):
    """Auto-create zones from pairs of formation tops (top[i] → top[i+1])."""
    well = db.query(Well).filter(Well.id == wid).first()
    if not well:
        raise HTTPException(404, "Well not found")

    tops = (
        db.query(FormationTop)
        .filter(FormationTop.well_id == wid)
        .order_by(FormationTop.depth.asc())
        .all()
    )
    if len(tops) < 2:
        # Auto-pick tops from GR curve if no manual tops
        lr = db.query(LogRun).filter(LogRun.well_id == wid).order_by(LogRun.id.desc()).first()
        if lr:
            gr_cd = db.query(CurveData).filter(CurveData.log_run_id == lr.id, CurveData.mnemonic == "GR").first()
            depth_cd = db.query(CurveData).filter(CurveData.log_run_id == lr.id, CurveData.mnemonic.in_(["DEPT", "DEPTH"])).first()
            if gr_cd and depth_cd:
                gr = np.frombuffer(gr_cd.data_binary, dtype=np.float64).copy()
                depth = np.frombuffer(depth_cd.data_binary, dtype=np.float64).copy()
                n = min(len(gr), len(depth))
                gr, depth = gr[:n], depth[:n]
                gr_std = float(np.nanstd(gr)) if n else 0.0
                if not np.isfinite(gr_std):
                    gr_std = 0.0
                valleys = _find_gr_valleys(gr, distance=100, prominence=gr_std * 0.5)
                if len(valleys) >= 2:
                    palette = ['#1f6feb', '#238636', '#9e6a03', '#8957e5', '#da3633',
                               '#f78166', '#3fb950', '#58a6ff', '#d29922', '#f0883e']
                    for vi, v in enumerate(valleys):
                        ft = FormationTop(
                            well_id=wid,
                            formation_name=f"Auto_Top_{vi+1}",
                            depth=float(depth[v]),
                            depth_unit="FT",
                            color=palette[vi % len(palette)],
                        )
                        db.add(ft)
                    db.commit()
                    tops = (
                        db.query(FormationTop)
                        .filter(FormationTop.well_id == wid)
                        .order_by(FormationTop.depth.asc())
                        .all()
                    )
    if len(tops) < 2:
        raise HTTPException(400, "Need at least 2 formation tops to create zones (could not auto-detect from GR)")

    # Delete existing zones for this well
    db.query(Zone).filter(Zone.well_id == wid).delete()

    colors = ['#1f6feb', '#238636', '#9e6a03', '#8957e5', '#da3633',
              '#f78166', '#3fb950', '#58a6ff', '#d29922', '#f0883e']

    created = []
    for i in range(len(tops) - 1):
        t = tops[i]
        t_next = tops[i + 1]
        zone_name = f"{t.formation_name} — {t_next.formation_name}"
        z = Zone(
            well_id=wid,
            name=zone_name,
            top_depth=float(t.depth),
            bottom_depth=float(t_next.depth),
            color=colors[i % len(colors)],
            sort_order=i,
        )
        db.add(z)
        created.append(zone_name)

    db.commit()
    return {"status": "ok", "zones_created": len(created), "zone_names": created}



@router.get("/zone-report")
def zone_report(wid: int, db: Session = Depends(get_db)):
    """Get saved zone report for a well."""
    well = db.query(Well).filter(Well.id == wid).first()
    if not well:
        raise HTTPException(404, "Well not found")

    zones = db.query(Zone).filter(Zone.well_id == wid).order_by(Zone.sort_order, Zone.top_depth).all()
    zone_list = []
    total_gross = 0
    for z in zones:
        gross = abs(z.bottom_depth - z.top_depth)
        total_gross += gross
        zone_list.append({
            "id": z.id,
            "name": z.name,
            "top_depth": _sanitize(z.top_depth),
            "bottom_depth": _sanitize(z.bottom_depth),
            "color": z.color,
            "gross_ft": _sanitize(gross),
        })

    return {
        "well_id": wid,
        "well_name": well.name,
        "zones": zone_list,
        "summary": {
            "num_zones": len(zone_list),
            "total_gross_ft": _sanitize(total_gross),
        },
    }


@router.get("/zone-report/csv")
def zone_report_csv(wid: int, db: Session = Depends(get_db)):
    """Export zone report as CSV."""
    zones = db.query(Zone).filter(Zone.well_id == wid).order_by(Zone.sort_order, Zone.top_depth).all()
    well = db.query(Well).filter(Well.id == wid).first()

    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(["Well", csv_safe_cell(well.name if well else f"Well_{wid}"), "", ""])
    writer.writerow(["UWI", csv_safe_cell(well.uwi if well else ""), "", ""])
    writer.writerow([])
    writer.writerow(["Zone", "Top Depth", "Base Depth", "Gross (ft)"])
    total_gross = 0
    for z in zones:
        gross = abs(z.bottom_depth - z.top_depth)
        total_gross += gross
        writer.writerow([csv_safe_cell(z.name), f"{z.top_depth:.1f}", f"{z.bottom_depth:.1f}", f"{gross:.1f}"])
    writer.writerow([])
    writer.writerow(["TOTAL", "", "", f"{total_gross:.1f}"])

    output.seek(0)
    fname = sanitize_filename(f"zone_report_well_{wid}.csv")
    return StreamingResponse(
        io.BytesIO(output.getvalue().encode()),
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{fname}"'},
    )


@router.get("/zone-report/pdf")
def zone_report_pdf(wid: int, db: Session = Depends(get_db)):
    """Export zone report as PDF."""
    from reportlab.lib.pagesizes import A4
    from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Paragraph, Spacer
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.lib import colors
    from reportlab.lib.units import mm

    well = db.query(Well).filter(Well.id == wid).first()
    zones = db.query(Zone).filter(Zone.well_id == wid).order_by(Zone.sort_order, Zone.top_depth).all()

    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=15*mm, rightMargin=15*mm)
    styles = getSampleStyleSheet()
    elements = []

    # Header
    elements.append(Paragraph(f"Zone Report — {_xml_escape(str(well.name if well else f'Well {wid}'))}", styles["Title"]))
    if well and well.uwi:
        elements.append(Paragraph(f"UWI: {_xml_escape(str(well.uwi))}", styles["Normal"]))
    elements.append(Paragraph(f"Generated: {utcnow().strftime('%Y-%m-%d %H:%M UTC')}", styles["Normal"]))
    elements.append(Spacer(1, 10*mm))

    # Zone table
    header = ["Zone", "Top Depth", "Base Depth", "Gross (ft)"]
    rows = [header]
    total_gross = 0
    for z in zones:
        gross = abs(z.bottom_depth - z.top_depth)
        total_gross += gross
        rows.append([z.name, f"{z.top_depth:.1f}", f"{z.bottom_depth:.1f}", f"{gross:.1f}"])
    rows.append(["TOTAL", "", "", f"{total_gross:.1f}"])

    table = Table(rows, colWidths=[40*mm, 35*mm, 35*mm, 30*mm])
    table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1f6feb")),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("FONTSIZE", (0, 0), (-1, -1), 9),
        ("GRID", (0, 0), (-1, -1), 0.5, colors.grey),
        ("ROWBACKGROUNDS", (0, 1), (-1, -2), [colors.white, colors.HexColor("#f6f8fa")]),
        ("BACKGROUND", (0, -1), (-1, -1), colors.HexColor("#e6edf3")),
        ("FONTSIZE", (0, -1), (-1, -1), 10),
    ]))
    elements.append(table)
    elements.append(Spacer(1, 8*mm))

    # Summary
    elements.append(Paragraph(f"Total Zones: {len(zones)}", styles["Heading3"]))
    elements.append(Paragraph(f"Total Gross Interval: {total_gross:.1f} ft", styles["Normal"]))

    doc.build(elements)
    buf.seek(0)
    return StreamingResponse(
        buf,
        media_type="application/pdf",
        headers={"Content-Disposition": f"attachment; filename=zone_report_well_{wid}.pdf"},
    )
