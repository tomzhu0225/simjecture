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

with zipfile.ZipFile(archive_path) as archive:
    archive.extractall("fields")
frames = []
seen_times: set[float] = set()
for path in sorted(glob.glob("fields/*hdf5_plt_cnt_*")):
    if "_forced_" in path:
        continue
    with h5py.File(path, "r") as data:
        scalars = {row[0].decode().strip(): float(row[1])
                   for row in data["real scalars"]}
    t_val = scalars["time"]
    if any(abs(t_val - prev) <= 1e-12 for prev in seen_times):
        continue
    seen_times.add(t_val)
    frames.append((t_val, path))
frames.sort()
with h5py.File(frames[-1][1], "r") as data:
    bx, by = np.asarray(data["magx"])[0, 0], np.asarray(data["magy"])[0, 0]
    bounds = np.asarray(data["bounding box"])[0]
ny, nx = bx.shape
x = bounds[0, 0] + (np.arange(nx) + .5) * np.diff(bounds[0])[0] / nx
y = bounds[1, 0] + (np.arange(ny) + .5) * np.diff(bounds[1])[0] / ny
```

For plotting (in standard Python where `matplotlib` is installed, as managed FLASH sandboxes ship
only `numpy`/`scipy`/`h5py`), plot `np.hypot(bx, by)` over `(x, y)` with `pcolormesh` and
`streamplot`. For exact constrained-transport $\nabla\cdot\mathbf{B}$ or `float64` flux integrals,
read staggered face fields `fcx1` `(1, 1, ny, nx+1)` and `fcy1` `(1, 1, ny+1, nx)` from checkpoint
files (`*hdf5_chk_*`) rather than single-precision `float32` plotfiles.

Pass the archive and analysis script as `inputs`, and declare plots and metrics
as `outputs`. This snippet assumes one block and one z plane; for AMR,
multi-block, RZ, or 3D outputs, inspect `bounding box`, `node type`, and
coordinate metadata to assemble the full domain. Compute quantitative flux or
field-line diagnostics directly from the HDF5 arrays alongside field plots.
