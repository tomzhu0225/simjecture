---
name: warp-lbm
description: Install and use the contributed NVIDIA Warp D2Q9 MRT lattice-Boltzmann cylinder-flow solver for 2D fluid wakes, force measurements and controlled rotation or stationary shape studies.
---

# Cylinder flow with Warp-LBM

Zifei Meng contributed this solver and its Re=100 validation records under
Apache-2.0. NVIDIA Warp compiles its Python kernels for CUDA or CPU execution.
This capability models isothermal, weakly compressible 2D hydrodynamics.

Use `simjecture install warp-lbm`, then `simjecture doctor --profile warp-lbm`
(which runs `examples/health_check.py`). The managed capability is
`warp-lbm-cylinder-1.0`. Its source and validation records are stored read-only
under `share/source`, with exact source and Warp/NumPy versions pinned in the
build record.

## Execution and measurements

Copy `examples/run_cylinder.py` into the project and run it with this
capability via `lab.run`. Parameters—including Reynolds number, grid
resolution, physical domain, rotation, shape, boundaries, and output folder—are
documented in [the interface guide](references/interface.md).

The driver writes `summary.json`, `forces.npz`, `forces.csv`, `fields.npz`, and
`evolution.png`. Use a fresh output folder for each run and load NPZ arrays
with NumPy rather than printing full time series into context. The summary
records source hashes, configuration, boundaries, time convention, precision,
units, and the statistical window. `fields.npz` stores a labeled final wake
crop (not the entire domain or a time average).

Time is `tU/D`, lengths are in cylinder diameters, and lift/drag are normalized
by `0.5*rho0*U^2*D` per unit span. Rotation is surface speed divided by inflow
speed. Force statistics average over complete lift periods (reporting when
periods are insufficient or flow is steady).

For quantitative studies, include grid, domain-size, low-Mach, and averaging-
window convergence checks (changing upstream distance at fixed outlet distance
requires adjusting total domain length). Read
[the validation and scope notes](references/validation.md) when planning
controls. Use `stage="exploration"` while calibrating and commit source-bound
methods before `stage="evidence"` runs; modified solver copies are supported
when their source identity and verification are recorded.
