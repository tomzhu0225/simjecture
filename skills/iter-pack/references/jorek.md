# JOREK guided setup

Upstream: https://github.com/iterorganization/JOREK
Reference revision: `4e79ba70cd2a910f9f2a792c9ffb4f074ab8fe90`.
Consult `docs/howto/running_jorek_for_the_first_time.md`,
`docs/compiling/compilation_and_libraries/`, `docs/diagnostics/`, and
`reg_tests/` directly inside the source checkout.

JOREK compiles per physics model. Record `Makefile.inc`, the selected model,
and `models/mod_settings` alongside the binary (`util/config.sh` documents the
build options). Toroidal harmonics and planes are configured at build/run time;
select harmonics appropriate to the target 3D instability.

Verify GNU/Intel compiler and MPI compatibility, HDF5 Fortran, BLAS/LAPACK,
ScaLAPACK, and the sparse solver (MUMPS or PaStiX) before building, scoping
toolchain paths to the build and launcher rather than global shell startup
files.

Start from an upstream regression or `intear` example matching your compiled
model, verify MPI rank/harmonic compatibility, and record mesh size, harmonics,
time steps, solver convergence, energy diagnostics, peak RSS, and wall time.

Use **Install with agent** in the Research tools panel to build and register a
working JOREK binary (with executable/config hashes, a small readiness check,
and analysis readers). Note that CHERAB-ITER only reads JOREK outputs and does
not include the JOREK solver binary.

## Build and sandbox notes

- **Reference demo (`examples/jorek_demo.py`):** Runs a GNU/OpenMPI/MUMPS
  `model600` build (256 poloidal elements, `n_tor=3`, `n_period=6`, `n_plane=4`,
  representing `n=0` and the `n=6` sine/cosine pair) for 3 normalized steps
  with 2 MPI ranks and 2 OpenMP threads, checking finite HDF5 output and
  circular cross-section area (`~pi m^2`).
- **MPI rank count:** A single MPI rank fails with `MPI_ERR_RANK` on the
  2-harmonic `model600` setup; launch with at least 2 MPI ranks.
- **Bubblewrap launcher paths:** `/usr/bin/mpirun` can point through `/etc/alternatives`
  which may be absent in an isolated namespace—stage the resolved MPI launcher
  inside the runtime, use `#!/usr/bin/sh` for shell wrappers (since `/bin` may
  not be mounted), and bundle shared libraries with a runtime `LD_LIBRARY_PATH`.
- **GNU linker dependencies:** Link against OpenBLAS (providing `daxpby`) and
  the HDF5 Fortran high-level library (`hdf5hl_fortran`) in addition to base
  BLAS and HDF5.
- **HDF5 metadata warnings:** Initialization can emit HDF5 metadata string-size
  warnings (`HDF5-DIAG`) while writing readable restart files; inspect restart
  metadata before running long restarts.
