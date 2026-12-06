import {
  activeDocument,
  activeState,
  getEl,
  monitorApi,
  option,
  showToast,
  type BootstrapBackendOption,
  type BootstrapDefaults,
  type MonitorBootstrap,
} from "./state.ts";

let refreshCampaignsCb: () => Promise<void> = async () => {};
let activateCampaignCb: (
  token: string,
  opts?: { history?: boolean; forceReset?: boolean; renderPicker?: boolean },
) => Promise<void> = async () => {};

export function setLaunchCallbacks(callbacks: {
  refreshCampaigns: () => Promise<void>;
  activateCampaign: (
    token: string,
    opts?: { history?: boolean; forceReset?: boolean; renderPicker?: boolean },
  ) => Promise<void>;
}): void {
  refreshCampaignsCb = callbacks.refreshCampaigns;
  activateCampaignCb = callbacks.activateCampaign;
}

// i18n-technical-start: backend identifiers and provider brand labels
const KNOWN_BACKEND_LABELS: Record<string, string> = {
  "codex-glm": "Codex GLM",
  codex: "Codex",
  grok: "Grok",
  agy: "AGY",
  claude: "Claude",
  gemini: "Gemini",
  builtin: "Builtin",
};

function normalizeBackends(
  raw: Array<string | BootstrapBackendOption> | undefined,
): BootstrapBackendOption[] {
  if (!Array.isArray(raw)) return [];
  const result: BootstrapBackendOption[] = [];
  for (const item of raw) {
    if (typeof item === "string" && item.trim()) {
      result.push({ id: item.trim(), label: KNOWN_BACKEND_LABELS[item.trim()] || item.trim() });
    } else if (item && typeof item === "object" && typeof item.id === "string" && item.id.trim()) {
      const id = item.id.trim();
      result.push({ id, label: item.label || KNOWN_BACKEND_LABELS[id] || id });
    }
  }
  return result;
}
// i18n-technical-end

export function syncBackendOptions(
  select: HTMLSelectElement | null,
  defaults: BootstrapDefaults,
): void {
  if (!select) return;
  const existing = new Set(Array.from(select.options || []).map((opt) => opt.value));
  for (const entry of defaults.backends) {
    if (!existing.has(entry.id)) {
      select.append(option(entry.id, entry.label || KNOWN_BACKEND_LABELS[entry.id] || entry.id));
      existing.add(entry.id);
    }
  }
  if (defaults.backend && !existing.has(defaults.backend)) {
    select.append(
      option(defaults.backend, KNOWN_BACKEND_LABELS[defaults.backend] || defaults.backend),
    );
  }
}

export function updateLaunchRoute(): void {
  const backend = getEl<HTMLSelectElement>("launch-backend");
  const model = getEl<HTMLInputElement>("launch-model");
  if (!backend || !model) return;
  model.required = backend.value !== "codex-glm";
  SimjectureI18n.attribute(model, "placeholder", () =>
    backend.value === "codex-glm"
      ? SimjectureI18n.t("ui.model-default", { p0: "glm-5.3" })
      : SimjectureI18n.t("ui.enter-the-backend-model-id"),
  );
}

export function applyBootstrapLaunchDefaults(bootstrap: MonitorBootstrap): void {
  const st = activeState();
  st.bootstrapDefaults = {
    backend: bootstrap.default_backend || "codex-glm",
    model: bootstrap.default_model || "",
    execution_backend: bootstrap.default_execution_backend || "bubblewrap",
    capabilities: bootstrap.default_capabilities || "",
    backends: normalizeBackends(bootstrap.backends),
  };
  applyDefaultsToFormInputs();
}

function applyDefaultsToFormInputs(): void {
  const defaults = activeState().bootstrapDefaults;
  const execBackend = getEl<HTMLSelectElement>("launch-execution-backend");
  const backend = getEl<HTMLSelectElement>("launch-backend");
  const model = getEl<HTMLInputElement>("launch-model");
  const capInput = activeDocument().querySelector<HTMLInputElement>(
    '[name="capability_directory"]',
  );
  if (execBackend) execBackend.value = defaults.execution_backend || "bubblewrap";
  if (backend) {
    syncBackendOptions(backend, defaults);
    backend.value = defaults.backend || "codex-glm";
  }
  if (model) model.value = defaults.model || "";
  if (capInput) capInput.value = defaults.capabilities || "";
  updateLaunchRoute();
}

export function resetLaunchForm(): void {
  const form = getEl<HTMLFormElement>("new-run-form");
  form?.reset();
  applyDefaultsToFormInputs();
  const swarmEnabled = getEl<HTMLInputElement>("launch-swarm-enabled");
  const maxSwarm = getEl<HTMLInputElement>("launch-max-swarm-workers");
  if (maxSwarm) {
    maxSwarm.disabled = swarmEnabled ? !swarmEnabled.checked : false;
  }
}

export function openNewRunDialog(): void {
  const st = activeState();
  if (!st.allowMutations) return;
  const errEl = getEl("new-run-error");
  if (errEl) {
    errEl.textContent = "";
    errEl.hidden = true;
  }
  const dialog = getEl<HTMLDialogElement>("new-run-dialog");
  const form = getEl<HTMLFormElement>("new-run-form");
  dialog?.showModal();
  const hypothesis = form?.elements.namedItem("hypothesis") as HTMLElement | null;
  hypothesis?.focus();
}

export function closeNewRunDialog(): void {
  if (activeState().launchSubmitting) return;
  getEl<HTMLDialogElement>("new-run-dialog")?.close();
}

export function bindLaunchDialogEvents(): void {
  getEl("new-run-button")?.addEventListener("click", openNewRunDialog);
  getEl("empty-new-run")?.addEventListener("click", openNewRunDialog);
  getEl("close-dialog")?.addEventListener("click", closeNewRunDialog);
  getEl("cancel-dialog")?.addEventListener("click", closeNewRunDialog);
  getEl<HTMLFormElement>("new-run-form")?.addEventListener("submit", launchCampaign);
  getEl<HTMLDialogElement>("new-run-dialog")?.addEventListener("cancel", (event) => {
    if (activeState().launchSubmitting) event.preventDefault();
  });
  const backend = getEl<HTMLSelectElement>("launch-backend");
  backend?.addEventListener("change", updateLaunchRoute);
  const swarmEnabledCheck = getEl<HTMLInputElement>("launch-swarm-enabled");
  const maxSwarmField = getEl<HTMLInputElement>("launch-max-swarm-workers");
  if (swarmEnabledCheck && maxSwarmField) {
    swarmEnabledCheck.addEventListener("change", () => {
      maxSwarmField.disabled = !swarmEnabledCheck.checked;
      if (!swarmEnabledCheck.checked) maxSwarmField.value = "";
    });
  }
  updateLaunchRoute();
}

export async function launchCampaign(event: Event): Promise<void> {
  event.preventDefault();
  const st = activeState();
  if (st.launchSubmitting) return;
  const formEl = getEl<HTMLFormElement>("new-run-form");
  if (!formEl) return;
  const form = new FormData(formEl);
  const payload: Record<string, unknown> = {
    mode: form.get("mode"),
    backend: form.get("backend"),
    model: form.get("model") || null,
    execution_backend: form.get("execution_backend") || "bubblewrap",
    capability_directory: form.get("capability_directory") || null,
    hypothesis: form.get("hypothesis"),
    instruction: form.get("instruction") || null,
    campaign_id: form.get("campaign_id") || null,
    max_wall_seconds: Number(form.get("max_wall_seconds")),
    max_command_seconds: Number(form.get("max_command_seconds")),
  };
  const solverDev = getEl<HTMLSelectElement>("launch-solver-development");
  if (payload.mode === "minimal" && solverDev) {
    payload.allow_solver_development = solverDev.value === "allow";
  }
  const swarmEnabledInput = getEl<HTMLInputElement>("launch-swarm-enabled");
  const maxSwarmInput = getEl<HTMLInputElement>("launch-max-swarm-workers");
  if (swarmEnabledInput && !swarmEnabledInput.checked) {
    payload.swarm_enabled = false;
  } else if (maxSwarmInput && maxSwarmInput.value.trim() !== "") {
    payload.swarm_enabled = true;
    payload.max_swarm_workers = Number(maxSwarmInput.value);
  }

  const launchBtn = getEl<HTMLButtonElement>("launch-button");
  const cancelBtn = getEl<HTMLButtonElement>("cancel-dialog");
  const closeBtn = getEl<HTMLButtonElement>("close-dialog");
  const errEl = getEl("new-run-error");
  st.launchSubmitting = true;
  if (launchBtn) {
    launchBtn.disabled = true;
    SimjectureI18n.bindText(launchBtn, () => SimjectureI18n.t("ui.launching"));
  }
  if (cancelBtn) cancelBtn.disabled = true;
  if (closeBtn) closeBtn.disabled = true;
  if (errEl) errEl.hidden = true;

  let result: { campaign: string; campaign_id: string };
  try {
    result = await monitorApi<{ campaign: string; campaign_id: string }>("/api/campaigns", {
      method: "POST",
      body: payload,
    });
  } catch (error) {
    const message = error instanceof Error ? error.message : String(error);
    if (errEl) {
      SimjectureI18n.content(errEl, message);
      errEl.hidden = false;
    }
    st.launchSubmitting = false;
    if (launchBtn) {
      launchBtn.disabled = false;
      SimjectureI18n.bindText(launchBtn, () => SimjectureI18n.t("ui.launch-campaign"));
    }
    if (cancelBtn) cancelBtn.disabled = false;
    if (closeBtn) closeBtn.disabled = false;
    return;
  }

  resetLaunchForm();
  st.launchSubmitting = false;
  if (launchBtn) {
    launchBtn.disabled = false;
    SimjectureI18n.bindText(launchBtn, () => SimjectureI18n.t("ui.launch-campaign"));
  }
  if (cancelBtn) cancelBtn.disabled = false;
  if (closeBtn) closeBtn.disabled = false;
  closeNewRunDialog();

  try {
    await refreshCampaignsCb();
    await activateCampaignCb(result.campaign, {
      history: true,
      forceReset: true,
      renderPicker: true,
    });
    showToast(
      SimjectureI18n.live(() => SimjectureI18n.t("ui.launched", { p0: result.campaign_id })),
    );
  } catch (error) {
    showToast(error instanceof Error ? error.message : String(error), true);
  }
}
