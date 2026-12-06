# Scientific attention coprocessor

This optional package connects Simjecture to an external scientific attention
model service. It provides the versioned observation/action contract, input
compiler, admission gate, authenticated client, and optional GPU scorer. The
base install is CPU-only (no Torch or GPU dependencies required).

[Conjecture 1 v0.1](https://huggingface.co/tomzhu0225/Conjecture-1-4B/tree/v0.1)
is an experimental LoRA adapter for the pinned Intern-Decision-4B base model
supporting shadow logging and optional director alerts. Option scores are
relative rankings rather than calibrated probabilities.

Install the client from a Simjecture checkout:

```bash
uv pip install --python .venv/bin/python -e packages/simjecture-monitor
simjecture attention status
simjecture attention example-config --output /absolute/path/attention.json
```

Edit the configuration with the absolute Unix-socket path and private token-file
path of your external model service. The default mode is `shadow`.
`simjecture attention check --config /absolute/path/attention.json` verifies
service readiness and pinned base/adapter identities. To enable monitoring for a
new study, pass `--attention-config /absolute/path/attention.json` to
`simjecture study`. Configuration and request/alert budgets persist across
resumes; `mode: alerts` notifies the director when a detected issue persists.

The observer runs asynchronously with at most one in-flight request. `shadow`
mode logs proposals without dispatching. `alerts` mode verifies state freshness,
input binding, visible citations, persistence, incident deduplication, cooldown,
and alert budget before notifying the host. Reservations are recorded before
dispatch so interruptions do not repeat uncertain actions, and service errors
fall back cleanly to standard supervision and review.

The confirmation gap scales with the configured polling cadence: 60-second
polling allows a 75-second gap between confirming observations, while default
5-second polling uses a 10-second gap. Response freshness is 15 seconds, and
effective profiles are recorded alongside decisions.

The study adapter reads public workflow metadata and worker events and proposes
attention actions to the host. Domain-specific measurements require a typed
observation producer. Worker-help and director requests route to the director;
repair-judge and retrieval proposals are logged when unsupported by the host.

For GPU serving, install the `[model]` extra together with
`flash-linear-attention==0.6.0` and `fla-core==0.6.0`; see the
[setup guide](https://drawingsword.com/simjecture/how-to/scientific-attention.html).

Run CPU-only contract and client tests with:

```bash
PYTHONPATH=src:packages/simjecture-monitor/src pytest packages/simjecture-monitor/tests tests/test_research_attention.py
```


## SFT and policy-gradient training

The package provides `simjecture-attention-train` (or
`python -m simjecture_monitor.training`) and `simjecture-attention-evaluate`.
Install the `[model]` extra on your GPU host to run training or evaluation.

Validate a dataset without importing Torch or loading model weights:

```bash
simjecture-attention-train --mode sft --base /models/pinned-base \
  --data /data/train.jsonl --output /outputs/new-adapter --validate-only
```

Preflight verifies row identities, target labels, and declared splits; RL
preflight also validates return receipts, behavior-policy weights, and
comparison eligibility. Token lengths and model compatibility are checked by the
tokenizer when training starts.

- **SFT:** omit `--validate-only` and configure training hyperparameters on the
  GPU host.
- **Policy-gradient RL:** pass `--mode policy-gradient` and
  `--advantage-baseline workflow-wait` (or `measured-wait` for the
  checkpoint-continuation protocol) over a training-only cohort of executed
  episodes with verified return receipts and waiting controls. Rows from
  commissioning, dev, or test splits and records with altered or missing
  receipts are rejected. Reward components (verified quality, elapsed time,
  native starts, and feedback) are logged separately.

`simjecture-attention-evaluate` evaluates a decision model on a labeled
scientific-state dataset and reports predictions, model identities, route
accuracy, and structural citation validity.

## Specifications

- [Scientific attention interface 0.1 draft](specs/scientific-attention-0.1-draft/README.md)
- [Scientific attention interface 0.2 draft](specs/scientific-attention-0.2-draft/README.md)
- [Constrained decoding profile (0.2 draft)](specs/scientific-attention-0.2-draft/DECODING.md)
