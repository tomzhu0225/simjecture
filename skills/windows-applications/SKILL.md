---
name: windows-applications
description: Control installed Windows engineering applications (CST and experimental SOLIDWORKS) from WSL through the shared Simjecture job protocol for operation discovery, native scripts, parameter updates, geometry export, and job monitoring.
---

# Windows application jobs

`simjecture windows` dispatches jobs to Windows vendor adapters from WSL using
host-tool access. Jobs run directly on Windows and record exploratory receipts
(`stage="exploration"`, `evidence_eligible=false`).

## Discover available operations

Run `simjecture windows describe` (optionally with `--application cst` or
`--application solidworks`) to inspect operation argument schemas, units,
supported project types, and limits without requiring a vendor installation.
COMSOL is a future adapter and is not yet registered.

Run `windows check --application NAME --installation PATH --python PATH` to
verify that the Windows vendor interface and Python interpreter load properly.

Run `windows inspect --application solidworks --installation PATH --python PATH`
for read-only inspection of an already-running desktop SOLIDWORKS session (PID,
version, active document, open documents, and unsaved status) under the same
Windows account and elevation. Pass `--project PATH` to filter already-open
documents or `--pid NUMBER` to target a specific matching process ID.

## Submit native work

`windows submit` requires `--application`, `--installation`, Windows
`--python`, `--project`, a Windows-drive `--job-root`, `--operation`, JSON
`--arguments`, and `--timeout`. Derive argument names and observables from the
model and adapter schema:

- **CST `magnetostatic.solve`**: accepts finite numeric `parameters` in model
  units and 0D/1D `results` tree paths (`simjecture cst` uses the same runner;
  see the `cst` skill).
- **CST `project.python`**: stages `--script PATH` as `inputs/automation.py`
  with `parameters`, `results`, and `script` arguments. The script receives the
  owned working `project`, `environment`, `work_directory`, a copy of
  `parameters`, and `result` (populate JSON-serializable outputs in `result`).
  The runner saves and closes the working copy; see `cst-geometry` for modeling
  history and profile verification.
- **SOLIDWORKS `part.rebuild_export`**: accepts self-contained `.sldprt` parts,
  `dimensions_si` (meters and radians regardless of display units), and
  `exports` (`step`, `iges`, `stl`). Requires Windows `pywin32`; verified on
  SOLIDWORKS 2025. Batch jobs launch an owned PID-bound process so existing
  desktop sessions remain untouched. Verify exported CAD geometry for each part.

The runner snapshots all inputs and its native source bundle, verifies the
writable copy before launching the application, and leaves the original project
untouched.

## Monitor and inspect

Track jobs with `windows status`, `windows wait`, `windows cancel`, and
`windows artifacts` (verifying recorded hashes). `windows wait` exits 130 on a
confirmed cancellation, while submitting a cancellation request exits 0.

If a receipt reports `interrupted` or an unconfirmed stop, inspect its logs and
activation record before launching another job on that installation.

Report application version, operation, input and output paths, parameters and
units, verification checks, and model limitations. Jobs are recorded as
`stage="exploration"` with `evidence_eligible=false`.
