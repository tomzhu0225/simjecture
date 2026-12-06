---
name: lean
description: Formalize and verify mathematical propositions and numerical-method properties with Lean 4 and Mathlib (conservation laws, exact counterexamples, theorem refinements, and complexity bounds).
---

# Lean

Install with `simjecture install lean`; verify with `simjecture doctor --profile lean`.
The `lean-4.24.0` capability pins Lean and Mathlib v4.24.0 and exposes
`lean_check` to Python scripts. The installer caches 47 Mathlib targets
covering finite sums/big operators, real and rational arithmetic, tactics
(`Ring`, `NormNum`, `FieldSimp`, `Linarith`, `Positivity`, `FinCases`,
`FunProp`, `LinearCombination`), single-variable calculus and convexity
(`Deriv`, `ContDiff`, `Jensen`), and Bochner/divergence-theorem measure theory.
Use focused imports (e.g., `Mathlib.Tactic.Ring`, `Mathlib.Tactic.Linarith`);
broad umbrella imports such as `Mathlib.Tactic` are not cached and can exceed
the sandbox memory limit.

Write a Lean file and a short Python driver:

```python
from lean_check import check
result = check("Scheme.lean", ["Scheme.conservation"], output="proof", timeout=60)
print(result["status"])
```

Run it in a study with `lab.run("check_scheme.py", capability="lean-4.24.0",
inputs=["Scheme.lean"], outputs=["proof/result.json", "proof/compile.log"],
stage="exploration")` (and commit via `lab.method` before `stage="evidence"`
runs). Declare the audit log and frozen sources as outputs when needed. The
capability runs offline inside the Simjecture sandbox.

For trusted local use outside the sandbox, run
`python -m conjecture_solver.lean_check Scheme.lean --theorem Scheme.conservation --output proof`.

The checker copies and freezes the input file, compiles it, and imports the
compiled module into a freshly generated audit script (one command per
declaration so large theorem batches avoid deep nesting). Each requested name
must be a theorem whose transitive axioms stay within `propext`,
`Classical.choice`, and `Quot.sound`. Receipts record source hashes, runtime
identity, commands, diagnostics, resource limits, and per-theorem axioms into a
new output directory. Status `proved` applies to the named declarations;
`undecided`, `timeout`, `unavailable`, and `rejected_source` indicate an
unproved or rejected check rather than a disproof.

Write standard mathematical declarations using installed `Mathlib`, `Std`, or
`Init` imports. The source guard rejects placeholders (`sorry`), custom axioms,
metaprogram commands, and option changes (including in comments); single-file
inputs run offline without arbitrary local module imports or runtime downloads.

Start from an exact one-step identity before generalizing to arbitrary grids.
For finite-volume schemes, state shared face fluxes, neighbor permutations,
cell volumes, and arithmetic domain explicitly. For optimality claims, state
the algorithm class and cost/accuracy model; for failed conjectures, search for
a concrete witness and verify it with exact arithmetic or a certified error
bound, recording parameters, initial admissibility, the violated inequality,
and the refined claim.

Repository demos: `demos/lean_euler` (scalar decay, periodic finite-volume
conservation, compressible Euler counterexample, and exact-real 3D cache
schedule bounds under `optimization/formal`) and `demos/lean_poisson` (1D
discrete Dirichlet correctness, uniqueness, and linear-work optimality). The
bundled `examples/health_check.py` verifies installation behavior.

## Reporting proof-backed claims

- Copy theorem names, statements, and constants directly from the checked
  source and `proof/result.json`, and verify any derived counts or inequalities
  by script.
- List every hypothesis required to apply a theorem to a solver run and classify
  how it is established: proved in Lean, checked at runtime with a rounding
  enclosure, checked in floating point without an enclosure, or assumed.
- Re-verify all theorem hypotheses whenever parameters or regimes change, and
  keep results for linearized/simplified maps distinct from full nonlinear steps.
- State whether a bound controls discrete algebraic error or continuum PDE
  error, and compare against a converged reference when reporting physical
  accuracy.
- When evaluating a certified stopping or acceptance rule, benchmark it against
  calibrated fixed absolute and relative tolerances.
