# Scientific attention interface 0.1 draft

> **Status:** Draft v0.1 specification and in-memory reference implementation.

This contract defines observations, model-visible representations, attention
requests, and host admission rules for lightweight decision models supervising
scientific workflows. Model weights and training methods are replaceable.

## Three records with different responsibilities

1. **Observation:** canonical, versioned scientific context and public evidence.
   Full source identities and hashes remain here for replay and audit.
2. **PackedView:** the exact text supplied to a model, its digest, tokenizer
   profile, selected evidence, and recorded omissions. The adapter counts its
   full input in model tokens, including chat framing.
3. **Decision:** a proposed action bound to that packet and model view. The host
   separately records admission, dispatch, returned assistance, and outcome.

JSON schemas are in [schemas](schemas). Structural schema validation is necessary
but not sufficient: the cross-field and temporal requirements below must also be
implemented. The [Python reference](../../src/simjecture_monitor/attention_contract.py)
validates cross-field invariants; [admission code](../../src/simjecture_monitor/attention_admission.py)
demonstrates the temporal rules. The JSON contract can be implemented without
Python, Simjecture or the Intern-Decision model.

## Inputs and their priority

| Input block | Required meaning | Why it belongs in the small context |
|---|---|---|
| Task and scientific contract | Current objective, phase, original units and criteria; a valid negative result remains valid science | Defines what progress and correctness mean |
| Current state | Worker active/parked/unknown; workflow closure; assistance for this incident | Prevents obsolete or duplicate requests |
| Timing and expectations | Operation age, actual progress age, heartbeat age, declared quiet window, remaining retries and budget | Distinguishes liveness, progress and expected waiting |
| Scientific evidence | Measurements with units, validity, public references, source roles and ages | Supports semantic checks beyond process exit codes |
| Recent events | Relevant tool results, changes, unresolved evidence and previous assistance | Supplies enough temporal context to recognize recurrence or recovery |
| Coverage | Required channels missing, excerpts and omitted evidence | Makes uncertainty visible instead of inventing normality |

Producers MUST distinguish observed instrument facts, host facts, worker claims
and operator declarations using `origin`. A worker's expectation is not verified
physics. Source hashes bind records; they do not prove that a measurement is true.
Public reference values must retain their scientific source and interpretation.
Hidden evaluator labels, expected actions, split names and retrospective rewards
MUST NOT enter the model view.

Measurements preserve their numeric values and units. Missing and invalid values
are explicit nulls, never zero. Non-finite JSON numbers are rejected. Dimensionless
values use an explicit convention such as `1`. Domain profiles must define their
metric names, unit vocabulary, reference conventions and progress milestones.
There is no universal physical-convergence threshold in this interface.

All duration comparisons use one observer's monotonic clock, identified by
`clock_id`. A restart or incomparable clock invalidates old timing decisions.
Simulation physical time is a scientific measurement with its own unit; it is
not the observer's elapsed wall time. A fresh heartbeat establishes liveness and
does not reset the age of scientific progress. Progress must belong to the
current operation and its declared milestone definition.

`workflow_state=complete` means the host has closed the workflow under its
declared completion contract, including required feedback. Process exit zero,
report-file existence or an agent's claim does not establish closure. New evidence
that invalidates a closed workflow must open a new host-owned incident/revision.

`incident_id` groups a suspected issue; it is not a fault diagnosis. The host owns
it and keeps it stable across repeated observations, changing output text and
alternative requested recipients. New incidents and reopened generations must
follow a recorded lifecycle. A model cannot mint identities to evade deduplication.
Assistance state is scoped to this incident; help for another worker or independent
problem must not suppress its attention request.

## Efficient representation and token budgets

Standardize semantic fields and output meanings, not numeric token IDs. Token IDs,
chat templates, special markers and cache behavior differ between model families.
Each adapter publishes the exact mapping and checks any claimed single-token
symbols against its own tokenizer.

The reference view uses a fixed instruction/action prefix followed by a
self-contained state and selected evidence. It replaces opaque record/source IDs
with short aliases and keeps hashes, storage locations and transport identities
in the audit receipt. Meaningful source roles and published request/source
disagreements stay visible. A semantically meaningful filename or run property
must not disappear merely because opaque IDs are shortened.
Aliases are local to a PackedView; consumers resolve them through that view's
receipt and must not assume `e2` identifies the same evidence in another packet.

The default format is named, minified JSON. An experimental column-based format
shares field names across rows and measurements. Both carry the same selected
semantic information (verified by conformance tests). Keep the chosen renderer
fixed and versioned during evaluation and training.

The producer's required-evidence selection policy must be declared ahead of
evaluation. The reference packer keeps task, criteria, timing, current
assistance, coverage, and all required evidence. It adds optional evidence in
recency order, dropping whole records with an omission receipt, without
truncating required quantities, units, references, or criteria. If the required
view exceeds the budget, it returns `insufficient_budget` rather than sending an
oversized view or substituting an `observe` prediction.

Candidate token budgets are 512, 1,024, 2,048, and 4,096 full input tokens.
Select a budget based on intervention quality, alert rate, and cost. A fixed
prefix can support KV-cache reuse in compatible backends; report full input
tokens alongside any cache savings.

Transport can deliver events incrementally, but a stateless model still needs a
self-contained decision context. Sending only the latest delta is not equivalent.
Repeated identical content need not trigger inference on every poll; the host
can schedule evaluation on new evidence and meaningful timer boundaries, such
as the end of a declared quiet allowance. Record the polling and inference cadence
separately so reduced calls do not conceal delayed detection.

## Output vocabulary and evidence

| Symbol in the reference profile | Action | Effect requested |
|---|---|---|
| A | `observe` | Continue the normal observation schedule |
| B | `recheck` | Collect bounded additional evidence using approved readers; no expert wake |
| C | `request_worker_help` | Ask the director to arrange bounded worker assistance |
| D | `wake_director` | Request scientific/workflow review |
| E | `request_repair_judge` | Request independent harness diagnosis and permission review |

The model never approves science, grants permissions, edits thresholds, executes
a repair or directly stops a simulation. Explicit worker help, hard deadlines
and mandatory process cleanup are handled by the host independently of this
discretionary interface.

The deployable profile also requires a short evidence basis (`silence`,
`repetition`, `measurement`, `source` or `missing`) and selected visible evidence
aliases. For example, a compact decoder might emit:

```json
{"action":"D","basis":"measurement","evidence":["e2"]}
```

The adapter maps these symbols and aliases to the canonical `Decision` and
supplies packet, model-view, and policy identities from its own records,
without asking the model to copy hashes or invent incident IDs. No free-form
chain of thought is required. Citations identify the observed evidence the
proposal references.

An action-only backend can use `evidence_basis=whole_view` and
`basis=unspecified` in shadow evaluation without fabricating evidence
attribution. Because the reference admission profile requires selected evidence
and a basis before automatic attention, the legacy four-action model is
shadow-only under this draft. The existing V1 LoRA, four-action policies, and
five-action policies are tracked as distinct policies.

The interface distinguishes `ok`, `insufficient_input`, and `inference_error`
(the latter two set `action=null`). Softmax scores may be retained in a
separate backend audit record alongside calibration metadata; they are relative
scores rather than calibrated alert probabilities.

## Admission and avoidable alerts

The host validates the packet/view binding, current operation and revision,
clock and freshness, evidence visibility, current assistance and durable incident
history before any dispatch. A response may be valid for its original packet
and still be obsolete because the workflow has recovered. Missing required
telemetry requests observation rather than silently establishing health or fault.

For a silence-based request, the reference derives unexplained silence as follows:

```text
unknown progress or quiet context: unknown
inside declared quiet window:     0
after declared quiet window:      min(progress_age, time_since_quiet_end)
no declared quiet window:         progress_age
```

This directly addresses the observed expiry defect: 35 seconds since the last
progress record and 0.14 seconds since quiet ended give 0.14 seconds of unexplained
silence. Quiet allowances must remain within the host's fixed deadline and policy;
they cannot extend those limits. Silence logic does not suppress unrelated
scientific contradictions simply because a quiet interval exists.

The reference profile requires 30 seconds of unexplained silence for
silence-based attention, followed by two distinct observations spanning five
seconds. Confirmation gaps over 10 seconds reset persistence, and responses
older than 15 seconds are treated as stale. Tune these defaults per domain to
balance detection delay against avoidable alerts. Repeated delivery or repeated
inference on a single snapshot does not count as multiple confirmations.

Host admission does not consume an incident's dispatch allowance; only a
recorded dispatch does. The host persists this transaction and the returned
result lifecycle. The reference gate is in-memory conformance code; production
hosts supply persistent state, dispatch, and independent watchdogs.

`recheck` also needs host rate and resource limits. The model may select among
predeclared readers or request a later observation; it cannot generate arbitrary
shell commands, unrestricted file reads or an endless extra-observation loop.
Uncertainty that remains after the observation budget uses the host's declared
fallback. That fallback is recorded separately from a learned escalation.

## How to establish a low false-alert rate

Keep these outcomes separate:

- Mechanically invalid requests: stale, duplicate, invisible evidence or violated
  observation/authority contracts.
- Incorrect anomaly interpretations, assessed using scientific evidence.
- Avoidable expert dispatches, assessed through returned work and controlled
  intervention-versus-waiting continuations. A healthy-case alert can still help;
  an acknowledged alert can still be unhelpful. Unknown utility stays unknown.
- Missed actionable incidents, detection delay and final scientific outcomes.

Report avoidable dispatches per healthy workflow-hour, missed incidents, time to
useful intervention, observation coverage, total expert usage, simulation waste
and monitor cost. Measure long healthy periods with realistic incident prevalence.
Reporting zero alerts alone rewards a monitor that never acts. If no false
dispatch occurs in H healthy hours, a Poisson approximation gives a 95% upper rate
bound of about 3/H; that calculation depends on the rate model and does not
guarantee behavior under correlated incidents or distribution shift.

Use separate development incidents to select thresholds and fit calibrators,
then freeze them before evaluation. Run ablations across named JSON vs. column
formats, token budgets, temporal context, evidence citations, rechecking, and
admission gates. Compare rule-based baselines, lightweight classifiers, the
base decision model, SFT, and RL under the same observation and authority
contracts, using repeated randomized continuations and task-level uncertainty.

## Current conformance and token measurements

Twelve conformance tests cover quiet expiry, persistent silence, replayed
snapshots, recovery during inference, missing state, ungrounded choices,
incident deduplication, packing and omissions, numeric validity, lossless
serialization, out-of-order responses, and agreement with the published schemas
and examples.

[Token measurements](token-counts.json) evaluate three synthetic development
examples with the pinned Intern-Decision tokenizer and route-only chat scaffold.
Inspect the [exact named model input](examples/model-input.txt) alongside its
[canonical observation](examples/progress.json).

| Same complete semantic input | Named JSON tokens | Column format tokens |
|---|---:|---:|
| Current progress and measurements | 747 | 685 |
| Quiet-window expiry | 751 | 689 |
| The same core plus twelve older events | 2,472 | 2,158 |

The column format used 8–13% fewer tokens on these examples. At a 2,048-token
budget the history example retained 12 of 15 records with named JSON and 14 of
15 with columns while preserving all required records. A 512-token cap reported
`insufficient_budget` for the required view.

Generate or check the language-neutral examples and schemas:

```bash
.venv/bin/python packages/simjecture-monitor/scripts/export_attention_contract.py \
  --output packages/simjecture-monitor/specs/scientific-attention-0.1-draft --check
.venv/bin/pytest packages/simjecture-monitor/tests/test_attention_contract.py -q
```

To repeat token measurements using a separate tokenizer environment:

```bash
.venv/bin/python packages/simjecture-monitor/scripts/export_attention_contract.py \
  --output /tmp/new-attention-contract-measurement \
  --tokenizer artifacts/models/Decision-verified \
  --tokenizer-python artifacts/model-fast-env/bin/python
```

## Relationship to existing standards and adoption

[CloudEvents 1.0.2](https://github.com/cloudevents/spec/blob/v1.0.2/cloudevents/spec.md)
provides an event envelope with source, identity and type. An adapter can carry
that provenance into canonical observations; this draft does not replace its
transport or claim CloudEvents conformance. The additional layer is the scientific
decision context, its model view and the meaning of an attention request.

Persistence and deduplication are established monitoring techniques. Prometheus
documents [pending alert durations](https://prometheus.io/docs/prometheus/latest/configuration/alerting_rules/)
and Alertmanager documents [grouping and inhibition](https://prometheus.io/docs/alerting/latest/alertmanager/).
The research question is how to combine such controls with scientific semantics
and learned intervention value, and measure the resulting tradeoffs.

Before a stable release, validate a grounded model adapter and a second
independent producer/consumer implementation, add language-neutral temporal
conformance traces, and run a prospective evaluation. Incompatible field or
action semantics require a new version; records retain the original schema,
renderer, tokenizer, and policy identities. This contract can be used as an
optional Simjecture package or implemented independently by other projects.
