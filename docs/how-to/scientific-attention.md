# Optional scientific attention with Conjecture 1

Conjecture 1 is an experimental scientific attention coprocessor that proposes
when a research worker or diagnostic stream may need attention. It appears under
**Research tools → Workflow assistance** as an opt-in tool—studies leave it
disabled unless you supply an attention config.

Start in `shadow` mode to inspect proposals on your workloads before enabling
director alerts.

## Connect the lightweight client

From a checkout containing the optional package:

```bash
uv pip install --python .venv/bin/python -e packages/simjecture-monitor
.venv/bin/simjecture attention status
.venv/bin/simjecture attention example-config --output /absolute/path/attention.json
```

Edit `socket` and `auth_token_file` to absolute paths for a separately managed
model service. The token is read when calling the service and is never included
in observation logs. A Unix socket can be forwarded from an authorized remote
GPU host.

The generated configuration pins the published adapter SHA-256 and base-config
SHA-256, policy `conjecture1`, and the v0.1 independent decoder. It defaults to
`shadow`, a 5-second cadence, one in-flight request, a 10-second client timeout,
720 requests, and one automatic attention attempt per study. Verify service
connectivity and model identity with:

```bash
.venv/bin/simjecture attention check --config /absolute/path/attention.json
```

## Opt in for a study

Add this option to the [headless study command](headless-studies.md):

```text
--attention-config /absolute/path/attention.json
```

Shadow mode records proposals and admission results under the study's
`attention/` directory without waking the director. To enable director alerts,
start a new study with `"mode": "alerts"` and an enabled director (enabled by
default). Attention configs are immutable on resume, and request counts, attempt
reservations, and cooldowns persist across restarts.

Persistence requires at least two distinct, fresh observations supporting the
same proposal. Confirmation gaps follow `poll_seconds` plus up to 15 seconds of
scheduling slack (minimum 10 seconds), and individual responses must be fresher
than 15 seconds. `state.json` records the effective admission profile along with
`admission_reasons` and `host_dispositions` funnel counters.

The host validates freshness, evidence binding, persistence, active help state,
incident deduplication, and the configured attempt budget. An admitted proposal
can request the director, which decides whether to advise, launch helper workers,
or continue. The coprocessor never interrupts the worker directly, modifies study
rules, stops a solver, or approves claims. Repair-judge and knowledge-support
proposals are logged as currently unsupported host actions.

The study adapter reads public worker messages, tool results, progress records,
and experiment metadata (excluding private reasoning and raw numerical arrays).
Experiment timing tracks both process heartbeats and when observed values last
changed, leaving unavailable timing as unknown. Incidents bind to stable host
records so replayed excerpts on restart do not trigger duplicate attempts.

`state.json` records budgets and dispatch attempts, and each `decision-*.json`
stores the submitted observation, model output, host state, admission result,
and dispatch outcome. Failed or late predictions are logged as failures, and
uncertain dispatches on crash keep their reservation instead of replaying. Worker
help, fallback scheduling, scientific review, and deadlines stay under host control.

## Run the model service on a GPU host

Use a separate Python 3.12 virtual environment on your GPU inference host
(tested on A100 GPUs; keep model dependencies out of the main Simjecture client
environment).

```bash
python3.12 -m venv .attention-model-env
. .attention-model-env/bin/activate
python -m pip install './packages/simjecture-monitor[model]' \
  'flash-linear-attention==0.6.0' 'fla-core==0.6.0'
python - <<'PY'
from huggingface_hub import snapshot_download
snapshot_download('internlm/Intern-Decision-4B',
    revision='38c9dafbbef52dd04bae943c0c6ac918419adfd5',
    local_dir='models/intern-decision-4b', token=False)
snapshot_download('tomzhu0225/Conjecture-1-4B', revision='v0.1',
    local_dir='models/conjecture-1', token=False)
PY
umask 077
mkdir -p attention-runtime
python - <<'PY'
from pathlib import Path
import secrets
with Path('attention-runtime/token').open('x') as stream:
    stream.write(secrets.token_hex(32))
PY
python -m simjecture_monitor.multiadapter_server \
  --checkpoint models/intern-decision-4b \
  --adapter conjecture1=models/conjecture-1 \
  --socket attention-runtime/model.sock --status attention-runtime/status.json \
  --auth-token-file attention-runtime/token --maximum-tokens 8192 \
  --temperature 1 --decision-distribution independent/v1 \
  --wall-seconds 3600 --idle-seconds 900
```

The immutable model tag resolves to commit
`90c57d47e26c012811c51312698ee41475b1baab`. The service accepts only typed public
observations and returns attention proposals. It executes no tools or repairs.
Manage allocation/release and any authorized SSH forwarding separately.

For instrument integration, score an already assembled observation without any
host action:

```bash
simjecture attention score --config /absolute/path/attention.json \
  --observation observation.json --output new-decision.json
```

The observation format is `scientific-attention/0.2-draft` (versioned
independently from model release `v0.1`). See the
[model card](https://huggingface.co/tomzhu0225/Conjecture-1-4B/tree/v0.1) for
training provenance and runtime details.

## Offline training and evaluation tools

`packages/simjecture-monitor` also ships offline tools for developing and
evaluating custom attention adapters without touching live studies:

- `simjecture-attention-train`: supervised LoRA (`--mode sft`) or policy-gradient
  (`--mode policy-gradient`) training from recorded return datasets. Pass
  `--validate-only` for a fast CPU-only dataset preflight before allocating GPU time.
- `simjecture-attention-evaluate`: frozen decision evaluation with prediction and
  model-identity records.
- `python -m simjecture_monitor.adapter_export`: portable adapter export with
  verified input hashes.

Version new adapters separately without overwriting the `v0.1` release. See
`packages/simjecture-monitor/README.md` for training flags, RL baseline options,
and evaluation schemas.
