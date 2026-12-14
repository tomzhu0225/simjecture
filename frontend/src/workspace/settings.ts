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
  type WorkspaceSettingsDetail,
} from "./state.ts";

let apiFormDirty = false;
// i18n-technical-start: fixed GitHub release URL pattern, storage key, and CLI command
const SAFE_RELEASE_URL_RE =
  /^https:\/\/github\.com\/tomzhu0225\/simjecture\/releases\/tag\/v\d+\.\d+\.\d+$/;
const UPDATE_DISMISS_STORAGE_KEY = "simjecture-update-dismissed";
const DEFAULT_UPDATE_CLI_CMD = "simjecture update";
// i18n-technical-end

function safeReleaseUrl(raw: unknown): string | null {
  return typeof raw === "string" && SAFE_RELEASE_URL_RE.test(raw) ? raw : null;
}

async function copyUpgradeCommand(command: string): Promise<void> {
  if (!command) return;
  try {
    if (navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(command);
      toast(SimjectureI18n.message("workspace.update.copiedToast"));
      return;
    }
  } catch {
    // Fall back to showing command in toast if clipboard permission is unavailable.
  }
  toast(command);
}

export function renderUpdateUi(): void {
  const currentState = ws();
  const hostedMode = isHosted();
  const versionRow = $("settings-version-row");
  const noticeEl = $("update-notice");
  const updateResult = $("update-result");
  if (hostedMode) {
    if (versionRow) versionRow.hidden = true;
    if (noticeEl) noticeEl.hidden = true;
    if (updateResult) updateResult.hidden = true;
    return;
  }
  if (versionRow) versionRow.hidden = false;
  if (updateResult) updateResult.hidden = false;
  const info = currentState.updateInfo;
  const currentVer = info?.current_version || currentState.appVersion || "";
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
  if (updateResult && info) {
    const latest = info.latest_version || "";
    const cmd = info.upgrade_command || info.cli_command || DEFAULT_UPDATE_CLI_CMD;
    if (info.update_available && latest) {
      SimjectureI18n.bindText(updateResult, () =>
        SimjectureI18n.t("workspace.update.availableMessage", {
          current: currentVer,
          command: cmd,
        }),
      );
    } else if (info.status === "up_to_date" && latest) {
      SimjectureI18n.bindText(updateResult, () =>
        SimjectureI18n.t("workspace.update.upToDate", { version: latest }),
      );
    } else if (info.status === "disabled") {
      SimjectureI18n.bindText(updateResult, () =>
        SimjectureI18n.t("workspace.update.disabled"),
      );
    } else if (info.status === "unavailable") {
      SimjectureI18n.bindText(updateResult, () =>
        SimjectureI18n.t("workspace.update.unavailable"),
      );
    }
  }
  if (!noticeEl) return;
  const latest = info?.latest_version || "";
  let dismissed = false;
  try {
    dismissed = Boolean(latest && localStorage.getItem(UPDATE_DISMISS_STORAGE_KEY) === latest);
  } catch {
    // Ignore storage errors.
  }
  if (!info?.update_available || !latest || dismissed) {
    noticeEl.hidden = true;
    return;
  }
  const titleEl = $("update-notice-title");
  if (titleEl) {
    SimjectureI18n.bindText(titleEl, () =>
      SimjectureI18n.t("workspace.update.availableTitle", { version: latest }),
    );
  }
  const cmd = info.upgrade_command || info.cli_command || DEFAULT_UPDATE_CLI_CMD;
  const msgEl = $("update-notice-message");
  if (msgEl) {
    SimjectureI18n.bindText(msgEl, () =>
      SimjectureI18n.t("workspace.update.availableMessage", {
        current: currentVer,
        command: cmd,
      }),
    );
  }
  const linkEl = $<HTMLAnchorElement>("update-release-link");
  const safeUrl = safeReleaseUrl(info.release_url);
  if (linkEl) {
    if (safeUrl) {
      linkEl.setAttribute("href", safeUrl);
      linkEl.hidden = false;
    } else {
      linkEl.removeAttribute("href");
      linkEl.hidden = true;
    }
  }
  const copyBtn = $<HTMLButtonElement>("copy-update-command");
  if (copyBtn) {
    copyBtn.onclick = () => {
      void copyUpgradeCommand(cmd);
    };
  }
  const dismissBtn = $<HTMLButtonElement>("dismiss-update-notice");
  if (dismissBtn) {
    dismissBtn.onclick = () => {
      try {
        localStorage.setItem(UPDATE_DISMISS_STORAGE_KEY, latest);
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
