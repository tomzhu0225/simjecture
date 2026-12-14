# Quantum ESPRESSO DFT

The optional QE capability supplies PW, DOS, band, and atomic-projection tools
using a pinned conda-forge QE 7.4 build and hashed dependency lock on Linux/WSL2
x86_64. It supports material-configured scalar and collinear DFT with fixed or
metallic smeared occupations, and ships with reference setups for Si and Fe.

## Deploy and check

Requires Linux or WSL2 x86_64 with `uv`, an execution backend (Bubblewrap with
working user namespaces by default, or an explicit cooperative backend on
restricted hosts; see [restricted hosts](restricted-containers.md)), and the
locked Simjecture Python environment (`uv sync --frozen`) already available.
Docker is not required.

### Browser (Research tools) or CLI

In the Simjecture web workspace, open **Research tools**, filter to **Materials
& radiation**, select **Quantum ESPRESSO**, and click **Install** (then
**Check**).

From a source checkout on Linux / WSL2:

```bash
uv run simjecture install quantum-espresso --jobs 1
uv run simjecture doctor --profile quantum-espresso
```

In a one-command release installation (`~/simjecture`), invoke the bundled CLI
at `~/simjecture/app/<version>/.venv/bin/simjecture` (or use **Research tools**
in the browser). To repair an unhealthy installer-managed prefix cleanly, pass
`--repair`:

```bash
uv run simjecture install quantum-espresso --repair --jobs 1
```

### External / HPC QE 7.x registration

On HPC clusters or workstations with an existing module-loaded, Spack, or
distribution QE 7.x build, register its prefix or `bin/` directory directly
without downloading the ~830 MiB conda-forge environment:

```bash
uv run simjecture install quantum-espresso --source /path/to/qe-7.x
uv run simjecture doctor --profile quantum-espresso
```

You can also pass `--external-qe /path/to/qe-7.x` (alias for `--source`) to
`skills/quantum-espresso/scripts/deploy.sh` or `bootstrap.sh`. Registration
verifies `pw.x`, `dos.x`, `bands.x`, and `projwfc.x` via the bounded `pw.x`
EOF startup probe, records SHA-256 digests and LibXC detection in
`.runtime/quantum-espresso-7.4/share/build-record.json`, and binds `bin/orterun`
for capability integrity.

To verify prerequisites before provisioning, run:

```bash
bash skills/quantum-espresso/scripts/deploy.sh --project-root "$PWD"
```

The wrapper checks Linux x86_64, required coreutils/util-linux tools, `uv`
(falling back to `~/.local/bin/uv` and `~/.cargo/bin/uv`, or override with
`--uv /path/to/uv`), the locked application environment, the configured
execution backend (respecting `SIMJECTURE_DEFAULT_EXECUTION_BACKEND` such as
`process-cooperative` or `proot-cooperative`), and disk space before creating
runtime directories or calling the installer. Place the QE environment on a
Linux-native filesystem (OpenMPI uses case-sensitive links that Windows-mounted
directories may not preserve); if `.runtime` is already a symlink to a
Linux-native filesystem, `deploy.sh` reuses it directly. Runtime versions,
source URLs, and checksums are recorded in
`.runtime/quantum-espresso-7.4/share/build-record.json`.

The doctor probe verifies `pw.x` startup and version inside the configured
sandbox with OpenMPI relocated to the read-only capability mount. See
`skills/quantum-espresso/references/deployment.md` for custom interpreter paths
(`SIMJECTURE_BOOTSTRAP_PYTHON`) and troubleshooting.

### Mirrors, firewall, and offline caches

The QE bootstrap keeps exact SHA-256 verification on Micromamba, all 90 locked
`conda-forge` packages, and every pseudopotential while supporting mirrors and
offline caches:

- `SIMJECTURE_CONDA_FORGE_MIRROR`: alternate `conda-forge` mirror base URL
  (for example,
  `https://mirrors.tuna.tsinghua.edu.cn/anaconda/cloud/conda-forge` or USTC);
  rewrites the `@EXPLICIT` URLs in `linux64.lock` while keeping identical
  `#<sha256>` digests.
- `SIMJECTURE_MICROMAMBA`: path to an existing `micromamba` binary to reuse
  (a `micromamba` already on `PATH` is also reused automatically when
  `SIMJECTURE_MICROMAMBA_URL` is unset).
- `SIMJECTURE_MICROMAMBA_URL`: mirror URL (or base URL ending with `/`) for the
  Micromamba binary, verified against the pinned SHA-256 with automatic retries.
- `SIMJECTURE_QE_PACKAGE_CACHE`: local directory holding mirrored `linux-64/`
  and `noarch/` (or flat) locked `.conda`/`.tar.bz2` files for offline installs.
- `SIMJECTURE_PSEUDO_CACHE` / `ESPRESSO_PSEUDO`: read-only local directory (or
  `PATH`-separated directories) checked by SHA-256 before `dft_workflow.py fetch`
  downloads pseudopotentials.

### Windows / WSL2 setup

From a Windows checkout (including `\\wsl.localhost\<distro>\...` or
`\\wsl$\<distro>\...` UNC paths), run `scripts/deploy_qe.ps1` against an
existing WSL2 x86_64 distribution. When `-Distribution` is omitted, the wrapper
auto-detects your Windows WSL default distribution (or sole WSL2 distribution)
and lists installed distributions if selection is ambiguous. It verifies free
space on the WSL backing drive (`>= 3 GiB`, or `>= 5 GiB` when WSL lives on
`C:`) before starting WSL, selects a Linux-native runtime prefix without
altering existing runtimes, and calls `deploy.sh`. Optional parameters are
`-Distribution`, `-RuntimeBase` (absolute Linux path), `-Uv`,
`-ApplicationEnvironment`, `-BubblewrapDirectory`, and `-ProjectRoot`.

## Configure and commission a material

Read the `quantum-espresso` skill and its reference files under `skills/`.
The reusable `skills/quantum-espresso/examples/dft_workflow.py` takes a JSON configuration for structure,
species/PP mappings, functional, tolerances, meshes, path, empty bands, and controls.
It has no default material or valence-band count.

### Initialize from a crystal structure (`init`) and pre-checks

Generate a ready-to-edit `case.json` and starter `PROTOCOL.md` directly from a
CIF, POSCAR/CONTCAR, or Extended XYZ file (pure Python, zero external
dependencies) using the built-in curated SSSP/GBRV cutoff table:

```bash
uv run python skills/quantum-espresso/examples/dft_workflow.py init \
  --structure my_crystal.cif \
  --case my_case.json --protocol PROTOCOL.md \
  --relax-mode vc-relax --spin nonmagnetic
```

For plain XYZ files without an Extended XYZ `Lattice="..."` header pass
`--cell "a,b,c"` (or 9 matrix values); for VASP 4 POSCAR files pass
`--species El1,El2`; pass `--pseudo-dir /path/to/upfs` to populate real
SHA-256 digests and `z_valence` automatically. Left-handed cells are
canonicalized to right-handed cells while preserving Cartesian coordinates.

Before execution, the driver also performs physical pre-checks:
- `verify_pseudos()` parses `z_valence` from UPF v2 XML (and UPF v1) headers
  and rejects cases whose `nbnd` or `scf_nbnd` cannot accommodate the total
  valence electrons (including empty states required for smearing or collinear
  magnetization).
- LibXC-only functionals (such as `SCAN`, `r2SCAN`, `M06L`, `TPSS`, or `XC-*`)
  are rejected with an actionable message unless the registered QE build
  reports LibXC support (the managed conda-forge `linux64.lock` omits LibXC).

First agree on a research protocol with the user (supplied directly or drafted
together), then preview all effective parameters, defaults, selected steps, and
acceptance targets. For a fast first run that also ships inside one-command
release installations (`~/simjecture`, which omit `demos/`), start with the
bundled Si smoke case
(`skills/quantum-espresso/examples/si_smoke_case.json` and
`skills/quantum-espresso/examples/si_smoke_protocol.md`):

```bash
uv run python skills/quantum-espresso/examples/dft_workflow.py plan \
  --case skills/quantum-espresso/examples/si_smoke_case.json \
  --protocol skills/quantum-espresso/examples/si_smoke_protocol.md \
  --plan qe-smoke-plan.json --mode scf-only --convergence
```

For the full Si reference setup in a source checkout:

```bash
uv run python skills/quantum-espresso/examples/dft_workflow.py plan \
  --case demos/qe_dft_reference/case.json \
  --protocol demos/qe_dft_reference/PROTOCOL.md --plan qe-plan.json --convergence
```

Review the plan with the user. After approval of the displayed SHA256, record it
with `confirm --plan qe-plan.json --expect-sha256 DISPLAYED_SHA256 --confirmed-by USER_OR_APPROVAL_RECORD --confirmation qe-confirmation.json`
using the same driver (only run `confirm` after the user approves). Case values
take priority over profile defaults; omitted acceptance criteria are recorded as
`not_requested`, and absent control targets as `not_assessed`. See
`skills/quantum-espresso/references/research-plan.md` for the complete flow.

The source checkout includes a model-free Simjecture launcher. It discovers the
actual skill and capability, snapshots the supplied configuration and protocol,
materializes the versioned workflow resource, and executes in the selected
sandbox backend (defaulting via `SIMJECTURE_DEFAULT_EXECUTION_BACKEND` / `auto`,
or override with `--execution-backend`):

```bash
uv run python skills/quantum-espresso/examples/dft_workflow.py fetch \
  --case demos/qe_dft_reference/case.json \
  --pseudo-dir demos/qe_dft_reference/pseudo

uv run python scripts/run_qe_in_simjecture.py \
  --case demos/qe_dft_reference/case.json \
  --protocol demos/qe_dft_reference/PROTOCOL.md \
  --pseudo-dir demos/qe_dft_reference/pseudo \
  --plan qe-plan.json --confirmation qe-confirmation.json \
  --output artifacts/qe-reference
```

Use a fresh output directory. Preview `--mode scf-only` (optionally with
`--convergence` for fixed-cell cutoff and k-mesh convergence checks) for a quick
SCF-only plan; remove incompatible gap targets and set small-case parameters in
a separate case copy (`load_case` warns when a `--profile` is shadowed by
top-level keys, since profiles fill missing fields only). Unsupported step
combinations are rejected.

### Multi-core MPI and OpenMP execution

Set optional `mpi_ranks` (default `1`) and `omp_threads` (default `1`) in
`case.json` or at `plan` time (`--mpi-ranks N --omp-threads M`):

```bash
uv run python skills/quantum-espresso/examples/dft_workflow.py plan \
  --case case.json --protocol PROTOCOL.md --plan qe-plan.json \
  --mpi-ranks 4 --omp-threads 1
```

- Inside Simjecture (`scripts/run_qe_in_simjecture.py` or `lab.run` with
  `resources={"cpus": mpi_ranks * omp_threads}`), multi-rank runs route through
  `SIMJECTURE_MPI_HELPER` passing `--launcher "$QE_BIN/orterun"` and respecting
  `--nooversubscribe` and `SIMJECTURE_CPU_SLOTS`.
- In standalone mode (`--backend standalone`), multi-rank runs invoke
  `orterun`/`mpirun -np <mpi_ranks>` with `OMP_NUM_THREADS` and
  `OPENBLAS_NUM_THREADS` pinned to `omp_threads`.

### Flexible relaxation modes and physics cards

In `full` mode, `relax_mode` selects `"vc-relax"` (default, ions + cell),
`"relax"` (fixed-cell ion relaxation), or `"none"` (fixed input geometry,
skipping the `relax` stage for experimental structures, slabs, or defects).

Optional validated `pw.x` physics controls (all recorded in `plan` provenance):
- `k_shift`: three binary integers `[0|1, 0|1, 0|1]` for Monkhorst-Pack shifts.
- `gamma_only`: boolean (`true` emits `K_POINTS gamma` on non-path stages).
- `nstep`: maximum ionic/cell steps in `&CONTROL`.
- `cell_factor`: `vc-relax` plane-wave buffer factor in `&CELL` (`(1.0, 20.0]`).
- `diagonalization`: `david`, `cg`, `ppcg`, or `rmm-davidson` in `&ELECTRONS`.
- `mixing_mode`: `plain`, `local-TF`, or `TF` in `&ELECTRONS`.
- `vdw_corr`: `none`, `dft-d3`, `grimme-d3`, `ts`, `xdm`, or `rvv10`.
- `hubbard`: QE 7.4 `HUBBARD (<projection>)` DFT+U / DFT+U+V block
  (`projection` default `ortho-atomic`, `terms`: `[{"kind": "U", "species": "Fe", "manifold": "3d", "value_ev": 4.3}]`).
- `assume_isolated`: `none`, `2D`, `esm`, or `martyna-tuckerman` (`2D` with
  `vc-relax` requires an in-plane `cell_dofree` such as `2Dxy`/`2Dshape`).
- `disk_io`: `low`, `medium`, `high`, or `none` (`none` is restricted to `scf-only`).

The complete run optimizes the configured geometry (unless `relax_mode="none"`), performs a
new SCF at the final geometry, and copies its charge-density checkpoint (without
duplicating SCF wavefunctions `wfc*.dat`) to independent uniform-k and
high-symmetry-path branches. DOS/PDOS use only the uniform branch, and band
projection plots verify k-point, energy-unit, and index consistency.

Outputs include discovery/source identities, the actual sandbox execution receipt,
raw solver inputs/logs, final structure, parsed summaries, CSV, projections and
plots. Binary checkpoints are local scratch and must stay out of commits.
A guided package, including the same confirmed plan and receipt, is generated
only after the exact calculation passes. Changing its scientific inputs requires
a new confirmation. Reproduce
it with the existing [guided readiness](guided-commissioning.md) command:

```bash
uv run python -m conjecture_solver.research_guidance \
  --guided-commission artifacts/qe-reference/guided/guided_commission.json \
  --capabilities artifacts/qe-reference/capabilities --output artifacts/qe-readiness --wall-seconds 3600
```

## Interpret results

The Si protocol and source comparisons are in `demos/qe_dft_reference/`;
the magnetic metal example is in `demos/qe_fe_reference/`.

> **Qualification note on `demos/qe_fe_reference/`:** Historical full
> qualification for the archived `Fe02` record was withdrawn because its
> `vc-relax` step did not converge (`exit_status=3`, `opt_conv=false`) at
> `ecutwfc_ry=60`, `ecutrho_ry=300` (5x dual) with `press_conv_thr_kbar=0.1`.
> Keep `demos/qe_fe_reference/case.json` as the historical record reference;
> when running a fresh converged Fe relaxation, copy it and raise `ecutrho_ry`
> to `480`–`600` (8x–10x dual to suppress Pulay stress noise) and/or relax
> `press_conv_thr_kbar` to `0.5` kbar, then re-verify with `analyze_reference.py`.

The skill workflow reference documents spin, occupation, broadening, and energy-zero
fields. Run `analyze_reference.py` on a completed workspace's `result/` directory;
when reassessing a tracked directory under `demos/*/record/`, always pass an
explicit `--output /path/to/reassessment.json` outside `demos/` (by default
`analyze_reference.py` refuses to write inside tracked `demos/` directories).

The reference cases include cutoff and k-mesh convergence controls. Absolute total
energies are not comparable across different pseudopotentials, functionals, or
lattices; re-run convergence checks whenever changing material or physical
assumptions.
