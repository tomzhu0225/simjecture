# Resource scaling

Estimate compute and storage cost before launching large runs. In explicit PIC,
particle work scales with `cells * macroparticles_per_cell * species * steps`,
while field work scales with `cells * components * solver_iterations * steps`.
Full particle dumps and frequent mesh snapshots dominate disk usage—keep raw
dumps sparse and pair them with compact reduced diagnostics.

Start with the smallest run that exercises the target geometry, species,
solver, boundaries, and diagnostics, then scale one fidelity axis at a time.

## Choosing between CPU and GPU capabilities

- `warpx-cpu-26.12`: 8-thread OpenMP CPU runtime (all 6 geometries, `EB`/`FFT`/`QED`,
  plus standalone `warpx.*` CLI binaries).
- `warpx-cuda-openpmd-26.12`: single-GPU non-MPI Python-only 2D CUDA runtime
  (`EB=OFF`, `FFT=OFF`, `QED=OFF`, HDF5 openPMD output).

Read `cpu-launch-tuning.md` or `gpu-launch-tuning.md` before long sweeps, and
benchmark a short pilot with your actual workload rather than assuming GPU is
always faster. Allocate your compute budget to the fidelity axis that most
limits the target observable, and record a resource limit clearly if a proposed
run exceeds available wall time or memory.
