# Quantum ESPRESSO DFT

The optional QE capability supplies PW, DOS, band, and atomic-projection tools
using a pinned conda-forge QE 7.4 build and hashed dependency lock on Linux/WSL2
x86_64. It supports material-configured scalar and collinear DFT with fixed or
metallic smeared occupations, and ships with reference setups for Si and Fe.

## Deploy and check

Requires Linux or WSL2 x86_64 with `uv`, Bubblewrap (working user namespaces),
and the locked Simjecture Python environment (`uv sync --frozen`) already
available. Docker is not required.

From a source checkout:

```bash
uv run simjecture install quantum-espresso --jobs 1
uv run simjecture doctor --profile quantum-espresso
```

To verify prerequisites before provisioning, run:

```bash
bash skills/quantum-espresso/scripts/deploy.sh --project-root "$PWD"
```

The wrapper checks Linux x86_64, required coreutils/util-linux tools, `uv`
(override with `--uv /path/to/uv`), the locked application environment,
Bubblewrap namespaces, and disk space before creating runtime directories or
calling the installer; it diagnoses missing prerequisites rather than installing
host packages. Place the QE environment on a Linux-native filesystem (OpenMPI uses
case-sensitive links that Windows-mounted directories may not preserve). Runtime
versions, source URLs, and checksums are recorded in
`.runtime/quantum-espresso-7.4/share/build-record.json`.

The doctor probe verifies `pw.x` startup and version inside the Bubblewrap
sandbox with OpenMPI relocated to the read-only capability mount. See
`skills/quantum-espresso/references/deployment.md` for custom interpreter paths
(`SIMJECTURE_BOOTSTRAP_PYTHON`) and troubleshooting.

### Windows / WSL2 setup

From a Windows checkout, run `scripts/deploy_qe.ps1` against an existing WSL2
x86_64 distribution. The wrapper selects a Linux-native runtime prefix without
altering existing runtimes and calls the same installer and doctor. Optional
parameters are `-Distribution`, `-RuntimeBase` (absolute Linux path), `-Uv`,
`-ApplicationEnvironment`, and `-BubblewrapDirectory`. Check both Windows
physical disk space and Linux filesystem free space before installing.

## Configure and commission a material

Read the `quantum-espresso` skill and its reference files under `skills/`.
The reusable `skills/quantum-espresso/examples/dft_workflow.py` takes a JSON configuration for structure,
species/PP mappings, functional, tolerances, meshes, path, empty bands, and controls.
It has no default material or valence-band count.

First agree on a research protocol with the user (supplied directly or drafted
together), then preview all effective parameters, defaults, selected steps, and
acceptance targets:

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
materializes the versioned workflow resource, and executes in Bubblewrap:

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

Use a fresh output directory. Preview `--mode scf-only` for an SCF-only plan;
remove incompatible gap targets and set small-case parameters in a copy. Profiles
never overwrite case values, and unsupported step combinations are rejected. The
complete run optimizes the configured cell and ions, performs a new SCF at the
final geometry, and copies its checkpoint to independent uniform-k and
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
The skill workflow reference documents spin, occupation, broadening, and energy-zero
fields. Run `analyze_reference.py` on the completed workspace's `result/` directory.

The reference cases include cutoff and k-mesh convergence controls. Absolute total
energies are not comparable across different pseudopotentials, functionals, or
lattices; re-run convergence checks whenever changing material or physical
assumptions.
