import { icon } from "../shared/icons.ts";
import type { IconName } from "../shared/icons.ts";
import {
  bindDisclosureState,
  compactNumber,
  el,
  extractFirstSentence,
  feasibilityLabel,
  findActiveSwarm,
  formatClock,
  formatShortTime,
  formatStudyDuration,
  hasSwarmSurface,
  isActiveStudyStatus,
  isTerminalStudyStatus,
  openRightTab,
  safeHref,
  sentenceCase,
  statusLabelUpper,
  summarizeMarkdownPreview,
  truncateText,
} from "./state.ts";
import {
  ANNOTATED_RUN_STATUSES,
  classifyRunsPack,
  computeSwarmPackStats,
  packTimelineItems,
  resolveDirectorDecision,
  resolveNowMessage,
} from "./timeline.ts";
import type {
  CampaignUiState,
  StudyDirectorDecision,
  StudyLiveContext,
  StudyLiveState,
  StudyRightSlots,
  StudySnapshotPayload,
  StudySwarmImport,
  StudySwarmRecord,
  StudyTimelineItem,
  TimelinePack,
} from "./types.ts";

// i18n-technical-start: role avatar SVG icon mapping
const ROLE_AVATAR_ICON: Record<string, IconName> = {
  director: "role-director",
  agent: "role-agent",
  swarm: "role-swarm",
  brief: "role-brief",
};

function roleAvatar(kind: string): HTMLSpanElement {
  const known = Object.prototype.hasOwnProperty.call(ROLE_AVATAR_ICON, kind);
  const iconName = known ? ROLE_AVATAR_ICON[kind] : "role-brief";
  const cls = known ? `study-chat-avatar is-${kind}` : "study-chat-avatar is-other";
  const wrap = el("span", undefined, cls);
  wrap.setAttribute("aria-hidden", "true");
  wrap.append(icon(iconName, { size: 14, className: "study-chat-avatar-svg" }));
  return wrap;
}
// i18n-technical-end

function renderCompactTokenChip(live: StudyLiveState): HTMLSpanElement | null {
  const u = live?.usage;
  if (!u || (u.input_tokens == null && u.output_tokens == null)) return null;
  const input = Number(u.input_tokens || 0);
  const output = Number(u.output_tokens || 0);
  const cached = u.cached_input_tokens ?? u.cached_tokens;
  const reasoning = u.reasoning_output_tokens ?? u.reasoning_tokens;
  const total = input + output;
  const chip = el(
    "span",
    SimjectureI18n.live(() =>
      SimjectureI18n.t("workspace.studyLive.tokensSummary", {
        total: compactNumber(total),
      }),
    ),
    "study-live-tokens",
  );
  const details = live?.usage_details;
  const hasExtra = cached != null || reasoning != null;
  if (hasExtra) {
    SimjectureI18n.attribute(chip, "title", () => {
      const cachedText =
        details?.cache_usage_complete === false || cached == null ? "\u2014" : compactNumber(cached);
      const reasoningText =
        details?.reasoning_usage_complete === false || reasoning == null
          ? "\u2014"
          : compactNumber(reasoning);
      return SimjectureI18n.t("workspace.studyLive.tokensBreakdown", {
        input: compactNumber(input),
        output: compactNumber(output),
        cached: cachedText,
        reasoning: reasoningText,
      });
    });
  } else {
    SimjectureI18n.attribute(chip, "title", () =>
      SimjectureI18n.t("workspace.studyLive.tokensBreakdownBasic", {
        input: compactNumber(input),
        output: compactNumber(output),
      }),
    );
  }
  return chip;
}

function renderTimeChip(
  live: StudyLiveState,
  snap: StudySnapshotPayload,
  terminal: boolean,
): HTMLSpanElement | null {
  if (!terminal) {
    if (live?.remaining === null) {
      return el("span", SimjectureI18n.message("ui.unlimited-2"), "study-live-time");
    }
    if (typeof live?.remaining === "number") {
      const remaining = formatStudyDuration(live.remaining);
      const chip = el(
        "span",
        SimjectureI18n.message("workspace.studyLive.timeRemaining", { remaining }),
        "study-live-time",
      );
      const deadline =
        live.budget_control?.deadline ||
        snap?.snapshot?.deadline ||
        (live.remaining > 0 ? Date.now() / 1000 + live.remaining : null);
      if (deadline) {
        SimjectureI18n.attribute(chip, "title", () =>
          SimjectureI18n.t("workspace.studyLive.timeRemainingEnds", {
            remaining,
            ends: formatClock(deadline),
          }),
        );
      }
      return chip;
    }
    return null;
  }
  if (typeof live?.elapsed === "number" && live.elapsed > 0) {
    return el(
      "span",
      SimjectureI18n.message("workspace.studyLive.elapsedLabel", {
        elapsed: formatStudyDuration(live.elapsed),
      }),
      "study-live-time",
    );
  }
  return null;
}

export function renderSlimBar(ctx: StudyLiveContext, status: string): HTMLElement {
  const { study, data } = ctx;
  const snap = data?.snapshot || {};
  const live = data?.live || {};
  const terminal = isTerminalStudyStatus(status);

  const bar = el("header", undefined, "study-slim-bar");
  const pill = el("span", statusLabelUpper(status), "study-live-status-pill");
  pill.dataset.status = status;
  bar.append(pill);

  if (study.external_cli) {
    bar.append(
      el("span", SimjectureI18n.message("workspace.studyLive.cliBadge"), "study-live-chip study-live-cli-chip"),
    );
  }

  const timeChip = renderTimeChip(live, snap, terminal);
  if (timeChip) bar.append(timeChip);
  const tokenChip = renderCompactTokenChip(live);
  if (tokenChip) bar.append(tokenChip);
  return bar;
}

export function renderNowBar(live: StudyLiveState, status: string): HTMLDivElement {
  const info = live?.now || null;
  const isActive =
    info && typeof info.active === "boolean"
      ? info.active
      : isActiveStudyStatus(status);
  const bar = el("div", undefined, "study-live-now");
  bar.setAttribute("role", "status");
  const dot = el("span", undefined, "study-live-pulse");
  dot.dataset.active = String(isActive);
  dot.setAttribute("aria-hidden", "true");
  bar.append(
    dot,
    el("span", SimjectureI18n.message("workspace.studyLive.nowLabel"), "study-live-now-label"),
    el("span", resolveNowMessage(live, status), "study-live-now-text"),
  );
  const updated = info?.updated_at || live?.last_activity || live?.heartbeat;
  if (formatShortTime(updated)) {
    bar.append(
      el("time", SimjectureI18n.live(() => formatShortTime(updated)), "study-live-now-time"),
    );
  }
  return bar;
}

function renderStreamAlerts(live: StudyLiveState): HTMLDivElement | null {
  const items: HTMLElement[] = [];
  if (live?.provider_attention) {
    const alert = el("p", String(live.provider_attention), "study-live-alert");
    alert.setAttribute("role", "alert");
    items.push(alert);
  }
  if (live?.recorded_error) {
    const alert = el("p", String(live.recorded_error), "study-live-alert");
    alert.setAttribute("role", "alert");
    items.push(alert);
  }
  if (live?.background_review) {
    items.push(
      el(
        "p",
        SimjectureI18n.message("ui.director-reviewing-alongside-the-worker"),
        "field-help study-live-bg-note",
      ),
    );
  }
  if (!items.length) return null;
  const box = el("div", undefined, "study-live-alerts");
  box.append(...items);
  return box;
}

function renderMsgHead(
  senderKey: string,
  timestamp: unknown,
  extraBadge: HTMLElement | null,
  senderExtraCls?: string,
): HTMLDivElement {
  const head = el("div", undefined, "study-msg-head");
  const lead = el("div", undefined, "study-msg-head-lead");
  const senderCls = senderExtraCls ? `study-msg-sender ${senderExtraCls}` : "study-msg-sender";
  lead.append(el("span", SimjectureI18n.message(senderKey), senderCls));
  if (extraBadge) lead.append(extraBadge);
  head.append(lead);
  if (formatShortTime(timestamp)) {
    head.append(
      el("time", SimjectureI18n.live(() => formatShortTime(timestamp)), "study-msg-time"),
    );
  }
  return head;
}

function estimateBriefUnits(text: string): number {
  let units = 0;
  for (const ch of text) {
    units += /[\u1100-\u115f\u2e80-\ua4cf\uac00-\ud7a3\uf900-\ufaff\ufe10-\ufe6f\uff00-\uff60\uffe0-\uffe6]/.test(
      ch,
    )
      ? 2
      : 1;
  }
  return units;
}

function renderOpeningBrief(ctx: StudyLiveContext, uiState: CampaignUiState): HTMLElement {
  const { study, data } = ctx;
  const snap = data?.snapshot || {};
  const opening = el("section", undefined, "study-chat-row is-brief study-stream-opening");
  const bubble = el("div", undefined, "study-chat-bubble is-brief");
  bubble.append(
    renderMsgHead("workspace.studyLive.openingLabel", null, null, "study-opening-label"),
  );

  const body = el("div", undefined, "study-msg-body");
  const questionText = String(
    study.question || snap.hypothesis || study.campaign_id || study.campaign,
  );
  const lineCount = questionText.split("\n").length;
  const isLong = lineCount > 3 || estimateBriefUnits(questionText) > 260;
  const briefKey = `brief-${study.campaign}`;
  const expanded = uiState.openDetails.has(briefKey);
  const prose = el(
    "p",
    questionText,
    isLong && !expanded ? "study-opening-prose is-clamped" : "study-opening-prose",
  );
  body.append(prose);
  if (isLong) {
    const toggle = el(
      "button",
      SimjectureI18n.message(
        expanded ? "workspace.studyLive.showLess" : "workspace.studyLive.showMore",
      ),
      "study-brief-toggle",
    );
    toggle.type = "button";
    toggle.setAttribute("aria-expanded", String(expanded));
    toggle.onclick = () => {
      const nextExpanded = !uiState.openDetails.has(briefKey);
      if (nextExpanded) uiState.openDetails.add(briefKey);
      else uiState.openDetails.delete(briefKey);
      prose.classList.toggle("is-clamped", !nextExpanded);
      toggle.setAttribute("aria-expanded", String(nextExpanded));
      SimjectureI18n.content(
        toggle,
        SimjectureI18n.message(
          nextExpanded ? "workspace.studyLive.showLess" : "workspace.studyLive.showMore",
        ),
      );
    };
    body.append(toggle);
  }
  if (study.parent_campaign) {
    const parent = el(
      "a",
      SimjectureI18n.message("ui.continues-an-earlier-study"),
      "study-stream-parent-link",
    );
    parent.href = safeHref(`/monitor?campaign=${encodeURIComponent(study.parent_campaign)}`, "#");
    body.append(parent);
  }
  bubble.append(body);
  opening.append(roleAvatar("brief"), bubble);
  return opening;
}

function renderRunsPack(
  pack: TimelinePack,
  ctx: StudyLiveContext,
  rightSlots: StudyRightSlots | null,
): HTMLElement {
  const article = el("article", undefined, "study-msg-pack study-chat-row is-agent");
  article.dataset.packKind = "runs";
  const last = pack.items.at(-1);
  const count = pack.items.length;
  const { badgeStatus, onlyStatus, featured } = classifyRunsPack(pack.items);

  const statusPill = el(
    "span",
    count === 1
      ? SimjectureI18n.live(() =>
          sentenceCase(SimjectureI18n.label(onlyStatus, onlyStatus.replaceAll("_", " "))),
        )
      : SimjectureI18n.message("workspace.studyLive.packRunsCount", { count }),
    "study-live-badge",
  );
  statusPill.dataset.status = badgeStatus;

  const bubble = el("div", undefined, "study-chat-bubble is-agent");
  bubble.append(
    renderMsgHead(
      "workspace.studyLive.senderAgent",
      last?.timestamp || last?.data?.started_at || last?.data?.created_at,
      statusPill,
    ),
  );

  const body = el("div", undefined, "study-msg-body");
  if (featured.length) {
    body.append(
      el(
        "p",
        SimjectureI18n.live(() =>
          featured
            .map((it) => {
              const exp = (it.data || {}) as Record<string, unknown>;
              const title = truncateText(
                exp.purpose || it.title || exp.key || exp.id || "",
                count === 1 ? 140 : 88,
              );
              const st = String(exp.status || it.status || "");
              if (count > 1 && ANNOTATED_RUN_STATUSES.has(st)) {
                return `${title} (${SimjectureI18n.label(st, st.replaceAll("_", " "))})`;
              }
              return title;
            })
            .filter(Boolean)
            .join(" \u00b7 "),
        ),
        "study-bubble-headline",
      ),
    );
  }

  const actions = el("div", undefined, "study-pack-actions");
  const openBtn = el(
    "button",
    SimjectureI18n.message("workspace.studyLive.viewInSimulations"),
    "study-pack-link",
  );
  openBtn.type = "button";
  openBtn.dataset.openRight = "simulations";
  openBtn.onclick = () => openRightTab(rightSlots, "simulations", ctx);
  actions.append(openBtn);
  body.append(actions);

  bubble.append(body);
  article.append(roleAvatar("agent"), bubble);
  return article;
}

function buildSwarmStatusBadge(
  stats: ReturnType<typeof computeSwarmPackStats>,
  importOnly: boolean,
): HTMLSpanElement | null {
  if (importOnly) {
    const b = el(
      "span",
      SimjectureI18n.live(() => sentenceCase(SimjectureI18n.label("verified", "verified"))),
      "study-live-badge",
    );
    b.dataset.status = "verified";
    return b;
  }
  const { total, done, active, stoppedCount, failedCount, badgeStatus } = stats;
  if (!total) return null;
  const badge = el(
    "span",
    SimjectureI18n.live(() => {
      const parts: string[] = [];
      if (active > 0) parts.push(SimjectureI18n.t("workspace.studyLive.swarmActiveCount", { count: active }));
      if (stoppedCount > 0) parts.push(SimjectureI18n.t("workspace.studyLive.swarmStoppedCount", { count: stoppedCount }));
      if (failedCount > 0) parts.push(SimjectureI18n.t("workspace.studyLive.swarmFailedCount", { count: failedCount }));
      if (parts.length) return parts.join(" \u00b7 ");
      if (done >= total) return sentenceCase(SimjectureI18n.label("completed", "completed"));
      return SimjectureI18n.t("workspace.swarm.progressPill", { done, total });
    }),
    "study-live-badge",
  );
  badge.dataset.status = badgeStatus;
  return badge;
}

function renderSwarmPack(
  pack: TimelinePack,
  ctx: StudyLiveContext,
  uiState: CampaignUiState,
  rightSlots: StudyRightSlots | null,
): HTMLElement {
  const liveSwarm = ctx.data?.live?.swarm || {};
  const swarms: StudySwarmRecord[] = liveSwarm.swarms || [];
  const swarmId =
    pack.swarmId ||
    pack.items
      .map((it) => (typeof it.data?.swarm_id === "string" ? it.data.swarm_id : ""))
      .find(Boolean) ||
    null;
  const lifecycleItem = pack.items.find((it) => it.kind === "swarm_event") || null;
  const importItems = pack.items.filter((it) => it.kind === "swarm_import");
  const firstImp = (importItems[0]?.data || null) as StudySwarmImport | null;
  const matchedByWorker =
    !swarmId && firstImp && (firstImp.worker_id || firstImp.worker_name)
      ? swarms.find((s) =>
          (s.members || []).some(
            (m) =>
              (firstImp.worker_id && m.id === firstImp.worker_id) ||
              (firstImp.worker_name && m.name === firstImp.worker_name),
          ),
        ) || null
      : null;
  const matched =
    (swarmId && swarms.find((s) => s.id === swarmId)) ||
    matchedByWorker ||
    (lifecycleItem ? findActiveSwarm(liveSwarm, uiState.selectedSwarmId) || swarms[0] || null : null);

  const rawCounts =
    matched?.counts ||
    (lifecycleItem?.data?.counts as StudySwarmRecord["counts"]) ||
    (lifecycleItem ? liveSwarm.counts : null) ||
    null;
  const members = matched?.members || [];
  const stats = computeSwarmPackStats(rawCounts, members);
  const importOnly = !lifecycleItem && importItems.length > 0;

  const article = el("article", undefined, "study-msg-pack study-chat-row is-swarm");
  article.dataset.packKind = "swarm";
  const last = pack.items.at(-1);
  const bubble = el("div", undefined, "study-chat-bubble is-swarm");
  bubble.append(
    renderMsgHead(
      "workspace.studyLive.senderSwarm",
      last?.timestamp || last?.data?.timestamp || last?.data?.imported_at,
      buildSwarmStatusBadge(stats, importOnly),
    ),
  );

  const body = el("div", undefined, "study-msg-body");
  if (importOnly) {
    const imp = (importItems[0].data || {}) as StudySwarmImport;
    body.append(
      el(
        "p",
        SimjectureI18n.message("workspace.studyLive.swarmImportTitle", {
          artifact: imp.artifact || "",
          destination: imp.destination || "",
        }),
        "study-bubble-headline",
      ),
    );
    if (importItems.length > 1) {
      const extraCount = Math.max(0, importItems.length - 3);
      body.append(
        el(
          "p",
          SimjectureI18n.live(() => {
            const itemsText = importItems
              .slice(1, 3)
              .map((x) => {
                const d = (x.data || {}) as StudySwarmImport;
                return SimjectureI18n.t("workspace.studyLive.swarmImportTitle", {
                  artifact: d.artifact || "",
                  destination: d.destination || "",
                });
              })
              .join(" \u00b7 ");
            return extraCount > 0 ? `${itemsText} \u00b7 +${extraCount}` : itemsText;
          }),
          "study-pack-highlights",
        ),
      );
    }
  } else {
    body.append(
      el(
        "p",
        SimjectureI18n.live(() => {
          const titleText =
            matched?.title ||
            pack.items
              .map((it) => (typeof it.data?.swarm_title === "string" ? it.data.swarm_title : ""))
              .find(Boolean) ||
            swarmId ||
            SimjectureI18n.t("workspace.swarm.defaultTitle");
          if (stats.total > 0) {
            return `${titleText} \u00b7 ${SimjectureI18n.t("workspace.swarm.progressPill", {
              done: stats.done,
              total: stats.total,
            })}`;
          }
          return String(titleText);
        }),
        "study-bubble-headline",
      ),
    );
    if (stats.total > 0) {
      const ratio = Math.max(0, Math.min(1, stats.done / stats.total));
      const track = el(
        "div",
        undefined,
        stats.active > 0 ? "study-swarm-progress is-running" : "study-swarm-progress",
      );
      track.setAttribute("role", "progressbar");
      track.setAttribute("aria-valuenow", String(stats.done));
      track.setAttribute("aria-valuemin", "0");
      track.setAttribute("aria-valuemax", String(stats.total));
      SimjectureI18n.attribute(track, "aria-label", () =>
        SimjectureI18n.t("workspace.swarm.progressPill", {
          done: stats.done,
          total: stats.total,
        }),
      );
      const fill = el(
        "span",
        undefined,
        ratio === 0 && stats.active > 0 ? "study-swarm-progress-fill is-zero" : "study-swarm-progress-fill",
      );
      fill.style.setProperty("--progress", String(ratio));
      track.append(fill);
      body.append(track);
    }
    if (importItems.length) {
      const extraCount = Math.max(0, importItems.length - 2);
      body.append(
        el(
          "p",
          SimjectureI18n.live(() => {
            const itemsText = importItems
              .slice(0, 2)
              .map((x) => {
                const d = (x.data || {}) as StudySwarmImport;
                return `${SimjectureI18n.t("workspace.studyLive.swarmImportTitle", {
                  artifact: d.artifact || "",
                  destination: d.destination || "",
                })} (${SimjectureI18n.label("verified", "verified")})`;
              })
              .join(" \u00b7 ");
            return extraCount > 0 ? `${itemsText} \u00b7 +${extraCount}` : itemsText;
          }),
          "study-pack-highlights",
        ),
      );
    }
  }

  if (hasSwarmSurface(ctx.data?.live, ctx.hosted)) {
    const actions = el("div", undefined, "study-pack-actions");
    const openBtn = el(
      "button",
      SimjectureI18n.message("workspace.studyLive.inspectSwarmSidebar"),
      "study-pack-link",
    );
    openBtn.type = "button";
    openBtn.dataset.openRight = "swarm";
    openBtn.onclick = () => {
      if (matched?.id || swarmId) uiState.selectedSwarmId = matched?.id || swarmId;
      uiState.swarmTab = "agents";
      uiState.slotSigs.swarmSig = "";
      openRightTab(rightSlots, "swarm", ctx);
    };
    actions.append(openBtn);
    body.append(actions);
  }

  bubble.append(body);
  article.append(roleAvatar("swarm"), bubble);
  return article;
}

function renderDirectorDetailsBody(
  d: StudyDirectorDecision,
  fullRationale: string,
  headline: string,
): HTMLDivElement {
  const inner = el("div", undefined, "study-bubble-details-body");
  if (fullRationale && fullRationale.replace(/\s+/g, " ") !== headline) {
    inner.append(el("p", fullRationale, "study-live-event-body"));
  }
  if (d.budget_feasibility || d.scientific_feasibility) {
    const badges = el("div", undefined, "study-director-badges");
    badges.append(
      el(
        "span",
        SimjectureI18n.live(() =>
          SimjectureI18n.t("ui.budget-science", {
            p0: SimjectureI18n.t("ui.director"),
            p1: feasibilityLabel(d.budget_feasibility),
            p2: feasibilityLabel(d.scientific_feasibility),
          }),
        ),
        "study-live-chip",
      ),
    );
    inner.append(badges);
  }
  if ((d.swarm_control_actions || []).length) {
    const chips = el("div", undefined, "study-live-chips");
    for (const act of d.swarm_control_actions || []) {
      chips.append(
        el(
          "span",
          SimjectureI18n.live(
            () =>
              SimjectureI18n.t("monitor.directorSwarmAction", {
                target: act.worker_id || act.swarm_id || SimjectureI18n.t("workspace.swarm.tab"),
                status: SimjectureI18n.label(
                  act.status || "stopped",
                  String(act.status || "stopped").replaceAll("_", " "),
                ),
              }) + (act.error ? ` \u00b7 ${act.error}` : ""),
          ),
          "study-live-chip study-live-chip-warn",
        ),
      );
    }
    inner.append(chips);
  }
  for (const act of d.control_actions || []) {
    inner.append(
      el(
        "p",
        SimjectureI18n.live(() =>
          SimjectureI18n.t("ui.stop-requested-partial-data-retained-when-available", {
            p0: act.experiment || "",
            p1: SimjectureI18n.label(act.status, String(act.status || "").replaceAll("_", " ")),
            p2: act.cancellation_confirmed
              ? SimjectureI18n.t("ui.stop-confirmed")
              : SimjectureI18n.t("ui.awaiting-confirmation"),
            p3: act.error ? SimjectureI18n.t("ui.recorded-control-error", { p0: act.error }) : "",
          }),
        ),
        "study-live-event-sub",
      ),
    );
  }
  if (d.next_action) {
    inner.append(
      el("p", SimjectureI18n.message("ui.next-action", { p0: d.next_action }), "study-live-event-sub"),
    );
  }
  if (d.acknowledgement) {
    const ack = d.acknowledgement;
    inner.append(
      el(
        "p",
        SimjectureI18n.live(
          () =>
            SimjectureI18n.t("workspace.studyLive.directorAck", {
              response: SimjectureI18n.label(
                ack.response,
                String(ack.response ?? "").replaceAll("_", " "),
              ),
            }) + (ack.reason ? ` \u2014 ${ack.reason}` : ""),
        ),
        "study-live-event-ack",
      ),
    );
  }
  return inner;
}

function renderDirectorPack(item: StudyTimelineItem, uiState: CampaignUiState): HTMLElement {
  const d = (item.data || {}) as StudyDirectorDecision;
  const badgeSpec = resolveDirectorDecision(d.decision || item.status || "continue");
  const article = el("article", undefined, "study-msg-pack study-chat-row is-director");
  article.dataset.packKind = "director";

  const decBadge = el("span", SimjectureI18n.message(badgeSpec.key), "study-live-badge");
  decBadge.dataset.status = badgeSpec.status;

  const bubble = el("div", undefined, "study-chat-bubble is-director");
  bubble.append(
    renderMsgHead("workspace.studyLive.senderDirector", item.timestamp || d.created_at, decBadge),
  );

  const body = el("div", undefined, "study-msg-body");
  const fullRationale = String(d.rationale || "").trim();
  const headline = extractFirstSentence(fullRationale || d.next_action || "", 150);
  if (headline) body.append(el("p", headline, "study-bubble-headline"));

  const detailsBody = renderDirectorDetailsBody(d, fullRationale, headline);
  if (detailsBody.childElementCount) {
    const stopCount = (d.swarm_control_actions || []).length + (d.control_actions || []).length;
    const detailId = String(d.id || item.id || d.created_at || item.timestamp || "0");
    const details = bindDisclosureState(
      el("details", undefined, "study-bubble-details"),
      `director:${detailId}`,
      uiState,
    );
    const summary = el("summary", undefined, "study-bubble-details-summary");
    summary.append(
      icon("chevron-right", { size: 12 }),
      el(
        "span",
        stopCount > 0
          ? SimjectureI18n.message("workspace.studyLive.directorDetailsStops", { count: stopCount })
          : SimjectureI18n.message("workspace.studyLive.directorDetails"),
      ),
    );
    details.append(summary, detailsBody);
    body.append(details);
  }

  bubble.append(body);
  article.append(roleAvatar("director"), bubble);
  return article;
}

function renderGuidancePack(item: StudyTimelineItem): HTMLElement {
  const g = (item.data || {}) as Record<string, unknown>;
  const applied = Boolean(g.delivered_at || item.status === "applied");
  const article = el("article", undefined, "study-msg-pack study-chat-row is-user");
  article.dataset.packKind = "guidance";
  const badge = el(
    "span",
    SimjectureI18n.message(
      applied ? "workspace.studyLive.guidanceApplied" : "workspace.studyLive.guidanceQueued",
    ),
    "study-live-badge",
  );
  badge.dataset.status = applied ? "applied" : "queued";
  const bubble = el("div", undefined, "study-chat-bubble is-user");
  bubble.append(renderMsgHead("workspace.studyLive.senderYou", item.timestamp || g.created_at, badge));
  const body = el("div", undefined, "study-msg-body");
  const msg = String(g.message || item.title || item.summary || "");
  if (msg) body.append(el("p", msg, "study-guidance-body"));
  bubble.append(body);
  article.append(bubble);
  return article;
}

function renderFinishedPack(
  ctx: StudyLiveContext,
  uiState: CampaignUiState,
  status: string,
  rightSlots: StudyRightSlots | null,
): HTMLElement {
  const { study, data, project, readonly } = ctx;
  const campaign = study.campaign;
  const report = data?.report || {};
  const verdicts = (report.reviews || []).filter((r) => Boolean(r?.verdict));
  const hasApproved = verdicts.some((r) => r.verdict?.decision === "approved");
  const showAccepted = hasApproved && status === "completed";

  const article = el("article", undefined, "study-msg-pack study-chat-row is-finished");
  article.dataset.packKind = "finished";
  const bubble = el("div", undefined, "study-chat-bubble is-finished");
  bubble.dataset.status = status;

  const head = el("div", undefined, "study-msg-head");
  const lead = el("div", undefined, "study-msg-head-lead");
  const dot = el("span", undefined, "study-finished-dot");
  dot.dataset.status = showAccepted ? "completed" : status;
  dot.setAttribute("aria-hidden", "true");
  const pill = el(
    "span",
    showAccepted
      ? SimjectureI18n.message("ui.accepted")
      : SimjectureI18n.live(() => sentenceCase(SimjectureI18n.label(status, status.replaceAll("_", " ")))),
    "study-live-badge",
  );
  pill.dataset.status = showAccepted ? "completed" : status;
  lead.append(
    dot,
    el(
      "strong",
      SimjectureI18n.message(
        status === "completed"
          ? "ui.all-model-actions-have-ended"
          : "ui.study-stopped-before-an-accepted-outcome-the-report-records-the-part",
      ),
      "study-live-finished-label",
    ),
    pill,
  );
  head.append(lead);
  bubble.append(head);

  const body = el("div", undefined, "study-msg-body");
  if (verdicts.length) {
    const vBox = el("div", undefined, "study-live-verdicts");
    for (const review of verdicts) {
      const v = review.verdict;
      if (!v) continue;
      vBox.append(
        el(
          "p",
          SimjectureI18n.live(() => {
            const decisionText =
              v.decision === "approved"
                ? SimjectureI18n.t("ui.accepted")
                : SimjectureI18n.t("ui.more-evidence-needed");
            const dispositionRaw = String(v.disposition || "").trim();
            const rationale = String(v.rationale || "").trim();
            if (dispositionRaw) {
              return SimjectureI18n.t("workspace.reviewVerdictSummary", {
                decision: decisionText,
                disposition: SimjectureI18n.label(dispositionRaw, dispositionRaw.replaceAll("_", " ")),
                rationale,
              });
            }
            return rationale ? `${decisionText}: ${rationale}` : decisionText;
          }),
          "study-live-verdict",
        ),
      );
    }
    body.append(vBox);
  }

  if (data?.results) {
    const preview = summarizeMarkdownPreview(data.results, 280);
    if (preview) body.append(el("p", preview, "study-finished-results-preview"));
  }

  const row = el("div", undefined, "study-live-finished-row");
  const returnLink = el(
    "a",
    SimjectureI18n.live(() =>
      study.report_turn
        ? SimjectureI18n.t("ui.read-the-agent-s-explanation-in-conversation")
        : SimjectureI18n.t("ui.return-to-the-conversation"),
    ),
    "secondary study-live-return-link",
  );
  const defaultProjectHref =
    "#" +
    new URLSearchParams({
      project: project?.id || "",
      view: "interactive",
      study: study.campaign,
      ...(study.report_turn ? { turn: study.report_turn } : {}),
    }).toString();
  returnLink.href = safeHref(ctx.projectHref, defaultProjectHref);
  row.append(returnLink);

  if (!study.explain_on_finish && !study.report_turn) {
    const explainBtn = el(
      "button",
      SimjectureI18n.message("ui.explain-in-conversation"),
      "secondary study-live-explain-btn",
    );
    explainBtn.type = "button";
    explainBtn.disabled = Boolean(readonly);
    explainBtn.onclick = () => {
      void ctx.onExplain?.(explainBtn, study);
    };
    row.append(explainBtn);
  }

  const detailsBtn = el("button", undefined, "study-pack-link study-finished-details-link");
  detailsBtn.type = "button";
  detailsBtn.dataset.openRight = "study";
  detailsBtn.append(
    el("span", SimjectureI18n.message("ui.study-details")),
    icon("arrow-right", { size: 12 }),
  );
  detailsBtn.onclick = () => {
    uiState.openDetails.add(`results-${campaign}`);
    uiState.slotSigs.studySig = "";
    openRightTab(rightSlots, "study", ctx);
  };
  row.append(detailsBtn);

  body.append(row);
  bubble.append(body);
  article.append(bubble);
  return article;
}

export function renderCenterStream(
  ctx: StudyLiveContext,
  uiState: CampaignUiState,
  status: string,
  items: readonly StudyTimelineItem[],
  rightSlots: StudyRightSlots | null,
): DocumentFragment {
  const live = ctx.data?.live || {};
  const terminal = isTerminalStudyStatus(status);
  const frag = document.createDocumentFragment();
  const feed = el("div", undefined, "study-stream-feed");

  feed.append(renderOpeningBrief(ctx, uiState));

  if (!items.length && !terminal) {
    feed.append(
      el("p", SimjectureI18n.message("workspace.studyLive.streamEmpty"), "field-help study-live-empty"),
    );
  } else {
    for (const pack of packTimelineItems(items)) {
      if (pack.packKind === "runs") {
        feed.append(renderRunsPack(pack, ctx, rightSlots));
      } else if (pack.packKind === "swarm") {
        feed.append(renderSwarmPack(pack, ctx, uiState, rightSlots));
      } else if (pack.packKind === "director") {
        feed.append(renderDirectorPack(pack.items[0], uiState));
      } else if (pack.packKind === "guidance") {
        feed.append(renderGuidancePack(pack.items[0]));
      } else {
        const item = pack.items[0];
        const card = el("article", undefined, "study-msg-pack study-chat-row is-other");
        card.dataset.packKind = "other";
        const bubble = el("div", undefined, "study-chat-bubble is-other");
        const body = el("div", undefined, "study-msg-body");
        body.append(el("strong", String(item.title || item.kind || ""), "study-bubble-headline"));
        if (item.summary) body.append(el("p", String(item.summary), "study-live-event-body"));
        bubble.append(body);
        card.append(roleAvatar("other"), bubble);
        feed.append(card);
      }
    }
  }

  if (terminal) {
    feed.append(renderFinishedPack(ctx, uiState, status, rightSlots));
  }

  frag.append(feed);
  const alerts = renderStreamAlerts(live);
  if (alerts) frag.append(alerts);
  if (!terminal) frag.append(renderNowBar(live, status));
  return frag;
}
