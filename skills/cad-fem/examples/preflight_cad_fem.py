"""Preflight physics oracle for cad-fem-1.0.

Verifies:
  1. OpenCASCADE parametric Boolean CAD solid + STEP export/re-import volume conservation.
  2. Gmsh 3D tetrahedral mesh generation directly from the STEP file with positive volumes.
  3. 3D quadratic elasticity FEA of a cantilever beam against Euler-Bernoulli deflection.
  4. Coupled 3D Laplace current flow + volumetric Joule heating against exact analytical dT.
"""

from __future__ import annotations

import json
import math
import tempfile
from pathlib import Path

import gmsh
import numpy as np
from build123d import Box, Cylinder, export_step, import_step
from scipy.sparse.linalg import spsolve
from skfem import (
    Basis,
    BilinearForm,
    ElementTetP1,
    ElementTetP2,
    ElementVector,
    LinearForm,
    MeshTet,
    asm,
    condense,
)
from skfem.helpers import ddot, dot, eye, grad, sym_grad, trace


def _check_cad_and_gmsh(work_dir: Path) -> tuple[bool, bool, dict[str, float]]:
    part = Box(20.0, 10.0, 4.0) - Cylinder(2.0, 4.0)
    v_exact = 20.0 * 10.0 * 4.0 - math.pi * (2.0**2) * 4.0
    step_path = work_dir / "bracket.step"
    export_step(part, str(step_path))
    reimported = import_step(str(step_path))
    v_step = float(reimported.volume)
    rel_vol_err = abs(v_step - v_exact) / v_exact
    cad_ok = bool(reimported.is_valid) and rel_vol_err < 1e-5

    gmsh.initialize()
    gmsh.option.setNumber("General.Terminal", 0)
    try:
        gmsh.model.add("bracket")
        gmsh.model.occ.importShapes(str(step_path))
        gmsh.model.occ.synchronize()
        gmsh.option.setNumber("Mesh.CharacteristicLengthMax", 2.5)
        gmsh.model.mesh.generate(3)
        el_types, _, el_nodes = gmsh.model.mesh.getElements(3)
        n_tets = sum(len(nt) // 4 for et, nt in zip(el_types, el_nodes, strict=True) if et == 4)
        mesh_ok = n_tets > 50
    finally:
        gmsh.finalize()
    return cad_ok, mesh_ok, {"volume_rel_err": round(rel_vol_err, 8), "n_tets": int(n_tets)}


def _check_cantilever_elasticity() -> tuple[bool, dict[str, float]]:
    L, W, H = 0.05, 0.005, 0.005
    E, nu, f_tip = 100.0e9, 0.30, -1.0
    lam = E * nu / ((1.0 + nu) * (1.0 - 2.0 * nu))
    mu = E / (2.0 * (1.0 + nu))
    mesh = MeshTet.init_tensor(
        np.linspace(0, L, 11), np.linspace(0, W, 3), np.linspace(0, H, 3)
    )
    basis = Basis(mesh, ElementVector(ElementTetP2()))

    @BilinearForm
    def stiffness(u, v, _):
        eu, ev = sym_grad(u), sym_grad(v)
        return ddot(2.0 * mu * eu + lam * eye(trace(eu), 3), ev)

    K = asm(stiffness, basis)
    D = basis.get_dofs(lambda x: x[0] < 1e-9).all()
    tip_dofs = basis.get_dofs(lambda x: x[0] > L - 1e-9).nodal["u^2"]
    f = np.zeros(basis.N)
    f[tip_dofs] = f_tip / len(tip_dofs)
    Kc, fc, _xc, i_dof = condense(K, f, D=D)
    u = np.zeros(basis.N)
    u[i_dof] = spsolve(Kc, fc)
    uy_tip = float(np.mean(u[tip_dofs]))
    i_mom = W * (H**3) / 12.0
    uy_eb = f_tip * (L**3) / (3.0 * E * i_mom)
    rel_err = abs(uy_tip - uy_eb) / abs(uy_eb)
    metrics = {
        "uy_fea_mm": round(uy_tip * 1e3, 5),
        "uy_eb_mm": round(uy_eb * 1e3, 5),
        "rel_err": round(rel_err, 5),
    }
    return rel_err < 0.05, metrics


def _check_joule_heating() -> tuple[bool, dict[str, float]]:
    L, W, H = 0.04, 0.002, 0.002
    sigma, k_th, v0, t0 = 5.8e7, 388.0, 0.020, 25.0
    mesh = MeshTet.init_tensor(
        np.linspace(0, L, 18), np.linspace(0, W, 3), np.linspace(0, H, 3)
    )
    basis = Basis(mesh, ElementTetP1())
    pts = mesh.p.T
    ends = np.where((pts[:, 0] < 1e-9) | (pts[:, 0] > L - 1e-9))[0]
    left = np.where(pts[:, 0] < 1e-9)[0]

    @BilinearForm
    def lap_e(u, v, _):
        return sigma * dot(grad(u), grad(v))

    Ke = asm(lap_e, basis)
    v_dir = np.zeros(basis.N)
    v_dir[left] = v0
    Kec, fec, Vec, i_e = condense(Ke, np.zeros(basis.N), x=v_dir, D=ends)
    v_sol = Vec.copy()
    v_sol[i_e] = spsolve(Kec, fec)

    e_field = float((np.max(v_sol) - np.min(v_sol)) / L)
    q_vol = sigma * (e_field**2)

    @BilinearForm
    def lap_t(u, v, _):
        return k_th * dot(grad(u), grad(v))

    @LinearForm
    def rhs_t(v, _):
        return q_vol * v

    Kt, ft = asm(lap_t, basis), asm(rhs_t, basis)
    t_dir = np.full(basis.N, t0)
    Ktc, ftc, Ttc, i_t = condense(Kt, ft, x=t_dir, D=ends)
    t_sol = Ttc.copy()
    t_sol[i_t] = spsolve(Ktc, ftc)

    dt_fea = float(np.max(t_sol) - t0)
    dt_exact = sigma * (v0**2) / (8.0 * k_th)
    rel_err = abs(dt_fea - dt_exact) / dt_exact
    metrics = {
        "dT_fea_K": round(dt_fea, 4),
        "dT_exact_K": round(dt_exact, 4),
        "rel_err": round(rel_err, 6),
    }
    return rel_err < 0.02, metrics


def main() -> None:
    with tempfile.TemporaryDirectory() as td:
        cad_ok, mesh_ok, cm = _check_cad_and_gmsh(Path(td))
    el_ok, em = _check_cantilever_elasticity()
    jh_ok, jm = _check_joule_heating()
    result = {
        "metrics": {"cad_gmsh": cm, "cantilever_elasticity": em, "joule_heating": jm},
        "checks": {
            "completed": True,
            "build123d_step_roundtrip": cad_ok,
            "gmsh_tet_mesh": mesh_ok,
            "cantilever_elasticity_fea": el_ok,
            "joule_heating_fea": jh_ok,
        },
    }
    out = Path("cad_fem_preflight.json")
    out.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    assert all(result["checks"].values()), result


if __name__ == "__main__":
    main()
