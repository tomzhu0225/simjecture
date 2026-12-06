import { icon } from "../shared/icons.ts";
import {
  ALL_SWARM_ROLES,
  isWorkerActive,
  swarmFilterBucket,
} from "../shared/swarm-model.ts";
import {
  activeState,
  artifactUrl,
  clear,
  element,
  formatDuration,
  monitorApi,
  option,
  setBadge,
  showToast,
  type MonitorSwarmBoardEntry,
  type MonitorSwarmData,
  type MonitorSwarmRecord,
  type MonitorSwarmWorker,
} from "./state.ts";

let refreshSnapshotCb: (force: boolean) => Promise<void> = async () => {};
let rerenderTraceCb: () => void = () => {};

export function setSwarmCallbacks(callbacks: {
  refreshSnapshot: (force: boolean) => Promise<void>;
  rerenderTrace: () => void;
}): void {
  refreshSnapshotCb = callbacks.refreshSnapshot;
  rerenderTraceCb = callbacks.rerenderTrace;
}

const STUDY_SWARM_ROLES: readonly string[] = ALL_SWARM_ROLES;

function sanitizeKindToken(raw: unknown): string {
  const cleaned = String(raw || "message")
    .trim()
    .replace(/[^a-zA-Z0-9_-]+/g, "-")
    .replace(/^-+|-+$/g, "");
  return cleaned || "message";
}

export async function studySwarmControl(
  payload: Record<string, unknown>,
  noticeKey = "monitor.swarmStoppedNotice",
  onSuccess: (() => void) | null = null,
): Promise<boolean> {
  const st = activeState();
  if (!st.selectedCampaign || !st.allowMutations) return false;
  try {
    await monitorApi("/api/workspace/study-swarm-control", {
      method: "POST",
      body: { campaign: st.selectedCampaign, ...payload },
    });
    if (onSuccess) onSuccess();
    showToast(SimjectureI18n.message(noticeKey));
    await refreshSnapshotCb(true);
    return true;
  } catch (error) {
    showToast(error instanceof Error ? error.message : String(error), true);
    return false;
  }
}

interface SwarmHost {
  section: HTMLElement;
  header: HTMLDivElement;
  badges: HTMLDivElement;
  actions: HTMLDivElement;
  swarmSelect: HTMLSelectElement;
  swarmSelectSig: string;
  stopSwarmBtn: HTMLButtonElement;
  emptyEl: HTMLParagraphElement;
  subnav: HTMLDivElement;
  agentsBtn: HTMLButtonElement;
  agentsCount: HTMLSpanElement;
  boardBtn: HTMLButtonElement;
  boardCount: HTMLSpanElement;
  agentsWrap: HTMLDivElement;
  boardWrap: HTMLDivElement;
  feed: HTMLDivElement;
  feedSig: string;
  composer: HTMLFormElement;
  recipientSelect: HTMLSelectElement;
  recipientSig: string;
  input: HTMLInputElement;
  sendBtn: HTMLButtonElement;
  activeSwarmId: string | null;
}

let host: SwarmHost | null = null;

export function resetStudySwarmHost(): void {
  if (host) {
    host.section.remove();
    host = null;
  }
}

function ensureSwarmHost(): SwarmHost {
  if (host) return host;
  const st = activeState();
  const section = element("section", "study-swarm");
  const header = element("div", "study-swarm-header");
  const badges = element("div", "study-swarm-badges");
  const actions = element("div", "study-swarm-actions");

  const swarmSelect = element("select", "study-swarm-select");
  SimjectureI18n.attribute(swarmSelect, "aria-label", () =>
    SimjectureI18n.t("workspace.swarm.selectSwarm"),
  );
  swarmSelect.addEventListener("change", () => {
    st.swarmSelectedId = swarmSelect.value || null;
    st.swarmFilter = "all";
    st.swarmCollapsedStages.clear();
    rerenderTraceCb();
  });

  const stopSwarmBtn = element(
    "button",
    "button quiet danger study-swarm-stop",
    SimjectureI18n.message("workspace.swarm.stopSwarm"),
  );
  stopSwarmBtn.type = "button";
  stopSwarmBtn.addEventListener("click", async () => {
    const swarmId = host?.activeSwarmId;
    if (!swarmId) return;
    const key = `stop_swarm:${swarmId}`;
    if (st.swarmStopInFlight.has(key)) return;
    st.swarmStopInFlight.add(key);
    stopSwarmBtn.disabled = true;
    try {
      await studySwarmControl({ action: "stop_swarm", swarm_id: swarmId });
    } finally {
      st.swarmStopInFlight.delete(key);
      if (host?.activeSwarmId === swarmId) stopSwarmBtn.disabled = false;
    }
  });
  actions.append(swarmSelect, stopSwarmBtn);
  header.append(badges, actions);

  const emptyEl = element(
    "p",
    "field-help study-swarm-empty",
    SimjectureI18n.message("monitor.swarmEmpty"),
  );

  const subnav = element("div", "study-swarm-subnav");
  subnav.setAttribute("role", "group");
  const agentsBtn = element("button", "study-swarm-subnav-btn");
  agentsBtn.type = "button";
  agentsBtn.dataset.studySwarmView = "agents";
  const agentsCount = element("span", "study-swarm-count", "0");
  agentsBtn.append(element("span", null, SimjectureI18n.message("workspace.swarm.viewAgents")), agentsCount);
  agentsBtn.addEventListener("click", () => {
    st.swarmView = "agents";
    rerenderTraceCb();
  });

  const boardBtn = element("button", "study-swarm-subnav-btn");
  boardBtn.type = "button";
  boardBtn.dataset.studySwarmView = "board";
  const boardCount = element("span", "study-swarm-count", "0");
  boardBtn.append(element("span", null, SimjectureI18n.message("workspace.swarm.viewBoard")), boardCount);
  boardBtn.addEventListener("click", () => {
    st.swarmView = "board";
    rerenderTraceCb();
  });
  subnav.append(agentsBtn, boardBtn);

  const agentsWrap = element("div", "study-swarm-agents");
  const boardWrap = element("div", "study-swarm-board");
  const feed = element("div", "study-swarm-board-feed");

  const composer = element("form", "study-swarm-composer");
  const composerRow = element("div", "study-swarm-composer-row");
  const recipientSelect = element("select");
  SimjectureI18n.attribute(recipientSelect, "aria-label", () =>
    SimjectureI18n.t("workspace.swarm.boardTarget"),
  );
  recipientSelect.addEventListener("change", () => {
    st.swarmBoardRecipient = recipientSelect.value || "all";
  });
  const input = element("input");
  input.type = "text";
  input.maxLength = 8000;
  SimjectureI18n.attribute(input, "placeholder", () =>
    SimjectureI18n.t("workspace.swarm.boardPlaceholder"),
  );
  const sendBtn = element("button", "button primary", SimjectureI18n.message("workspace.swarm.boardSend"));
  sendBtn.type = "submit";
  composerRow.append(recipientSelect, input, sendBtn);
  composer.append(composerRow);

  composer.addEventListener("submit", async (event) => {
    event.preventDefault();
    const swarmId = host?.activeSwarmId;
    if (!swarmId || st.swarmBoardPosting) return;
    const message = input.value.trim();
    if (!message) return;
    st.swarmBoardPosting = true;
    input.value = "";
    sendBtn.disabled = true;
    input.disabled = true;
    let ok = false;
    try {
      ok = await studySwarmControl(
        { action: "post_board", swarm_id: swarmId, message, recipient: recipientSelect.value || "all" },
        "workspace.swarm.boardPostedNotice",
        () => {
          if (input.value.trim() === message) input.value = "";
        },
      );
    } finally {
      st.swarmBoardPosting = false;
      if (!ok && !input.value) input.value = message;
      input.disabled = false;
      sendBtn.disabled = false;
    }
  });

  boardWrap.append(feed, composer);
  section.append(header, emptyEl, subnav, agentsWrap, boardWrap);

  host = {
    section,
    header,
    badges,
    actions,
    swarmSelect,
    swarmSelectSig: "",
    stopSwarmBtn,
    emptyEl,
    subnav,
    agentsBtn,
    agentsCount,
    boardBtn,
    boardCount,
    agentsWrap,
    boardWrap,
    feed,
    feedSig: "",
    composer,
    recipientSelect,
    recipientSig: "",
    input,
    sendBtn,
    activeSwarmId: null,
  };
  return host;
}

export function patchSwarmWorkerTimers(swarmData: MonitorSwarmData | undefined): void {
  if (!host || !swarmData?.swarms?.length) return;
  const selected = swarmData.swarms.find((s) => s.id === host!.activeSwarmId);
  if (!selected?.members?.length) return;
  const elapsedById = new Map<string, number>();
  for (const m of selected.members) {
    const id = m.id || m.name || "";
    if (id && m.elapsed_seconds != null) elapsedById.set(id, m.elapsed_seconds);
  }
  for (const node of host.agentsWrap.querySelectorAll<HTMLElement>("[data-worker-elapsed]")) {
    const id = node.dataset.workerElapsed || "";
    const seconds = elapsedById.get(id);
    if (seconds != null) {
      const next = formatDuration(seconds);
      if (node.textContent !== next) node.textContent = next;
    }
  }
}

export function renderStudySwarmInto(slot: HTMLElement, swarmData: MonitorSwarmData | undefined): void {
  const visible = Boolean(swarmData?.enabled || (swarmData?.counts?.total || 0) > 0);
  if (!visible || !swarmData) {
    slot.hidden = true;
    return;
  }
  slot.hidden = false;
  const h = ensureSwarmHost();
  if (h.section.parentElement !== slot) {
    slot.replaceChildren(h.section);
  }
  const st = activeState();
  const swarms = swarmData.swarms || [];
  const selected =
    swarms.find((s) => s.id === st.swarmSelectedId) ||
    swarms.find((s) => s.status === "running" || (s.counts?.active || 0) > 0) ||
    swarms[0] ||
    null;
  st.swarmSelectedId = selected?.id || null;
  h.activeSwarmId = selected?.id || null;

  const activeCount = swarmData.counts?.active || 0;
  const totalCount = swarmData.counts?.total || 0;
  const cap = swarmData.effective_max_workers;
  clear(h.badges);
  h.badges.append(
    element("h3", null, SimjectureI18n.message("workspace.swarm.tab")),
    element(
      "span",
      "study-swarm-badge",
      SimjectureI18n.message("monitor.swarmSummary", { active: activeCount, total: totalCount }),
    ),
    element(
      "span",
      cap === 0 ? "study-swarm-badge is-paused" : "study-swarm-badge",
      cap === 0
        ? SimjectureI18n.message("monitor.swarmPausedBadge")
        : cap != null
          ? SimjectureI18n.message("monitor.swarmCapBadge", { cap })
          : SimjectureI18n.message("monitor.swarmUncappedBadge"),
    ),
  );

  const showSelect = swarms.length > 1;
  h.swarmSelect.hidden = !showSelect;
  if (showSelect) {
    const nextSelectSig = JSON.stringify(
      swarms.map((s) => [s.id, s.title || "", s.counts?.succeeded || 0, s.counts?.total || 0]),
    );
    if (nextSelectSig !== h.swarmSelectSig) {
      h.swarmSelectSig = nextSelectSig;
      clear(h.swarmSelect);
      for (const s of swarms) {
        h.swarmSelect.append(
          option(s.id, `${s.title || s.id} (${s.counts?.succeeded || 0}/${s.counts?.total || 0})`),
        );
      }
    }
    if (selected && h.swarmSelect.value !== selected.id) {
      h.swarmSelect.value = selected.id;
    }
  }

  const hasActive =
    activeCount > 0 || selected?.status === "running" || (selected?.counts?.active || 0) > 0;
  const showStop = Boolean(st.allowMutations && selected && hasActive);
  h.stopSwarmBtn.hidden = !showStop;
  h.stopSwarmBtn.disabled = Boolean(selected && st.swarmStopInFlight.has(`stop_swarm:${selected.id}`));
  h.actions.hidden = !showSelect && !showStop;

  if (!selected) {
    h.emptyEl.hidden = false;
    h.subnav.hidden = true;
    h.agentsWrap.hidden = true;
    h.boardWrap.hidden = true;
    return;
  }

  h.emptyEl.hidden = true;
  h.subnav.hidden = false;
  h.agentsBtn.setAttribute("aria-pressed", String(st.swarmView === "agents"));
  h.boardBtn.setAttribute("aria-pressed", String(st.swarmView === "board"));
  h.agentsCount.textContent = String((selected.members || []).length);
  h.boardCount.textContent = String((selected.board || []).length);

  if (st.swarmView === "board") {
    h.agentsWrap.hidden = true;
    h.boardWrap.hidden = false;
    syncStudySwarmBoard(h, selected);
  } else {
    h.boardWrap.hidden = true;
    h.agentsWrap.hidden = false;
    renderStudySwarmAgentsInto(h.agentsWrap, selected);
  }
}

function syncStudySwarmBoard(h: SwarmHost, swarm: MonitorSwarmRecord): void {
  const st = activeState();
  const entries = swarm.board || [];
  const nextFeedSig = JSON.stringify([swarm.id, entries]);
  if (nextFeedSig !== h.feedSig) {
    h.feedSig = nextFeedSig;
    const pinned =
      h.feed.scrollHeight - h.feed.scrollTop - h.feed.clientHeight < 28 || h.feed.childElementCount === 0;
    const prevScroll = h.feed.scrollTop;
    clear(h.feed);
    if (!entries.length) {
      h.feed.append(element("p", "field-help", SimjectureI18n.message("workspace.swarm.boardEmpty")));
    } else {
      for (const msg of entries) {
        h.feed.append(renderBoardMessageRow(msg));
      }
    }
    h.feed.scrollTop = pinned ? h.feed.scrollHeight : prevScroll;
  }

  h.composer.hidden = !st.allowMutations;
  if (st.allowMutations) {
    const memberIds = (swarm.members || []).map((m) => String(m.name || m.id || "")).filter(Boolean);
    const nextRecipientSig = JSON.stringify([swarm.id, memberIds]);
    if (nextRecipientSig !== h.recipientSig) {
      h.recipientSig = nextRecipientSig;
      clear(h.recipientSelect);
      h.recipientSelect.append(option("all", SimjectureI18n.message("workspace.swarm.targetAll")));
      for (const id of memberIds) h.recipientSelect.append(option(id, `@${id}`));
    }
    const validRecipient = Array.from(h.recipientSelect.options).some(
      (o) => o.value === st.swarmBoardRecipient,
    );
    h.recipientSelect.value = validRecipient ? st.swarmBoardRecipient : "all";
    h.input.disabled = st.swarmBoardPosting;
    h.sendBtn.disabled = st.swarmBoardPosting;
  }
}

function renderBoardMessageRow(msg: MonitorSwarmBoardEntry): HTMLDivElement {
  const row = element("div", "study-swarm-board-msg");
  row.classList.add(`kind-${sanitizeKindToken(msg.kind)}`);
  const meta = element("div", "study-swarm-board-meta");
  meta.append(element("strong", null, msg.sender || ""));
  if (msg.recipient) {
    const targetSpan = element("span", "study-swarm-recipient");
    targetSpan.append(
      icon("arrow-right", { size: 12 }),
      element(
        "span",
        null,
        msg.recipient === "all"
          ? SimjectureI18n.message("workspace.swarm.targetAll")
          : `@${msg.recipient}`,
      ),
    );
    meta.append(targetSpan);
  }
  if (msg.kind) {
    meta.append(
      element(
        "span",
        "study-swarm-badge",
        SimjectureI18n.live(() => SimjectureI18n.label(msg.kind, msg.kind || "")),
      ),
    );
  }
  row.append(meta, element("p", "study-swarm-board-body", msg.content || msg.text || ""));
  return row;
}

function renderStudySwarmAgentsInto(wrap: HTMLDivElement, swarm: MonitorSwarmRecord): void {
  const st = activeState();
  const prevScroll = wrap.querySelector<HTMLElement>(".study-swarm-workers")?.scrollTop || 0;
  clear(wrap);
  const members = swarm.members || [];
  const dense = members.length > 8;
  let visible = members;
  if (dense) {
    const counts: Record<"all" | "active" | "done" | "failed", number> = {
      all: members.length,
      active: 0,
      done: 0,
      failed: 0,
    };
    for (const m of members) counts[swarmFilterBucket(m)] += 1;
    const filters = element("div", "study-swarm-filters");
    filters.setAttribute("role", "group");
    SimjectureI18n.attribute(filters, "aria-label", () =>
      SimjectureI18n.t("workspace.swarm.filterGroup"),
    );
    const filterSpecs: Array<["all" | "active" | "done" | "failed", string]> = [
      ["all", "workspace.swarm.filterAll"],
      ["active", "workspace.swarm.filterActive"],
      ["done", "workspace.swarm.filterDone"],
      ["failed", "workspace.swarm.filterFailed"],
    ];
    for (const [id, key] of filterSpecs) {
      const btn = element(
        "button",
        "study-swarm-filter",
        SimjectureI18n.message(key, { count: counts[id] }),
      );
      btn.type = "button";
      btn.dataset.studySwarmFilter = id;
      btn.setAttribute("aria-pressed", String(st.swarmFilter === id));
      btn.addEventListener("click", () => {
        st.swarmFilter = id;
        rerenderTraceCb();
      });
      filters.append(btn);
    }
    wrap.append(filters);
    if (st.swarmFilter !== "all") {
      visible = members.filter((m) => swarmFilterBucket(m) === st.swarmFilter);
    }
  }

  const stages = new Map<number, MonitorSwarmWorker[]>();
  for (const m of visible) {
    const stage = Number(m.stage || 0);
    let bucket = stages.get(stage);
    if (!bucket) {
      bucket = [];
      stages.set(stage, bucket);
    }
    bucket.push(m);
  }
  const list = element("div", dense ? "study-swarm-workers is-dense" : "study-swarm-workers");
  const sortedStages = [...stages.entries()].sort((a, b) => a[0] - b[0]);
  for (const [stageIndex, stageMembers] of sortedStages) {
    if (dense) {
      const group = element("details", "study-swarm-stage");
      group.dataset.stage = String(stageIndex);
      group.open = !st.swarmCollapsedStages.has(stageIndex);
      const count = stageMembers.length;
      group.append(
        element(
          "summary",
          "study-swarm-stage-summary",
          SimjectureI18n.message(
            count === 1 ? "workspace.swarm.stageSummaryOne" : "workspace.swarm.stageSummary",
            { stage: stageIndex + 1, count },
          ),
        ),
      );
      group.addEventListener("toggle", () => {
        if (group.open) st.swarmCollapsedStages.delete(stageIndex);
        else st.swarmCollapsedStages.add(stageIndex);
      });
      const cards = element("div", "study-swarm-stage-cards");
      for (const m of stageMembers) cards.append(renderStudySwarmWorkerCard(m, swarm, true));
      group.append(cards);
      list.append(group);
    } else {
      const group = element("div", "study-swarm-stage");
      if (sortedStages.length > 1) {
        group.append(
          element(
            "p",
            "study-swarm-stage-label",
            SimjectureI18n.message("workspace.swarm.stageLabel", { stage: stageIndex + 1 }),
          ),
        );
      }
      const cards = element("div", "study-swarm-stage-cards");
      for (const m of stageMembers) cards.append(renderStudySwarmWorkerCard(m, swarm, false));
      group.append(cards);
      list.append(group);
    }
  }
  wrap.append(list);
  if (prevScroll) list.scrollTop = prevScroll;
}

function renderStudySwarmWorkerCard(
  member: MonitorSwarmWorker,
  swarm: MonitorSwarmRecord,
  compact: boolean,
): HTMLElement {
  const st = activeState();
  const workerId = member.id || member.name || "";
  const card = element("article", compact ? "study-swarm-worker is-compact" : "study-swarm-worker");
  card.dataset.workerId = workerId;
  card.dataset.status = member.status || "queued";
  const head = element("div", "study-swarm-worker-head");
  const title = element("div", "study-swarm-worker-title");
  title.append(element("strong", null, member.name || member.id || ""));
  if (member.role) {
    const roleLabel = STUDY_SWARM_ROLES.includes(member.role)
      ? SimjectureI18n.message(`workspace.swarm.role.${member.role}`)
      : SimjectureI18n.live(() =>
          SimjectureI18n.label(member.role, String(member.role).replaceAll("_", " ")),
        );
    title.append(element("span", "study-swarm-role", roleLabel));
  }
  if (member.elapsed_seconds != null) {
    const elapsedEl = element("span", "study-swarm-elapsed", formatDuration(member.elapsed_seconds));
    elapsedEl.dataset.workerElapsed = workerId;
    title.append(elapsedEl);
  }
  const badge = element("span", "status-badge");
  setBadge(badge, member.status || "queued", member.status || "queued");
  head.append(title, badge);
  card.append(head);
  if (member.depends_on?.length) {
    card.append(
      element(
        "p",
        "study-swarm-meta",
        SimjectureI18n.message("workspace.swarm.dependsOn", { deps: member.depends_on.join(", ") }),
      ),
    );
  }
  if (member.summary) card.append(element("p", "study-swarm-summary", member.summary));
  else if (member.error) card.append(element("p", "study-swarm-error", member.error));
  if (member.deliverables?.length) {
    const box = element("div", "study-swarm-deliverables");
    for (const d of member.deliverables) {
      const link = element("a", "study-swarm-artifact", d.name || d.path);
      link.href = artifactUrl(d.path);
      link.target = "_blank";
      link.rel = "noopener";
      box.append(link);
    }
    card.append(box);
  }
  if (st.allowMutations && isWorkerActive(member) && member.id) {
    const actions = element("div", "study-swarm-worker-actions");
    const stopKey = `stop_worker:${swarm.id}:${member.id}`;
    const stopBtn = element(
      "button",
      "button quiet danger study-swarm-stop-worker",
      SimjectureI18n.message("monitor.swarmStopWorker"),
    );
    stopBtn.type = "button";
    stopBtn.disabled = st.swarmStopInFlight.has(stopKey);
    stopBtn.addEventListener("click", async () => {
      if (st.swarmStopInFlight.has(stopKey)) return;
      st.swarmStopInFlight.add(stopKey);
      stopBtn.disabled = true;
      try {
        await studySwarmControl({ action: "stop_worker", swarm_id: swarm.id, worker_id: member.id });
      } finally {
        st.swarmStopInFlight.delete(stopKey);
        stopBtn.disabled = false;
      }
    });
    actions.append(stopBtn);
    card.append(actions);
  }
  return card;
}
