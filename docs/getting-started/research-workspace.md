# Research workspace

The workspace starts with a conversation. Bring a scientific question, a paper,
simulation outputs, or a script. Work interactively with an agent, then launch an
autonomous study once the question and evidence requirements are clear.

## Start the browser

For a fresh Linux or WSL installation, use the [one-command installer](installation.md).
From an existing Linux source checkout:

```bash
./scripts/launch-workspace.sh
```

Or run the commands directly:

```bash
uv sync --frozen --extra workspace
uv run --extra workspace simjecture web
```

The server binds to localhost, and files and simulations run on the machine serving the
page. Closing the browser or web server leaves active agent turns, installations, and
autonomous studies running in the background; stop them from their project controls
before shutting down the host.

## Choose an agent in your conversation

Use the **Agent**, **Model**, and **Reasoning effort** selectors on Overview or inside
a conversation:

- **Compatible API:** add a base URL and API key in **Settings → API connection**, then
  choose a model from the endpoint's catalog (or pick **Other model** and enter the
  exact ID). Local compatible model servers work the same way.
- **Installed CLI:** the workspace detects `codex`, `codex-glm`, `grok`, and `agy` on
  the server's `PATH`. Select the CLI and model directly using its existing login
  (`agy` reads its list from `agy models`).

Each conversation remembers its agent and model independently; changing the selector
applies to subsequent messages and new studies without interrupting in-flight turns or
running studies. Select **Reasoning effort** separately from the model ID (or leave
**Default** for providers that do not expose effort controls).

API keys are stored in mode-0600 files under `artifacts/.workspace/` outside project
folders and are never returned by the settings API. Each autonomous API study freezes
its own connection snapshot so later changes to your default connection do not affect
running studies. Keep keys out of chat messages.

## Allow browser or desktop control

In a local conversation, ask the agent to do something specific, such as
“Open the results page in a new tab and read the plot labels.” Leave the
**Settings → Computer use** switches off to review requests in each chat.
Browser and desktop permissions are separate. Hosted workspaces disable both,
and read-only sessions cannot grant access.

![Browser approval with a choice of scope and a link to connect tabs](../_static/guides/computer-use-browser.png)

- **Allow for this chat** lets the waiting action continue. The grant stays with
  the conversation across reloads. Use **Revoke browser access** or **Revoke
  desktop access** above the message box to end it.
- **Allow always** grants that capability across the workspace. A chat where
  you chose **Deny** remains blocked. Turn off the corresponding switch in
  Settings to revoke existing grants and ask again in each conversation.
- **Deny** blocks that capability in this chat. With the workspace switch off,
  select **Ask again** to let the agent request access the next time it needs it.

![Workspace switches for browser and experimental desktop control](../_static/guides/computer-use-settings.png)

### Use an existing signed-in browser tab

1. In **Settings → Computer use**, check the browser name under **Always allow
   browser control**. You can leave this switch off. If you see **Connect tabs
   with Playwright**, install the Playwright Extension in the Edge or Chrome
   profile where you are signed in. Refresh the workspace. Playwright also needs
   Node.js and the Simjecture workspace dependencies.
2. Ask the agent to “List my Playwright tabs and tell me the title of the tab I
   select.” Choose **Allow for this chat** when Simjecture asks.
3. In the extension's connection prompt, **select the existing tab before
   clicking Allow**. An empty selection opens a blank tab in that profile.
   Review the extension's warning first. Access can include other tabs and
   signed-in accounts.

![Playwright approval for an existing Edge tab](../_static/guides/computer-use-playwright.png)

The first approved call uses Playwright. If the connection fails, check that
the extension is enabled in the indicated profile. Check whether the action
already happened before retrying. Without an installed extension, the built-in
controller can open a separate profile. A configured debugging endpoint or
headless browser setting takes precedence over automatic extension detection.

### Control the Windows desktop (experimental)

Windows or WSL2 with Windows interop is required.
Approval can install `windows-mcp` on the Windows host and lets the agent see the
screen, click and type. Close private windows first. Move the mouse or press a
key to take back control. [See the desktop prompt on a narrow screen](../_static/guides/computer-use-desktop-narrow.png).

If a prompt expires, ask the agent to retry. When an element changes or a page
reloads, take a fresh snapshot before acting on it.

## Your first study

1. On Overview, choose an example prompt or type your own question, select your agent
   and model, and press **Enter** (**Shift+Enter** inserts a new line). Simjecture
   creates a named folder automatically.
2. Open **Autonomous study** and choose **Grill me** for focused clarifying questions,
   or **Draft from this conversation** to generate a study brief from existing context.
   Automatic drafts default to a one-hour budget and the **When the question is
   answered** policy unless you specify otherwise.
3. Review the proposed brief (expand **Review or edit the study details** to adjust
   parameters manually) and press **Start research**.
4. Track active runs in the project view or experiment monitor, then inspect results,
   evidence ledgers, and figures from the study card. When the report finishes, the
   interactive agent posts a summary directly in the conversation (older studies offer
   **Explain in conversation**).
5. Use **Prepare another study** to start a follow-up in the same conversation while
   preserving prior briefs, reports, and files.

Two completion policies govern when a study finishes:

- **When the question is answered:** completes once independent review accepts support
  for, or falsification of, the original claim.
- **When the claim holds, or a fixed version does:** continues through the repair loop
  to commit and validate a replacement hypothesis after a falsification.

Interactive mode returns after each task, whereas autonomous studies run in the
background with recorded provenance, independent review, and pause/resume/stop
controls. Paused studies retain their original deadline.

## Move between conversation, study, and evidence

The **Conversation → Study → Evidence & review** breadcrumb keeps the active study in
the URL across reloads and view switches. Open **Evidence & review** to inspect the
claim history, experiment console, independent reviews, artifacts, and advanced
controls, or click **Back to this conversation** to return.

In the right-hand inspector:

- **Simulations** lists managed runs with separate **Run outputs** and collapsed
  **Copied inputs** sections (modified inputs are tracked by hash and shown with run
  outputs).
- **Commands** shows agent shell commands run in the conversation's shared `files/`
  folder.
- **Swarm** launches and monitors interactive multi-agent swarms (**Agents** and
  **Board** views) and imports worker deliverables into conversation files.
- **Files** gives direct access to uploads, reports, figures, and shared artifacts.

Continuing a study from its detailed view prepares a linked follow-up phase in the
owning conversation (or creates one for standalone CLI studies) once you submit the
continuation dialog.

## Multi-agent swarms

Both interactive conversations and autonomous studies support parallel multi-agent
swarms with no built-in cap on worker count or concurrency.

- **Interactive swarms:** enable **Swarm** mode in the conversation agent picker, or
  open **Swarm → Custom…** in the right-hand inspector to define a custom roster and
  `depends_on` stages. Leave **Max concurrent workers** blank (**Uncapped**) to run
  all ready workers concurrently, or enter a positive integer cap. Swarms with more
  than 8 workers add status filters (**All**, **Active**, **Done**, **Issues**) and
  collapsible stage groups.
- **Autonomous swarm workers:** local studies enable **Swarm workers · parallel
  research agents** by default under **Execution settings** (and in the monitor's new
  study dialog; disabled on hosted workspaces). Leave **Max concurrent swarm workers**
  blank for uncapped parallelism or set a launch cap. The leader agent spawns isolated
  parallel workers for coding, analysis, and exploration while `research/` and formal
  reviews stay under leader and independent reviewer control—see
  [autonomous swarm workers](../how-to/minimal-oversight.md#autonomous-swarm-workers).
- **Study Monitor swarm panel:** workspace study cards show a compact worker count
  once swarms run, and **Evidence & review** displays a live swarm panel with
  active/total/cap badges, **Agents** and **Board** views, deliverable links,
  per-worker **Stop worker** / **Stop swarm** controls, and a shared board composer
  for live steering. Adjust the live worker limit at any time from **Run settings**
  ([operating settings](../how-to/operating-limits.md)).

## Permanent files, arranged by project

For optional conversation collections and separate local lab environments, see
[Projects and workspaces](../how-to/projects-and-workspaces.md). Each conversation
stores its files permanently under `artifacts/projects/`:

```text
artifacts/
  projects/
    2026-09-26-reconnection-onset/
      README.md                   # Links to the project's work
      CONVERSATION.md             # Saved discussion
      project.json                # Metadata and study references
      files/                      # Uploads and interactive outputs
      simulations/                # Managed runs (output.log, workspace/, state.json)
      turns/                      # Detailed turn and activity logs
      studies/
        001-test-inflow-averaging/
          project-brief.json      # Agreed brief
          RESULTS_INDEX.md        # Simulation and output index
          STUDY_LEDGER.md         # Host-maintained evidence ledger
          research_report.json
          research/               # Project input snapshot and RESULTS.md
          experiments/            # Immutable receipts, source snapshots, and outputs
          swarms/                 # Autonomous swarm specs, boards, and worker workspaces
          swarm_results/          # Verified read-only swarm deliverables
```

Browser uploads support files up to 20 MB; copy larger datasets directly into the
conversation's `files/` directory. Study launch snapshots up to 512 MB of project
inputs. Tool installations are shared on the machine, while uploads and study outputs
belong to each conversation.

## Local knowledge library

Open **Knowledge** in the sidebar to search connected research folders, completed
workspace conversations, and study reports. Click **Connect folder** with an absolute
path on the host (plus optional name and exclusion patterns).

![Search results and a versioned passage preview in the local knowledge library](../_static/knowledge/library-desktop.png)

The same controls work in a [narrow browser layout](../_static/knowledge/library-mobile.png).

Local full-text search (including Chinese terms) indexes text, code, notebooks, PDF,
PPTX, and DOCX into `artifacts/.knowledge/index.sqlite` without an external embedding
API. Install `uv sync --extra workspace` (or `--extra knowledge` for standalone CLI/MCP).

- **Search & attach:** filter by source or content type, preview versioned sections,
  copy citations, or click **Discuss this** / **Use in conversation** to attach a
  passage to a draft.
- **Knowledge sources:** toggle which enabled sources each composer shares with agent
  tools (`knowledge_search`, `knowledge_read`). Up to 32 recent preparation passages
  carry into an autonomous study's `research/project_context/knowledge/references.json`.
- **Incremental sync:** the local server refreshes enabled sources every minute (or on
  demand via **Refresh now**). Default limits are 20,000 files per folder, 2 MiB per
  text/code file, 64 MiB per PDF/Office document, and 500,000 characters / 400 pages
  per document; hidden folders, build caches, symlinks, and common credential files are
  skipped.
- **CLI & MCP:** run `simjecture knowledge` or copy the stdio MCP config from
  **Agent access** to query the index with the browser closed:

```bash
simjecture knowledge --runs-root artifacts add /home/you/research
simjecture knowledge --runs-root artifacts sync
simjecture knowledge --runs-root artifacts search "magnetic diffusion"
simjecture knowledge --runs-root artifacts --workspace personal mcp
```

## Research tools

The **Research tools** catalog lets you search and filter installed and available
scientific software (**All tools**, **Installed**, **Available to add**). Click any
card to inspect variants, readiness status, setup logs, and actions.

![Searchable research tool catalog with category and availability filters](../_static/guides/tool-catalog-desktop.png)

Managed tools install directly via `simjecture install` and verify with
`simjecture doctor`. Solvers that require custom builds or upstream licenses (such as
FLASH, WarpX CUDA, Elmer, SOLPS, JOREK, and DINA) offer **Install with agent**, which
opens a guided setup conversation using the bundled deployment skills. Existing local
builds and tool directories can be attached through **Connect existing tool**. Hosted
workspaces show the administrator's pre-installed collection with local installation
controls hidden.

## Interactive simulations, math, and continuity

- **Rich output:** chat responses render LaTeX (`$...$`, `$$...$$`, `\(...\)`,
  `\[...\]`), syntax-highlighted code with one-click copy, and saved PNG, JPEG, GIF,
  WebP, or SVG figures (`![Caption](figure.png)` or `![Caption](simulation:RUN/figure.png)`).
  The UI bundles its frontend components locally with no CDN dependency.
- **Appearance & deletion:** switch **Dark mode / Light mode** in the top bar. Deleting
  a conversation permanently removes its folder, uploads, simulations, and studies
  (active runs must be stopped first) while leaving shared tools and API settings
  intact.
- **Skills & continuity:** agents receive the bundled scientific skill catalog on new
  turns. Native CLI sessions resume their saved session ID per conversation and route,
  while built-in API workers preserve structured message and tool history. Switching
  agent or model starts a fresh transport session with conversation text carried
  forward, and independent reviewers always run in a fresh context.
- **Live activity:** interactive turns have no default total time limit and can be
  stopped from the composer; the activity bar displays live status, recent tools,
  elapsed time, and active simulation counts.
