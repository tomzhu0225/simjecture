import { $, dataEl, el } from "../shared/dom.ts";
import { formatBytes } from "../shared/format.ts";
import { icon } from "../shared/icons.ts";
import { scrollIntoViewSafe } from "../shared/motion.ts";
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
  searchQuery: string;
  listSignature: string;
  toolbarSignature: string;
  collapsedRoots: Set<string>;
  highlightTimer: ReturnType<typeof setTimeout> | null;
}

export function createFilesListState(): FilesListState {
  return {
    filterMode: "all",
    searchQuery: "",
    listSignature: "",
    toolbarSignature: "",
    collapsedRoots: new Set<string>(),
    highlightTimer: null,
  };
}

export function resetListStateForProjectSwitch(state: FilesListState): void {
  state.filterMode = "all";
  state.searchQuery = "";
  state.listSignature = "";
  state.toolbarSignature = "";
  state.collapsedRoots.clear();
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

export function updateFilesToolbar(
  state: FilesListState,
  totalCount: number,
  editedCount: number,
): void {
  const nextSig = `${totalCount}:${editedCount}:${state.filterMode}`;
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
}

function buildFileRow(
  file: ProjectFileItem,
  p: ProjectWithFiles,
  ctx: FilesContext,
  activeFile: ActiveFileState | null,
  onOpen: (path: string, opts?: OpenFileOptions) => Promise<void>,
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
  const link = dataEl("a", file.name);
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
  dl.download = file.name.split("/").pop() || file.name;
  SimjectureI18n.attribute(dl, "title", () => SimjectureI18n.t("workspace.files.download"));
  SimjectureI18n.attribute(dl, "aria-label", () =>
    SimjectureI18n.t("workspace.files.downloadFile", { name: file.name }),
  );
  meta.append(dl);
  row.append(main, meta);
  return row;
}

interface CapturedListFocus {
  file?: string;
  root?: string;
  summaryRoot?: string;
}

function captureListFocus(container: HTMLElement): CapturedListFocus | null {
  const active = document.activeElement;
  if (!(active instanceof HTMLElement) || !container.contains(active)) return null;
  if (active.dataset.viewFile) {
    return { file: active.dataset.viewFile, root: active.dataset.viewRoot || "conversation" };
  }
  const group = active.closest<HTMLElement>(".file-root-group");
  if (group?.dataset.rootGroup && active.tagName === "SUMMARY") {
    return { summaryRoot: group.dataset.rootGroup };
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

export function renderFilesList(
  state: FilesListState,
  p: ProjectWithFiles,
  ctx: FilesContext,
  activeFile: ActiveFileState | null,
  onOpen: (path: string, opts?: OpenFileOptions) => Promise<void>,
): void {
  const files = p.files || [];
  const edited = computeEditedFiles(p);
  updateFilesToolbar(state, files.length, edited.length);

  const filtered = files.filter((f) => {
    if (state.filterMode === "edited" && (!f.change || f.change === "unchanged")) return false;
    if (state.searchQuery && !f.name.toLowerCase().includes(state.searchQuery)) return false;
    return true;
  });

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

  const sig = JSON.stringify([
    p.id,
    state.filterMode,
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
        for (const f of items) bodyBox.append(buildFileRow(f, p, ctx, activeFile, onOpen));
      } else {
        const emptyKey =
          group.exists === false
            ? "workspace.folders.missingOnDisk"
            : state.filterMode === "edited" || state.searchQuery
              ? "workspace.files.noMatches"
              : "workspace.folders.noFilesInRoot";
        bodyBox.append(el("p", SimjectureI18n.message(emptyKey), "file-root-empty"));
      }
      det.append(sum, bodyBox);
      container.append(det);
    }
  } else {
    for (const file of filtered) container.append(buildFileRow(file, p, ctx, activeFile, onOpen));
    if (!filtered.length) {
      const emptyKey =
        files.length && (state.filterMode === "edited" || state.searchQuery)
          ? "workspace.files.noMatches"
          : "workspace.fileEmpty";
      container.append(SimjectureI18n.text(el("p"), emptyKey));
    }
  }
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
