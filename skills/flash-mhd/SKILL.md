---
name: flash-mhd
description: Run and analyze user-built FLASH magnetohydrodynamics and extended-MHD simulations, including adaptive time stepping, HDF5 diagnostics, MPI tuning, and local deployment.
---

# FLASH MHD

Use this skill to run a user-built FLASH executable registered as a capability
(or hosted tool). Keep source access compliant with the FLASH license; no
FLASH source or binary is bundled with Simjecture.

## Execution workflow

- Confirm that the active study advertises the FLASH capability and that its
  compiled simulation unit includes the required solver, geometry, EOS,
  transport terms, and I/O (runtime switches cannot enable units omitted at
  setup time).
- Keep programs, parameter files, analysis scripts, and outputs inside the
  workspace, recording executable digest, compiled units, parameter file,
  launcher settings, and analysis hashes.
- Run exploratory checks, timing pilots, and input fixes with
  `lab.run(..., capability=NAME, stage="exploration")`. Commit the frozen
  source, inputs, and controls via `lab.method` before `stage="evidence"` runs.
- Inspect authorized local source read-only to verify interfaces and numerical
  implementations; place new problem files or patches in a separate workspace.

## Recommended steps

1. **Choose the fluid model.** Read [model validity](references/model-validity.md)
   to decide whether ideal MHD, resistive MHD, Hall/extended MHD, or a kinetic
   instrument matches the physics.
2. **Start with an affordable adaptive-CFL pilot.** Use the solver's adaptive
   timestep and read [adaptive stepping](references/adaptive-time-stepping.md)
   if timestep limits dominate wall time. The bundled
   [runtime smoke](examples/runtime_smoke.py) tests MPI execution and HDF5
   readback on a user-supplied parameter file.
3. **Benchmark MPI/OpenMP scaling before production runs.** Run short timing
   pilots (`stage="exploration", purpose="timing"`) at target resolution to
   separate startup/checkpoint overhead from evolution cost and leave wall-time
   and disk margin:
   - For single-node Open MPI, use `SIMJECTURE_MPI_HELPER` with `--ranks`.
   - When an execution pool is configured, reserve matching CPUs via
     `lab.run(resources=...)`; for local studies without a pool, omit `machine`
     and `resources` and use the capability's launcher without oversubscribing.
   - Compare timestep and rank settings on fields and observables over a
     representative physical window (PRoot collectives can hang at higher rank
     counts even when small smokes pass).
4. **Verify representation and freeze.** Check geometry, coordinates, units,
   boundaries, active physics terms, diagnostics, and resolution controls, then
   freeze the driver and generate evidence runs from raw HDF5 outputs.
5. **Run controls and refinement checks.** Test mesh/timestep convergence and
   applicable controls before adjudication; escalate to a kinetic or hybrid
   solver if required physics fall outside the fluid closure.

## References and examples

- [Guided studies](references/guided-studies.md): anchor reproduction, HDF5
  reader verification, timing pilots, and analysis workflow.
- [Cell-center flux paths](examples/coordinate_paths.py): quadrature helper for
  uniform 2D Cartesian cell-centered magnetic fields (returns the average
  potential across the two central rows; uniform Cartesian grids only).
- [Execution and output](references/execution-output.md): `-par_file` launch,
  provenance, HDF5/CSV reading, and failure diagnostics.
- [Mesh and restart controls](references/mesh-and-restart.md): leaf-block
  inspection, restart continuity, and version porting.
- [Hosted HDF5 analysis](references/hosted-analysis.md): scratch I/O,
  raw-output archives, and 2D magnetic-field plotting.
- [Model validity](references/model-validity.md): ideal, resistive, and
  Hall/extended MHD scope and verification checks.
- [Local deployment](references/local-deployment.md): building and registering
  a local FLASH runtime.
- [Private install overlay](references/private-install.md): configuring
  `simjecture install flash` with a local overlay or licensed source.
- [Runtime smoke](examples/runtime_smoke.py): executable, MPI, and HDF5
  readback check for a supplied FLASH test parameter file.

Official resources:

- <https://flash.rochester.edu/site/flashcode/>
- <https://flash.rochester.edu/site/flashcode/user_support.html>
- <https://flash.rochester.edu/site/flashcode/user_support/flash_ug_devel.pdf>
