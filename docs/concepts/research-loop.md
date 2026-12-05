# The autonomous research loop

You bring a scientific question, a starting hypothesis, and the conditions under
which an answer would matter. Simjecture gives an agent a fixed time budget to
investigate it while keeping an inspectable connection between each claim, the
experiments behind it, and the decisions made in review.

[![Human direction and director oversight connect scientific hypothesis testing with independently reviewed instrument development.](../_static/architecture/research-loop.png)](../_static/architecture/research-loop.pdf)

## 1. Agree on the question

Start in a conversation. Supply the physical model, relevant observations or paper,
available instruments and a time budget. The agent can help turn these into a
testable statement. Review the study brief before launching; the original question
and operator requirements become part of the record.

A useful hypothesis predicts a measurable outcome in a stated domain. For example,
"energy error below this threshold implies position error below that threshold
over twenty orbits" specifies an implication that an experiment can challenge.
"Study orbital dynamics" leaves the success criterion open.

## 2. Let the agent choose the experiments

The worker chooses its plan, writes code, uses its native tools, and selects which
numerical experiments to run next. It can develop diagnostics, commission an
instrument, and explore alternatives. A research director monitors strategy and
affordability, and can request a recorded replan.

The worker submits decisive computations through the experiment service. Each
submission preserves the source and declared inputs, command, runtime identity,
execution outcome and output hashes. You can follow active jobs and open the
actual files from the study.

## 3. Search for a counterexample

A successful simulation tells you that a computation ran. The scientific question
is whether its result challenges or supports the stated prediction. A candidate
counterexample needs the relevant controls: units, reference calculations, numerical
resolution, model assumptions and uncertainty.

For a supported claim, the reviewer requires evidence of an active challenge.
Boundary cases, failure-prone regimes or an exhaustive finite test can be useful.
The worker explains which tests challenged the claim and what happened.

## 4. Repair a falsified hypothesis

With the **When the claim holds, or a fixed version does** completion policy, an accepted
counterexample starts another scientific step. The agent proposes a replacement,
explains the smallest justified change and preserves the parent claim and its
counterexample.

Before testing that replacement, it commits its statement, acceptance rule and
exact planned computations. Fresh experiments then test those predictions. The
system checks source and command identity and that the committed cases were run;
the reviewer judges whether the repair explains the failure and is scientifically
meaningful. Further counterexamples can produce further branches.

The **When the question is answered** policy also permits a reviewed falsification of the
original claim to finish the study. New browser studies default to this policy;
the headless CLI defaults to the repair policy. The hosted service currently
uses the answer policy; use a local workspace or CLI study for the full repair loop.

When no further feasible test remains and no active jobs, pending reviews, or
unaddressed guidance are open, the director can finish early with an independently
reviewed final report recording any unresolved findings.

## 5. Review the evidence independently

A separate agent context examines the target claim, frozen source, results,
controls, counterexample search, and (for a repair) its ancestry and prospective
commitment. It can accept support or falsification, or return specific evidence
gaps that send the worker back to investigation while time remains. The worker cannot
approve its own claim through the research API; see
[how independent review works](evidence-and-claims.md).

## Keep human insight in the loop

You can inspect intermediate results and send guidance at a checkpoint: consider
a neglected mechanism, compare against a paper, or seek a cheaper complete
calculation. The original claim and requirements stay fixed within the phase.
Changing them or adding time creates a linked continuation with selected prior
files and a new brief.

If the deadline expires before final acceptance, all partial findings and recorded
runs remain preserved to inform the next phase.

## What you take away

- A scientific narrative linked to experiments and reviews.
- The original hypothesis and any committed replacements, with their relationships.
- Frozen experimental inputs and recorded outputs, including failures and interruptions.
- Review decisions, missing evidence, steering and strategy changes.
- Reported model usage and execution costs, with missing measurements identified.

Read [the evidence system](evidence-and-claims.md), follow the
[first investigation](../getting-started/first-run.md), or inspect a
[recorded example](../demos/index.md).
