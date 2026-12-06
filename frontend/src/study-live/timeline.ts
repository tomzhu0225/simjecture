import {
  DONE_WORKER_STATUSES,
  OPTIMISTIC_TTL_MS,
  isWorkerActive,
  parseTimestampMs,
  sentenceCase,
  steeringMessages,
} from "./state.ts";
import type {
  CampaignUiState,
  ComposerTargetSpec,
  StudyLiveData,
  StudyLiveState,
  StudySwarmCounts,
  StudySwarmMember,
  StudyTimelineItem,
  TimelinePack,
} from "./types.ts";

function trimTrailingColon(text: string): string {
  return text.replace(/[:\uff1a]\s*$/, "").trim();
}

export function resolveNowMessage(
  live: StudyLiveState | null | undefined,
  status: string,
): unknown {
  const info = live?.now || null;
  const code = info?.code || "";
  const detail = String(info?.detail || live?.activity || "").trim();

  if (code === "running_experiments") {
    const count = Number(info?.active_experiments || 1);
    return SimjectureI18n.live(() => {
      const msg =
        count === 1
          ? SimjectureI18n.t("workspace.studyLive.nowRunningExperimentOne", { detail })
          : SimjectureI18n.t("workspace.studyLive.nowRunningExperiments", { count, detail });
      return detail ? msg : trimTrailingColon(msg);
    });
  }
  if (code === "swarm_active") {
    const count = Number(info?.active_swarm_workers || live?.swarm?.counts?.active || 0);
    return SimjectureI18n.live(() => {
      const msg =
        typeof SimjectureI18n.plural === "function"
          ? SimjectureI18n.plural(
              count,
              "workspace.studyLive.nowSwarmActive.one",
              "workspace.studyLive.nowSwarmActive.other",
              { count, detail },
            )
          : SimjectureI18n.t("workspace.studyLive.nowSwarmActive", { count, detail });
      return detail ? msg : trimTrailingColon(msg);
    });
  }
  if (code === "director_check") {
    return SimjectureI18n.live(() => {
      const msg = SimjectureI18n.t("workspace.studyLive.nowDirectorCheck", { detail });
      return detail ? msg : trimTrailingColon(msg);
    });
  }
  if (code === "drafting_report") {
    return SimjectureI18n.message("workspace.studyLive.nowDraftingReport");
  }
  if (code === "worker_wait") {
    return SimjectureI18n.message("workspace.studyLive.nowWorkerWait");
  }
  if (code === "provider_wait") {
    const providerDetail = detail || String(live?.provider_attention || "").trim();
    return SimjectureI18n.live(() => {
      const msg = SimjectureI18n.t("workspace.studyLive.nowProviderWait", {
        detail: providerDetail,
      });
      return providerDetail ? msg : trimTrailingColon(msg);
    });
  }
  if (code === "paused" || (!code && status === "paused")) {
    return SimjectureI18n.message("workspace.studyLive.nowPaused");
  }
  if (code === "interrupted" || (!code && status === "interrupted")) {
    return SimjectureI18n.live(() =>
      sentenceCase(SimjectureI18n.label("interrupted", "interrupted")),
    );
  }
  if (code === "completed" || (!code && status === "completed")) {
    return SimjectureI18n.message("workspace.studyLive.nowCompleted");
  }
  if (
    code === "stopped" ||
    code === "cancelled" ||
    (!code && (status === "stopped" || status === "cancelled"))
  ) {
    return SimjectureI18n.message("workspace.studyLive.nowStopped");
  }
  if (
    code === "failed" ||
    (!code && (status === "failed" || status === "completed_with_issues"))
  ) {
    return SimjectureI18n.message("workspace.studyLive.nowFailed");
  }
  if (code === "budget_exhausted" || (!code && status === "budget_exhausted")) {
    return SimjectureI18n.message("workspace.studyLive.nowBudgetExhausted");
  }
  if (detail) {
    return SimjectureI18n.message("workspace.studyLive.nowLeadActive", { detail });
  }
  return SimjectureI18n.message("workspace.studyLive.nowIdle");
}

function normalizeMsg(value: unknown): string {
  return String(value || "").trim().replace(/\s+/g, " ");
}

export function collectTimelineItems(
  data: StudyLiveData | null | undefined,
  uiState: CampaignUiState,
  hosted: boolean,
  nowMs: number = Date.now(),
): StudyTimelineItem[] {
  const live = data?.live || {};
  const steering = steeringMessages(data);
  let base: StudyTimelineItem[] = [];

  if (Array.isArray(live.timeline)) {
    base = [...live.timeline].reverse();
  } else {
    for (const exp of live.experiments || []) {
      base.push({
        id: `exp:${exp.id}`,
        kind: "experiment",
        timestamp: exp.started_at || exp.created_at || exp.finished_at || "",
        status: exp.status || "queued",
        title: exp.purpose || exp.key || exp.id || "",
        data: exp as unknown as Record<string, unknown>,
      });
    }
    for (const d of live.director_decisions || []) {
      base.push({
        id: `dir:${d.id || d.created_at || base.length}`,
        kind: "director",
        timestamp: d.created_at || "",
        status: d.decision || "continue",
        title: d.next_action || d.rationale || "",
        data: d as unknown as Record<string, unknown>,
      });
    }
    if (!hosted) {
      for (const sw of live.swarm?.swarms || []) {
        if (!sw?.id) continue;
        base.push({
          id: `swarm:${sw.id}`,
          kind: "swarm_event",
          timestamp: sw.updated_at || sw.finished_at || sw.created_at || "",
          status: sw.status || "running",
          title: sw.title || sw.id,
          data: {
            event_type: "lifecycle",
            swarm_id: sw.id,
            swarm_title: sw.title,
            counts: sw.counts,
          },
        });
      }
      for (const imp of live.swarm_imports || []) {
        base.push({
          id: `imp:${imp.id || base.length}`,
          kind: "swarm_import",
          timestamp: imp.imported_at || "",
          status: "verified",
          title: imp.artifact || "",
          data: imp as unknown as Record<string, unknown>,
        });
      }
    }
    for (const g of steering) {
      base.push({
        id: `guid:${g.id || g.request_key || g.created_at || base.length}`,
        kind: "guidance",
        timestamp: g.created_at || "",
        status: g.delivered_at ? "applied" : "queued",
        title: g.message || "",
        data: g as unknown as Record<string, unknown>,
      });
    }
  }

  if (hosted) {
    base = base.filter((item) => item.kind !== "swarm_event" && item.kind !== "swarm_import");
  } else {
    const lifecycleSwarms = new Set<string>();
    for (const item of base) {
      if (item.kind === "swarm_event" && item.data?.event_type !== "board" && !item.data?.sender) {
        const sid = typeof item.data?.swarm_id === "string" ? item.data.swarm_id : "";
        if (sid) lifecycleSwarms.add(sid);
      }
    }
    const seenBoardOnlySwarms = new Set<string>();
    const filtered: StudyTimelineItem[] = [];
    for (const item of base) {
      if (item.kind === "swarm_event" && (item.data?.event_type === "board" || item.data?.sender)) {
        const sid = typeof item.data?.swarm_id === "string" ? item.data.swarm_id : "";
        if (!sid || lifecycleSwarms.has(sid) || seenBoardOnlySwarms.has(sid)) continue;
        seenBoardOnlySwarms.add(sid);
        filtered.push({
          id: `swarm:${sid}`,
          kind: "swarm_event",
          timestamp: item.timestamp,
          status: "running",
          title: typeof item.data?.swarm_title === "string" ? item.data.swarm_title : sid,
          data: {
            event_type: "lifecycle",
            swarm_id: sid,
            swarm_title: item.data?.swarm_title,
          },
        });
        continue;
      }
      filtered.push(item);
    }
    base = filtered;
  }

  const seenKeys = new Set<string>();
  const keylessServerGuidance: Array<{ msg: string; ms: number | null }> = [];
  for (const item of base) {
    if (item.kind !== "guidance") continue;
    const rk = typeof item.data?.request_key === "string" ? item.data.request_key : "";
    if (rk) {
      seenKeys.add(rk);
    } else {
      const msg = normalizeMsg(item.data?.message ?? item.title);
      if (msg) {
        keylessServerGuidance.push({
          msg,
          ms: parseTimestampMs(item.data?.created_at ?? item.timestamp),
        });
      }
    }
  }
  for (const g of steering) {
    if (g.request_key) {
      seenKeys.add(g.request_key);
    } else {
      const msg = normalizeMsg(g.message);
      if (msg) {
        keylessServerGuidance.push({ msg, ms: parseTimestampMs(g.created_at) });
      }
    }
  }

  uiState.optimisticGuidance = uiState.optimisticGuidance.filter((opt) => {
    const rk = typeof opt.data?.request_key === "string" ? opt.data.request_key : "";
    if (rk && seenKeys.has(rk)) return false;
    const optMs = opt._optimisticAt ?? parseTimestampMs(opt.data?.created_at ?? opt.timestamp);
    if (optMs != null && nowMs - optMs > OPTIMISTIC_TTL_MS) return false;
    const optMsg = normalizeMsg(opt.data?.message ?? opt.title);
    if (optMsg && keylessServerGuidance.length) {
      const matchedKeyless = keylessServerGuidance.some(
        (srv) => srv.msg === optMsg && (optMs == null || srv.ms == null || srv.ms >= optMs - 5000),
      );
      if (matchedKeyless) return false;
    }
    return true;
  });

  const combined = [...base, ...uiState.optimisticGuidance];
  return combined
    .map((item, idx) => ({
      item,
      idx,
      ms: parseTimestampMs(item.timestamp),
      opt: Boolean(item._optimistic),
    }))
    .sort((a, b) => {
      if (a.opt !== b.opt) return a.opt ? 1 : -1;
      const am = a.ms ?? Number.POSITIVE_INFINITY;
      const bm = b.ms ?? Number.POSITIVE_INFINITY;
      if (am !== bm) return am - bm;
      return a.idx - b.idx;
    })
    .map((entry) => entry.item);
}

export function packTimelineItems(items: readonly StudyTimelineItem[]): TimelinePack[] {
  const packs: TimelinePack[] = [];
  for (const item of items) {
    const kind = String(item.kind || "");
    if (kind === "experiment") {
      const last = packs.at(-1);
      if (last && last.packKind === "runs") last.items.push(item);
      else packs.push({ packKind: "runs", items: [item] });
    } else if (kind === "swarm_event" || kind === "swarm_import") {
      const sid = typeof item.data?.swarm_id === "string" && item.data.swarm_id ? item.data.swarm_id : null;
      const last = packs.at(-1);
      const sameSwarm =
        Boolean(last && last.packKind === "swarm") &&
        ((sid !== null && last?.swarmId === sid) || (sid === null && last?.swarmId === null));
      if (sameSwarm && last) {
        last.items.push(item);
      } else {
        packs.push({ packKind: "swarm", swarmId: sid, items: [item] });
      }
    } else if (kind === "director") {
      packs.push({ packKind: "director", items: [item] });
    } else if (kind === "guidance") {
      packs.push({ packKind: "guidance", items: [item] });
    } else {
      packs.push({ packKind: "other", items: [item] });
    }
  }
  return packs;
}

export interface DirectorDecisionBadgeSpec {
  status: string;
  key: "ui.stop-replan" | "ui.finished-3" | "ui.continue-strategy";
}

export function resolveDirectorDecision(decision: string | null | undefined): DirectorDecisionBadgeSpec {
  const raw = String(decision || "continue");
  if (raw === "replan") return { status: "replan", key: "ui.stop-replan" };
  if (raw === "finish") return { status: "finish", key: "ui.finished-3" };
  return { status: raw, key: "ui.continue-strategy" };
}

export interface ClassifiedRunsPack {
  badgeStatus: string;
  onlyStatus: string;
  featured: StudyTimelineItem[];
}

const FAILED_RUN_STATUSES = new Set(["failed", "timed_out", "partial"]);
const STOPPED_RUN_STATUSES = new Set(["cancelled", "stopped", "interrupted"]);
const QUEUED_RUN_STATUSES = new Set(["queued", "waiting_deps", "blocked"]);
export const ANNOTATED_RUN_STATUSES = new Set([
  "running",
  "failed",
  "timed_out",
  "partial",
  "cancelled",
  "stopped",
  "interrupted",
  "queued",
  "waiting_deps",
  "blocked",
  "skipped",
]);

export function classifyRunsPack(items: readonly StudyTimelineItem[]): ClassifiedRunsPack {
  const running: StudyTimelineItem[] = [];
  const failed: StudyTimelineItem[] = [];
  const stopped: StudyTimelineItem[] = [];
  const queued: StudyTimelineItem[] = [];
  const rest: StudyTimelineItem[] = [];

  for (const item of items) {
    const st = String(item.data?.status || item.status || "queued");
    if (st === "running") running.push(item);
    else if (FAILED_RUN_STATUSES.has(st)) failed.push(item);
    else if (STOPPED_RUN_STATUSES.has(st)) stopped.push(item);
    else if (QUEUED_RUN_STATUSES.has(st)) queued.push(item);
    else rest.push(item);
  }

  const onlyStatus = String(items[0]?.data?.status || items[0]?.status || "queued");
  let badgeStatus: string;
  if (items.length === 1) {
    badgeStatus = onlyStatus;
  } else if (running.length) {
    badgeStatus = "running";
  } else if (failed.length) {
    badgeStatus = "failed";
  } else if (stopped.length) {
    badgeStatus = "stopped";
  } else if (queued.length) {
    badgeStatus = "queued";
  } else {
    badgeStatus = "completed";
  }

  const featured = [...running, ...failed, ...stopped, ...queued, ...rest.reverse()].slice(0, 3);
  return { badgeStatus, onlyStatus, featured };
}

export interface SwarmPackStats {
  total: number;
  done: number;
  active: number;
  stoppedCount: number;
  failedCount: number;
  badgeStatus: string;
}

export function computeSwarmPackStats(
  counts: StudySwarmCounts | null | undefined,
  members: readonly StudySwarmMember[],
): SwarmPackStats {
  const total = counts?.total ?? members.length ?? 0;
  const done =
    counts?.succeeded ??
    members.filter((m) => DONE_WORKER_STATUSES.has(String(m.status || ""))).length;
  const active =
    counts?.active ?? members.filter((m) => isWorkerActive(m)).length;
  const stoppedCount =
    counts?.stopped != null || counts?.cancelled != null
      ? (counts?.stopped || 0) + (counts?.cancelled || 0)
      : members.filter((m) => {
          const st = String(m.status || "");
          return st === "stopped" || st === "cancelled";
        }).length;
  const failedCount =
    counts?.failed ??
    members.filter((m) => String(m.status || "") === "failed").length;

  let badgeStatus: string;
  if (active > 0) badgeStatus = "running";
  else if (failedCount > 0) badgeStatus = "failed";
  else if (stoppedCount > 0) badgeStatus = "stopped";
  else if (total > 0 && done < total) badgeStatus = "partial";
  else badgeStatus = "completed";

  return { total, done, active, stoppedCount, failedCount, badgeStatus };
}

export interface TargetResolutionResult {
  target: string;
  fellBack: boolean;
  previousWorker: string | null;
  nextSpec: ComposerTargetSpec;
}

export function resolveComposerTarget(
  currentTarget: string,
  specs: readonly ComposerTargetSpec[],
): TargetResolutionResult {
  const exact = specs.find((s) => s.value === currentTarget);
  if (exact) {
    return { target: currentTarget, fellBack: false, previousWorker: null, nextSpec: exact };
  }
  const leadSpec = specs[0] || {
    value: "lead",
    key: "workspace.studyLive.targetLead",
    params: {},
  };
  if (currentTarget.startsWith("swarm:")) {
    const parts = currentTarget.split(":");
    const swarmId = parts[1] || "";
    const recipient = parts.slice(2).join(":") || "";
    const swarmAll = specs.find((s) => s.value === `swarm:${swarmId}:all`);
    if (swarmAll) {
      return {
        target: swarmAll.value,
        fellBack: true,
        previousWorker: recipient && recipient !== "all" ? recipient : swarmId,
        nextSpec: swarmAll,
      };
    }
    return {
      target: leadSpec.value,
      fellBack: true,
      previousWorker: recipient && recipient !== "all" ? recipient : swarmId || currentTarget,
      nextSpec: leadSpec,
    };
  }
  return {
    target: leadSpec.value,
    fellBack: Boolean(currentTarget && currentTarget !== leadSpec.value),
    previousWorker: currentTarget || null,
    nextSpec: leadSpec,
  };
}
