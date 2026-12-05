# Elmer EM and circuit diagnostics

Practical diagnostics for coupled A-v electromagnetic and circuit simulations
in Elmer (tested with Elmer 26.2.1):

- **Check solver logs for BiCGStabL breakdowns.** BiCGStabL can print
  `Iteration halted due to problem in algorithm` after negative squared
  residual or Gram norms and still exit with code 0. Retain logs and check for
  these markers (note that echoing the input option `Linear System Abort Not
  Converged` is normal). `$SIMJECTURE_ELMER_DRIVER` automatically flags
  algorithm halts; record loaded core and solver module versions when comparing
  builds.
- **Integrate current across straight conductor sections.** Field plots can
  appear plausible even when current conservation fails. For a constant-length
  section without side leakage, integrate **J** along the section axis over
  volume and divide by axial length, verifying orientation and units.
- **Check both circuit and FEM balances.** Circuit KVL and capacitor-charge
  equations can balance even when FEM current or magnetic-energy balances fail.
  Audit both subsystems.
- **Account for backward-Euler dissipation.** Include numerical dissipation in
  discrete energy checks and run a separate time-step sensitivity study for
  pulse peaks.
- **Control air-mesh cost and domain cuts.** Restrict fine meshing to active
  conductors and nearby regions, and test sensitivity to cut-plane placement
  and outer air-box size. De-embed fixture impedance when fitting a source
  model to a short-circuit measurement, and state R/L/C assumptions.
- **Separate timeouts from out-of-memory failures.** Record elapsed time,
  observed RSS, and `RLIMIT_AS` limits independently when diagnosing assembly
  or solver stops.

The optional conductor driver (`$SIMJECTURE_ELMER_CONDUCTOR_DRIVER`) uses W
potential, a massive conductor component, A-v fields, `Export Lagrange
Multiplier = True`, and an implicit circuit with Hypre (for W) and BiCGStabL
(for A-v). General SIF models can choose any equations, solvers, and
preconditioners.

## Feed redesign and downstream field export

- **Re-solve after changing current paths.** Altering a winding or feed
  geometry changes both current sharing and magnetic-field orientation. Re-run
  the coupled circuit-FEM solve at matched mesh and time-step settings rather
  than relying on mirrored-field arithmetic.
- **Keep field-producing conductors in the mesh.** Replacing a remote conductor
  with a lumped R/L element drops its spatial magnetic field. Use an element-
  current field decomposition (verified against the total FEM field) to decide
  which conductors must remain modeled spatially.
- **Verify exported fields in the receiving solver.** Check discrete curl,
  nodal-to-cell averaging, coordinate rotation, and sampling bounds in the
  downstream solver rather than relying on source-space plots alone. For WarpX
  field imports, see `skills/warpx/references/external-fem-fields.md`
  (`read_skill(name="warpx", path="references/external-fem-fields.md")`).
