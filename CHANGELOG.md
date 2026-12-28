# Changelog

This project follows semantic versioning. Dates use ISO 8601.

## Unreleased

- **Two agents in local conversations.** Run a review loop, compare parallel answers with a judge, or assign planning, coding and verification separately. The model picker supports an independent model, reasoning effort, swarm strategy and optional instructions for each agent. Agent 2 is off by default and its settings are scoped to each conversation in the current browser.

## 0.9.6rc1 - 2026-12-26

**Experimental release candidate.** You can stay on [0.9.5](https://github.com/tomzhu0225/simjecture/releases/tag/v0.9.5) and wait for the stable update. To try RC1, save your work and back up important projects first. The 0.9.5 updater skips previews. Use the [RC1 installation instructions](https://github.com/tomzhu0225/simjecture/releases/tag/v0.9.6rc1) to opt in.

- **Optional experimental updates.** Local updates still default to stable releases. Turn on **Settings → Environment → Show experimental releases** to review a release candidate and confirm its exact version. The CLI offers the same choice with `simjecture update --preview`. Git updates now fast-forward to the selected release tag.
- **Computer use permissions.** Browser and desktop switches now save reliably. Each chat can revoke its own access or allow new requests after a denial. Approvals identify the requested capability, expire when the wait ends, and work on narrow screens.
- **Signed-in tabs.** When the Playwright Extension is installed, the first approved action can use an existing Edge or Chrome tab. Settings shows which browser will connect. If Playwright cannot connect, the agent reports the problem without launching a separate profile.
- **Browser control.** One-shot commands remember the selected tab and snapshot references for the same conversation and page. Form submission respects the page's Enter handling. Blocked targets, stale references and unrelated browser processes are left alone.
- **Windows desktop control.** Fixed WSL2 browser relay connections and Windows helper startup hangs. Desktop control now exposes an explicit list of GUI tools. Vision snapshots return their images, and saved captures stay in the conversation's files.
- **Conversations and files.** Drafts stay with their conversations. Failed uploads can be retried or removed, and duplicate filenames retain distinct contents. Follow-up messages and side chats preserve their references and attachments.
- **Editing and study launches.** Partial document previews stay read-only. Saves and study launches target the project and settings you reviewed. Switching models preserves swarm mode and leaves active turns alone.
- **Updates and restarts.** The workspace reopens with its original paths after an update. Connection interruptions and unconfirmed restarts show actionable status messages.
- **Optical verification.** Optical checks reject empty datasets, missing readbacks, duplicate samples and incomplete references. Thin-film calculations handle the critical angle without producing non-finite results.

## 0.9.5 - 2026-12-25

- **Built-in Computer Use — Tier 1 Browser Control (`#167`):**
  - Standardized on Microsoft's official `@playwright/mcp` with the Playwright Extension (`--background`, blue `Simjecture` tab group) to control your already-open, logged-in Edge/Chrome tabs across WSL2 → Windows and native hosts, with a zero-Node built-in DOM/ARIA CDP fallback and animated visual cursor.
  - Permission-gated and fail-closed across all 5 backends (`agy`, `grok`, `codex`, `codex-glm`, `builtin`): defaults to `ask`, shows an inline approval banner with live blocking wait, auto-detects the active client browser and OS default browser, exposes clean toggle switches in **Settings → Computer use**, and stays disabled in hosted mode.
- **Built-in Computer Use — Experimental Tier 2 Windows Desktop Control (`#168`):**
  - Standardized on MIT-licensed `windows-mcp` over native Windows and WSL2 → Windows stdio interop, with SHA-256-verified zero-admin `uv` + portable CPython 3.14 auto-bootstrap into `%LOCALAPPDATA%\Simjecture`.
  - Uses `windows-mcp`'s built-in glowing blue active-control screen border, cursor ring, click ripples, and instant physical mouse/keyboard takeover, while excluding non-GUI `PowerShell`/`Registry` tools and disabling telemetry.
- **One-click in-UI self-update & auto-restart (`#169`):**
  - Clicking **Update** in the sidebar banner or Settings downloads and SHA-256-verifies the official GitHub Release `install.sh` against `SHA256SUMS`, upgrades Simjecture in place, and cleanly restarts the server (`os.execv`) with automatic browser reload.
- **Fast automatic Turn-1 session titles (`#170`):**
  - Instructs the initial Turn-1 response agent to emit a concise hidden title line (`<!-- simjecture-title: ... -->`) matching the user's language, updating the conversation title and sidebar live while streaming with zero extra LLM calls, zero markup leakage, and strict manual-rename protection.
- **Electromechanical capabilities (`#164`):**
  - Add `mujoco-mbd` (MuJoCo multibody mechanism dynamics) and `cad-fem` (parametric FreeCAD + Gmsh + Elmer multiphysics FEA) scientific capabilities, skills, and verification suites.
- **WarpX 26.12, Polarized Optics, FLASH 4.8, and harness fixes (`#162`, `#163`, `#166`):**
  - Upgrade WarpX to `26.12` (`picmistandard=0.35.0`, `openpmd-api=0.17.1`), fix thin-film Fresnel reflection/transmission sign & amplitude in `zemax_oracles.py`, enable WSL2/OptiX GPU support in `mitsuba-polarized`, harden FLASH 4.8 / Warp-LBM / FAC bootstraps, and fix AGY stream chunking (`#162`).
  - Fix independent Codex reviews that rejected valid verdicts when the CLI emitted paired `tool_call` events for `exec` or `view_image` during read-only inspection (`#163`).
  - Keep Side Chat's Produced files on one line by default, with a file count and two filename previews, expanding into a scrollable file list (`#166`).

## 0.9.4 - 2026-12-14

- **Fix workspace browser freeze while streaming Markdown links (`#159`, contributed by `@trttoi`):** eliminate catastrophic exponential backtracking (`((?:[^\s()]+|\([^\s()]*\))+)`) in `frontend/src/widgets/workspace-rich.ts` so streamed unclosed Markdown links and image paths render in linear time while preserving parenthesized filenames.
- **Stabilize CI process-reap & browser-boot races:** poll `/proc/{pid}/stat` briefly after `SIGKILL` in `test_terminal_timeout_stops_descendant_commands` and mount `#late-artifacts` outside `#messages` in `test_chat_artifacts_resolve_beyond_the_bounded_file_index` so background project polls cannot clear the test node mid-assertion.

## 0.9.3 - 2026-12-14

- **Frontier harness unhobbling (interactive & autonomous, 64-trial fair-parity benchmarked):**
  - *Interactive mode (`C1`–`C3`):* eliminate per-turn `--add-dir` KV-cache invalidation (restoring `90–94%` Step-1 prefix cache hits), attach native `knowledge_mcp` over warm ACP sessions, and trim Turn-1/Turn-2+ interactive wrapper prompts by `~83%` — beating barebone `agy` on both the 265-file messy lab KB benchmark (`244.9s` vs `282.1s`, `-13.2%`, fewer prompt tokens/steps, plus `18.0` MCP queries and `6.5` automatic verified read receipts) and real Quantum ESPRESSO 7.4 `fcc-Ni` DFT commissioning (`3/3 = 1.000` vs barebone `0/2 = 0.000`, `-25.7%` faster).
  - *Autonomous mode (`--profile frontier`, `D1`–`D3`, `ARCH-9`, `ARCH-10`, `BUG-6`, `BUG-7`):* consolidate cold evaluation to 2 conversations (lean worker + compact `<= 48 KB` inline read-only evaluator with frozen SHA-256 refs and native KB MCP), add zero-token deterministic `provenance_audit.py` with `sync_outputs=True`, add blocking `lab.swarm_wait`, compress writing skills (`-64.8%`), add a 6-worker parallel PDF indexing pool (`4.35×` faster: `77.6s → 17.8s` on 1,500 PDFs), remove CPU `gpu-0.lock` serialization (`2.65×` live parallel QE overlap), cap frontier local CPU concurrency at `4` slots (`24 GiB` storage cap), defer false `600s` inactivity kills during active compute, preserve finalization deliverable runway while skipping empty-workspace judge calls, and terminate orphaned local experiments via PID/`boot_id`/`starttime`-verified `os.killpg` on early/external-error exit — cutting uncached tokens by **`-59.0%`** on 2D resistive MHD (`1.07×` bare wall time) and **`-80.5%`** (`5.12×` cheaper, `1,440.6k → 281.4k`) on real Quantum ESPRESSO 7.4 PBE+U AFM-II NiO (`1.000`, `14/14` sealed receipts).

- **Local update notifications & cryptographically verified `simjecture update`:**
  - Add non-blocking local release checks against GitHub Releases (hardcoded HTTPS origin, strict `X.Y.Z` semver and release-URL validation, 6-hour cache, fail-open offline, disabled in hosted mode and under `SIMJECTURE_DISABLE_UPDATE_CHECK=1`).
  - Surface a dismissible local sidebar update banner (with release notes link and one-click copyable upgrade command), a **Version / Check for updates** control in Settings (EN & 简体中文), a one-line startup notice on `simjecture web`, and the `simjecture update` CLI subcommand (verifying `install.sh` SHA-256 against the pinned release `SHA256SUMS` manifest before upgrading).

- **Zemax OpticStudio ZOS-API, Quantum ESPRESSO HPC, Knowledge Base RBAC, and platform hardening (`#150`–`#158`):**
  - Add the Windows Zemax OpticStudio ZOS-API plugin, 6 optical physics oracles, and runtime `lock_scope` (`#156`).
  - Add Quantum ESPRESSO multi-core MPI/OpenMP execution, external HPC QE registration, pure-Python initialization, and QE 7.4 physics cards (`#154`).
  - Upgrade Knowledge Base storage to contentless FTS5 + zlib with persistent PDF worker pools, outline/regex reading, and multi-subgroup RBAC (`#155`).
  - Harden Tectonic sandboxing, session pool, SSH/worker runtime, monitor IPC, capability symlinks, SSRF protection, hosted failover/UTF-8 state machines, and fail-closed frontend URL/Markdown sanitization (`#150`–`#153`, `#157`, `#158`).

## 0.9.1 - 2026-12-13

- **Quantum ESPRESSO & DFT onboarding and runtime reliability:** wire
  `quantum-espresso` into the Web UI Research tools catalog, agent inventory,
  and study capability freeze (`#146`). Auto-detect the default WSL2
  distribution and convert WSL UNC paths in `scripts/deploy_qe.ps1`, add
  `~/.local/bin/uv` fallback and native `.runtime` reuse in `deploy.sh`, add
  China/firewall/offline mirror and cache support (`SIMJECTURE_CONDA_FORGE_MIRROR`,
  `SIMJECTURE_MICROMAMBA_URL`, `SIMJECTURE_QE_PACKAGE_CACHE`,
  `SIMJECTURE_PSEUDO_CACHE`) with strict SHA-256 verification, support
  `process-cooperative` execution context, wire `--repair` end-to-end, ship a
  self-contained starter case in `skills/quantum-espresso/examples/`, and fix
  Fortran 3-digit exponent underflow, merged eigenvalue parsing, CRLF protocol
  hashing, relativistic PDOS parsing, `scf-only --convergence`, and `2Dxy`
  relaxation options.

- **Knowledge Base CJK search, indexing throughput, and FTS5 retrieval:** fix
  hosted Chinese/CJK search (`0/5 -> 5/5`) with automatic v3→v4 SQLite
  migration and FTS5 rebuild (`#147`). Batch folder indexing into 200-document
  SQLite transactions and reuse single connections per search query, fail fast
  before writing when exceeding `MAX_FILES`, purge deactivated documents from
  FTS5 while preserving version provenance, strip `.ipynb` outputs before the
  2 MiB text cap, index `.csv`/`.tsv`/`.in`/`.cu`/`.cc`/`.lean`/`.xml`/`.html`,
  and add Porter stemming, camelCase/LaTeX normalization, `AND`-first ranking,
  composite indexes, and Windows-safe locking/PPTX path handling.

- **Frontier harness (`AGY-1..5`) fixes and prompt slimming:** persist and
  resume `worker_cursor` via `--conversation`/`--resume` in autonomous frontier
  studies, parse deduplicated cumulative AGY token usage and interrupted step
  deltas, inspect `step_update` events in oversight stall tracking, enforce a
  fail-closed read-only tool allowlist for AGY reviewers, allow
  `--report-reserve-seconds 0` with zero default reserve on short (<600s)
  budgets, and slim `skill_context()`, `RESEARCH_GUIDE.md`, and swarm worker
  prompts to active capabilities and enabled policies (`#148`).

- **Windows boundary hardening and CI release gates:** fix coarse-vs-precise
  Windows process-activation clock race, switch supervisor deadlines to local
  monotonic clocks (immune to WSL2 clock drift), canonicalize installation lock
  keys with `LOCALAPPDATA` fallback, deduplicate and harden `wslpath`
  resolution and UTF-8 JSON parsing, harden `path_safety.normalize_relative_path`
  against backslashes/ADS/DOS device names/trailing dots, add native Windows
  `O_BINARY`/retry/`msvcrt` hardening in `fs_atomic`, and gate CI and releases
  on `windows-application-boundary` + PowerShell wrapper tests (`#145`).

- **Security & repository zero-leakage hygiene:** remove internal showcase
  scrubber script from the repository, replace plaintext internal identifiers
  in skill-hygiene denylists with structural checks and salted SHA-256 digests,
  parameterize public operator scripts, drive showcase `cost_note` from bundle
  metadata, and add a repository leakage-hygiene regression test (`#144`).

- **Optical capabilities, mobile Web UI, and hosted workspace upgrades:** add
  `optics-prt` and `mitsuba-polarized` capabilities (`#129`), hosted
  primary/backup model failover and thinking-effort selector (`#130`), IP-based
  default UI language (`#131`), hosted PDF/XeLaTeX/BibTeX fixes (`#132`,
  `#133`), initial-screen attachments and standalone conversations (`#134`),
  persistent hosted multi-turn history (`#135`), read-only Showcase Mode with
  clone-to-workspace and minimal footer bar (`#137`, `#142`, `#143`),
  collapsible project file tree (`#139`), incremental streaming Markdown/KaTeX
  (`#140`), and mobile vertical pane switcher with responsive MathML scrolling
  (`#141`).

## 0.9.0 - 2026-12-07

- **Persistent warm agent sessions and hosted responsiveness:** keep agent
  sessions pre-warmed across backends with live SSE token streaming, standby
  workers, static asset bundling and immutable caching, ASGI/SQLite pooling,
  and in-process supervisor `oneshot` calls — cutting `simjecture.com` cold
  first paint from 6.57s to 1.10s (6.0× faster) and warm transfer by 98.5%.

- **Hosted LaTeX/PDF writing, Lean 4.24 + Mathlib, and standalone GitHub login:**
  enable the confined LaTeX/PDF writing workbench (TeX Live, XeLaTeX, CJK
  fonts, `latexdiff`, rasterized PNG preview) and Lean 4.24 + Mathlib tool
  verification in hosted mode, group Research tools into domain shelves, and
  allow GitHub OAuth sign-in without requiring a guest visitor cookie.

- **Workspace organization, writing plugin, linked folders, and `/btw` side chat:**
  add project and conversation context menus with drag-and-drop organization,
  collapsible project folders in the sidebar, remembered right-sidebar state,
  the LaTeX/PDF writing plugin with comments and live preview, linked local
  folders with `@` references, and browser-style `/btw` side chat tabs. Fix
  `File name too long` errors on multibyte conversation titles by bounding
  folder names in UTF-8 bytes.

- **Autonomous Study redesign and default-on swarm workers:** redesign the
  Autonomous Study view with a live role-bubble stream, Study tab, native Study
  files, and `/btw` side chat. Enable autonomous swarm workers by default and
  remove artificial swarm size caps.

- **Strict TypeScript frontend, standardized UI tokens, and motion system:**
  migrate the workspace and public portal frontend into strict TypeScript under
  `frontend/` compiled with `esbuild` into deterministic classic browser
  bundles (zero Node runtime required for Python installs). Add shared design
  tokens (`tokens.css`), reduced-motion-safe animations (`motion.css`), shared
  UI primitives (`primitives.css`), 46 inline SVG icons replacing font glyphs,
  complete English and Simplified Chinese UI translations, WCAG AA contrast in
  light and dark themes, and fixes for 14 frontend security and state bugs.

- **Python modularization, strict static typing, and security hardening:** add
  shared Layer-0 primitives (`path_safety`, `fs_atomic` with reentrant
  thread/process locking, `process_identity`, `research_storage`,
  `research_protocols`, `web/_runtime_common`), fix 51 verified backend
  security, containment, locking, physics, and runtime bugs, decompose 16
  large Python modules behind backwards-compatible facades, optimize hot-path
  polling, fsync, and message assembly, and reach zero `pyright` errors across
  `src/conjecture_solver`.

- **Repository slimming and fast CI:** slim checked-in `demos/` and docs assets
  in place (-253 MB repository size, -1.88M text lines) while keeping all 11 CI
  demo gates self-contained and passing, shrink wheel (11 MiB to 9.0 MiB) and
  sdist (16 MiB to 11.5 MiB) distributions, and cut CI wall-clock time under 5
  minutes with sharded execution and self-enforcing security governance checks.

## 0.8.0 — 2026-11-22

- **Integrated right-sidebar file viewer and edited-files tracking:** refactor
  the `#research-inspector` panel to capture pre-turn file baselines, surface
  `New` / `Edited` badges and `+N/-M` diff stats, filter by All/Edited or
  filename, and inspect files inline without leaving the conversation. Supports
  syntax-highlighted code, rendered Markdown + KaTeX, CSV/TSV table previews,
  structured unified diffs, image previews, live auto-refresh on disk edits,
  wide-pane expansion, and simulation/swarm artifact inspection with strict path
  containment and symlink rejection.

- **Codex-style instant direct steering:** keep the conversation composer active
  during running turns with `Steer`, `Interrupt`, and `Queue` modes. Supports
  mid-turn prompt injection and premature `final_answer` interception in the
  built-in `smolagents` agent, immediate `SIGUSR1` terminal interruption,
  interrupt-and-resume session continuity for external CLIs (`codex`,
  `codex-glm`, `grok`, `agy`), automatic follow-up queue dispatch with
  promote/cancel controls, and inline steering timeline markers.

- **Coordinated multi-agent swarm runtime and GUI:** add durable DAG-staged
  swarms (`depends_on` topological stages with automatic upstream deliverable
  staging under `inputs/upstream/<slug>/`), role-typed workers (`explorer`,
  `analyst`, `solver`, `verifier`, `falsifier`, `critic`, `synthesizer`,
  `worker`), an append-only shared swarm message board (`board.jsonl`) with
  targeted `@worker` and broadcast `@all` live steering, worker controls
  (`stop_swarm`, `stop_worker`, `retry_worker`, `add_worker`), SHA-256 verified
  one-click artifact view/import, new agent swarm tools (`launch_swarm`,
  `swarm_status`, `swarm_message`, `swarm_import`, `swarm_control`,
  `swarm_board_read`, `swarm_board_post`), and a dedicated right-sidebar
  `Swarm` tab with a strategy-preset launch dialog (`Parallel exploration`,
  `Solve, falsify & verify`, `Divide & conquer`, `Custom roster`). Swarm
  execution remains tagged `scientific_status: "exploration"` and preserves all
  independent review gates.

- **Swarm mode beside reasoning effort:** choose `Off`, `Auto` or a strategy in
  the composer's agent picker and the conversation agent coordinates swarms on
  its own. Swarm workers stay out of `Simulations` and the `Subagents` pill; the
  `Swarm` tab shows a compact header with a progress bar, an Agents / Board
  switch, status-coloured worker cards and inline worker logs.

- **Lean, viewing-first interface refresh:** a single `Settings` page (rail ⚙ and
  sidebar) holds interface language and the mid-turn send behaviour (steer by
  default, interrupt or queue) without a steering pop-up. The Files tab becomes
  viewer-first (file switcher, prev/next, modes, auto-widening pane); chat turns
  show one compact activity disclosure; informational model notes, "Best for"
  hints and duplicate breadcrumbs are removed; and the experiment monitor gets a
  one-row top bar, hides inapplicable controls and clamps long hypotheses.

- Preserve a revised continuation brief when an invalid inherited file selection
  is rejected (both native `STUDY_BRIEF.json` imports and `draft_study`), keeping
  the previous file selection and explaining the rejection in chat.
- Keep interactive brainstorming open-ended, ask agents to check replication
  requirements against the actual run, and save only Codex's final reply in the
  transcript. Earlier Codex messages remain visible as live activity.

- Add an English/Simplified Chinese selector to the workspace and experiment
  monitor, with a shared saved preference and live translations of program-owned
  headings, navigation, actions, forms, dialogs, statuses, tooltips, accessibility
  text and dynamic components. Preserve raw research content and API values;
  add a repeatable source-copy audit and browser regression checks. Keep
  translations in per-language JSON files with a language manifest.

- Add an **Apply to all** action below the conversation reasoning selector to
  sync the selected agent, model and reasoning effort across the workspace.

## 0.7.1 — 2026-11-08

- Add the pinned Lean 4.24.0/Mathlib proof-checking capability (`simjecture
  install lean`, `doctor --profile lean`) and the `lean` skill. The checker
  freezes sources, audits each named theorem's transitive axioms in a separate
  generated module, and retains source hashes, commands, diagnostics and limits.
  `proved` covers only the named statements; the skill requires a hypothesis
  ledger before a proof is applied to a solver run. Add three scripted
  commissioning examples: Lean/compressible Euler conservation with an exact
  positivity counterexample, a 1D Poisson correctness and linear-work baseline,
  and exact-real 3D Euler cache equivalence with a scoped caching-schedule
  optimum. General Euler accuracy or solver optimality is not claimed.

- Let `lab.reproduce_anchor` carry an explicit execution-pool resource
  reservation without changing the packaged command or its qualification.

- Add optional Conjecture 1 attention tooling (`simjecture attention`,
  `--attention-config`) with shadow logging by default and opt-in alerts that
  request the existing director without repair or scientific authority. Package
  optional offline SFT and measured-return training tools with CPU-only
  preflight; no model performance claim is made.

- Fix long-campaign attention behavior: compact experiment evidence so
  heartbeats do not invalidate in-flight scores, preserve incidents and timing
  across long runs, align confirmation with the configured polling cadence,
  allow multi-poll persistence when the gap is shorter than the persistence
  window, and add pre-flight cadence liveness checks and funnel counters.

- Configure the research director model and reasoning effort independently of
  reviewers, and report the effective director route in study status.

- Record interrupted native invocations explicitly: a zero process exit after
  SIGTERM no longer implies a completed turn, and no token usage is inferred.

- Let operators set initial per-experiment storage and report budgets. Values
  are frozen in the study manifest; resume inherits them and rejects changes.

- Add versioned campaign deployment manifests with `simjecture deployment
  plan/check` readiness reports covering source and package identity, pins,
  input hashes, disk headroom and attention-service health. A ready report is
  operational readiness only.

- Stream remote artifact collection through one read-only worker process,
  resume identity-bound partial files after interruption, and verify SHA256
  before publishing. Preserve terminal artifact indexes during deferred
  collection and bind remote review documents to that index.

- **Behavior change:** new studies default to `artifact_policy: remote`. Bulk
  outputs stay on the numerical worker, terminal receipts and artifact indexes
  are imported immediately, and `remote_inputs` places follow-up work beside the
  data. Existing manifests without the field keep eager collection.

- Fix Quantum ESPRESSO reassessment fallbacks for compact archives, return
  `unqualified` for SCF-only records, validate projection/plot settings before
  execution, and resolve relative deployment paths.

- Retire examples that depended on the removed `v0.1`–`v0.6.2` workflows (kept
  in the `v0.6.2` tag), reorganize the documentation and demo catalogue, and
  refresh the plasma examples with reviewed v0.7 investigations.

- Add LCB119's FuZE development record: five-level FLASH gas loading and native
  WarpX RNG/restart/axis controls, with retained figures, source hashes and
  no-key excerpt verification. Extend the existing skills with mesh/restart
  and native RZ diagnostic guidance; preserve the unqualified physical scope
  and rejected axis-boundary candidate.

- Add an optional pinned Quantum ESPRESSO runtime, material-configured scalar/collinear DFT workflow, and separate Si and magnetic-metal Fe commissioning examples with independent DOS and band branches.
- Require a previewed and explicitly confirmed QE research plan before solver execution, with disclosed defaults, exact source/protocol binding and step-specific acceptance.

- Record optional required/advisory feedback declarations with frozen helper
  requests and context. Preserve legacy request identities when omitted, and
  allow studies to require an explicit declaration before dispatch.

## 0.7.0 — 2026-10-25

- Expose operator-qualified FreeCAD, Gmsh, Elmer, Frankfurt FEOS and Material EOS
  runtimes in hosted workspaces. Prepare custom scripts in chat and run them
  through the confined general executor, with runtime environment and guide
  metadata. Keep tools hidden until their runtime and executor are qualified;
  execution readiness does not imply scientific model validation.

- Remove the optional Textual dashboard (`simjecture tui`) and the `tui`
  installation extra. Use `simjecture web` for the interactive workspace, or
  `study`, `status`, `watch`, `pause`, `resume` and `steer` in headless terminals.
  Existing study records remain readable through the retained interfaces.

- Add the first-run onboarding tour, mode selection cards, conversation panels
  and plain-language workspace copy, while preserving independent sidebar
  scrolling. Match tour instructions to local or hosted capabilities and handle
  delayed startup and navigation away from the tour.

- Enforce helper-worker deadlines from the parent even when a live controller
  stalls. Stop owned processes, retain usage information, release queued work,
  and preserve an earlier operator cancellation.

- Give report reviewers their frozen evidence packet, bind report identities to
  the requested source path, and reject snapshots changed during assessment
  without retrying integrity failures. Preserve review status and workspace
  display for retained legacy reports. Report assessment remains separate from
  scientific claim acceptance.

- Preserve browser-edited study briefs across CLI turns, refresh tool inventory
  in continuing conversations, expose skill resources and setup guidance, and
  give helpers access to the skill catalogue. Keep autonomous API reads within
  the allowed study directories, including when symlinks are present.

- Feature the Qin-1 CAD → circuit/EM → 3D plasma study in the README and demo
  gallery, with retained measurements, interactive results and no-key record
  verification. Add reusable skill guidance for external FEM field transfer,
  geometry/current-path changes and qualified comparison visualizations.
  Preserve the host-run exploratory scope and failed plasma flux controls.

- Add the pinned FAC 1.1.5 atomic-physics runtime (`simjecture install fac` /
  `doctor --profile fac`), tool catalogue entry, and `atomic-physics` skill with
  restricted LTE line-spectrum diagnostics (detailed/UTA parsing, adjacent-ion
  Saha populations and bin-integrated E1/M1 net absorption with provenance).

- Let research workers call `lab.request_help` so the director can assign
  bounded tasks to concurrent temporary helper workers in isolated directories,
  returning validated `HELPER_RESULT.json` handoffs and hashed artifacts without
  implying scientific acceptance.

- Add FreeCAD, Gmsh and Elmer engineering tools (`simjecture install freecad`,
  `gmsh`, `elmer`) with discoverable skills and include PyVista/VTK in the
  standard Python environment with headless EGL rendering support. Inspired by
  the initial headless magnetic-screening contribution in
  [#37](https://github.com/tomzhu0225/simjecture/pull/37) by `@motismoore-ctrl`.

- Redesign research-tool setup feedback. Installs and readiness checks start
  visibly at once, move to a *Setup activity* section, and show the installer's
  own stages (prepare, install, verify), a live elapsed timer, the latest output
  line and a terminal-style log with copy; earlier attempt logs are retained on
  retry. An estimate appears only from this machine's earlier successful runs;
  otherwise no percentage is shown. Setups can be stopped (process group
  terminated, output kept, not reported as a failure), are followed from every
  page with a sidebar badge, and announce completion. Failed and interrupted
  setups appear as needing attention, listing each failed check with its remedy
  and offering an agent-assisted repair conversation with the saved error and
  recent output. Add `tool-progress` and `stop-install` workspace endpoints.
  Keep detected, unregistered local builds separate from managed-profile
  failures, whose diagnostics remain available in the tool details.
- Give each tool accurate agent-assisted setup instructions that name only its
  own skill files. Remove the FLASH island-coalescence caveat and the reference
  to `read_skill`, which CLI agents do not have.
- Fix the UI rendering in a serif font on Linux hosts where the generic
  `sans-serif` family resolves to Times New Roman, and vendor the missing Web
  Awesome colour-variant stylesheets that caused a console error.

- Keep the workspace tabs visible and give simulation/command history and the
  selected run independent scrolling, including on narrow screens. Preserve
  reading positions during live refreshes. Use the preprint's Figure 1 for the
  research-loop illustration in the README and documentation.

- Preserve successful Codex responses after recovered connection errors instead
  of reporting a provider failure with exit code zero. Later failures, unfinished
  successor turns and unsuccessful process exits still report errors.

- Allow the research director to finish an investigation early with an explicit
  closeout decision bound to an accepted, unchanged report and scientific
  record, even when the hypothesis remains unresolved.

- Add a separate Material EOS builder tool and managed runtime, guided by the
  EOS skill. Support explicit native FEOS material inputs and a versioned tin
  paper reconstruction, with component accounting, domain checks, provenance
  and EOS-only FLASH IONMIX4 export. Keep reconstruction status and calibration
  limits explicit; no opacity or automatic material qualification is implied.

- Add the checksummed Frankfurt FEOS 16.7 installer, runtime doctor and research
  tool catalogue entry. Expose homogeneous electron/ion QEOS contributions through
  single-state and batch queries, preserve runtime/material identities, and turn
  upstream zero-status error exits into failures. Document temperature/entropy
  units, empirical material inputs, phase limits and the absence of opacity.

## 0.6.3 — 2026-10-20

### Hosted research

- Let signed-in visitors create private workspaces and projects, organize conversations,
  and share project descriptions and instructions with the assigned agent. Existing
  conversations stay in Personal, and the same account can access them across browsers.
- Add a private hosted knowledge library over completed conversation turns. Search,
  preview and attach exact passages, choose sources per conversation, and let the agent
  retrieve earlier work. Enforce account/workspace scope on every search and read;
  deleting a conversation removes its derived search entries. Guest retention and
  usage limits are unchanged. Hosted visitors cannot connect server folders.

### Breaking changes

- Minimal is the only supported autonomous study workflow. Remove classical/MVP,
  DSH, structured and frontier launch/resume routes from the CLI, browser and TUI.
  Keep archived records readable; resume older workflows in their original version.
- Remove the bundled DSH runtime, profile, Node dependencies, installer option and
  `dsh` Python extra. The independent low-level MCP bridge uses the `mcp` extra;
  workspace and knowledge MCP dependencies remain included in their own extras.
- Keep native CLI agents and the built-in API agent on the minimal workflow. See
  [migration guidance](docs/how-to/minimal-migration.md) before upgrading older runs.

### Knowledge and research improvements

- Add a local knowledge library shared across workspace conversations. Connect
  research folders, search text/code/PDF/Office/notebook sources and completed
  discussions, preview and attach versioned passages, and choose each conversation's
  sources. Expose read-only CLI/MCP retrieval to external agents and preserve the
  passages used during preparation in study records. Index locally without an
  embedding service; keep knowledge retrieval separate from scientific acceptance.
- Keep a user's navigation choice when a previous conversation is still loading,
  and close the mobile sidebar when opening another view.

- Connect to an open SOLIDWORKS session with read-only `windows inspect` and
  commission part rebuild/export on SOLIDWORKS 2025. Launch batch jobs in their
  own process and bind its PID-specific automation interface. Correct pywin32
  registration lookup, method dispatch, export argument types and IGES suffixes;
  retain the actual output filename casing in export receipts. Skip unreadable
  COM entries, retry temporary startup binding failures, and verify inspected
  processes against the selected installation with explicit PID selection when
  several sessions match.

- Let a worker acknowledge the replan supplied at the start of its turn. A new
  directive can still interrupt an older turn; an already-delivered directive no
  longer causes an endless two-second interruption and relaunch cycle.

- Remove automatic five-minute worker interruption and the built-in research
  adapter's default action ceiling. Run director assessments concurrently with
  workers, preserve their usage accounting, and expose recorded operating settings
  in the study CLI and browser. Retain deadlines, resource reservations and review
  gates. Review retries retain provider reasoning mode, and public API agents also
  use provider output defaults unless their operator specifies a plan limit.

- Preserve complete hashed review sources/results with ranged read-only access
  instead of rejecting large files or evidence packets. Add paged file, skill,
  webpage and remote source reads; spool and rotate console logs rather than
  failing verbose jobs; stream large local artifact downloads.

- Use provider output-token defaults for built-in API workers and reviewers.
  Remove the implicit 8K worker and 32K reviewer ceilings, honor an explicit
  provider-profile `max_tokens`, and record output-budget selection in request
  metadata. Clarify that this API adapter runs independently of legacy DSH.

- Preserve recent API-worker tool history across autonomous research checkpoints.
  Reaching the action limit now saves an incomplete checkpoint without spending
  another request on a tool-free summary. Reviewers retain independent contexts.
  Give the director bounded recent worker activity and a separate count of turns
  without recorded changes, so distinct inspection commands cannot hide a stall.

- Configure a separate agent backend for the research director and independent
  reviewers, including an API worker with a native CLI reviewer or the reverse.
  Save role-specific connections on launch and resume, expose the choice in the
  study's advanced settings, and retain the hosted service's managed agents.
  Preserve the exact hypothesis text when preparing direct CLI resumes.

- Keep the configured review backoff after the director parks a research worker.
  The director's own wait record no longer triggers another model review as if
  it were new evidence. New plans, results, steering and operational alerts
  still interrupt deferral.

## 0.6.2 — 2026-10-16

- Bring the 0.6.2 candidate series into the stable release: project/workspace
  collections, director-controlled registration recovery and storage grants,
  explicit experimental solver development, large-build handling and portable
  LF shell scripts. Preserve existing study identities and scientific review gates.

- Verify fresh-home installations through the downloaded workspace archive and
  checksum rather than accidentally selecting the source checkout. Update the
  locked DSH transitive MCP SDK and sharp dependencies to patched versions while
  retaining the pinned DSH release.

- Retry transient Windows receipt-replacement sharing errors for a bounded time,
  preserving the previous complete receipt. Cover an actual Windows reader lock
  and include supervisor/worker logs in failed native integration checks.

- Add an experimental common Windows application interface with discovery,
  frozen per-job runner bundles, complete input inventories, asynchronous jobs,
  deadlines, cancellation, process ownership and verified output artifacts.
  Keep the CST commands on the shared runner and add native CST Python scripts
  plus an experimental SOLIDWORKS COM part rebuild/export adapter. SOLIDWORKS
  model commissioning and COMSOL execution remain outside the current validation.
  Add Linux regression coverage and native Windows process/fixture tests without
  vendor applications. Jobs use trusted host processes and remain exploratory.
  Ship a discoverable `cst-geometry` skill covering imported-solid edits, recorded
  history, full-profile comparisons and assembly checks through authorized native
  automation; native CST scripts use the generic Windows submission interface.
  The contributor validated the shared runner on CST 2024.4 with fresh Two Coils
  solves, native scripting, artifact verification and cancellation while preserving
  the source model and an unrelated application session.

- Park research workers while awaiting useful events, detect status polling that
  conceals stalled progress, and make independent report assessment available
  during research. Use compact, hashed artifact indexes in review packets and
  expose native-agent accounting coverage. Preserve original scientific receipts
  and distinguish accepted unresolved reports from accepted scientific claims.

- Preserve autonomous-study tool selections across agent redrafting and restarts.
  Teach native agents to attach registered tools in study briefs, retain declared
  instruments, and reject missing or mismatched declared tools before launch.
  Explicitly selecting ordinary Python still clears a saved tool selection.

- Give new studies all available installed tools by default across chat, browser,
  CLI and terminal UI. Tool restrictions are an advanced option; solver requirements
  are separate. Freeze each study's runtime inventory, keep remote tools on their
  configured workers, and qualify the instruments actually used. Existing studies
  retain their frozen inventories and methods policies on resume.

- Extend active minimal studies from the workspace, experiment monitor, CLI or local
  operator API. Deadline changes are live, idempotent and recorded with their
  original budget; the director replans without restarting numerical jobs. Agents
  can request time, while grants remain an operator action. Individual experiment
  limits, report reserves and scientific contracts remain unchanged.

- Accept lists of text for study brief success criteria and constraints, preserving
  their items as paragraphs and enforcing the existing 20,000-character limit.
  Clarify native-agent brief instructions and distinguish invalid types from
  oversized text in validation errors.

## 0.6.2rc2 — 2026-10-14

- Keep token-usage/status inspection working for historical or partial study records
  without storage allowances; report unknown limits without inventing admission budgets.
- Let the research director tune remote instrument probe deadlines and retry counts.
  Preserve the 60-second/one-attempt default, frozen identities and report reserve;
  record actionable transport failures and show attempts and grants in the run monitor.
- Keep shell scripts in Unix LF format even with Windows Git checkout settings.
  Verify that the ITER pack bootstrap launches after a `core.autocrlf=true` checkout.
- Make experimental solver development a visible, default-on permission for new
  minimal studies. Preserve older study instructions, inherit explicit choices in
  continuations, and expose the policy through the GUI, CLI and agent drafting tools.
- Record optional numerical/physical/diagnostic change provenance against separately
  registered builds. Show reviewed method scopes in the research monitor and require
  source-bound production-method approval for newly registered evidence instruments.
  Preserve restricted hosted-study permissions and reference identities.

- Fix large scientific builds being stopped by a separate 512 MiB file ceiling:
  use the admitted workspace allowance for individual files and input staging,
  reject oversized inputs before hashing, and record executor identity and limits.
- Let operators delegate recorded storage increases to the research director.
  Grants wake the worker and apply to future admissions; existing reservations,
  scientific requirements and deadlines remain unchanged. Hosted allowances remain
  protected by default. Show delegated authority, current allowances and recorded
  grants or rejections in the research monitor.
- Fix the generated client's registration argument collision and support newly
  built instruments on frozen SSH workers. Append machine-scoped identities usable
  for execution, source inspection and methods review while preserving original
  instrument and worker identities.

## 0.6.2rc1 — 2026-10-09

- Add optional local workspaces and project collections, with a workspace switcher,
  shared instructions/files, unchanged conversation paths and frozen context for
  agent turns and autonomous studies. Expose the same records through JSON CLI
  commands and scoped HTTP APIs. Existing users open Personal without a setup flow;
  the hosted trial retains its existing account-scoped interface.
- Preserve project selection when reloading a new-conversation page and keep
  study navigation linked to its owning workspace. Collect research tools,
  machines, benchmarks and connections under Resources; the single-user view
  keeps these controls expanded by default.
- Include a project/workspace guide covering CLI operations, context provenance,
  private data storage and the distinction between local organisation and hosted
  account isolation. No private device assets are distributed with this candidate.

## 0.6.1 — 2026-10-08

- Include cylinder-flow validation data in source distributions as well as
  wheels. Check the sdist-to-wheel build in CI and leave bulky research archives
  and demo figure bundles in the repository/docs distribution.

- Preserve two neutral 30-minute plasma continuations and add field-led visual
  walkthroughs with real evidence maps, FLASH evolution, kinetic patch geometry,
  spatial pressure maps, hashed plotting bundles and PDF/SVG exports.
- Fix report-finalization edge cases observed in those trials: preserve admitted
  diagnostic jobs, resume the writer after asynchronous analysis, allocate unused
  drafting time to review and allow one deadline-bound review transport retry.

- Reserve finishing time in new minimal studies for a current scientific report,
  independent report assessment and a bounded revision. Enforce numerical and
  native-agent cutoffs, expose the phase in the GUI, and bind report assessment
  to frozen bytes. An accepted unresolved report does not approve any claim.
  Existing studies retain their original deadline policy.

- Let the research director explicitly resume a waiting worker for independent
  analysis or review preparation while simulations continue. Expose the waiting
  state to the director and show wake-up requests in Evidence & review.

- Isolate incomplete or invalid study records during automatic run discovery so
  a compact audit cannot prevent the web interface from opening other campaigns.
  Explicit study loads and resumes continue to enforce snapshot integrity.

- Preserve a fresh one-hour minimal FLASH audit and an explicitly separate,
  tested post-run correction for an agent-authored half-cell coordinate error.
  Keep the classic record and all original scientific receipts unchanged.

- Keep WSL's Linux-side NVIDIA utility path during CUDA installation so the
  post-build readiness probe can find `nvidia-smi` after toolchain isolation.
  Install CuPy inside the CUDA runtime, test an actual device kernel, and exclude
  user-site Python packages from runtime launch/probing. Register the managed
  dependency history as part of CUDA capability identity.

- Add operator-tested FLASH-to-WarpX state-transfer helpers for a guided local
  kinetic follow-up, with numerical tests for flux reconstruction, coordinate
  rotation, pressure/current mapping, divergence and changed-input detection.
- Make WarpX, EOS and opacity skill instructions distinguish minimal methods
  review from classic instrument contracts. Document multi-tool evidence handoffs.

- Rebuild the documentation around the autonomous research loop and evidence
  system, with a responsive Furo theme, current-mode explanations, a repair-loop
  tutorial and clearly labelled historical records.
- Process ancestor claim reviews before repair reviews. Keep repair-support
  requests pending while ancestor falsifications are missing, expose the blocking
  claims and allow the worker to address them without repeated reviewer calls.

- Add Cylinder flow / Warp-LBM, contributed by Zifei Meng under Apache-2.0,
  with an installer, agent guide, recorded diagnostics, custom studies and a
  separate inlet-distance research benchmark task. Preserve source and validation
  provenance; expose contributor credit and launch/preparation actions in the GUI.
- Bound resident RAM for namespace-confined GPU capability jobs while allowing
  CUDA address reservations. Give GPU readiness checks a bounded 128 MiB
  per-file allowance for first-run JIT compilation.

- Render the account rail and compact chat input in the initial page, before
  JavaScript or session requests finish. Hosted pages hide local Connections
  and Machines controls from their first render. Keep the mobile model picker
  and Send button on one row.

## 0.6.0 — 2026-10-06

- Add optional `simjecture serve` for a hosted workspace with durable admission,
  visitor quotas, a shared queue, GitHub OAuth and verified owner allowances.
  Provider settings remain operator-owned; OAuth client credentials stay in RAM.
- Use the same workspace in local and hosted deployments: a permanent dark rail,
  bottom experiment-monitor and account buttons, account/workspace popup, compact
  chat input that grows with the draft, and model settings in a popover. Move
  workspace details into a dialog and remove the composer permission footer.
- Let signed-in visitors upload scientific inputs and retain their projects.
  Allow visitors to delete their own conversations and associated scientific
  content. Stop active writers before erasure; resume pending cleanup after a
  service restart and preserve minimal usage counters.
  Remove guest conversations, files and artifacts after the last tab leaves;
  protect other open tabs, refreshes and sign-in transitions with expiring leases.
  Hosted artifact links download by default; safe image previews remain available.
- Add an opt-in, fail-closed Linux executor using dedicated job UIDs, Landlock,
  seccomp and resource limits on hosts without namespaces. General Python,
  installed solvers, custom inputs and private FLASH builds can run through the
  existing evidence service. A private Unix HTTP socket separates the gateway
  from scientific jobs; this profile does not provide a network namespace.
- Preserve command/source/runtime provenance and per-request inference usage.
  Freeze the queued study brief and honor its shorter execution cutoff. Record
  failed commands and permit fresh retries without treating them as valid evidence.
- Separate simulations from analysis, plotting, compilation and inspection by
  an explicit execution category. Producing files no longer makes a command a
  simulation. Show each hosted command's own retained outputs. Research tools
  offer agent-guided custom studies alongside clearly labelled starter presets.
- Replace abstract home suggestions with double-pendulum integration, FLASH
  magnetic-island coalescence, and an autonomous pendulum-period hypothesis study.
  Introduce Interactive and Autonomous research below them instead of a setup
  checklist. Remove the redundant Python introduction from Research tools.
- Show the official benchmark leaderboard, filters, cost/time charts and result
  downloads in hosted workspaces. Model testing and result import remain disabled.
- Present Conversation, Study and Evidence & review as peer navigation tabs
  with an active view, instead of a breadcrumb hierarchy.
- Expose operator-verified WarpX photon features and add radiation guidance for
  emission, absorption, energy accounting and material/table limits. Hosted
  collision qualification does not imply a commissioned aluminium Z-pinch model.
- Make the inspector tabs reachable at narrow widths. Expose native outputs to
  follow-up project analysis, suppress binary console dumps from model context,
  and read executor console output through its original descriptors. Diagnose
  FLASH snapshots by their recorded times and application-specific filenames.
- Include the preceding release candidates' director/recovery and simulation
  provenance fixes. See the release acceptance record for validation and limits.

## 0.5.4rc2 (preview) — 2026-10-04

- Separate interactive simulation outputs from copied project inputs in the GUI.
  Record input hashes for new runs, identify changed inputs, and label command
  files and cross-run project reports as shared. Preserve older snapshots and
  expose their limited input provenance without attributing copied results to a run.
- Fix compact research contexts failing on progress/execution-cost eviction.
  Recover derived journal, context and report/navigation errors with visible
  diagnostics; keep primary scientific-state validation and final-report
  publication required. Preserve the original hypothesis and wall deadline.
- Retain early supervisor stop causes and unused budget after expiry. Show
  cached/uncached usage by role and submission-to-result latency in the monitor.
- Defer unchanged healthy-job strategy reviews within a 15-minute bound for new
  studies, while checking operational risk and new evidence at shorter intervals.
  Retain existing study policies and supply director evidence deltas; independent
  scientific review and native read-only tools remain available.
- Document the adaptive aluminium campaign audit and strengthen FLASH guidance
  for radiation units, comparison windows, JSON output and early-stop analysis.

## 0.5.4rc1 (preview) — 2026-10-03

- Preserve an unacknowledged replan across subsequent continue decisions and
  bounded history. Keep the pending directive visible to the worker, director
  and GUI until the latest replan receives a recorded plan or challenge.
- Record failed stop controls without discarding a valid director decision,
  continue other named stop requests, wake the worker for replanning and expose
  control errors in the GUI. Recover director I/O errors and clear stale review
  errors after a successful decision. Review timeouts remain bounded and explicit.
- Discover studies launched after the GUI server starts without requiring a restart.
- Scope native reviewer source/data inspection to explicitly read-only minimal
  research contexts; retain tool-free verdict parsing in structured/frontier workflows.

- Add a default-on minimal-mode research director with bounded strategy reviews
  during experiment waits, named experiment stops, preserved partial artifacts,
  recorded worker plans/challenges and visible launch/monitor controls. Claim
  acceptance and the original hypothesis/deadline remain independent.
- Add optional live JSON/FLASH timing telemetry across local and SSH execution;
  preserve legacy worker request identities when monitoring is absent. Update
  FLASH guidance to prefer qualified adaptive stepping and affordable complete
  exploratory trajectories before expensive refinement.

- Add explicit reserved-slot Open MPI launch helpers and keep compiler alternatives
  visible read-only inside numerical execution.
- Add explicit `process-cooperative` execution for trusted unprivileged hosts where
  PRoot interferes with MPI. Expose it in CLI/TUI/browser machine settings; preserve
  automatic selection and prevent duplicate SSH profiles from double-counting capacity.
- Support verified dependency source manifests on OverlayFS hosts with unstable
  directory inode numbers; changed declared source bytes still fail integrity checks.
- Keep partial artifacts on cancellation and allow read-only native reviewer tool
  events; retain separate worker/reviewer reasoning efforts across launches and resumes.
- Validate method experiment references with field-specific errors; accept
  `blocker_experiments` and separate descriptive `limitations` while retaining the
  legacy receipt-ID `blockers` argument.
- Add `lab.analyze` for frozen exploratory postprocessing without production-method
  approval. Exploratory results remain ineligible for scientific claim acceptance.
- Expose receipt-backed advisory progress targets, measured execution cost and
  conditional throughput estimates to workers, progress reviewers and the GUI.
  Targets do not alter scientific contracts, deadlines or agent scheduling freedom.

## 0.5.3 — 2026-10-02

Stable release of the 0.5.3 candidate series. Minimal remains the default;
structured and frontier remain selectable. Existing research data and older
program folders are preserved by the versioned installer.

- Run recorded numerical experiments on local or SSH workers with CPU/RAM/GPU
  reservations, automatic machine setup, 30-second availability checks and recovery
  after interruptions. Research agents and independent review stay on the coordinator.
- Publish the measured coding-agent leaderboard with task-specific time/cost
  rankings, failure-inclusive cost bars, consistent model colours and a Pareto plot.
  Custom trials and community grades remain separate; the benchmark analyzes
  recorded diagnostics and does not launch new simulations.
- Repair concurrent ledger writes, idempotent replay, reserved-CPU time limits,
  transport recovery, input validation and conversation races. Retain request-level
  usage records, native DeepSeek tool-message continuity and review evidence retrieval.
  Preserve scientific review gates, deadlines and the benchmark task pack 0.3.0.
- Connect conversation, selected study, and **Evidence & review** with shared
  navigation. Study links retain their selection across reloads, mode changes,
  and monitor Back/Forward navigation.
- Return from study details to the owning conversation, and prepare continuations
  there by default. Standalone CLI studies and read-only inspection remain available.
- Guard study rendering and continuation dialogs against stale requests, newer
  navigation, and repeated submission. Clarify that simulation output alone is
  not an independently accepted scientific finding.
- Release pending continuation previews when navigating away, so a stalled old
  request cannot block a new action. Ignore its late reply even after returning
  to the original route; retain the currently open dialog.
- Use shared light/dark logo artwork in the workspace and monitor, with SVG/ICO
  favicons, accessible home links and packaged font attribution. Keep assets
  self-contained and preserve the existing content-security policy.
- Make the README and documentation entry points workspace-first, move terminal
  automation into a dedicated guide, and group dated reports in an archive index.
  Simplify contributor setup and checks, and keep release facts in the changelog
  and acceptance records.

## 0.5.3rc4 (preview) — 2026-10-02

- Integrate the independent rc3 audit with its reproducible fixes and regression
  tests. Acquire the SQLite write transaction before reading the ledger head;
  concurrent writers now preserve the event hash chain. Compare canonical JSON
  for idempotent replay and index campaign event heads and incremental replay.
- Scale per-process CPU-time allowances by explicitly reserved CPUs, preventing
  threaded experiments from being killed before their wall-time allowance expires.
  This does not impose CPU affinity or an aggregate MPI process-tree quota.
- Reconcile only the requested worker receipt during targeted polling, while
  preserving full reconciliation for admission and reservations. Avoid sending
  remaining input chunks after a checksum-verified completed-upload acknowledgement.
- Preserve uncertain execution state after malformed worker replies, distinguish
  worker RPC object results from valid scalar bootstrap results, and improve
  research-client transport errors.
- Stream provider usage logs while retaining request accounting fields. Reject
  non-finite numbers, missing nested required inputs and invalid durations before
  persistent side effects. Avoid overflow when mapping finite extreme parameters.
- Fix stale conversation navigation, wrong-conversation submissions, draft loss,
  duplicate benchmark submission and retry/button state. Clear SSH passwords when
  closing the editor and report API connection save failures inline.
- Add shared workspace/monitor styling, keyboard skip links, accessible labels,
  reduced-motion support and bounded scrolling dialogs. Main page layouts are
  retained; this is a modest interface polish pass.
- Reconcile installation, permissions, native-agent and research documentation
  with current behavior. Qualify historical reconnection conclusions against their
  registered tolerance band without changing original scientific records.
- Keep minimal as the default and retain existing research strategy, review gates,
  completion rules, benchmark task pack 0.3.0 and recorded model measurements.
  No new live-model or long scientific campaign is claimed by this release.
- Explicitly exclude installed dependencies and local environments/state from
  source distributions, including when building from a Git worktree.

## 0.5.3rc3 — 2026-10-01

- Add separate finish-time and cost ranked bar plots for every published task.
  Show unfinished configurations in red with recorded cost bars; omit no-inference
  configurations from public rankings;
  plot comparable completed profiles on an upper-left-preferred cost–time Pareto
  chart with an observed frontier and model-effort connections.

- Present a maintained official benchmark edition by default, with two task tabs,
  explicit time and cost ranks, input/output API tariffs, model search and effort
  filters. Keep prior qualifications in audit records and current contributed/local trials
  in their own comparison groups.
- Plot API-equivalent cost versus task time with dashed lines connecting model
  effort settings; preserve partial receipt bounds and labelled AGY estimates.
- Recover a separate valuation ledger from saved usage counters without changing
  host grades, and export a standalone read-only leaderboard page without model calls.

- Add a task-scoped benchmark leaderboard with pass-rate uncertainty, separate
  actual reported spend and API token estimates, failure-inclusive cost/time per
  success, and descriptive Pareto comparisons after repeated trials.
- Redesign Benchmarks with task cards, comparison groups, time/cost rankings,
  a cost/time plot, graded-trial import, private-field-free summary export,
  dated pricing references and a linked methodology. Remove pilot/unranked panels
  and the completion/time view from the public page. Model colours are distinct;
  outlined frontier points replace connections between different models.
- Preserve trial identity during regrading and report the agent that actually
  performed benchmark turns, with request-level usage where available.
- Expose `max` reasoning effort in native launch contracts and the workspace
  selector, allowing supported models to be compared at each effort setting.
- Add fresh timed native/API model trials, arbitrary custom model IDs, a visible
  Run your model dialog, campaign progress, and portable sanitized grade bundles.
- Repair equal-radius tracer interpolation in independently versioned task pack
  0.2.0 and float32 intermediate rounding in 0.3.0; preserve affected qualification
  grades as unranked records and verify precision with independent scalar integrals.
- Preserve cumulative AGY usage without double counting and partial native Grok
  receipts; expose native `ultra` reasoning effort where supported.
- Ship actual host grade bundles and a community submission directory, keeping
  contributor-declared measurements in separate comparison groups.
- Complete an owned 42-configuration, 252-attempt sweep with five CSV attempts
  and one recorded RZ diagnostic attempt per configuration; publish the full
  result table and audited receipts. Separate no-inference quota/expiry from
  interrupted paid work, and retain usage preceding zero-counter AGY errors.
- Accept downloaded grade bundles in the CLI leaderboard command and preserve
  a selected virtualenv Python path for subsequent timed trials.

## 0.5.3rc2 (preview) — 2026-09-30

- Polish Research tools with compact independent cards and a separate details
  panel. Keep paths, diagnostics and logs accessible without expanding grid rows;
  distinguish detected local builds from unavailable managed-runtime profiles.
- Add standalone local/SSH headless numerical workers for minimal studies, with
  frozen runtime identities, CPU/RAM/GPU admission and asynchronous execution.
- Preserve job identity across lost replies, SSH interruptions and coordinator
  restarts; enforce worker deadlines and confirm descendant cancellation.
- Add the Machines workspace page, visible study pool selection, placement and
  transport status, bounded read-only source access and verified artifact retrieval.
- Simplify SSH onboarding to address and password with automatic hardware/runtime
  detection, optional advanced settings, recorded agent setup commands and independent
  30-second availability heartbeats. Polish machine cards, jobs and mobile navigation.
- Install the matching released package on headless workers instead of a fixed
  older candidate.
- Preserve pool selection when preparing continuation phases. Keep research agents
  and independent scientific review central; Simote remains optional.


## 0.5.3rc1 (preview) — 2026-09-30

First repairs from the aluminium stagnation campaign audit. Minimal remains the
default; this preview does not change worker session policy or claim scientific
improvements from a new long campaign.

- Recognize provider `402 Insufficient Balance` errors in native result envelopes.
  Pause with a credit/quota explanation and keep Resume and the original deadline.
- Explain and evaluate alternative instrument requirements as **any of**, in methods
  review, claim review, study status and the browser; FLASH or WarpX never means both.
- Bound long plan notes before evicting current evidence. Preserve references to the
  newest completed experiment, method and claim review even in small recovery briefs.
- Let methods/progress reviewers request recorded JSON excerpts through the host,
  with hash checks, bounded size and at most two retrieval rounds. Requests and failed
  retrievals cannot grant approval; record each review packet and response.
- Record builtin provider requests before agent-step aggregation, including completion
  retries, failures, native cache/reasoning usage when reported, and context sizes/hashes.
  Preserve unknown counters and avoid adding request and legacy step totals together.
- Show live request counts, worker/reviewer token breakdown, missing usage, provider
  retry time and actionable provider errors in terminal/browser views. Monetary cost
  is explicitly unavailable without billing data; no price assumptions are invented.
- Preserve native tool-call/result messages in builtin DeepSeek worker conversations,
  including private reasoning continuity. Nineteen controlled live repair trials
  informed this choice; retain the completion guard, session policy and review gates.
  Record response finish reasons, call counts and text trimming for further audits.
- Ship experimental **Simjecture Bench 0.1.0**, independently versioned CSV and
  recorded-RZ diagnostic coding tasks, portable CLI preparation/grading and Harbor
  task-format export. Verify varied numerical holdouts, saved outputs, input hashes
  and numerical plot data; keep scientific claim approval separate.
- Add a visible Benchmarks workspace entry for preparation with the chosen agent
  and independent grading after delivery. Preparation makes no provider request.
  Timed framework trials use the external runner; interactive chat is exploratory.
- Document the matched MiMo 2.6 Flash/Pro and DeepSeek V4.1 Flash pilot, including
  cache usage, continuation/setup differences and limits of single-trial evidence.

See [audit and next phases](docs/research/stagnation-deep-audit-20260929.md) and
[preview scope](docs/testing/0.5.3rc1-acceptance.md), and
[adapter benchmark](docs/testing/native-api-adapter.md).

## 0.5.2 — 2026-09-29

Stable release of the conversation-first research workspace tested in rc1/rc2,
plus continuation, steering, review recovery and the ITER diagnostics pack.
Minimal mode remains the default; structured/frontier modes remain selectable.
The versioned installer preserves existing research data and older program folders.

- Add an optional ITER diagnostics/data pack with pinned CHERAB/Raysect,
  CHERAB-ITER/IMAS extensions and IMAS tools. Install/check from the CLI or GUI;
  run a visible, monitored numerical demo with plots. Add source-based agent
  guidance and separate setup entries for JOREK, SOLPS-ITER and DINA-PS.

- Offer Prepare directly or Prepare with agent from the continuation dialog.
  Chat preparation carries parent context across turns and lets the agent draft
  the brief and select inherited files without losing lineage or instruments.
- Add Continue investigation and Send guidance to study cards and the experiment
  monitor. Review a linked phase's brief, selected inherited files, model and new
  budget before launch; retain the original study and evidence status.
- Snapshot continuation context with verified hashes and immutable parent lineage.
  Add CLI continuation and advisory steering; show queued/checkpoint delivery in
  the web interface and include guidance in independent review packets.
- Detect empty/truncated built-in review replies, record finish reasons and usage,
  and use bounded recovery with a larger output allocation and a DeepSeek
  non-thinking retry. Back off repeated invalid oversight without granting approval.
- Reconcile expired deadlines/dead supervisors in live status and write final
  reports when a supervisor exits through an external error.

## 0.5.2rc2 (preview) — 2026-09-27

- Provision scientific compilers, MPI, HDF5 and other prerequisites in managed
  environments for the included tools. Preserve diagnostic logs and validate the
  installed runtime using the selected execution backend before reporting success.
- Verify all five one-click tools from empty runtime directories, real agent-assisted
  FLASH and WarpX CUDA builds, GPU execution, and browser uploads of licensed source.
- Handle restricted root installations with a dedicated non-root account, safe
  launchers, failed-install retry and upgrade rollback.
- Make the autonomous research screen follow preparation, proposal, execution and
  results. Return finished reports to the interactive agent without interrupting
  active work; preserve queued delivery across restarts and link explanations to evidence.
- Support follow-up studies in the same conversation with separate briefs and reports.
  Remove duplicate navigation labels and collapse routine workspace metadata.
- Accept source archive uploads up to 64 MiB. Keep installation commands separate
  from simulations, support checks for registered custom tools, and reject runtimes
  whose host paths or interpreter symlinks cannot work in the execution backend.

- Keep installation skills readable while runtimes are incomplete; retry the
  pinned Singularity-EOS source fetch after transient transport failures and
  populate its required ports-of-call dependency. Package a relocatable Python
  runtime when using uv-managed Python, avoiding broken sandbox symlinks. Incomplete runtimes with missing
  declared identity files are not listed as installed.
- Require an explicit completion handoff after DeepSeek text-only progress replies,
  continuing tools instead of marking promises as completed answers. Bound repeated
  protocol failures and retain usage accounting for completion-check requests.
- Move routine workspace controls and execution status into the left sidebar,
  remove the redundant top bar, and make execution warnings dismissible with
  expandable diagnostics. Keep conversation-blocking notices prominent.
- Use draggable sidebar edges and compact chevron tabs instead of text hide/show
  buttons. Drag to the outer edge to collapse, pull or click the tab to reopen,
  and retain panel widths and collapsed state across reloads.
- Replace source-path dialogs for FLASH and WarpX CUDA with **Install with agent**,
  opening prepared setup conversations that reference the bundled deployment skills.
- Prefer Bubblewrap, with a checked PRoot cooperative fallback for namespace-restricted
  hosts running under a dedicated non-root account. Show a dismissible sidebar warning
  about the lack of filesystem/network security isolation; retain explicit backend
  choices and immutable study execution modes. Use the selected backend for tool checks.
- Show failed tool installations directly on catalogue cards, including tools
  that are not yet installed. Bootstrap checksummed Micromamba for WarpX CPU
  and separate solver provisioning from experiment-sandbox readiness.
- Support DeepSeek thinking-mode tool choice and plain-text final answers. Keep
  required provider reasoning metadata in private session storage and preserve
  it when resuming a conversation, without displaying it in chat or activity.
- Clarify SSH forwarding when a local port is already occupied.
- Show only simulations in the left sidebar. Separate Simulations and Commands
  into right-side tabs with independent selections, counts and links; incoming
  commands no longer open the simulation monitor.

## 0.5.2rc1 (preview) — 2026-09-27

- Add a Linux/WSL one-command installer with checksummed release bundles, automatic
  Python/uv setup, a persistent launcher, SSH forwarding guidance and separate version/data folders.
- Add the conversation-first research workspace with optional compatible API setup,
  auto-detected native CLIs, per-conversation agent/model controls and agent-prepared studies.
- Keep named simulation folders and live logs beside conversations; link interactive
  runs, figures, files and autonomous studies with a resizable side monitor.
- Render equations, highlighted code and saved figures; add larger typography, persistent
  light/dark themes and confirmed conversation/folder deletion with active-run guards.
- Preserve scroll position and expanded details during live refreshes.
- Discover existing FLASH applications and WarpX CPU/GPU builds, including native-input
  versus Python-binding availability; expose shipped research skills to browser workers.
- Resume native chat sessions and retain structured API history per conversation/model/
  connection. Never reuse worker sessions for independent review.
- Remove the default interactive-turn time ceiling, show public progress and recent tools,
  and retain user-selected autonomous/simulation deadlines. Clarify interruptions and
  preserve job statuses; discourage untracked temporary simulation
  runs, and include an HDF5 reader in the workspace environment.
- Accept an independently reviewed negative answer as completion when the study's
  selected policy is `answer`; retain the existing `repair` policy.

## 0.5.1 — 2026-09-26

- Update bundled FLASH and Python experiment skills with guided-study/HDF5 lessons,
  mode-correct interfaces, pilot interpretation and acceptance-rule checks.

- Preserve classic instrument access across assignment rollover; retain role and branch scope.
- Require explicit methods-review prerequisites and reject conditional approval; distinguish
  timing/parity pilots from scientific evidence.
- Surface output eligibility annotations to review without forcing metadata-only solver reruns.
- Check explicit numerical repair bounds for empty intersections before execution.
- Cancel through the complete durable job store, report unknown outcomes, and continue cleanup
  when one job fails cancellation.
- Document the guided MiMo v2.6 Pro / DeepSeek V4.1 Flash comparison, including tool-protocol,
  duration and usage limitations; refresh the README around current modes and trust boundaries.
- Restore guided anchors in all native study modes, with a separate model-free readiness run
  and instrument-scoped review that cannot authorize hypothesis evidence.
- Add explicit non-root PRoot cooperative execution for hosts without Linux namespaces;
  keep Bubblewrap the default and never silently weaken isolation.
- Retry transient provider failures with interruptible backoff until the original deadline;
  pause authentication, permission and exhausted-quota failures for operator attention.

- Make experiment journaling and bounded context delivery automatic in minimal mode,
  following AIDE's controller-managed pattern. Add budget-limited checkpoint synthesis
  with receipt-bound citations and no authority over scientific acceptance.

- Add optional evidence-linked research notes, preserved corrections, discriminating
  test plans and experiment lineage, informed by autoresearch/AIDE source inspection.
- Resume from a bounded research brief and generate a machine-readable attempt ledger;
  compare hash-verified result metrics without replacing missing values with zeros.

- Add source-bound methods review for new instrument-backed minimal studies,
  optional immutable instrument requirements, and append-only registration of new builds.
- Recover native sessions that repeat intentions without work; add independent progress
  review, bounded host checkpoints and immediate handoff of durable review requests.
- Separate exploration from evidence and compact review documents from hashed binary
  outputs; detect changed inputs, dead workers and questionable result fields.
- Generate a live host evidence ledger with missing-case coverage, budget warnings,
  review status and incomplete token-accounting indicators.
- Support operator-authorized read-only solver-source inspection and useful build
  diagnostics. Record the reconnection-run audit and live MiMo validation results.

## 0.5.0 — 2026-09-21

- Default new native-agent studies to minimal, with structured and frontier
  selectable in the CLI, browser and TUI. Mode and backend are separate choices;
  DSH/API remain explicitly labelled legacy routes. Existing records retain their mode.
- Preserve active counterexample search, minimal-change repair rationale,
  branching hypothesis ancestry and fresh prospective validation in the smaller service.
- Add live terminal activity, job/review counts and remaining budget; project
  minimal evidence and hypothesis trees into the browser and terminal interface.
- Preserve deadlines across pause/resume, surface provider failures as resumable
  states, and verify numerical-worker identity before cancellation.
- Make the launch package usable with native agent logins without installing DSH;
  retain an optional `setup.sh --with-dsh` path.
- Retain measured limitations: simple-task follow-ups completed faster but used
  more tokens; the previous hard FLASH trial did not establish superiority to a plain agent.

## 0.4.0 — 2026-09-20

- Updated the bundled DSH integration to the tested `0.1.5-rc.2` runtime,
  including current session, tool-call, prompt and structured-output APIs.
  The Python release and DSH bundle now share version `0.4.0`.
- Enabled native web search, page retrieval, shell, filesystem, skills,
  workflows and configured plugins for research agents. Scientific calls retain
  role restrictions; independent judges retain their frozen-case isolation.
- Separated the native research workspace from authoritative campaign files.
  Upgrades start a fresh `.research-v1` conversation, reconcile existing kernel
  state, and preserve older conversations. Built-in DSH file/shell policies
  protect records; arbitrary installed plugins remain trusted process code.
- Added `read_workspace_image` for bounded PNG, JPEG and WebP image inspection
  through MCP, with dimensions and content hashes. Inspection is not evidence
  acceptance and requires a vision-capable model.
- Extended the Simote scientific tool catalog for image reads. Matching Simote
  changes add AGY workers and judges; Simote remains a separate optional app.
- Added real-runtime DSH tests for role isolation, context pruning, V2/V3 log
  migration, durable-job recovery and complete CLI/MCP pause/resume behavior.
- Verified native search, fetch, file writing and image inspection with real
  DeepSeek API calls on non-simulation research tasks.
- Added a Linux launch bundle containing the wheel, source distribution,
  matching DSH profile, setup/launch scripts and SHA-256 checksums.

## 0.3.2 — 2026-09-09

- Added `simjecture-call`, a one-shot JSON transport for trusted supervisors,
  including Simote's SSH bridge, with sandbox readiness probing and durable
  campaign recovery.
- Added persistent, claim-scoped scientific role assignments with tool filters,
  operation budgets, idempotent retries, session tracking, and validated handoffs.
  Independent adjudication continues to use the existing evidence and claim gates.
- Documented the optional Simote campaign workspace and Codex/Grok role workflow.
- Included a hashed audit extract and offline verifier for a live Codex/Grok
  integration campaign. This validates the transport and scientific role workflow
  on a finite Euler error-bound claim; it is not a new scientific discovery.
- Bundled built-in capability descriptors in wheels and discover them alongside
  packaged skills, so installed deployments can use the same resource catalog.
- Clarified the distinction between authored Python source and upstream
  observation data when declaring experiment inputs.

## 0.3.1 — 2026-08-30

- Added equation-of-state capabilities for atoMEC, Singularity-EOS, and M-ANEOS, with a shared `eos` skill that records each code's model limits.
- Added an Optab opacity-table capability and `opacity` skill. Optab is documented as an abundance-consuming table generator, not an EOS solver.
- Added `simjecture install` bootstraps for the EOS and opacity profiles, matching the WarpX CPU provisioning path.
- FLASH install accepts an operator-owned `--repository` Git remote. Simjecture never ships a FLASH URL; a Git-ignored overlay can store local setup defaults.

## 0.3.0 — 2026-08-27

- Added FLASH 4.8 2D compressible resistive-MHD application capability, commissioning protocol, and rank/timing calibrations.
- Added sealed directory inputs in execution sandbox with recursive deterministic manifest hashing and read-only container mounting.
- Clarified child claim evidence lineage and stale scientific execution binding protections.
- Added a FLASH 2D Resistive-MHD island-coalescence demonstration with figures
  generated from the guided HDF5 anchor, a real Web UI capture, and an
  explicitly labelled campaign audit. The root interval is falsified; the
  repair branch remains open because its evidence lineage did not close.
- Added the `flash-demo` optional dependency for HDF5-backed figure
  regeneration.
- Enhanced Web UI test suite with proxy isolation.

## 0.2.2 — 2026-08-24

- Fixed a process-lifecycle race where the supervisor that launched a short
  durable job could observe the child after exit but before `Popen.poll()`
  receipted it, incorrectly recording `outcome_unknown` instead of the known
  terminal result.
- Made the release workflow install the sandbox runtime and locked test
  environment, then run lint and the full deterministic test suite before any
  distribution can be uploaded to PyPI.

## 0.2.1 — 2026-08-23

- Extracted a model-independent campaign kernel while preserving the existing
  hypothesis graph, evidence contracts, commissioning, sandbox, capability,
  provenance, and claim-closure rules.
- Added a strict DeepSeek Harness profile backed by 21 native MCP scientific
  tools, with generic execution and delegation surfaces disabled.
- Split the DSH reasoning loop into a persistent, compact Lead Scientist and
  fresh claim-scoped Falsifier/Experimenter, Repair Scientist, and tool-free
  Judge sessions. Role-specific tool filters, mutation guards, structured
  handoffs, and kernel rechecks prevent a child from silently exceeding its
  scientific assignment.
- Moved durable job waiting beneath the model-facing tool call. Simulations are
  submitted once, read-only status checks no longer consume model turns, and
  cancellation leaves the job recoverable rather than resubmitting it.
- Added one-step-delayed, model-free context elision for completed large tool
  exchanges and oversized results. Deterministic receipts shrink the active
  model surface while the full append-only DSH log and campaign artifacts remain
  intact; semantic compaction stays at 50% for the tested DeepSeek route.
- Added an ordinary-Python experiment skill that separates `run_python` from
  named capability execution, records exact JSON validation checks, and avoids
  capability-only commissioning fields in NumPy/SciPy contracts.
- Clarified that `observation_sufficient` records contract compliance rather
  than self-certified scientific support. Falsifier handoffs and Judge
  preparation now require closure-eligible evidence before adjudication, which
  prevents a sufficient verdict from being persisted against an unclosable
  claim.
- Added idempotent detached simulation jobs, verified cancellation, bounded
  status reports, single-writer enforcement, and authenticated worker receipts
  that recover known outcomes after an MCP restart without rerunning work.
- Added a lifetime root-campaign lease, restart-discoverable jobs and budgets,
  cumulative active-time accounting, and durable cancellation after supervisor
  restart. Custom skill and capability discovery roots replay in workers.
- Validated the official DSH MCP client against the Python bridge and the
  release-pinned CUDA WarpX/openPMD capability.
- Shipped the pinned DSH profile inside the Python wheel and added
  `simjecture dsh-profile` so installed deployments can pack the exact bundle.

## 0.1.1 — 2026-08-22

- Added a dependency-free, localhost-only browser interface with an interactive
  scientific hypothesis graph, claim/evidence inspector, live activity,
  simulation artifacts, terminal conclusions, and token/resource summaries.
- Added `simjecture web`, recent-campaign discovery, browser-based campaign
  launch, and verified pause/resume/stop controls. A per-session control token,
  same-origin checks, loopback-only binding, and contained artifact delivery
  keep the local control surface narrow.
- Extracted hypothesis and validation-claim projections into a shared,
  UI-neutral module so the web interface and Textual dashboard preserve the
  same scientific semantics.
- Kept the durable campaign files authoritative: the browser is a live
  projection and never treats model prose as claim status or fabricates a
  scientific completion percentage.
- Added the enforced Falsifier → Scientist → Judge loop: prospective evidence
  falsifies the active claim, a typed `repairs` successor must accommodate the
  decisive counterexample, and an independent adjudication must accept bounded
  support before completion.
- Kept auxiliary formulas and estimator checks out of the scientific hypothesis
  tree by default, and strengthened continuous-domain adjudication so finite
  grids alone cannot establish universal or strict-monotonicity claims.
- Made direct `simjecture mvp` processes appear live in the browser through the
  durable runner lock, not only through Web/TUI supervisor records.
- Reduced plain-Python prompt overhead while preserving the full commissioning
  protocol for installed capabilities, compacted old authored actions without
  changing the durable transcript, enabled official DeepSeek JSON responses,
  and exposed provider-coverage diagnostics for literature searches.
- Made the Web interface the primary interactive client. The optional Textual
  dashboard remains supported in maintenance mode for SSH and browserless use.

## 0.1.0 — 2026-08-15

- Added a read-only MVP run monitor and headless `status` / `watch` commands.
  A missing report is incomplete, not running. `watch` Ctrl-C stops the viewer
  only.
- Added an optional Textual dashboard (`uv sync --extra tui`) that attaches to
  a run directory, launches through `--hypothesis-file`, and can cancel a
  verified child process. Audit artifacts remain authoritative; no fabricated
  scientific completion percentage is shown.
- Added action-boundary pause/resume through `operator_input/control.json`,
  headless `pause`/`resume`, and verified detach/reattach via supervisor
  records. Pause does not use SIGSTOP and does not write a terminal report.
- Made resume replay every structured MVP option, enforce one runner per output
  directory, and preserve the cumulative wall-time envelope across sessions.
  Automatic replay refuses external writable/configuration paths rather than
  trusting paths supplied by an imported run artifact.
- Bound attached-run controls to PID, process start time, exact command line,
  and output directory. Stored hypothesis, instruction, and guided inputs are
  contained and content-addressed; conflicting launches cannot overwrite them.
- Rendered hypotheses, claims, logs, and artifacts as literal terminal text,
  moved cancellation waits off the UI thread, and corrected long-watch,
  historical-heartbeat, and terminal-finish projections.
- Split the dashboard's flat claim list into a scientific hypothesis tree and
  validation claims linked to the selected hypothesis. A complete audit-ledger
  view remains available for every scientific, instrument, diagnostic, and
  control claim.
- Projected provider token usage from durable assistant transcript records.
- Added the domain-neutral natural-language hypothesis sandbox.
- Added prospective evidence contracts, claim-level provenance, commissioned
  capability execution, and guarded claim closure.
- Added durable model and simulator actions with restart and replay semantics.
- Added an optional release-pinned WarpX CPU/CUDA capability and diagnostic
  skill system.
- Added analytic, electrostatic PIC, nonlinear Landau, reaction-diffusion, and
  two-dimensional collisionless GEM evaluation records.
- Added curated Sphinx/MyST documentation, citation metadata, release licensing,
  contribution guidance, and private-first publication infrastructure.
- Made JSON evidence validation treat equal finite integer and floating-point
  values consistently while preserving Boolean type separation.
- Bounded capability runtime-integrity scans to standard package metadata roots,
  avoiding repeated whole-runtime filesystem walks.
- Made sandboxed Python commands use the harness's locked interpreter and
  read-only scientific package set, including NumPy, SciPy, Matplotlib, and
  pandas, without exposing the host home or user site.
- Added idempotent `install` profiles and a read-only, JSON-capable `doctor` for
  the core scientific stack and release-pinned WarpX CPU/CUDA capabilities.
- Added self-contained, integrity-checked Gray–Scott and collisionless GEM
  records that can be inspected without an API key or simulator runtime.

This release is an auditable research prototype of the evidence harness and
recorded campaigns. It does not claim unrestricted scientific problem solving.
Independently confirmed new results, and use of the same tooling in further
simulation-gated fields, are the next step.
