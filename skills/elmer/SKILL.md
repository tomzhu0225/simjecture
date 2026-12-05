---
name: elmer
description: Run Elmer finite-element and multiphysics models from user-authored SIF files, convert meshes with ElmerGrid, and inspect solver output. Includes optional conductor and RLC examples.
---

# Elmer

Use `elmer-0.1` for the installed Elmer runtime. Define physics, materials,
boundary conditions, solver modules, time integration, and meshes directly in
standard Elmer SIF files.

The native executables are `$ELMER_SOLVER` and `$ELMER_GRID`; `$ELMER_HOME`
locates modules and resources. In a capability Python program:

```python
import os, subprocess

subprocess.run([os.environ["ELMER_SOLVER"], "case.sif"], cwd="case", check=True)
```

An optional launcher at `$SIMJECTURE_ELMER_DRIVER` records logs, resource limits,
and runtime identity. Invoke it with the capability Python:

```text
$SIMJECTURE_ELMER_DRIVER grid case -- 14 2 load.msh -out mesh
$SIMJECTURE_ELMER_DRIVER solver case --timeout 900 --memory-gib 8 -- case.sif
```

Arguments after `--` pass to Elmer unchanged. The helper runs a single process
with configurable OpenMP threads; use native launch directly for MPI builds or
custom launch setups.

Read [installation](references/installation.md) for setup and
[EM and circuit diagnostics](references/local-experience.md) for convergence,
memory, feed-geometry, and downstream field-export guidance. The installation
smoke test (`examples/health_check.py`) solves a small heat-conduction problem.

For a ready-made cold-conductor A-v or finite-capacitor RLC starting point, read
[the optional conductor interface](references/case-interface.md), inspect
`examples/conductor_control.py`, and use `$SIMJECTURE_ELMER_CONDUCTOR_DRIVER`.
VTU output can be inspected with Python/PyVista (see the `python-experiment`
skill).
