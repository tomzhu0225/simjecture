# WarpX hybrid PIC

Reference for `picmi.HybridPICSolver` in WarpX 26.12 (includes the electron
energy equation and RKF45/RK4 substep fixes added across 26.08–26.12).

## Model scope

WarpX hybrid PIC advances kinetic ion macroparticles with neutralizing,
inertialess fluid electrons. Total current comes from Ampere's law without
displacement current, electron current subtracts kinetic ion and external
currents, electric fields follow generalized Ohm's law, and magnetic fields
advance via Faraday's law:

```text
E = -(Je x B + grad(Pe)) / (e ne) + eta J - eta_h laplacian(J).
```

This removes electron-Debye, electron-plasma-frequency, and light-wave CFL
limits, while omitting electron inertia, kinetic electron distributions, and
electron-scale diffusion regions.

## PICMI construction and units

Construct `picmi.HybridPICSolver(grid=..., ...)` and add only kinetic ion
species (do not add a synthetic kinetic-electron species):

- `Te`: reference electron temperature in eV (required).
- `n0`: reference density in `m^-3` (required whenever `gamma != 1`; pass
  explicitly for clarity).
- `gamma`: electron pressure exponent (`1` for isothermal; default `5/3`).
- `n_floor`: density floor in `m^-3` used in `1/ne` terms—verify it does not
  dominate the measurement region.
- `plasma_resistivity`: scalar or expression in `ohm m` (variables `rho`, `J`, `t`).
- `plasma_hyper_resistivity`: scalar or expression in `ohm m^3`.
- `substeps`: even number of magnetic-field RK4 substeps per particle timestep
  (odd values are rounded up by WarpX).
- `use_rkf45` and tolerance arguments: optional adaptive magnetic-field
  substepping (record tolerances and accepted step counts).

Use a collocated grid (`warpx_grid_type="collocated"`) and linear particle
shape, verifying the native setting in `warpx_used_inputs_file`. Hybrid PIC
supports a single mesh level (no AMR). Initialize divergence-compatible
magnetic fields and check initial force/current balance numerically.

## Timestep and field substeps

Verify ion-push, resistive-diffusion, Hall/whistler, and source timescales.
Because the magnetic field typically evolves faster than the ions, check
convergence with `substeps` or RKF45 tolerances over the full measurement
window, recording both the particle timestep and the effective field substep.

## Diagnostics and interpretation

- Preserve `warpx_used_inputs_file` to record the hybrid solver, electron
  closure, density floor, resistivity/hyper-resistivity, grid type, particle
  shape, and substep settings.
- Deposited `J` in hybrid mode can report kinetic-ion current rather than total
  current; derive total current from `curl(B)/mu0` (and electron current from
  WarpX's displacement-current diagnostic). Triangulate flux-transfer rates
  with compatible field and flux estimators.
- Check realized dimensionless transport regimes from output density, field,
  length, speed, and resistivity rather than from nominal inputs alone.
- For 2D XZ diagnostics, use `examples/openpmd_xz_reader.py`
  (`density_floor_statistics`) after converting ion `rho` (`C m^-3`) to number
  density via the charge state, reporting floor occupancy over both the full
  mesh and the target measurement region.
- For external FEM fields, also read
  [external FEM fields](external-fem-fields.md).
