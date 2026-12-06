# Continue and steer an investigation

For more time on the same active question, use [Extend time](extend-study.md).
This updates the current study's clock with an operator audit record. A continuation
is for a finished study, a revised question, or a new phase with its own scope.

## Continue after a deadline or change direction

Open the study in **Autonomous study**, or open its **experiment monitor**.
Choose **Continue investigation**, describe the follow-up, choose a new wall-time
budget, and select working files to inherit. Choose **Prepare directly** to review
the study brief and agent/model selection before clicking **Start research**.

The new study links to its parent. Selected programs and readers are copied to
`research/inherited/`. A compact `continuation_input/brief.json` summarizes counts,
recent notes, and pending reviews. A hash-verified snapshot outside the writable
research folder preserves the original files and a record summary. Large raw results
stay at the parent's receipt paths; copy them if continuing on a different machine.
Inherited files and prior method approvals serve as starting context; the new phase
runs fresh experiments and methods review.

The original hypothesis, instructions, pending reviews, and deadline stay intact on
the parent study. Each phase has a separate budget and can use a different agent or
model. Required instrument rules are inherited unless overridden for a new CLI phase.
Keep the parent directory available for receipt and raw-data inspection. If the parent
is still active, the handoff captures recorded context at the new phase's launch.

CLI equivalent:

```bash
simjecture study --campaign runs/phase-2 --continue-from runs/phase-1 \
  --instructions-file next-phase.md --inherit-file calculation.py \
  --inherit-file analysis.py --backend builtin --model deepseek-flash \
  --provider-config /private/provider.json --wall-seconds 7200
```

Omit `--hypothesis-file` to keep the original question, or pass a new file to
revise it. Configure the execution backend appropriate to the host; the backend is
checked fresh for each new phase. Selected files are limited to 128 files (1 MiB
each, 16 MiB total including metadata). Hidden configuration, known credential
filenames, symlinks, and `lab.py` are excluded.

## Prepare the continuation with an agent

The continuation dialog also offers **Prepare with agent**. You can leave the
follow-up description blank if you want to discuss the direction first. Select
initial files and a proposed budget, then choose that button to open the chat.

The interactive agent receives a parent-study context file: original question,
previous instructions, limitations and review state, selected files, your guidance
and the proposed budget. It can ask focused questions and call `draft_study` to
prepare or revise the continuation brief. It may refine the inherited file list;
the host checks every selected path against the parent's research workspace.
Parent lineage and the inherited instrument registry carry across later chat turns
and agent-written briefs.

**Prepare with agent** also appears beside the parent-study link in an existing
continuation conversation, so you can refine a directly prepared draft later.
If no model is configured, the parent selection carries over: choose an agent in
chat and use that button again. The resulting brief appears in **Autonomous
research**. Chat preparation drafts the brief; launch separately with **Start research**.

## Give advice during a study

Choose **Send guidance** beside the study controls to add an observation, paper URL,
alternative interpretation, or suggested experiment. Guidance is queued for the next
agent checkpoint. **Operator guidance** shows its timestamp and whether it has been
included in a worker prompt. Recent guidance is repeated after session recovery, and
independent reviewers also receive it with its scope and timestamp.

```bash
simjecture steer --campaign runs/phase-2 \
  --message "Measure boundary Poynting flux independently; do not infer it from energy closure."
```

Guidance is advisory—it does not alter study rules, extend the budget, or interrupt
running jobs. Use Pause/Stop to control execution, **Extend time** to add budget,
and **Continue investigation** to change scope or start a new phase.

## Conversation continuity

From **Study details · Evidence & review**, **Continue investigation** opens the
workspace with the study selected. For a workspace-owned study, the next proposal
stays in that conversation; resolve any active agent turn or unlaunched proposal
before preparing another.

Standalone CLI studies create a conversation on submission. If a network error occurs
while continuing a standalone CLI study, check the conversation list for
**Continue:** before submitting again.
