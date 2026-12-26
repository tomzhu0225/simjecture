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
let showPreviews = false;
let updateCheckId = 0;
let checkingUpdates = false;
// i18n-technical-start: fixed GitHub release URL, version patterns and storage keys
const RELEASE_URL = "https://github.com/tomzhu0225/simjecture/releases/tag/v";
const STABLE_VERSION = /^\d+\.\d+\.\d+$/;
const PREVIEW_VERSION = /^\d+\.\d+\.\d+rc[1-9]\d*$/;
const UPDATE_DISMISS_STORAGE_KEY = "simjecture-update-dismissed";
const PREVIEW_STORAGE_KEY = "simjecture-show-preview-updates";
// i18n-technical-end

function setReleaseLink(id: string, raw: unknown, version: string): void {
  const link = $<HTMLAnchorElement>(id);
  if (!link) return;
  const valid = STABLE_VERSION.test(version) || PREVIEW_VERSION.test(version);
  if (valid && raw === RELEASE_URL + version) {
    link.href = raw;
    link.hidden = false;
  } else {
    link.removeAttribute("href");
    link.hidden = true;
  }
}

function offeredPreview(): string {
  const offer = ws().updateInfo?.preview;
  if (!showPreviews || checkingUpdates || offer?.status !== "update_available") return "";
  return offer.version && PREVIEW_VERSION.test(offer.version) ? offer.version : "";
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
  confirmedPreview?: string,
): Promise<UpdateJobStatus | null> {
  const currentState = ws();
  if (isHosted() || currentState.readonly || updateBusy() || checkingUpdates) return null;
  const selected = confirmedPreview !== undefined
    ? confirmedPreview && confirmedPreview === offeredPreview()
    : currentState.updateInfo?.update_available;
  if (!selected) return null;
  const previousToken = currentState.token || "";
  const previousJob = currentState.updateJob;
  let started: UpdateJobStatus | null = null;
  await action(trigger, async () => {
    try {
      localStorage.removeItem(UPDATE_DISMISS_STORAGE_KEY);
    } catch {
      // Ignore storage errors.
    }
    currentState.updateJob = { state: "running", target_version: confirmedPreview };
    renderUpdateUi();
    try {
      const payload = confirmedPreview ? { channel: "preview", confirm_version: confirmedPreview } : {};
      started = await api<UpdateJobStatus>("update-apply", payload);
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

function reviewPreview(version: string): void {
  const dialog = $<HTMLDialogElement>("preview-update-dialog");
  const title = $("preview-update-title");
  const impact = $("preview-update-impact");
  const confirm = $<HTMLButtonElement>("confirm-preview-update");
  const cancel = $<HTMLButtonElement>("cancel-preview-update");
  if (!dialog || !confirm || !cancel || !title || !impact) return;
  if (!version || ws().readonly || isHosted() || updateBusy() || version !== offeredPreview()) return;
  const current = ws().updateInfo?.current_version || ws().appVersion;
  SimjectureI18n.text(title, "workspace.update.previewQuestion", { version });
  SimjectureI18n.text(impact, "workspace.update.previewImpact", { current });
  SimjectureI18n.text(confirm, "workspace.update.installPreview", { version });
  cancel.onclick = () => dialog.close();
  confirm.disabled = false;
  confirm.onclick = () => {
    if (!dialog.open) return;
    dialog.close();
    void applyWorkspaceUpdate(confirm, version);
  };
  dialog.showModal();
}

function bindUpdateButton(
  btn: HTMLButtonElement | null,
  visible: boolean,
  previewVersion = "",
): void {
  if (!btn) return;
  const busy = updateBusy();
  btn.hidden = !visible;
  btn.disabled = busy || checkingUpdates || ws().readonly;
  if (previewVersion) btn.setAttribute("aria-haspopup", "dialog");
  else btn.removeAttribute("aria-haspopup");
  const stable = ws().updateInfo?.latest_version;
  SimjectureI18n.bindText(btn, () => {
    if (busy) return SimjectureI18n.t("workspace.update.updating");
    if (previewVersion) return SimjectureI18n.t("workspace.update.reviewPreview");
    if (stable && showPreviews && btn.id === "settings-apply-update") {
      return SimjectureI18n.t("workspace.update.updateStable", { version: stable });
    }
    return SimjectureI18n.t("workspace.update.updateNow");
  });
  btn.onclick = () => {
    if (previewVersion) reviewPreview(previewVersion);
    else void applyWorkspaceUpdate(btn);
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
    if (PREVIEW_VERSION.test(currentVer)) {
      return () => SimjectureI18n.t("workspace.update.latestStable", { version: target });
    }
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

function renderPreviewSettings(version: string, canInstall: boolean): void {
  const info = ws().updateInfo;
  const toggle = $<HTMLInputElement>("show-preview-updates");
  if (toggle) {
    toggle.checked = showPreviews;
    toggle.disabled = ws().readonly || updateBusy();
  }
  const offer = $("preview-offer");
  const result = $("preview-result");
  if (offer) offer.hidden = !version;
  if (result) {
    result.hidden = !showPreviews || !!version || !info || checkingUpdates
      || info.status === "disabled" || info.status === "unavailable";
    if (!result.hidden) {
      SimjectureI18n.bindText(result, () => {
        if (info?.preview?.status === "no_preview") return SimjectureI18n.t("workspace.update.noPreview");
        if (info?.preview?.status === "preparing") return SimjectureI18n.t("workspace.update.previewPreparing");
        return SimjectureI18n.t("workspace.update.previewUnavailable");
      });
    }
  }
  const label = $("preview-version");
  if (label) label.textContent = version ? `v${version}` : "";
  setReleaseLink("preview-release-link", info?.preview?.release_url, version);
  bindUpdateButton($("review-preview"), Boolean(version && canInstall), version);
  const dialog = $<HTMLDialogElement>("preview-update-dialog");
  if (dialog?.open && (!version || !canInstall || updateBusy())) dialog.close();
}

export function renderUpdateUi(): void {
  const currentState = ws();
  const hostedMode = isHosted();
  const noticeEl = $("update-notice");
  const updateResult = $("update-result");
  for (const row of [$("settings-version-row"), updateResult, $("settings-preview-row")]) {
    if (row) row.hidden = hostedMode;
  }
  if (hostedMode) {
    if (noticeEl) noticeEl.hidden = true;
    return;
  }
  const info = currentState.updateInfo;
  const job = currentState.updateJob;
  const currentVer = info?.current_version || currentState.appVersion || "";
  const busy = updateBusy();
  const jobActive = Boolean(job && job.state !== "idle" && job.state !== "up_to_date");
  const canInstall = !currentState.readonly && job?.state !== "succeeded" && job?.state !== "unconfirmed";
  const stable = info?.update_available ? info.latest_version || "" : "";
  const preview = offeredPreview();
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
    if (PREVIEW_VERSION.test(currentVer)) {
      versionCard.append(
        el("span", SimjectureI18n.message("workspace.update.experimental"), "experimental-badge"),
      );
    }
  }
  bindUpdateButton($("settings-apply-update"), canInstall && !!stable);
  renderPreviewSettings(preview, canInstall);
  const check = $<HTMLButtonElement>("check-update");
  if (check) check.disabled = busy || checkingUpdates;
  if (updateResult) {
    SimjectureI18n.bindText(updateResult, checkingUpdates && !jobActive
      ? () => SimjectureI18n.t("workspace.update.checking")
      : updateStatusText(info, job, currentVer));
  }
  if (!noticeEl) return;
  // An active job owns the notice. Otherwise stable updates always take priority.
  const latest = jobActive ? job?.target_version || stable : stable || preview;
  const experimental = PREVIEW_VERSION.test(latest);
  let dismissed = false;
  try {
    dismissed = Boolean(
      !jobActive && latest && localStorage.getItem(UPDATE_DISMISS_STORAGE_KEY) === latest,
    );
  } catch {
    // Ignore storage errors.
  }
  if ((!latest && !jobActive) || dismissed || (experimental && !showPreviews && !busy)) {
    noticeEl.hidden = true;
    return;
  }
  const titleEl = $("update-notice-title");
  if (titleEl) {
    SimjectureI18n.bindText(titleEl, () => {
      if (busy) return SimjectureI18n.t("workspace.update.updating");
      if (experimental) return SimjectureI18n.t("workspace.update.previewTitle", { version: latest });
      return SimjectureI18n.t("workspace.update.availableTitle", { version: latest });
    });
  }
  const msgEl = $("update-notice-message");
  if (msgEl) {
    SimjectureI18n.bindText(msgEl, experimental && !jobActive
      ? () => SimjectureI18n.t("workspace.update.previewRisk")
      : updateStatusText(info, job, currentVer));
  }
  const link = experimental ? info?.preview?.release_url : info?.release_url;
  setReleaseLink("update-release-link", link, latest);
  bindUpdateButton(
    $("apply-update"),
    canInstall && (experimental ? latest === preview : !!stable),
    experimental ? latest : "",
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
  if (isHosted() || updateBusy()) return null;
  const requestId = ++updateCheckId;
  const query = new URLSearchParams();
  if (force) query.set("force", "1");
  if (showPreviews) query.set("include_preview", "1");
  checkingUpdates = true;
  renderUpdateUi();
  try {
    const endpoint = query.size ? `update-check?${query}` : "update-check";
    const result = await api<UpdateCheckPayload>(endpoint);
    if (requestId !== updateCheckId) return null;
    if (force && ws().updateJob?.state === "unconfirmed") {
      const status = await api<UpdateJobStatus>("update-status");
      if (requestId !== updateCheckId) return null;
      ws().updateJob = status;
      if (updateBusy()) pollUpdateJobStatus(ws().token || "");
    } else if (ws().updateJob?.state === "failed" || ws().updateJob?.state === "up_to_date") {
      ws().updateJob = null;
    }
    ws().updateInfo = result;
    return result;
  } catch {
    if (requestId === updateCheckId) ws().updateInfo = { status: "unavailable" };
    return null;
  } finally {
    if (requestId === updateCheckId) {
      checkingUpdates = false;
      renderUpdateUi();
    }
  }
}

function initUpdateControls(): void {
  if (isHosted()) return;
  try {
    showPreviews = localStorage.getItem(PREVIEW_STORAGE_KEY) === "1";
    window.addEventListener("storage", (event) => {
      if (event.key !== PREVIEW_STORAGE_KEY && event.key !== null) return;
      const enabled = event.newValue === "1";
      if (showPreviews === enabled) return;
      showPreviews = enabled;
      if (updateBusy()) renderUpdateUi();
      else void checkForWorkspaceUpdate();
    });
  } catch {
    // Browser storage can be blocked. Keep the choice for this page only.
  }
  const toggle = $<HTMLInputElement>("show-preview-updates");
  if (toggle) {
    toggle.onchange = () => {
      showPreviews = toggle.checked;
      try {
        if (showPreviews) localStorage.setItem(PREVIEW_STORAGE_KEY, "1");
        else localStorage.removeItem(PREVIEW_STORAGE_KEY);
      } catch {
        // The in-memory preference still works.
      }
      void checkForWorkspaceUpdate(showPreviews);
    };
  }
  const check = $<HTMLButtonElement>("check-update");
  if (check) {
    check.onclick = () => {
      try {
        localStorage.removeItem(UPDATE_DISMISS_STORAGE_KEY);
      } catch {
        // Ignore storage errors.
      }
      void checkForWorkspaceUpdate(true);
    };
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

  initUpdateControls();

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
