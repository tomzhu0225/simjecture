# Web interface

Running `simjecture web` opens the browser research workspace at `/`, while `/monitor`
opens **Study details · Evidence & review** (passing a study directory opens `/monitor`
directly for that study). For workspace setup, conversations, and tool management, see
the [research workspace guide](research-workspace.md).

Workspace studies display a **Conversation → Study → Evidence & review** breadcrumb to
move cleanly between discussion and recorded evidence; standalone CLI studies show
**Standalone study**. Open **Settings** in the sidebar to change the theme, language,
and **API connection** (local workspaces only). The
[hosted service](../how-to/public-trials.md) shares the same layout with managed models
and compute; signed-in visitors retain projects and uploads while guest sessions are
temporary.

## Interface language

Switch between **English** and **简体中文** at the bottom of the workspace sidebar or in
the experiment monitor's top bar. English is the default, and your choice applies
immediately across all open tabs on the same origin and persists in browser local
storage.

Localization covers interface chrome across both views: headings, navigation, buttons,
forms, dialogs, notifications, status labels, graph legends, tooltips, and the
onboarding tour. User input, conversations, research reports, logs, commands, paths,
and model/tool identifiers remain verbatim. Known built-in tool, benchmark, and usage
descriptions are localized automatically when the server wording matches the catalog.

## Open a recorded study

The browser dashboard is included with the core installation and needs no Node.js build
or model connection:

```bash
uv sync --frozen
uv run simjecture web demos/kepler_energy/record
```

This starts a local server at `http://127.0.0.1:8765/` and opens your default browser.
Pass `--no-open` to print the URL without launching a browser, or `--port 0` to choose
a free local port automatically.

In **Study details · Evidence & review**, each study displays its recorded hypothesis,
evidence requirements, completion policy, experiments, committed repairs, independent
claim and methods reviews, director decisions, usage counters (shown as pending when
not yet reported by the backend), and study ledger. Running commands show live state,
heartbeat I/O, elapsed time, and console logs in a single selectable console pane.

Scientific text across study headings, claims, reviews, notes, and conclusions renders
as sanitized Markdown with local KaTeX-to-MathML math (no CDN required). Common ASCII
math expressions such as `0 < theta_0 <= 2.5 rad` and `T_0 = 2*pi*sqrt(L/g)` are also
formatted cleanly for display without altering the underlying JSON record.

For inspecting archived classic-campaign records (including the legacy five-projection
claim graph and role strip), see the [classic architecture notes](../archive/classic-architecture.md).

## Follow or control a study

Attach the monitor to any study directory:

```bash
uv run simjecture web artifacts/my-campaign
```

The server reads synced study state and verifies the supervisor PID, start time, command
line, and directory before reporting a run as active. Pause, resume, and stop use the
same controls as the CLI: pause stops cleanly at the next action boundary, and stop
sends `SIGINT` (with a bounded `SIGTERM` fallback) to the verified process. Closing the
browser or stopping the web server leaves running studies unaffected.

Use `--read-only` for review or screen sharing with all mutations disabled:

```bash
uv run simjecture web demos/kepler_energy/record --read-only
```

## Advanced hypothesis launch

Open `/monitor` and select **New hypothesis** to launch a standalone study with an
installed native CLI agent directly from the monitor (the child process inherits CLI
credentials from the host environment). To use the built-in API agent, save your
endpoint and key in **Settings → API connection** and launch from a workspace
conversation. Both paths save `study-launch.json` and structured input files rather
than building shell commands from hypothesis text. See the
[migration guide](../how-to/minimal-migration.md) if upgrading an older study.

## Local security boundary

`simjecture web` is a loopback-only local operator tool (for multi-user deployments,
see [server mode](../how-to/public-trials.md)):

- refuses non-loopback bind addresses;
- requires a per-process control token and same-origin JSON requests for mutations;
- disables cross-origin (CORS) access;
- restricts artifact serving to the selected run directory and blocks symbolic links;
- applies a strict content-security policy blocking external scripts and frames.

Use SSH port forwarding or the headless CLI for remote hosts rather than proxying the
local web server onto a network.

## Headless clients

`simjecture status` and `simjecture watch` read the same durable study state as the
browser and work over SSH without a GUI. See
[Run a headless study](../how-to/headless-studies.md).
