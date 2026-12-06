import { $, el } from "../shared/dom.ts";
import { createSwarmBoard } from "./board.ts";
import { createSwarmLauncher } from "./launcher.ts";
import { KNOWN_SWARM_STRATEGIES, SWARM_RETRYABLE_STATUSES, sanitizeBoardKind } from "./presets.ts";
import type {
  SwarmContext,
  SwarmMemberRecord,
  SwarmProjectRecord,
  SwarmRecord,
  SwarmStrategy,
  WorkspaceSwarmApi,
} from "./presets.ts";
import { renderSwarmRoster } from "./roster.ts";

export { KNOWN_SWARM_STRATEGIES, SWARM_RETRYABLE_STATUSES, sanitizeBoardKind };
export type { SwarmContext, SwarmProjectRecord, SwarmRecord, WorkspaceSwarmApi };

export function createWorkspaceSwarm(): WorkspaceSwarmApi {
  let ctx: SwarmContext | null = null;
  let initController: AbortController | null = null;
  let currentProject: string | null = null;
  let selectedSwarmId: string | null = null;
  let detailCache: SwarmRecord | null = null;
  let headerSignature = "";
  let rosterSignature = "";
  let listSignature = "";
  let lastModeSig = "";
  let detailReqSeq = 0;
  let detailController: AbortController | null = null;
  let consoleController: AbortController | null = null;
  let inspectedWorkerJob: string | null = null;
  let inspectedWorkerLog = "";
  let swarmView: "agents" | "board" = "agents";
  let workerFilter = "all";
  let objectiveExpanded = false;
  const collapsedStages = new Set<number>();

  let detailMounted = false;
  const headerSlot = el("div", undefined, "swarm-header-slot");
  const subnavSlot = el("div", undefined, "swarm-subnav-slot");
  const agentsSlot = el("div", undefined, "swarm-agents-slot");

  const board = createSwarmBoard({
    getCtx: () => ctx,
    onRefreshAfterPost: async () => {
      await updateDetail({ force: true });
    },
  });

  const launcher = createSwarmLauncher({
    getCtx: () => ctx,
    onLaunched: async (created, projectId) => {
      selectedSwarmId = created.id;
      workerFilter = "all";
      collapsedStages.clear();
      inspectedWorkerJob = null;
      inspectedWorkerLog = "";
      objectiveExpanded = false;
      detailCache = created;
      headerSignature = "";
      rosterSignature = "";
      listSignature = "";
      board.resetForSwarm(created.id);
      window.WorkspacePanels?.set("right", false);
      const tabs = $<HTMLElement & { active?: string }>("inspector-tabs");
      if (tabs) {
        tabs.setAttribute("active", "swarm");
        tabs.active = "swarm";
      }
      const proj = ctx?.project();
      if (proj && proj.id === projectId) {
        renderDetail(created, proj);
      }
      await ctx?.refreshProject(projectId);
      await updateDetail({ force: true });
    },
  });

  function isSwarmPanelVisible(): boolean {
    if (typeof document !== "undefined" && document.hidden) return false;
    const inspector = $("research-inspector");
    if (inspector?.dataset.inspectorMode === "study") return false;
    if (document.documentElement.getAttribute("data-right-collapsed") === "true") return false;
    const tabs = $<HTMLElement & { active?: string }>("inspector-tabs");
    if (!tabs) return false;
    const active = tabs.getAttribute("active") || tabs.active;
    return active === "swarm";
  }

  function ensureDetailSkeleton(host: HTMLElement): void {
    if (detailMounted && host.contains(headerSlot) && host.contains(board.section)) return;
    detailMounted = true;
    host.replaceChildren(headerSlot, subnavSlot, agentsSlot, board.section);
  }

  async function handleAfterControl(
    updated: SwarmRecord | null,
    projectId: string,
  ): Promise<void> {
    const proj = ctx?.project();
    if (updated && updated.id === selectedSwarmId) {
      detailCache = updated;
      headerSignature = "";
      rosterSignature = "";
      if (proj && proj.id === projectId) renderDetail(updated, proj);
    }
    await ctx?.refreshProject(projectId);
    await updateDetail({ force: true });
  }

  async function toggleWorkerConsole(
    projectId: string,
    member: SwarmMemberRecord,
  ): Promise<void> {
    const jobId = member.job_id;
    if (!jobId) return;
    if (consoleController) {
      consoleController.abort();
      consoleController = null;
    }
    if (inspectedWorkerJob === jobId) {
      inspectedWorkerJob = null;
      inspectedWorkerLog = "";
      rosterSignature = "";
      const proj = ctx?.project();
      if (detailCache && proj) renderDetail(detailCache, proj);
      return;
    }
    inspectedWorkerJob = jobId;
    inspectedWorkerLog =
      typeof member.output === "string" && member.output.trim() ? member.output.trim() : "";
    rosterSignature = "";
    const proj = ctx?.project();
    if (detailCache && proj) renderDetail(detailCache, proj);
    if (inspectedWorkerLog) return;

    const controller = new AbortController();
    consoleController = controller;
    try {
      const job = await ctx?.api<{ output?: string; controller_output?: string }>(
        `simulation?id=${encodeURIComponent(projectId)}&simulation=${encodeURIComponent(jobId)}`,
        undefined,
        { signal: controller.signal },
      );
      if (
        controller.signal.aborted ||
        inspectedWorkerJob !== jobId ||
        ctx?.project()?.id !== projectId
      ) {
        return;
      }
      inspectedWorkerLog = String(job?.output || job?.controller_output || "").trim();
      rosterSignature = "";
      const latestProj = ctx?.project();
      if (detailCache && latestProj) renderDetail(detailCache, latestProj);
    } catch (error) {
      if (!controller.signal.aborted) {
        ctx?.notify(error instanceof Error ? error.message : String(error), true);
      }
    } finally {
      if (consoleController === controller) consoleController = null;
    }
  }

  function renderHeaderAndSubnav(swarm: SwarmRecord, project: SwarmProjectRecord): void {
    const statusText = String(swarm.status || "running");
    const done = swarm.counts?.succeeded || 0;
    const total = swarm.counts?.total || 0;
    const strategy = String(swarm.strategy || "parallel_explore");
    const hSig = JSON.stringify([
      project.id,
      swarm.id,
      swarm.title,
      swarm.objective || "",
      statusText,
      Boolean(swarm.live),
      Boolean(swarm.legacy),
      strategy,
      swarm.max_concurrent ?? null,
      done,
      total,
      (swarm.members || []).length,
      (swarm.board || []).length,
      swarmView,
      objectiveExpanded,
      Boolean(ctx?.readonly()),
      Boolean(ctx?.hosted),
    ]);
    if (hSig === headerSignature) return;
    headerSignature = hSig;

    const header = el("div", undefined, "swarm-header-card");
    const top = el("div", undefined, "swarm-header-top");
    top.append(el("h3", swarm.title));
    if (swarm.live && !swarm.legacy && ctx && !ctx.readonly() && !ctx.hosted) {
      const activeCtx = ctx;
      const stopBtn = el("button", SimjectureI18n.message("workspace.swarm.stopSwarm"), "quiet danger-text");
      stopBtn.type = "button";
      stopBtn.onclick = () => {
        void activeCtx.action(stopBtn, async () => {
          const updated = await activeCtx.api<SwarmRecord>("swarm-control", {
            project: project.id,
            swarm: swarm.id,
            action: "stop_swarm",
          });
          await handleAfterControl(updated, project.id);
        });
      };
      top.append(stopBtn);
    }
    header.append(top);

    const statusLine = el("div", undefined, "swarm-status-line");
    const strategyLabel = KNOWN_SWARM_STRATEGIES.has(strategy as SwarmStrategy)
      ? SimjectureI18n.message(`workspace.swarm.strategy.${strategy}`)
      : strategy.replaceAll("_", " ");
    statusLine.append(
      el(
        "span",
        SimjectureI18n.live(() => SimjectureI18n.label(statusText, statusText.replaceAll("_", " "))),
        `swarm-pill ${statusText}`,
      ),
      el("span", strategyLabel, "swarm-strategy"),
    );
    if (swarm.max_concurrent != null) {
      statusLine.append(
        el("span", SimjectureI18n.message("monitor.swarmCapBadge", { cap: swarm.max_concurrent }), "swarm-pill"),
      );
    } else if ((swarm.members || []).length > 8) {
      statusLine.append(el("span", SimjectureI18n.message("workspace.swarm.uncapped"), "swarm-pill"));
    }
    statusLine.append(
      el("span", SimjectureI18n.message("workspace.swarm.progressPill", { done, total }), "swarm-progress-text"),
    );
    header.append(statusLine);

    const bar = el("div", undefined, "swarm-progress");
    bar.setAttribute("role", "progressbar");
    bar.setAttribute("aria-valuemin", "0");
    bar.setAttribute("aria-valuemax", String(total));
    bar.setAttribute("aria-valuenow", String(done));
    const fill = el("span", undefined, `swarm-progress-fill ${statusText}`);
    const progressRatio = total ? Math.max(0, Math.min(1, done / total)) : 0;
    fill.style.setProperty("--progress", String(progressRatio));
    bar.append(fill);
    header.append(bar);

    if (swarm.objective) {
      const objective = el("p", swarm.objective, "swarm-objective");
      objective.tabIndex = 0;
      objective.setAttribute("role", "button");
      objective.classList.toggle("is-expanded", objectiveExpanded);
      objective.setAttribute("aria-expanded", String(objectiveExpanded));
      const toggleObj = () => {
        objectiveExpanded = !objectiveExpanded;
        objective.classList.toggle("is-expanded", objectiveExpanded);
        objective.setAttribute("aria-expanded", String(objectiveExpanded));
      };
      objective.onclick = toggleObj;
      objective.onkeydown = (e) => {
        if (e.key === "Enter" || e.key === " ") {
          e.preventDefault();
          toggleObj();
        }
      };
      header.append(objective);
    }
    headerSlot.replaceChildren(header);

    const views: Array<["agents" | "board", string, number]> = [
      ["agents", "workspace.swarm.viewAgents", (swarm.members || []).length],
    ];
    if (!swarm.legacy) {
      views.push(["board", "workspace.swarm.viewBoard", (swarm.board || []).length]);
    }
    if (!views.some(([id]) => id === swarmView)) swarmView = "agents";
    subnavSlot.replaceChildren();
    if (views.length > 1) {
      const nav = el("div", undefined, "swarm-subnav");
      nav.setAttribute("role", "group");
      SimjectureI18n.attribute(nav, "aria-label", () => SimjectureI18n.t("workspace.swarm.tab"));
      for (const [id, key, count] of views) {
        const btn = el("button", undefined, "swarm-subnav-btn");
        btn.type = "button";
        btn.dataset.swarmView = id;
        btn.setAttribute("aria-pressed", String(swarmView === id));
        btn.append(el("span", SimjectureI18n.message(key)), el("span", String(count), "count-badge"));
        btn.onclick = () => {
          if (swarmView === id) return;
          swarmView = id;
          headerSignature = "";
          rosterSignature = "";
          renderDetail(swarm, project);
        };
        nav.append(btn);
      }
      subnavSlot.append(nav);
    }
  }

  function focusSteer(memberName: string): void {
    board.setRecipient(memberName);
    swarmView = "board";
    headerSignature = "";
    const proj = ctx?.project();
    if (detailCache && proj) renderDetail(detailCache, proj);
    board.focusInput();
  }

  function renderDetail(swarm: SwarmRecord, project: SwarmProjectRecord): void {
    const host = $("swarm-detail");
    if (!host) return;
    ensureDetailSkeleton(host);
    renderHeaderAndSubnav(swarm, project);
    const showingBoard = swarmView === "board" && !swarm.legacy;
    agentsSlot.hidden = showingBoard;
    board.sync(swarm, project, showingBoard);
    if (showingBoard) return;

    const rSig = JSON.stringify([
      project.id,
      swarm.id,
      Boolean(swarm.legacy),
      swarm.members?.map((m) => [
        m.name,
        m.role,
        m.stage ?? 0,
        m.status,
        Boolean(m.live),
        m.job_id || null,
        m.depends_on || [],
        m.handoff?.summary || "",
        m.error || "",
        typeof m.output === "string" ? m.output.length : 0,
        m.deliverables?.map((d) => d.name) || [],
      ]),
      inspectedWorkerJob,
      inspectedWorkerLog.length,
      workerFilter,
      [...collapsedStages].sort((a, b) => a - b),
      Boolean(ctx?.readonly()),
      Boolean(ctx?.hosted),
    ]);
    if (rSig === rosterSignature) return;
    rosterSignature = rSig;
    renderSwarmRoster(
      {
        getCtx: () => ctx,
        getWorkerFilter: () => workerFilter,
        setWorkerFilter: (next) => {
          workerFilter = next;
          rosterSignature = "";
          renderDetail(swarm, project);
        },
        collapsedStages,
        getInspectedJob: () => inspectedWorkerJob,
        getInspectedLog: () => inspectedWorkerLog,
        onToggleConsole: toggleWorkerConsole,
        onFocusSteer: focusSteer,
        onAfterControl: handleAfterControl,
      },
      agentsSlot,
      swarm,
      project,
    );
  }

  async function updateDetail({ force = false }: { force?: boolean } = {}): Promise<void> {
    const p = ctx?.project();
    if (!ctx || !p || !selectedSwarmId) return;
    if (!force && !isSwarmPanelVisible()) return;
    const summary = (p.swarms || []).find((s) => s.id === selectedSwarmId);
    if (!summary) return;
    if (summary.legacy) {
      detailCache = summary;
      renderDetail(summary, p);
      return;
    }
    if (
      !force &&
      detailCache &&
      detailCache.id === selectedSwarmId &&
      !summary.live &&
      summary.status === detailCache.status &&
      (summary.head_seq ?? null) === (detailCache.head_seq ?? null) &&
      JSON.stringify(summary.counts || {}) === JSON.stringify(detailCache.counts || {})
    ) {
      renderDetail(detailCache, p);
      return;
    }

    if (detailController) detailController.abort();
    const controller = new AbortController();
    detailController = controller;
    const seq = ++detailReqSeq;
    const targetId = selectedSwarmId;
    const projectId = p.id;
    try {
      const detail = await ctx.api<SwarmRecord>(
        `swarm?id=${encodeURIComponent(projectId)}&swarm=${encodeURIComponent(targetId)}`,
        undefined,
        { signal: controller.signal },
      );
      if (
        seq !== detailReqSeq ||
        controller.signal.aborted ||
        ctx.project()?.id !== projectId ||
        selectedSwarmId !== targetId
      ) {
        return;
      }
      detailCache = detail;
      renderDetail(detail, p);
    } catch (error) {
      if (!controller.signal.aborted && seq === detailReqSeq) {
        throw error;
      }
    } finally {
      if (detailController === controller) detailController = null;
    }
  }

  function render(p: SwarmProjectRecord | null | undefined): void {
    if (!p || !ctx) return;
    const swarms = p.swarms || [];
    if (currentProject !== p.id) {
      currentProject = p.id;
      selectedSwarmId = null;
      detailCache = null;
      headerSignature = "";
      rosterSignature = "";
      listSignature = "";
      swarmView = "agents";
      workerFilter = "all";
      objectiveExpanded = false;
      inspectedWorkerJob = null;
      inspectedWorkerLog = "";
      collapsedStages.clear();
      if (detailController) detailController.abort();
      if (consoleController) consoleController.abort();
      board.resetForSwarm(null);
    }

    const activeWorkers = swarms.reduce((acc, s) => acc + (s.counts?.active || 0), 0);
    const totalWorkers = swarms.reduce((acc, s) => acc + (s.counts?.total || 0), 0);
    const inspector = $("research-inspector");
    const badge = $("swarm-count");
    if (badge && inspector?.dataset.inspectorMode !== "study") {
      SimjectureI18n.content(
        badge,
        activeWorkers
          ? SimjectureI18n.message("workspace.subagents.activeCount", { count: activeWorkers })
          : String(totalWorkers),
      );
      badge.classList.toggle("is-active", activeWorkers > 0);
      badge.dataset.count = String(totalWorkers);
    }

    const isHosted = Boolean(ctx.hosted);
    const isReadonly = Boolean(ctx.readonly());
    const mode = p.swarm_mode || "off";
    const modeSig = `${isHosted}:${isReadonly}:${mode}`;
    if (modeSig !== lastModeSig) {
      lastModeSig = modeSig;
      const launchBtn = $<HTMLButtonElement>("swarm-launch-open");
      if (launchBtn) {
        launchBtn.hidden = isHosted;
        launchBtn.disabled = isReadonly || isHosted;
      }
      const emptyLaunch = $<HTMLButtonElement>("swarm-empty-launch");
      if (emptyLaunch) {
        emptyLaunch.hidden = isHosted;
        emptyLaunch.disabled = isReadonly || isHosted;
      }
      const enableBtn = $<HTMLButtonElement>("swarm-enable-mode");
      if (enableBtn) {
        enableBtn.hidden = isHosted || mode !== "off";
        enableBtn.disabled = isReadonly || isHosted;
      }
      const modeIndicator = $("swarm-mode-indicator");
      if (modeIndicator) {
        modeIndicator.hidden = isHosted || mode === "off";
        if (mode !== "off") {
          const modeKey =
            mode === "auto"
              ? "workspace.swarm.modeAutoShort"
              : KNOWN_SWARM_STRATEGIES.has(mode as SwarmStrategy)
                ? `workspace.swarm.strategy.${mode}`
                : "workspace.swarm.modeAutoShort";
          SimjectureI18n.bindText(modeIndicator, () =>
            SimjectureI18n.t("workspace.swarm.modeIndicator", { mode: SimjectureI18n.t(modeKey) }),
          );
        }
      }
    }

    if (!swarms.some((s) => s.id === selectedSwarmId)) {
      selectedSwarmId = swarms.find((s) => s.live)?.id || swarms[0]?.id || null;
      workerFilter = "all";
      collapsedStages.clear();
      inspectedWorkerJob = null;
      inspectedWorkerLog = "";
      objectiveExpanded = false;
      headerSignature = "";
      rosterSignature = "";
    }

    const sig = JSON.stringify([
      p.id,
      selectedSwarmId,
      swarms.map((s) => [s.id, s.title, s.status, s.counts]),
    ]);
    if (sig !== listSignature) {
      listSignature = sig;
      const select = $<HTMLSelectElement>("swarm-select");
      if (select) {
        select.replaceChildren();
        for (const s of swarms) {
          select.add(
            new Option(`${s.title} (${s.counts?.succeeded || 0}/${s.counts?.total || 0})`, s.id),
          );
        }
        select.hidden = swarms.length <= 1;
        if (selectedSwarmId) select.value = selectedSwarmId;
      }
      const empty = $("swarm-empty");
      const content = $("swarm-detail");
      if (empty) empty.hidden = swarms.length > 0;
      if (content) {
        content.hidden = swarms.length === 0;
        if (!swarms.length) {
          detailMounted = false;
          headerSignature = "";
          rosterSignature = "";
          content.replaceChildren();
        }
      }
    }

    if (selectedSwarmId) {
      updateDetail().catch((e: unknown) =>
        ctx?.notify(e instanceof Error ? e.message : String(e), true),
      );
    }
  }

  function init(options: SwarmContext): void {
    if (initController) initController.abort();
    initController = new AbortController();
    const { signal } = initController;
    ctx = options;
    lastModeSig = "";

    const selector = $<HTMLSelectElement>("swarm-select");
    selector?.addEventListener(
      "change",
      () => {
        selectedSwarmId = selector.value || null;
        workerFilter = "all";
        collapsedStages.clear();
        inspectedWorkerJob = null;
        inspectedWorkerLog = "";
        objectiveExpanded = false;
        headerSignature = "";
        rosterSignature = "";
        board.resetForSwarm(selectedSwarmId);
        updateDetail({ force: true }).catch((e: unknown) =>
          ctx?.notify(e instanceof Error ? e.message : String(e), true),
        );
      },
      { signal },
    );

    launcher.bind(signal);

    $("inspector-tabs")?.addEventListener(
      "wa-tab-show",
      (event) => {
        const name = (event as CustomEvent<{ name?: string }>).detail?.name;
        if (name === "swarm" && selectedSwarmId) {
          updateDetail({ force: true }).catch((e: unknown) =>
            ctx?.notify(e instanceof Error ? e.message : String(e), true),
          );
        } else if (name && name !== "swarm" && detailController) {
          detailController.abort();
        }
      },
      { signal },
    );
  }

  return {
    init,
    render,
    updateDetail,
    openLaunchDialog: () => launcher.openLaunchDialog(),
  };
}
