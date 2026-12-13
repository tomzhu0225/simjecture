---
name: quantum-espresso
description: Deploy Quantum ESPRESSO 7.4 and run scalar or collinear plane-wave DFT workflows (relaxation, SCF, DOS/PDOS, and band projections) with plan confirmation and XML diagnostics.
---

# Quantum ESPRESSO

Install with `simjecture install quantum-espresso` (or register an existing
HPC/Spack QE 7.x build with `simjecture install quantum-espresso --source /path/to/qe`)
and check with `simjecture doctor --profile quantum-espresso`. The managed runtime targets
Linux and WSL2 x86_64 with QE 7.4 (`conda-forge` build `hac89879_0`), keeping
all packages isolated inside `.runtime/`. See
[deployment](references/deployment.md) for Windows/WSL2 wrappers, external HPC
registration, prerequisites, and disk-space requirements.

The `quantum-espresso-7.4` capability launches Python and exposes `pw.x`,
`dos.x`, `bands.x`, `projwfc.x`, and `orterun` via `QE_BIN` (additional conda-forge QE 7.4
executables such as `ph.x` and `pp.x` are also present in `QE_BIN` for scripted
use; note that gfortran's benign `IEEE_INVALID_FLAG` exit note in `projwfc.x`
logs is harmless when all parsed tables pass finite checks). For a quick starter
smoke case available in both source checkouts and release installs, see
[si_smoke_case.json](examples/si_smoke_case.json) and
[si_smoke_protocol.md](examples/si_smoke_protocol.md).

## Confirm the research plan before running

Before executing a DFT calculation, follow
[research plan confirmation](references/research-plan.md): run `plan` to
preview effective parameters, defaults, and acceptance bounds with the user,
obtain explicit user approval of the displayed SHA256, and record it with
`confirm`. Both `dft_workflow.py run` and `scripts/run_qe_in_simjecture.py`
require matching plan, protocol, and confirmation files; any edit requires a
new plan and confirmation.

## Configure and run calculations

The reusable [driver](examples/dft_workflow.py) reads structures, species,
pseudopotential hashes, cutoffs, k-meshes, k-paths, band counts, and acceptance
rules from a version-1 JSON case file. Use `dft_workflow.py init --structure file.{cif,vasp,xyz}`
to scaffold a starter `case.json` + `PROTOCOL.md` with curated SSSP/GBRV cutoffs.
It supports nonmagnetic (`nspin=1`) and collinear spin (`nspin=2`) calculations,
fixed/smeared/tetrahedron occupations, `relax_mode` (`vc-relax`/`relax`/`none`),
multi-core MPI/OpenMP (`mpi_ranks`, `omp_threads` via `SIMJECTURE_MPI_HELPER`),
UPF `z_valence`/`nbnd` and LibXC pre-checks, and optional physics cards (`k_shift`,
`gamma_only`, `nstep`, `cell_factor`, `diagonalization`, `mixing_mode`, `vdw_corr`,
`hubbard`, `assume_isolated`, `disk_io`). See
[workflow](references/workflow.md) for stage options, XML parsing, and current
feature limits.

Fetch and hash-verify pseudopotentials outside the offline sandbox before
running (`examples/dft_workflow.py fetch`), checking source and license. Full
mode executes relaxation, final SCF, uniform NSCF/DOS (plus optional PDOS), and
path bands/projections into a fresh output directory, preserving raw inputs,
XML-derived arrays, energy references, and provenance receipts.

Run studies through `lab.run` (or `scripts/run_qe_in_simjecture.py`), keeping
exploratory checks distinct from committed evidence runs.
