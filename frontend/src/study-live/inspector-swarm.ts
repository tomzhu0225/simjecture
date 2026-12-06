import { icon } from "../shared/icons.ts";
import {
  artifactHref,
  bindDisclosureState,
  bindInlineStudyFileLink,
  capBadgeMessage,
  el,
  formatShortTime,
  formatStudyDuration,
  isWorkerActive,
  roleLabel,
  runLockedAction,
  statusLabel,
  swarmFilterBucket,
  triggerSlotRender,
} from "./state.ts";
import { computeSwarmPackStats } from "./timeline.ts";
import type {
  CampaignUiState,
  StudyLiveContext,
  StudyRightSlots,
  StudySwarmMember,
  StudySwarmRecord,
} from "./types.ts";

function sanitizeStatusToken(status: string): string {
  return status.toLowerCase().replace(/[^a-z0-9_-]/g, "");
}

function renderPreservedSwarmCard(
  ctx: StudyLiveContext,
  uiState: CampaignUiState,
): HTMLDivElement | null {
  const { study, data, hosted } = ctx;
  const liveSwarm = data?.live?.swarm;
  if (hosted || !((liveSwarm?.counts?.total || 0) > 0) || !liveSwarm) return null;

  const box = el("div", undefined, "study-card-swarm");
  const head = el("div", undefined, "study-card-swarm-head");
  head.append(
    el("strong", SimjectureI18n.message("workspace.swarm.tab")),
    el(
      "span",
      SimjectureI18n.message("monitor.swarmSummary", {
        active: liveSwarm.counts?.active || 0,
        total: liveSwarm.counts?.total || 0,
      }),
      "swarm-pill",
    ),
    el("span", capBadgeMessage(liveSwarm, data?.live?.swarm_policy), "swarm-pill"),
  );
  box.append(head);

  const workers = (liveSwarm.swarms || []).flatMap((s) => s.members || []);
  const listed = workers.length
    ? workers
    : [...(liveSwarm.active_workers || []), ...(liveSwarm.recent_completed || [])];
  if (listed.length) {
    const listDetails = bindDisclosureState(
      el("details", undefined, "study-card-swarm-list"),
      `swarm-${study.campaign}`,
      uiState,
    );
    listDetails.append(
      el("summary", SimjectureI18n.message("workspace.studySwarmWorkers", { count: listed.length })),
    );
    const rows = el("div", undefined, "study-card-swarm-workers");
    for (const w of listed) {
      const row = el("div", undefined, "study-card-swarm-worker");
      const wMeta = el("div", undefined, "study-card-swarm-worker-meta");
      wMeta.append(el("strong", w.name || w.id || ""), el("span", roleLabel(w.role), "swarm-role-badge"));
      const st = String(w.status || "queued");
      const safeSt = sanitizeStatusToken(st);
      const stateEl = el("span", statusLabel(st), safeSt ? `run-state ${safeSt}` : "run-state");
      stateEl.dataset.status = st;
      row.append(wMeta, stateEl);
      rows.append(row);
    }
    listDetails.append(rows);
    box.append(listDetails);
  }
  return box;
}

function renderSwarmWorkerRow(
  member: StudySwarmMember,
  swarm: StudySwarmRecord,
  ctx: StudyLiveContext,
  uiState: CampaignUiState,
  rightSlots: StudyRightSlots | null,
): HTMLElement {
  const { study, readonly, hosted } = ctx;
  const campaign = study.campaign;
  const st = String(member.status || "queued");
  const workerId = String(member.id || member.name || "");
  const row = el("article", undefined, "study-live-worker-row");
  row.dataset.workerId = workerId;
  row.dataset.status = st;

  const head = el("div", undefined, "study-live-worker-head");
  const title = el("div", undefined, "study-live-worker-title");
  title.append(el("strong", String(member.name || member.id || "")));
  if (member.role) {
    title.append(el("span", roleLabel(member.role), "study-live-role-badge"));
  }
  if (member.elapsed_seconds != null) {
    title.append(el("span", formatStudyDuration(member.elapsed_seconds), "study-live-chip"));
  }
  const badge = el("span", statusLabel(st), "study-live-badge");
  badge.dataset.status = st;
  head.append(title, badge);
  row.append(head);

  if (member.depends_on?.length) {
    row.append(
      el(
        "p",
        SimjectureI18n.message("workspace.swarm.dependsOn", { deps: member.depends_on.join(", ") }),
        "study-live-worker-deps",
      ),
    );
  }
  const summaryText = member.summary || member.handoff?.summary || member.task || "";
  if (summaryText) row.append(el("p", String(summaryText), "study-live-worker-summary"));
  if (member.error) row.append(el("p", String(member.error), "study-live-event-error"));

  if (member.deliverables?.length) {
    const box = el("div", undefined, "study-live-worker-deliverables");
    box.append(
      el("span", SimjectureI18n.message("workspace.studyLive.deliverablesLabel"), "study-live-deliverables-label"),
    );
    for (const d of member.deliverables) {
      if (!d || typeof d !== "object") continue;
      const path = typeof d.path === "string" ? d.path : typeof d.name === "string" ? d.name : "";
      if (!path) continue;
      const link = el("a", String(d.name || path), "study-live-artifact-link");
      link.href = artifactHref(campaign, path);
      link.target = "_blank";
      link.rel = "noopener noreferrer";
      bindInlineStudyFileLink(link, campaign, path, rightSlots, ctx);
      box.append(link);
    }
    if (box.childElementCount > 1) row.append(box);
  }

  if (!readonly && !hosted && isWorkerActive(member)) {
    const actionKey = `stop-worker:${swarm.id}:${workerId}`;
    const actions = el("div", undefined, "study-live-worker-actions");
    const stopBtn = el(
      "button",
      SimjectureI18n.message("monitor.swarmStopWorker"),
      "quiet danger-text study-live-stop-worker",
    );
    stopBtn.type = "button";
    stopBtn.disabled = uiState.pendingActions.has(actionKey);
    stopBtn.onclick = () =>
      runLockedAction(uiState, actionKey, stopBtn, ctx, async () => {
        await ctx.api("study-swarm-control", {
          campaign,
          action: "stop_worker",
          swarm_id: swarm.id,
          worker_id: member.id || member.name,
        });
        ctx.toast?.(
          SimjectureI18n.message("workspace.studyLive.workerStoppedNotice", {
            worker: member.name || member.id || "",
          }),
        );
        await ctx.onRefresh?.();
      });
    actions.append(stopBtn);
    row.append(actions);
  }
  return row;
}

function renderSwarmAgents(
  swarm: StudySwarmRecord,
  ctx: StudyLiveContext,
  uiState: CampaignUiState,
  rightSlots: StudyRightSlots | null,
): HTMLDivElement {
  const wrap = el("div", undefined, "study-live-swarm-agents");
  const members = swarm.members || [];
  const counts: Record<"all" | "active" | "done" | "failed", number> = {
    all: members.length,
    active: 0,
    done: 0,
    failed: 0,
  };
  for (const m of members) counts[swarmFilterBucket(m)] += 1;

  const filterBar = el("div", undefined, "study-live-swarm-filters");
  filterBar.setAttribute("role", "group");
  SimjectureI18n.attribute(filterBar, "aria-label", () =>
    SimjectureI18n.t("workspace.swarm.filterGroup"),
  );
  const filters: Array<["all" | "active" | "done" | "failed", string]> = [
    ["all", "workspace.swarm.filterAll"],
    ["active", "workspace.swarm.filterActive"],
    ["done", "workspace.swarm.filterDone"],
    ["failed", "workspace.swarm.filterFailed"],
  ];
  for (const [id, key] of filters) {
    const btn = el(
      "button",
      SimjectureI18n.message(key, { count: counts[id] }),
      "study-live-swarm-filter",
    );
    btn.type = "button";
    btn.dataset.studySwarmFilter = id;
    btn.setAttribute("aria-pressed", String(uiState.swarmFilter === id));
    btn.onclick = () => {
      uiState.swarmFilter = id;
      uiState.slotSigs.swarmSig = "";
      triggerSlotRender(ctx.study.campaign, "swarm");
    };
    filterBar.append(btn);
  }
  wrap.append(filterBar);

  const visible =
    uiState.swarmFilter === "all"
      ? members
      : members.filter((m) => swarmFilterBucket(m) === uiState.swarmFilter);
  const stages = new Map<number, StudySwarmMember[]>();
  for (const m of visible) {
    const stage = Number(m.stage || 0);
    let bucket = stages.get(stage);
    if (!bucket) {
      bucket = [];
      stages.set(stage, bucket);
    }
    bucket.push(m);
  }
  const sorted = [...stages.entries()].sort((a, b) => a[0] - b[0]);
  const scrollBox = el("div", undefined, "study-live-swarm-scroll");
  if (!sorted.length) {
    scrollBox.append(
      el(
        "p",
        SimjectureI18n.message("workspace.studyLive.timelineFilterEmpty"),
        "field-help study-live-empty",
      ),
    );
  }
  for (const [stageIndex, stageMembers] of sorted) {
    const stageKey = `${swarm.id}:${stageIndex}`;
    const group = el("details", undefined, "study-live-swarm-stage");
    group.dataset.stage = String(stageIndex);
    const hasActiveOrFailed = stageMembers.some((m) => swarmFilterBucket(m) !== "done");
    const defaultOpen = hasActiveOrFailed || members.length <= 12;
    group.open = uiState.stageOpenOverrides.has(stageKey)
      ? Boolean(uiState.stageOpenOverrides.get(stageKey))
      : defaultOpen;
    const count = stageMembers.length;
    const summary = el("summary", undefined, "study-live-swarm-stage-summary");
    summary.append(
      icon("chevron-right", { size: 12 }),
      el(
        "span",
        SimjectureI18n.message(
          count === 1 ? "workspace.swarm.stageSummaryOne" : "workspace.swarm.stageSummary",
          { stage: stageIndex + 1, count },
        ),
      ),
    );
    group.append(summary);
    group.addEventListener("toggle", () => {
      uiState.stageOpenOverrides.set(stageKey, group.open);
    });
    const cards = el("div", undefined, "study-live-swarm-stage-cards");
    for (const m of stageMembers) cards.append(renderSwarmWorkerRow(m, swarm, ctx, uiState, rightSlots));
    group.append(cards);
    scrollBox.append(group);
  }
  wrap.append(scrollBox);
  return wrap;
}

function renderSwarmBoard(swarm: StudySwarmRecord): HTMLDivElement {
  const feed = el("div", undefined, "study-live-board-feed");
  const entries = swarm.board || [];
  if (!entries.length) {
    feed.append(
      el("p", SimjectureI18n.message("workspace.swarm.boardEmpty"), "field-help study-live-empty"),
    );
    return feed;
  }
  for (const msg of entries) {
    const row = el("div", undefined, "study-live-board-msg");
    const meta = el("div", undefined, "study-live-board-meta");
    meta.append(el("strong", String(msg.sender || "")));
    if (msg.recipient) {
      const recipWrap = el("span", undefined, "study-live-board-recipient");
      recipWrap.append(
        icon("arrow-right", { size: 12 }),
        el(
          "span",
          msg.recipient === "all"
            ? SimjectureI18n.message("workspace.swarm.targetAll")
            : `@${msg.recipient}`,
        ),
      );
      meta.append(recipWrap);
    }
    if (msg.kind) meta.append(el("span", statusLabel(msg.kind), "study-live-chip"));
    const stampSource = msg.timestamp || msg.created_at;
    if (formatShortTime(stampSource)) {
      meta.append(
        el("time", SimjectureI18n.live(() => formatShortTime(stampSource)), "study-live-time-stamp"),
      );
    }
    row.append(
      meta,
      el("p", String(msg.content ?? msg.text ?? msg.message ?? ""), "study-live-board-body"),
    );
    feed.append(row);
  }
  return feed;
}

function renderSwarmHead(
  selected: StudySwarmRecord,
  swarms: readonly StudySwarmRecord[],
  ctx: StudyLiveContext,
  uiState: CampaignUiState,
): HTMLDivElement {
  const { study, readonly, hosted } = ctx;
  const campaign = study.campaign;
  const head = el("div", undefined, "study-live-swarm-head");
  const info = el("div", undefined, "study-live-swarm-head-info");
  const swStatus = String(selected.status || "running");
  const badge = el("span", statusLabel(swStatus), "study-live-badge");
  badge.dataset.status = swStatus;
  const stats = computeSwarmPackStats(selected.counts, selected.members || []);
  info.append(
    el("strong", String(selected.title || selected.id || "")),
    badge,
    el(
      "span",
      SimjectureI18n.message("workspace.swarm.progressPill", {
        done: stats.done,
        total: stats.total,
      }),
      "study-live-chip",
    ),
  );
  head.append(info);

  const actions = el("div", undefined, "study-live-swarm-head-actions");
  if (swarms.length > 1) {
    const select = el("select", undefined, "study-live-swarm-select");
    SimjectureI18n.attribute(select, "aria-label", () =>
      SimjectureI18n.t("workspace.swarm.selectSwarm"),
    );
    for (const s of swarms) {
      select.add(
        new Option(`${s.title || s.id} (${s.counts?.succeeded || 0}/${s.counts?.total || 0})`, s.id),
      );
    }
    select.value = selected.id;
    select.onchange = () => {
      uiState.selectedSwarmId = select.value || null;
      uiState.swarmFilter = "all";
      uiState.slotSigs.swarmSig = "";
      triggerSlotRender(campaign, "swarm");
    };
    actions.append(select);
  }

  const activeSwarm = swStatus === "running" || (selected.counts?.active || 0) > 0;
  if (!readonly && !hosted && activeSwarm) {
    const actionKey = `stop-swarm:${selected.id}`;
    const stopBtn = el(
      "button",
      SimjectureI18n.message("workspace.swarm.stopSwarm"),
      "quiet danger-text study-live-stop-swarm",
    );
    stopBtn.type = "button";
    stopBtn.disabled = uiState.pendingActions.has(actionKey);
    stopBtn.onclick = () =>
      runLockedAction(uiState, actionKey, stopBtn, ctx, async () => {
        await ctx.api("study-swarm-control", {
          campaign,
          action: "stop_swarm",
          swarm_id: selected.id,
        });
        ctx.toast?.(SimjectureI18n.message("monitor.swarmStoppedNotice"));
        await ctx.onRefresh?.();
      });
    actions.append(stopBtn);
  }
  if (actions.childElementCount) head.append(actions);
  return head;
}

export function renderInspectorSwarm(
  ctx: StudyLiveContext,
  uiState: CampaignUiState,
  rightSlots: StudyRightSlots | null,
): HTMLElement {
  const { study, data, hosted } = ctx;
  const campaign = study.campaign;
  const section = el("section", undefined, "study-live-swarm");
  if (hosted) {
    section.append(el("p", SimjectureI18n.message("monitor.swarmEmpty"), "field-help study-live-empty"));
    return section;
  }

  const liveSwarm = data?.live?.swarm || {};
  const swarms = liveSwarm.swarms || [];
  const preserved = renderPreservedSwarmCard(ctx, uiState);
  if (preserved) section.append(preserved);

  const selected =
    swarms.find((s) => s.id === uiState.selectedSwarmId) ||
    swarms.find((s) => s.status === "running" || (s.counts?.active || 0) > 0) ||
    swarms[0] ||
    null;
  uiState.selectedSwarmId = selected?.id || null;

  if (!selected) {
    section.append(el("p", SimjectureI18n.message("monitor.swarmEmpty"), "field-help study-live-empty"));
    return section;
  }

  section.append(renderSwarmHead(selected, swarms, ctx, uiState));

  const subnav = el("div", undefined, "study-live-swarm-subnav");
  subnav.setAttribute("role", "group");
  SimjectureI18n.attribute(subnav, "aria-label", () =>
    SimjectureI18n.t("workspace.swarm.rosterLabel"),
  );
  const subtabs: Array<["agents" | "board", string, number]> = [
    ["agents", "workspace.swarm.viewAgents", (selected.members || []).length],
    ["board", "workspace.swarm.viewBoard", (selected.board || []).length],
  ];
  for (const [id, key, count] of subtabs) {
    const btn = el("button", undefined, "study-live-swarm-subnav-btn");
    btn.type = "button";
    btn.dataset.studySwarmTab = id;
    btn.setAttribute("aria-pressed", String(uiState.swarmTab === id));
    btn.append(
      el("span", SimjectureI18n.message(key)),
      el("span", String(count), "study-live-swarm-count"),
    );
    btn.onclick = () => {
      uiState.swarmTab = id;
      uiState.slotSigs.swarmSig = "";
      triggerSlotRender(campaign, "swarm");
    };
    subnav.append(btn);
  }
  section.append(subnav);
  section.append(
    uiState.swarmTab === "board"
      ? renderSwarmBoard(selected)
      : renderSwarmAgents(selected, ctx, uiState, rightSlots),
  );
  return section;
}
