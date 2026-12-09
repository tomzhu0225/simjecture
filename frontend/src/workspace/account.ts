import { icon } from "../shared/icons.ts";
import { clearHomePendingFiles } from "./projects.ts";
import { $, action, api, el, h as hooks, isHosted, workspaceHooks, ws } from "./state.ts";

let fallbackLoginAvailable = true;

function buildGitHubLoginLink(loginAvailable: boolean, className = "secondary"): HTMLAnchorElement {
  const login = el(
    "a",
    SimjectureI18n.live(() =>
      loginAvailable
        ? SimjectureI18n.t("ui.sign-in-with-github")
        : SimjectureI18n.t("ui.github-sign-in-being-configured"),
    ),
    className,
  );
  if (loginAvailable) login.href = "/api/auth/github/start";
  else login.setAttribute("aria-disabled", "true");
  return login;
}

export function closeAccount(): void {
  const accountBox = $("hosting-account");
  const accountButton = $("account-button");
  if (accountBox) accountBox.hidden = true;
  accountButton?.setAttribute("aria-expanded", "false");
}

export function renderAccount(): void {
  const currentState = ws();
  const isHostedMode = isHosted();
  const h = currentState.hosting;
  if (isHostedMode && h) {
    const allowed = Boolean(h.permissions?.upload_files) && !currentState.readonly;
    if (!allowed) clearHomePendingFiles();
    for (const inputId of ["file-input", "home-file-input"] as const) {
      const fileInput = $<HTMLInputElement>(inputId);
      if (fileInput) fileInput.disabled = !allowed;
      const label = document.querySelector<HTMLElement>(`label[for="${inputId}"]`);
      if (label) {
        label.hidden = false;
        label.setAttribute("aria-disabled", String(!allowed));
        label.classList.toggle("is-disabled", !allowed);
        SimjectureI18n.attribute(label, "title", () =>
          allowed
            ? SimjectureI18n.t("ui.add-project-files")
            : SimjectureI18n.t("ui.sign-in-to-add-files"),
        );
      }
    }
  }
  const box = $("hosting-account");
  const button = $<HTMLButtonElement>("account-button");
  if (!box || !button) return;
  const signature = JSON.stringify([
    h || currentState.settings,
    currentState.readonly,
    isHostedMode ? fallbackLoginAvailable : null,
  ]);
  if (box.dataset.signature === signature) return;
  box.dataset.signature = signature;

  const account = h?.account;
  button.disabled = false;
  button.replaceChildren();
  SimjectureI18n.attribute(button, "title", () =>
    account
      ? account.name || account.login
      : isHostedMode
        ? SimjectureI18n.t("ui.sign-in")
        : SimjectureI18n.t("ui.workspace-menu"),
  );
  SimjectureI18n.attribute(button, "aria-label", () =>
    account
      ? SimjectureI18n.t("ui.account", { p0: account.name || account.login || "" })
      : isHostedMode
        ? SimjectureI18n.t("ui.sign-in-and-account")
        : SimjectureI18n.t("ui.workspace-menu"),
  );
  const initial = account
    ? String(account.name || account.login || "S")
        .slice(0, 1)
        .toUpperCase()
    : "S";
  const fallback = el("span", initial, "avatar-fallback");
  button.append(fallback);
  if (account) {
    const photo = el("img");
    photo.src = "/api/auth/avatar";
    photo.alt = "";
    photo.onload = () => {
      fallback.hidden = true;
    };
    photo.onerror = () => photo.remove();
    button.append(photo);
  }

  const theme = $("theme-toggle");
  box.replaceChildren();
  box.append(
    el(
      "small",
      SimjectureI18n.live(() => (isHostedMode ? SimjectureI18n.t("ui.account-2") : "SIMJECTURE")),
      "account-eyebrow",
    ),
  );
  box.append(
    el(
      "strong",
      SimjectureI18n.live(() =>
        account
          ? account.name || account.login
          : isHostedMode
            ? SimjectureI18n.t("ui.guest-workspace")
            : SimjectureI18n.t("ui.local-workspace"),
      ),
    ),
  );

  if (h) {
    const quota = h.quota;
    if (quota?.tier === "owner") {
      box.append(el("small", SimjectureI18n.message("ui.owner-workspace")));
    }
    const quotaRows: Array<["interactive" | "research", unknown]> = [
      ["interactive", SimjectureI18n.message("ui.interactive-turns")],
      ["research", SimjectureI18n.message("ui.research-campaigns")],
    ];
    for (const [key, label] of quotaRows) {
      const q = quota?.[key];
      if (!q) continue;
      box.append(
        el(
          "small",
          SimjectureI18n.live(() =>
            q.limit === null
              ? SimjectureI18n.t("ui.unlimited", { p0: label as string })
              : SimjectureI18n.t("ui.available-2", {
                  p0: q.remaining,
                  p1: q.limit,
                  p2: label as string,
                }),
          ),
        ),
      );
    }
    box.append(
      el(
        "small",
        SimjectureI18n.live(() =>
          quota?.tier === "owner"
            ? SimjectureI18n.t("ui.no-hosted-wall-time-limit-shared-queue")
            : SimjectureI18n.t("ui.allowance-renews-over-24-hours-one-task-at-a-time"),
        ),
      ),
    );
    if (!h.account) {
      box.append(
        el("small", SimjectureI18n.message("ui.temporary-workspace-sign-in-to-keep-your-files-and-results")),
      );
    }
    if (h.account) {
      const out = el("button", SimjectureI18n.message("ui.sign-out"), "quiet account-signout");
      out.type = "button";
      out.onclick = () =>
        action(out, async () => {
          await api("/api/auth/logout", {});
          location.href = "/workspace";
        });
      box.append(out);
    } else {
      box.append(buildGitHubLoginLink(Boolean(h.login_available)));
    }
  } else if (isHostedMode) {
    box.append(
      el("small", SimjectureI18n.message("ui.temporary-workspace-sign-in-to-keep-your-files-and-results")),
    );
    box.append(buildGitHubLoginLink(fallbackLoginAvailable));
  }

  const menu = el("div", undefined, "account-menu-links");
  if (!isHostedMode) {
    const connections = el("button", SimjectureI18n.message("ui.connections"), "quiet");
    connections.type = "button";
    connections.onclick = () => {
      closeAccount();
      hooks.view("settings");
    };
    menu.append(connections);
  }
  const tour = el("button", SimjectureI18n.message("ui.take-the-tour"), "quiet");
  tour.type = "button";
  tour.onclick = () => {
    closeAccount();
    window.WorkspaceTour?.start();
  };
  menu.append(tour);
  const details = el("button", SimjectureI18n.message("ui.workspace-details"), "quiet");
  details.type = "button";
  details.onclick = () => {
    closeAccount();
    $<HTMLDialogElement>("workspace-details-dialog")?.showModal();
  };
  menu.append(details);
  if (theme) menu.append(theme);
  const github = el("a", SimjectureI18n.message("ui.github"), "quiet");
  github.href = "https://github.com/tomzhu0225/simjecture";
  github.target = "_blank";
  github.rel = "noopener noreferrer";
  menu.append(github);
  box.append(menu);
}

export function renderHosting(): void {
  if (isHosted() && ws().hosting) renderAccount();
}

export function renderHostedLoginFallback(message: string, loginAvailable = true): void {
  if (!isHosted()) return;
  fallbackLoginAvailable = loginAvailable;
  renderAccount();
  const accountBox = $("hosting-account");
  const accountButton = $("account-button");
  if (accountBox && accountButton) {
    accountBox.hidden = false;
    accountButton.setAttribute("aria-expanded", "true");
  }
  const helpEl = $("first-request-help");
  if (helpEl) {
    helpEl.hidden = false;
    const textNode = document.createTextNode(message);
    if (loginAvailable) {
      helpEl.replaceChildren(
        textNode,
        document.createTextNode(" "),
        buildGitHubLoginLink(true, "text-button"),
      );
    } else {
      helpEl.replaceChildren(textNode);
    }
  }
  const statusBtn = $("execution-status");
  if (statusBtn) {
    SimjectureI18n.content(statusBtn, SimjectureI18n.message("ui.sign-in"));
  }
  const homePickerSummary = document.querySelector<HTMLElement>(
    "#home-agent-picker .agent-picker-summary",
  );
  if (homePickerSummary) {
    SimjectureI18n.content(homePickerSummary, SimjectureI18n.message("ui.sign-in"));
  }
}

export function updateThemeToggle(): void {
  const toggle = $("theme-toggle");
  if (!toggle) return;
  const dark = document.documentElement.dataset.theme === "dark";
  const label = document.createElement("span");
  SimjectureI18n.bindText(label, () =>
    dark ? SimjectureI18n.t("ui.light-mode") : SimjectureI18n.t("ui.dark-mode"),
  );
  toggle.replaceChildren(icon(dark ? "sun" : "moon", { size: 14 }), document.createTextNode(" "), label);
  SimjectureI18n.attribute(toggle, "aria-label", () =>
    dark ? SimjectureI18n.t("ui.switch-to-light-mode") : SimjectureI18n.t("ui.switch-to-dark-mode"),
  );
}

export function initAccountUi(): void {
  workspaceHooks.renderAccount = renderAccount;
  workspaceHooks.renderHosting = renderHosting;

  const closeDetails = $("close-workspace-details");
  if (closeDetails) {
    closeDetails.onclick = () => $<HTMLDialogElement>("workspace-details-dialog")?.close();
  }

  const accountBox = $("hosting-account");
  const accountButton = $("account-button");
  if (accountBox && accountButton) {
    accountButton.onclick = () => {
      if (accountBox.childElementCount === 0 && isHosted()) renderAccount();
      accountBox.hidden = !accountBox.hidden;
      accountButton.setAttribute("aria-expanded", String(!accountBox.hidden));
      if (!accountBox.hidden) {
        accountBox.querySelector<HTMLElement>("a, button")?.focus();
      }
    };
    document.addEventListener("pointerdown", (event) => {
      const target = event.target as Node | null;
      if (!accountButton.contains(target) && !accountBox.contains(target)) {
        closeAccount();
      }
    });
    document.addEventListener("keydown", (event) => {
      if (event.key === "Escape" && !accountBox.hidden) {
        closeAccount();
        accountButton.focus();
      }
    });
  }

  const themeToggle = $("theme-toggle");
  if (themeToggle) {
    themeToggle.onclick = () => {
      WorkspaceTheme.set(
        document.documentElement.dataset.theme === "dark" ? "light" : "dark",
      );
      updateThemeToggle();
    };
  }
  window.addEventListener("workspace-theme", updateThemeToggle);
  updateThemeToggle();
}
