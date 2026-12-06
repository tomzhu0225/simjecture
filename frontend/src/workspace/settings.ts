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
  type WorkspaceSettingsDetail,
} from "./state.ts";

let apiFormDirty = false;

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
