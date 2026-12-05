# FuZE mesh refinement and solver diagnostics

**Where should a limited cell budget go, and how can we tell whether a solver
change improves a plasma calculation?** Researcher LCB119's local experiments
explored these questions with FLASH gas loading and native WarpX development.

The FLASH branch placed **199,800 cells in five prescribed refinement levels**
and advanced gas loading to **43.22 µs**. The WarpX branch established a short
RNG-aware restart comparison, then used the same starting stochastic state to
test an axis-boundary candidate—which still produced near-axis transients and
was rejected as a repair.

**Record type:** exploratory host-development snapshot exported on 4 November 2026
from a local Simjecture 0.7.0 workspace (outside formal harness adjudication). The
FLASH and WarpX sections come from separate development branches, and the public
excerpt omits raw field/checkpoint files and local solver overlays.

[Inspect the retained record](https://github.com/tomzhu0225/simjecture/tree/main/demos/fuze_mesh_solver_diagnostics)

## Place refinement where geometry needs it

![Paused FLASH gas loading with five measured mesh sizes, density and the refined electrode nose](../_static/demos/fuze/flash-paused.png)

[Open the full-size mesh and density figure](../_static/demos/fuze/flash-paused.png).

The final V5 layout preserves the cylindrical domain, $r=0$–12 cm and
$z=0$–150 cm. The finest band follows the full slanted/rounded inner-electrode
surface and the near-axis region through $z=105$ cm. Deeper electrode interiors
can remain coarse. The gas-port audit reports a discrete width of 1 mm.

| Observed level | Cell edge | Leaf blocks | Leaf cells |
|---|---:|---:|---:|
| 1 | 2 mm | 163 | 16,300 |
| 2 | 1 mm | 1,075 | 107,500 |
| 3 | 0.5 mm | 218 | 21,800 |
| 4 | 0.25 mm | 214 | 21,400 |
| 5 | 0.125 mm | 328 | 32,800 |
| Total | | 1,998 | **199,800** |

The archive checkpoint is at **43.2197013177 µs**, with finite positive density,
electron/ion temperatures and internal energies, and maximum species-sum error
about $3.0\times10^{-10}$. The solver stopped normally and automatic continuation
was disabled. The requested loading target was 178 µs; it was not reached.

An earlier same-executable continuation probe redistributed the checkpoint from
8 to 20 MPI ranks and advanced three steps (24.762623 to 24.775763 µs) with all
thermodynamic checks passing.

This layout uses **prescribed spatial refinement on PARAMESH**. In the figure above,
the full-device and electrode panels show block boundaries while the density and
near-axis panels show cell lines; the last forced plot precedes the final checkpoint
by one step.

## Make a restarted control comparable

The WarpX work uses a **modified native RZ CUDA/PETSc build**, with base source
revision `9a685ce598192acde30a0f99f963867ba6441f42`, local Hall/QDSMC development
and checkpoint hooks. It is separate from the packaged WarpX 26.07 PICMI
capability. Executable identities are retained for the v7 RNG candidate and
v8 composition with the axis-boundary candidate.

The test asks whether a continuous trajectory and a split trajectory reproduce
the same outputs when the split run restores a saved random state. Both use
the original physical/numerical settings, including a 0.5 ns timestep.

| Control | Recorded outcome |
|---|---|
| RNG feature disabled | Two original/v2 13-field regressions pass the recorded 1e-10 criterion |
| Strict restore from a legacy checkpoint without a snapshot | Rejected before any physical step |
| Continuous 14.55–14.65 µs versus split at 14.60 µs | Five resumed frames, 13 fields each; maximum relative L2 **1.67869e-12** |
| Final RNG sidecars | Identical recorded SHA-256 and byte-comparison result |
| Newly injected feed cohort | 400 particles; all seven compared attributes exactly equal |
| Deliberately corrupted copied snapshot | Rejected before any physical step; original checkpoint preserved |

The copied common 14.60 µs anchor is excluded from the five resumed-frame
comparison. This avoids counting a copied frame as an independently evolved
restart result.

The local candidate saves host RNG and the CUDA state used by `ParallelForRNG`
(excluding bulk GPU generators and legacy checkpoints without saved RNG state),
establishing short-window continuity for this build.

## Keep a failed repair visible

![Identical starting RNG state axis on/off comparison showing magnetic and temperature transients](../_static/demos/fuze/same-rng-axis.png)

[Open the full-size axis-control figure](../_static/demos/fuze/same-rng-axis.png).

After four two-step composition regressions, the v8 comparison starts both
axis-off and axis-on cases from the same generated **14.60 µs checkpoint**,
with the same verified RNG restore before step 29201. Only
`hybrid_pic_model.qdsmc_axis_regular_velocity` changes. Both complete to
14.75 µs, saving 15 frames each at 10 ns cadence; all 13 saved fields are finite.

The candidate imposes the intended derived-velocity axis regularity, but this
does not resolve the observed transient:

| Window diagnostic | Axis off | Axis on |
|---|---:|---:|
| Peak saved magnetic magnitude | 1.12375 T | 1.21179 T |
| Peak saved gas electron temperature | 110.63 eV | 482.86 eV |
| Final retained initial-ion count | 1,377,978 | 1,377,979 |

At 14.68 µs the axis-on local magnetic-energy proxy is larger, even though its
final local proxy is smaller. A final-frame comparison would hide that spike.
Final RNG sidecars match, and the 1,200 newly injected feed particles have
exactly matching compared attributes. Different fields nevertheless change
particle trajectories and retention: the one-ion difference is recorded,
not coerced into identical mass.

**Decision: reject the axis-boundary candidate as a repair.** Both cases also
exhibit large deposited `ionUz` cell moments (distinct from single-particle peak
velocities).

### Model scope

- **FLASH branch:** prescribed five-level PARAMESH gas loading to 43.22 µs (without
  discharge, pinch, or nonzero-field coarse/fine transport qualification).
- **WarpX branch:** externally prescribed conductivity gate (rather than
  self-consistent neutral ionization), non-ablating embedded electrodes, and
  full-cell magnetic/electron energy proxies.

## Reuse the diagnostic methods

The reusable diagnostic workflows live in the bundled skills:

- **FLASH:** inspect actual leaf boxes and cell sizes, distinguish prescribed mesh
  placement from dynamic feature tracking, and verify checkpoint redistribution.
- **WarpX:** freeze operator-stage inputs, inspect axis/ghost regularity at the
  consumed stage, and lock restart/RNG continuity before interpreting stochastic
  on/off comparisons.

## Verify the public excerpt

```bash
python3 demos/fuze_mesh_solver_diagnostics/verify_record.py
```

This standard-library check verifies seven retained files and recalculates the mesh
accounting and comparison arithmetic offline without a solver or API key (see the
[demo README](https://github.com/tomzhu0225/simjecture/tree/main/demos/fuze_mesh_solver_diagnostics)
for source hashes and omitted bulk outputs). Researcher LCB119 provided the
scientific framing and steering while agents carried out local development,
simulations, and diagnostics.
