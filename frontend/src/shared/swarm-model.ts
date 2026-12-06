import type { SwarmWorker } from "../../types/api-workspace.d.ts";

// i18n-technical-start: shared swarm role, status bucket, and stage grouping model
export const SWARM_ROLES = [
  "explorer",
  "analyst",
  "solver",
  "verifier",
  "falsifier",
  "critic",
  "synthesizer",
  "worker",
] as const;

export const ALL_SWARM_ROLES = ["coordinator", ...SWARM_ROLES] as const;

export type SwarmRole = (typeof ALL_SWARM_ROLES)[number];
export type SwarmFilterBucket = "active" | "done" | "failed";

export const TERMINAL_STUDY_STATUSES = new Set([
  "completed",
  "failed",
  "stopped",
  "cancelled",
  "budget_exhausted",
  "completed_with_issues",
]);

export const ACTIVE_STUDY_STATUSES = new Set([
  "running",
  "starting",
  "initialized",
  "pausing",
  "stopping",
]);

export const ACTIVE_WORKER_STATUSES = new Set(["waiting_deps", "queued", "running"]);
export const DONE_WORKER_STATUSES = new Set(["succeeded", "completed"]);

export function isTerminalStudyStatus(status: string | null | undefined): boolean {
  return TERMINAL_STUDY_STATUSES.has(String(status || ""));
}

export function isActiveStudyStatus(status: string | null | undefined): boolean {
  return ACTIVE_STUDY_STATUSES.has(String(status || ""));
}

export function isWorkerActive(member: SwarmWorker | null | undefined): boolean {
  if (!member || member.cancel_requested) return false;
  const st = String(member.status || "queued");
  return Boolean(member.live) || ACTIVE_WORKER_STATUSES.has(st);
}

export function swarmFilterBucket(member: SwarmWorker | null | undefined): SwarmFilterBucket {
  const st = String(member?.status || "queued");
  if (member?.live || ACTIVE_WORKER_STATUSES.has(st)) return "active";
  if (DONE_WORKER_STATUSES.has(st)) return "done";
  return "failed";
}

export interface SwarmStageGroup {
  stage: string;
  workers: SwarmWorker[];
}

export function groupWorkersByStage(workers: readonly SwarmWorker[]): SwarmStageGroup[] {
  const groups = new Map<string, SwarmWorker[]>();
  for (const worker of workers) {
    const stage = String(worker.stage || "default");
    let bucket = groups.get(stage);
    if (!bucket) {
      bucket = [];
      groups.set(stage, bucket);
    }
    bucket.push(worker);
  }
  return [...groups.entries()].map(([stage, list]) => ({ stage, workers: list }));
}
// i18n-technical-end
