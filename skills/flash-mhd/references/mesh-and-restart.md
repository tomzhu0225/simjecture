# Mesh refinement, source porting, and restarts

Use this guide when changing a FLASH mesh, MPI decomposition, restart plan, or
application overlay.

## Inspect the realized mesh

- Distinguish gradient-triggered AMR, prescribed coordinate refinement regions,
  and uniform single-level grids; verify dynamic refinement and interface
  stability over time rather than only at `t = 0`.
- For PARAMESH HDF5 outputs, filter leaf blocks via `node type`, inspect
  `refine level`, `bounding box`, and field array shapes, and compute cell
  widths from block extents divided by interior cell counts (verify axis order
  and guard-cell storage against the file schema).
- Check domain extents, leaf-cell counts, and cell overlays across narrow
  geometric features or material interfaces, labeling block boundaries
  separately so coarse/fine jumps do not wash out fine features.
- In initial pilots, verify evolved thermodynamic fields, species normalization,
  and nonzero-field magnetic diffusion across refinement levels. Change block
  dimensions and refinement placement independently when diagnosing mesh
  effects.

## Verify restarts before extending runs

- Pin the executable, compiled units, parameter file, and source checkpoint
  before restarting. Check whether changing MPI rank counts redistributes
  PARAMESH blocks or changes a fixed uniform grid decomposition.
- Compare restarted outputs against source checkpoints in physical coordinates
  (not block-index order), checking material masks, field values, and any
  deliberately modified regions. Run a short overlap interval against an
  uninterrupted control when restart equivalence matters, and re-verify when
  changing rank layouts.
- Keep staged phase transitions distinct from plain continuations so restart
  flags do not re-run initial setup. Record both the requested target time and
  the last completed checkpoint when stopping early.

## Porting between FLASH versions

- Trace the compiled caller chain and object/symlink map when porting an
  application to a new FLASH version so shadowed routines (such as custom
  boundary or resistivity units) are actually called by the active solver;
  verify coefficient units and activation in output fields.
- Check how each operator handles internal/solid boundaries (mechanical
  fixed-solid flags are separate from magnetic and thermal boundary
  conditions). Keep custom overrides in your own application workspace without
  modifying or redistributing the reference FLASH installation.
