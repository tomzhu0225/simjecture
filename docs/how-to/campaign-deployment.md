# Plan and check a campaign deployment

A campaign may need a coordinator, several numerical workers, private solver
builds and tables, prior evidence, and a separately hosted attention service.
A deployment manifest records those requirements in one place. The checker uses
the existing machine registry and produces a preparation report with per-item
results, observed identities, and next actions.

`simjecture deployment` is a preflight checker: it validates hosts, runtimes,
and input checksums and emits a readiness report. Provisioning, file staging,
and study launch remain separate steps.

## Existing preparation tools

First use [machine preparation](ssh-workers.md), [runtime installation](deploy-runtimes.md)
and, when needed, **Machines → Prepare with agent** to provision the actual host.
Avoid modifying runtimes used by active studies; register separately named builds
when testing changes.

The manifest refers to registered machine IDs, so SSH credentials stay in the
registry's private storage. Paths to licensed source, tables and checkpoints can
remain private; the report records their hashes and availability, not contents.
No manifest field accepts arbitrary installation commands or shell hooks.

## Manifest

The following is a template. Replace the placeholder hash with the SHA256 of the
actual hypothesis file and use an existing worker ID and registry directory:

```json
{
  "schema_version": "simjecture-deployment/1",
  "name": "Radiation-energy investigation",
  "machine_registry": "./machines",
  "software": {"simjecture_version": "0.8.0"},
  "workers": [
    {
      "id": "node-a",
      "minimum_free_bytes": 68719476736,
      "capabilities": [{"name": "flash-my-application"}]
    }
  ],
  "files": [
    {
      "id": "hypothesis",
      "path": "hypothesis.txt",
      "sha256": "0000000000000000000000000000000000000000000000000000000000000000",
      "purpose": "hypothesis"
    }
  ],
  "study": {
    "worker": {"backend": "codex", "model": "YOUR_WORKER_MODEL", "reasoning_effort": "high"},
    "director": {"backend": "codex", "model": "YOUR_DIRECTOR_MODEL", "reasoning_effort": "high"},
    "reviewer": {"backend": "codex", "model": "YOUR_REVIEWER_MODEL", "reasoning_effort": "high"},
    "wall_seconds": 172800,
    "report_reserve_seconds": 1800,
    "initial_max_experiment_bytes": 68719476736,
    "initial_max_total_bytes": 274877906944,
    "director_storage_increases": true
  }
}
```

Local paths resolve relative to the manifest, not the shell's current directory.
For a file on a worker, add `"machine": "node-a"` and an absolute worker path.
Files can describe instructions, prior evidence, restarts, materials, source
archives and attention configurations. Mark a large optional archive `"required": false` to record its absence without
blocking the plan. If an optional file is present, it must still be readable and
match its declared SHA256.

To pin more than the package release, set `software.python_source_sha256` to the
coordinator's reviewed source digest. The checker records this digest and always
compares each worker's Python source against the coordinator. It covers the
package's Python modules, including vendor Python, excluding `__pycache__` and
installed `builtin_skills`; it does not cover dependencies, compiled binaries,
or other package assets. Scientific runtimes use their existing capability
identities. Pin an expected `contract_sha256` on each required capability and an
expected `config_sha256` on each worker when those identities should be fixed.
Without a pin, the checker records the observed digest without enforcing a
specific version.

The `study` block records planned launch settings in the report; pass those flags
when launching the study through the CLI or workspace (`deployment check` does
not verify provider credentials or reserve disk space). Director and reviewer
backends follow the launcher's shared route, while their models and reasoning
efforts can differ. Director storage delegation is also enabled at launch.

## Offline plan and current checks

```bash
simjecture deployment plan --manifest deployment.json --output plan.json
simjecture deployment check --manifest deployment.json --output readiness-001.json
```

Both commands print JSON. `plan` validates the manifest and its references without
connecting to machines, reading listed files, creating a registry or creating a
study. `check` performs these operational observations:

1. Compare the coordinator package version and optional Python-source pin.
2. Run the existing registered-worker check, including its small Python launcher
   probe, and inspect configuration, capabilities, matching source and disk space.
3. Stream SHA256 checks of the listed regular files. Data contents are
   not returned. FIFOs and other non-regular files are rejected.
4. If requested, check the already running attention service and its model identity.

Live checks update machine-registry readiness records and health-probe files only.
If a worker is unreachable, its check fails and its file checks are skipped while
other workers still run; the selected execution backend is never downgraded.

Reports have version `simjecture-deployment-report/1`, bind the exact manifest
bytes by SHA256, retain the declared study settings, and distinguish `planned`,
`passed`, `failed` and `skipped` items. Overall `ready` requires every required
check to pass. The exit status is 0 for a valid offline plan or a ready report,
1 for a blocked report, and 2 for invalid command/manifest input. Existing report
paths are never overwritten. Re-run with a new report path after correcting a
missing file or installation; healthy existing installations are not rebuilt.

`--timeout-seconds` controls each worker's additional file/source inspection
(120 seconds by default); large checkpoints may need longer. The reused machine
registry check keeps its configured timeout. Re-run checks after host or input
changes and before launch.

## Optional attention health

List the existing attention configuration as a coordinator file with purpose
`attention_config` and its SHA256, then reference its file ID:

```json
"attention": {"config_file": "attention-settings", "required": true}
```

The optional `simjecture-monitor` client must be installed. The configuration's
socket and token-file paths follow the existing attention contract and remain
absolute. The token value is neither copied into the manifest nor included in the
report. A failed configuration hash prevents contacting the service. With
`required: false`, a service outage is reported but does not block other required
checks; the configuration file itself still needs its declared identity.

Health verifies the resident policy, pinned model identity, and synthetic
confirmation liveness at the configured `poll_seconds` cadence, recording
`maximum_gap_ms`, `confirmations_required`, `budget_horizon_seconds`, and
`covers_study_wall` in the observed check details. For warm-up scoring,
compute-lease checks, and forwarding setup, see the
[attention guide](scientific-attention.md).
