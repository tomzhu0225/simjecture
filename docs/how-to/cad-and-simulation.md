# CAD, meshing, simulation and visualization

Simjecture provides three independent engineering tools. **FreeCAD** creates
and edits CAD, **Gmsh** prepares geometry and generates meshes, and **Elmer** runs
finite-element models. **PyVista/VTK and Matplotlib are included in the default
Python environment**, so visualization needs no separate tool installation. The standard
Linux sandbox supports headless EGL rendering and system fonts; the
Debian/Ubuntu installer supplies those host dependencies when enabled.

For an end-to-end example combining CAD, Elmer, circuit modeling, and WarpX,
see the [Qin-1 worked example](../demos/qin1-hardware-plasma.md).

```bash
simjecture install freecad
simjecture install gmsh
simjecture install elmer --source /path/to/elmer-install
```

FreeCAD and Gmsh install in managed environments without system-package changes.
The Elmer installer adopts a prebuilt Linux installation and preserves its
solver modules. Use `simjecture doctor --profile freecad`, `gmsh` or `elmer` to
run the corresponding control. Elmer setup is agent-assisted because it needs
the installation directory. FreeCAD and Gmsh appear as separate installable
entries in the tool library.

The tools accept user-authored Python, Gmsh geometry and Elmer SIF inputs. The
skills explain their native interfaces and the geometry/mesh/result handoffs.
A heat-conduction control exercises the general Elmer interface, and geometry
controls check Boolean operations, STEP exchange and mesh validity.

The typical handoff is **CAD → mesh → simulation → visualization**. Users can
start from an existing STEP file, import an existing mesh or visualize results
from another solver.
