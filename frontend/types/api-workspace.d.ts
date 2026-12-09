export interface HostingPermissions {
  upload_files?: boolean;
  change_model?: boolean;
  change_effort?: boolean;
  install_tools?: boolean;
  knowledge?: boolean;
  writing?: boolean;
  [key: string]: boolean | undefined;
}

export interface HostingModelChoice {
  id: string;
  name: string;
  reasoning_efforts?: string[];
  default_reasoning_effort?: string;
  role?: "primary" | "backup" | string;
}

export interface HostingQuotaBucket {
  remaining: number;
  limit: number | null;
}

export interface HostingState {
  account?: {
    login?: string;
    name?: string;
    avatar_url?: string;
  } | null;
  login_available?: boolean;
  models?: HostingModelChoice[];
  permissions?: HostingPermissions;
  quota?: {
    tier?: string;
    interactive?: HostingQuotaBucket;
    research?: HostingQuotaBucket;
  };
}

export interface KnowledgeCapabilities {
  connect_folders?: boolean;
  [key: string]: boolean | undefined;
}

export interface WorkspaceSettings {
  steering_mode?: "steer" | "interrupt" | "queue" | string;
  default_backend?: string;
  default_model?: string;
  [key: string]: unknown;
}

export interface StudyOperatingLimits {
  worker_action_limit?: number | null;
  worker_checkpoint_seconds?: number | null;
  review_seconds?: number | null;
  swarm_workers?: number | null;
  [key: string]: number | null | undefined;
}

export interface StudyExperimentLimit {
  id: string;
  started_at?: number | null;
  timeout?: number | null;
  execution_deadline?: number | null;
}

export interface StudyBudgetRequest {
  id: string;
  status: string;
  requested_by?: string;
  hours: number;
  reason?: string;
}

export interface StudyBudgetExtension {
  additional_seconds: number;
  actor?: string;
  new_deadline: number;
  reason?: string;
}

export interface StudyBudgetControl {
  supported: boolean;
  deadline: number;
  remaining_seconds: number;
  can_extend?: boolean;
  swarm_enabled?: boolean;
  operating_limits?: StudyOperatingLimits;
  experiment_limits?: StudyExperimentLimit[];
  requests?: StudyBudgetRequest[];
  extensions?: StudyBudgetExtension[];
}

export interface SteerQueueItem {
  id: string;
  mode?: string;
  status?: string;
  message: string;
}

export interface SteerEvent {
  id?: string;
  type: string;
  mode?: string;
  message?: string;
}

export interface SimulationFile {
  path: string;
  size?: number;
  mtime?: number;
  label?: string;
}

export interface SimulationJob {
  id: string;
  name?: string;
  kind?: "simulation" | "command" | string;
  status: string;
  live?: boolean;
  native?: boolean;
  subagent?: boolean;
  swarm_id?: string;
  created_at?: number;
  elapsed_seconds?: number;
  command?: string;
  work_directory?: string;
  output?: string;
  error?: string;
  file_provenance?: string;
  inputs?: string[];
  files?: SimulationFile[];
  console_logs?: SimulationFile[];
}

export interface WorkspaceStudySummary {
  campaign: string;
  title?: string;
  status?: string;
  [key: string]: unknown;
}

export interface WorkspaceProject {
  id: string;
  name?: string;
  running?: boolean;
  files_directory?: string;
  studies?: WorkspaceStudySummary[];
  simulations?: SimulationJob[];
  continuation_draft?: { campaign?: string; [key: string]: unknown } | null;
  steering?: {
    queued?: SteerQueueItem[];
    [key: string]: unknown;
  };
  [key: string]: unknown;
}

export interface WorkspaceTool {
  id: string;
  name: string;
  installed?: boolean;
  skill?: string;
  operation?: { action?: string; log_path?: string; [key: string]: unknown };
  [key: string]: unknown;
}

export interface WorkspaceMachine {
  id: string;
  label?: string;
  status?: string;
  [key: string]: unknown;
}

export interface KnowledgeSource {
  id: string;
  name?: string;
  state?: string;
  enabled?: boolean;
  error?: string;
  progress?: unknown;
  [key: string]: unknown;
}

export interface KnowledgeDocument {
  id: string;
  revision?: string;
  chunk?: number;
  chunks?: number;
  title?: string;
  source?: string;
  source_name?: string;
  text?: string;
  url?: string;
  [key: string]: unknown;
}

export interface SwarmWorker {
  id?: string;
  name?: string;
  role?: string;
  status?: string;
  live?: boolean;
  cancel_requested?: boolean;
  stage?: string;
  depends_on?: string[];
  [key: string]: unknown;
}

export interface SwarmBoardMessage {
  seq?: number;
  id?: string;
  sender?: string;
  recipient?: string;
  text?: string;
  created_at?: number;
}

export interface SwarmDetail {
  id: string;
  status?: string;
  live?: boolean;
  head_seq?: number;
  workers?: SwarmWorker[];
  members?: SwarmWorker[];
  board?: SwarmBoardMessage[];
  [key: string]: unknown;
}

export interface MonitorSnapshot {
  revision?: number | string;
  display_name?: string;
  workspace_context?: { project_id?: string; project_name?: string } | null;
  engine?: {
    mode?: string;
    status?: string;
    remaining_seconds?: number;
    [key: string]: unknown;
  };
  [key: string]: unknown;
}
