# PyVista in the standard Python environment

PyVista and VTK are installed in Simjecture's standard Python environment
alongside Matplotlib, so no separate visualization capability is required.

```python
import pyvista as pv

mesh = pv.read('fields.vtu')
print(mesh.point_data.keys(), mesh.cell_data.keys())
plotter = pv.Plotter(off_screen=True)
plotter.add_mesh(mesh, scalars='temperature')
plotter.show(screenshot='temperature.png')
```

## Mesh analysis and plotting guidelines

- **Distinguish elemental and nodal fields.** Integrate cell/elemental data
  with element volumes rather than interpolated nodal values when conservation
  or discontinuities matter, and record which representation was used.
- **Filter invalid samples.** When calling `.sample(...)`, check
  `vtkValidPointMask` so out-of-mesh zero-filled points are not mistaken for
  physical zeros.
- **Map body/material tags explicitly.** Cell IDs and material tags can change
  during format conversion or extraction; inspect array names and cross-check
  against the solver's body map.
- **Label physical scales consistently.** Compare vector components alongside
  magnitudes where direction matters, label timestamps, units, slice planes,
  and saturation limits, and share color scales across side-by-side panels.
- **Avoid coplanar z-fighting.** Extract the target surface or slice rather
  than overlapping coincident CAD faces, without displacing model geometry.
- **Pair plots with numerical checks.** Retain underlying arrays and
  conservation diagnostics alongside figures; plausible field plots can coexist
  with failed conservation checks. Label diagnostic plots of failed runs clearly.

## Headless rendering

`off_screen=True` requires an off-screen VTK backend. The isolated Python
runner configures EGL, caps Mesa threads, and mounts system fonts read-only. If
GPU/EGL rendering is unavailable, VTK sampling and array extraction still run—
render slices with Matplotlib from sampled arrays instead of starting a display
server.

## Comparing multi-grid and coupled outputs

- Keep display overlays separate from quantitative estimators (slab averages,
  centerline profiles, and plane integrals differ). Match physical areas and
  coordinate bases across grids using fractional edge-cell weights when needed,
  and mask or flag cells at numerical floors.
- For standalone interactive artifacts, preserve physical aspect ratios, use
  consistent color scales, label clipped values, keep `.vtm` companion files,
  and verify readback and controls after export.
