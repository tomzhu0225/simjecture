# Geometry and profile verification

## Verification checklist

For rounded-tip or local face edits, inspect the entire cross-section and
adjacent joins—not just the modified face radius. Check the items relevant to
your edit:

| Question | Check |
| --- | --- |
| Did the target dimension change? | Measure or export the resulting face and full section. |
| Does history rebuild cleanly? | Rebuild history, save, reopen, then re-query or re-export. |
| Is the body valid? | Check body type, volume, topology, and native solid checks. |
| Did neighboring faces change? | Compare every profile segment against the original. |
| Are joins tangent-continuous? | Inspect new edges and tangents at adjacent faces. |
| Does the assembly still fit? | Check boolean cuts, cavities, clearances, overlaps, and port/face selections. |

`Solid.IsSolidShape` (call `Solid.UpdateAllBodyTypes` during history replay) and
`Solid.GetVolume` give quick sanity checks; consult CST's native solid checker
for full topology checks (note that some GUI checks open interactive dialogs).

## Full cross-section plots

Use CST's native section/export tools or intersect an exported solid with a CAD
kernel to preserve the exact profile—including grooves, fillets, small faces,
and newly added connector faces.

- Use identical section planes, coordinate frames, origins, units, and equal
  axis scales for original and modified profiles.
- For rotational parts, plot the full radial profile relative to the rotation
  axis (add a full-diameter locator view if helpful).
- Include original and modified outlines, an overlay, and zoomed insets of
  modified joins, labeling units and any added or removed segments.
- Export PNG alongside SVG or PDF for zoomed inspection.

## Analytical SAT parsing for axisymmetric parts

When an axisymmetric part exported as ACIS SAT (e.g., ACIS 33 from CST 2024.4)
consists solely of analytical surfaces of revolution (planes, cylinders, cones,
tori), you can reconstruct its radial meridian directly instead of invoking an
external CAD kernel (for splines or non-axisymmetric features, use a native
section or CAD kernel):

1. Check the SAT header/version, rotation axis, center, and units (do not
   assume global Y or millimeters).
2. Parse `#`-terminated entity records and `$` references, accounting for
   wrapped lines and shape-name attributes.
3. Follow each face's loops and coedges to its bounding circular edges and
   verify full circular coverage.
4. For a trimmed toroidal face about Y, evaluate
   `r(u) = R + a*cos(u)`, `y(u) = yc + a*sin(u)` over the trimmed parameter
   interval (transforming coordinates for other axis orientations).
5. For coaxial planar annuli, cylinders, and cones bounded by two circles, draw
   the meridian segment between the two circle positions, retaining short
   connector faces.
6. Match segment endpoints using CAD edge/face adjacency and cross-check
   `V = abs(pi * integral(r^2 dy))` (including inner loops) against CST's
   reported volume.

When comparing face exports after an edit, compare trimmed bounds and topology
alongside analytical surface equations, since face IDs can change and multiple
annuli may share a plane equation. Never modify SAT text directly to alter a
radius; use CAD-kernel operations so trimmed curves and topology stay consistent.

## Known pitfall: sharp connectors from `OffsetSelectedFaces`

Offsetting a rounded toroidal tip locally can move the arc outward while leaving
adjacent fillets unchanged, causing CST to insert short cylindrical or conical
connector faces with sharp corners even though rebuild, save, and volume checks
succeed. A full cross-section reveals these joins immediately.

When a smooth enlarged tip is needed, adjust adjacent fillets together, rebuild
from a tangent-continuous sketch/revolve profile, or revise the source CAD.

## Assembly handoff

Before placing a modified part back into an assembly, trace its original boolean
operations, update affected cavities and repeated instances, check clearances
and port/face references, and clear any stale simulation results. Match the
downstream solver to the project's actual physics and solver type.
