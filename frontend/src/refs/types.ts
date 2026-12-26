import type { WorkspaceProject } from "../../types/api-workspace.d.ts";
import type { WorkspaceExtensionContext } from "../../types/window-bridge.d.ts";
import { icon } from "../shared/icons.ts";
import type { IconName, IconSize } from "../shared/icons.ts";

export type RefKind = "conversation" | "artifact" | "version" | "btw";

export interface RefItem {
  kind: RefKind;
  source_project_id: string;
  label?: string;
  title?: string;
  source_title?: string;
  path?: string;
  root?: string;
  snapshot_name?: string;
  snapshot_sha256?: string;
  sha256?: string;
  bytes?: number;
  file_count?: number;
  summary_preview?: string;
  same_project?: boolean;
  turn?: string | number | null;
  message_index?: number | null;
  excerpt?: string;
  reply_excerpt?: string;
}

export interface SlashCandidate {
  kind: "slash";
  cmd: string;
}

export type AutocompleteEntry = RefItem | SlashCandidate;

export interface RefCandidatesResponse {
  conversations?: RefItem[];
  artifacts?: RefItem[];
  versions?: RefItem[];
}

export interface PromoteRefOptions {
  project_id?: string;
  source_project_id: string;
  source_path: string;
  source_root?: string;
  expected_sha256?: string | null;
}

export interface PromoteRefResponse {
  promoted: boolean;
  target_root?: string;
  target_root_label?: string;
  target_path: string;
  sha256?: string;
  bytes?: number;
}

export interface BtwSummary {
  project_id?: string;
  id?: string;
  title?: string;
  name?: string;
  running?: boolean;
  archived?: boolean;
  study_campaign?: string | null;
  forked_message_count?: number;
  forked_study_attached?: boolean;
}

export interface BtwForkPreviewItem {
  role: "user" | "assistant" | "study" | string;
  text: string;
}

export interface BtwMessage {
  role: "user" | "assistant" | string;
  content?: string;
  running?: boolean;
  preview?: string;
  turn?: string | number | null;
  started_at?: number;
  last_activity_at?: number;
  created_at?: number | string;
  conversation_refs?: RefItem[];
}

export interface BtwFileEntry {
  name: string;
  root?: string;
  bytes?: number;
  sha256?: string;
}

export interface BacklinkItem {
  project_id: string;
  title?: string;
}

export interface RefsProjectRecord extends WorkspaceProject {
  id: string;
  computer_use?: import("../workspace/state.ts").ConversationComputerUseState;
  name?: string;
  title?: string;
  running?: boolean;
  archived?: boolean;
  side_chat?: boolean;
  parent_project_id?: string | null;
  parent_title?: string | null;
  forked_message_count?: number;
  forked_history_count?: number;
  forked_study_attached?: boolean;
  forked_history_preview?: BtwForkPreviewItem[];
  study_campaign?: string | null;
  side_chats?: BtwSummary[];
  referenced_by?: BacklinkItem[];
  messages?: BtwMessage[];
  files?: BtwFileEntry[];
  updated_at?: number | string;
}

export interface BtwCreateResponse {
  side_chat?: BtwSummary;
  project_id?: string;
  parent_project_id?: string;
  turn_started?: boolean;
  send_note?: string;
}

export interface BtwCloseResponse {
  closed?: boolean;
  side_chat_id?: string;
  parent_project_id?: string;
  side_chats?: BtwSummary[];
}

export interface BtwHighlightTarget {
  messageIndex?: number | null;
  turn?: string | number | null;
}

// i18n-technical-start: TypeScript extension context interface
export interface RefsContext extends Omit<WorkspaceExtensionContext, "project" | "refreshProject"> {
  renderConversationComputerUse?: typeof import("../workspace/computer-use.ts").renderConversationComputerUse;
  hosted?: boolean;
  project: () => RefsProjectRecord | null;
  openProject: (id: string) => Promise<unknown>;
  refreshProject?: (projectId: string) => Promise<unknown>;
}
// i18n-technical-end

export interface SlashBindOptions {
  getCampaign?: (() => string | null | undefined) | null;
}

export interface BtwLaunchOptions {
  campaign?: string | null;
  onCreated?: () => void;
}

export interface WorkspaceRefsApi {
  init(options: RefsContext): void;
  render(project: RefsProjectRecord | null | undefined): void;
  references(projectId: string | null | undefined): RefItem[];
  clear(projectId: string | null | undefined, sent?: RefItem[]): void;
  renderMessageRefs(
    article: HTMLElement | null | undefined,
    refs: RefItem[] | null | undefined,
    project?: RefsProjectRecord | null,
  ): void;
  tryHandleSlashCommand(): boolean;
  tryHandleSlashText(rawText: string, opts?: BtwLaunchOptions): boolean;
  launchBtw(promptText?: string, opts?: { campaign?: string | null }): Promise<void>;
  bindSlashBtw(
    inputEl: HTMLTextAreaElement | HTMLInputElement | null,
    formEl?: HTMLFormElement | null,
    opts?: SlashBindOptions,
  ): void;
}

// i18n-technical-start: ref constants, slash tokens, and domain SVG icon adapters
export const MAX_REFS = 8;
export const SLASH_CMD_BTW = "/btw";
export const SLASH_CMD_NAME = "btw";
export const LEGACY_BTW_PREFIX_RE = /^(?:Side chat:\s*|旁路[：:]\s*)/i;
export const SIM_ROOT_PREFIX = "simulation:";

const SVG_NS = "http://www.w3.org/2000/svg";
const DOMAIN_ICON_PATHS: Record<"conversation" | "btw", readonly string[]> = {
  conversation: [
    "M2.5 3.5a1.5 1.5 0 0 1 1.5-1.5h8a1.5 1.5 0 0 1 1.5 1.5v6a1.5 1.5 0 0 1-1.5 1.5H6.5L3.5 13.5V11H4a1.5 1.5 0 0 1-1.5-1.5z",
  ],
  btw: ["M12.5 3.5v4.5a2 2 0 0 1-2 2H3.5", "M6.5 7l-3 3 3 3"],
};

const SHARED_ICON_MAP: Record<string, IconName> = {
  artifact: "file",
  version: "clock",
  branch: "branch",
  copy: "copy",
  link: "link",
  check: "check",
};

export function refIcon(kind: string, cls = "ref-svg-icon", size: IconSize = 12): SVGSVGElement {
  const shared = SHARED_ICON_MAP[kind];
  if (shared) return icon(shared, { size, className: cls });
  if (kind === "conversation" || kind === "btw") {
    const svg = document.createElementNS(SVG_NS, "svg");
    svg.setAttribute("viewBox", "0 0 16 16");
    svg.setAttribute("width", String(size));
    svg.setAttribute("height", String(size));
    svg.setAttribute("fill", "none");
    svg.setAttribute("stroke", "currentColor");
    svg.setAttribute("stroke-width", "1.5");
    svg.setAttribute("stroke-linecap", "round");
    svg.setAttribute("stroke-linejoin", "round");
    svg.setAttribute("aria-hidden", "true");
    svg.setAttribute("class", cls ? `ui-icon ${cls}` : "ui-icon");
    for (const d of DOMAIN_ICON_PATHS[kind]) {
      const p = document.createElementNS(SVG_NS, "path");
      p.setAttribute("d", d);
      svg.append(p);
    }
    return svg;
  }
  return icon("file", { size, className: cls });
}
// i18n-technical-end

export function stripMarkdown(raw: unknown): string {
  return String(raw || "")
    .replace(/```[\s\S]*?```/g, (m) => m.replace(/```[^\n]*\n?|```/g, " "))
    .replace(/`([^`]+)`/g, "$1")
    .replace(/!\[([^\]]*)\]\([^)]*\)/g, "$1")
    .replace(/\[([^\]]+)\]\([^)]*\)/g, "$1")
    .replace(/^\s{0,3}(?:#{1,6}\s+|>\s+|[-*+]\s+|\d+\.\s+)/gm, "")
    .replace(/(\*\*|__|\*|_)(.*?)\1/g, "$2")
    .replace(/[*_`~]+/g, "")
    .replace(/\s+/g, " ")
    .trim();
}

export function btwLinkLabel(item: RefItem): string {
  const rawExcerpt = stripMarkdown(item.reply_excerpt || item.excerpt || "");
  if (rawExcerpt) {
    return rawExcerpt.length > 72 ? `${rawExcerpt.slice(0, 71)}\u2026` : rawExcerpt;
  }
  const rawLabel = stripMarkdown(item.label || "").replace(LEGACY_BTW_PREFIX_RE, "").trim();
  if (rawLabel) {
    return rawLabel.length > 72 ? `${rawLabel.slice(0, 71)}\u2026` : rawLabel;
  }
  const fallback = String(item.source_title || item.source_project_id || "").trim();
  return fallback.length > 72 ? `${fallback.slice(0, 71)}\u2026` : fallback;
}

export function refKey(item: RefItem): string {
  if (item.kind === "btw") {
    const slot =
      item.message_index !== undefined && item.message_index !== null
        ? `m${item.message_index}`
        : String(item.turn || "");
    return `b:${item.source_project_id}:${slot}`;
  }
  if (item.kind === "conversation") return `c:${item.source_project_id}`;
  if (item.kind === "version") {
    return `v:${item.source_project_id}:${item.root || "conversation"}:${item.snapshot_name || ""}`;
  }
  return `a:${item.source_project_id}:${item.root || "conversation"}:${item.path || ""}`;
}

export function refLabel(item: RefItem): string {
  if (item.kind === "btw") return btwLinkLabel(item);
  if (item.label) return item.label;
  if (item.kind === "conversation") {
    return item.title || item.source_title || item.source_project_id;
  }
  if (item.kind === "version") {
    return `${item.snapshot_name || ""} (${item.source_title || item.source_project_id})`;
  }
  return item.path || item.source_title || item.source_project_id;
}

export function parseTimestampMs(raw: number | string | null | undefined): number {
  if (raw === null || raw === undefined || raw === "") return Number.NaN;
  if (typeof raw === "number") {
    if (!Number.isFinite(raw) || raw <= 0) return Number.NaN;
    return raw < 1e12 ? raw * 1000 : raw;
  }
  const trimmed = String(raw).trim();
  if (!trimmed) return Number.NaN;
  if (/^\d+(?:\.\d+)?$/.test(trimmed)) {
    const num = Number(trimmed);
    if (!Number.isFinite(num) || num <= 0) return Number.NaN;
    return num < 1e12 ? num * 1000 : num;
  }
  return Date.parse(trimmed);
}

export function formatRelativeTime(
  raw: number | string | null | undefined,
  nowMs: number = Date.now(),
): string {
  const i18n = globalThis.SimjectureI18n;
  const tr = (key: string, params?: Record<string, string | number>) =>
    i18n && typeof i18n.t === "function" ? i18n.t(key, params) : key;
  const ts = parseTimestampMs(raw);
  if (!Number.isFinite(ts)) return tr("workspace.btw.timeJustNow");
  const diffSec = Math.max(0, Math.floor((nowMs - ts) / 1000));
  if (diffSec < 60) return tr("workspace.btw.timeJustNow");
  const mins = Math.floor(diffSec / 60);
  if (mins < 60) return tr("workspace.btw.timeMinutes", { count: mins });
  const hrs = Math.floor(mins / 60);
  if (hrs < 24) return tr("workspace.btw.timeHours", { count: hrs });
  return tr("workspace.btw.timeDays", { count: Math.floor(hrs / 24) });
}

export function shouldIgnoreImeKey(event: {
  isComposing?: boolean;
  keyCode?: number;
}): boolean {
  return Boolean(event?.isComposing || event?.keyCode === 229);
}
