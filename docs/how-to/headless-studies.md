# Run a headless study

Use this workflow for terminal sessions, scripts or browserless hosts. For an
interactive first investigation, start with the
[research workspace](../getting-started/research-workspace.md).

## Prerequisites

Use Linux or WSL, Python 3.11+ and [uv](https://docs.astral.sh/uv/). Install and
authenticate a supported native CLI separately (`codex-glm`, `codex`, `grok`, or
`agy`) and choose a model configured for that CLI. Keep credentials in the agent's
own credential store, outside study directories and source control.

Install Bubblewrap using your distribution's package manager (for example,
`sudo apt install bubblewrap` on Debian/Ubuntu). Then install the package
and check whether this host permits the required namespaces:

```bash
uv tool install simjecture
simjecture doctor --execution-backend bubblewrap
```

For other versions and source checkouts, see
[installation](../getting-started/installation.md). Bubblewrap is the default
numerical execution backend. If namespaces are unavailable, follow the
[restricted-host guide](restricted-containers.md) before selecting
`--execution-backend proot-cooperative` on a dedicated non-root account. PRoot is
not an OS security sandbox, and Simjecture never falls back to it automatically.
Native agents run with their own host tools outside the numerical sandbox.

## Prepare and launch

Write a falsifiable hypothesis in `hypothesis.txt`. In `instructions.md`, specify
physical scope, available instruments, resource limits and the evidence needed to
accept or reject it. Review both files before launch: the operator's question and
scope are frozen for the study.

Replace `BACKEND_NAME` and `MODEL_ID` with your installed backend and configured
model from the choices above, then choose a new campaign directory and budget:

```bash
BACKEND=BACKEND_NAME
MODEL=MODEL_ID
simjecture study --campaign ./runs/my-study \
  --hypothesis-file hypothesis.txt --instructions-file instructions.md \
  --backend "$BACKEND" --model "$MODEL" --wall-seconds 3600
```

The launch prints activity, backend/model, remaining time, and experiment/review
counts. Redirected output uses periodic plain status lines; `--quiet` suppresses
progress.

The director and independent reviewers use the worker's backend by default. To
use a different backend for these roles, set `--judge-backend` and
`--judge-model`; `--judge-executable` selects its CLI or wrapper. For example,
an API worker can use an independently authenticated Codex reviewer:

```bash
simjecture study --campaign ./runs/api-worker-native-review \
  --hypothesis-file hypothesis.txt --instructions-file instructions.md \
  --backend builtin --provider-config /private/worker-provider.json \
  --model WORKER_MODEL --judge-backend codex --judge-model REVIEW_MODEL \
  --judge-reasoning-effort high --wall-seconds 3600
```

Install the `workspace` extra for the built-in API agent. A built-in reviewer
can use its own `--judge-provider-config`, or inherit the worker's provider
configuration when both use the built-in backend. API reviewer files must describe
an API connection; select a native CLI with `--judge-backend`.

The built-in agent calls the configured API directly through smolagents and leaves
output tokens to the provider default unless you set a positive integer `max_tokens`
in the provider JSON. Native reviewers inherit the worker's CLI wrapper when sharing
its backend, or use their own CLI and login when using a different backend. Role
settings are saved with the study and reused on resume (including browser resumes),
and director/review calls always run in separate contexts.

In the workspace, open **Execution settings** on a study proposal to choose the
**Reviewer and director agent**, model, and reasoning effort. API reviewers use
endpoints configured in **Settings**; role selections apply to new studies and stay
fixed once launched. The hosted demo uses host-managed agents.

![Separate reviewer agent in the study settings](../_static/guides/review-backend-desktop.png)

An operator can [extend an active study](extend-study.md) without relaunching it:
`simjecture study extend --campaign ./runs/my-study --hours 12`.
Use `simjecture study budget --campaign ./runs/my-study` for its current clock.

New studies expose all available installed tools by default. The agent
selects the tool for each experiment. Use `--capabilities DIR` for a restricted
tool directory or `--capabilities none` for Python only. Resume uses the existing
frozen registry and does not rediscover installations. See
[combining tools](multi-tool-studies.md) for qualification and handoffs.

Agent, numerical execution, and oversight are configured independently:

- `--backend` and `--model`: choose the native agent and model (or `--backend builtin --provider-config FILE` for the built-in API agent)
- `--execution-backend`: choose how recorded numerical experiments execute
- `--director` (default): enables periodic strategy reviews and stopping unproductive
  experiments (`--no-director` disables it for the new study)

The CLI defaults to `--completion-policy repair`: an independently supported root,
or an accepted falsification followed by a supported repair, completes the study.
Choose `--completion-policy answer` to also complete on an accepted root
falsification, matching the workspace default. See the
[research service API](research-service.md) for the full contract, the
[command reference](../reference/cli.md) for all flags, and
[migration](minimal-migration.md) for removed legacy workflows.

## Inspect, pause and resume

Inspect the same campaign from another terminal or the local browser:

```bash
simjecture status ./runs/my-study
simjecture watch ./runs/my-study
simjecture web ./runs/my-study
simjecture pause ./runs/my-study
simjecture resume ./runs/my-study
```

`status` is a snapshot; `watch` follows progress, and Ctrl-C stops only the viewer.

For a foreground restart, repeat the original `study` command with the same
campaign path and launch options. The recorded mode, completion policy and original
wall deadline stay fixed. Pause stops the agent at its supervisor boundary; recorded
jobs may still finish within their existing bounds. Provider retry time and pauses
count against the wall deadline. Transient disconnects retry with backoff, while
authentication, permission and exhausted-quota errors pause for attention.

If the agent exits without a reviewed conclusion, the study stays open until you
resume, continue, or stop it. To continue beyond the original budget, prepare a
linked phase with a new budget and selected prior files using
[continuation and steering](continuation-steering.md).

## Start from a working instrument

For expensive solver setup, provide a guided commissioning package: exact working
source and command, an output reader, observable, validation checks, runtime, and
known limitations. Reproduce that anchor in a separate readiness run before
hypothesis testing.

```bash
simjecture study --campaign ./runs/guided-study \
  --hypothesis-file hypothesis.txt --instructions-file instructions.md \
  --guided-commission /path/to/guided_commission.json \
  --capabilities /path/to/installed-capabilities \
  --backend "$BACKEND" --model "$MODEL" --wall-seconds 3600
```

Follow [guided commissioning](guided-commissioning.md) for the package format and
readiness budget, [runtime deployment](deploy-runtimes.md) for optional instruments,
and [SSH workers](ssh-workers.md) for multi-machine numerical execution.
