# FLASH analysis in the hosted scientific executor

Use `run_command` for hosted Python analysis. Each command runs in a fresh
scratch directory populated from declared project inputs and copies only
declared outputs back. Unpack and analyze in one command, or declare extracted
files as outputs for subsequent steps. Inspection-only calls can pass
`outputs=[]` (console output is retained). Use `kind="simulation"` for FLASH or
other solver runs and `kind="command"` for analysis, plotting, compilation, and
inspection. Give each call a descriptive name and create output subdirectories
before writing (e.g., `mkdir -p generated`).

`simulate_native` returns `project_outputs`, including the raw-output archive.
Use that project-relative ZIP path as an input. Native archives contain actual
plotfiles even when the FLASH application has a different output basename.
Read times from the `real scalars` table and sort by those times; forced plotfile
names can sort before the initial snapshot.

Example for a **single-block 2D uniform grid**:

```python
import glob
import zipfile
import h5py
import numpy as np
from matplotlib import pyplot as plt

with zipfile.ZipFile(archive_path) as archive:
    archive.extractall("fields")
frames = []
for path in glob.glob("fields/*hdf5_plt_cnt_*"):
    with h5py.File(path, "r") as data:
        scalars = {row[0].decode().strip(): float(row[1])
                   for row in data["real scalars"]}
    frames.append((scalars["time"], path))
frames.sort()
with h5py.File(frames[-1][1], "r") as data:
    bx, by = np.asarray(data["magx"])[0, 0], np.asarray(data["magy"])[0, 0]
    bounds = np.asarray(data["bounding box"])[0]
ny, nx = bx.shape
x = bounds[0, 0] + (np.arange(nx) + .5) * np.diff(bounds[0])[0] / nx
y = bounds[1, 0] + (np.arange(ny) + .5) * np.diff(bounds[1])[0] / ny
fig, axis = plt.subplots(layout="constrained")
image = axis.pcolormesh(x, y, np.hypot(bx, by), shading="nearest")
axis.streamplot(x, y, bx, by, color="white", density=.8)
axis.set(xlabel="x (code length)", ylabel="y (code length)", aspect="equal",
         title=f"Magnetic geometry · t={frames[-1][0]:.4g}")
fig.colorbar(image, ax=axis, label="|B| (code units)")
fig.savefig("magnetic_geometry.png", dpi=160)
```

Pass the archive and analysis script as `inputs`, and declare plots and metrics
as `outputs`. This snippet assumes one block and one z plane; for AMR,
multi-block, RZ, or 3D outputs, inspect `bounding box`, `node type`, and
coordinate metadata to assemble the full domain. Compute quantitative flux or
field-line diagnostics directly from the HDF5 arrays alongside field plots.
