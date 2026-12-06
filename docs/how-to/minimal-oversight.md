# Methods and progress oversight

During an autonomous study, the worker handles planning, coding, and
exploration, while the host enforces deadlines, provenance, and independent
reviews. Operational oversight, methods review, report assessment, and
scientific claim review are separate stages—only an accepted claim review
approves or falsifies a hypothesis.

New studies expose all available installed tools. Evidence that uses a
scientific instrument requires a short, source-bound methods review (unused
tools require no qualification, and plain Python calculations do not trigger
this gate unless configured by operator requirements). Policy fields are frozen
at launch so existing studies retain their saved settings on resume.

## Commission, review, collect evidence

Use `lab.run(..., stage="exploration")` for commissioning and debugging
(exploration receipts cannot be relabeled as evidence). Then submit a method
proposal:

```python
method = lab.method(
    source="calculation.py",
    inputs=["diagnostics.py"],
    capability="flash-my-application",
    model="Resistive MHD; declared closure and neglected terms",
    geometry="Physical axes, domain, initial state, boundary conditions",
    observable="Operational definition of the measured event and falsifier",
    validation="Actual evolution benchmark, conservation and refinement evidence",
    rationale="Why this instrument; observed blockers versus anticipated difficulty",
    validation_experiments=["exp_commissioning_id"],
    blockers=[],
)
```

End the turn so the host can review the proposal (the host also detects pending
requests after a short grace period if the CLI keeps running), and read the
verdict from `lab.status()`. An approved method unlocks
`lab.run(..., method=method["id"], stage="evidence")`. Changing the source,
listed dependencies, or runtime identity requires a revised proposal, while
parameter sweeps can vary under the same implementation.

The reviewer inspects frozen source, commissioning receipts, the original task,
and operator requirements, checking whether the validation evolves the actual
solver rather than an isolated mock. Large source and result files are stored
with hashed references for paged read-only retrieval, and director reviews run
concurrently without forcing worker checkpoints—see
[operating settings](operating-limits.md).

## Optional operator requirements

Pass `--requirements-file requirements.json` when launching a study:

```json
{
  "require_method_review": true,
  "required_capability_prefixes": ["flash-", "warpx-"]
}
```

These requirements are immutable for the study: evidence runs must use a
registered capability matching a listed prefix, and neither the worker nor the
methods reviewer can waive them. Exploration and native tools stay available;
changing task requirements requires a new study.

## Building a new runtime

### Solver development permission

New studies **allow experimental solver development by default**. Configure this
in **Autonomous study → Edit proposal**, the monitor's new-study dialog, or via
`--allow-solver-development` / `--no-allow-solver-development` on the CLI. The
setting is frozen into the study contract on launch and inherited on
continuation (where you can change it for the new phase).

When enabled, builders can compile separately named experimental solver variants
in a writable fork while keeping the reference installation read-only, recording
source/build hashes and a validation plan. Turning it off blocks new capability
registrations while leaving experiment and analysis scripting available. (This
is a workflow registration gate rather than an OS confinement boundary; hosted
trials keep host-managed solver policies.)

Place a new capability descriptor in the study's tool directory, then call
`lab.register_capability(name)` to append its hash without altering earlier
identities (every new runtime requires a new name, followed by commissioning and
methods review). Include structured provenance when registering a modified
solver:

```python
build = lab.register_capability(
    "warpx-repaired-transport", machine="gpu-worker",
    development={
        "parent_capability": "warpx-reference--at-gpu-worker",
        "change_type": "numerical",  # numerical, physical, or diagnostic
        "rationale": "Correct an observed transport error in the private implementation.",
        "preserved_assumptions": "Keep the equations, geometry, drive and physical coefficients.",
        "validation_plan": "Test advection, boundaries, conservation and numerical refinement.",
        "build_experiments": ["exp_build_receipt"],
    },
)
```

`build_experiments` must reference completed recorded experiments. Numerical
repairs should preserve the declared equations, while physical-model changes
belong in a dedicated variant or hypothesis repair branch.

**Evidence & review → Solver development** lists registered builds, provenance,
validation plans, and review scopes. Evidence runs using a newly registered
build require an approved `production` method matching its source, dependencies,
and runtime identity.

On a remote execution worker, place the descriptor in one of that worker's
configured tool directories and pass `machine`:

```python
instrument = lab.register_capability("warpx-new-build", machine="gpu-worker")
lab.run("calculation.py", capability=instrument["name"],
        outputs=["result.json"], stage="exploration")
```

The returned machine-scoped name works with `lab.method`, `lab.commit`, and
`lab.read_instrument`, and appears in `lab.machines()` (a single-worker study
infers `machine`). Registration verifies worker identity and existing instrument
hashes without altering the frozen pool. Protect reference installations with
read-only filesystem permissions, build in a separate writable directory, and
save compiler logs with the build record.

## Adjustable storage allowances

Experiments have a per-experiment workspace allowance and a study-wide storage
allowance (per-file limits and input staging follow the workspace allowance). Set
initial limits at launch with `--max-experiment-bytes` and `--max-total-bytes`
(total must be at least the per-experiment limit), and `--report-reserve-seconds`
for the closing report reserve. These initial launch options are immutable on
resume.

On a dedicated machine, delegate storage increases to the director at launch:

```bash
simjecture study --campaign ./study --hypothesis-file hypothesis.txt \
  --director --director-storage-increases
```

When delegated, the director can raise `max_experiment_bytes` and
`max_total_bytes` in its decision with a concrete reason (or enable delegation
for an existing dedicated study via
`ResearchService(root).configure_resource_policy(director_can_increase=True, reason=...)`).
Workers can explain storage blockers in `lab.note` without modifying limits
directly. Every adjustment is logged under `storage_adjustments/`, surfaced in
`lab.status()` and **Evidence & review → Research director**, and applies to
subsequent experiments without altering the campaign deadline.

## Instrument registration recovery

Remote instrument registration probes the frozen worker and fingerprints its
capabilities. Large inventories can exceed the default **60 seconds, one
attempt**. Transport errors distinguish timeouts from connection failures;
`lab.status()['registration']` reports current limits, delegation status, and
the five most recent attempts (full logs live in `registration_attempts/`).

New studies allow director tuning of registration probes by default (pass
`--no-director-registration-tuning` to keep operator-only control, or enable
delegation via `--director-registration-tuning` on resume /
`ResearchService(root).configure_registration_policy(director_can_tune=True, reason=...)`).
The director can adjust `timeout_seconds` and `max_attempts` via
`registration_tuning` (logged in `registration_adjustments/`), waking the worker
to retry transport failures within the compute cutoff while preserving frozen
worker and instrument identity checks. A probe failure also brings the next
strategy review forward.

## Progress recovery

The host tracks observable actions after native turns. Two turns without new
work inject recovery guidance; at three turns, the host starts a fresh native
session while preserving receipts, usage accounting, and the deadline (repeated
`lab.status()` or polling calls do not count as new work).

### Wait for feedback without spending worker turns

Use `lab.wait` when no useful work can proceed until a result arrives:

```python
lab.wait("Await the recorded comparison", experiments=[receipt["id"]])
# Or methods=[...], reviews=[...], reports=[...], swarm_workers=[...].
# For an operator blocker:
lab.wait("Await operator guidance on the unavailable instrument", for_operator=True)
```

End the turn after calling `lab.wait`. The host parks worker inference while
experiments, swarm workers, oversight, and the study clock continue, waking the worker
on a terminal receipt, swarm worker completion, operator guidance, or director wake-up.
The monitor displays the wait reason under **Worker awaiting feedback**.

By default, new studies run without a forced periodic worker checkpoint
(`worker_checkpoint_seconds: null`) while the director evaluates long turns
concurrently—see [operating settings](operating-limits.md) to configure a hard
turn timeout when needed. Detached recorded experiments keep running across turn
boundaries; for long builds, use an idempotent builder that recovers cleanly on
retry. Every 15 minutes (or at most every 2 minutes during sustained
nonprogress), the host can invoke a progress reviewer even when the worker has
not requested review.

## Results and reporting

Declare raw arrays and compact result documents separately:

```python
receipt = lab.run(
    "calculation.py",
    outputs=["result.json", "history.npz", "snapshots.npz"],
    review_documents=["result.json"],
    method=method["id"],
)
```

If `review_documents` is omitted, compact text outputs are selected
automatically. All artifacts retain SHA-256 hashes, and large remote file
catalogs are stored once in content-addressed `artifact_indexes/` (large console
output is excerpted in review packets while the full log stays in the receipt).

Tool-free reviewers can request inventory slices via `evidence_requests`:

```json
{
  "experiment": "exp_ID",
  "inventory": {
    "sha256": "INDEX_SHA256_FROM_PACKET",
    "names": ["case/fields000100/Header"]
  }
}
```

Pass the 64-character index hash (or `offset` and `limit` up to 32 entries to
page through the catalog). Use strict JSON (`null` with a reason for undefined
statistics), numeric arrays rather than pickle objects, and periodic
checkpoints; non-finite JSON and failed checks surface as output findings.

The host maintains `STUDY_LEDGER.md` and `research_report.json` alongside the
worker's `RESULTS.md`, tracking execution vs. claim status, missing committed
cases, output findings, and per-role `usage.json` counters (resumed thread
counters replace earlier totals rather than double-counting, and unreported
counters stay marked unknown). Important exploratory findings produced outside
the evidence service must be reproduced with fresh recorded `lab.run` evidence.

## Approval conditions and exploratory pilots

Methods and progress verdicts include a `prerequisites` list of unmet
conditions (`continue` requires an empty list; conditional approvals are
rejected and must be re-reviewed).

Tag timing and rank-comparison pilots with `purpose="timing"` or
`purpose="parity"` and `stage="exploration"`. If a JSON output contains
`scientific_evidence_eligible=false`, the host preserves and flags it for
independent review so you can clarify whether it is stale metadata or an actual
limitation.

## Checking numerical repair bounds

Supplement prose acceptance rules with conjunctive inclusive bounds when
committing a repair:

```python
commitment = lab.commit(
    "A minimally repaired prediction for the rate",
    source="calculation.py",
    cases=[["--S", "2000"]],
    acceptance="Both predeclared bounds on the S=2000 rate must hold",
    numerical_bounds=[
        {"metric": "S2000.rate", "lower": 0.025, "upper": 0.030},
        {"metric": "S2000.rate", "lower": 0.028},
    ],
    rationale="Explain the parent failure and preserve its unaffected predictions",
)
```

Repeated metric names are combined with AND; empty intersections and non-finite
bounds are rejected before recording the commitment.

## Independent report assessment

An inconclusive report can be assessed during the study before the closing
finalization reserve:

```python
request = lab.assess_report(report="RESULTS.md", reason="Assess current findings and limits")
lab.wait("Await independent report feedback", reports=[request["id"]])
# After wake-up:
assessment = lab.report_assessment_status(request["id"])
```

The host snapshots the report and evidence state for a fresh read-only reviewer,
which can accept an unresolved report or request concrete revisions (unchanged
reports reuse their existing assessment receipt).

The director can trigger this via `report_assessment="RESULTS.md"` with
`park_worker=true` to wait without spending worker turns (parking cannot combine
with a replan or bypass a pending replan acknowledgement, and operator guidance
still wakes the worker). If no useful work remains, the director can return
`decision="finish"` with `closeout_report="report_ID"` and a rationale once an
accepted, up-to-date report exists with no active jobs, pending reviews, or
unaddressed guidance. The host publishes the final report and closes early
(**Finished · hypothesis unresolved**); further work uses a continuation.

In the monitor, **Evidence & review → Independent report assessments** tracks
requests, revisions, and frozen reports, and **Assess current report** queues an
assessment for a running study. Use `assess_report` for exploratory or
unresolved reports, and `lab.review` for formal claim verdicts (`supported`,
`falsified`, or `unresolved`).

## Autonomous swarm workers

Local autonomous studies enable swarm workers by default across all five agent
backends (`codex-glm`, `codex`, `grok`, `agy`, and `builtin`), with or without
`--director`. Hosted workspaces and micro-studies disable autonomous swarms, and
pre-swarm studies resumed without a saved swarm policy keep swarms off.

### Leader swarm API

The leader agent controls swarms directly through `lab` (matching the `--call`
research service interface) with no built-in cap on worker count or concurrency:

```python
swarm = lab.swarm_spawn(
    [
        {"name": "sweep-a", "role": "analyst", "task": "...",
         "completion_criteria": "...", "outputs": ["summary_a.json"]},
        {"name": "merge", "role": "synthesizer", "depends_on": ["sweep-a"],
         "task": "...", "completion_criteria": "...", "outputs": ["merged.json"]},
    ],
    title="Parameter sweep",
    objective="Compare regimes across parameter subsets",
    strategy="divide_and_conquer",
    max_concurrent=None,  # None = uncapped (subject to study operating limits)
)
lab.wait("Await swarm sweep", swarm_workers=[m["id"] for m in swarm["members"]])
```

- `lab.swarm_spawn(members, *, title=..., objective=..., strategy=..., max_concurrent=None, input_files=None, key=None)`: launch a DAG of one or more parallel workers (`depends_on` links stages and stages upstream deliverables into downstream workers).
- `lab.swarm_add(swarm_id, member=..., members=..., input_files=None)`: add workers to an existing swarm.
- `lab.swarm_status(swarm_id=None, *, include_board=True, since_seq=0, limit=40, compact=False)`: inspect swarm counts, worker states, deliverables, and board activity.
- `lab.swarm_post(swarm_id, message, *, recipient="all", kind="steering", steer_live=True)` and `lab.swarm_read_board(swarm_id, *, since_seq=0, limit=40)`: read and post to the locked `board.jsonl`; steering posts redirect active workers live.
- `lab.swarm_stop(swarm_id=..., worker_id=..., reason=...)` and `lab.swarm_retry(swarm_id, worker_id, *, reason=...)`: stop or retry workers.
- `lab.swarm_import(swarm_id, worker_id, artifact, destination, *, overwrite=False)`: copy a SHA-256-verified deliverable from `swarm_results/` into `research/` (recorded under `swarm_imports/` with `scientific_status="unreviewed"`; reserved targets such as `RESULTS.md` and `lab.py` are blocked).
- `lab.wait(reason, swarm_workers=[...])`: park leader inference until listed workers reach a terminal state.

### Isolated worker scope

Each swarm worker executes in a private `swarms/<swarm_id>/workers/<member_id>/workspace/`
with read-only (`0444`) `CONTEXT.json`, `inputs/`, and `inputs/upstream/<dep>/`
snapshots. Workers cannot write directly to `research/` or `RESULTS.md`.

Inside its workspace, a worker receives a restricted `swarm_lab.py` client backed by
`--swarm-call`:

- **Allowed:** `run` and `analyze` (forced to `stage="exploration"`), compact `status`,
  `machines`, `brief`, `notes`, `note` (attributed to the worker), `compare`,
  `read_instrument`, `fetch_remote`, `swarm_read_board`, and `swarm_post` on its own
  swarm.
- **Blocked:** recursive spawning (`depth=0`), `commit`, `method`, `review`,
  `review_status`, `assess_report`, `report_assessment_status`, `wait`,
  `waiting_status`, `director_ack`, `request_time`, `register_capability`,
  `request_help`, `swarm_spawn`, `swarm_add`, `swarm_stop`, `swarm_retry`, and
  `swarm_import`.

Worker deliverables are published to read-only `swarm_results/<swarm_id>/<member_id>/`
with SHA-256 verification. Local non-pooled `lab.run` calls acquire kernel-backed
GPU/CPU compute slot locks so concurrent workers serialize heavy local compute without
oversubscribing a GPU. Active swarms drain synchronously before closing report
finalization and campaign closeout, and worker token usage rolls up under the
`swarm_worker` role.

### Independent reviewers unchanged

Methods, report, and claim reviewers keep their existing prompts, schemas, and
adjudication rules. Swarm outputs are exploratory and tagged `unreviewed` on import;
only leader-submitted methods, `stage="evidence"` experiment receipts, commitments,
and reports enter formal independent review.

## Research director: stop and replan

New studies enable the research director by default (configure in workspace
launch settings or pass `--director` / `--no-director` on the CLI). The director
also handles [worker help requests](research-service.md#request-help-and-receive-helper-results),
returning advice or dispatching helper workers with separate contexts and
deliverables.

The director runs on the reviewer backend in a fresh context. Override its model
independently at launch with `--director-model` and `--director-reasoning-effort`
(immutable on resume; omitted values inherit the reviewer settings, and
reasoning effort applies to Codex and Grok). For example, combine
`--director-model gpt-6-astra --director-reasoning-effort high` with
`--judge-model gpt-6.1-sol --judge-reasoning-effort high`.

The director checks execution strategy roughly every 5 minutes (including while
the worker waits on a long job). Healthy, unchanged studies defer routine
strategy reviews up to 15 minutes while running operational checks up to once
per minute; any new record, plan, steering message, transport error, stale
telemetry, or deadline risk restores the shorter cadence. Reviews run
concurrently alongside the worker without a forced 5-minute worker checkpoint,
and each director call inherits `review_seconds` or the study turn allowance
(defaulting to 600 seconds; see [operating settings](operating-limits.md)).
Each review receives remaining wall time, coverage/cost metrics, active
experiment telemetry, recent plans, and evidence changed since the last strategy
review.

A `replan` decision can name active experiment IDs to stop. The host requests
those stops, preserves available partial data, and wakes the worker (recording
any transport errors separately so other stops and replanning proceed). For a
parked worker, the director can return `continue` with `wake_worker=true` to
resume it for a parallel task while simulations keep running.

For studies with autonomous swarms, each strategy review receives a compact `swarm`
snapshot and `swarm_workers` evidence changes (active swarm workers also keep the
5-minute review cadence instead of deferring to 15 minutes). The director has three
strategic swarm controls:

- Adjust live concurrency via `operating_limits.swarm_workers` (`0` halts new spawns,
  `null` restores the launch cap or uncapped mode, `N >= 1` sets a live cap; see
  [operating settings](operating-limits.md)).
- Stop specific active workers immediately with `stop_swarm_workers: ["sw_..."]`.
- Stop all active and queued swarm workers with `stop_swarm: true`.

Both `stop_swarm_workers` and `stop_swarm` are valid on `continue` and `replan`
decisions and forbidden on `finish`. Executed stops are recorded in
`swarm_control_actions` on the director record, posted to the swarm board, and shown
in **Evidence & review**. While a `replan` awaits worker acknowledgement, new swarm
spawns are gated alongside new numerical submissions. Legacy `lab.request_help` helper
tasks remain supported alongside direct swarms.

The worker reads `lab.director_status()` and records its response:

```python
plan = lab.note('Test adaptive stepping over the radiation peak, then compare '
                'a stricter CFL setting before refining the spatial mesh.',
                kind='next_test', estimated_seconds=600)
lab.director_ack('director_ID', response='plan', plan=plan['id'],
                 reason='This provides an affordable complete trajectory and '
                        'a temporal accuracy comparison.')
```

A reasoned `response='challenge'` is also accepted. New numerical submissions
require acknowledging the latest replan (while reads, replay, and short
exploratory diagnostics stay available). Director decisions and
acknowledgements are saved under `director/` and `director-acks/` and displayed
in **Evidence & review**.

Derived journal, context, and report/navigation errors are surfaced under
**Harness diagnostics** while allowing the study to continue; primary
scientific-state failures still stop work, and completion requires a persisted
final report. After an early error stop, the monitor preserves its cause, unused
wall time, per-role token breakdowns, and execution vs. end-to-end latency.

Use `lab.cancel('exp_ID', reason='...')` to stop a named experiment, and pass
`lab.run(..., monitor={...})` to publish live JSON or FLASH log timing for
operational tracking (SSH monitoring requires a worker that advertises the
monitor capability; use `lab.progress` for receipt-backed progress metrics).

## Protected time for a final report

New studies reserve the last quarter of the wall budget for closing report
writing (minimum 2 minutes, maximum 10 minutes, capped at half of very short
budgets—so a 30-minute study has 22.5 minutes for numerical work and 7.5 minutes
for reporting).

At the numerical cutoff, the host wakes the worker to finalize
`research/RESULTS.md` with findings, figures, provenance, and limitations
(`lab.analyze` postprocessing stays available during the first 40% of the
reserve, and already-admitted diagnostic jobs can finish before the report is
frozen). A fresh reviewer then assesses the frozen report, allowing one revision
cycle if time remains (unused drafting time rolls into review time, with one
transport retry allowed within the study deadline).

**Evidence & review → Report & finalization** (along with `lab.status()` and
`research_report.json`) shows the numerical cutoff, finishing phase, report
assessment, and frozen report link; editing `RESULTS.md` after assessment marks
it as changed since review.

Reports open with whether a credible counterexample was found, then classify the
outcome as **falsified**, **supported within the tested scope**, or
**unresolved** (explaining the obstacle and next discriminating test). Report
assessment and formal claim verdicts are displayed separately.
