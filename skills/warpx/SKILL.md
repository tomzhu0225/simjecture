---
name: warpx
description: Author, tune, and diagnose particle-in-cell plasma simulations with WarpX 26.12 PICMI (`warpx-cpu-26.12` and `warpx-cuda-openpmd-26.12`).
---

# WarpX 26.12 PICMI

Use this skill for kinetic, electromagnetic, or hybrid particle-in-cell
simulations running under `warpx-cpu-26.12` (8-thread OpenMP CPU; all 6
geometries `1D/2D/3D/RZ/RCYLINDER/RSPHERE`, `EB=ON`, `FFT=ON`, `QED=ON`, plus
standalone `warpx.*` CLI binaries) or `warpx-cuda-openpmd-26.12` (single-GPU
**Python-only 2D CUDA**: `WARPX_DIMS=2`, `EB=OFF`, `FFT=OFF`, `QED=OFF`,
`MPI=OFF`, no standalone `warpx.*` CLI binaries, HDF5 openPMD enabled).

- For photon emission and absorption, read `references/radiation.md`.
- For importing external CAD/FEM device fields, read
  `references/external-fem-fields.md`.

## Execution workflow

Run PICMI scripts through `lab.run` with workspace-relative paths (e.g.,
`probe.py`, not `/work/probe.py`; the sandbox mounts the workspace at `/work`
at runtime):

```python
lab.run(
    "program.py",
    args=[...],
    capability="warpx-cuda-openpmd-26.12",  # or "warpx-cpu-26.12"
    inputs=[...],
    outputs=[...],
    stage="exploration",
)
```

- Use `stage="exploration"` while authoring, debugging, or calibrating inputs.
  Commit the frozen source, input/runtime identity, and validation receipts via
  `lab.method` before running `stage="evidence"`. Use `lab.analyze` for
  postprocessing.
- Arguments pass directly to the capability Python interpreter without a shell.
  The standard Python environment does not include `pywarpx`; run `pywarpx`
  scripts with the WarpX capability and use standard Python for standalone
  postprocessing.
- Under the default Bubblewrap backend, runs have no network, host home, or
  writes outside `/work`. Read `references/gpu-launch-tuning.md` before GPU
  runs (`warpx-cuda-openpmd-26.12` is non-MPI, Python-only 2D without EB/FFT/QED).
- **AMReX GPU VRAM arena guard:** Always set `warpx_amrex_the_arena_init_size`
  (e.g. `536870912` for 512 MiB) on `picmi.Simulation(...)` for small/medium 2D
  CUDA runs; omitting it causes AMReX to pre-allocate 75% of GPU VRAM (~15+ GB).
- Direct CLI / host sessions outside `lab.run` can run PICMI scripts with the
  capability Python (`WARPX_PYTHON` or `skills/warpx/scripts/run_local_cuda.sh`).
- Preflight health checks are cached per capability build; skip redundant
  import/CUDA/openPMD smokes when `capability_preflight` is healthy.

## Recommended steps

1. Define observables, controls, geometry, field model, boundaries, species
   distributions, and time-integration scheme (read
   `references/time-integration.md` for electromagnetic runs and
   `references/2d-xz-commissioning.md` for 2D Cartesian runs).
2. Build a small exploratory anchor that exercises the intended physics and
   diagnostics, emitting a compact JSON summary with quantitative `metrics` and
   named booleans under `checks` (covering representation, physics controls,
   boundaries, diagnostics, and numerical regime).
3. Inspect the generated `warpx_used_inputs_file` and raw outputs to verify
   charge/current/force balance, energy conservation, boundaries, particle
   loading, and resolution/timestep convergence.
4. Keep the verified driver source immutable and parameterize sweeps and
   controls via CLI arguments or config files; recommit via `lab.method` after
   any source change.
5. Analyze raw HDF5/openPMD and reduced-diagnostic files via workspace scripts
   rather than terminal logs.

## References

- `references/picmi-interface.md`: PICMI object construction, units, and WarpX
  26.12 keyword rules.
- `references/2d-xz-commissioning.md`: 2D Cartesian `[x, z]` coordinate
  conventions, field-source distinctions, and equilibrium checks.
- `references/diagnostics.md`: openPMD/HDF5 field and particle outputs, strict
  2D XZ reader invariants, reduced energy budgets, and in-situ MultiFabs.
- `references/time-integration.md`: explicit and implicit evolve schemes, CFL
  rules, and CUDA implicit-solver notes.
- `references/hybrid-pic.md`: kinetic-ion / fluid-electron `HybridPICSolver`
  model scope, units, field substepping, and diagnostics.
- `references/numerical-risks.md`: targeted PIC numerical checks.
- `references/resource-scaling.md`: estimating compute/storage cost and
  choosing CPU vs. GPU capabilities.
- `references/cpu-launch-tuning.md`: MPI guard and OpenMP thread/affinity
  benchmarking on CPU.
- `references/gpu-launch-tuning.md`: CUDA stack verification and GPU block-size
  benchmarking.
- `references/local-cuda-deployment.md`: installing or repairing the local 2D
  CUDA/openPMD runtime and troubleshooting build failures.
- `references/external-fem-fields.md`: importing external CAD/FEM device fields
  and verifying receiving-grid discrete curls.
- `references/radiation.md`: collisional bremsstrahlung emission/absorption and
  available Seltzer–Berger tables.
- `references/native-rz-development.md`: optional developer guide for custom
  native-RZ C++ builds, axis regularity, and RNG restart continuity.

## Examples and scripts

- `examples/minimal_smoke.py`: one-step 1D (`Cartesian1DGrid`) CPU-only neutral-plasma wiring smoke test (requires `warpx-cpu-26.12`, not the 2D CUDA runtime).
- `examples/implicit_em_smoke.py`: one-step 2D theta-implicit EM wiring check.
- `examples/openpmd_field_smoke.py`: one-step 2D openPMD/HDF5 field write/read
  preflight check (cached by the harness).
- `examples/native_cli_smoke.py`: two-step native AMReX plotfile check for
  standalone CUDA builds setting `WARPX_EXECUTABLE` and
  `WARPX_PREFLIGHT_INPUT`.
- `examples/openpmd_xz_reader.py`: strict 2D XZ openPMD reader normalizing
  arrays to `(z, x)`, computing SI staggered coordinates, density-floor
  occupancy, and periodic unwrapped interpolation.
- `scripts/reduced_energy_budget.py`: sandbox-safe reader for single-level
  `FieldEnergy` + `ParticleEnergy` reduced diagnostics (selects total columns
  by exact header to avoid double-counting components).
- Host/operator tools (run on the host, not inside the capability sandbox):
  - `scripts/bootstrap_local_cuda.sh`: builds the pinned CUDA 12.4, non-MPI
    HDF5, openPMD, and 2D WarpX runtime (auto-fetches the pinned WarpX 26.12
    commit unless `--source` is supplied).
  - `scripts/run_local_cuda.sh`: host launcher for `.runtime/warpx-cuda-openpmd`.
  - `scripts/probe_local_cuda.py`: verifies CUDA-aware AMReX, CuPy kernel
    execution, and openPMD HDF5 round-trip after deployment.
  - `scripts/benchmark_cpu_threads.py` & `scripts/benchmark_gpu.py`: isolated
    OpenMP thread and CUDA block-size scaling harnesses.

Official WarpX 26.12 documentation:

- <https://warpx.readthedocs.io/en/latest/usage/python.html>
- <https://warpx.readthedocs.io/en/latest/usage/parameters.html>
- <https://warpx.readthedocs.io/en/latest/usage/workflows/analysis.html>
