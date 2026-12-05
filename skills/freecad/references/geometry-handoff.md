# CAD handoff to meshing

Declare units at each boundary. FreeCAD geometry calls in the supplied example
use millimeters; downstream meshing or solver scripts often use meters. STEP
files carry unit metadata, so verify the imported bounding box before scaling
to avoid double-scaling lengths, volumes, and derived physical quantities.

Preserve source CAD. Write cut/simplified variants separately, together with the
parameters that generated them. Save the `.FCStd` model if future edits need
parametric history; export STEP or BREP for a reproducible meshing input.

Check `shape.isValid()`, the solid count, volume and bounding box before and
after Boolean operations. Re-import the exported STEP for a handoff check.
A visually touching pair of solids does not necessarily give a conformal
interface in a finite-element mesh. Meshing needs shared interfaces, deliberate
contact definitions or another physically justified connection.

For a reduced simulation model, retain enough feed, return, or support geometry
to apply accurate boundary conditions. Document any simplified or removed
hardware and how its effects are represented in the downstream model.

Headless installation experience: FreeCAD looks up the user's home through a
system API, so setting ordinary `HOME` alone did not work in the isolated
namespace. The capability sets `FREECAD_USER_HOME=.` to use the writable case
directory. Keep this setting when embedding the installed module in another
isolated runner. The installed `.so` modules and Python ABI must match.
