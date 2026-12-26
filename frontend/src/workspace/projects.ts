import { safeParseJson } from "../shared/api.ts";
import { icon } from "../shared/icons.ts";
import { renderConversationComputerUse } from "./computer-use.ts";
import {
  $,
  action,
  activityLabel,
  api,
  bytes,
  el,
  h,
  hostedStreamHooks,
  isAbortError,
  isHosted,
  isProjectReadonly,
  md,
  resolveWorkspaceUrl,
  testOverrides,
  toast,
  workspaceHooks,
  ws,
  type BootstrapPayload,
  type ProjectDetail,
  type ProjectMessage,
  type WorkspaceState,
} from "./state.ts";
import { renderAgentSwitchWarning } from "./agent-picker.ts";
import { renderShowcaseBanner, renderSidebarShowcases } from "./showcase.ts";
import { homeExamplePrompts, selectStudyTools } from "./tools-catalog.ts";

let refreshProjectController: AbortController | null = null;
let openProjectController: AbortController | null = null;
let prewarmTimer: ReturnType<typeof setTimeout> | null = null;

// i18n-technical-start: hosted live SSE stream manager state and visibility lifecycle
export const HOSTED_STREAM_ERROR_COOLDOWN_MS = 5000;
const HOSTED_STREAM_MAX_COOLDOWN_MS = 30000;

let hostedStreamSource: EventSource | null = null;
let hostedStreamProjectId: string | null = null;
let hostedStreamStateRef: WorkspaceState | null = null;
let hostedStreamErrorProjectId: string | null = null;
let hostedStreamRetryAfter = 0;
let hostedStreamErrorCount = 0;
let hostedStreamVisibilityDoc: Document | null = null;
let optimisticSendSeq = 0;

function isDocumentVisible(): boolean {
  if (typeof document === "undefined") return true;
  if (document.visibilityState === "hidden") return false;
  if (document.hidden === true) return false;
  return true;
}

function onHostedStreamVisibilityChange(): void {
  if (!isDocumentVisible()) {
    closeHostedProjectStream();
    return;
  }
  const currentState = ws();
  if (currentState.view === "project" && currentState.project?.running) {
    syncHostedProjectStream(currentState.project);
  }
}

function ensureHostedStreamVisibilityListener(): void {
  if (typeof document === "undefined" || typeof document.addEventListener !== "function") return;
  if (hostedStreamVisibilityDoc === document) return;
  if (
    hostedStreamVisibilityDoc &&
    typeof hostedStreamVisibilityDoc.removeEventListener === "function"
  ) {
    hostedStreamVisibilityDoc.removeEventListener("visibilitychange", onHostedStreamVisibilityChange);
  }
  document.addEventListener("visibilitychange", onHostedStreamVisibilityChange);
  hostedStreamVisibilityDoc = document;
}

export function closeHostedProjectStream(options?: { resetCooldown?: boolean }): void {
  if (hostedStreamSource) {
    const closing = hostedStreamSource;
    hostedStreamSource = null;
    hostedStreamProjectId = null;
    try {
      closing.close();
    } catch {
      // Ignore close errors on already-closed streams.
    }
  } else {
    hostedStreamProjectId = null;
  }
  if (hostedStreamStateRef) {
    hostedStreamStateRef.hostedStreamConnected = false;
    hostedStreamStateRef = null;
  }
  ws().hostedStreamConnected = false;
  if (options?.resetCooldown) {
    hostedStreamErrorProjectId = null;
    hostedStreamRetryAfter = 0;
    hostedStreamErrorCount = 0;
  }
}

export function resetHostedProjectStream(): void {
  closeHostedProjectStream({ resetCooldown: true });
  if (
    hostedStreamVisibilityDoc &&
    typeof hostedStreamVisibilityDoc.removeEventListener === "function"
  ) {
    hostedStreamVisibilityDoc.removeEventListener("visibilitychange", onHostedStreamVisibilityChange);
  }
  hostedStreamVisibilityDoc = null;
}

interface HostedStreamPayload {
  project_id?: string;
  running?: boolean;
  job_id?: string;
  revision?: string;
  preview?: string;
  activity?: ProjectMessage["activity"] | null;
  events?: ProjectMessage["events"];
}

function parseHostedStreamPayload(event: Event): HostedStreamPayload | null {
  const raw = (event as MessageEvent).data;
  if (raw && typeof raw === "object" && !Array.isArray(raw)) {
    return raw as HostedStreamPayload;
  }
  if (typeof raw !== "string") return null;
  const parsed = safeParseJson(raw);
  return parsed && typeof parsed === "object" && !Array.isArray(parsed)
    ? (parsed as HostedStreamPayload)
    : null;
}

function applyHostedStreamUpdate(payload: HostedStreamPayload): void {
  const currentState = ws();
  const project = currentState.project;
  if (!project || currentState.view !== "project") return;
  if (payload.project_id && payload.project_id !== project.id) return;

  const messages = Array.isArray(project.messages) ? project.messages : (project.messages = []);
  let runningMsg: ProjectMessage | undefined;
  for (let i = messages.length - 1; i >= 0; i -= 1) {
    if (messages[i]?.role === "assistant" && messages[i]?.running) {
      runningMsg = messages[i];
      break;
    }
  }
  const nowSec = Date.now() / 1000;
  let created = false;
  if (!runningMsg) {
    runningMsg = {
      role: "assistant",
      turn: payload.job_id || `live-${Date.now()}`,
      content: "",
      preview: typeof payload.preview === "string" ? payload.preview : "",
      running: true,
      started_at: nowSec,
      last_activity_at: nowSec,
      agent: project.agent,
      activity: payload.activity ?? undefined,
      events: Array.isArray(payload.events) ? payload.events : [],
    };
    messages.push(runningMsg);
    created = true;
  } else {
    if (typeof payload.preview === "string") runningMsg.preview = payload.preview;
    if ("activity" in payload) runningMsg.activity = payload.activity ?? undefined;
    if (Array.isArray(payload.events)) runningMsg.events = payload.events;
    runningMsg.last_activity_at = nowSec;
  }
  if (created || !patchRunningAssistantInPlace(project, runningMsg)) {
    currentState.messageRevision = "";
    renderMessages(project, false);
  }
}

export async function refreshActiveProject(id = ws().project?.id): Promise<ProjectDetail | null> {
  if (!id) return null;
  const updated = testOverrides.hooks?.refreshProject
    ? await h.refreshProject(id)
    : await refreshProject(id);
  if (updated) {
    const latestState = ws();
    const existingSummary = latestState.projects?.find((item) => item.id === id);
    if (existingSummary && existingSummary.running !== Boolean(updated.running)) {
      existingSummary.running = Boolean(updated.running);
      h.renderProjects();
    }
  }
  return updated;
}

export function syncHostedProjectStream(
  project: ProjectDetail | null | undefined = ws().project,
): void {
  const currentState = ws();
  const EventSourceCtor = (globalThis as unknown as { EventSource?: typeof EventSource })
    .EventSource;
  const canStream = Boolean(
    isHosted() &&
      typeof EventSourceCtor === "function" &&
      currentState.view === "project" &&
      !currentState.pollPausedAuth &&
      isDocumentVisible() &&
      project?.id &&
      project.running === true &&
      (!currentState.loadingProjectId || currentState.loadingProjectId === project.id) &&
      currentState.sendingProjectId !== project.id,
  );
  if (!canStream || !project?.id) {
    closeHostedProjectStream();
    return;
  }
  const projectId = project.id;
  if (hostedStreamSource && hostedStreamProjectId === projectId) {
    if (hostedStreamSource.readyState !== 2) return;
    closeHostedProjectStream();
  }
  if (hostedStreamSource && hostedStreamProjectId !== projectId) {
    closeHostedProjectStream({ resetCooldown: true });
  }
  if (hostedStreamErrorProjectId === projectId && Date.now() < hostedStreamRetryAfter) {
    return;
  }

  ensureHostedStreamVisibilityListener();
  const streamUrl = resolveWorkspaceUrl(
    `/api/workspace/project/stream?id=${encodeURIComponent(projectId)}`,
  );
  const source = new EventSourceCtor!(streamUrl);
  hostedStreamSource = source;
  hostedStreamProjectId = projectId;
  hostedStreamStateRef = currentState;
  currentState.hostedStreamConnected = false;

  const markConnected = (): void => {
    if (source !== hostedStreamSource) return;
    hostedStreamErrorProjectId = null;
    hostedStreamRetryAfter = 0;
    hostedStreamErrorCount = 0;
    currentState.hostedStreamConnected = true;
    ws().hostedStreamConnected = true;
    if (!currentState.lastProjectFetchAt) {
      currentState.lastProjectFetchAt = Date.now();
    }
  };

  source.addEventListener("open", markConnected);
  source.addEventListener("update", (event) => {
    if (source !== hostedStreamSource) return;
    markConnected();
    const payload = parseHostedStreamPayload(event);
    if (payload) applyHostedStreamUpdate(payload);
  });
  source.addEventListener("done", (event) => {
    if (source !== hostedStreamSource) return;
    const payload = parseHostedStreamPayload(event);
    const finishedId =
      (typeof payload?.project_id === "string" && payload.project_id) || projectId;
    closeHostedProjectStream({ resetCooldown: true });
    if (ws().view === "project" && ws().project?.id === finishedId) {
      void refreshActiveProject(finishedId).catch((err) => {
        if (!isAbortError(err)) toast(err instanceof Error ? err.message : String(err), true);
      });
    }
  });
  source.addEventListener("error", () => {
    if (source !== hostedStreamSource) return;
    hostedStreamErrorCount =
      hostedStreamErrorProjectId === projectId ? hostedStreamErrorCount + 1 : 1;
    hostedStreamErrorProjectId = projectId;
    const cooldownMs = Math.min(
      HOSTED_STREAM_MAX_COOLDOWN_MS,
      HOSTED_STREAM_ERROR_COOLDOWN_MS * 2 ** Math.min(hostedStreamErrorCount - 1, 3),
    );
    hostedStreamRetryAfter = Date.now() + cooldownMs;
    closeHostedProjectStream();
  });
  if (source.readyState === 1) markConnected();
}

hostedStreamHooks.sync = syncHostedProjectStream;
hostedStreamHooks.close = closeHostedProjectStream;
// i18n-technical-end

export const PREWARM_DEBOUNCE_MS = 250;

export function cancelScheduledPrewarm(): void {
  if (prewarmTimer !== null) {
    clearTimeout(prewarmTimer);
    prewarmTimer = null;
  }
}

export function schedulePrewarm(
  project: ProjectDetail | null | undefined,
  delayMs = PREWARM_DEBOUNCE_MS,
): void {
  cancelScheduledPrewarm();
  if (
    !project ||
    !project.id ||
    project.side_chat ||
    project.running ||
    ws().readonly ||
    isHosted()
  ) {
    return;
  }
  const projectId = project.id;
  prewarmTimer = setTimeout(() => {
    prewarmTimer = null;
    if (ws().readonly || isHosted()) return;
    const active = ws().project;
    if (active && (active.id !== projectId || active.side_chat || active.running)) return;
    void api("prewarm", { id: projectId }).catch(() => {});
  }, delayMs);
}

// i18n-technical-start: figure reference pattern for scoped message cache invalidation
const FIGURE_REFERENCE_RE =
  /(?:!\[|\.(?:png|jpe?g|gif|webp|svg)\b|simulation:|\/api\/workspace\/(?:preview|simulation-file))/i;

export function messageReferencesFigures(
  message: Pick<ProjectMessage, "content" | "links"> | null | undefined,
): boolean {
  if (!message) return false;
  if (typeof message.content === "string" && FIGURE_REFERENCE_RE.test(message.content)) {
    return true;
  }
  return Boolean(message.links?.some((link) => link?.kind === "simulation"));
}
// i18n-technical-end

export function formatLiveElapsed(startedAt: number, nowSeconds = Date.now() / 1000): string {
  const seconds = Math.max(0, Math.floor(nowSeconds - startedAt));
  return seconds < 60
    ? SimjectureI18n.t("ui.live-elapsed-s", { p0: seconds })
    : SimjectureI18n.t("ui.live-elapsed-m-s", {
        p0: Math.floor(seconds / 60),
        p1: seconds % 60,
      });
}

export function formatLiveIdleSince(ts: number, nowSeconds = Date.now() / 1000): string {
  const seconds = Math.max(0, Math.floor(nowSeconds - ts));
  return seconds < 60
    ? SimjectureI18n.t("ui.s-ago", { p0: seconds })
    : SimjectureI18n.t("ui.m-s-ago", { p0: Math.floor(seconds / 60), p1: seconds % 60 });
}

interface WorkspaceProjectsOrgApi {
  isGrouped?: (project: unknown) => boolean;
  conversationRow?: (project: unknown) => HTMLElement;
  draggable?: (node: HTMLElement, project: unknown) => void;
  render?: () => void;
  update?: (data: unknown) => void;
  selected?: () => string | null;
  setSelected?: (id: string | null | undefined) => void;
}

function projectsOrg(): WorkspaceProjectsOrgApi | undefined {
  return (globalThis as unknown as { WorkspaceProjects?: WorkspaceProjectsOrgApi }).WorkspaceProjects;
}

export function renderProjects(): void {
  const currentState = ws();
  const list = $("project-list");
  if (!list) return;
  const org = projectsOrg();
  const standalone = currentState.projects.filter((p) => !org?.isGrouped?.(p));
  if (!currentState.projects.length) {
    list.replaceChildren(
      window.SimjectureI18n.text(el("p", undefined, "muted"), "workspace.projectEmpty"),
    );
    org?.render?.();
    return;
  }
  if (!standalone.length) {
    list.replaceChildren(
      window.SimjectureI18n.text(
        el("p", undefined, "muted standalone-empty"),
        "workspace.standaloneEmpty",
      ),
    );
    org?.render?.();
    return;
  }

  const existingRows = new Map<string, HTMLElement>();
  for (const child of Array.from(list.children) as HTMLElement[]) {
    if (child.dataset.projectId) existingRows.set(child.dataset.projectId, child);
  }
  const desiredRows: HTMLElement[] = [];
  for (const project of standalone) {
    const active = project.id === (currentState.loadingProjectId || currentState.project?.id);
    const rowSig = JSON.stringify([
      project.id,
      project.name,
      Boolean(project.cli_attached),
      Boolean(project.running),
      active,
    ]);
    const existing = existingRows.get(project.id);
    if (existing && existing.dataset.projectRowSig === rowSig) {
      desiredRows.push(existing);
      continue;
    }
    let row: HTMLElement;
    if (org?.conversationRow) {
      row = org.conversationRow(project);
    } else {
      const button = el("button", undefined, "project-link");
      button.type = "button";
      SimjectureI18n.content(button, project.name);
      if (project.cli_attached) button.dataset.cliAttached = "true";
      SimjectureI18n.attribute(button, "title", () => project.name);
      button.classList.toggle("selected", active);
      if (active) button.setAttribute("aria-current", "page");
      button.onclick = () =>
        h.openProject(project.id).catch((e) =>
          toast(e instanceof Error ? e.message : String(e), true),
        );
      row = el("div", undefined, "conversation-row");
      org?.draggable?.(row, project);
      row.append(button);
    }
    row.dataset.projectId = project.id;
    row.dataset.projectRowSig = rowSig;
    desiredRows.push(row);
  }
  let cursor = list.firstChild;
  for (const node of desiredRows) {
    if (node !== cursor) list.insertBefore(node, cursor);
    cursor = node.nextSibling;
  }
  while (cursor) {
    const next = cursor.nextSibling;
    cursor.remove();
    cursor = next;
  }
  org?.render?.();
}

export async function reloadProjects(signal?: AbortSignal): Promise<void> {
  const boot = await api<BootstrapPayload>("bootstrap", undefined, { signal });
  const currentState = ws();
  currentState.projects = boot.projects;
  projectsOrg()?.update?.(boot);
  h.renderProjects();
}

export function setProjectLoadingState(loading: boolean, title = ""): void {
  const viewEl = $("view-project");
  if (viewEl) viewEl.inert = loading;
  if (viewEl?.dataset) {
    if (loading) viewEl.dataset.loading = "true";
    else delete viewEl.dataset.loading;
  }
  viewEl?.setAttribute?.("aria-busy", String(loading));
  if (!loading) return;
  const titleEl = $("project-title");
  if (titleEl && title) {
    if (typeof SimjectureI18n !== "undefined" && typeof SimjectureI18n.content === "function") {
      SimjectureI18n.content(titleEl, title);
    } else {
      titleEl.textContent = title;
    }
  }
  const messagesEl = $("messages");
  if (
    typeof document !== "undefined" &&
    messagesEl &&
    typeof messagesEl.replaceChildren === "function"
  ) {
    const placeholder = el("div", undefined, "project-loading-state");
    const spinner = el("wa-spinner");
    const labelText =
      typeof SimjectureI18n !== "undefined" && typeof SimjectureI18n.message === "function"
        ? SimjectureI18n.message("ui.loading")
        : "";
    placeholder.append?.(spinner, el("span", labelText));
    messagesEl.replaceChildren(placeholder);
  }
}

export async function openProject(id: string, signal?: AbortSignal): Promise<boolean> {
  const currentState = ws();
  const request = ++currentState.projectRequest;
  cancelScheduledPrewarm();
  openProjectController?.abort();
  const controller = new AbortController();
  openProjectController = controller;
  const effectiveSignal = signal ?? controller.signal;

  const sameProjectBefore = currentState.project?.id === id;
  if (!sameProjectBefore) {
    window.WorkspacePanels?.setMobilePane?.("conversation");
    closeHostedProjectStream({ resetCooldown: true });
    currentState.loadingProjectId = id;
    const summary =
      currentState.projects?.find((item) => item.id === id) ||
      currentState.showcases?.find((item) => item.id === id);
    setProjectLoadingState(true, summary?.name || "");
    h.view("project");
    h.renderProjects();
    if (summary && "collection" in summary && summary.collection) {
      const picker = $<HTMLSelectElement>("conversation-collection");
      if (picker) picker.value = summary.collection;
    }
  } else if (currentState.view !== "project") {
    h.view("project");
  }

  let project: ProjectDetail;
  try {
    await h.getAgentWrite();
    project = await api<ProjectDetail>(`project?id=${encodeURIComponent(id)}`, undefined, {
      signal: effectiveSignal,
    });
  } catch (error) {
    if (request === currentState.projectRequest) {
      currentState.loadingProjectId = null;
      setProjectLoadingState(false);
      if (currentState.view === "project") {
        const previous = currentState.project;
        if (previous) {
          currentState.messageRevision = "";
          h.renderProject(true);
          h.renderProjects();
          syncHostedProjectStream(previous);
        } else {
          h.view("home");
        }
        if (typeof history !== "undefined") {
          history.replaceState(null, "", previous
            ? "#" + h.projectHash(previous.id, { view: currentState.mode })
            : "#home");
        }
      }
    }
    throw error;
  }
  // A slower earlier click must not replace a newer navigation choice.
  if (request !== currentState.projectRequest) return false;
  currentState.loadingProjectId = null;
  setProjectLoadingState(false);
  const switchWarn = $("agent-switch-warning");
  if (switchWarn) switchWarn.hidden = true;
  const sameProject = currentState.project?.id === id;
  if (!sameProject) {
    (window as unknown as { SimjectureStudyLive?: { destroy?: () => void } }).SimjectureStudyLive?.destroy?.();
    for (const slotId of ["study-tab-slot", "study-swarm-slot", "study-simulations-slot"]) {
      $(slotId)?.replaceChildren?.();
    }
    currentState.studyRevisions = {};
    currentState.studyCache = {};
    currentState.studyLiveActive = false;
    currentState.studyRenderedSelection = null;
    currentState.studyRenderedStudies = "";
    h.resetReviewControls();
  }
  currentState.project = project;
  currentState.lastProjectFetchAt = Date.now();
  ++currentState.projectFetchSeq;
  projectsOrg()?.setSelected?.(project.collection);
  currentState.routeStudy = window.StudyNavigation.selected(
    project,
    sameProject ? currentState.routeStudy : null,
  );
  if (!sameProject) {
    currentState.briefDirty = false;
    currentState.briefDraft = null;
  }
  currentState.messageRevision = "";
  currentState.preparedBriefSignature = "";
  currentState.briefSummarySignature = "";
  currentState.studyRevision = "";
  currentState.launchKey = null;
  const openCliStudy = Boolean(
    !sameProject &&
      !currentState.routing &&
      project.cli_attached &&
      (!project.messages || !project.messages.length) &&
      project.studies?.length,
  );
  h.renderProject(true);
  (globalThis as unknown as { WorkspaceKnowledge?: { renderComposer?: () => void } }).WorkspaceKnowledge?.renderComposer?.();
  h.view("project");
  if (openCliStudy) h.mode("autonomous", { force: true });
  h.syncInspectorMode();
  h.renderProjects();
  if (!project.readonly) {
    await h.renderAgent();
  }
  if (request !== currentState.projectRequest || currentState.project?.id !== id) return false;
  if (currentState.mode === "autonomous" && !openCliStudy && !currentState.routing) {
    await h.renderStudies();
  }
  const active = request === currentState.projectRequest && currentState.project?.id === id;
  if (active && !project.readonly) {
    syncHostedProjectStream(currentState.project ?? project);
    schedulePrewarm(currentState.project ?? project);
  }
  return active;
}

export function syncProjectTitleInList(project: ProjectDetail | null | undefined): boolean {
  if (!project?.id || !project.name) return false;
  const existing = ws().projects?.find((item) => item.id === project.id);
  if (!existing || existing.name === project.name) return false;
  existing.name = project.name;
  h.renderProjects();
  return true;
}

export async function refreshProject(
  id = ws().project?.id,
  signal?: AbortSignal,
): Promise<ProjectDetail | null> {
  if (!id) return null;
  const currentState = ws();
  const seq = ++currentState.projectFetchSeq;
  refreshProjectController?.abort();
  const controller = new AbortController();
  refreshProjectController = controller;
  const updated = await api<ProjectDetail>(`project?id=${encodeURIComponent(id)}`, undefined, {
    signal: signal ?? controller.signal,
  });
  if (seq === currentState.projectFetchSeq && currentState.project?.id === id) {
    currentState.project = updated;
    currentState.lastProjectFetchAt = Date.now();
    if (testOverrides.hooks?.renderProject) {
      h.renderProject(false, signal);
    } else {
      renderProject(false, signal);
    }
    syncProjectTitleInList(updated);
    syncHostedProjectStream(updated);
  }
  return updated;
}

export function renderPreparedBrief(p: ProjectDetail): void {
  const currentState = ws();
  const hostedMode = isHosted();
  const b = currentState.briefDraft ?? p.brief;
  if (!b) return;
  const sig = JSON.stringify([
    b,
    currentState.briefDirty,
    p.continuation_draft,
    p.agent?.backend,
    p.agent?.model,
    hostedMode,
  ]);
  if (sig === currentState.preparedBriefSignature) return;
  currentState.preparedBriefSignature = sig;

  const questionEl = $("prepared-question");
  if (questionEl) SimjectureI18n.content(questionEl, b.question);
  const headingEl = $("prepared-heading");
  if (headingEl) {
    SimjectureI18n.bindText(headingEl, () =>
      p.continuation_draft
        ? SimjectureI18n.t("ui.continuation-proposal")
        : SimjectureI18n.t("ui.step-2-of-2-review-and-start"),
    );
  }
  const detailsEl = $("prepared-details");
  if (!detailsEl) return;
  detailsEl.replaceChildren();
  if (currentState.briefDirty) {
    detailsEl.append(el("p", SimjectureI18n.message("workspace.brief.unsaved"), "field-help"));
  }
  if (p.continuation_draft) {
    const fileCount = p.continuation_draft.files?.length ?? 0;
    const parent = el(
      "a",
      SimjectureI18n.live(() =>
        SimjectureI18n.t("ui.continuation-phase-selected-files-parent-study", { p0: fileCount }),
      ),
    );
    parent.href = `/monitor?campaign=${encodeURIComponent(p.continuation_draft.campaign)}`;
    detailsEl.append(parent);
  }
  const agentRow = el(
    "p",
    SimjectureI18n.live(() =>
      SimjectureI18n.t("ui.agent", {
        p0: p.agent?.backend || SimjectureI18n.t("ui.choose-agent"),
        p1: p.agent?.model || SimjectureI18n.t("ui.choose-model"),
      }),
    ),
    "field-help",
  );
  const changeAgent = el("button", SimjectureI18n.message("ui.change-agent-model"), "secondary");
  changeAgent.type = "button";
  changeAgent.onclick = () => {
    h.mode("interactive");
    globalThis.WorkspaceComposer?.open("conversation");
    $("conversation-backend")?.focus();
  };
  changeAgent.hidden = hostedMode;
  agentRow.append(document.createTextNode(" "), changeAgent);
  detailsEl.append(agentRow);

  const rows: Array<[unknown, unknown]> = [
    [SimjectureI18n.message("ui.evidence"), b.success_criteria],
    [
      SimjectureI18n.message("ui.constraints"),
      SimjectureI18n.live(
        () => b.constraints || SimjectureI18n.t("ui.no-additional-constraints-specified"),
      ),
    ],
    [
      SimjectureI18n.message("ui.time-budget"),
      SimjectureI18n.live(() =>
        b.hours === 0
          ? SimjectureI18n.t("ui.no-hosted-time-limit")
          : SimjectureI18n.t("ui.hours", { p0: b.hours ?? 1 }),
      ),
    ],
    [
      SimjectureI18n.message("ui.execution-2"),
      SimjectureI18n.live(() =>
        b.machine_ids?.length ? b.machine_ids.join(", ") : SimjectureI18n.t("ui.this-host"),
      ),
    ],
    [
      SimjectureI18n.message("ui.solver-development"),
      SimjectureI18n.live(() =>
        (b.allow_solver_development ?? !hostedMode)
          ? SimjectureI18n.t(
              "ui.allowed-on-the-agent-s-own-solver-copies-results-from-a-changed-solv",
            )
          : SimjectureI18n.t(
              "ui.use-supplied-solver-implementations-experiment-and-analysis-scripts-",
            ),
      ),
    ],
    [
      SimjectureI18n.message("ui.completion-criteria"),
      SimjectureI18n.live(() =>
        b.completion_policy === "answer"
          ? SimjectureI18n.t("ui.an-independently-reviewed-answer-including-a-negative-result")
          : SimjectureI18n.t("ui.a-supported-claim-or-independently-tested-repair"),
      ),
    ],
  ];
  for (const [label, value] of rows) {
    const section = el("div");
    section.append(el("strong", label), el("p", value));
    detailsEl.append(section);
  }
}

// i18n-technical-start: message revision helpers and in-place live streaming DOM patcher
function projectMessagesRevision(p: ProjectDetail): string {
  return JSON.stringify([
    p.messages,
    p.files,
    (p.simulations || []).map((j) => [j.id, j.status, j.kind]),
  ]);
}

function projectFigureRevision(p: ProjectDetail): string {
  return JSON.stringify([
    (p.files || []).filter((f) => /\.(png|jpe?g|gif|webp|svg)$/i.test(f.name)),
    (p.simulations || [])
      .filter((j) => j.kind === "simulation")
      .map((j) => [j.id, j.status]),
  ]);
}

function messageSignature(message: ProjectMessage, figureRevision: string): string {
  return messageReferencesFigures(message)
    ? JSON.stringify([message, figureRevision])
    : JSON.stringify(message);
}

function findChildByClass(root: HTMLElement, className: string): HTMLElement | null {
  if (typeof root.querySelector === "function") {
    const found = root.querySelector<HTMLElement>(`.${className}`);
    if (found) return found;
  }
  for (const child of Array.from(root.children || []) as HTMLElement[]) {
    if (child.classList?.contains(className)) return child;
  }
  return null;
}

function findChildByTag(root: HTMLElement, tagName: string): HTMLElement | null {
  const upper = tagName.toUpperCase();
  if (typeof root.querySelector === "function") {
    const found = root.querySelector<HTMLElement>(tagName);
    if (found) return found;
  }
  for (const child of Array.from(root.children || []) as HTMLElement[]) {
    if (child.tagName?.toUpperCase() === upper) return child;
  }
  return null;
}

function renderLivePreview(
  contentEl: HTMLElement,
  preview: string,
  project: ProjectDetail,
): void {
  if (typeof window.WorkspaceRich?.renderStreaming === "function") {
    window.WorkspaceRich.renderStreaming(contentEl, preview, project);
  } else {
    contentEl.textContent = preview;
  }
  contentEl.classList.add("live-answer");
}

function patchRunningAssistantInPlace(
  project: ProjectDetail,
  runningMsg: ProjectMessage,
  options: { updateRevision?: boolean } = {},
): boolean {
  const container = $("messages");
  if (!container) return true;
  const key = `${runningMsg.role}-${runningMsg.turn}`;
  const article = (Array.from(container.children || []) as HTMLElement[]).find(
    (node) => node.dataset?.messageKey === key,
  );
  if (!article) return false;
  const contentEl = findChildByClass(article, "message-content");
  const progressEl = findChildByClass(article, "agent-progress");
  if (!contentEl || !progressEl) return false;

  const nearEnd = container.scrollHeight - container.scrollTop - container.clientHeight < 120;
  if (runningMsg.running && runningMsg.preview && !runningMsg.content) {
    renderLivePreview(contentEl, runningMsg.preview, project);
  } else if (!runningMsg.content) {
    contentEl.textContent = "";
    contentEl.classList.remove("live-answer", "markdown-body");
  }

  const labelEl = findChildByTag(progressEl, "span");
  if (labelEl) {
    const nextLabel = runningMsg.activity?.label;
    SimjectureI18n.bindText(
      labelEl,
      () => activityLabel(nextLabel) || SimjectureI18n.t("ui.waiting-for-agent"),
    );
  }

  const detailText = runningMsg.activity?.detail || "";
  const existingDetail = findChildByClass(article, "agent-current-action");
  if (detailText) {
    if (existingDetail) {
      existingDetail.textContent = detailText;
    } else {
      article.insertBefore(el("p", detailText, "agent-current-action"), progressEl.nextSibling ?? null);
    }
  } else if (existingDetail) {
    existingDetail.remove();
  }

  const metaEl = findChildByClass(article, "agent-activity-meta");
  const idleTs = runningMsg.last_activity_at ?? runningMsg.started_at;
  if (metaEl && typeof idleTs === "number" && Number.isFinite(idleTs)) {
    const sinceEl =
      metaEl.querySelector?.<HTMLElement>("[data-idle-since]") ??
      (Array.from(metaEl.children || []) as HTMLElement[]).find(
        (child) => child.dataset?.idleSince !== undefined,
      ) ??
      null;
    if (sinceEl) {
      sinceEl.dataset.idleSince = String(idleTs);
      SimjectureI18n.bindText(sinceEl, () => formatLiveIdleSince(idleTs));
    }
  }

  const tools = (runningMsg.events || []).filter(
    (e) => e.type === "tool" || e.type === "observation",
  );
  if (tools.length) {
    let details = findChildByClass(article, "turn-activity") as HTMLDetailsElement | null;
    if (!details) {
      details = el("details", undefined, "turn-activity");
      details.dataset.turn = runningMsg.turn;
      article.insertBefore(details, progressEl);
    }
    const actionCount = tools.filter((e) => e.type === "tool").length;
    const countKey =
      actionCount === 1 ? "workspace.singleActionActivity" : "ui.actions-view-activity";
    const trace = el("div", undefined, "trace");
    for (const item of tools) {
      trace.append(el("p", item.type === "tool" ? item.name : item.text));
      if (item.arguments) {
        trace.append(
          el(
            "pre",
            typeof item.arguments === "string"
              ? item.arguments
              : JSON.stringify(item.arguments, null, 2),
          ),
        );
      }
    }
    details.replaceChildren(
      el("summary", SimjectureI18n.message(countKey, { count: actionCount })),
      trace,
    );
  }

  const recent = runningMsg.activity?.recent_actions || [];
  const existingHistory = findChildByClass(article, "agent-activity-history");
  if (recent.length) {
    const list = el("ol", undefined, "agent-activity-list");
    for (const item of recent.slice(-5)) {
      const row = el("li");
      row.append(
        el("strong", SimjectureI18n.live(() => activityLabel(item.label))),
        el(
          "small",
          SimjectureI18n.live(() =>
            SimjectureI18n.label(item.status, String(item.status || "").replaceAll("_", " ")),
          ),
        ),
      );
      if (item.detail) row.append(el("span", item.detail));
      list.append(row);
    }
    if (existingHistory) {
      existingHistory.replaceChildren(list);
    } else {
      const history = el("div", undefined, "agent-activity-history");
      history.append(list);
      article.append(history);
    }
  } else if (existingHistory) {
    existingHistory.remove();
  }

  article.dataset.messageSignature = messageSignature(runningMsg, projectFigureRevision(project));
  if (options.updateRevision !== false) {
    ws().messageRevision = projectMessagesRevision(project);
    if (nearEnd) container.scrollTop = container.scrollHeight;
  }
  return true;
}
// i18n-technical-end

function renderMessages(p: ProjectDetail, force: boolean): void {
  const currentState = ws();
  const revision = projectMessagesRevision(p);
  if (revision === currentState.messageRevision) return;

  const container = $("messages");
  if (!container || typeof container.querySelectorAll !== "function") return;
  const messageScroll = container.scrollTop;
  const nearEnd = container.scrollHeight - container.scrollTop - container.clientHeight < 120;
  const openSteps = new Set(
    Array.from(container.querySelectorAll<HTMLElement>("details[open]")).map(
      (d) => d.dataset.turn,
    ),
  );
  const previousArticles = new Map<string, HTMLElement>(
    (Array.from(container.children) as HTMLElement[]).map((node) => [
      node.dataset.messageKey || "",
      node,
    ]),
  );
  const desiredArticles: HTMLElement[] = [];
  const figureRevision = projectFigureRevision(p);

  if (!p.messages.length) {
    const welcome = el("div", undefined, "welcome-message");
    welcome.append(
      el("h2", SimjectureI18n.message("ui.let-s-work-through-your-question")),
      el(
        "p",
        SimjectureI18n.message(
          "ui.describe-your-task-or-attach-a-file-you-can-investigate-together-the",
        ),
      ),
    );
    desiredArticles.push(welcome);
  }

  for (const message of p.messages) {
    const key = `${message.role}-${message.turn}`;
    const signature = messageSignature(message, figureRevision);
    const old = previousArticles.get(key);
    if (old?.dataset.messageSignature === signature) {
      desiredArticles.push(old);
      continue;
    }
    if (
      old &&
      message.role === "assistant" &&
      message.running &&
      !message.content &&
      patchRunningAssistantInPlace(p, message, { updateRevision: false })
    ) {
      desiredArticles.push(old);
      continue;
    }
    const article = el("article", undefined, `message ${message.role}`);
    article.id = `turn-${key}`;
    article.dataset.messageKey = key;
    article.dataset.messageSignature = signature;
    article.append(
      el(
        "span",
        SimjectureI18n.live(() =>
          message.role === "user"
            ? SimjectureI18n.t("ui.you")
            : message.role === "system"
              ? SimjectureI18n.t("ui.study-report-received")
              : message.agent
                ? `Simjecture · ${message.agent.backend} / ${message.agent.model}`
                : "Simjecture",
        ),
        "message-role",
      ),
    );
    const content = el("div", undefined, "message-content");
    if (message.running && message.preview && !message.content) {
      renderLivePreview(content, message.preview, p);
    } else {
      md(content, message.content);
    }
    article.append(content);
    (globalThis as unknown as {
      WorkspaceKnowledge?: { renderCitations?: (a: HTMLElement, c: unknown) => void };
    }).WorkspaceKnowledge?.renderCitations?.(article, message.knowledge_citations);
    (window as unknown as {
      WorkspaceRefs?: { renderMessageRefs?: (a: HTMLElement, r: unknown, p: ProjectDetail) => void };
    }).WorkspaceRefs?.renderMessageRefs?.(article, message.conversation_refs, p);
    window.WorkspaceSteering?.renderTimelineMarkers(article, message.events);

    const tools = (message.events || []).filter(
      (e) => e.type === "tool" || e.type === "observation",
    );
    const recent = message.activity?.recent_actions || [];
    const recentList = () => {
      const list = el("ol", undefined, "agent-activity-list");
      for (const item of recent.slice(-5)) {
        const row = el("li");
        row.append(
          el("strong", SimjectureI18n.live(() => activityLabel(item.label))),
          el(
            "small",
            SimjectureI18n.live(() =>
              SimjectureI18n.label(item.status, String(item.status || "").replaceAll("_", " ")),
            ),
          ),
        );
        if (item.detail) row.append(el("span", item.detail));
        list.append(row);
      }
      return list;
    };

    const finishedRecent = !message.running && !tools.length && recent.length > 0;
    if (tools.length || finishedRecent) {
      const details = el("details", undefined, "turn-activity");
      details.dataset.turn = message.turn;
      details.open = openSteps.has(message.turn);
      const actionCount = tools.length
        ? tools.filter((e) => e.type === "tool").length
        : recent.length;
      const countKey =
        actionCount === 1 ? "workspace.singleActionActivity" : "ui.actions-view-activity";
      details.append(el("summary", SimjectureI18n.message(countKey, { count: actionCount })));
      if (tools.length) {
        const trace = el("div", undefined, "trace");
        for (const item of tools) {
          trace.append(el("p", item.type === "tool" ? item.name : item.text));
          if (item.arguments) {
            trace.append(
              el(
                "pre",
                typeof item.arguments === "string"
                  ? item.arguments
                  : JSON.stringify(item.arguments, null, 2),
              ),
            );
          }
        }
        details.append(trace);
      } else {
        details.append(recentList());
      }
      article.append(details);
    }

    for (const related of message.links || []) {
      const target: Record<string, string> =
        related.kind === "simulation"
          ? { view: "interactive", ...(related.simulation ? { simulation: related.simulation } : {}) }
          : { view: "autonomous", ...(related.campaign ? { study: related.campaign } : {}) };
      const card = el("a", undefined, "research-link-card");
      card.href = h.projectLink(p.id, target);
      const categoryKey =
        related.kind === "simulation"
          ? related.subagent
            ? "workspace.subagents.taskLink"
            : "ui.simulation"
          : related.micro_study
            ? "workspace.microStudyLink"
            : "ui.autonomous-study";
      card.append(
        el("span", SimjectureI18n.message(categoryKey), "link-category"),
        el("strong", related.label),
        el("span", SimjectureI18n.message("ui.open"), "link-open"),
      );
      article.append(card);
    }
    if (message.running && message.progress) {
      article.append(el("p", message.progress, "agent-update"));
    }
    if (message.running) {
      const progress = el("div", undefined, "agent-progress");
      const spinner = el("wa-spinner");
      SimjectureI18n.attribute(spinner, "aria-label", () => SimjectureI18n.t("ui.agent-active"));
      const label = el(
        "span",
        SimjectureI18n.live(
          () => activityLabel(message.activity?.label) || SimjectureI18n.t("ui.waiting-for-agent"),
        ),
      );
      const elapsed = el("small");
      if (typeof message.started_at === "number" && Number.isFinite(message.started_at)) {
        elapsed.dataset.elapsed = String(message.started_at);
        const startedAt = message.started_at;
        SimjectureI18n.bindText(elapsed, () => formatLiveElapsed(startedAt));
      }
      progress.append(spinner, label, elapsed);
      article.append(progress);
      if (message.activity?.detail) {
        article.append(el("p", message.activity.detail, "agent-current-action"));
      }
      const meta = el("p", undefined, "agent-activity-meta");
      const since = el("span");
      const idleTs = message.last_activity_at ?? message.started_at;
      if (typeof idleTs === "number" && Number.isFinite(idleTs)) {
        since.dataset.idleSince = String(idleTs);
        SimjectureI18n.bindText(since, () => formatLiveIdleSince(idleTs));
      }
      meta.append(
        el("span", SimjectureI18n.live(() => SimjectureI18n.t("ui.last-agent-activity-2"))),
        since,
        el(
          "span",
          SimjectureI18n.live(() =>
            SimjectureI18n.t("ui.monitored-simulation-in-this-turn", {
              p0: message.monitored_runs || 0,
              p1: SimjectureI18n.getLanguage() === "en" && message.monitored_runs !== 1 ? "s" : "",
            }),
          ),
        ),
      );
      article.append(meta);
    } else if (message.status === "interrupted") {
      article.append(
        el(
          "p",
          SimjectureI18n.message(
            "ui.this-turn-was-interrupted-your-files-are-saved-send-a-message-to-con",
          ),
          "thinking",
        ),
      );
    } else if (message.status === "error") {
      article.classList.add("error-text");
    }
    if (message.running && recent.length) {
      const history = el("div", undefined, "agent-activity-history");
      history.append(recentList());
      article.append(history);
    }
    desiredArticles.push(article);
  }

  let cursor = container.firstChild;
  for (const node of desiredArticles) {
    if (node !== cursor) container.insertBefore(node, cursor);
    cursor = node.nextSibling;
  }
  while (cursor) {
    const next = cursor.nextSibling;
    cursor.remove();
    cursor = next;
  }
  container.scrollTop = p.showcase && force ? 0 : nearEnd || force ? container.scrollHeight : messageScroll;
  currentState.messageRevision = revision;
}

// Drafts and failed uploads live only in this page, scoped to their originating chat.
const chatDrafts = new Map<string, string>();
const failedUploads = new Map<string, File[]>();

export function forgetChatDraft(id: string): void {
  chatDrafts.delete(id);
  failedUploads.delete(id);
  const input = $<HTMLTextAreaElement>("chat-input");
  if (input?.dataset.draftOwner === id) {
    input.value = "";
    delete input.dataset.draftOwner;
  }
}

function showChatDraft(id: string): void {
  const input = $<HTMLTextAreaElement>("chat-input");
  if (!input || input.dataset.draftOwner === id) return;
  const previous = input.dataset.draftOwner;
  if (previous && input.value) chatDrafts.set(previous, input.value);
  input.dataset.draftOwner = id;
  input.value = chatDrafts.get(id) || "";
  chatDrafts.delete(id);
  globalThis.WorkspaceComposer?.update("chat-input");
  renderFailedUploads(id);
}

export function renderProject(force = false, signal?: AbortSignal): void {
  const currentState = ws();
  const hostedMode = isHosted();
  const p = currentState.project;
  if (!p || currentState.loadingProjectId) return;
  showChatDraft(p.id);
  h.renderMachineSelection();
  renderAgentSwitchWarning();
  const titleEl = $("project-title");
  if (titleEl) SimjectureI18n.content(titleEl, p.name);
  syncProjectTitleInList(p);
  h.syncSelectedStudy();
  const agentLabelEl = $("agent-label");
  if (agentLabelEl) {
    SimjectureI18n.bindText(agentLabelEl, () =>
      p.agent
        ? `${p.agent.backend} / ${p.agent.model || SimjectureI18n.t("ui.choose-model")}`
        : SimjectureI18n.t("ui.choose-an-agent"),
    );
  }
  const projectReadonly = isProjectReadonly(p);
  renderShowcaseBanner(p);
  renderSidebarShowcases();
  const sendBtn = $<HTMLButtonElement>("send-message");
  if (sendBtn) sendBtn.disabled = Boolean(p.running || projectReadonly);
  const stopBtn = $("stop-agent");
  if (stopBtn) stopBtn.hidden = !p.running;
  const launchBtn = $<HTMLButtonElement>("launch-study");
  if (launchBtn) launchBtn.disabled = Boolean(p.running || projectReadonly);
  for (const id of ["grill-me", "draft-study", "start-prepared-study"]) {
    const btn = $<HTMLButtonElement>(id);
    if (btn) btn.disabled = Boolean(p.running || projectReadonly);
  }
  const prepStatus = $("preparation-status");
  if (prepStatus) {
    SimjectureI18n.bindText(prepStatus, () =>
      p.running
        ? SimjectureI18n.t(
            "ui.your-agent-is-working-its-questions-and-proposed-brief-appear-in-the",
          )
        : SimjectureI18n.t(
            "ui.either-way-your-agent-asks-about-anything-missing-and-fills-in-the-b",
          ),
    );
  }
  const pendingBrief = Boolean(p.brief && !p.brief_launched);
  const preparing = !pendingBrief && !p.brief_launched;
  const prepEl = $("study-preparation");
  const preparedEl = $("prepared-brief");
  const editorEl = $("brief-editor");
  if (prepEl) prepEl.hidden = !preparing;
  if (preparedEl) preparedEl.hidden = !pendingBrief;
  if (editorEl) editorEl.hidden = !pendingBrief;
  const newStudyBtn = $<HTMLButtonElement>("new-study");
  if (newStudyBtn) {
    newStudyBtn.hidden =
      currentState.mode !== "autonomous" ||
      !p.studies?.length ||
      preparing ||
      pendingBrief ||
      Boolean(p.showcase);
    newStudyBtn.disabled = Boolean(p.running || projectReadonly);
  }
  $("autonomous-panel")?.classList.toggle(
    "has-live-study",
    Boolean(p.studies?.length && prepEl?.hidden && preparedEl?.hidden),
  );
  const contCtx = $("continuation-chat-context");
  if (contCtx) contCtx.hidden = !p.continuation_draft;
  if (p.continuation_draft) {
    const parentLink = $<HTMLAnchorElement>("continuation-parent-link");
    if (parentLink) {
      parentLink.href = `/monitor?campaign=${encodeURIComponent(p.continuation_draft.campaign)}`;
    }
  }
  const contBtn = $<HTMLButtonElement>("continuation-chat");
  if (contBtn) contBtn.disabled = Boolean(p.running || projectReadonly);
  const stageEl = $("study-stage");
  if (stageEl) {
    SimjectureI18n.bindText(stageEl, () =>
      pendingBrief
        ? SimjectureI18n.t("ui.proposal-ready-review-the-brief-below-then-start-the-study")
        : preparing
          ? p.running
            ? SimjectureI18n.t(
                "ui.preparing-with-your-agent-continue-the-conversation-to-answer-its-qu",
              )
            : SimjectureI18n.t(
                "ui.plan-a-study-with-your-agent-you-review-the-brief-before-anything-ru",
              )
          : SimjectureI18n.t(
              "ui.your-studies-are-below-when-one-finishes-your-agent-explains-its-rep",
            ),
    );
  }
  if (pendingBrief) renderPreparedBrief(p);

  h.getMonitor()?.render(p, signal ? { signal } : undefined);
  (window as unknown as { WorkspaceFolders?: { renderConversation?: (p: ProjectDetail) => void } }).WorkspaceFolders?.renderConversation?.(p);
  (window as unknown as { WorkspaceRefs?: { render?: (p: ProjectDetail) => void } }).WorkspaceRefs?.render?.(p);
  window.WorkspaceSteering?.render(p);
  renderConversationComputerUse(p);
  (window as unknown as { WorkspaceSwarm?: { render?: (p: ProjectDetail) => void } }).WorkspaceSwarm?.render?.(p);
  (window as unknown as { WorkspaceWriting?: { onProjectRender?: (p: ProjectDetail) => void } }).WorkspaceWriting?.onProjectRender?.(p);
  renderMessages(p, force);
  h.syncInspectorMode();
  syncHostedProjectStream(p);

  const pathEl = $("project-path");
  if (pathEl) SimjectureI18n.content(pathEl, p.files_directory);
  const fileCountEl = $("file-count");
  if (fileCountEl) SimjectureI18n.content(fileCountEl, p.files.length);

  const briefSummarySig = JSON.stringify(p.brief?.question ?? null);
  const briefSummaryChanged = briefSummarySig !== currentState.briefSummarySignature;
  const inspector = document.querySelector<HTMLElement>(".project-context");
  const filesApi = window.WorkspaceFiles as { render?: (p: ProjectDetail) => void } | undefined;
  const shouldRestoreInspectorScroll = Boolean(inspector && (!filesApi?.render || briefSummaryChanged));
  const inspectorScroll = shouldRestoreInspectorScroll ? inspector!.scrollTop : 0;

  if (filesApi?.render) {
    filesApi.render(p);
  } else {
    const projectFiles = $("project-files");
    if (projectFiles) {
      projectFiles.replaceChildren();
      for (const file of p.files) {
        const row = el("div", undefined, "file-row");
        const link = el("a", file.name);
        link.href = resolveWorkspaceUrl(
          `/api/workspace/file?id=${encodeURIComponent(p.id)}&path=${encodeURIComponent(file.name)}`,
        );
        SimjectureI18n.attribute(link, "title", () => file.name);
        row.append(link, el("small", bytes(file.bytes)));
        projectFiles.append(row);
      }
      if (!p.files.length) {
        projectFiles.append(window.SimjectureI18n.text(el("p"), "workspace.fileEmpty"));
      }
    }
  }

  if (briefSummaryChanged) {
    currentState.briefSummarySignature = briefSummarySig;
    const summaryEl = $("brief-summary");
    if (summaryEl) {
      summaryEl.replaceChildren(
        p.brief?.question
          ? el("p", p.brief.question)
          : window.SimjectureI18n.text(el("p"), "workspace.emptyBrief"),
      );
    }
  }
  if (shouldRestoreInspectorScroll && inspector) {
    inspector.scrollTop = inspectorScroll;
  }

  if (!currentState.briefDirty) {
    currentState.briefBase = p.brief ?? null;
    const b = p.brief || {};
    const qInput = $<HTMLTextAreaElement>("brief-question");
    const cInput = $<HTMLTextAreaElement>("brief-criteria");
    const conInput = $<HTMLTextAreaElement>("brief-constraints");
    const hInput = $<HTMLInputElement>("brief-hours");
    const polInput = $<HTMLSelectElement>("brief-policy");
    const solverInput = $<HTMLInputElement>("solver-development");
    const solverHelp = $("solver-development-help");
    const toolsSelect = $<HTMLSelectElement>("study-tools");
    const swarmToggle = $<HTMLInputElement>("study-swarm");
    const swarmCap = $<HTMLInputElement>("study-max-swarm-workers");

    if (qInput) qInput.value = b.question || "";
    if (cInput) cInput.value = b.success_criteria || "";
    if (conInput) conInput.value = b.constraints || "";
    if (hInput) hInput.value = String(b.hours ?? 1);
    if (polInput) polInput.value = b.completion_policy || "answer";
    if (solverInput) {
      solverInput.checked = b.allow_solver_development ?? !hostedMode;
      solverInput.disabled = hostedMode || currentState.readonly;
    }
    if (solverHelp) {
      window.SimjectureI18n.text(
        solverHelp,
        hostedMode ? "workspace.solverHostedHelp" : "workspace.solverHelp",
      );
    }
    const selectedTools = b.capability_directory ?? (hostedMode ? "hosted-tools" : "auto");
    if (toolsSelect) selectStudyTools(toolsSelect, selectedTools);
    const director = $<HTMLInputElement>("research-director");
    if (director && !hostedMode) director.checked = b.director_enabled ?? true;
    if (swarmToggle) {
      swarmToggle.checked = hostedMode ? false : (b.swarm_enabled ?? true);
      swarmToggle.disabled = hostedMode || currentState.readonly;
    }
    if (swarmCap) {
      swarmCap.value = !hostedMode && b.max_swarm_workers != null ? String(b.max_swarm_workers) : "";
      swarmCap.disabled = hostedMode || currentState.readonly || !swarmToggle?.checked;
    }
  }
}

export async function send(): Promise<void> {
  const input = $<HTMLTextAreaElement>("chat-input");
  if (!input) return;
  const draft = input.value;
  const currentState = ws();
  const activeProject = currentState.project;
  const project = activeProject?.id;
  if (!project || !activeProject || isProjectReadonly(activeProject) || currentState.loadingProjectId) return;
  if (!attachmentsReady(project)) return;
  const knowledge = (globalThis as unknown as {
    WorkspaceKnowledge?: {
      references?: (id: string) => unknown[];
      clear?: (id: string, items: unknown[]) => void;
    };
  }).WorkspaceKnowledge;
  const refsApi = (globalThis as unknown as {
    WorkspaceRefs?: {
      references?: (id: string) => Array<{ kind?: string }>;
      clear?: (id: string, items: unknown[]) => void;
    };
  }).WorkspaceRefs;
  const references = [...(knowledge?.references?.(project) || [])];
  const convRefs = [...(refsApi?.references?.(project) || [])];
  const hasBtwRef = convRefs.some((r) => r.kind === "btw");
  const message =
    draft.trim() || (hasBtwRef ? SimjectureI18n.t("workspace.btw.emptySendFallback") : "");
  if (!message) return;

  // i18n-technical-start: optimistic user/assistant placeholder render and rollback on send failure
  const optimisticTurn = `optimistic-${Date.now()}-${++optimisticSendSeq}`;
  const prevRunning = activeProject.running;
  const nowSec = Date.now() / 1000;
  const prevMessages = Array.isArray(activeProject.messages) ? activeProject.messages : [];
  activeProject.messages = [
    ...prevMessages,
    { role: "user", turn: optimisticTurn, content: message },
    {
      role: "assistant",
      turn: optimisticTurn,
      content: "",
      preview: "",
      running: true,
      started_at: nowSec,
      last_activity_at: nowSec,
      agent: activeProject.agent,
    },
  ];
  activeProject.running = true;
  currentState.sendingProjectId = project;
  ++currentState.projectFetchSeq;
  if (input.value === draft) {
    input.value = "";
    globalThis.WorkspaceComposer?.update("chat-input");
  }
  renderMessages(activeProject, true);

  let accepted = false;
  try {
    // Navigation and new typing may happen while either request is pending.
    await h.saveConversationAgent("conversation", { onlyIfChanged: true });
    cancelScheduledPrewarm();
    const payload: Record<string, unknown> = { project, message };
    if (references.length) payload.knowledge_refs = references;
    if (convRefs.length) payload.conversation_refs = convRefs;
    await api("message", payload);
    accepted = true;
    if (references.length) knowledge?.clear?.(project, references);
    if (convRefs.length) refsApi?.clear?.(project, convRefs);
    if (hostedStreamErrorProjectId === project) {
      hostedStreamErrorProjectId = null;
      hostedStreamRetryAfter = 0;
      hostedStreamErrorCount = 0;
    }
    const updated = await api<ProjectDetail>(`project?id=${encodeURIComponent(project)}`);
    const latestState = ws();
    if (latestState.sendingProjectId === project) latestState.sendingProjectId = null;
    if (latestState.project?.id === project) {
      latestState.project = updated;
      latestState.lastProjectFetchAt = Date.now();
      ++latestState.projectFetchSeq;
      h.renderProject();
      syncHostedProjectStream(updated);
    }
    const existingSummary = latestState.projects?.find((item) => item.id === project);
    if (existingSummary) {
      if (updated?.name) existingSummary.name = updated.name;
      if (updated && "collection" in updated) existingSummary.collection = updated.collection;
      if (updated && "cli_attached" in updated) existingSummary.cli_attached = updated.cli_attached;
      if (updated && "running" in updated) existingSummary.running = Boolean(updated.running);
      if (updated && Array.isArray(updated.studies)) existingSummary.studies = updated.studies;
      h.renderProjects();
    } else {
      await h.reloadProjects();
    }
  } catch (error) {
    if (!accepted) {
      const latestState = ws();
      if (latestState.project?.id === project) {
        latestState.project.messages = (latestState.project.messages || []).filter(
          (m) => m.turn !== optimisticTurn,
        );
        latestState.project.running = prevRunning;
        ++latestState.projectFetchSeq;
        renderMessages(latestState.project, false);
        if (input.value === "") {
          input.value = draft;
          globalThis.WorkspaceComposer?.update("chat-input");
        }
      } else if (!chatDrafts.has(project)) {
        chatDrafts.set(project, draft);
      }
    }
    throw error;
  } finally {
    if (ws().sendingProjectId === project) ws().sendingProjectId = null;
  }
  // i18n-technical-end
}

const MAX_UPLOAD_BYTES = 64 * 1024 ** 2;
let pendingHomeFiles: File[] = [];
const uploading = new Map<string, number>();

function attachmentsReady(id?: string): boolean {
  if (!id) return true;
  if (uploading.has(id)) {
    toast(SimjectureI18n.message("workspace.files.uploadPending"), true);
    return false;
  }
  if (!failedUploads.has(id)) return true;
  toast(SimjectureI18n.message("workspace.files.uploadBlocked"), true);
  return false;
}

function renderFailedUploads(id: string): void {
  const host = $("chat-upload-errors");
  if (!host || ws().project?.id !== id) return;
  const files = failedUploads.get(id) || [];
  host.hidden = files.length === 0;
  host.replaceChildren();
  if (!files.length) return;
  host.append(el("span", SimjectureI18n.message("workspace.files.uploadBlocked")));
  for (const file of files) {
    const row = el("div", undefined, "composer-attachment-chip");
    const name = el("span", undefined, "composer-attachment-name");
    name.textContent = file.name;
    name.title = file.name;
    const retry = el("button", SimjectureI18n.message("workspace.files.retryUpload"), "quiet");
    const remove = el("button", SimjectureI18n.message("ui.remove"), "quiet");
    retry.type = remove.type = "button";
    retry.disabled = isProjectReadonly() || !canUploadFiles();
    retry.onclick = () => void action(retry, async () => {
      remove.disabled = true;
      await uploadFilesList(id, [file]);
    });
    remove.onclick = () => {
      const keep = (failedUploads.get(id) || []).filter((item) => item !== file);
      if (keep.length) failedUploads.set(id, keep);
      else failedUploads.delete(id);
      renderFailedUploads(id);
    };
    row.append(name, retry, remove);
    host.append(row);
  }
}

function canUploadFiles(): boolean {
  const currentState = ws();
  if (currentState.readonly) return false;
  if (isHosted() && !currentState.hosting?.permissions?.upload_files) return false;
  return true;
}

export function getHomePendingFiles(): File[] {
  return [...pendingHomeFiles];
}

export function renderHomePendingFiles(): void {
  const host = $("home-attachments");
  const quickStart = $<HTMLFormElement>("quick-start");
  const firstInput = $<HTMLTextAreaElement>("first-request");
  const hasFiles = pendingHomeFiles.length > 0;
  if (firstInput) firstInput.required = !hasFiles;
  quickStart?.classList?.toggle?.("has-pending-files", hasFiles);
  if (host && typeof host.replaceChildren === "function") {
    host.hidden = !hasFiles;
    if (!hasFiles) {
      host.replaceChildren();
    } else {
      const chips: HTMLElement[] = [];
      for (const file of pendingHomeFiles) {
        const chip = el("div", undefined, "composer-attachment-chip");
        chip.setAttribute("role", "listitem");
        const nameEl = el("span", undefined, "composer-attachment-name");
        SimjectureI18n.content(nameEl, file.name);
        SimjectureI18n.attribute(nameEl, "title", () => file.name);
        const sizeEl = el("small", bytes(file.size), "composer-attachment-size");
        const removeBtn = el("button", undefined, "composer-attachment-remove");
        removeBtn.type = "button";
        removeBtn.append(icon("close", { size: 12 }));
        SimjectureI18n.attribute(removeBtn, "aria-label", () =>
          `${SimjectureI18n.t("ui.remove")} ${file.name}`,
        );
        SimjectureI18n.attribute(removeBtn, "title", () => SimjectureI18n.t("ui.remove"));
        removeBtn.onclick = () => {
          pendingHomeFiles = pendingHomeFiles.filter((item) => item !== file);
          renderHomePendingFiles();
        };
        chip.append(
          icon("file", { size: 14, className: "composer-attachment-icon" }),
          nameEl,
          sizeEl,
          removeBtn,
        );
        chips.push(chip);
      }
      host.replaceChildren(...chips);
    }
  }
  globalThis.WorkspaceComposer?.update("first-request");
}

export function clearHomePendingFiles(onlyFiles?: File[]): void {
  if (!pendingHomeFiles.length) return;
  if (onlyFiles) {
    const targets = new Set(onlyFiles);
    pendingHomeFiles = pendingHomeFiles.filter((file) => !targets.has(file));
  } else {
    pendingHomeFiles = [];
  }
  renderHomePendingFiles();
}

export function stageHomeFiles(fileList: ArrayLike<File> | null | undefined): File[] {
  const incoming = Array.from(fileList || []);
  if (!incoming.length) return [];
  if (!canUploadFiles()) {
    if (isHosted() && !ws().readonly && !ws().hosting?.permissions?.upload_files) {
      toast(SimjectureI18n.message("ui.sign-in-to-add-files"), true);
    }
    return [];
  }
  const added: File[] = [];
  for (const file of incoming) {
    if (file.size > MAX_UPLOAD_BYTES) {
      toast(
        SimjectureI18n.t("ui.exceeds-64-mb-copy-it-to-the-project-folder-directly", {
          p0: file.name,
        }),
        true,
      );
      continue;
    }
    let candidate = file;
    const dot = file.name.lastIndexOf(".");
    const stem = dot > 0 ? file.name.slice(0, dot) : file.name;
    const suffix = dot > 0 ? file.name.slice(dot) : "";
    let index = 2;
    while (pendingHomeFiles.some((item) => item.name.toLowerCase() === candidate.name.toLowerCase())) {
      candidate = new File([file], `${stem}-${index++}${suffix}`, {
        type: file.type, lastModified: file.lastModified,
      });
    }
    pendingHomeFiles.push(candidate);
    added.push(candidate);
  }
  renderHomePendingFiles();
  return added;
}

export async function uploadFilesList(
  projectId: string,
  files: File[],
  options: {
    fileReaderFactory?: () => FileReader;
    refresh?: boolean;
  } = {},
): Promise<{ uploaded: number; failed: number }> {
  const fileReaderFactory = options.fileReaderFactory ?? (() => new FileReader());
  const shouldRefresh = options.refresh !== false;
  let uploaded = 0;
  let failed = 0;
  uploading.set(projectId, (uploading.get(projectId) || 0) + 1);
  for (const file of files) {
    try {
      if (file.size > MAX_UPLOAD_BYTES) {
        throw new Error(
          SimjectureI18n.t("ui.exceeds-64-mb-copy-it-to-the-project-folder-directly", {
            p0: file.name,
          }),
        );
      }
      const data = await new Promise<string>((resolve, reject) => {
        const reader = fileReaderFactory();
        reader.onload = () => {
          const result = typeof reader.result === "string" ? reader.result : "";
          const comma = result.indexOf(",");
          resolve(comma >= 0 ? result.slice(comma + 1) : result);
        };
        reader.onerror = () =>
          reject(new Error(SimjectureI18n.t("ui.request-failed", { p0: file.name })));
        reader.readAsDataURL(file);
      });
      await api("upload", { project: projectId, name: file.name, data });
      const keep = failedUploads.get(projectId)?.filter((item) => item !== file);
      if (keep?.length) failedUploads.set(projectId, keep);
      else failedUploads.delete(projectId);
      uploaded += 1;
      toast(SimjectureI18n.live(() => SimjectureI18n.t("ui.saved", { p0: file.name })));
    } catch (error) {
      failed += 1;
      const pending = failedUploads.get(projectId) || [];
      if (!pending.includes(file)) pending.push(file);
      failedUploads.set(projectId, pending);
      const msg = error instanceof Error ? error.message : String(error);
      toast(msg, true);
    }
  }
  const remaining = (uploading.get(projectId) || 1) - 1;
  if (remaining) uploading.set(projectId, remaining);
  else uploading.delete(projectId);
  renderFailedUploads(projectId);
  if (uploaded > 0 && shouldRefresh) {
    try {
      const updated = await api<ProjectDetail>(`project?id=${encodeURIComponent(projectId)}`);
      if (ws().project?.id === projectId) {
        ws().project = updated;
        ++ws().projectFetchSeq;
        h.renderProject();
      }
    } catch (error) {
      if (!isAbortError(error)) {
        toast(error instanceof Error ? error.message : String(error), true);
      }
    }
  }
  return { uploaded, failed };
}

export async function uploadProjectFiles(
  input: { files: ArrayLike<File> | null; value: string } | null,
  fileReaderFactory: () => FileReader = () => new FileReader(),
): Promise<void> {
  if (!input) return;
  const currentState = ws();
  const projectId = currentState.project?.id;
  const files = Array.from(input.files || []);
  input.value = "";
  if (currentState.loadingProjectId || currentState.readonly || !projectId || !files.length) return;
  await uploadFilesList(projectId, files, { fileReaderFactory, refresh: true });
}

export function submitQuickStart(
  e: { preventDefault(): void; submitter?: HTMLElement | null },
  fileReaderFactory?: () => FileReader,
): void {
  e.preventDefault();
  const form = $<HTMLFormElement>("quick-start");
  const button =
    (e.submitter as HTMLButtonElement | null) ||
    form?.querySelector<HTMLButtonElement>("button[type=submit]") ||
    null;
  void action(button, async () => {
    const firstInput = $<HTMLTextAreaElement>("first-request");
    if (!firstInput) return;
    const draft = firstInput.value;
    const message = draft.trim();
    const stagedFiles = [...pendingHomeFiles];
    const currentState = ws();
    const request = currentState.projectRequest;
    if (!message && !stagedFiles.length) return;
    const agent = await h.saveConversationAgent("home");
    if (request !== currentState.projectRequest) return;
    const knowledge = (globalThis as unknown as {
      WorkspaceKnowledge?: {
        selection?: () => unknown;
        transferHome?: (id: string) => void;
      };
    }).WorkspaceKnowledge;
    const projectName = message
      ? message.split("\n")[0].slice(0, 80)
      : stagedFiles.length === 1
        ? stagedFiles[0].name.slice(0, 80)
        : `${stagedFiles[0].name} (+${stagedFiles.length - 1})`.slice(0, 80);
    const p = await api<{ id: string }>("projects", {
      name: projectName,
      agent,
      ...(!isHosted()
        ? {
            swarm_mode: $<HTMLSelectElement>("home-swarm")?.value || "off",
            title_auto: true,
          }
        : {}),
      collection: projectsOrg()?.selected?.(),
      knowledge_sources: knowledge?.selection?.(),
    });
    if (stagedFiles.length) {
      const result = await uploadFilesList(p.id, stagedFiles, { fileReaderFactory, refresh: false });
      if (result.failed && message) chatDrafts.set(p.id, message);
      clearHomePendingFiles(stagedFiles);
    }
    await h.reloadProjects();
    if (request !== currentState.projectRequest) return;
    h.mode("interactive");
    if (!(await h.openProject(p.id))) return;
    knowledge?.transferHome?.(p.id);
    if (firstInput.value === draft) firstInput.value = "";
    globalThis.WorkspaceComposer?.update("first-request");
    const chatInput = $<HTMLTextAreaElement>("chat-input");
    if (!message) {
      chatInput?.focus?.();
      return;
    }
    if (chatInput) chatInput.value = message;
    globalThis.WorkspaceComposer?.update("chat-input");
    if (!attachmentsReady(p.id)) {
      chatInput?.focus?.();
      return;
    }
    const sendBtn = $<HTMLButtonElement>("send-message");
    if (sendBtn) sendBtn.disabled = true;
    try {
      await h.send();
    } finally {
      if (sendBtn) {
        sendBtn.disabled = Boolean(ws().readonly || ws().project?.running);
      }
    }
  });
}

export function startNewConversation(options?: { collection?: string | null }): void {
  closeHostedProjectStream({ resetCooldown: true });
  const currentState = ws();
  currentState.project = null;
  (globalThis as unknown as {
    WorkspaceKnowledge?: { newConversation?: () => void };
  }).WorkspaceKnowledge?.newConversation?.();
  clearHomePendingFiles();
  const collection = options?.collection ?? null;
  projectsOrg()?.setSelected?.(collection);
  renderProjects();
  h.view("home");
  if (collection) {
    const nextHash = `#${new URLSearchParams({ collection, view: "new" }).toString()}`;
    if (typeof history !== "undefined" && typeof history.replaceState === "function") {
      history.replaceState(null, "", nextHash);
    } else {
      location.hash = nextHash;
    }
  }
  const firstInput = $<HTMLTextAreaElement>("first-request");
  if (firstInput) {
    firstInput.value = "";
    globalThis.WorkspaceComposer?.update("first-request");
    firstInput.focus?.();
  }
}

export function initProjectsUi(): void {
  workspaceHooks.renderProjects = renderProjects;
  workspaceHooks.reloadProjects = reloadProjects;
  workspaceHooks.openProject = openProject;
  workspaceHooks.newConversation = startNewConversation;
  workspaceHooks.refreshProject = refreshProject;
  workspaceHooks.renderProject = renderProject;
  workspaceHooks.send = send;

  const newProjectBtn = $("new-project");
  if (newProjectBtn) {
    newProjectBtn.onclick = () => startNewConversation({ collection: null });
  }

  const quickStart = $<HTMLFormElement>("quick-start");
  if (quickStart) {
    quickStart.onsubmit = (e) => submitQuickStart(e);
    // i18n-technical-start: HTML5 DataTransfer.types token for dragged files
    quickStart.addEventListener("dragover", (e) => {
      if (!canUploadFiles() || !e.dataTransfer?.types?.includes("Files")) return;
      e.preventDefault();
      quickStart.classList.add("is-dragover");
    });
    // i18n-technical-end
    quickStart.addEventListener("dragleave", (e) => {
      if (!quickStart.contains(e.relatedTarget as Node | null)) {
        quickStart.classList.remove("is-dragover");
      }
    });
    quickStart.addEventListener("drop", (e) => {
      quickStart.classList.remove("is-dragover");
      const files = e.dataTransfer?.files;
      if (!files?.length) return;
      e.preventDefault();
      stageHomeFiles(files);
    });
  }

  const firstInput = $<HTMLTextAreaElement>("first-request");
  if (firstInput) {
    firstInput.addEventListener("paste", (e) => {
      const files = e.clipboardData?.files;
      if (!files?.length) return;
      if (!e.clipboardData?.getData("text/plain")) e.preventDefault();
      stageHomeFiles(files);
    });
  }

  for (const b of document.querySelectorAll<HTMLElement>("[data-example]")) {
    b.onclick = () => {
      const example = homeExamplePrompts[b.dataset.example || ""];
      const firstInput = $<HTMLTextAreaElement>("first-request");
      if (firstInput) {
        firstInput.value = example ? example() : b.dataset.example || "";
        globalThis.WorkspaceComposer?.update("first-request");
        firstInput.focus();
      }
    };
  }

  const chatForm = $<HTMLFormElement>("chat-form");
  if (chatForm) {
    chatForm.onsubmit = (e) => {
      e.preventDefault();
      if (ws().loadingProjectId || !attachmentsReady(ws().project?.id)) return;
      if (window.WorkspaceRefs?.tryHandleSlashCommand?.()) return;
      if (window.WorkspaceSteering?.isActive()) {
        window.WorkspaceSteering.submitFromKeyboard(false);
        return;
      }
      void action($<HTMLButtonElement>("send-message"), () => h.send());
    };
  }

  for (const [inputId, formId] of [
    ["chat-input", "chat-form"],
    ["first-request", "quick-start"],
  ] as const) {
    const inputEl = $<HTMLTextAreaElement>(inputId);
    const formEl = $<HTMLFormElement>(formId);
    if (!inputEl || !formEl) continue;
    inputEl.onkeydown = (e) => {
      if (e.key === "Enter" && !e.shiftKey && !e.isComposing && e.keyCode !== 229) {
        e.preventDefault();
        if (inputId === "chat-input" && (ws().loadingProjectId || !attachmentsReady(ws().project?.id))) return;
        if (inputId === "chat-input" && window.WorkspaceRefs?.tryHandleSlashCommand?.()) {
          return;
        }
        if (inputId === "chat-input" && window.WorkspaceSteering?.isActive()) {
          window.WorkspaceSteering.submitFromKeyboard(e.ctrlKey || e.metaKey);
          return;
        }
        const submit = formEl.querySelector<HTMLButtonElement>("button[type=submit]");
        if (!ws().readonly && submit && !submit.disabled) formEl.requestSubmit(submit);
      }
    };
  }

  const stopAgentBtn = $<HTMLButtonElement>("stop-agent");
  if (stopAgentBtn) {
    stopAgentBtn.onclick = () =>
      action(stopAgentBtn, async () => {
        const pid = ws().project?.id;
        if (!pid) return;
        await api("stop", { project: pid });
        toast(SimjectureI18n.message("ui.stopping-agent"));
      });
  }

  const fileInput = $<HTMLInputElement>("file-input");
  if (fileInput) {
    fileInput.onchange = () => {
      void uploadProjectFiles(fileInput);
    };
  }

  const homeFileInput = $<HTMLInputElement>("home-file-input");
  if (homeFileInput) {
    homeFileInput.onchange = () => {
      stageHomeFiles(homeFileInput.files);
      homeFileInput.value = "";
    };
  }

  for (const inputId of ["file-input", "home-file-input"] as const) {
    const label = document.querySelector<HTMLElement>(`label[for="${inputId}"]`);
    if (label) {
      label.addEventListener("click", (e) => {
        if (label.getAttribute("aria-disabled") !== "true") return;
        e.preventDefault();
        if (isHosted() && !ws().readonly && !ws().hosting?.permissions?.upload_files) {
          toast(SimjectureI18n.message("ui.sign-in-to-add-files"), true);
        }
      });
    }
  }
}
