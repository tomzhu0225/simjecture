# Use an installed Windows CST from WSL

The experimental `simjecture cst` bridge runs Simjecture on WSL and uses native
Windows Python to operate a local CST Studio Suite installation. It inspects saved
0D/1D results and submits self-contained **LF MStatic** projects with numeric
parameter updates. It is built on the
[shared Windows application runner](windows-applications.md), which also supports
native CST Python scripts.

Requires an existing licensed CST Studio Suite installation and a compatible
Windows Python (Simjecture does not bundle CST). CST 2024 includes compatible
Python libraries and may include an interpreter at `Opera/code/bin/python.exe`;
pass `--python` to select a different compatible interpreter.

## Check the interface and inspect an existing result

Run these commands from WSL. A single installation in the standard
`/mnt/c/Program Files (x86)` directory is detected automatically. Otherwise use
`--installation` or set `SIMJECTURE_CST_INSTALLATION` to the installed directory.
Windows absolute paths are also accepted; quote spaces and backslashes.

```bash
simjecture cst check --installation '/mnt/c/Program Files (x86)/CST Studio Suite 2024'

simjecture cst inspect \
  --project '/mnt/c/work/examples/Two Coils.cst' \
  --result '1D Results\Ms Solver\Inductance Matrix\L coil1, coil1'
```

`check` verifies the Windows Python and CST API imports without starting the CST
frontend or solver. `inspect` lists available 0D/1D tree paths and, for requested
paths, returns run IDs, parameter combinations, axis labels, and values. Complex
values use `{real, imag}` objects, and missing result paths or non-finite values
return an error.
Run ID 0 is CST's current-result view and may duplicate a numbered run; it must
not be counted as an independent replicate.

Save and close the project before inspection. If it must remain open, use
`--allow-open` after saving and while no calculation is active. CST's reader
cannot see unsaved state. It requires unpacked, unprotected projects supported
by that installed reader version; see the local CST Python documentation.

## Submit and monitor a magnetostatic job

Save and close the source project, and keep its files unchanged during submission.
Choose a separate job root on a local Windows drive
mounted in WSL. The operator-side job directory contains the immutable input
snapshot, writable project copy, request, state, results and Windows logs.

```bash
simjecture cst submit \
  --project '/mnt/c/work/examples/Two Coils.cst' \
  --job-root '/mnt/c/work/cst-jobs' \
  --parameter r=2 \
  --result '1D Results\Ms Solver\Inductance Matrix\L coil1, coil1' \
  --result '1D Results\Ms Solver\Inductance Matrix\L coil1, coil2' \
  --result '1D Results\Ms Solver\Inductance Matrix\L coil2, coil2' \
  --timeout 600

# Use the directory returned by submit:
simjecture cst status '/mnt/c/work/cst-jobs/cst_JOB_ID'
simjecture cst wait '/mnt/c/work/cst-jobs/cst_JOB_ID'
simjecture cst cancel '/mnt/c/work/cst-jobs/cst_JOB_ID'
```

Submission is asynchronous and jobs queue serially per CST installation (across
all job roots), with `--timeout` covering queueing and solving. A detached Windows
supervisor owns a Windows Job Object for each job so timeouts or `cancel` terminate
only the owned CST instance without affecting an open desktop frontend. Distributed
computing is disabled in the working copy (`solver_execution="local"`), and the
original source project is never modified.

Before launching CST, the runner hashes the source `.cst` file and companion
`Model` inventory (rejecting mid-copy modifications), skips existing `Result`,
`Temp`, `SP`, and mesh-cache directories, clears results in the working copy,
applies numeric parameters, rebuilds, runs the magnetostatic solver, and hashes
`results.json` on completion. Use self-contained models (external reference files
are not staged). Poll `status` after `cancel` to confirm termination, and inspect
`worker.log` and `supervisor.log` if a job fails.

If startup fails with **WinError 740**, Windows requires elevation for that CST
executable (often because **Run as administrator** is enabled in compatibility
settings). Run from an elevated shell or disable that compatibility setting if
appropriate; `simjecture cst` does not request UAC elevation. (`cst inspect` may
still read saved results without elevation.)

## Geometry editing guidance for agents

The discoverable `cst-geometry` skill documents how an authorized host agent can
inspect and edit geometry through the installed CST Python/VBA interfaces. It
covers imported solids, recorded modeling history, non-ASCII shape names, full
section comparisons, smooth joins, and assembly interfaces. Native agents read
`skills/cst-geometry/SKILL.md`; API agents use `read_skill(name="cst-geometry")`
and load its linked references as needed. The skill ships with the Python package.

`cst-geometry` is an agent skill rather than a CLI subcommand (`cst submit`
remains LF MStatic only). Save geometry edits to a separate project copy,
rebuild, and inspect the reopened model before solving.

## Commission the actual model

The official **Two Coils** example is a useful initial instrument: in CST's
Component Library, find the example and save a local copy. The documented model
uses meter geometry units, two five-turn current-driven coils and a linear
relative permeability of 1000. Its existing sweep can contain saved results.
For bridge acceptance, submit a new job for each parameter combination and
compare with a manually verified baseline.

Verify the meanings and units of the results, source current, winding orientation,
magnetic material model, boundaries and convergence controls. For linear magnetic
models, useful internal checks are matrix reciprocity, positive magnetic energy,
flux linkage and consistency of field energy with `0.5 Iᵀ L I`. Note that a mesh
stopping criterion on energy change does not bound error in individual self- or
mutual-inductance entries. Rebuilding replays CST model history; persist intended
mesh and solver settings in history rather than transient VBA, and verify effective
settings in the working copy and solver logs.

## Scope and limits

- **Windows host execution:** Jobs run natively on Windows under your Windows
  account (outside the Linux Bubblewrap/PRoot sandbox). Jobs serialize per CST
  installation with wall-time enforcement, without Windows CPU or RAM quotas.
- **Exploration only:** Jobs are marked `stage="exploration"` and
  `evidence_eligible=false`, and are not registered as `lab.run` evidence
  capabilities.
- **Local projects only:** Remote Windows hosts and external reference-file
  staging are not currently supported.

Consult the documentation installed with your CST release, including the Python
`cst.interface` and `cst.results` modules and VBA application commands. Public
upstream references include the [CST solver overview](https://www.3ds.com/products/simulia/cst-studio-suite/electromagnetic-simulation-solvers)
and [CST Python automation overview](https://3dswym.3dexperience.3ds.com/post/simulia-community/top-10-q-a-articles-for-january-2024_SfCnArS3TgKOnGOVp4Rl8Q).
