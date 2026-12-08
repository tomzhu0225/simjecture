"""Deterministic Simjecture preflight for optics-prt-1.0."""

from __future__ import annotations

import importlib.metadata
import json
import math
import sys
from pathlib import Path

import numpy as np
import skfem
import trimesh
from optiland.optic import Optic


def _fresnel_complex(n0: complex, n1: complex, theta_i: float) -> tuple[complex, complex]:
    cos_i = math.cos(theta_i)
    sin_i = math.sin(theta_i)
    cos_t = np.sqrt(1.0 + 0.0j - (n0 * sin_i / n1) ** 2)
    if np.imag(n1 * cos_t) < 0:
        cos_t = -cos_t
    rs = (n0 * cos_i - n1 * cos_t) / (n0 * cos_i + n1 * cos_t)
    rp = (n1 * cos_i - n0 * cos_t) / (n1 * cos_i + n0 * cos_t)
    return complex(rs), complex(rp)


def _jones_to_mueller(jones: np.ndarray) -> np.ndarray:
    paulis = [
        np.array([[1, 0], [0, 1]], dtype=complex),
        np.array([[1, 0], [0, -1]], dtype=complex),
        np.array([[0, 1], [1, 0]], dtype=complex),
        np.array([[0, -1j], [1j, 0]], dtype=complex),
    ]
    out = np.zeros((4, 4), dtype=float)
    jh = jones.conj().T
    for a in range(4):
        for b in range(4):
            out[a, b] = 0.5 * np.real(np.trace(paulis[a] @ jones @ paulis[b] @ jh))
    return out


def _cloude_min_eig(mueller: np.ndarray) -> float:
    paulis = [
        np.array([[1, 0], [0, 1]], dtype=complex),
        np.array([[1, 0], [0, -1]], dtype=complex),
        np.array([[0, 1], [1, 0]], dtype=complex),
        np.array([[0, -1j], [1j, 0]], dtype=complex),
    ]
    h = np.zeros((4, 4), dtype=complex)
    for a in range(4):
        for b in range(4):
            h += 0.25 * mueller[a, b] * np.kron(paulis[a], paulis[b].conj())
    return float(np.min(np.linalg.eigvalsh(h)))


def _abeles_lossless_conservation(n_film: float, n_sub: float, d_nm: float, lam_nm: float) -> float:
    k0 = 2.0 * math.pi / lam_nm
    delta = k0 * n_film * d_nm
    m00 = math.cos(delta)
    m01 = -1j * math.sin(delta) / n_film
    m10 = -1j * n_film * math.sin(delta)
    m11 = math.cos(delta)
    denom = m00 + m01 * n_sub + m10 + m11 * n_sub
    r = (m00 + m01 * n_sub - m10 - m11 * n_sub) / denom
    t = 2.0 / denom
    return abs((abs(r) ** 2 + n_sub * abs(t) ** 2) - 1.0)


def main() -> None:
    out_path = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("optics_prt_preflight.json")
    rs, rp = _fresnel_complex(1.0 + 0.0j, 2.87 + 6.62j, math.radians(45.0))
    j_mirror = np.diag([rs, rp])
    m_mirror = _jones_to_mueller(j_mirror)
    r_s_abs, r_p_abs = abs(rs) ** 2, abs(rp) ** 2
    diatt_single = abs(r_s_abs - r_p_abs) / (r_s_abs + r_p_abs)

    # Crossed-azimuth 90-degree mirror pair: J_pair = R90 * J_m * R90^T * J_m = diag(rs*rp, rp*rs)
    j_crossed = np.diag([rp, rs]) @ j_mirror
    m_crossed = _jones_to_mueller(j_crossed)
    diatt_crossed = float(np.linalg.norm(m_crossed[0, 1:]) / m_crossed[0, 0])

    min_eig = _cloude_min_eig(m_mirror)
    tmm_err = _abeles_lossless_conservation(1.46, 1.52, 180.0, 1064.0)
    optic = Optic()
    optiland_ver = importlib.metadata.version("optiland")
    mesh = trimesh.creation.icosphere(subdivisions=1)
    sk_mesh = skfem.MeshTri()

    payload = {
        "checks": {
            "completed": True,
            "optiland_import": bool(
                optic is not None
                and bool(optiland_ver)
                and len(mesh.faces) > 0
                and sk_mesh.nelements > 0
            ),
            "fresnel_metal_conductor": bool(0.70 < r_s_abs < 0.95 and 0.55 < r_p_abs < r_s_abs),
            "cloude_mueller_psd": bool(min_eig >= -1e-12),
            "abeles_tmm_conservation": bool(tmm_err < 1e-12),
            "crossed_azimuth_compensation": bool(diatt_single > 0.05 and diatt_crossed < 1e-12),
        },
        "metrics": {
            "optiland_version": optiland_ver,
            "rh_45deg_Rs": r_s_abs,
            "rh_45deg_Rp": r_p_abs,
            "single_mirror_diattenuation": diatt_single,
            "crossed_pair_diattenuation": diatt_crossed,
            "cloude_min_eig": min_eig,
            "abeles_rt_conservation_err": tmm_err,
        },
    }
    out_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(payload, indent=2))
    assert all(payload["checks"].values())


if __name__ == "__main__":
    main()
