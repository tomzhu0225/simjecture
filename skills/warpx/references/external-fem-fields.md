# Importing fields from a CAD/FEM device model

Use this guide when a WarpX simulation consumes electromagnetic fields exported
from an external FEM solver (for example, Elmer). Verify your target WarpX
build's supported dimensionality and field-import options first (the packaged
`warpx-cuda-openpmd-26.07` runtime is 2D; 3D field imports require a 3D build).

## Define the coupling scope

- Specify whether the import represents an initial field, a static background
  field, a time-dependent drive, or two-way plasma–conductor coupling, and
  record separate device and plasma timestamps along with which current paths
  (coils, feeds, return conductors) are included.
- Track what is and is not modeled in WarpX: FEM circuit coupling does not add
  plasma-to-circuit feedback, and CAD overlays in visualization do not create
  absorbing solid boundaries unless embedded boundaries or particle sinks are
  configured in WarpX.

## Verify the receiving discrete field

- Keep coordinate origin, right-handed basis, array/component order, staggering,
  and units consistent (`B` in tesla, vector potential `A` in Wb/m), rotating
  both coordinates and vector components together.
- Verify that the receiving grid's **discrete curl** of an imported vector
  potential `A` reproduces the FEM magnetic field `B` (recovered FEM nodal `A`,
  elemental `B`, and interpolated `B` generally do not commute with a Cartesian
  curl). One reliable static-field workflow samples face fluxes, projects them
  to a divergence-free field, reconstructs edge `A`, exports nodal `A`, and
  measures the discrete-curl discrepancy inside WarpX.
- Run a short empty-domain test first to separate field-import behavior from
  plasma evolution: inspect both initial and first-step diagnostics (some
  native paths write step 0 before adding external sources), compare full
  vector components across the inference region, verify static fields stay
  stationary, and check inductive `E` fields for time-dependent drives.
- Identify unresolved near-conductor cells and document any spatial exclusion
  masks clearly.

## Plasma diagnostics and interrupted runs

- Keep field-import, source-off, timestep/substep, grid, particle-count,
  density-floor, and domain-size controls distinct; re-check convergence
  whenever device geometry changes.
- Report density-floor occupancy inside the measurement region (flux estimates
  below the density floor are unreliable), and verify particle-moment units,
  averaging stencils, and openPMD time/step attributes on your exact WarpX
  build before combining density and velocity arrays.
- If plasma enters near-conductor cells, report the overlap explicitly and
  distinguish whole-cell solid-corner masks from particle-wall impact tallies.
- For interrupted long runs, record both the requested end time and the last
  completed diagnostic timestamp, check live process/job status before retrying,
  and store compact JSON metric records with input/output hashes alongside raw
  volumes.
