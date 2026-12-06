import { icon } from "../shared/icons.ts";
import { sanitizeMarkdownFragment } from "../shared/markdown-sanitize.ts";
import {
  artifactHref,
  bindDisclosureState,
  bindInlineStudyFileLink,
  compactNumber,
  computeResultsSig,
  el,
  formatClock,
  formatDateTime,
  formatStudyDuration,
  isActiveStudyStatus,
  isTerminalStudyStatus,
  pathBasename,
  runLockedAction,
  safeHref,
  sentenceCase,
  steeringMessages,
  truncateText,
} from "./state.ts";
import type {
  CampaignUiState,
  StudyLiveContext,
  StudyLiveState,
  StudyMarkdownRenderer,
  StudyRightSlots,
} from "./types.ts";

const renderedResultsCache = new WeakMap<CampaignUiState, { sig: string; node: HTMLDivElement }>();

function makeSectionSummary(message: unknown): HTMLElement {
  const summary = el("summary", undefined, "study-inspector-section-summary");
  summary.append(icon("chevron-right", { size: 12 }), el("span", message));
  return summary;
}

function renderVerifiedImports(
  ctx: StudyLiveContext,
  uiState: CampaignUiState,
  fmtBytes: (n: number) => string,
  rightSlots: StudyRightSlots | null,
): HTMLDetailsElement | null {
  const { study, data, hosted } = ctx;
  if (hosted) return null;
  const imports = data?.live?.swarm_imports || [];
  if (!imports.length) return null;

  const details = bindDisclosureState(
    el("details", undefined, "study-inspector-section study-evidence-imports"),
    `imports-${study.campaign}`,
    uiState,
    true,
  );
  details.append(
    makeSectionSummary(
      SimjectureI18n.message("workspace.studyLive.verifiedImportsHeading", {
        count: imports.length,
      }),
    ),
  );
  const list = el("div", undefined, "study-inspector-section-body study-import-list");
  for (const imp of imports) {
    const item = el("div", undefined, "study-import-item");
    const fullPath = String(imp.destination || imp.artifact || "");
    const baseName = pathBasename(fullPath) || fullPath;
    const top = el("div", undefined, "study-import-row-top");
    let nameEl: HTMLAnchorElement | HTMLSpanElement;
    if (fullPath) {
      const anchor = el("a", baseName, "study-import-name");
      anchor.href = artifactHref(study.campaign, fullPath);
      anchor.target = "_blank";
      anchor.rel = "noopener noreferrer";
      bindInlineStudyFileLink(anchor, study.campaign, fullPath, rightSlots, ctx);
      nameEl = anchor;
    } else {
      nameEl = el("span", baseName, "study-import-name");
    }
    if (fullPath) nameEl.title = fullPath;
    top.append(nameEl);
    if (imp.bytes != null) top.append(el("span", fmtBytes(imp.bytes), "study-import-size"));
    item.append(top);

    const meta = el("div", undefined, "study-import-row-meta");
    const worker = String(imp.worker_name || imp.worker_id || "");
    if (worker) meta.append(el("span", worker));
    if (worker && imp.sha256) meta.append(el("span", "\u00b7", "study-import-sep"));
    if (imp.sha256) {
      const sha = el(
        "span",
        SimjectureI18n.message("workspace.studyLive.swarmImportSha", {
          digest: String(imp.sha256).slice(0, 12),
        }),
        "study-live-sha-badge",
      );
      sha.title = String(imp.sha256);
      meta.append(sha);
    }
    if (meta.childElementCount) item.append(meta);
    list.append(item);
  }
  details.append(list);
  return details;
}

function renderSafeMarkdownInto(
  container: HTMLElement,
  markdown: string,
  renderMarkdown?: StudyMarkdownRenderer,
): void {
  if (typeof renderMarkdown === "function") {
    if (renderMarkdown.length === 1) {
      const out = (renderMarkdown as (md: string) => unknown)(markdown);
      if (typeof Node !== "undefined" && out instanceof Node) {
        container.append(out);
        return;
      }
      if (typeof out === "string") {
        container.append(sanitizeMarkdownFragment(out));
        return;
      }
    }
    const out = (renderMarkdown as (target: HTMLElement, md: string) => unknown)(
      container,
      markdown,
    );
    if (container.childNodes.length > 0 || container.textContent) return;
    if (typeof Node !== "undefined" && out instanceof Node && out !== container) {
      container.append(out);
      return;
    }
    if (typeof out === "string") {
      container.append(sanitizeMarkdownFragment(out));
      return;
    }
    return;
  }
  container.textContent = String(markdown);
}

function renderGuidanceDisclosure(
  ctx: StudyLiveContext,
  uiState: CampaignUiState,
): HTMLDetailsElement | null {
  const { study, data } = ctx;
  const steering = steeringMessages(data);
  if (!steering.length) return null;
  const notes = bindDisclosureState(
    el("details", undefined, "study-inspector-section"),
    `steering-${study.campaign}`,
    uiState,
  );
  notes.append(
    makeSectionSummary(
      SimjectureI18n.live(() =>
        SimjectureI18n.t("ui.operator-guidance-queued", {
          p0: steering.filter((n) => !n.delivered_at).length,
        }),
      ),
    ),
  );

  const body = el("div", undefined, "study-inspector-section-body");
  for (const note of steering) {
    const row = el("div", undefined, "study-inspector-note-item");
    row.append(
      el(
        "p",
        SimjectureI18n.live(() => {
          const timeStr = formatDateTime(note.created_at);
          return `${
            note.delivered_at
              ? SimjectureI18n.t("ui.included-at-agent-checkpoint")
              : SimjectureI18n.t("ui.queued")
          }${timeStr ? ` \u00b7 ${timeStr}` : ""}`;
        }),
        "field-help",
      ),
      el("p", String(note.message || ""), "study-inspector-note-msg"),
    );
    body.append(row);
  }
  notes.append(body);
  return notes;
}

function renderResultsDisclosure(
  ctx: StudyLiveContext,
  uiState: CampaignUiState,
): HTMLDetailsElement | null {
  const { study, data } = ctx;
  if (!data?.results) return null;
  const rawResults = String(data.results);
  const resultsSig = computeResultsSig(study.campaign, rawResults);

  const resDetails = bindDisclosureState(
    el("details", undefined, "study-inspector-section"),
    `results-${study.campaign}`,
    uiState,
  );
  resDetails.append(makeSectionSummary(SimjectureI18n.message("ui.scientific-results")));

  const body = el("div", undefined, "study-inspector-section-body");
  const mountResultsContent = () => {
    const cached = renderedResultsCache.get(uiState);
    if (cached && cached.sig === resultsSig) {
      if (cached.node.parentElement !== body) {
        body.replaceChildren(cached.node);
      }
      uiState.slotSigs.resultsSig = resultsSig;
      uiState.resultsCache = { sig: resultsSig, rendered: true };
      return;
    }
    const prose = el("div", undefined, "message-content");
    renderSafeMarkdownInto(prose, rawResults, ctx.renderMarkdown);
    renderedResultsCache.set(uiState, { sig: resultsSig, node: prose });
    body.replaceChildren(prose);
    uiState.slotSigs.resultsSig = resultsSig;
    uiState.resultsCache = { sig: resultsSig, rendered: true };
  };

  if (resDetails.open) {
    mountResultsContent();
  } else {
    uiState.resultsCache = { sig: resultsSig, rendered: false };
    resDetails.addEventListener("toggle", () => {
      if (resDetails.open) {
        mountResultsContent();
      }
    });
  }

  resDetails.append(body);
  return resDetails;
}

function renderFilesDisclosure(
  ctx: StudyLiveContext,
  uiState: CampaignUiState,
  rightSlots: StudyRightSlots | null,
): HTMLDetailsElement {
  const { study, data, readonly, hosted } = ctx;
  const campaign = study.campaign;
  const snap = data?.snapshot || {};
  const report = data?.report || {};

  const files = bindDisclosureState(
    el("details", undefined, "study-inspector-section"),
    `files-${campaign}`,
    uiState,
  );
  files.append(
    makeSectionSummary(SimjectureI18n.message("ui.results-reports-and-simulation-files")),
  );
  const body = el("div", undefined, "study-inspector-section-body");
  if (study.path) body.append(el("code", String(study.path), "study-live-path"));

  const linkFile = (name: string, label: string): HTMLDivElement => {
    const link = el("a", String(label));
    link.href = artifactHref(campaign, name);
    link.target = "_blank";
    link.rel = "noopener noreferrer";
    bindInlineStudyFileLink(link, campaign, name, rightSlots, ctx);
    const row = el("div", undefined, "file-row");
    row.append(link);
    return row;
  };

  const primaryPaths = [
    "RESULTS_INDEX.md",
    "STUDY_LEDGER.md",
    "research_report.json",
    data?.results_path || "research/RESULTS.md",
  ];
  for (const artifact of snap.artifacts || []) {
    if (primaryPaths.includes(artifact.path)) {
      body.append(linkFile(artifact.path, artifact.name || artifact.path));
    }
  }
  const reportExps = Array.isArray(report.experiments) ? report.experiments : [];
  for (const [index, experiment] of reportExps.entries()) {
    body.append(
      el(
        "p",
        SimjectureI18n.live(
          () =>
            `${index + 1}. ${
              experiment.key || experiment.binding?.source || SimjectureI18n.t("ui.simulation-2")
            } \u00b7 ${SimjectureI18n.label(
              experiment.status,
              String(experiment.status || "").replaceAll("_", " "),
            )}`,
        ),
      ),
    );
    for (const output of Array.isArray(experiment.outputs) ? experiment.outputs : []) {
      body.append(linkFile(`experiments/${experiment.id}/workspace/${output}`, output));
    }
    if (experiment.machine) {
      body.append(
        el(
          "p",
          SimjectureI18n.live(() =>
            SimjectureI18n.t("ui.machine", {
              p0: experiment.machine || "",
              p1: SimjectureI18n.label(
                experiment.transport_status || "recorded",
                String(experiment.transport_status || "recorded").replaceAll("_", " "),
              ),
            }),
          ),
          "field-help",
        ),
      );
    }

    const retained = Object.keys(experiment.remote_artifacts || {}).filter(
      (name) => !experiment.artifacts?.[name],
    );
    if (retained.length && !hosted) {
      const remoteRow = el("div", undefined, "study-live-remote-row");
      const select = el("select");
      SimjectureI18n.attribute(select, "aria-label", () =>
        SimjectureI18n.t("ui.remote-artifact-to-retrieve"),
      );
      for (const name of retained) select.add(new Option(name, name));
      const savedChoice = uiState.remoteArtifactSelection.get(experiment.id);
      if (savedChoice && retained.includes(savedChoice)) {
        select.value = savedChoice;
      }
      select.onchange = () => {
        uiState.remoteArtifactSelection.set(experiment.id, select.value);
      };
      const actionKey = `remote-artifact:${experiment.id}`;
      const fetchBtn = el("button", SimjectureI18n.message("ui.retrieve-from-worker"), "secondary");
      fetchBtn.type = "button";
      fetchBtn.disabled = Boolean(readonly) || uiState.pendingActions.has(actionKey);
      fetchBtn.onclick = () =>
        runLockedAction(uiState, actionKey, fetchBtn, ctx, async () => {
          await ctx.api("fetch-remote-artifact", {
            campaign,
            experiment: experiment.id,
            path: select.value,
          });
          ctx.toast?.(SimjectureI18n.message("ui.artifact-retrieved-and-sha256-verified"));
          await ctx.onRefresh?.();
        });
      remoteRow.append(select, fetchBtn);
      body.append(remoteRow);
    }
  }
  const allFiles = bindDisclosureState(
    el("details", undefined, "study-inspector-subdetails"),
    `all-files-${campaign}`,
    uiState,
  );
  allFiles.append(
    el("summary", SimjectureI18n.message("ui.all-recorded-files"), "study-inspector-subsummary"),
  );
  for (const artifact of snap.artifacts || []) {
    allFiles.append(linkFile(artifact.path, artifact.path));
  }
  body.append(allFiles);
  files.append(body);
  return files;
}

function buildKvRow(labelKey: string, valueNode: HTMLElement): HTMLDivElement {
  const row = el("div", undefined, "study-kv-row");
  row.append(el("span", SimjectureI18n.message(labelKey), "study-kv-label"), valueNode);
  return row;
}

function renderKvTokens(
  live: StudyLiveState,
  uiState: CampaignUiState,
): HTMLDetailsElement | null {
  const u = live?.usage;
  if (!u || (u.input_tokens == null && u.output_tokens == null)) return null;
  const input = Number(u.input_tokens || 0);
  const output = Number(u.output_tokens || 0);
  const cached = u.cached_input_tokens ?? u.cached_tokens;
  const reasoning = u.reasoning_output_tokens ?? u.reasoning_tokens;
  const details = live?.usage_details;
  const hasExtra = cached != null || reasoning != null;

  const tokDetails = bindDisclosureState(
    el("details", undefined, "study-kv-tokens"),
    "kv-tokens",
    uiState,
  );
  const summary = el("summary", undefined, "study-kv-tokens-summary");
  const labelWrap = el("span", undefined, "study-kv-tokens-label");
  labelWrap.append(
    icon("chevron-right", { size: 12 }),
    el("span", SimjectureI18n.message("workspace.studyLive.kvTokens")),
  );
  summary.append(
    labelWrap,
    el("span", SimjectureI18n.live(() => compactNumber(input + output)), "study-kv-tokens-total"),
  );
  tokDetails.append(summary);

  const grid = el("div", undefined, "study-kv-tokens-grid");
  const cells: Array<[string, () => string]> = [
    ["workspace.studyLive.tokIn", () => compactNumber(input)],
    ["workspace.studyLive.tokOut", () => compactNumber(output)],
  ];
  if (hasExtra) {
    cells.push(
      [
        "workspace.studyLive.tokCached",
        () => (details?.cache_usage_complete === false || cached == null ? "\u2014" : compactNumber(cached)),
      ],
      [
        "workspace.studyLive.tokReasoning",
        () =>
          details?.reasoning_usage_complete === false || reasoning == null
            ? "\u2014"
            : compactNumber(reasoning),
      ],
    );
  }
  for (const [key, valFn] of cells) {
    const cell = el("div", undefined, "study-kv-token-cell");
    cell.append(
      el("span", SimjectureI18n.message(key), "study-kv-token-k"),
      el("span", SimjectureI18n.live(valFn), "study-kv-token-v"),
    );
    grid.append(cell);
  }
  tokDetails.append(grid);
  return tokDetails;
}

function renderStudyPanelInfo(
  ctx: StudyLiveContext,
  uiState: CampaignUiState,
  status: string,
): DocumentFragment {
  const { study, data } = ctx;
  const campaign = study.campaign;
  const snap = data?.snapshot || {};
  const live = data?.live || {};
  const terminal = isTerminalStudyStatus(status);
  const frag = document.createDocumentFragment();

  if (Array.isArray(ctx.studies) && ctx.studies.length > 1) {
    const wrap = el("div", undefined, "study-panel-selector-wrap");
    const select = el("select", undefined, "study-panel-select");
    SimjectureI18n.attribute(select, "aria-label", () =>
      SimjectureI18n.t("workspace.studyLive.studySelectorLabel"),
    );
    for (const s of [...ctx.studies].reverse()) {
      const label = `${s.campaign_id ? `${s.campaign_id} \u00b7 ` : ""}${truncateText(s.question || s.campaign, 44)}`;
      select.add(new Option(label, s.campaign));
    }
    select.value = campaign;
    select.onchange = () => {
      if (select.value && select.value !== campaign) ctx.onSelectStudy?.(select.value);
    };
    wrap.append(select);
    frag.append(wrap);
  }

  const kv = el("div", undefined, "study-kv-list");
  const round = live.round ?? snap.snapshot?.round ?? null;
  const phaseVal = el("span", undefined, "study-kv-value");
  phaseVal.append(
    el(
      "span",
      SimjectureI18n.live(() => {
        const stText = sentenceCase(SimjectureI18n.label(status, status.replaceAll("_", " ")));
        if (round != null && Number(round) > 0) {
          return `${stText} \u00b7 ${SimjectureI18n.t("workspace.studyLive.roundBadge", { round })}`;
        }
        return stText;
      }),
    ),
  );
  if (study.external_cli) {
    phaseVal.append(
      el("span", SimjectureI18n.message("workspace.studyLive.cliBadge"), "study-live-chip study-live-cli-chip"),
    );
  }
  kv.append(buildKvRow("workspace.studyLive.kvPhase", phaseVal));

  let timeText: unknown = null;
  if (!terminal) {
    if (live?.remaining === null) {
      timeText = SimjectureI18n.message("ui.unlimited-2");
    } else if (typeof live?.remaining === "number") {
      const remaining = formatStudyDuration(live.remaining);
      const deadline =
        live.budget_control?.deadline ||
        snap?.snapshot?.deadline ||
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
  } else if (typeof live?.elapsed === "number" && live.elapsed > 0) {
    timeText = SimjectureI18n.message("workspace.studyLive.elapsedLabel", {
      elapsed: formatStudyDuration(live.elapsed),
    });
  }
  if (timeText) {
    kv.append(buildKvRow("workspace.studyLive.kvTime", el("span", timeText, "study-kv-value is-tabular")));
  }

  const backendLabel = [live.backend || snap.engine?.name, live.model || snap.engine?.model]
    .filter(Boolean)
    .join(" \u00b7 ");
  if (backendLabel) {
    const modelVal = el("span", String(backendLabel), "study-kv-value is-mono");
    modelVal.title = String(backendLabel);
    kv.append(buildKvRow("workspace.studyLive.kvModel", modelVal));
  }

  const tokRow = renderKvTokens(live, uiState);
  if (tokRow) kv.append(tokRow);
  frag.append(kv);
  return frag;
}

function renderStudyPanelControls(
  ctx: StudyLiveContext,
  uiState: CampaignUiState,
  status: string,
): HTMLDivElement {
  const { study, data, readonly, hosted } = ctx;
  const campaign = study.campaign;
  const snap = data?.snapshot || {};
  const live = data?.live || {};
  const controls = snap.controls || {};
  const terminal = isTerminalStudyStatus(status);
  const hasControls = Boolean(controls.can_pause || controls.can_resume || controls.can_cancel);
  const liveNowActive = typeof live.now?.active === "boolean" ? live.now.active : null;
  const isActiveStudy =
    !terminal &&
    (liveNowActive !== null
      ? liveNowActive || status === "paused" || hasControls
      : isActiveStudyStatus(status) || status === "paused" || hasControls);

  let budgetHost: HTMLDivElement | null = null;
  const budgetButtons: HTMLButtonElement[] = [];
  if (typeof ctx.renderBudget === "function") {
    budgetHost = el("div", undefined, "study-live-budget");
    ctx.renderBudget(budgetHost, study, data);
    const history = budgetHost.querySelector(
      "details[data-budget-history]",
    ) as HTMLDetailsElement | null;
    if (history) {
      const key = history.dataset.key || `budget-${campaign}`;
      bindDisclosureState(history, key, uiState);
    }
    const heading = budgetHost.querySelector(".study-budget-heading");
    if (heading) {
      for (const btn of [...heading.querySelectorAll(":scope > button")].reverse()) {
        if (btn instanceof HTMLButtonElement) {
          btn.classList.add("study-panel-btn");
          budgetButtons.push(btn);
        }
      }
      heading.remove();
    }
  }

  const section = el("div", undefined, "study-panel-section");
  const actionsGrid = el("div", undefined, "study-panel-actions-grid");
  if (!readonly) {
    const verbs: Array<[string, string, boolean, string]> = [
      ["pause", "ui.pause", Boolean(!hosted && controls.can_pause), ""],
      ["resume", "ui.resume", Boolean(!hosted && controls.can_resume), ""],
      ["cancel", "ui.stop", Boolean(controls.can_cancel), " is-danger"],
    ];
    for (const [verb, key, allowed, extraCls] of verbs) {
      if (!allowed) continue;
      const actionKey = `control:${verb}`;
      const btn = el("button", SimjectureI18n.message(key), `secondary study-panel-btn${extraCls}`);
      btn.type = "button";
      btn.disabled = uiState.pendingActions.has(actionKey);
      btn.onclick = () =>
        runLockedAction(uiState, actionKey, btn, ctx, async () => {
          const res = await ctx.api<{ message?: string }>(
            `/api/campaigns/${encodeURIComponent(campaign)}/control/${verb}`,
            {},
          );
          ctx.toast?.(
            SimjectureI18n.live(() =>
              verb === "pause"
                ? SimjectureI18n.t("ui.study-paused-toast")
                : verb === "cancel"
                  ? SimjectureI18n.t("ui.study-stopping-toast")
                  : SimjectureI18n.known("ui.campaign-resumed-response", res?.message || ""),
            ),
          );
          await ctx.onRefresh?.();
        });
      actionsGrid.append(btn);
    }
  }

  if (!terminal && !readonly) {
    for (const btn of budgetButtons) actionsGrid.append(btn);
  }
  if (actionsGrid.childElementCount) {
    if (actionsGrid.childElementCount === 1) actionsGrid.classList.add("is-single");
    section.append(actionsGrid);
  }

  const minimalOrDefault = live.mode === "minimal" || !live.mode;
  if (!isActiveStudy && !readonly && !hosted && minimalOrDefault) {
    const actionKey = "continuation";
    const contBtn = el(
      "button",
      SimjectureI18n.message("ui.continue-investigation"),
      "study-panel-continue-btn",
    );
    contBtn.type = "button";
    contBtn.disabled = uiState.pendingActions.has(actionKey);
    contBtn.onclick = () =>
      runLockedAction(uiState, actionKey, contBtn, ctx, async () => {
        await ctx.onOpenResearchAction?.("continuation", study, data);
      });
    section.append(contBtn);
  }

  if (budgetHost && budgetHost.childElementCount) section.append(budgetHost);

  const hasControlsAbove = section.childElementCount > 0;
  const evRow = el(
    "div",
    undefined,
    hasControlsAbove ? "study-panel-evidence-row has-controls-above" : "study-panel-evidence-row",
  );
  const defaultEvidenceHref = `/monitor?campaign=${encodeURIComponent(campaign)}`;
  const evLink = el("a", SimjectureI18n.message("ui.evidence-review"), "study-live-evidence-link");
  evLink.href = safeHref(ctx.evidenceHref, defaultEvidenceHref);
  evRow.append(evLink);
  section.append(evRow);
  return section;
}

export function renderInspectorStudy(
  ctx: StudyLiveContext,
  uiState: CampaignUiState,
  fmtBytes: (n: number) => string,
  status: string,
  rightSlots: StudyRightSlots | null,
): HTMLElement {
  const section = el("section", undefined, "study-panel");
  section.append(renderStudyPanelInfo(ctx, uiState, status));
  section.append(renderStudyPanelControls(ctx, uiState, status));

  const disclosures = el("div", undefined, "study-inspector-sections");
  const importsBox = renderVerifiedImports(ctx, uiState, fmtBytes, rightSlots);
  if (importsBox) disclosures.append(importsBox);
  const guidance = renderGuidanceDisclosure(ctx, uiState);
  if (guidance) disclosures.append(guidance);
  const results = renderResultsDisclosure(ctx, uiState);
  if (results) disclosures.append(results);
  disclosures.append(renderFilesDisclosure(ctx, uiState, rightSlots));
  section.append(disclosures);
  return section;
}
