"""Pure deterministic petrophysics kernels (VCL, PHIE blend, Sw).

Extracted from the compute_saturation endpoint path so the same math is
testable without a database. Conventions mirror the endpoint defaults:
Larionov tertiary VSH, density-neutron blend with gas crossover, Archie
and shaly-sand Sw shared with backend/saturation.py.
"""

from __future__ import annotations

import numpy as np

try:
    from curve_corrections import density_porosity
    from saturation import saturation
except ImportError:
    from backend.curve_corrections import density_porosity
    from backend.saturation import saturation


def vclay(
    gr: np.ndarray,
    gr_clean: float,
    gr_shale: float,
    method: str = "larionov_tertiary",
) -> np.ndarray:
    gr = np.asarray(gr, dtype=float)
    if not np.isfinite(gr_clean) or not np.isfinite(gr_shale):
        raise ValueError("gr_clean and gr_shale must be finite")
    if gr_shale <= gr_clean:
        raise ValueError(f"gr_shale ({gr_shale}) must exceed gr_clean ({gr_clean})")
    name = str(method or "larionov_tertiary").lower()
    if name not in {"igr", "larionov_tertiary", "larionov_old", "steiber", "clavier"}:
        raise ValueError(f"unknown vsh method: {method}")
    gr_range = max(float(gr_shale) - float(gr_clean), 1e-9)
    igr = np.clip((gr - float(gr_clean)) / gr_range, 0.0, 1.0)
    if name == "igr":
        vsh = igr
    elif name == "steiber":
        vsh = np.where(igr < 1.0, igr / np.maximum(3.0 - 2.0 * igr, 1e-9), 1.0)
    elif name == "clavier":
        vsh = np.where(igr < 1.0, 1.7 - np.sqrt(np.maximum(3.38 - (igr + 0.7) ** 2, 0.0)), 1.0)
    elif name == "larionov_old":
        vsh = np.where(igr < 1.0, 0.33 * (2.0 ** (2.0 * igr) - 1.0), 1.0)
    else:
        vsh = np.where(igr < 1.0, 0.083 * (2.0 ** (3.7 * igr) - 1.0), 1.0)
    return np.clip(vsh, 0.0, 1.0)


def porosity_blend(
    nphi: np.ndarray,
    rhob: np.ndarray,
    vsh: np.ndarray,
    rho_ma: float = 2.65,
    rho_f: float = 1.0,
    phi_sh: float = 0.30,
) -> np.ndarray:
    nphi = np.asarray(nphi, dtype=float)
    rhob = np.asarray(rhob, dtype=float)
    vsh = np.asarray(vsh, dtype=float)
    if not (len(nphi) == len(rhob) == len(vsh)):
        raise ValueError("nphi/rhob/vsh length mismatch")
    if not 0.0 <= float(phi_sh) <= 0.6:
        raise ValueError("phi_sh must be between 0 and 0.6")
    phi = np.full(len(nphi), np.nan)
    for i in range(len(nphi)):
        phi_n = nphi[i] if np.isfinite(nphi[i]) else np.nan
        phi_d = np.nan
        if np.isfinite(rhob[i]):
            try:
                phi_d = density_porosity(float(rhob[i]), rho_ma=float(rho_ma), rho_f=float(rho_f), lo=-0.15, hi=0.60)
            except (TypeError, ValueError):
                phi_d = np.nan
        vv = vsh[i] if np.isfinite(vsh[i]) else 0.0
        if np.isfinite(phi_d) and np.isfinite(phi_n):
            phie_v = phi_d if phi_n < phi_d - 0.03 else (phi_d + phi_n) / 2.0
        elif np.isfinite(phi_d):
            phie_v = phi_d
        elif np.isfinite(phi_n):
            phie_v = phi_n
        else:
            continue
        phi[i] = max(0.0, min(0.60, phie_v - vv * float(phi_sh)))
    return phi


def water_saturation(
    model: str,
    rt: np.ndarray,
    phi: np.ndarray,
    vsh: np.ndarray,
    a: float = 1.0,
    m: float = 2.0,
    n: float = 2.0,
    rw: float = 0.1,
    rsh: float = 4.0,
    qv: float = 0.0,
    rwb: float = 0.03,
    phi_sh: float = 0.30,
    phi_t: np.ndarray | None = None,
) -> np.ndarray:
    name = str(model or "").lower().strip().replace("-", "_")
    if name not in {"archie", "simandoux", "indonesian", "waxman_smits", "dual_water"}:
        raise ValueError(f"unknown saturation model: {model}")
    rt = np.asarray(rt, dtype=float)
    phi = np.asarray(phi, dtype=float)
    vsh = np.asarray(vsh, dtype=float)
    if not (len(rt) == len(phi) == len(vsh)):
        raise ValueError("rt/phi/vsh length mismatch")
    out = np.full(len(rt), np.nan)
    for i in range(len(rt)):
        if not np.isfinite(rt[i]) or rt[i] <= 0:
            continue
        if not np.isfinite(phi[i]) or phi[i] < 0.01:
            continue
        vv = vsh[i] if np.isfinite(vsh[i]) else 0.0
        pt_val = float(phi_t[i]) if phi_t is not None and np.isfinite(phi_t[i]) else None
        try:
            out[i] = float(
                saturation(
                    name,
                    rt[i],
                    max(float(phi[i]), 0.01),
                    vv,
                    a=a,
                    m=m,
                    n=n,
                    rw=rw,
                    rsh=rsh,
                    qv=qv,
                    rwb=rwb,
                    phi_sh=phi_sh,
                    phi_t=pt_val,
                )
            )
        except (TypeError, ValueError):
            continue
    return out


def coates_permeability(phie, swir, c: float = 10000.0):
    """Timur-Coates permeability (mD): k = C * phi^4 * ((1 - Swir) / Swir)^2."""
    phi = np.clip(np.asarray(phie, dtype=float), 0.0, 0.60)
    sw = np.clip(np.asarray(swir, dtype=float), 1e-4, 1.0)
    return float(c) * np.power(phi, 4.0) * np.power((1.0 - sw) / sw, 2.0)


def timur_permeability(phie, swir, a: float = 0.136, b: float = 4.4, c: float = 2.0):
    """Timur (1968) permeability (mD): k = a * (100 * phi)^b / (100 * Swir)^c."""
    phi_pct = np.clip(np.asarray(phie, dtype=float), 0.0, 0.60) * 100.0
    sw_pct = np.clip(np.asarray(swir, dtype=float), 1e-4, 1.0) * 100.0
    return float(a) * np.power(phi_pct, float(b)) / np.power(sw_pct, float(c))


def fzi_permeability(phie, fzi: float):
    """Amaefule FZI inverse permeability (mD): k = 1014 * FZI^2 * phi^3 / (1 - phi)^2."""
    phi = np.clip(np.asarray(phie, dtype=float), 0.0, 0.999)
    return 1014.0 * (float(fzi) ** 2) * np.power(phi, 3.0) / np.power(1.0 - phi, 2.0)


def sdr_permeability(phie, t2gm, a: float = 4.0, b: float = 4.0, c: float = 2.0):
    """Schlumberger-Doll-Research NMR permeability (mD): k = a * phi^b * T2gm^c."""
    phi = np.clip(np.asarray(phie, dtype=float), 0.0, 0.60)
    t2 = np.where(np.isfinite(t2gm) & (np.asarray(t2gm, dtype=float) > 0), t2gm, np.nan)
    return float(a) * np.power(phi, float(b)) * np.power(t2, float(c))


def estimate_rw_sp(ssp: float, t_f: float, rmf: float) -> tuple[float, float, float]:
    """SP Rw method: K = 61 + 0.133*T_F, Rw = Rmf * 10^(SSP / K), Arp's correction to 77F."""
    k = 61.0 + 0.133 * float(t_f)
    if k <= 0:
        raise ValueError("Invalid temperature produces non-positive SP constant K")
    if float(t_f) <= -6.77:
        raise ValueError("Formation temperature must exceed -6.77 F for Arp conversion")
    rw = float(rmf) * (10.0 ** (float(ssp) / k))
    rw_77 = rw * ((float(t_f) + 6.77) / (77.0 + 6.77))
    return float(rw), float(rw_77), float(k)


def estimate_rw_ro(rt_clean: float, phi_clean: float, a: float = 1.0, m: float = 2.0) -> float:
    """Ro clean-water-sand method: Rw = Rt_clean * phi^m / a."""
    if a <= 0 or rt_clean <= 0 or not (0.0 < phi_clean <= 1.0):
        raise ValueError("Invalid Ro parameters")
    return float(rt_clean) * (float(phi_clean) ** float(m)) / float(a)


def estimate_rw_hingle(rt: np.ndarray, phi: np.ndarray, a: float = 1.0, m: float = 2.0) -> dict:
    """Hingle (1959) linear fit: y = Rt^(-1/m) vs phi; water-line slope S => Rw = 1 / (a * S^m)."""
    rt_arr = np.asarray(rt, dtype=float)
    phi_arr = np.asarray(phi, dtype=float)
    npts = min(len(rt_arr), len(phi_arr))
    rt_arr = rt_arr[:npts]
    phi_arr = phi_arr[:npts]
    with np.errstate(divide="ignore", invalid="ignore"):
        y_all = np.where(rt_arr > 0, np.power(rt_arr, -1.0 / max(float(m), 1e-6)), np.nan)
    valid = np.isfinite(y_all) & np.isfinite(phi_arr) & (phi_arr >= 0.0) & (phi_arr <= 1.0)
    if int(np.sum(valid)) < 3:
        raise ValueError("Not enough valid points for Hingle fit")
    x = phi_arr[valid]
    y = y_all[valid]
    slope, intercept = np.polyfit(x, y, 1)
    yhat = slope * x + intercept
    ss_res = float(np.sum((y - yhat) ** 2))
    ss_tot = float(np.sum((y - np.mean(y)) ** 2))
    r2 = 1.0 - (ss_res / ss_tot) if ss_tot > 0 else 0.0
    rw_est = (1.0 / (float(a) * (float(slope) ** float(m)))) if (float(a) > 0 and float(slope) > 0) else None
    return {
        "slope": float(slope),
        "intercept": float(intercept),
        "r2": float(r2),
        "rw": float(rw_est) if rw_est is not None else None,
        "x_phi": x,
        "y_hingle": y,
        "valid_count": int(np.sum(valid)),
    }


def compute_moi(rt: np.ndarray, rxo: np.ndarray, rw: float, rmf: float, n: float = 2.0) -> np.ndarray:
    """Moveable Oil Index: MOI = Sw / Sxo = ((Rxo * Rw) / (Rt * Rmf))^(1/n)."""
    rt_arr = np.asarray(rt, dtype=float)
    rxo_arr = np.asarray(rxo, dtype=float)
    rw_val = max(float(rw), 1e-9)
    rmf_val = max(float(rmf), 1e-9)
    n_exp = max(float(n), 1e-6)
    valid = np.isfinite(rt_arr) & np.isfinite(rxo_arr) & (rt_arr > 0) & (rxo_arr > 0)
    with np.errstate(divide="ignore", invalid="ignore"):
        ratio = np.where(valid, (rxo_arr * rw_val) / (rt_arr * rmf_val), np.nan)
        moi = np.where(valid & (ratio >= 0), np.power(np.clip(ratio, 0.0, None), 1.0 / n_exp), np.nan)
    return moi
