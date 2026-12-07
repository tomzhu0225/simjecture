import type { WorkspaceProject } from "../../types/api-workspace.d.ts";
import type {
  FileExtensionSpec,
  I18nLiveMessage,
  WorkspaceExtensionContext,
  WorkspacePluginsApi,
} from "../../types/window-bridge.d.ts";
import type {
  FileContentResponse,
  FilesExtHelpers,
  PdfPageMeta,
  PdfViewerHandle,
  PdfViewerOptions,
  PdfViewerState,
  ProjectFileItem,
} from "../files/types.ts";
import { isStudyRootId } from "../shared/roots.ts";

export { isStudyRootId };

export interface WritingProject extends WorkspaceProject {
  files?: ProjectFileItem[];
}

// i18n-technical-start: TypeScript utility type key exclusions
export interface WritingContext
  extends Omit<WorkspaceExtensionContext, "project" | "refreshProject"> {
  project: () => WritingProject | null;
  workspaceURL: (path: string, space?: string | null) => string;
  refreshProject?: (projectId?: string) => Promise<void>;
}
// i18n-technical-end

export type WritingExtHelpers = FilesExtHelpers;
export type WritingFileData = FileContentResponse;

export interface WritingStatusResponse {
  plugin_id?: string;
  enabled?: boolean;
  ready?: boolean;
  can_compile?: boolean;
  can_render_pdf?: boolean;
  can_latexdiff?: boolean;
  word_diff_available?: boolean;
  preferred_engine?: string | null;
  notes?: string[];
}

export interface WritingSnapshot {
  name: string;
  description?: string;
  created_at?: number;
  file_count?: number;
  files?: Record<string, { sha256?: string; bytes?: number }>;
  pdfs?: Record<string, { sha256?: string; bytes?: number }>;
}

export interface WritingSnapshotsResponse {
  project_id?: string;
  scope?: string;
  enabled?: boolean;
  can_latexdiff?: boolean;
  snapshots?: WritingSnapshot[];
}

export interface WritingSaveResponse {
  project_id?: string;
  scope?: string;
  root?: string;
  path?: string;
  name?: string;
  bytes?: number;
  mtime?: number;
  sha256?: string | null;
  current_sha256?: string | null;
  content?: string;
}

export interface LatexLogItem {
  file?: string;
  line?: number | null;
  message?: string;
}

export interface WritingCompileResponse {
  ok: boolean;
  engine?: string | null;
  tex_relpath?: string;
  pdf_relpath?: string | null;
  out_of_tree?: boolean;
  duration_ms?: number;
  errors?: LatexLogItem[];
  warnings?: Array<LatexLogItem | string>;
  log_excerpt?: string;
  page_count?: number;
  sha256?: string | null;
  pages?: PdfPageMeta[];
  compiled_at?: number;
  pdf_download_url?: string | null;
  render_error?: string;
}

export interface WritingSnapshotCreateResponse {
  project_id?: string;
  scope?: string;
  root?: string;
  snapshot?: WritingSnapshot;
  snapshots?: WritingSnapshot[];
}

export interface LatexdiffResult {
  available?: boolean;
  used?: boolean;
  compiled?: boolean;
  mode?: string;
  render_key?: string;
  page_count?: number;
  pages?: PdfPageMeta[];
  reason?: string;
}

export interface WritingDiffResponse {
  snapshot?: string;
  tex_relpath?: string;
  existed_in_snapshot?: boolean;
  changed?: boolean;
  latexdiff?: LatexdiffResult | null;
}

export interface PdfViewData {
  path?: string | null;
  sha256: string;
  out_of_tree?: boolean;
  download_url?: string | null;
  pages: PdfPageMeta[];
  total_pages: number;
  render_error?: string;
}

export interface DraftRecord {
  text: string;
  savedText: string;
  baseSha256: string | null;
}

export interface CompileEntry {
  compiling: boolean;
  result: WritingCompileResponse | null;
  pdfView: PdfViewData | null;
  logOpen: boolean;
  pdfState: PdfViewerState;
  checkedPdfSig: string | null;
  pdfLoading: boolean;
}

export interface SnapshotBucket {
  loaded: boolean;
  loading: boolean;
  failedAt: number;
  list: WritingSnapshot[];
}

export interface LatexdiffEntry {
  loading: boolean;
  data: LatexdiffResult | null;
  error: unknown;
  pdfState: PdfViewerState;
}

export interface WorkspaceWritingApi {
  init: (options: WritingContext) => void;
  enableForHost: () => void;
  onProjectRender: (project?: WritingProject | null) => void;
  snapshotHasFile: (root: string, snapName: string, relPath: string) => boolean;
  isSnapshotFile: (path: string | null | undefined) => boolean;
}

export interface WorkspaceFilesRuntime {
  refreshPluginUI?: () => void;
  renderPdfViewer?: (host: HTMLElement, opts: PdfViewerOptions) => PdfViewerHandle;
  open?: (
    path: string,
    opts?: { source?: string; root?: string; preferredView?: string | null },
  ) => Promise<void> | void;
}

// i18n-technical-start: writing path predicates, keys, time formatting, and runtime bridges
export const LD_PREFIX = "ld:";

export const t = (key: string, params?: Record<string, string | number | boolean | null | undefined>): string =>
  SimjectureI18n.t(key, params);

export const msg = (
  key: string,
  params?: Record<string, string | number | boolean | null | undefined>,
): I18nLiveMessage => SimjectureI18n.message(key, params);

export const qs = (obj: Record<string, string>): string => new URLSearchParams(obj).toString();

export const isTex = (path: string | null | undefined): boolean => /\.tex$/i.test(path || "");
export const isEditableExt = (path: string | null | undefined): boolean =>
  /\.(tex|bib|sty|cls|bst)$/i.test(path || "");
export const isSnapshotExt = (path: string | null | undefined): boolean =>
  /\.(tex|bib|sty|cls|bst|md)$/i.test(path || "");

export const normRoot = (root: string | null | undefined): string => root || "conversation";
export const rKey = (root: string | null | undefined, path: string | null | undefined): string =>
  `${normRoot(root)}::${path || ""}`;
export const sKey = (pid: string | null | undefined, root: string | null | undefined): string =>
  `${pid || ""}::${normRoot(root)}`;

export function fmtSnapTime(val: unknown): string {
  if (typeof val !== "number" || !Number.isFinite(val) || val <= 0) return "";
  const d = new Date(val * 1000);
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

export function getWorkspaceFilesRuntime(): WorkspaceFilesRuntime | undefined {
  return (globalThis as unknown as { WorkspaceFiles?: WorkspaceFilesRuntime }).WorkspaceFiles;
}

export function getWorkspacePluginsRuntime(): WorkspacePluginsApi | undefined {
  return (globalThis as unknown as { WorkspacePlugins?: WorkspacePluginsApi }).WorkspacePlugins;
}

export type WritingFileExtensionSpec = FileExtensionSpec;
// i18n-technical-end
