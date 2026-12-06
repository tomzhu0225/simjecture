# CAD import and meshing guidelines

- **Verify imported units and bounding boxes.** A meter/millimeter mismatch
  propagates into resistance, field strengths, volume integrals, and circuit
  parameters. For SI workflows, set
  `gmsh.option.setString("Geometry.OCCTargetUnit", "M")` before STEP import,
  verify the imported bounds, and keep the conversion in the script.
- **Synchronize and rebuild physical groups after OpenCASCADE edits.** Boolean
  cuts and fragments can reassign entity tags. Call `gmsh.model.occ.synchronize()`
  and rebuild physical groups using returned entity mappings or geometric
  selectors.
- **Fragment touching volumes for conformal interfaces.** When adjacent regions
  must share mesh faces (e.g., continuous conductors), fragment them and verify
  face connectivity after meshing; sharing only edges or vertices leaves
  disconnected regions.
- **Check exported physical groups.** Retain all required material volumes, air
  regions, and boundary surfaces, and inspect the written mesh file to verify
  group tags survived format export (elementary tags, physical tags, and Elmer
  body numbers are distinct).
- **Localize mesh refinement.** Use targeted refinement regions around active
  features with short transition zones instead of a single broad fine box that
  over-meshes surrounding air. Count elements per body to locate memory cost.
- **Check domain cuts and port surfaces.** Keep enough lead-in geometry for
  clean terminal/port faces, record cut locations and retained parts, and test
  sensitivity to cut placement and outer-domain size separately from local mesh
  refinement.
- **Save mesh provenance and quality metrics.** Record the BREP geometry,
  generated mesh, script parameters, source CAD hashes, physical-group map, and
  element quality statistics (check actual edge lengths and Jacobians rather
  than relying on size targets alone).

## ElmerGrid export and headless runtime

For ElmerGrid, export MSH 2.2 (`Mesh.MshFileVersion = 2.2`) and run
`ElmerGrid 14 2 load.msh -out mesh` (other solvers can use their preferred
native Gmsh format and element order).

OpenCASCADE is built into Gmsh. On headless Linux systems, `libGLU.so.1` is
required to import `gmsh`; `simjecture install gmsh` bundles it inside the
managed runtime.

## Checking clearances and downstream sampling

After modifying or mirroring CAD features, check both intended electrical
contacts and unintended solid interferences (adding clearance holes or mounts
as needed), rebuild tags after Boolean updates, and verify conductor
connectivity and port faces.

Bind each mesh to its source CAD hashes and parameters. When rasterizing
material labels onto a Cartesian downstream grid, document the cell-
classification rule (e.g., corner sampling vs. volume fraction vs. surface
intersection) so boundary diagnostics remain unambiguous.
