import type { SwarmWorker } from "../../types/api-workspace.d.ts";
import { apiRequest } from "../shared/api.ts";
import { action as sharedAction, el } from "../shared/dom.ts";
import { compactNumber, formatBytes } from "../shared/format.ts";
import { STUDY_ROOT_PREFIX } from "../shared/roots.ts";
import {
  ACTIVE_STUDY_STATUSES,
  ALL_SWARM_ROLES,
  DONE_WORKER_STATUSES,
  isActiveStudyStatus,
  isTerminalStudyStatus,
  isWorkerActive as sharedIsWorkerActive,
  swarmFilterBucket as sharedSwarmFilterBucket,
} from "../shared/swarm-model.ts";
import type { SwarmFilterBucket } from "../shared/swarm-model.ts";
import type {
  CampaignUiState,
  ConsoleCacheEntry,
  LiveExperiment,
  MountedRecord,
  SlotSignatures,
  StudyExperimentConsole,
  StudyLiveContext,
  StudyLiveData,
  StudyLiveState,
  StudyRightSlots,
  StudySlotName,
  StudySteeringMessage,
  StudySwarmMember,
  StudySwarmRecord,
  StudySwarmStatus,
  StudyTimelineItem,
} from "./types.ts";

export function isWorkerActive(member: StudySwarmMember | SwarmWorker | null | undefined): boolean {
  return sharedIsWorkerActive(member as SwarmWorker | null | undefined);
}

export function swarmFilterBucket(
  member: StudySwarmMember | SwarmWorker | null | undefined,
): SwarmFilterBucket {
  return sharedSwarmFilterBucket(member as SwarmWorker | null | undefined);
}

export {
  ACTIVE_STUDY_STATUSES,
  DONE_WORKER_STATUSES,
  compactNumber,
  el,
  formatBytes,
  isActiveStudyStatus,
  isTerminalStudyStatus,
};

export const FEEDBACK_TTL_MS = 6000;
export const AUTO_SCROLL_THRESHOLD_PX = 80;
export const OPTIMISTIC_TTL_MS = 60000;
const MAX_CAMPAIGN_STATES = 24;
const MAX_CONSOLE_CACHE_PER_CAMPAIGN = 40;

export const stateByCampaign = new Map<string, CampaignUiState>();
export const mountedContainers = new Map<HTMLElement, MountedRecord>();
let globalListenersReady = false;

export interface StudyLiveUpdateHandlers {
  renderCampaign: (campaign: string) => void;
  renderSlot: (campaign: string, slot: StudySlotName) => void;
  renderStream: (campaign: string) => void;
  patchComposerFeedback: (campaign: string) => void;
  patchConsole: (campaign: string, expId: string) => void;
}

let updateHandlers: StudyLiveUpdateHandlers | null = null;

export function registerUpdateHandlers(handlers: StudyLiveUpdateHandlers): void {
  updateHandlers = handlers;
}

export function createEmptySlotSigs(): SlotSignatures {
  return {
    headerSig: "",
    streamSig: "",
    studySig: "",
    swarmSig: "",
    runsSig: "",
    resultsSig: "",
  };
}

export function resetCampaignSigs(uiState: CampaignUiState): void {
  uiState.slotSigs = createEmptySlotSigs();
  uiState.dirtySlots.clear();
}

const KNOWN_SWARM_ROLES: readonly string[] = ALL_SWARM_ROLES;

export function statusLabelUpper(status: string | null | undefined): unknown {
  const raw = String(status || "starting");
  const fallback = raw.replaceAll("_", " ").toUpperCase();
  return SimjectureI18n.live(() => SimjectureI18n.label(raw, fallback).toUpperCase());
}

export function statusLabel(status: string | null | undefined): unknown {
  const raw = String(status || "queued");
  const fallback = raw.replaceAll("_", " ");
  return SimjectureI18n.live(() => SimjectureI18n.label(raw, fallback));
}

export function feasibilityLabel(value: string | null | undefined): string {
  const raw = String(value || "unknown");
  return SimjectureI18n.label(raw, raw.replaceAll("_", " "));
}

export function roleLabel(role: string | null | undefined): unknown {
  if (!role) return "";
  if (KNOWN_SWARM_ROLES.includes(role)) {
    return SimjectureI18n.message(`workspace.swarm.role.${role}`);
  }
  return statusLabel(role);
}

export function truncateText(text: unknown, maxLen: number): string {
  const clean = String(text || "").trim().replace(/\s+/g, " ");
  if (clean.length <= maxLen) return clean;
  return `${clean.slice(0, Math.max(1, maxLen - 1)).trimEnd()}\u2026`;
}

export function sentenceCase(text: unknown): string {
  const clean = String(text || "");
  return clean ? clean.charAt(0).toUpperCase() + clean.slice(1) : "";
}

export function extractFirstSentence(text: unknown, maxLen = 150): string {
  const clean = String(text || "").trim().replace(/\s+/g, " ");
  if (!clean) return "";
  const match = clean.match(/^.+?(?:[.!?](?=\s|$)|[\u3002\uff01\uff1f])/);
  const first = match ? match[0].trim() : clean;
  return truncateText(first, maxLen);
}

export function pathBasename(path: unknown): string {
  const clean = String(path || "").replace(/\/+$/, "");
  const idx = clean.lastIndexOf("/");
  return idx >= 0 ? clean.slice(idx + 1) : clean;
}

export function summarizeMarkdownPreview(markdown: unknown, maxLen = 280): string {
  const plain = String(markdown || "")
    .replace(/```[\s\S]*?```/g, " ")
    .replace(/`([^`]+)`/g, "$1")
    .replace(/!\[[^\]]*\]\([^)]*\)/g, " ")
    .replace(/\[([^\]]+)\]\([^)]*\)/g, "$1")
    .replace(/^#{1,6}\s+/gm, "")
    .replace(/^>+\s*/gm, "")
    .replace(/(^|\s)[*_~]+|[*_~]+(?=\s|$)/g, "$1")
    .replace(/\s+/g, " ")
    .trim();
  return truncateText(plain, maxLen);
}

// i18n-technical-start: numeric duration and locale clock formatting helpers
export function formatStudyDuration(seconds: unknown): string {
  const value = Math.max(0, Number(seconds) || 0);
  if (value < 9.95 && value !== Math.floor(value)) {
    return `${value.toFixed(1)}s`;
  }
  const totalSec = Math.max(0, Math.round(value));
  if (totalSec < 60) return `${totalSec}s`;
  if (totalSec < 3600) {
    const m = Math.floor(totalSec / 60);
    const s = totalSec % 60;
    return s ? `${m}m ${s}s` : `${m}m`;
  }
  const h = Math.floor(totalSec / 3600);
  const m = Math.floor((totalSec % 3600) / 60);
  return m ? `${h}h ${m}m` : `${h}h`;
}
// i18n-technical-end

export function parseTimestampMs(ts: unknown): number | null {
  if (ts == null || ts === "") return null;
  if (typeof ts === "number" && Number.isFinite(ts)) {
    return ts > 1e12 ? ts : ts * 1000;
  }
  const str = String(ts).trim();
  if (!str) return null;
  if (/^\d+(?:\.\d+)?$/.test(str)) {
    const num = Number(str);
    if (Number.isFinite(num)) return num > 1e12 ? num : num * 1000;
  }
  const parsed = Date.parse(str);
  return Number.isFinite(parsed) ? parsed : null;
}

function activeLocale(): string | undefined {
  return globalThis.SimjectureI18n?.getLanguage?.() || undefined;
}

// i18n-technical-start: locale time options and study file path allowlist
export function formatClock(ts: unknown): string {
  const ms = parseTimestampMs(ts);
  if (ms == null) return "";
  return new Date(ms).toLocaleTimeString(activeLocale(), { hour: "2-digit", minute: "2-digit" });
}

export function formatShortTime(ts: unknown): string {
  const ms = parseTimestampMs(ts);
  if (ms == null) return "";
  return new Date(ms).toLocaleTimeString(activeLocale(), {
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
  });
}

export function formatDateTime(ts: unknown): string {
  const ms = parseTimestampMs(ts);
  if (ms == null) return "";
  return new Date(ms).toLocaleString(activeLocale());
}

export function artifactHref(campaign: string, path: string): string {
  return `/api/artifact?campaign=${encodeURIComponent(campaign)}&path=${encodeURIComponent(path)}`;
}

const STUDY_EXPERIMENTS_DIR = "experiments";
const STUDY_WORKSPACE_DIR = "workspace";
const INLINE_STUDY_TOP_FILES = new Set([
  "RESULTS_INDEX.md",
  "STUDY_LEDGER.md",
  "claim_summary.md",
  "report.md",
  "research_report.json",
]);
const INLINE_STUDY_DIR_PREFIXES = new Set([
  "research",
  "workspace",
  "swarm_results",
  "figures",
  "plots",
  "paper",
  "artifacts",
  "deliverables",
]);
// i18n-technical-end

export function normalizeStudyRelPath(relPath: unknown): string {
  if (typeof relPath !== "string") return "";
  const trimmed = relPath.trim().replaceAll("\\", "/");
  if (!trimmed || trimmed.includes("\0") || trimmed.startsWith("/")) return "";
  const stripped = trimmed.replace(/^(?:\.\/)+/, "");
  if (!stripped) return "";
  const parts = stripped.split("/");
  if (
    parts.some(
      (seg) => !seg || seg === "." || seg === ".." || seg.startsWith(".") || seg === "__pycache__",
    )
  ) {
    return "";
  }
  return parts.join("/");
}

export function isInlineViewableStudyPath(relPath: unknown): boolean {
  const clean = normalizeStudyRelPath(relPath);
  if (!clean) return false;
  const parts = clean.split("/");
  if (parts[parts.length - 1].toLowerCase().endsWith(".pid")) return false;
  if (INLINE_STUDY_TOP_FILES.has(clean)) return true;
  if (parts.length >= 2 && INLINE_STUDY_DIR_PREFIXES.has(parts[0])) return true;
  return (
    parts.length >= 4 &&
    parts[0] === STUDY_EXPERIMENTS_DIR &&
    parts[2] === STUDY_WORKSPACE_DIR
  );
}

export function bindInlineStudyFileLink(
  link: HTMLAnchorElement,
  campaign: string,
  relPath: string,
  rightSlots: StudyRightSlots | null | undefined,
  ctx: StudyLiveContext | null | undefined,
): boolean {
  const clean = normalizeStudyRelPath(relPath);
  if (!clean || ctx?.hosted || !isInlineViewableStudyPath(clean)) return false;
  const studyRoot = `${STUDY_ROOT_PREFIX}${campaign}`;
  link.dataset.viewFile = clean;
  link.dataset.viewRoot = studyRoot;
  link.addEventListener("click", (event) => {
    if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey || event.button !== 0) {
      return;
    }
    if (typeof window.WorkspaceFiles?.open !== "function") return;
    event.preventDefault();
    openRightTab(rightSlots, "files", ctx);
    window.WorkspaceFiles.open(clean, { source: "files", root: studyRoot });
  });
  return true;
}

export function safeHref(url: unknown, fallback: string): string {
  if (typeof url !== "string") return fallback;
  const trimmed = url.trim();
  if (!trimmed) return fallback;
  if (trimmed.startsWith("#")) return trimmed;
  if (trimmed.startsWith("/") && !trimmed.startsWith("//")) return trimmed;
  try {
    const parsed = new URL(trimmed);
    if (parsed.protocol === "http:" || parsed.protocol === "https:") return trimmed;
  } catch {
    // Ignore malformed URLs.
  }
  return fallback;
}

export function steeringMessages(data: StudyLiveData | null | undefined): StudySteeringMessage[] {
  const s = data?.steering;
  if (Array.isArray(s)) return s;
  if (s && Array.isArray(s.messages)) return s.messages;
  return [];
}

export function capBadgeMessage(
  liveSwarm: StudySwarmStatus | null | undefined,
  swarmPolicy: { effective_max_workers?: number | null } | null | undefined,
): unknown {
  const cap = liveSwarm?.effective_max_workers ?? swarmPolicy?.effective_max_workers;
  if (cap === 0) return SimjectureI18n.message("monitor.swarmPausedBadge");
  if (cap != null) return SimjectureI18n.message("monitor.swarmCapBadge", { cap });
  return SimjectureI18n.message("monitor.swarmUncappedBadge");
}

export function hasSwarmSurface(live: StudyLiveState | null | undefined, hosted?: boolean): boolean {
  if (hosted) return false;
  const sw = live?.swarm;
  return Boolean(
    sw?.enabled ||
      (sw?.counts?.total || 0) > 0 ||
      (sw?.swarms?.length || 0) > 0 ||
      live?.swarm_policy?.enabled,
  );
}

export function findActiveSwarm(
  liveSwarm: StudySwarmStatus | null | undefined,
  preferredId?: string | null,
): StudySwarmRecord | null {
  const swarms = liveSwarm?.swarms || [];
  const isSwarmActive = (s: StudySwarmRecord | null | undefined): boolean =>
    Boolean(
      s &&
        (s.status === "running" ||
          (s.counts?.active || 0) > 0 ||
          (s.members || []).some((m) => isWorkerActive(m))),
    );
  const preferred = swarms.find((s) => s.id === preferredId && isSwarmActive(s));
  return preferred || swarms.find(isSwarmActive) || null;
}

export function autoSizeTextarea(textarea: HTMLTextAreaElement | null): void {
  if (!textarea) return;
  textarea.style.height = "auto";
  const next = Math.min(Math.max(textarea.scrollHeight || 36, 36), 112);
  textarea.style.height = `${next}px`;
}

export function bindDisclosureState(
  details: HTMLDetailsElement,
  key: string,
  uiState: CampaignUiState,
  defaultOpen = false,
): HTMLDetailsElement {
  details.dataset.key = key;
  details.open = defaultOpen ? !uiState.closedDetails.has(key) : uiState.openDetails.has(key);
  details.addEventListener("toggle", () => {
    if (defaultOpen) {
      if (details.open) uiState.closedDetails.delete(key);
      else uiState.closedDetails.add(key);
    } else if (details.open) {
      uiState.openDetails.add(key);
    } else {
      uiState.openDetails.delete(key);
    }
  });
  return details;
}

export function openRightTab(
  rightSlots: StudyRightSlots | null | undefined,
  tabName: string,
  ctx: StudyLiveContext | null | undefined,
): void {
  if (typeof rightSlots?.selectTab === "function") {
    rightSlots.selectTab(tabName);
  } else {
    ctx?.onOpenInspector?.();
  }
  const campaign = ctx?.study?.campaign;
  if (campaign && (tabName === "study" || tabName === "swarm" || tabName === "simulations")) {
    updateHandlers?.renderSlot(campaign, tabName);
  }
}

export function runLockedAction(
  uiState: CampaignUiState,
  actionKey: string,
  button: HTMLButtonElement,
  ctx: StudyLiveContext,
  fn: () => Promise<void> | void,
): void {
  if (uiState.pendingActions.has(actionKey)) return;
  const run = async (): Promise<void> => {
    uiState.pendingActions.add(actionKey);
    button.disabled = true;
    try {
      await fn();
    } finally {
      uiState.pendingActions.delete(actionKey);
      if (button.isConnected) {
        button.disabled = Boolean(ctx.readonly);
      }
    }
  };
  if (typeof ctx.action === "function") {
    void ctx.action(button, run);
  } else {
    void sharedAction(button, run, () => Boolean(ctx.readonly));
  }
}

export function getCampaignState(campaign: string): CampaignUiState {
  const existing = stateByCampaign.get(campaign);
  if (existing) {
    // Refresh insertion order for LRU eviction.
    stateByCampaign.delete(campaign);
    stateByCampaign.set(campaign, existing);
    return existing;
  }
  const entry: CampaignUiState = {
    selectedExperimentId: null,
    consoleCache: new Map(),
    consoleGen: 0,
    swarmTab: "agents",
    swarmFilter: "all",
    selectedSwarmId: null,
    stageOpenOverrides: new Map(),
    openDetails: new Set(),
    closedDetails: new Set(),
    streamMounted: false,
    forceScrollBottom: false,
    composerDraft: "",
    composerTarget: "lead",
    composerCaret: null,
    composerFocused: false,
    composerSubmitting: false,
    composerError: "",
    inlineFeedback: null,
    optimisticGuidance: [],
    pendingActions: new Set(),
    remoteArtifactSelection: new Map(),
    slotSigs: createEmptySlotSigs(),
    dirtySlots: new Set(),
    resultsCache: { sig: "", rendered: false },
  };
  stateByCampaign.set(campaign, entry);
  if (stateByCampaign.size > MAX_CAMPAIGN_STATES) {
    const active = new Set([...mountedContainers.values()].map((r) => r.campaign));
    for (const key of stateByCampaign.keys()) {
      if (stateByCampaign.size <= MAX_CAMPAIGN_STATES) break;
      if (key === campaign || active.has(key)) continue;
      const old = stateByCampaign.get(key);
      if (old) cleanupCampaignConsoleCache(old);
      if (old?.inlineFeedback?.timer) clearTimeout(old.inlineFeedback.timer);
      stateByCampaign.delete(key);
    }
  }
  return entry;
}

export function pruneDisconnectedContainers(): void {
  for (const [host] of [...mountedContainers.entries()]) {
    if (!host.isConnected) {
      mountedContainers.delete(host);
    }
  }
}

export function ensureGlobalListeners(): void {
  if (globalListenersReady || typeof document === "undefined") return;
  globalListenersReady = true;
  document.addEventListener(
    "focusin",
    (event) => {
      const target = event.target as HTMLElement | null;
      const centerEl = (target?.closest?.(".study-live-center") ||
        target?.closest?.(".study-live-composer")) as HTMLElement | null;
      const activeCampaign =
        centerEl && target?.classList?.contains?.("study-live-composer-input")
          ? centerEl.dataset.campaign || null
          : null;
      for (const [campaign, st] of stateByCampaign.entries()) {
        st.composerFocused = campaign === activeCampaign;
      }
    },
    true,
  );
  document.addEventListener(
    "focusout",
    (event) => {
      const target = event.target as HTMLElement | null;
      if (!target?.classList?.contains?.("study-live-composer-input")) return;
      const centerEl = target.closest?.(".study-live-center") as HTMLElement | null;
      const campaign = centerEl?.dataset.campaign;
      if (campaign) {
        const st = stateByCampaign.get(campaign);
        if (st) st.composerFocused = false;
      }
    },
    true,
  );
  document.addEventListener(
    "pointerdown",
    (event) => {
      const target = event.target as HTMLElement | null;
      if (!target?.closest?.(".study-live-composer")) {
        for (const st of stateByCampaign.values()) st.composerFocused = false;
      }
    },
    true,
  );
  if (typeof window !== "undefined") {
    window.addEventListener("blur", () => {
      for (const st of stateByCampaign.values()) st.composerFocused = false;
    });
  }
}

export function cleanupCampaignConsoleCache(uiState: CampaignUiState): void {
  uiState.consoleGen += 1;
  for (const [expId, entry] of [...uiState.consoleCache.entries()]) {
    if (entry.controller) {
      try {
        entry.controller.abort();
      } catch {
        // Ignore already-aborted controller.
      }
      entry.controller = null;
    }
    if (entry.loading) {
      uiState.consoleCache.delete(expId);
    }
  }
}

function isExperimentActiveStatus(status: string | null | undefined): boolean {
  const s = String(status || "");
  return s === "running" || s === "queued" || s === "starting" || s === "waiting_deps";
}

export function needsConsoleRevalidation(
  cached: ConsoleCacheEntry | undefined,
  exp: LiveExperiment | null | undefined,
): boolean {
  if (!cached) return true;
  if (cached.loading) return false;
  if (!exp) return false;
  const nextStatus = String(exp.status || "");
  const nextFinished = exp.finished_at ?? null;
  if (cached.status && isExperimentActiveStatus(cached.status) && !isExperimentActiveStatus(nextStatus)) {
    return true;
  }
  if (nextFinished != null && cached.finishedAt !== nextFinished) {
    return true;
  }
  return false;
}

let consoleReqSeq = 0;

export async function fetchExperimentConsole(
  campaign: string,
  expId: string,
  ctx: StudyLiveContext,
  force = false,
  expMeta?: LiveExperiment | null,
): Promise<void> {
  const uiState = getCampaignState(campaign);
  const prev = uiState.consoleCache.get(expId);
  if (!force && prev && (prev.loading || (prev.data && !prev.error && !needsConsoleRevalidation(prev, expMeta)))) {
    return;
  }
  if (prev?.controller) {
    try {
      prev.controller.abort();
    } catch {
      // Ignore abort errors.
    }
  }
  const gen = uiState.consoleGen;
  const seq = ++consoleReqSeq;
  const controller = typeof AbortController !== "undefined" ? new AbortController() : null;
  uiState.consoleCache.set(expId, {
    loading: true,
    data: prev?.data || null,
    error: null,
    status: expMeta?.status ?? prev?.status,
    finishedAt: expMeta?.finished_at ?? prev?.finishedAt ?? null,
    seq,
    controller,
  });
  if (uiState.consoleCache.size > MAX_CONSOLE_CACHE_PER_CAMPAIGN) {
    for (const key of uiState.consoleCache.keys()) {
      if (uiState.consoleCache.size <= MAX_CONSOLE_CACHE_PER_CAMPAIGN) break;
      if (key === expId || key === uiState.selectedExperimentId) continue;
      const old = uiState.consoleCache.get(key);
      if (old?.loading) continue;
      uiState.consoleCache.delete(key);
    }
  }
  updateHandlers?.patchConsole(campaign, expId);

  try {
    const url = `study-experiment?id=${encodeURIComponent(campaign)}&experiment=${encodeURIComponent(expId)}`;
    const reqOpts = controller ? { signal: controller.signal } : undefined;
    const payload =
      typeof ctx.api === "function"
        ? await ctx.api<StudyExperimentConsole>(url, undefined, reqOpts)
        : await apiRequest<StudyExperimentConsole>(url, undefined, reqOpts);
    const cur = uiState.consoleCache.get(expId);
    if (controller?.signal.aborted || uiState.consoleGen !== gen || cur?.seq !== seq) return;
    uiState.consoleCache.set(expId, {
      loading: false,
      data: payload,
      error: null,
      status: payload?.status ?? expMeta?.status ?? prev?.status,
      finishedAt: expMeta?.finished_at ?? prev?.finishedAt ?? null,
      seq,
      controller: null,
    });
  } catch (error) {
    const cur = uiState.consoleCache.get(expId);
    if (controller?.signal.aborted || uiState.consoleGen !== gen || cur?.seq !== seq) return;
    if (error && typeof error === "object" && (error as { name?: string }).name === "AbortError") {
      return;
    }
    uiState.consoleCache.set(expId, {
      loading: false,
      data: prev?.data || null,
      error: error instanceof Error ? error.message : String(error),
      status: expMeta?.status ?? prev?.status,
      finishedAt: expMeta?.finished_at ?? prev?.finishedAt ?? null,
      seq,
      controller: null,
    });
  }
  updateHandlers?.patchConsole(campaign, expId);
}

export function setInlineFeedback(campaign: string, message: unknown): void {
  const uiState = getCampaignState(campaign);
  if (uiState.inlineFeedback?.timer) {
    clearTimeout(uiState.inlineFeedback.timer);
  }
  const timer = setTimeout(() => {
    const cur = stateByCampaign.get(campaign);
    if (cur?.inlineFeedback?.timer === timer) {
      cur.inlineFeedback = null;
      updateHandlers?.patchComposerFeedback(campaign);
    }
  }, FEEDBACK_TTL_MS);
  uiState.inlineFeedback = { text: message, at: Date.now(), timer };
  updateHandlers?.patchComposerFeedback(campaign);
}

export function triggerSlotRender(campaign: string, slot: StudySlotName): void {
  updateHandlers?.renderSlot(campaign, slot);
}

export function triggerStreamRender(campaign: string): void {
  updateHandlers?.renderStream(campaign);
}

export function rerenderCampaign(campaign: string): void {
  updateHandlers?.renderCampaign(campaign);
}

function safeJson(value: unknown): string {
  try {
    return JSON.stringify(value) ?? "";
  } catch {
    return String(Date.now());
  }
}

function timeChipKind(live: StudyLiveState | null | undefined, terminal: boolean): string {
  if (!terminal) {
    if (live?.remaining === null) return "unlimited";
    if (typeof live?.remaining === "number") return "remaining";
    return "none";
  }
  return typeof live?.elapsed === "number" && live.elapsed > 0 ? "elapsed" : "none";
}

function stripVolatileNow(now: StudyLiveState["now"]): Record<string, unknown> | null {
  if (!now || typeof now !== "object") return null;
  const { updated_at: _updatedAt, ...rest } = now;
  return rest;
}

function stripVolatileBudgetControl(
  budget: StudyLiveState["budget_control"],
): Record<string, unknown> | null {
  if (!budget || typeof budget !== "object") return null;
  const { remaining_seconds: remaining, ...rest } = budget as Record<string, unknown>;
  return {
    ...rest,
    has_remaining_seconds: typeof remaining === "number" ? remaining > 0 : null,
  };
}

function stripVolatileTimelineItem(item: StudyTimelineItem): StudyTimelineItem {
  if (!item?.data || typeof item.data !== "object" || !("elapsed_seconds" in item.data)) {
    return item;
  }
  const { elapsed_seconds: _elapsed, ...restData } = item.data;
  return { ...item, data: restData };
}

export function computeHeaderSig(ctx: StudyLiveContext, status: string): string {
  const live = ctx.data?.live;
  const snap = ctx.data?.snapshot;
  return safeJson([
    ctx.study.campaign,
    status,
    Boolean(ctx.study.external_cli),
    timeChipKind(live, isTerminalStudyStatus(status)),
    live?.budget_control?.deadline ?? snap?.snapshot?.deadline ?? null,
    live?.usage ?? null,
    live?.usage_details ?? null,
  ]);
}

export function computeResultsSig(campaign: string, results: string | null | undefined): string {
  if (!results) return `${campaign}:empty`;
  let hash = 2166136261;
  for (let i = 0; i < results.length; i += 1) {
    hash ^= results.charCodeAt(i);
    hash = Math.imul(hash, 16777619);
  }
  return `${campaign}:${results.length}:${(hash >>> 0).toString(36)}`;
}

export function computeStreamSig(
  ctx: StudyLiveContext,
  uiState: CampaignUiState,
  status: string,
  items: readonly StudyTimelineItem[],
): string {
  const live = ctx.data?.live;
  const report = ctx.data?.report;
  return safeJson([
    ctx.study.campaign,
    status,
    Boolean(ctx.hosted),
    Boolean(ctx.readonly),
    ctx.study.question ?? ctx.data?.snapshot?.hypothesis ?? "",
    ctx.study.parent_campaign ?? "",
    ctx.study.report_turn ?? "",
    Boolean(ctx.study.explain_on_finish),
    ctx.projectHref ?? "",
    stripVolatileNow(live?.now),
    live?.activity ?? "",
    live?.provider_attention ?? null,
    live?.recorded_error ?? null,
    Boolean(live?.background_review),
    live?.swarm?.counts ?? null,
    (live?.swarm?.swarms || []).map((s) => [s.id, s.title, s.status, s.counts, s.members?.length ?? 0]),
    report?.reviews ?? null,
    computeResultsSig(ctx.study.campaign, ctx.data?.results),
    items.map(stripVolatileTimelineItem),
    uiState.openDetails.has(`brief-${ctx.study.campaign}`),
  ]);
}

export function computeStudySig(
  ctx: StudyLiveContext,
  uiState: CampaignUiState,
  status: string,
): string {
  const live = ctx.data?.live;
  const snap = ctx.data?.snapshot;
  const report = ctx.data?.report;
  return safeJson([
    ctx.study.campaign,
    status,
    Boolean(ctx.readonly),
    Boolean(ctx.hosted),
    Boolean(ctx.study.external_cli),
    ctx.study.path ?? "",
    ctx.evidenceHref ?? "",
    (ctx.studies || []).map((s) => [s.campaign, s.campaign_id, s.question]),
    live?.round ?? snap?.snapshot?.round ?? null,
    timeChipKind(live, isTerminalStudyStatus(status)),
    snap?.snapshot?.deadline ?? null,
    live?.backend ?? snap?.engine?.name ?? "",
    live?.model ?? snap?.engine?.model ?? "",
    live?.mode ?? "",
    live?.usage ?? null,
    live?.usage_details ?? null,
    stripVolatileBudgetControl(live?.budget_control),
    snap?.controls ?? null,
    snap?.artifacts ?? null,
    live?.swarm_imports ?? null,
    steeringMessages(ctx.data),
    report?.experiments ?? null,
    computeResultsSig(ctx.study.campaign, ctx.data?.results),
    ctx.data?.results_path ?? "",
    [...uiState.pendingActions].sort(),
  ]);
}

export function computeSwarmSig(ctx: StudyLiveContext, uiState: CampaignUiState): string {
  return safeJson([
    ctx.study.campaign,
    Boolean(ctx.readonly),
    Boolean(ctx.hosted),
    uiState.swarmTab,
    uiState.swarmFilter,
    uiState.selectedSwarmId,
    ctx.data?.live?.swarm ?? null,
    ctx.data?.live?.swarm_policy ?? null,
    [...uiState.pendingActions].sort(),
  ]);
}

export function computeRunsSig(
  ctx: StudyLiveContext,
  uiState: CampaignUiState,
  experiments: readonly LiveExperiment[],
): string {
  const sel = uiState.selectedExperimentId;
  const cached = sel ? uiState.consoleCache.get(sel) : null;
  return safeJson([
    ctx.study.campaign,
    Boolean(ctx.hosted),
    sel,
    cached ? [cached.loading, cached.error, cached.seq, cached.status ?? null] : null,
    experiments,
  ]);
}
