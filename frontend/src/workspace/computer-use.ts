import {
  $,
  action,
  api,
  el,
  h,
  isHosted,
  isProjectReadonly,
  toast,
  ws,
  type ConversationComputerUseState,
  type ProjectDetail,
  type WorkspaceSettingsDetail,
} from "./state.ts";

type PermissionRequest = NonNullable<ConversationComputerUseState["pending_request"]>;
type Decision = "allow_session" | "allow_always" | "deny";

const messages = {
  browser: {
    allow_session: "workspace.computerUse.grantedSessionToast",
    allow_always: "workspace.computerUse.grantedAlwaysToast",
    deny: "workspace.computerUse.deniedToast",
    revoke: "workspace.computerUse.revokeBrowser",
    reset: "workspace.computerUse.resetBrowser",
  },
  desktop: {
    allow_session: "workspace.computerUse.desktopSessionToast",
    allow_always: "workspace.computerUse.desktopAlwaysToast",
    deny: "workspace.computerUse.desktopDeniedToast",
    revoke: "workspace.computerUse.revokeDesktop",
    reset: "workspace.computerUse.resetDesktop",
  },
} as const;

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

function playwrightInfo(): string {
  const policy = ws().settings.computer_use;
  if (!policy || policy.cdp_url || policy.browser_headless) return "";
  if (policy.playwright_extension_installed === false) {
    return SimjectureI18n.t("workspace.computerUse.playwrightSetup");
  }
  if (!policy.playwright_extension_installed) return "";
  if (policy.playwright_extension_disabled) {
    return SimjectureI18n.t("workspace.computerUse.playwrightDisabled");
  }
  if (!policy.playwright_extension_ready || !policy.playwright_browser_name) {
    return SimjectureI18n.t("workspace.computerUse.playwrightUnavailable");
  }
  return SimjectureI18n.t("workspace.computerUse.playwrightInfo", {
    browser: [policy.playwright_browser_name, policy.playwright_profile_directory]
      .filter(Boolean).join(" · "),
  });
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
  const browserToggle = $<HTMLInputElement>("setting-cu-browser-toggle");
  if (browserToggle) {
    browserToggle.checked = cu?.browser_policy === "allow_always";
    browserToggle.disabled = currentState.readonly;
  }
  const browserInfo = $("setting-cu-browser-info");
  if (browserInfo) {
    browserInfo.hidden = !playwrightInfo();
    SimjectureI18n.bindText(browserInfo, playwrightInfo);
  }
  const desktopToggle = $<HTMLInputElement>("setting-cu-desktop-toggle");
  const unsupported = cu?.desktop_supported === false;
  const review = Boolean(cu?.desktop_requires_review);
  const reset = $<HTMLButtonElement>("setting-cu-desktop-reset");
  if (reset) reset.hidden = !review || currentState.readonly;
  if (desktopToggle) {
    desktopToggle.checked = cu?.desktop_policy === "allow_always";
    // Keep revocation available if the workspace moved to a different machine.
    desktopToggle.disabled = currentState.readonly || review || (unsupported && !desktopToggle.checked);
  }
  const desktopInfo = $("setting-cu-desktop-info");
  if (desktopInfo) {
    SimjectureI18n.bindText(desktopInfo, () =>
      SimjectureI18n.t(
        review
          ? "workspace.computerUse.desktopReview"
          : unsupported
            ? "workspace.computerUse.desktopUnsupported"
            : "workspace.computerUse.desktopInfo",
      ),
    );
  }
  const extRow = $("setting-cu-extension-row");
  if (extRow) {
    extRow.hidden =
      currentState.readonly ||
      Boolean(cu?.cdp_url || cu?.browser_headless) ||
      cu?.playwright_extension_installed !== false;
  }
}

type PermissionChat = Pick<ProjectDetail, "id" | "computer_use" | "running" | "readonly">;

interface PermissionPanel {
  access: HTMLElement | null;
  banner: HTMLElement;
  current: () => PermissionChat | null;
  refresh: (id: string) => Promise<unknown>;
}

function renderChatPermissions(project: PermissionChat | null, panel: PermissionPanel): void {
  const row = panel.access;
  if (!row) return;
  const permissions = project?.computer_use;
  const signature = JSON.stringify([project?.id, permissions?.browser, permissions?.desktop]);
  if (row.dataset.permissions === signature) return;
  row.dataset.permissions = signature;
  row.replaceChildren();
  row.hidden = true;
  if (!project || !permissions) return;

  for (const tier of ["browser", "desktop"] as const) {
    const permission = permissions[tier];
    if (!permission || permission.global_policy === "deny") continue;
    const granted = permission.session_policy === "allow_session";
    const always = permission.global_policy === "allow_always";
    if (granted && always) continue;
    if (!granted && permission.session_policy !== "deny") continue;
    const key = always
      ? tier === "browser" ? "workspace.computerUse.inheritBrowser" : "workspace.computerUse.inheritDesktop"
      : granted ? messages[tier].revoke : messages[tier].reset;
    const button = el("button", SimjectureI18n.live(() => SimjectureI18n.t(key)), "quiet");
    button.onclick = () => void action(button, async () => {
      if (panel.current()?.id !== project.id || isProjectReadonly() || isHosted()) return;
      const result = await api<ComputerUsePermissionResponse>("computer-use-permission", {
        project: project.id,
        tier,
        decision: "inherit",
      });
      ws().settings = result.settings;
      renderComputerUseSettings();
      toast(SimjectureI18n.message(result.permission.allowed
        ? messages[tier].allow_always : "workspace.computerUse.askRestored"));
      if (panel.current()?.id === project.id) await panel.refresh(project.id);
    });
    row.append(button);
    row.hidden = false;
  }
}

export function renderConversationComputerUse(
  project: PermissionChat | null,
  side?: PermissionPanel,
): void {
  const banner = side?.banner ?? $("computer-use-banner");
  if (!banner) return;
  const panel = side ?? {
    banner, access: $("computer-use-access"),
    current: () => ws().project,
    refresh: (id: string) => h.refreshProject(id),
  };
  const cu = project?.computer_use;
  const pending = cu?.pending_request;
  const editable = project && !isHosted() && !isProjectReadonly() && !project.readonly && !cu?.hosted_disabled;
  renderChatPermissions(editable && !pending ? project : null, panel);
  if (
    !editable ||
    !pending ||
    pending.status !== "pending" ||
    !pending.id ||
    (pending.tier !== "desktop" && pending.tier !== "browser")
  ) {
    banner.hidden = true;
    delete banner.dataset.requestId;
    banner.replaceChildren();
    return;
  }
  const reqId = pending.id;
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
  heading.id = side ? "btw-computer-use-heading" : "computer-use-heading";
  banner.setAttribute("aria-labelledby", heading.id);
  const reasonEl = el("p", String(pending.reason || ""), "computer-use-banner-reason");
  const info = el(
    "p",
    SimjectureI18n.live(() =>
      isDesktop
        ? SimjectureI18n.t("workspace.computerUse.desktopInfo")
        : playwrightInfo() || SimjectureI18n.t("workspace.computerUse.browserInfo"),
    ),
    "computer-use-banner-info",
  );
  info.id = side ? "btw-computer-use-permission-info" : "computer-use-permission-info";
  banner.setAttribute("aria-describedby", info.id);
  const actions = el("div", "", "computer-use-banner-actions");

  const choices = [
    ["allow_session", "workspace.computerUse.allowSessionBtn", "primary"],
    ["allow_always", "workspace.computerUse.allowAlwaysBtn", "secondary"],
    ["deny", "workspace.computerUse.denyBtn", "quiet"],
  ] as const;
  for (const [decision, key, style] of choices) {
    const button = el("button", SimjectureI18n.live(() => SimjectureI18n.t(key)), style);
    button.onclick = () => void applyConversationDecision(project.id, pending, decision, button, panel);
    actions.append(button);
  }
  const policy = ws().settings.computer_use;
  if (
    !isDesktop &&
    !policy?.cdp_url &&
    !policy?.browser_headless &&
    policy?.playwright_extension_installed === false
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
  banner.replaceChildren(heading, reasonEl, info, actions);
}

async function applyConversationDecision(
  projectId: string,
  pending: PermissionRequest,
  decision: Decision,
  trigger: HTMLButtonElement,
  panel: PermissionPanel,
): Promise<void> {
  if (panel.current()?.id !== projectId || isProjectReadonly() || isHosted()) return;
  const { tier, id: requestId } = pending;
  const wasRunning = Boolean(panel.current()?.running || pending.waiting);
  const labels = tier === "desktop" ? messages.desktop : messages.browser;
  await action(trigger, async () => {
    const buttons = trigger.parentElement?.querySelectorAll("button");
    buttons?.forEach((button) => { button.disabled = true; });
    let res: ComputerUsePermissionResponse;
    try {
      res = await api<ComputerUsePermissionResponse>("computer-use-permission", {
        project: projectId,
        tier,
        request_id: requestId,
        decision,
      });
    } finally {
      buttons?.forEach((button) => { button.disabled = false; });
    }
    ws().settings = res.settings;
    renderComputerUseSettings();
    const { banner } = panel;
    if (banner && banner.dataset.requestId === requestId) {
      banner.hidden = true;
      delete banner.dataset.requestId;
      banner.replaceChildren();
    }
    toast(SimjectureI18n.message(res.permission.allowed ? labels[decision] : labels.deny));
    if (panel.current()?.id !== projectId) return;
    if (res.permission.allowed && !wasRunning && !panel.current()?.running) {
      await api("message", {
        project: projectId,
        message: SimjectureI18n.t("workspace.computerUse.autoContinuePrompt"),
      });
    }
    await panel.refresh(projectId);
  });
}

async function saveGlobalComputerUse(
  toggle: HTMLInputElement,
  key: "browser_policy" | "desktop_policy",
): Promise<void> {
  if (isHosted() || ws().readonly || ws().settings.computer_use?.hosted_disabled) return;
  await action(toggle, async () => {
    // The server returns both policies. Keep the switches in sync even on save errors.
    $("settings-computer-use")?.querySelectorAll("input").forEach((input) => {
      input.disabled = true;
    });
    ws().settings = await api<WorkspaceSettingsDetail>("computer-use-settings", {
      [key]: toggle.checked ? "allow_always" : "ask",
    });
    toast(SimjectureI18n.message("workspace.computerUse.settingSaved"));
    const activeId = ws().project?.id;
    if (activeId) await h.refreshProject(activeId);
  });
  renderComputerUseSettings();
}

export function initComputerUseUi(): void {
  const browserToggle = $<HTMLInputElement>("setting-cu-browser-toggle");
  if (browserToggle) {
    browserToggle.onchange = () => void saveGlobalComputerUse(browserToggle, "browser_policy");
  }
  const desktopToggle = $<HTMLInputElement>("setting-cu-desktop-toggle");
  if (desktopToggle) {
    desktopToggle.onchange = () => void saveGlobalComputerUse(desktopToggle, "desktop_policy");
  }
  const reset = $<HTMLButtonElement>("setting-cu-desktop-reset");
  if (reset) {
    reset.onclick = () => void action(reset, async () => {
      if (isHosted() || ws().readonly || !ws().settings.computer_use?.desktop_requires_review) return;
      ws().settings = await api<WorkspaceSettingsDetail>("computer-use-settings", {
        reset_desktop_restrictions: true,
      });
      renderComputerUseSettings();
      toast(SimjectureI18n.message("workspace.computerUse.askRestored"));
      const activeId = ws().project?.id;
      if (activeId) await h.refreshProject(activeId);
    });
  }
}
