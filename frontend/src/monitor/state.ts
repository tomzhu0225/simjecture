import type { StudyBudgetControl, SwarmWorker } from "../../types/api-workspace.d.ts";
import { apiRequest } from "../shared/api.ts";
import { toast } from "../shared/dom.ts";
import {
  compactNumber as sharedCompactNumber,
  formatBytes as sharedFormatBytes,
  formatDuration as sharedFormatDuration,
  formatNumber,
} from "../shared/format.ts";

export const SVG_NS = "http://www.w3.org/2000/svg";

export interface CampaignCard {
  id: string;
  campaign_id?: string;
  display_name?: string;
  execution_status?: string;
  hypothesis?: string;
  path?: string;
  [key: string]: unknown;
}

export interface BootstrapBackendOption {
  id: string;
  label?: string;
}

export interface MonitorBootstrap {
  schema_version?: string;
  product?: string;
  allow_mutations?: boolean;
  control_token?: string | null;
  default_engine?: string;
  default_mode?: string;
  default_backend?: string;
  default_model?: string;
  default_execution_backend?: string;
  default_capabilities?: string;
  backends?: Array<string | BootstrapBackendOption>;
  modes?: string[];
  selected_campaign?: string | null;
  campaigns?: CampaignCard[];
}

export interface MonitorClaimNode {
  id: string;
  kind?: string;
  status?: string;
  statement?: string;
  parent_id?: string | null;
  owner_id?: string | null;
  relation?: string | null;
  evidence_count?: number;
  sufficient_evidence_count?: number;
  contract_count?: number;
  node_type?: string;
  stage?: string;
  scientific_claim_id?: string;
  scientific_target_statement?: string;
  claim_ids?: string[];
  binding_count?: number;
  guided_available?: boolean;
  [key: string]: unknown;
}

export interface MonitorClaimEdge {
  source: string;
  target: string;
  relation?: string;
  derived?: boolean;
  workflow_direction?: boolean;
}

export interface MonitorEvidenceContract {
  version?: number;
  observable?: string;
  expected_outcomes?: string;
  decision_rule?: string;
  required_observation?: string;
  uncertainty_criterion?: string;
  inconclusive_conditions?: string;
}

export interface MonitorEvidenceRecord {
  artifact_path?: string;
  path?: string;
  observation_sufficient?: boolean;
  note?: string;
  observation_note?: string;
}

export interface MonitorClaimDetail {
  id: string;
  kind?: string;
  status?: string;
  statement?: string;
  relation?: string | null;
  parent_id?: string | null;
  created_iteration?: number | null;
  updated_iteration?: number | null;
  rationale?: string | null;
  closed_reason?: string | null;
  evidence_contracts?: MonitorEvidenceContract[];
  evidence?: MonitorEvidenceRecord[];
}

export interface MonitorCommissioningStage {
  id: string;
  node_type?: string;
  stage?: string;
  status?: string;
  scientific_claim_id: string;
  claim_ids: string[];
  binding_count: number;
  guided_available?: boolean;
}

export interface MonitorCommissioningGuided {
  available?: boolean;
  name?: string;
  description?: string;
  capability?: string;
  program_path?: string;
  protocol_path?: string;
  policy?: string;
  operator_validation?: string;
  limitations?: string[];
}

export interface MonitorCommissioning {
  stages?: MonitorCommissioningStage[];
  guided?: MonitorCommissioningGuided;
}

export interface MonitorExecutionItem {
  id: string;
  label?: string;
  status: string;
  iteration: number;
  stage?: string;
  active_claim_id?: string;
  machine?: string;
  transport_status?: string;
  description?: string;
  action_name?: string;
  elapsed_wall_seconds?: number | null;
  stdout_bytes?: number | null;
  stderr_bytes?: number | null;
  workspace_bytes?: number | null;
  model?: string;
  route?: string;
  returncode?: number | null;
  timed_out?: boolean;
  remote_job?: string;
  assigned_gpu_ids?: string[];
  argv?: string[];
  console_available?: boolean;
  console_excerpt?: string | null;
}

export interface MonitorExecutionsProjection {
  items?: MonitorExecutionItem[];
  total?: number;
  visible?: number;
  truncated?: boolean;
  active_id?: string | null;
  status_counts?: Record<string, number>;
}

export interface MonitorSwarmBoardEntry {
  seq?: number;
  id?: string;
  sender?: string;
  recipient?: string;
  kind?: string;
  content?: string;
  text?: string;
}

export interface MonitorSwarmWorker extends SwarmWorker {
  elapsed_seconds?: number | null;
  summary?: string | null;
  error?: string | null;
  deliverables?: Array<{ name?: string; path: string }>;
}

export interface MonitorSwarmRecord {
  id: string;
  title?: string;
  status?: string;
  counts?: { active?: number; total?: number; succeeded?: number; [key: string]: number | undefined };
  members?: MonitorSwarmWorker[];
  board?: MonitorSwarmBoardEntry[];
}

export interface MonitorSwarmData {
  enabled?: boolean;
  counts?: { active?: number; total?: number; [key: string]: number | undefined };
  effective_max_workers?: number | null;
  swarms?: MonitorSwarmRecord[];
  [key: string]: unknown;
}

export interface MonitorEngineEvent {
  kind?: string;
  status?: string;
  turn?: number;
  step?: number;
  tool?: string;
  call_id?: string;
  provider?: string;
  model?: string;
  wait_elapsed_seconds?: number | null;
  retry?: number | string;
  delay_ms?: number | null;
  shadowed_tokens?: number | null;
  error?: string;
}

export interface MonitorTraceEvent {
  kind?: string;
  summary?: string;
  iteration?: number;
  action_name?: string;
  research_role?: string;
  model?: string;
  route?: string;
  outcome?: string;
  research_note?: string;
}

export interface MonitorControls {
  can_pause?: boolean;
  can_resume?: boolean;
  can_cancel?: boolean;
  can_assess_report?: boolean;
}

export interface MonitorArtifact {
  name: string;
  path: string;
  preview?: string;
  size_label?: string;
  claimed_by?: string[];
}

export interface MonitorSnapshotInner {
  execution_status?: string;
  phase?: string;
  identity?: {
    campaign_id?: string;
    hypothesis?: string;
    campaign_instruction?: string;
  };
  loop_state?: {
    stage?: string;
    role?: string;
    cycle?: number;
    status?: string;
    active_claim_id?: string;
    detail?: string;
  };
  configured_wall_seconds?: number | null;
  elapsed_wall_seconds?: number | null;
  current_action?: {
    pending?: boolean;
    wait_elapsed_seconds?: number | null;
    durable_job_id?: string | null;
    iteration?: number;
    description?: string;
  } | null;
  process_live?: boolean;
  iterations?: number;
  token_usage?: {
    total_tokens?: number;
    prompt_tokens?: number;
    completion_tokens?: number;
    reasoning_tokens?: number;
    cached_tokens?: number;
  };
  last_model?: string;
  latest_heartbeat?: { age_seconds?: number | null } | null;
  recent_events?: MonitorTraceEvent[];
  warnings?: string[];
  report?: { final_answer?: string } | null;
}

export interface MonitorSnapshotPayload {
  schema_version?: string;
  campaign?: string;
  display_name?: string;
  revision?: string | number;
  workspace_context?: { project_id: string; project_name?: string; workspace?: string | null } | null;
  snapshot: MonitorSnapshotInner;
  claim_graph?: { nodes?: MonitorClaimNode[]; edges?: MonitorClaimEdge[] };
  claim_details?: Record<string, MonitorClaimDetail>;
  commissioning?: MonitorCommissioning;
  engine?: Record<string, unknown> & {
    name?: string;
    mode?: string;
    status?: string;
    model?: string;
    execution_backend?: string;
    current_activity?: string;
    remaining_seconds?: number | null;
    elapsed_seconds?: number | null;
    usage_available?: boolean;
    budget_control?: StudyBudgetControl;
    activity?: MonitorEngineEvent[];
    swarm?: MonitorSwarmData;
  };
  executions?: MonitorExecutionsProjection;
  artifacts?: MonitorArtifact[];
  controls?: MonitorControls;
  formatted?: { elapsed?: string; workspace?: string; heartbeat_age?: string };
}

export interface GraphPoint {
  x: number;
  y: number;
  width: number;
  height: number;
}

export interface GraphLayout {
  positions: Map<string, GraphPoint>;
  width: number;
  height: number;
  direction: string;
  engine: string;
}

export interface GraphPanState {
  pointerId: number;
  clientX: number;
  clientY: number;
  scrollLeft: number;
  scrollTop: number;
}

export interface BootstrapDefaults {
  backend: string;
  model: string;
  execution_backend: string;
  capabilities: string;
  backends: BootstrapBackendOption[];
}

export interface MonitorState {
  campaigns: CampaignCard[];
  selectedCampaign: string | null;
  selectedClaim: string | null;
  selectedStage: string | null;
  selectedExecution: string | null;
  snapshot: MonitorSnapshotPayload | null;
  controlToken: string | null;
  allowMutations: boolean;
  activeTab: string;
  showAllClaims: boolean;
  graphZoom: number;
  graphHasFitted: boolean;
  graphDragging: boolean;
  graphPendingRender: boolean;
  graphPositions: Map<string, { x: number; y: number }>;
  currentGraphLayout: GraphLayout | null;
  graphPan: GraphPanState | null;
  graphSignature: string | null;
  inspectorSignature: string | null;
  executionSignature: string | null;
  traceSignature: string | null;
  artifactSignature: string | null;
  conclusionSignature: string | null;
  headerSignature: string | null;
  loopSignature: string | null;
  metricsSignature: string | null;
  controlsSignature: string | null;
  snapshotRevision: string | number | null;
  snapshotError: string | null;
  bootstrapped: boolean;
  bootstrapDefaults: BootstrapDefaults;
  expandedDetails: Set<string>;
  executionConsoleCache: Map<string, string | null>;
  executionConsoleErrors: Map<string, string>;
  executionLoads: Set<string>;
  pollInFlight: boolean;
  snapshotRequest: number;
  pollCount: number;
  toastTimer: ReturnType<typeof setTimeout> | null;
  swarmSelectedId: string | null;
  swarmView: "agents" | "board";
  swarmFilter: "all" | "active" | "done" | "failed";
  swarmCollapsedStages: Set<number>;
  swarmBoardRecipient: string;
  swarmBoardPosting: boolean;
  swarmStopInFlight: Set<string>;
  assessReportInFlight: boolean;
  launchSubmitting: boolean;
  controlInFlight: string | null;
}

function createInitialState(): MonitorState {
  return {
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
    graphHasFitted: false,
    graphDragging: false,
    graphPendingRender: false,
    graphPositions: new Map(),
    currentGraphLayout: null,
    graphPan: null,
    graphSignature: null,
    inspectorSignature: null,
    executionSignature: null,
    traceSignature: null,
    artifactSignature: null,
    conclusionSignature: null,
    headerSignature: null,
    loopSignature: null,
    metricsSignature: null,
    controlsSignature: null,
    snapshotRevision: null,
    snapshotError: null,
    bootstrapped: false,
    bootstrapDefaults: {
      backend: "codex-glm",
      model: "",
      execution_backend: "bubblewrap",
      capabilities: "",
      backends: [],
    },
    expandedDetails: new Set(),
    executionConsoleCache: new Map(),
    executionConsoleErrors: new Map(),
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
    swarmBoardPosting: false,
    swarmStopInFlight: new Set(),
    assessReportInFlight: false,
    launchSubmitting: false,
    controlInFlight: null,
  };
}

export const state: MonitorState = createInitialState();

export interface MonitorUi {
  [id: string]: HTMLElement | null;
}

export const ui: MonitorUi = {};
export let uiTabs: HTMLButtonElement[] = [];

export interface MonitorTestOverrides {
  state?: MonitorState;
  ui?: MonitorUi;
  api?: <T = Record<string, unknown>>(path: string, options?: MonitorApiOptions) => Promise<T>;
  renderSnapshot?: (force: boolean) => void;
  setSync?: (kind: string, label: unknown) => void;
  showToast?: (message: unknown, error?: boolean) => void;
  loadGraphPositions?: () => void;
  resetRenderSignatures?: () => void;
  refreshSnapshot?: (force: boolean, signal?: AbortSignal) => Promise<void>;
  location?: Location;
  history?: History;
  document?: Document;
  window?: Window & typeof globalThis;
}

export const testOverrides: MonitorTestOverrides = {};

export function activeState(): MonitorState {
  return testOverrides.state ?? state;
}

export function activeUi(): MonitorUi {
  return testOverrides.ui ?? ui;
}

export function activeDocument(): Document {
  return testOverrides.document ?? globalThis.document;
}

export function activeWindow(): Window & typeof globalThis {
  return testOverrides.window ?? (globalThis.window ?? (globalThis as unknown as Window & typeof globalThis));
}

export function activeLocation(): Location {
  return testOverrides.location ?? globalThis.location;
}

export function activeHistory(): History {
  return testOverrides.history ?? globalThis.history;
}

export function getEl<T extends HTMLElement = HTMLElement>(id: string): T | null {
  const map = activeUi();
  if (Object.prototype.hasOwnProperty.call(map, id) && map[id]) {
    return map[id] as T;
  }
  const doc = activeDocument();
  return (doc?.getElementById?.(id) as T | null) ?? null;
}

export function bindElements(): void {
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
    "continue-study-link",
    "conversation-return",
    "current-action",
    "dashboard",
    "empty-new-run",
    "empty-state",
    "execution-console",
    "execution-list",
    "execution-summary",
    "graph-placeholder",
    "graph-viewport",
    "guidance-details",
    "claim-graph",
    "inspector-kind",
    "launch-backend",
    "launch-button",
    "launch-execution-backend",
    "launch-max-swarm-workers",
    "launch-model",
    "launch-solver-development",
    "launch-swarm-enabled",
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
    "steer-study-link",
    "study-budget",
    "study-navigation",
    "study-route",
    "sync-state",
    "theme-button",
    "toast",
    "token-breakdown",
    "claim-kind-toggle",
    "zoom-fit",
    "zoom-in",
    "zoom-out",
  ];
  const doc = activeDocument();
  for (const id of ids) ui[id] = doc.getElementById(id);
  uiTabs = Array.from(doc.querySelectorAll<HTMLButtonElement>("[role='tab'][data-tab]"));
}

export function resetRenderSignatures(): void {
  const st = activeState();
  st.graphSignature = null;
  st.inspectorSignature = null;
  st.executionSignature = null;
  st.traceSignature = null;
  st.artifactSignature = null;
  st.conclusionSignature = null;
  st.headerSignature = null;
  st.loopSignature = null;
  st.metricsSignature = null;
  st.controlsSignature = null;
  st.snapshotRevision = null;
}

export interface MonitorApiOptions {
  method?: string;
  body?: unknown;
  signal?: AbortSignal;
}

// i18n-technical-start: monitor API wrapper, URL builders, DOM and formatting helpers
export async function monitorApi<T = Record<string, unknown>>(
  path: string,
  options: MonitorApiOptions = {},
): Promise<T> {
  if (testOverrides.api) {
    return testOverrides.api<T>(path, options);
  }
  const st = activeState();
  const payload =
    options.body !== undefined
      ? options.body
      : options.method && options.method.toUpperCase() === "POST"
        ? {}
        : undefined;
  return apiRequest<T>(path, payload, {
    skipWorkspacePrefix: true,
    token: st.controlToken || undefined,
    signal: options.signal,
  });
}

export function artifactUrl(path: string): string {
  const query = new URLSearchParams({ campaign: activeState().selectedCampaign || "", path });
  return `/api/artifact?${query.toString()}`;
}

export function setSync(kind: string, label: unknown): void {
  if (testOverrides.setSync) {
    testOverrides.setSync(kind, label);
    return;
  }
  const target = getEl("sync-state");
  if (!target) return;
  target.classList.remove("online", "offline");
  if (kind === "online" || kind === "offline") target.classList.add(kind);
  const span = target.querySelector("span");
  if (span) SimjectureI18n.content(span, label);
}

export function showToast(message: unknown, error = false): void {
  if (testOverrides.showToast) {
    testOverrides.showToast(message, error);
    return;
  }
  const target = getEl("toast");
  if (target) {
    target.setAttribute("role", error ? "alert" : "status");
  }
  toast(message, error);
}

export function setBadge(target: HTMLElement | null, status?: string | null, label?: string | null): void {
  if (!target) return;
  target.dataset.status = status || "unknown";
  SimjectureI18n.bindText(target, () =>
    SimjectureI18n.label(
      label || status || "\u2014",
      String(label || status || "\u2014").replaceAll("_", " "),
    ),
  );
}

export function svg<K extends keyof SVGElementTagNameMap>(
  tag: K,
  attributes: Record<string, unknown> = {},
): SVGElementTagNameMap[K] {
  const node = activeDocument().createElementNS(SVG_NS, tag);
  for (const [key, value] of Object.entries(attributes)) {
    if (key === "aria-label" || key === "title") {
      SimjectureI18n.attribute(node, key, () => value);
    } else if (value !== undefined && value !== null) {
      node.setAttribute(key, String(value));
    }
  }
  return node;
}

export function appendSvgText(
  parent: SVGElement,
  copy: unknown,
  x: number,
  y: number,
  className: string,
  anchor = "start",
): SVGTextElement {
  const text = svg("text", {
    class: className,
    x: String(x),
    y: String(y),
    "text-anchor": anchor,
  });
  SimjectureI18n.content(text, copy);
  parent.append(text);
  return text;
}

export function element<K extends keyof HTMLElementTagNameMap>(
  tag: K,
  className: string | null = null,
  text: unknown = null,
): HTMLElementTagNameMap[K] {
  const node = activeDocument().createElement(tag);
  if (className) node.className = className;
  if (text !== null && text !== undefined) SimjectureI18n.content(node, text);
  return node;
}

export function paragraph(className: string | null, text: unknown): HTMLParagraphElement {
  return element("p", className, text);
}

export function option(value: string, label: unknown): HTMLOptionElement {
  const node = element("option", null, label);
  node.value = value;
  return node;
}

export function clear(node: Element | null): void {
  node?.replaceChildren();
}

export function renderMarkdown(
  target: HTMLElement,
  copy: unknown,
  options: { autoMath?: boolean; inline?: boolean } = {},
): Element {
  return SimjectureI18n.render(target, copy, (value) => {
    const md = activeWindow().SimjectureMarkdown;
    if (md) md.render(target, value, options);
    else target.textContent = value;
  });
}

export function markdownBlock(
  copy: unknown,
  className: string | null = null,
  options: { autoMath?: boolean; inline?: boolean } = {},
): HTMLDivElement {
  const node = element("div", className);
  renderMarkdown(node, copy, options);
  return node;
}

export function markdownPlainText(copy: unknown): string {
  const md = activeWindow().SimjectureMarkdown;
  return md ? md.plainText(copy) : String(copy ?? "");
}

export function scientificPreviewText(copy: unknown): string {
  const md = activeWindow().SimjectureMarkdown;
  const prepared = md ? md.prepare(copy, { autoMath: true }) : String(copy ?? "");
  return markdownPlainText(prepared)
    .replace(/\\sqrt\{([^{}]+)\}/g, "\u221a($1)")
    .replace(/\\mathrm\{([^{}]+)\}/g, "$1")
    .replace(/\\theta/g, "\u03b8")
    .replace(/\\alpha/g, "\u03b1")
    .replace(/\\beta/g, "\u03b2")
    .replace(/\\gamma/g, "\u03b3")
    .replace(/\\delta/g, "\u03b4")
    .replace(/\\lambda/g, "\u03bb")
    .replace(/\\mu/g, "\u03bc")
    .replace(/\\Omega/g, "\u03a9")
    .replace(/\\omega/g, "\u03c9")
    .replace(/\\pi/g, "\u03c0")
    .replace(/\\le\s*/g, "\u2264 ")
    .replace(/\\ge\s*/g, "\u2265 ")
    .replace(/\$/g, "")
    .replace(/\s+/g, " ")
    .trim();
}

export function persistentDetails(key: string, label: unknown, copy: unknown): HTMLDetailsElement {
  const st = activeState();
  const fullKey = `${st.selectedCampaign || "campaign"}:${key}`;
  const details = element("details");
  details.dataset.detailKey = fullKey;
  details.open = st.expandedDetails.has(fullKey);
  details.append(element("summary", null, label));
  details.append(markdownBlock(copy));
  details.addEventListener("toggle", () => {
    if (details.open) st.expandedDetails.add(fullKey);
    else st.expandedDetails.delete(fullKey);
  });
  return details;
}

export function countBy<T>(items: readonly T[], key: (item: T) => string): Record<string, number> {
  const result: Record<string, number> = {};
  for (const item of items) {
    const value = key(item);
    result[value] = (result[value] || 0) + 1;
  }
  return result;
}

export function signature(value: unknown): string {
  return JSON.stringify(value);
}

export function capitalize(value: unknown): string {
  const text = String(value || "");
  return text ? `${text[0].toUpperCase()}${text.slice(1)}` : text;
}

export function formatInteger(value: number | null | undefined): string {
  return formatNumber(Number(value) || 0);
}

export function compactNumber(value: number | null | undefined): string {
  return sharedCompactNumber(Number(value) || 0);
}

export function formatDuration(seconds: number | null | undefined): string {
  return sharedFormatDuration(seconds);
}

export function formatBytes(bytes: number | null | undefined): string {
  return sharedFormatBytes(bytes);
}

export function formatTimeLocalized(epochSeconds: number | null | undefined): string {
  if (epochSeconds == null || !Number.isFinite(Number(epochSeconds))) return "\u2014";
  const locale =
    globalThis.SimjectureI18n && typeof globalThis.SimjectureI18n.getLanguage === "function"
      ? globalThis.SimjectureI18n.getLanguage()
      : undefined;
  return new Date(Number(epochSeconds) * 1000).toLocaleTimeString(locale);
}

export function debounce<Args extends unknown[]>(
  callback: (...args: Args) => void,
  delay: number,
): (...args: Args) => void {
  let timer: ReturnType<typeof setTimeout> | undefined;
  return (...args: Args) => {
    clearTimeout(timer);
    timer = setTimeout(() => callback(...args), delay);
  };
}

export function isAbortError(error: unknown): boolean {
  return (
    (typeof DOMException !== "undefined" &&
      error instanceof DOMException &&
      error.name === "AbortError") ||
    (error instanceof Error && error.name === "AbortError")
  );
}
// i18n-technical-end
