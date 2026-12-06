export interface PublicBootstrapResponse {
  default_hypothesis: string;
  wall_seconds: number;
  experiments_per_job: number;
  invitation_required: boolean;
  research_ready: boolean;
  daily_jobs: number;
}

export interface PublicSessionResponse {
  csrf_token: string;
}

export interface PublicHeartbeatResponse {
  temporary: boolean;
  expires_in?: number;
}

export interface PublicJobUsage {
  requests: number;
  input_tokens: number;
  output_tokens: number;
}

export interface PublicJobSummary {
  id: string;
  mode: "research" | "reproduce" | string;
  status: string;
  created: number;
  started?: number | null;
  finished?: number | null;
  queue_position?: number | null;
  summary?: string;
  usage: PublicJobUsage;
}

export interface PublicMeResponse {
  csrf_token: string;
  jobs: PublicJobSummary[];
  account?: {
    login?: string;
    name?: string;
  } | null;
}

export interface PublicJobEventCase {
  distribution?: string;
  classification?: string;
}

export interface PublicJobEventVerdict {
  decision?: string;
  disposition?: string;
  rationale?: string;
}

export interface PublicJobEvent {
  id: number;
  kind: string;
  created: number;
  message?: string;
  role?: string;
  model?: string;
  input_tokens?: number;
  output_tokens?: number;
  parameters?: {
    grid_cells?: number;
    [key: string]: unknown;
  };
  cases?: PublicJobEventCase[];
  verdict?: PublicJobEventVerdict;
}

export interface PublicJobEventsResponse {
  events: PublicJobEvent[];
}

export interface PublicJobArtifact {
  experiment: string;
  name: string;
}

export interface PublicJobArtifactsResponse {
  artifacts: PublicJobArtifact[];
}
