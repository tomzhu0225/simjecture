/* Writing (LaTeX & PDF) plugin extending the Files viewer via WorkspacePlugins. */
"use strict";
window.WorkspaceWriting = (() => {
  let ctx = null;
  let activeProjectId = null;
  let toolchain = null;
  let canLatexdiff = false;
  const snapshotsByRoot = new Map();
  const compileByPath = new Map();
  const draftByPath = new Map();
  const latexdiffModeByPath = new Map();
  const latexdiffByKey = new Map();

  const t = (key, params) => SimjectureI18n.t(key, params);
  const msg = (key, params) => SimjectureI18n.message(key, params);
  const el = (tag, text, cls) => {
    const node = document.createElement(tag);
    if (text !== undefined) SimjectureI18n.content(node, text);
    if (cls) node.className = cls;
    return node;
  };
  const qs = (obj) => new URLSearchParams(obj).toString();
  const isTex = (path) => /\.tex$/i.test(path || "");
  const isEditableExt = (path) => /\.(tex|bib|sty|cls|bst)$/i.test(path || "");
  const isSnapshotExt = (path) => /\.(tex|bib|sty|cls|bst|md)$/i.test(path || "");
  const normRoot = (root) => root || "conversation";
  const isStudyRoot = (root) => String(root || "").startsWith("study:");
  const rKey = (root, path) => `${normRoot(root)}::${path || ""}`;
  const sKey = (pid, root) => `${pid || ""}::${normRoot(root)}`;
  const LD_PREFIX = "ld:";

  function resetIfProjectChanged() {
    const pid = ctx?.project()?.id || null;
    if (pid === activeProjectId) return pid;
    activeProjectId = pid;
    snapshotsByRoot.clear();
    compileByPath.clear();
    draftByPath.clear();
    latexdiffModeByPath.clear();
    latexdiffByKey.clear();
    return pid;
  }

  function fmtSnapTime(val) {
    if (typeof val !== "number" || !Number.isFinite(val) || val <= 0) return "";
    const d = new Date(val * 1000);
    const pad = (n) => String(n).padStart(2, "0");
    return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
  }

  function snapBucket(pid, root) {
    const key = sKey(pid, root);
    let rec = snapshotsByRoot.get(key);
    if (!rec) {
      rec = { loaded: false, loading: false, list: [] };
      snapshotsByRoot.set(key, rec);
    }
    return rec;
  }

  function suggestVersionName(pid, root) {
    const used = new Set(snapBucket(pid, root).list.map((s) => s.name));
    let n = 1;
    while (used.has(`v${n}`)) n += 1;
    return `v${n}`;
  }

  function snapshotHasFile(root, snapName, relPath) {
    if (isStudyRoot(root)) return false;
    const rec = snapBucket(activeProjectId, root);
    const snap = rec.list.find((s) => s.name === snapName);
    return Boolean(snap?.files && Object.prototype.hasOwnProperty.call(snap.files, relPath));
  }

  async function fetchSnapshots(pid, root = "conversation", { force = false } = {}) {
    const cleanRoot = normRoot(root);
    if (!pid || !ctx || isStudyRoot(cleanRoot) || window.WorkspacePlugins?.isEnabled?.("writing") === false) return;
    const rec = snapBucket(pid, cleanRoot);
    if (!force && (rec.loaded || rec.loading)) return;
    rec.loading = true;
    try {
      const q = { project_id: pid, scope: "conversation" };
      if (cleanRoot !== "conversation") q.root = cleanRoot;
      const res = await ctx.api(`writing/snapshots?${qs(q)}`);
      if (pid !== activeProjectId) return;
      const hadCount = rec.list.length;
      rec.list = Array.isArray(res.snapshots) ? res.snapshots : [];
      canLatexdiff = Boolean(res.can_latexdiff);
      rec.loaded = true;
      if (rec.list.length !== hadCount || rec.list.length > 0) {
        window.WorkspaceFiles?.refreshPluginUI?.();
      }
    } catch {
      // Snapshot listing is optional when offline or switching projects.
    } finally {
      rec.loading = false;
    }
  }

  function entryFor(root, path) {
    const key = rKey(root, path);
    let e = compileByPath.get(key);
    if (!e) {
      e = {
        compiling: false,
        result: null,
        pdfView: null,
        logOpen: false,
        pdfState: { mode: "fit-width", scale: 1, scrollTop: 0, scrollLeft: 0, hasScroll: false },
        checkedPdf: false,
      };
      compileByPath.set(key, e);
    }
    return e;
  }

  async function fetchStatus() {
    if (!ctx) return null;
    try {
      const status = await ctx.api("writing/status");
      toolchain = status;
      canLatexdiff = Boolean(status.can_latexdiff);
      window.WorkspacePlugins?.setEnabled("writing", Boolean(status.enabled));
      return status;
    } catch {
      return null;
    }
  }

  async function flushDirtyDraft(root, path, helpers) {
    if (!isEditableExt(path) || isStudyRoot(root) || helpers?.isRootReadOnly?.()) return true;
    const draft = draftByPath.get(rKey(root, path));
    const currentText = draft ? draft.text : helpers?.getLiveText?.();
    const isDirty = helpers?.isDirty?.() || (draft && currentText !== undefined && currentText !== draft.savedText);
    if (isDirty && currentText !== undefined) {
      return saveFile(root, path, currentText, helpers, { silent: true });
    }
    return true;
  }

  function openConflictDialog(path) {
    return new Promise((resolve) => {
      if (document.getElementById("writing-conflict-dialog")) {
        resolve("cancel");
        return;
      }
      let settled = false;
      const done = (choice) => { if (!settled) { settled = true; resolve(choice); } };
      const dialog = el("dialog", undefined, "organization-dialog writing-version-dialog");
      dialog.id = "writing-conflict-dialog";
      dialog.setAttribute("aria-labelledby", "writing-conflict-title");
      const heading = el("div", undefined, "dialog-heading");
      const title = el("h2", msg("workspace.writing.conflictTitle"));
      title.id = "writing-conflict-title";
      const dismiss = el("button", "×");
      dismiss.type = "button";
      SimjectureI18n.attribute(dismiss, "aria-label", () => t("ui.close"));
      dismiss.onclick = () => { done("cancel"); dialog.close(); };
      heading.append(title, dismiss);
      const body = el("p", msg("workspace.writing.conflictMessage", { path }), "organization-confirm-message");
      const actions = el("div", undefined, "form-actions");
      const cancelBtn = el("button", msg("ui.cancel"), "secondary");
      cancelBtn.type = "button";
      cancelBtn.dataset.conflictAction = "cancel";
      cancelBtn.onclick = () => { done("cancel"); dialog.close(); };
      const reloadBtn = el("button", msg("workspace.writing.conflictReload"), "secondary");
      reloadBtn.type = "button";
      reloadBtn.dataset.conflictAction = "reload";
      reloadBtn.onclick = () => { done("reload"); dialog.close(); };
      const overwriteBtn = el("button", msg("workspace.writing.conflictOverwrite"), "primary");
      overwriteBtn.type = "button";
      overwriteBtn.dataset.conflictAction = "overwrite";
      overwriteBtn.onclick = () => { done("overwrite"); dialog.close(); };
      actions.append(cancelBtn, reloadBtn, overwriteBtn);
      dialog.append(heading, body, actions);
      document.body.append(dialog);
      dialog.addEventListener("close", () => { dialog.remove(); done("cancel"); });
      dialog.showModal();
      reloadBtn.focus();
    });
  }

  async function saveFile(root, path, content, helpers, { silent = false, overrideBaseSha = null } = {}) {
    const pid = resetIfProjectChanged();
    const cleanRoot = normRoot(root);
    if (!pid || !path || ctx?.readonly?.() || isStudyRoot(cleanRoot) || helpers?.isRootReadOnly?.()) return false;
    const key = rKey(cleanRoot, path);
    const existingDraft = draftByPath.get(key);
    const baseSha = overrideBaseSha || existingDraft?.baseSha256 || helpers?.getBaseSha256?.() || null;
    const payload = {
      project_id: pid,
      scope: "conversation",
      path,
      content,
    };
    if (cleanRoot !== "conversation") payload.root = cleanRoot;
    if (baseSha) payload.base_sha256 = baseSha;
    try {
      const data = await ctx.api("writing/file", payload);
      const nextSha = data.sha256 || data.current_sha256 || null;
      draftByPath.set(key, { text: data.content, savedText: data.content, baseSha256: nextSha });
      helpers?.setBaseSha256?.(nextSha);
      helpers?.setDirty?.(false);
      if (!silent) ctx.notify(msg("workspace.writing.saved", { path }));
      await ctx.refreshProject?.();
      return true;
    } catch (err) {
      if (err.status === 409 || err.data?.error === "conflict") {
        const choice = await openConflictDialog(path);
        if (choice === "reload") {
          draftByPath.delete(key);
          helpers?.setDirty?.(false);
          helpers?.reload?.();
          ctx.notify(msg("workspace.writing.reloadedFromDisk", { path }));
          return false;
        }
        if (choice === "overwrite" && err.data?.current_sha256) {
          return saveFile(cleanRoot, path, content, helpers, {
            silent,
            overrideBaseSha: err.data.current_sha256,
          });
        }
        return false;
      }
      ctx.notify(err.message, true);
      return false;
    }
  }

  async function ensurePdfLoaded(root, path, helpers) {
    const pid = resetIfProjectChanged();
    const cleanRoot = normRoot(root);
    const entry = entryFor(cleanRoot, path);
    if (!pid || !isTex(path) || entry.pdfView || entry.checkedPdf) return;
    entry.checkedPdf = true;
    const pdfPath = path.replace(/\.tex$/i, ".pdf");
    const exists = (ctx.project()?.files || []).some(
      (f) => f.name === pdfPath && (f.root || "conversation") === cleanRoot,
    );
    if (!exists) return;
    try {
      const q = { id: pid, path: pdfPath, source: "files" };
      if (cleanRoot !== "conversation") q.root = cleanRoot;
      const data = await ctx.api(`file-content?${qs(q)}`);
      if (data.kind === "pdf" && (data.pages || []).length) {
        entry.pdfView = {
          path: data.path,
          sha256: data.sha256 || "",
          download_url: data.download_url,
          pages: data.pages,
          total_pages: data.total_pages || data.pages.length,
        };
        helpers?.rerender?.();
      }
    } catch {}
  }

  function canUseSplitMode() {
    if (matchMedia("(max-width: 900px)").matches) return false;
    const split = document.getElementById("research-layout");
    const total = split ? split.getBoundingClientRect().width : window.innerWidth;
    return total >= 760;
  }

  async function compileFile(root, path, helpers) {
    const pid = resetIfProjectChanged();
    const cleanRoot = normRoot(root);
    if (!pid || !isTex(path) || ctx?.readonly?.() || isStudyRoot(cleanRoot)) return;
    const entry = entryFor(cleanRoot, path);
    if (entry.compiling) return;
    if (!(await flushDirtyDraft(cleanRoot, path, helpers))) return;
    const liveWrap = document.querySelector("#file-viewer-pane .file-viewer-pdf-pages");
    if (liveWrap) {
      entry.pdfState.scrollTop = liveWrap.scrollTop;
      entry.pdfState.scrollLeft = liveWrap.scrollLeft;
      entry.pdfState.hasScroll = true;
    }
    entry.compiling = true;
    helpers?.rerender?.();
    try {
      const body = { project_id: pid, scope: "conversation", path };
      if (cleanRoot !== "conversation") body.root = cleanRoot;
      const res = await ctx.api("writing/compile", body);
      entry.result = res;
      entry.checkedPdf = true;
      if (res.ok) {
        entry.pdfView = {
          path: res.pdf_relpath,
          sha256: res.sha256 || "",
          out_of_tree: Boolean(res.out_of_tree),
          download_url: res.pdf_download_url,
          pages: res.pages || [],
          total_pages: res.page_count || (res.pages || []).length,
        };
        entry.logOpen = false;
        ctx.notify(msg("workspace.writing.compileSuccess", {
          pages: res.page_count || 0,
          ms: res.duration_ms || 0,
        }));
      } else {
        entry.logOpen = true;
        ctx.notify(msg("workspace.writing.compileFailed", { count: (res.errors || []).length }), true);
      }
      await ctx.refreshProject?.();
      const mode = helpers?.getMode?.() || "primary";
      if (mode === "primary") {
        helpers?.setMode?.(canUseSplitMode() ? "split" : "pdf");
      } else {
        helpers?.rerender?.();
      }
    } catch (err) {
      ctx.notify(err.message, true);
    } finally {
      entry.compiling = false;
      helpers?.rerender?.();
    }
  }

  function jumpToLine(lineNum) {
    const ta = document.querySelector("#file-viewer-pane .writing-editor-textarea");
    if (!ta || !lineNum) return;
    const lines = ta.value.split("\n");
    const idx = Math.max(0, Math.min(lines.length - 1, Number(lineNum) - 1));
    let offset = 0;
    for (let i = 0; i < idx; i++) offset += lines[i].length + 1;
    ta.focus();
    ta.setSelectionRange(offset, offset + lines[idx].length);
    ta.scrollTop = Math.max(0, idx * 19 - 60);
  }

  function buildDirectEditor(data, helpers) {
    resetIfProjectChanged();
    const root = normRoot(helpers?.getRoot?.());
    const key = rKey(root, data.path);
    const diskText = data.content || "";
    const diskSha = data.sha256 || data.content_sha256 || helpers?.getBaseSha256?.() || null;
    let draft = draftByPath.get(key);
    if (!draft || draft.savedText !== diskText) {
      if (!draft || draft.text === draft.savedText) {
        draft = { text: diskText, savedText: diskText, baseSha256: diskSha };
        draftByPath.set(key, draft);
      } else {
        draft.savedText = diskText;
      }
    } else if (!draft.baseSha256 && diskSha) {
      draft.baseSha256 = diskSha;
    }
    const ta = el("textarea", undefined, `file-viewer-code writing-editor-textarea${helpers.isWrapped() ? " is-wrapped" : ""}`);
    ta.spellcheck = false;
    ta.value = draft.text;
    const updateStatus = () => {
      const before = ta.value.slice(0, ta.selectionStart || 0).split("\n");
      helpers.setStatusText(msg("workspace.writing.cursorHint", {
        line: before.length,
        col: before[before.length - 1].length + 1,
      }));
    };
    helpers.setLiveTextGetter(() => ta.value);
    helpers.setDirty(ta.value !== draft.savedText);
    ta.addEventListener("input", () => {
      draft.text = ta.value;
      helpers.setDirty(ta.value !== draft.savedText);
      updateStatus();
    });
    ta.addEventListener("keyup", updateStatus);
    ta.addEventListener("click", updateStatus);
    ta.addEventListener("keydown", (e) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "s") {
        e.preventDefault();
        saveFile(root, data.path, ta.value, helpers);
      } else if ((e.ctrlKey || e.metaKey) && e.key === "Enter" && isTex(data.path)) {
        e.preventDefault();
        compileFile(root, data.path, helpers);
      } else if (e.key === "Tab") {
        e.preventDefault();
        const s = ta.selectionStart ?? ta.value.length;
        const end = ta.selectionEnd ?? s;
        ta.value = `${ta.value.slice(0, s)}  ${ta.value.slice(end)}`;
        ta.selectionStart = ta.selectionEnd = s + 2;
        ta.dispatchEvent(new Event("input"));
      }
    });
    updateStatus();
    return ta;
  }

  function renderPdfPane(host, data, helpers) {
    const root = normRoot(helpers?.getRoot?.());
    const entry = entryFor(root, data.path);
    const view = entry.pdfView;
    let footerEl = null;
    if (entry.result) {
      const det = el("details", undefined, "paper-log-details");
      det.open = entry.logOpen;
      det.addEventListener("toggle", () => { entry.logOpen = det.open; });
      const errs = entry.result.errors || [];
      const warns = entry.result.warnings || [];
      const sum = el("summary");
      sum.append(
        el("span", msg("workspace.writing.buildLogToggle")),
        el("span", errs.length
          ? msg("workspace.writing.logErrors", { count: errs.length })
          : msg("workspace.writing.logWarnings", { count: warns.length })),
      );
      const lb = el("div", undefined, "paper-log-body");
      for (const err of errs) {
        const b = el("button", `${err.file || ""}${err.line ? `:${err.line}` : ""}: ${err.message}`, "writing-log-item");
        b.type = "button";
        b.onclick = () => {
          if (helpers.getMode() !== "split") helpers.setMode("split");
          setTimeout(() => jumpToLine(err.line), 0);
        };
        lb.append(b);
      }
      for (const w of warns) lb.append(el("div", w.message || String(w), "writing-log-item warn"));
      if (entry.result.log_excerpt) lb.append(el("pre", entry.result.log_excerpt, "writing-log-raw"));
      det.append(sum, lb);
      footerEl = det;
    }
    const mounted = window.WorkspaceFiles?.renderPdfViewer?.(host, {
      pages: view?.pages || [],
      totalPages: view?.total_pages || 0,
      pdfPath: view?.path || data.path.replace(/\.tex$/i, ".pdf"),
      root,
      compiled: Boolean(view?.out_of_tree),
      sha256: view?.sha256 || "",
      projectId: activeProjectId || ctx?.project()?.id,
      source: "files",
      state: entry.pdfState,
      emptyMessage: msg("workspace.writing.emptyPdf"),
      footerEl,
    });
    mounted?.shell?.classList?.add("writing-pdf-pane");
  }

  function buildCompileButton(file, rCtx, helpers) {
    const root = normRoot(helpers?.getRoot?.());
    const entry = entryFor(root, file.path);
    const btn = el("button", undefined, "writing-compile-btn");
    btn.classList.toggle("is-compiling", Boolean(entry.compiling));
    btn.type = "button";
    btn.disabled = entry.compiling || Boolean(rCtx.readonly?.());
    if (entry.compiling) {
      btn.append(el("span", "", "writing-spinner"), el("span", msg("workspace.writing.compiling")));
    } else {
      btn.append(el("span", "▶", "writing-compile-glyph"), el("span", msg("workspace.writing.compile")));
    }
    const errCount = entry.result && !entry.result.ok ? (entry.result.errors || []).length : 0;
    if (errCount > 0 && !entry.compiling) {
      btn.append(el("span", String(errCount), "writing-err-badge"));
    }
    SimjectureI18n.attribute(btn, "title", () => {
      if (entry.result?.ok) {
        return t("workspace.writing.compileSuccess", {
          pages: entry.result.page_count || 0,
          ms: entry.result.duration_ms || 0,
        });
      }
      if (toolchain?.can_compile && toolchain?.preferred_engine) {
        return t("workspace.writing.compileHint", { engine: toolchain.preferred_engine });
      }
      return t("workspace.writing.compile");
    });
    btn.onclick = () => compileFile(root, file.path, helpers);
    return btn;
  }

  function openSaveVersionDialog(file, helpers) {
    const pid = resetIfProjectChanged();
    const root = normRoot(helpers?.getRoot?.());
    if (
      !pid ||
      ctx?.readonly?.() ||
      isStudyRoot(root) ||
      helpers?.isRootReadOnly?.() ||
      document.getElementById("writing-save-version-dialog")
    ) return;
    fetchSnapshots(pid, root);
    const dialog = el("dialog", undefined, "organization-dialog writing-version-dialog");
    dialog.id = "writing-save-version-dialog";
    dialog.setAttribute("aria-labelledby", "writing-save-version-title");

    const heading = el("div", undefined, "dialog-heading");
    const title = el("h2", msg("workspace.writing.saveVersionTitle"));
    title.id = "writing-save-version-title";
    const dismiss = el("button", "×");
    dismiss.type = "button";
    SimjectureI18n.attribute(dismiss, "aria-label", () => t("ui.close"));
    dismiss.onclick = () => dialog.close();
    heading.append(title, dismiss);

    const form = el("form");
    const label = el("label", msg("workspace.writing.saveVersionLabel"));
    label.htmlFor = "writing-version-name";
    const input = el("input");
    input.id = "writing-version-name";
    input.type = "text";
    input.required = true;
    input.maxLength = 64;
    input.value = suggestVersionName(pid, root);
    SimjectureI18n.attribute(input, "placeholder", () => t("workspace.writing.saveVersionPlaceholder"));
    const errEl = el("p", "", "form-error error-text");
    errEl.hidden = true;

    const actions = el("div", undefined, "form-actions");
    const cancel = el("button", msg("ui.cancel"), "secondary");
    cancel.type = "button";
    cancel.onclick = () => dialog.close();
    const submit = el("button", msg("workspace.writing.saveVersionSubmit"), "primary");
    submit.type = "submit";
    actions.append(cancel, submit);
    form.append(label, input, errEl, actions);

    form.onsubmit = async (event) => {
      event.preventDefault();
      const name = input.value.trim();
      if (!name) return;
      errEl.hidden = true;
      submit.disabled = true;
      SimjectureI18n.content(submit, msg("workspace.writing.saveVersionSaving"));
      try {
        if (!(await flushDirtyDraft(root, file.path, helpers))) {
          submit.disabled = false;
          SimjectureI18n.content(submit, msg("workspace.writing.saveVersionSubmit"));
          return;
        }
        const payload = { project_id: pid, scope: "conversation", name };
        if (root !== "conversation") payload.root = root;
        const res = await ctx.api("writing/snapshot", payload);
        const rec = snapBucket(pid, root);
        rec.list = Array.isArray(res.snapshots) ? res.snapshots : rec.list;
        rec.loaded = true;
        latexdiffByKey.clear();
        dialog.close();
        ctx.notify(msg("workspace.writing.versionSaved", { name: res.snapshot?.name || name }));
        helpers?.rerender?.();
      } catch (err) {
        errEl.textContent = err.message;
        errEl.hidden = false;
        submit.disabled = false;
        SimjectureI18n.content(submit, msg("workspace.writing.saveVersionSubmit"));
        input.focus();
      }
    };

    dialog.append(heading, form);
    document.body.append(dialog);
    dialog.addEventListener("close", () => dialog.remove());
    dialog.showModal();
    input.focus();
    input.select();
  }

  async function loadLatexdiffPdf(root, path, snapName, helpers) {
    const pid = resetIfProjectChanged();
    const cleanRoot = normRoot(root);
    if (!pid || !canLatexdiff || !isTex(path) || isStudyRoot(cleanRoot)) return;
    const key = `${rKey(cleanRoot, path)}::${snapName}`;
    let entry = latexdiffByKey.get(key);
    if (entry?.loading || entry?.data) return;
    entry = {
      loading: true,
      data: null,
      error: null,
      pdfState: { mode: "fit-width", scale: 1, scrollTop: 0, scrollLeft: 0, hasScroll: false },
    };
    latexdiffByKey.set(key, entry);
    try {
      const body = {
        project_id: pid,
        scope: "conversation",
        path,
        snapshot: snapName,
        compile_latexdiff: true,
        include_visual_diff: false,
      };
      if (cleanRoot !== "conversation") body.root = cleanRoot;
      const res = await ctx.api("writing/diff", body);
      if (pid !== activeProjectId) return;
      entry.data = res.latexdiff || null;
      if (!entry.data?.ok || !(entry.data.pages || []).length) {
        entry.error = entry.data?.error || t("workspace.writing.latexdiffUnavailable");
      }
    } catch (err) {
      entry.error = err.message;
    } finally {
      entry.loading = false;
      helpers?.rerender?.();
    }
  }

  function init(options) {
    ctx = options;
    window.WorkspacePlugins?.registerFileExtension({
      id: "writing-files",
      pluginId: "writing",
      match: (file) => isSnapshotExt(file?.path),
      getViewModes: (file, rCtx, helpers) => {
        const pid = resetIfProjectChanged();
        const root = normRoot(helpers?.getRoot?.());
        if (isStudyRoot(root)) {
          if (isTex(file?.path)) {
            return [
              ["split", "workspace.writing.viewSplit"],
              ["pdf", "workspace.writing.previewPdf"],
            ];
          }
          return [];
        }
        if (pid) fetchSnapshots(pid, root);
        if (isTex(file?.path)) {
          return [
            ["split", "workspace.writing.viewSplit"],
            ["pdf", "workspace.writing.previewPdf"],
            ["diff", "workspace.files.viewDiff"],
          ];
        }
        const snaps = pid ? snapBucket(pid, root).list : [];
        if (isSnapshotExt(file?.path) && (snaps.length > 0 || Boolean(file?.against))) {
          return [["diff", "workspace.files.viewDiff"]];
        }
        return [];
      },
      getHeaderActions: (file, rCtx, helpers) => {
        const root = normRoot(helpers?.getRoot?.());
        return (isTex(file?.path) && !isStudyRoot(root)) ? [buildCompileButton(file, rCtx, helpers)] : [];
      },
      getOverflowActions: (file, rCtx, helpers) => {
        const root = normRoot(helpers?.getRoot?.());
        const items = [];
        if (isTex(file?.path)) {
          const view = entryFor(root, file.path).pdfView;
          if (view?.download_url) {
            items.push({
              label: msg("workspace.writing.downloadPdf"),
              href: ctx.workspaceURL(view.download_url),
              download: (view.path || "document.pdf").split("/").pop(),
            });
          }
        }
        if (!rCtx?.readonly?.() && !isStudyRoot(root) && !helpers?.isRootReadOnly?.()) {
          items.push({
            label: msg("workspace.writing.saveVersionMenu"),
            onclick: () => openSaveVersionDialog(file, helpers),
          });
        }
        return items;
      },
      getDiffOptions: (data, rCtx, helpers) => {
        const pid = resetIfProjectChanged();
        const root = normRoot(helpers?.getRoot?.());
        if (isStudyRoot(root)) return [];
        if (pid) fetchSnapshots(pid, root);
        const snaps = pid ? snapBucket(pid, root).list : [];
        const opts = snaps.map((snap) => {
          const ts = fmtSnapTime(snap.created_at);
          return { value: snap.name, label: ts ? `${snap.name} · ${ts}` : snap.name };
        });
        if (canLatexdiff && isTex(data.path)) {
          for (const snap of snaps) {
            opts.push({
              value: `${LD_PREFIX}${snap.name}`,
              label: msg("workspace.writing.latexdiffPdfOption", { name: snap.name }),
            });
          }
        }
        return opts;
      },
      getCustomDiffValue: (data, rCtx, helpers) => {
        const root = normRoot(helpers?.getRoot?.());
        if (!canLatexdiff || !isTex(data.path) || isStudyRoot(root)) return "";
        const ldSnap = latexdiffModeByPath.get(rKey(root, data.path)) || "";
        return ldSnap ? `${LD_PREFIX}${ldSnap}` : "";
      },
      onDiffOptionSelect: (val, data, rCtx, helpers) => {
        const root = normRoot(helpers?.getRoot?.());
        const key = rKey(root, data.path);
        if (!isStudyRoot(root) && canLatexdiff && val.startsWith(LD_PREFIX)) {
          const snapName = val.slice(LD_PREFIX.length);
          latexdiffModeByPath.set(key, snapName);
          loadLatexdiffPdf(root, data.path, snapName, helpers);
          helpers.rerender?.();
          return true;
        }
        latexdiffModeByPath.delete(key);
        return false;
      },
      renderCustomDiff: (val, content, data, rCtx, helpers) => {
        if (!canLatexdiff || !val.startsWith(LD_PREFIX)) return false;
        const root = normRoot(helpers?.getRoot?.());
        const snapName = val.slice(LD_PREFIX.length);
        const entry = latexdiffByKey.get(`${rKey(root, data.path)}::${snapName}`);
        if (!entry || entry.loading) {
          content.append(el("p", msg("workspace.writing.latexdiffLoading"), "writing-empty-note"));
          if (!entry) loadLatexdiffPdf(root, data.path, snapName, helpers);
        } else if (entry.error || !(entry.data?.pages || []).length) {
          content.append(el("p", entry.error || msg("workspace.writing.latexdiffUnavailable"), "writing-empty-note"));
        } else {
          window.WorkspaceFiles?.renderPdfViewer?.(content, {
            pages: entry.data.pages,
            totalPages: entry.data.page_count || entry.data.pages.length,
            state: entry.pdfState,
          });
        }
        return true;
      },
      renderView: (mode, body, data, rCtx, helpers) => {
        const root = normRoot(helpers?.getRoot?.());
        const canEdit = !rCtx.readonly?.() && !isStudyRoot(root) && !helpers?.isRootReadOnly?.();
        if (mode === "primary" && isEditableExt(data.path) && canEdit) {
          body.append(buildDirectEditor(data, helpers));
          return true;
        }
        if (mode === "split" && isTex(data.path)) {
          const grid = el("div", undefined, "writing-split-grid");
          const leftCol = el("div", undefined, "writing-split-col");
          const rightCol = el("div", undefined, "writing-split-col");
          if (canEdit) {
            leftCol.append(buildDirectEditor(data, helpers));
          } else {
            const pre = el("pre", undefined, `file-viewer-code${helpers.isWrapped() ? " is-wrapped" : ""}`);
            pre.append(el("code", data.content || ""));
            leftCol.append(pre);
          }
          renderPdfPane(rightCol, data, helpers);
          grid.append(leftCol, rightCol);
          body.append(grid);
          ensurePdfLoaded(root, data.path, helpers);
          return true;
        }
        if (mode === "pdf" && isTex(data.path)) {
          renderPdfPane(body, data, helpers);
          ensurePdfLoaded(root, data.path, helpers);
          return true;
        }
        return false;
      },
    });
    fetchStatus();
  }

  function onProjectRender() {
    const pid = resetIfProjectChanged();
    if (pid) fetchSnapshots(pid, "conversation");
  }

  return { init, onProjectRender, snapshotHasFile, isSnapshotFile: isSnapshotExt };
})();
