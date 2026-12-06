import type { WaSplitPanelElement } from "../../types/webawesome.d.ts";
import { SmartPoller } from "../shared/poller.ts";
import { initAccountUi, renderAccount, renderHosting } from "./account.ts";
import {
  agentControls,
  agentPayload,
  getAgentWrite,
  getConversationAgentSelection,
  initAgentPickerUi,
  renderAgent,
  sameAgentSelection,
  saveConversationAgent,
} from "./agent-picker.ts";
import { initBenchmarksHostUi, refreshBenchmarks } from "./benchmarks-host.ts";
import { initMachinesUi, refreshMachines } from "./machines.ts";
import {
  formatLiveElapsed,
  formatLiveIdleSince,
  initProjectsUi,
  openProject,
  reloadProjects,
  renderProject,
  renderProjects,
  send,
} from "./projects.ts";
import { followRoute, initRouterUi, mode, projectLink, view } from "./router.ts";
import { initSettingsUi, renderSettings } from "./settings.ts";
import {
  $,
  action,
  api,
  h,
  isAbortError,
  isHosted,
  resolveWorkspaceUrl,
  toast,
  workspaceHooks,
  ws,
  type BootstrapPayload,
  type ProjectDetail,
  type WorkspaceMonitorInstance,
} from "./state.ts";
import { initStudyControllerUi, openResearchAction, renderStudies } from "./study-controller.ts";
import { initToolsCatalogUi, pollToolProgress, refreshTools } from "./tools-catalog.ts";
import { tickToolRunTimer, toolRunning } from "./tools-core.ts";

let monitorInstance: WorkspaceMonitorInstance | null = null;
let workspaceExtensionContext: Record<string, unknown> | null = null;
let workspacePoller: SmartPoller | null = null;
let clockInterval: ReturnType<typeof setInterval> | null = null;

function buildExtensionContext(): Record<string, unknown> {
  const hostedMode = isHosted();
  return {
    hosted: hostedMode,
    state: ws(),
    readonly: () => ws().readonly,
    project: () => ws().project,
    projects: () => ws().projects,
    setProject: (p: ProjectDetail | null) => {
      ws().project = p;
    },
    settings: () => ws().settings,
    api,
    notify: toast,
    toast,
    action,
    workspaceURL: resolveWorkspaceUrl,
    refreshProject: (id?: string, signal?: AbortSignal) => h.refreshProject(id, signal),
    openProject: (id: string, signal?: AbortSignal) => h.openProject(id, signal),
    reloadProjects: (signal?: AbortSignal) => h.reloadProjects(signal),
    renderProject: (force?: boolean) => h.renderProject(force),
    view: (name: string) => h.view(name),
    setView: (name: string) => h.view(name),
    getView: () => ws().view,
    mode: (name: string) => h.mode(name),
    send: () => h.send(),
    openSimulation: (id: string | null) => monitorInstance?.open(id),
    setSwarmMode: async (nextMode: string) => {
      const select = $<HTMLSelectElement>("conversation-swarm");
      if (!select) return;
      select.value = nextMode;
      globalThis.WorkspaceComposer?.refresh("conversation");
      await saveConversationAgent("conversation");
      $("chat-input")?.focus();
    },
  };
}

const READONLY_MUTATING_SELECTOR = [
  "#quick-start button[type=submit]",
  "#chat-form button[type=submit]",
  "#brief-form button",
  "#settings-form button[type=submit]",
  "#custom-tool-form button[type=submit]",
  "#delete-form button[type=submit]",
  "#file-input",
  "#new-project",
  "#rail-new-project",
  "#check-machine",
].join(", ");

export async function boot(): Promise<void> {
  await SimjectureI18n.ready;
  const data = await api<BootstrapPayload>("bootstrap");
  const currentState = ws();
  const hostedMode = isHosted();
  currentState.token = data.control_token;
  currentState.settings = data.settings;
  if (!hostedMode) renderAccount();
  if (hostedMode && data.hosting) {
    currentState.hosting = data.hosting;
    renderHosting();
    for (const node of document.querySelectorAll<HTMLElement>('[data-view="machines"]')) {
      node.hidden = true;
    }
    for (const id of [
      "connect-research-tool",
      "tools-open-machines",
      "connection-button",
      "continuation-chat",
    ]) {
      const node = $(id);
      if (node) node.hidden = true;
    }
    const briefHours = $<HTMLInputElement>("brief-hours");
    if (briefHours) {
      if (data.hosting.wall_seconds === null) {
        briefHours.removeAttribute("max");
        briefHours.min = "0";
        briefHours.value = "0";
        const label = document.querySelector('label[for="brief-hours"]');
        if (label) {
          SimjectureI18n.content(label, SimjectureI18n.message("ui.time-budget-hours-0-unlimited"));
        }
      } else if (typeof data.hosting.wall_seconds === "number") {
        briefHours.max = String(data.hosting.wall_seconds / 3600);
        briefHours.value = briefHours.max;
      }
    }
    for (const id of [
      "execution-backend",
      "study-machines",
      "research-director",
      "study-swarm",
      "study-max-swarm-workers",
      "review-backend",
      "review-model",
      "review-effort",
    ]) {
      const node = $<HTMLInputElement | HTMLSelectElement>(id);
      if (node) node.disabled = true;
    }
    const directorInput = $<HTMLInputElement>("research-director");
    if (directorInput) {
      directorInput.checked = false;
      const directorLabel = directorInput.closest<HTMLElement>("label");
      if (directorLabel) {
        directorLabel.hidden = true;
        const help = directorLabel.nextElementSibling as HTMLElement | null;
        if (help?.classList.contains("field-help")) help.hidden = true;
      }
    }
    const studySwarm = $<HTMLInputElement>("study-swarm");
    if (studySwarm) studySwarm.checked = false;
    const maxWorkers = $<HTMLInputElement>("study-max-swarm-workers");
    if (maxWorkers) maxWorkers.value = "";
    const swarmSettings = $("study-swarm-settings");
    if (swarmSettings) swarmSettings.hidden = true;
    const policyEl = $<HTMLSelectElement>("brief-policy");
    if (policyEl) {
      policyEl.value = "answer";
      policyEl.disabled = true;
    }
    const helpEl = $("first-request-help");
    if (helpEl) {
      SimjectureI18n.bindText(helpEl, () =>
        SimjectureI18n.t("ui.the-hosted-agent-and-compute-are-ready"),
      );
      helpEl.hidden = false;
    }
    const execEl = $<HTMLSelectElement>("execution-backend");
    if (execEl) {
      execEl.replaceChildren(
        SimjectureI18n.bindText(new Option("", "trusted-template"), () =>
          SimjectureI18n.t("ui.managed-experiments"),
        ) as HTMLOptionElement,
      );
    }
    const reviewModel = $<HTMLInputElement>("review-model");
    if (reviewModel) {
      SimjectureI18n.attribute(reviewModel, "placeholder", () =>
        SimjectureI18n.t("ui.assigned-by-the-host"),
      );
    }
    const reviewHelp = $("review-agent-help");
    if (reviewHelp) window.SimjectureI18n.text(reviewHelp, "workspace.reviewHostedHelp");
    const toolsIntro = document.querySelector(".research-tools-heading .lead");
    if (toolsIntro) window.SimjectureI18n.text(toolsIntro, "workspace.hostedToolsIntro");
  }

  const reviewBackend = $<HTMLSelectElement>("review-backend");
  if (reviewBackend) {
    for (const cli of currentState.settings.clis || []) {
      if (cli.path) {
        reviewBackend.add(
          SimjectureI18n.bindText(new Option("", cli.id), () =>
            SimjectureI18n.t("ui.local-cli", { p0: cli.id }),
          ) as HTMLOptionElement,
        );
      }
    }
    reviewBackend.add(
      SimjectureI18n.bindText(new Option("", "builtin"), () =>
        SimjectureI18n.t("ui.compatible-api-connections"),
      ) as HTMLOptionElement,
    );
    reviewBackend.onchange = () => {
      const different = Boolean(
        reviewBackend.value && reviewBackend.value !== ws().project?.agent?.backend,
      );
      const reviewModel = $<HTMLInputElement>("review-model");
      if (reviewModel) {
        reviewModel.required = different;
        SimjectureI18n.attribute(reviewModel, "placeholder", () =>
          different
            ? SimjectureI18n.t("ui.model-id-for-the-selected-agent")
            : SimjectureI18n.t("ui.default-conversation-agent-model"),
        );
      }
      const reviewEffort = $<HTMLSelectElement>("review-effort");
      if (reviewEffort) {
        reviewEffort.disabled = hostedMode || ws().readonly || reviewBackend.value === "agy";
        if (reviewBackend.value === "agy") reviewEffort.value = "";
      }
    };
  }

  const execution = data.settings.execution;
  const execBackendSelect = $<HTMLSelectElement>("execution-backend");
  if (execBackendSelect) execBackendSelect.value = execution?.backend || "bubblewrap";
  let executionNoticeKey = "";
  function executionWarning(): void {
    const selectedBackend = execBackendSelect?.value || "";
    const isProcessCoop =
      execution?.backend === "process-cooperative" || selectedBackend === "process-cooperative";
    const isProotCoop =
      execution?.backend === "proot-cooperative" || selectedBackend === "proot-cooperative";
    const cooperative = isProcessCoop || isProotCoop;
    const blocked = Boolean(execution && !execution.available);
    const warningText = () => {
      if (isProcessCoop) {
        return execution?.warning
          ? SimjectureI18n.known("ui.process-cooperative-warning", execution.warning)
          : SimjectureI18n.t("ui.process-cooperative-warning");
      }
      if (isProotCoop) {
        return execution?.warning
          ? SimjectureI18n.known(
              "ui.cooperative-execution-is-not-a-security-sandbox-it-does-not-isolate-",
              execution.warning,
            )
          : SimjectureI18n.t(
              "ui.cooperative-execution-is-not-a-security-sandbox-it-does-not-isolate-",
            );
      }
      if (blocked) {
        return SimjectureI18n.t(
          "ui.isolated-experiments-cannot-run-on-this-host-cooperative-mode-needs-",
        );
      }
      return "";
    };
    const warning = warningText();
    executionNoticeKey = JSON.stringify([data.settings.machine, execution, cooperative]);
    let dismissed = false;
    try {
      dismissed =
        localStorage.getItem("simjecture-execution-notice-dismissed") === executionNoticeKey;
    } catch {
      // Ignore storage errors.
    }
    const statusBtn = $<HTMLButtonElement>("execution-status");
    const label = SimjectureI18n.live(() =>
      hostedMode
        ? SimjectureI18n.t("ui.verified-tools-ready")
        : cooperative
          ? SimjectureI18n.t("ui.limited-isolation")
          : blocked
            ? SimjectureI18n.t("ui.experiments-unavailable")
            : execution?.available
              ? SimjectureI18n.t("ui.isolated-experiments-ready")
              : SimjectureI18n.t("ui.execution-status-unchecked"),
    );
    if (statusBtn) {
      SimjectureI18n.content(statusBtn, label);
      statusBtn.disabled = !warning;
    }
    const titleEl = $("execution-warning-title");
    if (titleEl) {
      SimjectureI18n.bindText(titleEl, () =>
        cooperative
          ? SimjectureI18n.t("ui.limited-isolation")
          : SimjectureI18n.t("ui.execution-needs-setup"),
      );
    }
    const msgEl = $("execution-warning-message");
    if (msgEl) SimjectureI18n.bindText(msgEl, warningText);
    const diagEl = $("execution-warning-diagnostics");
    if (diagEl) {
      SimjectureI18n.content(
        diagEl,
        [execution?.reason, execution?.fallback_reason, execution?.fallback_unavailable]
          .filter(Boolean)
          .join("\n"),
      );
    }
    const detailsEl = $("execution-warning-details");
    if (detailsEl && diagEl) detailsEl.hidden = !diagEl.textContent;
    const warnEl = $("execution-warning");
    if (warnEl) warnEl.hidden = !warning || dismissed;
    statusBtn?.setAttribute("aria-expanded", String(!warnEl?.hidden));
  }

  const dismissWarn = $("dismiss-execution-warning");
  if (dismissWarn) {
    dismissWarn.onclick = () => {
      try {
        localStorage.setItem("simjecture-execution-notice-dismissed", executionNoticeKey);
      } catch {
        // Ignore storage errors.
      }
      const warnEl = $("execution-warning");
      if (warnEl) warnEl.hidden = true;
      $("execution-status")?.setAttribute("aria-expanded", "false");
    };
  }
  const execStatusBtn = $("execution-status");
  if (execStatusBtn) {
    execStatusBtn.onclick = () => {
      try {
        localStorage.removeItem("simjecture-execution-notice-dismissed");
      } catch {
        // Ignore storage errors.
      }
      executionWarning();
    };
  }
  execBackendSelect?.addEventListener("change", executionWarning);
  executionWarning();

  currentState.projects = data.projects;
  currentState.readonly = !data.allow_mutations;
  const extCtx = workspaceExtensionContext || buildExtensionContext();
  const orgWin = globalThis as unknown as {
    WorkspaceProjects?: { init?: (d: BootstrapPayload, ctx?: Record<string, unknown>) => void };
    WorkspaceFolders?: { init?: (ctx: Record<string, unknown>) => void };
    WorkspaceKnowledge?: { init?: (d: BootstrapPayload, ctx?: Record<string, unknown>) => void };
  };
  orgWin.WorkspaceProjects?.init?.(data, extCtx);
  orgWin.WorkspaceFolders?.init?.(extCtx);
  orgWin.WorkspaceKnowledge?.init?.(data, extCtx);
  window.WorkspaceTour?.init({
    hosting: data.hosting,
    knowledge_capabilities: data.knowledge_capabilities,
    getView: () => ws().view,
    setView: (name: string) => h.view(name),
  });
  const readonlyBanner = $("readonly");
  if (readonlyBanner) readonlyBanner.hidden = !currentState.readonly;
  renderSettings();
  renderProjects();
  await renderAgent(undefined, "home");
  if (currentState.readonly) {
    for (const control of document.querySelectorAll<HTMLButtonElement | HTMLInputElement>(
      READONLY_MUTATING_SELECTOR,
    )) {
      control.disabled = true;
    }
    const uploadLabel = document.querySelector<HTMLElement>('label[for="file-input"]');
    if (uploadLabel) {
      uploadLabel.setAttribute("aria-disabled", "true");
      uploadLabel.classList.add("is-disabled");
    }
  }
  await followRoute({ reveal: false });
}

function workspacePollIntervalMs(): number {
  const raw = (globalThis as unknown as { __SIMJECTURE_TEST_POLL_MS__?: unknown })
    .__SIMJECTURE_TEST_POLL_MS__;
  if (typeof raw === "number" && Number.isFinite(raw) && raw > 0) {
    return Math.max(25, Math.min(60000, Math.round(raw)));
  }
  const st = ws();
  return st.view === "project" && st.mode === "autonomous" && st.studyLiveActive ? 1500 : 2000;
}

function initPoller(): void {
  let ticks = 0;
  let organizationTicks = 0;
  let lastMachinesPollAt = 0;
  const hasTestInterval =
    typeof (globalThis as unknown as { __SIMJECTURE_TEST_POLL_MS__?: unknown })
      .__SIMJECTURE_TEST_POLL_MS__ === "number";

  workspacePoller?.dispose();
  workspacePoller = new SmartPoller({
    intervalMs: workspacePollIntervalMs(),
    maxBackoffMs: 15000,
    shouldPoll: () => Boolean(ws().token),
    onTick: async (signal) => {
      const currentState = ws();
      const hostedMode = isHosted();
      const org = (globalThis as unknown as {
        WorkspaceProjects?: { isInteracting?: () => boolean; render?: () => void };
      }).WorkspaceProjects;
      const knowledge = (globalThis as unknown as {
        WorkspaceKnowledge?: { renderComposer?: () => void; refresh?: () => Promise<void> };
      }).WorkspaceKnowledge;

      if (!hostedMode && ++organizationTicks % 5 === 0 && !org?.isInteracting?.()) {
        await reloadProjects(signal);
      }
      if (currentState.view === "project" && currentState.project) {
        const id = currentState.project.id;
        const projectReq = currentState.projectRequest;
        const fetchSeq = currentState.projectFetchSeq;
        const pendingAgentWrite = getAgentWrite();
        await pendingAgentWrite;
        const project = await api<ProjectDetail>(`project?id=${encodeURIComponent(id)}`, undefined, {
          signal,
        });
        if (
          ws().view === "project" &&
          ws().project?.id === id &&
          ws().projectRequest === projectReq &&
          ws().projectFetchSeq === fetchSeq
        ) {
          ws().project = project;
          renderProject();
          const convSelection = getConversationAgentSelection();
          if (
            !hostedMode &&
            pendingAgentWrite === getAgentWrite() &&
            project.agent?.model &&
            !agentControls().model?.disabled &&
            sameAgentSelection(convSelection, agentPayload()) &&
            !sameAgentSelection(convSelection, {
              project: id,
              ...project.agent,
              swarm_mode: project.swarm_mode || "off",
            })
          ) {
            await renderAgent();
          }
          org?.render?.();
          knowledge?.renderComposer?.();
          if (ws().mode === "autonomous") {
            await renderStudies({ background: true, signal });
          }
        }
      }
      if (!hostedMode && currentState.toolWatch.size) {
        await pollToolProgress(signal);
      }
      if (currentState.view === "tools" && ++ticks % (currentState.toolWatch.size ? 8 : 3) === 0) {
        await refreshTools(signal);
      }
      if (currentState.view === "machines") {
        const anyPreparing = currentState.machines.some(
          (r) => r.preparation?.status === "working",
        );
        const cadenceMs = anyPreparing
          ? 0
          : hasTestInterval
            ? Math.min(30000, workspacePollIntervalMs() * 2)
            : 30000;
        const now = Date.now();
        if (now - lastMachinesPollAt >= cadenceMs) {
          lastMachinesPollAt = now;
          await refreshMachines(signal);
        }
      }
      if (currentState.view === "benchmarks") await refreshBenchmarks(signal);
      if (currentState.view === "knowledge") await knowledge?.refresh?.();
    },
    onError: (error, consecutiveErrors) => {
      if (isAbortError(error)) return;
      if (consecutiveErrors === 1 || consecutiveErrors % 3 === 0) {
        const msg = error instanceof Error ? error.message : String(error);
        toast(
          SimjectureI18n.live(() =>
            SimjectureI18n.t("ui.connection-interrupted-your-work-stays-on-disk", { p0: msg }),
          ),
          true,
        );
      }
    },
  });
  workspacePoller.start(false);
}

function initClockTicker(): void {
  if (clockInterval !== null) clearInterval(clockInterval);
  clockInterval = setInterval(() => {
    if (typeof document === "undefined" || document.hidden) return;
    const nowSeconds = Date.now() / 1000;
    for (const element of document.querySelectorAll<HTMLElement>("[data-idle-since]")) {
      if (element.closest("[hidden]")) continue;
      const ts = Number(element.dataset.idleSince);
      if (!Number.isFinite(ts)) continue;
      SimjectureI18n.bindText(element, () => formatLiveIdleSince(ts, nowSeconds));
    }
    for (const element of document.querySelectorAll<HTMLElement>("[data-elapsed]")) {
      if (element.closest("[hidden]")) continue;
      const ts = Number(element.dataset.elapsed);
      if (!Number.isFinite(ts)) continue;
      SimjectureI18n.bindText(element, () => formatLiveElapsed(ts, nowSeconds));
    }
    const tools = ws().tools;
    if (tools.length) {
      for (const region of document.querySelectorAll<HTMLElement>("[data-tool-run]")) {
        if (region.closest("[hidden]")) continue;
        const tool = tools.find((t) => t.id === region.dataset.toolRun);
        if (tool && toolRunning(tool)) tickToolRunTimer(region, tool);
      }
    }
  }, 1000);
}

function initInspectorResize(): void {
  const narrow = matchMedia("(max-width: 1000px)");
  const sizeInspector = () => {
    const split = $<WaSplitPanelElement>("research-layout");
    if (!split) return;
    split.setAttribute("orientation", narrow.matches ? "vertical" : "horizontal");
    split.toggleAttribute("disabled", narrow.matches);
    split.setAttribute("position", narrow.matches ? "40" : "32");
    requestAnimationFrame(() => window.WorkspacePanels?.resize());
  };
  narrow.addEventListener("change", sizeInspector);
  sizeInspector();
}

function initDeleteDialog(): void {
  const cancelBtn = $("cancel-delete");
  if (cancelBtn) {
    cancelBtn.onclick = () => $<HTMLDialogElement>("delete-dialog")?.close();
  }
  const dialog = $<HTMLDialogElement>("delete-dialog");
  dialog?.addEventListener("close", () => {
    const errEl = $("delete-error");
    if (errEl) {
      SimjectureI18n.content(errEl, "");
      errEl.hidden = true;
    }
  });
  const form = $<HTMLFormElement>("delete-form");
  if (form) {
    form.onsubmit = async (event) => {
      event.preventDefault();
      const id = form.dataset.project;
      const button = $<HTMLButtonElement>("confirm-delete");
      if (!id || !button || button.disabled || ws().readonly) return;
      button.disabled = true;
      const errEl = $("delete-error");
      if (errEl) {
        SimjectureI18n.content(errEl, "");
        errEl.hidden = true;
      }
      try {
        const result = await api<{ message?: string }>("delete-project", {
          project: id,
          confirm: id,
        });
        const currentState = ws();
        if (currentState.project?.id === id) {
          currentState.project = null;
          currentState.messageRevision = "";
          currentState.preparedBriefSignature = "";
          currentState.briefSummarySignature = "";
          currentState.studyCache = {};
          currentState.studyRevisions = {};
          currentState.studyRevision = "";
          const sideSims = $("sidebar-simulations");
          if (sideSims) sideSims.hidden = true;
          if (currentState.view === "project") view("home");
        }
        $<HTMLDialogElement>("delete-dialog")?.close();
        await reloadProjects();
        if (ws().view === "collection") {
          const org = (globalThis as unknown as {
            WorkspaceProjects?: { selected?: () => string | null; select?: (id: string | null, nav: boolean) => void };
          }).WorkspaceProjects;
          org?.select?.(org.selected?.() ?? null, false);
        }
        toast(
          SimjectureI18n.live(
            () =>
              SimjectureI18n.known("ui.conversation-deleted-response", result.message || "") ||
              SimjectureI18n.t("ui.conversation-and-saved-folders-deleted"),
          ),
        );
      } catch (error) {
        if (errEl) {
          SimjectureI18n.content(errEl, error instanceof Error ? error.message : String(error));
          errEl.hidden = false;
        }
      } finally {
        button.disabled = ws().readonly;
      }
    };
  }
}

function initNavigation(): void {
  for (const item of document.querySelectorAll<HTMLElement>("[data-view]")) {
    item.onclick = () => {
      const targetView = item.dataset.view || "home";
      if (targetView === "home") {
        (globalThis as unknown as {
          WorkspaceProjects?: { setSelected?: (id: null) => void };
        }).WorkspaceProjects?.setSelected?.(null);
      }
      // User navigation supersedes an unfinished route, including its pending fetches.
      location.hash = targetView;
      view(targetView);
    };
  }
  const railToggle = $("rail-toggle");
  if (railToggle) railToggle.onclick = () => $("left-sidebar-toggle")?.click();
  const railNew = $("rail-new-project");
  if (railNew) railNew.onclick = () => $("new-project")?.click();

  let lastRouteHash = location.hash;
  const dispatchRoute = () => {
    const nextHash = location.hash;
    if (nextHash === lastRouteHash && !ws().routing) {
      // Allow explicit hashchange re-entries if hash changed since last dispatch.
      return;
    }
    lastRouteHash = nextHash;
    followRoute().catch((e) => {
      if (!isAbortError(e)) toast(e instanceof Error ? e.message : String(e), true);
    });
  };
  window.addEventListener("hashchange", () => {
    lastRouteHash = location.hash;
    followRoute().catch((e) => {
      if (!isAbortError(e)) toast(e instanceof Error ? e.message : String(e), true);
    });
  });
  window.addEventListener("popstate", dispatchRoute);
}

export function startWorkspace(): void {
  initAccountUi();
  initRouterUi();
  initSettingsUi();
  initAgentPickerUi();
  initProjectsUi();
  initMachinesUi();
  initBenchmarksHostUi();
  initToolsCatalogUi();
  initStudyControllerUi();

  const monitorFactory = (window as unknown as {
    WorkspaceMonitor?: {
      create: (opts: Record<string, unknown>) => WorkspaceMonitorInstance;
    };
  }).WorkspaceMonitor;
  if (monitorFactory) {
    monitorInstance = monitorFactory.create({
      api,
      project: () => ws().project,
      link: projectLink,
      notify: toast,
      readonly: () => ws().readonly,
    });
  }
  workspaceHooks.getMonitor = () => monitorInstance;
  workspaceExtensionContext = buildExtensionContext();

  const extWin = window as unknown as {
    WorkspacePlugins?: { init?: (ctx: unknown) => void };
    WorkspaceFiles?: { init?: (ctx: unknown) => void };
    WorkspaceSteering?: { init?: (ctx: unknown) => void };
    WorkspaceSwarm?: { init?: (ctx: unknown) => void };
    WorkspaceWriting?: { init?: (ctx: unknown) => void };
    WorkspaceRefs?: { init?: (ctx: unknown) => void };
  };
  extWin.WorkspacePlugins?.init?.(workspaceExtensionContext);
  extWin.WorkspaceFiles?.init?.(workspaceExtensionContext);
  extWin.WorkspaceSteering?.init?.(workspaceExtensionContext);
  extWin.WorkspaceSwarm?.init?.(workspaceExtensionContext);
  extWin.WorkspaceWriting?.init?.(workspaceExtensionContext);
  extWin.WorkspaceRefs?.init?.(workspaceExtensionContext);

  initNavigation();
  initClockTicker();
  initInspectorResize();
  initDeleteDialog();
  initPoller();

  boot()
    .then(async () => {
      window.WorkspaceTour?.maybeStart();
      if (!isHosted()) {
        await refreshMachines().catch((e) => {
          if (!isAbortError(e)) toast(e instanceof Error ? e.message : String(e), true);
        });
      }
      if (ws().view !== "tools") {
        refreshTools().catch(() => {});
      }
      const query = new URLSearchParams(location.search);
      const campaign = query.get("continue-study") || query.get("steer-study");
      if (campaign) {
        const kind = query.has("continue-study") ? "continue" : "steer";
        const url = new URL(location.href);
        url.searchParams.delete("continue-study");
        url.searchParams.delete("steer-study");
        history.replaceState(null, "", url);
        await openResearchAction(campaign, kind);
      }
    })
    .catch((error) => toast(error instanceof Error ? error.message : String(error), true));
}
