import { createRequestKey } from "../shared/uuid.ts";
import {
  FEEDBACK_TTL_MS,
  autoSizeTextarea,
  el,
  findActiveSwarm,
  getCampaignState,
  isTerminalStudyStatus,
  isWorkerActive,
  rerenderCampaign,
  setInlineFeedback,
  stateByCampaign,
  triggerStreamRender,
} from "./state.ts";
import { resolveComposerTarget } from "./timeline.ts";
import type {
  CampaignUiState,
  ComposerTargetSpec,
  StudyLiveContext,
  StudyLiveState,
  StudyWorkspaceRefs,
} from "./types.ts";

function getWorkspaceRefs(): StudyWorkspaceRefs | undefined {
  return window.WorkspaceRefs as StudyWorkspaceRefs | undefined;
}

interface ComposerElements {
  modeTag: HTMLSpanElement;
  feedbackEl: HTMLDivElement;
  select: HTMLSelectElement;
  textarea: HTMLTextAreaElement;
  sendBtn: HTMLButtonElement;
  hintEl: HTMLSpanElement;
  errEl: HTMLParagraphElement;
}

interface ComposerController {
  ctx: StudyLiveContext | null;
  terminal: boolean;
  canFollowUp: boolean;
  slashBtwBound: boolean;
  composing: boolean;
  lastApplySig: string;
  els: ComposerElements;
}

const composerControllers = new WeakMap<HTMLFormElement, ComposerController>();

export function composerTargetSpecs(
  live: StudyLiveState | null | undefined,
  hosted?: boolean,
  preferredSwarmId?: string | null,
): ComposerTargetSpec[] {
  const specs: ComposerTargetSpec[] = [
    { value: "lead", key: "workspace.studyLive.targetLead", params: {} },
  ];
  if (hosted) return specs;
  const activeSwarm = findActiveSwarm(live?.swarm, preferredSwarmId);
  if (!activeSwarm) return specs;
  specs.push({
    value: `swarm:${activeSwarm.id}:all`,
    key: "workspace.studyLive.targetSwarmAll",
    params: {},
  });
  const seen = new Set<string>();
  for (const member of activeSwarm.members || []) {
    if (!isWorkerActive(member)) continue;
    const worker = String(member.name || member.id || "");
    if (!worker || seen.has(worker)) continue;
    seen.add(worker);
    specs.push({
      value: `swarm:${activeSwarm.id}:${worker}`,
      key: "workspace.studyLive.targetSwarmWorker",
      params: { worker },
    });
  }
  return specs;
}

function setComposerError(
  errEl: HTMLParagraphElement | null,
  uiState: CampaignUiState | null,
  message: unknown,
): void {
  const clean = String(message || "").trim();
  if (uiState) uiState.composerError = clean;
  if (!errEl) return;
  if (errEl.textContent !== clean) errEl.textContent = clean;
  errEl.hidden = !clean;
}

export function closeComposerAutocomplete(host: Element | null | undefined): void {
  const textarea = host?.querySelector?.(".study-live-composer-input") as HTMLElement | null;
  if (textarea) {
    getWorkspaceRefs()?.closeAutocomplete?.(textarea);
  }
}

export function patchComposerFeedbackInHost(
  centerHost: Element | null | undefined,
  uiState: CampaignUiState,
): void {
  const feedbackEl = centerHost?.querySelector?.(
    ".study-live-composer-feedback",
  ) as HTMLElement | null;
  if (!feedbackEl) return;
  if (uiState.inlineFeedback?.text) {
    feedbackEl.hidden = false;
    SimjectureI18n.content(feedbackEl, uiState.inlineFeedback.text);
  } else {
    feedbackEl.hidden = true;
    feedbackEl.textContent = "";
  }
}

async function runRefreshSafe(ctx: StudyLiveContext): Promise<void> {
  try {
    await ctx.onRefresh?.();
  } catch (refreshError) {
    const msg = refreshError instanceof Error ? refreshError.message : String(refreshError);
    ctx.toast?.(msg, true);
  }
}

async function submitComposer(form: HTMLFormElement, ctrl: ComposerController): Promise<void> {
  const ctx = ctrl.ctx;
  const readOnlyBlocked = Boolean(!ctx || ctx.hosted || ctx.readonly);
  if (readOnlyBlocked || !ctx) return;
  const { textarea, select, sendBtn, errEl } = ctrl.els;
  const campaign = ctx.study.campaign;
  const uiState = getCampaignState(campaign);
  const text = textarea.value.trim();
  if (!text) return;

  const isSlashBtw = /^\/btw(?:\s|$)/i.test(text);
  if (isSlashBtw && getWorkspaceRefs()?.tryHandleSlashText?.(text, {
    campaign,
    onCreated: () => {
      if (textarea.value.trim() !== text) return;
      uiState.composerDraft = "";
      uiState.composerCaret = [0, 0];
      textarea.value = "";
      textarea.style.height = "";
      setComposerError(errEl, uiState, "");
    },
  })) return;

  if (uiState.composerSubmitting) return;
  const terminal = Boolean(ctrl.terminal);
  const canFollowUp =
    terminal && !readOnlyBlocked && typeof ctx.onContinueFromChat === "function";
  if (terminal && !canFollowUp) return;

  const draft = textarea.value;
  setComposerError(errEl, uiState, "");
  uiState.composerDraft = "";
  uiState.composerCaret = [0, 0];
  textarea.value = "";
  autoSizeTextarea(textarea);
  uiState.composerSubmitting = true;
  textarea.disabled = true;
  sendBtn.disabled = true;
  form.setAttribute("aria-busy", "true");
  sendBtn.setAttribute("aria-busy", "true");
  if (canFollowUp) SimjectureI18n.apply(form);

  let shouldRefresh = false;
  try {
    if (terminal && canFollowUp) {
      await ctx.onContinueFromChat?.(campaign, text);
      return;
    }
    const target = select.value || "lead";
    if (target.startsWith("swarm:")) {
      const parts = target.split(":");
      const swarmId = parts[1] || "";
      const recipient = parts.slice(2).join(":") || "all";
      const res = await ctx.api<{
        result?: { steered_workers?: string[] };
        steered_workers?: string[];
      }>("study-swarm-control", {
        campaign,
        action: "post_board",
        swarm_id: swarmId,
        recipient,
        message: text,
        steer_live: true,
      });
      const steered =
        res?.result?.steered_workers?.length || res?.steered_workers?.length || 0;
      const notice = steered
        ? SimjectureI18n.live(() =>
            typeof SimjectureI18n.plural === "function"
              ? SimjectureI18n.plural(
                  steered,
                  "workspace.swarm.steeredWorkersNotice.one",
                  "workspace.swarm.steeredWorkersNotice.other",
                  { count: steered },
                )
              : SimjectureI18n.t("workspace.swarm.steeredWorkersNotice", { count: steered }),
          )
        : SimjectureI18n.message("workspace.swarm.boardPostedNotice");
      setInlineFeedback(campaign, notice);
      ctx.toast?.(notice);
      shouldRefresh = true;
    } else {
      const requestKey = createRequestKey();
      await ctx.api("study-guidance", {
        campaign,
        message: text,
        request_key: requestKey,
      });
      const nowMs = Date.now();
      uiState.optimisticGuidance.push({
        id: `opt:${requestKey}`,
        kind: "guidance",
        timestamp: new Date(nowMs).toISOString(),
        status: "queued",
        title: text,
        summary: text,
        _optimistic: true,
        _optimisticAt: nowMs,
        data: {
          id: requestKey,
          request_key: requestKey,
          message: text,
          created_at: nowMs / 1000,
          delivered_at: null,
        },
      });
      uiState.forceScrollBottom = true;
      uiState.slotSigs.streamSig = "";
      setInlineFeedback(campaign, SimjectureI18n.message("workspace.studyLive.queuedFeedback"));
      ctx.toast?.(SimjectureI18n.message("ui.guidance-queued-for-the-next-agent-checkpoint"));
      triggerStreamRender(campaign);
      shouldRefresh = true;
    }
  } catch (error) {
    const errMsg = error instanceof Error ? error.message : String(error);
    if (!uiState.composerDraft) {
      uiState.composerDraft = draft;
      if (textarea.isConnected && !textarea.value) {
        textarea.value = draft;
        autoSizeTextarea(textarea);
      }
    }
    setComposerError(errEl, uiState, errMsg);
    ctx.toast?.(errMsg, true);
  } finally {
    uiState.composerSubmitting = false;
    form.removeAttribute("aria-busy");
    sendBtn.removeAttribute("aria-busy");
    if (form.isConnected && sendBtn.isConnected && textarea.isConnected) {
      const curBlocked = Boolean(!ctrl.ctx || ctrl.ctx.hosted || ctrl.ctx.readonly);
      const curCanFollowUp =
        Boolean(ctrl.terminal) &&
        !curBlocked &&
        typeof ctrl.ctx?.onContinueFromChat === "function";
      const disabled = curBlocked || (Boolean(ctrl.terminal) && !curCanFollowUp);
      textarea.disabled = disabled;
      sendBtn.disabled = disabled;
      ctrl.lastApplySig = "";
      SimjectureI18n.apply(form);
    } else {
      rerenderCampaign(campaign);
    }
  }
  if (shouldRefresh) {
    await runRefreshSafe(ctx);
  }
}

function createComposerForm(campaign: string, uiState: CampaignUiState): HTMLFormElement {
  const form = el("form", undefined, "study-live-composer");
  form.dataset.campaign = campaign;
  SimjectureI18n.attribute(form, "aria-label", () =>
    SimjectureI18n.t("workspace.studyLive.composerLabel"),
  );

  const topBar = el("div", undefined, "study-steering-bar-header");
  const feedbackEl = el("div", undefined, "study-live-composer-feedback");
  feedbackEl.setAttribute("role", "status");
  feedbackEl.setAttribute("aria-live", "polite");
  feedbackEl.hidden = true;

  const row = el("div", undefined, "study-live-composer-row");
  const select = el("select", undefined, "study-live-composer-target");
  SimjectureI18n.attribute(select, "aria-label", () =>
    SimjectureI18n.t("workspace.studyLive.composerTargetLabel"),
  );
  const inputWrap = el("div", undefined, "study-live-composer-input-wrap");
  const textarea = el("textarea", undefined, "study-live-composer-input");
  textarea.rows = 1;
  textarea.maxLength = 8000;

  const footer = el("div", undefined, "study-live-composer-footer");
  const hintEl = el(
    "span",
    SimjectureI18n.message("workspace.studyLive.composerHint"),
    "study-live-composer-hint",
  );
  const errEl = el("p", undefined, "study-live-composer-error");
  errEl.setAttribute("role", "alert");
  errEl.hidden = true;
  footer.append(hintEl, errEl);

  const ctrl: ComposerController = {
    ctx: null,
    terminal: false,
    canFollowUp: false,
    slashBtwBound: false,
    composing: false,
    lastApplySig: "",
    els: {
      modeTag: el("span", undefined, "study-steering-mode-tag"),
      feedbackEl,
      select,
      textarea,
      sendBtn: el("button", undefined, "study-live-composer-send"),
      hintEl,
      errEl,
    },
  };
  composerControllers.set(form, ctrl);

  const { modeTag, sendBtn } = ctrl.els;
  SimjectureI18n.content(
    modeTag,
    SimjectureI18n.live(() =>
      SimjectureI18n.t(
        ctrl.canFollowUp
          ? "workspace.studyLive.followupTag"
          : ctrl.terminal
            ? "workspace.studyLive.steeringTagEnded"
            : uiState.composerTarget === "lead"
              ? "workspace.studyLive.steeringTagLead"
              : "workspace.studyLive.steeringTagSwarm",
      ),
    ),
  );
  SimjectureI18n.content(
    sendBtn,
    SimjectureI18n.live(() =>
      SimjectureI18n.t(
        ctrl.canFollowUp
          ? uiState.composerSubmitting
            ? "workspace.studyLive.continuing"
            : "workspace.studyLive.continueBtn"
          : uiState.composerTarget === "lead"
            ? "workspace.studyLive.composerQueueGuidance"
            : "workspace.studyLive.composerSteerSwarm",
      ),
    ),
  );
  sendBtn.type = "submit";
  topBar.append(modeTag, feedbackEl);

  select.onchange = () => {
    uiState.composerTarget = select.value || "lead";
    form.dataset.targetMode = ctrl.canFollowUp
      ? "followup"
      : ctrl.terminal
        ? "ended"
        : uiState.composerTarget === "lead"
          ? "lead"
          : "swarm";
    ctrl.lastApplySig = "";
    SimjectureI18n.apply(form);
  };

  const captureCaret = () => {
    uiState.composerDraft = textarea.value;
    uiState.composerCaret = [textarea.selectionStart, textarea.selectionEnd];
  };
  textarea.addEventListener("compositionstart", () => {
    ctrl.composing = true;
  });
  textarea.addEventListener("compositionend", () => {
    ctrl.composing = false;
    captureCaret();
    autoSizeTextarea(textarea);
  });
  textarea.oninput = () => {
    captureCaret();
    autoSizeTextarea(textarea);
    if (uiState.composerError) setComposerError(errEl, uiState, "");
  };
  textarea.onblur = () => {
    captureCaret();
    if (!textarea.value) textarea.style.height = "";
  };
  textarea.onkeyup = captureCaret;
  textarea.onmouseup = captureCaret;
  textarea.onselect = captureCaret;
  textarea.onkeydown = (event) => {
    if (
      event.key === "Enter" &&
      !event.shiftKey &&
      !ctrl.composing &&
      !event.isComposing &&
      event.keyCode !== 229
    ) {
      event.preventDefault();
      form.requestSubmit();
    }
  };
  form.onsubmit = (event) => {
    event.preventDefault();
    void submitComposer(form, ctrl);
  };

  SimjectureI18n.attribute(textarea, "placeholder", () =>
    SimjectureI18n.t(
      ctrl.canFollowUp
        ? "workspace.studyLive.followupPlaceholder"
        : ctrl.terminal
          ? "workspace.studyLive.composerEndedPlaceholder"
          : uiState.composerTarget === "lead"
            ? "workspace.studyLive.composerLeadPlaceholder"
            : "workspace.studyLive.composerSwarmPlaceholder",
    ),
  );
  inputWrap.append(textarea, sendBtn);
  row.append(select, inputWrap);
  form.append(topBar, row, footer);
  return form;
}

export function syncComposerSlot(
  slot: HTMLElement,
  ctx: StudyLiveContext,
  uiState: CampaignUiState,
  status: string,
): void {
  const { study, data, readonly, hosted } = ctx;
  const readOnlyBlocked = Boolean(readonly || hosted);
  if (readOnlyBlocked) {
    closeComposerAutocomplete(slot);
    slot.replaceChildren();
    return;
  }
  const campaign = study.campaign;
  const terminal = isTerminalStudyStatus(status);
  const canFollowUp =
    terminal && !readOnlyBlocked && typeof ctx.onContinueFromChat === "function";
  const disabled = readOnlyBlocked || (terminal && !canFollowUp);
  let form = slot.querySelector(":scope > form.study-live-composer") as HTMLFormElement | null;
  let newlyCreated = false;

  if (!form || form.dataset.campaign !== campaign) {
    if (form) closeComposerAutocomplete(form);
    newlyCreated = true;
    form = createComposerForm(campaign, uiState);
    slot.replaceChildren(form);
  }
  const ctrl = composerControllers.get(form);
  if (!ctrl) return;

  ctrl.ctx = ctx;
  ctrl.terminal = terminal;
  ctrl.canFollowUp = canFollowUp;
  const { feedbackEl, select, textarea, sendBtn, hintEl, errEl } = ctrl.els;
  const refs = getWorkspaceRefs();
  if (!ctrl.slashBtwBound && typeof refs?.bindSlashBtw === "function") {
    refs.bindSlashBtw(textarea, form, {
      getCampaign: () => ctrl.ctx?.study?.campaign || form?.dataset.campaign || campaign,
    });
    ctrl.slashBtwBound = true;
  }

  const specs = composerTargetSpecs(data?.live, hosted, uiState.selectedSwarmId);
  const sig = specs.map((s) => s.value).join("\n");
  if (form.dataset.targetSig !== sig) {
    form.dataset.targetSig = sig;
    select.replaceChildren();
    for (const spec of specs) {
      const opt = new Option("", spec.value);
      SimjectureI18n.bindText(opt, () => SimjectureI18n.t(spec.key, spec.params));
      select.add(opt);
    }
  }

  const resolved = resolveComposerTarget(uiState.composerTarget, specs);
  const validTarget = resolved.target;
  if (resolved.fellBack && resolved.previousWorker) {
    const prevWorker = resolved.previousWorker;
    const nextSpec = resolved.nextSpec;
    if (uiState.inlineFeedback?.timer) clearTimeout(uiState.inlineFeedback.timer);
    const noticeMsg = SimjectureI18n.live(
      () =>
        `${SimjectureI18n.t("ui.finished-2", {
          p0: SimjectureI18n.t("workspace.studyLive.composerTargetLabel"),
          p1: prevWorker,
        })} ${SimjectureI18n.t(nextSpec.key, nextSpec.params)}`,
    );
    const timer = setTimeout(() => {
      const cur = stateByCampaign.get(campaign);
      if (cur?.inlineFeedback?.timer === timer) {
        cur.inlineFeedback = null;
        if (feedbackEl.isConnected) {
          feedbackEl.hidden = true;
          feedbackEl.textContent = "";
        }
      }
    }, FEEDBACK_TTL_MS);
    uiState.inlineFeedback = { text: noticeMsg, at: Date.now(), timer };
  }
  uiState.composerTarget = validTarget;
  if (select.value !== validTarget) select.value = validTarget;

  form.classList.toggle("is-followup", canFollowUp);
  form.dataset.terminal = String(terminal);
  form.dataset.targetMode = canFollowUp
    ? "followup"
    : terminal
      ? "ended"
      : validTarget === "lead"
        ? "lead"
        : "swarm";
  select.hidden = canFollowUp;
  select.disabled = terminal;
  textarea.disabled = disabled || uiState.composerSubmitting;
  sendBtn.disabled = disabled || uiState.composerSubmitting;
  hintEl.hidden = disabled;
  if (disabled) getWorkspaceRefs()?.closeAutocomplete?.(textarea);

  const applySig = `${terminal}:${canFollowUp}:${validTarget}:${uiState.composerSubmitting}:${disabled}`;
  if (newlyCreated || ctrl.lastApplySig !== applySig) {
    ctrl.lastApplySig = applySig;
    SimjectureI18n.apply(form);
  }

  if (uiState.inlineFeedback?.text) {
    feedbackEl.hidden = false;
    SimjectureI18n.content(feedbackEl, uiState.inlineFeedback.text);
  } else {
    feedbackEl.hidden = true;
  }
  setComposerError(errEl, uiState, uiState.composerError || "");

  if (newlyCreated) {
    textarea.value = uiState.composerDraft || "";
    autoSizeTextarea(textarea);
    if (uiState.composerFocused && !disabled) {
      textarea.focus({ preventScroll: true });
      if (Array.isArray(uiState.composerCaret)) {
        const [start, end] = uiState.composerCaret;
        try {
          textarea.setSelectionRange(start ?? textarea.value.length, end ?? textarea.value.length);
        } catch {
          // Ignore invalid caret range.
        }
      }
    }
  } else if (
    document.activeElement !== textarea &&
    !ctrl.composing &&
    textarea.value !== uiState.composerDraft
  ) {
    textarea.value = uiState.composerDraft || "";
    autoSizeTextarea(textarea);
  }
}
