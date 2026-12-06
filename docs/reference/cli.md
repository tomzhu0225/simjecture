# Command-line reference

The primary command is `simjecture`; `conjecture-solver` and `acs` are compatibility
aliases. The distribution is named `simjecture` while the Python import package remains
`conjecture_solver`.

```bash
uv run simjecture --help
```

## Principal command families

- `web`: launch the local research workspace and experiment monitor
- `study`: start, monitor, extend, or configure an autonomous research study
- `steer`: send steering guidance to a running study
- `status`: show a read-only status snapshot of a study directory
- `watch`: follow study events until completion or pause (Ctrl-C stops only the viewer)
- `pause`: request a clean pause at the next action boundary (never sends `SIGSTOP`)
- `resume`: continue a paused or incomplete study using its saved launch configuration
- `install`: idempotently install or verify a runtime profile
- `doctor`: inspect core and optional capability health (supports JSON output)
- `machines`: configure, prepare, and inspect local or SSH execution workers ([SSH guide](../how-to/ssh-workers.md))
- `deployment`: plan or validate a versioned campaign deployment ([deployment manifest](../how-to/campaign-deployment.md))
- `knowledge`: connect, index, and search local research folders
- `workspace`, `project`, `conversation`: manage local workspaces, projects, and conversations (JSON output for scripts and external agents)
- `windows`, `cst`: run and inspect Windows application adapters and CST Studio Suite jobs from WSL
- `attention`: inspect or configure optional Conjecture 1 scientific-attention tooling ([scientific attention](../how-to/scientific-attention.md))
- `serve`: operate a quota-controlled hosted workspace (`pip install 'simjecture[public]'`; see [server mode](../how-to/public-trials.md))
- `llm-benchmark`: prepare, grade, run, and publish recorded-diagnostic coding benchmarks
- `benchmark`: run deterministic planted scientific benchmarks
- `corrective-audit`: append a hash-chained post-run review record
- `package verify`: independently verify a discovery package
- `schemas`: export or check public JSON Schemas

Use `simjecture <command> --help` for the authoritative option list. For background on
removed legacy workflows (`classic`, `dsh`, `structured`, `frontier`), see the
[migration guide](../how-to/minimal-migration.md).

## Autonomous studies

For complete headless setup and automation recipes, see
[Run a headless study](../how-to/headless-studies.md). Prefer `--hypothesis-file` and
`--instructions-file` over long shell arguments so exact inputs are reviewable before
launch.

```bash
simjecture study --campaign DIR --hypothesis-file H --instructions-file I
```

`simjecture-supervise` and `simjecture-research` are equivalent launcher entrypoints.

| Option / Subcommand | Purpose |
|---|---|
| `--backend` | Selects `codex-glm`, `codex`, `grok`, `agy`, or `builtin` (non-GLM backends require `--model`; `builtin` uses `--provider-config` and requires the `workspace` extra) |
| `--wall-seconds`, `--turn-seconds` | Sets total study wall budget (default `3600` s) and native turn watchdog (default `600` s) |
| `--report-reserve-seconds` | Reserves final reporting time within the wall budget |
| `--max-experiment-bytes`, `--max-total-bytes` | Sets initial per-experiment and aggregate logical storage caps (independent of host free disk space) |
| `--machine-registry DIR --machine ID` | Selects one or more local/SSH execution workers (repeatable; defaults to local execution) |
| `--director` / `--no-director` | Enables (default) or disables strategy oversight; `--judge-model`, `--director-model`, and `--judge-reasoning-effort` configure oversight and review models |
| `--swarm` / `--no-swarm` | Enables (default) or disables autonomous swarm workers for the new study (disabled on hosted workspaces; pre-swarm studies keep swarms disabled on resume) |
| `--max-swarm-workers N` | Optional launch cap (`>= 1`) on concurrent autonomous swarm workers (omitted = uncapped; rejected with `--no-swarm`) |
| `--continue-from DIR` | Starts a linked follow-up phase with a fresh budget and selected context ([continuation and steering](../how-to/continuation-steering.md)) |
| `study budget --campaign DIR` | Reads the authoritative study clock and extension history |
| `study extend --campaign DIR --hours H --request-key KEY` | Grants additional wall time live without restarting ([live budget extensions](../how-to/extend-study.md)) |
| `study limits --campaign DIR [--limits-file FILE --reason TEXT]` | Inspects or updates runtime operating settings such as `worker_action_limit`, `worker_checkpoint_seconds`, `review_seconds`, `helper_workers`, `swarm_workers`, and `swarm_worker_timeout_seconds` ([operating settings](../how-to/operating-limits.md)) |
| `study swarm-stop --campaign DIR [--swarm-id ID] [--worker-id ID] [--reason TEXT]` | Stops a specific autonomous swarm worker, a named swarm, or all active swarms in a running study |

### Execution and resume behavior

- **Built-in API backend:** uses `smolagents` and omits `max_tokens` unless configured
  in the private provider profile. Worker action limits default to unbounded (`null`);
  setting an explicit `worker_action_limit` checkpoints a turn cleanly when reached.
  Each worker turn receives the preceding turn's tool calls/results plus the current
  evidence brief, while independent reviewers run in separate contexts.
- **Resume:** re-running with the same campaign directory preserves the saved launch
  contract, initial storage allowances, report reserve, director policy, swarm policy,
  and absolute deadline. Pre-swarm studies without a saved swarm policy resume with
  swarms disabled. Attempting to change initial allowances or report reserve on resume
  is rejected.
- **Credentials:** keep provider keys out of committed files and shared study records.
  See [autonomous swarm workers](../how-to/minimal-oversight.md#autonomous-swarm-workers),
  [stop and replan](../how-to/minimal-oversight.md#research-director-stop-and-replan),
  and [Web interface](../getting-started/web-interface.md).
