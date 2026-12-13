# Deploy runtime profiles

Runtime profiles install solvers into project-local, Git-ignored directories under
`.runtime/` and expose them to the numerical execution backend (Bubblewrap by
default; see [restricted hosts](restricted-containers.md) if namespaces are
unavailable). Doctor probes verify installation health only; scientific
commissioning happens inside each study.

## Core

From a source checkout, synchronize the locked Python environment and verify the
scientific packages plus Bubblewrap namespace isolation:

```bash
uv sync --frozen
uv run simjecture install core
```

Python 3.11 or newer, `uv`, and the operating-system Bubblewrap package remain
host prerequisites. The package manager installs NumPy, SciPy, Matplotlib,
pandas, HTTPX, and Pydantic from the project lock.

## WarpX CPU

Install the pinned Conda environment at `.runtime/warpx-cpu` and execute its
one-step 2D openPMD field preflight:

```bash
uv run simjecture install warpx-cpu
```

The installer discovers Micromamba or Mamba, consumes
`environments/warpx-cpu.yml`, loads the versioned capability manifest, and runs
the manifest-declared program through Bubblewrap. Repeating the command against
a healthy runtime performs no installation. It will not overwrite an unhealthy
existing directory; `--repair` is accepted only for an identifiable
Conda-managed CPU prefix.

## WarpX CUDA/openPMD

CUDA deployment compiles an audited WarpX checkout for the local GPU and is
therefore more expensive and hardware-specific:

```bash
uv run simjecture install warpx-cuda \
  --source /absolute/path/to/pinned/warpx-26.07 \
  --jobs 8
```

The installer requires the exact source revision declared by the deployment
skill before invoking its pinned bootstrap. The bootstrap verifies the CUDA
backend and an HDF5 openPMD round trip; the capability doctor then executes the
manifest's field-diagnostic smoke inside the sandbox. `--arch 89` can override
GPU architecture detection when necessary.

CUDA repair is deliberately not performed in place. Move an unhealthy runtime
and its dependency prefixes aside so their previous identity remains available
for audit, then perform a fresh build.

## FLASH MHD

FLASH is operator-supplied. Obtain the source from the
[official FLASH Center](https://flash.rochester.edu/site/flashcode/coderequest.html),
review its license, and supply your own private copy (Simjecture does not download
or redistribute FLASH).

Register the local application-specific executable under the Git-ignored
runtime path named by its capability descriptor. Include a build record, an
operator-prepared inexpensive parameter file, and all sibling binaries or
records in `identity_files`. The generic deployment procedure and required
operator tests are documented in
`skills/flash-mhd/references/local-deployment.md`.

Once the local runtime exists, verify it without changing it:

```bash
uv run simjecture doctor --profile flash
```

To build from your licensed Git repository or local source tree:

```bash
uv run simjecture install flash \
  --repository git@github.com:<you>/<your-private-flash>.git \
  --git-ref <tag-or-commit>
```

or `--source /absolute/path/to/FLASH`. Set `FLASH_SETUP_ARGS`, `FLASH_OBJDIR`,
and `FLASH_PREFLIGHT_PARFILE` in the environment. A Git-ignored overlay can
store those defaults. See `skills/flash-mhd/references/private-install.md`.

The cached probe verifies the MPI launcher and reads a fresh HDF5 output file.

## Equation of state

Frankfurt FEOS 16.7 computes electron and ion QEOS thermodynamics
(`simjecture install feos`, `simjecture doctor --profile feos`). The installer
verifies the published GPLv3 source archive, builds the query adapter, and runs an
aluminium smoke probe. Supply traced material parameters for your target material
when building tables. See `skills/eos/references/local-deployment.md` and
`skills/eos/references/feos.md`.

The **Material EOS builder** (`simjecture install material-eos`,
`simjecture doctor --profile material-eos`) adds versioned material profiles,
calibration, domain checks, and FLASH IONMIX4 export. See
[building material EOS tables](material-eos.md) for model selection and validation.

atoMEC, Singularity-EOS, and M-ANEOS are optional instruments. The installer
clones the pinned upstream revision into a Git-ignored runtime, compiles any
query driver, and runs a smoke probe. Host prerequisites are Git and
Python 3.12 or 3.11; Singularity-EOS also needs `g++`, and M-ANEOS needs
`gfortran` and `make`.

```bash
uv run simjecture install atomec
uv run simjecture install singularity-eos
uv run simjecture install m-aneos
```

Repeating a command against a healthy runtime performs no installation. It will
not overwrite an unhealthy existing directory; `--repair` is accepted only for
an installer-managed prefix. `--source` may supply an already cloned tree at
the pinned revision. See `skills/eos/references/local-deployment.md`.

## Opacity tables

Optab is optional and GPL-3.0 licensed, computing radiative opacity tables from an
external abundance file. The installer clones the pinned revision, builds the
MPI/HDF5 executable, fetches the Gaunt-factor and NIST databases required by the
doctor probe, and writes a one-zone continuum hydrogen input. Host prerequisites
are Git, Python 3.12 or 3.11, `h5pfc`, and an MPI launcher.

```bash
uv run simjecture install optab
```

The probe copies the prepared input tree, launches Optab, and verifies HDF5 output.
See `skills/opacity/references/local-deployment.md`.

## Atomic physics

FAC is an optional atomic-structure and rates tool with a GPL-3.0 core.
`uv run simjecture install fac` provisions managed dependencies and builds
the pinned SFAC, SCRM, and SPOL command-line interfaces. `--source` can provide
an existing checkout, which is copied into the managed build tree.

The hydrogen probe verifies execution and table units, and the bundled LTE helper
generates E1/M1 line spectra. See `skills/atomic-physics/references/local-deployment.md`
and `skills/atomic-physics/references/execution-output.md`.

## Quantum ESPRESSO

Quantum ESPRESSO 7.4 is an optional plane-wave DFT runtime on Linux and WSL2
x86_64, installable from **Research tools** (**Materials & radiation → Quantum
ESPRESSO**) or via the CLI:

```bash
uv run simjecture install quantum-espresso --jobs 1
uv run simjecture doctor --profile quantum-espresso
```

The installer provisions the SHA-256-locked `conda-forge` environment at
`.runtime/quantum-espresso-7.4` and verifies `pw.x`, `dos.x`, `bands.x`, and
`projwfc.x`. Use `--repair` to cleanly rebuild an unhealthy managed prefix.
On Windows, run `scripts/deploy_qe.ps1` (which auto-detects the default WSL2
distribution and places `.runtime` on a Linux-native filesystem). For mirror or
offline environments, set `SIMJECTURE_CONDA_FORGE_MIRROR`,
`SIMJECTURE_MICROMAMBA_URL` (or `SIMJECTURE_MICROMAMBA`),
`SIMJECTURE_QE_PACKAGE_CACHE`, and `SIMJECTURE_PSEUDO_CACHE` while preserving
exact SHA-256 verification. See [Quantum ESPRESSO DFT](quantum-espresso.md).

## Inspect without installing

```bash
uv run simjecture doctor
uv run simjecture doctor --profile warpx-cpu
uv run simjecture doctor --profile warpx-cuda --json
uv run simjecture doctor --profile flash --json
uv run simjecture doctor --profile atomec --json
uv run simjecture doctor --profile optab --json
uv run simjecture doctor --profile fac --json
uv run simjecture doctor --profile quantum-espresso --json
uv run simjecture install warpx-cpu --dry-run
```

The default doctor treats missing optional profiles as warnings and fails
only when the core is unusable. Selecting a profile makes that capability
required. `--skip-probes` checks files, manifests, devices, and runtime identity
without executing the declared smoke programs.

An installation report is recorded under `.runtime/deployment/`. A doctor run
writes only to a temporary sandbox and does not modify an installed runtime.
