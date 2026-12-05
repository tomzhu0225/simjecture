# How the system fits together

Simjecture separates the agent's freedom to investigate from the authority to
accept a scientific claim. The same autonomous workflow runs in both the browser
workspace and the headless CLI.

## Human direction and study state

A conversation helps prepare the question, scientific scope, operator requirements,
instruments and resource budget. Launching records that brief. The root hypothesis,
requirements, completion policy and deadline stay fixed within the study.

Steering adds visible guidance for the next checkpoint. A continuation creates a
linked phase with its own agreed brief and budget, preserving the previous phase.
See [continuation and steering](../how-to/continuation-steering.md).

## Worker, director and reviewers

| Role | Responsibility | Authority |
|---|---|---|
| Human researcher | Choose the question, assess relevance, guide interpretation | Launch, steer, stop and prepare continuations |
| Research worker | Plan, implement, run experiments, challenge and repair claims | Submit work, request help and reviews, inspect returned helper artifacts |
| Research director | Assess feasibility, time remaining and scientific coverage | Request a recorded replan, stop named experiments, and assign temporary helpers |
| Temporary helper | Complete a focused coding, analysis, or investigation task | Work in a private directory and return artifacts; no scientific acceptance |
| Methods reviewer | Assess an instrument-backed implementation and commissioning | Approve or return gaps for the proposed method |
| Claim reviewer | Assess whether evidence supports or falsifies the target | Return a scientific verdict |
| Host evidence service | Preserve state and enforce recorded rules | Validate identities, receipts, commitments, and completion conditions |

All roles can share one provider or use separate models. Only reviewers approve methods
or claims; the [director](../how-to/minimal-oversight.md#research-director-stop-and-replan)
manages strategy, resource adjustments, and helper assignments.

When the director is enabled, the worker can request help directly or delegate subtasks
to concurrent helpers. Helpers inherit selected context and files, run on the
configured agent backend, and return their artifacts to the parent worker. See
[help requests](../how-to/research-service.md#request-help-and-receive-helper-results).

## Agent runtime and evidence service

Native agents retain their normal shell, filesystem, and configured tools. A
compatible-API worker is also available. The service exposes a compact `lab`
client for recorded experiments, prospective repair commitments, review requests,
notes, and progress. See [the research service API](../how-to/research-service.md).

The host maintains its own ledger and report. It records scientific state from
receipts and review decisions rather than inferring success from an agent's final
message. Review gaps can resume the investigation; transient provider disconnects
retry within the same wall budget. Authentication or exhausted-quota failures
pause the run and appear in the study status.

## Local and remote numerical execution

Experiments can run locally or on selected SSH workers. Their frozen inputs,
resource requests, execution outcomes, and retained files share the same research
record. Detached numerical jobs survive an agent turn or coordinator restart, and
an unreachable worker stays marked pending until its job is reconciled. See
[SSH workers](../how-to/ssh-workers.md).

## Execution and trust

Bubblewrap is the default numerical execution backend where the host supports user
namespaces. PRoot and native-process backends support restricted trusted hosts but do
not provide an OS security sandbox; native agent tools also run with host-account
access outside the numerical sandbox.

The public service uses per-visitor ownership, quotas, and a separately configured
executor. See [server deployment](../how-to/public-trials.md) and
[security guidance](https://github.com/tomzhu0225/simjecture/blob/main/SECURITY.md).

## Scientific evidence and completion

The [evidence guide](evidence-and-claims.md) explains source/output identity,
methods qualification, counterexample search, fresh repair tests, and independent
review. The saved `answer` or `repair` completion policy determines which reviewed
outcomes complete the study.

## Historical workflows and records

Legacy classic/MVP, DSH, structured, and frontier launch routes have been removed;
existing records remain inspectable. See the [migration guide](../how-to/minimal-migration.md),
[classic architecture](../archive/classic-architecture.md), and
[classic evidence model](../archive/classic-evidence-and-claims.md) for historical
runs.
