# Custom native-RZ C++ development and RNG restarts

*Optional developer reference for custom native-RZ C++ WarpX builds (outside the
packaged 2D PICMI capabilities).* Record the exact source revision, local
patches, binary hash, build dimensions, and field layout before debugging.

## Localizing stage and axis anomalies

- **Separate operator stages:** Log native timestep/substep diagnostics and
  checkpoint times across explicit Hall/transport steps, implicit diffusion,
  particle push, and diagnostic interpolation (an explicit-stage failure can
  stem from an earlier implicit update).
- **Use default-off native probes:** When cell-centered plotfiles hide
  staggered or ghost-cell states, add a default-off diagnostic probe, verify
  default-off regression parity against the baseline, and label early-exit
  probes clearly as operator diagnostics.
- **Verify m=0 axis regularity and unused-axis staggering:** Locate the axis,
  first positive-radius cells/nodes, and ghost regions explicitly. For regular
  `m=0` fields, transverse components vanish on axis with odd radial parity and
  axial components have even parity—check derived velocity and current arrays
  at the exact stage where transport reads them. Match native staggering on the
  inactive 3rd dimension so generic interpolators do not index past allocated
  planes.
- **Check work identities with cylindrical weights:** Evaluate Hall or ideal-
  work checks on collocated fields with cylindrical volume weights, and follow
  local identity fixes with full-trajectory convergence checks.

## Deterministic RNG state across restarts

- **Serialize and validate RNG snapshots:** Verify which RNG engines back
  particle loading, injection, and collisions. Store generator identity and
  state layout in checkpoints, restore state before the first resumed step, and
  test rejection of missing or corrupted snapshots on isolated copies without
  silent reseeding.
- **Verify split vs. continuous parity:** Compare a split restart against an
  uninterrupted run at matched physical times across fields, particle IDs,
  weights, and newly injected cohorts (checking per-particle attributes in
  addition to total counts and RNG checksums), documenting any unserialized
  generators.
- **Isolate candidate patches cleanly:** Run same-checkpoint, same-RNG on/off
  comparisons over the test window, retaining natural trajectory and particle-
  count differences and checking all saved extrema (not only final-step peaks).

## Diagnostic scope

Track the difference between full-cell energy proxies and exact cut-cell
budgets around embedded boundaries, between deposited velocity moments and
individual particle extrema, and between prescribed boundary/conductivity
schedules and self-consistent ionization or electrode heating. Follow default-
off regressions and short restart tests with full spatial, temporal, and
particle-statistics convergence controls.
