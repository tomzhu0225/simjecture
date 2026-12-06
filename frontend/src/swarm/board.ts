import { $, el } from "../shared/dom.ts";
import { icon } from "../shared/icons.ts";
import { scrollIntoViewSafe } from "../shared/motion.ts";
import { sanitizeBoardKind } from "./presets.ts";
import type { SwarmBoardMsg, SwarmContext, SwarmProjectRecord, SwarmRecord } from "./presets.ts";

export interface BoardDeps {
  getCtx: () => SwarmContext | null;
  onRefreshAfterPost: () => Promise<void>;
}

export interface BoardController {
  readonly section: HTMLElement;
  sync(swarm: SwarmRecord, project: SwarmProjectRecord, visible: boolean): void;
  setRecipient(name: string): void;
  focusInput(): void;
  resetForSwarm(swarmId: string | null): void;
}

export function createSwarmBoard(deps: BoardDeps): BoardController {
  const section = el("section", undefined, "swarm-board-section");
  const feed = el("div", undefined, "swarm-board-feed");
  section.append(feed);

  let composerMounted = false;
  let formEl: HTMLFormElement | null = null;
  let targetSelect: HTMLSelectElement | null = null;
  let inputEl: HTMLInputElement | null = null;
  let sendBtn: HTMLButtonElement | null = null;

  let boardRecipient = "all";
  let currentSwarmId: string | null = null;
  let currentProjectId: string | null = null;
  let lastMemberSig = "";
  const renderedIds = new Set<string>();
  const expandedMsgIds = new Set<string>();

  function ensureComposer(): void {
    const ctx = deps.getCtx();
    const writable = Boolean(ctx && !ctx.readonly() && !ctx.hosted);
    if (!writable) {
      if (formEl) formEl.hidden = true;
      return;
    }
    if (!composerMounted) {
      composerMounted = true;
      formEl = el("form", undefined, "swarm-board-composer");
      const row = el("div", undefined, "swarm-board-composer-row");

      targetSelect = el("select");
      SimjectureI18n.attribute(targetSelect, "aria-label", () =>
        SimjectureI18n.t("workspace.swarm.boardTarget"),
      );
      targetSelect.onchange = () => {
        if (targetSelect) boardRecipient = targetSelect.value;
      };

      inputEl = el("input");
      inputEl.id = "swarm-board-input";
      inputEl.maxLength = 8000;
      SimjectureI18n.attribute(inputEl, "placeholder", () =>
        SimjectureI18n.t("workspace.swarm.boardPlaceholder"),
      );
      SimjectureI18n.attribute(inputEl, "aria-label", () =>
        SimjectureI18n.t("workspace.swarm.boardPlaceholder"),
      );

      sendBtn = el("button", SimjectureI18n.message("workspace.swarm.boardSend"), "primary");
      sendBtn.type = "submit";
      row.append(targetSelect, inputEl, sendBtn);
      formEl.append(row);

      formEl.onsubmit = (event) => {
        event.preventDefault();
        const activeCtx = deps.getCtx();
        if (!activeCtx || !inputEl || !sendBtn || !targetSelect) return;
        const text = inputEl.value.trim();
        const pid = currentProjectId;
        const sid = currentSwarmId;
        if (!text || !pid || !sid) return;
        const recipient = targetSelect.value || "all";
        void activeCtx.action(sendBtn, async () => {
          const res = await activeCtx.api<{ steered_workers?: string[] }>("swarm-message", {
            project: pid,
            swarm: sid,
            recipient,
            message: text,
            kind: "steering",
            mode: "steer",
            steer_live: true,
          });
          if (inputEl && inputEl.value.trim() === text) {
            inputEl.value = "";
          }
          await deps.onRefreshAfterPost();
          const count = res.steered_workers?.length || 0;
          activeCtx.notify(
            count
              ? SimjectureI18n.live(() =>
                  SimjectureI18n.plural(
                    count,
                    "workspace.swarm.steeredWorkersNotice.one",
                    "workspace.swarm.steeredWorkersNotice.other",
                    { count },
                  ),
                )
              : SimjectureI18n.message("workspace.swarm.boardPostedNotice"),
          );
        });
      };
      section.append(formEl);
    }
    if (formEl) formEl.hidden = false;
  }

  function buildBoardRow(msg: SwarmBoardMsg, msgId: string): HTMLDivElement {
    const row = el("div", undefined, "swarm-board-msg");
    row.dataset.boardId = msgId;
    row.classList.add(`kind-${sanitizeBoardKind(msg.kind)}`);
    const meta = el("div", undefined, "swarm-board-msg-meta");
    meta.append(el("strong", msg.sender || ""));
    if (msg.recipient) {
      const targetSpan = el("span", undefined, "swarm-board-recipient");
      targetSpan.append(icon("arrow-right", { size: 12 }));
      if (msg.recipient === "all") {
        targetSpan.append(
          el("span", SimjectureI18n.live(() => SimjectureI18n.t("workspace.swarm.targetAll"))),
        );
      } else {
        targetSpan.append(el("span", `@${msg.recipient}`));
      }
      meta.append(targetSpan);
    }
    if (msg.kind) {
      meta.append(
        el(
          "span",
          SimjectureI18n.live(() => SimjectureI18n.label(msg.kind, String(msg.kind))),
          "swarm-pill",
        ),
      );
    }
    const body = el("p", msg.content || "", "swarm-board-msg-body");
    body.tabIndex = 0;
    body.setAttribute("role", "button");
    const isExpanded = expandedMsgIds.has(msgId);
    body.classList.toggle("is-expanded", isExpanded);
    body.setAttribute("aria-expanded", String(isExpanded));
    const toggle = () => {
      const next = !body.classList.contains("is-expanded");
      body.classList.toggle("is-expanded", next);
      body.setAttribute("aria-expanded", String(next));
      if (next) expandedMsgIds.add(msgId);
      else expandedMsgIds.delete(msgId);
    };
    body.onclick = toggle;
    body.onkeydown = (e) => {
      if (e.key === "Enter" || e.key === " ") {
        e.preventDefault();
        toggle();
      }
    };
    row.append(meta, body);
    return row;
  }

  function resetForSwarm(swarmId: string | null): void {
    if (currentSwarmId === swarmId) return;
    currentSwarmId = swarmId;
    renderedIds.clear();
    expandedMsgIds.clear();
    lastMemberSig = "";
    feed.replaceChildren();
    if (inputEl) inputEl.value = "";
  }

  function sync(swarm: SwarmRecord, project: SwarmProjectRecord, visible: boolean): void {
    section.hidden = !visible;
    currentProjectId = project.id;
    if (currentSwarmId !== swarm.id) {
      resetForSwarm(swarm.id);
    }
    ensureComposer();

    const memberNames = (swarm.members || []).map((m) => m.name);
    const memberSig = JSON.stringify(memberNames);
    if (targetSelect && memberSig !== lastMemberSig) {
      lastMemberSig = memberSig;
      targetSelect.replaceChildren(
        SimjectureI18n.bindText(new Option("", "all"), () =>
          SimjectureI18n.t("workspace.swarm.targetAll"),
        ),
      );
      for (const name of memberNames) targetSelect.add(new Option(`@${name}`, name));
      targetSelect.value = memberNames.includes(boardRecipient) ? boardRecipient : "all";
    } else if (targetSelect) {
      const desired = memberNames.includes(boardRecipient) ? boardRecipient : "all";
      if (targetSelect.value !== desired) targetSelect.value = desired;
    }

    const pinned = feed.scrollHeight - feed.scrollTop - feed.clientHeight < 28;
    const messages = swarm.board || [];
    if (!messages.length) {
      if (!feed.querySelector(".swarm-board-empty")) {
        renderedIds.clear();
        feed.replaceChildren(
          el("p", SimjectureI18n.message("workspace.swarm.boardEmpty"), "field-help swarm-board-empty"),
        );
      }
      return;
    }

    feed.querySelector(".swarm-board-empty")?.remove();
    let appended = false;
    messages.forEach((msg, index) => {
      const msgId = String(msg.id || msg.seq || `idx-${index}`);
      if (renderedIds.has(msgId)) return;
      renderedIds.add(msgId);
      feed.append(buildBoardRow(msg, msgId));
      appended = true;
    });
    if (appended && pinned) {
      feed.scrollTop = feed.scrollHeight;
    }
  }

  function setRecipient(name: string): void {
    boardRecipient = name || "all";
    if (targetSelect && [...targetSelect.options].some((o) => o.value === boardRecipient)) {
      targetSelect.value = boardRecipient;
    }
  }

  function focusInput(): void {
    const input = inputEl || $<HTMLInputElement>("swarm-board-input");
    if (input) {
      scrollIntoViewSafe(input, { behavior: "smooth", block: "nearest" });
      input.focus();
    }
  }

  return { section, sync, setRecipient, focusInput, resetForSwarm };
}
