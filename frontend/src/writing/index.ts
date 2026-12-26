import { dataEl, el } from "../shared/dom.ts";
import { icon } from "../shared/icons.ts";
import {
  compileFile,
  disableWritingForHost,
  ensurePdfLoaded,
  fetchSnapshots,
  fetchStatus,
  flushAllDirtyDraftsInRoot,
  flushDirtyDraft,
  isWritingUnavailable,
  loadLatexdiffPdf,
  saveFile,
} from "./api.ts";
import { openSaveVersionDialog } from "./dialogs.ts";
import { buildDirectEditor, jumpToLine } from "./editor.ts";
import { attachWritingSplitResizer } from "./split-resizer.ts";
import {
  createWritingStore,
  entryFor,
  resetIfProjectChanged,
  snapBucket,
  snapshotHasFile as storeSnapshotHasFile,
  type WritingStore,
} from "./state.ts";
import {
  fmtSnapTime,
  getWorkspaceFilesRuntime,
  getWorkspacePluginsRuntime,
  isEditableExt,
  isSnapshotExt,
  isStudyRootId,
  isTex,
  type LatexLogItem,
  LD_PREFIX,
  msg,
  normRoot,
  rKey,
  t,
  type WorkspaceWritingApi,
  type WritingContext,
  type WritingExtHelpers,
  type WritingFileData,
  type WritingProject,
} from "./types.ts";

export {
  buildDirectEditor,
  compileFile,
  createWritingStore,
  disableWritingForHost,
  fetchSnapshots,
  fetchStatus,
  flushDirtyDraft,
  isWritingUnavailable,
  loadLatexdiffPdf,
  saveFile,
};

function formatErrorItem(err: LatexLogItem): string {
  const filePart = (err.file || "").trim();
  const linePart = err.line ? `:${err.line}` : "";
  const loc = filePart || linePart ? `${filePart}${linePart}` : "";
  const text = err.message || "";
  return loc && text ? `${loc}: ${text}` : loc || text;
}

function normalizeLogFile(rawFile: string | undefined): string {
  return String(rawFile || "").trim().replace(/^\.\//, "");
}

function renderPdfPane(
  store: WritingStore,
  host: HTMLElement,
  data: WritingFileData,
  helpers: WritingExtHelpers,
  canEdit: boolean,
): void {
  const root = normRoot(helpers?.getRoot?.());
  const entry = entryFor(store, root, data.path);
  const view = entry.pdfView;
  let footerEl: HTMLElement | null = null;
  if (entry.result) {
    const det = el("details", undefined, "paper-log-details");
    det.open = entry.logOpen;
    det.addEventListener("toggle", () => {
      entry.logOpen = det.open;
    });
    const errs = entry.result.errors || [];
    const warns = entry.result.warnings || [];
    const sum = el("summary");
    const countLabel =
      errs.length && warns.length
        ? SimjectureI18n.live(
            () =>
              `${t("workspace.writing.logErrors", { count: errs.length })} · ${t("workspace.writing.logWarnings", { count: warns.length })}`,
          )
        : errs.length
          ? msg("workspace.writing.logErrors", { count: errs.length })
          : msg("workspace.writing.logWarnings", { count: warns.length });
    sum.append(el("span", msg("workspace.writing.buildLogToggle")), el("span", countLabel));
    const lb = el("div", undefined, "paper-log-body");
    for (const err of errs) {
      const label = formatErrorItem(err);
      const errFile = normalizeLogFile(err.file);
      const isDifferentFile = Boolean(errFile && errFile !== data.path && !errFile.startsWith("/"));
      const canJump = Boolean(err.line && (canEdit || isDifferentFile));
      if (canJump) {
        const b = dataEl("button", label, "writing-log-item");
        b.type = "button";
        b.onclick = () => {
          if (isDifferentFile) {
            const openPromise = getWorkspaceFilesRuntime()?.open?.(errFile, {
              source: "files",
              root,
            });
            Promise.resolve(openPromise).then(() => {
              requestAnimationFrame(() => jumpToLine(err.line));
            });
            return;
          }
          if (helpers.getMode() !== "split") helpers.setMode("split");
          requestAnimationFrame(() => jumpToLine(err.line));
        };
        lb.append(b);
      } else {
        lb.append(dataEl("div", label, "writing-log-item"));
      }
    }
    for (const w of warns) {
      const warnText = typeof w === "string" ? w : w?.message || String(w);
      lb.append(dataEl("div", warnText, "writing-log-item warn"));
    }
    if (entry.result.log_excerpt) {
      lb.append(dataEl("pre", entry.result.log_excerpt, "writing-log-raw"));
    }
    det.append(sum, lb);
    footerEl = det;
  }
  const emptyMessage = view?.render_error
    ? msg("workspace.files.pdfUnavailable", { error: view.render_error })
    : msg("workspace.writing.emptyPdf");
  const mounted = getWorkspaceFilesRuntime()?.renderPdfViewer?.(host, {
    pages: view?.pages || [],
    totalPages: view?.total_pages || 0,
    pdfPath: view?.path || data.path.replace(/\.tex$/i, ".pdf"),
    root,
    compiled: Boolean(view?.out_of_tree),
    sha256: view?.sha256 || "",
    projectId: store.activeProjectId || store.ctx?.project()?.id,
    source: "files",
    state: entry.pdfState,
    emptyMessage,
    footerEl,
  });
  mounted?.shell?.classList?.add("writing-pdf-pane");
}

function buildCompileButton(
  store: WritingStore,
  file: WritingFileData,
  rCtx: WritingContext,
  helpers: WritingExtHelpers,
): HTMLButtonElement {
  const root = normRoot(helpers?.getRoot?.());
  const entry = entryFor(store, root, file.path);
  const btn = el("button", undefined, "writing-compile-btn");
  btn.classList.toggle("is-compiling", Boolean(entry.compiling));
  btn.type = "button";
  btn.disabled = entry.compiling || Boolean(rCtx.readonly?.());
  if (entry.compiling) {
    btn.append(el("span", "", "writing-spinner"), el("span", msg("workspace.writing.compiling")));
  } else {
    const glyph = el("span", undefined, "writing-compile-glyph");
    glyph.append(icon("play", { size: 12 }));
    btn.append(glyph, el("span", msg("workspace.writing.compile")));
  }
  const errCount = entry.result && !entry.result.ok ? (entry.result.errors || []).length : 0;
  if (errCount > 0 && !entry.compiling) {
    btn.append(dataEl("span", String(errCount), "writing-err-badge"));
  }
  SimjectureI18n.attribute(btn, "title", () => {
    if (entry.result?.ok) {
      return t("workspace.writing.compileSuccess", {
        pages: entry.result.page_count || 0,
        ms: entry.result.duration_ms || 0,
      });
    }
    if (store.toolchain?.can_compile && store.toolchain?.preferred_engine) {
      return t("workspace.writing.compileHint", { engine: store.toolchain.preferred_engine });
    }
    return t("workspace.writing.compile");
  });
  btn.onclick = () => {
    void compileFile(store, root, file.path, helpers);
  };
  return btn;
}

export function createWorkspaceWriting(): WorkspaceWritingApi {
  const store = createWritingStore();
  let unsubscribePluginChange: (() => boolean) | null = null;

  const editorActions = {
    onSave: (root: string, path: string, content: string, helpers: WritingExtHelpers) =>
      saveFile(store, root, path, content, helpers),
    onCompile: (root: string, path: string, helpers: WritingExtHelpers) =>
      compileFile(store, root, path, helpers),
  };

  const dialogDeps = {
    fetchSnapshots: (pid: string, root: string, opts?: { force?: boolean }) =>
      fetchSnapshots(store, pid, root, opts),
    flushAllDirtyDraftsInRoot: (root: string, activePath: string, helpers: WritingExtHelpers) =>
      flushAllDirtyDraftsInRoot(store, root, activePath, helpers),
  };

  function init(options: WritingContext): void {
    store.ctx = options;
    store.disabledByHost = false;
    unsubscribePluginChange?.();
    unsubscribePluginChange =
      getWorkspacePluginsRuntime()?.onChange?.((pluginId, enabled) => {
        if (pluginId === "writing" && !enabled) {
          store.latexdiffModeByPath.clear();
        }
      }) || null;

    getWorkspacePluginsRuntime()?.registerFileExtension({
      id: "writing-files",
      pluginId: "writing",
      match: (file) => isSnapshotExt((file as WritingFileData | null)?.path),
      getViewModes: (file: WritingFileData, _rCtx: WritingContext, helpers: WritingExtHelpers) => {
        const pid = resetIfProjectChanged(store);
        const root = normRoot(helpers?.getRoot?.());
        if (isStudyRootId(root)) {
          if (isTex(file?.path)) {
            return [
              ["split", "workspace.writing.viewSplit"],
              ["pdf", "workspace.writing.previewPdf"],
            ];
          }
          return [];
        }
        if (pid) void fetchSnapshots(store, pid, root);
        if (isTex(file?.path)) {
          return [
            ["split", "workspace.writing.viewSplit"],
            ["pdf", "workspace.writing.previewPdf"],
            ["diff", "workspace.files.viewDiff"],
          ];
        }
        const snaps = pid ? snapBucket(store, pid, root).list : [];
        if (isSnapshotExt(file?.path) && (snaps.length > 0 || Boolean(file?.against))) {
          return [["diff", "workspace.files.viewDiff"]];
        }
        return [];
      },
      getHeaderActions: (
        file: WritingFileData,
        rCtx: WritingContext,
        helpers: WritingExtHelpers,
      ) => {
        const root = normRoot(helpers?.getRoot?.());
        return isTex(file?.path) && !isStudyRootId(root)
          ? [buildCompileButton(store, file, rCtx, helpers)]
          : [];
      },
      getOverflowActions: (
        file: WritingFileData,
        rCtx: WritingContext,
        helpers: WritingExtHelpers,
      ) => {
        const root = normRoot(helpers?.getRoot?.());
        const items: Array<{
          label: unknown;
          onclick?: () => void;
          href?: string;
          download?: string;
        }> = [];
        if (isTex(file?.path)) {
          const view = entryFor(store, root, file.path).pdfView;
          if (view?.download_url && store.ctx) {
            items.push({
              label: msg("workspace.writing.downloadPdf"),
              href: store.ctx.workspaceURL(view.download_url),
              download: (view.path || "document.pdf").split("/").pop(),
            });
          }
        }
        if (!rCtx?.readonly?.() && !isStudyRootId(root) && !helpers?.isRootReadOnly?.()) {
          items.push({
            label: msg("workspace.writing.saveVersionMenu"),
            onclick: () => openSaveVersionDialog(store, file, helpers, dialogDeps),
          });
        }
        return items;
      },

      getDiffOptions: (
        data: WritingFileData,
        _rCtx: WritingContext,
        helpers: WritingExtHelpers,
      ) => {
        const pid = resetIfProjectChanged(store);
        const root = normRoot(helpers?.getRoot?.());
        if (isStudyRootId(root)) return [];
        if (pid) void fetchSnapshots(store, pid, root);
        const snaps = pid ? snapBucket(store, pid, root).list : [];
        const opts: Array<{ value: string; label: unknown }> = snaps.map((snap) => {
          const ts = fmtSnapTime(snap.created_at);
          return { value: snap.name, label: ts ? `${snap.name} · ${ts}` : snap.name };
        });
        if (store.canLatexdiff && isTex(data.path)) {
          for (const snap of snaps) {
            opts.push({
              value: `${LD_PREFIX}${snap.name}`,
              label: msg("workspace.writing.latexdiffPdfOption", { name: snap.name }),
            });
          }
        }
        return opts;
      },
      getCustomDiffValue: (
        data: WritingFileData,
        _rCtx: WritingContext,
        helpers: WritingExtHelpers,
      ) => {
        const root = normRoot(helpers?.getRoot?.());
        if (!store.canLatexdiff || !isTex(data.path) || isStudyRootId(root)) return "";
        const ldSnap = store.latexdiffModeByPath.get(rKey(root, data.path)) || "";
        return ldSnap ? `${LD_PREFIX}${ldSnap}` : "";
      },
      onDiffOptionSelect: (
        val: string,
        data: WritingFileData,
        _rCtx: WritingContext,
        helpers: WritingExtHelpers,
      ) => {
        const root = normRoot(helpers?.getRoot?.());
        const key = rKey(root, data.path);
        if (!isStudyRootId(root) && store.canLatexdiff && val.startsWith(LD_PREFIX)) {
          const snapName = val.slice(LD_PREFIX.length);
          store.latexdiffModeByPath.set(key, snapName);
          void loadLatexdiffPdf(store, root, data.path, snapName, helpers);
          helpers.rerender?.();
          return true;
        }
        store.latexdiffModeByPath.delete(key);
        return false;
      },
      renderCustomDiff: (
        val: string,
        content: HTMLElement,
        data: WritingFileData,
        _rCtx: WritingContext,
        helpers: WritingExtHelpers,
      ) => {
        if (!store.canLatexdiff || !val.startsWith(LD_PREFIX)) return false;
        const root = normRoot(helpers?.getRoot?.());
        const snapName = val.slice(LD_PREFIX.length);
        const entry = store.latexdiffByKey.get(`${rKey(root, data.path)}::${snapName}`);
        if (!entry || entry.loading) {
          content.append(el("p", msg("workspace.writing.latexdiffLoading"), "writing-empty-note"));
          if (!entry) void loadLatexdiffPdf(store, root, data.path, snapName, helpers);
        } else if (entry.error || !(entry.data?.pages || []).length) {
          content.append(
            el(
              "p",
              entry.error || msg("workspace.writing.latexdiffUnavailable"),
              "writing-empty-note",
            ),
          );
        } else {
          getWorkspaceFilesRuntime()?.renderPdfViewer?.(content, {
            pages: entry.data?.pages || [],
            totalPages: entry.data?.page_count || entry.data?.pages?.length || 0,
            state: entry.pdfState,
            fixedDpi: true,
          });
        }
        return true;
      },

      renderView: (
        mode: string,
        body: HTMLElement,
        data: WritingFileData,
        rCtx: WritingContext,
        helpers: WritingExtHelpers,
      ) => {
        const root = normRoot(helpers?.getRoot?.());
        const canEdit =
          !data.truncated && data.kind !== "binary" &&
          !rCtx.readonly?.() && !isStudyRootId(root) && !helpers?.isRootReadOnly?.();
        if (mode === "primary" && isEditableExt(data.path) && canEdit) {
          body.append(buildDirectEditor(store, data, helpers, editorActions));
          return true;
        }
        if (mode === "split" && isTex(data.path)) {
          const grid = el("div", undefined, "writing-split-grid");
          const leftCol = el("div", undefined, "writing-split-col");
          const rightCol = el("div", undefined, "writing-split-col");
          if (canEdit) {
            leftCol.append(buildDirectEditor(store, data, helpers, editorActions));
          } else {
            const pre = dataEl(
              "pre",
              undefined,
              `file-viewer-code${helpers.isWrapped() ? " is-wrapped" : ""}`,
            );
            pre.append(dataEl("code", data.content || ""));
            leftCol.append(pre);
          }
          renderPdfPane(store, rightCol, data, helpers, canEdit);
          const resizer = attachWritingSplitResizer(grid);
          grid.append(leftCol, resizer, rightCol);
          body.append(grid);
          void ensurePdfLoaded(store, root, data.path, helpers);
          return true;
        }
        if (mode === "pdf" && isTex(data.path)) {
          renderPdfPane(store, body, data, helpers, canEdit);
          void ensurePdfLoaded(store, root, data.path, helpers);
          return true;
        }
        return false;
      },
    });

    if (options.hosted) {
      disableWritingForHost(store);
    } else {
      void fetchStatus(store);
    }
  }

  function enableForHost(): void {
    if (!store.ctx) return;
    store.disabledByHost = false;
    store.hostEnabled = true;
    void fetchStatus(store).then((status) => {
      if (status?.enabled && store.activeProjectId && !isWritingUnavailable(store)) {
        void fetchSnapshots(store, store.activeProjectId, "conversation");
      }
    });
  }

  function onProjectRender(project?: WritingProject | null): void {
    const pid = resetIfProjectChanged(store, project);
    if (pid && !isWritingUnavailable(store)) {
      void fetchSnapshots(store, pid, "conversation");
    }
  }

  function snapshotHasFile(root: string, snapName: string, relPath: string): boolean {
    return storeSnapshotHasFile(store, root, snapName, relPath);
  }

  return { init, enableForHost, onProjectRender, snapshotHasFile, isSnapshotFile: isSnapshotExt };
}
