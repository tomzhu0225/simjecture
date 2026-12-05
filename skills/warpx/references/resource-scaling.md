# Resource scaling

Estimate compute and storage cost before launching large runs. In explicit PIC,
particle work scales with `cells * macroparticles_per_cell * species * steps`,
while field work scales with `cells * components * solver_iterations * steps`.
Full particle dumps and frequent mesh snapshots dominate disk usage—keep raw
dumps sparse and pair them with compact reduced diagnostics.

Start with the smallest run that exercises the target geometry, species,
solver, boundaries, and diagnostics, then scale one fidelity axis at a time.

## Choosing between CPU and GPU capabilities

- `warpx-cpu-26.07`: 8-thread OpenMP CPU runtime (multi-dimensional).
- `warpx-cuda-openpmd-26.07`: single-GPU non-MPI 2D CUDA runtime with HDF5
  openPMD output.

Read `cpu-launch-tuning.md` or `gpu-launch-tuning.md` before long sweeps, and
benchmark a short pilot with your actual workload rather than assuming GPU is
always faster. Allocate your compute budget to the fidelity axis that most
limits the target observable, and record a resource limit clearly if a proposed
run exceeds available wall time or memory.
