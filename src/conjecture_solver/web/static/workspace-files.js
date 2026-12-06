/* Refactored right sidebar: edited-files tracking and integrated inline file viewer. */
"use strict";
window.WorkspaceFiles = (() => {
  let ctx = null;
  let filterMode = "all";
  let searchQuery = "";
  let activeFile = null; // { projectId, path, root, source, simulation, viewMode, wrap, against, mtime, bytes, sha256 }
  let activeData = null;
  let loadRequest = 0;
  let listSignature = "";
  let lastProjectId = null;
  const collapsedRoots = new Set();
  // Session-scoped diff baseline selection (cleared on viewer close or conversation switch).
  const sessionAgainstByPath = new Map();
  let sessionLastAgainst = { root: "", against: "" };
  // True when opening a file widened the pane for us; closing restores the layout.
  let autoWidened = false;
  const fileKey = (root, path) => `${root || "conversation"}::${path || ""}`;
  // i18n-technical-start: backend protocol identifiers for diff baselines and study roots
  const GIT_HEAD = "git:HEAD";
  const STUDY_ROOT_PREFIX = "study:";
  const STUDY_DEFAULT_LABEL = "Study files";
  const STUDY_NAMED_PREFIX = "Study · ";
  // i18n-technical-end

  const $ = (id) => document.getElementById(id);
  const el = (tag, text, cls) => {
    const node = document.createElement(tag);
    if (text !== undefined) SimjectureI18n.content(node, text);
    if (cls) node.className = cls;
    return node;
  };
  const iconButton = (glyph, key, onclick) => {
    const button = el("button", glyph, "file-viewer-icon");
    button.type = "button";
    SimjectureI18n.attribute(button, "title", () => SimjectureI18n.t(key));
    SimjectureI18n.attribute(button, "aria-label", () => SimjectureI18n.t(key));
    button.onclick = onclick;
    return button;
  };
  const isWide = () => (window.WorkspacePanels?.getWideMode?.() || "normal") !== "normal";
  const setWide = (wide, opts) => {
    const mode = wide ? "wide" : "normal";
    window.WorkspacePanels?.setWideMode?.(mode, opts);
  };
  const fmtBytes = (n) => {
    const value = Number(n || 0);
    if (value < 1024) return `${value} B`;
    if (value < 1024 ** 2) return `${(value / 1024).toFixed(1)} KB`;
    return `${(value / 1024 ** 2).toFixed(1)} MB`;
  };
  const isStudyRootId = (rootId) => String(rootId || "").startsWith(STUDY_ROOT_PREFIX);
  const extractStudyShortId = (rootId, rawLabel) => {
    const label = String(rawLabel || "").trim();
    if (label.startsWith(STUDY_NAMED_PREFIX)) {
      const stripped = label.slice(STUDY_NAMED_PREFIX.length).trim();
      if (stripped) return stripped;
    }
    if (label && label !== STUDY_DEFAULT_LABEL && label !== rootId) {
      return label;
    }
    return String(rootId || "").slice(STUDY_ROOT_PREFIX.length, STUDY_ROOT_PREFIX.length + 8);
  };
  const studyRootLabelMessage = (rootId, rawLabel, multipleStudies) => (
    multipleStudies
      ? SimjectureI18n.message("workspace.files.studyFilesNamed", {
        id: extractStudyShortId(rootId, rawLabel),
      })
      : SimjectureI18n.message("workspace.files.studyFilesRoot")
  );
  const studyRootLabelText = (rootId, rawLabel, multipleStudies) => (
    multipleStudies
      ? SimjectureI18n.t("workspace.files.studyFilesNamed", {
        id: extractStudyShortId(rootId, rawLabel),
      })
      : SimjectureI18n.t("workspace.files.studyFilesRoot")
  );

  function init(options) {
    ctx = options;
    const allBtn = $("files-filter-all");
    const editedBtn = $("files-filter-edited");
    const searchInput = $("files-search");
    const editedPill = $("inspector-edited-pill");
    const wideToggle = $("inspector-wide-toggle");

    if (allBtn) {
      allBtn.onclick = () => {
        filterMode = "all";
        listSignature = "";
        render(ctx.project());
      };
    }
    if (editedBtn) {
      editedBtn.onclick = () => {
        filterMode = "edited";
        listSignature = "";
        render(ctx.project());
      };
    }
    if (searchInput) {
      searchInput.addEventListener("input", () => {
        searchQuery = searchInput.value.trim().toLowerCase();
        listSignature = "";
        render(ctx.project());
      });
    }
    if (editedPill) {
      editedPill.onclick = () => {
        window.WorkspacePanels?.set("right", false);
        $("inspector-tabs")?.setAttribute("active", "files");
        filterMode = "edited";
        listSignature = "";
        const p = ctx.project();
        render(p);
        const firstEdited = p?.edited_files?.[0];
        if (firstEdited) {
          open(firstEdited.name, {
            source: "files",
            root: firstEdited.root || "conversation",
            preferredView: "diff",
          });
        }
      };
    }
    if (wideToggle) {
      wideToggle.onclick = () => {
        autoWidened = false;
        window.WorkspacePanels?.cycleWide?.();
      };
    }
    refreshPluginUI();
  }

  function clearSessionAgainst() {
    sessionAgainstByPath.clear();
    sessionLastAgainst = { root: "", against: "" };
  }

  function refreshPluginUI() {
    const writingEnabled = Boolean(window.WorkspacePlugins?.isEnabled?.("writing"));
    if (!writingEnabled) {
      for (const [k, v] of sessionAgainstByPath.entries()) {
        if (v && v !== GIT_HEAD) sessionAgainstByPath.delete(k);
      }
      if (sessionLastAgainst.against && sessionLastAgainst.against !== GIT_HEAD) {
        sessionLastAgainst = { root: "", against: "" };
      }
      if (activeFile?.against && activeFile.against !== GIT_HEAD) {
        activeFile.against = "";
        loadViewer(activeFile, { silent: true });
        return;
      }
    }
    if (activeFile && activeData) {
      renderViewer(activeData, 0);
    }
  }

  function closeViewer() {
    activeFile = null;
    activeData = null;
    clearSessionAgainst();
    const pane = $("file-viewer-pane");
    if (pane) {
      pane.hidden = true;
      pane.replaceChildren();
    }
    setViewerOpenState(false);
    if (autoWidened) setWide(false, { persist: false });
    autoWidened = false;
    listSignature = "";
    if (ctx?.project()) render(ctx.project());
  }

  // Give the document room: widen a narrow pane while a file is being read.
  function ensureViewingRoom() {
    const inspector = $("research-inspector");
    if (isWide() || !inspector || matchMedia("(max-width: 900px)").matches) return;
    if (inspector.getBoundingClientRect().width >= 460) return;
    setWide(true, { persist: false });
    autoWidened = isWide();
  }

  function setViewerOpenState(openState) {
    const shell = document.querySelector(".files-panel-shell");
    const tabPanel = document.querySelector('#inspector-tabs wa-tab-panel[name="files"]');
    if (shell) shell.classList.toggle("has-active-file", Boolean(openState));
    if (tabPanel) tabPanel.classList.toggle("has-active-file", Boolean(openState));
  }

  function reset(projectId) {
    if (projectId !== lastProjectId) {
      lastProjectId = projectId;
      clearSessionAgainst();
      if (autoWidened) {
        setWide(false, { persist: false });
        autoWidened = false;
      }
    }
    if (activeFile && activeFile.projectId !== projectId) {
      activeFile = null;
      activeData = null;
      clearSessionAgainst();
      const pane = $("file-viewer-pane");
      if (pane) {
        pane.hidden = true;
        pane.replaceChildren();
      }
      setViewerOpenState(false);
    }
    listSignature = "";
  }


  function render(p) {
    if (!p || !ctx) return;
    reset(p.id);
    const files = p.files || [];
    const edited = p.edited_files || files.filter((f) => f.change && f.change !== "unchanged");
    const editedPill = $("inspector-edited-pill");
    if (editedPill) {
      editedPill.hidden = edited.length === 0;
      if (edited.length) {
        SimjectureI18n.content(
          editedPill,
          SimjectureI18n.message("workspace.files.editedPill", { count: edited.length }),
        );
      }
    }
    const allBtn = $("files-filter-all");
    const editedBtn = $("files-filter-edited");
    if (allBtn) {
      allBtn.setAttribute("aria-pressed", String(filterMode === "all"));
      SimjectureI18n.content(
        allBtn,
        SimjectureI18n.message("workspace.files.filterAll", { count: files.length }),
      );
    }
    if (editedBtn) {
      editedBtn.setAttribute("aria-pressed", String(filterMode === "edited"));
      SimjectureI18n.content(
        editedBtn,
        SimjectureI18n.message("workspace.files.filterEdited", { count: edited.length }),
      );
    }

    const filtered = files.filter((f) => {
      if (filterMode === "edited" && (!f.change || f.change === "unchanged")) return false;
      if (searchQuery && !f.name.toLowerCase().includes(searchQuery)) return false;
      return true;
    });
    const attachments = window.WorkspaceFolders?.getAttachments?.(p.id) || [];
    const extraRoots = [];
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
      filterMode,
      searchQuery,
      activeFile?.source === "files" ? [activeFile.root || "conversation", activeFile.path] : null,
      rootGroups.map((g) => [g.folder_id, g.label, g.mode, g.primary, g.exists, g.is_git]),
      filtered.map((f) => [f.root || "conversation", f.name, f.bytes ?? f.size, f.change, f.added_lines, f.removed_lines]),
    ]);
    if (sig !== listSignature) {
      listSignature = sig;
      const container = $("project-files");
      container.replaceChildren();
      const buildRow = (file) => {
        const rootId = file.root || "conversation";
        const sizeVal = file.bytes ?? file.size ?? 0;
        const selected = activeFile?.source === "files"
          && activeFile.path === file.name
          && (activeFile.root || "conversation") === rootId;
        const row = el("div", undefined, "file-row");
        row.classList.toggle("is-selected", Boolean(selected));
        row.dataset.file = file.name;
        row.dataset.root = rootId;
        const main = el("div", undefined, "file-row-main");
        const link = el("a", file.name);
        const dlParams = new URLSearchParams({ id: p.id, path: file.name });
        if (rootId !== "conversation") dlParams.set("root", rootId);
        link.href = ctx.workspaceURL(`/api/workspace/file?${dlParams}`);
        link.dataset.viewFile = file.name;
        link.dataset.viewRoot = rootId;
        SimjectureI18n.attribute(link, "title", () => file.name);
        link.addEventListener("click", (event) => {
          if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey || event.button !== 0) return;
          event.preventDefault();
          open(file.name, { source: "files", root: rootId });
        });
        main.append(link);
        const meta = el("div", undefined, "file-row-meta");
        if (file.change && file.change !== "unchanged") {
          const badgeKey = file.change === "created" ? "workspace.files.newBadge" : "workspace.files.editedBadge";
          const badge = el("span", SimjectureI18n.message(badgeKey), "file-change-badge");
          badge.classList.add(file.change);
          meta.append(badge);
        }
        if ((file.added_lines || 0) > 0 || (file.removed_lines || 0) > 0) {
          const stat = el("span", undefined, "file-diff-stat");
          if (file.added_lines) stat.append(el("span", `+${file.added_lines}`, "diff-add"));
          if (file.removed_lines) stat.append(el("span", `-${file.removed_lines}`, "diff-del"));
          meta.append(stat);
        }
        meta.append(el("small", fmtBytes(sizeVal)));
        const dl = el("a", "↓", "file-row-download");
        dl.href = link.href;
        dl.download = file.name.split("/").pop() || file.name;
        SimjectureI18n.attribute(dl, "title", () => SimjectureI18n.t("workspace.files.download"));
        SimjectureI18n.attribute(dl, "aria-label", () => SimjectureI18n.t("workspace.files.downloadFile", { name: file.name }));
        meta.append(dl);
        row.append(main, meta);
        return row;
      };
      if (hasMultiRoot) {
        const toGroup = (g) => ({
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
          { id: "conversation", label: null, mode: "rw", primary: false, exists: true, is_git: false, isConv: true },
          ...studyRoots.map(toGroup),
        ];
        for (const group of ordered) {
          const items = filtered.filter((f) => (f.root || "conversation") === group.id);
          const det = el("details", undefined, "file-root-group");
          det.dataset.rootGroup = group.id;
          det.open = !collapsedRoots.has(group.id);
          det.addEventListener("toggle", () => {
            if (det.open) collapsedRoots.delete(group.id);
            else collapsedRoots.add(group.id);
          });
          const sum = el("summary", undefined, "file-root-summary");
          const isStudyGroup = !group.isConv && isStudyRootId(group.id);
          const iconNode = window.WorkspaceFolders?.icon?.(group.isConv ? "file" : "folder");
          const labelContent = group.isConv
            ? SimjectureI18n.message("workspace.folders.conversationFiles")
            : isStudyGroup
              ? studyRootLabelMessage(group.id, group.label, studyRootCount > 1)
              : group.label;
          sum.append(
            el("span", "▾", "file-root-caret"),
            ...(iconNode ? [iconNode] : []),
            el("span", labelContent, "file-root-label"),
          );
          if (group.mode === "ro") {
            const lockNode = window.WorkspaceFolders?.icon?.("lock");
            if (lockNode) sum.append(lockNode);
          }
          if (group.is_git) sum.append(el("span", SimjectureI18n.message("workspace.folders.gitBadge"), "file-root-tag is-git"));
          if (group.exists === false) sum.append(el("span", SimjectureI18n.message("workspace.folders.missingBadge"), "file-root-tag is-missing"));
          sum.append(el("span", String(items.length), "file-root-count"));
          const bodyBox = el("div", undefined, "file-root-body");
          if (items.length) {
            for (const f of items) bodyBox.append(buildRow(f));
          } else {
            const emptyKey = group.exists === false
              ? "workspace.folders.missingOnDisk"
              : (filterMode === "edited" || searchQuery) ? "workspace.files.noMatches" : "workspace.folders.noFilesInRoot";
            bodyBox.append(el("p", SimjectureI18n.message(emptyKey), "file-root-empty"));
          }
          det.append(sum, bodyBox);
          container.append(det);
        }
      } else {
        for (const file of filtered) container.append(buildRow(file));
        if (!filtered.length) {
          const emptyKey = files.length && (filterMode === "edited" || searchQuery)
            ? "workspace.files.noMatches"
            : "workspace.fileEmpty";
          container.append(SimjectureI18n.text(el("p"), emptyKey));
        }
      }
    }

    // Live-refresh the currently open project file when its disk mtime or size changes.
    const editingNow = Boolean(
      activeFile?.dirty || document.activeElement?.classList?.contains("writing-editor-textarea"),
    );
    if (activeFile && !editingNow && activeFile.projectId === p.id && activeFile.source === "files") {
      const activeRoot = activeFile.root || "conversation";
      const latest = files.find((f) => f.name === activeFile.path && (f.root || "conversation") === activeRoot);
      if (
        latest &&
        (latest.mtime !== activeFile.mtime || (latest.bytes ?? latest.size) !== activeFile.bytes)
      ) {
        loadViewer(activeFile, { silent: true });
      }
    }
  }


  async function open(path, { source = "files", root = "conversation", simulation = null, preferredView = null } = {}) {
    const p = ctx?.project();
    if (!p || !path) return;
    window.WorkspacePanels?.set("right", false);
    const tabs = $("inspector-tabs");
    if (tabs) {
      tabs.active = "files";
      tabs.setAttribute("active", "files");
    }
    const cleanRoot = source === "files" ? (root || "conversation") : "conversation";
    const viewerWasOpen = Boolean(activeFile && activeFile.projectId === p.id);
    if (!viewerWasOpen) clearSessionAgainst();
    let initialAgainst = "";
    if (viewerWasOpen && source === "files") {
      const key = fileKey(cleanRoot, path);
      const att = cleanRoot !== "conversation" ? window.WorkspaceFolders?.getAttachment?.(p.id, cleanRoot) : null;
      const writingOn = Boolean(window.WorkspacePlugins?.isEnabled?.("writing"));
      if (sessionAgainstByPath.has(key)) {
        const saved = sessionAgainstByPath.get(key) || "";
        if (saved === GIT_HEAD ? Boolean(att?.is_git) : (writingOn || !saved)) {
          initialAgainst = saved;
        }
      } else if (sessionLastAgainst.against && sessionLastAgainst.root === cleanRoot) {
        if (sessionLastAgainst.against === GIT_HEAD && att?.is_git) {
          initialAgainst = GIT_HEAD;
        } else if (
          sessionLastAgainst.against !== GIT_HEAD &&
          writingOn &&
          window.WorkspaceWriting?.isSnapshotFile?.(path) &&
          window.WorkspaceWriting?.snapshotHasFile?.(cleanRoot, sessionLastAgainst.against, path)
        ) {
          initialAgainst = sessionLastAgainst.against;
        }
      }
    }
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
    };
    listSignature = "";
    render(p);
    ensureViewingRoom();
    await loadViewer(activeFile, { silent: false });
  }

  async function loadViewer(target, { silent = false } = {}) {
    const pane = $("file-viewer-pane");
    if (!pane || !target) return;
    const req = ++loadRequest;
    const prevBody = pane.querySelector(".file-viewer-body");
    const prevScroll = prevBody ? prevBody.scrollTop : 0;
    if (!silent) {
      pane.hidden = false;
      setViewerOpenState(true);
      pane.replaceChildren(
        el("div", SimjectureI18n.message("workspace.files.loading"), "file-viewer-binary"),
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
      const data = await ctx.api(`file-content?${params}`);
      if (
        req !== loadRequest ||
        !activeFile ||
        activeFile.path !== target.path ||
        (activeFile.root || "conversation") !== (target.root || "conversation")
      ) return;
      activeFile.mtime = data.mtime;
      activeFile.bytes = data.bytes;
      activeFile.sha256 = data.sha256 || data.content_sha256 || null;
      activeData = data;
      renderViewer(data, prevScroll);
    } catch (error) {
      if (req !== loadRequest) return;
      pane.hidden = false;
      pane.replaceChildren(el("div", error.message, "file-viewer-binary error-text"));
    }
  }

  let closeOverflowMenu = null;
  function dismissOverflow() {
    if (!closeOverflowMenu) return;
    const fn = closeOverflowMenu;
    closeOverflowMenu = null;
    fn();
  }

  function openOverflowMenu(anchor, data, siblings, exts, helpers) {
    const existing = anchor.parentElement?.querySelector(".file-viewer-overflow-menu");
    dismissOverflow();
    if (existing) return;
    const menu = el("div", undefined, "file-viewer-overflow-menu");
    menu.setAttribute("role", "menu");
    const addItem = (label, onclick, href = null, download = null) => {
      const node = el(href ? "a" : "button", label, "file-viewer-overflow-item");
      node.setAttribute("role", "menuitem");
      if (href) {
        node.href = href;
        if (download) node.download = download;
        node.onclick = () => dismissOverflow();
      } else {
        node.type = "button";
        node.onclick = () => { dismissOverflow(); onclick(); };
      }
      menu.append(node);
    };
    const index = siblings.indexOf(data.path);
    if (index >= 0 && siblings.length > 1) {
      const keepDiff = activeFile?.viewMode === "diff" ? "diff" : null;
      const curRoot = activeFile?.root || "conversation";
      const step = (delta) => () =>
        open(siblings[(index + delta + siblings.length) % siblings.length], {
          source: "files",
          root: curRoot,
          preferredView: keepDiff,
        });
      addItem(SimjectureI18n.message("workspace.files.previous"), step(-1));
      addItem(SimjectureI18n.message("workspace.files.next"), step(1));
    }
    if (data.content !== undefined) {
      addItem(SimjectureI18n.message("ui.copy"), async () => {
        try {
          await navigator.clipboard.writeText(helpers.getLiveText() ?? data.content ?? "");
          ctx.notify(SimjectureI18n.message("ui.copied"));
        } catch {
          ctx.notify(SimjectureI18n.message("ui.press-ctrl-c-to-copy"));
        }
      });
      addItem(
        SimjectureI18n.message(activeFile.wrap ? "workspace.files.wrapOff" : "workspace.files.wrapOn"),
        () => helpers.setWrapped(!activeFile.wrap),
      );
    }
    addItem(
      SimjectureI18n.message("workspace.files.download"),
      null,
      ctx.workspaceURL(data.download_url),
      data.name,
    );
    for (const ext of exts) {
      for (const item of ext.getOverflowActions?.(data, ctx, helpers) || []) {
        addItem(item.label, item.onclick, item.href || null, item.download || null);
      }
    }
    anchor.parentElement.append(menu);
    const onDoc = (e) => { if (!menu.contains(e.target) && e.target !== anchor) dismissOverflow(); };
    const onKey = (e) => { if (e.key === "Escape") dismissOverflow(); };
    closeOverflowMenu = () => {
      menu.remove();
      document.removeEventListener("click", onDoc, true);
      document.removeEventListener("keydown", onKey, true);
    };
    setTimeout(() => {
      document.addEventListener("click", onDoc, true);
      document.addEventListener("keydown", onKey, true);
    }, 0);
  }

  function renderViewer(data, restoreScroll = 0) {
    const pane = $("file-viewer-pane");
    if (!pane || !activeFile) return;
    dismissOverflow();
    pane.hidden = false;
    pane.replaceChildren();

    const rootId = activeFile.source === "files" ? (activeFile.root || "conversation") : "conversation";
    const effectiveRootId = data.root_id || data.root || rootId;
    const isStudyRoot = isStudyRootId(effectiveRootId);
    const att = rootId !== "conversation"
      ? window.WorkspaceFolders?.getAttachment?.(activeFile.projectId, rootId)
      : null;
    const rawRootLabel = rootId !== "conversation"
      ? (att?.label || data.root_label || data.source_label || effectiveRootId)
      : "";
    const studyRootIds = isStudyRoot
      ? new Set((ctx.project()?.files || []).map((f) => f.root).filter((r) => isStudyRootId(r)))
      : null;
    const isMultiStudyLabel = isStudyRoot && (
      rawRootLabel.startsWith(STUDY_NAMED_PREFIX) ||
      (rawRootLabel !== STUDY_DEFAULT_LABEL && (studyRootIds?.size || 0) > 1)
    );
    const rootLabel = isStudyRoot
      ? studyRootLabelText(effectiveRootId, rawRootLabel, isMultiStudyLabel)
      : rawRootLabel;
    const rootReadOnly = Boolean(
      isStudyRoot || att?.mode === "ro" || data.mode === "ro" || data.root_mode === "ro" || data.read_only,
    );
    const rootIsGit = Boolean(att?.is_git || data.is_git);
    const alsoEditing = !rootReadOnly
      ? (Array.isArray(att?.also_editing) && att.also_editing.length
        ? att.also_editing
        : (Array.isArray(data.also_editing) ? data.also_editing : []))
      : [];

    const exts = activeFile.source === "files"
      ? window.WorkspacePlugins?.getFileExtensions?.(data, ctx) || []
      : [];
    const dirtyDot = el("span", "●", "file-viewer-dirty-dot");
    dirtyDot.hidden = !activeFile.dirty;
    SimjectureI18n.attribute(dirtyDot, "title", () => SimjectureI18n.t("workspace.writing.unsavedHint"));
    const statusRight = el("span", "", "file-viewer-status-right");
    let liveTextGetter = null;
    const extHelpers = {
      getMode: () => activeFile?.viewMode || "primary",
      setMode: (modeId) => {
        if (!activeFile) return;
        activeFile.viewMode = modeId;
        if (modeId === "split" && (window.WorkspacePanels?.getWideMode?.() || "normal") === "normal") {
          window.WorkspacePanels?.setWideMode?.("wide");
        }
        renderViewer(activeData, 0);
        if (modeId === "diff" && activeFile.source === "files") {
          loadViewer(activeFile, { silent: true });
        }
      },
      getRoot: () => rootId,
      getRootLabel: () => (isStudyRoot ? studyRootLabelText(effectiveRootId, rawRootLabel, isMultiStudyLabel) : rootLabel),
      isRootReadOnly: () => rootReadOnly,
      isRootGit: () => rootIsGit,
      getBaseSha256: () => activeFile?.sha256 || activeData?.sha256 || activeData?.content_sha256 || null,
      setBaseSha256: (sha) => {
        if (activeFile) activeFile.sha256 = sha || null;
        if (activeData) activeData.sha256 = sha || null;
      },
      isDirty: () => Boolean(activeFile?.dirty),
      setDirty: (val) => {
        if (!activeFile) return;
        activeFile.dirty = Boolean(val);
        dirtyDot.hidden = !activeFile.dirty;
      },
      setLiveTextGetter: (fn) => { liveTextGetter = fn; },
      getLiveText: () => (liveTextGetter ? liveTextGetter() : activeData?.content),
      setStatusText: (val) => { SimjectureI18n.content(statusRight, val || ""); },
      isWrapped: () => Boolean(activeFile?.wrap),
      setWrapped: (val) => {
        if (!activeFile) return;
        activeFile.wrap = Boolean(val);
        renderViewer(activeData, pane.querySelector(".file-viewer-body")?.scrollTop || 0);
      },
      getAgainst: () => activeFile?.against || "",
      setAgainst: (snapName) => {
        if (!activeFile || activeFile.source !== "files") return;
        const clean = String(snapName || "");
        activeFile.against = clean;
        sessionAgainstByPath.set(fileKey(rootId, activeFile.path), clean);
        sessionLastAgainst = { root: rootId, against: clean };
        loadViewer(activeFile, { silent: true });
      },
      renderStructuredDiff: (container, diff) => {
        container.append(buildStructuredDiff(diff));
      },
      reload: () => activeFile && loadViewer(activeFile, { silent: true }),
      rerender: () => activeData && renderViewer(activeData, pane.querySelector(".file-viewer-body")?.scrollTop || 0),
    };

    // Single compact header row: ‹ [root /] filename [ro][collab][badge][●] | modes | [Compile] [⋯]
    const head = el("div", undefined, "file-viewer-head");
    head.append(iconButton("‹", "workspace.files.allFiles", closeViewer));
    head.lastChild.classList.add("file-viewer-back");

    const titleBox = el("div", undefined, "file-viewer-title");
    if (isStudyRoot) {
      titleBox.append(
        el(
          "span",
          SimjectureI18n.live(() => `${studyRootLabelText(effectiveRootId, rawRootLabel, isMultiStudyLabel)} /`),
          "file-viewer-root-prefix",
        ),
      );
    } else if (rootLabel) {
      titleBox.append(el("span", `${rootLabel} /`, "file-viewer-root-prefix"));
    }
    const siblings = activeFile.source === "files"
      ? (ctx.project()?.files || []).filter((f) => (f.root || "conversation") === rootId).map((f) => f.name)
      : [];
    if (siblings.length > 1 && siblings.includes(data.path)) {
      const switcher = el("select", undefined, "file-viewer-switcher");
      SimjectureI18n.attribute(switcher, "aria-label", () => SimjectureI18n.t("workspace.files.switchFile"));
      for (const name of siblings) switcher.add(new Option(name, name));
      switcher.value = data.path;
      switcher.onchange = () =>
        open(switcher.value, {
          source: "files",
          root: rootId,
          preferredView: activeFile?.viewMode === "diff" && activeFile?.against ? "diff" : null,
        });
      titleBox.append(switcher);
    } else {
      const nameEl = el("strong", data.path);
      SimjectureI18n.attribute(nameEl, "title", () => data.path);
      titleBox.append(nameEl);
    }
    if (rootReadOnly) {
      const roBadge = el("span", undefined, "file-viewer-ro-badge");
      const lockNode = window.WorkspaceFolders?.icon?.("lock");
      if (lockNode) roBadge.append(lockNode);
      SimjectureI18n.attribute(roBadge, "title", () => SimjectureI18n.t("workspace.folders.readOnlyBadge"));
      SimjectureI18n.attribute(roBadge, "aria-label", () => SimjectureI18n.t("workspace.folders.readOnlyBadge"));
      titleBox.append(roBadge);
    }
    if (alsoEditing.length) {
      const names = alsoEditing.map((x) => x.title || x.project_id).join(", ");
      const collab = el("span", SimjectureI18n.message("workspace.folders.alsoEditing", { names }), "file-viewer-collab-badge");
      SimjectureI18n.attribute(collab, "title", () => SimjectureI18n.t("workspace.folders.alsoEditing", { names }));
      titleBox.append(collab);
    }
    if (data.change && data.change !== "unchanged") {
      const key =
        data.change === "created" ? "workspace.files.newBadge" : "workspace.files.editedBadge";
      titleBox.append(el("span", SimjectureI18n.message(key), `file-change-badge ${data.change}`));
    }
    titleBox.append(dirtyDot);
    if (data.source === "simulation" && data.source_label) {
      const sourceContent = isStudyRoot
        ? SimjectureI18n.live(() => studyRootLabelText(effectiveRootId, data.source_label, isMultiStudyLabel))
        : data.source_label;
      titleBox.append(el("span", sourceContent, "file-viewer-source"));
    }

    const modes = [];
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
    if ((data.diff?.has_diff || (rootIsGit && isTextKind) || activeFile.against) && !modes.some(([id]) => id === "diff")) {
      modes.push(["diff", "workspace.files.viewDiff"]);
    }
    if (!modes.some(([id]) => id === activeFile.viewMode)) {
      activeFile.viewMode = modes[0]?.[0] || "primary";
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
    const overflowBtn = iconButton("⋯", "workspace.files.moreActions", () => {
      openOverflowMenu(overflowBtn, data, siblings, exts, extHelpers);
    });
    overflowBtn.classList.add("file-viewer-overflow-btn");
    overflowWrap.append(overflowBtn);
    actions.append(overflowWrap);

    head.append(titleBox, modeGroup, actions);
    pane.append(head);

    const body = el("div", undefined, "file-viewer-body");
    renderViewerBody(body, data, exts, extHelpers);
    pane.append(body);

    const statusLine = el("div", undefined, "file-viewer-statusline");
    const metaLeft = el("div", undefined, "file-viewer-meta");
    metaLeft.append(el("span", SimjectureI18n.live(() => {
      const parts = [fmtBytes(data.bytes)];
      if (data.line_count !== undefined)
        parts.push(SimjectureI18n.t("workspace.files.lineCount", { count: data.line_count }));
      if (data.truncated) parts.push(SimjectureI18n.t("workspace.files.truncated"));
      return parts.join(" · ");
    })));
    if (data.diff?.has_diff) {
      const stat = el("span", undefined, "file-diff-stat");
      stat.append(
        el("span", `+${data.diff.added_lines || 0}`, "diff-add"),
        el("span", `-${data.diff.removed_lines || 0}`, "diff-del"),
      );
      metaLeft.append(stat);
    }
    statusLine.append(metaLeft, statusRight);
    pane.append(statusLine);
    if (restoreScroll) body.scrollTop = restoreScroll;
  }

  const PDF_ZOOM_STOPS = [0.5, 0.75, 1.0, 1.25, 1.5, 2.0, 2.5, 3.0, 4.0];

  function buildPdfPageUrl(opts, pageNum, dpi, baseUrl = null) {
    if (baseUrl) {
      try {
        const u = new URL(baseUrl, location.origin);
        if (!u.searchParams.has("render_key") || !opts.pdfPath || !opts.projectId) {
          u.searchParams.set("dpi", String(dpi));
          return u.pathname + u.search + u.hash;
        }
      } catch {}
    }
    const params = new URLSearchParams({
      project_id: opts.projectId,
      path: opts.pdfPath,
      page: String(pageNum),
      dpi: String(dpi),
    });
    if (opts.root && opts.root !== "conversation") params.set("root", opts.root);
    if (opts.compiled) params.set("compiled", "1");
    if (opts.sha256) params.set("v", opts.sha256);
    if (opts.source === "simulation" && opts.simulation) {
      params.set("source", "simulation");
      params.set("simulation", opts.simulation);
    }
    return ctx.workspaceURL(`/api/workspace/writing/pdf-page?${params}`);
  }

  function renderPdfViewer(host, opts) {
    const pages = Array.isArray(opts.pages) ? opts.pages : [];
    const total = opts.totalPages || pages.length;
    const st = opts.state || { mode: "fit-width", scale: 1, scrollTop: 0, scrollLeft: 0, hasScroll: false };
    if (!st.mode) st.mode = "fit-width";
    if (!Number.isFinite(st.scale) || st.scale < 0.5) st.scale = 1;

    const shell = el("div", undefined, "file-viewer-pdf-shell");
    const pagesWrap = el("div", undefined, "file-viewer-pdf-pages");
    pagesWrap.tabIndex = 0;

    if (!pages.length) {
      pagesWrap.append(el("p", opts.emptyMessage || SimjectureI18n.message("workspace.writing.emptyPdf"), "writing-empty-note"));
      shell.append(pagesWrap);
      if (opts.footerEl) shell.append(opts.footerEl);
      host.append(shell);
      return { shell, pagesWrap };
    }

    const hoverBar = el("div", undefined, "pdf-hover-controls");
    const readout = el("span", `${Math.round(st.scale * 100)}%`, "pdf-zoom-readout");
    const cards = [];
    const imgs = [];
    for (const pg of pages) {
      const card = el("figure", undefined, "file-viewer-pdf-page");
      const img = el("img");
      const baseSrc = ctx.workspaceURL(pg.url);
      img.src = baseSrc;
      img.dataset.baseUrl = baseSrc;
      img.dataset.page = String(pg.page);
      img.dataset.baseW = String(pg.width || 1275);
      img.dataset.baseH = String(pg.height || 1650);
      img.dataset.loadedDpi = "150";
      img.dataset.wantedDpi = "150";
      img.style.aspectRatio = `${pg.width || 1275} / ${pg.height || 1650}`;
      img.alt = SimjectureI18n.t("workspace.files.pdfPageOf", { page: pg.page, total });
      const cap = el("figcaption", SimjectureI18n.message("workspace.files.pdfPageOf", { page: pg.page, total }), "file-viewer-pdf-caption");
      card.append(img, cap);
      pagesWrap.append(card);
      cards.push(card);
      imgs.push(img);
    }

    let dpiTimer = null;
    const scheduleDpi = (scale, cardW) => {
      if (!imgs[0]?.dataset?.baseUrl && (!opts.pdfPath || !opts.projectId)) return;
      const baseW = Number(imgs[0]?.dataset.baseW || 1275);
      const neededPx = cardW * (window.devicePixelRatio || 1);
      const dpi = scale > 2.25 || neededPx > baseW * 1.5
        ? 300
        : scale > 1.25 || neededPx > baseW * 1.05
          ? 225
          : 150;
      clearTimeout(dpiTimer);
      dpiTimer = setTimeout(() => {
        if (!shell.isConnected) return;
        for (const img of imgs) {
          img.dataset.wantedDpi = String(dpi);
          const loaded = Number(img.dataset.loadedDpi || 150);
          if (dpi <= loaded) continue;
          const hiUrl = buildPdfPageUrl(opts, img.dataset.page, dpi, img.dataset.baseUrl || null);
          const pre = new Image();
          pre.onload = () => {
            if (!img.isConnected) return;
            if (Number(img.dataset.wantedDpi) >= dpi && Number(img.dataset.loadedDpi) < dpi) {
              img.src = hiUrl;
              img.dataset.loadedDpi = String(dpi);
            }
          };
          pre.src = hiUrl;
        }
      }, 110);
    };

    const fitWidthPx = () => Math.max(180, (pagesWrap.clientWidth || host.getBoundingClientRect().width || 400) - 24);
    const fitPageScale = () => {
      const fw = fitWidthPx();
      const aspect = Number(imgs[0]?.dataset.baseW || 1275) / Math.max(1, Number(imgs[0]?.dataset.baseH || 1650));
      const availH = Math.max(160, (pagesWrap.clientHeight || host.getBoundingClientRect().height || 500) - 48);
      return Math.min(4.0, Math.max(0.5, (availH * aspect) / fw));
    };

    return mountPdfControls({ host, shell, pagesWrap, hoverBar, readout, cards, st, fitWidthPx, fitPageScale, scheduleDpi, footerEl: opts.footerEl });
  }

  function mountPdfControls({ host, shell, pagesWrap, hoverBar, readout, cards, st, fitWidthPx, fitPageScale, scheduleDpi, footerEl }) {
    let fitWidthBtn = null;
    let fitPageBtn = null;

    const syncButtons = () => {
      readout.textContent = `${Math.round(st.scale * 100)}%`;
      fitWidthBtn?.setAttribute("aria-pressed", String(st.mode === "fit-width"));
      fitPageBtn?.setAttribute("aria-pressed", String(st.mode === "fit-page"));
    };

    const applyLayout = ({ anchorX = null, anchorY = null, preserveAnchor = false } = {}) => {
      const fw = fitWidthPx();
      if (st.mode === "fit-width") st.scale = 1;
      else if (st.mode === "fit-page") st.scale = fitPageScale();
      else st.scale = Math.min(4.0, Math.max(0.5, st.scale));

      const oldSW = Math.max(1, pagesWrap.scrollWidth);
      const oldSH = Math.max(1, pagesWrap.scrollHeight);
      const ax = anchorX !== null ? anchorX : pagesWrap.clientWidth / 2;
      const ay = anchorY !== null ? anchorY : pagesWrap.clientHeight / 2;
      const relX = (pagesWrap.scrollLeft + ax) / oldSW;
      const relY = (pagesWrap.scrollTop + ay) / oldSH;

      const cardW = Math.round(fw * st.scale);
      for (const card of cards) card.style.width = `${cardW}px`;
      if (preserveAnchor) {
        pagesWrap.scrollLeft = Math.max(0, relX * pagesWrap.scrollWidth - ax);
        pagesWrap.scrollTop = Math.max(0, relY * pagesWrap.scrollHeight - ay);
        st.scrollLeft = pagesWrap.scrollLeft;
        st.scrollTop = pagesWrap.scrollTop;
      }
      syncButtons();
      scheduleDpi(st.scale, cardW);
    };

    const stepZoom = (dir, anchor = {}) => {
      st.mode = "custom";
      const cur = st.scale;
      let next = cur;
      if (dir > 0) next = PDF_ZOOM_STOPS.find((s) => s > cur + 0.01) ?? 4.0;
      else next = [...PDF_ZOOM_STOPS].reverse().find((s) => s < cur - 0.01) ?? 0.5;
      st.scale = next;
      st.hasScroll = true;
      applyLayout({ ...anchor, preserveAnchor: true });
    };

    const mkBtn = (label, key, action, onclick) => {
      const b = el("button", label);
      b.type = "button";
      b.dataset.pdfAction = action;
      SimjectureI18n.attribute(b, "title", () => SimjectureI18n.t(key));
      SimjectureI18n.attribute(b, "aria-label", () => SimjectureI18n.t(key));
      b.onclick = onclick;
      return b;
    };

    fitWidthBtn = mkBtn(SimjectureI18n.message("workspace.files.pdfFit"), "workspace.files.pdfFit", "fit-width", () => {
      st.mode = "fit-width";
      st.scale = 1;
      applyLayout({ preserveAnchor: true });
    });
    fitPageBtn = mkBtn(SimjectureI18n.message("workspace.files.pdfFitPage"), "workspace.files.pdfFitPage", "fit-page", () => {
      st.mode = "fit-page";
      applyLayout({ preserveAnchor: true });
    });
    hoverBar.append(
      mkBtn("−", "workspace.files.pdfZoomOut", "zoom-out", () => stepZoom(-1)),
      readout,
      mkBtn("+", "workspace.files.pdfZoomIn", "zoom-in", () => stepZoom(1)),
      fitWidthBtn,
      fitPageBtn,
    );

    pagesWrap.addEventListener("scroll", () => {
      st.scrollTop = pagesWrap.scrollTop;
      st.scrollLeft = pagesWrap.scrollLeft;
      st.hasScroll = true;
    }, { passive: true });

    pagesWrap.addEventListener("wheel", (e) => {
      if (!e.ctrlKey && !e.metaKey) return;
      e.preventDefault();
      const rect = pagesWrap.getBoundingClientRect();
      st.mode = "custom";
      st.scale = Math.min(4.0, Math.max(0.5, st.scale * (e.deltaY < 0 ? 1.15 : 1 / 1.15)));
      st.hasScroll = true;
      applyLayout({ anchorX: e.clientX - rect.left, anchorY: e.clientY - rect.top, preserveAnchor: true });
    }, { passive: false });

    const onKeyDown = (e) => {
      if (!shell.isConnected) { window.removeEventListener("keydown", onKeyDown); return; }
      if (!e.ctrlKey && !e.metaKey) return;
      if (!shell.contains(document.activeElement) && !shell.matches(":hover")) return;
      if (e.key === "=" || e.key === "+") { e.preventDefault(); stepZoom(1); }
      else if (e.key === "-" || e.key === "_") { e.preventDefault(); stepZoom(-1); }
      else if (e.key === "0") { e.preventDefault(); st.mode = "fit-width"; st.scale = 1; applyLayout({ preserveAnchor: true }); }
    };
    window.addEventListener("keydown", onKeyDown);

    shell.append(hoverBar, pagesWrap);
    if (footerEl) shell.append(footerEl);
    host.append(shell);

    const savedTop = st.scrollTop || 0;
    const savedLeft = st.scrollLeft || 0;
    const shouldRestore = Boolean(st.hasScroll);
    applyLayout({ preserveAnchor: false });
    if (shouldRestore) {
      pagesWrap.scrollTop = savedTop;
      pagesWrap.scrollLeft = savedLeft;
      requestAnimationFrame(() => {
        if (!shell.isConnected) return;
        applyLayout({ preserveAnchor: false });
        pagesWrap.scrollTop = savedTop;
        pagesWrap.scrollLeft = savedLeft;
        st.scrollTop = pagesWrap.scrollTop;
        st.scrollLeft = pagesWrap.scrollLeft;
      });
    } else {
      requestAnimationFrame(() => { if (shell.isConnected) applyLayout({ preserveAnchor: false }); });
    }
    if (typeof ResizeObserver !== "undefined") {
      let lastW = pagesWrap.clientWidth;
      const ro = new ResizeObserver(() => {
        if (!shell.isConnected) { ro.disconnect(); return; }
        if (Math.abs(pagesWrap.clientWidth - lastW) < 2) return;
        lastW = pagesWrap.clientWidth;
        applyLayout({ preserveAnchor: true });
      });
      ro.observe(pagesWrap);
    }
    return { shell, pagesWrap };
  }

  function buildStructuredDiff(diff) {
    const diffWrap = el("div", undefined, "file-viewer-diff");
    for (const line of diff?.lines || []) {
      const row = el("div", undefined, `file-diff-line ${line.type}`);
      const prefix = line.type === "add" ? "+" : line.type === "del" ? "-" : line.type === "hunk" ? "@" : " ";
      row.append(
        el("span", line.old_line == null ? "" : String(line.old_line), "file-diff-num"),
        el("span", line.new_line == null ? "" : String(line.new_line), "file-diff-num"),
        el("span", prefix),
        el("span", line.text || ""),
      );
      diffWrap.append(row);
    }
    return diffWrap;
  }

  function renderDiffPanel(body, data, exts, extHelpers) {
    const against = extHelpers?.getAgainst?.() || "";
    const rootIsGit = Boolean(extHelpers?.isRootGit?.());
    const extraOpts = [];
    let customVal = "";
    let customOwner = null;
    for (const ext of exts) {
      const opts = ext.getDiffOptions?.(data, ctx, extHelpers) || [];
      for (const o of opts) extraOpts.push({ ...o, ext });
      const activeCustom = ext.getCustomDiffValue?.(data, ctx, extHelpers);
      if (activeCustom) {
        customVal = activeCustom;
        customOwner = ext;
      }
    }
    const showBar = rootIsGit || extraOpts.length > 0 || Boolean(against) || Boolean(customVal);
    if (!showBar) {
      if (data.diff?.has_diff) body.append(buildStructuredDiff(data.diff));
      else body.append(el("p", SimjectureI18n.message("workspace.writing.noTurnDiff"), "writing-empty-note"));
      return;
    }

    const shell = el("div", undefined, "file-diff-compare-shell");
    const bar = el("div", undefined, "file-diff-compare-bar");
    const lbl = el("label", SimjectureI18n.message("workspace.writing.compareWith"));
    lbl.htmlFor = "file-diff-compare-select";
    const select = el("select", undefined, "file-diff-compare-select");
    select.id = "file-diff-compare-select";

    const turnOpt = el("option", SimjectureI18n.message("workspace.writing.compareThisTurn"));
    turnOpt.value = "";
    select.append(turnOpt);
    if (rootIsGit) {
      const gitOpt = el("option", SimjectureI18n.message("workspace.writing.compareGitHead"));
      gitOpt.value = GIT_HEAD;
      select.append(gitOpt);
    }
    for (const item of extraOpts) {
      const opt = el("option", item.label);
      opt.value = item.value;
      select.append(opt);
    }
    select.value = customVal || against;
    select.onchange = () => {
      const val = select.value;
      for (const ext of exts) {
        if (ext.onDiffOptionSelect?.(val, data, ctx, extHelpers)) return;
      }
      extHelpers?.setAgainst?.(val);
    };
    bar.append(lbl, select);

    const content = el("div", undefined, "file-diff-compare-content");
    if (customVal && customOwner?.renderCustomDiff?.(customVal, content, data, ctx, extHelpers)) {
      // Custom diff (e.g. latexdiff PDF) rendered by plugin.
    } else if (data.diff?.has_diff) {
      content.append(buildStructuredDiff(data.diff));
    } else {
      const emptyMsg = against === GIT_HEAD
        ? SimjectureI18n.message("workspace.writing.noChangesGitHead")
        : against
          ? SimjectureI18n.message("workspace.writing.noChangesAgainst", { name: against })
          : SimjectureI18n.message("workspace.writing.noTurnDiff");
      content.append(el("p", emptyMsg, "writing-empty-note"));
    }
    shell.append(bar, content);
    body.append(shell);
  }

  function renderViewerBody(body, data, exts = [], extHelpers = null) {
    if (activeFile.viewMode === "diff") {
      renderDiffPanel(body, data, exts, extHelpers);
      return;
    }
    for (const ext of exts) {
      if (ext.renderView?.(activeFile.viewMode, body, data, ctx, extHelpers)) return;
    }
    if (data.kind === "image") {
      const img = el("img", undefined, "file-viewer-image");
      img.src = ctx.workspaceURL(data.preview_url);
      img.alt = data.name;
      body.append(img);
      return;
    }
    if (data.kind === "pdf") {
      const pages = Array.isArray(data.pages) ? data.pages : [];
      if (!pages.length) {
        const notice = data.render_error
          ? SimjectureI18n.message("workspace.files.pdfUnavailable", { error: data.render_error })
          : SimjectureI18n.message("workspace.files.binaryNotice", { size: fmtBytes(data.bytes) });
        body.append(el("div", notice, "file-viewer-binary"));
        return;
      }
      if (!activeFile.pdfState) {
        activeFile.pdfState = { mode: "fit-width", scale: 1, scrollTop: 0, scrollLeft: 0, hasScroll: false };
      }
      renderPdfViewer(body, {
        pages,
        totalPages: data.total_pages || pages.length,
        pdfPath: data.path,
        root: activeFile.root || "conversation",
        sha256: data.sha256 || "",
        projectId: activeFile.projectId,
        source: activeFile.source,
        simulation: activeFile.simulation,
        state: activeFile.pdfState,
      });
      return;
    }
    if (data.kind === "binary") {
      body.append(
        el(
          "div",
          SimjectureI18n.message("workspace.files.binaryNotice", { size: fmtBytes(data.bytes) }),
          "file-viewer-binary",
        ),
      );
      return;
    }
    if (data.kind === "markdown" && activeFile.viewMode === "primary") {
      const mdBox = el("div", undefined, "file-viewer-markdown");
      window.WorkspaceRich?.render(mdBox, data.content || "", ctx.project());
      body.append(mdBox);
      return;
    }
    if (data.kind === "table" && activeFile.viewMode === "primary" && data.table) {
      const wrap = el("div", undefined, "file-viewer-table-wrap");
      const table = el("table", undefined, "file-viewer-table");
      if (data.table.headers?.length) {
        const thead = el("thead");
        const tr = el("tr");
        for (const col of data.table.headers) tr.append(el("th", col));
        thead.append(tr);
        table.append(thead);
      }
      const tbody = el("tbody");
      for (const row of data.table.rows || []) {
        const tr = el("tr");
        for (const cell of row) tr.append(el("td", cell));
        tbody.append(tr);
      }
      table.append(tbody);
      wrap.append(table);
      body.append(wrap);
      return;
    }
    const pre = el("pre", undefined, `file-viewer-code${activeFile.wrap ? " is-wrapped" : ""}`);
    const code = el("code", data.content || "");
    if (data.language && data.language !== "plaintext") {
      code.className = `language-${data.language}`;
    }
    pre.append(code);
    body.append(pre);
    if (window.hljs && data.language && data.language !== "plaintext") {
      try {
        window.hljs.highlightElement(code);
      } catch {}
    }
  }

  function focusRoot(rootId) {
    const clean = rootId || "conversation";
    window.WorkspacePanels?.set("right", false);
    const tabs = $("inspector-tabs");
    if (tabs) {
      tabs.active = "files";
      tabs.setAttribute("active", "files");
    }
    if (activeFile) closeViewer();
    collapsedRoots.delete(clean);
    listSignature = "";
    if (ctx?.project()) render(ctx.project());
    const target = [...document.querySelectorAll("#project-files .file-root-group")].find(
      (n) => n.dataset.rootGroup === clean,
    );
    if (!target) return;
    target.open = true;
    target.scrollIntoView({ block: "nearest", behavior: "smooth" });
    target.classList.add("is-highlighted");
    setTimeout(() => target.classList.remove("is-highlighted"), 900);
  }

  return { init, render, open, reset, refreshPluginUI, renderPdfViewer, focusRoot };
})();
