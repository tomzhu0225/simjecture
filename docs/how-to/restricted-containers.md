# Running inside a restricted container

The study workflow is independent of the numerical execution backend. Bubblewrap
is the default, and Simjecture never silently downgrades isolation when namespace
creation fails.

## Automatic fallback and host setup

When launching the workspace or running the installer:

- **Preferred backend:** Bubblewrap is probed first. If user namespaces are
  blocked, the workspace falls back to PRoot only when its probe succeeds under a
  non-root account, displaying a sidebar indicator for cooperative mode.
- **Root installer on restricted hosts:** On Debian/Ubuntu hosts without user
  namespaces, running the installer as root installs PRoot, creates a dedicated
  `simjecture` user (`/var/lib/simjecture`), installs under `/srv/simjecture`,
  and provides a launcher that drops privileges on startup. Existing
  installations are never silently migrated.
- **Containers blocking both namespaces and `ptrace`:** PRoot requires `ptrace`
  for child processes. If both probes fail, run on a supported host, use an SSH
  execution worker, or select `process-cooperative` on a trusted host (below).
  The GUI, demo replay, and benchmark preparation still work without a local
  sandbox, while code execution and grading require a working backend.

Root execution never qualifies for fallback, and an existing study's backend
choice is never changed automatically.

Check the host before launching:

```sh
simjecture doctor --execution-backend bubblewrap
```

If the host cannot permit namespaces, install PRoot through your OS package
manager along with `simjecture[process]`, then run under a dedicated **non-root**
account:

```sh
simjecture doctor --execution-backend proot-cooperative
simjecture study --campaign studies/example \
  --hypothesis-file hypothesis.txt --instructions-file instructions.txt \
  --backend codex --model MODEL_ID \
  --execution-backend proot-cooperative --capabilities /path/to/capabilities
```

`proot-cooperative` provides path remapping, a clean child environment, private
temporary directories, hash-checked input copies, output collection, wall-time
and file-size limits, and a sampled aggregate RSS watchdog. Every receipt records
its execution backend, and the study keeps that selection across resumes.

## Trusted native processes

PRoot can pass a basic probe yet hang on multi-rank MPI collectives. On a trusted
host where PRoot breaks MPI or `ptrace` is unavailable, use `process-cooperative`
to run experiments directly under a dedicated non-root account without PRoot or
namespaces:

```sh
simjecture doctor --execution-backend process-cooperative
simjecture study --campaign studies/example \
  --hypothesis-file hypothesis.txt --instructions-file instructions.txt \
  --backend codex --execution-backend process-cooperative
```

In the browser, select **Native process · trusted host** in study execution
settings or machine advanced settings. Automatic selection never chooses native
execution on its own, and SSH workers still drop privileges and refuse root.

The native runner copies and hash-checks declared inputs, clears the child
environment, uses a private temporary directory, monitors aggregate RSS, cleans
up descendants on cancellation or parent exit, and translates registered virtual
paths in command arguments and environment variables (such as `FLASH_ROOT`).
Programs should use workspace-relative inputs and runtime environment variables
rather than hard-coded `/opt/acs-*` paths.

## Trust boundary for cooperative backends

:::{warning}
**`proot-cooperative` and `process-cooperative` are not security sandboxes.**
Host networking is shared, filesystem permissions are not OS-enforced by a
kernel namespace, and a malicious program could access same-user files or
processes. Run only trusted experiment code under a dedicated non-root account
without unrelated sensitive data.
:::

Operational resource notes for cooperative backends:

- **Memory and GPU VRAM:** Because CUDA reserves large virtual address ranges,
  cooperative backends use a high virtual-address ceiling with a sampled
  aggregate RSS watchdog rather than a hard cgroup limit. The watchdog can
  briefly overshoot, and GPU VRAM is not capped by the harness.
- **CPU slots and input protection:** CPU reservations perform admission
  accounting rather than cgroup/affinity pinning, and write-bit removal on input
  copies detects accidental mutations rather than hostile writes.
- **Native agents:** Native CLI agents run with their own host tools outside the
  numerical execution backend.

## Environment defaults for browser hosts

Browser hosts can pre-select defaults via environment variables:
`SIMJECTURE_DEFAULT_EXECUTION_BACKEND` (for example `proot-cooperative`),
`SIMJECTURE_DEFAULT_BACKEND`, `SIMJECTURE_DEFAULT_MODEL`, and
`SIMJECTURE_DEFAULT_CAPABILITIES`. An environment setting overrides automatic
fallback selection and is probed before use.
