# Control Windows applications through a common job interface

`simjecture windows` provides an experimental operator-side interface for installed
Windows engineering applications. Simjecture runs in WSL; a shared Windows runner
manages jobs and dispatches application-specific work to an adapter.

```text
Simjecture CLI / Python client
             |
             v
Common request, snapshot, supervisor and artifact protocol
             |
        application adapter
       /         |          \
CST Python/VBA  SOLIDWORKS  Zemax OpticStudio
                COM         ZOS-API (.NET 4.8)
```

The shared protocol handles discovery, complete input snapshots, a frozen runner
bundle, asynchronous execution, deadlines, cancellation, application process
ownership, and output hashes. Adapters supply model staging, operation validation,
and native API calls. Product-specific geometry selections, parameter meanings,
units, and solver settings are specified directly per operation.

## Discover and submit operations

Discovery works without Windows Python or a vendor installation:

```bash
simjecture windows describe
simjecture windows describe --application cst
simjecture windows describe --application solidworks
simjecture windows describe --application zemax
```

Each adapter lists its operations, argument schemas, project types, and runtime
requirements. `check` verifies that the installed application interface imports
cleanly without starting a model (pass `--timeout SECONDS` when cold-starting
`.NET` or COM takes longer than the default 60 s):

```bash
simjecture windows check --application cst \
  --installation '/mnt/c/Program Files (x86)/CST Studio Suite 2024' \
  --python '/mnt/c/Program Files (x86)/CST Studio Suite 2024/Opera/code/bin/python.exe'
```

Native agents can read the `windows-applications` skill, and API agents can load
it with `read_skill(name="windows-applications")`.

The common submission form selects an application and an operation. Arguments
are a JSON object validated by that adapter before a job is allocated:

```bash
simjecture windows submit --application cst \
  --installation '/mnt/c/Program Files (x86)/CST Studio Suite 2024' \
  --python '/mnt/c/Program Files (x86)/CST Studio Suite 2024/Opera/code/bin/python.exe' \
  --project '/mnt/c/work/Two Coils.cst' \
  --job-root '/mnt/c/work/application-jobs' \
  --operation magnetostatic.solve \
  --arguments '{"parameters":{"r":2},"results":["1D Results\\Ms Solver\\Inductance Matrix\\L coil1, coil1"]}' \
  --timeout 600
```

The existing [`simjecture cst` commands](cst-windows.md) remain available and submit
through the same shared runner. CST numeric parameter values use the model's
native units.

Use the returned job directory with any of the common lifecycle commands:

```bash
simjecture windows status '/mnt/c/work/application-jobs/cst_JOB_ID'
simjecture windows wait '/mnt/c/work/application-jobs/cst_JOB_ID'
simjecture windows cancel '/mnt/c/work/application-jobs/cst_JOB_ID'
simjecture windows artifacts '/mnt/c/work/application-jobs/cst_JOB_ID'
```

`cancel` requests a stop and returns successfully when the request is recorded.
`wait` returns exit code 130 for a confirmed cancellation and a nonzero exit code
for failed, timed-out or interrupted jobs. A lost supervisor is reported as an
unconfirmed stop. `artifacts` verifies the saved result manifest and every returned
file hash before returning the list.

## Native CST scripts

The `project.python` operation opens a copied CST project and executes a
supplied trusted Python script using the installed CST APIs. This reaches modeling
features beyond the structured magnetostatic recipe and does not launch a solver
unless your script calls one.

The script receives `project`, `environment`, `work_directory`, `parameters`, and
an initially empty `result` dictionary. Leave JSON-serializable observations in
`result`; generated files under `work_directory` become artifacts. The adapter
saves and closes its working project and application after the script.

```python
# automation.py: use the supplied, owned project for native CST API operations.
result = {"parameters_received": parameters}
```

```bash
simjecture windows submit --application cst \
  --installation '/mnt/c/Program Files (x86)/CST Studio Suite 2024' \
  --python '/mnt/c/Program Files (x86)/CST Studio Suite 2024/Opera/code/bin/python.exe' \
  --project '/mnt/c/work/model.cst' --job-root '/mnt/c/work/application-jobs' \
  --operation project.python --script ./automation.py \
  --arguments '{"parameters":{},"results":[],"script":"inputs/automation.py"}'
```

The script is included in the input snapshot. This is trusted Windows host code,
with the account's access. Read the installed CST API documentation and the
`cst-geometry` skill for modeling history, geometry and assembly verification.

## Experimental SOLIDWORKS part operations

The SOLIDWORKS adapter requires a registered desktop SOLIDWORKS COM server and
`pywin32` in the selected Windows Python interpreter. Its initial operation supports
self-contained `.sldprt` parts, dimension changes, rebuilding and STEP/IGES/STL
exports. It does not stage assembly references or run SOLIDWORKS Simulation.

To inspect an already-open session without changing or saving any document:

```bash
simjecture windows inspect --application solidworks \
  --installation '/mnt/c/Program Files/SOLIDWORKS Corp/SOLIDWORKS' \
  --python '/mnt/c/Python312/python.exe'
```

The response includes the session PID and revision, active document, open document
paths/types, unsaved-change flags and read-only flags. `--project PATH` optionally
filters the open-document list; inspection never opens the requested path. A
session with no open document returns `active_document: null`. Run Windows Python
under the same account and elevation as the desktop application. Install `pywin32`
in that Windows interpreter, rather than in the WSL Python environment.

Inspection binds only a session whose process executable matches the selected
installation. When several matching sessions are open, it reports their PIDs and
requires `--pid NUMBER` to choose one. The chosen PID is still checked against
`--installation`; a missing, inaccessible or mismatched process is not replaced
with another session. The `--pid` option applies only to SOLIDWORKS inspection.

To rebuild and export a copied part in a separate, owned process:

```bash
simjecture windows submit --application solidworks \
  --installation '/mnt/c/Program Files/SOLIDWORKS Corp/SOLIDWORKS' \
  --python '/mnt/c/Python312/python.exe' \
  --project '/mnt/c/work/part.sldprt' --job-root '/mnt/c/work/application-jobs' \
  --operation part.rebuild_export \
  --arguments '{"dimensions_si":{"D1@Sketch1":0.02},"exports":["step"]}'
```

Dimension names must come from the actual part. Values are native API SI values:
meters for lengths and radians for angles, irrespective of the model display
units. The adapter checks the rebuilt values and clears selections before export
to avoid exporting only selected faces or bodies.

Batch submission launches a dedicated `SLDWORKS.exe` instance inside the
supervisor's Windows Job Object and binds to that PID rather than attaching to an
existing desktop session. Cancellation or timeout terminates only the owned batch
process, leaving interactive desktop sessions untouched. Read-only `inspect`
connects to an existing session without closing or taking ownership of it.

Exports use `.step`, `.igs`, and `.stl` (SOLIDWORKS may capitalize `.STL`), and
the export list records actual filenames matching the hashed artifact inventory.
Export failures include native error and warning codes. See the vendor's
[SaveAs reference](https://help.solidworks.com/2026/English/api/sldworksapi/SOLIDWORKS.Interop.sldworks~SOLIDWORKS.Interop.sldworks.IModelDocExtension~SaveAs.html)
for conversion formats, active-document requirements, and selection handling.

Supported SOLIDWORKS scope covers self-contained `.sldprt` rebuilds and exports
on desktop SOLIDWORKS; assembly staging and SOLIDWORKS Simulation are not yet
supported.

## Ansys Zemax OpticStudio (ZOS-API Standalone)

The Zemax OpticStudio adapter targets ZOS-API Standalone via `pythonnet`
(`.NET Framework 4.8` `netfx`) on a COM STA thread inside a dedicated Windows
Python 3.9+ virtual environment. It provides zero-license `check` and offline
UTF-16LE/ANSI `.zmx` and `.zar` `inspect` (plus optional `--extension` live
inspection), seat-pool license locking (`SIMJECTURE_ZEMAX_MAX_SEATS`, default
`1`), two-stage graceful `CloseApplication()` shutdown before job termination,
and pure-Python optical physics verification oracles (`zemax_oracles.py`).

See [Run Ansys Zemax OpticStudio from WSL](zemax-windows.md) for Windows venv
setup, `.zar` packaging, FlexNet license hygiene, and `optics-prt-1.0`
cross-checking.

## Protocol and scope

Requests use protocol `simjecture-windows/1` and bind the application, operation,
arguments, input file inventory, frozen runner bundle, selected Windows Python
hash, creation time, and timeout. The worker rejects modified input or runtime
files before launching the application, and terminal receipts hash `results.json`
and every output artifact. Historical CST records remain readable through the
lifecycle commands.

The native runner executes directly under Windows Python without importing the
Linux Simjecture package. Jobs run locally via WSL and Windows-drive job
directories as exploratory runs (`evidence_eligible=false`); remote Windows
hosts, `lab.run` execution pools, Windows CPU/RAM quotas, and persistent session
APIs are not currently supported. To add a custom adapter, register it in
`windows_runtime.ADAPTERS` implementing `describe`, `check`, `input_sources`,
`validate`, and `execute`.
