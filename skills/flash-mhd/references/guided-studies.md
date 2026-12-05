# Anchors, HDF5 readers, and timing pilots

Practical workflow for moving from a working FLASH anchor case to recorded
simulation runs without wasting budget rebuilding interfaces or readers.

## Reproduce the supplied anchor first

Inspect the anchor command, compiled application, input generator, parameter
file, output reader, expected checks, and runtime. Reproduce the anchor in a
short exploratory run (in a guided study, `lab.reproduce_anchor()` records this
baseline). If a launch fails, inspect the command, exit status, authorized
source, and build log before changing solvers or creating duplicate instrument
wrappers.

## Verify the HDF5 reader on a real output file

Start with one produced HDF5 file and its reader:

- Inspect dataset names, shapes, dtypes, block bounds, coordinate metadata, and
  refinement levels before reshaping or plotting (never flatten an AMR mesh
  into a uniform grid).
- Verify coordinate placement on a known initial field and confirm actual
  snapshot timestamps (`real scalars`) and output cadence before launching a
  parameter sweep.
- For path-integrated magnetic potentials, place both integration paths and
  gauge constants at matching physical coordinates (cell-center vs.
  cell-boundary quadrature differs by half a cell) and test against an analytic
  potential with unequal grid spacing and a shifted origin. The
  [uniform cell-center helper](../examples/coordinate_paths.py) implements this
  for 2D uniform Cartesian grids; list it in your recorded inputs if copied.
- Check cadence controls across the full observation window so striding does
  not drop endpoints, and verify whether missing datasets indicate disabled
  plotfile outputs rather than zero fields.
- Keep display-only plotting separate from frozen numerical measurements (some
  solver environments provide NumPy and h5py without Matplotlib) and test the
  analysis script in its target runtime before long runs. If a run times out
  after covering the measurement window, inspect retained HDF5 states and run
  hash-bound postprocessing while keeping the timeout receipt visible.

## Use targeted pilots for timing and rank parity

Run short exploratory pilots (`stage="exploration", purpose="timing"` or
`purpose="parity"`) to verify wall-time fit, output volume, and MPI rank
scaling—recording ranks, threads, steps, simulated time, elapsed time, and disk
usage. Budget time for refinement controls and review, not only the first
completed run. Once the driver and reader are verified, commit the production
method via `lab.method` and collect evidence runs.

When reconciling study status, read durable experiment receipts directly so
completed solver cases, failed/excluded runs, and postprocessing steps are
counted accurately.
