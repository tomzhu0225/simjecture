# Recorded investigations

These examples let you follow the complete research process: the starting question,
the agent's experiments, the retained data, and the review decisions. Every preserved
study can be inspected offline without an API key.

## Plasma research

Start with the field maps, evidence summaries, and downloadable figures in these plasma
studies:

![FLASH source, local kinetic fields and pressure controls](../_static/demos/fresh-v070-coupled-fields.png)

[**Magnetic-island coalescence with FLASH**](island-coalescence.md) falsifies a
reconnection-rate scaling band through qualified MHD trajectories and independent
review. Inspect the evolving fields, refinement checks, and accepted counterexample.

[**A FLASH current sheet followed with WarpX**](flash-warpx-patch.md) couples an MHD
current sheet to two prospective kinetic particle realizations, supporting a local
pressure-isotropy prediction with accepted claim and report reviews.

[**Qin-1: from hardware design to circuits, fields and 3D plasma**](qin1-hardware-plasma.md)
connects CAD edits, Gmsh, Elmer/RLC, native 3D WarpX, and PyVista in an exploratory
multiphysics toolchain study—showing both a stronger cold-conductor feed design and
five plasma flux-sensitivity checks.

## A complete walkthrough in Python

[**Does energy conservation guarantee an accurate orbit?**](kepler-energy.md) walks
through counterexample search and the repair completion policy using standard CPU
Python. It falsified the original claim and supported a four-case repair after fresh
validation and independent review.

## Capability and toolchain reference cases

| Case | Scope and verification |
|---|---|
| [Qin-1 hardware-to-plasma](qin1-hardware-plasma.md) | Exploratory CAD → Gmsh → Elmer/RLC → 3D WarpX → PyVista study with sensitivity checks (`demos/qin1_multiphysics/`) |
| [FuZE mesh and solver diagnostics](fuze-mesh-solver-diagnostics.md) | Exploratory FLASH mesh and native WarpX restart/axis diagnostic study; compact excerpt verified offline via `verify_record.py` |
| [Quantum ESPRESSO DFT references](../how-to/quantum-espresso.md) | Diamond-Si (`demos/qe_dft_reference/`) and magnetic bcc-Fe (`demos/qe_fe_reference/`) protocols with Bubblewrap execution receipts |

## Research audits

Longer investigations also yield valuable records when they leave a question open.
The [adaptive aluminium Z-pinch audit](../research/adaptive-campaign-audit-20261004.md)
examines 3D trajectories, energy diagnostics, unresolved reconnection attribution, and
campaign cost.

To contribute a study, include the starting brief, software and model versions, run
records, and verification commands; see
[documentation development](../development/documentation.md). Earlier `v0.1`–`v0.6.2`
classic-workflow demos remain available under the
[`v0.6.2` release tag](https://github.com/tomzhu0225/simjecture/tree/v0.6.2/demos)
and [research archive](../archive/index.md).
