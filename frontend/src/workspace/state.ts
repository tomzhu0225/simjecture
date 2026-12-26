import type {
  HostingState,
  KnowledgeCapabilities,
  SimulationJob,
  SteerEvent,
  WorkspaceProject,
  WorkspaceSettings,
  WorkspaceStudySummary,
  WorkspaceTool,
} from "../../types/api-workspace.d.ts";
import { ApiError, apiRequest, safeParseJson, type ApiRequestOptions } from "../shared/api.ts";
import { $ as domById, el as domEl, toast as domToast } from "../shared/dom.ts";
import { formatBytes } from "../shared/format.ts";
import { workspaceURL as sharedWorkspaceURL } from "../shared/url.ts";

// i18n-technical-start: workspace core TypeScript interfaces and shared state model
export interface AgentConfig {
  backend: string;
  model: string;
  reasoning_effort?: string;
  swarm_mode?: string;
}

export interface AgentSelection extends AgentConfig {
  project: string | null;
  update_all_models?: boolean;
  only_if_model_missing?: boolean;
}

export interface CliDescriptor {
  id: string;
  path?: string | null;
}

export interface ExecutionSettings {
  backend?: string;
  available?: boolean;
  warning?: string;
  reason?: string;
  fallback_reason?: string;
  fallback_unavailable?: string;
}

export interface ComputerUsePolicy {
  browser_policy?: "ask" | "allow_always" | "deny" | string;
  desktop_policy?: "ask" | "allow_always" | "deny" | string;
  desktop_supported?: boolean;
  desktop_requires_review?: boolean;
  preferred_browser?: "auto" | "edge" | "chrome" | "chromium" | string;
  cdp_url?: string;
  browser_headless?: boolean;
  hosted_disabled?: boolean;
  playwright_extension_installed?: boolean;
  playwright_extension_ready?: boolean;
  playwright_extension_disabled?: boolean;
  playwright_browser_name?: string | null;
  playwright_profile_directory?: string | null;
  playwright_extension_install_url?: string;
}

export interface ConversationComputerUseState {
  hosted_disabled?: boolean;
  browser?: {
    tier: string;
    allowed: boolean;
    scope: string;
    global_policy: string;
    session_policy: string;
    reason?: string;
  };
  desktop?: {
    tier: string;
    allowed: boolean;
    scope: string;
    global_policy: string;
    session_policy: string;
    reason?: string;
  };
  pending_request?: {
    id?: string;
    tier: string;
    action?: string;
    reason?: string;
    requested_at?: number;
    waiting?: boolean;
    status?: string;
  } | null;
}

export interface WorkspaceSettingsDetail extends WorkspaceSettings {
  base_url?: string;
  has_key?: boolean;
  api_configured?: boolean;
  clis?: CliDescriptor[];
  machine?: string;
  platform?: string;
  runtime_installed?: boolean;
  default_agent?: AgentConfig;
  execution?: ExecutionSettings;
  computer_use?: ComputerUsePolicy;
}

export interface ProjectBrief {
  question?: string;
  success_criteria?: string;
  constraints?: string;
  hours?: number;
  completion_policy?: string;
  allow_solver_development?: boolean;
  director_enabled?: boolean;
  capability_directory?: string;
  machine_ids?: string[];
  swarm_enabled?: boolean;
  max_swarm_workers?: number | null;
}

export interface ProjectMessageEvent {
  type: string;
  name?: string;
  text?: string;
  arguments?: unknown;
  id?: string;
  mode?: string;
  message?: string;
}

export interface ProjectMessageLink {
  kind: string;
  label?: string;
  simulation?: string;
  campaign?: string;
  subagent?: boolean;
  micro_study?: boolean;
}

export interface ProjectMessageActivityItem {
  label: string;
  status: string;
  detail?: string;
}

export interface ProjectMessage {
  role: string;
  turn: string;
  content?: string;
  preview?: string;
  running?: boolean;
  status?: string;
  progress?: string;
  started_at?: number;
  last_activity_at?: number;
  monitored_runs?: number;
  agent?: AgentConfig;
  events?: Array<ProjectMessageEvent & SteerEvent>;
  links?: ProjectMessageLink[];
  knowledge_citations?: unknown[];
  conversation_refs?: unknown[];
  activity?: {
    label?: string;
    detail?: string;
    recent_actions?: ProjectMessageActivityItem[];
  };
}

export interface ProjectFileEntry {
  name: string;
  bytes: number;
}

export interface StudySummary extends WorkspaceStudySummary {
  campaign: string;
  campaign_id?: string;
  question?: string;
  path?: string;
  hours?: number;
  report_turn?: string;
  explain_on_finish?: boolean;
  parent_campaign?: string;
}

export interface ShowcaseQuickJump {
  id: string;
  label: string;
  label_zh?: string;
  mode?: "interactive" | "autonomous";
  tab?: "files" | "swarm" | "simulations" | "study";
  file?: string;
  file_view?: "primary" | "split" | "pdf";
}

export interface ShowcaseItem {
  id: string;
  slug: string;
  name: string;
  name_zh?: string;
  subtitle?: string;
  subtitle_zh?: string;
  summary?: string;
  summary_zh?: string;
  origin?: string;
  origin_zh?: string;
  recorded_at?: string;
  tags?: string[];
  tags_zh?: string[];
  stats?: Array<{ label: string; label_zh?: string; value: string }>;
  quick_jumps?: ShowcaseQuickJump[];
  readonly?: boolean;
}

export interface ProjectDetail extends WorkspaceProject {
  id: string;
  name: string;
  collection?: string | null;
  readonly?: boolean;
  showcase?: ShowcaseItem | null;
  cli_attached?: boolean;
  side_chat?: boolean;
  running?: boolean;
  agent?: AgentConfig;
  swarm_mode?: string;
  brief?: ProjectBrief | null;
  brief_launched?: boolean;
  continuation_draft?: { campaign: string; files?: unknown[] } | null;
  messages: ProjectMessage[];
  files: ProjectFileEntry[];
  files_directory?: string;
  simulations?: SimulationJob[];
  swarms?: Array<{ counts?: { active?: number; total?: number } }>;
  studies: StudySummary[];
  knowledge_sources?: string[] | null;
  attachments?: unknown[];
  computer_use?: ConversationComputerUseState;
}

export interface ProjectListItem {
  id: string;
  name: string;
  collection?: string | null;
  cli_attached?: boolean;
  running?: boolean;
  studies?: StudySummary[];
}

export interface MachineConfig {
  cpus?: number;
  memory_mb?: number;
  max_jobs?: number;
  gpu_ids?: string[];
  capabilities?: string[];
  execution_backend?: string;
  root?: string;
  run_as?: string;
}

export interface MachineDescriptor {
  id: string;
  label?: string;
  kind?: string;
  host?: string;
  port?: number;
  user?: string;
  root?: string;
  python?: string;
  run_as?: string;
  identity_file?: string;
  known_hosts?: string;
  automatic_setup?: MachineConfig;
  config?: MachineConfig;
}

export interface MachineRecord {
  machine: MachineDescriptor;
  has_password?: boolean;
  error?: string;
  availability?: {
    status?: string;
    online?: boolean;
    checked_at?: number;
    latency_ms?: number;
    active_jobs?: number;
    error?: string;
  };
  preparation?: {
    status?: string;
    phase?: string;
    error?: string;
    log?: string;
  };
  probe?: {
    execution?: { available?: boolean };
    capabilities?: Record<string, unknown>;
  };
}

export interface ToolOperation {
  action?: string;
  running?: boolean;
  optimistic?: boolean;
  stopping?: boolean;
  cancelled?: boolean;
  stages?: string[];
  stage?: string;
  stage_detail?: string;
  elapsed_seconds?: number;
  estimate_seconds?: number;
  finished_at?: number;
  attempts?: number;
  log_path?: string;
  log_bytes?: number;
  activity?: string;
  [key: string]: unknown;
}

export interface ToolReportCheck {
  status?: string;
  required?: boolean;
  detail?: string;
  remedy?: string;
}

export interface ToolVariant {
  label?: string;
  name?: string;
  description?: string;
  runtime?: string;
  path?: string;
  tool_id?: string;
}

export interface ToolRecord extends WorkspaceTool {
  id: string;
  name: string;
  description?: string;
  category?: string;
  kind?: string;
  plugin_id?: string;
  enabled?: boolean;
  included?: boolean;
  installed?: boolean;
  registered?: boolean;
  state?: string;
  readiness?: string;
  action?: string;
  path?: string;
  author?: string;
  author_url?: string;
  documentation_url?: string;
  general_execution?: boolean;
  log?: string;
  toolchain?: { can_compile?: boolean; preferred_engine?: string };
  benchmark?: { title: string; prompt: string };
  variants?: ToolVariant[];
  operation?: ToolOperation;
  report?: { error?: string; ready?: boolean; checks?: ToolReportCheck[] };
}

export interface HostingDetail extends HostingState {
  wall_seconds?: number | null;
  permissions?: HostingState["permissions"] & {
    general_execution?: boolean;
    project_files?: boolean;
  };
}

export interface UpdateCheckPayload {
  current_version?: string;
  latest_version?: string | null;
  update_available?: boolean;
  status?: string;
  release_url?: string | null;
  install_method?: string;
  upgrade_command?: string;
  cli_command?: string;
  checked_at?: string | null;
  preview?: {
    status: "update_available" | "no_preview" | "preparing" | "unavailable";
    version?: string;
    release_url?: string;
  };
}

export interface UpdateJobStatus {
  state: "idle" | "running" | "restarting" | "succeeded" | "failed" | "up_to_date" | "unconfirmed";
  current_version?: string | null;
  target_version?: string | null;
  install_method?: string | null;
  started_at?: number | null;
  finished_at?: number | null;
  error?: string | null;
  restart_required?: boolean;
  restarting?: boolean;
}

export interface BootstrapPayload {
  version?: string;
  control_token: string;
  allow_mutations: boolean;
  settings: WorkspaceSettingsDetail;
  projects: ProjectListItem[];
  showcases?: ShowcaseItem[];
  hosting?: HostingDetail | null;
  workspaces?: unknown[];
  collections?: unknown[];
  knowledge_available?: boolean;
  knowledge_capabilities?: KnowledgeCapabilities & {
    external_access?: boolean;
    kinds?: string[];
  };
  [key: string]: unknown;
}

export interface ResearchActionState {
  route: string;
  dialog: HTMLDialogElement | null;
}

export interface WorkspaceState {
  token: string;
  settings: WorkspaceSettingsDetail;
  projects: ProjectListItem[];
  showcases: ShowcaseItem[];
  project: ProjectDetail | null;
  loadingProjectId?: string | null;
  lastProjectFetchAt?: number;
  hostedStreamConnected?: boolean;
  sendingProjectId?: string | null;
  pollPausedAuth?: boolean;
  projectRequest: number;
  projectFetchSeq: number;
  view: string;
  mode: string;
  tools: ToolRecord[];
  machines: MachineRecord[];
  localMachineDefaults: Record<string, unknown> | null;
  editMachine: MachineDescriptor | null;
  machineRevision: string;
  toolsRevision: string;
  toolFilter: string;
  selectedTool: string | null;
  toolDetailsRevision: string;
  toolWatch: Set<string>;
  toolStarting: Set<string>;
  toolPolling: boolean;
  readonly: boolean;
  hosting: HostingDetail | null;
  briefDirty: boolean;
  briefBase: ProjectBrief | null;
  briefDraft: ProjectBrief | null;
  messageRevision: string;
  preparedBriefSignature: string;
  briefSummarySignature: string;
  machineSelectSignature: string;
  studyRevision: string;
  studyRevisions: Record<string, string>;
  studyCache: Record<string, Record<string, unknown>>;
  studyLiveActive: boolean;
  studyRenderedSelection: string | null;
  studyRenderedLive: boolean;
  studyRenderedStudies: string;
  studyRequest: number;
  researchAction: ResearchActionState | null;
  launchKey: string | null;
  modelRequests: Record<string, number>;
  homeAgent: AgentConfig | null;
  routeMemory: Record<string, AgentConfig>;
  routing: boolean;
  routeStudy: string | null;
  dismissedSwitches: Set<string>;
  gradingProjects: Set<string>;
  appVersion: string;
  updateInfo: UpdateCheckPayload | null;
  updateJob: UpdateJobStatus | null;
}

export const hosted = Boolean(
  typeof document !== "undefined" &&
    typeof document.querySelector === "function" &&
    document.querySelector('meta[name="simjecture-hosted"]'),
);

export const state: WorkspaceState = {
  token: "",
  settings: {},
  projects: [],
  showcases: [],
  project: null,
  loadingProjectId: null,
  lastProjectFetchAt: 0,
  hostedStreamConnected: false,
  sendingProjectId: null,
  pollPausedAuth: false,
  projectRequest: 0,
  projectFetchSeq: 0,
  view: "home",
  mode: "interactive",
  tools: [],
  machines: [],
  localMachineDefaults: null,
  editMachine: null,
  machineRevision: "",
  toolsRevision: "",
  toolFilter: "all",
  selectedTool: null,
  toolDetailsRevision: "",
  toolWatch: new Set<string>(),
  toolStarting: new Set<string>(),
  toolPolling: false,
  readonly: false,
  hosting: null,
  briefDirty: false,
  briefBase: null,
  briefDraft: null,
  messageRevision: "",
  preparedBriefSignature: "",
  briefSummarySignature: "",
  machineSelectSignature: "",
  studyRevision: "",
  studyRevisions: {},
  studyCache: {},
  studyLiveActive: false,
  studyRenderedSelection: null,
  studyRenderedLive: false,
  studyRenderedStudies: "",
  studyRequest: 0,
  researchAction: null,
  launchKey: null,
  modelRequests: { home: 0, conversation: 0 },
  homeAgent: null,
  routeMemory: {},
  routing: false,
  routeStudy: null,
  dismissedSwitches: new Set<string>(),
  gradingProjects: new Set<string>(),
  appVersion: "",
  updateInfo: null,
  updateJob: null,
};

export interface WorkspaceMonitorInstance {
  render(
    project: ProjectDetail | null,
    options?: { skipUpdate?: boolean; signal?: AbortSignal },
  ): void;
  open(id: string | null, options?: { reveal?: boolean; signal?: AbortSignal }): Promise<void>;
  update?(options?: { force?: boolean; signal?: AbortSignal }): Promise<void>;
}

export interface WorkspaceRuntimeHooks {
  renderHosting: () => void;
  renderAccount: () => void;
  renderSettings: (options?: { preserveApiForm?: boolean }) => void;
  renderProjects: () => void;
  reloadProjects: (signal?: AbortSignal) => Promise<void>;
  openProject: (id: string, signal?: AbortSignal) => Promise<boolean>;
  newConversation: (options?: { collection?: string | null }) => void;
  refreshProject: (id?: string, signal?: AbortSignal) => Promise<ProjectDetail | null>;
  renderProject: (force?: boolean, signal?: AbortSignal) => void;
  send: () => Promise<void>;
  view: (name: string) => void;
  mode: (name: string, options?: { force?: boolean; fromRoute?: boolean }) => void;
  syncSelectedStudy: () => void;
  syncInspectorMode: () => void;
  projectHash: (id: string, options?: Record<string, string>) => string;
  projectLink: (id: string, options?: Record<string, string>) => string;
  followRoute: (options?: { reveal?: boolean }) => Promise<void>;
  renderAgent: (backend?: string, scope?: string) => Promise<boolean | undefined>;
  saveConversationAgent: (
    scope?: string,
    options?: { updateAll?: boolean; onlyIfChanged?: boolean },
  ) => Promise<AgentConfig | undefined>;
  getAgentWrite: () => Promise<unknown>;
  renderMachineSelection: () => void;
  refreshMachines: (signal?: AbortSignal) => Promise<void>;
  refreshBenchmarks: (signal?: AbortSignal) => Promise<void>;
  refreshTools: (signal?: AbortSignal) => Promise<void>;
  pollToolProgress: (signal?: AbortSignal) => Promise<void>;
  renderToolChange: (tool?: ToolRecord | null) => void;
  renderToolDetails: (tool: ToolRecord, section?: string | null) => void;
  openToolDetails: (tool: ToolRecord, section?: string | null) => void;
  closeToolDetails: (options?: { silent?: boolean }) => void;
  renderStudies: (options?: { background?: boolean; signal?: AbortSignal }) => Promise<void>;
  showStudyExplainer: () => void;
  saveBrief: () => Promise<void>;
  openResearchAction: (campaign: string, kind: string) => Promise<void>;
  continueStudyFromChat: (campaign: string, guidance: string) => Promise<unknown>;
  resetReviewControls: () => void;
  getMonitor: () => WorkspaceMonitorInstance | null;
  pausePoller: () => void;
  resumePoller: () => void;
}

const noop = () => {};
const asyncNoop = async () => {};

export const workspaceHooks: WorkspaceRuntimeHooks = {
  renderHosting: noop,
  renderAccount: noop,
  renderSettings: noop,
  renderProjects: noop,
  reloadProjects: asyncNoop,
  openProject: async () => false,
  newConversation: noop,
  refreshProject: async () => null,
  renderProject: noop,
  send: asyncNoop,
  view: noop,
  mode: noop,
  syncSelectedStudy: noop,
  syncInspectorMode: noop,
  projectHash: () => "",
  projectLink: () => "#",
  followRoute: asyncNoop,
  renderAgent: async () => false,
  saveConversationAgent: async () => undefined,
  getAgentWrite: () => Promise.resolve(),
  renderMachineSelection: noop,
  refreshMachines: asyncNoop,
  refreshBenchmarks: asyncNoop,
  refreshTools: asyncNoop,
  pollToolProgress: asyncNoop,
  renderToolChange: noop,
  renderToolDetails: noop,
  openToolDetails: noop,
  closeToolDetails: noop,
  renderStudies: asyncNoop,
  showStudyExplainer: noop,
  saveBrief: asyncNoop,
  openResearchAction: asyncNoop,
  continueStudyFromChat: async () => undefined,
  resetReviewControls: noop,
  getMonitor: () => null,
  pausePoller: noop,
  resumePoller: noop,
};

export interface WorkspaceTestOverrides {
  state?: WorkspaceState;
  hosted?: boolean;
  $?: (id: string) => HTMLElement | null;
  el?: typeof domEl;
  bytes?: (n: number | null | undefined) => string;
  toast?: (message: unknown, error?: boolean) => void;
  action?: (
    button: HTMLButtonElement | HTMLSelectElement | HTMLInputElement | null,
    fn: () => Promise<void>,
    keepDisabled?: () => boolean,
  ) => Promise<void>;
  api?: <T = Record<string, unknown>>(
    path: string,
    payload?: unknown,
    options?: ApiRequestOptions,
  ) => Promise<T>;
  hooks?: Partial<WorkspaceRuntimeHooks>;
}

export const testOverrides: WorkspaceTestOverrides = {};

export function ws(): WorkspaceState {
  return testOverrides.state ?? state;
}

export function isHosted(): boolean {
  return testOverrides.hosted ?? hosted;
}

export function isProjectReadonly(project?: ProjectDetail | null): boolean {
  const currentState = ws();
  const target = project === undefined ? currentState.project : project;
  return Boolean(currentState.readonly || target?.readonly || target?.showcase);
}

export const hostedStreamHooks: {
  sync: (project?: ProjectDetail | null) => void;
  close: () => void;
} = {
  sync: noop,
  close: noop,
};

export const h: WorkspaceRuntimeHooks = new Proxy(workspaceHooks, {
  get(target, prop) {
    const key = prop as keyof WorkspaceRuntimeHooks;
    const value = testOverrides.hooks?.[key] ?? target[key];
    if (key === "syncInspectorMode" && typeof value === "function") {
      return () => {
        (value as () => void)();
        const st = ws();
        if (st.view !== "project") {
          hostedStreamHooks.close();
        } else if (!st.loadingProjectId && !st.sendingProjectId) {
          hostedStreamHooks.sync(st.project);
        }
      };
    }
    return value;
  },
});

export function $<T extends HTMLElement = HTMLElement>(id: string): T | null {
  if (testOverrides.$) return testOverrides.$(id) as T | null;
  return domById<T>(id);
}

export function el<K extends keyof HTMLElementTagNameMap>(
  tag: K,
  text?: unknown,
  className?: string,
): HTMLElementTagNameMap[K] {
  const node = testOverrides.el
    ? testOverrides.el(tag, text, className)
    : domEl(tag, text, className);
  if (tag === "button" && !node.getAttribute?.("type")) {
    (node as HTMLButtonElement).type = "button";
  }
  return node;
}

export function bytes(n: number | null | undefined): string {
  if (testOverrides.bytes) return testOverrides.bytes(n);
  return formatBytes(n);
}

const CONNECTING_TO_ACTIVITY_RE = /^connecting to\s+(.+)$/i;
const WARMING_UP_ACTIVITY_RE = /^warming up\s+(.+)$/i;
const USING_TOOL_ACTIVITY_RE = /^using\s+(.+)$/i;

export function activityLabel(value: unknown): string {
  const raw = String(value ?? "").trim();
  if (!raw) return "";
  const key = `activity.${raw.toLowerCase().replaceAll(" ", "-")}`;
  const known = SimjectureI18n.known(key, raw);
  if (known !== raw) return known;
  const connectingMatch = CONNECTING_TO_ACTIVITY_RE.exec(raw);
  if (connectingMatch) {
    return SimjectureI18n.t("activity.connecting-to", { backend: connectingMatch[1] });
  }
  const warmingMatch = WARMING_UP_ACTIVITY_RE.exec(raw);
  if (warmingMatch) {
    return SimjectureI18n.t("activity.warming-up", { backend: warmingMatch[1] });
  }
  if (key !== "activity.using-a-tool") {
    const usingMatch = USING_TOOL_ACTIVITY_RE.exec(raw);
    if (usingMatch) {
      return SimjectureI18n.t("activity.using-tool", { tool: usingMatch[1] });
    }
  }
  return known;
}

export function toast(message: unknown, error = false): void {
  if (testOverrides.toast) {
    testOverrides.toast(message, error);
    return;
  }
  const target = $("toast");
  if (target) target.setAttribute("role", error ? "alert" : "status");
  domToast(message, error);
}

export function resolveWorkspaceUrl(path: string, space?: string | null): string {
  if (typeof window !== "undefined" && typeof window.workspaceURL === "function") {
    return window.workspaceURL(path, space);
  }
  return sharedWorkspaceURL(path, space);
}

let csrfRefreshInFlight: Promise<string | null> | null = null;

async function refreshCsrfToken(
  fetchFn: typeof fetch,
  signal?: AbortSignal,
): Promise<string | null> {
  if (!csrfRefreshInFlight) {
    const run = (async () => {
      try {
        const res = await fetchFn("/api/me", { credentials: "same-origin" });
        if (!res.ok) return null;
        const data = safeParseJson(await res.text()) as { csrf_token?: string } | null;
        const token = typeof data?.csrf_token === "string" ? data.csrf_token : "";
        if (!token) return null;
        const st = ws();
        st.token = token;
        if (st.pollPausedAuth) {
          st.pollPausedAuth = false;
          h.resumePoller();
        }
        return token;
      } catch {
        return null;
      }
    })().finally(() => {
      if (csrfRefreshInFlight === run) csrfRefreshInFlight = null;
    });
    csrfRefreshInFlight = run;
  }
  const shared = csrfRefreshInFlight;
  if (!signal) return shared;
  if (signal.aborted) {
    throw new DOMException("The operation was aborted.", "AbortError");
  }
  return new Promise<string | null>((resolve, reject) => {
    const onAbort = () => reject(new DOMException("The operation was aborted.", "AbortError"));
    signal.addEventListener("abort", onAbort, { once: true });
    shared.then(
      (value) => {
        signal.removeEventListener("abort", onAbort);
        resolve(value);
      },
      (err) => {
        signal.removeEventListener("abort", onAbort);
        reject(err);
      },
    );
  });
}

export async function api<T = Record<string, unknown>>(
  path: string,
  payload?: unknown,
  options: ApiRequestOptions = {},
): Promise<T> {
  if (testOverrides.api) {
    return testOverrides.api<T>(path, payload, options);
  }
  const currentState = ws();
  const hostedFlag = options.hosted ?? isHosted();
  const fetchFn = options.fetchImpl ?? globalThis.fetch;
  try {
    const result = await apiRequest<T>(path, payload, {
      ...options,
      token: options.token ?? currentState.token,
      hosted: hostedFlag,
      onHosting: (hostingData) => {
        currentState.hosting = hostingData as HostingDetail;
        h.renderHosting();
      },
      onCsrfRefresh:
        options.onCsrfRefresh ??
        (hostedFlag ? () => refreshCsrfToken(fetchFn, options.signal) : undefined),
      onUnauthorizedBootstrap: async () => {
        const session = await fetchFn("/api/session", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: "{}",
          signal: options.signal,
        });
        const raw = await session.text();
        const sessionData = safeParseJson(raw) as { csrf_token?: string; detail?: string } | null;
        if (!session.ok || !sessionData?.csrf_token) {
          throw new ApiError(
            sessionData?.detail || SimjectureI18n.t("ui.unable-to-start-a-visitor-session"),
            session.status,
            sessionData,
          );
        }
        currentState.token = sessionData.csrf_token;
        if (currentState.pollPausedAuth) {
          currentState.pollPausedAuth = false;
          h.resumePoller();
        }
        return sessionData.csrf_token;
      },
    });
    if (currentState.pollPausedAuth) {
      currentState.pollPausedAuth = false;
      h.resumePoller();
    }
    return result;
  } catch (error) {
    if (error instanceof ApiError && error.status === 401) {
      currentState.pollPausedAuth = true;
      h.pausePoller();
    }
    throw error;
  }
}

const RUNNING_LOCKED_BUTTONS = new Set([
  "send-message",
  "grill-me",
  "draft-study",
  "continuation-chat",
  "launch-study",
  "start-prepared-study",
  "new-study",
]);

export async function action(
  button: HTMLButtonElement | HTMLSelectElement | HTMLInputElement | null,
  fn: () => Promise<void>,
  keepDisabled?: () => boolean,
): Promise<void> {
  if (testOverrides.action) {
    await testOverrides.action(button, fn, keepDisabled);
    return;
  }
  if (!button || button.disabled) return;
  button.disabled = true;
  try {
    await fn();
  } catch (error) {
    const message = error instanceof Error ? error.message : String(error);
    toast(message, true);
  } finally {
    const currentState = ws();
    button.disabled = Boolean(
      currentState.readonly ||
        (keepDisabled
          ? keepDisabled()
          : RUNNING_LOCKED_BUTTONS.has(button.id) && currentState.project?.running),
    );
  }
}

export function md(node: HTMLElement, text: unknown): void {
  const rich = typeof window !== "undefined" ? window.WorkspaceRich : undefined;
  if (rich && typeof rich.render === "function") {
    rich.render(node, String(text || ""), ws().project);
  } else {
    node.textContent = String(text || "");
  }
}

export function isSafeHttpUrl(url: unknown): url is string {
  return typeof url === "string" && /^https?:\/\//i.test(url.trim());
}

export function isAbortError(error: unknown): boolean {
  return (
    (error instanceof DOMException && error.name === "AbortError") ||
    (error instanceof Error && error.name === "AbortError")
  );
}
// i18n-technical-end
