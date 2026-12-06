import {
  activeDocument,
  activeState,
  clear,
  element,
  formatBytes,
  formatDuration,
  getEl,
  isAbortError,
  monitorApi,
  paragraph,
  setBadge,
  showToast,
  type MonitorExecutionItem,
} from "./state.ts";

let consoleAbortController: AbortController | null = null;
let listboxBound = false;

export function abortExecutionConsole(): void {
  if (consoleAbortController) {
    consoleAbortController.abort();
    consoleAbortController = null;
  }
}

function bindExecutionListbox(list: HTMLElement): void {
  if (listboxBound) return;
  listboxBound = true;
  list.addEventListener("keydown", (event) => {
    if (!["ArrowDown", "ArrowUp", "Home", "End"].includes(event.key)) return;
    const options = Array.from(list.querySelectorAll<HTMLButtonElement>("[role='option']"));
    if (!options.length) return;
    event.preventDefault();
    const currentIndex = options.findIndex(
      (btn) => btn === activeDocument().activeElement || btn.getAttribute("aria-selected") === "true",
    );
    let nextIndex = 0;
    if (event.key === "ArrowDown") {
      nextIndex = currentIndex >= 0 ? (currentIndex + 1) % options.length : 0;
    } else if (event.key === "ArrowUp") {
      nextIndex = currentIndex >= 0 ? (currentIndex - 1 + options.length) % options.length : options.length - 1;
    } else if (event.key === "End") {
      nextIndex = options.length - 1;
    }
    const nextBtn = options[nextIndex];
    const nextId = nextBtn?.dataset.executionId;
    if (nextId) {
      activeState().selectedExecution = nextId;
      renderExecutions();
      const restored = list.querySelector<HTMLButtonElement>(
        `[role='option'][data-execution-id="${CSS.escape(nextId)}"]`,
      );
      restored?.focus();
    }
  });
}

export function executionCacheKey(item: MonitorExecutionItem): string {
  return [
    activeState().selectedCampaign,
    item.id,
    item.status,
    item.stdout_bytes,
    item.stderr_bytes,
  ].join(":");
}

function evictStaleConsoleEntries(campaign: string, itemId: string, keepKey: string): void {
  const st = activeState();
  const prefix = `${campaign}:${itemId}:`;
  for (const key of st.executionConsoleCache.keys()) {
    if (key.startsWith(prefix) && key !== keepKey) {
      st.executionConsoleCache.delete(key);
    }
  }
  for (const key of st.executionConsoleErrors.keys()) {
    if (key.startsWith(prefix) && key !== keepKey) {
      st.executionConsoleErrors.delete(key);
    }
  }
}

export function renderExecutions(): void {
  const list = getEl("execution-list");
  const consolePanel = getEl("execution-console");
  if (!list || !consolePanel) return;
  bindExecutionListbox(list);

  const doc = activeDocument();
  const hadFocusInList = Boolean(doc.activeElement && list.contains(doc.activeElement));
  const focusedId =
    hadFocusInList && doc.activeElement instanceof HTMLElement
      ? doc.activeElement.dataset.executionId || null
      : null;

  clear(list);
  clear(consolePanel);
  const st = activeState();
  if (!st.snapshot) return;
  const projection = st.snapshot.executions || { items: [], total: 0, status_counts: {} };
  const items = projection.items || [];
  const counts = projection.status_counts || {};
  const summary = () =>
    [
      projection.total ? SimjectureI18n.t("ui.total", { p0: projection.total }) : null,
      counts.running ? SimjectureI18n.t("ui.running-2", { p0: counts.running }) : null,
      counts.succeeded ? SimjectureI18n.t("ui.succeeded", { p0: counts.succeeded }) : null,
      counts.failed ? SimjectureI18n.t("ui.failed", { p0: counts.failed }) : null,
      projection.truncated ? SimjectureI18n.t("ui.recent-shown", { p0: projection.visible }) : null,
    ]
      .filter(Boolean)
      .join(" \u00b7 ");
  const summaryEl = getEl("execution-summary");
  if (summaryEl) {
    SimjectureI18n.bindText(
      summaryEl,
      () =>
        summary() ||
        (projection.total
          ? SimjectureI18n.t("ui.recorded", { p0: projection.total })
          : SimjectureI18n.t("ui.no-executions")),
    );
  }

  if (!items.length) {
    list.append(SimjectureI18n.text(paragraph("panel-placeholder", ""), "monitor.noExecution"));
    consolePanel.append(
      SimjectureI18n.text(element("div", "console-empty"), "monitor.firstExecutionHelp"),
    );
    st.selectedExecution = null;
    return;
  }
  if (!st.selectedExecution || !items.some((item) => item.id === st.selectedExecution)) {
    st.selectedExecution = projection.active_id || items[0].id;
  }
  let buttonToRefocus: HTMLButtonElement | null = null;
  for (const item of items) {
    const isSelected = item.id === st.selectedExecution;
    const button = element("button", `execution-item${isSelected ? " selected" : ""}`);
    button.type = "button";
    button.dataset.executionId = item.id;
    button.setAttribute("role", "option");
    button.setAttribute("aria-selected", String(isSelected));
    const header = element("header");
    header.append(element("strong", null, item.label || item.id));
    const badge = element("span", "status-badge");
    setBadge(badge, item.status, item.status);
    header.append(badge);
    const metadata = () =>
      [
        SimjectureI18n.t("ui.iteration-2", { p0: item.iteration }),
        item.stage ? SimjectureI18n.label(item.stage, item.stage.replaceAll("_", " ")) : null,
        item.active_claim_id,
        item.machine,
        item.transport_status === "unreachable"
          ? SimjectureI18n.t("ui.ssh-connection-unavailable")
          : null,
      ]
        .filter(Boolean)
        .join(" \u00b7 ");
    button.append(
      header,
      paragraph(null, item.description || ""),
      element("small", null, SimjectureI18n.live(metadata)),
    );
    button.addEventListener("click", () => {
      st.selectedExecution = item.id;
      renderExecutions();
      const target = list.querySelector<HTMLButtonElement>(
        `[role='option'][data-execution-id="${CSS.escape(item.id)}"]`,
      );
      target?.focus();
    });
    if (hadFocusInList && (item.id === focusedId || (!focusedId && isSelected))) {
      buttonToRefocus = button;
    }
    list.append(button);
  }
  if (buttonToRefocus) buttonToRefocus.focus({ preventScroll: true });

  const selected = items.find((item) => item.id === st.selectedExecution) || items[0];
  const cacheKey = executionCacheKey(selected);
  const loadError = st.executionConsoleErrors.get(cacheKey) || null;
  const rendered = st.executionConsoleCache.has(cacheKey)
    ? { ...selected, console_excerpt: st.executionConsoleCache.get(cacheKey) }
    : selected;
  renderExecutionConsole(consolePanel, rendered, cacheKey, loadError);
  if (selected.console_available && !st.executionConsoleCache.has(cacheKey) && !loadError) {
    void loadExecutionConsole(selected, cacheKey);
  }
}

export async function loadExecutionConsole(
  item: MonitorExecutionItem,
  cacheKey: string,
): Promise<void> {
  const st = activeState();
  const campaign = st.selectedCampaign;
  if (!campaign || st.executionLoads.has(cacheKey)) return;
  abortExecutionConsole();
  const controller = new AbortController();
  consoleAbortController = controller;
  st.executionLoads.add(cacheKey);
  st.executionConsoleErrors.delete(cacheKey);
  try {
    const query = new URLSearchParams({
      campaign,
      iteration: String(item.iteration),
    });
    const payload = await monitorApi<{ execution?: { console_excerpt?: string | null } }>(
      `/api/execution?${query.toString()}`,
      { signal: controller.signal },
    );
    if (controller.signal.aborted || campaign !== st.selectedCampaign) return;
    evictStaleConsoleEntries(campaign, item.id, cacheKey);
    st.executionConsoleCache.set(cacheKey, payload.execution?.console_excerpt || null);
    if (st.selectedExecution === item.id) renderExecutions();
  } catch (error) {
    if (isAbortError(error) || controller.signal.aborted || campaign !== st.selectedCampaign) {
      return;
    }
    const message = error instanceof Error ? error.message : String(error);
    evictStaleConsoleEntries(campaign, item.id, cacheKey);
    st.executionConsoleErrors.set(cacheKey, message);
    showToast(
      SimjectureI18n.live(() =>
        SimjectureI18n.t("ui.execution-console-unavailable", { p0: message }),
      ),
      true,
    );
    if (st.selectedExecution === item.id) renderExecutions();
  } finally {
    st.executionLoads.delete(cacheKey);
    if (consoleAbortController === controller) consoleAbortController = null;
  }
}

function renderExecutionConsole(
  container: HTMLElement,
  item: MonitorExecutionItem,
  cacheKey: string,
  loadError: string | null,
): void {
  const heading = element("div", "console-heading");
  const copy = element("div");
  copy.append(element("h3", null, item.label || item.id));
  const actionLabel = String(item.action_name || "execution").replaceAll("_", " ");
  copy.append(
    paragraph(
      null,
      SimjectureI18n.live(() =>
        SimjectureI18n.t("ui.iteration", { p0: item.iteration, p1: actionLabel }),
      ),
    ),
  );
  const badge = element("span", "status-badge");
  setBadge(badge, item.status, item.status);
  heading.append(copy, badge);
  container.append(heading);

  const progress = element("div", `progress-track ${item.status}`);
  progress.setAttribute("role", "progressbar");
  SimjectureI18n.attribute(progress, "aria-label", () =>
    SimjectureI18n.t("ui.execution", { p0: SimjectureI18n.label(item.status) }),
  );
  if (item.status !== "running") {
    progress.setAttribute("aria-valuemin", "0");
    progress.setAttribute("aria-valuemax", "1");
    progress.setAttribute("aria-valuenow", item.status === "succeeded" ? "1" : "0");
  }
  container.append(progress);

  const stats = element("div", "execution-stats");
  const values: Array<[unknown, unknown]> = [
    [
      SimjectureI18n.message("ui.elapsed"),
      item.elapsed_wall_seconds == null ? "\u2014" : formatDuration(item.elapsed_wall_seconds),
    ],
    [
      SimjectureI18n.message("ui.stdout"),
      item.stdout_bytes == null ? "\u2014" : formatBytes(item.stdout_bytes),
    ],
    [
      SimjectureI18n.message("ui.stderr"),
      item.stderr_bytes == null ? "\u2014" : formatBytes(item.stderr_bytes),
    ],
    [
      SimjectureI18n.message("ui.workspace"),
      item.workspace_bytes == null ? "\u2014" : formatBytes(item.workspace_bytes),
    ],
  ];
  for (const [label, value] of values) {
    const stat = element("div");
    stat.append(element("span", null, label), element("strong", null, value));
    stats.append(stat);
  }
  container.append(stats);

  const binding = element("p", "execution-binding");
  const bindingParts = () =>
    [
      item.active_claim_id
        ? SimjectureI18n.t("ui.claim-3", { p0: item.active_claim_id })
        : SimjectureI18n.t("ui.no-claim-binding"),
      item.stage
        ? SimjectureI18n.t("ui.stage", {
            p0: SimjectureI18n.label(item.stage, item.stage.replaceAll("_", " ")),
          })
        : null,
      item.model ? SimjectureI18n.t("ui.model-3", { p0: item.model }) : null,
      item.route ? SimjectureI18n.t("ui.route", { p0: item.route }) : null,
      item.returncode == null ? null : SimjectureI18n.t("ui.return-code", { p0: item.returncode }),
      item.timed_out ? SimjectureI18n.t("ui.timed-out") : null,
      item.machine ? SimjectureI18n.t("ui.machine-2", { p0: item.machine }) : null,
      item.remote_job ? SimjectureI18n.t("ui.job-2", { p0: item.remote_job }) : null,
      item.assigned_gpu_ids?.length ? `GPU ${item.assigned_gpu_ids.join(", ")}` : null,
      item.transport_status === "unreachable"
        ? SimjectureI18n.t("ui.ssh-unavailable-remote-execution-may-continue")
        : null,
    ].filter(Boolean);
  SimjectureI18n.bindText(binding, () => bindingParts().join(" \u00b7 "));
  container.append(binding);

  if (loadError) {
    const errBox = element("div", "notice-warning");
    errBox.append(
      paragraph(
        null,
        SimjectureI18n.live(() =>
          SimjectureI18n.t("ui.execution-console-unavailable", { p0: loadError }),
        ),
      ),
    );
    const retryBtn = element("button", "button quiet", SimjectureI18n.message("workspace.swarm.retryWorker"));
    retryBtn.type = "button";
    retryBtn.addEventListener("click", () => {
      activeState().executionConsoleErrors.delete(cacheKey);
      renderExecutions();
    });
    errBox.append(retryBtn);
    container.append(errBox);
    return;
  }

  const output = SimjectureI18n.live(() => {
    if (item.console_excerpt) return item.console_excerpt;
    if (item.console_available && item.console_excerpt === undefined) {
      return SimjectureI18n.t("ui.loading-the-bounded-console-record");
    }
    if (item.status === "running") {
      return [
        SimjectureI18n.t("ui.execution-in-progress"),
        item.argv?.length ? `$ ${item.argv.join(" ")}` : null,
        item.elapsed_wall_seconds == null
          ? SimjectureI18n.t("ui.waiting-for-the-first-command-heartbeat")
          : SimjectureI18n.t("ui.heartbeat-received-after-p0", {
              p0: formatDuration(item.elapsed_wall_seconds),
            }),
        item.stdout_bytes == null
          ? null
          : SimjectureI18n.t("ui.stdout-captured-p0", { p0: formatBytes(item.stdout_bytes) }),
        item.stderr_bytes == null
          ? null
          : SimjectureI18n.t("ui.stderr-captured-p0", { p0: formatBytes(item.stderr_bytes) }),
      ]
        .filter(Boolean)
        .join("\n");
    }
    return (
      (item.argv?.length ? `$ ${item.argv.join(" ")}\n\n` : "") +
      SimjectureI18n.t("ui.no-console-excerpt-was-retained-for-this-execution")
    );
  });
  container.append(element("pre", "console-output", output));
}
