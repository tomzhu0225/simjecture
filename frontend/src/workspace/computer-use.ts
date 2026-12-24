import {
  $,
  action,
  api,
  el,
  h,
  isHosted,
  toast,
  ws,
  type ComputerUsePolicy,
  type ProjectDetail,
  type WorkspaceSettingsDetail,
} from "./state.ts";

interface ComputerUseStatusResponse {
  hosted_disabled?: boolean;
  policy?: ComputerUsePolicy;
  runtime?: {
    platform?: string;
    detected_browsers?: Array<{ id: string; name: string; path: string; via_wsl?: boolean }>;
    selected_browser?: { id: string; name: string } | null;
    active?: { mode?: string; browser?: string; cdp_url?: string } | null;
    ready?: boolean;
  } | null;
}

interface ComputerUsePermissionResponse {
  permission: {
    tier: string;
    allowed: boolean;
    scope: string;
    global_policy: string;
    session_policy: string;
  };
  settings: WorkspaceSettingsDetail;
}

interface ComputerUseRevokeResponse {
  revoked_sessions: number;
  stopped_managed_browser: boolean;
  settings: WorkspaceSettingsDetail;
}

function policyLabelKey(policy: string): string {
  if (policy === "allow_always") return "workspace.computerUse.policyAllowAlways";
  if (policy === "deny") return "workspace.computerUse.policyDeny";
  return "workspace.computerUse.policyAsk";
}

export function renderComputerUseSettings(): void {
  const currentState = ws();
  const hostedMode = isHosted();
  const section = $("settings-computer-use");
  if (!section) return;
  const cu = currentState.settings.computer_use;
  if (hostedMode || cu?.hosted_disabled) {
    section.hidden = true;
    return;
  }
  section.hidden = false;
  const readonly = currentState.readonly;
  const policySelect = $<HTMLSelectElement>("setting-cu-browser-policy");
  if (policySelect) {
    policySelect.value = cu?.browser_policy || "ask";
    policySelect.disabled = readonly;
  }
  const preferredSelect = $<HTMLSelectElement>("setting-cu-browser-preferred");
  if (preferredSelect) {
    preferredSelect.value = cu?.preferred_browser || "auto";
    preferredSelect.disabled = readonly;
  }
  const cdpInput = $<HTMLInputElement>("setting-cu-cdp-url");
  if (cdpInput && document.activeElement !== cdpInput) {
    cdpInput.value = cu?.cdp_url || "";
    cdpInput.disabled = readonly;
  }
  const saveCdpBtn = $<HTMLButtonElement>("save-cu-cdp-url");
  if (saveCdpBtn) saveCdpBtn.disabled = readonly;
  const revokeBtn = $<HTMLButtonElement>("revoke-computer-use");
  if (revokeBtn) revokeBtn.disabled = readonly;
}

export function renderConversationComputerUse(project: ProjectDetail | null): void {
  const currentState = ws();
  const hostedMode = isHosted();
  const bar = $("conversation-computer-use");
  const banner = $("computer-use-banner");
  const cu = project?.computer_use;
  if (!project || hostedMode || currentState.readonly || cu?.hosted_disabled) {
    if (bar) bar.hidden = true;
    if (banner) banner.hidden = true;
    return;
  }

  const browserPerm = cu?.browser;
  const globalPolicy =
    browserPerm?.global_policy || currentState.settings.computer_use?.browser_policy || "ask";
  const sessionPolicy = browserPerm?.session_policy || "inherit";

  if (bar) {
    bar.hidden = false;
    const select = $<HTMLSelectElement>("conversation-cu-browser");
    if (select) {
      const inheritOpt = select.querySelector<HTMLOptionElement>('option[value="inherit"]');
      if (inheritOpt) {
        SimjectureI18n.bindText(inheritOpt, () =>
          SimjectureI18n.t("workspace.computerUse.sessionInherit", {
            policy: SimjectureI18n.t(policyLabelKey(globalPolicy)),
          }),
        );
      }
      select.value = sessionPolicy;
      select.dataset.allowed = String(Boolean(browserPerm?.allowed));
    }
  }

  if (banner) {
    const pending = cu?.pending_request;
    if (!pending || pending.status !== "pending") {
      banner.hidden = true;
      banner.replaceChildren();
    } else {
      banner.hidden = false;
      const heading = el("strong", SimjectureI18n.live(() => SimjectureI18n.t("workspace.computerUse.bannerTitle")));
      const reasonEl = el("p", String(pending.reason || ""), "computer-use-banner-reason");
      const hintEl = el(
        "small",
        SimjectureI18n.live(() => SimjectureI18n.t("workspace.computerUse.bannerRevokeHint")),
        "field-help",
      );
      const actions = el("div", "", "computer-use-banner-actions");
      const allowSessionBtn = el(
        "button",
        SimjectureI18n.live(() => SimjectureI18n.t("workspace.computerUse.allowSessionBtn")),
        "primary",
      ) as HTMLButtonElement;
      allowSessionBtn.type = "button";
      allowSessionBtn.onclick = () =>
        void applyConversationDecision(project.id, pending.tier || "browser", "allow_session", allowSessionBtn);

      const allowAlwaysBtn = el(
        "button",
        SimjectureI18n.live(() => SimjectureI18n.t("workspace.computerUse.allowAlwaysBtn")),
        "secondary",
      ) as HTMLButtonElement;
      allowAlwaysBtn.type = "button";
      allowAlwaysBtn.onclick = () =>
        void applyConversationDecision(project.id, pending.tier || "browser", "allow_always", allowAlwaysBtn);

      const denyBtn = el(
        "button",
        SimjectureI18n.live(() => SimjectureI18n.t("workspace.computerUse.denyBtn")),
        "quiet",
      ) as HTMLButtonElement;
      denyBtn.type = "button";
      denyBtn.onclick = () =>
        void applyConversationDecision(project.id, pending.tier || "browser", "deny", denyBtn);

      actions.append(allowSessionBtn, allowAlwaysBtn, denyBtn);
      banner.replaceChildren(heading, reasonEl, hintEl, actions);
    }
  }
}

async function applyConversationDecision(
  projectId: string,
  tier: string,
  decision: string,
  trigger: HTMLButtonElement | HTMLSelectElement | null,
): Promise<void> {
  await action(trigger, async () => {
    const res = await api<ComputerUsePermissionResponse>("computer-use-permission", {
      project: projectId,
      tier,
      decision,
    });
    const currentState = ws();
    currentState.settings = res.settings;
    renderComputerUseSettings();
    await h.refreshProject(projectId);
    if (decision === "allow_session") {
      toast(SimjectureI18n.message("workspace.computerUse.grantedSessionToast"));
    } else if (decision === "allow_always") {
      toast(SimjectureI18n.message("workspace.computerUse.grantedAlwaysToast"));
    } else if (decision === "deny") {
      toast(SimjectureI18n.message("workspace.computerUse.deniedToast"));
    } else {
      toast(SimjectureI18n.message("workspace.computerUse.settingSaved"));
    }
  });
}

async function saveGlobalComputerUse(
  updates: Record<string, unknown>,
  trigger: HTMLButtonElement | HTMLSelectElement | null,
): Promise<void> {
  await action(trigger, async () => {
    const currentState = ws();
    currentState.settings = await api<WorkspaceSettingsDetail>("computer-use-settings", updates);
    renderComputerUseSettings();
    if (currentState.project) await h.refreshProject(currentState.project.id);
    toast(SimjectureI18n.message("workspace.computerUse.settingSaved"));
  });
}

export function initComputerUseUi(): void {
  const policySelect = $<HTMLSelectElement>("setting-cu-browser-policy");
  if (policySelect) {
    policySelect.onchange = () => {
      void saveGlobalComputerUse({ browser_policy: policySelect.value }, policySelect);
    };
  }
  const preferredSelect = $<HTMLSelectElement>("setting-cu-browser-preferred");
  if (preferredSelect) {
    preferredSelect.onchange = () => {
      void saveGlobalComputerUse({ preferred_browser: preferredSelect.value }, preferredSelect);
    };
  }
  const saveCdpBtn = $<HTMLButtonElement>("save-cu-cdp-url");
  if (saveCdpBtn) {
    saveCdpBtn.onclick = () => {
      const cdpInput = $<HTMLInputElement>("setting-cu-cdp-url");
      void saveGlobalComputerUse({ cdp_url: cdpInput?.value.trim() ?? "" }, saveCdpBtn);
    };
  }
  const checkBtn = $<HTMLButtonElement>("check-computer-use");
  if (checkBtn) {
    checkBtn.onclick = () =>
      action(checkBtn, async () => {
        const resultEl = $("computer-use-status-result");
        if (resultEl) {
          SimjectureI18n.bindText(resultEl, () =>
            SimjectureI18n.t("workspace.computerUse.checkingBrowser"),
          );
        }
        const status = await api<ComputerUseStatusResponse>("computer-use-status");
        if (resultEl) {
          const detected = status.runtime?.detected_browsers || [];
          if (detected.length > 0) {
            const names = detected.map((b) => b.name).join(", ");
            SimjectureI18n.bindText(resultEl, () =>
              SimjectureI18n.t("workspace.computerUse.readyDetected", { browsers: names }),
            );
          } else {
            SimjectureI18n.bindText(resultEl, () =>
              SimjectureI18n.t("workspace.computerUse.noneDetected"),
            );
          }
        }
      });
  }
  const revokeBtn = $<HTMLButtonElement>("revoke-computer-use");
  if (revokeBtn) {
    revokeBtn.onclick = () =>
      action(revokeBtn, async () => {
        const res = await api<ComputerUseRevokeResponse>("computer-use-revoke", { policy: "ask" });
        const currentState = ws();
        currentState.settings = res.settings;
        renderComputerUseSettings();
        if (currentState.project) await h.refreshProject(currentState.project.id);
        toast(SimjectureI18n.message("workspace.computerUse.revokedToast"));
      });
  }
  const convSelect = $<HTMLSelectElement>("conversation-cu-browser");
  if (convSelect) {
    convSelect.onchange = () => {
      const proj = ws().project;
      if (!proj) return;
      void applyConversationDecision(proj.id, "browser", convSelect.value, convSelect);
    };
  }
}
