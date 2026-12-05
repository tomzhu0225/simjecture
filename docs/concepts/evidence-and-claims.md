# From an experiment to a scientific claim

An investigation should let you trace its conclusion back to the exact question,
method, computation, and observations that support it. Simjecture records those
connections and requires a separate review before accepting a scientific claim.

## Three different kinds of progress

| Record | What it establishes | What remains to be checked |
|---|---|---|
| Exploratory result | An idea, pilot, or diagnostic worth investigating | Suitability as decisive evidence |
| Successful recorded experiment | The frozen command ran and produced the recorded outputs | Numerical validity and scientific interpretation |
| Independently reviewed claim | A separate reviewer accepted support or falsification within a stated scope | Domain peer review and generalization beyond the tested regime |

Solver failures, timeouts, and open review requests are tracked separately from
accepted scientific verdicts in the study ledger and **Evidence & review**.

## What an experiment records

The service snapshots the submitted source and declared local inputs before
execution. Its receipt records arguments, source/input identities, the selected
runtime, execution status and retained output hashes. For remote jobs it also
tracks the worker and submission identity. Important analysis must be recorded
if a conclusion depends on it.

Review verifies artifact hashes rather than relying on filenames. Failed, canceled,
or interrupted executions are labeled accordingly so useful partial data remains
inspectable.

Native agent tools support exploration and development, while decisive evidence enters
through recorded experiments. Read [execution boundaries](architecture.md#execution-and-trust)
for the distinction between a cooperative agent and a confined numerical job.

## How methods become eligible

Instrument-backed studies can require methods review. The worker submits the
implementation, runtime binding, commissioning experiments and known limits.
The methods reviewer checks the proposed procedure before evidence execution.
Changes to bound source or dependencies require a revised proposal.

A readiness check confirms that a tool can run its checked example. Commissioning
addresses the model, boundaries, and diagnostics relevant to the proposed study.
Standard Python scripts do not require formal methods review unless specified in the
study requirements. See [methods oversight](../how-to/minimal-oversight.md).

## Counterexamples and minimal repairs

A candidate counterexample must meet the original claim's assumptions and violate
its prediction. The reviewer checks the numerical controls needed to distinguish
that failure from an implementation or measurement error.

A repair preserves its parent statement and the evidence that falsified it. The
worker must explain which assumption, scope or bound changes and why that change
is the smallest scientifically justified repair. Restricting the domain merely to
hide a failed case does not supply that explanation.

Before validation, the worker commits the replacement statement, acceptance rule,
source and exact planned commands. All committed cases need fresh recorded
execution. The service rejects altered committed inputs and retrospective
relabeling of previous runs. Independent review checks whether the replacement
predicts something beyond the observations used to design it.

For any supported claim, the worker must supply evidence of a counterexample
search: the challenge strategy, actual experiments and their outcomes. There is
no mandatory number of experiments; their adequacy depends on the proposition.

## What independent review does

The reviewer runs in a separate context and receives the target claim, operator
requirements, selected experimental evidence, source and scientific argument.
For a repair it also receives its ancestry and accepted counterexamples. Codex
reviewers can inspect relevant source and data with read-only tools; other
backends retain their configured review restrictions.

The reviewer can accept support, accept falsification, or identify missing
evidence and a next test. The research API exposes submission and review status;
it does not let the worker grant itself scientific approval. The host separately
checks whether the verdict satisfies the study's completion policy.

Deterministic checks verify artifact hashes, committed commands, claim identity, and
completed cases; independent review records the scientific judgment on reference
accuracy, convergence, controls, and repairs so domain experts can audit and build on
it.

## When a study finishes

| Completion policy | Reviewed outcomes that can complete the study |
|---|---|
| **When the question is answered** (`answer`) | Support or falsification of the original claim; a qualifying supported repair can also complete it |
| **When the claim holds, or a fixed version does** (`repair`) | Support for the original claim, or accepted falsification followed by an independently supported repair |

The local browser defaults to `answer`; the CLI defaults to `repair`. The hosted
service currently uses `answer`. A repair's ancestry must have accepted falsifications
before a supported descendant can complete the study.

Open review gaps keep the investigation running while budget remains. The absolute
wall deadline survives restarts and preserves all partial findings if the clock
expires.

## Inspect the record

Start with **Evidence & review** in the workspace. On disk, a study directory contains:

| Location | Contents |
|---|---|
| `research.json` | Original hypothesis, budget, and saved scientific policy |
| `experiments/` | Frozen numerical workspaces and execution receipts |
| `commitments/` | Prospective repair statements and planned cases |
| `reviews/` | Claim-review requests and decisions |
| `director/`, `director-acks/` | Strategy decisions and the worker's recorded responses |
| `STUDY_LEDGER.md`, `research_report.json` | Host-generated summaries of execution and scientific state |
| `research/RESULTS.md` | The worker's scientific narrative, citing the underlying records |

See [the current recorded demo](../demos/kepler-energy.md) for concrete examples.
The original [classic evidence model](../archive/classic-evidence-and-claims.md)
is documented separately for inspecting historical campaigns.
