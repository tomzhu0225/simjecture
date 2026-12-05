# Research memory and experimental comparisons

Simjecture automatically maintains an experiment journal and injects a compact
journal view into every research prompt, including fresh and recovered sessions
(following the controller-managed journal pattern used by AIDE). The researcher
receives current history automatically without invoking a helper. The journal,
notes, and synthesis are working memory; formal claim adjudication stays in
`lab.review`.

## Automatic controller work

For every recorded attempt the host saves source, input, and runtime identities,
command arguments, execution outcome and timing, failure diagnostics, and
hash-checked scalar result excerpts. Full projections live in `journal/attempts/`,
and checkpoint summaries live in `journal/summaries/`.

Attempts sharing an entrypoint are linked chronologically, with implementation
changes detected from source, dependency, and runtime hashes. Worker-supplied
parent links stay separate from chronological ordering.

After a batch of results, an implementation change, or session recovery, the
controller may run a short tool-free synthesis using the reviewer model to record
observations, provisional interpretations, open questions, and candidate next
tests with validated receipt references. Synthesis runs on a strict time budget
(up to 45 seconds per call, spaced at least 5 minutes apart, capped at 300 seconds
or 3% of the wall budget) and defers to claim or method reviews; synthesis
failures never interrupt the researcher.

The worker-facing journal context is capped at 6,000 UTF-8 bytes (with omission
counts and full-record paths shown), and the generated brief defaults to 16,000
bytes. The optional helpers below enrich this record.

## Preserve the distinction between measurements and explanations

```python
from lab import lab

observation = lab.note(
    "No onset was measured before t=8.",
    kind="observation", experiments=["exp_recorded_id"],
)
interpretation = lab.note(
    "Numerical diffusion and a physical pressure barrier remain competing explanations.",
    kind="interpretation", experiments=["exp_recorded_id"],
)
question = lab.note("Is the current layer resolved?", kind="question")
```

Experiment links validate against real receipts and store their execution-binding
fingerprints. Literature URLs can be attached through `sources=["https://..."]`.

Correct a note by submitting a new note with `supersedes=old_note["id"]`; the
previous entry stays in history. Use `kind="implementation"` for code fixes so
they stay distinct from hypothesis repairs (which use `lab.commit` and independent
review).

## Write down what an experiment can distinguish

```python
plan = lab.note(
    "Refine the mesh while holding the physical setup fixed.",
    kind="next_test",
    alternatives={
        "numerical diffusion": "the onset changes appreciably with resolution",
        "physical barrier": "onset and magnetic pressure converge together",
    },
    estimated_seconds=600,
)
receipt = lab.run(
    "calculation.py", outputs=["result.json"],
    parent_experiment="exp_recorded_id", purpose="diagnostic", plan=plan["id"],
    stage="exploration",
)
```

Estimated duration is advisory for planning. Notes link intentions to attempts,
while receipts record what ran. Optional `purpose` labels (`baseline`, `debug`,
`diagnostic`, `comparison`, `validation`, `timing`, `parity`) categorize attempts
in the journal.

## Compare recorded values without retyping them

```python
comparison = lab.compare(
    ["exp_baseline", "exp_refined"],
    {"onset": ["result.json", "onset.reconnection_onset"],
     "divergence": ["result.json", "final_state.divb_max_scaled"]},
)
```

The helper verifies selected output hashes and returns each scalar with its
experiment ID, artifact hash, and JSON path, distinguishing failed jobs, missing
fields, invalid JSON, and recorded `null` values. Fix invalid or non-finite JSON
through a new recorded analysis, and extract compact summaries for large or binary
outputs before comparing.

## Resume from compact state

`lab.brief()` returns a compact JSON view (default 16,000 UTF-8 bytes) of the
hypothesis, independent review state, active jobs, recent attempts, unresolved
questions, proposed tests, and missing committed cases. Omitted entries are
counted while full records remain accessible; long hypotheses are labeled as
abridged, and notes are labeled as unreviewed.

The host writes `research/RESEARCH_BRIEF.md` and `research_brief.json` at
checkpoints so fresh or recovered native sessions receive current state directly
in their prompt. Full receipt status is available through `lab.status()`, and
history through `lab.notes(limit=20, offset=0, kind="observation")`.

`experiments.tsv` provides a generated attempt ledger including failed runs,
source hashes, argument lists, parent links, and wall execution time for each
attempt.
