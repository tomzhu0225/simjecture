# Guided commissioning

Use guided commissioning when constructing a trustworthy starting simulation is
expensive but a validated anchor already exists.

The package declares:

- the capability and exact successful command;
- supplied files and their hashes;
- a compact validation summary;
- an optional concise protocol named by `protocol_path`, containing the
  prospective command sequence, diagnostics, controls, and stopping rules;
- limitations and permitted reuse;
- the operator statement describing what was validated.

## Launch a guided study

```bash
uv run simjecture study \
  --campaign artifacts/guided-study \
  --hypothesis-file demos/resistive_mhd_island_coalescence/hypothesis.txt \
  --instructions-file demos/resistive_mhd_island_coalescence/minimal_instructions.txt \
  --guided-commission demos/resistive_mhd_island_coalescence/guided_commission.json \
  --capabilities /path/to/installed-capabilities \
  --backend codex-glm --model glm-5.3 --wall-seconds 3600
```

Simjecture snapshots the input package outside the writable research directory,
verifies file hashes on reopen, and includes the package descriptor in worker and
reviewer context. Workspace copies can be inspected or adapted. Resume without
resupplying the package (passing a different package is rejected, and a package
cannot be attached after launch). Validate package structure against
`schemas/MVPGuidedCommissioningSpec.schema.json` before launching.

Guided packages provide a verified starting anchor (exploration-stage context),
not study evidence—the agent still runs fresh experiments and methods review for
the hypothesis. Do not pass supplied validation outputs as inputs to `lab.run`.
Omit `--guided-commission` for a skills-only baseline; study reports record whether
guided commissioning was used.

## Separate readiness check

Reproduce the anchor first with a standalone, **model-free** readiness run. This
executes the packaged command through the registered capability and numerical
sandbox without launching a research agent:

```bash
uv run python -m conjecture_solver.research_guidance \
  --guided-commission demos/resistive_mhd_island_coalescence/guided_commission.json \
  --capabilities /path/to/installed-capabilities \
  --output artifacts/island-readiness --wall-seconds 600
```

Use a fresh output directory. On a restricted host, pass
`--execution-backend proot-cooperative`. Inspect `readiness.json` and the run
outputs; pre-existing validation summaries are excluded from experiment inputs.

Inside a guided study, `lab.reproduce_anchor(timeout=600)` submits the exact
packaged command as a recorded exploratory experiment. It excludes supplied
validation summaries from inputs, rejects modified package files, and returns the
same receipt on an unchanged retry. Use `lab.run` for adapted runs. When using an
execution pool, pass the resource request directly—for example,
`lab.reproduce_anchor(timeout=600, resources={"cpus": 1, "memory_mb": 8192, "gpus": 0})`.

A strong anchor includes the solver setup, a tested output reader, the target
observable, output cadence, validation checks, measured runtime, and known
limitations. When a research question requires a new geometry or diagnostic,
commission that instrument first before budgeting a long hypothesis study.

## Incremental methods review

Use `lab.method(..., scope="instrument")` for an intermediate readiness checkpoint
(for example, verifying an analytic magnetic-diffusion benchmark or an HDF5
coordinate-map reader) during exploration. The host requires a successful
validation run matching the submitted source, inputs, and runtime. Instrument
approval records readiness for that component while keeping `stage="evidence"`
gated on production review.

Use `scope="production"` (default) once the instrument is ready to test the
hypothesis; approving production scope unlocks `stage="evidence"` runs. Reaching a
scientific conclusion still requires counterexample tests and independent claim
review.
