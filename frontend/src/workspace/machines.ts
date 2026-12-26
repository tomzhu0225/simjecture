import { icon } from "../shared/icons.ts";
import { scrollIntoViewSafe } from "../shared/motion.ts";
import { formatLiveIdleSince } from "./projects.ts";
import {
  $,
  action,
  api,
  el,
  h,
  isAbortError,
  toast,
  workspaceHooks,
  ws,
  type MachineDescriptor,
  type MachineRecord,
} from "./state.ts";

let machineJobsSeq = 0;
let machineJobsController: AbortController | null = null;

export function machineAddress(m: MachineDescriptor): unknown {
  if (m.kind === "local") {
    return SimjectureI18n.live(() => SimjectureI18n.t("ui.this-computer"));
  }
  const host = m.host || "";
  const formattedHost = host.includes(":") ? `[${host}]` : host;
  const port = m.port != null ? `:${m.port}` : "";
  return `${m.user ? `${m.user}@` : ""}${formattedHost}${port}`;
}

export function machineState(record: MachineRecord): [string, unknown] {
  if (record.preparation?.status === "working") {
    return ["preparing", SimjectureI18n.message("ui.preparing")];
  }
  const live = record.availability;
  if (live?.checked_at && Date.now() / 1000 - live.checked_at > 75) {
    return ["stale", SimjectureI18n.message("ui.last-check-stale")];
  }
  if (live?.status === "offline") return ["offline", SimjectureI18n.message("ui.offline")];
  if (live?.status === "ready") return ["ready", SimjectureI18n.message("ui.online")];
  if (record.preparation?.status === "failed") {
    return ["setup_needed", SimjectureI18n.message("ui.setup-needs-attention")];
  }
  if (live?.online) return ["setup_needed", SimjectureI18n.message("ui.needs-setup")];
  if (record.probe?.execution?.available && !record.error) {
    return ["stale", SimjectureI18n.message("ui.checking")];
  }
  return ["setup_needed", SimjectureI18n.message("ui.not-prepared")];
}

export function machineGlyph(): HTMLSpanElement {
  const span = el("span", undefined, "machine-glyph");
  span.append(icon("server", { size: 18 }));
  return span;
}

export function updateMachineKind(): void {
  const kindEl = $<HTMLSelectElement>("machine-kind");
  const local = kindEl?.value === "local";
  for (const id of ["machine-address", "machine-password"]) {
    const label = $(id)?.closest<HTMLElement>("label");
    if (label) {
      label.hidden = local;
      const help = label.nextElementSibling as HTMLElement | null;
      if (help) help.hidden = local;
    }
  }
  const addressEl = $<HTMLInputElement>("machine-address");
  if (addressEl) addressEl.required = !local;
}

export function fillMachine(machine: MachineDescriptor | null = null, hasPassword = false): void {
  ws().editMachine = machine;
  const automatic = machine?.automatic_setup;
  const config = machine?.config || {};
  const fields =
    automatic || (machine ? { ...config, root: machine.root, run_as: machine.run_as } : {});
  const titleEl = $("machine-editor-title");
  if (titleEl) {
    SimjectureI18n.bindText(titleEl, () =>
      machine ? SimjectureI18n.t("ui.machine-settings") : SimjectureI18n.t("ui.add-a-machine"),
    );
  }
  const addressEl = $<HTMLInputElement>("machine-address");
  if (addressEl) {
    addressEl.value = machine?.kind === "ssh" ? String(machineAddress(machine)) : "";
  }
  const passwordEl = $<HTMLInputElement>("machine-password");
  if (passwordEl) {
    passwordEl.value = "";
    SimjectureI18n.attribute(passwordEl, "placeholder", () =>
      hasPassword
        ? SimjectureI18n.t("ui.leave-empty-to-keep-the-saved-password")
        : SimjectureI18n.t("ui.leave-empty-to-use-your-ssh-key-or-agent"),
    );
  }
  const fieldValues: Record<string, unknown> = {
    "machine-id": machine?.id,
    "machine-label-input": machine?.label,
    "machine-kind": machine?.kind || "ssh",
    "machine-root": fields.root,
    "machine-python": machine?.python || "",
    "machine-run-as": fields.run_as,
    "machine-identity": machine?.identity_file,
    "machine-known-hosts": automatic ? "" : machine?.known_hosts,
    "machine-cpus": fields.cpus,
    "machine-memory": fields.memory_mb,
    "machine-max-jobs": fields.max_jobs,
    "machine-gpus":
      fields.gpu_ids == null ? "" : fields.gpu_ids.length ? fields.gpu_ids.join(",") : "none",
    "machine-capabilities": (fields.capabilities || []).join("\n"),
    "machine-execution": fields.execution_backend || "auto",
  };
  for (const [id, value] of Object.entries(fieldValues)) {
    const input = $<HTMLInputElement | HTMLSelectElement | HTMLTextAreaElement>(id);
    if (input) input.value = value != null ? String(value) : "";
  }
  const advanced = $<HTMLDetailsElement>("machine-advanced");
  if (advanced) advanced.open = false;
  const errEl = $("machine-form-error");
  if (errEl) errEl.hidden = true;
  const saveBtn = $("save-machine");
  if (saveBtn) {
    SimjectureI18n.bindText(saveBtn, () =>
      machine ? SimjectureI18n.t("ui.save-settings") : SimjectureI18n.t("ui.connect-prepare"),
    );
  }
  updateMachineKind();
  $<HTMLDialogElement>("machine-dialog")?.showModal();
}

export function renderMachineSelection(): void {
  const select = $<HTMLSelectElement>("study-machines");
  if (!select) return;
  const currentState = ws();
  const saved = currentState.project?.brief?.machine_ids || [];
  const selected = currentState.briefDirty
    ? Array.from(select.selectedOptions).map((o) => o.value)
    : saved;
  const items = currentState.machines.map((record) => {
    const machine = record.machine;
    const [kind, label] = machineState(record);
    return {
      id: machine.id,
      label: machine.label || machine.id,
      kind,
      statusLabel: label,
      disabled: !["ready", "stale"].includes(kind) && !selected.includes(machine.id),
      isSelected: selected.includes(machine.id),
    };
  });
  const sig = JSON.stringify([
    selected,
    items.map((item) => [item.id, item.label, item.kind, item.disabled, item.isSelected]),
  ]);
  if (sig === currentState.machineSelectSignature) return;
  currentState.machineSelectSignature = sig;

  select.replaceChildren(
    SimjectureI18n.bindText(new Option("", ""), () =>
      SimjectureI18n.t("ui.this-host-existing-local-launcher"),
    ) as HTMLOptionElement,
  );
  for (const item of items) {
    const option = SimjectureI18n.bindText(new Option("", item.id), () =>
      `${item.label} · ${String(item.statusLabel).toLowerCase()}`,
    ) as HTMLOptionElement;
    option.disabled = item.disabled;
    option.selected = item.isSelected;
    select.add(option);
  }
  // Keep saved workers selectable, even while the catalogue is unavailable.
  for (const id of selected) {
    if (!id || items.some((item) => item.id === id)) continue;
    const missing = new Option("", id);
    SimjectureI18n.bindText(missing, () =>
      SimjectureI18n.t("workspace.brief.unavailableWorker", { id }),
    );
    missing.selected = true;
    select.add(missing);
  }
  if (select.options[0]) select.options[0].selected = !selected.some(Boolean);
}

export async function assistMachine(machine: MachineDescriptor): Promise<void> {
  const request = await api<{ project: string; prompt: string }>("prepare-machine-chat", {
    id: machine.id,
  });
  await h.reloadProjects();
  if (!(await h.openProject(request.project))) return;
  h.mode("interactive");
  const chatInput = $<HTMLTextAreaElement>("chat-input");
  if (chatInput) {
    chatInput.value = request.prompt;
    globalThis.WorkspaceComposer?.update("chat-input");
    chatInput.focus();
  }
  toast(SimjectureI18n.message("ui.setup-conversation-ready-choose-your-agent-and-send-the-request"));
}

interface MachineJobEntry {
  id: string;
  status: string;
  created_at?: number;
  assigned_gpu_ids?: string[];
}

export async function showMachineJobs(machine: MachineDescriptor): Promise<void> {
  const seq = ++machineJobsSeq;
  machineJobsController?.abort();
  const controller = new AbortController();
  machineJobsController = controller;

  let status: { jobs?: MachineJobEntry[] };
  try {
    status = await api<{ jobs?: MachineJobEntry[] }>(
      `machine-jobs?id=${encodeURIComponent(machine.id)}`,
      undefined,
      { signal: controller.signal },
    );
  } catch (error) {
    if (isAbortError(error)) return;
    throw error;
  }
  if (seq !== machineJobsSeq) return;

  const panel = $("machine-jobs-panel");
  if (!panel) return;
  panel.hidden = false;
  const titleEl = $("machine-jobs-title");
  if (titleEl) {
    SimjectureI18n.bindText(titleEl, () =>
      SimjectureI18n.t("ui.jobs", { p0: machine.label || machine.id }),
    );
  }
  const reportEl = $("machine-jobs-report");
  if (reportEl) SimjectureI18n.content(reportEl, JSON.stringify(status, null, 2));
  const list = $("machine-jobs-list");
  const controls = $("machine-job-controls");
  list?.replaceChildren();
  controls?.replaceChildren();
  const jobs = [...(status.jobs || [])].sort((a, b) => (b.created_at || 0) - (a.created_at || 0));
  for (const job of jobs.slice(0, 15)) {
    const row = el("div", undefined, "machine-job-row");
    row.append(
      el("code", job.id.slice(-12)),
      el(
        "span",
        SimjectureI18n.live(() =>
          SimjectureI18n.label(job.status, String(job.status || "").replaceAll("_", " ")),
        ),
      ),
    );
    if (["staging", "queued", "running", "cancelling"].includes(job.status)) {
      const stop = el(
        "button",
        SimjectureI18n.live(() =>
          job.status === "cancelling" ? SimjectureI18n.t("ui.stopping") : SimjectureI18n.t("ui.cancel"),
        ),
        "quiet",
      );
      stop.type = "button";
      stop.disabled = ws().readonly;
      stop.onclick = () =>
        action(stop, async () => {
          await api("cancel-machine-job", { id: machine.id, job: job.id });
          await showMachineJobs(machine);
        });
      row.append(stop);
    } else {
      row.append(
        el("span", job.assigned_gpu_ids?.length ? `GPU ${job.assigned_gpu_ids.join(",")}` : "CPU"),
      );
    }
    list?.append(row);
  }
  if (!jobs.length) {
    list?.append(el("p", SimjectureI18n.message("ui.no-experiments-on-this-worker-yet"), "field-help"));
  }
  scrollIntoViewSafe(panel, { block: "nearest" });
}

interface MachinesResponse {
  machines: MachineRecord[];
  local_defaults?: Record<string, unknown>;
}

export function renderMachines(data: MachinesResponse): void {
  const currentState = ws();
  if (currentState.view !== "machines") return;
  const states = data.machines.map((r) => machineState(r)[0]);
  const revision = JSON.stringify([data.machines, states, currentState.readonly]);
  if (revision === currentState.machineRevision) return;
  currentState.machineRevision = revision;

  const grid = $("machine-grid");
  if (!grid) return;
  const openDetails = new Set(
    Array.from(grid.querySelectorAll<HTMLElement>("details[open][data-key]")).map(
      (d) => d.dataset.key,
    ),
  );
  grid.replaceChildren();
  let online = 0;
  let gpus = 0;
  for (const record of data.machines) {
    const machine = record.machine;
    const config = machine.config || {};
    const gpuIds = config.gpu_ids || [];
    const [kind, label] = machineState(record);
    const live = record.availability;
    if (kind === "ready") online += 1;
    gpus += gpuIds.length;

    const card = el("article", undefined, "execution-machine");
    card.dataset.machine = machine.id;
    const top = el("div", undefined, "machine-card-top");
    const heading = el("div", undefined, "machine-card-name");
    heading.append(
      el("h2", machine.label || machine.id),
      el("div", machineAddress(machine), "machine-address-line"),
    );
    top.append(machineGlyph(), heading, el("span", label, `machine-status ${kind}`));
    card.append(top);

    const resources = el("div", undefined, "machine-resources");
    const ramGb = Number.isFinite(Number(config.memory_mb))
      ? `${+(Number(config.memory_mb) / 1024).toFixed(1)} GB`
      : "0 GB";
    const metricRows: Array<[unknown, unknown]> = [
      [config.cpus ?? 0, SimjectureI18n.message("ui.cpu-cores")],
      [ramGb, SimjectureI18n.message("ui.ram-budget")],
      [gpuIds.length, SimjectureI18n.message("ui.gpus")],
    ];
    for (const [value, title] of metricRows) {
      const metric = el("div", undefined, "machine-resource");
      metric.append(el("strong", String(value)), el("span", title));
      resources.append(metric);
    }
    card.append(resources);

    const instruments = el("div", undefined, "machine-instruments");
    for (const name of Object.keys(record.probe?.capabilities || {})) {
      const title = name.startsWith("flash")
        ? "FLASH"
        : name.startsWith("warpx")
          ? `WarpX${name.includes("cuda") ? " · CUDA" : ""}`
          : name;
      const pill = el("span", title, "machine-instrument");
      SimjectureI18n.attribute(pill, "title", () => name);
      instruments.append(pill);
    }
    if (!instruments.children.length) {
      instruments.append(
        el("span", SimjectureI18n.message("ui.your-agent-can-prepare-scientific-tools"), "no-instruments"),
      );
    }
    card.append(instruments);

    const runtime = el("div", undefined, "machine-runtime");
    const backend = SimjectureI18n.live(() =>
      config.execution_backend === "process-cooperative"
        ? SimjectureI18n.t("ui.native-process")
        : config.execution_backend === "proot-cooperative"
          ? SimjectureI18n.t("ui.cooperative-runtime")
          : SimjectureI18n.t("ui.linux-sandbox"),
    );
    const active = live?.active_jobs || 0;
    runtime.append(
      el(
        "span",
        SimjectureI18n.live(() =>
          SimjectureI18n.t("ui.jobs-2", { p0: String(backend), p1: active, p2: config.max_jobs ?? 0 }),
        ),
      ),
    );
    const stamp = el(
      "span",
      SimjectureI18n.live(() =>
        live?.checked_at
          ? formatLiveIdleSince(live.checked_at)
          : SimjectureI18n.t("ui.awaiting-first-check"),
      ),
    );
    if (typeof live?.checked_at === "number" && Number.isFinite(live.checked_at)) {
      const checkedAt = live.checked_at;
      stamp.dataset.idleSince = String(checkedAt);
      SimjectureI18n.attribute(stamp, "title", () =>
        SimjectureI18n.t("ui.last-checked-ms", {
          p0: new Date(checkedAt * 1000).toLocaleString(SimjectureI18n.getLanguage()),
          p1: live.latency_ms ?? "?",
        }),
      );
    }
    runtime.append(stamp);
    card.append(runtime);

    if (kind === "preparing") {
      card.append(
        el(
          "p",
          SimjectureI18n.live(
            () =>
              SimjectureI18n.label(record.preparation?.phase) ||
              SimjectureI18n.t("ui.detecting-hardware-and-preparing-the-worker"),
          ),
          "machine-note",
        ),
      );
    }
    const errText =
      kind === "offline"
        ? live?.error
        : record.preparation?.status === "failed"
          ? record.preparation.error
          : record.error;
    if (errText) {
      const note = el("details", undefined, "machine-note");
      note.dataset.key = `machine-error-${machine.id}`;
      note.open = openDetails.has(note.dataset.key);
      note.append(
        el(
          "summary",
          SimjectureI18n.live(() =>
            kind === "offline"
              ? SimjectureI18n.t("ui.connection-unavailable-details")
              : SimjectureI18n.t("ui.setup-needs-attention-details"),
          ),
        ),
        el("pre", errText),
      );
      card.append(note);
    }
    const actions = el("div", undefined, "machine-card-bottom");
    const jobsBtn = el("button", SimjectureI18n.message("ui.jobs-3"), "secondary");
    jobsBtn.type = "button";
    jobsBtn.disabled = kind !== "ready" && kind !== "stale";
    jobsBtn.onclick = () => action(jobsBtn, () => showMachineJobs(machine));
    actions.append(jobsBtn);
    if (kind === "setup_needed") {
      const prepareBtn = el("button", SimjectureI18n.message("ui.prepare-worker"), "secondary");
      prepareBtn.type = "button";
      prepareBtn.disabled = currentState.readonly;
      prepareBtn.onclick = () =>
        action(prepareBtn, async () => {
          await api("prepare-machine", { id: machine.id });
          await refreshMachines();
        });
      actions.append(prepareBtn);
    }
    const agentBtn = el("button", SimjectureI18n.message("ui.prepare-with-agent"), "quiet");
    agentBtn.type = "button";
    agentBtn.disabled = currentState.readonly || kind === "preparing";
    agentBtn.onclick = () => action(agentBtn, () => assistMachine(machine));
    actions.append(agentBtn);
    const editBtn = el("button", SimjectureI18n.message("ui.settings"), "quiet settings-button");
    editBtn.type = "button";
    editBtn.disabled = currentState.readonly;
    editBtn.onclick = () => fillMachine(machine, Boolean(record.has_password));
    actions.append(editBtn);
    card.append(actions);

    if (record.preparation?.log) {
      const log = el("details", undefined, "machine-note");
      log.dataset.key = `machine-log-${machine.id}`;
      log.open = openDetails.has(log.dataset.key);
      log.append(
        el("summary", SimjectureI18n.message("ui.setup-log")),
        el("pre", record.preparation.log),
      );
      card.append(log);
    }
    grid.append(card);
  }
  const summary = $("machine-summary");
  if (summary) {
    summary.replaceChildren();
    const summaryRows: Array<[number, unknown]> = [
      [data.machines.length, SimjectureI18n.message("ui.machine-count-label")],
      [online, SimjectureI18n.message("ui.online-count-label")],
      [gpus, SimjectureI18n.message("ui.gpu-count-label")],
    ];
    for (const [count, text] of summaryRows) {
      const item = el("span");
      item.append(el("strong", String(count)), el("span", text));
      summary.append(item);
    }
  }
  if (!data.machines.length) {
    const empty = el("div", undefined, "machine-empty");
    empty.append(
      el("h2", SimjectureI18n.message("ui.your-first-machine-is-one-connection-away")),
      el("p", SimjectureI18n.message("ui.add-an-ssh-address-or-use-this-computer-to-get-started")),
    );
    grid.append(empty);
  }
}

export async function refreshMachines(signal?: AbortSignal): Promise<void> {
  const data = await api<MachinesResponse>("machines", undefined, { signal });
  const currentState = ws();
  currentState.machines = data.machines;
  currentState.localMachineDefaults = data.local_defaults || null;
  renderMachineSelection();
  renderMachines(data);
  for (const id of ["add-machine", "register-local-worker", "refresh-machines"]) {
    const btn = $<HTMLButtonElement>(id);
    if (btn) btn.disabled = currentState.readonly;
  }
}

export function initMachinesUi(): void {
  workspaceHooks.renderMachineSelection = renderMachineSelection;
  workspaceHooks.refreshMachines = refreshMachines;

  const dialog = $<HTMLDialogElement>("machine-dialog");
  if (dialog) {
    let pointerDownOnBackdrop = false;
    dialog.addEventListener("pointerdown", (e) => {
      pointerDownOnBackdrop = e.target === dialog;
    });
    dialog.addEventListener("click", (e) => {
      if (pointerDownOnBackdrop && e.target === dialog) {
        const r = dialog.getBoundingClientRect();
        if (e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom) {
          dialog.close();
        }
      }
      pointerDownOnBackdrop = false;
    });
    dialog.addEventListener("close", () => {
      const pw = $<HTMLInputElement>("machine-password");
      if (pw) pw.value = "";
      ws().editMachine = null;
    });
  }

  const kindSelect = $<HTMLSelectElement>("machine-kind");
  if (kindSelect) kindSelect.onchange = updateMachineKind;
  const addBtn = $("add-machine");
  if (addBtn) addBtn.onclick = () => fillMachine();
  for (const id of ["close-machine-editor", "cancel-machine-editor"]) {
    const btn = $(id);
    if (btn) btn.onclick = () => $<HTMLDialogElement>("machine-dialog")?.close();
  }
  const closeJobs = $("close-machine-jobs");
  if (closeJobs) {
    closeJobs.onclick = () => {
      const panel = $("machine-jobs-panel");
      if (panel) panel.hidden = true;
    };
  }

  const regLocal = $<HTMLButtonElement>("register-local-worker");
  if (regLocal) {
    regLocal.onclick = () =>
      action(regLocal, async () => {
        const defaults = ws().localMachineDefaults;
        if (!defaults) return;
        const saved = await api<{ machine: { id: string } }>("save-machine", defaults);
        await api("prepare-machine", { id: saved.machine.id });
        await refreshMachines();
      });
  }

  const refreshBtn = $<HTMLButtonElement>("refresh-machines");
  if (refreshBtn) {
    refreshBtn.onclick = () =>
      action(refreshBtn, async () => {
        const results = await Promise.allSettled(
          ws().machines.map((r) => api("refresh-machine", { id: r.machine.id })),
        );
        await refreshMachines();
        const failed = results.find((r) => r.status === "rejected") as
          | PromiseRejectedResult
          | undefined;
        if (failed) {
          toast(
            failed.reason instanceof Error ? failed.reason.message : String(failed.reason),
            true,
          );
        }
      });
  }

  const form = $<HTMLFormElement>("machine-form");
  if (form) {
    form.onsubmit = async (e) => {
      e.preventDefault();
      const button =
        (e.submitter as HTMLButtonElement | null) || $<HTMLButtonElement>("save-machine");
      if (!button || button.disabled || ws().readonly) return;
      button.disabled = true;
      const errEl = $("machine-form-error");
      if (errEl) errEl.hidden = true;
      try {
        const previous = ws().editMachine;
        const fields: Record<string, unknown> = {
          execution_backend: $<HTMLSelectElement>("machine-execution")?.value || "auto",
          capabilities: ($<HTMLTextAreaElement>("machine-capabilities")?.value || "")
            .split("\n")
            .map((s) => s.trim())
            .filter(Boolean),
        };
        for (const [key, id] of [
          ["root", "machine-root"],
          ["run_as", "machine-run-as"],
        ] as const) {
          const val = ($<HTMLInputElement>(id)?.value || "").trim();
          if (val) fields[key] = val;
        }
        for (const [key, id] of [
          ["cpus", "machine-cpus"],
          ["memory_mb", "machine-memory"],
          ["max_jobs", "machine-max-jobs"],
        ] as const) {
          const raw = $<HTMLInputElement>(id)?.value || "";
          if (raw) fields[key] = Number(raw);
          else if (previous) fields[key] = null;
        }
        const devices = ($<HTMLInputElement>("machine-gpus")?.value || "").trim();
        if (devices) {
          fields.gpu_ids =
            devices.toLowerCase() === "none"
              ? []
              : devices
                  .split(",")
                  .map((s) => s.trim())
                  .filter(Boolean);
        } else if (previous) {
          fields.gpu_ids = null;
        }
        const labelVal = ($<HTMLInputElement>("machine-label-input")?.value || "").trim();
        const idVal = ($<HTMLInputElement>("machine-id")?.value || "").trim();
        const addressVal = ($<HTMLInputElement>("machine-address")?.value || "").trim();
        const passwordVal = $<HTMLInputElement>("machine-password")?.value || "";
        const kindVal = $<HTMLSelectElement>("machine-kind")?.value || "ssh";
        let payload: Record<string, unknown>;
        if (kindVal === "local") {
          // i18n-technical-start: default machine name in request payload
          const defaultLabel = "This computer";
          // i18n-technical-end
          const config: Record<string, unknown> = { ...previous?.config, ...fields };
          delete config.root;
          delete config.run_as;
          if (config.execution_backend === "auto") config.execution_backend = "bubblewrap";
          payload = {
            ...(previous || {}),
            id: idVal || "local",
            kind: "local",
            label: labelVal || defaultLabel,
            root: fields.root,
            python: $<HTMLInputElement>("machine-python")?.value || "python3",
            config,
          };
        } else if (previous && !previous.automatic_setup) {
          const config: Record<string, unknown> = { ...previous.config, ...fields };
          delete config.root;
          delete config.run_as;
          if (config.execution_backend === "auto") {
            config.execution_backend = previous.config?.execution_backend;
          }
          payload = {
            ...previous,
            label: labelVal || "",
            root: fields.root || previous.root,
            run_as: fields.run_as || previous.run_as,
            config,
            address: addressVal,
            overrides: undefined,
          };
        } else {
          payload = { address: addressVal, overrides: fields };
        }
        if (idVal) payload.id = idVal;
        if (labelVal) payload.label = labelVal;
        for (const [key, id] of [
          ["identity_file", "machine-identity"],
          ["known_hosts", "machine-known-hosts"],
        ] as const) {
          const val = ($<HTMLInputElement>(id)?.value || "").trim();
          if (val) payload[key] = val;
          else if (previous) payload[key] = null;
        }
        if (passwordVal) payload.password = passwordVal;
        const saved = await api<{ machine: { id: string }; preparation?: { status?: string } }>(
          "save-machine",
          payload,
        );
        if (payload.kind === "local") {
          await api("prepare-machine", { id: saved.machine.id });
        }
        const pwInput = $<HTMLInputElement>("machine-password");
        if (pwInput) pwInput.value = "";
        $<HTMLDialogElement>("machine-dialog")?.close();
        ws().editMachine = null;
        await refreshMachines();
        toast(
          SimjectureI18n.live(() =>
            saved.preparation?.status === "working"
              ? SimjectureI18n.t("ui.connected-preparing-the-worker-in-the-background")
              : SimjectureI18n.t("ui.machine-settings-saved"),
          ),
        );
      } catch (error) {
        if (errEl) {
          SimjectureI18n.content(errEl, error instanceof Error ? error.message : String(error));
          errEl.hidden = false;
        }
      } finally {
        button.disabled = ws().readonly;
      }
    };
  }
}
