import {
  artifactHref,
  bindInlineStudyFileLink,
  el,
  fetchExperimentConsole,
  formatShortTime,
  formatStudyDuration,
  needsConsoleRevalidation,
  parseTimestampMs,
  statusLabel,
  triggerSlotRender,
} from "./state.ts";
import type {
  CampaignUiState,
  ConsoleCacheEntry,
  LiveExperiment,
  StudyArtifactRef,
  StudyLiveContext,
  StudyLiveState,
  StudyRightSlots,
} from "./types.ts";

export function collectExperiments(live: StudyLiveState | null | undefined): LiveExperiment[] {
  let list: LiveExperiment[] = Array.isArray(live?.experiments) ? [...live.experiments] : [];
  if (!list.length && Array.isArray(live?.timeline)) {
    list = live.timeline
      .filter((item) => item.kind === "experiment")
      .map((item) => ({
        id:
          (typeof item.data?.id === "string" ? item.data.id : "") ||
          String(item.id || "").replace(/^exp:/, ""),
        ...((item.data || {}) as LiveExperiment),
      }));
  }
  return list
    .map((exp, idx) => ({
      exp,
      idx,
      ms: parseTimestampMs(exp.started_at || exp.created_at || exp.finished_at) ?? 0,
    }))
    .sort((a, b) => (b.ms !== a.ms ? b.ms - a.ms : b.idx - a.idx))
    .map((x) => x.exp);
}

export function renderArtifactLinks(
  campaign: string,
  artifacts: readonly StudyArtifactRef[] | null | undefined,
  fmtBytes: (n: number) => string,
  rightSlots?: StudyRightSlots | null,
  ctx?: StudyLiveContext | null,
): HTMLDivElement | null {
  if (!artifacts?.length) return null;
  const box = el("div", undefined, "study-live-artifacts");
  for (const art of artifacts) {
    if (!art || typeof art !== "object") continue;
    const path =
      typeof art.path === "string" ? art.path : typeof art.name === "string" ? art.name : "";
    if (!path) continue;
    const name = typeof art.name === "string" && art.name ? art.name : path;
    const label = art.bytes != null ? `${name} (${fmtBytes(art.bytes)})` : name;
    const link = el("a", label, "study-live-artifact-link");
    link.href = artifactHref(campaign, path);
    link.target = "_blank";
    link.rel = "noopener noreferrer";
    bindInlineStudyFileLink(link, campaign, path, rightSlots, ctx);
    box.append(link);
  }
  return box.childElementCount ? box : null;
}

function populateConsoleBox(
  box: HTMLElement,
  cached: ConsoleCacheEntry | undefined,
  fmtBytes: (n: number) => string,
): void {
  const prevPre = box.querySelector(".study-live-console-pre") as HTMLElement | null;
  const prevTop = prevPre?.scrollTop || 0;
  const prevLeft = prevPre?.scrollLeft || 0;

  box.replaceChildren();
  if (!cached || cached.loading) {
    box.append(el("p", SimjectureI18n.message("ui.loading-the-bounded-console-record"), "field-help"));
    return;
  }
  if (cached.error) {
    box.append(
      el(
        "p",
        SimjectureI18n.message("ui.execution-console-unavailable", { p0: cached.error }),
        "study-live-event-error",
      ),
    );
    return;
  }
  const text =
    cached.data?.console_excerpt ||
    [cached.data?.stdout, cached.data?.stderr].filter(Boolean).join("\n");
  if (cached.data?.truncated) {
    box.append(
      el(
        "p",
        SimjectureI18n.message("workspace.studyLive.consoleTruncated", {
          stdout: fmtBytes(cached.data.stdout_bytes || 0),
          stderr: fmtBytes(cached.data.stderr_bytes || 0),
        }),
        "field-help study-live-console-meta",
      ),
    );
  }
  if (text) {
    const pre = el("pre", undefined, "study-live-console-pre");
    pre.textContent = text;
    box.append(pre);
    if (prevTop) pre.scrollTop = prevTop;
    if (prevLeft) pre.scrollLeft = prevLeft;
  } else {
    box.append(
      el(
        "p",
        SimjectureI18n.message("ui.no-console-excerpt-was-retained-for-this-execution"),
        "field-help",
      ),
    );
  }
}

export function patchRunConsoleInSlot(
  slotHost: HTMLElement | null | undefined,
  campaign: string,
  expId: string,
  ctx: StudyLiveContext,
  uiState: CampaignUiState,
  fmtBytes: (n: number) => string,
  rightSlots: StudyRightSlots | null,
): boolean {
  if (!slotHost) return false;
  const detail = slotHost.querySelector(
    `.study-run-detail[data-experiment-id="${CSS.escape ? CSS.escape(expId) : expId}"]`,
  ) as HTMLElement | null;
  if (!detail) return false;
  const cached = uiState.consoleCache.get(expId);
  const box = detail.querySelector(":scope > .study-live-console-box") as HTMLElement | null;
  if (!box) return false;
  populateConsoleBox(box, cached, fmtBytes);

  const cachedArtifacts = cached?.data?.artifacts;
  if (cachedArtifacts?.length && !detail.querySelector(":scope > .study-live-artifacts")) {
    const artEl = renderArtifactLinks(campaign, cachedArtifacts, fmtBytes, rightSlots, ctx);
    if (artEl) detail.insertBefore(artEl, box);
  }
  return true;
}

export function renderRunDetail(
  exp: LiveExperiment,
  ctx: StudyLiveContext,
  uiState: CampaignUiState,
  fmtBytes: (n: number) => string,
  rightSlots: StudyRightSlots | null,
): HTMLDivElement {
  const campaign = ctx.study.campaign;
  const expId = String(exp.id || "");
  const expStatus = String(exp.status || "queued");
  const detail = el("div", undefined, "study-run-detail");
  detail.dataset.experimentId = expId;

  const head = el("div", undefined, "study-run-detail-head");
  head.append(el("h4", String(exp.purpose || exp.key || expId), "study-run-detail-title"));
  const badge = el("span", statusLabel(expStatus), "study-live-badge");
  badge.dataset.status = expStatus;
  head.append(badge);
  detail.append(head);

  const chips = el("div", undefined, "study-live-chips");
  const returncode = exp.returncode ?? exp.execution?.returncode;
  const elapsed = exp.elapsed_seconds ?? exp.execution?.wall_seconds;
  if (exp.stage) chips.append(el("span", statusLabel(exp.stage), "study-live-chip"));
  if (returncode != null) {
    chips.append(
      el(
        "span",
        SimjectureI18n.message("workspace.studyLive.exitCode", { code: returncode }),
        "study-live-chip",
      ),
    );
  }
  if (elapsed != null) {
    chips.append(el("span", formatStudyDuration(elapsed), "study-live-chip"));
  }
  if (exp.machine) chips.append(el("span", String(exp.machine), "study-live-chip"));
  if (chips.childElementCount) detail.append(chips);

  const actions = el("div", undefined, "study-run-detail-actions");
  const refreshBtn = el(
    "button",
    SimjectureI18n.message("workspace.studyLive.refreshConsole"),
    "quiet study-live-console-refresh",
  );
  refreshBtn.type = "button";
  refreshBtn.onclick = () => {
    void fetchExperimentConsole(campaign, expId, ctx, true, exp);
  };
  actions.append(refreshBtn);
  detail.append(actions);

  if (exp.command) {
    const cmd = el("code", String(exp.command), "study-live-cmd");
    cmd.title = String(exp.command);
    detail.append(cmd);
  }
  if (exp.error) {
    detail.append(el("p", String(exp.error), "study-live-event-error"));
  }
  if (exp.outputs && typeof exp.outputs === "object" && !Array.isArray(exp.outputs)) {
    const entries = Object.entries(exp.outputs).slice(0, 8);
    if (entries.length) {
      const outBox = el("div", undefined, "study-live-outputs");
      for (const [k, v] of entries) {
        const val = v != null && typeof v === "object" ? JSON.stringify(v) : String(v ?? "");
        outBox.append(el("span", `${k}=${val}`, "study-live-output-chip"));
      }
      detail.append(outBox);
    }
  }

  const cached = uiState.consoleCache.get(expId);
  if (expId && needsConsoleRevalidation(cached, exp)) {
    void fetchExperimentConsole(campaign, expId, ctx, false, exp);
  }
  const latestCached = uiState.consoleCache.get(expId);
  const artifacts = exp.artifacts?.length ? exp.artifacts : latestCached?.data?.artifacts || [];
  const artEl = renderArtifactLinks(campaign, artifacts, fmtBytes, rightSlots, ctx);
  if (artEl) detail.append(artEl);

  const box = el("div", undefined, "study-live-console-box");
  populateConsoleBox(box, latestCached, fmtBytes);
  detail.append(box);
  return detail;
}

export function renderInspectorRuns(
  ctx: StudyLiveContext,
  uiState: CampaignUiState,
  experiments: readonly LiveExperiment[],
  fmtBytes: (n: number) => string,
  rightSlots: StudyRightSlots | null,
): HTMLElement {
  const campaign = ctx.study.campaign;
  const section = el("section", undefined, "study-inspector-runs");
  if (!experiments.length) {
    section.append(
      el("p", SimjectureI18n.message("workspace.studyLive.runsEmpty"), "field-help study-live-empty"),
    );
    return section;
  }

  const selectedExp =
    experiments.find((e) => String(e.id || "") === uiState.selectedExperimentId) || null;
  const list = el(
    "div",
    undefined,
    selectedExp ? "study-runs-list has-selection" : "study-runs-list",
  );

  for (const exp of experiments) {
    const expId = String(exp.id || "");
    const expStatus = String(exp.status || "queued");
    const isSelected = Boolean(selectedExp && expId === uiState.selectedExperimentId);
    const row = el("button", undefined, isSelected ? "study-run-row is-selected" : "study-run-row");
    row.type = "button";
    row.dataset.experimentId = expId;
    row.dataset.status = expStatus;
    row.setAttribute("aria-pressed", String(isSelected));

    const top = el("div", undefined, "study-run-row-top");
    const dot = el("span", undefined, "study-run-dot");
    dot.dataset.status = expStatus;
    dot.setAttribute("aria-hidden", "true");
    const badge = el("span", statusLabel(expStatus), "study-live-badge");
    badge.dataset.status = expStatus;
    top.append(
      dot,
      el("span", String(exp.purpose || exp.key || expId), "study-run-row-title"),
      badge,
    );
    row.append(top);

    const meta = el("div", undefined, "study-run-row-meta");
    const returncode = exp.returncode ?? exp.execution?.returncode;
    const elapsed = exp.elapsed_seconds ?? exp.execution?.wall_seconds;
    if (exp.stage) meta.append(el("span", statusLabel(exp.stage)));
    if (returncode != null) {
      meta.append(
        el("span", SimjectureI18n.message("workspace.studyLive.exitCode", { code: returncode })),
      );
    }
    if (elapsed != null) meta.append(el("span", formatStudyDuration(elapsed)));
    const stampSource = exp.started_at || exp.created_at;
    if (formatShortTime(stampSource)) {
      meta.append(el("time", SimjectureI18n.live(() => formatShortTime(stampSource))));
    }
    if (meta.childElementCount) row.append(meta);

    row.onclick = () => {
      uiState.selectedExperimentId = expId;
      uiState.slotSigs.runsSig = "";
      triggerSlotRender(campaign, "simulations");
      void fetchExperimentConsole(campaign, expId, ctx, false, exp);
    };
    list.append(row);
  }
  section.append(list);

  if (selectedExp) {
    section.append(renderRunDetail(selectedExp, ctx, uiState, fmtBytes, rightSlots));
  } else {
    const emptyDetail = el("div", undefined, "study-run-detail study-run-detail-empty");
    emptyDetail.append(
      el(
        "p",
        SimjectureI18n.message("workspace.studyLive.runsSelectPrompt"),
        "field-help study-runs-prompt",
      ),
    );
    section.append(emptyDetail);
  }
  return section;
}
