---
name: python-experiment
description: Run Python calculations and PyVista/Matplotlib scientific visualization in the standard environment using lab.py for reproducible experiments and analysis.
---

# Python experiments

The standard Simjecture Python environment includes NumPy, SciPy, pandas,
Matplotlib, and PyVista/VTK. Read [the PyVista guide](references/pyvista.md)
for headless mesh rendering, volume/field sampling, and interactive VTK exports.

Prefer a short workspace script over an inline `-c` one-liner whenever
calculations, diagnostics, or outputs are nontrivial, and write a compact JSON
summary with the key numerical metrics alongside any supporting tables or plots.

## Study workflow (`lab.py`)

Use `lab.run`, `lab.analyze`, `lab.method`, `lab.commit`, and `lab.review`
following the study's generated `lab.py` guide:

- Use `stage="exploration"` while authoring, debugging, or checking inputs, and
  `stage="evidence"` for recorded runs after committing your method.
- List input data files in `inputs` and fresh output paths in `outputs` (a path
  cannot appear in both `inputs` and `outputs`).
- Verify that conjunctive acceptance bounds are jointly satisfiable before
  running tests (`lab.commit(..., numerical_bounds=[...])` rejects empty
  intersections on any case-qualified metric).

## Evidence workflow

1. Define the observable, competing outcomes, decision rule, parameter domain,
   and uncertainty criteria before running decisive calculations.
2. Write or reuse the smallest self-contained script that tests the rule,
   reusing verified artifacts during follow-up work.
3. Run the script via `lab.run` (or `lab.analyze` for postprocessing) and
   inspect the generated JSON metrics and raw outputs directly.
4. Keep claims aligned with the method: use analytic arguments or validated
   enclosures for universal claims, or state the exact tested grid/domain for
   sampled numerical checks.
5. Check installed packages rather than assuming availability; fall back to
   NumPy, SciPy, or the standard library when adequate, or record a missing
   dependency clearly.
