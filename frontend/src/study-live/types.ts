import type { WorkspaceProject } from "../../types/api-workspace.d.ts";

export interface StudyLiveNow {
  active?: boolean;
  code?: string;
  phase?: string;
  detail?: string;
  active_experiments?: number;
  active_swarm_workers?: number;
  queued_guidance?: number;
  updated_at?: string | number | null;
}

export interface StudyUsage {
  input_tokens?: number | null;
  output_tokens?: number | null;
  cached_input_tokens?: number | null;
  cached_tokens?: number | null;
  reasoning_output_tokens?: number | null;
  reasoning_tokens?: number | null;
}

export interface StudyUsageDetails {
  cache_usage_complete?: boolean;
  reasoning_usage_complete?: boolean;
}

export interface StudyArtifactRef {
  name?: string;
  path?: string;
  bytes?: number | null;
  sha256?: string;
}

export interface StudyExperimentExecution {
  returncode?: number | null;
  wall_seconds?: number | null;
  stdout?: string;
  stderr?: string;
}

export interface LiveExperiment {
  id?: string;
  status?: string;
  stage?: string;
  purpose?: string;
  key?: string;
  command?: string;
  returncode?: number | null;
  elapsed_seconds?: number | null;
  machine?: string;
  error?: string | null;
  started_at?: string | number | null;
  created_at?: string | number | null;
  finished_at?: string | number | null;
  execution?: StudyExperimentExecution | null;
  outputs?: Record<string, unknown> | null;
  artifacts?: StudyArtifactRef[] | null;
}

export interface ReportExperiment {
  id: string;
  key?: string;
  status?: string;
  binding?: { source?: string; capability?: string; args?: string[] } | null;
  outputs?: string[] | null;
  machine?: string;
  transport_status?: string;
  remote_artifacts?: Record<string, unknown> | null;
  artifacts?: Record<string, unknown> | null;
}

export interface StudyExperimentConsole {
  experiment_id?: string;
  status?: string;
  stage?: string;
  purpose?: string;
  command?: string;
  returncode?: number | null;
  timed_out?: boolean;
  cancelled?: boolean;
  elapsed_seconds?: number | null;
  machine?: string;
  stdout?: string;
  stderr?: string;
  console_excerpt?: string;
  truncated?: boolean;
  stdout_bytes?: number;
  stderr_bytes?: number;
  outputs?: Record<string, unknown> | null;
  artifacts?: StudyArtifactRef[] | null;
  error?: string | null;
}

export interface StudyDirectorControlAction {
  experiment?: string;
  status?: string;
  cancellation_confirmed?: boolean;
  error?: string | null;
}

export interface StudyDirectorSwarmAction {
  worker_id?: string;
  swarm_id?: string;
  status?: string;
  error?: string | null;
}

export interface StudyDirectorAck {
  response?: string;
  reason?: string;
}

export interface StudyDirectorDecision {
  id?: string;
  decision?: string;
  budget_feasibility?: string;
  scientific_feasibility?: string;
  rationale?: string;
  next_action?: string;
  control_actions?: StudyDirectorControlAction[];
  swarm_control_actions?: StudyDirectorSwarmAction[];
  acknowledgement?: StudyDirectorAck | null;
  created_at?: string | number | null;
}

export interface StudySwarmCounts {
  total?: number;
  active?: number;
  queued?: number;
  waiting?: number;
  running?: number;
  succeeded?: number;
  failed?: number;
  stopped?: number;
  cancelled?: number;
  skipped?: number;
}

export interface StudySwarmMember {
  id?: string;
  swarm_id?: string;
  name?: string;
  slug?: string;
  role?: string;
  stage?: number | string;
  status?: string;
  live?: boolean;
  cancel_requested?: boolean;
  depends_on?: string[];
  elapsed_seconds?: number | null;
  summary?: string | null;
  handoff?: { summary?: string | null } | null;
  task?: string | null;
  error?: string | null;
  deliverables?: StudyArtifactRef[] | null;
}

export interface StudySwarmBoardMessage {
  seq?: number;
  id?: string;
  timestamp?: string | number | null;
  created_at?: string | number | null;
  sender?: string;
  sender_role?: string;
  recipient?: string;
  kind?: string;
  content?: string;
  text?: string;
  message?: string;
}

export interface StudySwarmRecord {
  id: string;
  title?: string;
  objective?: string;
  strategy?: string;
  status?: string;
  live?: boolean;
  counts?: StudySwarmCounts | null;
  members?: StudySwarmMember[];
  board?: StudySwarmBoardMessage[];
  created_at?: string | number | null;
  updated_at?: string | number | null;
  finished_at?: string | number | null;
}

export interface StudySwarmStatus {
  enabled?: boolean;
  effective_max_workers?: number | null;
  policy_cap?: number | null;
  counts?: StudySwarmCounts | null;
  swarms?: StudySwarmRecord[];
  active_workers?: StudySwarmMember[];
  recent_completed?: StudySwarmMember[];
  recent_board?: StudySwarmBoardMessage[];
}

export interface StudySwarmImport {
  id?: string;
  swarm_id?: string;
  worker_id?: string;
  worker_name?: string;
  artifact?: string;
  destination?: string;
  bytes?: number | null;
  sha256?: string;
  imported_at?: string | number | null;
}

export interface StudySteeringMessage {
  id?: string;
  request_key?: string;
  message?: string;
  created_at?: string | number | null;
  delivered_at?: string | number | null;
}

export interface StudyReviewVerdict {
  decision?: string;
  disposition?: string;
  rationale?: string;
}

export interface StudyReport {
  status?: string;
  conclusion?: string;
  reviews?: Array<{ verdict?: StudyReviewVerdict | null }>;
  experiments?: ReportExperiment[];
}

export interface StudyTimelineItem {
  id?: string;
  kind?: string;
  timestamp?: string | number | null;
  status?: string;
  title?: string;
  summary?: string;
  _optimistic?: boolean;
  _optimisticAt?: number;
  data?: Record<string, unknown> | null;
}

export interface StudyLiveState {
  status?: string;
  mode?: string;
  round?: number | null;
  backend?: string;
  model?: string;
  activity?: string;
  now?: StudyLiveNow | null;
  remaining?: number | null;
  elapsed?: number | null;
  budget_control?: { deadline?: number | null; [key: string]: unknown } | null;
  usage?: StudyUsage | null;
  usage_details?: StudyUsageDetails | null;
  provider_attention?: string | null;
  recorded_error?: string | null;
  background_review?: boolean;
  last_activity?: string | number | null;
  heartbeat?: string | number | null;
  timeline?: StudyTimelineItem[];
  experiments?: LiveExperiment[];
  director_decisions?: StudyDirectorDecision[];
  swarm?: StudySwarmStatus | null;
  swarm_policy?: { enabled?: boolean; effective_max_workers?: number | null } | null;
  swarm_imports?: StudySwarmImport[];
}

export interface StudySnapshotPayload {
  snapshot?: { phase?: string; round?: number | null; deadline?: number | null };
  hypothesis?: string;
  engine?: { name?: string; model?: string };
  controls?: { can_pause?: boolean; can_resume?: boolean; can_cancel?: boolean };
  artifacts?: Array<{ path: string; name?: string }>;
}

export interface StudyLiveData {
  revision?: string | number;
  unchanged?: boolean;
  snapshot?: StudySnapshotPayload | null;
  live?: StudyLiveState | null;
  steering?: StudySteeringMessage[] | { messages?: StudySteeringMessage[] } | null;
  report?: StudyReport | null;
  results?: string | null;
  results_path?: string | null;
}

export interface StudySummary {
  campaign: string;
  campaign_id?: string;
  question?: string;
  path?: string;
  external_cli?: boolean;
  parent_campaign?: string;
  report_turn?: string;
  explain_on_finish?: boolean;
}

export interface StudyRightSlots {
  study?: HTMLElement | null;
  swarm?: HTMLElement | null;
  simulations?: HTMLElement | null;
  selectTab?: (tabName: string) => void;
}

export type StudyMarkdownRenderer =
  | ((target: HTMLElement, markdown: string) => unknown)
  | ((markdown: string) => string | Node | null | undefined);

export interface StudyLiveContext {
  study: StudySummary;
  studies?: StudySummary[];
  data?: StudyLiveData;
  project?: WorkspaceProject | null;
  selected?: boolean;
  readonly?: boolean;
  hosted?: boolean;
  api: <T = Record<string, unknown>>(
    path: string,
    payload?: unknown,
    options?: { signal?: AbortSignal },
  ) => Promise<T>;
  toast?: (message: unknown, error?: boolean) => void;
  action?: (button: HTMLButtonElement, fn: () => Promise<void>) => Promise<void> | void;
  onRefresh?: () => Promise<void> | void;
  onSelectStudy?: (campaign: string) => void;
  onOpenInspector?: () => void;
  onOpenResearchAction?: (kind: string, study: StudySummary, data?: StudyLiveData) => Promise<void> | void;
  onContinueFromChat?: (campaign: string, guidance: string) => Promise<void> | void;
  onExplain?: (button: HTMLButtonElement, study: StudySummary) => Promise<void> | void;
  renderBudget?: (targetEl: HTMLElement, study: StudySummary, data?: StudyLiveData) => void;
  evidenceHref?: string;
  projectHref?: string;
  formatBytes?: (n: number) => string;
  renderMarkdown?: StudyMarkdownRenderer;
}

export interface ConsoleCacheEntry {
  loading: boolean;
  data: StudyExperimentConsole | null;
  error: string | null;
  status?: string;
  finishedAt?: string | number | null;
  seq: number;
  controller?: AbortController | null;
}

export interface InlineFeedbackState {
  text: unknown;
  at: number;
  timer: ReturnType<typeof setTimeout> | null;
}

export interface SlotSignatures {
  headerSig: string;
  streamSig: string;
  studySig: string;
  swarmSig: string;
  runsSig: string;
  resultsSig: string;
}

export type StudySlotName = "study" | "swarm" | "simulations";

export interface ResultsRenderCache {
  sig: string;
  rendered: boolean;
}

export interface CampaignUiState {
  selectedExperimentId: string | null;
  consoleCache: Map<string, ConsoleCacheEntry>;
  consoleGen: number;
  swarmTab: "agents" | "board";
  swarmFilter: "all" | "active" | "done" | "failed";
  selectedSwarmId: string | null;
  stageOpenOverrides: Map<string, boolean>;
  openDetails: Set<string>;
  closedDetails: Set<string>;
  streamMounted: boolean;
  forceScrollBottom: boolean;
  composerDraft: string;
  composerTarget: string;
  composerCaret: [number | null, number | null] | null;
  composerFocused: boolean;
  composerSubmitting: boolean;
  composerError: string;
  inlineFeedback: InlineFeedbackState | null;
  optimisticGuidance: StudyTimelineItem[];
  pendingActions: Set<string>;
  remoteArtifactSelection: Map<string, string>;
  slotSigs: SlotSignatures;
  dirtySlots: Set<StudySlotName>;
  resultsCache: ResultsRenderCache;
}

export interface MountedRecord {
  campaign: string;
  centerHost: HTMLElement;
  rightSlots: StudyRightSlots | null;
  ctx: StudyLiveContext;
}

export interface TimelinePack {
  packKind: "runs" | "swarm" | "director" | "guidance" | "other";
  swarmId?: string | null;
  items: StudyTimelineItem[];
}

export interface ComposerTargetSpec {
  value: string;
  key: string;
  params: Record<string, string | number>;
}

export interface StudySyncPatch {
  selectedExperimentId?: string | null;
  swarmTab?: "agents" | "board";
  swarmFilter?: "all" | "active" | "done" | "failed";
  selectedSwarmId?: string | null;
  composerDraft?: string;
  composerTarget?: string;
  rightTab?: string;
  activeView?: string;
}

export interface StudyLiveApi {
  render(centerHost: HTMLElement, rightSlots: StudyRightSlots | StudyLiveContext | null, ctx?: StudyLiveContext): void;
  destroy(centerHost?: HTMLElement | null): void;
  syncState(campaign: string, patch: StudySyncPatch): void;
}

export interface StudyWorkspaceRefs {
  tryHandleSlashText?: (text: string, opts?: import("../refs/types.ts").BtwLaunchOptions) => boolean;
  bindSlashBtw?: (
    inputEl: HTMLTextAreaElement,
    formEl: HTMLFormElement,
    opts?: { getCampaign?: () => string },
  ) => void;
  closeAutocomplete?: (inputEl?: HTMLElement | null) => void;
}

declare global {
  interface Window {
    SimjectureStudyLive?: StudyLiveApi;
    WorkspaceStudyLive?: StudyLiveApi;
  }
}
