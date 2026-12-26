import { renderComputerUseSettings } from "./computer-use.ts";
import {
  $,
  action,
  api,
  el,
  h,
  isHosted,
  toast,
  workspaceHooks,
  ws,
  type UpdateCheckPayload,
  type UpdateJobStatus,
  type WorkspaceSettingsDetail,
} from "./state.ts";

let apiFormDirty = false;
let updatePollTimer: ReturnType<typeof setTimeout> | null = null;
// i18n-technical-start: fixed GitHub release URL pattern and storage key
const SAFE_RELEASE_URL_RE =
  /^https:\/\/github\.com\/tomzhu0225\/simjecture\/releases\/tag\/v\d+\.\d+\.\d+$/;
const UPDATE_DISMISS_STORAGE_KEY = "simjecture-update-dismissed";
// i18n-technical-end

function safeReleaseUrl(raw: unknown): string | null {
  return typeof raw === "string" && SAFE_RELEASE_URL_RE.test(raw) ? raw : null;
}

function updateBusy(): boolean {
  const state = ws().updateJob?.state;
  return state === "running" || state === "restarting";
}

function reportTerminalStatus(status: UpdateJobStatus): void {
  if (status.state === "succeeded") {
    const version = status.target_version || ws().updateInfo?.latest_version || "";
    toast(SimjectureI18n.message("workspace.update.restartRequired", { version }));
  } else if (status.state === "up_to_date") {
    void checkForWorkspaceUpdate(true);
  } else if (status.state === "failed") {
    const error = status.error?.trim();
    toast(error
      ? SimjectureI18n.message("workspace.update.failed", { error })
      : SimjectureI18n.message("workspace.update.failedGeneric"), true);
  }
}

function pollUpdateJobStatus(previousToken: string): void {
  if (updatePollTimer !== null) clearTimeout(updatePollTimer);
  // Only a gap in contact (or an unconfirmed restart) has a deadline.
  // A healthy install can take longer than that.
  let lostSince: number | null = null;
  const tick = async (): Promise<void> => {
    updatePollTimer = null;
    try {
      const status = await api<UpdateJobStatus>("update-status");
      if (status.state !== "idle") {
        ws().updateJob = status;
        renderUpdateUi();
        if (!updateBusy()) {
          reportTerminalStatus(status);
          return;
        }
      }
      if (status.state === "running") {
        lostSince = null;
      } else {
        // A replacement server can already be idle by the next poll.
        lostSince ??= Date.now();
        const boot = await api<{ control_token?: string }>("bootstrap");
        if (boot.control_token && boot.control_token !== previousToken) {
          window.location.reload();
          return;
        }
      }
    } catch {
      // A lost status response can also occur during an ordinary installation.
      lostSince ??= Date.now();
    }
    if (lostSince !== null && Date.now() - lostSince >= 45_000) {
      ws().updateJob = { ...ws().updateJob, state: "unconfirmed" };
      renderUpdateUi();
      return;
    }
    updatePollTimer = setTimeout(() => void tick(), 1200);
  };
  updatePollTimer = setTimeout(() => void tick(), 800);
}

export async function applyWorkspaceUpdate(
  trigger: HTMLButtonElement | null = null,
): Promise<UpdateJobStatus | null> {
  const currentState = ws();
  if (isHosted() || currentState.readonly || updateBusy()) return null;
  const previousToken = currentState.token || "";
  const previousJob = currentState.updateJob;
  let started: UpdateJobStatus | null = null;
  await action(trigger, async () => {
    try {
      localStorage.removeItem(UPDATE_DISMISS_STORAGE_KEY);
    } catch {
      // Ignore storage errors.
    }
    currentState.updateJob = { state: "running" };
    renderUpdateUi();
    try {
      started = await api<UpdateJobStatus>("update-apply", {});
    } catch (error) {
      currentState.updateJob = previousJob;
      renderUpdateUi();
      throw error;
    }
    currentState.updateJob = started;
    renderUpdateUi();
    if (updateBusy()) pollUpdateJobStatus(previousToken);
    else reportTerminalStatus(started);
  }, updateBusy);
  return started;
}

function bindUpdateButton(
  btn: HTMLButtonElement | null,
  busy: boolean,
  visible: boolean,
  readonly: boolean,
): void {
  if (!btn) return;
  btn.hidden = !visible;
  btn.disabled = busy || readonly;
  SimjectureI18n.bindText(btn, () =>
    SimjectureI18n.t(busy ? "workspace.update.updating" : "workspace.update.updateNow"),
  );
  btn.onclick = () => {
    void applyWorkspaceUpdate(btn);
  };
}

function updateStatusText(
  info: UpdateCheckPayload | null,
  job: UpdateJobStatus | null,
  currentVer: string,
): () => string {
  const target = job?.target_version || info?.latest_version || "";
  if (job?.state === "unconfirmed") {
    return () => SimjectureI18n.t("workspace.update.unconfirmed");
  }
  if (job?.state === "running") {
    return () =>
      target
        ? SimjectureI18n.t("workspace.update.updatingMessage", { version: target })
        : SimjectureI18n.t("workspace.update.updating");
  }
  if (job?.state === "restarting") {
    return () => SimjectureI18n.t("workspace.update.restarting");
  }
  if (job?.state === "succeeded") {
    return () => SimjectureI18n.t("workspace.update.restartRequired", { version: target });
  }
  if (job?.state === "failed") {
    const err = job.error?.trim();
    return () =>
      err
        ? SimjectureI18n.t("workspace.update.failed", { error: err })
        : SimjectureI18n.t("workspace.update.failedGeneric");
  }
  if (info?.update_available && target) {
    return () => SimjectureI18n.t("workspace.update.availableMessage", { current: currentVer });
  }
  if (info?.status === "up_to_date" && target) {
    return () => SimjectureI18n.t("workspace.update.upToDate", { version: target });
  }
  if (info?.status === "disabled") {
    return () => SimjectureI18n.t("workspace.update.disabled");
  }
  if (info?.status === "unavailable") {
    return () => SimjectureI18n.t("workspace.update.unavailable");
  }
  return () => "";
}

export function renderUpdateUi(): void {
  const currentState = ws();
  const hostedMode = isHosted();
  const versionRow = $("settings-version-row");
  const noticeEl = $("update-notice");
  const updateResult = $("update-result");
  const settingsUpdateBtn = $<HTMLButtonElement>("settings-apply-update");
  if (hostedMode) {
    if (versionRow) versionRow.hidden = true;
    if (noticeEl) noticeEl.hidden = true;
    if (updateResult) updateResult.hidden = true;
    if (settingsUpdateBtn) settingsUpdateBtn.hidden = true;
    return;
  }
  if (versionRow) versionRow.hidden = false;
  if (updateResult) updateResult.hidden = false;
  const info = currentState.updateInfo;
  const job = currentState.updateJob;
  const currentVer = info?.current_version || currentState.appVersion || "";
  const latest = job?.target_version || info?.latest_version || "";
  const busy = updateBusy();
  const jobActive = Boolean(job && job.state !== "idle" && job.state !== "up_to_date");
  const canUpdate = Boolean(!currentState.readonly && (info?.update_available || jobActive)
    && job?.state !== "succeeded" && job?.state !== "unconfirmed");

  const versionCard = $("version-card");
  if (versionCard) {
    versionCard.replaceChildren(
      el(
        "strong",
        SimjectureI18n.live(() =>
          currentVer
            ? SimjectureI18n.t("workspace.update.currentLabel", { version: currentVer })
            : "Simjecture",
        ),
      ),
    );
  }
  bindUpdateButton(
    settingsUpdateBtn,
    busy,
    canUpdate,
    currentState.readonly,
  );
  if (updateResult && (info || jobActive)) {
    SimjectureI18n.bindText(updateResult, updateStatusText(info, job, currentVer));
  }
  if (!noticeEl) return;
  let dismissed = false;
  try {
    dismissed = Boolean(
      !jobActive && latest && localStorage.getItem(UPDATE_DISMISS_STORAGE_KEY) === latest,
    );
  } catch {
    // Ignore storage errors.
  }
  if ((!info?.update_available && !jobActive) || (!latest && !jobActive) || dismissed) {
    noticeEl.hidden = true;
    return;
  }
  const titleEl = $("update-notice-title");
  if (titleEl) {
    SimjectureI18n.bindText(titleEl, () =>
      busy
        ? SimjectureI18n.t("workspace.update.updating")
        : SimjectureI18n.t("workspace.update.availableTitle", { version: latest }),
    );
  }
  const msgEl = $("update-notice-message");
  if (msgEl) {
    SimjectureI18n.bindText(msgEl, updateStatusText(info, job, currentVer));
  }
  const linkEl = $<HTMLAnchorElement>("update-release-link");
  const safeUrl = safeReleaseUrl(info?.release_url);
  if (linkEl) {
    if (safeUrl) {
      linkEl.setAttribute("href", safeUrl);
      linkEl.hidden = false;
    } else {
      linkEl.removeAttribute("href");
      linkEl.hidden = true;
    }
  }
  bindUpdateButton(
    $<HTMLButtonElement>("apply-update"),
    busy,
    canUpdate,
    currentState.readonly,
  );
  const dismissBtn = $<HTMLButtonElement>("dismiss-update-notice");
  if (dismissBtn) {
    dismissBtn.hidden = busy;
    dismissBtn.onclick = () => {
      try {
        if (latest) localStorage.setItem(UPDATE_DISMISS_STORAGE_KEY, latest);
      } catch {
        // Ignore storage errors.
      }
      noticeEl.hidden = true;
    };
  }
  noticeEl.hidden = false;
}

export async function checkForWorkspaceUpdate(force = false): Promise<UpdateCheckPayload | null> {
  if (isHosted()) return null;
  try {
    const endpoint = force ? "update-check?force=1" : "update-check";
    const result = await api<UpdateCheckPayload>(endpoint);
    if (force && ws().updateJob?.state === "unconfirmed") {
      const status = await api<UpdateJobStatus>("update-status");
      ws().updateJob = status;
      if (updateBusy()) pollUpdateJobStatus(ws().token || "");
    }
    ws().updateInfo = result;
    renderUpdateUi();
    return result;
  } catch {
    return null;
  }
}

export function renderSettings({ preserveApiForm = false }: { preserveApiForm?: boolean } = {}): void {
  const currentState = ws();
  const hostedMode = isHosted();
  const s = currentState.settings;
  const baseUrlInput = $<HTMLInputElement>("base-url");
  const apiKeyInput = $<HTMLInputElement>("api-key");
  if (!preserveApiForm && !apiFormDirty) {
    if (baseUrlInput) baseUrlInput.value = s.base_url || "";
    if (apiKeyInput) apiKeyInput.value = "";
  }
  if (apiKeyInput) {
    SimjectureI18n.attribute(apiKeyInput, "placeholder", () =>
      s.has_key
        ? SimjectureI18n.t("ui.saved-leave-blank-to-keep-this-key")
        : SimjectureI18n.t("ui.api-key-optional-for-a-local-server"),
    );
  }
  const installed = (s.clis || []).filter((c) => c.path);
  const connBtn = $<HTMLButtonElement>("connection-button");
  if (connBtn) {
    connBtn.disabled = false;
    if (hostedMode) connBtn.hidden = true;
  }
  const connInd = $("connection-indicator");
  if (connInd) {
    SimjectureI18n.bindText(connInd, () =>
      installed.length
        ? SimjectureI18n.t("ui.cli-agents-detected", { p0: installed.length })
        : s.api_configured
          ? SimjectureI18n.t("ui.api-endpoint-saved")
          : SimjectureI18n.t("ui.choose-an-agent-in-your-project"),
    );
    connInd.classList.toggle("connected", Boolean(installed.length || s.api_configured));
  }
  const machineLabel = $("machine-label");
  if (machineLabel) {
    SimjectureI18n.bindText(machineLabel, () => s.machine || SimjectureI18n.t("ui.local-workspace"));
  }
  const machineCard = $("machine-card");
  if (machineCard) {
    machineCard.replaceChildren(
      el(
        "strong",
        SimjectureI18n.live(() => s.machine || SimjectureI18n.t("ui.this-machine")),
      ),
      el(
        "small",
        SimjectureI18n.live(() =>
          SimjectureI18n.t("ui.local-execution", { p0: s.platform || "Linux" }),
        ),
      ),
    );
  }
  const detected = $("detected-agents");
  if (detected) {
    detected.replaceChildren(
      ...(s.clis || []).filter((c) => c.path).map((c) => el("span", c.id, "cli-chip")),
    );
    if (!detected.children.length) {
      SimjectureI18n.bindText(detected, () =>
        SimjectureI18n.t("ui.no-supported-cli-agents-found-you-can-use-the-built-in-api-agent"),
      );
    }
  }
  const runtimeStatus = $("runtime-status");
  if (runtimeStatus) {
    runtimeStatus.hidden = Boolean(s.runtime_installed);
    if (!s.runtime_installed) {
      SimjectureI18n.bindText(runtimeStatus, () =>
        SimjectureI18n.t("ui.to-enable-the-built-in-api-agent-run-once-uv-sync-extra-workspace-in"),
      );
    }
  }
  const connResult = $("connection-result");
  if (connResult) {
    if (s.api_configured) {
      SimjectureI18n.bindText(connResult, () =>
        SimjectureI18n.t("ui.api-endpoint-saved-select-its-model-in-your-conversation"),
      );
    } else {
      SimjectureI18n.content(connResult, "");
    }
  }
  const steeringSelect = $<HTMLSelectElement>("setting-steering-mode");
  if (steeringSelect) {
    steeringSelect.value = s.steering_mode || "steer";
    steeringSelect.disabled = currentState.readonly || hostedMode;
  }
  renderComputerUseSettings();
  renderUpdateUi();
}

export function submitSettingsForm(e: { preventDefault(): void }): void {
  e.preventDefault();
  const saveBtn = $<HTMLButtonElement>("save-connection");
  void action(saveBtn, async () => {
    const connResult = $("connection-result");
    if (connResult) SimjectureI18n.text(connResult, "ui.saving-api-connection");
    const currentState = ws();
    try {
      currentState.settings = await api<WorkspaceSettingsDetail>("api-settings", {
        base_url: $<HTMLInputElement>("base-url")?.value ?? "",
        api_key: $<HTMLInputElement>("api-key")?.value ?? "",
      });
    } catch (error) {
      const msg = error instanceof Error ? error.message : String(error);
      if (connResult) SimjectureI18n.text(connResult, "ui.connection-not-saved", { p0: msg });
      throw error;
    }
    apiFormDirty = false;
    const apiKeyInput = $<HTMLInputElement>("api-key");
    if (apiKeyInput) apiKeyInput.value = "";
    renderSettings();
    toast(SimjectureI18n.message("ui.api-connection-saved-choose-its-model-in-a-conversation"));
    await h.renderAgent(undefined, "home");
    if (currentState.project) await h.renderAgent();
  });
}

// i18n-technical-start: provider preset base URLs
const PROVIDER_PRESET_URLS: Record<string, string> = {
  deepseek: "https://api.deepseek.com/v1",
  openrouter: "https://openrouter.ai/api/v1",
  local: "http://localhost:11434/v1",
};
// i18n-technical-end

export function initSettingsUi(): void {
  workspaceHooks.renderSettings = renderSettings;

  const baseUrlInput = $<HTMLInputElement>("base-url");
  const apiKeyInput = $<HTMLInputElement>("api-key");
  baseUrlInput?.addEventListener("input", () => {
    apiFormDirty = true;
  });
  apiKeyInput?.addEventListener("input", () => {
    apiFormDirty = true;
  });

  const providerPreset = $<HTMLSelectElement>("provider-preset");
  if (providerPreset) {
    providerPreset.onchange = () => {
      const url = PROVIDER_PRESET_URLS[providerPreset.value];
      if (url && baseUrlInput) {
        baseUrlInput.value = url;
        apiFormDirty = true;
      }
    };
  }

  const settingsForm = $<HTMLFormElement>("settings-form");
  if (settingsForm) {
    settingsForm.onsubmit = (e) => submitSettingsForm(e);
  }

  const checkMachine = $<HTMLButtonElement>("check-machine");
  if (checkMachine) {
    checkMachine.onclick = () =>
      action(checkMachine, async () => {
        const resultEl = $("machine-result");
        if (resultEl) {
          SimjectureI18n.bindText(resultEl, () =>
            SimjectureI18n.t("ui.checking-linux-experiment-execution"),
          );
        }
        const result = await api<{ available?: boolean; reason?: string; remedy?: string }>(
          "machine",
        );
        if (resultEl) {
          SimjectureI18n.bindText(resultEl, () =>
            result.available
              ? SimjectureI18n.t("ui.ready-recorded-experiments-can-run-in-the-linux-sandbox")
              : `${result.reason || ""} ${result.remedy || ""}`,
          );
        }
      });
  }

  const checkUpdate = $<HTMLButtonElement>("check-update");
  if (checkUpdate) {
    checkUpdate.onclick = () =>
      action(checkUpdate, async () => {
        const resultEl = $("update-result");
        if (resultEl) {
          SimjectureI18n.bindText(resultEl, () =>
            SimjectureI18n.t("workspace.update.checking"),
          );
        }
        try {
          localStorage.removeItem(UPDATE_DISMISS_STORAGE_KEY);
        } catch {
          // Ignore storage errors.
        }
        const info = await checkForWorkspaceUpdate(true);
        if (!info && resultEl) {
          SimjectureI18n.bindText(resultEl, () =>
            SimjectureI18n.t("workspace.update.unavailable"),
          );
        }
      });
  }

  const settingSteeringSelect = $<HTMLSelectElement>("setting-steering-mode");
  if (settingSteeringSelect) {
    settingSteeringSelect.onchange = () => {
      void action(settingSteeringSelect, async () => {
        const currentState = ws();
        currentState.settings = await api<WorkspaceSettingsDetail>("steering-settings", {
          steering_mode: settingSteeringSelect.value,
        });
        renderSettings({ preserveApiForm: true });
        if (currentState.project) window.WorkspaceSteering?.render(currentState.project);
        toast(SimjectureI18n.message("workspace.steering.settingSaved"));
      });
    };
  }
}
