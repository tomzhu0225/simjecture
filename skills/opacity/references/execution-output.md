# Execution and output

Read this reference when setting up an Optab run or reading its HDF5 outputs.

## Before execution

Record from the capability descriptor and workspace:

- the Optab revision, executable digest, MPI launcher, rank count, and
  compiler/HDF5 build metadata;
- hashes of `input/fort.5`, the abundance table `input/eos.h5`, species lists,
  and all atomic or Gaunt-factor databases enabled by your switches.

Optab reads `input/` relative to the process working directory; missing input
files cause an interface failure.

## Launching

Use the launcher and rank count configured in the capability without a shell.
`examples/optab_runtime_smoke.py` copies the preflight input tree into
`input/`, creates `output/`, runs Optab, and verifies HDF5 readback.

Environment variables:

- `OPTAB_EXECUTABLE`
- `OPTAB_MPI_LAUNCHER`
- `OPTAB_MPI_RANKS`
- `OPTAB_PREFLIGHT_INPUT`

## Reading output

Optab outputs monochromatic and mean **volume coefficients** (cm\(^{-1}\))
alongside mass density; divide by mass density for mass opacity (cm\(^2\)/g).
Typical HDF5 fields include the wavenumber grid, absorption, scattering, line
opacity, Planck mean, and Rosseland mean. Read dataset names and units directly
from the HDF5 file, and retain the abundance table `input/eos.h5` alongside
the opacity table.

## Failure categories

- **Interface failure:** executable, launcher, input tree, or HDF5 path error.
- **Numerical failure:** frequency grid, mean integration, or I/O error.
- **Model limitation:** enabled processes or atomic coverage (H–Zn) do not
  cover the target regime.
