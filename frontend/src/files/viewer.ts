import { copyToClipboard } from "../shared/clipboard.ts";
import { $, dataEl, el } from "../shared/dom.ts";
import { formatBytes } from "../shared/format.ts";
import { icon, type IconName } from "../shared/icons.ts";
import {
  buildStructuredDiff,
  renderDiffPanel,
  type SessionAgainstStore,
} from "./diff.ts";
import { cleanupPdfViewers, renderPdfViewer } from "./pdf.ts";
import {
  type ActiveFileState,
  type FileContentResponse,
  fileKey,
  type FilesContext,
  type FilesExtHelpers,
  type FilesExtension,
  getWorkspaceFolders,
  getWorkspacePanels,
  getWorkspacePlugins,
  getWorkspaceRich,
  isSafeAppUrl,
  isStudyRootId,
  normRoot,
  type OpenFileOptions,
  safeChangeClass,
  STUDY_DEFAULT_LABEL,
  STUDY_NAMED_PREFIX,
  studyRootLabelText,
} from "./types.ts";

// i18n-technical-start: language token allowlist, dirty-dot SVG, and live-refresh gate
const SAFE_LANG_RE = /^[a-z0-9_+-]+$/i;
const SVG_NS = "http://www.w3.org/2000/svg";

export function safeLanguageClass(lang: string | null | undefined): string {
  if (!lang || lang === "plaintext" || !SAFE_LANG_RE.test(lang)) return "";
  return lang;
}

export function shouldLiveRefresh(
  activeFile: Pick<
    ActiveFileState,
    "mtime" | "bytes" | "inFlight" | "dirty" | "projectId" | "source" | "path" | "root"
  > | null,
  projectId: string,
  latest: { mtime?: number | null; bytes?: number; size?: number } | null | undefined,
  editorFocused: boolean,
): boolean {
  if (!activeFile || !latest) return false;
  if (activeFile.dirty || editorFocused) return false;
  if (activeFile.projectId !== projectId || activeFile.source !== "files") return false;
  if (activeFile.mtime === null || activeFile.inFlight) return false;
  return latest.mtime !== activeFile.mtime || (latest.bytes ?? latest.size) !== activeFile.bytes;
}

export function isWritingEditorFocused(pane?: HTMLElement | null): boolean {
  const active = document.activeElement;
  if (!active || !active.classList?.contains("writing-editor-textarea")) return false;
  return pane ? pane.contains(active) : true;
}

function createDirtyDot(): HTMLSpanElement {
  const dot = el("span", undefined, "file-viewer-dirty-dot");
  const svg = document.createElementNS(SVG_NS, "svg");
  svg.setAttribute("width", "8");
  svg.setAttribute("height", "8");
  svg.setAttribute("viewBox", "0 0 8 8");
  svg.setAttribute("aria-hidden", "true");
  svg.setAttribute("class", "ui-icon");
  const circle = document.createElementNS(SVG_NS, "circle");
  circle.setAttribute("cx", "4");
  circle.setAttribute("cy", "4");
  circle.setAttribute("r", "3");
  circle.setAttribute("fill", "currentColor");
  svg.appendChild(circle);
  dot.append(svg);
  SimjectureI18n.attribute(dot, "title", () => SimjectureI18n.t("workspace.writing.unsavedHint"));
  return dot;
}
// i18n-technical-end

export function iconButton(
  name: IconName,
  key: string,
  onclick: () => void,
  extraClass?: string,
): HTMLButtonElement {
  const button = el("button", undefined, extraClass ? `file-viewer-icon ${extraClass}` : "file-viewer-icon");
  button.type = "button";
  button.append(icon(name, { size: 16 }));
  SimjectureI18n.attribute(button, "title", () => SimjectureI18n.t(key));
  SimjectureI18n.attribute(button, "aria-label", () => SimjectureI18n.t(key));
  button.onclick = onclick;
  return button;
}

export function isWide(): boolean {
  return (getWorkspacePanels()?.getWideMode?.() || "normal") !== "normal";
}

export function setWide(wide: boolean, opts?: { persist?: boolean }): void {
  const mode = wide ? "wide" : "normal";
  getWorkspacePanels()?.setWideMode?.(mode, opts);
}

export function setViewerOpenState(openState: boolean): void {
  const shell = document.querySelector(".files-panel-shell");
  const tabPanel = document.querySelector('#inspector-tabs wa-tab-panel[name="files"]');
  if (shell) shell.classList.toggle("has-active-file", Boolean(openState));
  if (tabPanel) tabPanel.classList.toggle("has-active-file", Boolean(openState));
}

export function renderStatusViewerShell(
  pane: HTMLElement,
  target: Pick<ActiveFileState, "path" | "root" | "source">,
  message: unknown,
  isError: boolean,
  onClose: () => void,
): void {
  cleanupPdfViewers(pane);
  pane.hidden = false;
  setViewerOpenState(true);
  const head = el("div", undefined, "file-viewer-head");
  head.append(iconButton("chevron-left", "workspace.files.allFiles", onClose, "file-viewer-back"));

  const titleBox = el("div", undefined, "file-viewer-title");
  const rootId = target.source === "files" ? normRoot(target.root) : "conversation";
  if (rootId !== "conversation") {
    const prefix = isStudyRootId(rootId)
      ? SimjectureI18n.live(() => `${SimjectureI18n.t("workspace.files.studyFilesRoot")} /`)
      : `${rootId} /`;
    titleBox.append(el("span", prefix, "file-viewer-root-prefix"));
  }
  const nameEl = dataEl("strong", target.path);
  SimjectureI18n.attribute(nameEl, "title", () => target.path);
  titleBox.append(nameEl);
  head.append(titleBox);

  const body = el("div", undefined, "file-viewer-body");
  const box = el(
    "div",
    message,
    isError ? "file-viewer-binary error-text" : "file-viewer-binary",
  );
  if (isError) box.setAttribute("role", "alert");
  body.append(box);
  pane.replaceChildren(head, body);
}

export interface OverflowController {
  dismiss: () => void;
  open: (
    anchor: HTMLButtonElement,
    data: FileContentResponse,
    siblings: string[],
    exts: FilesExtension[],
    helpers: FilesExtHelpers,
  ) => void;
}

export function createOverflowController(
  getCtx: () => FilesContext | null,
  getActiveFile: () => ActiveFileState | null,
  onOpen: (path: string, opts?: OpenFileOptions) => Promise<void>,
): OverflowController {
  let activeClose: (() => void) | null = null;

  const dismiss = (): void => {
    if (!activeClose) return;
    const fn = activeClose;
    activeClose = null;
    fn();
  };

  const open = (
    anchor: HTMLButtonElement,
    data: FileContentResponse,
    siblings: string[],
    exts: FilesExtension[],
    helpers: FilesExtHelpers,
  ): void => {
    const parent = anchor.parentElement;
    if (!parent) return;
    const existing = parent.querySelector(".file-viewer-overflow-menu");
    dismiss();
    if (existing) return;
    const ctx = getCtx();
    const activeFile = getActiveFile();
    if (!ctx || !activeFile) return;

    const controller = new AbortController();
    const { signal } = controller;
    const menu = el("div", undefined, "file-viewer-overflow-menu");
    menu.setAttribute("role", "menu");
    const focusables: HTMLElement[] = [];

    const closeMenu = (restoreFocus = false): void => {
      if (signal.aborted) return;
      controller.abort();
      menu.remove();
      anchor.setAttribute("aria-expanded", "false");
      if (activeClose === closeAndReset) activeClose = null;
      if (restoreFocus && anchor.isConnected) anchor.focus({ preventScroll: true });
    };
    const closeAndReset = (): void => closeMenu(false);
    activeClose = closeAndReset;

    const addItem = (
      label: unknown,
      onclick: (() => void | Promise<void>) | null | undefined,
      href: string | null = null,
      download: string | null = null,
    ): void => {
      if (href && !isSafeAppUrl(href)) return;
      const node = el(href ? "a" : "button", label, "file-viewer-overflow-item");
      node.setAttribute("role", "menuitem");
      if (href) {
        const a = node as HTMLAnchorElement;
        a.href = href;
        if (download) a.download = download;
        a.onclick = () => closeMenu(false);
      } else {
        const b = node as HTMLButtonElement;
        b.type = "button";
        b.onclick = () => {
          closeMenu(false);
          void onclick?.();
        };
      }
      menu.append(node);
      focusables.push(node);
    };

    const index = siblings.indexOf(data.path);
    if (index >= 0 && siblings.length > 1) {
      const keepDiff = activeFile.viewMode === "diff" ? "diff" : null;
      const curRoot = normRoot(activeFile.root);
      const step = (delta: number) => () => {
        void onOpen(siblings[(index + delta + siblings.length) % siblings.length], {
          source: "files",
          root: curRoot,
          preferredView: keepDiff,
        });
      };
      addItem(SimjectureI18n.message("workspace.files.previous"), step(-1));
      addItem(SimjectureI18n.message("workspace.files.next"), step(1));
    }
    if (data.content !== undefined) {
      addItem(SimjectureI18n.message("ui.copy"), async () => {
        const text = helpers.getLiveText() ?? data.content ?? "";
        const outcome = await copyToClipboard(text);
        ctx.notify(
          SimjectureI18n.message(outcome === "copied" ? "ui.copied" : "ui.press-ctrl-c-to-copy"),
        );
      });
      addItem(
        SimjectureI18n.message(activeFile.wrap ? "workspace.files.wrapOff" : "workspace.files.wrapOn"),
        () => helpers.setWrapped(!activeFile.wrap),
      );
    }
    if (data.download_url && isSafeAppUrl(data.download_url)) {
      addItem(
        SimjectureI18n.message("workspace.files.download"),
        null,
        ctx.workspaceURL(data.download_url),
        data.name,
      );
    }
    for (const ext of exts) {
      for (const item of ext.getOverflowActions?.(data, ctx, helpers) || []) {
        addItem(item.label, item.onclick, item.href || null, item.download || null);
      }
    }

    parent.append(menu);
    anchor.setAttribute("aria-expanded", "true");
    focusables[0]?.focus({ preventScroll: true });

    let armed = false;
    queueMicrotask(() => {
      if (!signal.aborted) armed = true;
    });

    menu.addEventListener(
      "keydown",
      (e: KeyboardEvent) => {
        if (!focusables.length) return;
        const curIdx = focusables.indexOf(document.activeElement as HTMLElement);
        if (e.key === "ArrowDown") {
          e.preventDefault();
          focusables[(curIdx + 1) % focusables.length].focus();
        } else if (e.key === "ArrowUp") {
          e.preventDefault();
          focusables[(curIdx - 1 + focusables.length) % focusables.length].focus();
        } else if (e.key === "Home") {
          e.preventDefault();
          focusables[0].focus();
        } else if (e.key === "End") {
          e.preventDefault();
          focusables[focusables.length - 1].focus();
        } else if (e.key === "Escape") {
          e.preventDefault();
          closeMenu(true);
        }
      },
      { signal },
    );

    const onOutside = (e: Event): void => {
      if (!armed) return;
      const target = e.target as Node | null;
      if (target && (menu.contains(target) || anchor.contains(target))) return;
      closeMenu(false);
    };
    const onDocKey = (e: KeyboardEvent): void => {
      if (e.key === "Escape") {
        e.preventDefault();
        closeMenu(true);
      }
    };
    document.addEventListener("pointerdown", onOutside, { capture: true, signal });
    document.addEventListener("click", onOutside, { capture: true, signal });
    document.addEventListener("keydown", onDocKey, { capture: true, signal });
  };

  return { dismiss, open };
}

function bindMarkdownLocalLinks(
  mdBox: HTMLElement,
  projectId: string,
  defaultRoot: string,
  onOpen: (path: string, opts?: OpenFileOptions) => Promise<void>,
): void {
  mdBox.addEventListener("click", (event: MouseEvent) => {
    if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey || event.button !== 0) {
      return;
    }
    const target = event.target instanceof Element ? event.target.closest<HTMLAnchorElement>("a[href]") : null;
    if (!target || target.closest("figure.chat-figure")) return;
    const rawHref = target.getAttribute("href") || "";
    if (!rawHref.includes("/api/workspace/file?")) return;
    try {
      const parsed = new URL(rawHref, location.origin);
      if (parsed.pathname !== "/api/workspace/file") return;
      if (parsed.searchParams.get("id") !== projectId) return;
      const relPath = parsed.searchParams.get("path");
      if (!relPath) return;
      event.preventDefault();
      const linkRoot = parsed.searchParams.get("root") || defaultRoot || "conversation";
      void onOpen(relPath, { source: "files", root: linkRoot });
    } catch {
      // Leave non-parseable URLs to default navigation.
    }
  });
}

export function renderViewerBody(
  body: HTMLElement,
  data: FileContentResponse,
  activeFile: ActiveFileState,
  ctx: FilesContext,
  exts: FilesExtension[],
  extHelpers: FilesExtHelpers,
  onOpen: (path: string, opts?: OpenFileOptions) => Promise<void>,
): void {
  if (activeFile.viewMode === "diff") {
    renderDiffPanel(body, data, ctx, exts, extHelpers);
    return;
  }
  for (const ext of exts) {
    if (ext.renderView?.(activeFile.viewMode, body, data, ctx, extHelpers)) return;
  }
  if (data.kind === "image") {
    const img = el("img", undefined, "file-viewer-image");
    if (data.preview_url && isSafeAppUrl(data.preview_url)) {
      img.src = ctx.workspaceURL(data.preview_url);
    }
    img.alt = data.name;
    body.append(img);
    return;
  }
  if (data.kind === "pdf") {
    const pages = Array.isArray(data.pages) ? data.pages : [];
    if (!pages.length) {
      const notice = data.render_error
        ? SimjectureI18n.message("workspace.files.pdfUnavailable", { error: data.render_error })
        : SimjectureI18n.message("workspace.files.binaryNotice", { size: formatBytes(data.bytes) });
      body.append(el("div", notice, "file-viewer-binary"));
      return;
    }
    if (!activeFile.pdfState) {
      activeFile.pdfState = { mode: "fit-width", scale: 1, scrollTop: 0, scrollLeft: 0, hasScroll: false };
    }
    renderPdfViewer(
      body,
      {
        pages,
        totalPages: data.total_pages || pages.length,
        pdfPath: data.path,
        root: normRoot(activeFile.root),
        sha256: data.sha256 || "",
        projectId: activeFile.projectId,
        source: activeFile.source,
        simulation: activeFile.simulation,
        state: activeFile.pdfState,
      },
      ctx.workspaceURL,
    );
    return;
  }
  if (data.kind === "binary") {
    body.append(
      el(
        "div",
        SimjectureI18n.message("workspace.files.binaryNotice", { size: formatBytes(data.bytes) }),
        "file-viewer-binary",
      ),
    );
    return;
  }

  if (data.kind === "markdown" && activeFile.viewMode === "primary") {
    const mdBox = el("div", undefined, "file-viewer-markdown");
    getWorkspaceRich()?.render(mdBox, data.content || "", ctx.project());
    bindMarkdownLocalLinks(mdBox, activeFile.projectId, normRoot(activeFile.root), onOpen);
    body.append(mdBox);
    return;
  }
  if (data.kind === "table" && activeFile.viewMode === "primary" && data.table) {
    const wrap = dataEl("div", undefined, "file-viewer-table-wrap");
    const table = dataEl("table", undefined, "file-viewer-table");
    if (data.table.headers?.length) {
      const thead = dataEl("thead");
      const tr = dataEl("tr");
      for (const col of data.table.headers) tr.append(dataEl("th", col));
      thead.append(tr);
      table.append(thead);
    }
    const tbody = dataEl("tbody");
    for (const row of data.table.rows || []) {
      const tr = dataEl("tr");
      for (const cell of row) tr.append(dataEl("td", cell));
      tbody.append(tr);
    }
    table.append(tbody);
    wrap.append(table);
    body.append(wrap);
    return;
  }
  const pre = dataEl("pre", undefined, `file-viewer-code${activeFile.wrap ? " is-wrapped" : ""}`);
  const code = dataEl("code", data.content || "");
  const safeLang = safeLanguageClass(data.language);
  if (safeLang) {
    code.className = `language-${safeLang}`;
  }
  pre.append(code);
  body.append(pre);
  if (safeLang && window.hljs?.getLanguage?.(safeLang)) {
    try {
      window.hljs.highlightElement(code);
    } catch {
      // Fall back to plain code text when highlighting fails.
    }
  }
}

export function computeViewModes(
  data: FileContentResponse,
  activeFile: ActiveFileState,
  ctx: FilesContext,
  exts: FilesExtension[],
  extHelpers: FilesExtHelpers,
  rootIsGit: boolean,
): Array<[string, string]> {
  const modes: Array<[string, string]> = [];
  if (data.kind === "markdown") {
    modes.push(["primary", "workspace.files.viewRendered"], ["raw", "workspace.files.viewSource"]);
  } else if (data.kind === "table") {
    modes.push(["primary", "workspace.files.viewTable"], ["raw", "workspace.files.viewRaw"]);
  } else if (data.kind === "text") {
    modes.push(["primary", "workspace.files.viewCode"]);
  }
  for (const ext of exts) {
    for (const entry of ext.getViewModes?.(data, ctx, extHelpers) || []) {
      if (!modes.some(([id]) => id === entry[0])) modes.push(entry);
    }
  }
  const isTextKind = data.kind === "text" || data.kind === "markdown" || data.kind === "table";
  if (
    (data.diff?.has_diff || (rootIsGit && isTextKind) || activeFile.against) &&
    !modes.some(([id]) => id === "diff")
  ) {
    modes.push(["diff", "workspace.files.viewDiff"]);
  }
  return modes;
}

export interface ViewerRenderDeps {
  ctx: FilesContext;
  activeFile: ActiveFileState;
  activeData: FileContentResponse;
  sessionAgainst: SessionAgainstStore;
  overflow: OverflowController;
  onClose: () => void;
  onOpen: (path: string, opts?: OpenFileOptions) => Promise<void>;
  onLoad: (target: ActiveFileState, opts?: { silent?: boolean }) => Promise<void>;
  onAutoWiden: () => void;
  onRerender: (restoreScroll?: number) => void;
}

export function renderViewer(
  deps: ViewerRenderDeps,
  restoreScroll = 0,
  options: { preserveFocusedEditor?: boolean } = {},
): void {
  const pane = $("file-viewer-pane");
  const { ctx, activeFile, activeData: data, sessionAgainst, overflow } = deps;
  if (!pane || !activeFile) return;

  const rootId = activeFile.source === "files" ? normRoot(activeFile.root) : "conversation";
  const effectiveRootId = data.root_id || data.root || rootId;
  const isStudyRoot = isStudyRootId(effectiveRootId);
  const att =
    rootId !== "conversation"
      ? getWorkspaceFolders()?.getAttachment?.(activeFile.projectId, rootId)
      : null;
  const rawRootLabel =
    rootId !== "conversation"
      ? att?.label || data.root_label || data.source_label || effectiveRootId
      : "";
  const studyRootIds = isStudyRoot
    ? new Set((ctx.project()?.files || []).map((f) => f.root).filter((r) => isStudyRootId(r)))
    : null;
  const isMultiStudyLabel =
    isStudyRoot &&
    (rawRootLabel.startsWith(STUDY_NAMED_PREFIX) ||
      (rawRootLabel !== STUDY_DEFAULT_LABEL && (studyRootIds?.size || 0) > 1));
  const rootLabel = isStudyRoot
    ? studyRootLabelText(effectiveRootId, rawRootLabel, isMultiStudyLabel)
    : rawRootLabel;
  const rootReadOnly = Boolean(
    isStudyRoot ||
      data.truncated ||
      data.kind === "binary" ||
      att?.mode === "ro" ||
      data.mode === "ro" ||
      data.root_mode === "ro" ||
      data.read_only,
  );
  const rootIsGit = Boolean(att?.is_git || data.is_git);
  const alsoEditing = !rootReadOnly
    ? Array.isArray(att?.also_editing) && att.also_editing.length
      ? att.also_editing
      : Array.isArray(data.also_editing)
        ? data.also_editing
        : []
    : [];

  const exts = (
    activeFile.source === "files"
      ? getWorkspacePlugins()?.getFileExtensions?.(data, ctx) || []
      : []
  ) as unknown as FilesExtension[];

  const dirtyDot = createDirtyDot();
  dirtyDot.hidden = !activeFile.dirty;
  const statusRight = el("span", "", "file-viewer-status-right");
  let liveTextGetter: (() => string) | null = null;
  const extHelpers: FilesExtHelpers = {
    getMode: () => activeFile.viewMode || "primary",
    setMode: (modeId: string) => {
      activeFile.viewMode = modeId;
      if (modeId === "split" && !isWide()) {
        setWide(true, { persist: false });
        deps.onAutoWiden();
      }
      deps.onRerender(0);
      if (modeId === "diff" && activeFile.source === "files" && !activeFile.inFlight) {
        void deps.onLoad(activeFile, { silent: true });
      }
    },
    getPath: () => activeFile.path,
    getRoot: () => rootId,
    getRootLabel: () =>
      isStudyRoot ? studyRootLabelText(effectiveRootId, rawRootLabel, isMultiStudyLabel) : rootLabel,
    isRootReadOnly: () => rootReadOnly,
    isRootGit: () => rootIsGit,
    getBaseSha256: () => activeFile.sha256 || data.sha256 || data.content_sha256 || null,
    setBaseSha256: (sha: string | null, savedContent?: string) => {
      activeFile.sha256 = sha || null;
      data.sha256 = sha || null;
      // A mode change can redraw from this cache before the next file fetch.
      if (savedContent !== undefined) data.content = savedContent;
    },
    isDirty: () => Boolean(activeFile.dirty),
    setDirty: (val: boolean) => {
      activeFile.dirty = Boolean(val);
      dirtyDot.hidden = !activeFile.dirty;
    },
    setLiveTextGetter: (fn) => {
      liveTextGetter = fn;
    },
    getLiveText: () => liveTextGetter?.(),
    setStatusText: (val: unknown) => {
      SimjectureI18n.content(statusRight, val || "");
    },
    isWrapped: () => Boolean(activeFile.wrap),
    setWrapped: (val: boolean) => {
      activeFile.wrap = Boolean(val);
      const scroll = pane.querySelector(".file-viewer-body")?.scrollTop || 0;
      deps.onRerender(scroll);
    },
    getAgainst: () => activeFile.against || "",
    setAgainst: (snapName: string) => {
      if (activeFile.source !== "files") return;
      const clean = String(snapName || "");
      activeFile.against = clean;
      sessionAgainst.byPath.set(fileKey(rootId, activeFile.path), clean);
      sessionAgainst.last = { root: rootId, against: clean };
      void deps.onLoad(activeFile, { silent: true });
    },
    renderStructuredDiff: (container, diff) => {
      container.append(buildStructuredDiff(diff));
    },
    reload: () => {
      void deps.onLoad(activeFile, { silent: true });
    },
    rerender: () => {
      const scroll = pane.querySelector(".file-viewer-body")?.scrollTop || 0;
      deps.onRerender(scroll);
    },
  };

  const modes = computeViewModes(data, activeFile, ctx, exts, extHelpers, rootIsGit);
  if (!modes.some(([id]) => id === activeFile.viewMode)) {
    activeFile.viewMode = modes[0]?.[0] || "primary";
  }

  if (options.preserveFocusedEditor && isWritingEditorFocused(pane)) {
    const existingModeGroup = pane.querySelector(".file-viewer-modes");
    if (existingModeGroup) {
      existingModeGroup.replaceChildren();
      if (modes.length > 1) {
        for (const [modeId, labelKey] of modes) {
          const btn = el("button", SimjectureI18n.message(labelKey));
          btn.type = "button";
          btn.dataset.viewerMode = modeId;
          btn.setAttribute("aria-pressed", String(activeFile.viewMode === modeId));
          btn.onclick = () => extHelpers.setMode(modeId);
          existingModeGroup.append(btn);
        }
      }
    }
    return;
  }

  overflow.dismiss();
  cleanupPdfViewers(pane);
  pane.hidden = false;
  pane.replaceChildren();

  const head = el("div", undefined, "file-viewer-head");
  head.append(iconButton("chevron-left", "workspace.files.allFiles", deps.onClose, "file-viewer-back"));

  const titleBox = el("div", undefined, "file-viewer-title");
  if (isStudyRoot) {
    titleBox.append(
      el(
        "span",
        SimjectureI18n.live(
          () => `${studyRootLabelText(effectiveRootId, rawRootLabel, isMultiStudyLabel)} /`,
        ),
        "file-viewer-root-prefix",
      ),
    );
  } else if (rootLabel) {
    titleBox.append(dataEl("span", `${rootLabel} /`, "file-viewer-root-prefix"));
  }

  const siblings =
    activeFile.source === "files"
      ? (ctx.project()?.files || [])
          .filter((f) => normRoot(f.root) === rootId)
          .map((f) => f.name)
      : [];
  if (siblings.length > 1 && siblings.includes(data.path)) {
    const switcher = el("select", undefined, "file-viewer-switcher");
    SimjectureI18n.attribute(switcher, "aria-label", () =>
      SimjectureI18n.t("workspace.files.switchFile"),
    );
    for (const name of siblings) switcher.add(new Option(name, name));
    switcher.value = data.path;
    switcher.onchange = () => {
      void deps.onOpen(switcher.value, {
        source: "files",
        root: rootId,
        preferredView: activeFile.viewMode === "diff" && activeFile.against ? "diff" : null,
      });
    };
    titleBox.append(switcher);
  } else {
    const nameEl = dataEl("strong", data.path);
    SimjectureI18n.attribute(nameEl, "title", () => data.path);
    titleBox.append(nameEl);
  }

  if (rootReadOnly) {
    const roBadge = el("span", undefined, "file-viewer-ro-badge");
    roBadge.append(icon("lock", { size: 12 }));
    SimjectureI18n.attribute(roBadge, "title", () =>
      SimjectureI18n.t("workspace.folders.readOnlyBadge"),
    );
    SimjectureI18n.attribute(roBadge, "aria-label", () =>
      SimjectureI18n.t("workspace.folders.readOnlyBadge"),
    );
    titleBox.append(roBadge);
  }
  if (alsoEditing.length) {
    const names = alsoEditing.map((x) => x.title || x.project_id).join(", ");
    const collab = el(
      "span",
      SimjectureI18n.message("workspace.folders.alsoEditing", { names }),
      "file-viewer-collab-badge",
    );
    SimjectureI18n.attribute(collab, "title", () =>
      SimjectureI18n.t("workspace.folders.alsoEditing", { names }),
    );
    titleBox.append(collab);
  }
  const changeClass = safeChangeClass(data.change);
  if (changeClass) {
    const key =
      changeClass === "created" ? "workspace.files.newBadge" : "workspace.files.editedBadge";
    titleBox.append(el("span", SimjectureI18n.message(key), `file-change-badge ${changeClass}`));
  }
  titleBox.append(dirtyDot);
  if (data.source === "simulation" && data.source_label) {
    const sourceContent = isStudyRoot
      ? SimjectureI18n.live(() =>
          studyRootLabelText(effectiveRootId, data.source_label, isMultiStudyLabel),
        )
      : data.source_label;
    titleBox.append(el("span", sourceContent, "file-viewer-source"));
  }

  const modeGroup = el("div", undefined, "file-viewer-modes");
  modeGroup.setAttribute("role", "group");
  if (modes.length > 1) {
    for (const [modeId, labelKey] of modes) {
      const btn = el("button", SimjectureI18n.message(labelKey));
      btn.type = "button";
      btn.dataset.viewerMode = modeId;
      btn.setAttribute("aria-pressed", String(activeFile.viewMode === modeId));
      btn.onclick = () => extHelpers.setMode(modeId);
      modeGroup.append(btn);
    }
  }

  const actions = el("div", undefined, "file-viewer-actions");
  for (const ext of exts) {
    const nodes = ext.getHeaderActions?.(data, ctx, extHelpers);
    if (Array.isArray(nodes)) {
      for (const n of nodes) if (n) actions.append(n);
    } else if (nodes) {
      actions.append(nodes);
    }
  }
  const overflowWrap = el("div", undefined, "file-viewer-overflow-wrap");
  const overflowBtn = iconButton(
    "more-horizontal",
    "workspace.files.moreActions",
    () => overflow.open(overflowBtn, data, siblings, exts, extHelpers),
    "file-viewer-overflow-btn",
  );
  overflowBtn.setAttribute("aria-haspopup", "menu");
  overflowBtn.setAttribute("aria-expanded", "false");
  overflowWrap.append(overflowBtn);
  actions.append(overflowWrap);

  head.append(titleBox, modeGroup, actions);
  pane.append(head);

  const body = el("div", undefined, "file-viewer-body");
  renderViewerBody(body, data, activeFile, ctx, exts, extHelpers, deps.onOpen);
  pane.append(body);

  const statusLine = el("div", undefined, "file-viewer-statusline");
  const metaLeft = el("div", undefined, "file-viewer-meta");
  metaLeft.append(
    el(
      "span",
      SimjectureI18n.live(() => {
        const parts = [formatBytes(data.bytes)];
        if (data.line_count !== undefined) {
          parts.push(
            typeof SimjectureI18n.plural === "function"
              ? SimjectureI18n.plural(
                  data.line_count,
                  "workspace.files.lineCount.one",
                  "workspace.files.lineCount.other",
                )
              : SimjectureI18n.t("workspace.files.lineCount", { count: data.line_count }),
          );
        }
        if (data.truncated) parts.push(SimjectureI18n.t("workspace.files.truncated"));
        return parts.join(" · ");
      }),
    ),
  );
  if (data.diff?.has_diff) {
    const stat = dataEl("span", undefined, "file-diff-stat");
    stat.append(
      dataEl("span", `+${data.diff.added_lines || 0}`, "diff-add"),
      dataEl("span", `-${data.diff.removed_lines || 0}`, "diff-del"),
    );
    metaLeft.append(stat);
  }
  statusLine.append(metaLeft, statusRight);
  pane.append(statusLine);
  if (restoreScroll) body.scrollTop = restoreScroll;
}
