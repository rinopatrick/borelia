"""Saturation equations shared by deterministic and Monte Carlo paths."""

from __future__ import annotations

import numpy as np


def _solve_monotone_saturation(
    k_rhs: np.ndarray,
    coeff: np.ndarray,
    n_exp: float,
    lo_bound: np.ndarray,
) -> np.ndarray:
    """Solve Sw^n + coeff * Sw^(n-1) = k_rhs monotonically for Sw in [lo_bound, 1]."""
    k_arr = np.maximum(np.asarray(k_rhs, dtype=float), 0.0)
    c_arr = np.asarray(coeff, dtype=float)
    lo_arr = np.clip(np.asarray(lo_bound, dtype=float), 0.0, 1.0)
    if abs(n_exp - 2.0) < 1e-9:
        disc = np.maximum(c_arr * c_arr + 4.0 * k_arr, 0.0)
        sol = 0.5 * (-c_arr + np.sqrt(disc))
        return np.clip(sol, lo_arr, 1.0)

    lo = lo_arr.copy()
    hi = np.ones_like(lo, dtype=float)
    for _ in range(32):
        mid = 0.5 * (lo + hi)
        val = np.power(np.maximum(mid, 1e-12), n_exp) + c_arr * np.power(np.maximum(mid, 1e-12), n_exp - 1.0)
        lo = np.where(val < k_arr, mid, lo)
        hi = np.where(val >= k_arr, mid, hi)
    sol = 0.5 * (lo + hi)
    low_val = np.power(np.maximum(lo_arr, 1e-12), n_exp) + c_arr * np.power(np.maximum(lo_arr, 1e-12), n_exp - 1.0)
    high_val = 1.0 + c_arr
    sol = np.where(k_arr <= low_val, lo_arr, sol)
    sol = np.where(k_arr >= high_val, 1.0, sol)
    return np.clip(sol, lo_arr, 1.0)


def saturation(
    model: str,
    rt,
    phi,
    vsh=0.0,
    a: float = 1.0,
    m: float = 2.0,
    n: float = 2.0,
    rw: float = 0.1,
    rsh: float = 4.0,
    qv: float = 0.0,
    rwb: float = 0.03,
    phi_sh: float = 0.30,
    phi_t=None,
):
    """Return effective water saturation clipped to [0, 1].

    Archie:       Sw^n = a Rw / (phi^m Rt)
    Simandoux:    Sw^n = (a Rw / phi^m) (1/Rt - Vsh/Rsh)
    Indonesian:   Sw = [1 / (sqrt(Rt) (sqrt(phi^m/(a Rw)) + Vsh^(1-Vsh/2)/sqrt(Rsh)))]^(2/n)
    Waxman-Smits: Sw^n + (Rw B Qv) Sw^(n-1) = a Rw / (phi^m Rt)
    Dual-Water:   Swt^n + Swb (Rw/Rwb - 1) Swt^(n-1) = a Rw / (phi_t^m Rt),
                  Swe = (Swt - Swb) / (1 - Swb)
    """
    rt = np.asarray(rt, dtype=float)
    phi = np.maximum(np.asarray(phi, dtype=float), 1e-6)
    vsh = np.clip(np.asarray(vsh, dtype=float), 0.0, 1.0)
    rt_safe = np.maximum(rt, 1e-12)
    n_exp = max(float(n), 1e-6)
    m_exp = float(m)
    a_val = float(a)
    rw_val = max(float(rw), 1e-9)
    name = str(model or "archie").lower().strip().replace("-", "_")
    if name == "simandoux":
        inner = (a_val * rw_val / np.power(phi, m_exp)) * (
            1.0 / rt_safe - vsh / max(float(rsh), 1e-6)
        )
        sw = np.power(np.maximum(inner, 0.0), 1.0 / n_exp)
    elif name == "indonesian":
        shale_term = np.power(vsh, 1.0 - 0.5 * vsh) / np.sqrt(max(float(rsh), 1e-6))
        denominator = np.sqrt(np.power(phi, m_exp) / max(a_val * rw_val, 1e-12)) + shale_term
        sw = np.power(
            1.0 / np.maximum(np.sqrt(rt_safe) * denominator, 1e-12),
            2.0 / n_exp,
        )
    elif name == "waxman_smits":
        qv_arr = np.maximum(np.asarray(qv, dtype=float), 0.0)
        b_eq = 3.83 * (1.0 - 0.83 * float(np.exp(-0.5 / max(rw_val, 0.001))))
        k_rhs = a_val * rw_val / (np.power(phi, m_exp) * rt_safe)
        coeff = rw_val * b_eq * qv_arr
        sw = _solve_monotone_saturation(k_rhs, coeff, n_exp, np.zeros_like(k_rhs))
    elif name == "dual_water":
        phi_sh_val = max(float(phi_sh), 0.0)
        if phi_t is None:
            phi_t_arr = np.clip(phi + vsh * phi_sh_val, 1e-6, 0.60)
        else:
            phi_t_arr = np.maximum(np.asarray(phi_t, dtype=float), 1e-6)
        swb = np.clip(vsh * phi_sh_val / phi_t_arr, 0.0, 1.0)
        rwb_val = max(float(rwb), 1e-6)
        k_t = a_val * rw_val / (np.power(phi_t_arr, m_exp) * rt_safe)
        coeff = swb * (rw_val / rwb_val - 1.0)
        swt = _solve_monotone_saturation(k_t, coeff, n_exp, swb)
        sw = np.where(swb < 1.0 - 1e-9, (swt - swb) / np.maximum(1.0 - swb, 1e-9), 1.0)
    else:
        sw = np.power(
            np.maximum(a_val * rw_val / (np.power(phi, m_exp) * rt_safe), 0.0),
            1.0 / n_exp,
        )
    sw = np.clip(sw, 0.0, 1.0)
    return float(sw) if sw.ndim == 0 else sw
