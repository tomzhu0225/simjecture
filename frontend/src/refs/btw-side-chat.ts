import { copyToClipboard } from "../shared/clipboard.ts";
import { $, el } from "../shared/dom.ts";
import { icon } from "../shared/icons.ts";
import { scrollIntoViewSafe } from "../shared/motion.ts";
import { formatRelativeTime, refIcon, shouldIgnoreImeKey, stripMarkdown } from "./types.ts";
import type {
  BtwCloseResponse,
  BtwCreateResponse,
  BtwFileEntry,
  BtwHighlightTarget,
  BtwLaunchOptions,
  BtwMessage,
  BtwSummary,
  PromoteRefOptions,
  RefItem,
  RefsContext,
  RefsProjectRecord,
} from "./types.ts";

interface BtwState {
  parentId: string | null;
  list: BtwSummary[];
  activeId: string | null;
  detail: RefsProjectRecord | null;
  forkOpen: boolean;
  sendNote: string;
  pollTimer: ReturnType<typeof setTimeout> | null;
  pollErrors: number;
  loadingSeq: number;
  loadingId: string | null;
  fetchController: AbortController | null;
  lastRenderedActiveId: string | null;
  busy: boolean;
  pendingHighlight: BtwHighlightTarget | null;
}

interface BtwSkeleton {
  strip: HTMLDivElement;
  tabsEl: HTMLDivElement;
  addBtn: HTMLButtonElement | null;
  subbar: HTMLDivElement;
  forkBtn: HTMLButtonElement;
  forkLabel: HTMLSpanElement;
  forkPreview: HTMLDivElement;
  stream: HTMLDivElement;
  artifacts: HTMLDetailsElement;
  artifactCount: HTMLSpanElement;
  artifactPreview: HTMLSpanElement;
  artifactList: HTMLDivElement;
  access: HTMLDivElement;
  banner: HTMLDivElement;
  composer: HTMLFormElement;
  input: HTMLTextAreaElement;
  sendBtn: HTMLButtonElement;
  stopBtn: HTMLButtonElement;
  resize: () => void;
  msgSigs: Map<number, string>;
  lastNote: string;
  lastHasMsgs: boolean | null;
  lastArtifactsSig: string;
  lastForkSig: string;
  lastTabsSig: string;
}

export interface BtwSideChatDeps {
  getCtx: () => RefsContext | null;
  onAddReference: (item: RefItem) => void;
  onBuildPromoteButton: (opts: PromoteRefOptions) => HTMLButtonElement;
  onCloseAutocomplete: () => void;
}

export interface BtwSideChatController {
  syncSideChats(project: RefsProjectRecord | null | undefined): void;
  openSideChatById(sideChatId: string, target?: BtwHighlightTarget | null): Promise<void>;
  launchBtw(promptText?: string, opts?: { campaign?: string | null }): Promise<void>;
  tryHandleSlashText(rawText: string, opts?: BtwLaunchOptions): boolean;
  tryHandleSlashCommand(): boolean;
  onInspectorTabChange(tabName: string): void;
  onVisibilityChange(): void;
  stopPolling(): void;
}

export function createBtwSideChatController(deps: BtwSideChatDeps): BtwSideChatController {
  const btwState: BtwState = {
    parentId: null,
    list: [],
    activeId: null,
    detail: null,
    forkOpen: false,
    sendNote: "",
    pollTimer: null,
    pollErrors: 0,
    loadingSeq: 0,
    loadingId: null,
    fetchController: null,
    lastRenderedActiveId: null,
    busy: false,
    pendingHighlight: null,
  };
  const closingIds = new Set<string>();
  const drafts = new Map<string, string>();
  let skeleton: BtwSkeleton | null = null;
  let highlightTimer: ReturnType<typeof setTimeout> | null = null;

  const t = (key: string, params?: Record<string, string | number>) => SimjectureI18n.t(key, params);
  const msg = (key: string, params?: Record<string, string | number>) =>
    SimjectureI18n.message(key, params);
  const isDisabled = (): boolean => {
    const ctx = deps.getCtx();
    return Boolean(!ctx || ctx.readonly?.() || ctx.hosted);
  };

  function isSideChatTabVisible(): boolean {
    if (typeof document !== "undefined" && document.hidden) return false;
    const group = $<HTMLElement & { active?: string }>("inspector-tabs");
    if (!group) return false;
    const active = group.getAttribute("active") || group.active;
    if (active !== "side-chat") return false;
    if (document.documentElement.getAttribute("data-right-collapsed") === "true") return false;
    return true;
  }

  function stopPolling(): void {
    if (btwState.pollTimer !== null) {
      clearTimeout(btwState.pollTimer);
      btwState.pollTimer = null;
    }
  }

  function schedulePoll(sideChatId: string): void {
    stopPolling();
    if (!btwState.detail?.running || btwState.activeId !== sideChatId) return;
    if (!isSideChatTabVisible()) return;
    const delay =
      btwState.pollErrors > 0
        ? Math.min(10000, 1200 * 2 ** Math.min(btwState.pollErrors, 4))
        : 1200;
    btwState.pollTimer = setTimeout(() => {
      btwState.pollTimer = null;
      if (btwState.activeId === sideChatId && isSideChatTabVisible()) {
        void loadSideChatDetail(sideChatId, { silent: true });
      }
    }, delay);
  }

  function activateSideChatTab(): void {
    window.WorkspacePanels?.set?.("right", false);
    const tab = $<HTMLElement & { disabled?: boolean }>("side-chat-tab");
    if (tab) {
      tab.disabled = false;
      tab.hidden = false;
    }
    const group = $<HTMLElement & { active?: string }>("inspector-tabs");
    if (group) {
      group.setAttribute("active", "side-chat");
      group.active = "side-chat";
    }
    tab?.scrollIntoView?.({ inline: "nearest", block: "nearest" });
  }

  function updateSideChatTabBadge(): void {
    const tab = $<HTMLElement & { disabled?: boolean }>("side-chat-tab");
    const badge = $("side-chat-count");
    const count = btwState.list.length;
    const show = !deps.getCtx()?.hosted && (count > 0 || Boolean(btwState.activeId));
    if (tab) {
      tab.disabled = !show;
      tab.hidden = !show;
    }
    if (badge) {
      badge.dataset.count = String(count);
      SimjectureI18n.content(badge, String(count));
    }
    const group = $<HTMLElement & { active?: string }>("inspector-tabs");
    if (
      !show &&
      group &&
      (group.getAttribute("active") === "side-chat" || group.active === "side-chat")
    ) {
      const fallback =
        $("research-inspector")?.dataset?.inspectorMode === "study" ? "study" : "files";
      group.setAttribute("active", fallback);
      group.active = fallback;
    }
  }

  function highlightBtwMessage(target: BtwHighlightTarget | null): void {
    const host = $("side-chat-host");
    if (!host || !target) return;
    let node: HTMLElement | null = null;
    if (target.messageIndex !== undefined && target.messageIndex !== null) {
      node = host.querySelector<HTMLElement>(
        `.btw-msg[data-msg-index="${CSS.escape(String(target.messageIndex))}"]`,
      );
    }
    if (!node && target.turn !== undefined && target.turn !== null && target.turn !== "") {
      node =
        host.querySelector<HTMLElement>(
          `.btw-msg.is-assistant[data-msg-turn="${CSS.escape(String(target.turn))}"]`,
        ) ||
        host.querySelector<HTMLElement>(
          `.btw-msg[data-msg-turn="${CSS.escape(String(target.turn))}"]`,
        );
    }
    if (!node) return;
    for (const prev of host.querySelectorAll(".btw-msg.is-highlighted")) {
      prev.classList.remove("is-highlighted");
    }
    scrollIntoViewSafe(node, { behavior: "smooth", block: "center" });
    node.classList.add("is-highlighted");
    if (highlightTimer !== null) clearTimeout(highlightTimer);
    const highlighted = node;
    highlightTimer = setTimeout(() => {
      highlighted.classList.remove("is-highlighted");
      highlightTimer = null;
    }, 2200);
  }

  async function loadSideChatDetail(
    sideChatId: string | null,
    { silent = false }: { silent?: boolean } = {},
  ): Promise<RefsProjectRecord | null> {
    const ctx = deps.getCtx();
    if (!ctx || ctx.hosted) return null;
    if (!sideChatId) {
      btwState.detail = null;
      stopPolling();
      renderSideChatPanel();
      return null;
    }
    if (sideChatId !== btwState.activeId) return null;
    if (btwState.detail?.id !== sideChatId) {
      btwState.detail = null;
      renderSideChatPanel();
    }
    if (btwState.fetchController) btwState.fetchController.abort();
    const controller = new AbortController();
    btwState.fetchController = controller;
    btwState.loadingId = sideChatId;
    const seq = ++btwState.loadingSeq;
    try {
      const data = await ctx.api<RefsProjectRecord>(
        `project?id=${encodeURIComponent(sideChatId)}`,
        undefined,
        { signal: controller.signal },
      );
      if (
        seq !== btwState.loadingSeq ||
        btwState.activeId !== sideChatId ||
        controller.signal.aborted
      ) {
        return null;
      }
      btwState.pollErrors = 0;
      btwState.detail = data;
      renderSideChatPanel();
      if (btwState.pendingHighlight) {
        const target = btwState.pendingHighlight;
        btwState.pendingHighlight = null;
        highlightBtwMessage(target);
      }
      stopPolling();
      if (data.running) schedulePoll(sideChatId);
      return data;
    } catch (err) {
      if (controller.signal.aborted || seq !== btwState.loadingSeq) return null;
      if (!silent) {
        ctx.notify(err instanceof Error ? err.message : String(err), true);
      } else if (btwState.detail?.running && btwState.activeId === sideChatId) {
        btwState.pollErrors += 1;
        schedulePoll(sideChatId);
      }
      return null;
    } finally {
      if (btwState.fetchController === controller) {
        btwState.fetchController = null;
        btwState.loadingId = null;
      }
    }
  }

  async function openSideChatById(
    sideChatId: string,
    target: BtwHighlightTarget | null = null,
  ): Promise<void> {
    if (!sideChatId || deps.getCtx()?.hosted) return;
    const changed = btwState.activeId !== sideChatId;
    btwState.activeId = sideChatId;
    btwState.pendingHighlight = target || null;
    if (changed) {
      btwState.forkOpen = false;
      btwState.pollErrors = 0;
    }
    updateSideChatTabBadge();
    activateSideChatTab();
    await loadSideChatDetail(sideChatId);
  }

  async function launchBtw(
    promptText = "",
    opts: BtwLaunchOptions = {},
  ): Promise<void> {
    const ctx = deps.getCtx();
    const parent = ctx?.project?.();
    if (!ctx || !parent || isDisabled() || btwState.busy) return;
    btwState.busy = true;
    try {
      const cleanPrompt = String(promptText || "").trim();
      const payload: Record<string, unknown> = {
        parent_project_id: parent.id,
        prompt: cleanPrompt,
        auto_send: Boolean(cleanPrompt),
      };
      if (opts?.campaign) payload.campaign = String(opts.campaign);
      const res = await ctx.api<BtwCreateResponse>("btw/create", payload);
      if (ctx.project()?.id !== parent.id) return;
      const created: BtwSummary = res.side_chat || {
        project_id: res.project_id,
        id: res.project_id,
        title: cleanPrompt || t("workspace.btw.tab"),
      };
      const sid = created.project_id || created.id || res.project_id || null;
      if (!sid) return;
      opts.onCreated?.();
      btwState.parentId = parent.id;
      btwState.list = [created, ...btwState.list.filter((s) => (s.project_id || s.id) !== sid)];
      btwState.activeId = sid;
      btwState.forkOpen = false;
      btwState.sendNote = res.send_note || "";
      btwState.pollErrors = 0;
      updateSideChatTabBadge();
      activateSideChatTab();
      await loadSideChatDetail(sid);
      setTimeout(() => $<HTMLTextAreaElement>("btw-input")?.focus(), 40);
    } catch (err) {
      ctx.notify(err instanceof Error ? err.message : String(err), true);
    } finally {
      btwState.busy = false;
      renderSideChatPanel();
    }
  }

  async function closeSideChat(
    sideChatId: string,
    closeBtn?: HTMLButtonElement | null,
  ): Promise<void> {
    const ctx = deps.getCtx();
    const parent = ctx?.project?.();
    if (!ctx || !parent || !sideChatId || isDisabled() || closingIds.has(sideChatId)) return;
    closingIds.add(sideChatId);
    if (closeBtn) closeBtn.disabled = true;
    const closedIdx = btwState.list.findIndex((s) => (s.project_id || s.id) === sideChatId);
    const closedActive = btwState.activeId === sideChatId;
    try {
      const res = await ctx.api<BtwCloseResponse>("btw/close", {
        parent_project_id: parent.id,
        side_chat_id: sideChatId,
      });
      if (ctx.project()?.id !== parent.id) return;
      drafts.delete(sideChatId);
      btwState.list = Array.isArray(res.side_chats)
        ? res.side_chats
        : btwState.list.filter((s) => (s.project_id || s.id) !== sideChatId);
      if (closedActive) {
        btwState.sendNote = "";
        btwState.forkOpen = false;
        const pickIdx = closedIdx >= 0 ? Math.min(closedIdx, btwState.list.length - 1) : 0;
        const next = btwState.list[pickIdx] || btwState.list[0] || null;
        btwState.activeId = next ? next.project_id || next.id || null : null;
        if (!btwState.activeId) {
          btwState.detail = null;
          stopPolling();
        }
      } else if (
        btwState.activeId &&
        !btwState.list.some((s) => (s.project_id || s.id) === btwState.activeId) &&
        !btwState.detail?.archived
      ) {
        const next = btwState.list[0] || null;
        btwState.activeId = next ? next.project_id || next.id || null : null;
        if (!btwState.activeId) {
          btwState.detail = null;
          stopPolling();
        }
      }
      updateSideChatTabBadge();
      if (closedActive && btwState.activeId) await loadSideChatDetail(btwState.activeId);
      else renderSideChatPanel();
      ctx.notify(msg("workspace.btw.closed"));
    } catch (err) {
      ctx.notify(err instanceof Error ? err.message : String(err), true);
      if (closeBtn) closeBtn.disabled = false;
    } finally {
      closingIds.delete(sideChatId);
    }
  }

  function insertReplyIntoMain(
    sideChat: RefsProjectRecord,
    message: BtwMessage,
    messageIndex: number,
  ): void {
    const ctx = deps.getCtx();
    if (!ctx || !sideChat || !message) return;
    const plain = stripMarkdown(message.content || "");
    const excerpt = plain.length > 360 ? `${plain.slice(0, 359)}\u2026` : plain;
    const studyPanel = $("autonomous-panel");
    const studyInput =
      studyPanel && !studyPanel.hidden
        ? studyPanel.querySelector<HTMLTextAreaElement>(".study-live-composer-input")
        : null;
    if (studyInput && !studyInput.disabled) {
      const snippet = excerpt || String(sideChat.name || sideChat.title || "").trim();
      if (snippet) {
        const quoted = `> ${snippet}`;
        const existing = studyInput.value;
        const sep = existing && !existing.endsWith("\n") ? "\n\n" : existing ? "\n" : "";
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
      ? plain.length > 72
        ? `${plain.slice(0, 71)}\u2026`
        : plain
      : rawTitle.length > 72
        ? `${rawTitle.slice(0, 71)}\u2026`
        : rawTitle;
    deps.onAddReference({
      kind: "btw",
      source_project_id: sideChat.id,
      turn: message.turn,
      message_index: messageIndex,
      excerpt,
      label,
    });
    const input = $<HTMLTextAreaElement>("chat-input");
    if (input) {
      input.focus();
      input.selectionStart = input.selectionEnd = input.value.length;
    }
    ctx.notify(msg("workspace.btw.insertedIntoMain"));
  }

  function buildBtwReplyActions(
    detail: RefsProjectRecord,
    message: BtwMessage,
    msgIdx: number,
  ): HTMLDivElement {
    const ctx = deps.getCtx();
    const bar = el("div", undefined, "btw-reply-actions");
    const copyBtn = el("button", undefined, "btw-icon-btn");
    copyBtn.type = "button";
    copyBtn.dataset.btwAction = "copy";
    copyBtn.append(refIcon("copy", "ref-svg-icon", 14));
    SimjectureI18n.attribute(copyBtn, "aria-label", () => t("workspace.btw.copyReply"));
    SimjectureI18n.attribute(copyBtn, "data-tooltip", () => t("workspace.btw.copyReply"));
    copyBtn.onclick = async () => {
      const outcome = await copyToClipboard(String(message.content || ""));
      if (outcome === "copied") {
        copyBtn.replaceChildren(refIcon("check", "ref-svg-icon", 14));
        ctx?.notify(msg("workspace.btw.copiedReply"));
        setTimeout(() => copyBtn.replaceChildren(refIcon("copy", "ref-svg-icon", 14)), 1400);
      } else {
        ctx?.notify(t("ui.request-failed", { p0: 0 }), true);
      }
    };
    bar.append(copyBtn);

    if (!isDisabled()) {
      const insertBtn = el("button", undefined, "btw-icon-btn");
      insertBtn.classList.add("is-insert");
      insertBtn.type = "button";
      insertBtn.dataset.btwAction = "insert";
      insertBtn.append(refIcon("btw", "ref-svg-icon", 14));
      SimjectureI18n.attribute(insertBtn, "aria-label", () => t("workspace.btw.insertIntoMain"));
      SimjectureI18n.attribute(insertBtn, "data-tooltip", () => t("workspace.btw.insertIntoMain"));
      insertBtn.onclick = () => insertReplyIntoMain(detail, message, msgIdx);
      bar.append(insertBtn);
    }

    const rawTime =
      message.last_activity_at ?? message.started_at ?? message.created_at ?? detail.updated_at;
    bar.append(
      el(
        "span",
        SimjectureI18n.live(() => formatRelativeTime(rawTime)),
        "btw-time",
      ),
    );
    return bar;
  }

  function buildMessageArticle(
    detail: RefsProjectRecord,
    m: BtwMessage,
    idx: number,
  ): HTMLElement {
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
          if (typeof window.WorkspaceRich?.renderStreaming === "function") {
            window.WorkspaceRich.renderStreaming(body, m.preview, detail);
          } else {
            body.textContent = m.preview;
          }
          body.classList.add("live-answer");
        } else {
          const wait = el("span", undefined, "btw-thinking");
          wait.append(
            el("span", undefined, "btw-thinking-dot"),
            el("span", msg("workspace.btw.thinking")),
          );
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
    return box;
  }

  function mountSkeleton(host: HTMLElement): BtwSkeleton {
    const strip = el("div", undefined, "btw-tabstrip");
    const tabsEl = el("div", undefined, "btw-tabs");
    tabsEl.setAttribute("role", "tablist");
    SimjectureI18n.attribute(tabsEl, "aria-label", () => t("workspace.btw.switchSideChat"));
    tabsEl.addEventListener(
      "wheel",
      (e) => {
        if (e.deltaY && tabsEl.scrollWidth > tabsEl.clientWidth) {
          e.preventDefault();
          tabsEl.scrollLeft += e.deltaY;
        }
      },
      { passive: false },
    );
    strip.append(tabsEl);

    let addBtn: HTMLButtonElement | null = null;
    if (!isDisabled()) {
      addBtn = el("button", undefined, "btw-tab-add");
      addBtn.type = "button";
      addBtn.dataset.btwAction = "new";
      addBtn.append(icon("plus", { size: 14 }));
      SimjectureI18n.attribute(addBtn, "title", () => t("workspace.btw.newSideChat"));
      SimjectureI18n.attribute(addBtn, "aria-label", () => t("workspace.btw.newSideChat"));
      addBtn.onclick = () => {
        const activeSummary =
          btwState.list.find((s) => (s.project_id || s.id) === btwState.activeId) || null;
        const studyCampaign =
          btwState.detail?.study_campaign || activeSummary?.study_campaign || null;
        void launchBtw("", studyCampaign ? { campaign: studyCampaign } : {});
      };
      strip.append(addBtn);
    }

    const subbar = el("div", undefined, "btw-subbar");
    const forkBtn = el("button", undefined, "btw-fork-badge");
    forkBtn.type = "button";
    const forkLabel = el("span");
    forkBtn.append(refIcon("branch", "ref-svg-icon", 12), forkLabel);
    forkBtn.onclick = () => {
      btwState.forkOpen = !btwState.forkOpen;
      renderSideChatPanel();
    };
    subbar.append(forkBtn);

    const forkPreview = el("div", undefined, "btw-fork-preview");
    forkPreview.hidden = true;
    const stream = el("div", undefined, "btw-messages");
    const artifacts = el("details", undefined, "btw-artifacts");
    artifacts.hidden = true;
    const artifactSummary = el("summary", undefined, "btw-artifacts-summary");
    const artifactCount = el("span", undefined, "btw-artifacts-count");
    const artifactPreview = el("span", undefined, "btw-artifacts-preview");
    artifactPreview.setAttribute("aria-hidden", "true");
    const artifactList = el("div", undefined, "btw-artifacts-list");
    artifactSummary.append(
      icon("chevron-right", { size: 12 }),
      el("span", msg("workspace.btw.artifactsHeading"), "btw-artifacts-label"),
      artifactCount,
      artifactPreview,
    );
    artifacts.append(artifactSummary, artifactList);

    const access = el("div");
    access.id = "btw-computer-use-access";
    const banner = el("div", undefined, "computer-use-banner");
    banner.id = "btw-computer-use-banner";
    banner.setAttribute("role", "region");
    banner.setAttribute("aria-live", "polite");
    banner.hidden = access.hidden = true;
    const composer = el("form", undefined, "btw-composer");
    const input = el("textarea");
    input.id = "btw-input";
    input.rows = 1;
    SimjectureI18n.attribute(input, "aria-label", () => t("workspace.btw.placeholder"));
    const resize = () => {
      input.style.height = "auto";
      input.style.height = `${Math.min(110, Math.max(22, input.scrollHeight))}px`;
    };
    input.addEventListener("input", () => {
      const id = btwState.lastRenderedActiveId;
      if (id && input.value) drafts.set(id, input.value);
      else if (id) drafts.delete(id);
      resize();
    });

    const submitFollowUp = async () => {
      const ctx = deps.getCtx();
      const text = input.value.trim();
      if (!ctx || !text || isDisabled() || btwState.busy) return;
      if (!btwState.activeId) {
        await launchBtw(text);
        return;
      }
      if (btwState.detail?.id !== btwState.activeId || btwState.detail.running) return;
      const targetId = btwState.activeId;
      btwState.busy = true;
      sendBtn.disabled = true;
      btwState.sendNote = "";
      drafts.delete(targetId);
      input.value = "";
      resize();
      try {
        await ctx.api("message", { project: targetId, message: text });
      } catch (err) {
        if (!drafts.has(targetId)) drafts.set(targetId, text);
        if (btwState.activeId === targetId && !input.value) {
          input.value = text;
          resize();
        }
        ctx.notify(err instanceof Error ? err.message : String(err), true);
      } finally {
        btwState.busy = false;
        renderSideChatPanel();
      }
      if (btwState.activeId === targetId) {
        await loadSideChatDetail(targetId);
      }
    };

    input.addEventListener("keydown", (e) => {
      if (e.key === "Enter" && !e.shiftKey && !shouldIgnoreImeKey(e)) {
        e.preventDefault();
        void submitFollowUp();
      }
    });
    composer.onsubmit = (e) => {
      e.preventDefault();
      void submitFollowUp();
    };

    const sendBtn = el("button", undefined, "btw-send-btn");
    sendBtn.id = "btw-send-btn";
    sendBtn.type = "submit";
    sendBtn.append(icon("arrow-up", { size: 14 }));
    SimjectureI18n.attribute(sendBtn, "title", () => t("workspace.btw.send"));
    SimjectureI18n.attribute(sendBtn, "aria-label", () => t("workspace.btw.send"));

    const stopBtn = el("button", msg("workspace.btw.stop"), "secondary btw-stop-btn");
    stopBtn.type = "button";
    stopBtn.hidden = true;
    stopBtn.onclick = async () => {
      const ctx = deps.getCtx();
      const targetId = btwState.activeId;
      if (!ctx || !targetId) return;
      stopBtn.disabled = true;
      try {
        await ctx.api("stop", { project: targetId });
        if (btwState.activeId === targetId) await loadSideChatDetail(targetId);
      } catch (err) {
        ctx.notify(err instanceof Error ? err.message : String(err), true);
        stopBtn.disabled = false;
      } finally {
        if (btwState.detail?.running) stopBtn.disabled = false;
      }
    };

    composer.append(input, sendBtn, stopBtn);

    host.replaceChildren(strip, subbar, forkPreview, stream, artifacts, access, banner, composer);
    return {
      strip,
      tabsEl,
      addBtn,
      subbar,
      forkBtn,
      forkLabel,
      forkPreview,
      stream,
      artifacts,
      artifactCount,
      artifactPreview,
      artifactList,
      access,
      banner,
      composer,
      input,
      sendBtn,
      stopBtn,
      resize,
      msgSigs: new Map(),
      lastNote: "",
      lastHasMsgs: null,
      lastArtifactsSig: "",
      lastForkSig: "",
      lastTabsSig: "",
    };
  }

  function patchTabStrip(
    sk: BtwSkeleton,
    detail: RefsProjectRecord | null,
    activeChanged: boolean,
  ): void {
    const tabs: BtwSummary[] = btwState.list.slice();
    if (btwState.activeId && !tabs.some((s) => (s.project_id || s.id) === btwState.activeId)) {
      tabs.unshift({
        project_id: btwState.activeId,
        id: btwState.activeId,
        title: detail?.name || t("workspace.btw.tab"),
        running: Boolean(detail?.running),
        archived: Boolean(detail?.archived),
      });
    }
    const tabsSig = JSON.stringify([
      btwState.activeId,
      isDisabled(),
      tabs.map((item) => {
        const sid = item.project_id || item.id || "";
        const isActive = sid === btwState.activeId;
        return [
          sid,
          isActive && detail?.name ? detail.name : item.title || "",
          isActive ? Boolean(detail?.running ?? item.running) : Boolean(item.running),
          Boolean(item.archived),
        ];
      }),
    ]);
    if (tabsSig === sk.lastTabsSig) return;
    sk.lastTabsSig = tabsSig;

    const oldScroll = sk.tabsEl.scrollLeft;
    sk.tabsEl.replaceChildren();
    for (const item of tabs) {
      const sid = item.project_id || item.id || "";
      const isActive = sid === btwState.activeId;
      const isRunning = isActive ? Boolean(detail?.running ?? item.running) : Boolean(item.running);
      const tabTitle = isActive && detail?.name ? detail.name : item.title || t("workspace.btw.tab");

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
        btwState.pollErrors = 0;
        void loadSideChatDetail(sid);
      };
      tab.append(btn);

      if (!isDisabled() && !item.archived) {
        const closeBtn = el("button", undefined, "btw-tab-close");
        closeBtn.type = "button";
        closeBtn.dataset.btwAction = "close";
        closeBtn.append(icon("close", { size: 12 }));
        SimjectureI18n.attribute(closeBtn, "title", () => t("workspace.btw.closeSideChat"));
        SimjectureI18n.attribute(closeBtn, "aria-label", () => t("workspace.btw.closeSideChat"));
        closeBtn.onclick = (e) => {
          e.stopPropagation();
          void closeSideChat(sid, closeBtn);
        };
        tab.append(closeBtn);
      }
      sk.tabsEl.append(tab);
    }
    sk.tabsEl.scrollLeft = oldScroll;
    if (activeChanged) {
      sk.tabsEl
        .querySelector(".btw-tab.is-active")
        ?.scrollIntoView?.({ inline: "nearest", block: "nearest" });
    }
  }

  function patchForkAndArtifacts(
    sk: BtwSkeleton,
    detail: RefsProjectRecord | null,
    activeSummary: BtwSummary | null,
  ): void {
    const ctx = deps.getCtx();
    const forkCount = Number(
      detail?.forked_message_count ??
        detail?.forked_history_count ??
        activeSummary?.forked_message_count ??
        0,
    );
    const hasStudy = Boolean(detail?.forked_study_attached ?? activeSummary?.forked_study_attached);
    const items = Array.isArray(detail?.forked_history_preview)
      ? detail.forked_history_preview
      : [];
    const forkSig = JSON.stringify([btwState.forkOpen, forkCount, hasStudy, items]);
    if (forkSig !== sk.lastForkSig) {
      sk.lastForkSig = forkSig;
      const badgeKey = hasStudy
        ? forkCount === 0
          ? "workspace.btw.forkedBadgeStudy"
          : "workspace.btw.forkedBadgeWithStudy"
        : forkCount === 0
          ? "workspace.btw.forkedBadgeEmpty"
          : forkCount === 1
            ? "workspace.btw.forkedBadgeOne"
            : "workspace.btw.forkedBadge";
      sk.forkBtn.setAttribute("aria-expanded", String(btwState.forkOpen));
      SimjectureI18n.content(sk.forkLabel, msg(badgeKey, { count: forkCount }));
      sk.forkPreview.hidden = !btwState.forkOpen;
      if (btwState.forkOpen) {
        sk.forkPreview.replaceChildren(
          el("div", msg("workspace.btw.forkedTitle"), "btw-fork-preview-title"),
        );
        if (!items.length) {
          sk.forkPreview.append(el("div", msg("workspace.btw.forkedEmpty")));
        } else {
          for (const item of items) {
            const row = el("div", undefined, "btw-fork-item");
            const roleText = SimjectureI18n.live(() => {
              const roleLabel =
                item.role === "user"
                  ? t("ui.you")
                  : item.role === "study"
                    ? t("workspace.btw.roleStudy")
                    : "Simjecture";
              return `${roleLabel}:`;
            });
            row.append(
              el("span", roleText, "btw-fork-role"),
              el("span", String(item.text || "").replace(/\s+/g, " ").trim(), "btw-fork-text"),
            );
            sk.forkPreview.append(row);
          }
        }
      }
    }

    const files: BtwFileEntry[] = (Array.isArray(detail?.files) ? detail.files : []).filter(
      (f) => !f.root || f.root === "conversation",
    );
    const artSig = JSON.stringify([
      detail?.id || "",
      ctx?.project()?.id || "",
      isDisabled(),
      files.map((f) => [f.name, f.sha256 || ""]),
    ]);
    if (artSig !== sk.lastArtifactsSig) {
      sk.lastArtifactsSig = artSig;
      sk.artifactList.replaceChildren();
      if (files.length && detail && !isDisabled()) {
        sk.artifacts.hidden = false;
        sk.artifactCount.textContent = String(files.length);
        const previews = files.slice(0, 2).map((f) => {
          const name = el("span", f.name, "btw-artifact-name");
          name.title = f.name;
          return name;
        });
        sk.artifactPreview.replaceChildren(...previews);
        for (const f of files) {
          const chip = el("div", undefined, "msg-ref-chip");
          const name = el("span", f.name, "btw-artifact-name");
          name.title = f.name;
          chip.append(refIcon("artifact", "ref-svg-icon", 12), name);
          chip.append(
            deps.onBuildPromoteButton({
              project_id: ctx?.project()?.id,
              source_project_id: detail.id,
              source_path: f.name,
              source_root: "conversation",
              expected_sha256: f.sha256 || null,
            }),
          );
          sk.artifactList.append(chip);
        }
      } else {
        sk.artifacts.hidden = true;
      }
    }
  }

  function renderSideChatPanel(): void {
    const host = $("side-chat-host");
    if (!host) return;
    if (deps.getCtx()?.hosted || (!btwState.activeId && !btwState.list.length)) {
      skeleton = null;
      btwState.lastRenderedActiveId = null;
      host.replaceChildren();
      return;
    }
    const current = () =>
      deps.getCtx()?.project()?.id === btwState.parentId && btwState.detail?.id === btwState.activeId
        ? btwState.detail
        : null;
    const detail = current();
    const activeSummary =
      btwState.list.find((s) => (s.project_id || s.id) === btwState.activeId) || null;
    const activeChanged = btwState.lastRenderedActiveId !== btwState.activeId;
    btwState.lastRenderedActiveId = btwState.activeId;

    if (!skeleton || !skeleton.composer.isConnected || !host.contains(skeleton.composer)) {
      skeleton = mountSkeleton(host);
    }
    const sk = skeleton;
    deps.getCtx()?.renderConversationComputerUse?.(detail, {
      access: sk.access,
      banner: sk.banner,
      current,
      refresh: (id) => loadSideChatDetail(id),
    });
    patchTabStrip(sk, detail, activeChanged);
    patchForkAndArtifacts(sk, detail, activeSummary);

    const stream = sk.stream;
    const nearEnd =
      activeChanged || stream.scrollHeight - stream.scrollTop - stream.clientHeight < 80;
    const messages = Array.isArray(detail?.messages) ? detail.messages : [];

    if (activeChanged) {
      sk.input.value = drafts.get(btwState.activeId || "") || "";
      sk.resize();
      stream.replaceChildren();
      sk.msgSigs.clear();
      sk.lastNote = "";
    }

    const noteNode = stream.querySelector<HTMLElement>(".btw-note");
    if (!messages.length) {
      const count = Number(
        detail?.forked_message_count ??
          detail?.forked_history_count ??
          activeSummary?.forked_message_count ??
          0,
      );
      const emptyKey = `empty:${count}`;
      if (sk.msgSigs.get(-1) !== emptyKey) {
        sk.msgSigs.clear();
        sk.msgSigs.set(-1, emptyKey);
        stream.replaceChildren(el("div", msg("workspace.btw.emptyIntro", { count }), "btw-empty"));
      }
    } else {
      stream.querySelector(".btw-empty")?.remove();
      sk.msgSigs.delete(-1);
      for (const existing of Array.from(stream.querySelectorAll<HTMLElement>(".btw-msg"))) {
        const idx = Number(existing.dataset.msgIndex);
        if (!Number.isInteger(idx) || idx < 0 || idx >= messages.length) {
          existing.remove();
          sk.msgSigs.delete(idx);
        }
      }
      messages.forEach((m, idx) => {
        const rawTime =
          m.last_activity_at ?? m.started_at ?? m.created_at ?? detail?.updated_at ?? null;
        const msgSig = JSON.stringify([
          detail?.id || "",
          m.role,
          m.content || "",
          Boolean(m.running),
          m.preview || "",
          m.turn ?? null,
          rawTime,
          isDisabled(),
        ]);
        if (sk.msgSigs.get(idx) === msgSig) return;
        sk.msgSigs.set(idx, msgSig);
        const existing = stream.querySelector<HTMLElement>(`.btw-msg[data-msg-index="${idx}"]`);
        const existingBody = existing?.querySelector<HTMLElement>(".btw-msg-body");
        if (
          existing &&
          existingBody &&
          existing.classList.contains("is-assistant") &&
          m.role !== "user" &&
          m.running &&
          !m.content &&
          m.preview
        ) {
          if (typeof window.WorkspaceRich?.renderStreaming === "function") {
            window.WorkspaceRich.renderStreaming(
              existingBody,
              m.preview,
              detail || ({ id: btwState.activeId || "" } as RefsProjectRecord),
            );
          } else {
            existingBody.textContent = m.preview;
          }
          existingBody.classList.add("live-answer");
          return;
        }
        const wasHighlighted = Boolean(existing?.classList.contains("is-highlighted"));
        const built = buildMessageArticle(detail || ({ id: btwState.activeId || "" } as RefsProjectRecord), m, idx);
        if (wasHighlighted) built.classList.add("is-highlighted");
        if (existing) existing.replaceWith(built);
        else if (noteNode && noteNode.parentElement === stream) stream.insertBefore(built, noteNode);
        else stream.append(built);
      });
    }

    if (btwState.sendNote !== sk.lastNote) {
      sk.lastNote = btwState.sendNote;
      stream.querySelector(".btw-note")?.remove();
      if (btwState.sendNote) stream.append(el("p", btwState.sendNote, "btw-note"));
    }

    const hasMsgs = messages.length > 0;
    if (sk.lastHasMsgs !== hasMsgs) {
      sk.lastHasMsgs = hasMsgs;
      SimjectureI18n.attribute(sk.input, "placeholder", () =>
        t(hasMsgs ? "workspace.btw.placeholder" : "workspace.btw.placeholderFirst"),
      );
    }
    const showStop = Boolean(detail?.running && !isDisabled());
    sk.stopBtn.hidden = !showStop;
    sk.stopBtn.disabled = false;
    sk.sendBtn.hidden = showStop;
    sk.input.disabled = Boolean(isDisabled() || !detail);
    sk.sendBtn.disabled = Boolean(sk.input.disabled || detail?.running || btwState.busy);
    if (nearEnd) stream.scrollTop = stream.scrollHeight;
  }

  function syncSideChats(project: RefsProjectRecord | null | undefined): void {
    if (!project) return;
    if (deps.getCtx()?.hosted) {
      stopPolling();
      btwState.list = [];
      btwState.activeId = null;
      btwState.detail = null;
      updateSideChatTabBadge();
      renderSideChatPanel();
      return;
    }
    const incoming = Array.isArray(project.side_chats) ? project.side_chats : [];
    const switched = project.id !== btwState.parentId;
    if (switched) {
      stopPolling();
      if (btwState.fetchController) btwState.fetchController.abort();
      btwState.parentId = project.id;
      btwState.list = incoming;
      btwState.activeId = incoming[0] ? incoming[0].project_id || incoming[0].id || null : null;
      btwState.detail = null;
      btwState.forkOpen = false;
      btwState.sendNote = "";
      btwState.pollErrors = 0;
      btwState.lastRenderedActiveId = null;
    } else if (!btwState.busy) {
      btwState.list = incoming;
      if (!btwState.activeId && incoming.length) {
        btwState.activeId = incoming[0].project_id || incoming[0].id || null;
      } else if (
        btwState.activeId &&
        !incoming.some((s) => (s.project_id || s.id) === btwState.activeId) &&
        !btwState.detail?.archived
      ) {
        btwState.activeId = incoming[0] ? incoming[0].project_id || incoming[0].id || null : null;
        if (!btwState.activeId) {
          btwState.detail = null;
          stopPolling();
        }
      }
    }
    updateSideChatTabBadge();
    const isSideTab = isSideChatTabVisible();
    if (btwState.activeId && isSideTab && (!btwState.detail || btwState.detail.id !== btwState.activeId)) {
      void loadSideChatDetail(btwState.activeId, { silent: true });
    } else if (switched || isSideTab) {
      renderSideChatPanel();
    }
  }

  function tryHandleSlashText(
    rawText: string,
    opts: BtwLaunchOptions = {},
  ): boolean {
    if (isDisabled()) return false;
    const raw = String(rawText || "").trim();
    const match = raw.match(/^\/btw(?:\s+([\s\S]*))?$/i);
    if (!match) return false;
    deps.onCloseAutocomplete();
    void launchBtw(match[1] || "", opts);
    return true;
  }

  function tryHandleSlashCommand(): boolean {
    if (isDisabled()) return false;
    const input = $<HTMLTextAreaElement>("chat-input");
    if (!input) return false;
    const draft = input.value;
    return tryHandleSlashText(draft, {
      onCreated: () => {
        if (input.value !== draft) return;
        input.value = "";
        globalThis.WorkspaceComposer?.update?.("chat-input");
      },
    });
  }

  function onInspectorTabChange(tabName: string): void {
    if (tabName === "side-chat") {
      if (!btwState.activeId || deps.getCtx()?.hosted) return;
      if (btwState.fetchController && btwState.loadingId === btwState.activeId) return;
      if (
        !btwState.detail ||
        btwState.detail.id !== btwState.activeId ||
        btwState.detail.running
      ) {
        void loadSideChatDetail(btwState.activeId, { silent: true });
      }
    } else {
      stopPolling();
    }
  }

  function onVisibilityChange(): void {
    if (typeof document !== "undefined" && document.hidden) {
      stopPolling();
    } else if (btwState.activeId && btwState.detail?.running && isSideChatTabVisible()) {
      void loadSideChatDetail(btwState.activeId, { silent: true });
    }
  }

  return {
    syncSideChats,
    openSideChatById,
    launchBtw,
    tryHandleSlashText,
    tryHandleSlashCommand,
    onInspectorTabChange,
    onVisibilityChange,
    stopPolling,
  };
}
