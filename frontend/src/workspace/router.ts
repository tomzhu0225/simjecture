import { dualAgent } from "./dual-agent.ts";
import type { WaTabElement, WaTabGroupElement } from "../../types/webawesome.d.ts";
import { scrollIntoViewSafe } from "../shared/motion.ts";
import { setProjectLoadingState } from "./projects.ts";
import { renderSidebarShowcases } from "./showcase.ts";
import { $, h, isAbortError, isHosted, toast, workspaceHooks, ws } from "./state.ts";

let routeAbortController: AbortController | null = null;
const viewFetchInFlight = new Map<string, { promise: Promise<void>; signal?: AbortSignal }>();

export function clearViewFetchInFlight(): void {
  viewFetchInFlight.clear();
}

function runViewFetch(
  key: string,
  task: () => Promise<void>,
  signal: AbortSignal | undefined,
  onError: (e: unknown) => void,
): void {
  const existing = viewFetchInFlight.get(key);
  if (existing && !existing.signal?.aborted) return;
  let raw: Promise<void>;
  try {
    raw = Promise.resolve(task());
  } catch (err) {
    onError(err);
    return;
  }
  const entry: { promise: Promise<void>; signal?: AbortSignal } = {
    promise: raw,
    signal,
  };
  viewFetchInFlight.set(key, entry);
  entry.promise = raw.catch(onError).finally(() => {
    if (viewFetchInFlight.get(key) === entry) {
      viewFetchInFlight.delete(key);
    }
  });
}

function setBrowserHash(rawHash: string): void {
  const normalized = rawHash.startsWith("#") ? rawHash : `#${rawHash}`;
  if (typeof location !== "undefined" && location.hash === normalized) return;
  if (typeof history !== "undefined" && typeof history.pushState === "function") {
    history.pushState(null, "", normalized);
  } else if (typeof location !== "undefined") {
    location.hash = rawHash;
  }
}

export function abortRouteRequests(): AbortSignal {
  if (routeAbortController) routeAbortController.abort();
  routeAbortController = new AbortController();
  return routeAbortController.signal;
}

export function projectHash(id: string, options: Record<string, string> = {}): string {
  const currentState = ws();
  const study =
    id === currentState.project?.id
      ? window.StudyNavigation.selected(currentState.project, currentState.routeStudy)
      : null;
  return new URLSearchParams({ project: id, ...(study ? { study } : {}), ...options }).toString();
}

export function projectLink(id: string, options: Record<string, string> = {}): string {
  return `#${h.projectHash(id, options)}`;
}

export function syncSelectedStudy(): void {
  const currentState = ws();
  if (!currentState.project) return;
  currentState.routeStudy = window.StudyNavigation.selected(
    currentState.project,
    currentState.routeStudy,
  );
  const runs = $("study-runs");
  if (!runs) return;
  for (const card of runs.querySelectorAll<HTMLElement>(".study-card")) {
    const selected = card.id === `study-${currentState.routeStudy}`;
    card.classList.toggle("selected-study", selected);
    const marker = card.querySelector(".study-selection");
    if (marker) {
      SimjectureI18n.bindText(marker, () =>
        selected ? SimjectureI18n.t("ui.selected-study") : SimjectureI18n.t("ui.select-study"),
      );
    }
  }
}

export function syncInspectorMode(): void {
  const currentState = ws();
  const studyModeActive =
    currentState.view === "project" &&
    currentState.mode === "autonomous" &&
    Boolean(currentState.project?.studies?.length);
  const inspector = $("research-inspector");
  const wasStudy = inspector?.dataset?.inspectorMode === "study";
  if (inspector) inspector.dataset.inspectorMode = studyModeActive ? "study" : "interactive";
  const tabs = $<WaTabGroupElement>("inspector-tabs");
  if (tabs) tabs.hidden = false;
  for (const id of [
    "study-inspector-tab",
    "study-inspector-panel",
    "study-swarm-slot",
    "study-simulations-slot",
  ]) {
    const slot = $(id);
    if (slot) {
      slot.hidden = !studyModeActive;
      if (id === "study-inspector-tab") {
        (slot as unknown as WaTabElement).disabled = !studyModeActive;
        slot.toggleAttribute?.("disabled", !studyModeActive);
      }
    }
  }

  if (tabs) {
    const activeTab = tabs.active || tabs.getAttribute?.("active");
    if (!wasStudy && studyModeActive) {
      if (activeTab !== "side-chat") {
        tabs.active = "study";
        tabs.setAttribute?.("active", "study");
      }
    } else if (!studyModeActive) {
      if (activeTab === "study") {
        tabs.active = "files";
        tabs.setAttribute?.("active", "files");
      }
    }
  }
  const selectedCampaign = studyModeActive
    ? (typeof window !== "undefined" &&
        window.StudyNavigation?.selected?.(currentState.project, currentState.routeStudy)) ||
      currentState.routeStudy ||
      currentState.project?.studies?.at?.(-1)?.campaign ||
      null
    : null;
  const studyData = selectedCampaign
    ? (currentState.studyCache?.[selectedCampaign] as Record<string, unknown> | undefined)
    : undefined;
  const live = studyData?.live as
    | { swarm?: { counts?: { total?: number; active?: number } }; experiments?: unknown[] }
    | undefined;
  const report = studyData?.report as { experiments?: unknown[] } | undefined;
  const hostedMode = isHosted();

  const swarmBadge = $("swarm-count");
  if (swarmBadge) {
    if (studyModeActive) {
      const counts =
        hostedMode && !currentState.project?.showcase ? null : live?.swarm?.counts;
      const total = Number(counts?.total || 0);
      const active = Number(counts?.active || 0);
      SimjectureI18n.content(swarmBadge, total ? String(total) : "");
      swarmBadge.classList.toggle("is-active", active > 0);
      swarmBadge.dataset.count = String(total);
    } else {
      const swarms = currentState.project?.swarms || [];
      const activeWorkers = swarms.reduce((acc, s) => acc + (s.counts?.active || 0), 0);
      const totalWorkers = swarms.reduce((acc, s) => acc + (s.counts?.total || 0), 0);
      SimjectureI18n.content(
        swarmBadge,
        activeWorkers
          ? SimjectureI18n.message("workspace.subagents.activeCount", { count: activeWorkers })
          : String(totalWorkers),
      );
      swarmBadge.classList.toggle("is-active", activeWorkers > 0);
      swarmBadge.dataset.count = String(totalWorkers);
    }
  }

  const simBadge = $("simulation-count");
  if (simBadge) {
    if (studyModeActive) {
      const experiments = live?.experiments || report?.experiments || [];
      const count = experiments.length;
      SimjectureI18n.content(simBadge, count ? String(count) : "");
      simBadge.dataset.count = String(count);
    } else {
      const simulations = (currentState.project?.simulations || []).filter(
        (j) => !j?.swarm_id && j?.kind !== "command",
      );
      SimjectureI18n.content(simBadge, String(simulations.length));
      simBadge.dataset.count = String(simulations.length);
    }
  }
}

export function view(rawName: string): void {
  const currentState = ws();
  const hostedMode = isHosted();
  let name = rawName;
  if (
    hostedMode &&
    (name === "machines" || (name === "knowledge" && !currentState.hosting?.permissions?.knowledge))
  ) {
    name = "home";
    if (currentState.routing && typeof history !== "undefined" && typeof history.replaceState === "function") {
      history.replaceState(null, "", "#home");
    }
  }
  if (name === "project" && !currentState.project && !currentState.loadingProjectId) {
    name = "home";
  }
  if (name !== "project") {
    if (currentState.loadingProjectId) setProjectLoadingState(false);
    currentState.loadingProjectId = null;
    ++currentState.projectRequest;
    currentState.studyLiveActive = false;
    currentState.studyRevision = "";
    currentState.studyRenderedSelection = null;
    currentState.studyRenderedStudies = "";
    (window as unknown as { SimjectureStudyLive?: { destroy?: () => void } }).SimjectureStudyLive?.destroy?.();
    for (const slotId of ["study-tab-slot", "study-swarm-slot", "study-simulations-slot"]) {
      $(slotId)?.replaceChildren?.();
    }
  }

  const changed = currentState.view !== name;
  if (changed && window.WorkspaceTour?.open) window.WorkspaceTour.stop();
  if (changed && typeof matchMedia === "function" && matchMedia("(max-width: 600px)").matches) {
    globalThis.WorkspacePanels?.set("left", true);
  }
  currentState.view = name;
  if (name === "home") dualAgent?.activate(null);
  if (name === "project" && !currentState.loadingProjectId) dualAgent?.activate(currentState.project);
  h.syncInspectorMode();
  const rightToggle = $("right-sidebar-toggle");
  if (rightToggle) rightToggle.hidden = name !== "project";
  for (const section of document.querySelectorAll<HTMLElement>(".view")) {
    section.hidden = section.id !== `view-${name}`;
  }
  for (const item of document.querySelectorAll<HTMLElement>("[data-view]")) {
    const active = item.dataset.view === name;
    item.classList.toggle("active", active);
    if (active) item.setAttribute("aria-current", "page");
    else item.removeAttribute("aria-current");
  }
  if (!currentState.routing && name !== "collection") {
    const activeProjectId = currentState.loadingProjectId || currentState.project?.id;
    const targetHash =
      name === "project" && activeProjectId
        ? h.projectHash(activeProjectId, { view: currentState.mode })
        : name;
    setBrowserHash(targetHash);
  }
  if (name === "project") globalThis.WorkspacePanels?.restore?.();
  if (name !== "collection") {
    (globalThis as unknown as { WorkspaceProjects?: { render?: () => void } }).WorkspaceProjects?.render?.();
  }
  renderSidebarShowcases();
  const signal = changed ? abortRouteRequests() : undefined;
  const ignoreAbort = (e: unknown) => {
    if (!isAbortError(e)) toast(e instanceof Error ? e.message : String(e), true);
  };
  if (name === "tools" && (changed || !currentState.tools.length)) {
    runViewFetch("tools", () => h.refreshTools(signal), signal, ignoreAbort);
  }
  if (name === "benchmarks" && changed) {
    runViewFetch("benchmarks", () => h.refreshBenchmarks(signal), signal, ignoreAbort);
  }
  if (name === "machines" && changed) {
    runViewFetch("machines", () => h.refreshMachines(signal), signal, ignoreAbort);
  }
  if (name === "knowledge" && changed) {
    const knowledge = (globalThis as unknown as { WorkspaceKnowledge?: { show?: () => Promise<void> } }).WorkspaceKnowledge;
    if (knowledge?.show) {
      runViewFetch("knowledge", () => knowledge.show!(), signal, ignoreAbort);
    }
  }
  if (name === "home" && currentState.token && changed) {
    runViewFetch(
      "home",
      async () => {
        await h.renderAgent(undefined, "home");
      },
      signal,
      ignoreAbort,
    );
  }
}

let userModeSeq = 0;

export function mode(
  name: string,
  { force = false, fromRoute = false }: { force?: boolean; fromRoute?: boolean } = {},
): void {
  const currentState = ws();
  const changed = currentState.mode !== name;
  if (!fromRoute) userModeSeq += 1;
  currentState.mode = name;
  if (name !== "autonomous") {
    currentState.studyLiveActive = false;
    currentState.studyRevision = "";
    currentState.studyRenderedSelection = null;
    currentState.studyRenderedStudies = "";
    (window as unknown as { SimjectureStudyLive?: { destroy?: () => void } }).SimjectureStudyLive?.destroy?.();
    for (const slotId of ["study-tab-slot", "study-swarm-slot", "study-simulations-slot"]) {
      $(slotId)?.replaceChildren?.();
    }
  }
  h.syncSelectedStudy();
  h.syncInspectorMode();
  const interactivePanel = $("interactive-panel");
  const autonomousPanel = $("autonomous-panel");
  if (interactivePanel) interactivePanel.hidden = name !== "interactive";
  if (autonomousPanel) autonomousPanel.hidden = name !== "autonomous";
  const newStudyBtn = $("new-study");
  if (newStudyBtn) {
    const p = currentState.project;
    const pendingBrief = Boolean(p?.brief && !p?.brief_launched);
    const preparing = Boolean(!pendingBrief && !p?.brief_launched);
    newStudyBtn.hidden =
      name !== "autonomous" || !p?.studies?.length || preparing || pendingBrief;
  }
  const interactiveBtn = $("interactive-mode");
  const autonomousBtn = $("autonomous-mode");
  interactiveBtn?.classList.toggle("selected", name === "interactive");
  autonomousBtn?.classList.toggle("selected", name === "autonomous");
  interactiveBtn?.setAttribute("aria-pressed", String(name === "interactive"));
  autonomousBtn?.setAttribute("aria-pressed", String(name === "autonomous"));
  if ((!currentState.routing || !fromRoute) && currentState.view === "project" && currentState.project) {
    const nextHash = h.projectHash(currentState.project.id, { view: name });
    setBrowserHash(nextHash);
  }
  if (name === "autonomous" && (changed || force)) {
    h.showStudyExplainer();
    const ignoreAbort = (e: unknown) => {
      if (!isAbortError(e)) toast(e instanceof Error ? e.message : String(e), true);
    };
    if (!isHosted()) {
      h.refreshTools().catch(ignoreAbort);
    }
    if (!currentState.routing || !fromRoute) {
      h.renderStudies().catch(ignoreAbort);
    }
  }
}

export async function followRoute({ reveal = true }: { reveal?: boolean } = {}): Promise<void> {
  const currentState = ws();
  if (currentState.routing) return;
  let initial = location.hash;
  // Leaving an action's route dismisses it; a late response must not navigate back.
  if (currentState.researchAction && currentState.researchAction.route !== initial) {
    const departed = currentState.researchAction;
    departed.dialog?.close();
    if (currentState.researchAction === departed) currentState.researchAction = null;
  }
  currentState.routing = true;
  try {
    const params = new URLSearchParams(location.hash.slice(1));
    const id = params.get("project");
    const hostedMode = isHosted();
    const knowledge = (globalThis as unknown as {
      WorkspaceKnowledge?: { openRoute?: (p: URLSearchParams) => Promise<void> };
    }).WorkspaceKnowledge;
    const projectsOrg = (globalThis as unknown as {
      WorkspaceProjects?: {
        select?: (id: string, navigate: boolean) => boolean;
        setSelected?: (id: string | null) => void;
      };
    }).WorkspaceProjects;

    if (params.get("knowledge") && (!hostedMode || currentState.hosting?.permissions?.knowledge)) {
      h.view("knowledge");
      await knowledge?.openRoute?.(params);
    } else if (id) {
      const startModeSeq = userModeSeq;
      if (currentState.project?.id !== id || currentState.loadingProjectId) {
        if (!(await h.openProject(id))) return;
      } else {
        h.view("project");
      }
      currentState.routeStudy = window.StudyNavigation.selected(
        currentState.project,
        params.get("study"),
      );
      const requestedView = params.get("view");
      const autoStudy = Boolean(
        !requestedView &&
          currentState.project?.cli_attached &&
          (!currentState.project.messages || !currentState.project.messages.length) &&
          currentState.project.studies?.length,
      );
      if (userModeSeq === startModeSeq) {
        h.mode(
          requestedView === "autonomous" || requestedView === "study" || autoStudy
            ? "autonomous"
            : "interactive",
          { fromRoute: true },
        );
      }
      if (location.hash !== initial) return;
      if (currentState.routeStudy && params.get("study") !== currentState.routeStudy) {
        params.set("study", currentState.routeStudy);
        history.replaceState(null, "", `#${params}`);
        initial = location.hash;
      }
      if (currentState.mode === "autonomous") {
        await h.renderStudies();
        if (currentState.routeStudy) {
          scrollIntoViewSafe(document.getElementById(`study-${currentState.routeStudy}`), {
            block: "start",
          });
        }
      }
      if (currentState.mode === "interactive" && params.get("turn")) {
        scrollIntoViewSafe(document.getElementById(`turn-assistant-${params.get("turn")}`), {
          block: "start",
        });
      }
      const simOrCmd = params.get("simulation") || params.get("command");
      if (simOrCmd) {
        await h.getMonitor()?.open(simOrCmd, { reveal });
      }
      const requestedTab = params.get("tab");
      if (requestedTab) {
        const tabsEl = $<WaTabGroupElement>("inspector-tabs");
        if (tabsEl) {
          window.WorkspacePanels?.set?.("right", false);
          tabsEl.active = requestedTab;
          tabsEl.setAttribute("active", requestedTab);
        }
      }
      const requestedFile = params.get("file");
      if (requestedFile) {
        const filesApi = window.WorkspaceFiles as
          | { open?: (path: string, opts?: Record<string, unknown>) => Promise<void> }
          | undefined;
        await filesApi?.open?.(requestedFile, {
          source: "files",
          preferredView:
            params.get("file_view") || (requestedFile.endsWith(".tex") ? "split" : undefined),
        });
      }
    } else if (params.get("collection") && projectsOrg?.select?.(params.get("collection")!, false)) {
      if (params.get("view") === "new") {
        currentState.project = null;
        h.view("home");
        h.renderProjects();
      }
    } else {
      const target = location.hash.slice(1);
      const nextView = ["settings", "tools", "benchmarks", "machines", "knowledge"].includes(target)
        ? target
        : "home";
      if (nextView === "home") projectsOrg?.setSelected?.(null);
      h.view(nextView);
    }
  } finally {
    currentState.routing = false;
    if (location.hash !== initial) {
      h.followRoute().catch((e) => {
        if (!isAbortError(e)) toast(e instanceof Error ? e.message : String(e), true);
      });
    }
  }
}

export function initRouterUi(): void {
  workspaceHooks.projectHash = projectHash;
  workspaceHooks.projectLink = projectLink;
  workspaceHooks.syncSelectedStudy = syncSelectedStudy;
  workspaceHooks.syncInspectorMode = syncInspectorMode;
  workspaceHooks.view = view;
  workspaceHooks.mode = mode;
  workspaceHooks.followRoute = followRoute;
}
