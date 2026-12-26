import { openConflictDialog } from "./dialogs.ts";
import {
  beginRequest,
  entryFor,
  finishRequest,
  invalidateLatexdiffForFile,
  resetIfProjectChanged,
  snapBucket,
  type WritingStore,
} from "./state.ts";
import {
  type DraftRecord,
  getWorkspaceFilesRuntime,
  getWorkspacePluginsRuntime,
  isEditableExt,
  isStudyRootId,
  isTex,
  type LatexdiffEntry,
  msg,
  normRoot,
  qs,
  rKey,
  sKey,
  type WritingCompileResponse,
  type WritingDiffResponse,
  type WritingExtHelpers,
  type WritingFileData,
  type WritingSaveResponse,
  type WritingSnapshotsResponse,
  type WritingStatusResponse,
} from "./types.ts";

const SNAPSHOT_RETRY_BACKOFF_MS = 15_000;

interface ApiErrorLike {
  status?: number;
  message?: string;
  name?: string;
  data?: {
    error?: string;
    current_sha256?: string | null;
  };
}

export function disableWritingForHost(store: WritingStore): void {
  store.disabledByHost = true;
  store.hostEnabled = false;
  getWorkspacePluginsRuntime()?.setEnabled("writing", false, { silent: true });
}

export function isWritingUnavailable(store: WritingStore): boolean {
  return Boolean(
    !store.ctx ||
      (store.ctx.hosted && !store.hostEnabled) ||
      store.disabledByHost ||
      getWorkspacePluginsRuntime()?.isEnabled?.("writing") === false,
  );
}

export async function fetchStatus(store: WritingStore): Promise<WritingStatusResponse | null> {
  const ctx = store.ctx;
  if (!ctx) return null;
  if ((ctx.hosted && !store.hostEnabled) || store.disabledByHost) {
    disableWritingForHost(store);
    return null;
  }
  const controller = beginRequest(store, "status");
  try {
    const status = await ctx.api<WritingStatusResponse>("writing/status", undefined, {
      signal: controller.signal,
    });
    if (controller.signal.aborted) return null;
    store.toolchain = status;
    store.canLatexdiff = Boolean(status.can_latexdiff);
    getWorkspacePluginsRuntime()?.setEnabled("writing", Boolean(status.enabled));
    return status;
  } catch (err) {
    const apiErr = err as ApiErrorLike;
    if (apiErr?.status === 403 || apiErr?.status === 404) {
      disableWritingForHost(store);
    }
    return null;
  } finally {
    finishRequest(store, "status", controller);
  }
}

export async function fetchSnapshots(
  store: WritingStore,
  pid: string | null,
  root = "conversation",
  { force = false }: { force?: boolean } = {},
): Promise<void> {
  const ctx = store.ctx;
  const cleanRoot = normRoot(root);
  if (!pid || !ctx || isStudyRootId(cleanRoot) || isWritingUnavailable(store)) return;
  const rec = snapBucket(store, pid, cleanRoot);
  if (!force) {
    if (rec.loaded || rec.loading) return;
    if (rec.failedAt && Date.now() - rec.failedAt < SNAPSHOT_RETRY_BACKOFF_MS) return;
  }
  rec.loading = true;
  const reqKey = `snapshots::${sKey(pid, cleanRoot)}`;
  const controller = beginRequest(store, reqKey);
  try {
    const q: Record<string, string> = { project_id: pid, scope: "conversation" };
    if (cleanRoot !== "conversation") q.root = cleanRoot;
    const res = await ctx.api<WritingSnapshotsResponse>(`writing/snapshots?${qs(q)}`, undefined, {
      signal: controller.signal,
    });
    if (
      controller.signal.aborted ||
      pid !== store.activeProjectId ||
      store.snapshotsByRoot.get(sKey(pid, cleanRoot)) !== rec
    ) {
      return;
    }
    const hadCount = rec.list.length;
    rec.list = Array.isArray(res.snapshots) ? res.snapshots : [];
    store.canLatexdiff = Boolean(res.can_latexdiff);
    rec.loaded = true;
    rec.failedAt = 0;
    if (rec.list.length !== hadCount || rec.list.length > 0) {
      getWorkspaceFilesRuntime()?.refreshPluginUI?.();
    }
  } catch (err) {
    const apiErr = err as ApiErrorLike;
    if (apiErr?.status === 403 || apiErr?.status === 404) {
      disableWritingForHost(store);
    } else if (!controller.signal.aborted && apiErr?.name !== "AbortError") {
      rec.failedAt = Date.now();
    }
  } finally {
    rec.loading = false;
    finishRequest(store, reqKey, controller);
  }
}

export interface SaveFileOptions {
  silent?: boolean;
  overrideBaseSha?: string | null;
  omitBaseSha?: boolean;
}

async function performSaveFile(
  store: WritingStore,
  pid: string,
  drafts: Map<string, DraftRecord>,
  root: string,
  path: string,
  content: string,
  helpers: WritingExtHelpers | null | undefined,
  opts: SaveFileOptions = {},
): Promise<boolean> {
  const ctx = store.ctx;
  const stillActive = () => drafts === store.draftByPath && ctx?.project()?.id === pid;
  const cleanRoot = normRoot(root);
  if (
    !ctx ||
    !path ||
    ctx.readonly?.() ||
    isStudyRootId(cleanRoot) ||
    helpers?.isRootReadOnly?.()
  ) {
    return false;
  }
  const key = rKey(cleanRoot, path);
  const existingDraft = drafts.get(key);
  const baseSha = opts.omitBaseSha
    ? null
    : opts.overrideBaseSha || existingDraft?.baseSha256 || helpers?.getBaseSha256?.() || null;
  const payload: Record<string, unknown> = {
    project_id: pid,
    scope: "conversation",
    path,
    content,
  };
  if (cleanRoot !== "conversation") payload.root = cleanRoot;
  if (baseSha) payload.base_sha256 = baseSha;

  try {
    const data = await ctx.api<WritingSaveResponse>("writing/file", payload);
    const savedContent = typeof data.content === "string" ? data.content : content;
    const nextSha = data.sha256 || data.current_sha256 || null;
    const currentDraft = drafts.get(key);
    const liveNow = currentDraft?.text ?? helpers?.getLiveText?.();
    const stillMatchesSaved = liveNow === undefined || liveNow === content;
    if (currentDraft) {
      currentDraft.savedText = savedContent;
      currentDraft.baseSha256 = nextSha;
      currentDraft.text = stillMatchesSaved ? savedContent : liveNow;
    } else {
      drafts.set(key, {
        text: stillMatchesSaved ? savedContent : liveNow,
        savedText: savedContent,
        baseSha256: nextSha,
      });
    }
    helpers?.setBaseSha256?.(nextSha, savedContent);
    if (!stillActive()) return true;
    helpers?.setDirty?.(!stillMatchesSaved);
    invalidateLatexdiffForFile(store, cleanRoot, path);
    if (!opts.silent) ctx.notify(msg("workspace.writing.saved", { path }));
    await ctx.refreshProject?.(pid);
    return true;
  } catch (err) {
    const apiErr = err as ApiErrorLike;
    if (!stillActive()) return false;
    if (apiErr?.status === 409 || apiErr?.data?.error === "conflict") {
      const choice = await openConflictDialog(path);
      if (!stillActive()) return false;
      if (choice === "reload") {
        drafts.delete(key);
        helpers?.setDirty?.(false);
        helpers?.reload?.();
        ctx.notify(msg("workspace.writing.reloadedFromDisk", { path }));
        return false;
      }
      if (choice === "overwrite") {
        const curSha = apiErr.data?.current_sha256;
        return performSaveFile(store, pid, drafts, cleanRoot, path, content, helpers, {
          silent: opts.silent,
          overrideBaseSha: curSha || null,
          omitBaseSha: !curSha,
        });
      }
      return false;
    }
    ctx.notify(apiErr?.message || String(err), true);
    return false;
  }
}

export function saveFile(
  store: WritingStore,
  root: string,
  path: string,
  content: string,
  helpers: WritingExtHelpers | null | undefined,
  opts: SaveFileOptions = {},
): Promise<boolean> {
  // Bind the write to the document that queued it, even if another chat
  // becomes active before the previous save finishes.
  const pid = resetIfProjectChanged(store);
  if (!pid) return Promise.resolve(false);
  const drafts = store.draftByPath;
  const fileKey = rKey(normRoot(root), path);
  const key = sKey(pid, fileKey);
  const write = () => performSaveFile(store, pid, drafts, root, path, content, helpers, opts);
  const existingChain = store.saveChainByPath.get(key);
  const run = existingChain ? existingChain.then((ok) => ok && write()) : write();
  store.saveChainByPath.set(key, run);
  void run.finally(() => {
    if (store.saveChainByPath.get(key) === run) {
      store.saveChainByPath.delete(key);
      if (store.inactiveDrafts.get(pid) === drafts) {
        const draft = drafts.get(fileKey);
        if (draft && draft.text === draft.savedText) drafts.delete(fileKey);
        if (!drafts.size) store.inactiveDrafts.delete(pid);
      }
    }
  });
  return run;
}

export async function flushDirtyDraft(
  store: WritingStore,
  root: string,
  path: string,
  helpers: WritingExtHelpers | null | undefined,
): Promise<boolean> {
  const cleanRoot = normRoot(root);
  if (!isEditableExt(path) || isStudyRootId(cleanRoot) || helpers?.isRootReadOnly?.()) return true;
  const key = rKey(cleanRoot, path);
  const draft = store.draftByPath.get(key);
  const liveText = helpers?.getLiveText?.();
  const currentText = liveText !== undefined ? liveText : draft?.text;
  if (draft && liveText !== undefined) {
    draft.text = liveText;
  }
  const isDirty = Boolean(
    helpers?.isDirty?.() ||
      (draft && currentText !== undefined && currentText !== draft.savedText),
  );
  if (isDirty && currentText !== undefined) {
    return saveFile(store, cleanRoot, path, currentText, helpers, { silent: true });
  }
  return true;
}

export async function flushAllDirtyDraftsInRoot(
  store: WritingStore,
  root: string,
  activePath: string,
  helpers: WritingExtHelpers | null | undefined,
): Promise<boolean> {
  const cleanRoot = normRoot(root);
  const drafts = store.draftByPath;
  if (!(await flushDirtyDraft(store, cleanRoot, activePath, helpers))) return false;
  const prefix = `${cleanRoot}::`;
  for (const [key, draft] of drafts) {
    if (drafts !== store.draftByPath) return false;
    if (!key.startsWith(prefix)) continue;
    const relPath = key.slice(prefix.length);
    if (relPath === activePath || !isEditableExt(relPath)) continue;
    if (draft.text !== draft.savedText) {
      if (!(await saveFile(store, cleanRoot, relPath, draft.text, null, { silent: true }))) {
        return false;
      }
    }
  }
  return drafts === store.draftByPath;
}

function isSameActiveFile(
  helpers: WritingExtHelpers | null | undefined,
  cleanRoot: string,
  path: string,
): boolean {
  if (!helpers) return false;
  if (typeof helpers.getPath === "function" && helpers.getPath() !== path) return false;
  if (typeof helpers.getRoot === "function" && normRoot(helpers.getRoot()) !== cleanRoot) {
    return false;
  }
  return true;
}

export async function ensurePdfLoaded(
  store: WritingStore,
  root: string,
  path: string,
  helpers: WritingExtHelpers | null | undefined,
): Promise<void> {
  const ctx = store.ctx;
  const pid = resetIfProjectChanged(store);
  const cleanRoot = normRoot(root);
  if (!ctx || !pid || !isTex(path)) return;
  const entry = entryFor(store, cleanRoot, path);
  if (entry.pdfLoading || entry.compiling) return;

  const pdfPath = path.replace(/\.tex$/i, ".pdf");
  const pdfFile = (ctx.project()?.files || []).find(
    (f) => f.name === pdfPath && normRoot(f.root) === cleanRoot,
  );
  if (!pdfFile) return;

  const pdfSig = `${pdfFile.mtime ?? ""}:${pdfFile.bytes ?? pdfFile.size ?? ""}`;
  if (entry.checkedPdfSig === pdfSig && entry.pdfView) return;

  entry.pdfLoading = true;
  const reqKey = `pdf::${rKey(cleanRoot, path)}`;
  const controller = beginRequest(store, reqKey);
  try {
    const q: Record<string, string> = { id: pid, path: pdfPath, source: "files" };
    if (cleanRoot !== "conversation") q.root = cleanRoot;
    const data = await ctx.api<WritingFileData>(`file-content?${qs(q)}`, undefined, {
      signal: controller.signal,
    });
    if (controller.signal.aborted || pid !== store.activeProjectId || entry.compiling) return;
    if (data.kind === "pdf" && (data.pages || []).length) {
      entry.pdfView = {
        path: data.path,
        sha256: data.sha256 || "",
        download_url: data.download_url,
        pages: data.pages || [],
        total_pages: data.total_pages || (data.pages || []).length,
      };
      entry.checkedPdfSig = pdfSig;
      if (isSameActiveFile(helpers, cleanRoot, path)) {
        helpers?.rerender?.();
      }
    }
  } catch {
    // Allow retry on next render or mtime change.
  } finally {
    entry.pdfLoading = false;
    finishRequest(store, reqKey, controller);
  }
}

export function canUseSplitMode(): boolean {
  if (typeof matchMedia === "function" && matchMedia("(max-width: 900px)").matches) return false;
  const split = document.getElementById("research-layout");
  const total = split ? split.getBoundingClientRect().width : window.innerWidth;
  return total >= 760;
}

export async function compileFile(
  store: WritingStore,
  root: string,
  path: string,
  helpers: WritingExtHelpers | null | undefined,
): Promise<void> {
  const ctx = store.ctx;
  const pid = resetIfProjectChanged(store);
  const cleanRoot = normRoot(root);
  if (!ctx || !pid || !isTex(path) || ctx.readonly?.() || isStudyRootId(cleanRoot)) return;
  const entry = entryFor(store, cleanRoot, path);
  if (entry.compiling) return;
  if (!(await flushDirtyDraft(store, cleanRoot, path, helpers))) return;
  if (pid !== store.activeProjectId) return;

  const liveWrap = document.querySelector<HTMLElement>(
    "#file-viewer-pane .writing-pdf-pane .file-viewer-pdf-pages",
  );
  if (liveWrap) {
    entry.pdfState.scrollTop = liveWrap.scrollTop;
    entry.pdfState.scrollLeft = liveWrap.scrollLeft;
    entry.pdfState.hasScroll = true;
  }

  entry.compiling = true;
  if (isSameActiveFile(helpers, cleanRoot, path)) helpers?.rerender?.();
  let didRerender = false;
  const reqKey = `compile::${rKey(cleanRoot, path)}`;
  const controller = beginRequest(store, reqKey);
  try {
    const body: Record<string, unknown> = { project_id: pid, scope: "conversation", path };
    if (cleanRoot !== "conversation") body.root = cleanRoot;
    const res = await ctx.api<WritingCompileResponse>("writing/compile", body, {
      signal: controller.signal,
    });
    if (controller.signal.aborted || pid !== store.activeProjectId) return;
    entry.result = res;
    if (res.ok) {
      entry.pdfView = {
        path: res.pdf_relpath,
        sha256: res.sha256 || "",
        out_of_tree: Boolean(res.out_of_tree),
        download_url: res.pdf_download_url,
        pages: res.pages || [],
        total_pages: res.page_count || (res.pages || []).length,
        render_error: res.render_error,
      };
      entry.logOpen = false;
      ctx.notify(
        msg("workspace.writing.compileSuccess", {
          pages: res.page_count || 0,
          ms: res.duration_ms || 0,
        }),
      );
    } else {
      entry.logOpen = true;
      const errCount = (res.errors || []).length;
      const failMsg =
        typeof SimjectureI18n.plural === "function"
          ? SimjectureI18n.live(() =>
              SimjectureI18n.plural(
                errCount,
                "workspace.writing.compileFailed.one",
                "workspace.writing.compileFailed.other",
              ),
            )
          : msg("workspace.writing.compileFailed", { count: errCount });
      ctx.notify(failMsg, true);
    }
    await ctx.refreshProject?.(pid);
    if (pid !== store.activeProjectId) return;
    entry.compiling = false;
    if (isSameActiveFile(helpers, cleanRoot, path)) {
      const mode = helpers?.getMode?.() || "primary";
      didRerender = true;
      if (mode === "primary") {
        helpers?.setMode?.(canUseSplitMode() ? "split" : "pdf");
      } else {
        helpers?.rerender?.();
      }
    }
  } catch (err) {
    const apiErr = err as ApiErrorLike;
    if (!controller.signal.aborted && apiErr?.name !== "AbortError") {
      ctx.notify(apiErr?.message || String(err), true);
    }
  } finally {
    entry.compiling = false;
    finishRequest(store, reqKey, controller);
    if (!didRerender && pid === store.activeProjectId && isSameActiveFile(helpers, cleanRoot, path)) {
      helpers?.rerender?.();
    }
  }
}

export async function loadLatexdiffPdf(
  store: WritingStore,
  root: string,
  path: string,
  snapName: string,
  helpers: WritingExtHelpers | null | undefined,
): Promise<void> {
  const ctx = store.ctx;
  const pid = resetIfProjectChanged(store);
  const cleanRoot = normRoot(root);
  if (!ctx || !pid || !store.canLatexdiff || !isTex(path) || isStudyRootId(cleanRoot)) return;
  const key = `${rKey(cleanRoot, path)}::${snapName}`;
  const existing = store.latexdiffByKey.get(key);
  if (existing?.loading || existing?.data) return;

  const entry: LatexdiffEntry = {
    loading: true,
    data: null,
    error: null,
    pdfState: { mode: "fit-width", scale: 1, scrollTop: 0, scrollLeft: 0, hasScroll: false },
  };
  store.latexdiffByKey.set(key, entry);
  const reqKey = `latexdiff::${key}`;
  const controller = beginRequest(store, reqKey);
  try {
    const body: Record<string, unknown> = {
      project_id: pid,
      scope: "conversation",
      path,
      snapshot: snapName,
      compile_latexdiff: true,
      include_visual_diff: false,
    };
    if (cleanRoot !== "conversation") body.root = cleanRoot;
    const res = await ctx.api<WritingDiffResponse>("writing/diff", body, {
      signal: controller.signal,
    });
    if (controller.signal.aborted || pid !== store.activeProjectId) return;
    const ld = res.latexdiff || null;
    if (!ld?.compiled || !(ld.pages || []).length) {
      entry.data = null;
      entry.error = ld?.reason || msg("workspace.writing.latexdiffUnavailable");
    } else {
      entry.data = ld;
      entry.error = null;
    }
  } catch (err) {
    const apiErr = err as ApiErrorLike;
    if (!controller.signal.aborted && apiErr?.name !== "AbortError") {
      entry.data = null;
      entry.error = apiErr?.message || String(err);
    }
  } finally {
    entry.loading = false;
    finishRequest(store, reqKey, controller);
    if (pid === store.activeProjectId) {
      helpers?.rerender?.();
    }
  }
}
