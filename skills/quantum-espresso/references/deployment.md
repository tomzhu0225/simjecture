# Deployment

Run from a Simjecture source checkout on Linux x86_64 or an existing WSL2
x86_64 distribution:

```bash
uv sync --frozen
uv run simjecture install quantum-espresso --jobs 1
uv run simjecture doctor --profile quantum-espresso
```

To register an existing HPC/module/Spack QE 7.x installation without downloading
the conda-forge environment:

```bash
uv run simjecture install quantum-espresso --source /path/to/qe-7.x
uv run simjecture doctor --profile quantum-espresso
```

On Windows, either invoke those commands inside WSL with
`wsl -d <distribution> -- bash --noprofile --norc` (using Linux paths) or run
the PowerShell wrapper `scripts/deploy_qe.ps1`, which converts the checkout
path, selects a Linux-native runtime prefix when needed, and calls the same
installer and doctor. Optional PowerShell arguments: `-RuntimeBase` (absolute
Linux path), `-Uv` (Linux `uv` executable), `-ApplicationEnvironment` (existing
Linux application venv), and `-BubblewrapDirectory` (Linux directory containing
`bwrap` if outside `PATH`). The wrapper preserves existing prefixes and never
migrates an existing runtime.

The Micromamba bootstrap pulls exclusively from `conda-forge` with strict
channel priority, pinning QE 7.4 build `hac89879_0` and recording URLs,
package hashes, and binary hashes in `share/build-record.json`. Re-running on a
healthy runtime reuses it; interrupted managed installs resume cleanly, while
unmanaged directories and mismatched profiles are rejected.

Reserve at least **3 GiB** free space for a first install (**1 GiB** for
repair) on both the Linux filesystem and, on WSL, the backing Windows volume
holding the distribution VHD. Keep `TMPDIR` and package caches on a volume with
adequate space; a project-local `.runtime` symlink can point to isolated
storage on another filesystem.

The default install uses a single-process CPU MPI build (`OMP_NUM_THREADS=1`,
`OPENBLAS_NUM_THREADS=1`) and requires no Docker daemon. `doctor` runs the
capability preflight through the configured execution backend and reports any
missing Bubblewrap/namespace prerequisites.

## Prerequisite checks and remedies

Run the checked deployment wrapper on Linux x86_64 or WSL2 x86_64 to verify
prerequisites before creating runtime directories or installing QE:

```bash
bash skills/quantum-espresso/scripts/deploy.sh --project-root "$PWD"
```

Before creating runtime directories/links or invoking the installer, it checks:

| Requirement | Remedy when missing or unusable |
|---|---|
| Linux x86_64, Bash, coreutils, util-linux (`findmnt`) | Use supported Linux/WSL2; install the distribution packages before retrying. The Windows wrapper checks for an existing WSL2 distribution and gives `wsl --list --verbose` / `-Distribution` guidance. |
| Working uv executable | Follow the Simjecture [base installation](../../../docs/getting-started/installation.md), add uv to PATH, or pass `--uv /absolute/path/to/uv` (PowerShell `-Uv`). |
| Existing application Python >=3.11 and locked packages | Prepare the application with `uv sync --frozen`. For an existing external environment set `UV_PROJECT_ENVIRONMENT=/absolute/environment/path` (PowerShell `-ApplicationEnvironment`). |
| Bubblewrap and working user namespaces | Install the distribution's `bubblewrap` package (Debian/Ubuntu: `sudo apt install bubblewrap`), or pass `--bubblewrap-dir /existing/bin`. The core doctor probes user namespaces and package versions; contact your administrator if host policy restricts user namespaces. |
| Linux-native runtime filesystem and sufficient storage | Choose `--runtime-base /absolute/linux/path`, preserve the physical Windows space reserves above, and retry once space is available. |

## Python interpreter selection

The wrapper requires an existing Simjecture application environment (created
with `uv sync --frozen`) and resolves the bootstrap Python in this order:

1. `SIMJECTURE_BOOTSTRAP_PYTHON=/absolute/path/to/python` (fails immediately if
   set to an invalid path).
2. `UV_PROJECT_ENVIRONMENT/bin/python` (fails immediately if
   `UV_PROJECT_ENVIRONMENT` is nonempty but lacks an executable `bin/python`;
   relative paths resolve against the checkout).
3. `.venv/bin/python` inside the checkout.
4. `python3` on `PATH` (for bootstrap fallback only; `deploy.sh` still verifies
   the prepared application environment and runs core `doctor` with Bubblewrap
   checks before installing QE).

Quote paths that contain spaces. When no explicit `UV_PROJECT_ENVIRONMENT` is
set, `deploy.sh` binds `uv` to the resolved `ENV/bin/python` environment.

QE, OpenMPI, the runtime Python, and its numerical libraries are installed by
the bootstrap from `conda-forge` (requiring network access and cache space).
Pseudopotentials are fetched and hash-verified separately per case. Before
running calculations, complete research-plan confirmation
([research-plan.md](research-plan.md)).
