import { createDialog } from "../shared/dom.ts";
import { icon } from "../shared/icons.ts";
import { SmartPoller } from "../shared/poller.ts";
import {
  bindGraphCanvasPan,
  changeZoom,
  fitGraph,
  graphData,
  handleGraphWheel,
  isScientificClaim,
  loadGraphPositions,
  renderGraph,
  resetGraphLayout,
  setGraphInspectorCallback,
  toggleClaimKinds,
} from "./claim-graph.ts";
import {
  abortExecutionConsole,
  computeExecutionSignature,
  patchExecutionLive,
  renderExecutions,
} from "./executions.ts";
import { renderInspector } from "./inspector.ts";
import {
  applyBootstrapLaunchDefaults,
  bindLaunchDialogEvents,
  setLaunchCallbacks,
} from "./launch-dialog.ts";
import {
  computeTraceSignature,
  patchTraceTimers,
  renderLoopProgress,
  renderResearchTrace,
  setTraceControlCallback,
} from "./research-trace.ts";
import {
  activeDocument,
  activeHistory,
  activeLocation,
  activeState,
  activeWindow,
  artifactUrl,
  bindElements,
  clear,
  compactNumber,
  countBy,
  debounce,
  element,
  formatDuration,
  formatInteger,
  getEl,
  isAbortError,
  markdownBlock,
  markdownPlainText,
  monitorApi,
  option,
  paragraph,
  renderMarkdown,
  resetRenderSignatures,
  setBadge,
  setSync,
  showToast,
  signature,
  testOverrides,
  uiTabs,
  type CampaignCard,
  type MonitorBootstrap,
  type MonitorControls,
  type MonitorSnapshotInner,
  type MonitorSnapshotPayload,
} from "./state.ts";
import { resetStudySwarmHost, setSwarmCallbacks } from "./study-swarm.ts";

let monitorPoller: SmartPoller | null = null;
let monitorPollerIntervalMs = 0;
let monitorAuthPaused = false;

const TERMINAL_MONITOR_STATUSES = new Set([
  "terminal",
  "completed",
  "completed_with_issues",
  "cancelled",
  "failed",
  "provider_failed",
  "budget_exhausted",
]);

export function isTerminalCampaignSnapshot(
  payload: MonitorSnapshotPayload | null | undefined,
): boolean {
  const snap = payload?.snapshot;
  if (!snap) return false;
  if (snap.process_live) return false;
  const execStatus = String(snap.execution_status || "");
  const phase = String(snap.phase || "");
  const engineStatus = String(payload?.engine?.status || "");
  return (
    execStatus === "terminal" ||
    TERMINAL_MONITOR_STATUSES.has(phase) ||
    TERMINAL_MONITOR_STATUSES.has(engineStatus)
  );
}

function isUnauthorizedError(error: unknown): boolean {
  return Boolean(
    error &&
      typeof error === "object" &&
      "status" in error &&
      Number((error as { status?: unknown }).status) === 401,
  );
}

function desiredMonitorPollIntervalMs(): number {
  const pollOverride = (globalThis as { __SIMJECTURE_TEST_POLL_MS__?: number })
    .__SIMJECTURE_TEST_POLL_MS__;
  const activeMs = typeof pollOverride === "number" && pollOverride > 0 ? pollOverride : 1000;
  const terminalMs =
    typeof pollOverride === "number" && pollOverride > 0 ? Math.max(pollOverride * 4, 200) : 15000;
  return isTerminalCampaignSnapshot(activeState().snapshot) ? terminalMs : activeMs;
}

function createMonitorPoller(intervalMs: number): SmartPoller {
  monitorPollerIntervalMs = intervalMs;
  return new SmartPoller({
    intervalMs,
    maxBackoffMs: Math.max(15000, intervalMs * 2),
    shouldPoll: () => !monitorAuthPaused && !activeState().pollInFlight,
    onTick: (signal) => pollTick(signal),
    onError: (error) => {
      if (isUnauthorizedError(error)) {
        monitorAuthPaused = true;
        monitorPoller?.stop();
      }
    },
  });
}

function syncMonitorPoller(): void {
  if (!monitorPoller) return;
  if (monitorAuthPaused) {
    monitorPoller.stop();
    return;
  }
  const nextInterval = desiredMonitorPollIntervalMs();
  if (nextInterval !== monitorPollerIntervalMs) {
    monitorPoller.dispose();
    monitorPoller = createMonitorPoller(nextInterval);
    monitorPoller.start(false);
  } else if (!monitorPoller.isRunning) {
    monitorPoller.start(false);
  }
}

export function getMonitorPoller(): SmartPoller | null {
  return monitorPoller;
}

export function getMonitorPollerIntervalMs(): number {
  return monitorPollerIntervalMs;
}

export function applyStoredTheme(): void {
  updateThemeButton();
  activeWindow().addEventListener("workspace-theme", () => {
    updateThemeButton();
  });
}

export function toggleTheme(): void {
  const doc = activeDocument();
  activeWindow().WorkspaceTheme.set(
    doc.documentElement.dataset.theme === "dark" ? "light" : "dark",
  );
}

export function updateThemeButton(): void {
  const btn = getEl("theme-button");
  if (!btn) return;
  const dark = activeDocument().documentElement.dataset.theme === "dark";
  btn.replaceChildren(icon(dark ? "sun" : "moon", { size: 16 }));
  SimjectureI18n.attribute(btn, "aria-label", () =>
    dark ? SimjectureI18n.t("ui.use-light-theme") : SimjectureI18n.t("ui.use-dark-theme"),
  );
  SimjectureI18n.attribute(btn, "title", () =>
    dark ? SimjectureI18n.t("ui.use-light-theme") : SimjectureI18n.t("ui.use-dark-theme"),
  );
}

function toggleRootHypothesis(): void {
  const heading = getEl("root-hypothesis");
  if (!heading) return;
  const expanded = heading.classList.toggle("is-expanded");
  heading.setAttribute("aria-expanded", String(expanded));
}

export function bindEvents(): void {
  const st = activeState();
  getEl<HTMLSelectElement>("campaign-select")?.addEventListener("change", (event) => {
    const target = event.target as HTMLSelectElement | null;
    if (target?.value) void selectCampaign(target.value);
  });
  bindLaunchDialogEvents();
  getEl("pause-button")?.addEventListener("click", () => void controlCampaign("pause"));
  getEl("resume-button")?.addEventListener("click", () => void controlCampaign("resume"));
  getEl("cancel-button")?.addEventListener("click", () => void controlCampaign("cancel"));
  getEl("theme-button")?.addEventListener("click", toggleTheme);

  const rootHeading = getEl("root-hypothesis");
  if (rootHeading) {
    rootHeading.setAttribute("tabindex", "0");
    rootHeading.setAttribute("role", "button");
    rootHeading.setAttribute("aria-expanded", String(rootHeading.classList.contains("is-expanded")));
    rootHeading.addEventListener("click", toggleRootHypothesis);
    rootHeading.addEventListener("keydown", (event) => {
      if (event.key === "Enter" || event.key === " ") {
        event.preventDefault();
        toggleRootHypothesis();
      }
    });
  }

  getEl("claim-kind-toggle")?.addEventListener("click", toggleClaimKinds);
  getEl("zoom-in")?.addEventListener("click", () => changeZoom(0.15));
  getEl("zoom-out")?.addEventListener("click", () => changeZoom(-0.15));
  getEl("zoom-fit")?.addEventListener("click", fitGraph);
  getEl("reset-layout")?.addEventListener("click", resetGraphLayout);
  getEl("graph-viewport")?.addEventListener("wheel", handleGraphWheel, { passive: false });
  bindGraphCanvasPan();

  for (const tab of uiTabs) {
    tab.addEventListener("click", () => {
      if (tab.dataset.tab) setTab(tab.dataset.tab);
    });
    tab.addEventListener("keydown", (event) => {
      if (!["ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key) || !uiTabs.length) return;
      event.preventDefault();
      const idx = uiTabs.indexOf(tab);
      let nextIdx = idx;
      if (event.key === "ArrowRight") nextIdx = (idx + 1) % uiTabs.length;
      else if (event.key === "ArrowLeft") nextIdx = (idx - 1 + uiTabs.length) % uiTabs.length;
      else if (event.key === "Home") nextIdx = 0;
      else if (event.key === "End") nextIdx = uiTabs.length - 1;
      const next = uiTabs[nextIdx];
      if (next?.dataset.tab) {
        setTab(next.dataset.tab);
        next.focus();
      }
    });
  }

  activeWindow().addEventListener("popstate", () => {
    const campaign = new URLSearchParams(activeLocation().search).get("campaign");
    if (campaign && st.campaigns.some((item) => item.id === campaign)) {
      void selectCampaign(campaign, { history: false });
    } else if (!campaign) {
      if (st.campaigns.length) {
        void selectCampaign(st.campaigns[0].id, { history: false });
      } else {
        st.selectedCampaign = null;
        st.snapshot = null;
        showEmptyState();
      }
    }
  });

  activeWindow().addEventListener(
    "resize",
    debounce(() => {
      if (st.snapshot) renderGraph(true);
    }, 160),
  );
}

export async function bootstrapMonitor(
  signal?: AbortSignal,
  notifyOnError = true,
): Promise<boolean> {
  const st = activeState();
  setSync("connecting", SimjectureI18n.message("ui.connecting"));
  try {
    await globalThis.SimjectureI18n?.ready;
    const bootstrap = await monitorApi<MonitorBootstrap>("/api/bootstrap", signal ? { signal } : {});
    if (signal?.aborted) return false;
    st.campaigns = bootstrap.campaigns || [];
    st.controlToken = bootstrap.control_token ?? null;
    st.allowMutations = Boolean(bootstrap.allow_mutations);
    st.bootstrapped = true;
    monitorAuthPaused = false;
    const requested = new URLSearchParams(activeLocation().search).get("campaign");
    st.selectedCampaign = st.campaigns.some((c) => c.id === requested)
      ? requested
      : bootstrap.selected_campaign ?? null;
    applyBootstrapLaunchDefaults(bootstrap);
    (testOverrides.loadGraphPositions ?? loadGraphPositions)();
    const newRunBtn = getEl<HTMLButtonElement>("new-run-button");
    const emptyNewRunBtn = getEl<HTMLButtonElement>("empty-new-run");
    if (newRunBtn) newRunBtn.disabled = !st.allowMutations;
    if (emptyNewRunBtn) emptyNewRunBtn.disabled = !st.allowMutations;
    renderCampaignPicker();
    writeCampaignRoute("replaceState");
    if (st.selectedCampaign) {
      await (testOverrides.refreshSnapshot ?? refreshSnapshot)(true, signal);
    } else {
      showEmptyState();
      setSync("online", SimjectureI18n.message("ui.ready"));
    }
    return true;
  } catch (error) {
    if (isAbortError(error) || signal?.aborted) return false;
    if (isUnauthorizedError(error)) {
      monitorAuthPaused = true;
      monitorPoller?.stop();
    }
    showEmptyState();
    setSync("offline", SimjectureI18n.message("ui.disconnected"));
    if (notifyOnError) {
      showToast(error instanceof Error ? error.message : String(error), true);
    }
    if (!notifyOnError) throw error;
    return false;
  }
}

export async function pollTick(signal?: AbortSignal): Promise<void> {
  const st = activeState();
  if (st.pollInFlight) return;
  if (!st.bootstrapped) {
    await bootstrapMonitor(signal, false);
    return;
  }
  if (!st.selectedCampaign) {
    const previous = st.selectedCampaign;
    await refreshCampaigns(signal, { throwOnError: true });
    if (st.selectedCampaign && st.selectedCampaign !== previous) {
      (testOverrides.loadGraphPositions ?? loadGraphPositions)();
      writeCampaignRoute("replaceState");
      await (testOverrides.refreshSnapshot ?? refreshSnapshot)(true, signal);
    }
    return;
  }
  st.pollCount += 1;
  await refreshSnapshot(false, signal, { throwOnError: true });
  if (st.pollCount % 10 === 0) {
    await refreshCampaigns(signal);
  }
}

export async function initialize(): Promise<void> {
  monitorAuthPaused = false;
  await bootstrapMonitor(undefined, true);
  if (monitorPoller) monitorPoller.dispose();
  monitorPoller = createMonitorPoller(desiredMonitorPollIntervalMs());
  if (!monitorAuthPaused) {
    monitorPoller.start(false);
  }
}

export async function refreshCampaigns(
  signal?: AbortSignal,
  opts: { throwOnError?: boolean } = {},
): Promise<void> {
  try {
    const payload = await monitorApi<{ campaigns?: CampaignCard[] }>(
      "/api/campaigns",
      signal ? { signal } : {},
    );
    if (signal?.aborted) return;
    activeState().campaigns = payload.campaigns || [];
    renderCampaignPicker();
  } catch (error) {
    if (isAbortError(error) || signal?.aborted) return;
    if (isUnauthorizedError(error)) {
      monitorAuthPaused = true;
      monitorPoller?.stop();
      setSync("offline", SimjectureI18n.message("ui.disconnected"));
    }
    if (opts.throwOnError) throw error;
  }
}

function setSnapshotErrorBanner(message: string | null): void {
  const doc = activeDocument();
  const main = doc?.getElementById?.("main-content");
  if (!main) return;
  let banner = doc.getElementById("snapshot-error-banner");
  if (!message) {
    banner?.remove();
    return;
  }
  if (!banner) {
    banner = element("section", "notice-warning snapshot-error-banner");
    banner.id = "snapshot-error-banner";
    banner.setAttribute("role", "alert");
    main.prepend(banner);
  }
  clear(banner);
  banner.append(paragraph(null, message));
  const retryBtn = element("button", "button quiet", SimjectureI18n.message("workspace.swarm.retryWorker"));
  retryBtn.type = "button";
  retryBtn.addEventListener("click", () => {
    void refreshSnapshot(true);
  });
  banner.append(retryBtn);
}

export async function refreshSnapshot(
  force: boolean,
  signal?: AbortSignal,
  opts: { throwOnError?: boolean } = {},
): Promise<void> {
  const st = activeState();
  if (!st.selectedCampaign) return;
  const campaign = st.selectedCampaign;
  const request = ++st.snapshotRequest;
  st.pollInFlight = true;
  try {
    const payload = await monitorApi<MonitorSnapshotPayload>(
      `/api/snapshot?campaign=${encodeURIComponent(campaign)}`,
      signal ? { signal } : {},
    );
    if (signal?.aborted || request !== st.snapshotRequest || campaign !== st.selectedCampaign) return;
    st.snapshot = payload;
    st.snapshotError = null;
    monitorAuthPaused = false;
    setSnapshotErrorBanner(null);
    (testOverrides.renderSnapshot ?? renderSnapshot)(force);
    setSync("online", SimjectureI18n.message("ui.live"));
    syncMonitorPoller();
  } catch (error) {
    if (isAbortError(error) || signal?.aborted) return;
    if (request !== st.snapshotRequest || campaign !== st.selectedCampaign) return;
    const message = error instanceof Error ? error.message : String(error);
    if (isUnauthorizedError(error)) {
      monitorAuthPaused = true;
      monitorPoller?.stop();
      setSync("offline", SimjectureI18n.message("ui.disconnected"));
    } else {
      setSync("offline", SimjectureI18n.message("ui.retrying"));
    }
    if (force) showToast(message, true);
    if (!st.snapshot) {
      st.snapshotError = message;
      setSnapshotErrorBanner(message);
    }
    if (opts.throwOnError) throw error;
  } finally {
    if (request === st.snapshotRequest) st.pollInFlight = false;
  }
}

export function writeCampaignRoute(method: "pushState" | "replaceState" = "pushState"): void {
  const st = activeState();
  if (!st.selectedCampaign) return;
  const loc = activeLocation();
  const url = new URL(loc.href);
  url.searchParams.set("campaign", st.selectedCampaign);
  if (url.href !== loc.href) activeHistory()[method](null, "", url);
}

export async function activateCampaign(
  token: string,
  options: { history?: boolean; forceReset?: boolean; renderPicker?: boolean } = {},
): Promise<void> {
  const { history: updateHistory = true, forceReset = false, renderPicker = false } = options;
  const st = activeState();
  if (!token || (!forceReset && token === st.selectedCampaign)) return;
  st.selectedCampaign = token;
  if (updateHistory) writeCampaignRoute();
  const select = getEl<HTMLSelectElement>("campaign-select");
  if (select) select.value = token;
  const nav = getEl("study-navigation");
  if (nav) nav.hidden = true;
  const returned = getEl<HTMLAnchorElement>("conversation-return");
  if (returned) {
    returned.href = "/workspace";
    SimjectureI18n.bindText(returned, () => SimjectureI18n.t("ui.workspace"));
  }
  for (const id of ["continue-study-link", "steer-study-link"]) {
    const link = getEl(id);
    if (link) link.hidden = true;
  }
  abortExecutionConsole();
  st.selectedClaim = null;
  st.selectedStage = null;
  st.selectedExecution = null;
  st.snapshot = null;
  st.snapshotError = null;
  setSnapshotErrorBanner(null);
  const dashboard = getEl("dashboard");
  if (dashboard) dashboard.hidden = true;
  for (const id of ["pause-button", "resume-button", "cancel-button"]) {
    const btn = getEl<HTMLButtonElement>(id);
    if (btn) btn.disabled = true;
  }
  st.graphZoom = 1;
  st.graphHasFitted = false;
  st.graphDragging = false;
  st.graphPendingRender = false;
  (testOverrides.loadGraphPositions ?? loadGraphPositions)();
  st.expandedDetails?.clear();
  st.executionConsoleCache?.clear();
  st.executionConsoleErrors?.clear();
  st.executionLoads?.clear();
  st.swarmSelectedId = null;
  st.swarmView = "agents";
  st.swarmFilter = "all";
  st.swarmCollapsedStages?.clear();
  st.swarmBoardRecipient = "all";
  st.swarmBoardPosting = false;
  st.swarmStopInFlight?.clear();
  resetStudySwarmHost();
  const currentActionEl = getEl("current-action");
  if (currentActionEl) currentActionMemo.delete(currentActionEl);
  monitorAuthPaused = false;
  (testOverrides.resetRenderSignatures ?? resetRenderSignatures)();
  if (renderPicker) renderCampaignPicker();
  setSync("connecting", SimjectureI18n.message("ui.loading"));
  await (testOverrides.refreshSnapshot ?? refreshSnapshot)(true);
  syncMonitorPoller();
}

export async function selectCampaign(
  token: string,
  { history: updateHistory = true }: { history?: boolean } = {},
): Promise<void> {
  await activateCampaign(token, { history: updateHistory });
}

interface CampaignOptionSpec {
  value: string;
  missing: boolean;
  name: string;
  status: string;
  title: string;
}

const campaignPickerSigs = new WeakMap<HTMLSelectElement, string>();

function applyCampaignOptionSpec(item: HTMLOptionElement, spec: CampaignOptionSpec): void {
  const label = spec.missing
    ? SimjectureI18n.live(() => `${spec.value} \u00b7 ${SimjectureI18n.t("ui.unavailable-2")}`)
    : SimjectureI18n.live(() => `${spec.name} \u00b7 ${SimjectureI18n.label(spec.status)}`);
  SimjectureI18n.content(item, label);
  if (spec.missing) {
    SimjectureI18n.attribute(item, "title", () => null);
  } else {
    SimjectureI18n.attribute(item, "title", () => spec.title);
  }
}

export function renderCampaignPicker(): void {
  const select = getEl<HTMLSelectElement>("campaign-select");
  if (!select) return;
  const st = activeState();
  const previous = st.selectedCampaign;
  if (!st.campaigns.length) {
    if (
      campaignPickerSigs.get(select) === "empty" &&
      select.disabled &&
      select.options.length === 1 &&
      select.options[0]?.value === ""
    ) {
      return;
    }
    clear(select);
    select.append(option("", SimjectureI18n.message("ui.no-campaigns-found")));
    select.disabled = true;
    campaignPickerSigs.set(select, "empty");
    return;
  }

  const desired: CampaignOptionSpec[] = [];
  if (previous && !st.campaigns.some((item) => item.id === previous)) {
    desired.push({ value: previous, missing: true, name: previous, status: "", title: "" });
  }
  for (const campaign of st.campaigns) {
    desired.push({
      value: campaign.id,
      missing: false,
      name: campaign.display_name || campaign.campaign_id || campaign.id,
      status: campaign.execution_status || "",
      title: campaign.hypothesis || campaign.path || "",
    });
  }

  const selectedValue = previous || st.campaigns[0].id;
  if (!previous) st.selectedCampaign = selectedValue;
  const nextSig = signature(desired);

  if (
    campaignPickerSigs.get(select) === nextSig &&
    !select.disabled &&
    select.options.length === desired.length
  ) {
    if (select.value !== selectedValue) select.value = selectedValue;
    return;
  }

  select.disabled = false;
  const sameOrder =
    select.options.length === desired.length &&
    desired.every((spec, idx) => select.options[idx]?.value === spec.value);
  if (sameOrder) {
    for (let i = 0; i < desired.length; i += 1) {
      applyCampaignOptionSpec(select.options[i], desired[i]);
    }
  } else {
    clear(select);
    for (const spec of desired) {
      const item = option(spec.value, "");
      applyCampaignOptionSpec(item, spec);
      select.append(item);
    }
  }
  select.value = selectedValue;
  campaignPickerSigs.set(select, nextSig);
}

export function renderSnapshot(force: boolean): void {
  const st = activeState();
  const data = st.snapshot;
  if (!data) return;
  const snapshot = data.snapshot || {};
  const emptyState = getEl("empty-state");
  const dashboard = getEl("dashboard");
  if (emptyState) emptyState.hidden = true;
  if (dashboard) dashboard.hidden = false;
  setSnapshotErrorBanner(null);
  renderStudyNavigation(data);

  const execution = snapshot.execution_status;
  const displayStatus = execution === "terminal" ? snapshot.phase : execution;
  setBadge(getEl("campaign-status"), displayStatus, displayStatus);
  const campaignIdEl = getEl("campaign-id");
  if (campaignIdEl) {
    SimjectureI18n.bindText(
      campaignIdEl,
      () =>
        data.display_name ||
        snapshot.identity?.campaign_id ||
        SimjectureI18n.t("ui.unnamed-campaign"),
    );
  }

  const hypothesis = snapshot.identity?.hypothesis || "";
  const instruction = snapshot.identity?.campaign_instruction || "";
  const headerSig = signature([hypothesis, instruction]);
  if (force || headerSig !== st.headerSignature) {
    st.headerSignature = headerSig;
    const rootHyp = getEl("root-hypothesis");
    if (rootHyp) {
      renderMarkdown(
        rootHyp,
        hypothesis || SimjectureI18n.live(() => SimjectureI18n.t("ui.hypothesis-not-yet-recorded")),
        { inline: true, autoMath: true },
      );
    }
    const guidanceDetails = getEl("guidance-details");
    const instructionEl = getEl("campaign-instruction");
    if (guidanceDetails) guidanceDetails.hidden = !instruction;
    if (instructionEl) {
      instructionEl.hidden = !instruction;
      if (instruction) {
        renderMarkdown(
          instructionEl,
          SimjectureI18n.live(() => SimjectureI18n.t("ui.guidance", { p0: instruction })),
        );
      } else {
        clear(instructionEl);
      }
    }
  }

  renderCurrentAction(snapshot, force);
  renderLoopProgress(data);
  renderMetrics(data);
  renderControls(data.controls || {});

  const claims = data.claim_graph?.nodes || [];
  const scientificClaims = claims.filter(isScientificClaim);
  const stages = data.commissioning?.stages || [];
  const claimDetails = data.claim_details || {};
  if (st.selectedStage && !stages.some((item) => item.id === st.selectedStage)) {
    st.selectedStage = null;
  }
  if (!st.selectedStage && (!st.selectedClaim || !claimDetails[st.selectedClaim])) {
    st.selectedClaim =
      claims.find((item) => item.id === "claim_root")?.id ||
      scientificClaims[0]?.id ||
      claims[0]?.id ||
      null;
  }

  const graphSig = signature([data.claim_graph || null, data.commissioning || null, st.showAllClaims]);
  if (force || graphSig !== st.graphSignature) {
    st.graphSignature = graphSig;
    renderGraph(!force && st.graphHasFitted);
  }

  const inspectorSig = signature([
    st.selectedClaim,
    st.selectedStage,
    (st.selectedClaim && claimDetails[st.selectedClaim]) || null,
    data.claim_graph || null,
    data.commissioning || null,
  ]);
  if (force || inspectorSig !== st.inspectorSignature) {
    st.inspectorSignature = inspectorSig;
    renderInspector();
  }

  const executionSig = computeExecutionSignature(data.executions);
  if (force || executionSig !== st.executionSignature) {
    st.executionSignature = executionSig;
    renderExecutions();
  } else {
    patchExecutionLive();
  }

  const traceSig = computeTraceSignature(snapshot, data.engine);
  if (force || traceSig !== st.traceSignature) {
    st.traceSignature = traceSig;
    renderResearchTrace();
  } else {
    patchTraceTimers(data);
  }

  const artifactSig = signature(data.artifacts || []);
  if (force || artifactSig !== st.artifactSignature) {
    st.artifactSignature = artifactSig;
    renderArtifacts();
  }

  const conclusionSig = signature(snapshot.report || null);
  if (force || conclusionSig !== st.conclusionSignature) {
    st.conclusionSignature = conclusionSig;
    renderConclusion();
  }
  st.snapshotRevision = data.revision ?? null;
  syncMonitorPoller();
}

interface CurrentActionMemo {
  actionKey: string;
  descriptionKey: string;
  labelKey: string;
}

const currentActionMemo = new WeakMap<HTMLElement, CurrentActionMemo>();

export function renderCurrentAction(snapshot: MonitorSnapshotInner, force = false): void {
  const container = getEl("current-action");
  if (!container) return;
  const symbol = container.querySelector<HTMLElement>(".action-symbol");
  const label = container.querySelector<HTMLElement>("small");
  const value = container.querySelector<HTMLElement>("strong");
  if (!symbol || !label || !value) return;

  const prev = force ? undefined : currentActionMemo.get(container);

  if (snapshot.current_action) {
    const iconName = snapshot.current_action.pending ? "clock" : "play";
    const jobId = snapshot.current_action.durable_job_id || "";
    const iteration = snapshot.current_action.iteration ?? 0;
    const actionKey = `active:${iconName}:${jobId}:${iteration}`;
    const wait =
      snapshot.current_action.wait_elapsed_seconds == null
        ? ""
        : ` \u00b7 ${formatDuration(snapshot.current_action.wait_elapsed_seconds)}`;
    const labelKey = `${actionKey}:${wait}`;
    const engineStatus = activeState().snapshot?.engine?.status;
    const rawDesc = snapshot.current_action.description || "";
    const isEngineStatusDesc = rawDesc === engineStatus;
    const descriptionKey = `active:${isEngineStatusDesc ? "status:" : "raw:"}${rawDesc}`;

    if (prev?.actionKey !== actionKey) {
      symbol.replaceChildren(icon(iconName, { size: 20 }));
    }
    if (prev?.labelKey !== labelKey) {
      const job = jobId
        ? SimjectureI18n.message("ui.current-job", {
            p0: jobId.slice(0, 12),
            p1: wait,
          })
        : SimjectureI18n.live(() => SimjectureI18n.t("ui.iteration-2", { p0: iteration }));
      SimjectureI18n.bindText(label, () => SimjectureI18n.t("ui.current-action", { p0: job }));
    }
    if (prev?.descriptionKey !== descriptionKey) {
      const description = isEngineStatusDesc
        ? SimjectureI18n.live(() => SimjectureI18n.label(rawDesc))
        : rawDesc;
      renderMarkdown(value, description, { inline: true });
      SimjectureI18n.attribute(value, "title", () => markdownPlainText(String(description)));
    }
    currentActionMemo.set(container, { actionKey, descriptionKey, labelKey });
    return;
  }

  const mode = snapshot.report
    ? "report"
    : snapshot.process_live
      ? "live"
      : snapshot.phase === "paused"
        ? "paused"
        : "idle";
  const idleKey = `idle:${mode}`;
  if (prev?.actionKey === idleKey && prev?.descriptionKey === idleKey) {
    return;
  }

  SimjectureI18n.attribute(value, "title", () => null);
  if (mode === "report") {
    symbol.replaceChildren(icon("check", { size: 20 }));
    SimjectureI18n.bindText(label, () => SimjectureI18n.t("ui.campaign-record"));
    SimjectureI18n.bindText(value, () => SimjectureI18n.t("ui.all-model-actions-have-ended"));
  } else if (mode === "live") {
    symbol.replaceChildren(icon("play", { size: 20 }));
    SimjectureI18n.bindText(label, () => SimjectureI18n.t("ui.current-action-2"));
    SimjectureI18n.bindText(value, () =>
      SimjectureI18n.t("ui.waiting-for-the-next-typed-model-action"),
    );
  } else if (mode === "paused") {
    symbol.replaceChildren(icon("pause", { size: 20 }));
    SimjectureI18n.bindText(label, () => SimjectureI18n.t("ui.campaign-paused"));
    SimjectureI18n.bindText(value, () =>
      SimjectureI18n.t("ui.resume-from-the-next-action-boundary"),
    );
  } else {
    symbol.replaceChildren(icon("more-horizontal", { size: 20 }));
    SimjectureI18n.bindText(label, () => SimjectureI18n.t("ui.no-live-process"));
    SimjectureI18n.bindText(value, () =>
      SimjectureI18n.t("ui.the-durable-record-remains-available"),
    );
  }
  currentActionMemo.set(container, {
    actionKey: idleKey,
    descriptionKey: idleKey,
    labelKey: idleKey,
  });
}

export function renderMetrics(data: MonitorSnapshotPayload): void {
  const snapshot = data.snapshot || {};
  const engine = data.engine as Record<string, unknown> | undefined;
  const dshUsage =
    engine?.name === "dsh"
      ? (engine.token_usage as { total_tokens?: number } | undefined)
      : null;
  const claims = data.claim_graph?.nodes || [];
  const counts = countBy(claims, (item) => item.kind || "unknown");
  const claimsEl = getEl("metric-claims");
  if (claimsEl) SimjectureI18n.content(claimsEl, String(claims.length));
  const detailEl = getEl("metric-claims-detail");
  if (detailEl) {
    SimjectureI18n.bindText(detailEl, () =>
      claims.length
        ? ["scientific", "instrument", "diagnostic", "control"]
            .map((kind) => `${counts[kind] || 0} ${SimjectureI18n.label(kind)}`)
            .join(" \u00b7 ")
        : SimjectureI18n.t("ui.no-registered-claims"),
    );
  }
  const elapsedEl = getEl("metric-elapsed");
  if (elapsedEl) SimjectureI18n.content(elapsedEl, data.formatted?.elapsed ?? "\u2014");
  const iterEl = getEl("metric-iterations");
  if (iterEl) {
    SimjectureI18n.bindText(
      iterEl,
      () =>
        SimjectureI18n.t("ui.model-turns", { p0: formatInteger(snapshot.iterations) }) +
        (typeof data.engine?.remaining_seconds === "number"
          ? SimjectureI18n.t("ui.m-left", { p0: Math.ceil(data.engine.remaining_seconds / 60) })
          : ""),
    );
  }
  const tokensEl = getEl("metric-tokens");
  if (tokensEl) {
    if (data.engine?.usage_available === false) {
      SimjectureI18n.bindText(tokensEl, () =>
        data.engine?.status === "running"
          ? SimjectureI18n.t("ui.pending")
          : SimjectureI18n.t("ui.unavailable-2"),
      );
    } else {
      SimjectureI18n.content(
        tokensEl,
        compactNumber(dshUsage?.total_tokens ?? snapshot.token_usage?.total_tokens ?? 0),
      );
    }
  }
  const modelEl = getEl("metric-model");
  if (modelEl) {
    SimjectureI18n.bindText(
      modelEl,
      () =>
        String(data.engine?.model || snapshot.last_model || "") ||
        SimjectureI18n.t("ui.no-model-usage-recorded"),
    );
  }
  const wsEl = getEl("metric-workspace");
  if (wsEl) SimjectureI18n.content(wsEl, data.formatted?.workspace ?? "\u2014");
  const hbEl = getEl("metric-heartbeat");
  if (hbEl) {
    SimjectureI18n.bindText(hbEl, () =>
      data.formatted?.heartbeat_age
        ? SimjectureI18n.t("ui.heartbeat", { p0: heartbeatAge(data) })
        : SimjectureI18n.t("ui.visible-artifacts", { p0: data.artifacts?.length ?? 0 }),
    );
  }
}

export function heartbeatAge(data: MonitorSnapshotPayload): string {
  const seconds = data.snapshot?.latest_heartbeat?.age_seconds;
  if (seconds == null) return SimjectureI18n.known("status.unknown", data.formatted?.heartbeat_age || "");
  if (SimjectureI18n.getLanguage() === "en") return data.formatted?.heartbeat_age || "";
  if (seconds < 1) return SimjectureI18n.t("ui.just-now");
  if (seconds < 60) return SimjectureI18n.t("time.heartbeat-seconds", { p0: Math.floor(seconds) });
  if (seconds < 3600) {
    return SimjectureI18n.t("time.heartbeat-minutes", { p0: Math.floor(seconds / 60) });
  }
  return SimjectureI18n.t("time.heartbeat-hours", { p0: Math.floor(seconds / 3600) });
}

export function renderStudyNavigation(data: MonitorSnapshotPayload): void {
  const context = data.workspace_context;
  const campaign = activeState().selectedCampaign;
  const nav = getEl("study-navigation");
  if (nav) nav.hidden = true;
  const returned = getEl<HTMLAnchorElement>("conversation-return");
  if (!returned) return;
  SimjectureI18n.bindText(returned, () =>
    context ? SimjectureI18n.t("ui.back-to-this-conversation") : SimjectureI18n.t("ui.workspace"),
  );
  returned.href = context
    ? activeWindow().StudyNavigation.workspace(context.project_id, campaign, "interactive", {
        space: context.workspace,
      })
    : "/workspace";
  SimjectureI18n.attribute(
    returned,
    "title",
    () => context?.project_name || SimjectureI18n.t("ui.open-the-research-workspace"),
  );
}

export function renderControls(controls: MonitorControls): void {
  const st = activeState();
  const win = activeWindow();
  const budgetEl = getEl("study-budget");
  if (budgetEl && win.StudyBudget?.render) {
    win.StudyBudget.render(budgetEl, {
      campaign: st.selectedCampaign || "",
      budget: st.snapshot?.engine?.budget_control as never,
      readonly: !st.allowMutations,
      submitLimits: async (payload) =>
        monitorApi("/api/workspace/study-limits", { method: "POST", body: payload }),
      submit: async (payload) =>
        monitorApi("/api/workspace/extend-study", { method: "POST", body: payload }),
      onSaved: async () => {
        await (testOverrides.refreshSnapshot ?? refreshSnapshot)(true);
      },
    });
  }
  const engine = st.snapshot?.engine;
  const remaining = engine?.remaining_seconds;
  const expired = typeof remaining === "number" && remaining <= 0;
  const stoppedStatus = ["completed", "cancelled", "budget_exhausted"].includes(
    String(engine?.status || ""),
  );
  for (const [id, query] of [
    ["continue-study-link", "continue-study"],
    ["steer-study-link", "steer-study"],
  ] as const) {
    const link = getEl<HTMLAnchorElement>(id);
    if (!link) continue;
    link.hidden =
      !st.selectedCampaign ||
      !st.allowMutations ||
      engine?.mode !== "minimal" ||
      (query === "steer-study" && (expired || stoppedStatus));
    const context = st.snapshot?.workspace_context;
    const route = context
      ? win.StudyNavigation.workspace(context.project_id, st.selectedCampaign, "autonomous", {
          space: context.workspace,
        })
      : "/workspace";
    const target = new URL(route, activeLocation().href);
    target.searchParams.set(query, st.selectedCampaign || "");
    link.href = target.pathname + target.search + target.hash;
  }
  const enabled = st.allowMutations;
  const pauseBtn = getEl<HTMLButtonElement>("pause-button");
  const resumeBtn = getEl<HTMLButtonElement>("resume-button");
  const cancelBtn = getEl<HTMLButtonElement>("cancel-button");
  if (pauseBtn) pauseBtn.disabled = !enabled || !controls?.can_pause;
  if (resumeBtn) resumeBtn.disabled = !enabled || !controls?.can_resume;
  if (cancelBtn) cancelBtn.disabled = !enabled || !controls?.can_cancel;
  for (const button of [pauseBtn, resumeBtn, cancelBtn]) {
    if (!button) continue;
    if (!enabled) {
      SimjectureI18n.attribute(button, "title", () =>
        SimjectureI18n.t("ui.this-web-session-is-read-only"),
      );
    } else {
      SimjectureI18n.attribute(button, "title", () => null);
    }
  }
}

export function renderArtifacts(): void {
  const panel = getEl("artifacts-panel");
  if (!panel) return;
  clear(panel);
  const st = activeState();
  if (!st.snapshot) return;
  const artifacts = st.snapshot.artifacts || [];
  if (!artifacts.length) {
    panel.append(SimjectureI18n.text(paragraph("panel-placeholder", ""), "monitor.noArtifacts"));
    return;
  }
  const grid = element("div", "artifact-grid");
  for (const artifact of artifacts) {
    const card = element("article", "artifact-card");
    const preview = element("div", "artifact-preview");
    if (artifact.preview === "image") {
      const image = element("img");
      image.src = artifactUrl(artifact.path);
      image.alt = artifact.name;
      image.loading = "lazy";
      preview.append(image);
    } else {
      const holder = element("span");
      holder.append(icon(artifact.preview === "text" ? "file" : "project-box", { size: 20 }));
      preview.append(holder);
    }
    const copy = element("div", "artifact-copy");
    copy.append(element("strong", null, artifact.name));
    const claimed = SimjectureI18n.live(() =>
      artifact.claimed_by?.length
        ? SimjectureI18n.t("ui.evidence-for", { p0: artifact.claimed_by.join(", ") })
        : "",
    );
    const meta = element("small", artifact.claimed_by?.length ? "claim-links" : null);
    SimjectureI18n.bindText(meta, () => `${artifact.size_label || ""}${claimed}`);
    copy.append(meta);
    const link = element(
      "a",
      null,
      SimjectureI18n.live(() =>
        artifact.preview === "download"
          ? SimjectureI18n.t("ui.open-artifact")
          : SimjectureI18n.t("ui.preview-artifact"),
      ),
    );
    link.href = artifactUrl(artifact.path);
    link.target = "_blank";
    link.rel = "noopener";
    copy.append(link);
    card.append(preview, copy);
    grid.append(card);
  }
  panel.append(grid);
}

export function renderConclusion(): void {
  const panel = getEl("conclusion-panel");
  if (!panel) return;
  clear(panel);
  const st = activeState();
  if (!st.snapshot) return;
  const report = st.snapshot.snapshot?.report;
  if (!report) {
    panel.append(SimjectureI18n.text(paragraph("panel-placeholder", ""), "monitor.noConclusion"));
    return;
  }
  const conclusion = element("article", "conclusion");
  conclusion.append(
    markdownBlock(
      report.final_answer ||
        SimjectureI18n.live(() => SimjectureI18n.t("ui.no-final-answer-was-recorded")),
      "conclusion-markdown",
    ),
  );
  panel.append(conclusion);
}

export function setTab(name: string): void {
  activeState().activeTab = name;
  for (const tab of uiTabs) {
    const active = tab.dataset.tab === name;
    tab.setAttribute("aria-selected", String(active));
    tab.setAttribute("tabindex", active ? "0" : "-1");
  }
  const artifactsPanel = getEl("artifacts-panel");
  const conclusionPanel = getEl("conclusion-panel");
  if (artifactsPanel) artifactsPanel.hidden = name !== "artifacts";
  if (conclusionPanel) conclusionPanel.hidden = name !== "conclusion";
}

function confirmCancelCampaign(): Promise<boolean> {
  return new Promise((resolve) => {
    let settled = false;
    const finish = (accepted: boolean) => {
      if (settled) return;
      settled = true;
      resolve(accepted);
    };
    const titleId = "confirm-stop-study-title";
    const dlg = createDialog({
      className: "confirm-stop-dialog",
      ariaLabelledBy: titleId,
      onClose: () => finish(false),
    });
    const form = element("form");
    const heading = element("h2", null, SimjectureI18n.message("ui.stop"));
    heading.id = titleId;
    const body = paragraph(
      null,
      SimjectureI18n.message("ui.stop-the-verified-campaign-process-partial-workspace-files-remain-no"),
    );
    const footer = element("footer");
    const cancelBtn = element("button", "button quiet", SimjectureI18n.message("ui.cancel"));
    cancelBtn.type = "button";
    cancelBtn.addEventListener("click", () => {
      dlg.close();
      finish(false);
    });
    const confirmBtn = element("button", "button danger", SimjectureI18n.message("ui.stop"));
    confirmBtn.type = "submit";
    footer.append(cancelBtn, confirmBtn);
    form.append(heading, body, footer);
    form.addEventListener("submit", (event) => {
      event.preventDefault();
      finish(true);
      dlg.close();
    });
    dlg.element.append(form);
    dlg.open(cancelBtn);
  });
}

export async function controlCampaign(action: string): Promise<void> {
  const st = activeState();
  if (!st.selectedCampaign || !st.allowMutations) return;
  if (action === "cancel") {
    const confirmed = await confirmCancelCampaign();
    if (!confirmed) return;
  }
  const topbarAction = action === "pause" || action === "resume" || action === "cancel";
  const topbarButtons = topbarAction
    ? ([
        getEl<HTMLButtonElement>("pause-button"),
        getEl<HTMLButtonElement>("resume-button"),
        getEl<HTMLButtonElement>("cancel-button"),
      ].filter((b): b is HTMLButtonElement => b !== null))
    : [];
  if (topbarAction) {
    if (st.controlInFlight) return;
    st.controlInFlight = action;
    topbarButtons.forEach((button) => {
      button.disabled = true;
    });
  }
  try {
    const result = await monitorApi<{ request?: { status?: string }; message?: string }>(
      `/api/campaigns/${encodeURIComponent(st.selectedCampaign)}/control/${action}`,
      { method: "POST", body: {} },
    );
    showToast(
      SimjectureI18n.live(() =>
        action === "assess-report" && result.request
          ? SimjectureI18n.t("ui.report-assessment-response", {
              p0: SimjectureI18n.label(result.request.status),
            })
          : action === "pause"
            ? SimjectureI18n.t("ui.study-paused-toast")
            : action === "cancel"
              ? SimjectureI18n.t("ui.study-stopping-toast")
              : SimjectureI18n.known("ui.campaign-resumed-response", result.message || ""),
      ),
    );
    await (testOverrides.refreshSnapshot ?? refreshSnapshot)(true);
  } catch (error) {
    showToast(error instanceof Error ? error.message : String(error), true);
    if (st.snapshot) renderControls(st.snapshot.controls || {});
  } finally {
    if (topbarAction && st.controlInFlight === action) {
      st.controlInFlight = null;
    }
  }
}

export function showEmptyState(): void {
  const dashboard = getEl("dashboard");
  const emptyState = getEl("empty-state");
  if (dashboard) dashboard.hidden = true;
  if (emptyState) emptyState.hidden = false;
  setSnapshotErrorBanner(null);
  renderControls({ can_pause: false, can_resume: false, can_cancel: false });
}

export function wireMonitorCallbacks(): void {
  setGraphInspectorCallback(renderInspector);
  setTraceControlCallback(controlCampaign);
  setSwarmCallbacks({
    refreshSnapshot: (force) => refreshSnapshot(force),
    rerenderTrace: renderResearchTrace,
  });
  setLaunchCallbacks({
    refreshCampaigns: () => refreshCampaigns(),
    activateCampaign,
  });
}

export function bootMonitor(): void {
  wireMonitorCallbacks();
  bindElements();
  applyStoredTheme();
  bindEvents();
  void initialize();
}

export { graphData, renderGraph, renderInspector, renderExecutions, renderLoopProgress, renderResearchTrace };
