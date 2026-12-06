# Evaluation status

Simjecture pairs an autonomous research loop with an inspectable evidence ledger.
Built originally for simulation-gated plasma conjectures, its claim ledger,
sandboxed execution, commissioning protocol, and capability framework generalize to
any computational field with a testable hypothesis, a qualified solver, and
independent verification checks.

## Demonstrated

- **End-to-end counterexample search and repair:** the
  [Kepler orbital-accuracy study](../demos/kepler-energy.md) falsified its initial
  claim, committed a narrower four-case replacement, and passed independent review
  with full offline reproduction.
- **Qualified MHD falsification:** the
  [FLASH magnetic-island coalescence study](../demos/island-coalescence.md) ran 17
  qualified resistive-MHD trajectories and falsified its proposed reconnection-rate
  slope band under independent claim and report review.
- **Multi-solver MHD-to-PIC coupling:** the
  [FLASH-to-WarpX study](../demos/flash-warpx-patch.md) transferred a current sheet
  from MHD into local kinetic simulations and supported its pressure-isotropy
  prediction across two fresh particle seeds and numerical controls, with accepted
  claim and report reviews.
- **Multiphysics & solver toolchains:** exploratory studies spanning CAD, meshing,
  coupled circuit/FEM, and 3D plasma ([Qin-1](../demos/qin1-hardware-plasma.md)),
  mesh refinement and RNG-controlled restart diagnostics
  ([FuZE](../demos/fuze-mesh-solver-diagnostics.md)), Quantum ESPRESSO DFT
  references, Lean 4 verification, and GPU fluid/plasma capabilities.
- **Long-horizon resilience and accounting:** the
  [48 hour FRC campaign on eight GPUs](frc-48-hour-campaign-20261014.md) exercised
  two days of multi-GPU execution, numerical controls, and role-level usage/cost
  accounting, leaving its merger hypothesis unresolved while recording concrete
  controller lessons ([long campaign reports](campaigns.md)).
- **Core infrastructure:** sandboxed local and SSH execution, prospective repair
  commitments, independent reviewer contexts, durable pause/resume/recovery,
  interactive workspace swarms, local knowledge indexing, and archived historical
  studies including the 12-run CUDA [GEM run 0004 audit](run-0004.md) and the
  [October 2026 demo refresh audit](demo-audit-20261008.md) (which preserves the
  earlier unresolved [island-coalescence](../demos/island-coalescence-historical.md)
  and [FLASH-to-WarpX](../demos/flash-warpx-patch-historical.md) runs alongside
  their post-run diagnostic corrections).

## Open challenges

- **Consistent numerical and statistical judgment:** complex studies still require
  careful sensitivity controls and domain-expert review to catch subtle diagnostic
  or discretization errors (such as the half-cell coordinate bug documented in the
  [historical island-coalescence audit](../demos/island-coalescence-historical.md)).
- **Baseline comparisons:** measuring when autonomous search outperforms conventional
  human-guided workflows under equal compute and time budgets remains an open
  empirical question.
- **Physical transfer beyond the solver model:** simulation verdicts apply within the
  configured physics model and numerical regime; validating predictions against
  experiment or higher-fidelity models requires dedicated follow-up work.

## Next

With v0.8.0's workspace, multi-agent collaboration, knowledge library, and evidence
pipeline in place, the priority is applying Simjecture across plasma physics,
materials modeling, and other simulation-gated fields to produce independently
confirmed scientific results—compact scaling laws, matched counterexamples, and
scoped impossibility findings.
