# From hardware design to circuits, fields and 3D plasma

**Can we improve the magnetic obstacle in a wire-array experiment without
starving the array of current—and follow the resulting field into a plasma
calculation?** The Qin-1 study connected geometry design, meshing, circuit/EM
simulation, field transfer and kinetic-ion plasma dynamics on a local machine.

The selected cold-conductor design produces **33–34% more upstream transverse
field while retaining about 97.8% of the original array current** across matched
mesh/time comparisons. Native 3D WarpX calculations show compression and
deflection under a prescribed aluminium inflow, while five sensitivity controls
pinpoint where finer resolution and boundary modeling are needed before claiming
quantitative shielding.

**Record type:** exploratory operator-assisted toolchain study (23–24 October 2026)
using Simjecture tools, custom scripts, and a local native WarpX build (outside
formal harness adjudication).

```{raw} html
<p><a href="../_static/demos/qin1/viewer.html"><strong>Open the interactive results viewer</strong></a></p>
```

[Inspect the numerical record](https://github.com/tomzhu0225/simjecture/tree/main/demos/qin1_multiphysics)

## Follow the engineering chain

| Stage | What actually ran | What connected it to the next stage |
|---|---|---|
| Geometry | Gmsh's OpenCASCADE kernel changed windings, feed paths, mounts and clearance | STEP geometry, dimensions, contact and interference checks |
| Mesh | Gmsh generated conductor/air tetrahedra | Material/port groups, positive elements and conductor connectivity |
| Electromagnetics and circuit | Elmer solved the retained 3D conductors coupled to a finite-capacitor RLC source | Current division, circuit/FEM checks and spatial fields |
| Field transfer | Python sampled the FEM field and constructed a divergence-compatible vector potential | Explicit SI units/frame, source hashes and native WarpX import checks |
| Plasma | Native 3D CUDA WarpX hybrid PIC advanced collisional Al ions with fluid electrons | Common-time fields, particle moments and numerical controls |
| Analysis | Python, PyVista/VTK and Matplotlib | CAD/field overlays, 3D density surfaces, plots and the interactive viewer |

The coupling is **one-way static-field transfer**, with no plasma feedback into the
circuit.

## A feed redesign, with the solved current sharing retained

![Actual CAD variants: single feed, paired two-turn feed and selected paired three-turn feed](../_static/demos/qin1/paired_feed_geometry.png)

The search extended the winding comparison and then changed the feed arrangement.
The selected concept has three turns, 8 mm mean diameter, 1.5 mm copper conductor
and 2.5 mm pitch. A second feed/mount and a return-plate clearance hole are required;
it is a fixture change. An earlier two-turn, 2 mm-conductor option preserves the
original mounts and remains the simpler alternative.

A reflected feed was not accepted merely because it looked symmetric: geometry
intersections had to be resolved, and the revised current division had to be
solved again. Nearby feed/return currents affect both impedance and field direction.
[Download geometry figure](../_static/demos/qin1/paired_feed_geometry.pdf).

![Solved coil and array current histories, transverse field and flow-aligned field for the tested feed designs](../_static/demos/qin1/paired_feed_fields.png)

| Nominal cold-conductor result | Original three-turn device | Selected paired-feed device |
|---|---:|---:|
| Maximum sampled transverse field at the upstream 7 mm probe | 2.548 T | 3.386 T |
| Maximum sampled array-branch current | 248.6 kA | 243.1 kA |
| Array-current retention | 100% | 97.8% |
| Mean frontal magnetic-pressure proxy, radius-3 mm disk at 500 ns | 2.43 MPa | 4.09 MPa |

Matched calculations at 0.8/0.6 mm mesh targets and 25/12.5 ns timesteps retain
the relative field gain. The highest-field paired two-turn alternative retains
only 91.7% of array current, below the study's 95% retention target.
[Download circuit/field figure](../_static/demos/qin1/paired_feed_fields.pdf).

The drive uses the published Qin-1 condition (±40 kV, 370 kA short-circuit peak,
275 ns 10–90% rise time; [Qin-1 source paper](https://doi.org/10.7498/aps.75.20260383))
modeled as an effective 80 kV, 1.89 µF, 0.0644 Ω, 51.03 nH RLC circuit without
fixture de-embedding, with a fixed cold copper-shell array surrogate.

## Follow the field into an actual 3D plasma calculation

![Actual 200 ns density surfaces and retained conductor geometry, including cell-overlap markers near the feeds](../_static/demos/qin1/plasma_hardware_overlap.png)

The imported field contains the entire retained coil, array and feed/return
network at the 500 ns FEM state. It is held constant on a **separate plasma-test
clock**. The assumed beam has electron density $1.25\times10^{22}$ m⁻³, speed
100 km/s, fixed Al charge state 3.5, injected ion temperature 20 eV and isothermal
electrons at 15 eV. Ion collisions and fixed resistivity are included.

At 200 ns the paired-feed field pushes the moving density-profile edge **1.34 mm
farther upstream than the thin two-turn reference** (1.76 mm relative to the
original device). About 4.89% of ion kinetic energy occupies cells overlapping
modeled conductor metal near the feeds (shown as red cell markers for geometric
context, since WarpX used non-absorbing boundaries).
[Download 3D comparison](../_static/demos/qin1/plasma_hardware_overlap.pdf).

On the fixed readout plane, the paired case's mean density is 1.29% of inflow—below
the 2% numerical density floor—so the viewer flags its small flux readout and hides
its plane velocity.

## The numerical checks change what we can claim

![Five reference sensitivity controls: all fail the flux tolerance while all pass the secondary density-edge tolerance](../_static/demos/qin1/plasma_sensitivity.png)

| Reference control at the common 200 ns snapshot | Positive bulk-flux change | Density-edge shift |
|---|---:|---:|
| 0.4 mm grid | +48.1% | −0.105 mm |
| 100 ps timestep with tighter magnetic solver tolerance | −11.1% | +0.023 mm |
| Smaller domain | −15.8% | +0.008 mm |
| Doubled nominal particle count | +19.1% | +0.005 mm |
| Halved density floor | +70.8% | +0.084 mm |

**Zero of five controls meet the 10% positive bulk-flux tolerance, while five of
five meet the 1 mm density-edge tolerance.** The flux metric integrates positive
cell-mean bulk flow across the central plane.
[Download sensitivity figure](../_static/demos/qin1/plasma_sensitivity.pdf).

### Model assumptions and open controls

- **Cold-conductor & static-field scope:** one-way transfer from the 500 ns FEM state
  with no plasma-to-circuit feedback, wire ablation, radiation, evolving ionization,
  or absorbing metal boundaries.
- **Comparison plan & interruptions:** the density-edge metric and common 200 ns
  comparison were recorded in [comparison-plan.json](../../demos/qin1_multiphysics/record/comparison-plan.json).
  Seven of nine production runs reached 220 ns; the original-device run hit a
  90-minute cap and the fine-grid run was interrupted by host shutdown, both
  retaining complete 200 ns snapshots.
- **Remaining qualification:** the paired-feed geometry requires its own sensitivity
  suite and resolved conductor boundaries before predicting quantitative shielding.

## What is reusable

See [CAD and simulation tools](../how-to/cad-and-simulation.md) for the general
Gmsh/Elmer/WarpX workflow. Reusable lessons folded into the bundled skills include:

- Checking geometry clearances and re-solving current division after feed edits.
- Validating imported FEM fields directly on the receiving plasma solver's grid.
- Preserving diagnostics across interrupted runs and surfacing failed controls in
  final figures and viewers.

## Inspect the record without rerunning the simulations

```bash
python demos/qin1_multiphysics/verify_record.py
```

This standard-library check verifies retained hashes, recomputes the design ratios
and five sensitivity comparisons, and matches the viewer readouts to the record
without launching a solver or model call (raw fields, CAD files, and binaries live
outside this compact excerpt; see the
[record guide](https://github.com/tomzhu0225/simjecture/tree/main/demos/qin1_multiphysics)).

Early headless coil-field screening and verification ideas were contributed by
[`@motismoore-ctrl`](https://github.com/motismoore-ctrl)
([PR #37](https://github.com/tomzhu0225/simjecture/pull/37)), motivating the full
3D CAD, coupled Elmer/circuit, and plasma toolchain used here. Software versions are
recorded in [study metadata](../../demos/qin1_multiphysics/record/study.json)
(Elmer 26.2.1 with an isolated solver-core patch and native WarpX
`26.09-150-g30962d771c58`).
