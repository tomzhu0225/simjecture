# Recorded investigations and reference cases

Read the [illustrated documentation gallery](../docs/demos/index.md) for the
question, numerical results and review decisions behind each example. Exact
software/model identities belong to the individual records; a new package release
does not turn an older campaign into a new run.

## Autonomous minimal-workflow studies

| Study | What you can inspect |
|---|---|
| [Kepler orbital accuracy](kepler_energy/) | Completed counterexample-and-repair loop: original code and numerical summaries, fresh validation and accepted reviews; no-key verification and numerical reproduction |
| [FLASH island coalescence](resistive_mhd_island_coalescence/) | Fresh v0.7.0 minimal study with an independently accepted counterexample to the proposed reconnection-rate slope band, plus preserved earlier minimal audits and the coordinate-diagnostic check |
| [FLASH → WarpX kinetic patch](flash_warpx_kinetic_patch/) | Fresh v0.7.0 minimal study linking a FLASH current sheet to local kinetic pressure measurements with accepted claim/report reviews, plus preserved earlier minimal audits |

A recorded execution is different from an accepted scientific conclusion. Each
example states what is retained, what is omitted, and which claims remain open.
Verification of an extract does not substitute for rerunning its simulations or
independent scientific review.

## Capability and toolchain reference cases

| Case | What you can inspect |
|---|---|
| [Qin-1 hardware-to-plasma](qin1_multiphysics/) | Operator-assisted local toolchain study spanning CAD, meshing, EM/circuits, native 3D plasma and visualization, with retained sensitivity checks and execution limits |
| [FuZE mesh and solver diagnostics](fuze_mesh_solver_diagnostics/) | Operator-assisted FLASH mesh and native WarpX restart/axis case study; rejected repair retained; no-key checks of the excerpt, without solver reproduction |
| [Quantum ESPRESSO Si reference](qe_dft_reference/) | Material-specific diamond-Si DFT protocol (`vc-relax`, SCF, bands, DOS and `projwfc.x`), Bubblewrap launcher inputs, and completion-bound reassessment |
| [Quantum ESPRESSO bcc Fe reference](qe_fe_reference/) | Collinear spin-polarized bcc-Fe protocol and reassessment record demonstrating how non-converged structural optimization (`exit_status=3`) is rejected |

## Measurement choice

[Two measurement plans](measurement_choice/) decide the same number of cases.
A small offline example checks which plan preserves earlier answers and records
the comparison in a temporary claim ledger.

## Formal proof checking with Lean

These scripted commissioning examples exercise the `lean-4.24.0` capability.
They are not autonomous discovery results or accepted campaign conclusions.

| Case | What you can inspect |
|---|---|
| [Lean and compressible Euler](lean_euler/) | Seven audited theorems (forward-Euler decay, periodic finite-volume conservation), an exact rational positivity counterexample for a Rusanov step, and a periodic 3D NumPy reference run |
| [1D Poisson optimality](lean_poisson/) | Complete exact discrete Dirichlet solve with proved correctness, uniqueness, an `11N+6` modeled-work upper bound and an `N` output lower bound |
| [3D Euler cache optimization](lean_euler/optimization/) | Empirical same-update speedup plus fifteen audited theorems for exact-real cache equivalence, conservation and a scoped caching-schedule optimum; general solver optimality remains open |

Earlier classic (`v0.1`–`v0.6.2` `mvp`/DSH) demo directories have been retired from
`main` and remain preserved in the [`v0.6.2` release tag](https://github.com/tomzhu0225/simjecture/tree/v0.6.2/demos).

To contribute a study, retain the operator input, sources, commands, relevant
outputs and review decisions. Distinguish human framing and commissioning from
autonomous scientific work and later corrections. See
[the contribution guide](../CONTRIBUTING.md) and
[documentation development](../docs/development/documentation.md).
