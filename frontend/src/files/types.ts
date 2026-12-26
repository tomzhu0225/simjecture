import type { WorkspaceProject } from "../../types/api-workspace.d.ts";
import type {
  I18nLiveMessage,
  WorkspaceExtensionContext,
  WorkspacePanelsApi,
  WorkspacePluginsApi,
  WorkspaceRichApi,
} from "../../types/window-bridge.d.ts";
import { isSafeExternalUrl } from "../shared/download.ts";
import {
  extractStudyShortId,
  GIT_HEAD,
  isStudyRootId,
  STUDY_DEFAULT_LABEL,
  STUDY_NAMED_PREFIX,
  STUDY_ROOT_PREFIX,
} from "../shared/roots.ts";

export {
  GIT_HEAD,
  isStudyRootId,
  STUDY_DEFAULT_LABEL,
  STUDY_NAMED_PREFIX,
  STUDY_ROOT_PREFIX,
};

export interface ProjectFileItem {
  name: string;
  root?: string;
  root_label?: string;
  mode?: string;
  root_mode?: string;
  is_git?: boolean;
  bytes?: number;
  size?: number;
  mtime?: number | null;
  change?: string;
  added_lines?: number;
  removed_lines?: number;
  category?: string;
  language?: string;
  editable?: boolean;
}

export interface ProjectWithFiles extends WorkspaceProject {
  files?: ProjectFileItem[];
  edited_files?: ProjectFileItem[];
}

export interface AlsoEditingEntry {
  project_id: string;
  title?: string;
}

export interface FolderAttachment {
  folder_id: string;
  label: string;
  mode?: string;
  primary?: boolean;
  exists?: boolean;
  is_git?: boolean;
  also_editing?: AlsoEditingEntry[];
}

export interface DiffLine {
  type: string;
  old_line?: number | null;
  new_line?: number | null;
  text?: string;
}

export interface StructuredDiff {
  has_diff?: boolean;
  added_lines?: number;
  removed_lines?: number;
  truncated?: boolean;
  lines?: DiffLine[];
}

export interface FileTableData {
  headers?: string[];
  rows?: string[][];
  total_rows?: number;
  truncated_rows?: boolean;
}

export interface PdfPageMeta {
  page: number;
  width?: number;
  height?: number;
  url: string;
  render_key?: string;
}

export interface FileContentResponse {
  kind: "text" | "markdown" | "table" | "image" | "pdf" | "binary" | string;
  path: string;
  name: string;
  root?: string;
  root_id?: string;
  root_label?: string;
  mode?: string;
  root_mode?: string;
  read_only?: boolean;
  is_git?: boolean;
  is_linked?: boolean;
  also_editing?: AlsoEditingEntry[];
  source?: string;
  source_label?: string;
  simulation?: string | null;
  bytes?: number;
  mtime?: number | null;
  mime_type?: string;
  language?: string;
  category?: string;
  editable?: boolean;
  can_open_in_writer?: boolean;
  download_url?: string;
  preview_url?: string;
  content?: string;
  line_count?: number;
  truncated?: boolean;
  sha256?: string | null;
  content_sha256?: string | null;
  against?: string;
  existed_in_against?: boolean;
  change?: string;
  diff?: StructuredDiff | null;
  table?: FileTableData | null;
  pages?: PdfPageMeta[];
  page_count?: number;
  total_pages?: number;
  dpi?: number;
  renderer?: string;
  render_error?: string;
}

export interface PdfViewerState {
  mode: "fit-width" | "fit-page" | "custom";
  scale: number;
  scrollTop: number;
  scrollLeft: number;
  hasScroll: boolean;
}

export interface PdfViewerOptions {
  pages?: PdfPageMeta[];
  totalPages?: number;
  pdfPath?: string;
  root?: string;
  compiled?: boolean;
  sha256?: string;
  projectId?: string | null;
  source?: string;
  simulation?: string | null;
  state?: PdfViewerState;
  emptyMessage?: unknown;
  footerEl?: HTMLElement | null;
  fixedDpi?: boolean;
}

export interface PdfViewerHandle {
  shell: HTMLElement;
  pagesWrap: HTMLElement;
  destroy: () => void;
}

export interface ActiveFileState {
  projectId: string;
  path: string;
  root: string;
  source: string;
  simulation: string | null;
  viewMode: string;
  wrap: boolean;
  dirty: boolean;
  against: string;
  mtime: number | null;
  bytes: number | null;
  sha256: string | null;
  inFlight: boolean;
  abortController: AbortController | null;
  pdfState?: PdfViewerState;
}

export interface FilesContext extends Omit<WorkspaceExtensionContext, "project"> {
  project: () => ProjectWithFiles | null;
  workspaceURL: (path: string, space?: string | null) => string;
}

export interface FilesOverflowAction {
  label: unknown;
  onclick?: () => void | Promise<void>;
  href?: string | null;
  download?: string | null;
}

export interface FilesDiffOption {
  value: string;
  label: unknown;
}

export interface FilesExtHelpers {
  getMode: () => string;
  setMode: (modeId: string) => void;
  getPath: () => string;
  getRoot: () => string;
  getRootLabel: () => string;
  isRootReadOnly: () => boolean;
  isRootGit: () => boolean;
  getBaseSha256: () => string | null;
  setBaseSha256: (sha: string | null, savedContent?: string) => void;
  isDirty: () => boolean;
  setDirty: (val: boolean) => void;
  setLiveTextGetter: (fn: (() => string) | null) => void;
  getLiveText: () => string | undefined;
  setStatusText: (val: unknown) => void;
  isWrapped: () => boolean;
  setWrapped: (val: boolean) => void;
  getAgainst: () => string;
  setAgainst: (snapName: string) => void;
  renderStructuredDiff: (container: HTMLElement, diff: StructuredDiff | null | undefined) => void;
  reload: () => void;
  rerender: () => void;
}

export interface FilesExtension {
  id: string;
  pluginId?: string;
  match?: (file: FileContentResponse, ctx: FilesContext) => boolean;
  getViewModes?: (
    file: FileContentResponse,
    ctx: FilesContext,
    helpers: FilesExtHelpers,
  ) => Array<[string, string]>;
  getHeaderActions?: (
    file: FileContentResponse,
    ctx: FilesContext,
    helpers: FilesExtHelpers,
  ) => HTMLElement | Array<HTMLElement | null | undefined> | null | undefined;
  getOverflowActions?: (
    file: FileContentResponse,
    ctx: FilesContext,
    helpers: FilesExtHelpers,
  ) => FilesOverflowAction[];
  getDiffOptions?: (
    file: FileContentResponse,
    ctx: FilesContext,
    helpers: FilesExtHelpers,
  ) => FilesDiffOption[];
  getCustomDiffValue?: (
    file: FileContentResponse,
    ctx: FilesContext,
    helpers: FilesExtHelpers,
  ) => string;
  onDiffOptionSelect?: (
    val: string,
    file: FileContentResponse,
    ctx: FilesContext,
    helpers: FilesExtHelpers,
  ) => boolean;
  renderCustomDiff?: (
    val: string,
    content: HTMLElement,
    file: FileContentResponse,
    ctx: FilesContext,
    helpers: FilesExtHelpers,
  ) => boolean;
  renderView?: (
    mode: string,
    body: HTMLElement,
    file: FileContentResponse,
    ctx: FilesContext,
    helpers: FilesExtHelpers,
  ) => boolean;
}

export interface OpenFileOptions {
  source?: string;
  root?: string;
  simulation?: string | null;
  preferredView?: string | null;
}

export interface WorkspaceFilesApi {
  init: (options: FilesContext) => void;
  render: (project: ProjectWithFiles | null | undefined) => void;
  open: (path: string, options?: OpenFileOptions) => Promise<void>;
  reset: (projectId: string | null | undefined) => void;
  refreshPluginUI: () => void;
  renderPdfViewer: (host: HTMLElement, opts: PdfViewerOptions) => PdfViewerHandle;
  focusRoot: (rootId?: string | null) => void;
}

export interface WorkspaceFoldersRuntime {
  getAttachments?: (projectId: string) => FolderAttachment[];
  getAttachment?: (projectId: string, rootId: string) => FolderAttachment | null;
  icon?: (name: string) => SVGElement | null;
}

export interface WorkspaceWritingRuntime {
  isSnapshotFile?: (path: string) => boolean;
  snapshotHasFile?: (root: string, snapName: string, relPath: string) => boolean;
}

// i18n-technical-start: root normalization, study label helpers, and runtime global bridges
export const fileKey = (root: string | null | undefined, path: string | null | undefined): string =>
  `${root || "conversation"}::${path || ""}`;

export const normRoot = (root: string | null | undefined): string => root || "conversation";

export function safeChangeClass(change: string | null | undefined): "created" | "modified" | null {
  if (change === "created" || change === "modified") return change;
  return null;
}

export function isSafeAppUrl(raw: string | null | undefined): boolean {
  if (!raw || typeof raw !== "string") return false;
  const trimmed = raw.trim();
  if (!trimmed || trimmed.startsWith("//")) return false;
  if (trimmed.startsWith("/")) return true;
  return isSafeExternalUrl(trimmed);
}

export function shortStudyId(rootId: string | null | undefined, rawLabel?: string | null): string {
  const label = String(rawLabel || "").trim();
  const extracted = extractStudyShortId(rootId, rawLabel);
  const fellBackToRoot =
    !label || label === STUDY_DEFAULT_LABEL || label === rootId;
  return fellBackToRoot ? extracted.slice(0, 8) : extracted;
}

export function studyRootLabelMessage(
  rootId: string | null | undefined,
  rawLabel: string | null | undefined,
  multipleStudies: boolean,
): I18nLiveMessage {
  return multipleStudies
    ? SimjectureI18n.message("workspace.files.studyFilesNamed", {
        id: shortStudyId(rootId, rawLabel),
      })
    : SimjectureI18n.message("workspace.files.studyFilesRoot");
}

export function studyRootLabelText(
  rootId: string | null | undefined,
  rawLabel: string | null | undefined,
  multipleStudies: boolean,
): string {
  return multipleStudies
    ? SimjectureI18n.t("workspace.files.studyFilesNamed", {
        id: shortStudyId(rootId, rawLabel),
      })
    : SimjectureI18n.t("workspace.files.studyFilesRoot");
}

type RuntimeGlobals = {
  WorkspaceFolders?: WorkspaceFoldersRuntime;
  WorkspaceWriting?: WorkspaceWritingRuntime;
  WorkspacePanels?: WorkspacePanelsApi;
  WorkspacePlugins?: WorkspacePluginsApi;
  WorkspaceRich?: WorkspaceRichApi;
};

export const getWorkspaceFolders = (): WorkspaceFoldersRuntime | undefined =>
  (globalThis as unknown as RuntimeGlobals).WorkspaceFolders;

export const getWorkspaceWriting = (): WorkspaceWritingRuntime | undefined =>
  (globalThis as unknown as RuntimeGlobals).WorkspaceWriting;

export const getWorkspacePanels = (): WorkspacePanelsApi | undefined =>
  (globalThis as unknown as RuntimeGlobals).WorkspacePanels;

export const getWorkspacePlugins = (): WorkspacePluginsApi | undefined =>
  (globalThis as unknown as RuntimeGlobals).WorkspacePlugins;

export const getWorkspaceRich = (): WorkspaceRichApi | undefined =>
  (globalThis as unknown as RuntimeGlobals).WorkspaceRich;
// i18n-technical-end
