"""Pure-Python (NumPy/SciPy) optical physics verification oracles for Zemax OpticStudio.

Run Linux/WSL-side after results.json SHA-256 sealing to validate:
1. Parameter read-back fidelity (rel_tol=1e-12)
2. Paraxial first-order ABCD ray-transfer matrix oracle (EFFL, BFL, WFNO, ENPD, EXPD, MAGN, Petzval)
3. Raw ray-trace intercept vs IAS_Spot RMS spot consistency
4. Wavefront Error (WFE), Zernike pupil fit residual, and Marechal/Strehl consistency
5. MTF physical and circular-aperture diffraction ceiling
6. Passive energy conservation (sequential R+T, NSC flux & 1/sqrt(N) shot noise) and
   polarization physicality (Cloude coherency PSD, Stokes) + optics-prt-1.0 cross-check hooks.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import numpy as np
from scipy.special import factorial


def _rel_error(actual: float, reference: float) -> float:
    if not (math.isfinite(actual) and math.isfinite(reference)):
        return math.inf
    scale = abs(reference)
    if scale == 0.0:
        return abs(actual)
    return abs(actual - reference) / scale


# ---------------------------------------------------------------------------
# Oracle 1: Parameter Read-Back Fidelity
# ---------------------------------------------------------------------------


def check_parameter_readback(
    requested: Mapping[str, Any] | Sequence[Mapping[str, Any]],
    actual: Mapping[str, Any] | None = None,
    *,
    rel_tol: float = 1e-12,
    abs_tol: float = 0.0,
) -> dict[str, Any]:
    """Verify modified LDE/MCE/NCE parameters match requested values within rel_tol=1e-12."""
    pairs: list[tuple[str, Any, Any]] = []
    if isinstance(requested, Mapping):
        actual_map = actual or {}
        for key, req_val in requested.items():
            pairs.append((str(key), req_val, actual_map.get(key)))
    else:
        for idx, item in enumerate(requested):
            label = f"surface[{item.get('surface', idx)}].{item.get('field', 'value')}"
            pairs.append((label, item.get("requested"), item.get("actual")))

    mismatches: list[dict[str, Any]] = []
    max_rel_err = 0.0
    for name, req_val, obs_val in pairs:
        if req_val is None or obs_val is None:
            mismatches.append(
                dict(parameter=name, requested=req_val, actual=obs_val, reason="missing value")
            )
        elif isinstance(req_val, bool):
            ok = isinstance(obs_val, bool) and obs_val is req_val
            if not ok:
                mismatches.append({"parameter": name, "requested": req_val, "actual": obs_val})
        elif isinstance(req_val, (int, float)):
            if (
                isinstance(obs_val, bool)
                or not isinstance(obs_val, (int, float))
                or not (math.isfinite(float(req_val)) and math.isfinite(float(obs_val)))
            ):
                mismatches.append(
                    {"parameter": name, "requested": req_val, "actual": obs_val, "rel_error": None}
                )
                continue
            r_err = _rel_error(float(obs_val), float(req_val))
            max_rel_err = max(max_rel_err, r_err)
            if not math.isclose(float(obs_val), float(req_val), rel_tol=rel_tol, abs_tol=abs_tol):
                mismatches.append(
                    {
                        "parameter": name,
                        "requested": float(req_val),
                        "actual": float(obs_val),
                        "rel_error": r_err,
                    }
                )
        elif isinstance(req_val, str):
            if (
                not isinstance(obs_val, str)
                or obs_val.strip().casefold() != req_val.strip().casefold()
            ):
                mismatches.append({"parameter": name, "requested": req_val, "actual": obs_val})
        else:
            if obs_val != req_val:
                mismatches.append({"parameter": name, "requested": req_val, "actual": obs_val})

    return {
        "oracle": "parameter_readback",
        "passed": bool(pairs) and not mismatches,
        "checked_count": len(pairs),
        "max_rel_error": max_rel_err,
        "rel_tol": rel_tol,
        "mismatches": mismatches,
    }


# ---------------------------------------------------------------------------
# Oracle 2: Paraxial First-Order ABCD Ray-Transfer Matrix Oracle
# ---------------------------------------------------------------------------


def _surface_curvature(surface: Mapping[str, Any]) -> float:
    if "curvature" in surface and surface["curvature"] is not None:
        return float(surface["curvature"])
    radius = surface.get("radius")
    if radius is None:
        return 0.0
    r_val = float(radius)
    if not math.isfinite(r_val) or r_val == 0.0:
        return 0.0
    return 1.0 / r_val


def compute_paraxial_abcd(
    surfaces: Sequence[Mapping[str, Any]],
    *,
    n_object: float = 1.0,
    enpd: float | None = None,
    object_distance: float = math.inf,
) -> dict[str, Any]:
    """Compute exact first-order ABCD optical invariants from a sequential surface list.

    Each surface dict provides:
      - radius (or curvature): surface radius of curvature in lens units (None/inf = flat)
      - thickness: distance to the next surface (ignored on the final optical surface)
      - n: refractive index after this surface (negative sign convention supported for mirrors)
      - is_stop (optional bool) and semidiameter (optional float)
    """
    if not surfaces:
        raise ValueError("Paraxial ABCD computation requires at least one optical surface")

    stop_indices = [i for i, surf in enumerate(surfaces) if surf.get("is_stop")]
    stop_idx = stop_indices[0] if stop_indices else 0

    m_total = np.eye(2, dtype=float)
    m_pre = np.eye(2, dtype=float)
    m_post = np.eye(2, dtype=float)
    n_prev = float(n_object)
    petzval_sum = 0.0

    for idx, surf in enumerate(surfaces):
        curv = _surface_curvature(surf)
        n_next = float(surf.get("n", n_prev))
        if n_prev == 0.0 or n_next == 0.0:
            raise ValueError(f"Surface {idx} has zero refractive index")
        power = (n_next - n_prev) * curv
        refract = np.array([[1.0, 0.0], [-power, 1.0]], dtype=float)
        petzval_sum += curv * (n_next - n_prev) / (n_prev * n_next)

        if idx < stop_idx:
            m_pre = refract @ m_pre
        else:
            m_post = refract @ m_post
        m_total = refract @ m_total

        if idx < len(surfaces) - 1:
            thickness = float(surf.get("thickness", 0.0))
            transfer = np.array([[1.0, thickness / n_next], [0.0, 1.0]], dtype=float)
            if idx < stop_idx:
                m_pre = transfer @ m_pre
            else:
                m_post = transfer @ m_post
            m_total = transfer @ m_total
        n_prev = n_next

    n_image = n_prev
    a_val = float(m_total[0, 0])
    c_val = float(m_total[1, 0])
    det_err = abs(float(np.linalg.det(m_total)) - 1.0)
    effl = (-n_image / c_val) if abs(c_val) > 1e-15 else math.inf
    bfl = (-n_image * a_val / c_val) if abs(c_val) > 1e-15 else math.inf

    a_pre, b_pre = float(m_pre[0, 0]), float(m_pre[0, 1])
    b_post, d_post = float(m_post[0, 1]), float(m_post[1, 1])
    z_enp = (n_object * b_pre / a_pre) if abs(a_pre) > 1e-15 else math.inf
    z_exp = (-n_image * b_post / d_post) if abs(d_post) > 1e-15 else math.inf
    m_enp = (1.0 / a_pre) if abs(a_pre) > 1e-15 else math.inf
    m_exp = (1.0 / d_post) if abs(d_post) > 1e-15 else math.inf

    stop_semidiam = surfaces[stop_idx].get("semidiameter")
    if enpd is not None:
        computed_enpd = float(enpd)
    elif stop_semidiam is not None and math.isfinite(m_enp):
        computed_enpd = abs(m_enp) * 2.0 * float(stop_semidiam)
    else:
        computed_enpd = None

    if computed_enpd is not None and math.isfinite(m_enp) and math.isfinite(m_exp) and m_enp != 0.0:
        computed_expd = abs(m_exp / m_enp) * computed_enpd
    else:
        computed_expd = None

    if math.isinf(object_distance):
        magn = 0.0
        wfno = (
            (1.0 / (abs(c_val) * computed_enpd))
            if (computed_enpd is not None and computed_enpd > 0 and abs(c_val) > 1e-15)
            else math.inf
        )
    else:
        m_obj = m_total @ np.array([[1.0, float(object_distance) / n_object], [0.0, 1.0]])
        d_obj = float(m_obj[1, 1])
        magn = (1.0 / d_obj) if abs(d_obj) > 1e-15 else math.inf
        if computed_enpd is not None and computed_enpd > 0 and math.isfinite(z_enp):
            alpha_0 = n_object * (0.5 * computed_enpd) / (float(object_distance) + z_enp)
            alpha_img = abs(d_obj * alpha_0)
            wfno = (1.0 / (2.0 * alpha_img)) if alpha_img > 1e-15 else math.inf
        else:
            wfno = math.inf

    petzval_radius = (-1.0 / (n_image * petzval_sum)) if abs(petzval_sum) > 1e-15 else math.inf
    return {
        "matrix": m_total.tolist(),
        "symplectic_det_error": det_err,
        "EFFL": effl,
        "BFL": bfl,
        "WFNO": wfno,
        "ENPD": computed_enpd,
        "EXPD": computed_expd,
        "MAGN": magn,
        "petzval_radius": petzval_radius,
        "z_enp": z_enp,
        "z_exp": z_exp,
    }


def check_paraxial_abcd(
    surfaces: Sequence[Mapping[str, Any]],
    reported: Mapping[str, Any],
    *,
    n_object: float = 1.0,
    enpd: float | None = None,
    object_distance: float = math.inf,
    rel_tol: float = 1e-4,
) -> dict[str, Any]:
    """Compare independent ABCD paraxial calculation against ZOS-API first-order data."""
    computed = compute_paraxial_abcd(
        surfaces,
        n_object=n_object,
        enpd=enpd if enpd is not None else reported.get("ENPD"),
        object_distance=object_distance,
    )
    comparisons: dict[str, dict[str, Any]] = {}
    mismatches: list[str] = []
    for key in ("EFFL", "BFL", "WFNO", "ENPD", "EXPD", "MAGN", "petzval_radius"):
        if key not in reported or reported[key] is None or computed[key] is None:
            continue
        obs = float(reported[key])
        ref = float(computed[key])
        if math.isinf(ref) and math.isinf(obs):
            r_err = 0.0
            ok = True
        else:
            r_err = _rel_error(obs, ref)
            ok = r_err <= rel_tol
        comparisons[key] = {"reported": obs, "computed": ref, "rel_error": r_err, "passed": ok}
        if not ok:
            mismatches.append(key)
    symplectic_ok = computed["symplectic_det_error"] < 1e-12
    passed = symplectic_ok and len(mismatches) == 0 and len(comparisons) > 0
    return {
        "oracle": "paraxial_abcd",
        "passed": passed,
        "symplectic_ok": symplectic_ok,
        "rel_tol": rel_tol,
        "computed": computed,
        "comparisons": comparisons,
        "mismatches": mismatches,
    }


# ---------------------------------------------------------------------------
# Oracle 3: Raw Ray-Trace Intercept vs IAS_Spot RMS Spot Consistency
# ---------------------------------------------------------------------------


def check_spot_rms_consistency(
    x: Sequence[float] | np.ndarray,
    y: Sequence[float] | np.ndarray,
    reported_rms_spot_radius: float,
    *,
    error_codes: Sequence[int] | np.ndarray | None = None,
    vignette_codes: Sequence[int] | np.ndarray | None = None,
    weights: Sequence[float] | np.ndarray | None = None,
    reference_mode: str = "centroid",
    chief_xy: tuple[float, float] | None = None,
    reported_geo_spot_radius: float | None = None,
    reported_vignetted_fraction: float | None = None,
    rel_tol: float = 1e-3,
    max_error_fraction: float = 0.0,
    vignette_tol: float = 1e-3,
) -> dict[str, Any]:
    """Cross-check raw IBatchRayTrace intercepts against IAS_Spot RMS/GEO spot radii."""
    x_arr = np.asarray(x, dtype=float)
    y_arr = np.asarray(y, dtype=float)
    if x_arr.ndim != 1 or x_arr.shape != y_arr.shape or x_arr.size == 0:
        raise ValueError("x and y must be non-empty 1D arrays of equal length")
    total_rays = int(x_arr.size)

    err_arr = (
        np.zeros(total_rays, dtype=int)
        if error_codes is None
        else np.asarray(error_codes, dtype=int)
    )
    vig_arr = (
        np.zeros(total_rays, dtype=int)
        if vignette_codes is None
        else np.asarray(vignette_codes, dtype=int)
    )
    if err_arr.shape != (total_rays,) or vig_arr.shape != (total_rays,):
        raise ValueError("error_codes and vignette_codes must match ray count")

    vignetted_mask = vig_arr != 0
    error_mask = (~vignetted_mask) & (err_arr != 0)
    valid_mask = (~vignetted_mask) & (err_arr == 0)

    vignetted_fraction = float(np.mean(vignetted_mask))
    error_fraction = float(np.mean(error_mask))
    valid_count = int(np.sum(valid_mask))

    if valid_count == 0:
        return {
            "oracle": "spot_rms_consistency",
            "passed": False,
            "reason": "No valid unvignetted rays available",
            "total_rays": total_rays,
            "valid_rays": 0,
            "error_rays": int(np.sum(error_mask)),
            "vignetted_fraction": vignetted_fraction,
        }

    xv = x_arr[valid_mask]
    yv = y_arr[valid_mask]
    finite_ok = bool(np.all(np.isfinite(xv)) and np.all(np.isfinite(yv)))
    if not finite_ok:
        return {
            "oracle": "spot_rms_consistency",
            "passed": False,
            "reason": "Non-finite ray intercepts in valid ray set",
            "total_rays": total_rays,
            "valid_rays": valid_count,
        }

    if weights is None:
        wv = np.ones(valid_count, dtype=float)
    else:
        w_all = np.asarray(weights, dtype=float)
        if w_all.shape != (total_rays,):
            raise ValueError("weights must match ray count")
        wv = w_all[valid_mask]
        if np.any(~np.isfinite(wv)) or np.any(wv < 0) or float(np.sum(wv)) <= 0.0:
            raise ValueError("weights must be finite and non-negative with positive sum")

    w_sum = float(np.sum(wv))
    if reference_mode == "centroid":
        x_ref = float(np.sum(wv * xv) / w_sum)
        y_ref = float(np.sum(wv * yv) / w_sum)
    elif reference_mode == "chief":
        if chief_xy is None:
            raise ValueError("chief_xy is required when reference_mode='chief'")
        x_ref, y_ref = float(chief_xy[0]), float(chief_xy[1])
    else:
        raise ValueError(f"Unsupported reference_mode: {reference_mode!r}")

    r2 = (xv - x_ref) ** 2 + (yv - y_ref) ** 2
    computed_rms = float(math.sqrt(float(np.sum(wv * r2) / w_sum)))
    computed_geo = float(math.sqrt(float(np.max(r2))))

    rms_rel_err = _rel_error(float(reported_rms_spot_radius), computed_rms)
    rms_ok = rms_rel_err <= rel_tol
    geo_rel_err = (
        None
        if reported_geo_spot_radius is None
        else _rel_error(float(reported_geo_spot_radius), computed_geo)
    )
    geo_ok = True if geo_rel_err is None else (geo_rel_err <= rel_tol)
    errors_ok = error_fraction <= max_error_fraction
    vig_ok = (
        True
        if reported_vignetted_fraction is None
        else abs(vignetted_fraction - float(reported_vignetted_fraction)) <= vignette_tol
    )

    return {
        "oracle": "spot_rms_consistency",
        "passed": bool(finite_ok and errors_ok and rms_ok and geo_ok and vig_ok),
        "reference_mode": reference_mode,
        "reference_xy": [x_ref, y_ref],
        "total_rays": total_rays,
        "valid_rays": valid_count,
        "error_rays": int(np.sum(error_mask)),
        "error_fraction": error_fraction,
        "vignetted_fraction": vignetted_fraction,
        "computed_rms_spot_radius": computed_rms,
        "reported_rms_spot_radius": float(reported_rms_spot_radius),
        "rms_rel_error": rms_rel_err,
        "computed_geo_spot_radius": computed_geo,
        "geo_rel_error": geo_rel_err,
        "checks": {
            "finite_intercepts": finite_ok,
            "error_code_zero": errors_ok,
            "rms_consistent": rms_ok,
            "geo_consistent": geo_ok,
            "vignetting_consistent": vig_ok,
        },
    }


# ---------------------------------------------------------------------------
# Oracle 4: Wavefront Error (WFE), Zernike Fit Residual & Marechal / Strehl
# ---------------------------------------------------------------------------


def zernike_radial(n: int, m_abs: int, rho: np.ndarray) -> np.ndarray:
    """Evaluate Zernike radial polynomial R_n^|m|(rho)."""
    if (n - m_abs) % 2 != 0 or m_abs > n:
        return np.zeros_like(rho, dtype=float)
    out = np.zeros_like(rho, dtype=float)
    half_diff = (n - m_abs) // 2
    half_sum = (n + m_abs) // 2
    for k in range(half_diff + 1):
        num = ((-1) ** k) * float(factorial(n - k, exact=True))
        den = (
            float(factorial(k, exact=True))
            * float(factorial(half_sum - k, exact=True))
            * float(factorial(half_diff - k, exact=True))
        )
        out += (num / den) * np.power(rho, n - 2 * k)
    return out


def zernike_basis(
    rho: np.ndarray,
    theta: np.ndarray,
    max_order: int = 8,
) -> tuple[np.ndarray, list[tuple[int, int]]]:
    """Build orthonormal Zernike design matrix up to radial order max_order."""
    columns: list[np.ndarray] = []
    modes: list[tuple[int, int]] = []
    for n in range(max_order + 1):
        for m in range(-n, n + 1, 2):
            radial = zernike_radial(n, abs(m), rho)
            if m == 0:
                norm = math.sqrt(n + 1)
                col = norm * radial
            elif m > 0:
                norm = math.sqrt(2 * (n + 1))
                col = norm * radial * np.cos(m * theta)
            else:
                norm = math.sqrt(2 * (n + 1))
                col = norm * radial * np.sin(abs(m) * theta)
            columns.append(col)
            modes.append((n, m))
    return np.column_stack(columns), modes


def check_wavefront_zernike_strehl(
    opd_waves: np.ndarray | Sequence[Sequence[float]],
    *,
    mask: np.ndarray | None = None,
    px: np.ndarray | None = None,
    py: np.ndarray | None = None,
    reported_rms_waves: float | None = None,
    reported_pv_waves: float | None = None,
    reported_strehl: float | None = None,
    max_order: int = 8,
    fit_rel_tol: float = 1e-3,
    metric_rel_tol: float = 1e-3,
    strehl_tol: float = 0.03,
) -> dict[str, Any]:
    """Validate OPD pupil map finiteness, Zernike fit residual, and Marechal/Strehl ratio."""
    grid = np.asarray(opd_waves, dtype=float)
    if grid.ndim != 2 or grid.shape[0] < 4 or grid.shape[1] < 4:
        raise ValueError("opd_waves must be a 2D array with shape at least (4, 4)")
    ny, nx = grid.shape
    if px is None or py is None:
        xs = np.linspace(-1.0, 1.0, nx)
        ys = np.linspace(-1.0, 1.0, ny)
        px_grid, py_grid = np.meshgrid(xs, ys)
    else:
        px_grid = np.asarray(px, dtype=float)
        py_grid = np.asarray(py, dtype=float)
    rho_grid = np.hypot(px_grid, py_grid)
    theta_grid = np.arctan2(py_grid, px_grid)

    if mask is None:
        valid = (rho_grid <= 1.0 + 1e-9) & (~np.isnan(grid))
    else:
        valid = np.asarray(mask, dtype=bool)
    if int(np.sum(valid)) < 16:
        raise ValueError("Wavefront pupil mask contains fewer than 16 valid samples")

    w_vals = grid[valid]
    finite_ok = bool(np.all(np.isfinite(w_vals)))
    if not finite_ok:
        return {
            "oracle": "wavefront_zernike_strehl",
            "passed": False,
            "reason": "Non-finite OPD values inside active pupil",
        }

    rms_w = float(np.std(w_vals))
    pv_w = float(np.max(w_vals) - np.min(w_vals))
    design, modes = zernike_basis(rho_grid[valid], theta_grid[valid], max_order=max_order)
    coeffs, _, _, _ = np.linalg.lstsq(design, w_vals, rcond=None)
    recon = design @ coeffs
    w_norm = float(np.linalg.norm(w_vals))
    resid_norm = float(np.linalg.norm(w_vals - recon))
    fit_rel_residual = (resid_norm / w_norm) if w_norm > 1e-12 else resid_norm
    fit_ok = fit_rel_residual < fit_rel_tol

    strehl_marechal = float(math.exp(-((2.0 * math.pi * rms_w) ** 2)))
    strehl_pupil = float(abs(np.mean(np.exp(1j * 2.0 * math.pi * (w_vals - np.mean(w_vals))))) ** 2)

    rms_ok = True
    if reported_rms_waves is not None:
        rms_ok = _rel_error(float(reported_rms_waves), rms_w) <= metric_rel_tol
    pv_ok = True
    if reported_pv_waves is not None:
        pv_ok = _rel_error(float(reported_pv_waves), pv_w) <= metric_rel_tol

    strehl_ok = True
    marechal_regime = rms_w < 0.1
    if reported_strehl is not None:
        s_rep = float(reported_strehl)
        physical_s = math.isfinite(s_rep) and (0.0 <= s_rep <= 1.0 + 1e-6)
        if marechal_regime:
            strehl_ok = physical_s and abs(s_rep - strehl_marechal) <= strehl_tol
        else:
            strehl_ok = physical_s and abs(s_rep - strehl_pupil) <= strehl_tol

    return {
        "oracle": "wavefront_zernike_strehl",
        "passed": bool(finite_ok and fit_ok and rms_ok and pv_ok and strehl_ok),
        "valid_samples": int(np.sum(valid)),
        "zernike_mode_count": len(modes),
        "computed_rms_waves": rms_w,
        "computed_pv_waves": pv_w,
        "fit_rel_residual": fit_rel_residual,
        "strehl_marechal": strehl_marechal,
        "strehl_pupil": strehl_pupil,
        "marechal_regime": marechal_regime,
        "checks": {
            "finite_opd": finite_ok,
            "zernike_fit_ok": fit_ok,
            "rms_consistent": rms_ok,
            "pv_consistent": pv_ok,
            "strehl_consistent": strehl_ok,
        },
    }


# ---------------------------------------------------------------------------
# Oracle 5: MTF Physical & Circular-Aperture Diffraction Ceiling
# ---------------------------------------------------------------------------


def diffraction_mtf_circular(
    freqs_lpmm: Sequence[float] | np.ndarray,
    f_number: float,
    wavelength_um: float,
) -> tuple[np.ndarray, float]:
    """Exact incoherent diffraction-limited MTF for a circular aperture.

    Cutoff frequency is nu_c = 1 / (lambda_mm * F/#) in lp/mm.
    """
    if not (math.isfinite(f_number) and f_number > 0):
        raise ValueError("f_number must be positive and finite")
    if not (math.isfinite(wavelength_um) and wavelength_um > 0):
        raise ValueError("wavelength_um must be positive and finite")
    lambda_mm = float(wavelength_um) * 1e-3
    cutoff_lpmm = 1.0 / (lambda_mm * float(f_number))
    freqs = np.asarray(freqs_lpmm, dtype=float)
    s = freqs / cutoff_lpmm
    mtf = np.zeros_like(s, dtype=float)
    inside = (s >= 0.0) & (s < 1.0)
    si = s[inside]
    mtf[inside] = (2.0 / math.pi) * (np.arccos(si) - si * np.sqrt(1.0 - si * si))
    return mtf, cutoff_lpmm


def check_mtf_diffraction_bounds(
    freqs_lpmm: Sequence[float] | np.ndarray,
    mtf_tangential: Sequence[float] | np.ndarray,
    mtf_sagittal: Sequence[float] | np.ndarray,
    *,
    f_number: float,
    wavelength_um: float,
    huygens_tangential: Sequence[float] | np.ndarray | None = None,
    huygens_sagittal: Sequence[float] | np.ndarray | None = None,
    zero_tol: float = 1e-4,
    ceiling_tol: float = 1e-3,
    huygens_tol: float = 0.02,
) -> dict[str, Any]:
    """Validate MTF(0) == 1, non-negativity, diffraction ceiling, and optional Huygens match."""
    freqs = np.asarray(freqs_lpmm, dtype=float)
    mtf_t = np.asarray(mtf_tangential, dtype=float)
    mtf_s = np.asarray(mtf_sagittal, dtype=float)
    if (
        freqs.ndim != 1
        or freqs.size == 0
        or mtf_t.shape != freqs.shape
        or mtf_s.shape != freqs.shape
    ):
        raise ValueError("freqs_lpmm, mtf_tangential, and mtf_sagittal must be non-empty 1D arrays")
    finite_ok = bool(
        np.all(np.isfinite(freqs)) and np.all(np.isfinite(mtf_t)) and np.all(np.isfinite(mtf_s))
    )
    if not finite_ok or bool(np.any(freqs < 0.0)):
        return {
            "oracle": "mtf_diffraction_bounds",
            "passed": False,
            "reason": "Non-finite or negative MTF frequencies/values",
        }

    mtf_diff, cutoff_lpmm = diffraction_mtf_circular(freqs, f_number, wavelength_um)

    zero_indices = np.where(np.isclose(freqs, 0.0, atol=1e-12))[0]
    dc_ok = True
    dc_err = 0.0
    if zero_indices.size > 0:
        dc_err = max(
            float(np.max(np.abs(mtf_t[zero_indices] - 1.0))),
            float(np.max(np.abs(mtf_s[zero_indices] - 1.0))),
        )
        dc_ok = dc_err <= zero_tol

    min_mtf = float(min(np.min(mtf_t), np.min(mtf_s)))
    nonneg_ok = min_mtf >= -zero_tol

    excess_t = mtf_t - mtf_diff
    excess_s = mtf_s - mtf_diff
    max_excess = float(max(np.max(excess_t), np.max(excess_s)))
    ceiling_ok = max_excess <= ceiling_tol

    above_cutoff = freqs >= cutoff_lpmm * (1.0 + 1e-6)
    max_above_cutoff = (
        float(max(np.max(mtf_t[above_cutoff]), np.max(mtf_s[above_cutoff])))
        if np.any(above_cutoff)
        else 0.0
    )
    cutoff_ok = max_above_cutoff <= ceiling_tol

    huygens_ok = huygens_tangential is None and huygens_sagittal is None
    max_huygens_diff = None
    if huygens_tangential is not None and huygens_sagittal is not None:
        ht = np.asarray(huygens_tangential, dtype=float)
        hs = np.asarray(huygens_sagittal, dtype=float)
        if ht.shape != freqs.shape or hs.shape != freqs.shape:
            raise ValueError("Huygens MTF arrays must match freqs_lpmm shape")
        if np.all(np.isfinite(ht)) and np.all(np.isfinite(hs)):
            max_huygens_diff = float(max(np.max(np.abs(mtf_t - ht)), np.max(np.abs(mtf_s - hs))))
            huygens_ok = max_huygens_diff <= huygens_tol

    all_ok = finite_ok and dc_ok and nonneg_ok and ceiling_ok and cutoff_ok and huygens_ok
    return {
        "oracle": "mtf_diffraction_bounds",
        "passed": bool(all_ok),
        "cutoff_lpmm": cutoff_lpmm,
        "dc_error": dc_err,
        "min_mtf": min_mtf,
        "max_diffraction_excess": max_excess,
        "max_above_cutoff": max_above_cutoff,
        "max_huygens_diff": max_huygens_diff,
        "checks": {
            "finite": finite_ok,
            "dc_unity": dc_ok,
            "non_negative": nonneg_ok,
            "below_diffraction_ceiling": ceiling_ok,
            "cutoff_respected": cutoff_ok,
            "huygens_consistent": huygens_ok,
        },
    }


# ---------------------------------------------------------------------------
# Oracle 6: Passive Energy Conservation, NSC Shot Noise & Polarization Physicality
# ---------------------------------------------------------------------------

_PAULI = (
    np.array([[1.0, 0.0], [0.0, 1.0]], dtype=complex),
    np.array([[1.0, 0.0], [0.0, -1.0]], dtype=complex),
    np.array([[0.0, 1.0], [1.0, 0.0]], dtype=complex),
    np.array([[0.0, -1.0j], [1.0j, 0.0]], dtype=complex),
)


def fresnel_coefficients(
    n0: complex, n1: complex, theta_i_rad: float
) -> tuple[complex, complex, complex, complex]:
    """Exact complex Fresnel reflection/transmission amplitudes (rs, rp, ts, tp)."""
    c0 = complex(n0)
    c1 = complex(n1)
    cos_i = math.cos(theta_i_rad)
    sin_i = math.sin(theta_i_rad)
    cos_t = complex(np.sqrt(1.0 + 0.0j - (c0 * sin_i / c1) ** 2))
    if np.imag(c1 * cos_t) < 0.0:
        cos_t = -cos_t
    rs = (c0 * cos_i - c1 * cos_t) / (c0 * cos_i + c1 * cos_t)
    rp = (c1 * cos_i - c0 * cos_t) / (c1 * cos_i + c0 * cos_t)
    ts = (2.0 * c0 * cos_i) / (c0 * cos_i + c1 * cos_t)
    tp = (2.0 * c0 * cos_i) / (c1 * cos_i + c0 * cos_t)
    return rs, rp, ts, tp


def jones_to_mueller(jones: np.ndarray | Sequence[Sequence[complex]]) -> np.ndarray:
    """Convert a 2x2 Jones matrix to its 4x4 Mueller matrix."""
    j_mat = np.asarray(jones, dtype=complex)
    if j_mat.shape != (2, 2):
        raise ValueError("Jones matrix must have shape (2, 2)")
    out = np.zeros((4, 4), dtype=float)
    jh = j_mat.conj().T
    for a in range(4):
        for b in range(4):
            out[a, b] = 0.5 * float(np.real(np.trace(_PAULI[a] @ j_mat @ _PAULI[b] @ jh)))
    return out


def cloude_coherency_matrix(mueller: np.ndarray | Sequence[Sequence[float]]) -> np.ndarray:
    """Construct the 4x4 Hermitian Cloude coherency matrix H(M)."""
    m = np.asarray(mueller, dtype=float)
    if m.shape != (4, 4):
        raise ValueError("Mueller matrix must have shape (4, 4)")
    h = np.zeros((4, 4), dtype=complex)
    for a in range(4):
        for b in range(4):
            h += 0.25 * m[a, b] * np.kron(_PAULI[a], _PAULI[b].conj())
    return h


def check_mueller_physicality(
    mueller: np.ndarray | Sequence[Sequence[float]],
    *,
    check_passive: bool = True,
    eig_tol: float = 1e-12,
    passive_tol: float = 1e-9,
) -> dict[str, Any]:
    """Check Cloude coherency PSD (min_eig >= -1e-12) and passive transmittance <= 1."""
    m = np.asarray(mueller, dtype=float)
    if m.shape != (4, 4) or not bool(np.all(np.isfinite(m))):
        return {"passed": False, "reason": "Mueller matrix must be a finite 4x4 array"}
    h = cloude_coherency_matrix(m)
    min_eig = float(np.min(np.linalg.eigvalsh(h)))
    psd_ok = min_eig >= -eig_tol
    m00 = float(m[0, 0])
    diatt_norm = float(np.linalg.norm(m[0, 1:]))
    max_gain = m00 + diatt_norm
    passive_ok = (
        True if not check_passive else (m00 >= -passive_tol and max_gain <= 1.0 + passive_tol)
    )
    return {
        "passed": bool(psd_ok and passive_ok),
        "cloude_min_eig": min_eig,
        "m00": m00,
        "max_transmittance": max_gain,
        "checks": {"cloude_psd": psd_ok, "passive_gain": passive_ok},
    }


def check_stokes_physicality(
    stokes: Sequence[float] | np.ndarray, *, tol: float = 1e-9
) -> dict[str, Any]:
    """Check S0 >= 0 and sqrt(Q^2 + U^2 + V^2) <= S0 + tol."""
    s = np.asarray(stokes, dtype=float)
    if s.shape != (4,) or not bool(np.all(np.isfinite(s))):
        return {"passed": False, "reason": "Stokes vector must be a finite 4-vector"}
    s0 = float(s[0])
    pol_mag = float(np.linalg.norm(s[1:]))
    dop = (pol_mag / s0) if s0 > 0.0 else (0.0 if pol_mag <= tol else math.inf)
    passed = (s0 >= -tol) and (pol_mag <= s0 + tol)
    return {"passed": bool(passed), "S0": s0, "polarized_norm": pol_mag, "dop": dop}


def abeles_thin_film_rt(
    layers: Sequence[tuple[complex, float]],
    n_inc: complex,
    n_sub: complex,
    wavelength_nm: float,
    *,
    theta_i_rad: float = 0.0,
    polarization: str = "s",
) -> dict[str, Any]:
    """Exact multi-layer Abeles 2x2 transfer matrix for s or p polarization."""
    if polarization not in ("s", "p"):
        raise ValueError("polarization must be 's' or 'p'")
    if wavelength_nm <= 0 or not math.isfinite(wavelength_nm):
        raise ValueError("wavelength_nm must be positive and finite")
    c_inc = complex(n_inc)
    c_sub = complex(n_sub)
    snell = c_inc * math.sin(theta_i_rad)

    def _fields(n_val: complex) -> tuple[complex, complex]:
        # Carry the tangential electric and magnetic fields for unit amplitude.
        # Their ratio H/E would diverge at the p-polarized critical angle.
        if not n_val:
            raise ValueError("Refractive indices must be nonzero")
        cos_t = complex(np.sqrt(1.0 + 0.0j - (snell / n_val) ** 2))
        if np.imag(n_val * cos_t) < 0.0:
            cos_t = -cos_t
        return (1.0 + 0j, n_val * cos_t) if polarization == "s" else (cos_t, n_val)

    e0, h0 = _fields(c_inc)
    es, hs = _fields(c_sub)
    k0 = 2.0 * math.pi / float(wavelength_nm)
    m = np.eye(2, dtype=complex)
    for n_layer, d_nm in layers:
        e, h = _fields(complex(n_layer))
        kd = k0 * float(d_nm)
        delta = kd * e * h
        c_d = np.cos(delta)
        # sin(delta) / delta has a finite limit even for a grazing layer.
        factor = -1j * kd * (np.sin(delta) / delta if delta else 1.0)
        layer_m = np.array([[c_d, factor * e**2], [factor * h**2, c_d]], dtype=complex)
        m = m @ layer_m

    b, c = m @ np.array([es, hs])
    denom = h0 * b + e0 * c
    incident_flux = (e0.conjugate() * h0).real
    if incident_flux <= 0 or denom == 0:
        raise ValueError("Undefined incident flux or singular film boundary")
    r_tan = (h0 * b - e0 * c) / denom
    r_amp = -r_tan if polarization == "p" else r_tan
    t_amp = 2.0 * e0 * h0 / denom
    reflectance = float(abs(r_amp) ** 2)
    transmittance = float((es.conjugate() * hs).real / incident_flux * abs(t_amp) ** 2)
    return {
        "r": complex(r_amp),
        "t": complex(t_amp),
        "R": reflectance,
        "T": max(0.0, transmittance),
        "A": 1.0 - reflectance - max(0.0, transmittance),
    }


def check_energy_and_polarization(
    *,
    sequential_rt: Sequence[Mapping[str, float]] | None = None,
    nsc_flux: Mapping[str, Any] | None = None,
    mueller_matrices: Sequence[np.ndarray | Sequence[Sequence[float]]] | None = None,
    stokes_vectors: Sequence[Sequence[float] | np.ndarray] | None = None,
    rt_tol: float = 1e-9,
    nsc_tol: float = 1e-6,
    eig_tol: float = 1e-12,
    stokes_tol: float = 1e-9,
    shot_noise_ratio_bounds: tuple[float, float] = (0.65, 1.5),
) -> dict[str, Any]:
    """Verify passive energy conservation (seq/NSC + 1/sqrt(N)) and polarization physicality."""
    checks: dict[str, bool] = {}
    details: dict[str, Any] = {}

    if sequential_rt is not None:
        violations: list[dict[str, Any]] = []
        max_rt = 0.0
        for idx, sample in enumerate(sequential_rt):
            r_val = float(sample["R"])
            t_val = float(sample["T"])
            total = r_val + t_val
            if math.isfinite(total):
                max_rt = max(max_rt, total)
            ok = (
                math.isfinite(r_val)
                and math.isfinite(t_val)
                and -rt_tol <= r_val <= 1.0 + rt_tol
                and -rt_tol <= t_val <= 1.0 + rt_tol
                and total <= 1.0 + rt_tol
            )
            if not ok:
                violations.append({"index": idx, "R": r_val, "T": t_val, "R_plus_T": total})
        checks["sequential_rt_passive"] = len(sequential_rt) > 0 and not violations
        details["sequential_rt"] = {
            "count": len(sequential_rt),
            "max_R_plus_T": max_rt,
            "violations": violations,
        }

    if nsc_flux is not None:
        src = float(nsc_flux["source_flux"])
        det = float(nsc_flux["detector_flux"])
        ratio = (det / src) if (math.isfinite(src) and src > 0) else math.inf
        flux_ok = math.isfinite(ratio) and (-nsc_tol <= ratio <= 1.0 + nsc_tol)
        checks["nsc_flux_passive"] = flux_ok
        nsc_detail: dict[str, Any] = {"source_flux": src, "detector_flux": det, "ratio": ratio}
        if "samples" in nsc_flux:
            samples = sorted(nsc_flux["samples"], key=lambda item: float(item["n_rays"]))
            comparisons = []
            lo, hi = shot_noise_ratio_bounds
            for sample in samples[1:]:
                # Compare every measurement to the same baseline so a gradual
                # drift over a long sweep cannot compound between adjacent runs.
                n1, n2 = float(samples[0]["n_rays"]), float(sample["n_rays"])
                std1, std2 = float(samples[0]["std"]), float(sample["std"])
                expected = math.sqrt(n1 / n2) if n2 > n1 > 0 else math.inf
                observed = std2 / std1 if std1 > 0 else math.inf
                scale = observed / expected if expected > 0 else math.inf
                valid = all(math.isfinite(x) for x in (n1, n2, std1, std2, expected, scale))
                comparisons.append(
                    {
                        "n1": n1,
                        "n2": n2,
                        "observed_std_ratio": observed,
                        "expected_sqrt_ratio": expected,
                        "relative_scaling": scale,
                        "passed": valid and lo <= scale <= hi,
                    }
                )
            checks["nsc_shot_noise_scaling"] = bool(comparisons) and all(
                comparison["passed"] for comparison in comparisons
            )
            # Preserve the two-run summary and identify the first failing pair.
            if comparisons:
                nsc_detail["shot_noise"] = next(
                    (row for row in comparisons if not row["passed"]), comparisons[0]
                )
            nsc_detail["shot_noise_comparisons"] = comparisons
        details["nsc_flux"] = nsc_detail

    if mueller_matrices is not None:
        m_results = [
            check_mueller_physicality(m, eig_tol=eig_tol, passive_tol=rt_tol)
            for m in mueller_matrices
        ]
        checks["cloude_mueller_physical"] = bool(m_results) and all(r["passed"] for r in m_results)
        details["mueller"] = m_results

    if stokes_vectors is not None:
        s_results = [check_stokes_physicality(s, tol=stokes_tol) for s in stokes_vectors]
        checks["stokes_physical"] = bool(s_results) and all(r["passed"] for r in s_results)
        details["stokes"] = s_results

    return {
        "oracle": "energy_and_polarization",
        "passed": bool(checks) and all(checks.values()),
        "checks": checks,
        "details": details,
    }


def crosscheck_with_optics_prt(
    zemax_payload: Mapping[str, Any],
    optics_prt_payload: Mapping[str, Any],
    *,
    rt_tol: float = 1e-4,
    mueller_tol: float = 1e-4,
    paraxial_rel_tol: float = 1e-4,
) -> dict[str, Any]:
    """Cross-check Zemax observables against independent optics-prt-1.0 reference outputs."""
    checks: dict[str, bool] = {}
    diffs: dict[str, float] = {}

    for key in ("Rs", "Rp", "Ts", "Tp", "R", "T", "diattenuation"):
        if key in zemax_payload and key in optics_prt_payload:
            err = abs(float(zemax_payload[key]) - float(optics_prt_payload[key]))
            diffs[key] = err
            checks[f"prt_{key}_match"] = math.isfinite(err) and (err <= rt_tol)

    if "mueller" in zemax_payload and "mueller" in optics_prt_payload:
        m_z = np.asarray(zemax_payload["mueller"], dtype=float)
        m_p = np.asarray(optics_prt_payload["mueller"], dtype=float)
        if m_z.shape != (4, 4) or m_p.shape != (4, 4):
            raise ValueError("Mueller matrices for cross-check must have shape (4, 4)")
        max_diff = float(np.max(np.abs(m_z - m_p)))
        diffs["mueller_max_abs_diff"] = max_diff
        checks["prt_mueller_match"] = math.isfinite(max_diff) and (max_diff <= mueller_tol)

    for key in ("EFFL", "BFL", "WFNO"):
        if key in zemax_payload and key in optics_prt_payload:
            r_err = _rel_error(float(zemax_payload[key]), float(optics_prt_payload[key]))
            diffs[f"{key}_rel_error"] = r_err
            checks[f"prt_{key}_match"] = math.isfinite(r_err) and (r_err <= paraxial_rel_tol)

    return {
        "oracle": "optics_prt_crosscheck",
        "passed": bool(checks) and all(checks.values()),
        "checks": checks,
        "diffs": diffs,
    }


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def verify_zemax_job_results(results_or_job_dir: Mapping[str, Any] | str | Path) -> dict[str, Any]:
    """Run all applicable optical physics oracles on a sealed Zemax job or results dict."""
    receipt_verified = False
    if isinstance(results_or_job_dir, (str, Path)):
        job_dir = Path(results_or_job_dir)
        state = json.loads((job_dir / "state.json").read_text(encoding="utf-8"))
        results_path = job_dir / "results.json"
        if state.get("status") != "succeeded":
            raise ValueError(
                "Cannot verify oracles for non-succeeded job: " + str(state.get("status"))
            )
        expected_sha = state.get("results_sha256")
        if not isinstance(expected_sha, str) or not re.fullmatch(r"[0-9a-f]{64}", expected_sha):
            raise ValueError("Missing or invalid results_sha256 in state.json")
        if _sha256_file(results_path) != expected_sha:
            raise ValueError("Recorded Zemax results.json SHA-256 mismatch before oracle check")
        receipt_verified = True
        payload = json.loads(results_path.read_text(encoding="utf-8"))
    else:
        payload = dict(results_or_job_dir)

    reports: dict[str, Any] = {}
    if "parameter_readback" in payload and payload["parameter_readback"]:
        reports["parameter_readback"] = check_parameter_readback(payload["parameter_readback"])
    if "paraxial_prescription" in payload and "paraxial" in payload.get("analyses", {}):
        presc = payload["paraxial_prescription"]
        reports["paraxial_abcd"] = check_paraxial_abcd(
            presc["surfaces"],
            payload["analyses"]["paraxial"],
            n_object=float(presc.get("n_object", 1.0)),
            enpd=presc.get("enpd"),
            object_distance=float(presc.get("object_distance", math.inf)),
        )
    if "spot_verification" in payload:
        sv = payload["spot_verification"]
        reports["spot_rms_consistency"] = check_spot_rms_consistency(**sv)
    if "wavefront_verification" in payload:
        reports["wavefront_zernike_strehl"] = check_wavefront_zernike_strehl(
            **payload["wavefront_verification"]
        )
    if "mtf_verification" in payload:
        reports["mtf_diffraction_bounds"] = check_mtf_diffraction_bounds(
            **payload["mtf_verification"]
        )
    if "energy_polarization_verification" in payload:
        reports["energy_and_polarization"] = check_energy_and_polarization(
            **payload["energy_polarization_verification"]
        )
    if "optics_prt_reference" in payload and "optics_prt_zemax" in payload:
        reports["optics_prt_crosscheck"] = crosscheck_with_optics_prt(
            payload["optics_prt_zemax"], payload["optics_prt_reference"]
        )

    summary_checks = {name: bool(rep["passed"]) for name, rep in reports.items()}
    return {
        "passed": bool(summary_checks) and all(summary_checks.values()),
        "receipt_sha256_verified": receipt_verified,
        "checks": summary_checks,
        "reports": reports,
    }
