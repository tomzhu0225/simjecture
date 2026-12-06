# Move to the minimal research workflow

Starting with 0.6.3, **minimal is the only supported autonomous study
workflow**. Classical/MVP, DSH, structured and frontier launch routes are removed.
This is a breaking change; it does not convert existing scientific records.

## Start or continue a minimal study

In the workspace, choose a native CLI agent or a configured built-in API agent,
open a conversation and prepare a study. The advanced browser and terminal forms
also launch minimal studies. The mode selector and legacy resource fields are gone.
Native agent backends, the built-in API backend, execution workers, tools, methods
review, research director, and answer/repair completion policies remain available.

For a headless launch:

```bash
simjecture study --campaign ./runs/new-study \
  --hypothesis-file hypothesis.txt --instructions-file instructions.md \
  --backend codex-glm --model glm-5.3 --wall-seconds 3600
```

Use your own configured backend and model. For API access, use `--backend builtin
--model MODEL --provider-config /private/provider.json` with the `workspace` extra.
See [headless studies](headless-studies.md) and [workspace setup](../getting-started/research-workspace.md).
The workspace's built-in API agent does not require DSH or Node.js.

Existing **minimal** studies retain their saved contracts and deadlines. Continue
using `simjecture resume PATH`, or repeat the original `study` command.

The simplified advanced launch form:

![Minimal study launch form](../_static/minimal-launch/desktop.png)

[View the narrow browser layout](../_static/minimal-launch/mobile.png).

## Commands and installations that changed

| Previous interface | Current interface |
| --- | --- |
| `simjecture mvp` | `simjecture study` with a new study directory |
| `study --mode structured` or `--mode frontier` | Minimal only; omit `--mode` or use `--mode minimal` |
| Browser/TUI legacy mode, DSH or legacy API backend | Minimal study with a native agent, or the workspace built-in API agent |
| `web --engine dsh`, `dsh-run`, `dsh-profile` | Removed; use `simjecture web` |
| `simjecture tui` / `simjecture[tui]` | Removed; use `simjecture web` for the interactive workspace or `simjecture status` / `watch` for headless terminals |
| `pip install 'simjecture[dsh]'` | DSH extra removed; use `workspace` for the workspace, `knowledge` for the knowledge CLI/MCP, or `mcp` for the independent low-level MCP bridge |
| Launch archive `setup.sh --with-dsh` | Superseded by the workspace release installer (`install.sh` / `scripts/install-workspace.sh`); no DSH bundle is shipped |

The MCP bridge, knowledge library, and low-level scientific kernel APIs remain
available for record verification and developer integrations.
Deterministic benchmarks, schema checks and recorded-demo verification also remain.

## Preserve older work

Finish or pause an older workflow **before upgrading**. Keep a backup and the
exact Simjecture version, runtime configuration and dependencies used to run it.
The new release rejects launch/resume requests for removed modes with migration
guidance; it never rewrites a classical or DSH record as minimal.

Use `simjecture status PATH`, `simjecture watch PATH`, or `simjecture web PATH --read-only`
to inspect saved records. Historical claims, artifacts, DSH activity and
usage remain visible. Resume an older workflow only in its original environment.

To continue an older question under the current workflow, create a **new**
study directory and pass selected notes or files as reference context (or import
them through the knowledge library). Legacy contracts, budgets, agent sessions,
and scientific conclusions are not automatically converted.
