import type { WaSplitPanelElement } from "../../types/webawesome.d.ts";
import { ApiError } from "../shared/api.ts";
import { SmartPoller } from "../shared/poller.ts";
import { initAccountUi, renderHostedLoginFallback } from "./account.ts";
import {
  agentControls,
  agentPayload,
  getAgentWrite,
  getConversationAgentSelection,
  initAgentPickerUi,
  sameAgentSelection,
  saveConversationAgent,
} from "./agent-picker.ts";
import { initBenchmarksHostUi } from "./benchmarks-host.ts";
import { initComputerUseUi, renderConversationComputerUse } from "./computer-use.ts";
import { initMachinesUi } from "./machines.ts";
import {
  attachmentsReady,
  closeHostedProjectStream,
  forgetChatDraft,
  formatLiveElapsed,
  formatLiveIdleSince,
  initProjectsUi,
  reloadProjects,
  syncHostedProjectStream,
  syncProjectTitleInList,
} from "./projects.ts";
import { initRouterUi, projectLink, view } from "./router.ts";
import { checkForWorkspaceUpdate, initSettingsUi } from "./settings.ts";
import { initShowcaseUi, renderSidebarShowcases } from "./showcase.ts";
import {
  $,
  action,
  api,
  h,
  isAbortError,
  isHosted,
  isProjectReadonly,
  resolveWorkspaceUrl,
  toast,
  workspaceHooks,
  ws,
  type BootstrapPayload,
  type ProjectDetail,
  type WorkspaceMonitorInstance,
} from "./state.ts";
import { initStudyControllerUi, openResearchAction } from "./study-controller.ts";
import { initToolsCatalogUi } from "./tools-catalog.ts";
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
    readonly: () => isProjectReadonly(),
    project: () => ws().project,
    renderConversationComputerUse,
    composerReady: (id: string) => !ws().loadingProjectId && attachmentsReady(id),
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
    newConversation: (collectionId?: string | null) =>
      h.newConversation({ collection: collectionId ?? null }),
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
  "#home-file-input",
  "#new-project",
  "#rail-new-project",
  "#check-machine",
].join(", ");

export async function boot(): Promise<void> {
  const [, data] = await Promise.all([SimjectureI18n.ready, api<BootstrapPayload>("bootstrap")]);
  const currentState = ws();
  const hostedMode = isHosted();
  currentState.token = data.control_token;
  currentState.settings = data.settings;
  if (!hostedMode) h.renderAccount();
  if (hostedMode && data.hosting) {
    currentState.hosting = data.hosting;
    h.renderHosting();
    if (data.hosting.permissions?.writing) {
      (window as unknown as { WorkspaceWriting?: { enableForHost?: () => void } })
        .WorkspaceWriting?.enableForHost?.();
    }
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
    const studyToolsEl = $<HTMLSelectElement>("study-tools");
    if (studyToolsEl) {
      studyToolsEl.replaceChildren(
        SimjectureI18n.bindText(new Option("", "hosted-tools"), () =>
          SimjectureI18n.t("ui.all-verified-hosted-tools"),
        ) as HTMLOptionElement,
      );
      studyToolsEl.disabled = true;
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
  currentState.appVersion = typeof data.version === "string" ? data.version : "";
  currentState.showcases = Array.isArray(data.showcases) ? data.showcases : [];
  currentState.readonly = !data.allow_mutations;
  renderSidebarShowcases();
  if (typeof location !== "undefined") {
    const query = new URLSearchParams(location.search);
    const showcaseParam = query.get("showcase");
    if (showcaseParam && !location.hash.includes("project=")) {
      const cleanId = showcaseParam.startsWith("showcase:")
        ? showcaseParam
        : `showcase:${showcaseParam}`;
      const nextUrl = new URL(location.href);
      nextUrl.searchParams.delete("showcase");
      nextUrl.hash = `project=${encodeURIComponent(cleanId)}`;
      history.replaceState(null, "", nextUrl);
    }
  }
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
  h.renderSettings();
  h.renderProjects();
  await h.renderAgent(undefined, "home");
  if (currentState.readonly) {
    for (const control of document.querySelectorAll<HTMLButtonElement | HTMLInputElement>(
      READONLY_MUTATING_SELECTOR,
    )) {
      control.disabled = true;
    }
    for (const inputId of ["file-input", "home-file-input"] as const) {
      const uploadLabel = document.querySelector<HTMLElement>(`label[for="${inputId}"]`);
      if (uploadLabel) {
        uploadLabel.setAttribute("aria-disabled", "true");
        uploadLabel.classList.add("is-disabled");
      }
    }
  }
  await h.followRoute({ reveal: false });
}

export const ACTIVE_PROJECT_POLL_MS = 2000;
export const STREAMING_PROJECT_HEARTBEAT_MS = 12000;
export const IDLE_PROJECT_POLL_MS = 20000;

function configuredTestPollMs(): number | null {
  const raw = (globalThis as unknown as { __SIMJECTURE_TEST_POLL_MS__?: unknown })
    .__SIMJECTURE_TEST_POLL_MS__;
  if (typeof raw === "number" && Number.isFinite(raw) && raw > 0) {
    return Math.max(25, Math.min(60000, Math.round(raw)));
  }
  return null;
}

export function workspacePollIntervalMs(): number {
  const testPoll = configuredTestPollMs();
  if (testPoll !== null) return testPoll;
  const st = ws();
  return st.view === "project" && st.mode === "autonomous" && st.studyLiveActive
    ? 1500
    : ACTIVE_PROJECT_POLL_MS;
}

export function hasActiveProjectWork(st = ws()): boolean {
  if (st.studyLiveActive) return true;
  const project = st.project;
  if (!project) return false;
  if (project.running) return true;
  if (
    project.simulations?.some(
      (job) => job?.live || job?.status === "running" || job?.status === "queued",
    )
  ) {
    return true;
  }
  return Boolean(project.swarms?.some((swarm) => (swarm?.counts?.active || 0) > 0));
}

export function projectPollCadenceMs(
  st = ws(),
  testPollMs: number | null = configuredTestPollMs(),
  hostedMode = isHosted(),
): number {
  if (hostedMode && st.hostedStreamConnected && st.project?.running && !st.studyLiveActive) {
    return testPollMs !== null
      ? Math.min(STREAMING_PROJECT_HEARTBEAT_MS, testPollMs * 4)
      : STREAMING_PROJECT_HEARTBEAT_MS;
  }
  if (hasActiveProjectWork(st)) return 0;
  return testPollMs !== null ? Math.min(IDLE_PROJECT_POLL_MS, testPollMs * 4) : IDLE_PROJECT_POLL_MS;
}

export function hasPendingKnowledgeSources(): boolean {
  if (typeof document === "undefined" || typeof document.querySelector !== "function") {
    return false;
  }
  return Boolean(
    document.querySelector(
      "#knowledge-sources .knowledge-source-state.pending, #knowledge-sources .knowledge-source-state.indexing",
    ),
  );
}

export function shouldRunWorkspacePollTick(
  st = ws(),
  hostedMode = isHosted(),
  knowledgeIndexing?: boolean,
): boolean {
  if (!st.token || st.pollPausedAuth) return false;
  if (!hostedMode) return true;
  if (st.view === "project" && st.project && !st.project.readonly) return true;
  if (st.view === "knowledge") {
    return knowledgeIndexing ?? hasPendingKnowledgeSources();
  }
  return false;
}

export function getWorkspacePoller(): SmartPoller | null {
  return workspacePoller;
}

export function initPoller(): SmartPoller {
  let ticks = 0;
  let organizationTicks = 0;
  let lastMachinesPollAt = 0;
  let lastProjectPollAt = ws().lastProjectFetchAt || 0;
  let lastPolledProjectId = ws().project?.id || "";
  const testPollMs = configuredTestPollMs();

  workspaceHooks.pausePoller = () => {
    ws().pollPausedAuth = true;
    closeHostedProjectStream();
    workspacePoller?.stop();
  };
  workspaceHooks.resumePoller = () => {
    ws().pollPausedAuth = false;
    if (workspacePoller && !workspacePoller.isRunning) {
      workspacePoller.start(false);
    }
    const active = ws();
    if (active.view === "project" && active.project?.running) {
      syncHostedProjectStream(active.project);
    }
  };

  const isKnowledgeIndexing = (): boolean => {
    const knowledge = (globalThis as unknown as {
      WorkspaceKnowledge?: { hasActiveIndexing?: () => boolean };
    }).WorkspaceKnowledge;
    return knowledge?.hasActiveIndexing?.() ?? hasPendingKnowledgeSources();
  };

  workspacePoller?.dispose();
  workspacePoller = new SmartPoller({
    intervalMs: workspacePollIntervalMs(),
    maxBackoffMs: 15000,
    shouldPoll: () => shouldRunWorkspacePollTick(ws(), isHosted(), isKnowledgeIndexing()),
    onTick: async (signal) => {
      const currentState = ws();
      const hostedMode = isHosted();
      const org = (globalThis as unknown as {
        WorkspaceProjects?: { isInteracting?: () => boolean; render?: () => void };
      }).WorkspaceProjects;
      const knowledge = (globalThis as unknown as {
        WorkspaceKnowledge?: {
          renderComposer?: () => void;
          refresh?: () => Promise<void>;
          hasActiveIndexing?: () => boolean;
        };
      }).WorkspaceKnowledge;

      if (!hostedMode && ++organizationTicks % 5 === 0 && !org?.isInteracting?.()) {
        await h.reloadProjects(signal);
      }
      if (currentState.view === "project" && currentState.project) {
        const id = currentState.project.id;
        if (hostedMode && currentState.project.running && !currentState.sendingProjectId) {
          syncHostedProjectStream(currentState.project);
        }
        const now = Date.now();
        if (lastPolledProjectId !== id) {
          lastPolledProjectId = id;
          lastProjectPollAt = 0;
        }
        const lastKnownFetch = currentState.lastProjectFetchAt || lastProjectPollAt;
        const cadenceMs = projectPollCadenceMs(currentState, testPollMs, hostedMode);
        if (
          currentState.sendingProjectId !== id &&
          (cadenceMs === 0 || now - lastKnownFetch >= cadenceMs)
        ) {
          lastProjectPollAt = now;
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
            ws().lastProjectFetchAt = Date.now();
            lastProjectPollAt = ws().lastProjectFetchAt!;
            h.renderProject(false, signal);
            syncProjectTitleInList(project);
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
              await h.renderAgent();
            }
            org?.render?.();
            knowledge?.renderComposer?.();
            if (ws().mode === "autonomous") {
              await h.renderStudies({ background: true, signal });
            }
          }
        }
      }
      if (!hostedMode && currentState.toolWatch.size) {
        await h.pollToolProgress(signal);
      }
      if (
        !hostedMode &&
        currentState.view === "tools" &&
        ++ticks % (currentState.toolWatch.size ? 8 : 3) === 0
      ) {
        await h.refreshTools(signal);
      }
      if (currentState.view === "machines") {
        const anyPreparing = currentState.machines.some(
          (r) => r.preparation?.status === "working",
        );
        const cadenceMs = anyPreparing
          ? 0
          : testPollMs !== null
            ? Math.min(30000, testPollMs * 2)
            : 30000;
        const now = Date.now();
        if (now - lastMachinesPollAt >= cadenceMs) {
          lastMachinesPollAt = now;
          await h.refreshMachines(signal);
        }
      }
      if (!hostedMode && currentState.view === "benchmarks") await h.refreshBenchmarks(signal);
      if (currentState.view === "knowledge" && isKnowledgeIndexing()) {
        await knowledge?.refresh?.();
      }
    },
    onError: (error, consecutiveErrors) => {
      if (isAbortError(error)) return;
      const status =
        error && typeof error === "object" && "status" in error
          ? Number((error as { status?: unknown }).status)
          : 0;
      if (status === 401) {
        h.pausePoller();
        const msg = error instanceof Error ? error.message : String(error);
        toast(msg, true);
        return;
      }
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
  return workspacePoller;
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
        forgetChatDraft(id);
        const currentState = ws();
        if (currentState.project?.id === id) {
          closeHostedProjectStream({ resetCooldown: true });
          currentState.project = null;
          currentState.messageRevision = "";
          currentState.preparedBriefSignature = "";
          currentState.briefSummarySignature = "";
          currentState.studyCache = {};
          currentState.studyRevisions = {};
          currentState.studyRevision = "";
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

export function initNavigation(options?: { signal?: AbortSignal }): void {
  let lastRouteHash = location.hash;
  let suppressedHash = "";

  for (const item of document.querySelectorAll<HTMLElement>("[data-view]")) {
    item.onclick = () => {
      const targetView = item.dataset.view || "home";
      if (targetView === "home") {
        (globalThis as unknown as {
          WorkspaceProjects?: { setSelected?: (id: null) => void };
        }).WorkspaceProjects?.setSelected?.(null);
      }
      // User navigation supersedes an unfinished route, including its pending fetches.
      const normalizedHash = `#${targetView}`;
      if (location.hash !== normalizedHash) {
        if (typeof history !== "undefined" && typeof history.pushState === "function") {
          history.pushState(null, "", normalizedHash);
        } else {
          suppressedHash = normalizedHash;
          location.hash = normalizedHash;
        }
      }
      lastRouteHash = location.hash;
      h.view(targetView);
    };
  }
  const railToggle = $("rail-toggle");
  if (railToggle) railToggle.onclick = () => $("left-sidebar-toggle")?.click();
  const railNew = $("rail-new-project");
  if (railNew) railNew.onclick = () => $("new-project")?.click();

  const dispatchRoute = () => {
    const nextHash = location.hash;
    if (nextHash === lastRouteHash && !ws().routing) {
      // Allow explicit hashchange re-entries if hash changed since last dispatch.
      return;
    }
    lastRouteHash = nextHash;
    h.followRoute().catch((e) => {
      if (!isAbortError(e)) toast(e instanceof Error ? e.message : String(e), true);
    });
  };
  const listenerOpts = options?.signal ? { signal: options.signal } : undefined;
  window.addEventListener(
    "hashchange",
    () => {
      const nextHash = location.hash;
      if (suppressedHash && nextHash === suppressedHash) {
        suppressedHash = "";
        lastRouteHash = nextHash;
        return;
      }
      suppressedHash = "";
      lastRouteHash = nextHash;
      h.followRoute().catch((e) => {
        if (!isAbortError(e)) toast(e instanceof Error ? e.message : String(e), true);
      });
    },
    listenerOpts,
  );
  window.addEventListener("popstate", dispatchRoute, listenerOpts);
}

export function startWorkspace(): void {
  initAccountUi();
  initRouterUi();
  initSettingsUi();
  initComputerUseUi();
  initShowcaseUi();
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
      readonly: () => isProjectReadonly(),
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

  boot()
    .then(async () => {
      window.WorkspaceTour?.maybeStart();
      if (!isHosted()) {
        await h.refreshMachines().catch((e) => {
          if (!isAbortError(e)) toast(e instanceof Error ? e.message : String(e), true);
        });
        if (ws().view !== "tools") {
          h.refreshTools().catch(() => {});
        }
        void checkForWorkspaceUpdate(false);
      }
      initPoller();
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
    .catch((error) => {
      const msg = error instanceof Error ? error.message : String(error);
      toast(msg, true);
      if (isHosted()) {
        const loginAvailable =
          error instanceof ApiError &&
          error.data &&
          typeof error.data === "object" &&
          "login_available" in error.data
            ? Boolean((error.data as { login_available?: unknown }).login_available)
            : true;
        renderHostedLoginFallback(msg, loginAvailable);
      }
    });
}
