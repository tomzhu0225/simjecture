# Local CPU launch tuning

Use this guide to benchmark OpenMP thread counts and affinity for a frozen
WarpX PICMI program and argument list.

## Guard MPI first

Query the loaded AMReX library before launching under MPI:

```bash
python -c "import amrex.space2d as a; print(a.Config.have_mpi, a.Config.have_omp)"
```

Use `mpiexec` only when `have_mpi` is `True`. On a non-MPI AMReX wheel,
`mpiexec -n N` launches independent duplicate runs that overwrite the same
files.

## Benchmark procedure

- Pass the program's exact argument list after `--` (the harness varies only
  the OpenMP environment) and require at least one nonempty completion artifact
  via `--required-path`.
- Size the workload so initialization is a small share of elapsed time, hold
  source, arguments, random-seed policy, output cadence, and inputs fixed, and
  set BLAS/OpenBLAS threads to 1 to avoid nested oversubscription.
- Inspect the required validation artifacts alongside wall time before adopting
  a thread setting.

Run from the repository root with a fresh output directory:

```bash
.runtime/warpx-cpu/bin/python skills/warpx/scripts/benchmark_cpu_threads.py \
  --python .runtime/warpx-cpu/bin/python \
  --program /absolute/path/to/candidate.py \
  --output artifacts/warpx-cpu-scaling-YYYYMMDD \
  --threads 1,4,8 --repeats 2 --affinity close --places cores \
  --required-path relative/program/completion.json \
  -- <exact candidate-program arguments>
```

The harness writes per-run logs, `runs.csv`, and `summary.json`. Rebenchmark
when changing the executable, program, grid, distributions, interactions,
diagnostics, or host.
