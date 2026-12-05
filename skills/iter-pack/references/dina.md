# DINA-PS guided setup

Upstream: https://github.com/iterorganization/DINA-IMAS
Reference revision: `5c04815895832b55cf13527a86bec7c4ad5f9065`.
Consult the repository README, `machines/iter/` scenarios, and `imas/iwrap/`
workflow sources. This repository provides the DINA-PS module (separate from
the full JINTRAC/HFPS suite).

The upstream IMAS/iWrap workflow expects site environment modules for IMAS
Fortran IDS libraries, XMLlib, and iWrap (`pip install imas-python` provides
only Python bindings). Verify those native libraries before building the full
scenario workflow.

## Building the standalone core and controller

Build the native core and controllers with GNU Fortran:

```sh
make FC=gfortran dina controllers -j4
```

Pass `FC=gfortran` explicitly because Make's default `f77` does not match the
upstream build rules. Preserve the source revision and build log.

The compiled `src/green/test.exe` exercises the magnetic geometry and circuit
component using `tokamak_config.dat` from its working directory (for example,
`machines/iter/tokamak_config.dat`, which defines 102 passive structures, 12
active coils, 24 loops, 48 probes, and 8385 grid points). Run it in a clean
working directory so generated matrices stay separate from the source tree.

## Full scenario workflows and registration

A full plasma scenario requires coil, passive-structure, and wall geometry,
initial IDSs, pulse schedule, code-parameter XMLs, atomic data, and a matching
controller. Follow the upstream scenario layout, distinguish prescribed
profiles from self-consistently evolved quantities, and check current/shape
tracking and time resolution.

Use **Install with agent** in the Research tools panel to set up the runtime,
and register the capability (including build and machine-input hashes) once its
readiness check passes. Standalone component builds can be registered under a
distinct capability name.
