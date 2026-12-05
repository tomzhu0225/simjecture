# SOLPS-ITER guided setup

Upstream: https://github.com/iterorganization/SOLPS-ITER
Reference revision: `ca0d04d9b0b2d4887bd3262e4e867d471ba86d62`.
Tutorials: https://solps-tutorials.readthedocs.io/
Follow the upstream `baserun/` and `run/` layout for mesh preparation,
simulation, output processing, and convergence checks.

Pin both the superproject and its B2.5/EIRENE/CARRE/DivGeo submodules. Note
that the ADAS submodule (`ssh://git@git.iter.org/imex/amns-adas.git`) requires
ITER Git credentials; obtain atomic rate data through an authorized upstream
container or data distribution and record any missing data requirements.

For headless environments, use either the upstream container (if host
Apptainer/Docker namespaces are permitted) or a native `setup.ksh` / `make nox`
build, recording any configuration patches.

Fetch version-matched example cases as described in `runs/examples/README.md`
(Zenodo records) and preserve archive checksums. Start from a coupled
B2.5-EIRENE example rather than assembling parameter files from scratch.

Track equilibrium/wall geometry, plasma mesh, and neutral mesh separately.
Assess convergence using residual histories, particle and power balances, and
neutral-sampling sensitivity, and document all prescribed cross-field transport
coefficients.

Use **Install with agent** in the Research tools panel to set up and register a
working SOLPS runtime once its coupled example and readers pass. (CHERAB-IMAS
can analyze public SOLPS datasets without a local SOLPS build.)

## Build and dependency notes

- **Required site libraries for `make nox`:** Full `make nox` compilation
  requires valid `LD_MSCL`, `LD_NCARG`, `LD_NAG`, and `LD_NETCDF` site
  configurations (an empty `LD_NCARG=` does not satisfy the upstream `ifndef`
  check). EIRENE's standalone executable and coupled libraries build with GNU
  Fortran independently of those site libraries.
- **Shell shebangs:** Upstream scripts hardcode `#!/bin/csh`, so installing
  `tcsh` only on `PATH` is insufficient unless `/bin/csh` exists.
- Prefer an upstream SOLPS container or a complete native dependency recipe
  before registering the runtime.
