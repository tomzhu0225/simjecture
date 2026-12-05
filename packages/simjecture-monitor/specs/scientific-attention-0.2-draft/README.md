# Scientific attention 0.2 draft: knowledge support and training data

> **Status:** Draft v0.2 specification adding scoped knowledge-support fields
> and a synthetic procedural bootstrap generator to the
> [0.1 draft](../scientific-attention-0.1-draft/README.md). Both versions remain
> available.

## Decision and observation changes

The five attention actions retain their meanings. Two additional fields describe
the requested support without expanding the action vocabulary:

| Field | Values | Meaning |
| --- | --- | --- |
| `support_kind` | `none`, `knowledge_lookup`, `literature_review` | What support is requested |
| `question_ref` | Visible question alias or `null` | Which recorded knowledge gap it addresses |

For example, a scripted preference after a recent unsuccessful knowledge search is:

```json
{"action":"request_worker_help","support_kind":"literature_review","question_ref":"q0","basis":"missing","evidence":["e1","e2"]}
```

The model emits this compact `Choice` payload, and the host binds its aliases
to canonical IDs and the exact input hash in `Decision`. Requests are
provisional until admitted by the host gate.

`knowledge_lookup` permits `recheck` for an approved retrieval, or
`request_worker_help`/`wake_director` for interpretation. `literature_review`
permits the latter two expert routes. `none` requires `question_ref=null`.
The model selects from recorded questions supplied by the host adapter rather
than issuing arbitrary search commands.

Observations add `questions`, `retrieval_history`, and
`retrieval_history_complete`. Each question records its text, public supporting
evidence, context hash, and resolution state. Retrieval records include the
question/context, requested support and action, execution status, result
category, age, reuse allowance, retry cooldown, and receipt references (a
completed search requires a receipt even when it finds no matches).

The packed view retains all question and retrieval evidence, even when marked
optional, and reports `insufficient_budget` if the required view does not fit.
Raw IDs and hashes map to local aliases and context-equality flags in both
named JSON and column formats. Tokenize with the target 0.2 chat template
rather than reusing 0.1 token counts.

## Avoiding repeated attention

The reference gate retains freshness, grounding, quiet-window, and persistence
checks from 0.1, and additionally suppresses work for resolved questions, active
same-context investigations, and recent reusable results. Unknown retrieval
history requests a `recheck`. Failed retrievals honor a cooldown; changed
context or expired results permit another lookup. A recent local search can
still escalate to helper interpretation or a literature review.

Persistence is tracked per policy and support/question route: a changed choice
resets confirmation, and different questions do not combine confirmations.
Expert dispatches are deduplicated across routes for the same incident, while
local lookups update retrieval history without consuming the expert dispatch
allowance. Persistent transactions, context/revision tracking, retrieval
execution, and deadline watchdogs are provided by the host.

JSON schemas validate structure; the reference Python layer checks compatible
actions, cross-record references, and receipts, and host admission enforces
temporal and current-state constraints.

## Pointwise data and LoRA

A visible observation paired with a target `Choice` forms a pointwise supervised
example for SFT or teacher distillation (see the
[PEFT LoRA documentation](https://huggingface.co/docs/peft/main/en/conceptual_guides/lora)).
Keep three supervision tiers distinct:

1. **Scripted procedural examples:** schema adherence, quiet periods, retrieval
   history, missing state, and consistency checks for bootstrapping behavior.
2. **Reviewed scientific decisions:** trace prefixes and constructed cases
   labeled by domain reviewers or a stronger teacher, preserving uncertainty
   when multiple choices are valid. Future evidence may inform labeling but
   must not enter the pre-decision model input.
3. **Executed intervention outcomes:** continuations after proposed actions
   measuring scientific correctness, interruptions, missed issues, detection
   delay, and compute cost for utility estimation and RL with behavior-policy
   provenance.

The included procedural generator covers tier 1, synthesizing authored
preferences from visible state (for example, escalating to a literature review
after an unsuccessful scoped lookup).

The pilot build generates **16,000 examples across 1,000 base-context groups**
(16 scripted conditions per group): 13,024 training, 1,600 validation, and 1,376
synthetic-audit rows. All variants of a context stay within one split with zero
exact duplicates, conflicting targets, or cross-split context leakage. All three
splits share the same 16 procedural mechanisms and three synthetic science
vocabularies.

The mixture includes 7,000 `observe` rows, healthy quiet windows,
pending/recent/stale/different-context searches, resolved questions, missing
telemetry, persistent silence, and measurement/receipt disagreements, using
authored class proportions.

Each JSONL row stores `input_text` and `target` separately from provenance and
supervision metadata. **Train only on `input_text` and `target`**, not the full
row. Utility and behavior-probability fields are null and `rollout_validated` is
false. Tokenize with the target chat template and reject or repack oversized
inputs rather than silently truncating them.

For real-world evaluation, hold out entire task families and live episodes,
tune thresholds on development data, and report false expert wakes per healthy
operating hour alongside missed incidents, detection delay, and task completion.

## Reproduction

Run from the repository root with the monitor package on `PYTHONPATH`:

```bash
export PYTHONPATH=packages/simjecture-monitor/src
.venv/bin/python packages/simjecture-monitor/scripts/export_attention_support.py \
  --output packages/simjecture-monitor/specs/scientific-attention-0.2-draft --check
.venv/bin/python packages/simjecture-monitor/scripts/build_attention_curriculum.py \
  --groups 1000 --seed 20261025 --output /path/to/new/bootstrap-16k
.venv/bin/pytest packages/simjecture-monitor/tests -q
```

The builder refuses to overwrite an existing output directory. The committed
[manifest](bootstrap-manifest.json) records exact data/source hashes, split
sizes, and action counts alongside the small committed examples; a build is
complete only once its manifest is written.
