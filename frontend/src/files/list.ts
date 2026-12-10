import { $, dataEl, el } from "../shared/dom.ts";
import { formatBytes } from "../shared/format.ts";
import { icon } from "../shared/icons.ts";
import { scrollIntoViewSafe } from "../shared/motion.ts";
import {
  buildDirectoryTree,
  classifyFileKind,
  countFileKinds,
  defaultFolderOpen,
  type FileKindFilter,
  fileKindIcon,
  type FileTreeDirNode,
  type FileViewMode,
  hasNestedDirectories,
  KIND_BAR_MIN_FILES,
  shouldUseDirectoryTree,
  splitPathParts,
} from "./tree.ts";
import {
  type ActiveFileState,
  type FilesContext,
  type FolderAttachment,
  getWorkspaceFolders,
  isStudyRootId,
  normRoot,
  type OpenFileOptions,
  type ProjectFileItem,
  type ProjectWithFiles,
  safeChangeClass,
  studyRootLabelMessage,
} from "./types.ts";

export interface FilesListState {
  filterMode: "all" | "edited";
  kindFilter: FileKindFilter;
  viewMode: FileViewMode;
  searchQuery: string;
  listSignature: string;
  toolbarSignature: string;
  kindBarSignature: string;
  collapsedRoots: Set<string>;
  folderOpen: Map<string, boolean>;
  lastRenderedTree: boolean;
  lastRenderedDirKeys: string[];
  highlightTimer: ReturnType<typeof setTimeout> | null;
}

export function createFilesListState(): FilesListState {
  return {
    filterMode: "all",
    kindFilter: "all",
    viewMode: "auto",
    searchQuery: "",
    listSignature: "",
    toolbarSignature: "",
    kindBarSignature: "",
    collapsedRoots: new Set<string>(),
    folderOpen: new Map<string, boolean>(),
    lastRenderedTree: false,
    lastRenderedDirKeys: [],
    highlightTimer: null,
  };
}

export function resetListStateForProjectSwitch(state: FilesListState): void {
  state.filterMode = "all";
  state.kindFilter = "all";
  state.viewMode = "auto";
  state.searchQuery = "";
  state.listSignature = "";
  state.toolbarSignature = "";
  state.kindBarSignature = "";
  state.collapsedRoots.clear();
  state.folderOpen.clear();
  state.lastRenderedTree = false;
  state.lastRenderedDirKeys = [];
  if (state.highlightTimer !== null) {
    clearTimeout(state.highlightTimer);
    state.highlightTimer = null;
  }
  const searchInput = $<HTMLInputElement>("files-search");
  if (searchInput) searchInput.value = "";
}

export function computeEditedFiles(p: ProjectWithFiles | null | undefined): ProjectFileItem[] {
  if (!p) return [];
  if (Array.isArray(p.edited_files)) return p.edited_files;
  return (p.files || []).filter((f) => Boolean(f.change && f.change !== "unchanged"));
}

const KIND_SPECS: ReadonlyArray<{
  id: FileKindFilter;
  i18nKey:
    | "workspace.files.kindAll"
    | "workspace.files.kindDocs"
    | "workspace.files.kindFigures"
    | "workspace.files.kindCode"
    | "workspace.files.kindData";
}> = [
  { id: "all", i18nKey: "workspace.files.kindAll" },
  { id: "docs", i18nKey: "workspace.files.kindDocs" },
  { id: "figures", i18nKey: "workspace.files.kindFigures" },
  { id: "code", i18nKey: "workspace.files.kindCode" },
  { id: "data", i18nKey: "workspace.files.kindData" },
];

export function updateFoldToggleButton(state: FilesListState): void {
  const foldBtn = $<HTMLButtonElement>("files-fold-toggle");
  if (!foldBtn) return;
  const visible = state.lastRenderedTree && state.lastRenderedDirKeys.length > 0;
  foldBtn.hidden = !visible;
  if (!visible) return;
  const container = $("project-files");
  const openDirs = container
    ? Array.from(container.querySelectorAll<HTMLDetailsElement>(".file-dir-group")).filter(
        (elNode) => elNode.open,
      ).length
    : 0;
  const anyOpen = openDirs > 0;
  foldBtn.dataset.action = anyOpen ? "collapse" : "expand";
  foldBtn.replaceChildren(icon(anyOpen ? "collapse" : "expand", { size: 14 }));
  const key = anyOpen ? "workspace.files.collapseFolders" : "workspace.files.expandFolders";
  SimjectureI18n.attribute(foldBtn, "title", () => SimjectureI18n.t(key));
  SimjectureI18n.attribute(foldBtn, "aria-label", () => SimjectureI18n.t(key));
}

export function updateFilesToolbar(
  state: FilesListState,
  totalCount: number,
  editedCount: number,
  hasDirs: boolean,
  isTreeActive: boolean,
): void {
  const nextSig = `${totalCount}:${editedCount}:${state.filterMode}:${state.viewMode}:${hasDirs}:${isTreeActive}`;
  if (nextSig === state.toolbarSignature) return;
  state.toolbarSignature = nextSig;

  const editedPill = $("inspector-edited-pill");
  if (editedPill) {
    editedPill.hidden = editedCount === 0;
    if (editedCount > 0) {
      SimjectureI18n.content(
        editedPill,
        SimjectureI18n.message("workspace.files.editedPill", { count: editedCount }),
      );
    }
  }
  const allBtn = $("files-filter-all");
  if (allBtn) {
    allBtn.setAttribute("aria-pressed", String(state.filterMode === "all"));
    SimjectureI18n.content(
      allBtn,
      SimjectureI18n.message("workspace.files.filterAll", { count: totalCount }),
    );
  }
  const editedBtn = $("files-filter-edited");
  if (editedBtn) {
    editedBtn.setAttribute("aria-pressed", String(state.filterMode === "edited"));
    SimjectureI18n.content(
      editedBtn,
      SimjectureI18n.message("workspace.files.filterEdited", { count: editedCount }),
    );
  }
  const viewBtn = $<HTMLButtonElement>("files-view-toggle");
  if (viewBtn) {
    const showToggle = hasDirs && !state.searchQuery && state.filterMode === "all" && state.kindFilter === "all";
    viewBtn.hidden = !showToggle;
    if (showToggle) {
      viewBtn.setAttribute("aria-pressed", String(isTreeActive));
      viewBtn.replaceChildren(icon(isTreeActive ? "folder-tree" : "list", { size: 14 }));
      const labelKey = isTreeActive ? "workspace.files.viewFlat" : "workspace.files.viewTree";
      SimjectureI18n.attribute(viewBtn, "title", () => SimjectureI18n.t(labelKey));
      SimjectureI18n.attribute(viewBtn, "aria-label", () => SimjectureI18n.t(labelKey));
    }
  }
}

function updateKindFilterBar(
  state: FilesListState,
  baseFiles: readonly ProjectFileItem[],
  onSelectKind: (kind: FileKindFilter) => void,
): void {
  const bar = $("files-kind-bar");
  if (!bar) return;
  const counts = countFileKinds(baseFiles);
  const nonEmptyCategories = (["docs", "figures", "code", "data"] as const).filter(
    (k) => counts[k] > 0,
  );
  const shouldShow = baseFiles.length >= KIND_BAR_MIN_FILES && nonEmptyCategories.length >= 2;
  if (!shouldShow && state.kindFilter !== "all") {
    state.kindFilter = "all";
  }
  const sig = shouldShow
    ? `${state.kindFilter}:${baseFiles.length}:${counts.docs}:${counts.figures}:${counts.code}:${counts.data}`
    : "hidden";
  if (sig === state.kindBarSignature) return;
  state.kindBarSignature = sig;
  bar.hidden = !shouldShow;
  if (!shouldShow) {
    bar.replaceChildren();
    return;
  }
  const nodes: HTMLElement[] = [];
  for (const spec of KIND_SPECS) {
    const count = spec.id === "all" ? baseFiles.length : counts[spec.id];
    if (spec.id !== "all" && count === 0) continue;
    const btn = el("button", undefined, "files-kind-chip") as HTMLButtonElement;
    btn.type = "button";
    btn.dataset.kindFilter = spec.id;
    btn.setAttribute("aria-pressed", String(state.kindFilter === spec.id));
    btn.append(el("span", SimjectureI18n.message(spec.i18nKey)));
    if (spec.id !== "all") {
      btn.append(dataEl("span", String(count), "files-kind-chip-count"));
    }
    btn.onclick = () => onSelectKind(spec.id);
    nodes.push(btn);
  }
  bar.replaceChildren(...nodes);
}

function buildFileRow(
  file: ProjectFileItem,
  p: ProjectWithFiles,
  ctx: FilesContext,
  activeFile: ActiveFileState | null,
  onOpen: (path: string, opts?: OpenFileOptions) => Promise<void>,
  options: { compactName?: boolean } = {},
): HTMLElement {
  const rootId = normRoot(file.root);
  const sizeVal = file.bytes ?? file.size ?? 0;
  const selected =
    activeFile?.source === "files" &&
    activeFile.path === file.name &&
    normRoot(activeFile.root) === rootId;
  const row = dataEl("div", undefined, "file-row");
  row.classList.toggle("is-selected", Boolean(selected));
  row.dataset.file = file.name;
  row.dataset.root = rootId;

  const main = dataEl("div", undefined, "file-row-main");
  const kind = classifyFileKind(file.name);
  main.append(icon(fileKindIcon(file.name), { size: 14, className: `file-kind-icon is-${kind}` }));

  const { dir, base } = splitPathParts(file.name);
  const link = dataEl("a", options.compactName ? base : undefined);
  if (!options.compactName) {
    if (dir) {
      link.append(
        dataEl("span", dir, "file-row-dir"),
        dataEl("span", base, "file-row-name"),
      );
    } else {
      link.textContent = base;
    }
  }
  const dlParams = new URLSearchParams({ id: p.id, path: file.name });
  if (rootId !== "conversation") dlParams.set("root", rootId);
  link.href = ctx.workspaceURL(`/api/workspace/file?${dlParams}`);
  link.dataset.viewFile = file.name;
  link.dataset.viewRoot = rootId;
  SimjectureI18n.attribute(link, "title", () => file.name);
  link.addEventListener("click", (event) => {
    if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey || event.button !== 0) {
      return;
    }
    event.preventDefault();
    void onOpen(file.name, { source: "files", root: rootId });
  });
  main.append(link);

  const meta = dataEl("div", undefined, "file-row-meta");
  const changeClass = safeChangeClass(file.change);
  if (changeClass) {
    const badgeKey =
      changeClass === "created" ? "workspace.files.newBadge" : "workspace.files.editedBadge";
    const badge = el("span", SimjectureI18n.message(badgeKey), `file-change-badge ${changeClass}`);
    meta.append(badge);
  }
  if ((file.added_lines || 0) > 0 || (file.removed_lines || 0) > 0) {
    const stat = dataEl("span", undefined, "file-diff-stat");
    if (file.added_lines) stat.append(dataEl("span", `+${file.added_lines}`, "diff-add"));
    if (file.removed_lines) stat.append(dataEl("span", `-${file.removed_lines}`, "diff-del"));
    meta.append(stat);
  }
  meta.append(dataEl("small", formatBytes(sizeVal)));

  const dl = dataEl("a", undefined, "file-row-download");
  dl.append(icon("arrow-down", { size: 12 }));
  dl.href = link.href;
  dl.download = base || file.name;
  SimjectureI18n.attribute(dl, "title", () => SimjectureI18n.t("workspace.files.download"));
  SimjectureI18n.attribute(dl, "aria-label", () =>
    SimjectureI18n.t("workspace.files.downloadFile", { name: file.name }),
  );
  meta.append(dl);
  row.append(main, meta);
  return row;
}

function renderDirectoryNode(
  dir: FileTreeDirNode,
  rootId: string,
  depth: number,
  rootTotalFiles: number,
  state: FilesListState,
  p: ProjectWithFiles,
  ctx: FilesContext,
  activeFile: ActiveFileState | null,
  onOpen: (path: string, opts?: OpenFileOptions) => Promise<void>,
  renderedDirKeys: string[],
): HTMLDetailsElement {
  const dirKey = `${rootId}::${dir.path}`;
  renderedDirKeys.push(dirKey);
  const activePath =
    activeFile?.source === "files" && normRoot(activeFile.root) === rootId ? activeFile.path : null;
  const saved = state.folderOpen.get(dirKey);
  const initialOpen =
    saved !== undefined
      ? saved
      : defaultFolderOpen(dir, { rootTotalFiles, depth, activeFilePath: activePath });

  const det = el("details", undefined, "file-dir-group") as HTMLDetailsElement;
  det.dataset.dirKey = dirKey;
  det.dataset.dirPath = dir.path;
  det.open = initialOpen;
  det.addEventListener("toggle", () => {
    state.folderOpen.set(dirKey, det.open);
    updateFoldToggleButton(state);
  });

  const sum = el("summary", undefined, "file-dir-summary");
  const caret = el("span", undefined, "file-dir-caret");
  caret.append(icon("chevron-down", { size: 12 }));
  sum.append(
    caret,
    icon("folder", { size: 14, className: "file-dir-icon" }),
    dataEl("span", dir.name, "file-dir-name"),
  );
  SimjectureI18n.attribute(sum, "title", () => dir.path);
  if (dir.editedCount > 0) {
    const dot = dataEl("span", undefined, "file-dir-edited-dot");
    SimjectureI18n.attribute(dot, "title", () =>
      SimjectureI18n.t("workspace.files.folderEdited", { count: dir.editedCount }),
    );
    sum.append(dot);
  }
  sum.append(dataEl("span", String(dir.totalFiles), "file-dir-count"));

  const body = dataEl("div", undefined, "file-dir-body");
  for (const childDir of dir.dirs) {
    body.append(
      renderDirectoryNode(
        childDir,
        rootId,
        depth + 1,
        rootTotalFiles,
        state,
        p,
        ctx,
        activeFile,
        onOpen,
        renderedDirKeys,
      ),
    );
  }
  for (const file of dir.files) {
    body.append(buildFileRow(file, p, ctx, activeFile, onOpen, { compactName: true }));
  }
  det.append(sum, body);
  return det;
}

function appendItemsToContainer(
  target: HTMLElement,
  items: readonly ProjectFileItem[],
  rootId: string,
  useTree: boolean,
  state: FilesListState,
  p: ProjectWithFiles,
  ctx: FilesContext,
  activeFile: ActiveFileState | null,
  onOpen: (path: string, opts?: OpenFileOptions) => Promise<void>,
  renderedDirKeys: string[],
): void {
  if (!useTree) {
    for (const file of items) {
      target.append(buildFileRow(file, p, ctx, activeFile, onOpen, { compactName: false }));
    }
    return;
  }
  const tree = buildDirectoryTree(items);
  for (const dir of tree.dirs) {
    target.append(
      renderDirectoryNode(
        dir,
        rootId,
        0,
        tree.totalFiles,
        state,
        p,
        ctx,
        activeFile,
        onOpen,
        renderedDirKeys,
      ),
    );
  }
  for (const file of tree.files) {
    target.append(buildFileRow(file, p, ctx, activeFile, onOpen, { compactName: true }));
  }
}

interface CapturedListFocus {
  file?: string;
  root?: string;
  summaryRoot?: string;
  summaryDir?: string;
}

function captureListFocus(container: HTMLElement): CapturedListFocus | null {
  const active = document.activeElement;
  if (!(active instanceof HTMLElement) || !container.contains(active)) return null;
  if (active.dataset.viewFile) {
    return { file: active.dataset.viewFile, root: active.dataset.viewRoot || "conversation" };
  }
  if (active.tagName === "SUMMARY") {
    const dirGroup = active.closest<HTMLElement>(".file-dir-group");
    if (dirGroup?.dataset.dirKey) return { summaryDir: dirGroup.dataset.dirKey };
    const rootGroup = active.closest<HTMLElement>(".file-root-group");
    if (rootGroup?.dataset.rootGroup) return { summaryRoot: rootGroup.dataset.rootGroup };
  }
  return null;
}

function restoreListFocus(container: HTMLElement, captured: CapturedListFocus | null): void {
  if (!captured) return;
  if (captured.file) {
    const links = container.querySelectorAll<HTMLAnchorElement>("a[data-view-file]");
    for (const link of links) {
      if (link.dataset.viewFile === captured.file && (link.dataset.viewRoot || "conversation") === captured.root) {
        link.focus({ preventScroll: true });
        return;
      }
    }
  } else if (captured.summaryDir) {
    const dirs = container.querySelectorAll<HTMLElement>(".file-dir-group");
    for (const grp of dirs) {
      if (grp.dataset.dirKey === captured.summaryDir) {
        grp.querySelector<HTMLElement>("summary")?.focus({ preventScroll: true });
        return;
      }
    }
  } else if (captured.summaryRoot) {
    const groups = container.querySelectorAll<HTMLElement>(".file-root-group");
    for (const grp of groups) {
      if (grp.dataset.rootGroup === captured.summaryRoot) {
        grp.querySelector<HTMLElement>("summary")?.focus({ preventScroll: true });
        return;
      }
    }
  }
}

export function setAllFoldersOpen(state: FilesListState, open: boolean): void {
  for (const key of state.lastRenderedDirKeys) {
    state.folderOpen.set(key, open);
  }
  const container = $("project-files");
  if (container) {
    for (const det of container.querySelectorAll<HTMLDetailsElement>(".file-dir-group")) {
      det.open = open;
    }
  }
  updateFoldToggleButton(state);
}

export function renderFilesList(
  state: FilesListState,
  p: ProjectWithFiles,
  ctx: FilesContext,
  activeFile: ActiveFileState | null,
  onOpen: (path: string, opts?: OpenFileOptions) => Promise<void>,
): void {
  const files = p.files || [];
  const edited = computeEditedFiles(p);

  const baseForKinds = files.filter((f) => {
    if (state.filterMode === "edited" && (!f.change || f.change === "unchanged")) return false;
    return true;
  });
  updateKindFilterBar(state, baseForKinds, (nextKind) => {
    state.kindFilter = nextKind;
    state.listSignature = "";
    renderFilesList(state, p, ctx, activeFile, onOpen);
  });

  const filtered = files.filter((f) => {
    if (state.filterMode === "edited" && (!f.change || f.change === "unchanged")) return false;
    if (state.kindFilter !== "all" && classifyFileKind(f.name) !== state.kindFilter) return false;
    if (state.searchQuery && !f.name.toLowerCase().includes(state.searchQuery)) return false;
    return true;
  });

  const hasDirs = hasNestedDirectories(files);
  const attachments: FolderAttachment[] = getWorkspaceFolders()?.getAttachments?.(p.id) || [];
  const extraRoots: FolderAttachment[] = [];
  const knownRoots = new Set(attachments.map((a) => a.folder_id));
  for (const f of files) {
    if (f.root && f.root !== "conversation" && !knownRoots.has(f.root)) {
      knownRoots.add(f.root);
      extraRoots.push({
        folder_id: f.root,
        label: f.root_label || f.root,
        mode: f.mode || f.root_mode || (isStudyRootId(f.root) ? "ro" : "rw"),
        primary: false,
        exists: true,
        is_git: Boolean(f.is_git),
      });
    }
  }
  const studyRootCount = extraRoots.filter((r) => isStudyRootId(r.folder_id)).length;
  const rootGroups = [...attachments, ...extraRoots];
  const hasMultiRoot = rootGroups.length > 0;

  const treeOpts = {
    viewMode: state.viewMode,
    searchQuery: state.searchQuery,
    filterMode: state.filterMode,
    kindFilter: state.kindFilter,
  };
  const anyTreeActive = hasMultiRoot
    ? [
        ...rootGroups.map((g) => g.folder_id),
        "conversation",
      ].some((rid) =>
        shouldUseDirectoryTree(
          filtered.filter((f) => normRoot(f.root) === rid),
          treeOpts,
        ),
      )
    : shouldUseDirectoryTree(filtered, treeOpts);

  updateFilesToolbar(state, files.length, edited.length, hasDirs, anyTreeActive);

  const sig = JSON.stringify([
    p.id,
    state.filterMode,
    state.kindFilter,
    state.viewMode,
    state.searchQuery,
    activeFile?.source === "files" ? [normRoot(activeFile.root), activeFile.path] : null,
    rootGroups.map((g) => [g.folder_id, g.label, g.mode, g.primary, g.exists, g.is_git]),
    filtered.map((f) => [
      normRoot(f.root),
      f.name,
      f.bytes ?? f.size,
      f.change,
      f.added_lines,
      f.removed_lines,
    ]),
  ]);
  if (sig === state.listSignature) return;
  state.listSignature = sig;

  const container = $("project-files");
  if (!container) return;
  const prevScroll = container.scrollTop;
  const capturedFocus = captureListFocus(container);
  container.replaceChildren();
  const renderedDirKeys: string[] = [];

  if (hasMultiRoot) {
    const toGroup = (g: FolderAttachment) => ({
      id: g.folder_id,
      label: g.label,
      mode: g.mode,
      primary: g.primary,
      exists: g.exists,
      is_git: g.is_git,
      isConv: false,
    });
    const nonStudyRoots = rootGroups.filter((g) => !isStudyRootId(g.folder_id));
    const studyRoots = rootGroups.filter((g) => isStudyRootId(g.folder_id));
    const ordered = [
      ...nonStudyRoots.map(toGroup),
      { id: "conversation", label: "", mode: "rw", primary: false, exists: true, is_git: false, isConv: true },
      ...studyRoots.map(toGroup),
    ];
    for (const group of ordered) {
      const items = filtered.filter((f) => normRoot(f.root) === group.id);
      const det = el("details", undefined, "file-root-group");
      det.dataset.rootGroup = group.id;
      det.open = !state.collapsedRoots.has(group.id);
      det.addEventListener("toggle", () => {
        if (det.open) state.collapsedRoots.delete(group.id);
        else state.collapsedRoots.add(group.id);
      });
      const sum = el("summary", undefined, "file-root-summary");
      const isStudyGroup = !group.isConv && isStudyRootId(group.id);
      const labelContent = group.isConv
        ? SimjectureI18n.message("workspace.folders.conversationFiles")
        : isStudyGroup
          ? studyRootLabelMessage(group.id, group.label, studyRootCount > 1)
          : group.label;
      const caret = el("span", undefined, "file-root-caret");
      caret.append(icon("chevron-down", { size: 12 }));
      sum.append(
        caret,
        icon(group.isConv ? "file" : "folder", { size: 14 }),
        el("span", labelContent, "file-root-label"),
      );
      if (group.mode === "ro") sum.append(icon("lock", { size: 12 }));
      if (group.is_git) sum.append(el("span", SimjectureI18n.message("workspace.folders.gitBadge"), "file-root-tag is-git"));
      if (group.exists === false) sum.append(el("span", SimjectureI18n.message("workspace.folders.missingBadge"), "file-root-tag is-missing"));
      sum.append(dataEl("span", String(items.length), "file-root-count"));
      const bodyBox = dataEl("div", undefined, "file-root-body");
      if (items.length) {
        const useTree = shouldUseDirectoryTree(items, treeOpts);
        appendItemsToContainer(
          bodyBox,
          items,
          group.id,
          useTree,
          state,
          p,
          ctx,
          activeFile,
          onOpen,
          renderedDirKeys,
        );
      } else {
        const emptyKey =
          group.exists === false
            ? "workspace.folders.missingOnDisk"
            : state.filterMode === "edited" || state.kindFilter !== "all" || state.searchQuery
              ? "workspace.files.noMatches"
              : "workspace.folders.noFilesInRoot";
        bodyBox.append(el("p", SimjectureI18n.message(emptyKey), "file-root-empty"));
      }
      det.append(sum, bodyBox);
      container.append(det);
    }
  } else {
    if (filtered.length) {
      const useTree = shouldUseDirectoryTree(filtered, treeOpts);
      appendItemsToContainer(
        container,
        filtered,
        "conversation",
        useTree,
        state,
        p,
        ctx,
        activeFile,
        onOpen,
        renderedDirKeys,
      );
    } else {
      const emptyKey =
        files.length && (state.filterMode === "edited" || state.kindFilter !== "all" || state.searchQuery)
          ? "workspace.files.noMatches"
          : "workspace.fileEmpty";
      container.append(SimjectureI18n.text(el("p"), emptyKey));
    }
  }

  state.lastRenderedTree = renderedDirKeys.length > 0;
  state.lastRenderedDirKeys = renderedDirKeys;
  updateFoldToggleButton(state);
  container.scrollTop = prevScroll;
  restoreListFocus(container, capturedFocus);
}

export function highlightRootGroup(state: FilesListState, rootId: string): void {
  const target = [...document.querySelectorAll<HTMLDetailsElement>("#project-files .file-root-group")].find(
    (n) => n.dataset.rootGroup === rootId,
  );
  if (!target) return;
  target.open = true;
  scrollIntoViewSafe(target, { block: "nearest", behavior: "smooth" });
  if (state.highlightTimer !== null) clearTimeout(state.highlightTimer);
  target.classList.add("is-highlighted");
  state.highlightTimer = setTimeout(() => {
    state.highlightTimer = null;
    target.classList.remove("is-highlighted");
  }, 900);
}
