---
name: cad-fem
description: Parametric OpenCASCADE 3D CAD (`build123d`), tetrahedral meshing (`gmsh` + `meshio`), and 3D structural/electro-thermal/magnetic FEA (`scikit-fem`) (`cad-fem-1.0`).
---

# CAD & Multiphysics FEM (`cad-fem-1.0`)

Use this capability for end-to-end scriptable parametric 3D CAD modeling (ISO-10303 STEP
and STL exchange), 3D tetrahedral meshing, and coupled structural, electro-thermal, and
magnetostatic finite-element analysis in a single isolated Python runtime.

## Provisioned Runtime

- Capability ID: `cad-fem-1.0`
- Install: `simjecture install cad-fem`
- Verify: `simjecture doctor --profile cad-fem`
- Key packages: `build123d`, `gmsh`, `meshio`, `scikit-fem`, `trimesh`, `scipy`, `numpy`, `pyvista`

## Recommended Workflow

1. Run `examples/preflight_cad_fem.py` first to confirm OpenCASCADE STEP round-trip
   volume conservation, Gmsh 3D tetrahedral meshing, 3D cantilever linear elasticity FEA,
   and coupled 3D electric-potential + volumetric Joule-heating thermal FEA.
2. Author moving mechanical sub-parts in pivot-local coordinate frames, validate every
   solid (`shape.is_valid` and `shape.volume > 0`), and export both `.step` (for Gmsh FEA)
   and `.stl` (for `mujoco-mbd-1.0` multibody dynamics and visualization).
3. Always map vector elasticity Dirichlet/Neumann conditions through `basis.nodal_dofs`
   rather than assuming interleaved vs. blocked DOF ordering in `scikit-fem`.

## Reference Guidance

Read `references/electromechanical-multiphysics.md` for CAD-to-Gmsh handoff rules,
headless `libGLU.so.1` handling, nonlinear steel $B(H)$ magnetostatics, Holm contact
resistance coupling, and non-LTE arc-chute boundary conditions.
