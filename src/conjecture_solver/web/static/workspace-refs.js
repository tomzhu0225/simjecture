/* Cross-conversation @ references, artifact promotion, back-links, and /btw side chat. */
"use strict";
window.WorkspaceRefs = (() => {
  let ctx = null;
  let lastLineageSig = "";
  let acTimer = null;
  let acSeq = 0;
  let acEl = null;
  let closeBacklinkMenu = null;
  const selectedByProject = new Map();
  const candidatesCache = new Map();
  const boundSlashInputs = new WeakSet();
  const boundSlashMeta = new WeakMap();
  const acState = {
    open: false,
    mode: "ref",
    fromTyping: false,
    triggerStart: -1,
    triggerEnd: -1,
    query: "",
    items: [],
    activeIndex: 0,
    anchorInput: null,
    anchorForm: null,
    getCampaign: null,
  };

  const MAX_REFS = 8;
  const $ = (id) => document.getElementById(id);
  const t = (key, params) => SimjectureI18n.t(key, params);
  const msg = (key, params) => SimjectureI18n.message(key, params);
  const el = (tag, text, cls) => {
    const node = document.createElement(tag);
    if (text !== undefined) SimjectureI18n.content(node, text);
    if (cls) node.className = cls;
    return node;
  };
  const fmtBytes = (n) => {
    const v = Number(n || 0);
    if (v < 1024) return `${v} B`;
    if (v < 1024 ** 2) return `${(v / 1024).toFixed(1)} KB`;
    return `${(v / 1024 ** 2).toFixed(1)} MB`;
  };

  // i18n-technical-start: inline SVG icon geometry for cross-platform rendering
  const SVG_NS = "http://www.w3.org/2000/svg";
  const ICON_PATHS = {
    conversation: ["M2.5 3.5a1.5 1.5 0 0 1 1.5-1.5h8a1.5 1.5 0 0 1 1.5 1.5v6a1.5 1.5 0 0 1-1.5 1.5H6.5L3.5 13.5V11H4a1.5 1.5 0 0 1-1.5-1.5z"],
    artifact: ["M4.5 1.8h4.7l3.3 3.3v8.1a1 1 0 0 1-1 1h-7a1 1 0 0 1-1-1V2.8a1 1 0 0 1 1-1z", "M9.2 1.8v3.3h3.3"],
    version: ["M8 2.2a5.8 5.8 0 1 0 5.8 5.8A5.8 5.8 0 0 0 8 2.2z", "M8 5v3.2l2.3 1.4"],
    branch: ["M5 2.5v11", "M5 5.5a2 2 0 1 0 0-4 2 2 0 0 0 0 4z", "M11 10.5a2 2 0 1 0 0-4 2 2 0 0 0 0 4z", "M5 10.5c0-2 6-1 6-3"],
    copy: ["M5.5 5.5h7a1 1 0 0 1 1 1v7a1 1 0 0 1-1 1h-7a1 1 0 0 1-1-1v-7a1 1 0 0 1 1-1z", "M3.5 10.5H3a1 1 0 0 1-1-1v-7a1 1 0 0 1 1-1h7a1 1 0 0 1 1 1v.5"],
    link: ["M6.5 9.5l3-3", "M8.8 5.2l1.1-1.1a2.2 2.2 0 1 1 3.1 3.1l-1.1 1.1", "M7.2 10.8l-1.1 1.1a2.2 2.2 0 1 1-3.1-3.1l1.1-1.1"],
    check: ["M3 8.5l3.2 3.2L13 4.8"],
    btw: ["M12.5 3.5v4.5a2 2 0 0 1-2 2H3.5", "M6.5 7l-3 3 3 3"],
    slash: ["M10.5 2.5l-5 11"],
  };

  function svgIcon(kind, cls = "ref-svg-icon", size = 12) {
    const svg = document.createElementNS(SVG_NS, "svg");
    svg.setAttribute("viewBox", "0 0 16 16");
    svg.setAttribute("width", String(size));
    svg.setAttribute("height", String(size));
    svg.setAttribute("fill", "none");
    svg.setAttribute("stroke", "currentColor");
    svg.setAttribute("stroke-width", "1.5");
    svg.setAttribute("stroke-linecap", "round");
    svg.setAttribute("stroke-linejoin", "round");
    svg.setAttribute("aria-hidden", "true");
    if (cls) svg.setAttribute("class", cls);
    for (const d of ICON_PATHS[kind] || ICON_PATHS.artifact) {
      const p = document.createElementNS(SVG_NS, "path");
      p.setAttribute("d", d);
      svg.append(p);
    }
    return svg;
  }
  const SLASH_CMD_BTW = "/btw";
  const SLASH_CMD_NAME = "btw";
  const LEGACY_BTW_PREFIX_RE = /^(?:Side chat:\s*|旁路[：:]\s*)/i;
  // i18n-technical-end

  function stripMarkdown(raw) {
    return String(raw || "")
      .replace(/```[\s\S]*?```/g, (m) => m.replace(/```[^\n]*\n?|```/g, " "))
      .replace(/`([^`]+)`/g, "$1")
      .replace(/!\[([^\]]*)\]\([^)]*\)/g, "$1")
      .replace(/\[([^\]]+)\]\([^)]*\)/g, "$1")
      .replace(/^\s{0,3}(?:#{1,6}\s+|>\s+|[-*+]\s+|\d+\.\s+)/gm, "")
      .replace(/(\*\*|__|\*|_)(.*?)\1/g, "$2")
      .replace(/[*_`~]+/g, "")
      .replace(/\s+/g, " ")
      .trim();
  }

  function btwLinkLabel(item) {
    const rawExcerpt = stripMarkdown(item.reply_excerpt || item.excerpt || "");
    if (rawExcerpt) {
      return rawExcerpt.length > 72 ? `${rawExcerpt.slice(0, 71)}…` : rawExcerpt;
    }
    const rawLabel = stripMarkdown(item.label || "").replace(LEGACY_BTW_PREFIX_RE, "").trim();
    if (rawLabel) {
      return rawLabel.length > 72 ? `${rawLabel.slice(0, 71)}…` : rawLabel;
    }
    const fallback = String(item.source_title || item.source_project_id || "").trim();
    return fallback.length > 72 ? `${fallback.slice(0, 71)}…` : fallback;
  }

  function refKey(item) {
    if (item.kind === "btw") {
      const slot = item.message_index !== undefined && item.message_index !== null
        ? `m${item.message_index}`
        : (item.turn || "");
      return `b:${item.source_project_id}:${slot}`;
    }
    if (item.kind === "conversation") return `c:${item.source_project_id}`;
    if (item.kind === "version") return `v:${item.source_project_id}:${item.root || "conversation"}:${item.snapshot_name}`;
    return `a:${item.source_project_id}:${item.root || "conversation"}:${item.path}`;
  }

  function refLabel(item) {
    if (item.kind === "btw") return btwLinkLabel(item);
    if (item.label) return item.label;
    if (item.kind === "conversation") return item.title || item.source_title || item.source_project_id;
    if (item.kind === "version") return `${item.snapshot_name} (${item.source_title || item.source_project_id})`;
    return item.path || item.source_title || item.source_project_id;
  }

  function listFor(projectId) {
    if (!projectId) return [];
    let list = selectedByProject.get(projectId);
    if (!list) {
      list = [];
      selectedByProject.set(projectId, list);
    }
    return list;
  }

  function renderComposerChips(projectId = ctx?.project()?.id) {
    const bar = $("conversation-refs-bar");
    const host = $("conversation-refs-chips");
    if (!bar || !host) return;
    const list = projectId ? listFor(projectId) : [];
    bar.hidden = list.length === 0;
    const chatInput = $("chat-input");
    if (chatInput) chatInput.required = !list.some((r) => r.kind === "btw");
    host.replaceChildren();
    for (const item of list) {
      const chip = el("span", undefined, "ref-chip");
      chip.dataset.refKind = item.kind;
      chip.dataset.refKey = refKey(item);
      if (item.kind === "btw") {
        const link = el("button", undefined, "ref-btw-link");
        link.type = "button";
        const labelText = btwLinkLabel(item);
        link.append(svgIcon("btw"), el("span", labelText, "ref-chip-text"));
        link.title = item.excerpt || labelText;
        link.onclick = () => openSideChatById(item.source_project_id, {
          messageIndex: item.message_index,
          turn: item.turn,
        }).catch((e) => ctx.notify(e.message, true));
        chip.append(link);
      } else {
        chip.append(svgIcon(item.kind), el("span", `@${refLabel(item)}`, "ref-chip-text"));
        if (item.excerpt) chip.title = item.excerpt;
      }
      const rm = el("button", "×", "ref-chip-remove");
      rm.type = "button";
      SimjectureI18n.attribute(rm, "aria-label", () => t("workspace.refs.removeRef"));
      rm.onclick = () => {
        const next = listFor(projectId).filter((r) => refKey(r) !== refKey(item));
        selectedByProject.set(projectId, next);
        renderComposerChips(projectId);
      };
      chip.append(rm);
      host.append(chip);
    }
  }

  function addReference(item) {
    const pid = ctx?.project()?.id;
    if (!pid) return;
    const list = listFor(pid);
    const key = refKey(item);
    if (list.some((r) => refKey(r) === key)) return;
    if (list.length >= MAX_REFS) {
      ctx.notify(msg("workspace.refs.maxReached"), true);
      return;
    }
    const entry = {
      kind: item.kind,
      source_project_id: item.source_project_id,
      label: refLabel(item),
    };
    if (item.path) entry.path = item.path;
    if (item.root) entry.root = item.root;
    if (item.snapshot_name) entry.snapshot_name = item.snapshot_name;
    if (item.turn !== undefined && item.turn !== null) entry.turn = item.turn;
    if (item.message_index !== undefined && item.message_index !== null) entry.message_index = item.message_index;
    if (item.excerpt) entry.excerpt = item.excerpt;
    list.push(entry);
    renderComposerChips(pid);
    if (item.kind === "btw") {
      const node = $("conversation-refs-chips")?.querySelector(`[data-ref-key="${CSS.escape(key)}"]`);
      if (node) {
        node.classList.add("is-flash");
        setTimeout(() => node.classList.remove("is-flash"), 900);
      }
    }
  }

  function references(projectId) {
    return listFor(projectId).map((r) => ({ ...r }));
  }

  function clear(projectId, sent) {
    if (!projectId) return;
    if (!sent || !sent.length) {
      selectedByProject.set(projectId, []);
    } else {
      const keys = new Set(sent.map(refKey));
      selectedByProject.set(projectId, listFor(projectId).filter((r) => !keys.has(refKey(r))));
    }
    candidatesCache.clear();
    renderComposerChips(projectId);
  }

  function closeAutocomplete() {
    acState.open = false;
    acState.items = [];
    acState.activeIndex = 0;
    acState.anchorInput = null;
    acState.anchorForm = null;
    acState.getCampaign = null;
    if (acEl) {
      acEl.remove();
      acEl = null;
    }
    $("composer-ref-trigger")?.setAttribute("aria-expanded", "false");
  }

  function positionAutocomplete() {
    const targetInput = acState.anchorInput || $("chat-input");
    const form = acState.anchorForm || targetInput?.closest?.("form") || $("chat-form");
    const isMainChat = !acState.anchorInput || acState.anchorInput.id === "chat-input";
    const bar = isMainChat ? $("conversation-refs-bar") : null;
    const anchor = (bar && !bar.hidden) ? bar : (form || targetInput);
    if (!acEl || !anchor) return;
    const rect = anchor.getBoundingClientRect();
    const formRect = form ? form.getBoundingClientRect() : rect;
    const w = Math.min(410, window.innerWidth - 24);
    const h = acEl.offsetHeight || 220;
    const left = Math.max(12, Math.min(formRect.left, window.innerWidth - w - 12));
    const top = rect.top - h - 8 >= 12 ? rect.top - h - 8 : Math.min(window.innerHeight - h - 8, formRect.bottom + 8);
    acEl.style.left = `${left}px`;
    acEl.style.top = `${Math.max(12, top)}px`;
  }

  function selectAutocompleteIndex(idx) {
    const item = acState.items[idx];
    if (!item) return;
    const targetInput = acState.anchorInput || $("chat-input");
    if (acState.mode === "slash") {
      if (targetInput) {
        targetInput.value = `${SLASH_CMD_BTW} `;
        targetInput.selectionStart = targetInput.selectionEnd = targetInput.value.length;
        if (targetInput.id === "chat-input") {
          globalThis.WorkspaceComposer?.update?.("chat-input");
        } else {
          targetInput.dispatchEvent(new Event("input", { bubbles: true }));
        }
        targetInput.focus();
      }
      closeAutocomplete();
      return;
    }
    if (acState.fromTyping && targetInput && acState.triggerStart >= 0) {
      const val = targetInput.value;
      const before = val.slice(0, acState.triggerStart);
      const after = val.slice(acState.triggerEnd);
      targetInput.value = `${before}${after}`;
      targetInput.selectionStart = targetInput.selectionEnd = before.length;
      if (targetInput.id === "chat-input") {
        globalThis.WorkspaceComposer?.update?.("chat-input");
      } else {
        targetInput.dispatchEvent(new Event("input", { bubbles: true }));
      }
    }
    addReference(item);
    closeAutocomplete();
    targetInput?.focus();
  }

  function openSlashAutocomplete(query, anchor = null) {
    const pid = ctx?.project()?.id;
    if (!pid || ctx?.readonly?.()) return;
    const clean = String(query || "").toLowerCase();
    if (clean && !SLASH_CMD_NAME.startsWith(clean)) {
      if (acState.open && acState.mode === "slash") closeAutocomplete();
      return;
    }
    acState.open = true;
    acState.mode = "slash";
    acState.fromTyping = true;
    acState.query = clean;
    acState.activeIndex = 0;
    acState.anchorInput = anchor?.input || $("chat-input");
    acState.anchorForm = anchor?.form || acState.anchorInput?.closest?.("form") || $("chat-form");
    acState.getCampaign = typeof anchor?.getCampaign === "function" ? anchor.getCampaign : null;
    if (!acEl) {
      acEl = el("div", undefined, "refs-autocomplete");
      acEl.setAttribute("role", "listbox");
      document.body.append(acEl);
    }
    acEl.replaceChildren();
    acEl.append(el("div", msg("workspace.btw.slashHeading"), "refs-ac-group"));
    const btn = el("button", undefined, "refs-ac-item");
    btn.type = "button";
    btn.setAttribute("role", "option");
    btn.dataset.acIndex = "0";
    btn.dataset.slashCmd = SLASH_CMD_NAME;
    const main = el("div", undefined, "refs-ac-main");
    main.append(
      el("span", SLASH_CMD_BTW, "refs-ac-cmd"),
      el("span", msg("workspace.btw.slashDesc"), "refs-ac-sub"),
    );
    btn.append(svgIcon("btw"), main, el("span", msg("workspace.btw.slashHint"), "refs-ac-tag"));
    btn.addEventListener("mousedown", (e) => {
      e.preventDefault();
      selectAutocompleteIndex(0);
    });
    btn.addEventListener("mouseenter", () => setActiveIndex(0));
    acEl.append(btn);
    acState.items = [{ kind: "slash", cmd: SLASH_CMD_NAME }];
    setActiveIndex(0);
    positionAutocomplete();
  }

  function renderAutocomplete(data) {
    if (!acState.open) return;
    if (!acEl) {
      acEl = el("div", undefined, "refs-autocomplete");
      acEl.setAttribute("role", "listbox");
      document.body.append(acEl);
    }
    acEl.replaceChildren();
    const flat = [];
    const groups = [
      ["workspace.refs.groupConversations", data?.conversations || [], "conversation"],
      ["workspace.refs.groupArtifacts", data?.artifacts || [], "artifact"],
      ["workspace.refs.groupVersions", data?.versions || [], "version"],
    ];
    for (const [labelKey, rawItems, kind] of groups) {
      if (!rawItems.length) continue;
      acEl.append(el("div", msg(labelKey), "refs-ac-group"));
      for (const raw of rawItems) {
        const item = { ...raw, kind: raw.kind || kind };
        const idx = flat.length;
        flat.push(item);
        const btn = el("button", undefined, "refs-ac-item");
        btn.type = "button";
        btn.setAttribute("role", "option");
        btn.dataset.acIndex = String(idx);
        const main = el("div", undefined, "refs-ac-main");
        const title = item.kind === "conversation"
          ? (item.title || item.source_project_id)
          : item.kind === "version"
            ? item.snapshot_name
            : item.path;
        const sub = item.kind === "conversation"
          ? (item.summary_preview || "")
          : item.kind === "version"
            ? `${item.source_title || item.source_project_id} · ${t("workspace.refs.artifactCount", { count: item.file_count || 0 })}`
            : `${item.source_title || item.source_project_id} · ${fmtBytes(item.bytes)}`;
        main.append(el("span", title, "refs-ac-title"));
        if (sub) main.append(el("span", sub, "refs-ac-sub"));
        btn.append(svgIcon(item.kind), main);
        if (item.kind === "conversation" && item.same_project) {
          btn.append(el("span", msg("workspace.refs.sameProject"), "refs-ac-tag"));
        }
        btn.addEventListener("mousedown", (e) => {
          e.preventDefault();
          selectAutocompleteIndex(idx);
        });
        btn.addEventListener("mouseenter", () => setActiveIndex(idx));
        acEl.append(btn);
      }
    }
    acState.items = flat;
    acState.activeIndex = Math.min(acState.activeIndex, Math.max(0, flat.length - 1));
    if (!flat.length) {
      acEl.append(el("p", msg("workspace.refs.emptyCandidates"), "refs-ac-empty"));
    } else {
      setActiveIndex(acState.activeIndex);
    }
    $("composer-ref-trigger")?.setAttribute("aria-expanded", "true");
    positionAutocomplete();
  }

  function setActiveIndex(idx) {
    if (!acEl || !acState.items.length) return;
    acState.activeIndex = ((idx % acState.items.length) + acState.items.length) % acState.items.length;
    for (const node of acEl.querySelectorAll(".refs-ac-item")) {
      const on = Number(node.dataset.acIndex) === acState.activeIndex;
      node.classList.toggle("is-active", on);
      node.setAttribute("aria-selected", String(on));
      if (on) node.scrollIntoView({ block: "nearest" });
    }
  }

  async function fetchCandidates(projectId, query) {
    const cacheKey = `${projectId}::${query}`;
    const cached = candidatesCache.get(cacheKey);
    if (cached && Date.now() - cached.ts < 8000) return cached.data;
    const params = new URLSearchParams({ project_id: projectId });
    if (query) params.set("q", query);
    const data = await ctx.api(`refs/candidates?${params}`);
    candidatesCache.set(cacheKey, { ts: Date.now(), data });
    return data;
  }

  function openAutocomplete({ fromTyping, query, triggerStart = -1, triggerEnd = -1 }) {
    const pid = ctx?.project()?.id;
    if (!pid || ctx?.readonly?.()) return;
    acState.open = true;
    acState.mode = "ref";
    acState.fromTyping = Boolean(fromTyping);
    acState.query = query || "";
    acState.triggerStart = triggerStart;
    acState.triggerEnd = triggerEnd;
    acState.activeIndex = 0;
    acState.anchorInput = null;
    acState.anchorForm = null;
    acState.getCampaign = null;
    const seq = ++acSeq;
    clearTimeout(acTimer);
    const run = async () => {
      try {
        const data = await fetchCandidates(pid, acState.query);
        if (seq !== acSeq || !acState.open) return;
        renderAutocomplete(data);
      } catch {
        if (seq === acSeq) closeAutocomplete();
      }
    };
    if (!acState.query) run();
    else acTimer = setTimeout(run, 70);
  }

  // i18n-technical-start: backend root prefix for simulation workspace artifacts
  const SIM_ROOT_PREFIX = "simulation:";
  // i18n-technical-end

  async function jumpToRef(ref, currentProjectId) {
    if (!ref?.source_project_id) return;
    if (ref.kind === "btw") {
      await openSideChatById(ref.source_project_id, {
        messageIndex: ref.message_index,
        turn: ref.turn,
      });
      return;
    }
    if (ref.kind === "artifact" && ref.path) {
      if (ref.source_project_id !== currentProjectId) {
        await ctx.openProject(ref.source_project_id);
      }
      const rawRoot = ref.root || "conversation";
      if (rawRoot.startsWith(SIM_ROOT_PREFIX)) {
        await window.WorkspaceFiles?.open?.(ref.path, {
          source: "simulation",
          simulation: rawRoot.slice(SIM_ROOT_PREFIX.length),
        });
      } else {
        await window.WorkspaceFiles?.open?.(ref.path, {
          source: "files",
          root: rawRoot,
        });
      }
      return;
    }
    if (ref.source_project_id !== currentProjectId) {
      await ctx.openProject(ref.source_project_id);
    }
  }

  async function promoteArtifact(opts, button = null) {
    const pid = opts.project_id || ctx?.project()?.id;
    if (!pid || !opts.source_project_id || !opts.source_path || ctx?.readonly?.()) return false;
    if (button) button.disabled = true;
    const sendPromote = async (extra = {}) => {
      const payload = {
        project_id: pid,
        source_project_id: opts.source_project_id,
        source_path: opts.source_path,
        source_root: opts.source_root || "conversation",
        ...extra,
      };
      if (opts.expected_sha256 && !extra.skipExpectedSha) {
        payload.expected_sha256 = opts.expected_sha256;
      }
      delete payload.skipExpectedSha;
      return ctx.api("refs/promote", payload);
    };
    try {
      const res = await sendPromote();
      ctx.notify(msg("workspace.refs.promoted", { path: res.target_path }));
      if (button) {
        button.replaceChildren(svgIcon("check"), el("span", msg("workspace.refs.copiedBadge")));
      }
      await ctx.refreshProject?.(pid);
      return true;
    } catch (err) {
      if (err.status === 409) {
        const ok = await window.WorkspaceProjects?.confirmAction?.({
          title: t("workspace.refs.promoteConflictTitle"),
          message: err.message,
          confirmLabel: t("workspace.refs.promoteConflictOverwrite"),
          opener: button,
        });
        if (ok) {
          try {
            const res = await sendPromote({ overwrite: true, skipExpectedSha: true });
            ctx.notify(msg("workspace.refs.promoted", { path: res.target_path }));
            if (button) {
              button.replaceChildren(svgIcon("check"), el("span", msg("workspace.refs.copiedBadge")));
            }
            await ctx.refreshProject?.(pid);
            return true;
          } catch (err2) {
            ctx.notify(err2.message, true);
          }
        }
      } else {
        ctx.notify(err.message, true);
      }
      if (button) button.disabled = false;
      return false;
    }
  }

  function buildPromoteButton(opts) {
    const btn = el("button", undefined, "ref-promote-btn");
    btn.type = "button";
    btn.disabled = Boolean(ctx?.readonly?.());
    btn.append(svgIcon("copy"), el("span", msg("workspace.refs.copyToFolder")));
    btn.onclick = (e) => {
      e.stopPropagation();
      promoteArtifact(opts, btn);
    };
    return btn;
  }

  function renderMessageRefs(article, refs, project) {
    if (!article || !Array.isArray(refs) || !refs.length) return;
    const row = el("div", undefined, "msg-refs-row");
    for (const ref of refs) {
      const chip = el("div", undefined, "msg-ref-chip");
      chip.dataset.refKind = ref.kind || "conversation";
      const jump = el("button", undefined, "msg-ref-jump");
      jump.type = "button";
      const lbl = refLabel(ref);
      const chipText = ref.kind === "btw" ? lbl : `@${lbl}`;
      jump.append(svgIcon(ref.kind || "conversation"), el("span", chipText));
      SimjectureI18n.attribute(jump, "title", () => {
        const parts = [];
        if (ref.kind === "btw") {
          const excerpt = stripMarkdown(ref.reply_excerpt || ref.excerpt || "");
          if (excerpt) parts.push(excerpt.slice(0, 200));
          else if (ref.source_title) parts.push(ref.source_title);
        } else {
          parts.push(ref.source_title || ref.source_project_id);
          if (ref.path) parts.push(ref.path);
        }
        const h = ref.kind === "artifact" ? ref.sha256 : (ref.sha256 || ref.snapshot_sha256);
        if (h) parts.push(t("workspace.refs.verifiedHash", { hash: String(h).slice(0, 7) }));
        return parts.join(" · ");
      });
      jump.onclick = () => jumpToRef(ref, project?.id).catch((e) => ctx.notify(e.message, true));
      chip.append(jump);
      if (ref.kind === "artifact" && ref.path && !ctx?.readonly?.()) {
        chip.append(buildPromoteButton({
          project_id: project?.id,
          source_project_id: ref.source_project_id,
          source_path: ref.path,
          source_root: ref.root || "conversation",
          expected_sha256: ref.sha256 || null,
        }));
      }
      row.append(chip);
    }
    article.append(row);
  }

  function dismissBacklinkMenu() {
    if (!closeBacklinkMenu) return;
    const fn = closeBacklinkMenu;
    closeBacklinkMenu = null;
    fn();
  }

  function openBacklinksMenu(anchor, referrers) {
    const existing = document.querySelector(".conversation-context-menu[data-backlinks]");
    dismissBacklinkMenu();
    if (existing) return;
    const menu = el("div", undefined, "conversation-context-menu");
    menu.dataset.backlinks = "1";
    menu.setAttribute("role", "menu");
    SimjectureI18n.attribute(menu, "aria-label", () => t("workspace.refs.referencedByTitle"));
    for (const item of referrers) {
      const btn = el("button", item.title || item.project_id);
      btn.type = "button";
      btn.setAttribute("role", "menuitem");
      btn.onclick = () => {
        dismissBacklinkMenu();
        ctx.openProject(item.project_id).catch((e) => ctx.notify(e.message, true));
      };
      menu.append(btn);
    }
    document.body.append(menu);
    const rect = anchor.getBoundingClientRect();
    const w = menu.offsetWidth || 200;
    menu.style.left = `${Math.max(8, Math.min(rect.left, window.innerWidth - w - 8))}px`;
    menu.style.top = `${Math.min(window.innerHeight - (menu.offsetHeight || 100) - 8, rect.bottom + 4)}px`;
    const onDoc = (e) => { if (!menu.contains(e.target) && !anchor.contains(e.target)) dismissBacklinkMenu(); };
    const onKey = (e) => { if (e.key === "Escape") dismissBacklinkMenu(); };
    closeBacklinkMenu = () => {
      menu.remove();
      document.removeEventListener("click", onDoc, true);
      document.removeEventListener("keydown", onKey, true);
    };
    setTimeout(() => {
      document.addEventListener("click", onDoc, true);
      document.addEventListener("keydown", onKey, true);
    }, 0);
  }

  function renderHeader(project) {
    const host = $("conversation-lineage");
    if (!host || !project) return;
    const seen = new Set();
    const refs = [];
    for (const r of project.referenced_by || []) {
      if (!r?.project_id || seen.has(r.project_id)) continue;
      seen.add(r.project_id);
      refs.push(r);
    }
    const sig = JSON.stringify([project.id, refs]);
    if (sig === lastLineageSig) return;
    lastLineageSig = sig;
    host.replaceChildren();
    host.hidden = !refs.length;
    if (host.hidden) return;

    if (refs.length === 1) {
      const only = refs[0];
      const pill = el("button", undefined, "lineage-pill");
      pill.classList.add("is-backlink");
      pill.type = "button";
      pill.append(svgIcon("link"), el("span", msg("workspace.refs.referencedByOne", { title: only.title || only.project_id })));
      pill.onclick = () => ctx.openProject(only.project_id).catch((e) => ctx.notify(e.message, true));
      host.append(pill);
    } else if (refs.length > 1) {
      const pill = el("button", undefined, "lineage-pill");
      pill.classList.add("is-backlink");
      pill.type = "button";
      pill.append(svgIcon("link"), el("span", msg("workspace.refs.referencedByMany", { count: refs.length })));
      pill.onclick = () => openBacklinksMenu(pill, refs);
      host.append(pill);
    }
  }

  const btwState = {
    parentId: null,
    list: [],
    activeId: null,
    detail: null,
    forkOpen: false,
    sendNote: "",
    pollTimer: null,
    loadingSeq: 0,
    lastSig: "",
    lastRenderedActiveId: null,
    busy: false,
    pendingHighlight: null,
  };

  function formatRelativeTime(iso) {
    if (!iso) return t("workspace.btw.timeJustNow");
    const ts = Date.parse(iso);
    if (!Number.isFinite(ts)) return t("workspace.btw.timeJustNow");
    const diffSec = Math.max(0, Math.floor((Date.now() - ts) / 1000));
    if (diffSec < 60) return t("workspace.btw.timeJustNow");
    const mins = Math.floor(diffSec / 60);
    if (mins < 60) return t("workspace.btw.timeMinutes", { count: mins });
    const hrs = Math.floor(mins / 60);
    if (hrs < 24) return t("workspace.btw.timeHours", { count: hrs });
    return t("workspace.btw.timeDays", { count: Math.floor(hrs / 24) });
  }

  function stopBtwPolling() {
    if (btwState.pollTimer) {
      clearTimeout(btwState.pollTimer);
      btwState.pollTimer = null;
    }
  }

  function activateSideChatTab() {
    window.WorkspacePanels?.set?.("right", false);
    const tab = $("side-chat-tab");
    if (tab) {
      tab.disabled = false;
      tab.hidden = false;
    }
    const group = $("inspector-tabs");
    if (group) {
      group.setAttribute("active", "side-chat");
      group.active = "side-chat";
    }
    tab?.scrollIntoView?.({ inline: "nearest", block: "nearest" });
  }

  function updateSideChatTabBadge() {
    const tab = $("side-chat-tab");
    const badge = $("side-chat-count");
    const count = btwState.list.length;
    const show = count > 0 || Boolean(btwState.activeId);
    if (tab) {
      tab.disabled = !show;
      tab.hidden = !show;
    }
    if (badge) {
      badge.dataset.count = String(count);
      SimjectureI18n.content(badge, String(count));
    }
    const group = $("inspector-tabs");
    if (!show && group && (group.getAttribute("active") === "side-chat" || group.active === "side-chat")) {
      const fallback = $("research-inspector")?.dataset?.inspectorMode === "study" ? "study" : "files";
      group.setAttribute("active", fallback);
      group.active = fallback;
    }
  }

  async function loadSideChatDetail(sideChatId, { silent = false } = {}) {
    if (!sideChatId) {
      btwState.detail = null;
      stopBtwPolling();
      renderSideChatPanel(true);
      return null;
    }
    const seq = ++btwState.loadingSeq;
    try {
      const data = await ctx.api(`project?id=${encodeURIComponent(sideChatId)}`);
      if (seq !== btwState.loadingSeq || btwState.activeId !== sideChatId) return null;
      btwState.detail = data;
      renderSideChatPanel();
      if (btwState.pendingHighlight) {
        const target = btwState.pendingHighlight;
        btwState.pendingHighlight = null;
        highlightBtwMessage(target);
      }
      stopBtwPolling();
      if (data.running) {
        btwState.pollTimer = setTimeout(() => {
          if (btwState.activeId === sideChatId) loadSideChatDetail(sideChatId, { silent: true });
        }, 1200);
      }
      return data;
    } catch (err) {
      if (!silent) ctx.notify(err.message, true);
      return null;
    }
  }

  function highlightBtwMessage(target) {
    const host = $("side-chat-host");
    if (!host || !target) return;
    let node = null;
    if (target.messageIndex !== undefined && target.messageIndex !== null) {
      node = host.querySelector(`.btw-msg[data-msg-index="${CSS.escape(String(target.messageIndex))}"]`);
    }
    if (!node && target.turn !== undefined && target.turn !== null && target.turn !== "") {
      node = host.querySelector(`.btw-msg.is-assistant[data-msg-turn="${CSS.escape(String(target.turn))}"]`)
        || host.querySelector(`.btw-msg[data-msg-turn="${CSS.escape(String(target.turn))}"]`);
    }
    if (!node) return;
    for (const prev of host.querySelectorAll(".btw-msg.is-highlighted")) {
      prev.classList.remove("is-highlighted");
    }
    node.scrollIntoView({ behavior: "smooth", block: "center" });
    node.classList.add("is-highlighted");
    setTimeout(() => node.classList.remove("is-highlighted"), 2200);
  }

  async function openSideChatById(sideChatId, target = null) {
    if (!sideChatId) return;
    const changed = btwState.activeId !== sideChatId;
    btwState.activeId = sideChatId;
    btwState.pendingHighlight = target || null;
    if (changed) {
      btwState.forkOpen = false;
      btwState.lastSig = "";
    }
    updateSideChatTabBadge();
    activateSideChatTab();
    await loadSideChatDetail(sideChatId);
  }

  async function launchBtw(promptText = "", opts = {}) {
    const parent = ctx?.project?.();
    if (!parent || ctx?.readonly?.() || btwState.busy) return;
    btwState.busy = true;
    try {
      const cleanPrompt = String(promptText || "").trim();
      const payload = {
        parent_project_id: parent.id,
        prompt: cleanPrompt,
        auto_send: Boolean(cleanPrompt),
      };
      if (opts?.campaign) payload.campaign = String(opts.campaign);
      const res = await ctx.api("btw/create", payload);
      const created = res.side_chat || { project_id: res.project_id, id: res.project_id, title: cleanPrompt || t("workspace.btw.tab") };
      const sid = created.project_id || created.id || res.project_id;
      btwState.parentId = parent.id;
      btwState.list = [created, ...btwState.list.filter((s) => (s.project_id || s.id) !== sid)];
      btwState.activeId = sid;
      btwState.forkOpen = false;
      btwState.sendNote = res.send_note || "";
      btwState.lastSig = "";
      updateSideChatTabBadge();
      activateSideChatTab();
      await loadSideChatDetail(sid);
      setTimeout(() => $("btw-input")?.focus(), 40);
    } catch (err) {
      ctx.notify(err.message, true);
    } finally {
      btwState.busy = false;
    }
  }

  async function closeSideChat(sideChatId) {
    const parent = ctx?.project?.();
    if (!parent || !sideChatId || ctx?.readonly?.()) return;
    const closedIdx = btwState.list.findIndex((s) => (s.project_id || s.id) === sideChatId);
    const closedActive = btwState.activeId === sideChatId;
    try {
      const res = await ctx.api("btw/close", {
        parent_project_id: parent.id,
        side_chat_id: sideChatId,
      });
      btwState.list = Array.isArray(res.side_chats) ? res.side_chats : btwState.list.filter((s) => (s.project_id || s.id) !== sideChatId);
      btwState.lastSig = "";
      if (closedActive) {
        btwState.sendNote = "";
        btwState.forkOpen = false;
        const pickIdx = closedIdx >= 0 ? Math.min(closedIdx, btwState.list.length - 1) : 0;
        const next = btwState.list[pickIdx] || btwState.list[0] || null;
        btwState.activeId = next ? (next.project_id || next.id) : null;
        if (!btwState.activeId) {
          btwState.detail = null;
          stopBtwPolling();
        }
      } else if (btwState.activeId && !btwState.list.some((s) => (s.project_id || s.id) === btwState.activeId) && !btwState.detail?.archived) {
        const next = btwState.list[0] || null;
        btwState.activeId = next ? (next.project_id || next.id) : null;
        if (!btwState.activeId) {
          btwState.detail = null;
          stopBtwPolling();
        }
      }
      updateSideChatTabBadge();
      if (closedActive && btwState.activeId) await loadSideChatDetail(btwState.activeId);
      else renderSideChatPanel(true);
      ctx.notify(msg("workspace.btw.closed"));
    } catch (err) {
      ctx.notify(err.message, true);
    }
  }

  function insertReplyIntoMain(sideChat, message, messageIndex) {
    if (!sideChat || !message) return;
    const plain = stripMarkdown(message.content || "");
    const excerpt = plain.length > 360 ? `${plain.slice(0, 359)}…` : plain;
    const studyPanel = $("autonomous-panel");
    const studyInput = studyPanel && !studyPanel.hidden
      ? studyPanel.querySelector(".study-live-composer-input")
      : null;
    if (studyInput && !studyInput.disabled) {
      const snippet = excerpt || String(sideChat.name || sideChat.title || "").trim();
      if (snippet) {
        const quoted = `> ${snippet}`;
        const existing = studyInput.value;
        const sep = existing && !existing.endsWith("\n") ? "\n\n" : (existing ? "\n" : "");
        studyInput.value = `${existing}${sep}${quoted}\n`;
        studyInput.dispatchEvent(new Event("input", { bubbles: true }));
      }
      studyInput.focus();
      studyInput.selectionStart = studyInput.selectionEnd = studyInput.value.length;
      ctx.notify(msg("workspace.btw.insertedIntoMain"));
      return;
    }
    const rawTitle = String(sideChat.name || sideChat.title || sideChat.id || "").trim();
    const label = plain
      ? (plain.length > 72 ? `${plain.slice(0, 71)}…` : plain)
      : (rawTitle.length > 72 ? `${rawTitle.slice(0, 71)}…` : rawTitle);
    addReference({
      kind: "btw",
      source_project_id: sideChat.id,
      turn: message.turn,
      message_index: messageIndex,
      excerpt,
      label,
    });
    const input = $("chat-input");
    if (input) {
      input.focus();
      input.selectionStart = input.selectionEnd = input.value.length;
    }
    ctx.notify(msg("workspace.btw.insertedIntoMain"));
  }

  function buildBtwReplyActions(detail, message, msgIdx) {
    const bar = el("div", undefined, "btw-reply-actions");
    const copyBtn = el("button", undefined, "btw-icon-btn");
    copyBtn.type = "button";
    copyBtn.dataset.btwAction = "copy";
    copyBtn.append(svgIcon("copy", "ref-svg-icon", 14));
    SimjectureI18n.attribute(copyBtn, "aria-label", () => t("workspace.btw.copyReply"));
    SimjectureI18n.attribute(copyBtn, "data-tooltip", () => t("workspace.btw.copyReply"));
    copyBtn.onclick = async () => {
      try {
        await navigator.clipboard?.writeText?.(String(message.content || ""));
        copyBtn.replaceChildren(svgIcon("check", "ref-svg-icon", 14));
        ctx.notify(msg("workspace.btw.copiedReply"));
        setTimeout(() => copyBtn.replaceChildren(svgIcon("copy", "ref-svg-icon", 14)), 1400);
      } catch {
        ctx.notify(msg("workspace.btw.copiedReply"));
      }
    };
    bar.append(copyBtn);

    if (!ctx?.readonly?.()) {
      const insertBtn = el("button", undefined, "btw-icon-btn");
      insertBtn.classList.add("is-insert");
      insertBtn.type = "button";
      insertBtn.dataset.btwAction = "insert";
      insertBtn.append(svgIcon("btw", "ref-svg-icon", 14));
      SimjectureI18n.attribute(insertBtn, "aria-label", () => t("workspace.btw.insertIntoMain"));
      SimjectureI18n.attribute(insertBtn, "data-tooltip", () => t("workspace.btw.insertIntoMain"));
      insertBtn.onclick = () => insertReplyIntoMain(detail, message, msgIdx);
      bar.append(insertBtn);
    }

    bar.append(el("span", SimjectureI18n.live(() => formatRelativeTime(message.created_at || detail.updated_at)), "btw-time"));
    return bar;
  }

  function buildBtwTabStrip(detail, activeSummary) {
    const strip = el("div", undefined, "btw-tabstrip");
    const tabsEl = el("div", undefined, "btw-tabs");
    tabsEl.setAttribute("role", "tablist");
    SimjectureI18n.attribute(tabsEl, "aria-label", () => t("workspace.btw.switchSideChat"));
    tabsEl.addEventListener("wheel", (e) => {
      if (e.deltaY && tabsEl.scrollWidth > tabsEl.clientWidth) {
        e.preventDefault();
        tabsEl.scrollLeft += e.deltaY;
      }
    }, { passive: false });

    const tabs = btwState.list.slice();
    if (btwState.activeId && !tabs.some((s) => (s.project_id || s.id) === btwState.activeId)) {
      tabs.unshift({
        project_id: btwState.activeId,
        id: btwState.activeId,
        title: detail?.name || t("workspace.btw.tab"),
        running: Boolean(detail?.running),
        archived: Boolean(detail?.archived),
      });
    }

    for (const item of tabs) {
      const sid = item.project_id || item.id;
      const isActive = sid === btwState.activeId;
      const isRunning = isActive ? Boolean(detail?.running ?? item.running) : Boolean(item.running);
      const tabTitle = (isActive && detail?.name) ? detail.name : (item.title || t("workspace.btw.tab"));

      const tab = el("div", undefined, "btw-tab");
      tab.dataset.btwId = sid;
      if (isActive) tab.classList.add("is-active");
      if (isRunning) tab.classList.add("is-running");

      const btn = el("button", undefined, "btw-tab-btn");
      btn.type = "button";
      btn.setAttribute("role", "tab");
      btn.setAttribute("aria-selected", String(isActive));
      btn.title = tabTitle;
      if (isRunning) btn.append(el("span", undefined, "btw-tab-dot"));
      btn.append(el("span", tabTitle, "btw-tab-label"));
      btn.onclick = () => {
        if (sid === btwState.activeId) return;
        btwState.activeId = sid;
        btwState.forkOpen = false;
        btwState.sendNote = "";
        btwState.lastSig = "";
        loadSideChatDetail(sid);
      };
      tab.append(btn);

      if (!ctx?.readonly?.() && !item.archived) {
        const closeBtn = el("button", "×", "btw-tab-close");
        closeBtn.type = "button";
        closeBtn.dataset.btwAction = "close";
        SimjectureI18n.attribute(closeBtn, "title", () => t("workspace.btw.closeSideChat"));
        SimjectureI18n.attribute(closeBtn, "aria-label", () => t("workspace.btw.closeSideChat"));
        closeBtn.onclick = (e) => {
          e.stopPropagation();
          closeSideChat(sid);
        };
        tab.append(closeBtn);
      }
      tabsEl.append(tab);
    }

    strip.append(tabsEl);
    if (!ctx?.readonly?.()) {
      const addBtn = el("button", "＋", "btw-tab-add");
      addBtn.type = "button";
      addBtn.dataset.btwAction = "new";
      SimjectureI18n.attribute(addBtn, "title", () => t("workspace.btw.newSideChat"));
      SimjectureI18n.attribute(addBtn, "aria-label", () => t("workspace.btw.newSideChat"));
      addBtn.onclick = () => {
        const studyCampaign = detail?.study_campaign || activeSummary?.study_campaign || null;
        launchBtw("", studyCampaign ? { campaign: studyCampaign } : {});
      };
      strip.append(addBtn);
    }
    return { strip, tabsEl };
  }

  function buildBtwSubbar(detail, activeSummary) {
    const bar = el("div", undefined, "btw-subbar");
    const forkCount = Number(detail?.forked_message_count ?? detail?.forked_history_count ?? activeSummary?.forked_message_count ?? 0);
    const hasStudy = Boolean(detail?.forked_study_attached ?? activeSummary?.forked_study_attached);
    const badgeKey = hasStudy
      ? (forkCount === 0 ? "workspace.btw.forkedBadgeStudy" : "workspace.btw.forkedBadgeWithStudy")
      : (forkCount === 0 ? "workspace.btw.forkedBadgeEmpty" : forkCount === 1 ? "workspace.btw.forkedBadgeOne" : "workspace.btw.forkedBadge");
    const forkBtn = el("button", undefined, "btw-fork-badge");
    forkBtn.type = "button";
    forkBtn.setAttribute("aria-expanded", String(btwState.forkOpen));
    forkBtn.append(svgIcon("branch"), el("span", msg(badgeKey, { count: forkCount })));
    forkBtn.onclick = () => {
      btwState.forkOpen = !btwState.forkOpen;
      btwState.lastSig = "";
      renderSideChatPanel(true);
    };
    bar.append(forkBtn);
    return bar;
  }

  function buildBtwForkPreview(detail) {
    const box = el("div", undefined, "btw-fork-preview");
    box.hidden = !btwState.forkOpen;
    if (!btwState.forkOpen) return box;
    box.append(el("div", msg("workspace.btw.forkedTitle"), "btw-fork-preview-title"));
    const items = Array.isArray(detail?.forked_history_preview) ? detail.forked_history_preview : [];
    if (!items.length) {
      box.append(el("div", msg("workspace.btw.forkedEmpty")));
      return box;
    }
    for (const item of items) {
      const row = el("div", undefined, "btw-fork-item");
      const roleLabel = item.role === "user" ? t("ui.you") : item.role === "study" ? t("workspace.btw.roleStudy") : "Simjecture";
      row.append(
        el("span", `${roleLabel}:`, "btw-fork-role"),
        el("span", String(item.text || "").replace(/\s+/g, " ").trim(), "btw-fork-text"),
      );
      box.append(row);
    }
    return box;
  }

  function buildBtwComposer(detail, savedDraft) {
    const form = el("form", undefined, "btw-composer");
    const area = el("textarea");
    area.id = "btw-input";
    area.rows = 1;
    area.value = savedDraft || "";
    const hasMsgs = Array.isArray(detail?.messages) && detail.messages.length > 0;
    SimjectureI18n.attribute(area, "placeholder", () => t(hasMsgs ? "workspace.btw.placeholder" : "workspace.btw.placeholderFirst"));
    SimjectureI18n.attribute(area, "aria-label", () => t("workspace.btw.placeholder"));
    const resize = () => {
      area.style.height = "auto";
      area.style.height = `${Math.min(110, Math.max(22, area.scrollHeight))}px`;
    };
    area.addEventListener("input", resize);

    const submitFollowUp = async () => {
      const text = area.value.trim();
      if (!text || ctx?.readonly?.() || btwState.busy) return;
      if (!btwState.activeId) {
        area.value = "";
        resize();
        await launchBtw(text);
        return;
      }
      if (detail?.running) return;
      const targetId = btwState.activeId;
      area.value = "";
      resize();
      btwState.sendNote = "";
      try {
        await ctx.api("message", { project: targetId, message: text });
      } catch (err) {
        ctx.notify(err.message, true);
      }
      await loadSideChatDetail(targetId);
    };

    area.addEventListener("keydown", (e) => {
      if (e.key === "Enter" && !e.shiftKey && !e.isComposing && e.keyCode !== 229) {
        e.preventDefault();
        submitFollowUp();
      }
    });
    form.onsubmit = (e) => {
      e.preventDefault();
      submitFollowUp();
    };
    form.append(area);

    if (detail?.running && !ctx?.readonly?.()) {
      const stopBtn = el("button", msg("workspace.btw.stop"), "secondary");
      stopBtn.classList.add("btw-stop-btn");
      stopBtn.type = "button";
      stopBtn.onclick = async () => {
        stopBtn.disabled = true;
        try {
          await ctx.api("stop", { project: btwState.activeId });
          await loadSideChatDetail(btwState.activeId);
        } catch (err) {
          ctx.notify(err.message, true);
        }
      };
      form.append(stopBtn);
    } else {
      const sendBtn = el("button", "↑", "btw-send-btn");
      sendBtn.id = "btw-send-btn";
      sendBtn.type = "submit";
      sendBtn.disabled = Boolean(ctx?.readonly?.() || detail?.running);
      SimjectureI18n.attribute(sendBtn, "title", () => t("workspace.btw.send"));
      SimjectureI18n.attribute(sendBtn, "aria-label", () => t("workspace.btw.send"));
      form.append(sendBtn);
    }
    return { form, area, resize };
  }

  function renderSideChatPanel(force = false) {
    const host = $("side-chat-host");
    if (!host) return;
    const detail = btwState.detail;
    const activeSummary = btwState.list.find((s) => (s.project_id || s.id) === btwState.activeId) || null;
    const sig = JSON.stringify([
      btwState.activeId,
      btwState.list.map((s) => [s.project_id || s.id, s.title, Boolean(s.running)]),
      btwState.forkOpen,
      btwState.sendNote,
      detail?.running,
      detail?.messages,
      detail?.files,
      Boolean(detail?.forked_study_attached ?? activeSummary?.forked_study_attached),
      detail?.forked_history_preview?.length || 0,
      Boolean(ctx?.readonly?.()),
    ]);
    if (!force && sig === btwState.lastSig) return;
    btwState.lastSig = sig;

    const prevInput = $("btw-input");
    const savedDraft = prevInput ? prevInput.value : "";
    const hadFocus = document.activeElement === prevInput;
    const prevTabs = host.querySelector(".btw-tabs");
    const oldTabsScroll = prevTabs ? prevTabs.scrollLeft : 0;
    const activeChanged = btwState.lastRenderedActiveId !== btwState.activeId;
    btwState.lastRenderedActiveId = btwState.activeId;
    const prevScroll = host.querySelector(".btw-messages");
    const nearEnd = !prevScroll || (prevScroll.scrollHeight - prevScroll.scrollTop - prevScroll.clientHeight < 80);
    const oldScrollTop = prevScroll ? prevScroll.scrollTop : 0;

    host.replaceChildren();
    if (!btwState.activeId && !btwState.list.length) return;

    const { strip, tabsEl } = buildBtwTabStrip(detail, activeSummary);
    host.append(strip);
    host.append(buildBtwSubbar(detail, activeSummary));
    host.append(buildBtwForkPreview(detail));

    const stream = el("div", undefined, "btw-messages");
    const messages = Array.isArray(detail?.messages) ? detail.messages : [];
    if (!messages.length) {
      const count = Number(detail?.forked_message_count ?? detail?.forked_history_count ?? activeSummary?.forked_message_count ?? 0);
      stream.append(el("div", msg("workspace.btw.emptyIntro", { count }), "btw-empty"));
    } else {
      messages.forEach((m, idx) => {
        const box = el("article", undefined, "btw-msg");
        box.dataset.msgIndex = String(idx);
        if (m.turn !== undefined && m.turn !== null) box.dataset.msgTurn = String(m.turn);
        if (m.role === "user") {
          box.classList.add("is-user");
          box.textContent = String(m.content || "");
        } else {
          box.classList.add("is-assistant");
          const body = el("div", undefined, "btw-msg-body");
          if (m.running && !m.content) {
            if (m.preview) {
              body.textContent = m.preview;
            } else {
              const wait = el("span", undefined, "btw-thinking");
              wait.append(el("span", undefined, "btw-thinking-dot"), el("span", msg("workspace.btw.thinking")));
              body.append(wait);
            }
          } else if (window.WorkspaceRich?.render) {
            window.WorkspaceRich.render(body, String(m.content || ""), detail);
          } else {
            body.textContent = String(m.content || "");
          }
          box.append(body);
          if (!m.running && m.content) {
            box.append(buildBtwReplyActions(detail, m, idx));
          }
        }
        stream.append(box);
      });
    }
    if (btwState.sendNote) {
      stream.append(el("p", btwState.sendNote, "btw-note"));
    }
    host.append(stream);

    const files = (Array.isArray(detail?.files) ? detail.files : []).filter(
      (f) => !f.root || f.root === "conversation",
    );
    if (files.length && !ctx?.readonly?.()) {
      const artRow = el("div", undefined, "btw-artifacts");
      artRow.append(el("span", msg("workspace.btw.artifactsHeading"), "btw-artifacts-label"));
      for (const f of files) {
        const chip = el("div", undefined, "msg-ref-chip");
        chip.append(svgIcon("artifact"), el("span", f.name));
        chip.append(buildPromoteButton({
          project_id: ctx?.project?.()?.id,
          source_project_id: detail.id,
          source_path: f.name,
          source_root: "conversation",
          expected_sha256: f.sha256 || null,
        }));
        artRow.append(chip);
      }
      host.append(artRow);
    }

    const { form, area, resize } = buildBtwComposer(detail, savedDraft);
    host.append(form);
    resize();
    tabsEl.scrollLeft = oldTabsScroll;
    if (activeChanged) {
      tabsEl.querySelector(".btw-tab.is-active")?.scrollIntoView?.({ inline: "nearest", block: "nearest" });
    }
    stream.scrollTop = nearEnd ? stream.scrollHeight : oldScrollTop;
    if (hadFocus) {
      area.focus();
      area.selectionStart = area.selectionEnd = area.value.length;
    }
  }

  function syncSideChats(project) {
    if (!project) return;
    const incoming = Array.isArray(project.side_chats) ? project.side_chats : [];
    const switched = project.id !== btwState.parentId;
    if (switched) {
      stopBtwPolling();
      btwState.parentId = project.id;
      btwState.list = incoming;
      btwState.activeId = incoming[0] ? (incoming[0].project_id || incoming[0].id) : null;
      btwState.detail = null;
      btwState.forkOpen = false;
      btwState.sendNote = "";
      btwState.lastSig = "";
      btwState.lastRenderedActiveId = null;
    } else if (!btwState.busy) {
      btwState.list = incoming;
      if (!btwState.activeId && incoming.length) {
        btwState.activeId = incoming[0].project_id || incoming[0].id;
      } else if (btwState.activeId && !incoming.some((s) => (s.project_id || s.id) === btwState.activeId) && !btwState.detail?.archived) {
        btwState.activeId = incoming[0] ? (incoming[0].project_id || incoming[0].id) : null;
        if (!btwState.activeId) {
          btwState.detail = null;
          stopBtwPolling();
        }
      }
    }
    updateSideChatTabBadge();
    const group = $("inspector-tabs");
    const isSideTab = group && (group.getAttribute("active") === "side-chat" || group.active === "side-chat");
    if (btwState.activeId && isSideTab && (!btwState.detail || btwState.detail.id !== btwState.activeId)) {
      loadSideChatDetail(btwState.activeId, { silent: true });
    } else if (switched) {
      renderSideChatPanel(true);
    } else if (isSideTab) {
      renderSideChatPanel(false);
    }
  }

  function tryHandleSlashText(rawText, opts = {}) {
    const raw = String(rawText || "").trim();
    const match = raw.match(/^\/btw(?:\s+([\s\S]*))?$/i);
    if (!match) return false;
    closeAutocomplete();
    launchBtw(match[1] || "", opts);
    return true;
  }

  function tryHandleSlashCommand() {
    const input = $("chat-input");
    if (!input) return false;
    if (!tryHandleSlashText(input.value)) return false;
    input.value = "";
    globalThis.WorkspaceComposer?.update?.("chat-input");
    return true;
  }

  function bindSlashBtw(inputEl, formEl, opts = {}) {
    if (!inputEl) return;
    boundSlashMeta.set(inputEl, {
      form: formEl || inputEl.closest?.("form") || null,
      getCampaign: typeof opts?.getCampaign === "function" ? opts.getCampaign : null,
    });
    if (boundSlashInputs.has(inputEl)) return;
    boundSlashInputs.add(inputEl);
    const checkSlash = () => {
      if (inputEl.disabled) {
        if (acState.open && acState.mode === "slash" && acState.anchorInput === inputEl) {
          closeAutocomplete();
        }
        return;
      }
      const pos = inputEl.selectionStart ?? inputEl.value.length;
      const before = inputEl.value.slice(0, pos);
      const slashMatch = pos === inputEl.value.length ? before.match(/^\/([a-zA-Z]*)$/) : null;
      if (slashMatch) {
        const meta = boundSlashMeta.get(inputEl) || {};
        openSlashAutocomplete(slashMatch[1], {
          input: inputEl,
          form: meta.form || inputEl.closest?.("form") || null,
          getCampaign: meta.getCampaign || null,
        });
      } else if (acState.open && acState.mode === "slash" && acState.anchorInput === inputEl) {
        closeAutocomplete();
      }
    };
    inputEl.addEventListener("input", checkSlash);
    inputEl.addEventListener("click", checkSlash);
    inputEl.addEventListener("keydown", (e) => {
      if (!acState.open || acState.anchorInput !== inputEl) return;
      if (e.key === "ArrowDown") {
        e.preventDefault();
        setActiveIndex(acState.activeIndex + 1);
      } else if (e.key === "ArrowUp") {
        e.preventDefault();
        setActiveIndex(acState.activeIndex - 1);
      } else if (e.key === "Enter" || e.key === "Tab") {
        if (e.isComposing || e.keyCode === 229) return;
        if (e.key === "Enter" && acState.mode === "slash" && inputEl.value.trim().toLowerCase() === SLASH_CMD_BTW) {
          e.preventDefault();
          e.stopImmediatePropagation();
          const meta = boundSlashMeta.get(inputEl) || {};
          const campaign = meta.getCampaign?.() || acState.getCampaign?.() || null;
          inputEl.value = "";
          inputEl.dispatchEvent(new Event("input", { bubbles: true }));
          tryHandleSlashText(SLASH_CMD_BTW, campaign ? { campaign } : {});
          return;
        }
        if (acState.items.length) {
          e.preventDefault();
          e.stopImmediatePropagation();
          selectAutocompleteIndex(acState.activeIndex);
        }
      } else if (e.key === "Escape") {
        e.preventDefault();
        e.stopPropagation();
        closeAutocomplete();
      }
    }, true);
  }

  function render(project) {
    if (!project) return;
    renderHeader(project);
    renderComposerChips(project.id);
    syncSideChats(project);
  }

  function init(options) {
    ctx = options;
    const input = $("chat-input");
    const trigger = $("composer-ref-trigger");
    const checkTrigger = () => {
      if (!input) return;
      const pos = input.selectionStart ?? input.value.length;
      const before = input.value.slice(0, pos);
      const slashMatch = pos === input.value.length ? before.match(/^\/([a-zA-Z]*)$/) : null;
      if (slashMatch) {
        openSlashAutocomplete(slashMatch[1]);
        return;
      }
      const match = before.match(/(^|\s)@([^\s@]*)$/);
      if (match) {
        const atIndex = pos - match[2].length - 1;
        openAutocomplete({ fromTyping: true, query: match[2], triggerStart: atIndex, triggerEnd: pos });
      } else if (acState.open && acState.fromTyping && (!acState.anchorInput || acState.anchorInput === input)) {
        closeAutocomplete();
      }
    };
    if (input) {
      input.addEventListener("input", checkTrigger);
      input.addEventListener("click", checkTrigger);
      input.addEventListener("keydown", (e) => {
        if (!acState.open || (acState.anchorInput && acState.anchorInput !== input)) return;
        if (e.key === "ArrowDown") { e.preventDefault(); setActiveIndex(acState.activeIndex + 1); }
        else if (e.key === "ArrowUp") { e.preventDefault(); setActiveIndex(acState.activeIndex - 1); }
        else if (e.key === "Enter" || e.key === "Tab") {
          if (e.key === "Enter" && acState.mode === "slash" && input.value.trim().toLowerCase() === SLASH_CMD_BTW) {
            e.preventDefault();
            e.stopImmediatePropagation();
            tryHandleSlashCommand();
            return;
          }
          if (acState.items.length) {
            e.preventDefault();
            e.stopImmediatePropagation();
            selectAutocompleteIndex(acState.activeIndex);
          }
        } else if (e.key === "Escape") {
          e.preventDefault();
          e.stopPropagation();
          closeAutocomplete();
        }
      }, true);
    }
    if (trigger) {
      trigger.onclick = () => {
        if (acState.open && !acState.fromTyping) closeAutocomplete();
        else {
          openAutocomplete({ fromTyping: false, query: "" });
          input?.focus();
        }
      };
    }
    $("inspector-tabs")?.addEventListener("wa-tab-show", (e) => {
      if (e.detail?.name === "side-chat" && btwState.activeId) {
        loadSideChatDetail(btwState.activeId, { silent: true });
      }
    });
    document.addEventListener("mousedown", (e) => {
      if (!acState.open || !acEl) return;
      if (
        acEl.contains(e.target) ||
        trigger?.contains(e.target) ||
        e.target === input ||
        e.target === acState.anchorInput
      ) return;
      closeAutocomplete();
    });
    window.addEventListener("resize", () => { if (acState.open) positionAutocomplete(); });
  }

  return {
    init,
    render,
    references,
    clear,
    renderMessageRefs,
    tryHandleSlashCommand,
    tryHandleSlashText,
    launchBtw,
    bindSlashBtw,
  };
})();
