---
name: cst-geometry
description: Inspect, create, and modify CST Studio Suite CAD geometry on Windows copies with recorded construction history and full cross-section verification.
---

# CST geometry editing

Inspect the model, apply edits on a separate copy, and verify the full
resulting geometry. Check the local CST installation's Python/VBA help for
release-specific APIs (tested with CST 2024.4).

To run a scripted edit through the shared Windows runner, inspect
`simjecture windows describe --application cst` and invoke `project.python`.
The runner passes an owned working copy as `project`; record modeling steps
with the native API and return inspection outputs in `result`.

## Inspect before choosing an edit

- Query geometry units, project type, active solver, shape names, materials,
  instances, parameters, and history directly from CST rather than inferring
  dimensions from screenshots.
- Distinguish parameterized native features from imported ACIS/BRep solids.
  Imported solids support local CST edits, while feature-tree or mating
  redesigns benefit from the original CAD source.
- Locate target faces geometrically and confirm which body or instances to
  modify. Start with a single-body trial before applying assembly-wide edits.
- Trace booleans and neighboring volumes so editing a conductor does not leave
  stale cavities, overlaps, or broken face/port references.

Read [Windows automation](references/windows-automation.md) for CST connection
paths, non-ASCII shape names, and history recording.

## Work on a reproducible copy

Leave the original `.cst` file and its `Model` directory untouched unless an
in-place edit is requested. Copy into a new output directory, hash the inputs,
and record any external CAD dependencies.

Launch a dedicated CST frontend with a timeout so existing user sessions stay
untouched, and close only the projects and processes you created.

Prefer native feature parameters when available. For imported solids, test
local face edits on an isolated copy first, or rebuild from a sketch/revolved
profile or revised CAD import for larger redesigns.

Record all construction, imports, and modifications with
`model3d.add_to_history`. Use control macros only for inspection and exports so
full history rebuilds stay consistent.

## Check the whole result

Read [Geometry and profile verification](references/geometry-verification.md)
before delivering an edit or before/after plots:

- Rebuild the full history, save to a new filename, reopen, and re-export or
  remeasure the geometry.
- Compare the complete cross-section and neighboring faces using equal axis
  scales and matching coordinates (originals, overlay, and zoomed joins).
- Inspect new edges and tangent continuity. Offsetting a rounded face can
  insert short cylindrical/conical connector faces with sharp corners even when
  `SetConsiderBlends True` is enabled.
- Verify materials, body count, volume, assembly clearances, and face/port
  references without starting a solver for geometry-only edits.

## Leave a clear handoff

Report the input and output paths, modified bodies/instances, before/after
dimensions and units, full profile comparison, completed checks, and any
remaining geometry or assembly issues. State whether the output is an isolated
part or full assembly, and keep a concise JSON record (source hashes, CST
version, units, targets, operations, outputs) alongside major edits. Keep
private project files and proprietary manuals outside the repository.
