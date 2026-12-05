# Local deployment

Use this guide to install or repair a local Optab runtime.

## License

Optab is distributed under GPL-3.0. The installer builds a pinned upstream
checkout into the gitignored `.runtime/` directory. Review the upstream license
before installing: <https://github.com/nombac/optab>.

## Install with Simjecture

Click **Install** in Research tools, or run:

```bash
uv run simjecture install optab
uv run simjecture doctor --profile optab
```

The installer provisions a compatible Fortran compiler, MPI-enabled HDF5,
OpenMPI, Python, and data-download dependencies into a managed environment (no
system scientific libraries or sudo required). Re-running on a healthy runtime
is a no-op; interrupted managed installs resume cleanly, while unmanaged
directories are left untouched. Pass `--dry-run` to preview the command or
`--source DIR` to build from an existing checkout at the pinned revision.

The bootstrap compiles Optab, downloads the van Hoof free-free Gaunt-factor
table and Optab's NIST level database, verifies all 4,278 expected ion groups,
and prepares a one-zone continuum hydrogen preflight input for the doctor check.

## Runtime layout

```text
.runtime/optab-1.3.1/
  bin/python
  bin/optab
  bin/mpi-launcher
  share/build-record.json
  share/preflight/          # complete Optab input/ tree for the doctor probe
```

`bin/python` provides `h5py`. `bin/mpi-launcher` uses the matching managed MPI
launcher with paths that work inside capability execution. Failed readiness
outputs remain in `.runtime/deployment/preflights/`.

Capability environment (sandbox paths):

- `OPTAB_EXECUTABLE=/opt/acs-capabilities/optab-1.3.1/bin/optab`
- `OPTAB_MPI_LAUNCHER=/opt/acs-capabilities/optab-1.3.1/bin/mpi-launcher`
- `OPTAB_PREFLIGHT_INPUT=/opt/acs-capabilities/optab-1.3.1/share/preflight`
- `OPTAB_MPI_RANKS=1`

Manual layouts remain valid if they match the capability descriptor. Rebuild
and requalify after compiler, MPI, HDF5, Optab source, or database changes.
