import type { WaTabGroupElement } from "../../types/webawesome.d.ts";
import type { StudyBudgetControl } from "../../types/api-workspace.d.ts";
import { scrollIntoViewSafe } from "../shared/motion.ts";
import { createRequestKey } from "../shared/uuid.ts";
import { renderPreparedBrief } from "./projects.ts";
import {
  $,
  action,
  api,
  bytes,
  el,
  h,
  isAbortError,
  isHosted,
  isProjectReadonly,
  md,
  toast,
  workspaceHooks,
  ws,
  type ProjectBrief,
  type ProjectDetail,
  type StudySummary,
} from "./state.ts";

const ACTIVE_STUDY_STATUSES = new Set([
  "running",
  "starting",
  "initialized",
  "initializing",
  "pausing",
  "stopping",
]);

function swarmStudyFields(): Record<string, unknown> {
  if (isHosted()) return {};
  const swarmToggle = $<HTMLInputElement>("study-swarm");
  const swarmEnabled = swarmToggle ? Boolean(swarmToggle.checked) : true;
  const rawCap = String($<HTMLInputElement>("study-max-swarm-workers")?.value ?? "").trim();
  const parsedCap = rawCap === "" ? null : Number(rawCap);
  return {
    swarm_enabled: swarmEnabled,
    max_swarm_workers:
      swarmEnabled && parsedCap !== null && Number.isFinite(parsedCap) ? parsedCap : null,
  };
}

function continuationHoursBounds(): { min: string; max: string | null; defaultValue: string } {
  const hosting = ws().hosting;
  if (isHosted() && hosting) {
    if (hosting.wall_seconds === null) {
      return { min: "0", max: null, defaultValue: "0" };
    }
    if (typeof hosting.wall_seconds === "number" && hosting.wall_seconds > 0) {
      const cap = Number((hosting.wall_seconds / 3600).toFixed(2));
      return { min: "0.01", max: String(cap), defaultValue: String(Math.min(1, cap)) };
    }
  }
  return { min: "0.01", max: "168", defaultValue: "1" };
}

function toastContinuationResult(result: {
  preparation_error?: string;
  message?: string;
}): void {
  toast(
    SimjectureI18n.live(
      () =>
        result.preparation_error ||
        SimjectureI18n.known(
          "ui.continuation-preparing-response",
          SimjectureI18n.known(
            "ui.continuation-parent-response",
            SimjectureI18n.known(
              "ui.continuation-draft-response",
              result.message || SimjectureI18n.t("ui.continuation-draft-response"),
            ),
          ),
        ),
    ),
    Boolean(result.preparation_error),
  );
}

export function briefPayload(): ProjectBrief & { project?: string } {
  const machinesSelect = $<HTMLSelectElement>("study-machines");
  return {
    project: ws().project?.id,
    question: $<HTMLTextAreaElement>("brief-question")?.value ?? "",
    success_criteria: $<HTMLTextAreaElement>("brief-criteria")?.value ?? "",
    constraints: $<HTMLTextAreaElement>("brief-constraints")?.value ?? "",
    hours: Number($<HTMLInputElement>("brief-hours")?.value ?? 1),
    completion_policy: $<HTMLSelectElement>("brief-policy")?.value ?? "answer",
    allow_solver_development: Boolean($<HTMLInputElement>("solver-development")?.checked),
    ...(!isHosted()
      ? { director_enabled: $<HTMLInputElement>("research-director")?.checked ?? true }
      : {}),
    capability_directory: $<HTMLSelectElement>("study-tools")?.value ?? "auto",
    machine_ids: machinesSelect
      ? Array.from(machinesSelect.selectedOptions)
          .map((o) => o.value)
          .filter(Boolean)
      : ws().project?.brief?.machine_ids ?? [],
    ...swarmStudyFields(),
  };
}

export async function saveBrief(): Promise<void> {
  const currentState = ws();
  const projectId = currentState.project?.id;
  const request = currentState.projectRequest;
  if (!projectId) return;
  const draft = currentState.briefDraft;
  const brief = await api<ProjectBrief>("brief", {
    ...briefPayload(),
    expected_brief: currentState.briefBase,
  });
  if (ws().project?.id !== projectId || ws().projectRequest !== request || !ws().project) return;
  ws().project!.brief = brief;
  ++currentState.projectFetchSeq;
  currentState.briefBase = brief;
  if (currentState.briefDraft === draft) {
    currentState.briefDirty = false;
    currentState.briefDraft = null;
  }
  ws().launchKey = null;
  h.renderProject();
}

export function renderStudyMarkdown(textOrNode: unknown, maybeText?: unknown): HTMLElement {
  const isNode = Boolean(
    textOrNode &&
      typeof textOrNode === "object" &&
      typeof (textOrNode as { nodeType?: unknown }).nodeType === "number",
  );
  const host = isNode ? (textOrNode as HTMLElement) : document.createElement("div");
  const text = isNode ? maybeText : textOrNode;
  if (typeof window.WorkspaceRich?.render === "function") md(host, text);
  else if (typeof window.SimjectureMarkdown?.render === "function") {
    window.SimjectureMarkdown.render(host, String(text || ""));
  } else {
    host.textContent = String(text || "");
  }
  return host;
}

function renderStudyBudgetBlock(
  targetEl: HTMLElement,
  campaign: string,
  budget: StudyBudgetControl | undefined,
  projectId: string,
  openDetails: Set<string | undefined>,
): void {
  const hostedMode = isHosted();
  window.StudyBudget.render(targetEl, {
    campaign,
    budget: budget as StudyBudgetControl,
    readonly: isProjectReadonly(),
    submit: (payload) => api("extend-study", payload),
    submitLimits: hostedMode ? undefined : (payload) => api("study-limits", payload),
    onLimitsSaved: async () => {
      toast(
        SimjectureI18n.message("ui.run-settings-saved-new-worker-and-review-calls-will-use-them"),
      );
      const st = ws();
      st.studyRevision = "";
      if (st.studyRevisions) delete st.studyRevisions[campaign];
      if (st.project?.id === projectId) await h.renderStudies({ background: false });
    },
    onSaved: async () => {
      toast(SimjectureI18n.message("ui.study-time-extended-the-director-will-update-its-plan"));
      const st = ws();
      st.studyRevision = "";
      if (st.studyRevisions) delete st.studyRevisions[campaign];
      if (st.project?.id === projectId) await h.renderStudies({ background: false });
    },
  });
  const budgetHistory = targetEl.querySelector<HTMLDetailsElement>("details[data-budget-history]");
  if (budgetHistory && openDetails.has(budgetHistory.dataset.key)) budgetHistory.open = true;
}

export function buildStudyLiveContext({
  study,
  studies,
  data,
  projectId,
  isSelected,
  openDetails,
  getOpenDetails,
}: {
  study: StudySummary;
  studies: StudySummary[];
  data: Record<string, unknown>;
  projectId: string;
  isSelected: boolean;
  openDetails?: Set<string | undefined>;
  getOpenDetails?: () => Set<string | undefined>;
}): Record<string, unknown> {
  return {
    study,
    studies,
    data,
    project: ws().project,
    selected: isSelected,
    readonly: isProjectReadonly(),
    hosted: isHosted(),
    api,
    toast,
    action,
    onRefresh: async () => {
      const st = ws();
      st.studyRevision = "";
      if (st.studyRevisions) delete st.studyRevisions[study.campaign];
      if (st.project?.id === projectId && st.mode === "autonomous") {
        await h.renderStudies({ background: false });
      }
    },
    onSelectStudy: (campaign: string) => {
      const st = ws();
      if (!campaign || !st.project || st.project.id !== projectId) return;
      st.routeStudy = window.StudyNavigation.selected(st.project, campaign);
      h.syncSelectedStudy();
      const nextHash = `#${h.projectHash(projectId, { view: st.mode })}`;
      if (!st.routing && st.view === "project" && location.hash !== nextHash) {
        if (typeof history !== "undefined" && typeof history.replaceState === "function") {
          history.replaceState(null, "", nextHash);
        } else {
          location.hash = nextHash;
        }
      }
      if (st.mode === "autonomous") {
        st.studyRevision = "";
        h.renderStudies({ background: false }).catch((e) => {
          if (!isAbortError(e)) toast(e instanceof Error ? e.message : String(e), true);
        });
      }
    },
    onOpenInspector: () => window.WorkspacePanels?.set?.("right", false),
    onOpenResearchAction: (kind: string, targetStudy?: StudySummary) => {
      const campaign = targetStudy?.campaign || study.campaign;
      const actionKind = kind === "guidance" || kind === "steer" ? "steer" : "continue";
      return h.openResearchAction(campaign, actionKind);
    },
    onContinueFromChat: (campaign?: string, guidance?: string) =>
      h.continueStudyFromChat(campaign || study.campaign, guidance || ""),
    onExplain: (button: HTMLButtonElement, targetStudy?: StudySummary) =>
      action(button, async () => {
        const campaign = targetStudy?.campaign || study.campaign;
        await api("explain-study", { project: projectId, campaign });
        h.mode("interactive");
        toast(SimjectureI18n.message("ui.report-queued-for-your-interactive-agent"));
      }),
    renderBudget: (
      targetEl: HTMLElement,
      targetStudy?: StudySummary,
      targetData?: { live?: { budget_control?: StudyBudgetControl } },
    ) => {
      renderStudyBudgetBlock(
        targetEl,
        targetStudy?.campaign || study.campaign,
        targetData?.live?.budget_control,
        projectId,
        openDetails ?? getOpenDetails?.() ?? new Set<string | undefined>(),
      );
    },
    evidenceHref: window.StudyNavigation.evidence(study.campaign),
    projectHref: h.projectLink(projectId, {
      view: "interactive",
      study: study.campaign,
      ...(study.report_turn ? { turn: study.report_turn } : {}),
    }),
    formatBytes: bytes,
    renderMarkdown: renderStudyMarkdown,
  };
}

interface StudyFetchEntry {
  study: StudySummary;
  data?: Record<string, unknown>;
  error?: string;
  unchanged?: boolean;
}

function hashResultsText(value: string): string {
  let hash = 2166136261;
  for (let i = 0; i < value.length; i += 1) {
    hash ^= value.charCodeAt(i);
    hash = Math.imul(hash, 16777619);
  }
  return `${value.length}:${(hash >>> 0).toString(36)}`;
}

function normalizeStudyEntryForRev({ study, data, error }: StudyFetchEntry): unknown {
  if (!data || typeof data.results !== "string") {
    return { study, data, error };
  }
  const { results, ...rest } = data;
  return { study, data: { ...rest, results: hashResultsText(results) }, error };
}

export async function renderStudies({
  background = false,
  signal,
}: { background?: boolean; signal?: AbortSignal } = {}): Promise<void> {
  const currentState = ws();
  if (!currentState.project || currentState.mode !== "autonomous") return;
  const projectId = currentState.project.id;
  const request = ++currentState.studyRequest;
  const studies = currentState.project.studies || [];
  const studyLiveApi = (typeof window !== "undefined"
    ? (window as unknown as {
        SimjectureStudyLive?: {
          render?: (card: HTMLElement, slots: unknown, ctx: unknown) => void;
          destroy?: (node?: HTMLElement) => void;
        };
      }).SimjectureStudyLive
    : undefined);

  if (!studies.length) {
    currentState.studyLiveActive = false;
    currentState.studyRevision = "";
    currentState.studyRenderedSelection = null;
    currentState.studyRenderedLive = false;
    currentState.studyRenderedStudies = "";
    studyLiveApi?.destroy?.();
    $("study-runs")?.replaceChildren();
    for (const slotId of ["study-tab-slot", "study-swarm-slot", "study-simulations-slot"]) {
      $(slotId)?.replaceChildren?.();
    }
    $("autonomous-panel")?.classList.remove("has-live-study");
    h.syncSelectedStudy();
    h.syncInspectorMode();
    return;
  }

  const hasLiveConsole = Boolean(studyLiveApi?.render);
  const requestedCampaign =
    (typeof window !== "undefined" &&
      window.StudyNavigation?.selected?.(currentState.project, currentState.routeStudy)) ||
    currentState.routeStudy ||
    studies.at(-1)?.campaign ||
    null;
  const targetStudy =
    studies.find((item) => item.campaign === requestedCampaign) || studies.at(-1);
  const fetchStudies = hasLiveConsole && targetStudy ? [targetStudy] : studies;
  const studyRevisions = currentState.studyRevisions || {};
  const studyCache = currentState.studyCache || {};
  const responses: StudyFetchEntry[] = await Promise.all(
    fetchStudies.map(async (study) => {
      try {
        const since =
          background && studyCache[study.campaign] ? studyRevisions[study.campaign] : null;
        const query = since
          ? `study?id=${encodeURIComponent(study.campaign)}&since=${encodeURIComponent(since)}`
          : `study?id=${encodeURIComponent(study.campaign)}`;
        const fetched = await api<Record<string, unknown>>(query, undefined, { signal });
        if (fetched?.unchanged === true && studyCache[study.campaign]) {
          return { study, data: studyCache[study.campaign], unchanged: true };
        }
        return { study, data: fetched, unchanged: false };
      } catch (error) {
        if (isAbortError(error)) return { study, data: studyCache[study.campaign], unchanged: true };
        return { study, error: error instanceof Error ? error.message : String(error) };
      }
    }),
  );
  if (
    request !== currentState.studyRequest ||
    currentState.project?.id !== projectId ||
    currentState.mode !== "autonomous"
  ) {
    return;
  }
  currentState.studyRevisions ||= {};
  currentState.studyCache ||= {};
  let anyChanged = false;
  for (const entry of responses) {
    if (entry.error) {
      anyChanged = true;
      continue;
    }
    if (!entry.unchanged && entry.data) {
      anyChanged = true;
      currentState.studyCache[entry.study.campaign] = entry.data;
    }
    if (typeof entry.data?.revision === "string") {
      currentState.studyRevisions[entry.study.campaign] = entry.data.revision;
    }
  }
  h.syncSelectedStudy();
  h.syncInspectorMode();
  const prepHidden = Boolean($("study-preparation")?.hidden);
  const briefHidden = Boolean($("prepared-brief")?.hidden);
  $("autonomous-panel")?.classList.toggle("has-live-study", Boolean(studies.length) && prepHidden && briefHidden);

  const selectedCampaign = studies.some((item) => item.campaign === currentState.routeStudy)
    ? currentState.routeStudy
    : studies.at(-1)?.campaign || null;
  const selectedEntry =
    responses.find((entry) => entry.study.campaign === selectedCampaign) || responses[0];
  const selectedLive = selectedEntry?.data?.live as
    | { status?: string; now?: { active?: boolean } }
    | undefined;
  const selectedSnap = selectedEntry?.data?.snapshot as { snapshot?: { phase?: string } } | undefined;
  const selectedReport = selectedEntry?.data?.report as { status?: string } | undefined;
  const selectedStatus =
    selectedLive?.status || selectedSnap?.snapshot?.phase || selectedReport?.status || "";
  currentState.studyLiveActive = Boolean(
    selectedEntry &&
      !selectedEntry.error &&
      (ACTIVE_STUDY_STATUSES.has(selectedStatus) || selectedLive?.now?.active === true),
  );
  const studiesSignature = JSON.stringify(studies);
  if (
    background &&
    !anyChanged &&
    currentState.studyRevision &&
    currentState.studyRenderedSelection === selectedCampaign &&
    currentState.studyRenderedLive === hasLiveConsole &&
    currentState.studyRenderedStudies === studiesSignature
  ) {
    return;
  }
  const normalized = responses.map(normalizeStudyEntryForRev);
  const rev = JSON.stringify([selectedCampaign, hasLiveConsole, studiesSignature, normalized]);
  if (rev === currentState.studyRevision) return;
  const container = $("study-runs");
  if (!container) return;
  const studySlot = $("study-tab-slot");
  const swarmSlot = $("study-swarm-slot");
  const simulationsSlot = $("study-simulations-slot");
  const studySlotNodes = [studySlot, swarmSlot, simulationsSlot].filter(Boolean) as HTMLElement[];
  const rightSlots = {
    study: studySlot,
    swarm: swarmSlot,
    simulations: simulationsSlot,
    selectTab(tabName: string) {
      window.WorkspacePanels?.set?.("right", false);
      const tabs = $<WaTabGroupElement>("inspector-tabs");
      if (tabs && tabName) {
        tabs.active = tabName;
        tabs.setAttribute?.("active", tabName);
      }
    },
  };
  const collectOpenDetails = (): Set<string | undefined> =>
    new Set(
      [
        ...Array.from(container.querySelectorAll<HTMLElement>("details[open]")),
        ...studySlotNodes.flatMap((slot) =>
          Array.from(slot.querySelectorAll<HTMLElement>("details[open]")),
        ),
      ].map((x) => x.dataset.key),
    );

  if (hasLiveConsole && selectedEntry) {
    const { study, data, error } = selectedEntry;
    const cardId = `study-${study.campaign}`;
    const existingCard =
      (Array.from(container.children) as HTMLElement[]).find((node) => node.id === cardId) || null;
    const card = existingCard || el("article");
    card.id = cardId;
    card.className = "study-card selected-study";
    for (const node of Array.from(container.children) as HTMLElement[]) {
      if (node !== card) {
        if (node.dataset?.liveMounted === "true") studyLiveApi?.destroy?.(node);
        node.remove();
      }
    }
    if (card.parentNode !== container) container.append(card);
    if (error) {
      if (card.dataset.liveMounted === "true") {
        studyLiveApi?.destroy?.(card);
        delete card.dataset.liveMounted;
      }
      for (const slot of studySlotNodes) slot.replaceChildren();
      const heading = el("h3");
      const selectedLink = el("a", study.question);
      selectedLink.href = h.projectLink(projectId, {
        view: "autonomous",
        study: study.campaign,
      });
      heading.append(selectedLink);
      card.replaceChildren(heading, el("p", error, "error-text"));
    } else if (data) {
      if (card.dataset.liveMounted !== "true" && !card.querySelector(".study-live-center")) {
        card.replaceChildren();
      }
      studyLiveApi?.render?.(
        card,
        rightSlots,
        buildStudyLiveContext({
          study,
          studies,
          data,
          projectId,
          isSelected: true,
          getOpenDetails: collectOpenDetails,
        }),
      );
      card.dataset.liveMounted = "true";
    }
    currentState.studyRevision = rev;
    currentState.studyRenderedSelection = selectedCampaign;
    currentState.studyRenderedLive = hasLiveConsole;
    currentState.studyRenderedStudies = studiesSignature;
    return;
  }

  renderFallbackStudies(
    container,
    responses,
    selectedCampaign,
    projectId,
    collectOpenDetails(),
    studyLiveApi,
  );
  currentState.studyRevision = rev;
  currentState.studyRenderedSelection = selectedCampaign;
  currentState.studyRenderedLive = hasLiveConsole;
  currentState.studyRenderedStudies = studiesSignature;
}

function renderFallbackStudies(
  container: HTMLElement,
  responses: StudyFetchEntry[],
  selectedCampaign: string | null,
  projectId: string,
  openDetails: Set<string | undefined>,
  studyLiveApi?: { destroy?: (node?: HTMLElement) => void },
): void {
  const existingCards = new Map<string, HTMLElement>(
    (Array.from(container.children) as HTMLElement[]).map((node) => [node.id, node]),
  );
  const ordered = [...responses].reverse();
  const desiredCards = ordered.map(({ study, data, error }) => {
    const cardId = `study-${study.campaign}`;
    const isSelected = study.campaign === selectedCampaign || ordered.length === 1;
    const card = existingCards.get(cardId) || el("article");
    card.id = cardId;
    card.className = isSelected ? "study-card selected-study" : "study-card";
    return { card, study, data, error };
  });
  let cursor = container.firstChild;
  for (const item of desiredCards) {
    if (item.card !== cursor) container.insertBefore(item.card, cursor);
    cursor = item.card.nextSibling;
  }
  while (cursor) {
    const next = cursor.nextSibling as HTMLElement | null;
    if ((cursor as HTMLElement).dataset?.liveMounted === "true") {
      studyLiveApi?.destroy?.(cursor as HTMLElement);
    }
    cursor.remove();
    cursor = next;
  }

  const currentState = ws();
  for (const { card, study, data, error } of desiredCards) {
    if (error || !data) {
      if (card.dataset.liveMounted === "true") {
        studyLiveApi?.destroy?.(card);
        delete card.dataset.liveMounted;
      }
      const heading = el("h3");
      const selectedLink = el("a", study.question);
      selectedLink.href = h.projectLink(projectId, {
        view: "autonomous",
        study: study.campaign,
      });
      heading.append(selectedLink);
      card.replaceChildren(heading, el("p", error || "", "error-text"));
      continue;
    }
    card.replaceChildren();
    const heading = el("h3");
    const selectedLink = el("a", study.question);
    selectedLink.href = h.projectLink(projectId, {
      view: "autonomous",
      study: study.campaign,
    });
    heading.append(selectedLink);
    const snap = (data.snapshot as Record<string, unknown> | undefined) || {};
    const report = (data.report as Record<string, unknown> | undefined) || {};
    const raw = (snap.snapshot as Record<string, unknown> | undefined) || {};
    const live = data.live as Record<string, unknown> | undefined;
    const status = String(live?.status || raw.phase || report.status || "starting");
    const meta = el("div", undefined, "study-meta");
    meta.append(
      el(
        "span",
        SimjectureI18n.live(() =>
          SimjectureI18n.label(status, status.replaceAll("_", " ").toUpperCase()),
        ),
        "badge",
      ),
      el("span", study.campaign_id),
    );
    const select = el(
      "a",
      SimjectureI18n.live(() =>
        study.campaign === currentState.routeStudy
          ? SimjectureI18n.t("ui.selected-study")
          : SimjectureI18n.t("ui.select-study"),
      ),
      "study-selection",
    );
    select.href = selectedLink.href;
    meta.append(select);
    card.append(meta, heading);

    const finished = ["completed", "cancelled", "budget_exhausted"].includes(status);
    if (finished) {
      card.append(
        el(
          "p",
          SimjectureI18n.live(() =>
            status === "completed"
              ? SimjectureI18n.t(
                  "ui.study-finished-review-its-findings-and-independent-assessment-below",
                )
              : SimjectureI18n.t(
                  "ui.study-stopped-before-an-accepted-outcome-the-report-records-the-part",
                ),
          ),
          "field-help",
        ),
      );
      const returned = el(
        "a",
        SimjectureI18n.live(() =>
          study.report_turn
            ? SimjectureI18n.t("ui.read-the-agent-s-explanation-in-conversation")
            : SimjectureI18n.t("ui.return-to-the-conversation"),
        ),
        "secondary",
      );
      returned.href = h.projectLink(projectId, {
        view: "interactive",
        study: study.campaign,
        ...(study.report_turn ? { turn: study.report_turn } : {}),
      });
      card.append(returned);
      if (!study.explain_on_finish && !study.report_turn) {
        const explain = el("button", SimjectureI18n.message("ui.explain-in-conversation"), "secondary");
        explain.type = "button";
        explain.disabled = isProjectReadonly();
        explain.onclick = () =>
          action(explain, async () => {
            await api("explain-study", { project: projectId, campaign: study.campaign });
            h.mode("interactive");
            toast(SimjectureI18n.message("ui.report-queued-for-your-interactive-agent"));
          });
        card.append(explain);
      }
      card.append(
        el(
          "p",
          SimjectureI18n.live(() =>
            study.report_turn
              ? SimjectureI18n.t(
                  "ui.the-report-has-been-handed-to-your-interactive-agent-its-explanation",
                )
              : study.explain_on_finish
                ? SimjectureI18n.t(
                    "ui.the-report-will-be-explained-here-automatically-when-the-interactive",
                  )
                : SimjectureI18n.t(
                    "ui.ask-your-interactive-agent-to-explain-this-report-when-you-are-ready",
                  ),
          ),
          "field-help",
        ),
      );
    }
    appendFallbackStudyBody(card, study, data, snap, report, live, status, projectId, openDetails);
  }
}

function appendFallbackStudyBody(
  card: HTMLElement,
  study: StudySummary,
  data: Record<string, unknown>,
  snap: Record<string, unknown>,
  report: Record<string, unknown>,
  live: Record<string, unknown> | undefined,
  status: string,
  projectId: string,
  openDetails: Set<string | undefined>,
): void {
  const currentState = ws();
  const locale = SimjectureI18n.getLanguage();
  const usage = live?.usage as { input_tokens?: number; output_tokens?: number } | undefined;
  const experiments = (report.experiments as Array<Record<string, unknown>> | undefined) || [];
  const executions = (snap.executions as unknown[] | undefined) || [];
  const reviews = (report.reviews as Array<{ verdict?: Record<string, unknown> }> | undefined) || [];
  const metrics = el("div", undefined, "metrics");
  const metricRows: Array<[unknown, unknown]> = [
    [SimjectureI18n.message("ui.experiments"), experiments.length ?? executions.length ?? 0],
    [SimjectureI18n.message("ui.independent-reviews"), reviews.length],
    [
      SimjectureI18n.message("ui.input-tokens"),
      typeof usage?.input_tokens === "number" ? usage.input_tokens.toLocaleString(locale) : "\u2014",
    ],
    [
      SimjectureI18n.message("ui.output-tokens"),
      typeof usage?.output_tokens === "number" ? usage.output_tokens.toLocaleString(locale) : "\u2014",
    ],
    [
      SimjectureI18n.message("ui.provider-retry-wait"),
      SimjectureI18n.live(() =>
        SimjectureI18n.t("ui.min", {
          p0: Math.round((Number(live?.provider_wait_seconds) || 0) / 60),
        }),
      ),
    ],
    [
      SimjectureI18n.message("ui.time-remaining"),
      SimjectureI18n.live(() =>
        live?.remaining === null
          ? SimjectureI18n.t("ui.unlimited-2")
          : live?.remaining === undefined
            ? "\u2014"
            : SimjectureI18n.t("ui.min", {
                p0: Math.max(0, Math.ceil(Number(live.remaining) / 60)),
              }),
      ),
    ],
  ];
  for (const [label, value] of metricRows) {
    const item = el("div", label);
    item.prepend(el("strong", SimjectureI18n.live(() => String(value))));
    metrics.append(item);
  }
  card.append(metrics);

  const budget = el("div");
  renderStudyBudgetBlock(
    budget,
    study.campaign,
    live?.budget_control as StudyBudgetControl | undefined,
    projectId,
    openDetails,
  );
  card.append(budget);
  card.append(el("p", (live?.activity as string) || "", "field-help"));
  if (live?.background_review) {
    card.append(
      el("p", SimjectureI18n.message("ui.director-reviewing-alongside-the-worker"), "field-help"),
    );
  }
  const usageDetails = live?.usage_details as
    | { requests?: number; requests_without_usage?: number; cache_usage_complete?: boolean; cost_note?: string }
    | undefined;
  if (usageDetails) {
    card.append(
      el(
        "p",
        SimjectureI18n.live(() =>
          SimjectureI18n.t("ui.tracked-requests-without-usage-yet-cache-usage", {
            p0: usageDetails.requests ?? 0,
            p1: usageDetails.requests_without_usage ?? 0,
            p2: usageDetails.cache_usage_complete
              ? SimjectureI18n.t("ui.reported")
              : SimjectureI18n.t("ui.not-fully-reported"),
            p3: SimjectureI18n.known("ui.usage-cost-note", usageDetails.cost_note || ""),
          }),
        ),
        "field-help",
      ),
    );
  }
  const instrument = live?.instrument_requirement as
    | { prefixes?: string[]; satisfied?: boolean }
    | undefined;
  if (instrument?.prefixes?.length) {
    card.append(
      el(
        "p",
        SimjectureI18n.live(() =>
          SimjectureI18n.t("ui.instrument-family-any-of-scientific-qualification-is-separate", {
            p0: instrument.prefixes!.join(SimjectureI18n.t("ui.or")),
            p1: instrument.satisfied
              ? SimjectureI18n.t("ui.available")
              : SimjectureI18n.t("ui.not-available"),
          }),
        ),
        "field-help",
      ),
    );
  }
  appendFallbackStudyControlsAndFiles(card, study, data, snap, report, live, status, openDetails, isProjectReadonly());
}

function appendFallbackStudyControlsAndFiles(
  card: HTMLElement,
  study: StudySummary,
  data: Record<string, unknown>,
  snap: Record<string, unknown>,
  report: Record<string, unknown>,
  live: Record<string, unknown> | undefined,
  status: string,
  openDetails: Set<string | undefined>,
  readonlyMode: boolean,
): void {
  const liveSwarm = live?.swarm as
    | {
        counts?: { active?: number; total?: number };
        effective_max_workers?: number | null;
        swarms?: Array<{ members?: Array<Record<string, unknown>> }>;
        active_workers?: Array<Record<string, unknown>>;
        recent_completed?: Array<Record<string, unknown>>;
      }
    | undefined;
  if ((liveSwarm?.counts?.total || 0) > 0) {
    const box = el("div", undefined, "study-card-swarm");
    const head = el("div", undefined, "study-card-swarm-head");
    const activeCount = liveSwarm?.counts?.active || 0;
    const totalCount = liveSwarm?.counts?.total || 0;
    const capBadge =
      liveSwarm?.effective_max_workers === 0
        ? SimjectureI18n.message("monitor.swarmPausedBadge")
        : liveSwarm?.effective_max_workers != null
          ? SimjectureI18n.message("monitor.swarmCapBadge", { cap: liveSwarm.effective_max_workers })
          : SimjectureI18n.message("monitor.swarmUncappedBadge");
    head.append(
      el("strong", SimjectureI18n.message("workspace.swarm.tab")),
      el("span", SimjectureI18n.message("monitor.swarmSummary", { active: activeCount, total: totalCount }), "swarm-pill"),
      el("span", capBadge, "swarm-pill"),
    );
    box.append(head);
    const workers = (liveSwarm?.swarms || []).flatMap((s) => s.members || []);
    const listed = workers.length
      ? workers
      : [...(liveSwarm?.active_workers || []), ...(liveSwarm?.recent_completed || [])];
    if (listed.length) {
      const listDetails = el("details", undefined, "study-card-swarm-list");
      listDetails.dataset.key = `swarm-${study.campaign}`;
      listDetails.open = openDetails.has(listDetails.dataset.key);
      listDetails.append(
        el("summary", SimjectureI18n.message("workspace.studySwarmWorkers", { count: listed.length })),
      );
      const rows = el("div", undefined, "study-card-swarm-workers");
      const knownRoles = [
        "coordinator",
        "explorer",
        "analyst",
        "solver",
        "verifier",
        "falsifier",
        "critic",
        "synthesizer",
        "worker",
      ];
      for (const w of listed) {
        const row = el("div", undefined, "study-card-swarm-worker");
        const wMeta = el("div", undefined, "study-card-swarm-worker-meta");
        const role = String(w.role || "");
        const roleText = knownRoles.includes(role)
          ? SimjectureI18n.message(`workspace.swarm.role.${role}`)
          : role;
        wMeta.append(el("strong", String(w.name || w.id || "")), el("span", roleText, "swarm-role-badge"));
        const st = String(w.status || "queued");
        row.append(
          wMeta,
          el(
            "span",
            SimjectureI18n.live(() => SimjectureI18n.label(st, st.replaceAll("_", " "))),
            `run-state ${st}`,
          ),
        );
        rows.append(row);
      }
      listDetails.append(rows);
      box.append(listDetails);
    }
    card.append(box);
  }

  const controls = el("div", undefined, "study-controls");
  const snapControls = (snap.controls as Record<string, boolean> | undefined) || {};
  const controlVerbs: Array<[string, unknown, boolean | undefined]> = [
    ["pause", SimjectureI18n.message("ui.pause"), snapControls.can_pause],
    ["resume", SimjectureI18n.message("ui.resume"), snapControls.can_resume],
    ["cancel", SimjectureI18n.message("ui.stop"), snapControls.can_cancel],
  ];
  for (const [verb, label, allowed] of controlVerbs) {
    if (!allowed) continue;
    const b = el("button", label, "secondary");
    b.type = "button";
    b.disabled = readonlyMode;
    b.onclick = () =>
      action(b, async () => {
        const result = await api<{ message?: string }>(
          `/api/campaigns/${encodeURIComponent(study.campaign)}/control/${verb}`,
          {},
        );
        toast(
          SimjectureI18n.live(() =>
            verb === "pause"
              ? SimjectureI18n.t("ui.study-paused-toast")
              : verb === "cancel"
                ? SimjectureI18n.t("ui.study-stopping-toast")
                : SimjectureI18n.known("ui.campaign-resumed-response", result.message || ""),
          ),
        );
        ws().studyRevision = "";
        await h.renderStudies();
      });
    controls.append(b);
  }
  const monitorLink = el("a", SimjectureI18n.message("ui.evidence-review"), "secondary");
  monitorLink.href = window.StudyNavigation.evidence(study.campaign);
  controls.append(monitorLink);
  if (live?.mode === "minimal") {
    const actionKinds: Array<[string, unknown]> = [
      ["continue", SimjectureI18n.message("ui.continue-investigation")],
      ["steer", SimjectureI18n.message("ui.send-guidance")],
    ];
    for (const [kind, label] of actionKinds) {
      if (
        kind === "steer" &&
        ((typeof live.remaining === "number" && live.remaining <= 0) ||
          ["completed", "cancelled", "budget_exhausted"].includes(status))
      ) {
        continue;
      }
      const btn = el("button", label, "secondary");
      btn.type = "button";
      btn.disabled = readonlyMode;
      btn.onclick = () => action(btn, () => h.openResearchAction(study.campaign, kind));
      controls.append(btn);
    }
  }
  card.append(controls);

  if (study.parent_campaign) {
    const parent = el("a", SimjectureI18n.message("ui.continues-an-earlier-study"), "field-help");
    parent.href = `/monitor?campaign=${encodeURIComponent(study.parent_campaign)}`;
    card.append(parent);
  }
  const steering = data.steering as
    | Array<{ delivered_at?: number; created_at: number; message: string }>
    | undefined;
  if (steering?.length) {
    const notes = el("details");
    notes.dataset.key = `steering-${study.campaign}`;
    notes.open = openDetails.has(notes.dataset.key);
    notes.append(
      el(
        "summary",
        SimjectureI18n.live(() =>
          SimjectureI18n.t("ui.operator-guidance-queued", {
            p0: steering.filter((n) => !n.delivered_at).length,
          }),
        ),
      ),
    );
    for (const note of steering) {
      notes.append(
        el(
          "p",
          SimjectureI18n.live(
            () =>
              `${note.delivered_at ? SimjectureI18n.t("ui.included-at-agent-checkpoint") : SimjectureI18n.t("ui.queued")} · ${new Date(note.created_at * 1000).toLocaleString(SimjectureI18n.getLanguage())}`,
          ),
          "field-help",
        ),
        el("p", note.message),
      );
    }
    card.append(notes);
  }

  const findings = el("div", undefined, "study-findings");
  findings.append(window.SimjectureI18n.text(el("p", undefined, "field-help"), "workspace.findingsHelp"));
  const reviews = (report.reviews as Array<{ verdict?: { decision?: string; disposition?: string; rationale?: string } }> | undefined) || [];
  for (const review of reviews) {
    if (!review.verdict) continue;
    const v = review.verdict;
    findings.append(
      el(
        "p",
        SimjectureI18n.live(() =>
          SimjectureI18n.t("workspace.reviewVerdictSummary", {
            decision:
              v.decision === "approved"
                ? SimjectureI18n.t("ui.accepted")
                : SimjectureI18n.t("ui.more-evidence-needed"),
            disposition: SimjectureI18n.label(v.disposition),
            rationale: v.rationale || "",
          }),
        ),
      ),
    );
  }
  if (data.results) {
    const details = el("details");
    details.dataset.key = `results-${study.campaign}`;
    details.open = openDetails.has(details.dataset.key);
    details.append(el("summary", SimjectureI18n.message("ui.scientific-results")));
    const prose = el("div", undefined, "message-content");
    md(prose, data.results);
    details.append(prose);
    findings.append(details);
  }

  const files = el("details");
  files.dataset.key = `files-${study.campaign}`;
  files.open = openDetails.has(files.dataset.key);
  files.append(
    el("summary", SimjectureI18n.message("ui.results-reports-and-simulation-files")),
    el("code", study.path || ""),
  );
  const encodedCampaign = encodeURIComponent(study.campaign);
  const linkFile = (name: string, label: string) => {
    const link = el("a", label);
    link.href = `/api/artifact?campaign=${encodedCampaign}&path=${encodeURIComponent(name)}`;
    const row = el("div", undefined, "file-row");
    row.append(link);
    return row;
  };
  const artifacts = (snap.artifacts as Array<{ path: string; name: string }> | undefined) || [];
  const featuredPaths = [
    "RESULTS_INDEX.md",
    "STUDY_LEDGER.md",
    "research_report.json",
    (data.results_path as string) || "research/RESULTS.md",
  ];
  for (const artifact of artifacts) {
    if (featuredPaths.includes(artifact.path)) files.append(linkFile(artifact.path, artifact.name));
  }
  const experiments = (report.experiments as Array<Record<string, unknown>> | undefined) || [];
  for (const [index, experiment] of experiments.entries()) {
    const binding = experiment.binding as { source?: string } | undefined;
    files.append(
      el(
        "p",
        SimjectureI18n.live(
          () =>
            `${index + 1}. ${String(experiment.key || binding?.source || SimjectureI18n.t("ui.simulation-2"))} · ${SimjectureI18n.label(experiment.status)}`,
        ),
      ),
    );
    for (const output of (experiment.outputs as string[] | undefined) || []) {
      files.append(linkFile(`experiments/${String(experiment.id)}/workspace/${output}`, output));
    }
    if (experiment.machine) {
      files.append(
        el(
          "p",
          SimjectureI18n.live(() =>
            SimjectureI18n.t("ui.machine", {
              p0: String(experiment.machine),
              p1: SimjectureI18n.label(experiment.transport_status || "recorded"),
            }),
          ),
        ),
      );
    }
    const remoteArtifacts = (experiment.remote_artifacts as Record<string, unknown> | undefined) || {};
    const localArtifacts = (experiment.artifacts as Record<string, unknown> | undefined) || {};
    const retained = Object.keys(remoteArtifacts).filter((name) => !localArtifacts[name]);
    if (retained.length) {
      const select = el("select");
      SimjectureI18n.attribute(select, "aria-label", () =>
        SimjectureI18n.t("ui.remote-artifact-to-retrieve"),
      );
      for (const name of retained) select.add(new Option(name, name));
      const fetchBtn = el("button", SimjectureI18n.message("ui.retrieve-from-worker"), "secondary");
      fetchBtn.type = "button";
      fetchBtn.disabled = readonlyMode;
      fetchBtn.onclick = () =>
        action(fetchBtn, async () => {
          await api("fetch-remote-artifact", {
            campaign: study.campaign,
            experiment: experiment.id,
            path: select.value,
          });
          ws().studyRevision = "";
          await h.renderStudies();
          toast(SimjectureI18n.message("ui.artifact-retrieved-and-sha256-verified"));
        });
      files.append(select, fetchBtn);
    }
  }
  const all = el("details");
  all.dataset.key = `all-files-${study.campaign}`;
  all.open = openDetails.has(all.dataset.key);
  all.append(el("summary", SimjectureI18n.message("ui.all-recorded-files")));
  for (const artifact of artifacts) all.append(linkFile(artifact.path, artifact.path));
  files.append(all);
  findings.append(files);
  card.append(findings);
}

export function showStudyExplainer(): void {
  let dismissed = false;
  try {
    dismissed = localStorage.getItem("simjecture-study-explainer-seen") === "true";
  } catch {
    // Ignore storage errors.
  }
  const elNode = $("study-explainer");
  if (elNode) elNode.hidden = dismissed || Boolean(ws().project?.showcase);
}

export function resetReviewControls(): void {
  const reviewBackend = $<HTMLSelectElement>("review-backend");
  const reviewModel = $<HTMLInputElement>("review-model");
  const reviewEffort = $<HTMLSelectElement>("review-effort");
  if (reviewBackend) reviewBackend.value = "";
  if (reviewModel) {
    reviewModel.value = "";
    reviewModel.required = false;
    SimjectureI18n.attribute(reviewModel, "placeholder", () =>
      isHosted()
        ? SimjectureI18n.t("ui.assigned-by-the-host")
        : SimjectureI18n.t("ui.default-conversation-agent-model"),
    );
  }
  if (reviewEffort) {
    reviewEffort.value = "";
    reviewEffort.disabled = isHosted() || ws().readonly;
  }
}

export async function prepareStudy(approach: string): Promise<void> {
  const currentState = ws();
  const id = currentState.project?.id;
  const request = currentState.projectRequest;
  if (!id) return;
  await h.saveConversationAgent("conversation", { onlyIfChanged: true });
  if (ws().project?.id !== id || ws().projectRequest !== request) return;
  await api("prepare", { project: id, approach });
  const updated = await api<ProjectDetail>(`project?id=${encodeURIComponent(id)}`);
  if (ws().project?.id !== id || ws().projectRequest !== request) return;
  ws().project = updated;
  ++ws().projectFetchSeq;
  h.mode("interactive");
  h.renderProject();
  toast(
    SimjectureI18n.live(() =>
      approach === "interview"
        ? SimjectureI18n.t("ui.your-agent-will-ask-focused-questions-in-the-conversation")
        : SimjectureI18n.t("ui.your-agent-is-drafting-the-study-from-this-conversation"),
    ),
  );
}

export async function launchStudy(): Promise<void> {
  const currentState = ws();
  const id = currentState.project?.id;
  if (!id || currentState.loadingProjectId) return;
  const reviewed = currentState.project?.brief;
  const draft = currentState.briefDraft;
  const request = currentState.projectRequest;
  const route = location.hash;
  const stillHere = () =>
    ws().project?.id === id && ws().projectRequest === request && location.hash === route;

  const reviewBackendEl = $<HTMLSelectElement>("review-backend");
  const reviewModelEl = $<HTMLInputElement>("review-model");
  const reviewBackendVal = reviewBackendEl?.value || "";
  const reviewModelVal = (reviewModelEl?.value ?? "").trim();
  const reviewDiffers = Boolean(
    !isHosted() && reviewBackendVal && reviewBackendVal !== currentState.project?.agent?.backend,
  );
  if (reviewDiffers && !reviewModelVal && reviewModelEl) {
    const advanced = reviewModelEl.closest?.<HTMLDetailsElement>("details.advanced");
    if (advanced) advanced.open = true;
    reviewModelEl.required = true;
    reviewModelEl.focus?.();
    throw new Error(SimjectureI18n.t("ui.model-id-for-the-selected-agent"));
  }

  await h.saveConversationAgent("conversation", { onlyIfChanged: true });
  if (!stillHere()) return;
  if (draft !== currentState.briefDraft ||
      JSON.stringify(reviewed) !== JSON.stringify(currentState.project?.brief)) {
    throw new Error(SimjectureI18n.t("workspace.brief.reviewAgain"));
  }
  if (currentState.briefDirty || !currentState.project?.brief) await h.saveBrief();
  if (!stillHere()) return;
  if (currentState.briefDirty) throw new Error(SimjectureI18n.t("workspace.brief.reviewAgain"));
  currentState.launchKey ||= createRequestKey();
  const launchPayload: Record<string, unknown> = {
    project: id,
    request_key: currentState.launchKey,
    expected_brief: currentState.project?.brief,
    capability_directory: $<HTMLSelectElement>("study-tools")?.value ?? "",
    execution_backend: $<HTMLSelectElement>("execution-backend")?.value ?? "",
    director_enabled: Boolean($<HTMLInputElement>("research-director")?.checked),
    allow_solver_development: Boolean($<HTMLInputElement>("solver-development")?.checked),
    judge_model: reviewModelVal,
    judge_backend: reviewBackendVal || null,
    judge_reasoning_effort: $<HTMLSelectElement>("review-effort")?.value || null,
    ...swarmStudyFields(),
  };
  const launched = await api<{ campaign?: string }>("launch", launchPayload);
  const project = await api<ProjectDetail>(`project?id=${encodeURIComponent(id)}`);
  if (!stillHere()) return;
  ws().project = project;
  ++ws().projectFetchSeq;
  ws().routeStudy = launched.campaign || project.studies?.at?.(-1)?.campaign || null;
  h.mode("autonomous");
  h.renderProject();
  await h.renderStudies();
  toast(
    SimjectureI18n.live(() =>
      isHosted() && !ws().hosting?.account
        ? SimjectureI18n.t("ui.research-started-keep-a-tab-open-or-sign-in-to-retain-the-investigat")
        : SimjectureI18n.t("ui.autonomous-study-started-you-can-close-this-page-and-return-later"),
    ),
  );
}

export async function continueStudyFromChat(
  campaign: string,
  guidance: string,
): Promise<Record<string, unknown> | undefined> {
  const currentState = ws();
  if (isProjectReadonly()) throw new Error(SimjectureI18n.t("ui.this-workspace-is-read-only"));
  const projectId = currentState.project?.id;
  const projectRequest = currentState.projectRequest;
  const route = location.hash;
  const cleanGuidance = String(guidance || "").trim();
  if (!campaign || !projectId || !cleanGuidance) {
    throw new Error(SimjectureI18n.t("ui.what-should-the-next-phase-investigate"));
  }
  const cached = currentState.studyCache?.[campaign] as
    | { live?: { budget_control?: { total_seconds?: number } } }
    | undefined;
  const studyRec = (currentState.project?.studies || []).find((s) => s.campaign === campaign);
  const totalSeconds = Number(cached?.live?.budget_control?.total_seconds);
  const studyHours = Number(studyRec?.hours);
  const briefHours = Number(currentState.project?.brief?.hours);
  const bounds = continuationHoursBounds();
  const rawHours =
    (Number.isFinite(totalSeconds) && totalSeconds > 0 ? totalSeconds / 3600 : null) ??
    (Number.isFinite(studyHours) && studyHours > 0 ? studyHours : null) ??
    (Number.isFinite(briefHours) && briefHours > 0 ? briefHours : null) ??
    Number(bounds.defaultValue);
  const maxHours = bounds.max !== null ? Number(bounds.max) : Number.POSITIVE_INFINITY;
  const minHours = Number(bounds.min);
  const hours = Math.min(maxHours, Math.max(minHours, Number(rawHours.toFixed(2))));

  const result = await api<{
    project: string;
    view?: string;
    message?: string;
    preparation_error?: string;
  }>("prepare-continuation", {
    campaign,
    project: projectId,
    approach: "direct",
    guidance: cleanGuidance,
    hours,
    files: [],
  });
  await h.reloadProjects();
  if (ws().projectRequest !== projectRequest || location.hash !== route) return result;
  if (!(await h.openProject(result.project))) return result;
  ws().routeStudy = window.StudyNavigation.selected(ws().project, campaign);
  h.mode(result.view || "autonomous");
  const prepared = $("prepared-brief");
  if (prepared && !prepared.hidden) {
    scrollIntoViewSafe(prepared, { block: "nearest" });
  }
  toastContinuationResult(result);
  return result;
}

export async function openResearchAction(campaign: string, kind: string): Promise<void> {
  const currentState = ws();
  if (currentState.readonly) throw new Error(SimjectureI18n.t("ui.this-workspace-is-read-only"));
  if (currentState.researchAction) return;
  const continuing = kind === "continue";
  const route = location.hash;
  const projectRequest = currentState.projectRequest;
  const project =
    currentState.project?.studies?.some((study) => study.campaign === campaign) ||
    currentState.project?.continuation_draft?.campaign === campaign
      ? currentState.project.id
      : null;
  const active: { route: string; dialog: HTMLDialogElement | null } = { route, dialog: null };
  currentState.researchAction = active;
  let preview: { files: Array<{ path: string; bytes: number }> } | null;
  try {
    preview = continuing
      ? await api<{ files: Array<{ path: string; bytes: number }> }>(
          `continuation-preview?id=${encodeURIComponent(campaign)}`,
        )
      : null;
  } catch (error) {
    if (currentState.researchAction === active) currentState.researchAction = null;
    throw error;
  }
  if (
    currentState.researchAction !== active ||
    location.hash !== route ||
    currentState.projectRequest !== projectRequest
  ) {
    if (currentState.researchAction === active) currentState.researchAction = null;
    return;
  }

  const dialog = el("dialog", undefined, "research-action-dialog");
  active.dialog = dialog;
  SimjectureI18n.attribute(dialog, "aria-label", () =>
    continuing ? SimjectureI18n.t("ui.continue-investigation") : SimjectureI18n.t("ui.send-guidance"),
  );
  const form = el("form");
  form.append(
    el(
      "h2",
      SimjectureI18n.live(() =>
        continuing
          ? SimjectureI18n.t("ui.continue-investigation")
          : SimjectureI18n.t("ui.send-guidance"),
      ),
    ),
  );
  form.append(
    el(
      "p",
      SimjectureI18n.live(() =>
        continuing
          ? SimjectureI18n.t(
              "ui.prepare-a-linked-phase-with-a-new-budget-the-previous-study-stays-un",
            )
          : SimjectureI18n.t(
              "ui.guidance-reaches-the-agent-at-its-next-checkpoint-it-does-not-change",
            ),
      ),
      "field-help",
    ),
  );
  const label = el(
    "label",
    SimjectureI18n.live(() =>
      continuing
        ? SimjectureI18n.t("ui.what-should-the-next-phase-investigate")
        : SimjectureI18n.t("ui.guidance-for-the-agent"),
    ),
  );
  const message = el("textarea");
  message.required = !continuing;
  message.maxLength = 8000;
  message.rows = 6;
  label.append(message);
  form.append(label);
  if (continuing) {
    form.append(
      el(
        "p",
        SimjectureI18n.message(
          "ui.optional-when-preparing-with-an-agent-discuss-the-next-direction-in-",
        ),
        "field-help",
      ),
    );
  }
  const bounds = continuationHoursBounds();
  const hours = el("input");
  hours.type = "number";
  hours.min = bounds.min;
  if (bounds.max !== null) hours.max = bounds.max;
  hours.step = "0.01";
  hours.value = bounds.defaultValue;
  const selection: Array<[HTMLInputElement, string]> = [];
  if (continuing && preview) {
    const budget = el("label", SimjectureI18n.message("ui.new-wall-time-budget-hours"));
    budget.append(hours);
    form.append(budget);
    const files = el("details");
    files.append(
      el(
        "summary",
        SimjectureI18n.live(() =>
          SimjectureI18n.t("ui.working-files-to-inherit-available", { p0: preview!.files.length }),
        ),
      ),
    );
    const list = el("div", undefined, "inherit-file-list");
    preview.files.forEach((file, i) => {
      const row = el("label");
      const check = el("input");
      check.type = "checkbox";
      check.checked = i < 64;
      selection.push([check, file.path]);
      row.append(check, document.createTextNode(`${file.path} · ${bytes(file.bytes)}`));
      list.append(row);
    });
    files.append(list);
    form.append(files);
  }
  const error = el("p", "", "form-error");
  error.setAttribute("role", "alert");
  error.hidden = true;
  form.append(error);

  const controls = el("div", undefined, "study-controls");
  const cancel = el("button", SimjectureI18n.message("ui.cancel"), "secondary");
  cancel.type = "button";
  cancel.onclick = () => dialog.close();
  const submit = el(
    "button",
    SimjectureI18n.live(() =>
      continuing ? SimjectureI18n.t("ui.prepare-directly") : SimjectureI18n.t("ui.send-guidance"),
    ),
    "primary",
  );
  submit.type = "submit";
  submit.value = "direct";
  const withAgent = continuing
    ? el("button", SimjectureI18n.message("ui.prepare-with-agent"), "secondary")
    : null;
  if (withAgent) {
    withAgent.type = "submit";
    withAgent.value = "agent";
  }
  controls.append(cancel, submit);
  if (withAgent) controls.append(withAgent);
  form.append(controls);
  dialog.append(form);
  document.body.append(dialog);

  const key = continuing ? "" : createRequestKey();
  let submitting = false;
  let pointerDownOnBackdrop = false;

  form.onsubmit = async (event) => {
    event.preventDefault();
    if (submitting || !dialog.open) return;
    submitting = true;
    error.hidden = true;
    cancel.disabled = true;
    submit.disabled = true;
    if (withAgent) withAgent.disabled = true;
    const submitter = event.submitter as HTMLButtonElement | null;
    const approach = submitter?.value || "direct";
    try {
      if (continuing) {
        const result = await api<{
          project: string;
          view?: string;
          message?: string;
          preparation_error?: string;
        }>("prepare-continuation", {
          campaign,
          project,
          approach,
          guidance: message.value,
          hours: Number(hours.value),
          files: selection.filter(([c]) => c.checked).map(([, p]) => p),
        });
        const stillHere =
          dialog.open && location.hash === route && ws().projectRequest === projectRequest;
        dialog.close();
        await h.reloadProjects();
        if (!stillHere || location.hash !== route || ws().projectRequest !== projectRequest) return;
        if (!(await h.openProject(result.project))) return;
        ws().routeStudy = window.StudyNavigation.selected(ws().project, campaign);
        h.mode(result.view || "autonomous");
        toastContinuationResult(result);
      } else {
        await api("steer-study", { campaign, message: message.value, request_key: key });
        dialog.close();
        toast(SimjectureI18n.message("ui.guidance-queued-for-the-next-agent-checkpoint"));
        ws().studyRevision = "";
        h.renderStudies().catch((err) => {
          if (!isAbortError(err)) toast(err instanceof Error ? err.message : String(err), true);
        });
      }
    } catch (e) {
      SimjectureI18n.content(error, e instanceof Error ? e.message : String(e));
      error.hidden = false;
      submitting = false;
      cancel.disabled = false;
      submit.disabled = false;
      if (withAgent) withAgent.disabled = false;
    }
  };
  dialog.addEventListener("pointerdown", (event) => {
    pointerDownOnBackdrop = event.target === dialog;
  });
  dialog.addEventListener("click", (event) => {
    if (pointerDownOnBackdrop && event.target === dialog && !submitting) {
      dialog.close();
    }
    pointerDownOnBackdrop = false;
  });
  dialog.addEventListener("cancel", (event) => {
    if (submitting) event.preventDefault();
  });
  dialog.addEventListener("close", () => {
    if (ws().researchAction === active) ws().researchAction = null;
    dialog.remove();
  });
  dialog.showModal();
  message.focus();
}

export function initStudyControllerUi(): void {
  workspaceHooks.renderStudies = renderStudies;
  workspaceHooks.showStudyExplainer = showStudyExplainer;
  workspaceHooks.saveBrief = saveBrief;
  workspaceHooks.openResearchAction = openResearchAction;
  workspaceHooks.continueStudyFromChat = continueStudyFromChat;
  workspaceHooks.resetReviewControls = resetReviewControls;

  const dismissExplainer = $("dismiss-study-explainer");
  if (dismissExplainer) {
    dismissExplainer.onclick = () => {
      try {
        localStorage.setItem("simjecture-study-explainer-seen", "true");
      } catch {
        // Ignore storage errors.
      }
      const explainer = $("study-explainer");
      if (explainer) explainer.hidden = true;
      $("autonomous-mode")?.focus();
    };
  }

  const interactiveModeBtn = $("interactive-mode");
  if (interactiveModeBtn) interactiveModeBtn.onclick = () => h.mode("interactive");
  const autonomousModeBtn = $("autonomous-mode");
  if (autonomousModeBtn) autonomousModeBtn.onclick = () => h.mode("autonomous");
  const openBriefBtn = $("open-brief");
  if (openBriefBtn) openBriefBtn.onclick = () => h.mode("autonomous");

  const newStudyBtn = $<HTMLButtonElement>("new-study");
  if (newStudyBtn) {
    newStudyBtn.onclick = () =>
      action(newStudyBtn, async () => {
        const currentState = ws();
        const id = currentState.project?.id;
        const request = currentState.projectRequest;
        if (!id) return;
        await api("new-study", { project: id });
        const updated = await api<ProjectDetail>(`project?id=${encodeURIComponent(id)}`);
        if (ws().project?.id !== id || ws().projectRequest !== request) return;
        ws().project = updated;
        ++ws().projectFetchSeq;
        ws().briefDirty = false;
        ws().briefDraft = null;
        ws().launchKey = null;
        h.renderProject(true);
        scrollIntoViewSafe($("study-preparation"), { block: "center" });
      });
  }

  const grillBtn = $<HTMLButtonElement>("grill-me");
  if (grillBtn) grillBtn.onclick = () => action(grillBtn, () => prepareStudy("interview"));
  const draftBtn = $<HTMLButtonElement>("draft-study");
  if (draftBtn) draftBtn.onclick = () => action(draftBtn, () => prepareStudy("draft"));
  const contBtn = $<HTMLButtonElement>("continuation-chat");
  if (contBtn) contBtn.onclick = () => action(contBtn, () => prepareStudy("continuation"));

  const reviseBtn = $("revise-study");
  if (reviseBtn) {
    reviseBtn.onclick = () => {
      h.mode("interactive");
      const chatInput = $<HTMLTextAreaElement>("chat-input");
      if (chatInput) {
        chatInput.value = SimjectureI18n.t("ui.revise-study-prefix");
        globalThis.WorkspaceComposer?.update("chat-input");
        chatInput.focus();
      }
    };
  }

  const briefForm = $<HTMLFormElement>("brief-form");
  if (briefForm) {
    briefForm.oninput = () => {
      const state = ws();
      state.briefDirty = true;
      state.briefDraft = briefPayload();
      state.launchKey = null;
      if (state.project?.brief) renderPreparedBrief(state.project);
    };
    briefForm.onsubmit = (e) => {
      e.preventDefault();
      void action($<HTMLButtonElement>("launch-study"), launchStudy);
    };
  }

  const swarmToggle = $<HTMLInputElement>("study-swarm");
  if (swarmToggle) {
    swarmToggle.onchange = () => {
      const enabled = swarmToggle.checked;
      const cap = $<HTMLInputElement>("study-max-swarm-workers");
      if (cap) {
        cap.disabled = isHosted() || ws().readonly || !enabled;
        if (!enabled) cap.value = "";
      }
    };
  }

  const saveBriefBtn = $<HTMLButtonElement>("save-brief");
  if (saveBriefBtn) {
    saveBriefBtn.onclick = () =>
      action(saveBriefBtn, async () => {
        const id = ws().project?.id;
        await saveBrief();
        if (ws().project?.id === id) {
          toast(SimjectureI18n.message(ws().briefDirty
            ? "workspace.brief.newerEdits"
            : "ui.study-brief-saved"));
        }
      });
  }

  const startPreparedBtn = $<HTMLButtonElement>("start-prepared-study");
  if (startPreparedBtn) {
    startPreparedBtn.onclick = () => action(startPreparedBtn, launchStudy);
  }
}
