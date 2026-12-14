"""Deterministic optical physics preflight for Zemax OpticStudio oracles.

Exercises a Fraunhofer N-BK7/N-SF2 achromatic doublet, a Cooke triplet (SK16/F2/SK16),
and a single-layer MgF2 quarter-wave AR coating across all 6 verification oracles in
conjecture_solver.zemax_oracles (plus optics-prt-1.0 cross-check invariants).
"""

from __future__ import annotations

import json
import math
import sys
from pathlib import Path

import numpy as np

from conjecture_solver.zemax_oracles import (
    abeles_thin_film_rt,
    check_energy_and_polarization,
    check_mtf_diffraction_bounds,
    check_parameter_readback,
    check_paraxial_abcd,
    check_spot_rms_consistency,
    check_wavefront_zernike_strehl,
    compute_paraxial_abcd,
    crosscheck_with_optics_prt,
    diffraction_mtf_circular,
    fresnel_coefficients,
    jones_to_mueller,
)

# Refractive indices at F (486.13 nm), d (587.56 nm), C (656.27 nm) from Schott catalog.
GLASS_INDEX = {
    "N-BK7": {"F": 1.522376, "d": 1.516800, "C": 1.514322},
    "N-SF2": {"F": 1.661261, "d": 1.647689, "C": 1.642097},
    "N-SK16": {"F": 1.627556, "d": 1.620411, "C": 1.617272},
    "F2": {"F": 1.632081, "d": 1.620040, "C": 1.615032},
}


def _doublet_surfaces(band: str) -> list[dict[str, float | bool]]:
    """Cemented Fraunhofer achromatic doublet (f ~ 100 mm, ENPD = 25 mm, f/4)."""
    n_crown = GLASS_INDEX["N-BK7"][band]
    n_flint = GLASS_INDEX["N-SF2"][band]
    return [
        {"radius": 61.47, "thickness": 6.0, "n": n_crown, "is_stop": True, "semidiameter": 12.5},
        {"radius": -44.64, "thickness": 2.5, "n": n_flint},
        {"radius": -129.94, "thickness": 0.0, "n": 1.0},
    ]


def _cooke_triplet_surfaces(band: str = "d") -> list[dict[str, float | bool]]:
    """Classic Cooke triplet (N-SK16 / F2 / N-SK16, internal stop at flint rear)."""
    n_pos = GLASS_INDEX["N-SK16"][band]
    n_neg = GLASS_INDEX["F2"][band]
    return [
        {"radius": 22.01, "thickness": 3.26, "n": n_pos},
        {"radius": -435.76, "thickness": 6.01, "n": 1.0},
        {"radius": -22.21, "thickness": 1.00, "n": n_neg},
        {"radius": 20.29, "thickness": 4.75, "n": 1.0, "is_stop": True, "semidiameter": 5.0},
        {"radius": 79.68, "thickness": 2.95, "n": n_pos},
        {"radius": -18.40, "thickness": 0.0, "n": 1.0},
    ]


def run_preflight() -> dict[str, object]:
    # 1) Parameter read-back fidelity check.
    readback = check_parameter_readback(
        {"R1_mm": 61.47, "d1_mm": 6.0, "material_1": "N-BK7"},
        {"R1_mm": 61.47, "d1_mm": 6.0, "material_1": "n-bk7"},
    )

    # 2) Paraxial ABCD oracle on Fraunhofer doublet (F, d, C) + Cooke triplet.
    d_doublet = compute_paraxial_abcd(_doublet_surfaces("d"), enpd=25.0)
    f_doublet = compute_paraxial_abcd(_doublet_surfaces("F"), enpd=25.0)
    c_doublet = compute_paraxial_abcd(_doublet_surfaces("C"), enpd=25.0)
    doublet_oracle = check_paraxial_abcd(_doublet_surfaces("d"), d_doublet)
    chromatic_shift_rel = abs(f_doublet["EFFL"] - c_doublet["EFFL"]) / abs(d_doublet["EFFL"])

    triplet_ref = compute_paraxial_abcd(_cooke_triplet_surfaces("d"))
    triplet_oracle = check_paraxial_abcd(_cooke_triplet_surfaces("d"), triplet_ref)

    # 3) Raw ray-trace intercept vs IAS_Spot RMS consistency.
    angles = np.linspace(0.0, 2.0 * math.pi, 32, endpoint=False)
    radii = np.array([0.002, 0.004, 0.006])
    x_rays = np.concatenate([r * np.cos(angles) for r in radii])
    y_rays = np.concatenate([r * np.sin(angles) for r in radii])
    rms_true = float(np.sqrt(np.mean(x_rays**2 + y_rays**2)))
    geo_true = float(np.max(np.hypot(x_rays, y_rays)))
    spot_oracle = check_spot_rms_consistency(
        x_rays,
        y_rays,
        rms_true,
        reported_geo_spot_radius=geo_true,
        reported_vignetted_fraction=0.0,
    )

    # 4) Wavefront error, Zernike fit residual, and Marechal/Strehl consistency.
    axis = np.linspace(-1.0, 1.0, 49)
    px, py = np.meshgrid(axis, axis)
    rho = np.hypot(px, py)
    theta = np.arctan2(py, px)
    z_spherical = 0.04 * (6.0 * rho**4 - 6.0 * rho**2 + 1.0)
    z_coma = 0.02 * (3.0 * rho**3 - 2.0 * rho) * np.cos(theta)
    opd = np.where(rho <= 1.0, z_spherical + z_coma, np.nan)
    valid = ~np.isnan(opd)
    w_rms = float(np.std(opd[valid]))
    phase_err = 2.0 * math.pi * (opd[valid] - np.mean(opd[valid]))
    strehl_exact = float(abs(np.mean(np.exp(1j * phase_err))) ** 2)
    wfe_oracle = check_wavefront_zernike_strehl(
        opd,
        reported_rms_waves=w_rms,
        reported_pv_waves=float(np.max(opd[valid]) - np.min(opd[valid])),
        reported_strehl=strehl_exact,
    )

    # 5) MTF physical & circular-aperture diffraction ceiling at F/# = WFNO, lambda = 0.58756 um.
    f_num = float(d_doublet["WFNO"])
    wl_um = 0.58756
    freqs = np.linspace(0.0, 500.0, 51)
    mtf_diff, cutoff = diffraction_mtf_circular(freqs, f_num, wl_um)
    mtf_t = np.where(freqs == 0.0, 1.0, 0.96 * mtf_diff)
    mtf_s = np.where(freqs == 0.0, 1.0, 0.98 * mtf_diff)
    mtf_oracle = check_mtf_diffraction_bounds(
        freqs, mtf_t, mtf_s, f_number=f_num, wavelength_um=wl_um
    )

    # 6) Fresnel/Abeles MgF2 quarter-wave AR coating + Cloude Mueller + optics-prt cross-check.
    n_mgf2 = 1.38
    n_bk7 = GLASS_INDEX["N-BK7"]["d"]
    d_qw_nm = 587.56 / (4.0 * n_mgf2)
    ar_s = abeles_thin_film_rt(
        [(n_mgf2, d_qw_nm)], 1.0, n_bk7, 587.56, theta_i_rad=0.0, polarization="s"
    )
    rs, rp, _, _ = fresnel_coefficients(1.0 + 0.0j, n_bk7 + 0.0j, math.radians(30.0))
    m_fresnel = jones_to_mueller(np.diag([rs, rp]))
    energy_pol = check_energy_and_polarization(
        sequential_rt=[{"R": ar_s["R"], "T": ar_s["T"]}],
        nsc_flux={
            "source_flux": 100.0,
            "detector_flux": 94.5,
            "samples": [{"n_rays": 10000, "std": 0.020}, {"n_rays": 40000, "std": 0.010}],
        },
        mueller_matrices=[m_fresnel],
        stokes_vectors=[[1.0, 0.6, 0.2, 0.1]],
    )
    prt_xcheck = crosscheck_with_optics_prt(
        {"R": ar_s["R"], "T": ar_s["T"], "EFFL": d_doublet["EFFL"], "mueller": m_fresnel.tolist()},
        {"R": ar_s["R"], "T": ar_s["T"], "EFFL": d_doublet["EFFL"], "mueller": m_fresnel.tolist()},
    )

    checks = {
        "parameter_readback": bool(readback["passed"]),
        "doublet_paraxial_abcd": bool(doublet_oracle["passed"]),
        "doublet_achromatic_balance": bool(chromatic_shift_rel < 0.01),
        "cooke_triplet_paraxial_abcd": bool(triplet_oracle["passed"]),
        "cooke_triplet_petzval_flattening": bool(
            abs(triplet_ref["petzval_radius"]) > 2.0 * abs(triplet_ref["EFFL"])
        ),
        "spot_rms_consistency": bool(spot_oracle["passed"]),
        "wavefront_zernike_strehl": bool(wfe_oracle["passed"]),
        "mtf_diffraction_bounds": bool(mtf_oracle["passed"]),
        "energy_and_polarization": bool(energy_pol["passed"]),
        "mgf2_ar_reflection_suppressed": bool(ar_s["R"] < 0.015),
        "optics_prt_crosscheck": bool(prt_xcheck["passed"]),
    }
    return {
        "preflight_checks": checks,
        "metrics": {
            "doublet_effl_d_mm": d_doublet["EFFL"],
            "doublet_bfl_d_mm": d_doublet["BFL"],
            "doublet_wfno": f_num,
            "doublet_fc_chromatic_rel_shift": chromatic_shift_rel,
            "triplet_effl_mm": triplet_ref["EFFL"],
            "triplet_petzval_radius_mm": triplet_ref["petzval_radius"],
            "mtf_cutoff_lpmm": cutoff,
            "mgf2_ar_reflectance": ar_s["R"],
            "mgf2_ar_rt_conservation_err": abs(ar_s["R"] + ar_s["T"] - 1.0),
        },
    }


def main() -> None:
    payload = run_preflight()
    if len(sys.argv) > 1:
        Path(sys.argv[1]).write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(payload, indent=2))
    assert all(payload["preflight_checks"].values()), payload["preflight_checks"]


if __name__ == "__main__":
    main()
