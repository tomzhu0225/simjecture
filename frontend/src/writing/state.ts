import {
  type CompileEntry,
  type DraftRecord,
  isStudyRootId,
  type LatexdiffEntry,
  normRoot,
  rKey,
  sKey,
  type SnapshotBucket,
  type WritingContext,
  type WritingProject,
  type WritingStatusResponse,
} from "./types.ts";

export interface WritingStore {
  ctx: WritingContext | null;
  activeProjectId: string | null;
  toolchain: WritingStatusResponse | null;
  canLatexdiff: boolean;
  disabledByHost: boolean;
  hostEnabled: boolean;
  snapshotsByRoot: Map<string, SnapshotBucket>;
  compileByPath: Map<string, CompileEntry>;
  draftByPath: Map<string, DraftRecord>;
  inactiveDrafts: Map<string, Map<string, DraftRecord>>;
  saveChainByPath: Map<string, Promise<boolean>>;
  latexdiffModeByPath: Map<string, string>;
  latexdiffByKey: Map<string, LatexdiffEntry>;
  controllers: Map<string, AbortController>;
}

export function createWritingStore(): WritingStore {
  return {
    ctx: null,
    activeProjectId: null,
    toolchain: null,
    canLatexdiff: false,
    disabledByHost: false,
    hostEnabled: false,
    snapshotsByRoot: new Map(),
    compileByPath: new Map(),
    draftByPath: new Map(),
    inactiveDrafts: new Map(),
    saveChainByPath: new Map(),
    latexdiffModeByPath: new Map(),
    latexdiffByKey: new Map(),
    controllers: new Map(),
  };
}

export function abortAllRequests(
  store: WritingStore,
  { keepStatus = false }: { keepStatus?: boolean } = {},
): void {
  for (const [key, controller] of [...store.controllers.entries()]) {
    if (keepStatus && key === "status") continue;
    controller.abort();
    store.controllers.delete(key);
  }
}

export function beginRequest(store: WritingStore, reqKey: string): AbortController {
  const prev = store.controllers.get(reqKey);
  if (prev) prev.abort();
  const next = new AbortController();
  store.controllers.set(reqKey, next);
  return next;
}

export function finishRequest(
  store: WritingStore,
  reqKey: string,
  controller: AbortController,
): void {
  if (store.controllers.get(reqKey) === controller) {
    store.controllers.delete(reqKey);
  }
}

export function resetIfProjectChanged(
  store: WritingStore,
  projectOverride?: WritingProject | null,
): string | null {
  const pid = projectOverride?.id || store.ctx?.project()?.id || null;
  if (pid === store.activeProjectId) return pid;
  abortAllRequests(store, { keepStatus: true });
  // Keep only edited documents when leaving a chat. In-flight saves still
  // own this map, including the base revision for the next queued write.
  const previous = store.activeProjectId;
  if (previous) {
    for (const [key, draft] of store.draftByPath) {
      if (draft.text === draft.savedText && !store.saveChainByPath.has(sKey(previous, key))) {
        store.draftByPath.delete(key);
      }
    }
    if (store.draftByPath.size) store.inactiveDrafts.set(previous, store.draftByPath);
  }
  store.draftByPath = (pid && store.inactiveDrafts.get(pid)) || new Map();
  if (pid) store.inactiveDrafts.delete(pid);
  store.activeProjectId = pid;
  store.snapshotsByRoot.clear();
  store.compileByPath.clear();
  store.latexdiffModeByPath.clear();
  store.latexdiffByKey.clear();
  return pid;
}

export function snapBucket(store: WritingStore, pid: string | null, root: string): SnapshotBucket {
  const key = sKey(pid, root);
  let rec = store.snapshotsByRoot.get(key);
  if (!rec) {
    rec = { loaded: false, loading: false, failedAt: 0, list: [] };
    store.snapshotsByRoot.set(key, rec);
  }
  return rec;
}

export function suggestVersionName(store: WritingStore, pid: string, root: string): string {
  const used = new Set(snapBucket(store, pid, root).list.map((s) => s.name));
  let n = 1;
  while (used.has(`v${n}`)) n += 1;
  return `v${n}`;
}

export function snapshotHasFile(
  store: WritingStore,
  root: string,
  snapName: string,
  relPath: string,
): boolean {
  if (isStudyRootId(root)) return false;
  const rec = snapBucket(store, store.activeProjectId, root);
  const snap = rec.list.find((s) => s.name === snapName);
  return Boolean(snap?.files && Object.prototype.hasOwnProperty.call(snap.files, relPath));
}

export function entryFor(store: WritingStore, root: string, path: string): CompileEntry {
  const key = rKey(root, path);
  let e = store.compileByPath.get(key);
  if (!e) {
    e = {
      compiling: false,
      result: null,
      pdfView: null,
      logOpen: false,
      pdfState: { mode: "fit-width", scale: 1, scrollTop: 0, scrollLeft: 0, hasScroll: false },
      checkedPdfSig: null,
      pdfLoading: false,
    };
    store.compileByPath.set(key, e);
  }
  return e;
}

export function invalidateLatexdiffForFile(store: WritingStore, root: string, path: string): void {
  const prefix = `${rKey(normRoot(root), path)}::`;
  for (const k of [...store.latexdiffByKey.keys()]) {
    if (k.startsWith(prefix)) store.latexdiffByKey.delete(k);
  }
}
