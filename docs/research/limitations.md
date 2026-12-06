# Scientific limitations

## Conditional truth

Simulation results hold within their declared physical model, numerical regime,
parameter domain, and diagnostics. Connecting a numerical finding to physical
experiment requires separate empirical validation.

## Agent fallibility

Autonomous agents can pick an underpowered study design, an incomplete diagnostic,
or an overly broad interpretation. Full execution provenance and independent review
surface these mistakes for inspection, while domain experts remain essential for
judging physical adequacy.

## Commissioning dependence

Complex solvers often start from a validated reference setup. Guided commissioning
reduces startup friction and defines the tested model family, while active claims
still require fresh evidence beyond the baseline setup.

## Verifier exploitation

Optimizing against a single metric can miss underlying physical defects. Relying on
complementary observables, fresh test cases, adversarial regimes, and independent
checks guards against narrow metric gaming.

## Numerical qualification

Conservation and interface checks verify specific invariants; establishing numerical
robustness requires matching particle, grid, timestep, domain, seed, boundary, and
model-form sensitivity checks to the scope of each claim.

## Novelty

Startup context and local knowledge search cover only indexed sources and provided
references. Positioning a finding for publication requires a full literature review
and expert comparison.

## Current scope

Simjecture v0.9.0 supports evidence-governed autonomous computation across Python,
plasma solvers (FLASH, WarpX), CAD/FEM (FreeCAD, Gmsh, Elmer), DFT (Quantum
ESPRESSO), and formal verification (Lean 4). See [evaluation status](status.md) for
completed studies and active research priorities.
