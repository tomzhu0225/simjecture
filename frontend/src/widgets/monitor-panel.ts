import type { SimulationFile, SimulationJob, WorkspaceProject } from "../../types/api-workspace.d.ts";
import { $, el } from "../shared/dom.ts";

export interface MonitorSimulationFile extends SimulationFile {
  name: string;
  role?: string;
}

export interface MonitorJob extends Omit<SimulationJob, "files" | "console_logs"> {
  name: string;
  files?: MonitorSimulationFile[];
  console_logs?: MonitorSimulationFile[];
}

export interface MonitorProject extends Omit<WorkspaceProject, "simulations"> {
  id: string;
  simulations?: MonitorJob[];
}

export interface WorkspaceMonitorDeps {
  api: <T = Record<string, unknown>>(
    path: string,
    payload?: unknown,
    options?: { signal?: AbortSignal },
  ) => Promise<T>;
  project: () => MonitorProject | null;
  link: (projectId: string, params?: Record<string, string>) => string;
  notify: (message: unknown, error?: boolean) => void;
  readonly: () => boolean;
}

export interface WorkspaceMonitorInstance {
  render(
    project: MonitorProject | null | undefined,
    options?: { skipUpdate?: boolean; signal?: AbortSignal },
  ): void;
  open(
    id: string,
    options?: { reveal?: boolean; signal?: AbortSignal },
  ): Promise<void> | undefined;
  update(options?: { force?: boolean; signal?: AbortSignal }): Promise<void>;
  destroy(): void;
}

export interface WorkspaceMonitorFactory {
  create(deps: WorkspaceMonitorDeps): WorkspaceMonitorInstance;
}

type MonitorPanelKind = "simulations" | "commands";
const PANELS: readonly MonitorPanelKind[] = ["simulations", "commands"];

export function createWorkspaceMonitorFactory(): WorkspaceMonitorFactory {
  return {
    create({ api, project, link, notify, readonly }: WorkspaceMonitorDeps): WorkspaceMonitorInstance {
      let currentProject: string | null = null;
      let selected: Record<MonitorPanelKind, string | null> = {
        simulations: null,
        commands: null,
      };
      let announced = new Set<string>();
      const controllers: Record<MonitorPanelKind, AbortController | null> = {
        simulations: null,
        commands: null,
      };
      const reqSeq: Record<MonitorPanelKind, number> = {
        simulations: 0,
        commands: 0,
      };
      let detailRevision: Record<MonitorPanelKind, string> = {
        simulations: "",
        commands: "",
      };
      const detailCache = new Map<string, { job: MonitorJob; observedSig: string }>();
      let visibleCounts: Record<MonitorPanelKind, number> = {
        simulations: 50,
        commands: 50,
      };
      let listRevision = "";
      let subagentRevision = "";
      const listeners = new AbortController();

      const isSwarmJob = (job: MonitorJob | null | undefined): boolean => Boolean(job?.swarm_id);
      const panelFor = (job: MonitorJob): MonitorPanelKind =>
        job.kind === "command" ? "commands" : "simulations";
      const prefixFor = (panel: MonitorPanelKind): string =>
        panel === "commands" ? "command" : "simulation";
      const isAbortErr = (err: unknown): boolean =>
        (err instanceof DOMException && err.name === "AbortError") ||
        (err instanceof Error && err.name === "AbortError");
      const observedSigFor = (job: MonitorJob): string =>
        JSON.stringify([
          job.status,
          job.kind,
          Boolean(job.live),
          job.elapsed_seconds ?? null,
          job.output ?? null,
          job.error ?? null,
          job.files?.length ?? null,
          job.console_logs?.length ?? null,
        ]);
      const isRightInspectorCollapsed = (): boolean => {
        const root = typeof document !== "undefined" ? document.documentElement : null;
        if (!root) return false;
        if (typeof root.hasAttribute === "function" && root.hasAttribute("data-right-collapsed")) {
          return root.getAttribute?.("data-right-collapsed") !== "false";
        }
        return root.getAttribute?.("data-right-collapsed") === "true";
      };
      const isPanelVisible = (panel: MonitorPanelKind, activeTabOverride?: string): boolean => {
        if (isRightInspectorCollapsed()) return false;
        const inspector = $("research-inspector");
        if (inspector?.hidden) return false;
        if (inspector?.dataset?.inspectorMode === "study") return false;
        const tabs = $<HTMLElement & { active?: string }>("inspector-tabs");
        if (!tabs) return false;
        const active = activeTabOverride ?? tabs.active ?? tabs.getAttribute?.("active") ?? "";
        return active === panel;
      };

      function clearPanelDetail(panel: MonitorPanelKind): void {
        const container = $(`${prefixFor(panel)}-detail`);
        if (!container) return;
        detailRevision[panel] = "";
        if (!container.dataset.job && container.querySelector(".monitor-empty")) return;
        container.replaceChildren(
          SimjectureI18n.text(
            el("p", undefined, "monitor-empty"),
            panel === "commands"
              ? "workspace.noCommandSelected"
              : "workspace.noSimulationSelected",
          ),
        );
        delete container.dataset.job;
        container.scrollTop = 0;
      }

      function open(
        id: string,
        { reveal = true, signal }: { reveal?: boolean; signal?: AbortSignal } = {},
      ): Promise<void> | undefined {
        const p = project();
        const job = p?.simulations?.find((j) => j.id === id && !isSwarmJob(j));
        if (!p || !job) return undefined;
        const panel = panelFor(job);
        if (reveal) window.WorkspacePanels?.set("right", false);
        selected[panel] = id;
        detailRevision[panel] = "";
        const tabs = $<HTMLElement & { active?: string }>("inspector-tabs");
        if (tabs) {
          tabs.setAttribute("active", panel);
          tabs.active = panel;
        }
        render(p, { skipUpdate: true });
        return updatePanel(panel, { force: true, signal });
      }

      const subagents = $<HTMLDetailsElement>("subagent-panel");
      document.addEventListener(
        "pointerdown",
        (event) => {
          if (subagents?.open && !subagents.contains(event.target as Node | null)) {
            subagents.open = false;
          }
        },
        { signal: listeners.signal },
      );
      document.addEventListener(
        "keydown",
        (event) => {
          if (event.key !== "Escape" || !subagents?.open) return;
          if (subagents.contains(document.activeElement)) $("subagent-toggle")?.focus();
          subagents.open = false;
        },
        { signal: listeners.signal },
      );
      $("inspector-tabs")?.addEventListener(
        "wa-tab-show",
        (event) => {
          const name = (event as CustomEvent<{ name?: string }>).detail?.name;
          for (const panel of PANELS) {
            if (name && name !== panel && controllers[panel]) {
              controllers[panel]?.abort();
              controllers[panel] = null;
            }
          }
          if (name === "simulations" || name === "commands") {
            updatePanel(name, { activeTabOverride: name }).catch((e: unknown) => {
              if (!isAbortErr(e)) notify(e instanceof Error ? e.message : String(e), true);
            });
          }
        },
        { signal: listeners.signal },
      );
      let collapseObserver: MutationObserver | null = null;
      if (
        typeof MutationObserver === "function" &&
        typeof document !== "undefined" &&
        document.documentElement
      ) {
        collapseObserver = new MutationObserver(() => {
          if (isRightInspectorCollapsed()) return;
          for (const panel of PANELS) {
            if (isPanelVisible(panel)) {
              updatePanel(panel).catch((e: unknown) => {
                if (!isAbortErr(e)) notify(e instanceof Error ? e.message : String(e), true);
              });
            }
          }
        });
        collapseObserver.observe(document.documentElement, {
          attributes: true,
          attributeFilter: ["data-right-collapsed"],
        });
      }

      function renderSubagents(p: MonitorProject, jobs: MonitorJob[], fresh: boolean): void {
        if (!subagents) return;
        const tasks = jobs.filter((job) => job.subagent && !isSwarmJob(job)).reverse();
        const revision = JSON.stringify([
          p.id,
          tasks.map((j) => [j.id, j.kind, j.name, j.status]),
        ]);
        if (revision === subagentRevision) return;
        subagentRevision = revision;
        subagents.hidden = tasks.length === 0;
        if (fresh) subagents.open = true;
        const activeCount = tasks.filter((j) => ["queued", "running"].includes(j.status)).length;
        const countEl = $("subagent-count");
        if (countEl) {
          SimjectureI18n.content(
            countEl,
            activeCount
              ? SimjectureI18n.message("workspace.subagents.activeCount", { count: activeCount })
              : tasks.length,
          );
        }
        const list = $("subagent-list");
        if (!list) return;
        const rows = new Map(
          Array.from(list.children).map((a) => [(a as HTMLElement).dataset.id || "", a as HTMLAnchorElement]),
        );
        let cursor: ChildNode | null = list.firstChild;
        for (const job of tasks) {
          let row = rows.get(job.id);
          if (!row) {
            row = el("a", undefined, "subagent-row");
            row.dataset.id = job.id;
            row.append(el("span"), el("small"));
            row.addEventListener("click", () => {
              subagents.open = false;
              window.WorkspacePanels?.set("right", false);
            });
          }
          row.href = link(p.id, {
            view: "interactive",
            [job.kind === "command" ? "command" : "simulation"]: job.id,
          });
          if (row.firstChild) row.firstChild.textContent = job.name;
          if (row.lastChild instanceof Element) {
            SimjectureI18n.bindText(row.lastChild, () =>
              SimjectureI18n.label(job.status, job.status.replaceAll("_", " ")),
            );
          }
          row.dataset.status = job.status;
          if (row !== cursor) list.insertBefore(row, cursor);
          cursor = row.nextSibling;
        }
        while (cursor) {
          const next = cursor.nextSibling;
          cursor.remove();
          cursor = next;
        }
      }

      function render(
        p: MonitorProject | null | undefined,
        { skipUpdate = false, signal }: { skipUpdate?: boolean; signal?: AbortSignal } = {},
      ): void {
        if (!p) return;
        const jobs = (p.simulations || []).filter((job) => !isSwarmJob(job));
        if (currentProject !== p.id) {
          currentProject = p.id;
          detailCache.clear();
          for (const panel of PANELS) {
            controllers[panel]?.abort();
            controllers[panel] = null;
            reqSeq[panel] += 1;
          }
          if (subagents) subagents.open = false;
          $("subagent-list")?.replaceChildren();
          selected = { simulations: null, commands: null };
          announced = new Set(jobs.map((j) => j.id));
          detailRevision = { simulations: "", commands: "" };
          visibleCounts = { simulations: 50, commands: 50 };
          listRevision = "";
          subagentRevision = "";
          for (const panel of PANELS) {
            clearPanelDetail(panel);
            const listEl = $(`${prefixFor(panel)}-list`);
            if (listEl) listEl.scrollTop = 0;
          }
        }

        const simulations = jobs.filter((j) => panelFor(j) === "simulations");
        const simCount = $("simulation-count");
        const cmdCount = $("command-count");
        if (simCount) {
          SimjectureI18n.content(simCount, simulations.length);
          simCount.dataset.count = String(simulations.length);
        }
        if (cmdCount) {
          SimjectureI18n.content(cmdCount, jobs.length - simulations.length);
          cmdCount.dataset.count = String(jobs.length - simulations.length);
        }
        const sidebarSims = $("sidebar-simulations");
        if (sidebarSims) sidebarSims.hidden = !simulations.length;

        for (const panel of PANELS) {
          const entries = jobs.filter((j) => panelFor(j) === panel);
          if (!entries.some((j) => j.id === selected[panel])) {
            selected[panel] =
              [...entries].reverse().find((j) => j.live)?.id || entries.at(-1)?.id || null;
          }
          if (!selected[panel]) {
            clearPanelDetail(panel);
          }
        }

        const newJobs = jobs.filter((job) => !announced.has(job.id));
        renderSubagents(p, jobs, newJobs.some((job) => job.subagent));
        for (const job of newJobs) announced.add(job.id);
        const fresh = newJobs.filter((job) => job.kind === "simulation" && !job.subagent).at(-1);
        if (fresh) {
          selected.simulations = fresh.id;
          detailRevision.simulations = "";
          const tabs = $<HTMLElement & { active?: string }>("inspector-tabs");
          if (tabs) {
            tabs.setAttribute("active", "simulations");
            tabs.active = "simulations";
          }
        }

        const nextList = JSON.stringify([
          p.id,
          selected,
          visibleCounts,
          jobs.map((j) => [j.id, j.name, j.status, j.kind]),
        ]);
        if (nextList !== listRevision) {
          listRevision = nextList;
          const simList = $("simulation-list");
          const cmdList = $("command-list");
          const sideList = $("sidebar-run-list");
          const listScroll: Record<MonitorPanelKind, number> = {
            simulations: simList?.scrollTop || 0,
            commands: cmdList?.scrollTop || 0,
          };
          const sidebarScroll = sideList?.scrollTop || 0;
          sideList?.replaceChildren();
          simList?.replaceChildren();
          cmdList?.replaceChildren();
          const shown: Record<MonitorPanelKind, number> = { simulations: 0, commands: 0 };
          for (const job of [...jobs].reverse()) {
            const panel = panelFor(job);
            const inPage = shown[panel]++ < visibleCounts[panel];
            if (!inPage && job.id !== selected[panel]) continue;
            const a = el(
              "a",
              undefined,
              `simulation-item ${job.id === selected[panel] ? "selected" : ""}`,
            );
            a.href = link(p.id, {
              [panel === "commands" ? "command" : "simulation"]: job.id,
              view: "interactive",
            });
            const dot = el("span", undefined, `run-dot ${job.status}`);
            const label = el("span", job.name);
            const status = el(
              "small",
              SimjectureI18n.live(() =>
                SimjectureI18n.label(job.status, job.status.replaceAll("_", " ")),
              ),
            );
            a.append(dot, label, status);
            $(`${prefixFor(panel)}-list`)?.append(a);
            if (panel === "simulations" && sideList && sideList.children.length < 5) {
              const b = a.cloneNode(true) as HTMLAnchorElement;
              b.className = "sidebar-run";
              const small = b.querySelector("small");
              if (small) {
                SimjectureI18n.bindText(small, () =>
                  SimjectureI18n.label(job.status, job.status.replaceAll("_", " ")),
                );
              }
              b.onclick = () => window.WorkspacePanels?.set("right", false);
              sideList.append(b);
            }
          }
          for (const panel of PANELS) {
            const remaining = shown[panel] - visibleCounts[panel];
            if (remaining <= 0) continue;
            const more = el(
              "button",
              SimjectureI18n.live(() =>
                SimjectureI18n.t(
                  panel === "commands" ? "ui.show-more-commands" : "ui.show-more-simulations",
                  { p0: Math.min(50, remaining) },
                ),
              ),
              "quiet load-more-runs",
            );
            more.type = "button";
            more.onclick = () => {
              visibleCounts[panel] += 50;
              render(project());
            };
            $(`${prefixFor(panel)}-list`)?.append(more);
          }
          if (simList) simList.scrollTop = listScroll.simulations;
          if (cmdList) cmdList.scrollTop = listScroll.commands;
          if (sideList) sideList.scrollTop = sidebarScroll;
        }
        if (!skipUpdate) {
          update({ signal }).catch((e: unknown) => {
            if (!isAbortErr(e)) notify(e instanceof Error ? e.message : String(e), true);
          });
        }
      }

      async function update({
        force = false,
        signal,
      }: { force?: boolean; signal?: AbortSignal } = {}): Promise<void> {
        await Promise.all(PANELS.map((panel) => updatePanel(panel, { force, signal })));
      }

      function renderFiles(
        container: HTMLElement | null,
        job: MonitorJob,
        p: MonitorProject,
        identifier: string,
      ): void {
        if (!container) return;
        const revision = JSON.stringify([
          job.kind,
          job.native,
          job.files,
          job.console_logs,
          job.file_provenance,
        ]);
        if (container.dataset.revision === revision) return;
        const inputsOpen = container.querySelector<HTMLDetailsElement>(".run-inputs")?.open || false;
        const logsOpen = container.querySelector<HTMLDetailsElement>(".run-console-logs")?.open || false;
        container.dataset.revision = revision;
        container.replaceChildren();
        const shared =
          job.file_provenance === "shared" || (job.kind === "command" && !job.file_provenance);
        const command = job.kind === "command";
        const inputs = new Set(job.inputs || []);
        const rows = (job.files || []).map((file) => ({
          ...file,
          role: file.role || (shared ? "shared" : inputs.has(file.name) ? "input" : "output"),
        }));

        const appendFiles = (
          target: HTMLElement,
          entries: MonitorSimulationFile[],
          previews: boolean,
        ) => {
          for (const file of entries) {
            const row = el("div");
            row.dataset.file = file.name;
            const source = `simulation:${identifier}/${file.name}`;
            if (previews) {
              const figure = window.WorkspaceRich?.figure?.(source, file.name, p);
              if (figure) row.append(figure);
            }
            const a = el("a", file.name, "file-row");
            const href = window.WorkspaceRich?.artifactURL?.(source, p, false);
            if (href) a.href = href;
            row.append(a);
            if (!file.name.startsWith("__console__/") && window.WorkspaceFiles?.open) {
              const viewBtn = el(
                "button",
                SimjectureI18n.message("workspace.files.viewInline"),
                "sim-file-view-btn",
              );
              viewBtn.type = "button";
              viewBtn.onclick = () => {
                window.WorkspaceFiles?.open?.(file.name, {
                  source: shared ? "files" : "simulation",
                  simulation: shared ? null : identifier,
                });
              };
              row.append(viewBtn);
            }
            if (file.role === "modified_input") {
              row.append(
                el("small", SimjectureI18n.message("ui.changed-from-the-copied-input"), "field-help"),
              );
            }
            target.append(row);
          }
        };

        const outputs = el("div", undefined, shared ? "run-shared-files" : "run-outputs");
        outputs.append(
          el(
            "h4",
            SimjectureI18n.live(() =>
              shared
                ? SimjectureI18n.t("ui.conversation-files-shared")
                : command
                  ? SimjectureI18n.t("ui.command-outputs")
                  : SimjectureI18n.t("ui.run-outputs"),
            ),
          ),
          el(
            "p",
            SimjectureI18n.live(() =>
              shared
                ? SimjectureI18n.t(
                    "ui.this-job-used-the-shared-project-folder-these-files-are-not-specific",
                  )
                : command
                  ? SimjectureI18n.t("ui.files-retained-from-this-command-s-isolated-workspace")
                  : SimjectureI18n.t("ui.files-created-or-changed-in-this-simulation-s-workspace"),
            ),
            "field-help",
          ),
        );
        const results = rows.filter((file) => file.role !== "input");
        appendFiles(outputs, results, !shared);
        if (!results.length) {
          outputs.append(
            el(
              "p",
              SimjectureI18n.live(() =>
                shared
                  ? SimjectureI18n.t("ui.no-project-files-listed")
                  : SimjectureI18n.t("ui.no-run-outputs-saved-yet"),
              ),
              "field-help",
            ),
          );
        }
        container.append(outputs);

        if (job.console_logs?.length) {
          const logs = el("details", undefined, "run-console-logs");
          logs.open = logsOpen;
          logs.append(el("summary", SimjectureI18n.message("ui.complete-console-logs")));
          appendFiles(logs, job.console_logs, false);
          container.append(logs);
        }

        const copied = rows.filter((file) => file.role === "input");
        if (copied.length) {
          const details = el("details", undefined, "run-inputs");
          details.open = inputsOpen;
          details.append(
            el(
              "summary",
              SimjectureI18n.live(() => SimjectureI18n.t("ui.copied-inputs", { p0: copied.length })),
            ),
            el(
              "p",
              SimjectureI18n.message(
                "ui.conversation-files-copied-when-this-run-started-they-can-include-rep",
              ),
              "field-help",
            ),
          );
          if (job.file_provenance === "paths_only") {
            details.append(
              el(
                "p",
                SimjectureI18n.message(
                  "ui.this-older-run-recorded-input-paths-only-changes-to-those-input-file",
                ),
                "field-help",
              ),
            );
          }
          appendFiles(details, copied, false);
          container.append(details);
        }
      }

      async function updatePanel(
        panel: MonitorPanelKind,
        {
          force = false,
          signal,
          activeTabOverride,
        }: { force?: boolean; signal?: AbortSignal; activeTabOverride?: string } = {},
      ): Promise<void> {
        const p = project();
        const identifier = selected[panel];
        if (!p || !identifier) {
          clearPanelDetail(panel);
          return;
        }
        const projectId = p.id;
        const observed = p.simulations?.find((j) => j.id === identifier && !isSwarmJob(j));
        if (!observed) {
          clearPanelDetail(panel);
          return;
        }
        const panelVisible = isPanelVisible(panel, activeTabOverride);
        const cacheKey = `${projectId}/${identifier}`;
        const nextObservedSig = observedSigFor(observed);
        const cached = detailCache.get(cacheKey);
        const needsFetch =
          panelVisible &&
          !observed.native &&
          (!cached || Boolean(observed.live) || cached.observedSig !== nextObservedSig);

        if (force && controllers[panel]) {
          controllers[panel]?.abort();
          controllers[panel] = null;
        }
        if (needsFetch && !force && controllers[panel]) return;
        const controller = new AbortController();
        if (needsFetch) controllers[panel] = controller;
        const seq = ++reqSeq[panel];
        const onCallerAbort = () => controller.abort();
        if (signal) {
          if (signal.aborted) {
            controller.abort();
          } else {
            signal.addEventListener("abort", onCallerAbort, { once: true });
          }
        }
        try {
          if (controller.signal.aborted) return;
          const job = observed.native
            ? observed
            : needsFetch
              ? await api<MonitorJob>(
                  `simulation?id=${encodeURIComponent(projectId)}&simulation=${encodeURIComponent(identifier)}`,
                  undefined,
                  { signal: controller.signal },
                )
              : cached?.job ?? observed;
          if (
            seq !== reqSeq[panel] ||
            controller.signal.aborted ||
            project()?.id !== projectId ||
            selected[panel] !== identifier
          ) {
            return;
          }
          if (needsFetch) {
            detailCache.set(cacheKey, { job, observedSig: nextObservedSig });
          }
          const revision = JSON.stringify([
            projectId,
            identifier,
            job.status,
            job.kind,
            Boolean(job.live),
            job.elapsed_seconds ?? null,
            job.output || "",
            job.files,
            job.console_logs,
            job.file_provenance,
            job.error || "",
            readonly(),
          ]);
          if (revision === detailRevision[panel]) return;
          detailRevision[panel] = revision;
          const container = $(`${prefixFor(panel)}-detail`);
          if (!container) return;
          const key = `${projectId}/${identifier}`;
          if (container.dataset.job !== key) {
            container.replaceChildren();
            container.dataset.job = key;
            const header = el("div", undefined, "run-heading");
            header.append(el("h3", job.name), el("span", "", "run-state"));
            const meta = el("div", undefined, "run-meta");
            meta.append(
              el("span", "", "run-elapsed"),
              el(
                "span",
                job.native
                  ? SimjectureI18n.message("ui.cli-managed-command")
                  : job.subagent
                    ? SimjectureI18n.message("workspace.subagents.isolated")
                    : SimjectureI18n.message("ui.interactive-exploration"),
              ),
            );
            const command = el("details");
            command.append(
              el("summary", SimjectureI18n.message("ui.command-location")),
              el("pre", job.command || ""),
              el(
                "code",
                SimjectureI18n.live(
                  () => job.work_directory || SimjectureI18n.t("ui.conversation-files"),
                ),
              ),
            );
            const title = el("div", undefined, "console-heading");
            title.append(el("span", SimjectureI18n.message("ui.live-console")));
            const stop = el(
              "button",
              SimjectureI18n.live(() =>
                panel === "commands"
                  ? SimjectureI18n.t("ui.stop-command")
                  : SimjectureI18n.t("ui.stop-run"),
              ),
              "quiet stop-run",
            );
            stop.type = "button";
            stop.onclick = async () => {
              stop.disabled = true;
              try {
                const res = await api<{ message?: string }>("stop-simulation", {
                  project: projectId,
                  simulation: identifier,
                });
                notify(res.message || "");
                detailCache.delete(cacheKey);
                detailRevision[panel] = "";
                await updatePanel(panel, { force: true });
              } catch (e) {
                notify(e instanceof Error ? e.message : String(e), true);
              } finally {
                if (!stop.hidden) stop.disabled = readonly();
              }
            };
            title.append(stop);

            const classify = el(
              "button",
              SimjectureI18n.live(() =>
                panel === "commands"
                  ? SimjectureI18n.t("ui.move-to-simulations")
                  : SimjectureI18n.t("ui.move-to-commands"),
              ),
              "quiet classify-run",
            );
            classify.type = "button";
            classify.onclick = async () => {
              classify.disabled = true;
              try {
                const liveJob =
                  project()?.simulations?.find((j) => j.id === identifier) || job;
                const kind = liveJob.kind === "command" ? "simulation" : "command";
                const updated = await api<MonitorJob>("classify-simulation", {
                  project: projectId,
                  simulation: identifier,
                  kind,
                });
                if (project()?.id === projectId) {
                  const current = project();
                  if (current && current.simulations) {
                    current.simulations = current.simulations.map((j) =>
                      j.id === identifier ? updated : j,
                    );
                  }
                  selected[panel] = null;
                  detailCache.delete(cacheKey);
                  render(current, { skipUpdate: true });
                  location.hash = link(projectId, { view: "interactive", [kind]: identifier });
                  await open(identifier);
                }
                notify(
                  kind === "simulation"
                    ? SimjectureI18n.message("ui.moved-to-simulations")
                    : SimjectureI18n.message("ui.moved-to-commands"),
                );
              } catch (e) {
                notify(e instanceof Error ? e.message : String(e), true);
              } finally {
                classify.disabled = readonly();
              }
            };
            title.append(classify);

            const output = el("pre", "", "live-console");
            SimjectureI18n.attribute(output, "aria-label", () =>
              panel === "commands"
                ? SimjectureI18n.t("ui.command-console")
                : SimjectureI18n.t("ui.simulation-console"),
            );
            container.append(
              header,
              meta,
              command,
              title,
              output,
              el("div", undefined, "simulation-files"),
            );
            container.scrollTop = 0;
          }

          const statusEl = container.querySelector<HTMLElement>(".run-state");
          if (statusEl) {
            SimjectureI18n.content(
              statusEl,
              SimjectureI18n.live(() =>
                SimjectureI18n.label(job.status, job.status.replaceAll("_", " ")),
              ),
            );
            statusEl.className = `run-state ${job.status}`;
          }
          const elapsed = container.querySelector<HTMLElement>(".run-elapsed");
          if (elapsed) {
            if (job.live && job.created_at) {
              elapsed.dataset.elapsed = String(job.created_at);
              const secs = Math.max(0, Math.floor(Date.now() / 1000 - Number(job.created_at)));
              SimjectureI18n.bindText(elapsed, () =>
                secs < 60
                  ? SimjectureI18n.t("ui.live-elapsed-s", { p0: secs })
                  : SimjectureI18n.t("ui.live-elapsed-m-s", {
                      p0: Math.floor(secs / 60),
                      p1: secs % 60,
                    }),
              );
            } else {
              delete elapsed.dataset.elapsed;
              SimjectureI18n.bindText(elapsed, () =>
                job.elapsed_seconds === undefined
                  ? ""
                  : SimjectureI18n.t("ui.s-elapsed", { p0: Math.floor(job.elapsed_seconds) }),
              );
            }
          }
          const stop = container.querySelector<HTMLButtonElement>(".stop-run");
          if (stop) {
            stop.hidden = !job.live || Boolean(job.native);
            stop.disabled = readonly();
          }
          const classify = container.querySelector<HTMLButtonElement>(".classify-run");
          if (classify) {
            classify.hidden = Boolean(job.native) || readonly();
            classify.disabled = readonly();
          }
          const output = container.querySelector<HTMLElement>(".live-console");
          if (output) {
            const pinned =
              !output.textContent ||
              output.scrollHeight - output.scrollTop - output.clientHeight < 30;
            const scroll = output.scrollTop;
            const rawText = job.output || job.error;
            if (rawText) {
              const cleaned = rawText.replace(/\x1b\[[0-?]*[ -/]*[@-~]/g, "");
              if (output.textContent !== cleaned) {
                SimjectureI18n.content(output, cleaned);
                output.scrollTop = pinned ? output.scrollHeight : scroll;
              }
            } else {
              SimjectureI18n.bindText(output, () =>
                panel === "commands"
                  ? SimjectureI18n.t("ui.waiting-for-command-output")
                  : SimjectureI18n.t("ui.waiting-for-simulation-output"),
              );
            }
          }
          renderFiles(
            container.querySelector<HTMLElement>(".simulation-files"),
            job,
            p,
            identifier,
          );
        } catch (error) {
          if (!controller.signal.aborted && !signal?.aborted && seq === reqSeq[panel]) {
            throw error;
          }
        } finally {
          if (signal) signal.removeEventListener("abort", onCallerAbort);
          if (controllers[panel] === controller) controllers[panel] = null;
        }
      }

      function destroy(): void {
        listeners.abort();
        collapseObserver?.disconnect();
        collapseObserver = null;
        detailCache.clear();
        for (const panel of PANELS) {
          controllers[panel]?.abort();
          controllers[panel] = null;
        }
      }

      return { render, open, update, destroy };
    },
  };
}
