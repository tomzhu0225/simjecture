import type { WorkspaceProject } from "../../types/api-workspace.d.ts";
import type { WorkspaceExtensionContext } from "../../types/window-bridge.d.ts";
import { ALL_SWARM_ROLES, SWARM_ROLES } from "../shared/swarm-model.ts";

export { ALL_SWARM_ROLES, SWARM_ROLES };

export type SwarmStrategy =
  | "parallel_explore"
  | "adversarial_verify"
  | "divide_and_conquer"
  | "custom";

export type SwarmMode = "off" | "auto" | SwarmStrategy;

export interface SwarmDraftMember {
  name: string;
  role: string;
  task: string;
  completion_criteria: string;
  outputs: string[];
  depends_on: string[];
}

export interface SwarmCounts {
  total?: number;
  active?: number;
  queued?: number;
  waiting?: number;
  running?: number;
  succeeded?: number;
  failed?: number;
  cancelled?: number;
  skipped?: number;
}

export interface SwarmDeliverable {
  name: string;
  bytes?: number;
  sha256?: string;
}

export interface SwarmHandoff {
  status?: string;
  summary?: string;
}

export interface SwarmMemberRecord {
  name: string;
  slug?: string;
  role: string;
  stage?: number;
  status: string;
  live?: boolean;
  cancel_requested?: boolean;
  job_id?: string | null;
  depends_on?: string[];
  task?: string;
  completion_criteria?: string;
  outputs?: string[];
  elapsed_seconds?: number;
  error?: string | null;
  output?: string;
  handoff?: SwarmHandoff;
  deliverables?: SwarmDeliverable[];
}

export interface SwarmBoardMsg {
  seq?: number;
  id?: string;
  timestamp?: number;
  sender?: string;
  sender_role?: string;
  recipient?: string;
  kind?: string;
  content?: string;
}

export interface SwarmRecord {
  id: string;
  title: string;
  objective?: string;
  strategy?: string;
  status?: string;
  live?: boolean;
  legacy?: boolean;
  head_seq?: number;
  max_concurrent?: number | null;
  counts?: SwarmCounts;
  members?: SwarmMemberRecord[];
  board?: SwarmBoardMsg[];
}

export interface SwarmProjectRecord extends WorkspaceProject {
  id: string;
  swarm_mode?: string;
  swarms?: SwarmRecord[];
}

// i18n-technical-start: TypeScript swarm extension context interface
export interface SwarmContext extends Omit<WorkspaceExtensionContext, "project" | "refreshProject"> {
  hosted?: boolean;
  project: () => SwarmProjectRecord | null;
  refreshProject: (projectId: string) => Promise<unknown>;
  setSwarmMode?: (mode: SwarmMode) => Promise<void>;
}
// i18n-technical-end

export interface WorkspaceSwarmApi {
  init(options: SwarmContext): void;
  render(project: SwarmProjectRecord | null | undefined): void;
  updateDetail(options?: { force?: boolean }): Promise<void>;
  openLaunchDialog(): void;
}

// i18n-technical-start: swarm strategies, retryable states, board kind sanitizer, and templates
export const KNOWN_SWARM_STRATEGIES = new Set<SwarmStrategy>([
  "parallel_explore",
  "adversarial_verify",
  "divide_and_conquer",
  "custom",
]);

export const SWARM_RETRYABLE_STATUSES = new Set([
  "failed",
  "cancelled",
  "timed_out",
  "interrupted",
  "skipped",
  "blocked",
]);

const KNOWN_BOARD_KINDS = new Set([
  "brief",
  "finding",
  "handoff",
  "steering",
  "alert",
  "message",
  "question",
]);

export function sanitizeBoardKind(raw: string | null | undefined): string {
  const token = String(raw || "finding").trim().toLowerCase();
  if (KNOWN_BOARD_KINDS.has(token)) return token;
  const cleaned = token.replace(/[^a-z0-9_-]/g, "-").replace(/^-+|-+$/g, "");
  return cleaned || "finding";
}

export function nextWorkerIndex(members: readonly SwarmDraftMember[]): number {
  const used = new Set<number>();
  for (const m of members) {
    const nameMatch = String(m.name || "").match(/(\d+)\s*$/);
    if (nameMatch) used.add(Number(nameMatch[1]));
    for (const out of m.outputs || []) {
      const outMatch = String(out).match(/^worker_(\d+)\.md$/i);
      if (outMatch) used.add(Number(outMatch[1]));
    }
  }
  let idx = Math.max(1, members.length + 1);
  while (used.has(idx)) idx += 1;
  return idx;
}

export function presetTemplates(strategy: SwarmStrategy | string): SwarmDraftMember[] {
  if (strategy === "adversarial_verify") {
    return [
      {
        name: "Solver",
        role: "solver",
        task: "Derive the solution or build the numerical model and record key observables.",
        completion_criteria: "Produce solution.md and metrics.json with reproducible checks.",
        outputs: ["solution.md", "metrics.json"],
        depends_on: [],
      },
      {
        name: "Falsifier",
        role: "falsifier",
        task: "Search for edge cases, boundary violations, or counterexamples to the claim.",
        completion_criteria: "Produce falsification.md documenting adversarial probes and results.",
        outputs: ["falsification.md"],
        depends_on: [],
      },
      {
        name: "Verifier",
        role: "verifier",
        task: "Independently audit Solver and Falsifier outputs and write a verdict.",
        completion_criteria: "Produce verdict.md citing checks and any unresolved gaps.",
        outputs: ["verdict.md"],
        depends_on: ["Solver", "Falsifier"],
      },
    ];
  }
  if (strategy === "divide_and_conquer") {
    return [
      {
        name: "Branch A",
        role: "analyst",
        task: "Investigate the first sub-problem or parameter regime independently.",
        completion_criteria: "Produce branch_a.json with measured results.",
        outputs: ["branch_a.json"],
        depends_on: [],
      },
      {
        name: "Branch B",
        role: "analyst",
        task: "Investigate the second sub-problem or parameter regime independently.",
        completion_criteria: "Produce branch_b.json with measured results.",
        outputs: ["branch_b.json"],
        depends_on: [],
      },
      {
        name: "Synthesizer",
        role: "synthesizer",
        task: "Combine the branch outputs into a unified comparison report.",
        completion_criteria: "Produce synthesis.md comparing both branches quantitatively.",
        outputs: ["synthesis.md"],
        depends_on: ["Branch A", "Branch B"],
      },
    ];
  }
  return [
    {
      name: "Explorer A",
      role: "explorer",
      task: "Try a direct analytic or primary numerical approach.",
      completion_criteria: "Save findings and verification script output in approach_a.md.",
      outputs: ["approach_a.md"],
      depends_on: [],
    },
    {
      name: "Explorer B",
      role: "explorer",
      task: "Try an independent alternative method or formulation to cross-check the problem.",
      completion_criteria: "Save alternative findings and diagnostics in approach_b.md.",
      outputs: ["approach_b.md"],
      depends_on: [],
    },
    {
      name: "Synthesizer",
      role: "synthesizer",
      task: "Compare Explorer A and Explorer B results and resolve any discrepancies.",
      completion_criteria: "Produce comparison.md summarizing agreements, differences, and next steps.",
      outputs: ["comparison.md"],
      depends_on: ["Explorer A", "Explorer B"],
    },
  ];
}
// i18n-technical-end
