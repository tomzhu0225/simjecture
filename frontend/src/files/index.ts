import type { WaTabGroupElement } from "../../types/webawesome.d.ts";
import { $ } from "../shared/dom.ts";
import {
  clearSessionAgainst,
  createSessionAgainstStore,
  pruneNonGitAgainst,
} from "./diff.ts";
import {
  computeEditedFiles,
  createFilesListState,
  highlightRootGroup,
  renderFilesList,
  resetListStateForProjectSwitch,
  setAllFoldersOpen,
} from "./list.ts";
import { cleanupPdfViewers, renderPdfViewer as mountPdfViewer } from "./pdf.ts";
import {
  type ActiveFileState,
  type FileContentResponse,
  fileKey,
  type FilesContext,
  getWorkspaceFolders,
  getWorkspacePanels,
  getWorkspacePlugins,
  getWorkspaceWriting,
  GIT_HEAD,
  normRoot,
  type OpenFileOptions,
  type PdfViewerHandle,
  type PdfViewerOptions,
  type ProjectWithFiles,
  type WorkspaceFilesApi,
} from "./types.ts";
import {
  createOverflowController,
  isWide,
  isWritingEditorFocused,
  renderStatusViewerShell,
  renderViewer,
  setViewerOpenState,
  setWide,
  shouldLiveRefresh,
} from "./viewer.ts";

export { shouldLiveRefresh } from "./viewer.ts";
export { buildPdfPageUrl, isFixedDpiPdf, urlHasRenderKey } from "./pdf.ts";
export { buildStructuredDiff } from "./diff.ts";

export function createWorkspaceFiles(): WorkspaceFilesApi {
  let ctx: FilesContext | null = null;
  const listState = createFilesListState();
  const sessionAgainst = createSessionAgainstStore();
  let activeFile: ActiveFileState | null = null;
  let activeData: FileContentResponse | null = null;
  let loadRequest = 0;
  let lastProjectId: string | null = null;
  let autoWidened = false;

  const activateFilesTab = (): void => {
    getWorkspacePanels()?.set("right", false);
    const tabs = $<WaTabGroupElement>("inspector-tabs");
    if (tabs) {
      tabs.active = "files";
      tabs.setAttribute("active", "files");
    }
  };

  const abortActiveLoad = (): void => {
    if (activeFile?.abortController) {
      activeFile.abortController.abort();
      activeFile.abortController = null;
    }
    if (activeFile) activeFile.inFlight = false;
  };

  const ensureViewingRoom = (): void => {
    const inspector = $("research-inspector");
    if (isWide() || !inspector || matchMedia("(max-width: 900px)").matches) return;
    if (inspector.getBoundingClientRect().width >= 460) return;
    setWide(true, { persist: false });
    autoWidened = isWide();
  };

  const overflow = createOverflowController(
    () => ctx,
    () => activeFile,
    (path, opts) => open(path, opts),
  );

  const rerenderCurrentViewer = (restoreScroll = 0, preserveFocusedEditor = false): void => {
    if (!ctx || !activeFile || !activeData) return;
    renderViewer(
      {
        ctx,
        activeFile,
        activeData,
        sessionAgainst,
        overflow,
        onClose: () => closeViewer(),
        onOpen: open,
        onLoad: loadViewer,
        onAutoWiden: () => {
          autoWidened = autoWidened || isWide();
        },
        onRerender: (scroll = 0) => rerenderCurrentViewer(scroll, false),
      },
      restoreScroll,
      { preserveFocusedEditor },
    );
  };

  function closeViewer(options: { skipRender?: boolean } = {}): void {
    loadRequest += 1;
    abortActiveLoad();
    overflow.dismiss();
    const pane = $("file-viewer-pane");
    cleanupPdfViewers(pane);
    activeFile = null;
    activeData = null;
    clearSessionAgainst(sessionAgainst);
    if (pane) {
      pane.hidden = true;
      pane.replaceChildren();
    }
    setViewerOpenState(false);
    if (autoWidened) setWide(false, { persist: false });
    autoWidened = false;
    listState.listSignature = "";
    if (!options.skipRender && ctx?.project()) render(ctx.project());
  }

  function reset(projectId: string | null | undefined): void {
    const nextId = projectId ?? null;
    if (nextId !== lastProjectId) {
      lastProjectId = nextId;
      clearSessionAgainst(sessionAgainst);
      resetListStateForProjectSwitch(listState);
      listState.listSignature = "";
      if (autoWidened) {
        setWide(false, { persist: false });
        autoWidened = false;
      }
    }
    if (activeFile && activeFile.projectId !== nextId) {
      loadRequest += 1;
      abortActiveLoad();
      overflow.dismiss();
      const pane = $("file-viewer-pane");
      cleanupPdfViewers(pane);
      activeFile = null;
      activeData = null;
      clearSessionAgainst(sessionAgainst);
      if (pane) {
        pane.hidden = true;
        pane.replaceChildren();
      }
      setViewerOpenState(false);
      listState.listSignature = "";
    }
  }

  async function loadViewer(
    target: ActiveFileState,
    { silent = false }: { silent?: boolean } = {},
  ): Promise<void> {
    const pane = $("file-viewer-pane");
    if (!pane || !target || !ctx) return;
    if (target.abortController) {
      target.abortController.abort();
      target.abortController = null;
    }
    const controller = new AbortController();
    target.abortController = controller;
    target.inFlight = true;
    const req = ++loadRequest;
    const prevBody = pane.querySelector(".file-viewer-body");
    const prevScroll = prevBody ? prevBody.scrollTop : 0;

    if (!silent) {
      renderStatusViewerShell(
        pane,
        target,
        SimjectureI18n.message("workspace.files.loading"),
        false,
        () => closeViewer(),
      );
    }

    const params = new URLSearchParams({
      id: target.projectId,
      path: target.path,
      source: target.source || "files",
    });
    if (target.simulation) params.set("simulation", target.simulation);
    if (target.source === "files" && target.root && target.root !== "conversation") {
      params.set("root", target.root);
    }
    if (target.source === "files" && target.against) params.set("against", target.against);

    try {
      const data = await ctx.api<FileContentResponse>(`file-content?${params}`, undefined, {
        signal: controller.signal,
      });
      if (
        controller.signal.aborted ||
        req !== loadRequest ||
        !activeFile ||
        activeFile.projectId !== target.projectId ||
        activeFile.path !== target.path ||
        normRoot(activeFile.root) !== normRoot(target.root)
      ) {
        return;
      }
      activeFile.mtime = data.mtime ?? null;
      activeFile.bytes = data.bytes ?? null;
      activeFile.sha256 = data.sha256 || data.content_sha256 || null;
      activeData = data;
      rerenderCurrentViewer(prevScroll, false);
    } catch (error) {
      const errObj = error as { name?: string; message?: string };
      if (controller.signal.aborted || errObj?.name === "AbortError") return;
      if (
        req !== loadRequest ||
        !activeFile ||
        activeFile.projectId !== target.projectId ||
        activeFile.path !== target.path ||
        normRoot(activeFile.root) !== normRoot(target.root)
      ) {
        return;
      }
      const errMessage = errObj?.message || String(error);
      if (silent && activeData) {
        ctx.notify(errMessage, true);
        return;
      }
      renderStatusViewerShell(pane, target, errMessage, true, () => closeViewer());
    } finally {
      if (target.abortController === controller) {
        target.abortController = null;
        target.inFlight = false;
      }
    }
  }

  function refreshPluginUI(): void {
    const writingEnabled = Boolean(getWorkspacePlugins()?.isEnabled?.("writing"));
    if (!writingEnabled) {
      pruneNonGitAgainst(sessionAgainst);
      if (activeFile?.against && activeFile.against !== GIT_HEAD) {
        activeFile.against = "";
        void loadViewer(activeFile, { silent: true });
        return;
      }
    }
    if (activeFile && activeData) {
      const pane = $("file-viewer-pane");
      const scroll = pane?.querySelector(".file-viewer-body")?.scrollTop || 0;
      rerenderCurrentViewer(scroll, true);
    }
  }

  function render(p: ProjectWithFiles | null | undefined): void {
    if (!p || !ctx) return;
    reset(p.id);
    renderFilesList(listState, p, ctx, activeFile, open);

    const files = p.files || [];
    const activeRoot = normRoot(activeFile?.root);
    const latest = activeFile
      ? files.find((f) => f.name === activeFile!.path && normRoot(f.root) === activeRoot)
      : undefined;
    if (
      shouldLiveRefresh(
        activeFile,
        p.id,
        latest,
        isWritingEditorFocused($("file-viewer-pane")),
      ) &&
      activeFile
    ) {
      void loadViewer(activeFile, { silent: true });
    }
  }

  async function open(
    path: string,
    {
      source = "files",
      root = "conversation",
      simulation = null,
      preferredView = null,
    }: OpenFileOptions = {},
  ): Promise<void> {
    const p = ctx?.project();
    if (!p || !path) return;
    activateFilesTab();
    const cleanRoot = source === "files" ? normRoot(root) : "conversation";
    const viewerWasOpen = Boolean(activeFile && activeFile.projectId === p.id);
    if (!viewerWasOpen) clearSessionAgainst(sessionAgainst);
    let initialAgainst = "";
    if (viewerWasOpen && source === "files") {
      const key = fileKey(cleanRoot, path);
      const att =
        cleanRoot !== "conversation"
          ? getWorkspaceFolders()?.getAttachment?.(p.id, cleanRoot)
          : null;
      const writingOn = Boolean(getWorkspacePlugins()?.isEnabled?.("writing"));
      if (sessionAgainst.byPath.has(key)) {
        const saved = sessionAgainst.byPath.get(key) || "";
        if (saved === GIT_HEAD ? Boolean(att?.is_git) : writingOn || !saved) {
          initialAgainst = saved;
        }
      } else if (sessionAgainst.last.against && sessionAgainst.last.root === cleanRoot) {
        if (sessionAgainst.last.against === GIT_HEAD && att?.is_git) {
          initialAgainst = GIT_HEAD;
        } else if (
          sessionAgainst.last.against !== GIT_HEAD &&
          writingOn &&
          getWorkspaceWriting()?.isSnapshotFile?.(path) &&
          getWorkspaceWriting()?.snapshotHasFile?.(cleanRoot, sessionAgainst.last.against, path)
        ) {
          initialAgainst = sessionAgainst.last.against;
        }
      }
    }

    abortActiveLoad();
    activeFile = {
      projectId: p.id,
      path,
      root: cleanRoot,
      source,
      simulation: simulation || null,
      viewMode: preferredView || "primary",
      wrap: true,
      dirty: false,
      against: initialAgainst,
      mtime: null,
      bytes: null,
      sha256: null,
      inFlight: true,
      abortController: null,
    };
    activeData = null;
    listState.listSignature = "";
    render(p);
    ensureViewingRoom();
    await loadViewer(activeFile, { silent: false });
  }

  function init(options: FilesContext): void {
    ctx = options;
    const allBtn = $("files-filter-all");
    const editedBtn = $("files-filter-edited");
    const searchInput = $<HTMLInputElement>("files-search");
    const viewToggle = $<HTMLButtonElement>("files-view-toggle");
    const foldToggle = $<HTMLButtonElement>("files-fold-toggle");
    const editedPill = $("inspector-edited-pill");
    const wideToggle = $("inspector-wide-toggle");

    if (allBtn) {
      allBtn.onclick = () => {
        listState.filterMode = "all";
        listState.listSignature = "";
        render(ctx?.project());
      };
    }
    if (editedBtn) {
      editedBtn.onclick = () => {
        listState.filterMode = "edited";
        listState.kindFilter = "all";
        listState.listSignature = "";
        render(ctx?.project());
      };
    }
    if (searchInput) {
      searchInput.oninput = () => {
        listState.searchQuery = searchInput.value.trim().toLowerCase();
        listState.listSignature = "";
        render(ctx?.project());
      };
    }
    if (viewToggle) {
      viewToggle.onclick = () => {
        const currentlyTree = viewToggle.getAttribute("aria-pressed") === "true";
        listState.viewMode = currentlyTree ? "flat" : "tree";
        listState.listSignature = "";
        render(ctx?.project());
      };
    }
    if (foldToggle) {
      foldToggle.onclick = () => {
        const shouldOpen = foldToggle.dataset.action === "expand";
        setAllFoldersOpen(listState, shouldOpen);
      };
    }
    if (editedPill) {
      editedPill.onclick = () => {
        activateFilesTab();
        listState.filterMode = "edited";
        listState.searchQuery = "";
        if (searchInput) searchInput.value = "";
        listState.listSignature = "";
        const p = ctx?.project();
        const firstEdited = computeEditedFiles(p)[0];
        if (firstEdited) {
          void open(firstEdited.name, {
            source: "files",
            root: normRoot(firstEdited.root),
            preferredView: "diff",
          });
        } else {
          render(p);
        }
      };
    }
    if (wideToggle) {
      wideToggle.onclick = () => {
        autoWidened = false;
        getWorkspacePanels()?.cycleWide?.();
      };
    }
    refreshPluginUI();
  }

  function focusRoot(rootId?: string | null): void {
    const clean = normRoot(rootId);
    activateFilesTab();
    if (activeFile) closeViewer({ skipRender: true });
    listState.collapsedRoots.delete(clean);
    listState.listSignature = "";
    if (ctx?.project()) render(ctx.project());
    highlightRootGroup(listState, clean);
  }

  function renderPdfViewer(host: HTMLElement, opts: PdfViewerOptions): PdfViewerHandle {
    const resolveUrl = (path: string) => (ctx?.workspaceURL ? ctx.workspaceURL(path) : path);
    return mountPdfViewer(host, opts, resolveUrl);
  }

  return { init, render, open, reset, refreshPluginUI, renderPdfViewer, focusRoot };
}
