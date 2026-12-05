# Research plan preview and confirmation

Before running any QE calculation, generate the effective plan (`plan`), review
it with the user, and record explicit approval of the displayed SHA256
(`confirm`). An existing confirmation remains valid only for identical case,
protocol, and driver contents; any modification requires a new plan and
confirmation.

## Shared workflow

Generate a plan from the locked project environment (no solver executes during
`plan` or `confirm`):

```bash
uv run python skills/quantum-espresso/examples/dft_workflow.py plan \
  --case demos/qe_dft_reference/case.json \
  --protocol demos/qe_dft_reference/PROTOCOL.md --plan qe-plan.json --convergence
```

Review `qe-plan.json` with the user (protocol text, material/pseudopotentials/
functional, effective parameters, `parameter_sources`, steps, expected outputs,
inactive parameters, convergence thresholds, acceptance bounds, QE defaults,
and launcher limits). Once the user approves the displayed SHA256, record
confirmation and launch:

```bash
uv run python skills/quantum-espresso/examples/dft_workflow.py confirm \
  --plan qe-plan.json --expect-sha256 DISPLAYED_SHA256 \
  --confirmed-by USER_OR_APPROVAL_RECORD --confirmation qe-confirmation.json
uv run python scripts/run_qe_in_simjecture.py \
  --case demos/qe_dft_reference/case.json \
  --protocol demos/qe_dft_reference/PROTOCOL.md \
  --plan qe-plan.json --confirmation qe-confirmation.json \
  --pseudo-dir demos/qe_dft_reference/pseudo --output artifacts/qe-new
```

Pseudopotential fetching (`fetch`) and `doctor` checks do not require plan
confirmation. Always pass a fresh output directory.

`plan` defaults to `--backend simjecture`; sandbox and standalone plans are not
interchangeable. For standalone execution (with `QE_BIN` already on the host
and external resource supervision), preview with `--backend standalone`,
confirm that hash, and run:

```bash
uv run python skills/quantum-espresso/examples/dft_workflow.py run \
  --case case.json --protocol PROTOCOL.md --plan plan.json \
  --confirmation confirmation.json --pseudo-dir pseudo --output fresh-result
```

Simjecture enforces the launcher limits recorded in the plan; changing CLI
limits requires updating the case and reconfirming. Confirmation records
trusted local user sign-off alongside Simjecture's permission and method gates.

## Parameter resolution and supported modes

Precedence order: explicit case fields > selected profile (fills missing keys
only) > `CASE_DEFAULTS` and derived electronic settings. Because profiles do
not overwrite explicit values, edit a separate case file when lowering cutoffs
or k-meshes. Structure, species/pseudopotential hashes, functional, `nbnd`, and
(in `full` mode) a k-path must be provided in the case file.

Supported modes are `full` (relax, SCF, uniform NSCF/DOS, optional PDOS,
bands/path projections, optional convergence controls) and `scf-only`. Setting
`pdos: false` skips uniform PDOS while keeping path projections. Optional
`case.steps` must match a supported mode; unknown parameters, conflicting
steps, inactive control settings, or unavailable observables are rejected
before confirmation. Select `--mode scf-only` at `plan` time and omit
path-only targets (such as a path band gap).

Effective values and their sources are printed in `effective_case` and
`parameter_sources` (for example, default 50/400 Ry cutoffs, 1e-8 Ry electronic
threshold, 6³ SCF/relax and 8³ DOS meshes, plus QE's neutral cell and
symmetry/BFGS defaults). Verify convergence for your material rather than
relying on starting defaults.

## Completion and acceptance checks

Every `pw.x` stage requires normal XML exit and internal convergence flags
(plus finite-band and PDOS integrity checks in full mode).

Protocol prose is saved verbatim alongside the plan; encode all numeric steps
and tolerances in the structured case JSON before confirmation:

- `case.acceptance` maps supported observables to finite `[lower, upper]`
  ranges (omitting it sets `physical_acceptance=not_requested`; `scf-only`
  supports energy, forces, and spin moments, not path gaps).
- `convergence_acceptance` keys controls by zero-based index (e.g.,
  `{"1": {"delta_mev_per_atom": [-2, 2]}}`, plus
  `delta_abs_mean_total_moment_muB_per_atom` for collinear spin). Missing
  targets set `numerical_accuracy=not_assessed`, empty target objects are
  rejected, and out-of-range results fail the run.

## Audit trail

Plan schema `qe-plan-1` hashes the canonical plan, protocol text, and driver
bytes; receipt schema `qe-confirmation-1` records the approved hash,
`confirmed_by`, and timestamp. Both files are required by `run` and
`run_qe_in_simjecture.py` and are never overwritten in place. Execution records
`approved_plan_sha256`, confirmation, `effective_case`, and plan artifacts for
replay.
