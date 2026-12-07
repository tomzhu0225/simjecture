import { icon } from "../shared/icons.ts";
import {
  compareToolCategories,
  groupToolsByCategory,
  syncCategoryDividers,
} from "./tools-categories.ts";
import {
  $,
  action,
  api,
  el,
  h,
  isHosted,
  isSafeHttpUrl,
  toast,
  workspaceHooks,
  ws,
  type ToolRecord,
} from "./state.ts";
import {
  TOOL_ICON_NAMES,
  ago,
  assistInstallation,
  catalogTools,
  prepareToolStudy,
  runToolAction,
  startToolOperation,
  stopToolOperation,
  syncToolClock,
  toolActionLabel,
  toolCategory,
  toolConsole,
  toolDescription,
  toolFailure,
  toolFailureView,
  toolNeedsDiagnosis,
  toolPresentation,
  toolRunView,
  toolRunning,
  toolSection,
  toolStages,
  toolStopped,
  updateToolConsole,
  updateToolRun,
} from "./tools-core.ts";

let suppressCloseToast = false;

export function closeToolDetails({ silent = false }: { silent?: boolean } = {}): void {
  const dialog = $<HTMLDialogElement>("tool-details-dialog");
  if (!dialog) return;
  if (silent) suppressCloseToast = true;
  if (dialog.open) {
    dialog.close();
  } else {
    ws().selectedTool = null;
    ws().toolDetailsRevision = "";
    suppressCloseToast = false;
  }
}

export function openToolDetails(tool: ToolRecord, section: string | null = null): void {
  const currentState = ws();
  currentState.selectedTool = tool.id;
  currentState.toolDetailsRevision = "";
  const body = $("tool-details-body");
  if (body) {
    body.replaceChildren();
    body.scrollTop = 0;
  }
  renderToolDetails(tool, section);
  const dialog = $<HTMLDialogElement>("tool-details-dialog");
  if (dialog && !dialog.open) dialog.showModal();
}

export function toolSetupExplainer(tool: ToolRecord): HTMLDivElement {
  const box = el("div", undefined, "tool-explainer");
  if (tool.kind === "attention") {
    box.append(
      el("strong", SimjectureI18n.message("ui.optional-attention-tool")),
      el(
        "p",
        SimjectureI18n.message(
          "ui.connect-a-separately-managed-model-service-and-enable-it-for-a-study",
        ),
      ),
    );
  } else if (["agent", "source"].includes(tool.action || "")) {
    box.append(
      el("strong", SimjectureI18n.message("ui.guided-setup")),
      el(
        "p",
        SimjectureI18n.live(() =>
          tool.id === "flash"
            ? SimjectureI18n.t(
                "ui.flash-is-licensed-software-so-you-supply-the-source-install-with-age",
              )
            : SimjectureI18n.t(
                "ui.this-tool-needs-choices-that-only-you-can-make-install-with-agent-op",
              ),
        ),
      ),
    );
  } else if (tool.action === "custom") {
    box.append(
      el("strong", SimjectureI18n.message("ui.connected-tool")),
      el(
        "p",
        SimjectureI18n.message(
          "ui.check-readiness-runs-the-probe-defined-by-its-capability-descriptor",
        ),
      ),
    );
  } else {
    box.append(
      el("strong", SimjectureI18n.message("ui.one-click-install")),
      el(
        "p",
        SimjectureI18n.message(
          "ui.simjecture-runs-the-pinned-installer-in-its-own-runtime-folder-then-",
        ),
      ),
    );
  }
  return box;
}

export function renderToolDetails(tool: ToolRecord, section: string | null = null): void {
  const currentState = ws();
  const hostedMode = isHosted();
  const body = $("tool-details-body");
  if (!body) return;
  const presentation = toolPresentation(tool);
  const operation = tool.operation || {};
  const structure = JSON.stringify([
    tool.id,
    presentation,
    tool.installed,
    tool.registered,
    tool.action,
    tool.path,
    tool.variants,
    tool.report,
    tool.description,
    operation.stopping,
    operation.finished_at,
    operation.attempts,
    operation.log_path,
    toolStages(tool),
    currentState.readonly,
    currentState.hosting?.permissions?.general_execution,
    currentState.hosting?.quota?.interactive?.remaining,
  ]);
  if (structure === currentState.toolDetailsRevision && !section) {
    const run = body.querySelector<HTMLElement>("[data-tool-run]");
    if (run) updateToolRun(run, tool);
    const output = body.querySelector<HTMLElement>("[data-tool-console]");
    if (output) updateToolConsole(output, tool);
    return;
  }
  const scroll = body.scrollTop;
  const opened = new Set(
    Array.from(body.querySelectorAll<HTMLElement>("details[open][data-key]")).map(
      (d) => d.dataset.key,
    ),
  );
  const previousLog = body.querySelector<HTMLElement>(".tool-console-log");
  const following =
    !previousLog || previousLog.scrollHeight - previousLog.scrollTop - previousLog.clientHeight < 24;
  const logScroll = previousLog?.scrollTop || 0;

  const titleEl = $("tool-detail-title");
  const categoryEl = $("tool-detail-category");
  const stateEl = $("tool-detail-state");
  if (titleEl) SimjectureI18n.content(titleEl, presentation.name);
  if (categoryEl) SimjectureI18n.content(categoryEl, presentation.category);
  if (stateEl) {
    SimjectureI18n.content(
      stateEl,
      SimjectureI18n.live(() => SimjectureI18n.label(presentation.status)),
    );
    stateEl.className = `tool-status ${presentation.kind}`;
  }
  body.replaceChildren();
  const running = toolRunning(tool);
  if (running) body.append(toolRunView(tool, true));
  else if (toolNeedsDiagnosis(tool) && !hostedMode) body.append(toolFailureView(tool));
  else if (tool.installed && tool.registered === false) {
    body.append(
      el(
        "div",
        SimjectureI18n.message(
          "ui.local-builds-are-present-connect-a-capability-directory-to-use-one-i",
        ),
        "tool-detail-note",
      ),
    );
  } else if (tool.installed && tool.readiness === "passed" && !tool.included && !hostedMode) {
    const ready = el("div", undefined, "tool-callout ready");
    ready.append(
      el("strong", SimjectureI18n.message("ui.ready-to-use")),
      el(
        "p",
        SimjectureI18n.live(() =>
          SimjectureI18n.t(
            "ui.readiness-check-passed-each-investigation-still-validates-its-own-sc",
            { p0: operation.finished_at ? ` ${ago(operation.finished_at)}` : "" },
          ),
        ),
      ),
    );
    body.append(ready);
  } else if (toolStopped(tool)) {
    body.append(
      el(
        "div",
        SimjectureI18n.message(
          "ui.the-last-setup-was-stopped-before-it-finished-its-output-is-kept-bel",
        ),
        "tool-detail-note",
      ),
    );
  }
  body.append(
    el("h3", SimjectureI18n.message("ui.about-this-tool"), "tool-about-heading"),
    el("p", toolDescription(tool)),
  );
  if (isSafeHttpUrl(tool.author_url)) {
    const credit = el(
      "a",
      SimjectureI18n.live(() => SimjectureI18n.t("ui.contributed-by", { p0: tool.author || "" })),
    );
    credit.href = tool.author_url;
    credit.target = "_blank";
    credit.rel = "noopener noreferrer";
    body.append(credit);
  }
  if (!tool.installed && !running && !hostedMode && !tool.included && !toolNeedsDiagnosis(tool)) {
    body.append(toolSetupExplainer(tool));
  }

  if (tool.path && !hostedMode) {
    const loc = el("details");
    loc.dataset.key = `location-${tool.id}`;
    loc.open = opened.has(loc.dataset.key);
    loc.append(el("summary", SimjectureI18n.message("ui.connected-capability-directory")), el("code", tool.path));
    body.append(loc);
  }
  if (tool.variants?.length) {
    const variants = el("details", undefined, "installed-variants");
    variants.dataset.key = `variants-${tool.id}`;
    variants.open = section === "variants" || opened.has(variants.dataset.key);
    variants.append(
      el(
        "summary",
        SimjectureI18n.live(() => {
          const count = tool.variants?.length || 0;
          const prefix = hostedMode ? "tools.starterPresets" : "tools.installedApps";
          return SimjectureI18n.t(`${prefix}.${count === 1 ? "one" : "other"}`, { count });
        }),
      ),
    );
    for (const variant of tool.variants) {
      const item = el("div");
      item.append(
        el(
          "strong",
          SimjectureI18n.live(() => variant.label || variant.name || SimjectureI18n.t("ui.local-build")),
        ),
        el("p", variant.description || ""),
      );
      if (!hostedMode) item.append(el("code", variant.runtime || variant.path || ""));
      variants.append(item);
    }
    body.append(variants);
  }
  if (!hostedMode && tool.installed && tool.registered === false && toolFailure(tool)) {
    const diagnostics = el("details");
    diagnostics.dataset.key = `diagnostics-${tool.id}`;
    diagnostics.open = opened.has(diagnostics.dataset.key);
    diagnostics.append(
      el("summary", SimjectureI18n.message("ui.managed-profile-setup-diagnostics")),
      el("pre", toolFailure(tool), "tool-failure"),
    );
    body.append(diagnostics);
  }
  if (!tool.included && (tool.log || Object.keys(tool.report || {}).length || running)) {
    const output = toolConsole(tool, opened);
    body.append(output);
    const log = output.querySelector<HTMLElement>("pre");
    if (log) log.scrollTop = following ? log.scrollHeight : logScroll;
  }

  const statusEl = $("tool-detail-status");
  if (statusEl) {
    SimjectureI18n.bindText(statusEl, () => {
      if (hostedMode) return SimjectureI18n.t("ui.this-collection-is-managed-by-your-administrator");
      if (currentState.readonly) return SimjectureI18n.t("ui.read-only-workspace-tool-setup-is-disabled");
      if (tool.included) return SimjectureI18n.t("ui.included-with-simjecture-no-installation-needed");
      if (tool.kind === "attention") {
        return SimjectureI18n.t(
          "ui.optional-per-study-shadow-by-default-model-service-managed-separatel",
        );
      }
      if (running) {
        return SimjectureI18n.t(
          "ui.you-can-close-this-window-setup-continues-and-its-progress-stays-on-",
        );
      }
      if (toolNeedsDiagnosis(tool)) {
        return SimjectureI18n.t(
          "ui.your-agent-receives-the-saved-error-and-output-you-choose-the-agent-",
        );
      }
      return SimjectureI18n.t(
        tool.installed
          ? "ui.installation-is-separate-from-scientific-validation"
          : "ui.optional-research-tool-install-when-you-need-it",
      );
    });
  }
  const actionButton = $<HTMLButtonElement>("tool-detail-action");
  if (actionButton) {
    SimjectureI18n.bindText(actionButton, () => toolActionLabel(tool));
    actionButton.disabled = running || currentState.readonly || hostedMode;
    actionButton.hidden = hostedMode || Boolean(tool.included);
    actionButton.className =
      toolNeedsDiagnosis(tool) || (!tool.installed && !running) ? "primary" : "secondary";
    actionButton.onclick = () => void runToolAction(tool, actionButton);
  }
  renderToolOptions(tool);
  body.scrollTop = section ? 0 : scroll;
  currentState.toolDetailsRevision = structure;
}

export function researchToolCard(tool: ToolRecord): HTMLElement {
  const currentState = ws();
  const hostedMode = isHosted();
  const p = toolPresentation(tool);
  const card = el("article", undefined, "research-tool-card");
  card.dataset.tool = tool.id;
  card.dataset.state = p.kind;
  const top = el("div", undefined, "research-tool-top");
  const name = el("div", undefined, "research-tool-name");
  name.append(el("h3", p.name), el("small", p.category));
  const iconEl = el("span", undefined, "research-tool-icon");
  const iconName = TOOL_ICON_NAMES[tool.id];
  if (iconName) iconEl.append(icon(iconName, { size: 16 }));
  else SimjectureI18n.content(iconEl, p.glyph);
  top.append(iconEl, name, el("span", p.status, `tool-status ${p.kind}`));
  const copy = toolDescription(tool);
  const description = el("p", copy, "research-tool-description");
  SimjectureI18n.attribute(description, "title", () => copy);
  card.append(top, description);
  if (toolRunning(tool)) card.append(toolRunView(tool));
  else card.append(el("div", p.note, `research-tool-note${p.kind === "attention" ? " attention" : ""}`));

  if (tool.kind === "plugin" && !hostedMode) {
    const toggleBtn = el(
      "button",
      SimjectureI18n.message(
        tool.enabled ? "workspace.writing.pluginDisable" : "workspace.writing.pluginEnable",
      ),
      `${tool.enabled ? "secondary" : "primary"} plugin-toggle-btn`,
    );
    toggleBtn.type = "button";
    toggleBtn.disabled = currentState.readonly;
    toggleBtn.dataset.pluginToggle = tool.plugin_id || tool.id;
    toggleBtn.onclick = (event) => {
      event.stopPropagation();
      void runToolAction(tool, toggleBtn);
    };
    card.append(toggleBtn);
  }
  card.dataset.category = toolCategory(tool);
  const details = el(
    "button",
    SimjectureI18n.live(() =>
      toolRunning(tool)
        ? SimjectureI18n.t("ui.view-progress")
        : toolNeedsDiagnosis(tool) && !hostedMode
          ? SimjectureI18n.t("ui.diagnose-setup")
          : SimjectureI18n.t("ui.explore-tool"),
    ),
    "tool-card-open",
  );
  details.type = "button";
  SimjectureI18n.attribute(details, "aria-label", () =>
    SimjectureI18n.t("ui.view-details", { p0: p.name as string }),
  );
  details.setAttribute("aria-haspopup", "dialog");
  details.onclick = () => openToolDetails(ws().tools.find((t) => t.id === tool.id) || tool);
  card.append(details);
  return card;
}

export function renderToolOptions(tool: ToolRecord): void {
  const currentState = ws();
  const hostedMode = isHosted();
  const actions = $("tool-detail-options");
  if (!actions) return;
  const revision = JSON.stringify([
    tool.id,
    tool.installed,
    tool.action,
    tool.state,
    tool.readiness,
    tool.report,
    tool.operation?.stopping,
    tool.variants,
    tool.benchmark,
    tool.general_execution,
    currentState.readonly,
    currentState.hosting?.permissions?.general_execution,
    currentState.hosting?.quota?.interactive?.remaining,
  ]);
  if (actions.dataset.revision === revision) return;
  const previousChoice = actions.querySelector<HTMLSelectElement>("select")?.value;
  const previousTool = actions.dataset.selectedTool;
  actions.replaceChildren();
  actions.dataset.revision = revision;
  actions.dataset.selectedTool = tool.id;
  if (tool.included || tool.kind === "attention" || tool.kind === "plugin") return;
  if (!hostedMode && toolRunning(tool)) {
    const stop = el(
      "button",
      SimjectureI18n.live(() =>
        tool.operation?.stopping ? SimjectureI18n.t("ui.stopping") : SimjectureI18n.t("ui.stop-setup"),
      ),
      "quiet danger-text",
    );
    stop.type = "button";
    stop.disabled = currentState.readonly || Boolean(tool.operation?.stopping);
    stop.onclick = () => void stopToolOperation(tool, stop);
    actions.append(stop);
  }
  if (!hostedMode && toolNeedsDiagnosis(tool)) {
    const retry = el(
      "button",
      SimjectureI18n.live(() =>
        tool.installed || tool.action === "custom"
          ? SimjectureI18n.t("ui.retry-readiness-check")
          : SimjectureI18n.t("ui.retry-installation"),
      ),
      "quiet",
    );
    retry.type = "button";
    retry.disabled = currentState.readonly;
    retry.onclick = () =>
      action(retry, async () => {
        if (["agent", "source"].includes(tool.action || "") && !tool.installed) {
          closeToolDetails({ silent: true });
          return assistInstallation(tool, true);
        }
        await startToolOperation(tool, tool.installed || tool.action === "custom" ? "check" : "install");
      });
    actions.append(retry);
  }
  const general = tool.general_execution ?? currentState.hosting?.permissions?.general_execution;
  if (hostedMode && (general || tool.variants?.some((v) => v.tool_id))) {
    const choice = el("select");
    SimjectureI18n.attribute(choice, "aria-label", () =>
      SimjectureI18n.t("ui.study-setup", { p0: tool.name }),
    );
    if (general) {
      choice.add(
        SimjectureI18n.bindText(new Option("", "custom-study"), () =>
          SimjectureI18n.t("ui.custom-study-prepare-with-agent"),
        ) as HTMLOptionElement,
      );
    }
    const presets = el("optgroup");
    SimjectureI18n.attribute(presets, "label", () => SimjectureI18n.t("ui.starter-presets"));
    for (const variant of (tool.variants || []).filter((v) => v.tool_id)) {
      presets.append(new Option(variant.label || "", variant.tool_id || ""));
    }
    if (presets.children.length) choice.append(presets);
    if (previousTool === tool.id && previousChoice && Array.from(choice.options).some((o) => o.value === previousChoice)) {
      choice.value = previousChoice;
    }
    choice.disabled = currentState.readonly;
    const demo = el(
      "button",
      SimjectureI18n.live(() =>
        general ? SimjectureI18n.t("ui.prepare-in-chat") : SimjectureI18n.t("ui.run-preset"),
      ),
      "secondary",
    );
    demo.type = "button";
    demo.disabled = currentState.readonly || currentState.hosting?.quota?.interactive?.remaining === 0;
    const syncDemoLabel = () =>
      SimjectureI18n.bindText(demo, () =>
        choice.value === "custom-study"
          ? SimjectureI18n.t("ui.prepare-in-chat")
          : SimjectureI18n.t("ui.run-preset"),
      );
    choice.onchange = syncDemoLabel;
    syncDemoLabel();
    demo.onclick = () =>
      action(demo, async () => {
        if (choice.value === "custom-study") {
          closeToolDetails({ silent: true });
          return prepareToolStudy(tool);
        }
        const result = await api<{ project: string }>("tool-demo", { name: choice.value });
        closeToolDetails({ silent: true });
        await h.reloadProjects();
        if (!(await h.openProject(result.project))) return;
        h.mode("interactive");
        toast(SimjectureI18n.message("ui.starter-preset-queued-follow-its-run-in-simulations"));
      });
    actions.append(choice, demo);
  }
  if (!hostedMode && !tool.installed && tool.action !== "custom" && !toolRunning(tool) && !toolNeedsDiagnosis(tool)) {
    const check = el("button", SimjectureI18n.message("ui.check-existing-install"), "quiet");
    check.type = "button";
    check.disabled = currentState.readonly;
    SimjectureI18n.attribute(check, "title", () =>
      SimjectureI18n.t("ui.already-installed-this-tool-yourself-run-its-readiness-check"),
    );
    check.onclick = () => action(check, () => startToolOperation(tool, "check"));
    actions.append(check);
  }
  if (["iter-pack", "warp-lbm"].includes(tool.id) && tool.installed && !hostedMode) {
    const demo = el(
      "button",
      SimjectureI18n.live(() =>
        tool.id === "warp-lbm" ? SimjectureI18n.t("ui.run-cylinder-wake") : SimjectureI18n.t("ui.run-demo"),
      ),
      "quiet",
    );
    demo.type = "button";
    demo.disabled = toolRunning(tool) || currentState.readonly;
    demo.onclick = () =>
      action(demo, async () => {
        const result = await api<{ project: string; simulation: { id: string } }>("tool-demo", {
          name: tool.id,
        });
        closeToolDetails({ silent: true });
        await h.reloadProjects();
        if (!(await h.openProject(result.project))) return;
        h.mode("interactive");
        await h.getMonitor()?.open(result.simulation.id);
        toast(SimjectureI18n.message("ui.simulation-started-its-plots-and-results-will-appear-in-simulations"));
      });
    actions.append(demo);
  }
  if (tool.benchmark && tool.installed) {
    const benchmark = el("button", SimjectureI18n.message("ui.prepare-benchmark"), "quiet");
    benchmark.type = "button";
    benchmark.disabled = currentState.readonly;
    benchmark.onclick = () =>
      action(benchmark, async () => {
        const project = await api<{ id: string }>("projects", { name: tool.benchmark!.title });
        closeToolDetails({ silent: true });
        await h.reloadProjects();
        if (!(await h.openProject(project.id))) return;
        h.mode("interactive");
        const chatInput = $<HTMLTextAreaElement>("chat-input");
        if (chatInput) {
          chatInput.value = tool.benchmark!.prompt;
          globalThis.WorkspaceComposer?.update("chat-input");
          chatInput.focus();
        }
        toast(SimjectureI18n.message("ui.benchmark-task-prepared-choose-your-agent-and-send-the-request"));
      });
    actions.append(benchmark);
  }
}

export function matchesToolSearch(tool: ToolRecord, terms: string[]): boolean {
  if (!terms.length) return true;
  const { name, category } = toolPresentation(tool);
  const group = toolCategory(tool);
  const searchable = [
    tool.id,
    tool.name,
    name,
    category,
    group,
    SimjectureI18n.label(group),
    tool.description,
    toolDescription(tool),
    ...(tool.variants || []).flatMap((variant) => [
      variant.label,
      variant.name,
      variant.description,
    ]),
  ]
    .filter(Boolean)
    .join(" ")
    .toLocaleLowerCase();
  return terms.every((term) => searchable.includes(term));
}

export function filterToolCatalog(): void {
  const currentState = ws();
  const hostedMode = isHosted();
  const searchEl = $<HTMLInputElement>("tool-search");
  const categoryEl = $<HTMLSelectElement>("tool-category");
  if (!searchEl || !categoryEl) return;
  const terms = searchEl.value.trim().toLocaleLowerCase().split(/\s+/).filter(Boolean);
  const category = categoryEl.value;
  const tools = catalogTools();
  const cards = new Map<string, HTMLElement>(
    Array.from(document.querySelectorAll<HTMLElement>(".research-tool-card")).map((card) => [
      card.dataset.tool || "",
      card,
    ]),
  );
  const counts = { active: 0, installed: 0, available: 0 };
  const categoryCounts: Record<"installed" | "available", Map<string, number>> = {
    installed: new Map(),
    available: new Map(),
  };
  for (const tool of tools) {
    const card = cards.get(tool.id);
    if (!card) continue;
    const matches =
      (category === "all" || category === toolCategory(tool)) &&
      (hostedMode ||
        currentState.toolFilter === "all" ||
        (currentState.toolFilter === "installed" ? Boolean(tool.installed) : !tool.installed)) &&
      matchesToolSearch(tool, terms);
    card.hidden = !matches;
    if (matches) {
      const section = toolSection(tool);
      counts[section] += 1;
      if (section === "installed" || section === "available") {
        const cat = toolCategory(tool);
        categoryCounts[section].set(cat, (categoryCounts[section].get(cat) || 0) + 1);
      }
    }
  }
  for (const section of ["installed", "available"] as const) {
    const grid = $(`${section}-tool-grid`);
    if (!grid) continue;
    syncCategoryDividers(grid, categoryCounts[section], (badge, count) => {
      SimjectureI18n.content(badge, count);
    });
  }
  const total = counts.active + counts.installed + counts.available;
  const activeCount = $("active-count");
  const installedCount = $("installed-count");
  const availableCount = $("available-count");
  if (activeCount) SimjectureI18n.content(activeCount, counts.active);
  if (installedCount) SimjectureI18n.content(installedCount, counts.installed);
  if (availableCount) SimjectureI18n.content(availableCount, counts.available);
  const activeSec = $("active-tool-section");
  const installedSec = $("installed-tool-section");
  const availableSec = $("available-tool-section");
  const emptyEl = $("tool-search-empty");
  if (activeSec) activeSec.hidden = counts.active === 0;
  if (installedSec) installedSec.hidden = counts.installed === 0;
  if (availableSec) availableSec.hidden = counts.available === 0 || hostedMode;
  if (emptyEl) emptyEl.hidden = total > 0;
  const resultsEl = $("tool-results-count");
  if (resultsEl) {
    SimjectureI18n.bindText(resultsEl, () =>
      SimjectureI18n.t("ui.of-tools", { p0: total, p1: tools.length }),
    );
  }
  for (const button of document.querySelectorAll<HTMLElement>("[data-tool-filter]")) {
    button.setAttribute("aria-pressed", String(button.dataset.toolFilter === currentState.toolFilter));
  }
}

export function renderToolActivity(): void {
  const nav = document.querySelector<HTMLElement>('.nav-item[data-view="tools"]');
  if (!nav) return;
  const running = isHosted() ? 0 : ws().tools.filter(toolRunning).length;
  let badge = nav.querySelector<HTMLElement>(".nav-activity");
  if (!running) {
    badge?.remove();
    return;
  }
  if (!badge) {
    badge = el("span", undefined, "nav-activity");
    nav.append(badge);
  }
  SimjectureI18n.content(badge, String(running));
  const label = SimjectureI18n.live(() =>
    SimjectureI18n.t("ui.tool-setup-running", {
      p0: running,
      p1: SimjectureI18n.getLanguage() === "en" && running !== 1 ? "s" : "",
    }),
  );
  SimjectureI18n.attribute(badge, "title", () => label);
  SimjectureI18n.attribute(badge, "aria-label", () => label);
  badge.setAttribute("role", "status");
}

export function renderToolChange(tool?: ToolRecord | null): void {
  renderToolsView();
  const dialog = $<HTMLDialogElement>("tool-details-dialog");
  if (tool && ws().selectedTool === tool.id && dialog?.open) {
    renderToolDetails(tool);
  }
  renderToolActivity();
}

function toolCardSignature(tool: ToolRecord): string {
  return JSON.stringify({
    id: tool.id,
    enabled: tool.enabled,
    presentation: toolPresentation(tool),
    section: toolSection(tool),
    stages: toolRunning(tool) ? toolStages(tool) : null,
    category: toolCategory(tool),
    description: tool.description,
    installed: tool.installed,
    variants: tool.variants,
  });
}

function createToolCategoryDivider(section: "installed" | "available", category: string): HTMLElement {
  const divider = el("div", undefined, "tool-category-divider");
  divider.dataset.toolCategoryHeader = category;
  divider.dataset.toolSection = section;
  divider.dataset.category = category;
  const accent = el("span", undefined, "tool-category-accent");
  accent.setAttribute("aria-hidden", "true");
  const title = el("h3", undefined, "tool-category-title");
  SimjectureI18n.bindText(title, () => SimjectureI18n.label(category, category));
  const count = el("span", "0", "count-badge tool-category-count");
  divider.append(accent, title, count);
  return divider;
}

export function renderToolsView(): void {
  const currentState = ws();
  if (currentState.view !== "tools") return;
  const hostedMode = isHosted();
  const tools = catalogTools();
  const noteEl = $("tool-collection-note");
  if (noteEl) {
    noteEl.hidden = !hostedMode && !currentState.readonly;
    SimjectureI18n.bindText(noteEl, () =>
      hostedMode
        ? SimjectureI18n.t("ui.managed-collection-your-administrator-chooses-and-maintains-the-tool")
        : SimjectureI18n.t("ui.read-only-workspace-you-can-explore-tools-and-their-details-installa"),
    );
  }
  const availFilters = $("tool-availability-filters");
  if (availFilters) availFilters.hidden = hostedMode;
  const machinesHelp = $("tools-machines-help");
  if (machinesHelp) machinesHelp.hidden = hostedMode;
  const installedLabel = $("installed-tool-label");
  if (installedLabel) {
    SimjectureI18n.bindText(installedLabel, () =>
      hostedMode ? SimjectureI18n.t("ui.available-in-this-workspace") : SimjectureI18n.t("ui.on-your-workbench"),
    );
  }
  const installedHelp = $("installed-tool-help");
  if (installedHelp) {
    window.SimjectureI18n.text(
      installedHelp,
      hostedMode ? "workspace.managedToolsHelp" : "workspace.installedToolsHelp",
    );
  }
  const connectBtn = $<HTMLButtonElement>("connect-research-tool");
  if (connectBtn) {
    connectBtn.hidden = hostedMode;
    connectBtn.disabled = currentState.readonly || hostedMode;
  }
  const customForm = $("custom-tool-form");
  if (customForm) {
    for (const btn of customForm.querySelectorAll<HTMLButtonElement>("button[type='submit']")) {
      btn.disabled = currentState.readonly || hostedMode;
    }
  }
  const detailsDialog = $<HTMLDialogElement>("tool-details-dialog");
  if (currentState.selectedTool && detailsDialog?.open) {
    const selected = tools.find((t) => t.id === currentState.selectedTool);
    if (selected) renderToolDetails(selected);
    else closeToolDetails({ silent: true });
  }

  const perToolSigs = tools.map((t) => toolCardSignature(t));
  const revision = JSON.stringify(perToolSigs);
  if (revision === currentState.toolsRevision) {
    for (const region of document.querySelectorAll<HTMLElement>(".research-tool-card [data-tool-run]")) {
      const tool = tools.find((t) => t.id === region.dataset.toolRun);
      if (tool) updateToolRun(region, tool);
    }
    return;
  }

  const scroll = document.scrollingElement?.scrollTop || 0;
  const grids: Record<"active" | "installed" | "available", HTMLElement | null> = {
    active: $("active-tool-grid"),
    installed: $("installed-tool-grid"),
    available: $("available-tool-grid"),
  };
  const existingCards = new Map<string, HTMLElement>();
  const existingDividers = new Map<string, HTMLElement>();
  for (const [section, grid] of Object.entries(grids) as Array<
    ["active" | "installed" | "available", HTMLElement | null]
  >) {
    if (!grid) continue;
    for (const child of Array.from(grid.children) as HTMLElement[]) {
      if (child.dataset.tool) existingCards.set(child.dataset.tool, child);
      else if (child.dataset.toolCategoryHeader) {
        existingDividers.set(`${section}::${child.dataset.toolCategoryHeader}`, child);
      }
    }
  }

  const categorySelect = $<HTMLSelectElement>("tool-category");
  if (categorySelect) {
    const category = categorySelect.value;
    const categories = [...new Set(tools.map(toolCategory))].sort(compareToolCategories);
    categorySelect.replaceChildren(
      SimjectureI18n.bindText(new Option("", "all"), () =>
        SimjectureI18n.t("ui.all-categories"),
      ) as HTMLOptionElement,
      ...categories.map(
        (c) =>
          SimjectureI18n.bindText(new Option("", c), () =>
            SimjectureI18n.label(c, c),
          ) as HTMLOptionElement,
      ),
    );
    if (categories.includes(category)) categorySelect.value = category;
  }

  const entriesByGrid: Record<
    "active" | "installed" | "available",
    Array<{ tool: ToolRecord; card: HTMLElement }>
  > = {
    active: [],
    installed: [],
    available: [],
  };
  tools.forEach((tool, idx) => {
    const cardSig = perToolSigs[idx];
    const existing = existingCards.get(tool.id);
    let card: HTMLElement;
    if (existing && existing.dataset.cardRevision === cardSig) {
      card = existing;
      const run = card.querySelector<HTMLElement>("[data-tool-run]");
      if (run) updateToolRun(run, tool);
    } else {
      card = researchToolCard(tool);
      card.dataset.cardRevision = cardSig;
    }
    entriesByGrid[toolSection(tool)].push({ tool, card });
  });

  const desiredByGrid: Record<"active" | "installed" | "available", HTMLElement[]> = {
    active: entriesByGrid.active.map((entry) => entry.card),
    installed: [],
    available: [],
  };
  for (const section of ["installed", "available"] as const) {
    const groups = groupToolsByCategory(entriesByGrid[section], (entry) => toolCategory(entry.tool));
    for (const group of groups) {
      const dividerKey = `${section}::${group.category}`;
      const divider =
        existingDividers.get(dividerKey) || createToolCategoryDivider(section, group.category);
      desiredByGrid[section].push(divider);
      for (const entry of group.items) {
        desiredByGrid[section].push(entry.card);
      }
    }
  }

  for (const key of ["active", "installed", "available"] as const) {
    const grid = grids[key];
    if (!grid) continue;
    const desired = desiredByGrid[key];
    let cursor = grid.firstChild;
    for (const node of desired) {
      if (node !== cursor) grid.insertBefore(node, cursor);
      cursor = node.nextSibling;
    }
    while (cursor) {
      const next = cursor.nextSibling;
      cursor.remove();
      cursor = next;
    }
  }
  filterToolCatalog();
  if (document.scrollingElement) document.scrollingElement.scrollTop = scroll;
  currentState.toolsRevision = revision;
}

export const homeExamplePrompts: Record<string, () => string> = {
  pendulum: () => SimjectureI18n.t("ui.home-example-pendulum-prompt"),
  study: () => SimjectureI18n.t("ui.home-example-study-prompt"),
  flash: () => SimjectureI18n.t("ui.home-example-flash-prompt"),
  python: () => SimjectureI18n.t("ui.home-example-lorenz-prompt"),
};

function getHomeSolverExamples(): Record<"flash" | "python", { title: unknown; detail: unknown }> {
  return {
    flash: {
      title: SimjectureI18n.message("ui.explore-reconnecting-magnetic-islands"),
      detail: SimjectureI18n.message(
        "ui.plot-the-field-lines-and-track-magnetic-and-kinetic-energy-flash",
      ),
    },
    python: {
      title: SimjectureI18n.message("ui.watch-chaos-appear"),
      detail: SimjectureI18n.message("ui.two-almost-identical-starts-in-the-lorenz-system-python"),
    },
  };
}

export function renderHomeExamples(): void {
  const slot = $("home-example-solver");
  if (!slot) return;
  const flash = ws().tools?.find((tool) => tool.id === "flash");
  const ready = Boolean(flash?.installed && flash.registered !== false && !toolNeedsDiagnosis(flash));
  const solver: "flash" | "python" = ready ? "flash" : "python";
  const example = getHomeSolverExamples()[solver];
  slot.dataset.example = solver;
  slot.dataset.solver = solver;
  const strongEl = slot.querySelector("strong");
  const smallEl = slot.querySelector("small");
  if (strongEl) SimjectureI18n.content(strongEl, example.title);
  if (smallEl) SimjectureI18n.content(smallEl, example.detail);
}

export async function refreshTools(signal?: AbortSignal): Promise<void> {
  const fetched = await api<ToolRecord[]>("tools", undefined, { signal });
  const currentState = ws();
  const hostedMode = isHosted();
  currentState.tools = fetched.map((tool) =>
    currentState.toolStarting.has(tool.id)
      ? currentState.tools.find((t) => t.id === tool.id) || tool
      : tool,
  );
  for (const tool of currentState.tools) {
    syncToolClock(tool);
    if (toolRunning(tool) && !hostedMode && !currentState.toolStarting.has(tool.id)) {
      currentState.toolWatch.add(tool.id);
    }
  }
  const studyTools = $<HTMLSelectElement>("study-tools");
  if (studyTools) {
    const previous = studyTools.value;
    studyTools.replaceChildren(
      SimjectureI18n.bindText(new Option("", "auto"), () =>
        SimjectureI18n.t("ui.all-available-tools-default"),
      ) as HTMLOptionElement,
      SimjectureI18n.bindText(new Option("", ""), () =>
        SimjectureI18n.t("ui.python-only-no-external-solver"),
      ) as HTMLOptionElement,
    );
    const paths = new Set<string>();
    for (const tool of currentState.tools) {
      const variants = tool.variants?.length ? tool.variants : [tool];
      for (const item of variants) {
        if (item.path && !paths.has(item.path)) {
          paths.add(item.path);
          studyTools.add(new Option((item as { label?: string }).label || item.name || item.path, item.path));
        }
      }
    }
    const desired = currentState.briefDirty
      ? previous
      : currentState.project?.brief?.capability_directory ?? previous ?? "auto";
    if (desired && !Array.from(studyTools.options).some((o) => o.value === desired)) {
      studyTools.add(
        SimjectureI18n.bindText(new Option("", desired), () =>
          SimjectureI18n.t("ui.saved-tool-restriction-check-availability"),
        ) as HTMLOptionElement,
      );
    }
    studyTools.value = desired;
    if (hostedMode) {
      studyTools.replaceChildren(
        SimjectureI18n.bindText(new Option("", "hosted-tools"), () =>
          SimjectureI18n.t("ui.all-verified-hosted-tools"),
        ) as HTMLOptionElement,
      );
      studyTools.disabled = true;
    }
  }
  renderToolActivity();
  renderHomeExamples();
  renderToolsView();
}

export function announceToolResult(id: string): void {
  const tool = ws().tools.find((t) => t.id === id);
  if (!tool) return;
  const name = toolPresentation(tool).name as string;
  const check = tool.operation?.action === "check";
  if (tool.operation?.cancelled) {
    toast(SimjectureI18n.live(() => SimjectureI18n.t("ui.setup-stopped-its-output-is-kept", { p0: name })));
  } else if (toolNeedsDiagnosis(tool)) {
    toast(
      SimjectureI18n.live(() =>
        SimjectureI18n.t("ui.needs-attention-open-it-in-research-tools-to-see-why-and-diagnose-wi", {
          p0: name,
        }),
      ),
      true,
    );
  } else if (tool.installed) {
    toast(
      SimjectureI18n.live(() =>
        SimjectureI18n.t(check ? "tools.readinessToast" : "tools.installedToast", { name }),
      ),
    );
  } else {
    toast(
      SimjectureI18n.live(() =>
        SimjectureI18n.t("ui.finished-2", {
          p0: name,
          p1: check ? SimjectureI18n.t("ui.readiness-check") : SimjectureI18n.t("status.setup"),
        }),
      ),
    );
  }
}

export async function pollToolProgress(signal?: AbortSignal): Promise<void> {
  const currentState = ws();
  if (isHosted() || currentState.toolPolling || !currentState.toolWatch.size) return;
  currentState.toolPolling = true;
  const finished: string[] = [];
  try {
    for (const id of [...currentState.toolWatch]) {
      if (currentState.toolStarting.has(id)) continue;
      try {
        const data = await api<{ operation?: ToolRecord["operation"]; log?: string }>(
          `tool-progress?name=${encodeURIComponent(id)}`,
          undefined,
          { signal },
        );
        const tool = currentState.tools.find((t) => t.id === id);
        if (!tool) {
          currentState.toolWatch.delete(id);
          continue;
        }
        if (data.operation?.running) {
          Object.assign(tool, { state: "working", operation: data.operation, log: data.log });
          syncToolClock(tool);
          renderToolChange(tool);
        } else {
          currentState.toolWatch.delete(id);
          finished.push(id);
        }
      } catch {
        // Keep polling other watched tools if one progress check fails transiently.
      }
    }
    if (finished.length) {
      await refreshTools(signal);
      for (const id of finished) announceToolResult(id);
    }
  } finally {
    currentState.toolPolling = false;
  }
}

export function initToolsCatalogUi(): void {
  workspaceHooks.refreshTools = refreshTools;
  workspaceHooks.pollToolProgress = pollToolProgress;
  workspaceHooks.renderToolChange = renderToolChange;
  workspaceHooks.renderToolDetails = renderToolDetails;
  workspaceHooks.openToolDetails = openToolDetails;
  workspaceHooks.closeToolDetails = closeToolDetails;

  const closeDetailsBtn = $("close-tool-details");
  if (closeDetailsBtn) closeDetailsBtn.onclick = () => closeToolDetails();
  const detailsDialog = $<HTMLDialogElement>("tool-details-dialog");
  if (detailsDialog) {
    detailsDialog.addEventListener("close", () => {
      const currentState = ws();
      const tool = currentState.tools.find((t) => t.id === currentState.selectedTool);
      if (!suppressCloseToast && toolRunning(tool)) {
        toast(SimjectureI18n.message("ui.setup-continues-in-the-background-follow-it-in-research-tools"));
      }
      suppressCloseToast = false;
      currentState.selectedTool = null;
      currentState.toolDetailsRevision = "";
    });
  }

  const connectBtn = $("connect-research-tool");
  if (connectBtn) {
    connectBtn.onclick = () => {
      const errEl = $("custom-tool-error");
      if (errEl) {
        SimjectureI18n.content(errEl, "");
        errEl.hidden = true;
      }
      $<HTMLDialogElement>("custom-tool-dialog")?.showModal();
    };
  }
  for (const id of ["close-custom-tool", "cancel-custom-tool"]) {
    const btn = $(id);
    if (btn) btn.onclick = () => $<HTMLDialogElement>("custom-tool-dialog")?.close();
  }
  const openMachines = $("tools-open-machines");
  if (openMachines) openMachines.onclick = () => h.view("machines");

  const customForm = $<HTMLFormElement>("custom-tool-form");
  if (customForm) {
    customForm.onsubmit = (e) => {
      e.preventDefault();
      const submitter =
        (e.submitter as HTMLButtonElement | null) ||
        customForm.querySelector<HTMLButtonElement>("button[type=submit]");
      const errEl = $("custom-tool-error");
      if (errEl) {
        SimjectureI18n.content(errEl, "");
        errEl.hidden = true;
      }
      void action(submitter, async () => {
        try {
          await api("register-tool", {
            name: $<HTMLInputElement>("tool-name")?.value ?? "",
            path: $<HTMLInputElement>("tool-path")?.value ?? "",
          });
        } catch (error) {
          if (errEl) {
            SimjectureI18n.content(errEl, error instanceof Error ? error.message : String(error));
            errEl.hidden = false;
          }
          throw error;
        }
        toast(SimjectureI18n.message("ui.research-tool-registered"));
        customForm.reset();
        $<HTMLDialogElement>("custom-tool-dialog")?.close();
        await refreshTools();
      });
    };
  }

  const searchInput = $<HTMLInputElement>("tool-search");
  searchInput?.addEventListener("input", filterToolCatalog);
  window.addEventListener("simjecture-language", () => {
    if (searchInput?.value.trim()) filterToolCatalog();
  });
  const catSelect = $<HTMLSelectElement>("tool-category");
  catSelect?.addEventListener("change", filterToolCatalog);
  for (const button of document.querySelectorAll<HTMLElement>("[data-tool-filter]")) {
    button.onclick = () => {
      ws().toolFilter = button.dataset.toolFilter || "all";
      filterToolCatalog();
    };
  }
  const clearBtn = $("clear-tool-filters");
  if (clearBtn) {
    clearBtn.onclick = () => {
      if (searchInput) searchInput.value = "";
      if (catSelect) catSelect.value = "all";
      ws().toolFilter = "all";
      filterToolCatalog();
      searchInput?.focus();
    };
  }
  renderHomeExamples();
}
