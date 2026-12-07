import { scrollIntoViewSafe } from "../shared/motion.ts";
import {
  closeComposerAutocomplete,
  patchComposerFeedbackInHost,
  syncComposerSlot,
} from "./composer.ts";
import {
  collectExperiments,
  patchRunConsoleInSlot,
  renderInspectorRuns,
} from "./inspector-runs.ts";
import { renderInspectorStudy } from "./inspector-study.ts";
import { renderInspectorSwarm } from "./inspector-swarm.ts";
import {
  AUTO_SCROLL_THRESHOLD_PX,
  cleanupCampaignConsoleCache,
  computeHeaderSig,
  computeRunsSig,
  computeStreamSig,
  computeStudySig,
  computeSwarmSig,
  el,
  ensureGlobalListeners,
  fetchExperimentConsole,
  formatBytes,
  formatClock,
  formatShortTime,
  formatStudyDuration,
  getCampaignState,
  isTerminalStudyStatus,
  mountedContainers,
  openRightTab,
  pruneDisconnectedContainers,
  registerUpdateHandlers,
  resetCampaignSigs,
  stateByCampaign,
} from "./state.ts";
import { renderCenterStream, renderSlimBar } from "./stream-view.ts";
import { collectTimelineItems } from "./timeline.ts";
import type {
  CampaignUiState,
  MountedRecord,
  StudyLiveApi,
  StudyLiveContext,
  StudyRightSlots,
  StudySlotName,
  StudySyncPatch,
} from "./types.ts";

export interface SlotRenderDecision {
  skip: boolean;
  markDirty: boolean;
}

export function shouldSkipSlotRender(
  nextSig: string,
  prevSig: string,
  isActive: boolean,
  hasMountedRoot: boolean,
  isDirty: boolean,
): SlotRenderDecision {
  if (!isActive) {
    const changed = !hasMountedRoot || nextSig !== prevSig;
    return { skip: true, markDirty: changed || isDirty };
  }
  if (hasMountedRoot && !isDirty && nextSig === prevSig) {
    return { skip: true, markDirty: false };
  }
  return { skip: false, markDirty: false };
}

function isElementNode(value: unknown): value is Element {
  return typeof Element !== "undefined" && value instanceof Element;
}

function resolveStudyStatus(ctx: StudyLiveContext): string {
  const data = ctx.data || {};
  const snap = data.snapshot || {};
  const report = data.report || {};
  const raw = snap.snapshot || {};
  const live = data.live || {};
  return String(live.status || raw.phase || report.status || "starting");
}

function resolveFormatBytes(ctx: StudyLiveContext): (n: number) => string {
  return typeof ctx.formatBytes === "function" ? ctx.formatBytes : formatBytes;
}

function isSlotActive(host: HTMLElement | null | undefined, slotName: StudySlotName): boolean {
  if (!host) return false;
  const panel = host.closest?.("wa-tab-panel") as HTMLElement | null;
  if (!panel) return true;
  const group = panel.closest?.("wa-tab-group") as (HTMLElement & { active?: string }) | null;
  const activeName = group?.active || group?.getAttribute?.("active") || "";
  if (activeName) return activeName === slotName;
  return panel.hasAttribute("active");
}

function hasFocusedSelect(host: HTMLElement): boolean {
  if (typeof document === "undefined") return false;
  const active = document.activeElement;
  return Boolean(active && active.matches("select") && host.contains(active));
}

interface ScrollSnapshot {
  top: number;
  left: number;
}

function captureScroll(node: Element | null | undefined): ScrollSnapshot {
  return { top: node?.scrollTop || 0, left: node?.scrollLeft || 0 };
}

function restoreScroll(node: Element | null | undefined, snap: ScrollSnapshot | undefined): void {
  if (!node || !snap) return;
  if (snap.top) node.scrollTop = snap.top;
  if (snap.left) node.scrollLeft = snap.left;
}

function mountRightSlot(
  host: HTMLElement | null | undefined,
  slotName: StudySlotName,
  campaign: string,
  contentNode: HTMLElement,
  scrollSelectors: readonly string[],
): void {
  if (!host) return;
  let root = host.querySelector(":scope > .study-slot-root") as HTMLDivElement | null;
  const sameCampaign = Boolean(root && root.dataset.campaign === campaign);
  const panel = host.closest?.("wa-tab-panel") as HTMLElement | null;
  const saved = new Map<string, ScrollSnapshot>();

  if (sameCampaign && root) {
    saved.set("_host", captureScroll(host));
    saved.set("_panel", captureScroll(panel));
    saved.set("_root", captureScroll(root));
    for (const sel of scrollSelectors) {
      saved.set(sel, captureScroll(root.querySelector(sel)));
    }
  } else {
    root = el("div", undefined, "study-slot-root");
    root.dataset.campaign = campaign;
    root.dataset.slot = slotName;
    host.replaceChildren(root);
  }
  root.dataset.slot = slotName;
  root.replaceChildren(contentNode);

  if (sameCampaign) {
    restoreScroll(host, saved.get("_host"));
    restoreScroll(panel, saved.get("_panel"));
    restoreScroll(root, saved.get("_root"));
    for (const sel of scrollSelectors) {
      restoreScroll(root.querySelector(sel), saved.get(sel));
    }
  }
}

function patchHeaderTimers(
  slotHeader: HTMLElement,
  ctx: StudyLiveContext,
  status: string,
): void {
  const timeEl = slotHeader.querySelector<HTMLElement>(".study-live-time");
  if (!timeEl) return;
  const live = ctx.data?.live || {};
  const snap = ctx.data?.snapshot || {};
  const terminal = isTerminalStudyStatus(status);
  if (!terminal) {
    if (live.remaining === null) {
      SimjectureI18n.content(timeEl, SimjectureI18n.message("ui.unlimited-2"));
      SimjectureI18n.attribute(timeEl, "title", () => null);
      return;
    }
    if (typeof live.remaining === "number") {
      const remaining = formatStudyDuration(live.remaining);
      SimjectureI18n.content(
        timeEl,
        SimjectureI18n.message("workspace.studyLive.timeRemaining", { remaining }),
      );
      const deadline =
        live.budget_control?.deadline ||
        snap.snapshot?.deadline ||
        (live.remaining > 0 ? Date.now() / 1000 + live.remaining : null);
      SimjectureI18n.attribute(timeEl, "title", () =>
        deadline
          ? SimjectureI18n.t("workspace.studyLive.timeRemainingEnds", {
              remaining,
              ends: formatClock(deadline),
            })
          : null,
      );
    }
    return;
  }
  if (typeof live.elapsed === "number" && live.elapsed > 0) {
    SimjectureI18n.content(
      timeEl,
      SimjectureI18n.message("workspace.studyLive.elapsedLabel", {
        elapsed: formatStudyDuration(live.elapsed),
      }),
    );
    SimjectureI18n.attribute(timeEl, "title", () => null);
  }
}

function patchStreamTimers(slotStream: HTMLElement, ctx: StudyLiveContext): void {
  const nowBar = slotStream.querySelector<HTMLElement>(".study-live-now");
  if (!nowBar) return;
  const live = ctx.data?.live || {};
  const updated = live.now?.updated_at || live.last_activity || live.heartbeat;
  const formatted = formatShortTime(updated);
  const existing = nowBar.querySelector<HTMLElement>("time.study-live-now-time");
  if (!formatted) {
    existing?.remove();
    return;
  }
  if (existing) {
    SimjectureI18n.content(existing, SimjectureI18n.live(() => formatShortTime(updated)));
  } else {
    nowBar.append(
      el("time", SimjectureI18n.live(() => formatShortTime(updated)), "study-live-now-time"),
    );
  }
}

function patchStudySlotTimers(
  root: HTMLElement,
  ctx: StudyLiveContext,
  status: string,
): void {
  const timeEl = root.querySelector<HTMLElement>(".study-kv-value.is-tabular");
  if (!timeEl) return;
  const live = ctx.data?.live || {};
  const snap = ctx.data?.snapshot || {};
  const terminal = isTerminalStudyStatus(status);
  let timeText: unknown = null;
  if (!terminal) {
    if (live.remaining === null) {
      timeText = SimjectureI18n.message("ui.unlimited-2");
    } else if (typeof live.remaining === "number") {
      const remaining = formatStudyDuration(live.remaining);
      const deadline =
        live.budget_control?.deadline ||
        snap.snapshot?.deadline ||
        (live.remaining > 0 ? Date.now() / 1000 + live.remaining : null);
      timeText = deadline
        ? SimjectureI18n.live(() =>
            SimjectureI18n.t("workspace.studyLive.timeRemainingEnds", {
              remaining,
              ends: formatClock(deadline),
            }),
          )
        : SimjectureI18n.message("workspace.studyLive.timeRemaining", { remaining });
    }
  } else if (typeof live.elapsed === "number" && live.elapsed > 0) {
    timeText = SimjectureI18n.message("workspace.studyLive.elapsedLabel", {
      elapsed: formatStudyDuration(live.elapsed),
    });
  }
  if (timeText) {
    SimjectureI18n.content(timeEl, timeText);
  }
}

const deferredSelectListeners = new WeakSet<HTMLElement>();

function renderSingleRightSlot(
  slotName: StudySlotName,
  rightSlots: StudyRightSlots | null,
  ctx: StudyLiveContext,
  uiState: CampaignUiState,
  fmtBytes: (n: number) => string,
  status: string,
  forceActive = false,
): void {
  if (!rightSlots || typeof rightSlots !== "object") return;
  const host = rightSlots[slotName];
  if (!host) return;
  const campaign = ctx.study.campaign;
  const live = ctx.data?.live || {};
  const existingRoot = host.querySelector(":scope > .study-slot-root") as HTMLElement | null;
  const hasMountedRoot = Boolean(existingRoot && existingRoot.dataset.campaign === campaign);
  const active = forceActive || isSlotActive(host, slotName);

  const experiments = slotName === "simulations" ? collectExperiments(live) : [];
  const nextSig =
    slotName === "study"
      ? computeStudySig(ctx, uiState, status)
      : slotName === "swarm"
        ? computeSwarmSig(ctx, uiState)
        : computeRunsSig(ctx, uiState, experiments);
  const prevSig =
    slotName === "study"
      ? uiState.slotSigs.studySig
      : slotName === "swarm"
        ? uiState.slotSigs.swarmSig
        : uiState.slotSigs.runsSig;

  const decision = shouldSkipSlotRender(
    nextSig,
    prevSig,
    active,
    hasMountedRoot,
    uiState.dirtySlots.has(slotName),
  );
  if (decision.skip) {
    if (decision.markDirty) {
      uiState.dirtySlots.add(slotName);
    } else if (slotName === "study" && active && existingRoot) {
      patchStudySlotTimers(existingRoot, ctx, status);
    }
    return;
  }

  if (hasMountedRoot && hasFocusedSelect(host)) {
    uiState.dirtySlots.add(slotName);
    if (!deferredSelectListeners.has(host)) {
      deferredSelectListeners.add(host);
      host.addEventListener(
        "focusout",
        () => {
          deferredSelectListeners.delete(host);
          flushSlotForCampaign(campaign, slotName, false);
        },
        { once: true },
      );
    }
    return;
  }

  if (slotName === "study") {
    mountRightSlot(host, "study", campaign, renderInspectorStudy(ctx, uiState, fmtBytes, status, rightSlots), []);
    uiState.slotSigs.studySig = nextSig;
  } else if (slotName === "swarm") {
    mountRightSlot(host, "swarm", campaign, renderInspectorSwarm(ctx, uiState, rightSlots), [
      ".study-live-swarm-scroll",
      ".study-live-board-feed",
      ".study-card-swarm-workers",
    ]);
    uiState.slotSigs.swarmSig = nextSig;
  } else {
    mountRightSlot(
      host,
      "simulations",
      campaign,
      renderInspectorRuns(ctx, uiState, experiments, fmtBytes, rightSlots),
      [".study-runs-list", ".study-run-detail", ".study-live-console-pre"],
    );
    uiState.slotSigs.runsSig = nextSig;
  }
  uiState.dirtySlots.delete(slotName);
}

const tabListenersBound = new WeakSet<Element>();

function ensureInspectorTabListener(rightSlots: StudyRightSlots | null): void {
  if (!rightSlots) return;
  const anyHost = rightSlots.study || rightSlots.swarm || rightSlots.simulations;
  const group = anyHost?.closest?.("wa-tab-group");
  if (!group || tabListenersBound.has(group)) return;
  tabListenersBound.add(group);
  group.addEventListener("wa-tab-show", (event) => {
    const name = (event as CustomEvent<{ name?: string }>).detail?.name;
    if (name !== "study" && name !== "swarm" && name !== "simulations") return;
    pruneDisconnectedContainers();
    for (const [host, rec] of mountedContainers.entries()) {
      if (!host.isConnected) continue;
      const uiState = getCampaignState(rec.campaign);
      const status = resolveStudyStatus(rec.ctx);
      renderSingleRightSlot(
        name,
        rec.rightSlots,
        rec.ctx,
        uiState,
        resolveFormatBytes(rec.ctx),
        status,
        true,
      );
    }
  });
}

function flushSlotForCampaign(
  campaign: string,
  slotName: StudySlotName,
  forceActive = true,
): void {
  pruneDisconnectedContainers();
  for (const [host, rec] of mountedContainers.entries()) {
    if (rec.campaign !== campaign || !host.isConnected) continue;
    const uiState = getCampaignState(campaign);
    const status = resolveStudyStatus(rec.ctx);
    renderSingleRightSlot(
      slotName,
      rec.rightSlots,
      rec.ctx,
      uiState,
      resolveFormatBytes(rec.ctx),
      status,
      forceActive,
    );
  }
}

function renderStreamForCampaign(campaign: string): void {
  pruneDisconnectedContainers();
  for (const [host, rec] of mountedContainers.entries()) {
    if (rec.campaign !== campaign || !host.isConnected) continue;
    const root = host.querySelector(":scope > .study-live-center") as HTMLElement | null;
    if (!root || root.dataset.campaign !== campaign) continue;
    const slotStream = root.children[1] as HTMLElement | undefined;
    if (!slotStream) continue;
    const uiState = getCampaignState(campaign);
    const status = resolveStudyStatus(rec.ctx);
    const items = collectTimelineItems(rec.ctx.data, uiState, Boolean(rec.ctx.hosted));
    const nextStreamSig = computeStreamSig(rec.ctx, uiState, status, items);
    if (slotStream.childElementCount && uiState.slotSigs.streamSig === nextStreamSig) {
      patchStreamTimers(slotStream, rec.ctx);
      continue;
    }
    const prevScrollTop = slotStream.scrollTop;
    const distFromBottom = slotStream.scrollHeight - (slotStream.scrollTop + slotStream.clientHeight);
    const shouldStickBottom =
      uiState.forceScrollBottom ||
      (slotStream.clientHeight > 0 && distFromBottom <= AUTO_SCROLL_THRESHOLD_PX);

    slotStream.replaceChildren(renderCenterStream(rec.ctx, uiState, status, items, rec.rightSlots));
    uiState.slotSigs.streamSig = nextStreamSig;
    uiState.forceScrollBottom = false;
    slotStream.scrollTop = shouldStickBottom ? slotStream.scrollHeight : prevScrollTop;
  }
}

function patchConsoleForCampaign(campaign: string, expId: string): void {
  pruneDisconnectedContainers();
  for (const [host, rec] of mountedContainers.entries()) {
    if (rec.campaign !== campaign || !host.isConnected) continue;
    const uiState = getCampaignState(campaign);
    const fmtBytes = resolveFormatBytes(rec.ctx);
    const patched = patchRunConsoleInSlot(
      rec.rightSlots?.simulations,
      campaign,
      expId,
      rec.ctx,
      uiState,
      fmtBytes,
      rec.rightSlots,
    );
    if (patched) {
      const experiments = collectExperiments(rec.ctx.data?.live);
      uiState.slotSigs.runsSig = computeRunsSig(rec.ctx, uiState, experiments);
    } else if (uiState.selectedExperimentId === expId) {
      uiState.slotSigs.runsSig = "";
      flushSlotForCampaign(campaign, "simulations", false);
    }
  }
}

function patchFeedbackForCampaign(campaign: string): void {
  pruneDisconnectedContainers();
  const uiState = stateByCampaign.get(campaign);
  if (!uiState) return;
  for (const [host, rec] of mountedContainers.entries()) {
    if (rec.campaign === campaign && host.isConnected) {
      patchComposerFeedbackInHost(host, uiState);
    }
  }
}

function renderRightSlots(
  rightSlots: StudyRightSlots | null,
  ctx: StudyLiveContext,
  uiState: CampaignUiState,
  fmtBytes: (n: number) => string,
  status: string,
): void {
  if (!rightSlots || typeof rightSlots !== "object") return;
  ensureInspectorTabListener(rightSlots);
  renderSingleRightSlot("study", rightSlots, ctx, uiState, fmtBytes, status);
  renderSingleRightSlot("swarm", rightSlots, ctx, uiState, fmtBytes, status);
  renderSingleRightSlot("simulations", rightSlots, ctx, uiState, fmtBytes, status);
}

function clearRightSlots(rightSlots: StudyRightSlots | null | undefined, campaign?: string): void {
  if (!rightSlots || typeof rightSlots !== "object") return;
  for (const host of [rightSlots.study, rightSlots.swarm, rightSlots.simulations]) {
    const root = host?.querySelector?.(":scope > .study-slot-root") as HTMLElement | null;
    if (root && (!campaign || root.dataset.campaign === campaign)) {
      root.remove();
    }
  }
}

function cleanupUiStateOnDestroy(uiState: CampaignUiState): void {
  cleanupCampaignConsoleCache(uiState);
  uiState.streamMounted = false;
  uiState.composerFocused = false;
  uiState.optimisticGuidance = [];
  uiState.pendingActions.clear();
  resetCampaignSigs(uiState);
  if (uiState.inlineFeedback?.timer) {
    clearTimeout(uiState.inlineFeedback.timer);
    uiState.inlineFeedback = null;
  }
}

export function render(
  centerHost: HTMLElement,
  rightSlotsArg: StudyRightSlots | StudyLiveContext | null,
  ctxArg?: StudyLiveContext,
): void {
  ensureGlobalListeners();
  pruneDisconnectedContainers();
  let rightSlots: StudyRightSlots | null = null;
  let ctx: StudyLiveContext | undefined = ctxArg;

  if (
    ctx === undefined &&
    rightSlotsArg &&
    typeof rightSlotsArg === "object" &&
    !isElementNode(rightSlotsArg) &&
    "study" in rightSlotsArg &&
    rightSlotsArg.study &&
    !isElementNode(rightSlotsArg.study)
  ) {
    ctx = rightSlotsArg as StudyLiveContext;
    rightSlots = null;
  } else if (rightSlotsArg && typeof rightSlotsArg === "object") {
    rightSlots = rightSlotsArg as StudyRightSlots;
  }
  if (!centerHost || !ctx?.study?.campaign) return;

  const { study, data = {} } = ctx;
  const campaign = study.campaign;
  const prevRec = mountedContainers.get(centerHost);
  if (prevRec && prevRec.campaign !== campaign) {
    const oldState = stateByCampaign.get(prevRec.campaign);
    if (oldState) cleanupUiStateOnDestroy(oldState);
    closeComposerAutocomplete(centerHost);
  }

  const uiState = getCampaignState(campaign);
  mountedContainers.set(centerHost, { campaign, centerHost, rightSlots, ctx });

  const status = resolveStudyStatus(ctx);
  const fmtBytes = resolveFormatBytes(ctx);

  let root = centerHost.querySelector(":scope > .study-live-center") as HTMLDivElement | null;
  let rootNewlyCreated = false;
  if (!root || root.dataset.campaign !== campaign) {
    if (root) {
      closeComposerAutocomplete(root);
      root.remove();
    }
    centerHost.querySelector(":scope > .study-live-console")?.remove();
    root = el("div", undefined, "study-live-center");
    root.dataset.campaign = campaign;
    root.append(
      el("div", undefined, "study-live-slot-header"),
      el("div", undefined, "study-live-slot-stream"),
      el("div", undefined, "study-live-slot-composer"),
    );
    centerHost.append(root);
    rootNewlyCreated = true;
    resetCampaignSigs(uiState);
  }

  const slotHeader = root.children[0] as HTMLElement;
  const slotStream = root.children[1] as HTMLElement;
  const slotComposer = root.children[2] as HTMLElement;
  const items = collectTimelineItems(data, uiState, Boolean(ctx.hosted));

  const nextHeaderSig = computeHeaderSig(ctx, status);
  if (rootNewlyCreated || !slotHeader.childElementCount || uiState.slotSigs.headerSig !== nextHeaderSig) {
    slotHeader.replaceChildren(renderSlimBar(ctx, status));
    uiState.slotSigs.headerSig = nextHeaderSig;
  } else {
    patchHeaderTimers(slotHeader, ctx, status);
  }

  const nextStreamSig = computeStreamSig(ctx, uiState, status, items);
  const isFirstMount = rootNewlyCreated || !uiState.streamMounted;
  if (isFirstMount || !slotStream.childElementCount || uiState.slotSigs.streamSig !== nextStreamSig) {
    const prevScrollTop = slotStream.scrollTop;
    const distFromBottom = slotStream.scrollHeight - (slotStream.scrollTop + slotStream.clientHeight);
    const shouldStickBottom =
      isFirstMount ||
      uiState.forceScrollBottom ||
      (slotStream.clientHeight > 0 && distFromBottom <= AUTO_SCROLL_THRESHOLD_PX);

    slotStream.replaceChildren(renderCenterStream(ctx, uiState, status, items, rightSlots));
    uiState.slotSigs.streamSig = nextStreamSig;
    uiState.streamMounted = true;
    uiState.forceScrollBottom = false;

    if (shouldStickBottom) {
      slotStream.scrollTop = slotStream.scrollHeight;
      if (isFirstMount && typeof requestAnimationFrame === "function") {
        requestAnimationFrame(() => {
          if (slotStream.isConnected) slotStream.scrollTop = slotStream.scrollHeight;
        });
      }
    } else {
      slotStream.scrollTop = prevScrollTop;
    }
  } else {
    patchStreamTimers(slotStream, ctx);
  }

  syncComposerSlot(slotComposer, ctx, uiState, status);
  if (rightSlots) {
    renderRightSlots(rightSlots, ctx, uiState, fmtBytes, status);
  }
}

export function destroy(centerHost?: HTMLElement | null): void {
  const cleanupEntry = (target: HTMLElement | null | undefined, rec: MountedRecord | undefined) => {
    const uiState = rec ? stateByCampaign.get(rec.campaign) : null;
    if (uiState) cleanupUiStateOnDestroy(uiState);
    if (target) {
      closeComposerAutocomplete(target);
      target.querySelector?.(":scope > .study-live-center")?.remove();
      target.querySelector?.(":scope > .study-live-console")?.remove();
      mountedContainers.delete(target);
    }
    clearRightSlots(rec?.rightSlots, rec?.campaign);
  };
  if (centerHost) {
    cleanupEntry(centerHost, mountedContainers.get(centerHost));
    pruneDisconnectedContainers();
    return;
  }
  for (const [target, rec] of [...mountedContainers.entries()]) {
    cleanupEntry(target, rec);
  }
  if (typeof document !== "undefined") {
    for (const id of ["study-tab-slot", "study-swarm-slot", "study-simulations-slot"]) {
      document.getElementById(id)?.querySelector(":scope > .study-slot-root")?.remove();
    }
  }
}

export function syncState(campaign: string, patch: StudySyncPatch): void {
  if (!campaign || !patch || typeof patch !== "object") return;
  const uiState = getCampaignState(campaign);
  let runsDirty = false;
  let swarmDirty = false;
  let composerDirty = false;

  if (patch.selectedExperimentId !== undefined) {
    uiState.selectedExperimentId = patch.selectedExperimentId;
    uiState.slotSigs.runsSig = "";
    runsDirty = true;
  }
  if (patch.swarmTab !== undefined) {
    uiState.swarmTab = patch.swarmTab;
    uiState.slotSigs.swarmSig = "";
    swarmDirty = true;
  }
  if (patch.swarmFilter !== undefined) {
    uiState.swarmFilter = patch.swarmFilter;
    uiState.slotSigs.swarmSig = "";
    swarmDirty = true;
  }
  if (patch.selectedSwarmId !== undefined) {
    uiState.selectedSwarmId = patch.selectedSwarmId;
    uiState.slotSigs.swarmSig = "";
    swarmDirty = true;
  }
  if (patch.composerDraft !== undefined) {
    uiState.composerDraft = patch.composerDraft;
    composerDirty = true;
  }
  if (patch.composerTarget !== undefined) {
    uiState.composerTarget = patch.composerTarget;
    composerDirty = true;
  }

  const requestedTab = patch.rightTab || (patch.activeView === "swarm" ? "swarm" : null);
  const tabMap: Record<string, string> = {
    runs: "simulations",
    evidence: "study",
    study: "study",
    swarm: "swarm",
    files: "files",
    simulations: "simulations",
  };
  const mappedTab = requestedTab ? tabMap[requestedTab] || requestedTab : null;

  pruneDisconnectedContainers();
  for (const [host, rec] of mountedContainers.entries()) {
    if (rec.campaign !== campaign || !host.isConnected) continue;
    if (mappedTab) openRightTab(rec.rightSlots, mappedTab, rec.ctx);
    const status = resolveStudyStatus(rec.ctx);
    const fmtBytes = resolveFormatBytes(rec.ctx);
    if (runsDirty) {
      renderSingleRightSlot("simulations", rec.rightSlots, rec.ctx, uiState, fmtBytes, status);
      if (uiState.selectedExperimentId) {
        const exps = collectExperiments(rec.ctx.data?.live);
        const matched = exps.find((e) => String(e.id || "") === uiState.selectedExperimentId) || null;
        void fetchExperimentConsole(campaign, uiState.selectedExperimentId, rec.ctx, false, matched);
        const selRow = rec.rightSlots?.simulations?.querySelector?.(".study-run-row.is-selected");
        if (selRow) scrollIntoViewSafe(selRow, { block: "nearest" });
      }
    }
    if (swarmDirty) {
      renderSingleRightSlot("swarm", rec.rightSlots, rec.ctx, uiState, fmtBytes, status);
    }
    if (composerDirty) {
      const slotComposer = host.querySelector(
        ":scope > .study-live-center > .study-live-slot-composer",
      ) as HTMLElement | null;
      if (slotComposer) syncComposerSlot(slotComposer, rec.ctx, uiState, status);
    }
  }
}

export function createStudyLiveApi(): StudyLiveApi {
  registerUpdateHandlers({
    renderCampaign(campaign: string) {
      pruneDisconnectedContainers();
      for (const [host, rec] of mountedContainers.entries()) {
        if (rec.campaign === campaign && host.isConnected) {
          render(host, rec.rightSlots, rec.ctx);
        }
      }
    },
    renderSlot(campaign: string, slot: StudySlotName) {
      flushSlotForCampaign(campaign, slot, true);
    },
    renderStream(campaign: string) {
      renderStreamForCampaign(campaign);
    },
    patchComposerFeedback(campaign: string) {
      patchFeedbackForCampaign(campaign);
    },
    patchConsole(campaign: string, expId: string) {
      patchConsoleForCampaign(campaign, expId);
    },
  });
  return { render, destroy, syncState };
}
