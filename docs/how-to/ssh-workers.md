# Run experiments on local and SSH workers

Execution pools extend autonomous studies with local and SSH numerical
workers. Install the current stable workspace or matching Python package on the
coordinator.

One Simjecture workspace owns the research agent, hypothesis, methods, reviews,
experiment receipts and deadline. Each selected machine runs a headless execution
worker. A worker needs Python and the numerical runtime, but no model subscription,
provider key, web server or copy of the research supervisor. Local and SSH workers
share the same versioned execution protocol and numerical launcher.

New solver builds can be registered during a study without re-preparing its frozen
worker. Add a separately named descriptor in an existing worker tool directory,
then call `lab.register_capability("new-build", machine="node-a")`. Use its returned
machine-scoped name for experiments and methods review. The host verifies original
instrument hashes and worker identity before appending it. See
[building and qualifying a new runtime](minimal-oversight.md#building-a-new-runtime).

![One coordinator dispatches to local and SSH workers](../_static/architecture/ssh-workers.svg)

## Prepare through the workspace

1. Open **Machines → Add machine**. Enter an SSH address and password, then
   click **Connect & prepare**. Addresses can be a normal command such as
   `ssh -p 23 root@host`, `user@host:port`, `ssh://user@host:port` or an SSH config
   alias. An empty password uses your existing key/SSH agent.
2. Preparation runs in the background. It detects the login account, visible
   CPU/RAM/GPU resources, chooses conservative budgets and a persistent worker
   directory, installs private Python 3.12, and verifies the numerical launcher.
   Root logins prepare an unprivileged `simjecture` worker account. Bubblewrap is
   preferred; restricted containers select cooperative PRoot only when its probe succeeds
   under the unprivileged worker account. If both backends are blocked, preparation
   fails with a setup error. Root
   Debian/Ubuntu hosts can install the missing execution dependency. Other hosts
   show an actionable setup error when installation needs additional privileges.
3. **Advanced settings** are optional. Override the display name, directory,
   resource budget, GPU IDs, execution environment, key path, or tool
   directories. Blank resource fields use automatic detection; `none` in GPU IDs
   selects CPU-only execution. Existing manual installations keep their paths and
   budgets when you edit settings.
4. Machine cards show **Online**, **Offline**, **Preparing**, setup errors, or stale
   checks, plus resource budgets, active jobs, and last-check age. The server
   sends lightweight heartbeats every **30 seconds** without launching numerical
   jobs or rehashing solvers. Click refresh for an immediate check; study launch
   runs full readiness checks.
5. **Prepare with agent** opens a setup conversation with the registered machine
   selected. The agent can inspect the host, prepare the managed worker, run
   recorded SSH setup commands, and register tool directories using the saved
   connection without placing passwords in prompts or tool arguments. Licensed
   solvers (such as FLASH) and private tables must be staged on the worker with
   read/traverse access for the worker account.
6. In **Autonomous study**, select prepared workers under **Experiment machines**
   (or click **Add this computer** for a managed local worker). Leaving the
   selection empty uses the default local execution path. Machine **Jobs** shows
   receipts and cancellation controls.

Basic onboarding enrolls a new host key into a private, coordinator-managed
`known_hosts` file on first connection; subsequent key changes are rejected.
Existing manually configured SSH profiles retain strict pre-enrolled host-key checks.

The study and monitor show placement, remote job ID, GPU assignment and unreachable
transport. Declared outputs appear in study results; recorded files held remotely
have a **Retrieve** action. Direct and agent-guided continuation preparation retain
registered machine selections. You can change the selection before launching the
new phase. Register the parent's machine IDs first when importing an external study.

## Prepare through the CLI

Install `simjecture[workspace]` on the coordinator.
This includes the process monitor and the built-in API agent used in the example.
A coordinator using only native CLIs can use the smaller `process` extra; managed
local workers also need the process monitor.
Create `node-a.json`, substituting your host, login, paths and capacity:

```json
{
  "id": "node-a",
  "label": "GPU workstation",
  "kind": "ssh",
  "host": "compute.example.org",
  "port": 22,
  "user": "research",
  "root": "/home/research/simjecture-worker",
  "python": "python3",
  "config": {
    "execution_backend": "bubblewrap",
    "cpus": 8,
    "memory_mb": 16384,
    "gpu_ids": ["0", "1"],
    "max_jobs": 2,
    "capabilities": ["/home/research/capabilities"]
  }
}
```

```bash
simjecture machines --registry ./machines add --file node-a.json
simjecture machines --registry ./machines prepare node-a
simjecture machines --registry ./machines check node-a
simjecture machines --registry ./machines status node-a

simjecture study --campaign ./runs/parallel-study \
  --hypothesis-file hypothesis.txt --instructions-file instructions.md \
  --backend builtin --model YOUR_MODEL \
  --provider-config /private/provider.json --wall-seconds 3600 \
  --machine-registry ./machines --machine node-a --machine node-b
```

Add and prepare `node-b` before selecting it. To include the coordinator as a
managed execution worker, register `kind: "local"` with an absolute worker root
and the Python executable from its installed environment.

Optional profile fields are `identity_file`, `known_hosts`, `control_path` and
`run_as`. OpenSSH multiplexing reuses connections automatically when no control
socket is supplied. Password authentication is supported; saved passwords stay in
mode-0600 private coordinator files, outside profiles and study manifests. Prefer
the GUI password field over putting a credential in a shell command or profile file.

## Submit and inspect experiments

The generated `lab.py` client exposes the pool without changing hypothesis or
review rules:

```python
from lab import lab
print(lab.machines())

receipt = lab.run(
    "calculation.py",
    inputs=["input.json"],
    outputs=["result.json", "figure.png"],
    capability="warpx-cuda--at-node-a",
    stage="exploration",
    resources={"cpus": 2, "memory_mb": 4096, "gpus": 1},
    timeout=600,
    key="commission-1",
)
print(lab.status())
```

Use an alias advertised by `lab.machines()`. An alias is bound to its worker;
plain Python jobs choose a worker automatically unless `machine="node-b"` is
specified. Submit multiple asynchronous jobs to obtain parallel execution.
Requests queue when their CPU/RAM/GPU reservation or concurrency slot is busy.
GPU IDs are distinct physical devices, verified at readiness. Assigned devices
set `CUDA_VISIBLE_DEVICES`; CPU-only jobs receive an empty value. A CUDA capability
must mount all devices that may be allocated to it. CPU counts are admission
reservations, not OS CPU quotas; request enough cores for MPI ranks and threads.

For single-node Open MPI, launch through the installed helper inside the experiment:

```python
import os, subprocess, sys
subprocess.run([
    sys.executable, os.environ["SIMJECTURE_MPI_HELPER"],
    "--ranks", "16", "--", "./flash4",
], check=True)
```

Request `resources={"cpus": 16, "memory_mb": 49152, "gpus": 0}` for that example.
The helper supplies the reserved localhost slots and rejects excess ranks rather
than oversubscribing. It supports single-node Open MPI; commission the target
worker, rank count, runtime, and input bundle directly rather than extrapolating
from a single-rank smoke test.

Source and dependency views are read-only and inspectable via `lab.read_instrument`:

```python
lab.read_instrument(capability="flash--at-node-a", root="runtime", path=".")
lab.read_instrument(
    capability="flash--at-node-a", root="runtime",
    path="source/Simulation/SimulationMain/example.F90", max_bytes=16000,
)
lab.fetch_remote(experiment=receipt["id"], path="diagnostics/fields.h5")
```

Choose a registered `readable_roots` entry for a source mount.

### Keep analysis with its data

New studies use `--artifact-policy remote`. A completed worker returns its terminal
receipt and complete artifact index without downloading its outputs. Bulk fields,
checkpoints and archives remain on that worker. `lab.status()` reports the policy,
recorded hashes, artifact locations and logical storage consumption. Explicitly fetch
the compact results needed by `lab.progress`, `lab.compare` and independent review:

```python
lab.fetch_remote(experiment=receipt["id"], path="result.json")
```

To analyze a retained file, submit the reader to the same worker:

```python
analysis = lab.analyze(
    "reader.py",
    remote_inputs={
        "fields.h5": {"experiment": receipt["id"], "path": "diagnostics/fields.h5"}
    },
    outputs=["summary.json", "figure.png"],
    parent_experiment=receipt["id"],
    timeout=600,
)
# After analysis completes:
lab.fetch_remote(experiment=analysis["id"], path="summary.json")
lab.fetch_remote(experiment=analysis["id"], path="figure.png")
```

The source experiment must belong to this study and have a recorded terminal
artifact index. The host binds its worker, job, path, SHA256, and size, and
schedules the follow-up job on that worker. Before execution the worker copies
and hash-verifies the file locally without a coordinator round trip or shared
writable hard link. Cross-worker inputs or capabilities are rejected (data is not
implicitly migrated), and destination names must not collide with other inputs or
outputs.

`remote_inputs` is also accepted by `lab.run`, `lab.method`, and `lab.commit`,
participating in source-bound qualification so changing a referenced dataset
requires a matching method review (`lab.analyze` stays exploratory). Fetch
compact validation and evidence documents—along with relevant code or config
dependencies—before methods or claim review so reviewers can inspect them
directly.

Retained remote outputs count against the study's logical storage allowance
(taking the larger of local cache and recorded remote size per job, plus active
reservations; caching locally is not double-charged, while downstream staged
copies have their own charge). A failed fetch leaves the job terminal for later
retry, and cache publication verifies the full SHA256.

### Eager collection and transfer recovery

Pass `--artifact-policy eager` to automatically import declared outputs, input
programs, and small text diagnostics after each job (policy is fixed per study).
Transfers stream incrementally with a 60-second stall timeout, resuming partial
files by identity and exposing a file only after its full SHA256 matches the
worker receipt. Once a terminal worker receipt is recorded, transient transport
failures do not convert the job into a timeout. In eager mode, automatic
collection pauses at the study wall deadline (resuming after a budget extension)
or on cancellation; explicit `lab.fetch_remote` calls still work afterward.

### Unstable-inode filesystems

On filesystems with unstable directory inodes, place a
`.simjecture-source-manifest.json` mapping declared source paths to SHA256 hashes
inside a reference dependency root. The harness verifies listed files by content
hash instead of device/inode numbers and rejects symlink escapes, modified bytes,
or malformed hashes. Adding a manifest changes capability identity, so adopt it
in a new study phase rather than inside a frozen study.

## Recovery, deadlines and boundaries

Job identity includes a persistent study UUID and the frozen experiment request.
Lost upload/submission replies replay the same job, and a coordinator restart
reattaches to detached worker processes. Unreachable SSH transport stays distinct
from experiment failure, recovering automatically once connectivity returns.

Queueing and network waits count against the study wall deadline, which workers
enforce independently. If the deadline expires while SSH is unreachable, the
coordinator records an unconfirmed stop. Cancellation terminates recorded
descendants and holds reservations until confirmed. A worker crash produces an
interrupted receipt without silently rerunning the job.

Worker code, configuration, and runtime hashes are frozen for the phase—keep old
worker directories for retrieval and drain active jobs before changing worker
configuration. Renewing credentials does not change experiment identity.

### Cooperative backends on restricted workers

For restricted containers or hosts where PRoot interferes with MPI, you can
configure `proot-cooperative` or **Native process** (`process-cooperative`) in
**Machines → Settings → Advanced settings → Experiment environment** (neither is
an OS security sandbox; see [restricted hosts](restricted-containers.md) for
trust boundaries and resource limits).

Create a separate machine profile and worker root when switching execution
backends so older studies keep their frozen setup. Profiles pointing to the same
SSH host/port share physical capacity and cannot be selected together in one
study.

## Relationship to Simote

SSH worker pools use standard OpenSSH and work independently of Simote (they can
run from a coordinator deployed by Simote without requiring a Simote scheduler or
Slurm adapter). For historical documentation on the archived Simote agent-role
integration (removed in v0.6.3), see [Simote agent roles](simote-agent-roles.md).

See the [two-host acceptance record](../testing/ssh-workers-acceptance.md) for
measured numerical, solver, recovery, and interface checks.
