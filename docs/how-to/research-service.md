# Research service API

For the scientific workflow, start with [the research loop](../concepts/research-loop.md)
and [evidence and claims](../concepts/evidence-and-claims.md). This guide documents
the agent-facing `lab` API used during autonomous studies.

`simjecture study` (as well as the browser workspace, `simjecture-supervise`, and
`simjecture-research`) launches an autonomous study: the agent plans experiments,
writes code, and invokes tools while the service records receipts and runs
independent reviews. Native CLI backends and the built-in API agent
(`--backend builtin` with `--provider-config`) are both supported. For removed
legacy workflows (classical, DSH, structured, frontier), see
[migration](minimal-migration.md).

For installation, a complete launch recipe, and monitoring/resume commands, use
[Run a headless study](headless-studies.md). The backend uses its existing login.
Codex/GLM resume the same native thread; other configured CLI backends preserve the
working folder and evidence state. The wall deadline survives process restarts.
Operator instructions are frozen before experiments and included in every reviewer
packet; changing them requires a new study.

The generated `research/lab.py` offers a small evidence API. Optional
[research memory and comparison helpers](research-memory.md) keep observations,
interpretations and attempts traceable. Instrument-backed studies also use
[methods review](minimal-oversight.md). Core operations include:

```python
from lab import lab

experiment = lab.run("calculation.py", args=["--n", "128"],
                     inputs=["helper.py"], outputs=["result.json"], key="case-128")
state = lab.status()  # Compact receipts; compact=False includes full metadata.
# After the experiment reports succeeded:
request = lab.review([experiment["id"]], "The finite result supports ...",
                     disposition="supported",
                     challenge={"strategy": "Exhaustive finite-domain test",
                                "experiments": [experiment["id"]],
                                "outcome": "Every declared case passed"})
review = lab.review_status(request["id"])
```

`run` returns immediately. You may keep working while jobs execute, or end the
model turn so the host waits for a job to finish before resuming the agent. The
service snapshots source and declared local inputs, records their hashes and
arguments, and runs the experiment in the configured execution backend (Bubblewrap
by default; see [Trust model](#trust-model)). Select an installed tool with
`capability=NAME`. New studies expose all available installed tools by default;
restrict them via **Tool access** or `--capabilities DIR` (`--capabilities none`
for Python only). Each receipt binds the runtime identity used, and resumes keep
the study's frozen tool registry.

## Request help and receive helper results

In a study launched with the research director enabled (`--director`), the worker
can request assistance:

```python
help_request = lab.request_help(
    "The diagnostic disagrees with the reference. Check the reader and numerical method independently.",
    success_criteria="Return a tested reader correction and an independent analysis of the discrepancy.",
    context="Describe observations, attempted fixes, relevant assumptions and unresolved questions.",
    files=["reader.py", "measurements.json"],
    key="diagnostic-help-1",
    feedback_requirement="required",
)
lab.wait("Await the requested independent checks", help_requests=[help_request["id"]])
# End this turn. After the host resumes the worker:
response = lab.help_status(help_request["id"])
```

A help request wakes the director immediately (subject to backoff and study
budget). The director can return advice via `help_replies` or spawn `helper_tasks`
with focused deliverables and timeouts. The worker can keep doing independent work
while helpers run or block with `lab.wait`.

Set `feedback_requirement="required"` when you need the feedback before
finalizing, or `"advisory"` for optional help (studies can enforce supplying this
field via `helper_policy.require_feedback_requirement` in the manifest).

Each helper runs in a fresh context and private working directory using the
study's worker backend/model. `CONTEXT.json` carries the request, criteria,
original task, operator instructions, recent notes, and evidence IDs, and
attached files are snapshotted with hashes under `inputs/`. Two helpers run
concurrently by default; the director can tune `operating_limits.helper_workers`
(`0` pauses helper dispatch, any `N >= 1` sets an explicit cap with no built-in
upper bound, and `null` restores 2). Helpers share the study deadline, finish
before the report reserve, and are tracked in supervisor token accounting.

### Completion and return

Helpers write `HELPER_RESULT.json` with `status` (`completed` or `blocked`),
`summary`, `artifacts`, `checks`, and `unresolved`. The host validates the result
schema, required deliverables, unmodified inputs, and output hashes before
exposing artifacts. Use `lab.wait(..., helpers=[task_id])` to wake on a single
helper rather than the whole batch.

A help request becomes `resolved` once advice arrives or all helper jobs reach a
terminal state; inspect each helper's status and checks before acting on it.
Returned files never overwrite the parent's workspace—import selected artifacts
to a new path:

```python
lab.import_helper_artifact("helper_TASK_ID", "corrected_reader.py", "candidate_reader.py")
```

Imports verify the recorded hash and refuse existing destination paths. Imported
code must go through normal execution, methods review, and claim review to
produce study evidence. Helpers run local checks only and cannot approve claims
or spawn nested helpers.

Requests and assignments are replay-safe across controller restarts (reusing a
key with different content is rejected). Keep helper subprocesses in the helper
session without daemonizing so cancellation and shutdown clean them up reliably.
Pausing or stopping the study cancels active helpers while preserving completed
artifacts and flushed usage counters.

## Exploratory analysis and advisory progress

`lab.run` defaults to evidence collection. Studies with automatic tool access
require methods review for instrument-backed evidence, while an operator-configured
methods requirement applies to all evidence including postprocessing. For
diagnostics, arithmetic checks, or reductions before method approval, use:

```python
analysis = lab.analyze("reader.py", inputs=["recorded-data.json"],
                       outputs=["analysis.json"], parent_experiment="exp_SOURCE_ID")
```

`lab.analyze` snapshots source and inputs and records an exploratory diagnostic
receipt; qualify the method and run fresh `stage="evidence"` experiments before
submitting a claim review.

Method proposals accept `validation_experiments` and `blocker_experiments` as
lists of `exp_...` receipt IDs (legacy `blockers` is an alias). Place scientific
caveats in `limitations=["..."]`.

An optional progress target links planning to a recorded numeric measurement:

```python
lab.progress(experiment="exp_EVOLUTION_ID", output="result.json",
             path="actual_end_ns", quantity="3D time reached", unit="ns",
             target=20.5, baseline=0, estimate_rate=True,
             series="same-model-grid-seeded",
             limitations=["Startup throughput may change near stagnation"])
```

The host verifies the output hash and numeric value, while quantity, unit,
baseline, target, and series are declared by the researcher. Use the actual
starting time as the baseline for a restart, and keep distinct grids, geometries,
or windows in separate series. Linear throughput estimates use measured evolution
wall time (excluding analysis/review) and appear under **Scientific coverage &
cost** in the run monitor alongside automatic execution timings.

Identical `lab.run` requests reuse the same receipt; change `key` for an
intentional replicate. Result files live under `experiments/ID/workspace/` and
are hash-checked at review. Recorded experiment storage defaults to 4 GiB per
experiment and 8 GiB per study (configurable via `--max-experiment-bytes`,
`--max-total-bytes`, and optional director storage delegation; see
[oversight and storage limits](minimal-oversight.md)).

## Independent review and hypothesis repairs

A review request returns a persistent receipt. End the model turn after
submitting it so the supervisor opens a fresh reviewer context and records the
verdict. Reviewers inspect source, data, and documentation with read-only tools
without modifying evidence, and return concrete gap lists when evidence is
missing. Each review targets one claim ID and statement.

Under the CLI default `repair` completion policy, a supported root claim or an
accepted falsification followed by an independently supported repair completes
the study. Under the `answer` policy (the web workspace default), an accepted
root falsification also completes the study. Pending reviews survive pauses and
deadlines.

For a repair, commit the prediction and exact commands first:

```python
plan = lab.commit("Refined claim ...", source="validation.py",
                  cases=[["--case", "a"], ["--case", "b"]],
                  acceptance="Predeclared quantitative criteria ...", inputs=[],
                  parent="root", rationale="Smallest justified change and why ...")
fresh = lab.run("validation.py", args=["--case", "a"],
                outputs=["result.json"], commitment=plan["id"])
# Execute all committed cases, then review their receipts with claim=plan["id"].
```

Supported claims require active counterexample testing via `challenge` (strategy,
experiments, and outcome)—for example boundary cases, failure-prone regimes, or
exhaustive finite-domain tests. Each repair names its parent (`root` or an
earlier commitment ID) and justifies every changed assumption, creating a
branching hypothesis tree. Every ancestor must have an accepted falsification
before a supported descendant can close the study.

The service rejects modified committed source/arguments, retrospective relabeling
of earlier runs, and omitted committed cases. Reviewers also check scientific
meaningfulness (for example, testing a fitted range only on its own fitting data
is rejected).

Native-thread continuation prompts stay concise while full instructions remain in
`research/RESEARCH_GUIDE.md`. Use `lab.status(compact=False)` for full receipt
metadata, and for long solvers prefer separate recorded cases and reserve time
for validation and synthesis.

## Trust model

Native CLI agents and helper workspaces use a cooperative same-account trust
model: private directories prevent accidental collisions between agents, and
host-only Python methods form an API boundary rather than an OS security sandbox.
For untrusted or multi-tenant isolation, run under separate OS accounts or
containers. Recorded numerical experiments run under the study's configured
execution backend (Bubblewrap by default; see
[restricted hosts](restricted-containers.md) for cooperative backend limits).

## Watching and controlling a study

A terminal launch prints live activity, backend/model, elapsed/remaining time,
and experiment/review counts (redirected output uses periodic plain status lines;
pass `--quiet` to suppress them). Open `simjecture web /path/to/study` or run
`simjecture status /path/to/study` to inspect the evidence and hypothesis tree.

Pause stops the agent at the supervisor boundary while allowing active numerical
jobs to finish within their timeouts. Resume keeps the original deadline and
policy. Cancel and deadline exhaustion stop active numerical workers. Transient
provider failures retry with backoff until the deadline; authentication,
permission, and exhausted-quota errors pause with evidence intact. Provider
usage is recorded from completed-turn counters (deduplicated per native thread on
resume), with unreported counters shown as unknown.
