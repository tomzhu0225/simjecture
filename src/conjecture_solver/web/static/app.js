"use strict";

const SVG_NS = "http://www.w3.org/2000/svg";

const state = {
  campaigns: [],
  selectedCampaign: null,
  selectedClaim: null,
  selectedStage: null,
  selectedExecution: null,
  snapshot: null,
  controlToken: null,
  allowMutations: false,
  activeTab: "artifacts",
  showAllClaims: true,
  graphZoom: 1,
  graphPositions: new Map(),
  currentGraphLayout: null,
  graphPan: null,
  graphSignature: null,
  inspectorSignature: null,
  executionSignature: null,
  traceSignature: null,
  artifactSignature: null,
  conclusionSignature: null,
  expandedDetails: new Set(),
  executionConsoleCache: new Map(),
  executionLoads: new Set(),
  pollInFlight: false,
  snapshotRequest: 0,
  pollCount: 0,
  toastTimer: null,
  swarmSelectedId: null,
  swarmView: "agents",
  swarmFilter: "all",
  swarmCollapsedStages: new Set(),
  swarmBoardRecipient: "all",
};

const ui = {};

document.addEventListener("DOMContentLoaded", () => {
  bindElements();
  applyStoredTheme();
  bindEvents();
  initialize();
});

function bindElements() {
  const ids = [
    "artifacts-panel",
    "campaign-id",
    "campaign-instruction",
    "campaign-select",
    "campaign-status",
    "cancel-button",
    "cancel-dialog",
    "claim-inspector",
    "claim-status",
    "close-dialog",
    "conclusion-panel",
    "current-action",
    "dashboard",
    "empty-new-run",
    "empty-state",
    "execution-console",
    "execution-list",
    "execution-summary",
    "graph-placeholder",
    "graph-viewport",
    "claim-graph",
    "inspector-kind",
    "launch-button",
    "loop-progress",
    "metric-claims",
    "metric-claims-detail",
    "metric-elapsed",
    "metric-heartbeat",
    "metric-iterations",
    "metric-model",
    "metric-tokens",
    "metric-workspace",
    "new-run-button",
    "new-run-dialog",
    "new-run-error",
    "new-run-form",
    "pause-button",
    "research-trace",
    "reset-layout",
    "resume-button",
    "root-hypothesis",
    "sync-state",
    "theme-button",
    "toast",
    "token-breakdown",
    "claim-kind-toggle",
    "zoom-fit",
    "zoom-in",
    "zoom-out",
  ];
  for (const id of ids) ui[id] = document.getElementById(id);
  ui.tabs = Array.from(document.querySelectorAll("[role='tab'][data-tab]"));
}

function bindEvents() {
  ui["campaign-select"].addEventListener("change", (event) => {
    selectCampaign(event.target.value);
  });
  ui["new-run-button"].addEventListener("click", openNewRunDialog);
  ui["empty-new-run"].addEventListener("click", openNewRunDialog);
  ui["close-dialog"].addEventListener("click", closeNewRunDialog);
  ui["cancel-dialog"].addEventListener("click", closeNewRunDialog);
  ui["new-run-form"].addEventListener("submit", launchCampaign);
  const swarmEnabledCheck = document.getElementById("launch-swarm-enabled");
  const maxSwarmField = document.getElementById("launch-max-swarm-workers");
  if (swarmEnabledCheck && maxSwarmField) {
    swarmEnabledCheck.addEventListener("change", () => {
      maxSwarmField.disabled = !swarmEnabledCheck.checked;
      if (!swarmEnabledCheck.checked) maxSwarmField.value = "";
    });
  }
  ui["pause-button"].addEventListener("click", () => controlCampaign("pause"));
  ui["resume-button"].addEventListener("click", () => controlCampaign("resume"));
  ui["cancel-button"].addEventListener("click", () => controlCampaign("cancel"));
  ui["theme-button"].addEventListener("click", toggleTheme);
  // Long hypotheses stay at three lines until the reader asks for the rest.
  ui["root-hypothesis"].addEventListener("click", () =>
    ui["root-hypothesis"].classList.toggle("is-expanded"));
  ui["claim-kind-toggle"].addEventListener("click", toggleClaimKinds);
  ui["zoom-in"].addEventListener("click", () => changeZoom(0.15));
  ui["zoom-out"].addEventListener("click", () => changeZoom(-0.15));
  ui["zoom-fit"].addEventListener("click", fitGraph);
  ui["reset-layout"].addEventListener("click", resetGraphLayout);
  ui["graph-viewport"].addEventListener("wheel", handleGraphWheel, { passive: false });
  bindGraphCanvasPan();
  for (const tab of ui.tabs) {
    tab.addEventListener("click", () => setTab(tab.dataset.tab));
  }
  window.addEventListener("popstate", () => {
    const campaign = new URLSearchParams(location.search).get("campaign");
    if (campaign && state.campaigns.some((item) => item.id === campaign))
      selectCampaign(campaign, { history: false });
  });
  window.addEventListener("resize", debounce(() => {
    if (state.snapshot) renderGraph(false);
  }, 160));
}

function applyStoredTheme() {
  // The shared bootstrap applies saved or system preference before first paint.
  updateThemeButton();
  window.addEventListener("workspace-theme", () => {
    updateThemeButton();
    if (state.snapshot) renderGraph(true);
  });
}

function toggleTheme() {
  window.WorkspaceTheme.set(
    document.documentElement.dataset.theme === "dark" ? "light" : "dark",
  );
}

function updateThemeButton() {
  const dark = document.documentElement.dataset.theme === "dark";
  SimjectureI18n.content(ui["theme-button"], dark ? "☀" : "☾");
  SimjectureI18n.attribute(ui["theme-button"], "aria-label", () => dark ? SimjectureI18n.t("ui.use-light-theme") : SimjectureI18n.t("ui.use-dark-theme"));
  SimjectureI18n.attribute(ui["theme-button"], "title", () => dark ? SimjectureI18n.t("ui.use-light-theme") : SimjectureI18n.t("ui.use-dark-theme"));
}

async function initialize() {
  setSync("connecting", SimjectureI18n.message("ui.connecting"));
  try {
    await SimjectureI18n.ready;
    const bootstrap = await api("/api/bootstrap");
    state.campaigns = bootstrap.campaigns || [];
    state.controlToken = bootstrap.control_token;
    state.allowMutations = Boolean(bootstrap.allow_mutations);
    const requested = new URLSearchParams(window.location.search).get("campaign");
    state.selectedCampaign = state.campaigns.some(c => c.id === requested)
      ? requested : bootstrap.selected_campaign;
    document.getElementById("launch-execution-backend").value = bootstrap.default_execution_backend || "bubblewrap";
    document.getElementById("launch-backend").value = bootstrap.default_backend || "codex-glm";
    document.getElementById("launch-model").value = bootstrap.default_model || "";
    updateLaunchRoute();
    document.querySelector('[name="capability_directory"]').value = bootstrap.default_capabilities || "";
    loadGraphPositions();
    ui["new-run-button"].disabled = !state.allowMutations;
    ui["empty-new-run"].disabled = !state.allowMutations;
    renderCampaignPicker();
    writeCampaignRoute("replaceState");
    if (state.selectedCampaign) {
      await refreshSnapshot(true);
    } else {
      showEmptyState();
      setSync("online", SimjectureI18n.message("ui.ready"));
    }
  } catch (error) {
    showEmptyState();
    setSync("offline", SimjectureI18n.message("ui.disconnected"));
    showToast(error.message, true);
  }
  window.setInterval(poll, 1000);
}

async function poll() {
  if (state.pollInFlight || !state.selectedCampaign) return;
  state.pollCount += 1;
  await refreshSnapshot(false);
  if (state.pollCount % 10 === 0) await refreshCampaigns();
}

async function refreshCampaigns() {
  try {
    const payload = await api("/api/campaigns");
    state.campaigns = payload.campaigns || [];
    renderCampaignPicker();
  } catch (_) {
    // Snapshot polling owns the main connectivity indicator.
  }
}

async function refreshSnapshot(force) {
  if (!state.selectedCampaign) return;
  const campaign = state.selectedCampaign;
  const request = ++state.snapshotRequest;
  state.pollInFlight = true;
  try {
    const payload = await api(
      `/api/snapshot?campaign=${encodeURIComponent(campaign)}`,
    );
    if (request !== state.snapshotRequest || campaign !== state.selectedCampaign) return;
    state.snapshot = payload;
    renderSnapshot(force);
    setSync("online", SimjectureI18n.message("ui.live"));
  } catch (error) {
    if (request !== state.snapshotRequest || campaign !== state.selectedCampaign) return;
    setSync("offline", SimjectureI18n.message("ui.retrying"));
    if (force) showToast(error.message, true);
  } finally {
    if (request === state.snapshotRequest) state.pollInFlight = false;
  }
}

function writeCampaignRoute(method = "pushState") {
  if (!state.selectedCampaign) return;
  const url = new URL(location.href);
  url.searchParams.set("campaign", state.selectedCampaign);
  if (url.href !== location.href) history[method](null, "", url);
}

async function selectCampaign(token, { history: updateHistory = true } = {}) {
  if (!token || token === state.selectedCampaign) return;
  state.selectedCampaign = token;
  if (updateHistory) writeCampaignRoute();
  ui["campaign-select"].value = token;
  // Hide old context while the newly selected study is loading.
  document.getElementById("study-navigation").hidden = true;
  const returned = document.getElementById("conversation-return");
  returned.href = "/workspace";
  SimjectureI18n.bindText(returned, () => SimjectureI18n.t("ui.workspace"));
  for (const id of ["continue-study-link", "steer-study-link"]) document.getElementById(id).hidden = true;
  state.selectedClaim = null;
  state.selectedStage = null;
  state.selectedExecution = null;
  state.snapshot = null;
  ui.dashboard.hidden = true;
  for (const id of ["pause-button", "resume-button", "cancel-button"]) ui[id].disabled = true;
  state.graphZoom = 1;
  loadGraphPositions();
  state.expandedDetails.clear();
  state.executionConsoleCache.clear();
  state.executionLoads.clear();
  state.swarmSelectedId = null;
  state.swarmView = "agents";
  state.swarmFilter = "all";
  state.swarmCollapsedStages?.clear();
  state.swarmBoardRecipient = "all";
  resetRenderSignatures();
  setSync("connecting", SimjectureI18n.message("ui.loading"));
  await refreshSnapshot(true);
}

function resetRenderSignatures() {
  state.graphSignature = null;
  state.inspectorSignature = null;
  state.executionSignature = null;
  state.traceSignature = null;
  state.artifactSignature = null;
  state.conclusionSignature = null;
}

function renderCampaignPicker() {
  const select = ui["campaign-select"];
  const previous = state.selectedCampaign;
  clear(select);
  if (!state.campaigns.length) {
    select.append(option("", SimjectureI18n.message("ui.no-campaigns-found")));
    select.disabled = true;
    return;
  }
  select.disabled = false;
  for (const campaign of state.campaigns) {
    const label = SimjectureI18n.live(() => `${campaign.display_name || campaign.campaign_id} · ${SimjectureI18n.label(campaign.execution_status)}`);
    const item = option(campaign.id, label);
    SimjectureI18n.attribute(item, "title", () => campaign.hypothesis || campaign.path);
    select.append(item);
  }
  if (previous && state.campaigns.some((item) => item.id === previous)) {
    select.value = previous;
  } else if (!state.selectedCampaign) {
    state.selectedCampaign = state.campaigns[0].id;
    select.value = state.selectedCampaign;
  }
}

function renderSnapshot(force) {
  const data = state.snapshot;
  const snapshot = data.snapshot;
  ui["empty-state"].hidden = true;
  ui.dashboard.hidden = false;
  renderStudyNavigation(data);

  const execution = snapshot.execution_status;
  const displayStatus = execution === "terminal" ? snapshot.phase : execution;
  setBadge(ui["campaign-status"], displayStatus, displayStatus);
  SimjectureI18n.bindText(ui["campaign-id"], () => (data.display_name || snapshot.identity.campaign_id) || SimjectureI18n.t("ui.unnamed-campaign"));
  renderMarkdown(
    ui["root-hypothesis"],
    snapshot.identity.hypothesis || SimjectureI18n.live(() => SimjectureI18n.t("ui.hypothesis-not-yet-recorded")),
    { inline: true, autoMath: true },
  );
  const instruction = snapshot.identity.campaign_instruction;
  ui["campaign-instruction"].hidden = !instruction;
  if (instruction) renderMarkdown(ui["campaign-instruction"], SimjectureI18n.live(() => SimjectureI18n.t("ui.guidance", {p0: instruction})));

  renderCurrentAction(snapshot);
  renderLoopProgress(data);
  renderMetrics(data);
  renderControls(data.controls);

  const claims = data.claim_graph.nodes || [];
  const scientificClaims = claims.filter(isScientificClaim);
  const stages = data.commissioning?.stages || [];
  if (state.selectedStage && !stages.some((item) => item.id === state.selectedStage)) {
    state.selectedStage = null;
  }
  if (!state.selectedStage && (!state.selectedClaim || !data.claim_details[state.selectedClaim])) {
    state.selectedClaim = claims.find((item) => item.id === "claim_root")?.id
      || scientificClaims[0]?.id
      || claims[0]?.id
      || null;
  }

  const graphSignature = signature([data.claim_graph, data.commissioning, state.showAllClaims]);
  if (force || graphSignature !== state.graphSignature) {
    state.graphSignature = graphSignature;
    renderGraph(false);
  }

  const inspectorSignature = signature([
    state.selectedClaim,
    state.selectedStage,
    data.claim_details[state.selectedClaim] || null,
    data.claim_graph,
    data.commissioning,
  ]);
  if (force || inspectorSignature !== state.inspectorSignature) {
    state.inspectorSignature = inspectorSignature;
    renderInspector();
  }

  const executionSignature = signature(data.executions || {});
  if (force || executionSignature !== state.executionSignature) {
    state.executionSignature = executionSignature;
    renderExecutions();
  }

  const traceSignature = signature([
    snapshot.recent_events,
    snapshot.warnings,
    snapshot.token_usage,
    data.engine,
  ]);
  if (force || traceSignature !== state.traceSignature) {
    state.traceSignature = traceSignature;
    renderResearchTrace();
  }

  const artifactSignature = signature(data.artifacts || []);
  if (force || artifactSignature !== state.artifactSignature) {
    state.artifactSignature = artifactSignature;
    renderArtifacts();
  }

  const conclusionSignature = signature(snapshot.report || null);
  if (force || conclusionSignature !== state.conclusionSignature) {
    state.conclusionSignature = conclusionSignature;
    renderConclusion();
  }
}

function renderLoopProgress(data) {
  const snapshot = data.snapshot;
  const engine = data.engine || { name: "native", status: "idle", activity: [] };
  const container = ui["loop-progress"];
  clear(container);
  if (["minimal", "frontier"].includes(engine.mode)) {
    const heading = element("div", "loop-heading");
    heading.append(element("strong", null, SimjectureI18n.message("ui.agent-owned-investigation")),
      element("span", "role-badge", SimjectureI18n.live(() => SimjectureI18n.label(engine.status) || SimjectureI18n.t("status.initialized"))));
    container.append(heading, paragraph("loop-detail", SimjectureI18n.live(() => engine.current_activity === engine.status ? SimjectureI18n.label(engine.status) : engine.current_activity || SimjectureI18n.t("ui.reading-durable-state"))));
    return;
  }
  const loop = snapshot.loop_state || {
    stage: "falsification",
    role: "falsifier",
    cycle: 1,
    status: "active",
    active_claim_id: "claim_root",
    detail: "Searching for a counterexample.",
  };
  container.dataset.stage = loop.stage;
  container.dataset.status = loop.status;

  const heading = element("div", "loop-heading");
  const title = element("div", "loop-title");
  const engineLabel = SimjectureI18n.live(() => engine.name === "dsh" ? SimjectureI18n.t("ui.dsh-autonomous-researcher") : SimjectureI18n.label(loop.role, capitalize(loop.role)));
  title.append(
    element("span", "role-badge", engineLabel),
    element("strong", null, SimjectureI18n.live(() => SimjectureI18n.t("ui.cycle", {p0: SimjectureI18n.label(loop.stage, capitalize(loop.stage)), p1: (loop.cycle || 1)}))),
  );
  const remainingSeconds = snapshot.configured_wall_seconds == null
    ? null
    : Math.max(0, snapshot.configured_wall_seconds - (snapshot.elapsed_wall_seconds || 0));
  const timing = element(
    "span",
    "loop-timing",
    SimjectureI18n.live(() => remainingSeconds == null ? SimjectureI18n.t("ui.no-wall-time-estimate") : SimjectureI18n.t("ui.remaining", {p0: formatDuration(remainingSeconds)})),
  );
  heading.append(title, timing);
  container.append(heading);

  const stageLabels = [
    ["commissioning", SimjectureI18n.message("ui.commission")],
    ["falsification", SimjectureI18n.message("ui.falsify")],
    ["repair", SimjectureI18n.message("ui.repair")],
    ["adjudication", SimjectureI18n.message("ui.judge")],
  ];
  const stages = element("div", "loop-stages");
  for (const [stage, label] of stageLabels) {
    const item = element("span", `loop-stage${loop.stage === stage ? " active" : ""}`, label);
    item.dataset.stage = stage;
    stages.append(item);
  }
  container.append(stages);

  const track = element("div", `loop-track ${loop.status || "active"}`);
  track.setAttribute("role", "progressbar");
  SimjectureI18n.attribute(track, "aria-label", () => SimjectureI18n.t("ui.working-in", {p0: SimjectureI18n.label(loop.role), p1: SimjectureI18n.label(loop.stage)}));
  if (loop.status === "active") track.setAttribute("aria-busy", "true");
  container.append(track);

  const currentEngineEvent = [...(engine.activity || [])].reverse().find((event) => (
    ["running", "waiting"].includes(event.status)
    || ["retry", "compaction", "route", "session"].includes(event.kind)
  ));
  const engineDetail = currentEngineEvent ? engineEventSummary(currentEngineEvent) : null;
  const detail = element("div", "loop-detail");
  detail.append(
    element("span", null, SimjectureI18n.live(() => (engineDetail || SimjectureI18n.known("ui.searching-for-a-counterexample", loop.detail)) || SimjectureI18n.t("ui.research-loop-active"))),
    element("code", null, SimjectureI18n.live(() => loop.active_claim_id || SimjectureI18n.t("ui.no-active-claim"))),
  );
  container.append(detail);
}

function renderCurrentAction(snapshot) {
  const container = ui["current-action"];
  const symbol = container.querySelector(".action-symbol");
  const label = container.querySelector("small");
  const value = container.querySelector("strong");
  if (snapshot.current_action) {
    SimjectureI18n.content(symbol, snapshot.current_action.pending ? "◈" : "◇");
    const wait = snapshot.current_action.wait_elapsed_seconds == null
      ? ""
      : ` · ${formatDuration(snapshot.current_action.wait_elapsed_seconds)}`;
    const job = snapshot.current_action.durable_job_id
      ? SimjectureI18n.message("ui.current-job", {p0: snapshot.current_action.durable_job_id.slice(0, 12), p1: wait})
      : SimjectureI18n.live(() => SimjectureI18n.t("ui.iteration-2", {p0: snapshot.current_action.iteration}));
    SimjectureI18n.bindText(label, () => SimjectureI18n.t("ui.current-action", {p0: job}));
    const description = snapshot.current_action.description === state.snapshot?.engine?.status
      ? SimjectureI18n.live(() => SimjectureI18n.label(snapshot.current_action.description))
      : snapshot.current_action.description;
    renderMarkdown(value, description, { inline: true });
    SimjectureI18n.attribute(value, "title", () => markdownPlainText(String(description)));
    return;
  }
  if (snapshot.report) {
    SimjectureI18n.content(symbol, "◆");
    SimjectureI18n.bindText(label, () => SimjectureI18n.t("ui.campaign-record"));
    SimjectureI18n.bindText(value, () => SimjectureI18n.t("ui.all-model-actions-have-ended"));
  } else if (snapshot.process_live) {
    SimjectureI18n.content(symbol, "◇");
    SimjectureI18n.bindText(label, () => SimjectureI18n.t("ui.current-action-2"));
    SimjectureI18n.bindText(value, () => SimjectureI18n.t("ui.waiting-for-the-next-typed-model-action"));
  } else if (snapshot.phase === "paused") {
    SimjectureI18n.content(symbol, "Ⅱ");
    SimjectureI18n.bindText(label, () => SimjectureI18n.t("ui.campaign-paused"));
    SimjectureI18n.bindText(value, () => SimjectureI18n.t("ui.resume-from-the-next-action-boundary"));
  } else {
    SimjectureI18n.content(symbol, "○");
    SimjectureI18n.bindText(label, () => SimjectureI18n.t("ui.no-live-process"));
    SimjectureI18n.bindText(value, () => SimjectureI18n.t("ui.the-durable-record-remains-available"));
  }
}

function renderMetrics(data) {
  const snapshot = data.snapshot;
  const dshUsage = data.engine?.name === "dsh" ? data.engine.token_usage : null;
  const claims = data.claim_graph.nodes || [];
  const counts = countBy(claims, (item) => item.kind || "unknown");
  SimjectureI18n.content(ui["metric-claims"], String(claims.length));
  SimjectureI18n.bindText(ui["metric-claims-detail"], () => claims.length ? ["scientific", "instrument", "diagnostic", "control"]
      .map((kind) => `${counts[kind] || 0} ${SimjectureI18n.label(kind)}`)
      .join(" · ") : SimjectureI18n.t("ui.no-registered-claims"));
  SimjectureI18n.content(ui["metric-elapsed"], data.formatted.elapsed);
  SimjectureI18n.bindText(ui["metric-iterations"], () => SimjectureI18n.t("ui.model-turns", {p0: formatInteger(snapshot.iterations)}) + (data.engine?.remaining_seconds != null ? SimjectureI18n.t("ui.m-left", {p0: Math.ceil(data.engine.remaining_seconds / 60)}) : ""));
  SimjectureI18n.content(ui["metric-tokens"], compactNumber(
    dshUsage?.total_tokens ?? snapshot.token_usage.total_tokens,
  ));
  if (data.engine?.usage_available === false) SimjectureI18n.bindText(ui["metric-tokens"], () => data.engine.status === "running" ? SimjectureI18n.t("ui.pending") : SimjectureI18n.t("ui.unavailable-2"));
  SimjectureI18n.bindText(ui["metric-model"], () => (data.engine?.model || snapshot.last_model) || SimjectureI18n.t("ui.no-model-usage-recorded"));
  SimjectureI18n.content(ui["metric-workspace"], data.formatted.workspace);
  SimjectureI18n.bindText(ui["metric-heartbeat"], () => data.formatted.heartbeat_age ? SimjectureI18n.t("ui.heartbeat", {p0: heartbeatAge(data)}) : SimjectureI18n.t("ui.visible-artifacts", {p0: data.artifacts.length}));
}

function heartbeatAge(data) {
  const seconds = data.snapshot.latest_heartbeat?.age_seconds;
  if (seconds == null) return SimjectureI18n.known("status.unknown", data.formatted.heartbeat_age);
  if (SimjectureI18n.getLanguage() === "en") return data.formatted.heartbeat_age;
  if (seconds < 1) return SimjectureI18n.t("ui.just-now");
  if (seconds < 60) return SimjectureI18n.t("time.heartbeat-seconds", {p0: Math.floor(seconds)});
  if (seconds < 3600) return SimjectureI18n.t("time.heartbeat-minutes", {p0: Math.floor(seconds / 60)});
  return SimjectureI18n.t("time.heartbeat-hours", {p0: Math.floor(seconds / 3600)});
}

function renderStudyNavigation(data) {
  const context = data.workspace_context;
  const campaign = state.selectedCampaign;
  // The monitor is a viewing page: the Workspace / conversation link is the only way back.
  document.getElementById("study-navigation").hidden = true;
  const returned = document.getElementById("conversation-return");
  SimjectureI18n.bindText(returned, () => context ? SimjectureI18n.t("ui.back-to-this-conversation") : SimjectureI18n.t("ui.workspace"));
  returned.href = context
    ? window.StudyNavigation.workspace(context.project_id, campaign, "interactive", {space:context.workspace})
    : "/workspace";
  SimjectureI18n.attribute(returned, "title", () => context?.project_name || SimjectureI18n.t("ui.open-the-research-workspace"));
}

function renderControls(controls) {
  window.StudyBudget.render(document.getElementById("study-budget"), {
    campaign:state.selectedCampaign, budget:state.snapshot?.engine?.budget_control,
    readonly:!state.allowMutations,
    submitLimits:async payload => {
      const response = await fetch("/api/workspace/study-limits", {
        method:"POST", headers:{"Content-Type":"application/json", "X-Simjecture-Token":state.controlToken},
        body:JSON.stringify(payload),
      });
      const result = await response.json();
      if (!response.ok) throw Error(result.error || SimjectureI18n.t("ui.unable-to-save-run-settings"));
      return result;
    },
    submit:async payload => {
      const response = await fetch("/api/workspace/extend-study", {
        method:"POST", headers:{"Content-Type":"application/json", "X-Simjecture-Token":state.controlToken},
        body:JSON.stringify(payload),
      });
      const result = await response.json();
      if (!response.ok) throw Error(result.error || result.message || SimjectureI18n.t("ui.unable-to-extend-study-time"));
      return result;
    },
    onSaved:async () => { await refreshSnapshot(true); },
  });
  for (const [id, query] of [["continue-study-link", "continue-study"], ["steer-study-link", "steer-study"]]) {
    const link = document.getElementById(id);
    link.hidden = !state.selectedCampaign || !state.allowMutations || state.snapshot?.engine?.mode !== "minimal" || (query === "steer-study" && (state.snapshot?.engine?.remaining_seconds <= 0 || ["completed", "cancelled", "budget_exhausted"].includes(state.snapshot?.engine?.status)));
    const context = state.snapshot?.workspace_context;
    const route = context
      ? window.StudyNavigation.workspace(context.project_id, state.selectedCampaign, "autonomous", {space:context.workspace})
      : "/workspace";
    const target = new URL(route, location.href);
    target.searchParams.set(query, state.selectedCampaign || "");
    link.href = target.pathname + target.search + target.hash;
  }
  const enabled = state.allowMutations;
  ui["pause-button"].disabled = !enabled || !controls.can_pause;
  ui["resume-button"].disabled = !enabled || !controls.can_resume;
  ui["cancel-button"].disabled = !enabled || !controls.can_cancel;
  if (!enabled) {
    for (const button of [ui["pause-button"], ui["resume-button"], ui["cancel-button"]]) {
      SimjectureI18n.attribute(button, "title", () => SimjectureI18n.t("ui.this-web-session-is-read-only"));
    }
  }
}

function toggleClaimKinds() {
  state.showAllClaims = !state.showAllClaims;
  ui["claim-kind-toggle"].setAttribute("aria-pressed", String(state.showAllClaims));
  SimjectureI18n.bindText(ui["claim-kind-toggle"], () => state.showAllClaims ? SimjectureI18n.t("ui.all-claim-kinds") : SimjectureI18n.t("ui.scientific-only"));
  state.graphSignature = null;
  renderGraph(false);
}

function graphData() {
  if (!state.snapshot) return { nodes: [], edges: [] };
  const graph = state.snapshot.claim_graph || { nodes: [], edges: [] };
  if (!state.showAllClaims) {
    const nodes = graph.nodes.filter(isScientificClaim);
    const ids = new Set(nodes.map((node) => node.id));
    return {
      nodes,
      edges: graph.edges.filter((edge) => ids.has(edge.source) && ids.has(edge.target)),
    };
  }

  const claimsById = new Map(graph.nodes.map((node) => [node.id, node]));
  const stages = (state.snapshot.commissioning?.stages || []).map((stage) => {
    const target = claimsById.get(stage.scientific_claim_id);
    return {
      ...stage,
      statement: `Qualifies instruments for ${stage.scientific_claim_id}`,
      scientific_target_statement: target?.statement || stage.scientific_claim_id,
      evidence_count: stage.claim_ids.length,
      contract_count: stage.binding_count,
    };
  });
  const stageByInstrument = new Map();
  for (const stage of stages) {
    for (const claimId of stage.claim_ids) stageByInstrument.set(claimId, stage);
  }
  const edges = [];
  for (const edge of graph.edges) {
    const targetStage = stageByInstrument.get(edge.target);
    const sourceStage = stageByInstrument.get(edge.source);
    const isCommissioningOwnership = (
      targetStage && edge.source === targetStage.scientific_claim_id
    ) || (
      sourceStage && edge.target === sourceStage.scientific_claim_id
    );
    if (isCommissioningOwnership) continue;

    const source = claimsById.get(edge.source);
    const target = claimsById.get(edge.target);
    const prerequisiteRelation = ["instrument_of", "diagnostic_of", "control_for"]
      .includes(edge.relation);
    if (
      prerequisiteRelation
      && isScientificClaim(source || {})
      && !isScientificClaim(target || {})
    ) {
      edges.push({ ...edge, source: edge.target, target: edge.source, workflow_direction: true });
      continue;
    }
    edges.push(edge);
  }
  for (const stage of stages) {
    for (const claimId of stage.claim_ids) {
      edges.push({
        source: claimId,
        target: stage.id,
        relation: "qualifies",
        derived: true,
      });
    }
    edges.push({
      source: stage.id,
      target: stage.scientific_claim_id,
      relation: "enables evidence for",
      derived: true,
    });
  }
  return { nodes: [...graph.nodes, ...stages], edges };
}

function isScientificClaim(item) {
  return item.kind === "scientific" || item.id === "claim_root";
}

function isCommissioningStage(item) {
  return item.node_type === "stage" && item.stage === "commissioning";
}

function renderGraph(preserveScroll) {
  const graph = ui["claim-graph"];
  const viewport = ui["graph-viewport"];
  const previousScroll = { left: viewport.scrollLeft, top: viewport.scrollTop };
  clear(graph);
  if (!state.snapshot) return;
  const data = graphData();
  const nodes = data.nodes || [];
  const edges = data.edges || [];
  const scientific = nodes.filter(isScientificClaim);
  const nodesById = new Map(nodes.map((node) => [node.id, node]));
  ui["graph-placeholder"].hidden = scientific.length > 0;
  graph.hidden = scientific.length === 0;
  if (!scientific.length) return;

  const layout = layoutClaimGraph(nodes, edges);
  state.currentGraphLayout = layout;
  if (!preserveScroll) state.graphZoom = fitZoomForLayout(layout);
  graph.setAttribute("viewBox", `0 0 ${layout.width} ${layout.height}`);
  applyGraphZoom();

  const definitions = svg("defs");
  const arrow = svg("marker", {
    id: "graph-arrow",
    viewBox: "0 0 9 8",
    refX: "8",
    refY: "4",
    markerWidth: "7",
    markerHeight: "7",
    orient: "auto",
    markerUnits: "strokeWidth",
  });
  arrow.append(svg("path", { d: "M 0 0 L 9 4 L 0 8 z", fill: "context-stroke" }));
  definitions.append(arrow);
  const clipIds = new Map();
  nodes.forEach((item, index) => {
    const point = layout.positions.get(item.id);
    if (!point) return;
    const clipId = `graph-node-clip-${index}`;
    const clip = svg("clipPath", { id: clipId, clipPathUnits: "userSpaceOnUse" });
    clip.append(svg("rect", {
      x: "8",
      y: "4",
      width: String(Math.max(1, point.width - 16)),
      height: String(Math.max(1, point.height - 8)),
      rx: "5",
    }));
    definitions.append(clip);
    clipIds.set(item.id, clipId);
  });
  graph.append(definitions);

  const edgeLayer = svg("g", { class: "edge-layer" });
  for (const edge of edges) {
    const source = layout.positions.get(edge.source);
    const target = layout.positions.get(edge.target);
    if (!source || !target) continue;
    const sourceNode = nodesById.get(edge.source);
    const targetNode = nodesById.get(edge.target);
    const edgeKind = graphEdgeKind(sourceNode, targetNode);
    const supporting = edgeKind !== "scientific";
    const geometry = graphEdgeGeometry(source, target);
    const path = svg("path", {
      class: `graph-edge${supporting ? ` supporting ${edgeKind}` : ""}`,
      d: geometry.path,
      "marker-end": "url(#graph-arrow)",
      "data-source": edge.source,
      "data-target": edge.target,
    });
    edgeLayer.append(path);
    const label = svg("text", {
      class: "graph-edge-label",
      x: String(geometry.labelX),
      y: String(geometry.labelY),
      "text-anchor": "middle",
      "data-source": edge.source,
      "data-target": edge.target,
    });
    SimjectureI18n.bindText(label, () => SimjectureI18n.label(edge.relation || "related"));
    edgeLayer.append(label);
  }
  graph.append(edgeLayer);

  const nodeLayer = svg("g", { class: "node-layer" });
  for (const item of nodes) {
    const point = layout.positions.get(item.id);
    if (!point) continue;
    const scientificClaim = isScientificClaim(item);
    const commissioningStage = isCommissioningStage(item);
    const kind = item.kind || "scientific";
    const selected = commissioningStage
      ? item.id === state.selectedStage
      : item.id === state.selectedClaim;
    const group = svg("g", {
      class: `graph-node ${scientificClaim ? "scientific" : `supporting ${kind}`}${selected ? " selected" : ""}`,
      "data-status": item.status,
      "data-node-id": item.id,
      role: "button",
      tabindex: "0",
      transform: `translate(${point.x} ${point.y})`,
      "aria-label": SimjectureI18n.live(() => commissioningStage ? SimjectureI18n.t("ui.commissioning-stage-for", {p0: item.scientific_claim_id, p1: SimjectureI18n.label(item.status)}) : SimjectureI18n.t("ui.claim", {p0: SimjectureI18n.label(kind), p1: item.id, p2: SimjectureI18n.label(item.status), p3: scientificPreviewText(item.statement)})),
    });
    if (commissioningStage) {
      SimjectureI18n.attribute(group, "title", () => SimjectureI18n.t("ui.qualifies-instruments-for", {p0: item.scientific_claim_id}));
    }
    group.append(svg("rect", {
      class: "node-body",
      width: String(point.width),
      height: String(point.height),
      rx: scientificClaim || commissioningStage ? "10" : "8",
    }));
    group.append(svg("line", {
      class: "status-line",
      x1: "2",
      x2: "2",
      y1: "12",
      y2: String(point.height - 12),
    }));
    const content = svg("g", {
      class: "node-content",
      "clip-path": `url(#${clipIds.get(item.id)})`,
    });
    group.append(content);
    appendSvgText(
      content,
      SimjectureI18n.live(() => commissioningStage ? SimjectureI18n.t("ui.commissioning-for-scientific-claim") : SimjectureI18n.label(kind)),
      16,
      21,
      "node-id",
    );
    appendSvgText(content, SimjectureI18n.live(() => SimjectureI18n.label(item.status)), point.width - 14, 21, "node-status", "end");
    const copy = commissioningStage
      ? `${item.scientific_claim_id}: ${scientificPreviewText(item.scientific_target_statement)}`
      : scientificPreviewText(item.statement || item.id);
    const copyWidth = scientificClaim ? 43 : commissioningStage ? 42 : 31;
    const copyLines = scientificClaim ? 3 : commissioningStage ? 3 : 2;
    const lines = wrapText(copy, copyWidth, copyLines);
    lines.forEach((line, index) => appendSvgText(
      content,
      line,
      16,
      48 + index * 17,
      "node-copy",
    ));
    const counts = () => commissioningStage
      ? SimjectureI18n.t("ui.graph-commissioning-counts", {
        p0: item.claim_ids.length,
        p1: SimjectureI18n.getLanguage() === "en" && item.claim_ids.length !== 1 ? "s" : "",
        p2: item.binding_count,
        p3: SimjectureI18n.getLanguage() === "en" && item.binding_count !== 1 ? "s" : "",
        p4: item.guided_available ? SimjectureI18n.t("ui.guided-suffix") : "",
      })
      : kind === "instrument" && item.owner_id
        ? SimjectureI18n.t("ui.graph-scientific-target", {p0: item.owner_id,
          p1: item.evidence_count, p2: item.sufficient_evidence_count, p3: item.contract_count})
        : `${item.id} · E${item.evidence_count}/S${item.sufficient_evidence_count}/C${item.contract_count}`;
    appendSvgText(
      content,
      SimjectureI18n.live(() => truncateText(counts(), scientificClaim ? 43 : commissioningStage ? 43 : 33)),
      16,
      point.height - 12,
      "node-counts",
    );
    bindGraphNode(group, item, point);
    nodeLayer.append(group);
  }
  graph.append(nodeLayer);
  if (preserveScroll) {
    viewport.scrollLeft = previousScroll.left;
    viewport.scrollTop = previousScroll.top;
  } else {
    viewport.scrollTo({ left: 0, top: 0 });
  }
}

function graphNodeSize(item) {
  if (isCommissioningStage(item)) return { width: 310, height: 118 };
  if (isScientificClaim(item)) return { width: 300, height: 126 };
  return { width: 230, height: 90 };
}

function graphEdgeLabelWidth(relation) {
  // Reserve room for each available translation at layout time. Switching
  // language can then update just the captions, even during a node drag.
  const raw = relation || "related";
  let width = 38;
  for (const locale of Object.keys(SimjectureLanguages)) {
    const caption = SimjectureI18n.label(raw, raw, locale);
    let estimate = 0;
    for (const char of caption) estimate += char.codePointAt(0) > 255 ? 12 : 6;
    width = Math.max(width, estimate);
  }
  return Math.min(width, 150);
}

function dagreLayoutCandidate(nodes, edges, rankdir) {
  if (!window.dagre?.graphlib?.Graph || typeof window.dagre.layout !== "function") return null;
  const engine = new window.dagre.graphlib.Graph({ multigraph: true });
  engine.setGraph({
    rankdir,
    ranker: "network-simplex",
    align: rankdir === "LR" ? "UL" : undefined,
    nodesep: rankdir === "LR" ? 28 : 36,
    ranksep: rankdir === "LR" ? 76 : 62,
    edgesep: 18,
    marginx: 34,
    marginy: 34,
  });
  engine.setDefaultEdgeLabel(() => ({}));
  for (const item of nodes) engine.setNode(item.id, graphNodeSize(item));
  edges.forEach((edge, index) => {
    if (!engine.hasNode(edge.source) || !engine.hasNode(edge.target)) return;
    engine.setEdge(
      edge.source,
      edge.target,
      {
        width: graphEdgeLabelWidth(edge.relation),
        height: 16,
      },
      `edge-${index}`,
    );
  });
  window.dagre.layout(engine);
  const positions = new Map();
  for (const item of nodes) {
    const position = engine.node(item.id);
    const size = graphNodeSize(item);
    if (!position) continue;
    positions.set(item.id, {
      x: position.x - size.width / 2,
      y: position.y - size.height / 2,
      ...size,
    });
  }
  const dimensions = engine.graph();
  return {
    positions,
    width: Math.max(1, dimensions.width || 1),
    height: Math.max(1, dimensions.height || 1),
    direction: rankdir,
    engine: "dagre",
  };
}

function fallbackClaimGraphLayout(nodes) {
  const positions = new Map();
  const columns = Math.max(1, Math.ceil(Math.sqrt(nodes.length)));
  nodes.forEach((item, index) => {
    const size = graphNodeSize(item);
    positions.set(item.id, {
      x: 34 + (index % columns) * 350,
      y: 34 + Math.floor(index / columns) * 176,
      ...size,
    });
  });
  return finishGraphLayout({ positions, direction: "TB", engine: "fallback" });
}

function finishGraphLayout(layout) {
  for (const [nodeId, saved] of state.graphPositions.entries()) {
    const point = layout.positions.get(nodeId);
    if (!point || !Number.isFinite(saved.x) || !Number.isFinite(saved.y)) continue;
    point.x = Math.max(10, saved.x);
    point.y = Math.max(10, saved.y);
  }
  let maxX = 1;
  let maxY = 1;
  for (const point of layout.positions.values()) {
    maxX = Math.max(maxX, point.x + point.width);
    maxY = Math.max(maxY, point.y + point.height);
  }
  return { ...layout, width: maxX + 34, height: maxY + 34 };
}

function rawFitScale(layout) {
  const viewport = ui["graph-viewport"];
  const availableWidth = Math.max(1, viewport.clientWidth - 28);
  const availableHeight = Math.max(1, viewport.clientHeight - 28);
  return Math.min(availableWidth / layout.width, availableHeight / layout.height);
}

function layoutClaimGraph(nodes, edges) {
  const candidates = ["LR", "TB"]
    .map((direction) => dagreLayoutCandidate(nodes, edges, direction))
    .filter(Boolean)
    .map(finishGraphLayout);
  if (!candidates.length) return fallbackClaimGraphLayout(nodes);
  candidates.sort((left, right) => rawFitScale(right) - rawFitScale(left));
  return candidates[0];
}

function graphEdgeKind(sourceNode, targetNode) {
  if (isCommissioningStage(sourceNode || {}) || isCommissioningStage(targetNode || {})) {
    const instrument = [sourceNode, targetNode].find((node) => node?.kind === "instrument");
    return instrument ? "instrument" : "stage";
  }
  if (sourceNode && !isScientificClaim(sourceNode)) return sourceNode.kind || "supporting";
  if (targetNode && !isScientificClaim(targetNode)) return targetNode.kind || "supporting";
  return "scientific";
}

function graphEdgeGeometry(source, target) {
  const sourceCenter = source.x + source.width / 2;
  const targetCenter = target.x + target.width / 2;
  const sourceMiddle = source.y + source.height / 2;
  const targetMiddle = target.y + target.height / 2;
  const dx = targetCenter - sourceCenter;
  const dy = targetMiddle - sourceMiddle;
  const horizontal = Math.abs(dx) / Math.max(1, (source.width + target.width) / 2)
    >= Math.abs(dy) / Math.max(1, (source.height + target.height) / 2);
  if (horizontal) {
    const forward = dx >= 0;
    const x1 = forward ? source.x + source.width : source.x;
    const y1 = sourceMiddle;
    const x2 = forward ? target.x : target.x + target.width;
    const y2 = targetMiddle;
    const direction = forward ? 1 : -1;
    const bend = Math.max(35, Math.abs(x2 - x1) * 0.46);
    return {
      path: `M ${x1} ${y1} C ${x1 + direction * bend} ${y1}, ${x2 - direction * bend} ${y2}, ${x2} ${y2}`,
      labelX: (x1 + x2) / 2,
      labelY: (y1 + y2) / 2 - 7,
    };
  }
  const downward = dy >= 0;
  const x1 = sourceCenter;
  const y1 = downward ? source.y + source.height : source.y;
  const x2 = targetCenter;
  const y2 = downward ? target.y : target.y + target.height;
  const direction = downward ? 1 : -1;
  const bend = Math.max(30, Math.abs(y2 - y1) * 0.46);
  return {
    path: `M ${x1} ${y1} C ${x1} ${y1 + direction * bend}, ${x2} ${y2 - direction * bend}, ${x2} ${y2}`,
    labelX: (x1 + x2) / 2 + 8,
    labelY: (y1 + y2) / 2 - 5,
  };
}

function updateGraphEdges() {
  const layout = state.currentGraphLayout;
  if (!layout) return;
  for (const path of ui["claim-graph"].querySelectorAll("path.graph-edge")) {
    const source = layout.positions.get(path.dataset.source);
    const target = layout.positions.get(path.dataset.target);
    if (source && target) path.setAttribute("d", graphEdgeGeometry(source, target).path);
  }
  for (const label of ui["claim-graph"].querySelectorAll("text.graph-edge-label")) {
    const source = layout.positions.get(label.dataset.source);
    const target = layout.positions.get(label.dataset.target);
    if (!source || !target) continue;
    const geometry = graphEdgeGeometry(source, target);
    label.setAttribute("x", String(geometry.labelX));
    label.setAttribute("y", String(geometry.labelY));
  }
}

function graphPointerPosition(event) {
  const graph = ui["claim-graph"];
  const matrix = graph.getScreenCTM();
  if (!matrix) return null;
  const point = graph.createSVGPoint();
  point.x = event.clientX;
  point.y = event.clientY;
  return point.matrixTransform(matrix.inverse());
}

function bindGraphNode(group, item, point) {
  let pointerId = null;
  let start = null;
  let origin = null;
  let moved = false;
  let suppressClick = false;

  const activate = () => {
    if (isCommissioningStage(item)) selectCommissioningStage(item.id);
    else selectClaim(item.id);
  };
  group.addEventListener("pointerdown", (event) => {
    if (event.button !== 0) return;
    const position = graphPointerPosition(event);
    if (!position) return;
    pointerId = event.pointerId;
    start = position;
    origin = { x: point.x, y: point.y };
    moved = false;
    group.classList.add("dragging");
    group.setPointerCapture(pointerId);
  });
  group.addEventListener("pointermove", (event) => {
    if (pointerId !== event.pointerId || !start || !origin) return;
    const position = graphPointerPosition(event);
    if (!position) return;
    const dx = position.x - start.x;
    const dy = position.y - start.y;
    if (!moved && Math.hypot(dx, dy) < 3) return;
    moved = true;
    event.preventDefault();
    point.x = Math.max(10, origin.x + dx);
    point.y = Math.max(10, origin.y + dy);
    group.setAttribute("transform", `translate(${point.x} ${point.y})`);
    updateGraphEdges();
  });
  const finishDrag = (event) => {
    if (pointerId !== event.pointerId) return;
    if (group.hasPointerCapture(pointerId)) group.releasePointerCapture(pointerId);
    group.classList.remove("dragging");
    pointerId = null;
    if (!moved) return;
    suppressClick = true;
    state.graphPositions.set(item.id, {
      x: Math.round(point.x * 10) / 10,
      y: Math.round(point.y * 10) / 10,
    });
    saveGraphPositions();
    window.setTimeout(() => renderGraph(true), 0);
  };
  group.addEventListener("pointerup", finishDrag);
  group.addEventListener("pointercancel", finishDrag);
  group.addEventListener("click", () => {
    if (suppressClick) {
      suppressClick = false;
      return;
    }
    activate();
  });
  group.addEventListener("keydown", (event) => {
    if (event.key === "Enter" || event.key === " ") {
      event.preventDefault();
      activate();
    }
  });
}

function graphLayoutStorageKey() {
  return state.selectedCampaign
    ? `simjecture-graph-layout-v2:${state.selectedCampaign}`
    : null;
}

function loadGraphPositions() {
  state.graphPositions = new Map();
  const key = graphLayoutStorageKey();
  if (!key) return;
  try {
    const payload = JSON.parse(window.localStorage.getItem(key) || "{}");
    for (const [nodeId, point] of Object.entries(payload)) {
      if (
        point
        && Number.isFinite(point.x)
        && Number.isFinite(point.y)
        && point.x >= 0
        && point.y >= 0
        && point.x <= 100_000
        && point.y <= 100_000
      ) {
        state.graphPositions.set(nodeId, { x: point.x, y: point.y });
      }
    }
  } catch (_) {
    state.graphPositions = new Map();
  }
}

function saveGraphPositions() {
  const key = graphLayoutStorageKey();
  if (!key) return;
  try {
    window.localStorage.setItem(key, JSON.stringify(Object.fromEntries(state.graphPositions)));
  } catch (_) {
    // Dragging still works for this page session when local storage is unavailable.
  }
}

function resetGraphLayout() {
  state.graphPositions.clear();
  const key = graphLayoutStorageKey();
  if (key) {
    try {
      window.localStorage.removeItem(key);
    } catch (_) {
      // The in-memory reset is still effective.
    }
  }
  state.currentGraphLayout = null;
  renderGraph(false);
}

function selectClaim(claimId) {
  state.selectedClaim = claimId;
  state.selectedStage = null;
  state.inspectorSignature = null;
  renderGraph(true);
  renderInspector();
}

function selectCommissioningStage(stageId) {
  state.selectedClaim = null;
  state.selectedStage = stageId;
  state.inspectorSignature = null;
  renderGraph(true);
  renderInspector();
}

function claimGraphNode(claimId) {
  if (!state.snapshot) return null;
  return (state.snapshot.claim_graph?.nodes || []).find((item) => item.id === claimId) || null;
}

function commissioningStageById(stageId) {
  if (!state.snapshot) return null;
  return (state.snapshot.commissioning?.stages || []).find((item) => item.id === stageId) || null;
}

function renderInspector() {
  const container = ui["claim-inspector"];
  clear(container);
  if (!state.snapshot) {
    container.append(window.SimjectureI18n.text(paragraph("panel-placeholder", ""), "monitor.selectClaim"));
    setBadge(ui["claim-status"], "", "—");
    return;
  }
  if (state.selectedStage) {
    const stage = commissioningStageById(state.selectedStage);
    if (stage) {
      renderCommissioningInspector(container, stage);
      return;
    }
  }
  if (!state.selectedClaim) {
    container.append(window.SimjectureI18n.text(paragraph("panel-placeholder", ""), "monitor.selectClaim"));
    setBadge(ui["claim-status"], "", "—");
    return;
  }
  const detail = state.snapshot.claim_details[state.selectedClaim];
  if (!detail) {
    container.append(window.SimjectureI18n.text(paragraph("panel-placeholder", ""), "monitor.noClaimDetails"));
    return;
  }
  const node = claimGraphNode(state.selectedClaim);
  const kind = detail.kind || (detail.id === "claim_root" ? "scientific" : "unknown");
  const supporting = kind !== "scientific";
  SimjectureI18n.bindText(ui["inspector-kind"], () => SimjectureI18n.t("ui.claim-2", {p0: SimjectureI18n.label(kind, capitalize(kind))}));
  setBadge(ui["claim-status"], detail.status, detail.status);
  container.append(markdownBlock(
    detail.statement || detail.id,
    "claim-statement",
    { autoMath: true },
  ));

  const metadata = element("div", "claim-metadata");
  for (const value of [detail.id, detail.kind, detail.relation]) {
    if (value) metadata.append(element("span", "metadata-chip", value === detail.id ? value : SimjectureI18n.live(() => SimjectureI18n.label(value, String(value).replaceAll("_", " ")))));
  }
  if (Number.isInteger(detail.created_iteration)) {
    metadata.append(element("span", "metadata-chip", SimjectureI18n.live(() => SimjectureI18n.t("ui.created-iteration", {p0: detail.created_iteration}))));
  }
  if (Number.isInteger(detail.updated_iteration)) {
    metadata.append(element("span", "metadata-chip", SimjectureI18n.live(() => SimjectureI18n.t("ui.updated-iteration", {p0: detail.updated_iteration}))));
  }
  if (detail.parent_id) {
    const parent = element("button", "metadata-chip", SimjectureI18n.live(() => SimjectureI18n.t("ui.parent", {p0: detail.parent_id})));
    parent.type = "button";
    parent.addEventListener("click", () => selectClaim(detail.parent_id));
    metadata.append(parent);
  }
  if (supporting && node?.owner_id) {
    const owner = element("button", "metadata-chip", SimjectureI18n.live(() => SimjectureI18n.t("ui.scientific-target", {p0: node.owner_id})));
    owner.type = "button";
    owner.addEventListener("click", () => selectClaim(node.owner_id));
    metadata.append(owner);
  }
  container.append(metadata);

  if (supporting && node?.owner_id) {
    const target = state.snapshot.claim_details[node.owner_id];
    if (target) {
      const section = inspectorSection(SimjectureI18n.message("ui.scientific-target-2"));
      section.append(claimLinkCard(target, SimjectureI18n.message("ui.scientific-claim-qualified-by-this-record")));
      container.append(section);
    }
  }

  if (detail.rationale) container.append(inspectorSection(SimjectureI18n.message("ui.rationale"), detail.rationale));
  if (detail.closed_reason) container.append(inspectorSection(SimjectureI18n.message("ui.closure"), detail.closed_reason));

  const childClaims = (state.snapshot.claim_graph.nodes || []).filter(
    (item) => item.parent_id === detail.id,
  );
  if (childClaims.length) {
    const section = inspectorSection(SimjectureI18n.live(() => SimjectureI18n.t("ui.child-claims", {p0: childClaims.length})));
    for (const child of childClaims) {
      const rel = child.relation || "related";
      section.append(claimLinkCard(child, SimjectureI18n.live(() => `${SimjectureI18n.label(child.kind || "unknown")} · ${SimjectureI18n.label(rel, rel.replaceAll("_", " "))}`)));
    }
    container.append(section);
  }

  const contractSection = inspectorSection(
    SimjectureI18n.live(() => SimjectureI18n.t("ui.evidence-contracts", {p0: (detail.evidence_contracts?.length || 0)})),
  );
  if (detail.evidence_contracts?.length) {
    detail.evidence_contracts.forEach((contract, index) => {
      const card = element("div", "contract-card");
      card.append(element("strong", null, SimjectureI18n.live(() => SimjectureI18n.t("ui.contract-v", {p0: (contract.version ?? (index + 1))}))));
      const fields = [
        ["observable", SimjectureI18n.message("ui.observable"), contract.observable],
        ["expected-outcomes", SimjectureI18n.message("ui.expected-outcomes"), contract.expected_outcomes],
        ["decision-rule", SimjectureI18n.message("ui.decision-rule"), contract.decision_rule],
        ["required-observation", SimjectureI18n.message("ui.required-observation"), contract.required_observation],
        ["uncertainty", SimjectureI18n.message("ui.uncertainty"), contract.uncertainty_criterion],
        ["inconclusive-when", SimjectureI18n.message("ui.inconclusive-when"), contract.inconclusive_conditions],
      ];
      for (const [key, label, copy] of fields) {
        if (!copy) continue;
        card.append(persistentDetails(`contract:${detail.id}:${index}:${key}`, label, copy));
      }
      contractSection.append(card);
    });
  } else {
    contractSection.append(window.SimjectureI18n.text(paragraph("inspector-empty", ""), "monitor.noEvidenceContract"));
  }
  container.append(contractSection);

  const evidenceSection = inspectorSection(SimjectureI18n.live(() => SimjectureI18n.t("ui.evidence-2", {p0: (detail.evidence?.length || 0)})));
  if (detail.evidence?.length) {
    detail.evidence.forEach((evidence, index) => {
      evidenceSection.append(evidenceCard(evidence, `${detail.id}:${index}`));
    });
  } else {
    evidenceSection.append(window.SimjectureI18n.text(paragraph("inspector-empty", ""), "monitor.noEvidence"));
  }
  container.append(evidenceSection);
}

function renderCommissioningInspector(container, stage) {
  const target = state.snapshot.claim_details[stage.scientific_claim_id];
  const guided = state.snapshot.commissioning?.guided || { available: false };
  SimjectureI18n.bindText(ui["inspector-kind"], () => SimjectureI18n.t("ui.workflow-stage"));
  setBadge(ui["claim-status"], stage.status, stage.status);
  container.append(markdownBlock(
    SimjectureI18n.live(() => SimjectureI18n.t("ui.commissioning-gate-for", {p0: stage.scientific_claim_id})),
    "claim-statement",
  ));

  const metadata = element("div", "claim-metadata");
  metadata.append(
    element("span", "metadata-chip", SimjectureI18n.message("status.commissioning")),
    element("span", "metadata-chip", SimjectureI18n.live(() => SimjectureI18n.t("ui.instrument-claims", {p0: stage.claim_ids.length}))),
    element("span", "metadata-chip", SimjectureI18n.live(() => SimjectureI18n.t("ui.bound-programs", {p0: stage.binding_count}))),
  );
  container.append(metadata);

  if (target) {
    const section = inspectorSection(SimjectureI18n.message("ui.scientific-target-2"));
    section.append(claimLinkCard(target, SimjectureI18n.message("ui.scientific-claim")));
    container.append(section);
  }

  if (stage.guided_available && guided.available) {
    const section = inspectorSection(SimjectureI18n.message("ui.guided-starting-point"));
    if (guided.name) section.append(element("strong", null, guided.name));
    if (guided.description) section.append(markdownBlock(guided.description));
    const chips = element("div", "claim-metadata compact");
    for (const value of [guided.capability, guided.program_path, guided.protocol_path, guided.policy]) {
      if (value) chips.append(element("span", "metadata-chip", value));
    }
    if (chips.childElementCount) section.append(chips);
    if (guided.operator_validation) {
      section.append(persistentDetails(
        `stage:${stage.id}:operator-validation`,
        SimjectureI18n.live(() => SimjectureI18n.t("ui.operator-validation")),
        guided.operator_validation,
      ));
    }
    if (guided.limitations?.length) {
      const limitations = element("ul", "markdown-list");
      for (const limitation of guided.limitations) {
        const item = element("li");
        item.append(markdownBlock(limitation));
        limitations.append(item);
      }
      section.append(element("h4", null, SimjectureI18n.message("ui.starting-point-limitations")), limitations);
    }
    container.append(section);
  }

  const claimSection = inspectorSection(SimjectureI18n.live(() => SimjectureI18n.t("ui.commissioning-claims", {p0: stage.claim_ids.length})));
  if (stage.claim_ids.length) {
    for (const claimId of stage.claim_ids) {
      const claim = state.snapshot.claim_details[claimId];
      if (claim) claimSection.append(claimLinkCard(claim, SimjectureI18n.live(() => `${SimjectureI18n.label("instrument")} · ${SimjectureI18n.t("status.instrument_of")}`)));
    }
  } else {
    claimSection.append(paragraph(
      "inspector-empty",
      SimjectureI18n.message("ui.no-campaign-generated-instrument-claim-has-been-registered-for-this-"),
    ));
  }
  container.append(claimSection);

  const executions = (state.snapshot.executions?.items || []).filter(
    (item) => stage.claim_ids.includes(item.active_claim_id),
  );
  const executionSection = inspectorSection(SimjectureI18n.live(() => SimjectureI18n.t("ui.bound-executions", {p0: executions.length})));
  if (executions.length) {
    for (const execution of executions) {
      const button = element("button", "linked-claim-card");
      button.type = "button";
      const header = element("header");
      header.append(element("strong", null, execution.label));
      const badge = element("span", "status-badge");
      setBadge(badge, execution.status, execution.status);
      header.append(badge);
      button.append(
        header,
        paragraph(null, SimjectureI18n.live(() => SimjectureI18n.t("ui.iteration", {p0: execution.iteration, p1: execution.active_claim_id}))),
      );
      button.addEventListener("click", () => {
        state.selectedExecution = execution.id;
        renderExecutions();
        ui["execution-console"].scrollIntoView({ behavior: "smooth", block: "nearest" });
      });
      executionSection.append(button);
    }
  } else {
    executionSection.append(paragraph(
      "inspector-empty",
      SimjectureI18n.message("ui.no-recorded-capability-execution-is-bound-to-these-commissioning-cla"),
    ));
  }
  container.append(executionSection);
}

function claimLinkCard(claim, label) {
  const card = element("button", "linked-claim-card");
  card.type = "button";
  const header = element("header");
  header.append(element("strong", null, label));
  const badge = element("span", "status-badge");
  setBadge(badge, claim.status, claim.status);
  header.append(badge);
  card.append(
    header,
    markdownBlock(claim.statement || claim.id, "linked-claim-copy", { autoMath: true }),
  );
  card.addEventListener("click", () => selectClaim(claim.id));
  return card;
}

function evidenceCard(evidence, keyPrefix) {
  const card = element("article", "evidence-card");
  const header = element("header");
  const path = evidence.artifact_path || evidence.path;
  if (evidence.artifact_path) {
    const link = element("a", null, evidence.path || evidence.artifact_path);
    link.href = artifactUrl(evidence.artifact_path);
    link.target = "_blank";
    link.rel = "noopener";
    header.append(link);
  } else {
    header.append(element("strong", null, SimjectureI18n.live(() => path || SimjectureI18n.t("ui.evidence-record"))));
  }
  const sufficient = evidence.observation_sufficient;
  if (typeof sufficient === "boolean") {
    const badge = element("span", "status-badge");
    setBadge(badge, sufficient ? "supported" : "unresolved", sufficient ? "sufficient" : "limited");
    header.append(badge);
  }
  card.append(header);
  if (evidence.note) card.append(markdownBlock(evidence.note));
  if (evidence.observation_note) {
    card.append(persistentDetails(`evidence:${keyPrefix}:assessment`, SimjectureI18n.live(() => SimjectureI18n.t("ui.observation-assessment")), evidence.observation_note));
  }
  return card;
}

function persistentDetails(key, label, copy) {
  const fullKey = `${state.selectedCampaign || "campaign"}:${key}`;
  const details = element("details");
  details.dataset.detailKey = fullKey;
  details.open = state.expandedDetails.has(fullKey);
  details.append(element("summary", null, label));
  details.append(markdownBlock(copy));
  details.addEventListener("toggle", () => {
    if (details.open) state.expandedDetails.add(fullKey);
    else state.expandedDetails.delete(fullKey);
  });
  return details;
}

function renderExecutions() {
  const list = ui["execution-list"];
  const consolePanel = ui["execution-console"];
  clear(list);
  clear(consolePanel);
  if (!state.snapshot) return;
  const projection = state.snapshot.executions || { items: [], total: 0, status_counts: {} };
  const items = projection.items || [];
  const counts = projection.status_counts || {};
  const summary = () => [
    projection.total ? SimjectureI18n.t("ui.total", {p0: projection.total}) : null,
    counts.running ? SimjectureI18n.t("ui.running-2", {p0: counts.running}) : null,
    counts.succeeded ? SimjectureI18n.t("ui.succeeded", {p0: counts.succeeded}) : null,
    counts.failed ? SimjectureI18n.t("ui.failed", {p0: counts.failed}) : null,
    projection.truncated ? SimjectureI18n.t("ui.recent-shown", {p0: projection.visible}) : null,
  ].filter(Boolean).join(" · ");
  SimjectureI18n.bindText(ui["execution-summary"], () => summary() || (projection.total ? SimjectureI18n.t("ui.recorded", {p0: projection.total}) : SimjectureI18n.t("ui.no-executions")));

  if (!items.length) {
    list.append(window.SimjectureI18n.text(paragraph("panel-placeholder", ""), "monitor.noExecution"));
    consolePanel.append(window.SimjectureI18n.text(element("div", "console-empty"), "monitor.firstExecutionHelp"));
    state.selectedExecution = null;
    return;
  }
  if (!state.selectedExecution || !items.some((item) => item.id === state.selectedExecution)) {
    state.selectedExecution = projection.active_id || items[0].id;
  }
  for (const item of items) {
    const button = element("button", `execution-item${item.id === state.selectedExecution ? " selected" : ""}`);
    button.type = "button";
    button.setAttribute("role", "option");
    button.setAttribute("aria-selected", String(item.id === state.selectedExecution));
    const header = element("header");
    header.append(element("strong", null, item.label));
    const badge = element("span", "status-badge");
    setBadge(badge, item.status, item.status);
    header.append(badge);
    const metadata = () => [
      SimjectureI18n.t("ui.iteration-2", {p0: item.iteration}),
      item.stage ? SimjectureI18n.label(item.stage, item.stage.replaceAll("_", " ")) : null,
      item.active_claim_id,
      item.machine,
      item.transport_status === "unreachable" ? SimjectureI18n.t("ui.ssh-connection-unavailable") : null,
    ].filter(Boolean).join(" · ");
    button.append(header, paragraph(null, item.description), element("small", null, SimjectureI18n.live(metadata)));
    button.addEventListener("click", () => {
      state.selectedExecution = item.id;
      renderExecutions();
    });
    list.append(button);
  }
  const selected = items.find((item) => item.id === state.selectedExecution) || items[0];
  const cacheKey = executionCacheKey(selected);
  const rendered = state.executionConsoleCache.has(cacheKey)
    ? { ...selected, console_excerpt: state.executionConsoleCache.get(cacheKey) }
    : selected;
  renderExecutionConsole(consolePanel, rendered);
  if (selected.console_available && !state.executionConsoleCache.has(cacheKey)) {
    loadExecutionConsole(selected, cacheKey);
  }
}

function executionCacheKey(item) {
  return [
    state.selectedCampaign,
    item.id,
    item.status,
    item.stdout_bytes,
    item.stderr_bytes,
  ].join(":");
}

async function loadExecutionConsole(item, cacheKey) {
  if (state.executionLoads.has(cacheKey)) return;
  state.executionLoads.add(cacheKey);
  try {
    const query = new URLSearchParams({
      campaign: state.selectedCampaign,
      iteration: String(item.iteration),
    });
    const payload = await api(`/api/execution?${query.toString()}`);
    state.executionConsoleCache.set(cacheKey, payload.execution.console_excerpt || null);
    if (state.selectedExecution === item.id) renderExecutions();
  } catch (error) {
    state.executionConsoleCache.set(cacheKey, null);
    showToast(SimjectureI18n.live(() => SimjectureI18n.t("ui.execution-console-unavailable", {p0: error.message})), true);
    if (state.selectedExecution === item.id) renderExecutions();
  } finally {
    state.executionLoads.delete(cacheKey);
  }
}

function renderExecutionConsole(container, item) {
  const heading = element("div", "console-heading");
  const copy = element("div");
  copy.append(element("h3", null, item.label));
  copy.append(paragraph(null, SimjectureI18n.live(() => SimjectureI18n.t("ui.iteration", {p0: item.iteration, p1: item.action_name.replaceAll("_", " ")}))));
  const badge = element("span", "status-badge");
  setBadge(badge, item.status, item.status);
  heading.append(copy, badge);
  container.append(heading);

  const progress = element("div", `progress-track ${item.status}`);
  progress.setAttribute("role", "progressbar");
  SimjectureI18n.attribute(progress, "aria-label", () => SimjectureI18n.t("ui.execution", {p0: SimjectureI18n.label(item.status)}));
  if (item.status !== "running") {
    progress.setAttribute("aria-valuemin", "0");
    progress.setAttribute("aria-valuemax", "1");
    progress.setAttribute("aria-valuenow", item.status === "succeeded" ? "1" : "0");
  }
  container.append(progress);

  const stats = element("div", "execution-stats");
  const values = [
    [SimjectureI18n.message("ui.elapsed"), item.elapsed_wall_seconds == null ? "—" : formatDuration(item.elapsed_wall_seconds)],
    [SimjectureI18n.message("ui.stdout"), item.stdout_bytes == null ? "—" : formatBytes(item.stdout_bytes)],
    [SimjectureI18n.message("ui.stderr"), item.stderr_bytes == null ? "—" : formatBytes(item.stderr_bytes)],
    [SimjectureI18n.message("ui.workspace"), item.workspace_bytes == null ? "—" : formatBytes(item.workspace_bytes)],
  ];
  for (const [label, value] of values) {
    const stat = element("div");
    stat.append(element("span", null, label), element("strong", null, value));
    stats.append(stat);
  }
  container.append(stats);

  const binding = element("p", "execution-binding");
  const bindingParts = () => [
    item.active_claim_id ? SimjectureI18n.t("ui.claim-3", {p0: item.active_claim_id}) : SimjectureI18n.t("ui.no-claim-binding"),
    item.stage ? SimjectureI18n.t("ui.stage", {p0: SimjectureI18n.label(item.stage, item.stage.replaceAll("_", " "))}) : null,
    item.model ? SimjectureI18n.t("ui.model-3", {p0: item.model}) : null,
    item.route ? SimjectureI18n.t("ui.route", {p0: item.route}) : null,
    item.returncode == null ? null : SimjectureI18n.t("ui.return-code", {p0: item.returncode}),
    item.timed_out ? SimjectureI18n.t("ui.timed-out") : null,
    item.machine ? SimjectureI18n.t("ui.machine-2", {p0: item.machine}) : null,
    item.remote_job ? SimjectureI18n.t("ui.job-2", {p0: item.remote_job}) : null,
    item.assigned_gpu_ids?.length ? `GPU ${item.assigned_gpu_ids.join(", ")}` : null,
    item.transport_status === "unreachable" ? SimjectureI18n.t("ui.ssh-unavailable-remote-execution-may-continue") : null,
  ].filter(Boolean);
  SimjectureI18n.bindText(binding, () => bindingParts().join(" · "));
  container.append(binding);

  const output = SimjectureI18n.live(() => {
    if (item.console_excerpt) return item.console_excerpt;
    if (item.console_available && item.console_excerpt === undefined) return SimjectureI18n.t("ui.loading-the-bounded-console-record");
    if (item.status === "running") return [
      SimjectureI18n.t("ui.execution-in-progress"),
      item.argv?.length ? `$ ${item.argv.join(" ")}` : null,
      item.elapsed_wall_seconds == null ? SimjectureI18n.t("ui.waiting-for-the-first-command-heartbeat") : SimjectureI18n.t("ui.heartbeat-received-after-p0", {p0:formatDuration(item.elapsed_wall_seconds)}),
      item.stdout_bytes == null ? null : SimjectureI18n.t("ui.stdout-captured-p0", {p0:formatBytes(item.stdout_bytes)}),
      item.stderr_bytes == null ? null : SimjectureI18n.t("ui.stderr-captured-p0", {p0:formatBytes(item.stderr_bytes)}),
    ].filter(Boolean).join("\n");
    return (item.argv?.length ? `$ ${item.argv.join(" ")}\n\n` : "") + SimjectureI18n.t("ui.no-console-excerpt-was-retained-for-this-execution");
  });
  container.append(element("pre", "console-output", output));
}

function renderResearchTrace() {
  const panel = ui["research-trace"];
  const usagePanel = ui["token-breakdown"];
  const prevSwarmFeed = panel.querySelector(".study-swarm-board-feed");
  const swarmUiPrev = {
    prevDraft: panel.querySelector(".study-swarm-composer input")?.value || "",
    feedPinned: !prevSwarmFeed || (prevSwarmFeed.scrollHeight - prevSwarmFeed.scrollTop - prevSwarmFeed.clientHeight < 28),
    prevFeedScroll: prevSwarmFeed?.scrollTop || 0,
    prevWorkersScroll: panel.querySelector(".study-swarm-workers")?.scrollTop || 0,
  };
  clear(panel);
  clear(usagePanel);
  if (!state.snapshot) return;
  const snapshot = state.snapshot.snapshot;
  const engine = state.snapshot.engine || {};
  const route = document.getElementById("study-route");
  if (route) {
    const parts = [
      engine.model || (engine.name && engine.name !== "dsh" ? engine.name : null),
      engine.execution_backend,
    ].filter(Boolean);
    route.hidden = !parts.length;
    SimjectureI18n.content(route, parts.join(" · "));
  }
  const usage = engine.name === "dsh"
    ? {
        prompt_tokens: engine.token_usage?.input_tokens,
        completion_tokens: engine.token_usage?.output_tokens,
        reasoning_tokens: engine.token_usage?.reasoning_tokens,
        cached_tokens: engine.token_usage?.cached_tokens,
      }
    : (snapshot.token_usage || {});
  const usageRows = [
    [SimjectureI18n.message("ui.input"), compactNumber(usage.prompt_tokens)],
    [SimjectureI18n.message("ui.output"), compactNumber(usage.completion_tokens)],
    [SimjectureI18n.message("ui.reasoning"), SimjectureI18n.live(() => engine.usage_details?.reasoning_usage_complete === false ? SimjectureI18n.t("ui.not-fully-reported-2") : compactNumber(usage.reasoning_tokens))],
    [SimjectureI18n.message("ui.cached"), SimjectureI18n.live(() => engine.usage_details?.cache_usage_complete === false ? SimjectureI18n.t("ui.not-fully-reported-2") : compactNumber(usage.cached_tokens))],
  ];
  for (const [label, value] of usageRows) {
    const cell = element("div");
    cell.append(element("span", null, label), element("strong", null,
      engine.usage_available === false ? "—" : value));
    usagePanel.append(cell);
  }
  if (engine.provider_attention) panel.append(element("p", "warning-list", engine.provider_attention));
  if (engine.recorded_error) panel.append(element("p", "warning-list",
    SimjectureI18n.live(() => SimjectureI18n.t("ui.supervisor-stopped-early-recorded-status-remained-at-the-stop", {p0: engine.recorded_error, p1: engine.recorded_status ? SimjectureI18n.label(engine.recorded_status, engine.recorded_status.replaceAll("_", " ")) : "", p2: formatDuration(engine.stopped_with_remaining_seconds)}))));
  if (Object.keys(engine.diagnostic_errors || {}).length) {
    const diagnostics = element("section", "research-diagnostics");
    diagnostics.append(element("h3", null, SimjectureI18n.message("ui.harness-diagnostics")),
      element("p", "field-help", SimjectureI18n.message("ui.context-or-report-generation-is-degraded-scientific-receipts-and-rev")));
    for (const [component, detail] of Object.entries(engine.diagnostic_errors)) diagnostics.append(
      element("p", "warning-list", SimjectureI18n.live(() => SimjectureI18n.t("ui.occurrence", {p0: component, p1: detail.error, p2: detail.count, p3: (SimjectureI18n.getLanguage() === "en" && !(detail.count === 1) ? "s" : "")}))));
    panel.append(diagnostics);
  }
  if (engine.usage_details) {
    const details = engine.usage_details;
    panel.append(element("p", "field-help",
      SimjectureI18n.live(() => SimjectureI18n.t("ui.tracked-requests-without-usage-yet-in-provider-retry-waits", {p0: (details.request_count_complete === false ? SimjectureI18n.t("ui.per-request-counts-unavailable-from-native-cli") : SimjectureI18n.t("ui.tracked-requests", {p0: (details.requests || 0)})), p1: (details.requests_without_usage || 0), p2: formatDuration(engine.provider_wait_seconds || 0), p3: SimjectureI18n.known("ui.usage-cost-note", details.cost_note)}))));
    if (details.unreported_native_threads || details.unidentified_calls) panel.append(element("p", "warning-list",
      SimjectureI18n.live(() => SimjectureI18n.t("ui.reported-totals-are-a-minimum-native-threads-and-unidentified-calls-", {p0: (details.unreported_native_threads || 0), p1: (details.unidentified_calls || 0)}))));
    if (details.legacy_unmeasured_calls) panel.append(element("p", "field-help",
      SimjectureI18n.live(() => SimjectureI18n.t("ui.historical-calls-lacked-final-usage-receipts-before-coverage-trackin", {p0: details.legacy_unmeasured_calls}))));
    for (const [role, totals] of Object.entries(details.by_role || {})) {
      panel.append(element("p", "field-help", SimjectureI18n.live(() => SimjectureI18n.t("ui.input-cached-uncached-output-tokens", {p0: SimjectureI18n.label(role, role.replaceAll("_", " ")), p1: compactNumber(totals.input_tokens), p2: (totals.cache_usage_complete === false ? SimjectureI18n.t("status.unknown") : compactNumber(totals.cached_input_tokens)), p3: (totals.uncached_input_tokens == null ? SimjectureI18n.t("status.unknown") : compactNumber(totals.uncached_input_tokens)), p4: compactNumber(totals.output_tokens)}))));
    }
  }
  if (engine.worker_wait?.status === "waiting" && engine.status === "running") {
    const waiting = element("section", "research-waiting");
    waiting.append(element("h3", null, SimjectureI18n.message("ui.worker-awaiting-feedback")),
      element("p", null, engine.worker_wait.reason),
      window.SimjectureI18n.text(element("p", "field-help"), "monitor.workerWaitHelp"));
    panel.append(waiting);
  }
  if (engine.mode === "minimal" || engine.report_assessments?.length) {
    const reports = element("section", "report-assessments");
    reports.append(element("h3", null, SimjectureI18n.message("ui.independent-report-assessments")),
      window.SimjectureI18n.text(element("p", "field-help"), "monitor.reportReviewHelp"));
    for (const request of (engine.report_assessments || []).slice(-5)) {
      const label = request.assessment?.decision || request.status;
      reports.append(element("strong", null, SimjectureI18n.live(() => SimjectureI18n.t("ui.report-frozen-version", {p0: SimjectureI18n.label(label, label.replaceAll("_", " "))}))));
      if (request.assessment?.summary) reports.append(element("p", null, request.assessment.summary));
      for (const issue of request.assessment?.issues || []) reports.append(element("p", "warning-list", issue));
      if (request.error) reports.append(element("p", "warning-list", request.error));
      const link = element("a", null, SimjectureI18n.message("ui.open-frozen-report"));
      link.href = artifactUrl(request.report); link.target = "_blank"; link.rel = "noopener";
      reports.append(link);
    }
    if (state.allowMutations && state.snapshot.controls?.can_assess_report) {
      const button = element("button", "quiet", SimjectureI18n.message("ui.assess-current-report"));
      button.type = "button";
      button.disabled = (engine.report_assessments || []).some(r => ["queued", "running"].includes(r.status));
      button.addEventListener("click", async () => {
        button.disabled = true;
        await controlCampaign("assess-report");
        button.disabled = false;
      });
      reports.append(button);
    }
    panel.append(reports);
  }
  if (engine.instrument_requirement?.prefixes?.length) {
    const rule = engine.instrument_requirement;
    panel.append(element("p", "field-help",
      SimjectureI18n.live(() => SimjectureI18n.t("ui.instrument-family-any-of-scientific-qualification-is-reviewed-separa", {p0: rule.prefixes.join(SimjectureI18n.t("ui.or")), p1: (rule.satisfied ? SimjectureI18n.t("ui.matched-by", {p0: rule.matching_capabilities.join(", ")}) : SimjectureI18n.t("ui.no-matching-instrument-available"))}))));
  }
  if (engine.finalization?.reserve_seconds) {
    const finish = engine.finalization, section = element("section", "research-director");
    section.append(element("h3", null, SimjectureI18n.message("ui.report-finalization")),
      element("p", null, SimjectureI18n.live(() => SimjectureI18n.t("ui.report", {p0: SimjectureI18n.label(finish.phase || "research"), p1: SimjectureI18n.label(finish.report_status || "not_started", (finish.report_status || "not_started").replaceAll("_", " "))}))),
      element("p", "field-help", SimjectureI18n.live(() => SimjectureI18n.t("ui.numerical-work-ends-by-is-reserved-for-writing-and-independent-repor", {p0: new Date(finish.compute_deadline * 1000).toLocaleTimeString(), p1: formatDuration(finish.reserve_seconds)}))));
    if (finish.assessment?.summary) section.append(element("p", null, finish.assessment.summary));
    for (const issue of finish.assessment?.issues || []) section.append(element("p", "warning-list", issue));
    if (finish.error) section.append(element("p", "warning-list", finish.error));
    if (finish.report) {
      const link = element("a", null, SimjectureI18n.message("ui.open-frozen-report"));
      link.href = artifactUrl(finish.report); link.target = "_blank"; link.rel = "noopener";
      section.append(link);
    }
    panel.append(section);
  }
  if (engine.director_policy?.enabled || engine.director_decisions?.length) {
    const director = element("section", "research-director");
    director.append(element("h3", null, SimjectureI18n.message("ui.research-director-strategy-control")),
      window.SimjectureI18n.text(element("p", "field-help"), "monitor.directorHelp"));
    const route = engine.director_route || {};
    if (engine.background_review) director.append(element("p", "field-help", SimjectureI18n.message("ui.reviewing-alongside-the-worker-separate-context")));
    if (route.model) director.append(element("p", "field-help", SimjectureI18n.live(() => SimjectureI18n.t("ui.director-route", {p0: [route.backend, route.model, route.reasoning_effort].filter(Boolean).join(" · ")}))));
    if (engine.resource_limits?.max_experiment_bytes) director.append(element("p", "field-help", SimjectureI18n.live(() => SimjectureI18n.t("ui.storage-allowance-per-experiment-and-file-shared-study-allowance", {p0: formatBytes(engine.resource_limits.max_experiment_bytes), p1: formatBytes(engine.resource_limits.max_total_bytes), p2: (engine.resource_policy?.director_can_increase ? SimjectureI18n.t("ui.director-may-increase-allowances-with-a-recorded-reason") : SimjectureI18n.t("ui.storage-increases-require-operator-delegation"))}))));
    const registration = engine.registration || {};
    if (registration.limits) {
      director.append(element("p", "field-help", SimjectureI18n.live(() => SimjectureI18n.t("ui.instrument-registration-per-probe-up-to-attempt-s-compute-cutoff-and", {p0: formatDuration(registration.limits.timeout_seconds), p1: registration.limits.max_attempts, p2: (registration.policy?.director_can_tune ? SimjectureI18n.t("ui.director-may-tune-deadlines-and-retries") : SimjectureI18n.t("ui.tuning-requires-operator-delegation"))}))));
      for (const attempt of registration.recent_attempts || []) director.append(element("p", ["responded", "verified"].includes(attempt.status) ? "field-help" : "warning-list", SimjectureI18n.live(() => SimjectureI18n.t("ui.on-probe", {p0: attempt.capability, p1: attempt.machine, p2: attempt.attempt, p3: attempt.max_attempts, p4: SimjectureI18n.label(attempt.status), p5: formatDuration(attempt.elapsed_seconds), p6: (attempt.error ? ` · ${attempt.error}` : "")}))));
    }
    if (engine.director_policy?.enabled) {
      const policy = engine.director_policy;
      director.append(element("p", "field-help", SimjectureI18n.live(() => SimjectureI18n.t("ui.strategy-review-interval-healthy-experiments-with-unchanged-work-may", {p0: formatDuration(policy.interval_seconds || 300), p1: formatDuration(policy.unchanged_review_seconds || policy.interval_seconds || 300)}))));
      if (engine.director_next_review_at) director.append(element("p", "field-help", SimjectureI18n.live(() => SimjectureI18n.t("ui.unchanged-strategy-next-model-review-by-new-evidence-or-an-operation", {p0: new Date(engine.director_next_review_at * 1000).toLocaleTimeString()}))));
    }
    if (!engine.director_decisions?.length) director.append(element("p", "field-help", SimjectureI18n.message("ui.enabled-awaiting-the-first-strategy-review")));
    for (const d of engine.director_decisions || []) {
      const card = element("article", "trace-event"), copy = element("div", "trace-copy");
      copy.append(element("strong", null, SimjectureI18n.live(() => SimjectureI18n.t("ui.budget-science", {p0: (d.decision === "replan" ? SimjectureI18n.t("ui.stop-replan") : SimjectureI18n.t("ui.continue-strategy")), p1: SimjectureI18n.label(d.budget_feasibility, String(d.budget_feasibility ?? "").replaceAll("_", " ")), p2: SimjectureI18n.label(d.scientific_feasibility, String(d.scientific_feasibility ?? "").replaceAll("_", " "))}))),
        element("p", null, d.rationale), element("p", null, SimjectureI18n.live(() => SimjectureI18n.t("ui.next-action", {p0: d.next_action}))));
      if (d.wake_worker) copy.append(element("p", "field-help", SimjectureI18n.message("ui.worker-wake-up-requested-prepare-or-analyze-work-while-experiments-c")));
      if (d.worker_wait_action?.status === "parked") copy.append(element("p", "field-help", SimjectureI18n.message("ui.worker-parked-until-feedback-campaign-clock-and-experiments-continue")));
      if (d.worker_wait_action?.status === "rejected") copy.append(element("p", "warning-list", SimjectureI18n.live(() => SimjectureI18n.t("ui.worker-wait-rejected", {p0: d.worker_wait_action.error}))));
      if (d.report_assessment_action?.request) copy.append(element("p", "field-help", SimjectureI18n.live(() => SimjectureI18n.t("ui.independent-report-assessment-requested", {p0: d.report_assessment_action.request.id}))));
      if (d.report_assessment_action?.status === "rejected") copy.append(element("p", "warning-list", SimjectureI18n.live(() => SimjectureI18n.t("ui.report-assessment-rejected", {p0: d.report_assessment_action.error}))));
      if (d.storage_action?.status === "granted") {
        const grant = d.storage_action.adjustment;
        copy.append(element("p", "field-help", SimjectureI18n.live(() => SimjectureI18n.t("ui.storage-increase-granted-per-experiment-and-file-shared-study-allowa", {p0: formatBytes(grant.before.max_experiment_bytes), p1: formatBytes(grant.after.max_experiment_bytes), p2: formatBytes(grant.before.max_total_bytes), p3: formatBytes(grant.after.max_total_bytes)}))), element("p", "field-help", grant.request.reason));
      } else if (d.storage_action?.status === "rejected") copy.append(element("p", "warning-list", SimjectureI18n.live(() => SimjectureI18n.t("ui.storage-increase-rejected", {p0: d.storage_action.error}))));
      if (d.registration_action?.status === "granted") {
        const grant = d.registration_action.adjustment;
        copy.append(element("p", "field-help", SimjectureI18n.live(() => SimjectureI18n.t("ui.registration-tuning-granted-per-probe-attempt-s-worker-resumed-compu", {p0: formatDuration(grant.before.timeout_seconds), p1: formatDuration(grant.after.timeout_seconds), p2: grant.before.max_attempts, p3: grant.after.max_attempts}))), element("p", "field-help", grant.request.reason));
      } else if (d.registration_action?.status === "rejected") copy.append(element("p", "warning-list", SimjectureI18n.live(() => SimjectureI18n.t("ui.registration-tuning-rejected", {p0: d.registration_action.error}))));
      for (const action of d.control_actions || []) copy.append(element("p", "field-help", SimjectureI18n.live(() => SimjectureI18n.t("ui.stop-requested-partial-data-retained-when-available", {p0: action.experiment, p1: SimjectureI18n.label(action.status), p2: (action.cancellation_confirmed ? SimjectureI18n.t("ui.stop-confirmed") : SimjectureI18n.t("ui.awaiting-confirmation")), p3: (action.error ? SimjectureI18n.t("ui.recorded-control-error", {p0: action.error}) : "")}))));
      for (const action of d.swarm_control_actions || []) {
        const target = action.worker_id || action.swarm_id || SimjectureI18n.t("workspace.swarm.tab");
        copy.append(element("p", action.error ? "warning-list" : "field-help", SimjectureI18n.live(() =>
          SimjectureI18n.t("monitor.directorSwarmAction", {
            target,
            status: SimjectureI18n.label(action.status || "stopped", String(action.status || "stopped").replaceAll("_", " ")),
          }) + (action.error ? ` · ${action.error}` : ""))));
      }
      copy.append(element("p", "field-help", SimjectureI18n.live(() => d.acknowledgement ? SimjectureI18n.t("ui.worker-2", {p0: SimjectureI18n.label(d.acknowledgement.response, String(d.acknowledgement.response ?? "").replaceAll("_", " ")), p1: d.acknowledgement.reason}) : (d.decision === "replan" ? SimjectureI18n.t("ui.awaiting-worker-plan-or-challenge") : SimjectureI18n.t("ui.no-replan-acknowledgement-required")))));
      card.append(element("span", "event-mark", d.decision === "replan" ? "↻" : "✓"), copy);director.append(card);
    }
    panel.append(director);
  }
  if (engine.swarm?.enabled || (engine.swarm?.counts?.total || 0) > 0) {
    panel.append(renderStudySwarm(engine.swarm, swarmUiPrev));
  }
  if (engine.solver_development?.policy) {
    const development = element("section", "solver-development"), policy = engine.solver_development.policy;
    development.append(element("h3", null, SimjectureI18n.message("ui.solver-development")), element("p", "field-help",
      SimjectureI18n.live(() => policy.allowed === true ? SimjectureI18n.t("ui.experimental-solver-development-allowed-private-forks-protected-refe") : (policy.allowed === false ? SimjectureI18n.t("ui.experimental-solver-development-disabled-use-supplied-solver-impleme") : SimjectureI18n.t("ui.existing-study-source-permissions-follow-its-saved-operator-instruct")))));
    development.append(window.SimjectureI18n.text(element("p", "field-help"), "monitor.methodApprovalHelp"));
    for (const build of engine.solver_development.builds || []) {
      const card = element("article", "trace-event"), copy = element("div", "trace-copy"), change = build.development;
      copy.append(element("strong", null, build.name), element("p", "field-help", SimjectureI18n.live(() => change ? SimjectureI18n.t("ui.change-parent", {p0: SimjectureI18n.label(change.change_type, String(change.change_type ?? "").replaceAll("_", " ")), p1: (change.parent_capability || SimjectureI18n.t("ui.new-instrument"))}) : SimjectureI18n.t("ui.registered-instrument-development-provenance-not-declared"))));
      if (change) copy.append(element("p", null, change.rationale), element("p", "field-help", SimjectureI18n.live(() => SimjectureI18n.t("ui.preserved-assumptions", {p0: change.preserved_assumptions}))), element("p", "field-help", SimjectureI18n.live(() => SimjectureI18n.t("ui.validation-plan", {p0: change.validation_plan}))));
      if (!build.method_reviews?.length) copy.append(element("p", "field-help", SimjectureI18n.message("ui.qualification-pending-no-reviewed-method-for-this-build")));
      for (const review of build.method_reviews || []) copy.append(element("p", "field-help", SimjectureI18n.live(() => `${(review.scope === "instrument" ? SimjectureI18n.t("ui.instrument-readiness") : SimjectureI18n.t("ui.production-method"))} · ${(review.decision === "continue" ? SimjectureI18n.t("ui.approved-within-reviewed-scope") : (review.decision === "revise" ? SimjectureI18n.t("ui.revision-required") : SimjectureI18n.t("ui.review-pending")))} · ${review.source}`)));
      if (build.registration_path) { const link = element("a", null, SimjectureI18n.message("ui.view-registered-build-provenance")); link.href = artifactUrl(build.registration_path); link.target = "_blank"; link.rel = "noopener"; copy.append(link); }
      card.append(element("span", "event-mark", "⌘"), copy); development.append(card);
    }
    panel.append(development);
  }
  if (engine.receipt_progress?.length || engine.execution_costs?.length || engine.live_experiments?.length) {
    const coverage = element("section", "scientific-progress");
    coverage.append(element("h3", null, SimjectureI18n.message("ui.scientific-coverage-cost")),
      window.SimjectureI18n.text(element("p", "field-help"), "monitor.telemetryHelp"));
    for (const e of engine.live_experiments || []) {
      const t = e.telemetry, copy = element("div", "trace-copy"), card = element("article", "trace-event");
      copy.append(element("strong", null, SimjectureI18n.live(() => `${e.id} · ${SimjectureI18n.label(e.status)}`)));
      if (t?.available) copy.append(element("p", null, SimjectureI18n.live(() => SimjectureI18n.t("ui.target", {p0: t.quantity, p1: t.value, p2: t.unit, p3: t.target, p4: t.unit}))),
        element("p", "field-help", SimjectureI18n.live(() => SimjectureI18n.t("ui.elapsed-estimated-additional", {p0: formatDuration(t.elapsed_seconds), p1: (t.estimated_additional_seconds == null ? SimjectureI18n.t("status.unknown") : formatDuration(t.estimated_additional_seconds)), p2: t.authority}))));
      else copy.append(element("p", "field-help", SimjectureI18n.live(() => t?.error || SimjectureI18n.t("ui.awaiting-operational-timing-telemetry"))));
      if (e.cancel_requested) copy.append(element("p", "warning-list", SimjectureI18n.live(() => SimjectureI18n.t("ui.stop-requested", {p0: (e.stop_reason || SimjectureI18n.t("ui.operator-control"))}))));
      card.append(element("span", "event-mark", "◷"), copy);coverage.append(card);
    }
    for (const row of engine.receipt_progress || []) {
      const card = element("article", "trace-event");
      const copy = element("div", "trace-copy");
      copy.append(element("strong", null, SimjectureI18n.live(() => SimjectureI18n.t("ui.target", {p0: row.quantity, p1: row.value, p2: row.unit, p3: row.target, p4: row.unit}))));
      if (row.measured_wall_seconds != null) copy.append(element("p", "field-help",
        SimjectureI18n.live(() => SimjectureI18n.t("ui.measured-execution", {p0: formatDuration(row.measured_wall_seconds), p1: (row.machine || SimjectureI18n.t("status.local"))}))));
      const cost = (engine.execution_costs || []).find(c => c.id === row.experiment);
      if (cost?.end_to_end_seconds != null) copy.append(element("p", "field-help",
        SimjectureI18n.live(() => SimjectureI18n.t("ui.submission-to-result-includes-admission-transfer-and-result-collecti", {p0: formatDuration(cost.end_to_end_seconds)}))));
      if (row.integrity !== "verified") {
        copy.append(element("p", "warning-list", SimjectureI18n.live(() => SimjectureI18n.t("ui.recorded-value-integrity-failed", {p0: (row.integrity_error || SimjectureI18n.t("ui.inspect-the-receipt"))}))));
      } else {
        const parts = [row.series, row.target_reached ? SimjectureI18n.live(() => SimjectureI18n.t("ui.metric-target-reached")) : SimjectureI18n.live(() => SimjectureI18n.t("ui.metric-target-outstanding"))];
        if (row.estimated_additional_seconds != null) {
          parts.push(SimjectureI18n.live(() => SimjectureI18n.t("ui.estimated-additional-time", {p0: formatDuration(row.estimated_additional_seconds)})));
          if (row.exceeds_remaining_budget) parts.push(SimjectureI18n.live(() => SimjectureI18n.t("ui.exceeds-remaining-wall-budget")));
        }
        copy.append(element("p", row.exceeds_remaining_budget ? "warning-list" : "field-help", SimjectureI18n.live(() => parts.filter(Boolean).join(" · "))));
      }
      const link = element("a", null, SimjectureI18n.message("ui.view-recorded-metric"));
      link.href = `/api/artifact?campaign=${encodeURIComponent(state.selectedCampaign)}&path=${encodeURIComponent(`experiments/${row.experiment}/workspace/${row.output}`)}`;
      link.target = "_blank"; link.rel = "noopener";
      copy.append(link);
      card.append(element("span", "event-mark", row.target_reached ? "✓" : "◷"), copy);
      coverage.append(card);
    }
    const registered = new Set((engine.receipt_progress || []).map(row => row.experiment));
    for (const row of engine.execution_costs || []) {
      if (registered.has(row.id)) continue;
      const card = element("article", "trace-event");
      const copy = element("div", "trace-copy");
      copy.append(element("strong", null, [row.source, ...(row.args || [])].filter(Boolean).join(" ")),
        element("p", "field-help", SimjectureI18n.live(() => SimjectureI18n.t("ui.measured-execution-2", {p0: formatDuration(row.wall_seconds), p1: row.machine, p2: SimjectureI18n.label(row.status), p3: SimjectureI18n.label(row.stage || "recorded")}))));
      if (row.end_to_end_seconds != null) copy.append(element("p", "field-help",
        SimjectureI18n.live(() => SimjectureI18n.t("ui.submission-to-result-includes-admission-transfer-and-result-collecti", {p0: formatDuration(row.end_to_end_seconds)}))));
      const link = element("a", null, SimjectureI18n.message("ui.view-execution-receipt"));
      link.href = `/api/artifact?campaign=${encodeURIComponent(state.selectedCampaign)}&path=${encodeURIComponent(`experiments/${row.id}.json`)}`;
      link.target = "_blank"; link.rel = "noopener"; copy.append(link);
      card.append(element("span", "event-mark", "◷"), copy); coverage.append(card);
    }
    coverage.append(window.SimjectureI18n.text(element("p", "field-help"), "monitor.coverageHelp"));
    panel.append(coverage);
  }
  if (snapshot.warnings?.length) {
    const warnings = element("ul", "warning-list");
    snapshot.warnings.forEach((warning) => warnings.append(element("li", null, SimjectureI18n.live(() => SimjectureI18n.known("ui.no-completed-turn-usage", warning)))));
    panel.append(warnings);
  }
  const engineEvents = engine.name === "dsh"
    ? [...(engine.activity || [])].reverse().slice(0, 30)
    : [];
  for (const event of engineEvents) {
    const row = element("article", "trace-event");
    const mark = element("span", "event-mark", eventSymbol(event.kind));
    const copy = element("div", "trace-copy");
    copy.append(element("p", null, SimjectureI18n.live(() => engineEventSummary(event))));
    const metadata = () => [
      event.turn ? SimjectureI18n.t("ui.event-turn", {p0: event.turn}) : null,
      event.step ? SimjectureI18n.t("ui.event-step", {p0: event.step}) : null,
      event.tool,
      event.provider && event.model ? `${event.provider}/${event.model}` : event.model,
      SimjectureI18n.label(event.status),
    ].filter(Boolean).join(" · ");
    copy.append(element("small", null, SimjectureI18n.live(metadata)));
    row.append(mark, copy);
    panel.append(row);
  }
  const events = [...(snapshot.recent_events || [])].reverse();
  if (!events.length) {
    if (!engineEvents.length) {
      panel.append(window.SimjectureI18n.text(paragraph("panel-placeholder", ""), "monitor.noActions"));
    }
    return;
  }
  for (const event of events) {
    const row = element("article", "trace-event");
    const mark = element("span", "event-mark", eventSymbol(event.kind));
    const copy = element("div", "trace-copy");
    copy.append(markdownBlock(event.summary));
    const metadata = () => [
      event.iteration ? SimjectureI18n.t("ui.iteration-2", {p0: event.iteration}) : null,
      event.action_name || event.kind,
      event.research_role ? SimjectureI18n.t("ui.event-role", {p0: SimjectureI18n.label(event.research_role)}) : null,
      event.model,
      event.route,
      event.outcome && event.kind !== "assistant" ? SimjectureI18n.label(event.outcome, String(event.outcome).replaceAll("_", " ")) : null,
    ].filter(Boolean).join(" · ");
    copy.append(element("small", null, SimjectureI18n.live(metadata)));
    if (event.research_note) {
      const details = element("details", "review-detail");
      details.append(element("summary", null, SimjectureI18n.message("ui.review-rationale")),
        markdownBlock(event.research_note, "research-note"));
      details.open = event.outcome === "needs_revision" || event.outcome === "failed";
      copy.append(details);
    }
    row.append(mark, copy);
    panel.append(row);
  }
}

const STUDY_SWARM_ROLES = [
  "coordinator", "explorer", "analyst", "solver", "verifier",
  "falsifier", "critic", "synthesizer", "worker",
];

function studySwarmBucket(member) {
  const st = member.status || "queued";
  if (["waiting_deps", "queued", "running"].includes(st)) return "active";
  if (["succeeded", "completed"].includes(st)) return "done";
  return "failed";
}

async function studySwarmControl(payload, noticeKey = "monitor.swarmStoppedNotice", onSuccess = null) {
  if (!state.selectedCampaign || !state.allowMutations) return false;
  try {
    await api("/api/workspace/study-swarm-control", {
      method: "POST",
      body: { campaign: state.selectedCampaign, ...payload },
    });
    if (onSuccess) onSuccess();
    showToast(SimjectureI18n.message(noticeKey));
    await refreshSnapshot(true);
    return true;
  } catch (error) {
    showToast(error.message, true);
    return false;
  }
}

function renderStudySwarm(swarmData, uiPrev) {
  const section = element("section", "study-swarm");
  const swarms = swarmData.swarms || [];
  let selected = swarms.find((s) => s.id === state.swarmSelectedId)
    || swarms.find((s) => s.status === "running" || (s.counts?.active || 0) > 0)
    || swarms[0]
    || null;
  state.swarmSelectedId = selected?.id || null;

  const header = element("div", "study-swarm-header");
  const badges = element("div", "study-swarm-badges");
  const activeCount = swarmData.counts?.active || 0;
  const totalCount = swarmData.counts?.total || 0;
  badges.append(
    element("h3", null, SimjectureI18n.message("workspace.swarm.tab")),
    element("span", "study-swarm-badge", SimjectureI18n.message("monitor.swarmSummary", { active: activeCount, total: totalCount })),
  );
  const cap = swarmData.effective_max_workers;
  const capEl = element(
    "span",
    cap === 0 ? "study-swarm-badge is-paused" : "study-swarm-badge",
    cap === 0
      ? SimjectureI18n.message("monitor.swarmPausedBadge")
      : cap != null
        ? SimjectureI18n.message("monitor.swarmCapBadge", { cap })
        : SimjectureI18n.message("monitor.swarmUncappedBadge"),
  );
  badges.append(capEl);
  header.append(badges);

  const actions = element("div", "study-swarm-actions");
  if (swarms.length > 1) {
    const select = element("select", "study-swarm-select");
    SimjectureI18n.attribute(select, "aria-label", () => SimjectureI18n.t("workspace.swarm.selectSwarm"));
    for (const s of swarms) {
      select.append(option(s.id, `${s.title || s.id} (${s.counts?.succeeded || 0}/${s.counts?.total || 0})`));
    }
    if (selected) select.value = selected.id;
    select.addEventListener("change", () => {
      state.swarmSelectedId = select.value || null;
      state.swarmFilter = "all";
      state.swarmCollapsedStages.clear();
      renderResearchTrace();
    });
    actions.append(select);
  }
  const hasActive = activeCount > 0 || selected?.status === "running" || (selected?.counts?.active || 0) > 0;
  if (state.allowMutations && selected && hasActive) {
    const stopBtn = element("button", "button quiet danger study-swarm-stop", SimjectureI18n.message("workspace.swarm.stopSwarm"));
    stopBtn.type = "button";
    stopBtn.addEventListener("click", async () => {
      stopBtn.disabled = true;
      await studySwarmControl({ action: "stop_swarm", swarm_id: selected.id });
      stopBtn.disabled = false;
    });
    actions.append(stopBtn);
  }
  if (actions.childElementCount) header.append(actions);
  section.append(header);

  if (!selected) {
    section.append(element("p", "field-help study-swarm-empty", SimjectureI18n.message("monitor.swarmEmpty")));
    return section;
  }

  const subnav = element("div", "study-swarm-subnav");
  subnav.setAttribute("role", "group");
  for (const [id, key, count] of [
    ["agents", "workspace.swarm.viewAgents", (selected.members || []).length],
    ["board", "workspace.swarm.viewBoard", (selected.board || []).length],
  ]) {
    const btn = element("button", "study-swarm-subnav-btn");
    btn.type = "button";
    btn.dataset.studySwarmView = id;
    btn.setAttribute("aria-pressed", String(state.swarmView === id));
    btn.append(element("span", null, SimjectureI18n.message(key)), element("span", "study-swarm-count", String(count)));
    btn.addEventListener("click", () => {
      state.swarmView = id;
      renderResearchTrace();
    });
    subnav.append(btn);
  }
  section.append(subnav);
  section.append(
    state.swarmView === "board"
      ? renderStudySwarmBoard(selected, uiPrev)
      : renderStudySwarmAgents(selected, uiPrev),
  );
  return section;
}

function renderStudySwarmAgents(swarm, uiPrev) {
  const wrap = element("div", "study-swarm-agents");
  const members = swarm.members || [];
  const dense = members.length > 8;
  let visible = members;
  if (dense) {
    const counts = { all: members.length, active: 0, done: 0, failed: 0 };
    for (const m of members) counts[studySwarmBucket(m)] += 1;
    const filters = element("div", "study-swarm-filters");
    filters.setAttribute("role", "group");
    SimjectureI18n.attribute(filters, "aria-label", () => SimjectureI18n.t("workspace.swarm.filterGroup"));
    for (const [id, key] of [
      ["all", "workspace.swarm.filterAll"],
      ["active", "workspace.swarm.filterActive"],
      ["done", "workspace.swarm.filterDone"],
      ["failed", "workspace.swarm.filterFailed"],
    ]) {
      const btn = element("button", "study-swarm-filter", SimjectureI18n.message(key, { count: counts[id] }));
      btn.type = "button";
      btn.dataset.studySwarmFilter = id;
      btn.setAttribute("aria-pressed", String(state.swarmFilter === id));
      btn.addEventListener("click", () => {
        state.swarmFilter = id;
        renderResearchTrace();
      });
      filters.append(btn);
    }
    wrap.append(filters);
    if (state.swarmFilter !== "all") {
      visible = members.filter((m) => studySwarmBucket(m) === state.swarmFilter);
    }
  }
  const stages = new Map();
  for (const m of visible) {
    const stage = Number(m.stage || 0);
    if (!stages.has(stage)) stages.set(stage, []);
    stages.get(stage).push(m);
  }
  const list = element("div", dense ? "study-swarm-workers is-dense" : "study-swarm-workers");
  const sortedStages = [...stages.entries()].sort((a, b) => a[0] - b[0]);
  for (const [stageIndex, stageMembers] of sortedStages) {
    if (dense) {
      const group = element("details", "study-swarm-stage");
      group.dataset.stage = String(stageIndex);
      group.open = !state.swarmCollapsedStages.has(stageIndex);
      const count = stageMembers.length;
      group.append(element("summary", "study-swarm-stage-summary", SimjectureI18n.message(
        count === 1 ? "workspace.swarm.stageSummaryOne" : "workspace.swarm.stageSummary",
        {
          stage: stageIndex + 1,
          count,
        },
      )));
      group.addEventListener("toggle", () => {
        if (group.open) state.swarmCollapsedStages.delete(stageIndex);
        else state.swarmCollapsedStages.add(stageIndex);
      });
      const cards = element("div", "study-swarm-stage-cards");
      for (const m of stageMembers) cards.append(renderStudySwarmWorkerCard(m, swarm, true));
      group.append(cards);
      list.append(group);
    } else {
      const group = element("div", "study-swarm-stage");
      if (sortedStages.length > 1) {
        group.append(element("p", "study-swarm-stage-label", SimjectureI18n.message("workspace.swarm.stageLabel", { stage: stageIndex + 1 })));
      }
      const cards = element("div", "study-swarm-stage-cards");
      for (const m of stageMembers) cards.append(renderStudySwarmWorkerCard(m, swarm, false));
      group.append(cards);
      list.append(group);
    }
  }
  wrap.append(list);
  if (uiPrev?.prevWorkersScroll) {
    requestAnimationFrame(() => { list.scrollTop = uiPrev.prevWorkersScroll; });
  }
  return wrap;
}

function renderStudySwarmWorkerCard(member, swarm, compact) {
  const card = element("article", compact ? "study-swarm-worker is-compact" : "study-swarm-worker");
  card.dataset.workerId = member.id || member.name || "";
  card.dataset.status = member.status || "queued";
  const head = element("div", "study-swarm-worker-head");
  const title = element("div", "study-swarm-worker-title");
  title.append(element("strong", null, member.name || member.id || ""));
  if (member.role) {
    const roleLabel = STUDY_SWARM_ROLES.includes(member.role)
      ? SimjectureI18n.message(`workspace.swarm.role.${member.role}`)
      : SimjectureI18n.live(() => SimjectureI18n.label(member.role, String(member.role).replaceAll("_", " ")));
    title.append(element("span", "study-swarm-role", roleLabel));
  }
  if (member.elapsed_seconds != null) {
    title.append(element("span", "study-swarm-elapsed", formatDuration(member.elapsed_seconds)));
  }
  const badge = element("span", "status-badge");
  setBadge(badge, member.status || "queued", member.status || "queued");
  head.append(title, badge);
  card.append(head);
  if (member.depends_on?.length) {
    card.append(element("p", "study-swarm-meta", SimjectureI18n.message("workspace.swarm.dependsOn", { deps: member.depends_on.join(", ") })));
  }
  if (member.summary) card.append(element("p", "study-swarm-summary", member.summary));
  else if (member.error) card.append(element("p", "study-swarm-error", member.error));
  if (member.deliverables?.length) {
    const box = element("div", "study-swarm-deliverables");
    for (const d of member.deliverables) {
      const link = element("a", "study-swarm-artifact", d.name || d.path);
      link.href = artifactUrl(d.path);
      link.target = "_blank";
      link.rel = "noopener";
      box.append(link);
    }
    card.append(box);
  }
  const active = ["waiting_deps", "queued", "running"].includes(member.status) && !member.cancel_requested;
  if (state.allowMutations && active) {
    const actions = element("div", "study-swarm-worker-actions");
    const stopBtn = element("button", "button quiet danger study-swarm-stop-worker", SimjectureI18n.message("monitor.swarmStopWorker"));
    stopBtn.type = "button";
    stopBtn.addEventListener("click", async () => {
      stopBtn.disabled = true;
      await studySwarmControl({ action: "stop_worker", swarm_id: swarm.id, worker_id: member.id });
      stopBtn.disabled = false;
    });
    actions.append(stopBtn);
    card.append(actions);
  }
  return card;
}

function renderStudySwarmBoard(swarm, uiPrev) {
  const wrap = element("div", "study-swarm-board");
  const feed = element("div", "study-swarm-board-feed");
  const entries = swarm.board || [];
  if (!entries.length) {
    feed.append(element("p", "field-help", SimjectureI18n.message("workspace.swarm.boardEmpty")));
  } else {
    for (const msg of entries) {
      const row = element("div", "study-swarm-board-msg");
      row.classList.add(`kind-${msg.kind || "message"}`);
      const meta = element("div", "study-swarm-board-meta");
      meta.append(element("strong", null, msg.sender || ""));
      if (msg.recipient) {
        meta.append(element("span", null, msg.recipient === "all"
          ? SimjectureI18n.live(() => `→ ${SimjectureI18n.t("workspace.swarm.targetAll")}`)
          : `→ @${msg.recipient}`));
      }
      if (msg.kind) {
        meta.append(element("span", "study-swarm-badge", SimjectureI18n.live(() => SimjectureI18n.label(msg.kind, msg.kind))));
      }
      row.append(meta, element("p", "study-swarm-board-body", msg.content || ""));
      feed.append(row);
    }
  }
  wrap.append(feed);
  if (state.allowMutations) {
    const form = element("form", "study-swarm-composer");
    const row = element("div", "study-swarm-composer-row");
    const select = element("select");
    SimjectureI18n.attribute(select, "aria-label", () => SimjectureI18n.t("workspace.swarm.boardTarget"));
    select.append(option("all", SimjectureI18n.message("workspace.swarm.targetAll")));
    for (const m of swarm.members || []) select.append(option(m.name || m.id, `@${m.name || m.id}`));
    select.value = [...select.options].some((o) => o.value === state.swarmBoardRecipient)
      ? state.swarmBoardRecipient
      : "all";
    select.addEventListener("change", () => { state.swarmBoardRecipient = select.value; });
    const input = element("input");
    input.type = "text";
    input.maxLength = 8000;
    input.value = uiPrev?.prevDraft || "";
    SimjectureI18n.attribute(input, "placeholder", () => SimjectureI18n.t("workspace.swarm.boardPlaceholder"));
    const sendBtn = element("button", "button primary", SimjectureI18n.message("workspace.swarm.boardSend"));
    sendBtn.type = "submit";
    row.append(select, input, sendBtn);
    form.append(row);
    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      const message = input.value.trim();
      if (!message) return;
      input.value = "";
      sendBtn.disabled = true;
      input.disabled = true;
      const ok = await studySwarmControl(
        { action: "post_board", swarm_id: swarm.id, message, recipient: select.value },
        "workspace.swarm.boardPostedNotice",
        () => {
          const liveInput = ui["research-trace"]?.querySelector(".study-swarm-composer input");
          if (liveInput && liveInput.value.trim() === message) liveInput.value = "";
        },
      );
      const liveInput = ui["research-trace"]?.querySelector(".study-swarm-composer input");
      const liveBtn = ui["research-trace"]?.querySelector('.study-swarm-composer button[type="submit"]');
      if (!ok) {
        if (liveInput && !liveInput.value) liveInput.value = message;
        else if (!liveInput) input.value = message;
      }
      if (liveInput) liveInput.disabled = false;
      if (liveBtn) liveBtn.disabled = false;
      input.disabled = false;
      sendBtn.disabled = false;
    });
    wrap.append(form);
  }
  requestAnimationFrame(() => {
    feed.scrollTop = uiPrev?.feedPinned ? feed.scrollHeight : (uiPrev?.prevFeedScroll || 0);
  });
  return wrap;
}

function engineEventSummary(event) {
  if (event.kind === "job") {
    const stage = String(event.tool || "").includes("run_evidence_capability")
      ? SimjectureI18n.t("ui.evidence-capability")
      : String(event.tool || "").includes("run_workbench_capability")
        ? SimjectureI18n.t("ui.workbench-capability")
        : String(event.tool || "").includes("run_python")
          ? SimjectureI18n.t("ui.python-calculation")
          : SimjectureI18n.t("ui.scientific");
    const elapsed = event.wait_elapsed_seconds == null
      ? ""
      : SimjectureI18n.t("ui.for", {p0: formatDuration(event.wait_elapsed_seconds)});
    return SimjectureI18n.t("ui.job", {p0: stage, p1: SimjectureI18n.label(event.status), p2: elapsed});
  }
  if (event.kind === "tool") {
    const tool = (event.tool || event.call_id) || SimjectureI18n.t("ui.typed-simjecture-tool");
    const key = event.status === "running" ? "monitor.toolEventCalling" : "monitor.toolEventDone";
    return SimjectureI18n.t(key, {tool, status: SimjectureI18n.label(event.status)});
  }
  if (event.kind === "retry") {
    const delay = event.delay_ms == null ? "" : SimjectureI18n.t("ui.after", {p0: formatDuration(event.delay_ms / 1000)});
    return SimjectureI18n.t("ui.model-request-retry", {p0: event.retry || "", p1: SimjectureI18n.label(event.status), p2: delay}).replace(/\s+/g, " ");
  }
  if (event.kind === "compaction") {
    const size = event.shadowed_tokens == null ? "" : SimjectureI18n.t("ui.p0-tokens-condensed", {p0:formatInteger(event.shadowed_tokens)});
    const error = event.error ? `: ${event.error}` : "";
    return SimjectureI18n.t("ui.dsh-conversation-compaction", {p0: SimjectureI18n.label(event.status), p1: size, p2: error});
  }
  if (event.kind === "route") return SimjectureI18n.t("ui.model-route-selected", {p0: event.provider, p1: event.model});
  if (event.kind === "session") return SimjectureI18n.t("ui.durable-dsh-session", {p0: SimjectureI18n.label(event.status)});
  if (event.kind === "agent") return SimjectureI18n.t("ui.autonomous-researcher-is", {p0: SimjectureI18n.label(event.status)});
  if (event.kind === "model") return SimjectureI18n.t("ui.model-2", {p0: SimjectureI18n.label(event.status)});
  if (event.kind === "turn") return SimjectureI18n.t("ui.dsh-turn", {p0: SimjectureI18n.label(event.status)});
  return SimjectureI18n.t("monitor.genericEventSummary", {
    kind: SimjectureI18n.label(event.kind || "engine", capitalize(event.kind || "engine")),
    status: SimjectureI18n.label(event.status || "updated"),
  });
}

function renderArtifacts() {
  const panel = ui["artifacts-panel"];
  clear(panel);
  if (!state.snapshot) return;
  const artifacts = state.snapshot.artifacts || [];
  if (!artifacts.length) {
    panel.append(window.SimjectureI18n.text(paragraph("panel-placeholder", ""), "monitor.noArtifacts"));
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
      preview.append(element("span", null, artifact.preview === "text" ? "¶" : "◇"));
    }
    const copy = element("div", "artifact-copy");
    copy.append(element("strong", null, artifact.name));
    const claimed = SimjectureI18n.live(() => artifact.claimed_by?.length ? SimjectureI18n.t("ui.evidence-for", {p0: artifact.claimed_by.join(", ")}) : "");
    const meta = element("small", artifact.claimed_by?.length ? "claim-links" : null);
    SimjectureI18n.bindText(meta, () => `${artifact.size_label}${claimed}`);
    copy.append(meta);
    const link = element("a", null, SimjectureI18n.live(() => artifact.preview === "download" ? SimjectureI18n.t("ui.open-artifact") : SimjectureI18n.t("ui.preview-artifact")));
    link.href = artifactUrl(artifact.path);
    link.target = "_blank";
    link.rel = "noopener";
    copy.append(link);
    card.append(preview, copy);
    grid.append(card);
  }
  panel.append(grid);
}

function renderConclusion() {
  const panel = ui["conclusion-panel"];
  clear(panel);
  if (!state.snapshot) return;
  const report = state.snapshot.snapshot.report;
  if (!report) {
    panel.append(window.SimjectureI18n.text(paragraph("panel-placeholder", ""), "monitor.noConclusion"));
    return;
  }
  const conclusion = element("article", "conclusion");
  conclusion.append(markdownBlock(
    report.final_answer || SimjectureI18n.live(() => SimjectureI18n.t("ui.no-final-answer-was-recorded")),
    "conclusion-markdown",
  ));
  panel.append(conclusion);
}

function setTab(name) {
  state.activeTab = name;
  for (const tab of ui.tabs) tab.setAttribute("aria-selected", String(tab.dataset.tab === name));
  ui["artifacts-panel"].hidden = name !== "artifacts";
  ui["conclusion-panel"].hidden = name !== "conclusion";
}

function openNewRunDialog() {
  if (!state.allowMutations) return;
  ui["new-run-error"].hidden = true;
  ui["new-run-dialog"].showModal();
  ui["new-run-form"].elements.hypothesis.focus();
}

function closeNewRunDialog() {
  ui["new-run-dialog"].close();
}

async function launchCampaign(event) {
  event.preventDefault();
  const form = new FormData(ui["new-run-form"]);
  const payload = {
    mode: form.get("mode"),
    backend: form.get("backend"),
    model: form.get("model") || null,
    execution_backend: form.get("execution_backend") || "bubblewrap",
    capability_directory: form.get("capability_directory") || null,
    hypothesis: form.get("hypothesis"),
    instruction: form.get("instruction") || null,
    campaign_id: form.get("campaign_id") || null,
    max_wall_seconds: Number(form.get("max_wall_seconds")),
    max_command_seconds: Number(form.get("max_command_seconds")),
  };
  if (payload.mode === "minimal") payload.allow_solver_development = document.getElementById("launch-solver-development").value === "allow";
  const swarmEnabledInput = document.getElementById("launch-swarm-enabled");
  const maxSwarmInput = document.getElementById("launch-max-swarm-workers");
  if (swarmEnabledInput && !swarmEnabledInput.checked) {
    payload.swarm_enabled = false;
  } else if (maxSwarmInput && maxSwarmInput.value.trim() !== "") {
    payload.swarm_enabled = true;
    payload.max_swarm_workers = Number(maxSwarmInput.value);
  }
  ui["launch-button"].disabled = true;
  SimjectureI18n.bindText(ui["launch-button"], () => SimjectureI18n.t("ui.launching"));
  ui["new-run-error"].hidden = true;
  try {
    const result = await api("/api/campaigns", { method: "POST", body: payload });
    ui["new-run-form"].reset();
    if (maxSwarmInput) maxSwarmInput.disabled = false;
    closeNewRunDialog();
    await refreshCampaigns();
    state.selectedCampaign = result.campaign;
    state.selectedClaim = null;
    state.selectedStage = null;
    state.selectedExecution = null;
    state.expandedDetails.clear();
    state.executionConsoleCache.clear();
    state.executionLoads.clear();
    state.swarmSelectedId = null;
    state.swarmView = "agents";
    state.swarmFilter = "all";
    state.swarmCollapsedStages?.clear();
    state.swarmBoardRecipient = "all";
    loadGraphPositions();
    resetRenderSignatures();
    renderCampaignPicker();
    await refreshSnapshot(true);
    showToast(SimjectureI18n.live(() => SimjectureI18n.t("ui.launched", {p0: result.campaign_id})));
  } catch (error) {
    SimjectureI18n.content(ui["new-run-error"], error.message);
    ui["new-run-error"].hidden = false;
  } finally {
    ui["launch-button"].disabled = false;
    SimjectureI18n.bindText(ui["launch-button"], () => SimjectureI18n.t("ui.launch-campaign"));
  }
}

async function controlCampaign(action) {
  if (!state.selectedCampaign || !state.allowMutations) return;
  if (action === "cancel") {
    const confirmed = window.confirm(
      SimjectureI18n.t("ui.stop-the-verified-campaign-process-partial-workspace-files-remain-no"),
    );
    if (!confirmed) return;
  }
  const buttons = [ui["pause-button"], ui["resume-button"], ui["cancel-button"]];
  buttons.forEach((button) => { button.disabled = true; });
  try {
    const result = await api(
      `/api/campaigns/${encodeURIComponent(state.selectedCampaign)}/control/${action}`,
      { method: "POST", body: {} },
    );
    showToast(SimjectureI18n.live(() => action === "assess-report" && result.request
      ? SimjectureI18n.t("ui.report-assessment-response", {p0: SimjectureI18n.label(result.request.status)})
      : action === "pause"
        ? SimjectureI18n.t("ui.study-paused-toast")
        : action === "cancel"
          ? SimjectureI18n.t("ui.study-stopping-toast")
          : SimjectureI18n.known("ui.campaign-resumed-response", result.message)));
    await refreshSnapshot(true);
  } catch (error) {
    showToast(error.message, true);
    if (state.snapshot) renderControls(state.snapshot.controls);
  }
}

function graphZoomAnchor(clientX, clientY) {
  const graph = ui["claim-graph"];
  const matrix = graph.getScreenCTM();
  if (!matrix) return null;
  const point = graph.createSVGPoint();
  point.x = clientX;
  point.y = clientY;
  return point.matrixTransform(matrix.inverse());
}

function zoomGraphAt(nextZoom, clientX, clientY) {
  if (!state.currentGraphLayout) return;
  const viewport = ui["graph-viewport"];
  const graph = ui["claim-graph"];
  const anchor = graphZoomAnchor(clientX, clientY);
  const bounded = Math.min(3, Math.max(0.01, nextZoom));
  if (Math.abs(bounded - state.graphZoom) < 0.0001) return;
  state.graphZoom = bounded;
  applyGraphZoom();
  if (!anchor) return;
  const matrix = graph.getScreenCTM();
  if (!matrix) return;
  const anchorPoint = graph.createSVGPoint();
  anchorPoint.x = anchor.x;
  anchorPoint.y = anchor.y;
  const projected = anchorPoint.matrixTransform(matrix);
  viewport.scrollLeft += projected.x - clientX;
  viewport.scrollTop += projected.y - clientY;
}

function applyGraphZoom() {
  if (!state.currentGraphLayout) return;
  const graph = ui["claim-graph"];
  graph.setAttribute("width", String(state.currentGraphLayout.width * state.graphZoom));
  graph.setAttribute("height", String(state.currentGraphLayout.height * state.graphZoom));
}

function changeZoom(delta) {
  const bounds = ui["graph-viewport"].getBoundingClientRect();
  zoomGraphAt(
    state.graphZoom + delta,
    bounds.left + bounds.width / 2,
    bounds.top + bounds.height / 2,
  );
}

function handleGraphWheel(event) {
  if (!state.currentGraphLayout) return;
  event.preventDefault();
  const unit = event.deltaMode === WheelEvent.DOM_DELTA_LINE
    ? 16
    : event.deltaMode === WheelEvent.DOM_DELTA_PAGE
      ? ui["graph-viewport"].clientHeight
      : 1;
  const factor = Math.exp(-event.deltaY * unit * 0.0015);
  zoomGraphAt(state.graphZoom * factor, event.clientX, event.clientY);
}

function bindGraphCanvasPan() {
  const viewport = ui["graph-viewport"];
  viewport.addEventListener("pointerdown", (event) => {
    if (event.button !== 0 || event.target.closest?.(".graph-node")) return;
    state.graphPan = {
      pointerId: event.pointerId,
      clientX: event.clientX,
      clientY: event.clientY,
      scrollLeft: viewport.scrollLeft,
      scrollTop: viewport.scrollTop,
    };
    viewport.classList.add("panning");
    viewport.setPointerCapture(event.pointerId);
    event.preventDefault();
  });
  viewport.addEventListener("pointermove", (event) => {
    const pan = state.graphPan;
    if (!pan || pan.pointerId !== event.pointerId) return;
    viewport.scrollLeft = pan.scrollLeft - (event.clientX - pan.clientX);
    viewport.scrollTop = pan.scrollTop - (event.clientY - pan.clientY);
    event.preventDefault();
  });
  const finish = (event) => {
    if (!state.graphPan || state.graphPan.pointerId !== event.pointerId) return;
    if (viewport.hasPointerCapture(event.pointerId)) viewport.releasePointerCapture(event.pointerId);
    state.graphPan = null;
    viewport.classList.remove("panning");
  };
  viewport.addEventListener("pointerup", finish);
  viewport.addEventListener("pointercancel", finish);
}

function fitZoomForLayout(layout) {
  return Math.max(0.01, Math.min(3, rawFitScale(layout)));
}

function fitGraph() {
  if (!state.snapshot) return;
  renderGraph(false);
}

function showEmptyState() {
  ui.dashboard.hidden = true;
  ui["empty-state"].hidden = false;
  renderControls({ can_pause: false, can_resume: false, can_cancel: false });
}

function artifactUrl(path) {
  const query = new URLSearchParams({ campaign: state.selectedCampaign, path });
  return `/api/artifact?${query.toString()}`;
}

async function api(path, options = {}) {
  const headers = { Accept: "application/json" };
  const fetchOptions = { method: options.method || "GET", headers, cache: "no-store" };
  if (options.body !== undefined) {
    headers["Content-Type"] = "application/json";
    headers["X-Simjecture-Token"] = state.controlToken || "";
    fetchOptions.body = JSON.stringify(options.body);
  }
  const response = await fetch(path, fetchOptions);
  let payload;
  try {
    payload = await response.json();
  } catch (_) {
    throw new Error(SimjectureI18n.t("ui.the-local-server-returned-http", {p0: response.status}));
  }
  if (!response.ok) throw new Error(payload.error || SimjectureI18n.t("ui.request-failed-with-http", {p0: response.status}));
  return payload;
}

function setSync(kind, label) {
  const target = ui["sync-state"];
  target.classList.remove("online", "offline");
  if (kind === "online" || kind === "offline") target.classList.add(kind);
  SimjectureI18n.content(target.querySelector("span"), label);
}

function showToast(message, error = false) {
  window.clearTimeout(state.toastTimer);
  SimjectureI18n.content(ui.toast, message);
  ui.toast.classList.toggle("error", error);
  ui.toast.hidden = false;
  state.toastTimer = window.setTimeout(() => { ui.toast.hidden = true; }, 4200);
}

function setBadge(target, status, label) {
  target.dataset.status = status || "unknown";
  SimjectureI18n.bindText(target, () => SimjectureI18n.label(label || status || "—", String(label || status || "—").replaceAll("_", " ")));
}

function inspectorSection(title, copy = null) {
  const section = element("section", "inspector-section");
  section.append(element("h3", null, title));
  if (copy) section.append(markdownBlock(copy));
  return section;
}

function eventSymbol(kind) {
  return { assistant: "A", adjudication: "J", tool: "✓", tool_heartbeat: "·", control: "!" }[kind] || "◇";
}

function wrapText(value, width, maxLines) {
  const words = String(value).trim().split(/\s+/).filter(Boolean);
  const lines = [];
  let current = "";
  let index = 0;
  let truncated = false;
  while (index < words.length && lines.length < maxLines) {
    const word = words[index];
    if (word.length > width) {
      if (current) {
        lines.push(current);
        current = "";
        continue;
      }
      lines.push(truncateText(word, width));
      index += 1;
      truncated = true;
      continue;
    }
    const candidate = current ? `${current} ${word}` : word;
    if (candidate.length <= width) {
      current = candidate;
      index += 1;
    } else {
      lines.push(current);
      current = "";
    }
  }
  if (current && lines.length < maxLines) lines.push(current);
  if (index < words.length) truncated = true;
  if (truncated && lines.length) {
    lines[lines.length - 1] = truncateText(
      `${lines[lines.length - 1].replace(/[.…]+$/, "")}…`,
      width,
    );
  }
  return lines;
}

function truncateText(value, width) {
  const copy = String(value).replace(/\s+/g, " ").trim();
  if (copy.length <= width) return copy;
  if (width <= 1) return "…";
  return `${copy.slice(0, width - 1).trimEnd()}…`;
}

function appendSvgText(parent, copy, x, y, className, anchor = "start") {
  const text = svg("text", {
    class: className,
    x: String(x),
    y: String(y),
    "text-anchor": anchor,
  });
  SimjectureI18n.content(text, copy);
  parent.append(text);
}

function svg(tag, attributes = {}) {
  const node = document.createElementNS(SVG_NS, tag);
  for (const [key, value] of Object.entries(attributes)) ["aria-label","title"].includes(key) ? SimjectureI18n.attribute(node,key,() => value) : node.setAttribute(key, value);
  return node;
}

function element(tag, className = null, text = null) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== null && text !== undefined) SimjectureI18n.content(node, text);
  return node;
}

function paragraph(className, text) {
  return element("p", className, text);
}

function renderMarkdown(target, copy, options = {}) {
  return SimjectureI18n.render(target, copy, value => {
    if (window.SimjectureMarkdown) window.SimjectureMarkdown.render(target, value, options);
    else target.textContent = value;
  });
}

function markdownBlock(copy, className = null, options = {}) {
  return renderMarkdown(element("div", className), copy, options);
}

function markdownPlainText(copy) {
  return window.SimjectureMarkdown
    ? window.SimjectureMarkdown.plainText(copy)
    : String(copy ?? "");
}

function scientificPreviewText(copy) {
  const prepared = window.SimjectureMarkdown
    ? window.SimjectureMarkdown.prepare(copy, { autoMath: true })
    : String(copy ?? "");
  return markdownPlainText(prepared)
    .replace(/\\sqrt\{([^{}]+)\}/g, "√($1)")
    .replace(/\\mathrm\{([^{}]+)\}/g, "$1")
    .replace(/\\theta/g, "θ")
    .replace(/\\alpha/g, "α")
    .replace(/\\beta/g, "β")
    .replace(/\\gamma/g, "γ")
    .replace(/\\delta/g, "δ")
    .replace(/\\lambda/g, "λ")
    .replace(/\\mu/g, "μ")
    .replace(/\\Omega/g, "Ω")
    .replace(/\\omega/g, "ω")
    .replace(/\\pi/g, "π")
    .replace(/\\le\s*/g, "≤ ")
    .replace(/\\ge\s*/g, "≥ ")
    .replace(/\$/g, "")
    .replace(/\s+/g, " ")
    .trim();
}

function option(value, label) {
  const node = element("option", null, label);
  node.value = value;
  return node;
}

function clear(node) {
  node.replaceChildren();
}

function countBy(items, key) {
  const result = {};
  for (const item of items) {
    const value = key(item);
    result[value] = (result[value] || 0) + 1;
  }
  return result;
}

function signature(value) {
  return JSON.stringify(value);
}

function capitalize(value) {
  const text = String(value || "");
  return text ? `${text[0].toUpperCase()}${text.slice(1)}` : text;
}

function formatInteger(value) {
  return new Intl.NumberFormat().format(value || 0);
}

function compactNumber(value) {
  return new Intl.NumberFormat(undefined, { notation: "compact", maximumFractionDigits: 1 }).format(value || 0);
}

function formatDuration(seconds) {
  const value = Math.max(0, Number(seconds) || 0);
  if (value < 60) return `${Math.round(value)} s`;
  if (value < 3600) return `${Math.floor(value / 60)}m ${Math.round(value % 60)}s`;
  return `${Math.floor(value / 3600)}h ${Math.floor((value % 3600) / 60)}m`;
}

function formatBytes(bytes) {
  let value = Math.max(0, Number(bytes) || 0);
  const units = ["B", "KB", "MB", "GB", "TB"];
  let unit = 0;
  while (value >= 1024 && unit < units.length - 1) {
    value /= 1024;
    unit += 1;
  }
  const digits = value >= 10 || unit === 0 ? 0 : 1;
  return `${value.toFixed(digits)} ${units[unit]}`;
}

function debounce(callback, delay) {
  let timer;
  return (...args) => {
    window.clearTimeout(timer);
    timer = window.setTimeout(() => callback(...args), delay);
  };
}


// Minimal is the sole workflow; backends select the agent connection.
function updateLaunchRoute() {
  const backend = document.getElementById("launch-backend");
  const model = document.getElementById("launch-model");
  model.required = backend.value !== "codex-glm";
  SimjectureI18n.attribute(model, "placeholder", () => backend.value === "codex-glm" ? SimjectureI18n.t("ui.model-default", {p0: "glm-5.3"}) : SimjectureI18n.t("ui.enter-the-backend-model-id"));
}
document.getElementById("launch-backend").addEventListener("change", updateLaunchRoute);
updateLaunchRoute();
