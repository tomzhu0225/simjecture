import { icon, type IconName } from "../shared/icons.ts";
import {
  activeState,
  artifactUrl,
  capitalize,
  clear,
  compactNumber,
  element,
  formatBytes,
  formatDuration,
  formatInteger,
  formatTimeLocalized,
  getEl,
  markdownBlock,
  paragraph,
  signature,
  type MonitorEngineEvent,
  type MonitorSnapshotInner,
  type MonitorSnapshotPayload,
  type MonitorSwarmData,
} from "./state.ts";
import { patchSwarmWorkerTimers, renderStudySwarmInto } from "./study-swarm.ts";

let controlCampaignCb: (action: string) => Promise<void> = async () => {};

export function setTraceControlCallback(cb: (action: string) => Promise<void>): void {
  controlCampaignCb = cb;
}

export function stripVolatileTraceFields(engine: Record<string, unknown> | null | undefined): unknown {
  if (!engine || typeof engine !== "object") return engine ?? null;
  const clone: Record<string, unknown> = { ...engine };
  delete clone.remaining_seconds;
  delete clone.elapsed_seconds;
  delete clone.updated_at;
  if (clone.budget_control && typeof clone.budget_control === "object") {
    const budget = { ...(clone.budget_control as Record<string, unknown>) };
    delete budget.remaining_seconds;
    clone.budget_control = budget;
  }
  if (clone.swarm && typeof clone.swarm === "object") {
    const swarm = { ...(clone.swarm as Record<string, unknown>) };
    if (Array.isArray(swarm.swarms)) {
      swarm.swarms = swarm.swarms.map((entry) => {
        if (!entry || typeof entry !== "object") return entry;
        const rec = { ...(entry as Record<string, unknown>) };
        if (Array.isArray(rec.members)) {
          rec.members = rec.members.map((member) => {
            if (!member || typeof member !== "object") return member;
            const copy = { ...(member as Record<string, unknown>) };
            delete copy.elapsed_seconds;
            return copy;
          });
        }
        return rec;
      });
    }
    clone.swarm = swarm;
  }
  return clone;
}

export function computeTraceSignature(
  snapshot: MonitorSnapshotInner | null | undefined,
  engine: Record<string, unknown> | null | undefined,
): string {
  return signature([
    snapshot?.recent_events || [],
    snapshot?.warnings || [],
    snapshot?.token_usage || null,
    stripVolatileTraceFields(engine),
  ]);
}

function eventMarkIcon(kind?: string): SVGSVGElement {
  const map: Record<string, IconName> = {
    assistant: "role-agent",
    adjudication: "role-director",
    tool: "check",
    tool_heartbeat: "clock",
    control: "terminal",
    retry: "refresh",
    compaction: "collapse",
    route: "branch",
    session: "server",
    job: "tools",
    agent: "role-agent",
    model: "role-director",
    turn: "play",
  };
  return icon(map[kind || ""] || "tools", { size: 14 });
}

function makeEventMark(iconName: IconName): HTMLSpanElement {
  const mark = element("span", "event-mark");
  mark.append(icon(iconName, { size: 14 }));
  return mark;
}

function computeRemainingWallSeconds(snapshot: MonitorSnapshotInner): number | null {
  return snapshot.configured_wall_seconds == null
    ? null
    : Math.max(0, snapshot.configured_wall_seconds - (snapshot.elapsed_wall_seconds || 0));
}

function bindLoopTiming(node: Element, remainingSeconds: number | null): void {
  SimjectureI18n.bindText(node, () =>
    remainingSeconds == null
      ? SimjectureI18n.t("ui.no-wall-time-estimate")
      : SimjectureI18n.t("ui.remaining", { p0: formatDuration(remainingSeconds) }),
  );
}

export function patchTraceTimers(data: MonitorSnapshotPayload): void {
  const container = getEl("loop-progress");
  const timingEl = container?.querySelector(".loop-timing");
  if (timingEl && data.snapshot) {
    bindLoopTiming(timingEl, computeRemainingWallSeconds(data.snapshot));
  }
  patchSwarmWorkerTimers(data.engine?.swarm as MonitorSwarmData | undefined);
}

export function renderLoopProgress(data: MonitorSnapshotPayload): void {
  const snapshot = data.snapshot || {};
  const engine = data.engine || { name: "native", status: "idle", activity: [] };
  const container = getEl("loop-progress");
  if (!container) return;
  const st = activeState();

  if (["minimal", "frontier"].includes(String(engine.mode || ""))) {
    const sig = signature(["minimal", engine.mode, engine.status, engine.current_activity]);
    if (st.loopSignature === sig && container.childElementCount > 0) return;
    st.loopSignature = sig;
    clear(container);
    const heading = element("div", "loop-heading");
    heading.append(
      element("strong", null, SimjectureI18n.message("ui.agent-owned-investigation")),
      element(
        "span",
        "role-badge",
        SimjectureI18n.live(
          () => SimjectureI18n.label(engine.status) || SimjectureI18n.t("status.initialized"),
        ),
      ),
    );
    container.append(
      heading,
      paragraph(
        "loop-detail",
        SimjectureI18n.live(() =>
          engine.current_activity === engine.status
            ? SimjectureI18n.label(engine.status)
            : engine.current_activity || SimjectureI18n.t("ui.reading-durable-state"),
        ),
      ),
    );
    return;
  }

  const loop = snapshot.loop_state || {
    stage: "falsification",
    role: "falsifier",
    cycle: 1,
    status: "active",
    active_claim_id: "claim_root",
    detail: "Searching for a counterexample.",
  };
  const currentEngineEvent = [...(engine.activity || [])].reverse().find(
    (event) =>
      ["running", "waiting"].includes(String(event.status || "")) ||
      ["retry", "compaction", "route", "session"].includes(String(event.kind || "")),
  );
  const sig = signature([
    "loop",
    engine.name,
    loop.stage,
    loop.role,
    loop.cycle,
    loop.status,
    loop.active_claim_id,
    loop.detail,
    currentEngineEvent || null,
  ]);
  const remainingSeconds = computeRemainingWallSeconds(snapshot);
  if (st.loopSignature === sig && container.childElementCount > 0) {
    const timingEl = container.querySelector(".loop-timing");
    if (timingEl) bindLoopTiming(timingEl, remainingSeconds);
    return;
  }
  st.loopSignature = sig;
  clear(container);
  container.dataset.stage = loop.stage || "falsification";
  container.dataset.status = loop.status || "active";

  const heading = element("div", "loop-heading");
  const title = element("div", "loop-title");
  const engineLabel = SimjectureI18n.live(() =>
    engine.name === "dsh"
      ? SimjectureI18n.t("ui.dsh-autonomous-researcher")
      : SimjectureI18n.label(loop.role, capitalize(loop.role)),
  );
  title.append(
    element("span", "role-badge", engineLabel),
    element(
      "strong",
      null,
      SimjectureI18n.live(() =>
        SimjectureI18n.t("ui.cycle", {
          p0: SimjectureI18n.label(loop.stage, capitalize(loop.stage)),
          p1: loop.cycle || 1,
        }),
      ),
    ),
  );
  const timing = element("span", "loop-timing");
  bindLoopTiming(timing, remainingSeconds);
  heading.append(title, timing);
  container.append(heading);

  const stageLabels: Array<[string, unknown]> = [
    ["commissioning", SimjectureI18n.message("ui.commission")],
    ["falsification", SimjectureI18n.message("ui.falsify")],
    ["repair", SimjectureI18n.message("ui.repair")],
    ["adjudication", SimjectureI18n.message("ui.judge")],
  ];
  const stages = element("div", "loop-stages");
  for (const [stage, label] of stageLabels) {
    const item = element("span", `loop-stage${loop.stage === stage ? " active" : ""}`, label);
    item.dataset.stage = stage;
    stages.append(item);
  }
  container.append(stages);

  const track = element("div", `loop-track ${loop.status || "active"}`);
  track.setAttribute("role", "progressbar");
  SimjectureI18n.attribute(track, "aria-label", () =>
    SimjectureI18n.t("ui.working-in", {
      p0: SimjectureI18n.label(loop.role),
      p1: SimjectureI18n.label(loop.stage),
    }),
  );
  if (loop.status === "active") track.setAttribute("aria-busy", "true");
  container.append(track);

  const engineDetail = currentEngineEvent ? engineEventSummary(currentEngineEvent) : null;
  const detail = element("div", "loop-detail");
  detail.append(
    element(
      "span",
      null,
      SimjectureI18n.live(
        () =>
          engineDetail ||
          SimjectureI18n.known("ui.searching-for-a-counterexample", loop.detail || "") ||
          SimjectureI18n.t("ui.research-loop-active"),
      ),
    ),
    element(
      "code",
      null,
      SimjectureI18n.live(() => loop.active_claim_id || SimjectureI18n.t("ui.no-active-claim")),
    ),
  );
  container.append(detail);
}

interface TraceSlots {
  before: HTMLDivElement;
  swarmSlot: HTMLDivElement;
  after: HTMLDivElement;
}

function ensureTraceSlots(panel: HTMLElement): TraceSlots {
  let before = panel.querySelector<HTMLDivElement>(":scope > .research-trace-before");
  let swarmSlot = panel.querySelector<HTMLDivElement>(":scope > .research-trace-swarm-slot");
  let after = panel.querySelector<HTMLDivElement>(":scope > .research-trace-after");
  if (!before || !swarmSlot || !after) {
    before = element("div", "research-trace-before");
    swarmSlot = element("div", "research-trace-swarm-slot");
    swarmSlot.hidden = true;
    after = element("div", "research-trace-after");
    panel.replaceChildren(before, swarmSlot, after);
  }
  return { before, swarmSlot, after };
}

// eslint-disable-next-line @typescript-eslint/no-explicit-any
type EngineAny = Record<string, any>;

export function renderResearchTrace(): void {
  const panel = getEl("research-trace");
  const usagePanel = getEl("token-breakdown");
  if (!panel || !usagePanel) return;
  const prevScrollTop = panel.scrollTop;
  const st = activeState();
  clear(usagePanel);
  if (!st.snapshot) {
    clear(panel);
    return;
  }
  const { before, swarmSlot, after } = ensureTraceSlots(panel);
  clear(before);
  clear(after);

  const snapshot = st.snapshot.snapshot || {};
  const engine = (st.snapshot.engine || {}) as EngineAny;
  const route = getEl("study-route");
  if (route) {
    const parts = [
      engine.model || (engine.name && engine.name !== "dsh" ? engine.name : null),
      engine.execution_backend,
    ].filter(Boolean);
    route.hidden = !parts.length;
    SimjectureI18n.content(route, parts.join(" \u00b7 "));
  }
  const usage =
    engine.name === "dsh"
      ? {
          prompt_tokens: engine.token_usage?.input_tokens,
          completion_tokens: engine.token_usage?.output_tokens,
          reasoning_tokens: engine.token_usage?.reasoning_tokens,
          cached_tokens: engine.token_usage?.cached_tokens,
        }
      : snapshot.token_usage || {};
  const usageRows: Array<[unknown, unknown]> = [
    [SimjectureI18n.message("ui.input"), compactNumber(usage.prompt_tokens)],
    [SimjectureI18n.message("ui.output"), compactNumber(usage.completion_tokens)],
    [
      SimjectureI18n.message("ui.reasoning"),
      SimjectureI18n.live(() =>
        engine.usage_details?.reasoning_usage_complete === false
          ? SimjectureI18n.t("ui.not-fully-reported-2")
          : compactNumber(usage.reasoning_tokens),
      ),
    ],
    [
      SimjectureI18n.message("ui.cached"),
      SimjectureI18n.live(() =>
        engine.usage_details?.cache_usage_complete === false
          ? SimjectureI18n.t("ui.not-fully-reported-2")
          : compactNumber(usage.cached_tokens),
      ),
    ],
  ];
  for (const [label, value] of usageRows) {
    const cell = element("div");
    cell.append(
      element("span", null, label),
      element("strong", null, engine.usage_available === false ? "\u2014" : value),
    );
    usagePanel.append(cell);
  }

  if (engine.provider_attention) {
    before.append(element("p", "warning-list", engine.provider_attention));
  }
  if (engine.recorded_error) {
    before.append(
      element(
        "p",
        "warning-list",
        SimjectureI18n.live(() =>
          SimjectureI18n.t("ui.supervisor-stopped-early-recorded-status-remained-at-the-stop", {
            p0: engine.recorded_error,
            p1: engine.recorded_status
              ? SimjectureI18n.label(
                  engine.recorded_status,
                  String(engine.recorded_status).replaceAll("_", " "),
                )
              : "",
            p2: formatDuration(engine.stopped_with_remaining_seconds),
          }),
        ),
      ),
    );
  }
  if (Object.keys(engine.diagnostic_errors || {}).length) {
    const diagnostics = element("section", "research-diagnostics");
    diagnostics.append(
      element("h3", null, SimjectureI18n.message("ui.harness-diagnostics")),
      element(
        "p",
        "field-help",
        SimjectureI18n.message(
          "ui.context-or-report-generation-is-degraded-scientific-receipts-and-rev",
        ),
      ),
    );
    for (const [component, detail] of Object.entries<EngineAny>(engine.diagnostic_errors)) {
      diagnostics.append(
        element(
          "p",
          "warning-list",
          SimjectureI18n.live(() =>
            SimjectureI18n.t("ui.occurrence", {
              p0: component,
              p1: detail.error,
              p2: detail.count,
              p3: SimjectureI18n.getLanguage() === "en" && detail.count !== 1 ? "s" : "",
            }),
          ),
        ),
      );
    }
    before.append(diagnostics);
  }

  if (engine.usage_details) {
    const details = engine.usage_details;
    before.append(
      element(
        "p",
        "field-help",
        SimjectureI18n.live(() =>
          SimjectureI18n.t("ui.tracked-requests-without-usage-yet-in-provider-retry-waits", {
            p0:
              details.request_count_complete === false
                ? SimjectureI18n.t("ui.per-request-counts-unavailable-from-native-cli")
                : SimjectureI18n.t("ui.tracked-requests", { p0: details.requests || 0 }),
            p1: details.requests_without_usage || 0,
            p2: formatDuration(engine.provider_wait_seconds || 0),
            p3: SimjectureI18n.known("ui.usage-cost-note", details.cost_note || ""),
          }),
        ),
      ),
    );
    if (details.unreported_native_threads || details.unidentified_calls) {
      before.append(
        element(
          "p",
          "warning-list",
          SimjectureI18n.live(() =>
            SimjectureI18n.t("ui.reported-totals-are-a-minimum-native-threads-and-unidentified-calls-", {
              p0: details.unreported_native_threads || 0,
              p1: details.unidentified_calls || 0,
            }),
          ),
        ),
      );
    }
    if (details.legacy_unmeasured_calls) {
      before.append(
        element(
          "p",
          "field-help",
          SimjectureI18n.live(() =>
            SimjectureI18n.t("ui.historical-calls-lacked-final-usage-receipts-before-coverage-trackin", {
              p0: details.legacy_unmeasured_calls,
            }),
          ),
        ),
      );
    }
    for (const [role, totals] of Object.entries<EngineAny>(details.by_role || {})) {
      before.append(
        element(
          "p",
          "field-help",
          SimjectureI18n.live(() =>
            SimjectureI18n.t("ui.input-cached-uncached-output-tokens", {
              p0: SimjectureI18n.label(role, role.replaceAll("_", " ")),
              p1: compactNumber(totals.input_tokens),
              p2:
                totals.cache_usage_complete === false
                  ? SimjectureI18n.t("status.unknown")
                  : compactNumber(totals.cached_input_tokens),
              p3:
                totals.uncached_input_tokens == null
                  ? SimjectureI18n.t("status.unknown")
                  : compactNumber(totals.uncached_input_tokens),
              p4: compactNumber(totals.output_tokens),
            }),
          ),
        ),
      );
    }
  }
  if (engine.worker_wait?.status === "waiting" && engine.status === "running") {
    const waiting = element("section", "research-waiting");
    waiting.append(
      element("h3", null, SimjectureI18n.message("ui.worker-awaiting-feedback")),
      element("p", null, engine.worker_wait.reason),
      SimjectureI18n.text(element("p", "field-help"), "monitor.workerWaitHelp"),
    );
    before.append(waiting);
  }
  if (engine.mode === "minimal" || engine.report_assessments?.length) {
    const reports = element("section", "report-assessments");
    reports.append(
      element("h3", null, SimjectureI18n.message("ui.independent-report-assessments")),
      SimjectureI18n.text(element("p", "field-help"), "monitor.reportReviewHelp"),
    );
    for (const request of (engine.report_assessments || []).slice(-5)) {
      const label = String(request.assessment?.decision || request.status || "pending");
      reports.append(
        element(
          "strong",
          null,
          SimjectureI18n.live(() =>
            SimjectureI18n.t("ui.report-frozen-version", {
              p0: SimjectureI18n.label(label, label.replaceAll("_", " ")),
            }),
          ),
        ),
      );
      if (request.assessment?.summary) reports.append(element("p", null, request.assessment.summary));
      for (const issue of request.assessment?.issues || []) {
        reports.append(element("p", "warning-list", issue));
      }
      if (request.error) reports.append(element("p", "warning-list", request.error));
      if (request.report) {
        const link = element("a", null, SimjectureI18n.message("ui.open-frozen-report"));
        link.href = artifactUrl(request.report);
        link.target = "_blank";
        link.rel = "noopener";
        reports.append(link);
      }
    }
    if (st.allowMutations && st.snapshot.controls?.can_assess_report) {
      const button = element("button", "button quiet", SimjectureI18n.message("ui.assess-current-report"));
      button.type = "button";
      const queuedOrRunning = (engine.report_assessments || []).some((r: EngineAny) =>
        ["queued", "running"].includes(String(r.status || "")),
      );
      button.disabled = st.assessReportInFlight || queuedOrRunning;
      button.addEventListener("click", async () => {
        if (st.assessReportInFlight) return;
        st.assessReportInFlight = true;
        button.disabled = true;
        try {
          await controlCampaignCb("assess-report");
        } finally {
          st.assessReportInFlight = false;
          button.disabled = false;
        }
      });
      reports.append(button);
    }
    before.append(reports);
  }

  if (engine.instrument_requirement?.prefixes?.length) {
    const rule = engine.instrument_requirement;
    before.append(
      element(
        "p",
        "field-help",
        SimjectureI18n.live(() =>
          SimjectureI18n.t("ui.instrument-family-any-of-scientific-qualification-is-reviewed-separa", {
            p0: rule.prefixes.join(SimjectureI18n.t("ui.or")),
            p1: rule.satisfied
              ? SimjectureI18n.t("ui.matched-by", {
                  p0: (rule.matching_capabilities || []).join(", "),
                })
              : SimjectureI18n.t("ui.no-matching-instrument-available"),
          }),
        ),
      ),
    );
  }
  if (engine.finalization?.reserve_seconds) {
    const finish = engine.finalization;
    const section = element("section", "research-director");
    section.append(
      element("h3", null, SimjectureI18n.message("ui.report-finalization")),
      element(
        "p",
        null,
        SimjectureI18n.live(() =>
          SimjectureI18n.t("ui.report", {
            p0: SimjectureI18n.label(finish.phase || "research"),
            p1: SimjectureI18n.label(
              finish.report_status || "not_started",
              String(finish.report_status || "not_started").replaceAll("_", " "),
            ),
          }),
        ),
      ),
    );
    if (finish.compute_deadline != null) {
      section.append(
        element(
          "p",
          "field-help",
          SimjectureI18n.live(() =>
            SimjectureI18n.t("ui.numerical-work-ends-by-is-reserved-for-writing-and-independent-repor", {
              p0: formatTimeLocalized(finish.compute_deadline),
              p1: formatDuration(finish.reserve_seconds),
            }),
          ),
        ),
      );
    }
    if (finish.assessment?.summary) section.append(element("p", null, finish.assessment.summary));
    for (const issue of finish.assessment?.issues || []) {
      section.append(element("p", "warning-list", issue));
    }
    if (finish.error) section.append(element("p", "warning-list", finish.error));
    if (finish.report) {
      const link = element("a", null, SimjectureI18n.message("ui.open-frozen-report"));
      link.href = artifactUrl(finish.report);
      link.target = "_blank";
      link.rel = "noopener";
      section.append(link);
    }
    before.append(section);
  }
  if (engine.director_policy?.enabled || engine.director_decisions?.length) {
    const director = element("section", "research-director");
    director.append(
      element("h3", null, SimjectureI18n.message("ui.research-director-strategy-control")),
      SimjectureI18n.text(element("p", "field-help"), "monitor.directorHelp"),
    );
    const directorRoute = engine.director_route || {};
    if (engine.background_review) {
      director.append(
        element("p", "field-help", SimjectureI18n.message("ui.reviewing-alongside-the-worker-separate-context")),
      );
    }
    if (directorRoute.model) {
      director.append(
        element(
          "p",
          "field-help",
          SimjectureI18n.live(() =>
            SimjectureI18n.t("ui.director-route", {
              p0: [directorRoute.backend, directorRoute.model, directorRoute.reasoning_effort]
                .filter(Boolean)
                .join(" \u00b7 "),
            }),
          ),
        ),
      );
    }
    if (engine.resource_limits?.max_experiment_bytes) {
      director.append(
        element(
          "p",
          "field-help",
          SimjectureI18n.live(() =>
            SimjectureI18n.t("ui.storage-allowance-per-experiment-and-file-shared-study-allowance", {
              p0: formatBytes(engine.resource_limits.max_experiment_bytes),
              p1: formatBytes(engine.resource_limits.max_total_bytes),
              p2: engine.resource_policy?.director_can_increase
                ? SimjectureI18n.t("ui.director-may-increase-allowances-with-a-recorded-reason")
                : SimjectureI18n.t("ui.storage-increases-require-operator-delegation"),
            }),
          ),
        ),
      );
    }
    const registration = engine.registration || {};
    if (registration.limits) {
      director.append(
        element(
          "p",
          "field-help",
          SimjectureI18n.live(() =>
            SimjectureI18n.t("ui.instrument-registration-per-probe-up-to-attempt-s-compute-cutoff-and", {
              p0: formatDuration(registration.limits.timeout_seconds),
              p1: registration.limits.max_attempts,
              p2: registration.policy?.director_can_tune
                ? SimjectureI18n.t("ui.director-may-tune-deadlines-and-retries")
                : SimjectureI18n.t("ui.tuning-requires-operator-delegation"),
            }),
          ),
        ),
      );
      for (const attempt of registration.recent_attempts || []) {
        director.append(
          element(
            "p",
            ["responded", "verified"].includes(attempt.status) ? "field-help" : "warning-list",
            SimjectureI18n.live(() =>
              SimjectureI18n.t("ui.on-probe", {
                p0: attempt.capability,
                p1: attempt.machine,
                p2: attempt.attempt,
                p3: attempt.max_attempts,
                p4: SimjectureI18n.label(attempt.status),
                p5: formatDuration(attempt.elapsed_seconds),
                p6: attempt.error ? ` \u00b7 ${attempt.error}` : "",
              }),
            ),
          ),
        );
      }
    }
    if (engine.director_policy?.enabled) {
      const policy = engine.director_policy;
      director.append(
        element(
          "p",
          "field-help",
          SimjectureI18n.live(() =>
            SimjectureI18n.t("ui.strategy-review-interval-healthy-experiments-with-unchanged-work-may", {
              p0: formatDuration(policy.interval_seconds || 300),
              p1: formatDuration(policy.unchanged_review_seconds || policy.interval_seconds || 300),
            }),
          ),
        ),
      );
      if (engine.director_next_review_at != null) {
        director.append(
          element(
            "p",
            "field-help",
            SimjectureI18n.live(() =>
              SimjectureI18n.t("ui.unchanged-strategy-next-model-review-by-new-evidence-or-an-operation", {
                p0: formatTimeLocalized(engine.director_next_review_at),
              }),
            ),
          ),
        );
      }
    }
    renderDirectorDecisions(director, engine.director_decisions || []);
    before.append(director);
  }

  renderStudySwarmInto(swarmSlot, engine.swarm as MonitorSwarmData | undefined);

  if (engine.solver_development?.policy) {
    const development = element("section", "solver-development");
    const policy = engine.solver_development.policy;
    development.append(
      element("h3", null, SimjectureI18n.message("ui.solver-development")),
      element(
        "p",
        "field-help",
        SimjectureI18n.live(() =>
          policy.allowed === true
            ? SimjectureI18n.t("ui.experimental-solver-development-allowed-private-forks-protected-refe")
            : policy.allowed === false
              ? SimjectureI18n.t("ui.experimental-solver-development-disabled-use-supplied-solver-impleme")
              : SimjectureI18n.t("ui.existing-study-source-permissions-follow-its-saved-operator-instruct"),
        ),
      ),
      SimjectureI18n.text(element("p", "field-help"), "monitor.methodApprovalHelp"),
    );
    for (const build of engine.solver_development.builds || []) {
      const card = element("article", "trace-event");
      const copy = element("div", "trace-copy");
      const change = build.development;
      copy.append(
        element("strong", null, build.name),
        element(
          "p",
          "field-help",
          SimjectureI18n.live(() =>
            change
              ? SimjectureI18n.t("ui.change-parent", {
                  p0: SimjectureI18n.label(
                    change.change_type,
                    String(change.change_type ?? "").replaceAll("_", " "),
                  ),
                  p1: change.parent_capability || SimjectureI18n.t("ui.new-instrument"),
                })
              : SimjectureI18n.t("ui.registered-instrument-development-provenance-not-declared"),
          ),
        ),
      );
      if (change) {
        copy.append(
          element("p", null, change.rationale),
          element(
            "p",
            "field-help",
            SimjectureI18n.live(() =>
              SimjectureI18n.t("ui.preserved-assumptions", { p0: change.preserved_assumptions }),
            ),
          ),
          element(
            "p",
            "field-help",
            SimjectureI18n.live(() =>
              SimjectureI18n.t("ui.validation-plan", { p0: change.validation_plan }),
            ),
          ),
        );
      }
      if (!build.method_reviews?.length) {
        copy.append(
          element("p", "field-help", SimjectureI18n.message("ui.qualification-pending-no-reviewed-method-for-this-build")),
        );
      }
      for (const review of build.method_reviews || []) {
        copy.append(
          element(
            "p",
            "field-help",
            SimjectureI18n.live(
              () =>
                `${review.scope === "instrument" ? SimjectureI18n.t("ui.instrument-readiness") : SimjectureI18n.t("ui.production-method")} \u00b7 ${review.decision === "continue" ? SimjectureI18n.t("ui.approved-within-reviewed-scope") : review.decision === "revise" ? SimjectureI18n.t("ui.revision-required") : SimjectureI18n.t("ui.review-pending")} \u00b7 ${review.source}`,
            ),
          ),
        );
      }
      if (build.registration_path) {
        const link = element("a", null, SimjectureI18n.message("ui.view-registered-build-provenance"));
        link.href = artifactUrl(build.registration_path);
        link.target = "_blank";
        link.rel = "noopener";
        copy.append(link);
      }
      card.append(makeEventMark("terminal"), copy);
      development.append(card);
    }
    after.append(development);
  }

  if (
    engine.receipt_progress?.length ||
    engine.execution_costs?.length ||
    engine.live_experiments?.length
  ) {
    const coverage = element("section", "scientific-progress");
    coverage.append(
      element("h3", null, SimjectureI18n.message("ui.scientific-coverage-cost")),
      SimjectureI18n.text(element("p", "field-help"), "monitor.telemetryHelp"),
    );
    for (const e of engine.live_experiments || []) {
      const t = e.telemetry;
      const copy = element("div", "trace-copy");
      const card = element("article", "trace-event");
      copy.append(
        element("strong", null, SimjectureI18n.live(() => `${e.id} \u00b7 ${SimjectureI18n.label(e.status)}`)),
      );
      if (t?.available) {
        copy.append(
          element(
            "p",
            null,
            SimjectureI18n.live(() =>
              SimjectureI18n.t("ui.target", {
                p0: t.quantity,
                p1: t.value,
                p2: t.unit,
                p3: t.target,
                p4: t.unit,
              }),
            ),
          ),
          element(
            "p",
            "field-help",
            SimjectureI18n.live(() =>
              SimjectureI18n.t("ui.elapsed-estimated-additional", {
                p0: formatDuration(t.elapsed_seconds),
                p1:
                  t.estimated_additional_seconds == null
                    ? SimjectureI18n.t("status.unknown")
                    : formatDuration(t.estimated_additional_seconds),
                p2: t.authority,
              }),
            ),
          ),
        );
      } else {
        copy.append(
          element(
            "p",
            "field-help",
            SimjectureI18n.live(() => t?.error || SimjectureI18n.t("ui.awaiting-operational-timing-telemetry")),
          ),
        );
      }
      if (e.cancel_requested) {
        copy.append(
          element(
            "p",
            "warning-list",
            SimjectureI18n.live(() =>
              SimjectureI18n.t("ui.stop-requested", {
                p0: e.stop_reason || SimjectureI18n.t("ui.operator-control"),
              }),
            ),
          ),
        );
      }
      card.append(makeEventMark("clock"), copy);
      coverage.append(card);
    }
    for (const row of engine.receipt_progress || []) {
      const card = element("article", "trace-event");
      const copy = element("div", "trace-copy");
      copy.append(
        element(
          "strong",
          null,
          SimjectureI18n.live(() =>
            SimjectureI18n.t("ui.target", {
              p0: row.quantity,
              p1: row.value,
              p2: row.unit,
              p3: row.target,
              p4: row.unit,
            }),
          ),
        ),
      );
      if (row.measured_wall_seconds != null) {
        copy.append(
          element(
            "p",
            "field-help",
            SimjectureI18n.live(() =>
              SimjectureI18n.t("ui.measured-execution", {
                p0: formatDuration(row.measured_wall_seconds),
                p1: row.machine || SimjectureI18n.t("status.local"),
              }),
            ),
          ),
        );
      }
      const cost = (engine.execution_costs || []).find((c: EngineAny) => c.id === row.experiment);
      if (cost?.end_to_end_seconds != null) {
        copy.append(
          element(
            "p",
            "field-help",
            SimjectureI18n.live(() =>
              SimjectureI18n.t(
                "ui.submission-to-result-includes-admission-transfer-and-result-collecti",
                { p0: formatDuration(cost.end_to_end_seconds) },
              ),
            ),
          ),
        );
      }
      if (row.integrity !== "verified") {
        copy.append(
          element(
            "p",
            "warning-list",
            SimjectureI18n.live(() =>
              SimjectureI18n.t("ui.recorded-value-integrity-failed", {
                p0: row.integrity_error || SimjectureI18n.t("ui.inspect-the-receipt"),
              }),
            ),
          ),
        );
      } else {
        const parts: unknown[] = [
          row.series,
          row.target_reached
            ? SimjectureI18n.live(() => SimjectureI18n.t("ui.metric-target-reached"))
            : SimjectureI18n.live(() => SimjectureI18n.t("ui.metric-target-outstanding")),
        ];
        if (row.estimated_additional_seconds != null) {
          parts.push(
            SimjectureI18n.live(() =>
              SimjectureI18n.t("ui.estimated-additional-time", {
                p0: formatDuration(row.estimated_additional_seconds),
              }),
            ),
          );
          if (row.exceeds_remaining_budget) {
            parts.push(
              SimjectureI18n.live(() => SimjectureI18n.t("ui.exceeds-remaining-wall-budget")),
            );
          }
        }
        copy.append(
          element(
            "p",
            row.exceeds_remaining_budget ? "warning-list" : "field-help",
            SimjectureI18n.live(() => parts.filter(Boolean).join(" \u00b7 ")),
          ),
        );
      }
      const link = element("a", null, SimjectureI18n.message("ui.view-recorded-metric"));
      link.href = artifactUrl(`experiments/${row.experiment}/workspace/${row.output}`);
      link.target = "_blank";
      link.rel = "noopener";
      copy.append(link);
      card.append(makeEventMark(row.target_reached ? "check" : "clock"), copy);
      coverage.append(card);
    }
    const registered = new Set((engine.receipt_progress || []).map((row: EngineAny) => row.experiment));
    for (const row of engine.execution_costs || []) {
      if (registered.has(row.id)) continue;
      const card = element("article", "trace-event");
      const copy = element("div", "trace-copy");
      copy.append(
        element("strong", null, [row.source, ...(row.args || [])].filter(Boolean).join(" ")),
        element(
          "p",
          "field-help",
          SimjectureI18n.live(() =>
            SimjectureI18n.t("ui.measured-execution-2", {
              p0: formatDuration(row.wall_seconds),
              p1: row.machine,
              p2: SimjectureI18n.label(row.status),
              p3: SimjectureI18n.label(row.stage || "recorded"),
            }),
          ),
        ),
      );
      if (row.end_to_end_seconds != null) {
        copy.append(
          element(
            "p",
            "field-help",
            SimjectureI18n.live(() =>
              SimjectureI18n.t(
                "ui.submission-to-result-includes-admission-transfer-and-result-collecti",
                { p0: formatDuration(row.end_to_end_seconds) },
              ),
            ),
          ),
        );
      }
      const link = element("a", null, SimjectureI18n.message("ui.view-execution-receipt"));
      link.href = artifactUrl(`experiments/${row.id}.json`);
      link.target = "_blank";
      link.rel = "noopener";
      copy.append(link);
      card.append(makeEventMark("clock"), copy);
      coverage.append(card);
    }
    coverage.append(SimjectureI18n.text(element("p", "field-help"), "monitor.coverageHelp"));
    after.append(coverage);
  }

  if (snapshot.warnings?.length) {
    const warnings = element("ul", "warning-list");
    snapshot.warnings.forEach((warning) =>
      warnings.append(
        element(
          "li",
          null,
          SimjectureI18n.live(() => SimjectureI18n.known("ui.no-completed-turn-usage", warning)),
        ),
      ),
    );
    after.append(warnings);
  }
  const engineEvents: MonitorEngineEvent[] =
    engine.name === "dsh" ? [...(engine.activity || [])].reverse().slice(0, 30) : [];
  for (const event of engineEvents) {
    const row = element("article", "trace-event");
    const mark = element("span", "event-mark");
    mark.append(eventMarkIcon(event.kind));
    const copy = element("div", "trace-copy");
    copy.append(element("p", null, SimjectureI18n.live(() => engineEventSummary(event))));
    const metadata = () =>
      [
        event.turn ? SimjectureI18n.t("ui.event-turn", { p0: event.turn }) : null,
        event.step ? SimjectureI18n.t("ui.event-step", { p0: event.step }) : null,
        event.tool,
        event.provider && event.model ? `${event.provider}/${event.model}` : event.model,
        SimjectureI18n.label(event.status),
      ]
        .filter(Boolean)
        .join(" \u00b7 ");
    copy.append(element("small", null, SimjectureI18n.live(metadata)));
    row.append(mark, copy);
    after.append(row);
  }
  const events = [...(snapshot.recent_events || [])].reverse();
  if (!events.length) {
    if (!engineEvents.length) {
      after.append(SimjectureI18n.text(paragraph("panel-placeholder", ""), "monitor.noActions"));
    }
    panel.scrollTop = prevScrollTop;
    return;
  }
  events.forEach((event, index) => {
    const row = element("article", "trace-event");
    const mark = element("span", "event-mark");
    mark.append(eventMarkIcon(event.kind));
    const copy = element("div", "trace-copy");
    copy.append(markdownBlock(event.summary || ""));
    const metadata = () =>
      [
        event.iteration ? SimjectureI18n.t("ui.iteration-2", { p0: event.iteration }) : null,
        event.action_name || event.kind,
        event.research_role
          ? SimjectureI18n.t("ui.event-role", { p0: SimjectureI18n.label(event.research_role) })
          : null,
        event.model,
        event.route,
        event.outcome && event.kind !== "assistant"
          ? SimjectureI18n.label(event.outcome, String(event.outcome).replaceAll("_", " "))
          : null,
      ]
        .filter(Boolean)
        .join(" \u00b7 ");
    copy.append(element("small", null, SimjectureI18n.live(metadata)));
    if (event.research_note) {
      const reviewKey = `${st.selectedCampaign || "campaign"}:review:${event.iteration ?? "x"}:${event.action_name || event.kind || "e"}:${index}`;
      const details = element("details", "review-detail");
      details.dataset.detailKey = reviewKey;
      details.append(
        element("summary", null, SimjectureI18n.message("ui.review-rationale")),
        markdownBlock(event.research_note, "research-note"),
      );
      const defaultOpen = event.outcome === "needs_revision" || event.outcome === "failed";
      const closedKey = `${reviewKey}:closed`;
      details.open = st.expandedDetails.has(reviewKey)
        ? true
        : st.expandedDetails.has(closedKey)
          ? false
          : defaultOpen;
      details.addEventListener("toggle", () => {
        if (details.open) {
          st.expandedDetails.add(reviewKey);
          st.expandedDetails.delete(closedKey);
        } else {
          st.expandedDetails.delete(reviewKey);
          if (defaultOpen) st.expandedDetails.add(closedKey);
        }
      });
      copy.append(details);
    }
    row.append(mark, copy);
    after.append(row);
  });
  panel.scrollTop = prevScrollTop;
}

function renderDirectorDecisions(director: HTMLElement, decisions: EngineAny[]): void {
  if (!decisions.length) {
    director.append(
      element("p", "field-help", SimjectureI18n.message("ui.enabled-awaiting-the-first-strategy-review")),
    );
    return;
  }
  for (const d of decisions) {
    const card = element("article", "trace-event");
    const copy = element("div", "trace-copy");
    copy.append(
      element(
        "strong",
        null,
        SimjectureI18n.live(() =>
          SimjectureI18n.t("ui.budget-science", {
            p0:
              d.decision === "replan"
                ? SimjectureI18n.t("ui.stop-replan")
                : SimjectureI18n.t("ui.continue-strategy"),
            p1: SimjectureI18n.label(
              d.budget_feasibility,
              String(d.budget_feasibility ?? "").replaceAll("_", " "),
            ),
            p2: SimjectureI18n.label(
              d.scientific_feasibility,
              String(d.scientific_feasibility ?? "").replaceAll("_", " "),
            ),
          }),
        ),
      ),
      element("p", null, d.rationale),
      element("p", null, SimjectureI18n.live(() => SimjectureI18n.t("ui.next-action", { p0: d.next_action }))),
    );
    if (d.wake_worker) {
      copy.append(
        element("p", "field-help", SimjectureI18n.message("ui.worker-wake-up-requested-prepare-or-analyze-work-while-experiments-c")),
      );
    }
    if (d.worker_wait_action?.status === "parked") {
      copy.append(
        element("p", "field-help", SimjectureI18n.message("ui.worker-parked-until-feedback-campaign-clock-and-experiments-continue")),
      );
    }
    if (d.worker_wait_action?.status === "rejected") {
      copy.append(
        element("p", "warning-list", SimjectureI18n.live(() => SimjectureI18n.t("ui.worker-wait-rejected", { p0: d.worker_wait_action.error }))),
      );
    }
    if (d.report_assessment_action?.request) {
      copy.append(
        element("p", "field-help", SimjectureI18n.live(() => SimjectureI18n.t("ui.independent-report-assessment-requested", { p0: d.report_assessment_action.request.id }))),
      );
    }
    if (d.report_assessment_action?.status === "rejected") {
      copy.append(
        element("p", "warning-list", SimjectureI18n.live(() => SimjectureI18n.t("ui.report-assessment-rejected", { p0: d.report_assessment_action.error }))),
      );
    }
    if (d.storage_action?.status === "granted") {
      const grant = d.storage_action.adjustment;
      copy.append(
        element(
          "p",
          "field-help",
          SimjectureI18n.live(() =>
            SimjectureI18n.t("ui.storage-increase-granted-per-experiment-and-file-shared-study-allowa", {
              p0: formatBytes(grant.before.max_experiment_bytes),
              p1: formatBytes(grant.after.max_experiment_bytes),
              p2: formatBytes(grant.before.max_total_bytes),
              p3: formatBytes(grant.after.max_total_bytes),
            }),
          ),
        ),
        element("p", "field-help", grant.request.reason),
      );
    } else if (d.storage_action?.status === "rejected") {
      copy.append(
        element("p", "warning-list", SimjectureI18n.live(() => SimjectureI18n.t("ui.storage-increase-rejected", { p0: d.storage_action.error }))),
      );
    }
    if (d.registration_action?.status === "granted") {
      const grant = d.registration_action.adjustment;
      copy.append(
        element(
          "p",
          "field-help",
          SimjectureI18n.live(() =>
            SimjectureI18n.t("ui.registration-tuning-granted-per-probe-attempt-s-worker-resumed-compu", {
              p0: formatDuration(grant.before.timeout_seconds),
              p1: formatDuration(grant.after.timeout_seconds),
              p2: grant.before.max_attempts,
              p3: grant.after.max_attempts,
            }),
          ),
        ),
        element("p", "field-help", grant.request.reason),
      );
    } else if (d.registration_action?.status === "rejected") {
      copy.append(
        element("p", "warning-list", SimjectureI18n.live(() => SimjectureI18n.t("ui.registration-tuning-rejected", { p0: d.registration_action.error }))),
      );
    }
    for (const act of d.control_actions || []) {
      copy.append(
        element(
          "p",
          "field-help",
          SimjectureI18n.live(() =>
            SimjectureI18n.t("ui.stop-requested-partial-data-retained-when-available", {
              p0: act.experiment,
              p1: SimjectureI18n.label(act.status),
              p2: act.cancellation_confirmed
                ? SimjectureI18n.t("ui.stop-confirmed")
                : SimjectureI18n.t("ui.awaiting-confirmation"),
              p3: act.error ? SimjectureI18n.t("ui.recorded-control-error", { p0: act.error }) : "",
            }),
          ),
        ),
      );
    }
    for (const act of d.swarm_control_actions || []) {
      copy.append(
        element(
          "p",
          act.error ? "warning-list" : "field-help",
          SimjectureI18n.live(() => {
            const target = act.worker_id || act.swarm_id || SimjectureI18n.t("workspace.swarm.tab");
            return (
              SimjectureI18n.t("monitor.directorSwarmAction", {
                target,
                status: SimjectureI18n.label(
                  act.status || "stopped",
                  String(act.status || "stopped").replaceAll("_", " "),
                ),
              }) + (act.error ? ` \u00b7 ${act.error}` : "")
            );
          }),
        ),
      );
    }
    copy.append(
      element(
        "p",
        "field-help",
        SimjectureI18n.live(() =>
          d.acknowledgement
            ? SimjectureI18n.t("ui.worker-2", {
                p0: SimjectureI18n.label(
                  d.acknowledgement.response,
                  String(d.acknowledgement.response ?? "").replaceAll("_", " "),
                ),
                p1: d.acknowledgement.reason,
              })
            : d.decision === "replan"
              ? SimjectureI18n.t("ui.awaiting-worker-plan-or-challenge")
              : SimjectureI18n.t("ui.no-replan-acknowledgement-required"),
        ),
      ),
    );
    card.append(makeEventMark(d.decision === "replan" ? "refresh" : "check"), copy);
    director.append(card);
  }
}

export function engineEventSummary(event: MonitorEngineEvent): string {
  if (event.kind === "job") {
    const stage = String(event.tool || "").includes("run_evidence_capability")
      ? SimjectureI18n.t("ui.evidence-capability")
      : String(event.tool || "").includes("run_workbench_capability")
        ? SimjectureI18n.t("ui.workbench-capability")
        : String(event.tool || "").includes("run_python")
          ? SimjectureI18n.t("ui.python-calculation")
          : SimjectureI18n.t("ui.scientific");
    const elapsed =
      event.wait_elapsed_seconds == null
        ? ""
        : SimjectureI18n.t("ui.for", { p0: formatDuration(event.wait_elapsed_seconds) });
    return SimjectureI18n.t("ui.job", {
      p0: stage,
      p1: SimjectureI18n.label(event.status),
      p2: elapsed,
    });
  }
  if (event.kind === "tool") {
    const tool = event.tool || event.call_id || SimjectureI18n.t("ui.typed-simjecture-tool");
    const key = event.status === "running" ? "monitor.toolEventCalling" : "monitor.toolEventDone";
    return SimjectureI18n.t(key, { tool, status: SimjectureI18n.label(event.status) });
  }
  if (event.kind === "retry") {
    const delay =
      event.delay_ms == null
        ? ""
        : SimjectureI18n.t("ui.after", { p0: formatDuration(event.delay_ms / 1000) });
    return SimjectureI18n.t("ui.model-request-retry", {
      p0: event.retry || "",
      p1: SimjectureI18n.label(event.status),
      p2: delay,
    }).replace(/\s+/g, " ");
  }
  if (event.kind === "compaction") {
    const size =
      event.shadowed_tokens == null
        ? ""
        : SimjectureI18n.t("ui.p0-tokens-condensed", { p0: formatInteger(event.shadowed_tokens) });
    const error = event.error ? `: ${event.error}` : "";
    return SimjectureI18n.t("ui.dsh-conversation-compaction", {
      p0: SimjectureI18n.label(event.status),
      p1: size,
      p2: error,
    });
  }
  if (event.kind === "route") {
    return SimjectureI18n.t("ui.model-route-selected", {
      p0: event.provider || "",
      p1: event.model || "",
    });
  }
  if (event.kind === "session") {
    return SimjectureI18n.t("ui.durable-dsh-session", { p0: SimjectureI18n.label(event.status) });
  }
  if (event.kind === "agent") {
    return SimjectureI18n.t("ui.autonomous-researcher-is", { p0: SimjectureI18n.label(event.status) });
  }
  if (event.kind === "model") {
    return SimjectureI18n.t("ui.model-2", { p0: SimjectureI18n.label(event.status) });
  }
  if (event.kind === "turn") {
    return SimjectureI18n.t("ui.dsh-turn", { p0: SimjectureI18n.label(event.status) });
  }
  return SimjectureI18n.t("monitor.genericEventSummary", {
    kind: SimjectureI18n.label(event.kind || "engine", capitalize(event.kind || "engine")),
    status: SimjectureI18n.label(event.status || "updated"),
  });
}
