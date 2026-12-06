# Default limits and their purpose

Simjecture uses explicit budgets for wall time, storage, and compute while avoiding
arbitrary caps that cut off long reasoning or large diagnostics. For changing active
study settings at runtime, see [operating settings](../how-to/operating-limits.md) and
[live budget extensions](../how-to/extend-study.md).

## Study execution and operating settings

New studies impose no default token cap, experiment-count cap, swarm-worker cap, or
hypothesis-tree depth limit. Wall time, storage allowances, and worker capacity govern
total resource use.

| Setting | Default | Scope and control |
|---|---|---|
| Campaign wall budget (`--wall-seconds`) | `3600` s (CLI) | Operator launch setting; extendable live with `simjecture study extend` |
| Turn / inactivity watchdog (`--turn-seconds`) | `600` s (CLI, `<= wall-seconds`) | Operator launch setting for native session watchdogs |
| Protected report reserve (`--report-reserve-seconds`) | `min(wall/2, 600, max(120, wall/4))` s | Reserves time for final reporting and review before the deadline |
| `worker_action_limit` | `null` (no per-turn cap) | Runtime operating setting (`--limits-file` / **Run settings**); stops a built-in API turn after N actions when set |
| `worker_checkpoint_seconds` | `null` (no periodic slice) | Runtime operating setting; applies an explicit per-turn timeout when set |
| `review_seconds` | `null` (uses turn allowance; 600 s CLI default) | Runtime operating setting for director and independent review calls |
| `helper_workers` | `null` (default `2` concurrent) | Runtime operating setting (`0` pauses helpers; any `N >= 1` sets a cap with no built-in upper bound) |
| Autonomous swarm mode (`--swarm` / `--no-swarm`) | Enabled (`true`) for local studies | Disabled in hosted `public/` workspaces, `micro_study`, and pre-swarm studies on resume |
| `swarm_workers` (`--max-swarm-workers`) | `null` (uncapped) | Optional launch cap (`>= 1`); runtime operating setting accepts `null` (uncapped/launch cap), `0` (halt new spawns), or any `N >= 1` within the launch cap |
| `swarm_worker_timeout_seconds` | `600` s (max `7200` s, clamped to `compute_deadline`) | Per-worker swarm timeout; new spawns require at least `30` s before the compute cutoff, with a `120` s soft drain notice |
| Director unchanged-state interval | `900` s | Supervisor policy between unchanged-state director checks (active swarms keep the 5-minute cadence) |
| SDK transport retries | `1` retry | Outer supervisor handles transient and 429 rate-limit jittered backoff with study-scoped cooldown up to the deadline |

## Model providers and review packets

| Area | Default behavior | Control |
|---|---|---|
| Output token cap (`max_tokens`) | Omitted in both built-in API and hosted adapters | Set `max_tokens` (or role-specific caps in hosted profiles) in provider config; provider limits apply otherwise |
| Interactive / hosted API watchdog | `600` s per request | Configurable via `request_timeout_seconds` in private API profiles |
| Review retries | `2` attempts, preserving reasoning mode | Incomplete or truncated responses are never treated as approval |
| Large source & evidence files | Full files retained in content-addressed `review_objects/` | Reviewers receive an index and read full content via paged `read_review_asset` (API) or native read-only file tools |

## Experiment storage, compute, and logs

| Resource | Default | Scope and control |
|---|---|---|
| Per-experiment storage (`--max-experiment-bytes`) | `4 GiB` (also the per-file limit) | Logical allowance covering staged inputs and outputs; director increases require explicit delegation |
| Total study storage (`--max-total-bytes`) | `max(8, 4 × sum(worker.max_jobs)) GiB` (`8 GiB` local) | Logical aggregate cap across concurrent experiments (`swarms/` and `swarm_results/` counted in study storage) |
| Default experiment reservation | `1` CPU, `1,024 MiB` RAM, `0` GPUs | Per-job request recorded by `Lab.run`; local frozen executor defaults to `4 GiB` RAM |
| Local compute slot serialization | Kernel `flock` per detected GPU / CPU slot | Serializes concurrent local non-pooled `lab.run` jobs across GPUs (`CUDA_VISIBLE_DEVICES`) and CPU slots (`SIMJECTURE_LOCAL_MAX_COMPUTE_SLOTS`) |
| Experiment timeout | `600` s (clipped to compute deadline) | Per-experiment caller setting (remote worker schema accepts up to 7 days) |
| Manual worker capacity | `2` CPUs, `4,096 MiB` RAM, `2` concurrent jobs | Override in machine configuration or via automatic worker provisioning |
| Console logs | Automatically rotated and compressed | Complete logs retained in **Complete console logs** without a 64 MiB failure ceiling |
| Local artifact downloads | Streamed (no 64 MiB transfer ceiling) | Inline figure previews retain browser size guards |

## Local workspace and knowledge library

| Feature | Default limit | Notes |
|---|---|---|
| Knowledge folder index | `20,000` eligible files per source | Excludes hidden dirs, build caches, checkpoints, and `output.log` by default |
| Knowledge file size | `2 MiB` (text/code), `64 MiB` (PDF/PPTX/DOCX) | Indexed locally in SQLite without an external embedding service |
| Inline image transport | `4 MiB` encoded, `16M` pixels (PNG/JPEG/WebP) | Transport safeguard for model vision inputs |
| Continuation inheritance | Up to `128` files (`1 MiB` each, `16 MiB` total) | Context handoff only; stage large checkpoints as separate assets |
| Interactive swarm workers | Uncapped (`members >= 1`, `max_concurrent: null`) | Optional `max_concurrent` (`>= 1`) caps live parallel workers per swarm |

For hosted multi-user deployments (`simjecture serve`), operator-configured visitor
quotas and broker limits are documented in [server mode](../how-to/public-trials.md).
