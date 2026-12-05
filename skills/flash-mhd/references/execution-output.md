# Execution and output

Read this reference when constructing a FLASH run or interpreting its files.

## Before execution

Record or obtain from the capability descriptor:

- the FLASH release and executable digest;
- the compiled simulation unit, setup options, dimensions, grid backend, I/O,
  and included physics implementations;
- the MPI implementation, rank count, OpenMP settings, and launcher arguments;
- hashes of the runtime parameter file and any workspace initialization or
  analysis programs.

Verify compiled features from build metadata rather than runtime parameters:
FLASH selects unit implementations at setup time, so an accepted parameter has
no effect if its unit was not compiled in.

## Launching

FLASH accepts a runtime parameter file through `-par_file`. Pass commands as an
argument vector (without a shell) using the MPI launcher matched to the FLASH
build.

Run each attempt in a distinct workspace directory, keeping stdout, stderr, the
FLASH log, the parameter file, and the output inventory. Set a timeout on
exploratory runs and avoid retrying unchanged deterministic failures.

Before launching a long evidence run, run short timing pilots at the target
resolution and rank topology (two durations when startup or checkpoint overhead
is significant) to estimate fixed and marginal wall time against your timeout
and disk budget. If the full protocol exceeds resource limits, record the
resource limit rather than cutting the protocol short silently.

`examples/runtime_smoke.py` uses `FLASH_EXECUTABLE`, `FLASH_MPI_LAUNCHER`,
`FLASH_PREFLIGHT_PARFILE`, and `FLASH_MPI_RANKS` to copy the test parameter
file, verify MPI execution, and read back HDF5 output.

## Reading output

FLASH plot and checkpoint files are typically HDF5. Read their metadata rather
than assuming variable order, array orientation, block layout, coordinate
placement, or refinement level. In particular:

- decode the stored variable names;
- use block coordinates and bounding boxes to place data;
- distinguish cell-, face-, and node-centered quantities;
- retain units and normalization from the realized model;
- reconstruct derived fields from authoritative stored variables when a
  diagnostic variable is absent or stale;
- distinguish checkpoint state from reduced plot output.

For restarts, check actual checkpoint timestamps rather than assuming an insertion
time from a filename. Make a separate writable copy of a sealed checkpoint for
intentional edits; a metadata-preserving copy may retain its read-only permissions.
Keep the original identity and quantify each intended state change. Plot-file
comparisons must account for their stored precision; do not silently relax a failed
conservation or identity rule after seeing the result.

Tagged diagnostic CSV can mix strings and numbers. Parse the named numeric columns
explicitly, and check stage/timestamp pairing before subtracting operator budgets.
Do not let a mixed string array enter energy arithmetic.

Write compact JSON analysis summaries with a top-level `checks` object and
quantitative metrics supporting each boolean. Preserve the analysis source and
raw data that determine those metrics.

For multigroup energy inventories, resolve whether the stored group fields are
specific energy or energy density from the installed source/metadata. Specific
energy requires density weighting before volume integration. Check a same-time
inventory against a native solver budget row; do not infer units from `r001` or
assume every FLASH build uses the same convention.

When comparing integrated diagnostic yields across runs, compare both the
defined per-run integration window and a common time interval so changes in
pulse duration are separated from amplitude changes.

## Diagnostics and intentional stops

Before spending hours on an evolution, exercise its actual analyzer, summary
writer and packaging on a retained representative state. Include the intentional
early-stop path: it can follow different code from normal completion. Reuse the
same diagnostic schema for live and final state inspections so a finalizer does
not expect keys absent from the reader that produced its records.

NumPy scalars need conversion to Python scalars when writing ordinary JSON;
`np.generic.item()` covers NumPy booleans as well as integers/floats. Arrays can
be converted with `tolist()` when a compact array is justified. Keep
`allow_nan=False`; converting an invalid or missing quantity to zero would hide
the failure. Write summaries atomically, and preserve raw states, logs and the
stop reason in a finalizer even if a later analysis check fails.

If a summary writer fails after a simulation completes, inspect the native log
and retained HDF5 states separately and run corrected postprocessing as a new
analysis step rather than discarding valid simulation output.

## Failure categories

Check FLASH logs and outputs even after exit code 0 for unknown runtime
parameters, missing compiled units, timestep collapse, positivity repairs,
excessive divergence error, or corrupted outputs:

- **Interface failure:** executable, launcher, input, or output path error.
- **Numerical failure:** discretization did not converge or produced invalid
  states.
- **Model limitation:** the compiled fluid closure lacks required physics for
  the regime.
