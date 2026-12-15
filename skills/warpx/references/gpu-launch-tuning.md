# Local CUDA launch and tuning

Use this guide to verify and tune GPU launches for a frozen 2D WarpX PICMI
program on a local NVIDIA GPU (`warpx-cuda-openpmd-26.12` is non-MPI, Python-only
2D with `EB=OFF`, `FFT=OFF`, `QED=OFF`, and HDF5 openPMD diagnostics).

## Verify the CUDA stack

Check all three layers rather than relying on `nvidia-smi` alone:

1. `nvidia-smi` reports the GPU and usable driver.
2. A CUDA allocation and kernel succeed.
3. AMReX reports `have_gpu=True` and `gpu_backend=CUDA`.

On WSL, put `/usr/lib/wsl/lib` first in `LD_LIBRARY_PATH` so the WSL driver
`libcuda` takes precedence over container/Ubuntu stubs.

Set `warpx_amrex_the_arena_init_size` on GPU `picmi.Simulation` instances
(for example, 256 MiB as a starting allocation) and monitor peak VRAM before
scaling up.

Test the local runtime launcher:

```bash
skills/warpx/scripts/run_local_cuda.sh -c \
  "import amrex.space2d as a; print(a.Config.have_gpu, a.Config.gpu_backend)"
```

Expected output is `True CUDA`. See `local-cuda-deployment.md` for
installation/repair and `examples/openpmd_field_smoke.py` for openPMD readback.

## Benchmarking GPU decomposition

Create a JSON file containing complete candidate-program argument lists that
vary only the launch parameter being tuned (keeping physics inputs and
diagnostics fixed):

```json
{
  "cases": [
    {"label": "case-a", "argv": ["--max-grid-size", "64"]},
    {"label": "case-b", "argv": ["--max-grid-size", "0"]}
  ]
}
```

Run the sweep from the repository root:

```bash
skills/warpx/scripts/run_local_cuda.sh \
  skills/warpx/scripts/benchmark_gpu.py \
  --python .runtime/warpx-cuda-openpmd/bin/python \
  --program /absolute/path/to/candidate.py \
  --cases /absolute/path/to/campaign-cases.json \
  --output artifacts/warpx-gpu-scaling-YYYYMMDD \
  --repeats 2 \
  --required-path relative/program/completion.json
```

The harness verifies CUDA-enabled AMReX, runs each case in an isolated
directory, checks `--required-path`, and records argv, wall time, WarpX evolve
time, and GPU identity. Benchmark against CPU for your actual workload rather
than assuming GPU is always faster, and rebenchmark after changing the program,
diagnostics, runtime, or GPU.
