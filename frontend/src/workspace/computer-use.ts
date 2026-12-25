import {
  $,
  action,
  api,
  el,
  h,
  isHosted,
  toast,
  ws,
  type ProjectDetail,
  type WorkspaceSettingsDetail,
} from "./state.ts";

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

// i18n-technical-start: fixed official Microsoft Playwright Extension store URL
const PLAYWRIGHT_EXTENSION_URL =
  "https://chromewebstore.google.com/detail/playwright-extension/mmlmfjhmonkocbjadbfplnigmagldckm";
// i18n-technical-end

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
  const browserToggle = $<HTMLInputElement>("setting-cu-browser-toggle");
  if (browserToggle) {
    browserToggle.checked = cu?.browser_policy === "allow_always";
    browserToggle.disabled = currentState.readonly;
  }
  const desktopToggle = $<HTMLInputElement>("setting-cu-desktop-toggle");
  if (desktopToggle) {
    desktopToggle.checked = cu?.desktop_policy === "allow_always";
    desktopToggle.disabled = currentState.readonly;
  }
  const extRow = $("setting-cu-extension-row");
  if (extRow) {
    extRow.hidden =
      currentState.readonly ||
      cu?.browser_policy !== "allow_always" ||
      cu?.playwright_extension_installed !== false;
  }
}

export function renderConversationComputerUse(project: ProjectDetail | null): void {
  const currentState = ws();
  const hostedMode = isHosted();
  const banner = $("computer-use-banner");
  if (!banner) return;
  const cu = project?.computer_use;
  const pending = cu?.pending_request;
  if (
    !project ||
    hostedMode ||
    currentState.readonly ||
    cu?.hosted_disabled ||
    !pending ||
    pending.status !== "pending"
  ) {
    banner.hidden = true;
    delete banner.dataset.requestId;
    banner.replaceChildren();
    return;
  }
  const reqId = String(pending.id || "");
  if (banner.dataset.requestId === reqId && !banner.hidden) return;
  banner.dataset.requestId = reqId;
  banner.hidden = false;
  const isDesktop = pending.tier === "desktop";
  const heading = el(
    "strong",
    SimjectureI18n.live(() =>
      SimjectureI18n.t(
        isDesktop
          ? "workspace.computerUse.desktopBannerTitle"
          : "workspace.computerUse.bannerTitle",
      ),
    ),
  );
  const reasonEl = el("p", String(pending.reason || ""), "computer-use-banner-reason");
  const actions = el("div", "", "computer-use-banner-actions");

  const allowSessionBtn = el(
    "button",
    SimjectureI18n.live(() => SimjectureI18n.t("workspace.computerUse.allowSessionBtn")),
    "primary",
  ) as HTMLButtonElement;
  allowSessionBtn.type = "button";
  allowSessionBtn.onclick = () =>
    void applyConversationDecision(
      project.id,
      pending.tier || "browser",
      "allow_session",
      allowSessionBtn,
    );

  const allowAlwaysBtn = el(
    "button",
    SimjectureI18n.live(() => SimjectureI18n.t("workspace.computerUse.allowAlwaysBtn")),
    "secondary",
  ) as HTMLButtonElement;
  allowAlwaysBtn.type = "button";
  allowAlwaysBtn.onclick = () =>
    void applyConversationDecision(
      project.id,
      pending.tier || "browser",
      "allow_always",
      allowAlwaysBtn,
    );

  const denyBtn = el(
    "button",
    SimjectureI18n.live(() => SimjectureI18n.t("workspace.computerUse.denyBtn")),
    "quiet",
  ) as HTMLButtonElement;
  denyBtn.type = "button";
  denyBtn.onclick = () =>
    void applyConversationDecision(project.id, pending.tier || "browser", "deny", denyBtn);

  actions.append(allowSessionBtn, allowAlwaysBtn, denyBtn);
  const cuSettings = currentState.settings.computer_use;
  if (
    (pending.tier || "browser") === "browser" &&
    cuSettings?.playwright_extension_installed === false
  ) {
    const extLink = el(
      "a",
      SimjectureI18n.live(() => SimjectureI18n.t("workspace.computerUse.installExtension")),
      "quiet",
    ) as HTMLAnchorElement;
    extLink.href = PLAYWRIGHT_EXTENSION_URL;
    extLink.target = "_blank";
    extLink.rel = "noopener noreferrer";
    actions.append(extLink);
  }
  banner.replaceChildren(heading, reasonEl, actions);
}

async function applyConversationDecision(
  projectId: string,
  tier: string,
  decision: string,
  trigger: HTMLButtonElement | null,
): Promise<void> {
  const wasRunning = Boolean(ws().project?.running);
  await action(trigger, async () => {
    const res = await api<ComputerUsePermissionResponse>("computer-use-permission", {
      project: projectId,
      tier,
      decision,
    });
    ws().settings = res.settings;
    renderComputerUseSettings();
    const banner = $("computer-use-banner");
    if (banner) {
      banner.hidden = true;
      delete banner.dataset.requestId;
      banner.replaceChildren();
    }
    if (decision === "allow_always") {
      toast(SimjectureI18n.message("workspace.computerUse.grantedAlwaysToast"));
    } else if (decision === "allow_session") {
      toast(SimjectureI18n.message("workspace.computerUse.grantedSessionToast"));
    } else if (decision === "deny") {
      toast(SimjectureI18n.message("workspace.computerUse.deniedToast"));
    }
    if ((decision === "allow_session" || decision === "allow_always") && !wasRunning) {
      await api("message", {
        project: projectId,
        message: SimjectureI18n.t("workspace.computerUse.autoContinuePrompt"),
      });
    }
    await h.refreshProject(projectId);
  });
}

async function saveGlobalComputerUse(payload: Record<string, unknown>): Promise<void> {
  await action(null, async () => {
    ws().settings = await api<WorkspaceSettingsDetail>("computer-use-settings", payload);
    renderComputerUseSettings();
    toast(SimjectureI18n.message("workspace.computerUse.settingSaved"));
    const activeId = ws().project?.id;
    if (activeId) await h.refreshProject(activeId);
  });
}

export function initComputerUseUi(): void {
  const browserToggle = $<HTMLInputElement>("setting-cu-browser-toggle");
  if (browserToggle) {
    browserToggle.onchange = () => {
      void saveGlobalComputerUse({
        browser_policy: browserToggle.checked ? "allow_always" : "ask",
      });
    };
  }
  const desktopToggle = $<HTMLInputElement>("setting-cu-desktop-toggle");
  if (desktopToggle) {
    desktopToggle.onchange = () => {
      void saveGlobalComputerUse({
        desktop_policy: desktopToggle.checked ? "allow_always" : "ask",
      });
    };
  }
}
