---
name: cst
description: Inspect saved CST 0D/1D results and run parameterized magnetostatic CST Studio Suite projects through a Windows installation from WSL.
---

# CST Studio Suite

`simjecture cst` invokes the host Windows CST installation and compatible
Windows Python from WSL. Because jobs execute directly on Windows under the
Windows user account rather than inside Linux Bubblewrap, host-tool access is
required and receipts are recorded at `stage="exploration"`.

Check the installed CST Python and VBA documentation for your release.
`simjecture cst check` verifies that the CST Python/VBA interface loads. It
uses CST's built-in Python when present, or `--python` to select another
compatible Windows interpreter.

The CST commands share the Windows application runner (`simjecture windows
describe --application cst`). Use the `project.python` operation to run custom
modeling scripts beyond LF MStatic sweeps: it stages a Python script, opens a
working copy of the project, and exposes `project`, `environment`,
`work_directory`, `parameters`, and `result`. Write JSON-serializable outputs
to `result`; the runner saves and closes its working copy and collects
artifacts.

For creating or editing CAD solids, imported geometry, rounded tips, or full
cross-section comparisons, read the `cst-geometry` skill
(`read_skill(name="cst-geometry")`).

## Existing projects

Start from a saved, self-contained project and identify the target observables.
Inspect available run IDs, parameter combinations, axis labels, and numeric
data with `simjecture cst inspect --project PATH --result TREE_PATH` (repeatable).
Pass `--allow-open` to read a project that is currently open in CST (saved
state only). Note that Run ID 0 can duplicate the active numbered run.

`simjecture cst submit` runs **LF MStatic** parameter sweeps. It copies the
project and its `Model` directory into a fresh job directory on a Windows drive,
leaving the original project untouched. Any external project dependencies must
already be accessible to the Windows account.

- Pass finite numeric parameter values with repeated `--parameter NAME=NUMBER`.
- Specify exact 0D/1D tree paths with repeated `--result` options taken from
  project inspection.
- Provide a Windows-drive `--job-root` visible from WSL and a `--timeout`. Jobs
  serialize per installation, and the timeout includes queue time.
- Track jobs with `cst status`, `cst wait`, or `cst cancel` (wait for the
  supervisor to confirm cancellation).

Each run starts a clean CST instance, clears cached results in its working copy,
updates parameters, rebuilds, and solves fresh.

## Interpret results

`simjecture cst` jobs run on the Windows host (outside the Linux execution pool)
and record exploratory receipts (`stage="exploration"`).

For magnetostatic inductance calculations, verify winding currents, turns,
geometry units, permeability models, boundary placement, and mesh refinement.
Check matrix reciprocity, positive magnetic energy, flux linkage, and energy
consistency alongside mesh-convergence criteria.

CST binaries, licenses, and proprietary manuals remain on the host machine and
are not bundled with Simjecture.
