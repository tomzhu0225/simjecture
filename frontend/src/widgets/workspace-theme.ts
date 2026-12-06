import type { ThemeChoice, WorkspaceThemeApi } from "../../types/window-bridge.d.ts";

// i18n-technical-start: theme storage key and media query helpers
const STORAGE_KEY = "simjecture-theme";

function isThemeChoice(value: unknown): value is ThemeChoice {
  return value === "dark" || value === "light";
}

function readStoredTheme(): ThemeChoice | null {
  try {
    const saved = localStorage.getItem(STORAGE_KEY);
    return isThemeChoice(saved) ? saved : null;
  } catch {
    return null;
  }
}

export function createWorkspaceTheme(): WorkspaceThemeApi {
  const system = matchMedia("(prefers-color-scheme: dark)");
  let choice: ThemeChoice | null = readStoredTheme();

  function resolveTheme(): ThemeChoice {
    return choice ?? (system.matches ? "dark" : "light");
  }

  let current: ThemeChoice = resolveTheme();

  function apply(theme: ThemeChoice): void {
    current = theme;
    document.documentElement.dataset.theme = theme;
    document.documentElement.classList.toggle("wa-dark", theme === "dark");
    document.documentElement.classList.toggle("wa-light", theme === "light");
    window.dispatchEvent(new Event("workspace-theme"));
  }

  function syncFromStorage(): void {
    const nextChoice = readStoredTheme();
    const nextTheme = nextChoice ?? (system.matches ? "dark" : "light");
    choice = nextChoice;
    if (nextTheme !== current) {
      apply(nextTheme);
    }
  }

  function set(theme: ThemeChoice | string): void {
    if (!isThemeChoice(theme)) return;
    choice = theme;
    try {
      localStorage.setItem(STORAGE_KEY, theme);
    } catch {
      // Storage may be unavailable in restricted contexts.
    }
    apply(theme);
  }

  function get(): ThemeChoice {
    return current;
  }

  apply(current);

  system.addEventListener("change", () => {
    if (!choice) apply(system.matches ? "dark" : "light");
  });

  window.addEventListener?.("storage", (event: StorageEvent) => {
    if (event.key === STORAGE_KEY || event.key === null) {
      syncFromStorage();
    }
  });

  window.addEventListener?.("pageshow", () => {
    syncFromStorage();
  });

  return { set, get };
}

export function initSkipLink(): void {
  // Move keyboard focus without replacing a conversation's hash-based route.
  document.addEventListener("DOMContentLoaded", () => {
    document.querySelector(".skip-link")?.addEventListener("click", (event) => {
      event.preventDefault();
      document.getElementById("main-content")?.focus();
    });
  });
}
// i18n-technical-end
