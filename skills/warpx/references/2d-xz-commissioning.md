# Cartesian 2D XZ conventions and checks

Read this reference before authoring a 2D Cartesian WarpX simulation.

## Coordinate contract

- `Cartesian2DGrid` vectors use `[x, z]`: `number_of_cells=[Nx, Nz]`,
  `lower_bound=[xmin, zmin]`, `upper_bound=[xmax, zmax]`. The second grid axis
  is `z` (even where inherited PICMI internals name the second slot `y`).
- Use parser variables `x` and `z` in 2D expressions; `y` is the ignorable
  out-of-plane spatial direction while vector fields and velocities retain all
  three components `(x, y, z)`.
- Derive physical coordinates from `mf.mesh("x")` and `mf.mesh("z")` (never
  from array indices alone), inspecting centering and guard cells per component
  and testing extraction on an asymmetric analytic field.
- MultiFab vector directions (`Direction.x=0`, `Direction.y=1`, `Direction.z=2`)
  are physical components, distinct from 2D array axes. Use
  `simulation.fields.get("Bfield_fp", dir=Direction.y, level=0)` (preferred over
  deprecated `MultiFabWrapper.to_numpy()`); iterate boxes with interior slices
  explicitly, and on CUDA builds copy device arrays to host (`cupy.asnumpy(...)`
  or `mf.to_xp()`) before NumPy/SciPy analysis.

## Initial-state and physics checks

Evaluate your analytic initialization independently before stepping, then
confirm the realized WarpX state and write quantitative metrics alongside
named booleans (`{"metrics": {...}, "checks": {...}}`):

- **Interior placement & ordering:** Verify zeros, reversals, extrema,
  interfaces, and sources sit inside the domain with adequate boundary
  clearance and expected ordering.
- **Balances & boundaries:** Check discrete divergence, charge neutrality,
  current balance (`curl(B)/mu0` vs. `sum_s(q_s n_s v_s)`), multi-species
  pressure/force balance, and periodic-seam continuity (values and required
  derivatives must match on paired periodic faces).
- **Units & proper velocity:** Report densities in SI (`m^-3`, multiplying
  `cm^-3` by `1e6` once) labeled by species; convert temperature to eV via
  `k_B * T / e` (never `T_K / e`); verify parser expressions are dimensionless
  where required. Remember PICMI `momentum_expressions` take proper velocity
  `gamma * v` in `m/s` (see `picmi-interface.md`), checking `|v| < c` first.
- **Resolution & active controls:** Verify smallest relevant physical scales
  are resolved in cells and particles, inspect `warpx_used_inputs_file` for
  realized boundaries, distributions, fields, collisions, timestep, and seeds,
  and verify active mechanisms (collisions, drives, injection) produce a
  measurable effect rather than relying on input flags alone.

## Field-source distinctions

- **`AnalyticInitialField`** initializes grid fields via WarpX external-grid
  controls (`Ex_expression`..`Bz_expression`; see `picmi-interface.md`). In
  WarpX 26.12 this invokes initial divergence cleaning whose MLMG projection
  rejects `open` field boundaries; pass `warpx_do_initial_div_cleaning` if
  needed, or choose a boundary-compatible topology rather than silently
  switching boundaries.
- **`ConstantAppliedField` / `AnalyticAppliedField`** apply external fields
  directly to particles (`E_ext_particle_*`, `B_ext_particle_*`) and are
  separate from self-consistent mesh fields (their bounds are ignored in WarpX
  26.12). When using applied fields, specify whether observables measure the
  self-consistent, applied, or total field.
- Periodic, reflecting, absorbing, open, and Silver–Mueller boundaries do not
  inject sustained drive; add an explicit source/injection mechanism when
  testing a driven system.

## Diagnostic triangulation and convergence

Where practical, cross-check the primary observable with two independent
estimators (e.g., local field vs. time derivative of magnetic flux), tracking
features continuously from their initial locations. Change one fidelity axis at
a time in convergence sweeps while holding physics, estimators, and seeds
fixed, and verify realized collisionality, resistivity, temperature, and
density from outputs rather than nominal input parameters alone.
