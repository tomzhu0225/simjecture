import type { HostingState, WorkspaceProject } from "../../types/api-workspace.d.ts";
import { action as sharedAction, toast as sharedToast } from "../shared/dom.ts";
import { activeSpace } from "../shared/url.ts";

// i18n-technical-start: project organization and linked folder runtime types and state
export interface WorkspaceSpace {
  id: string;
  name: string;
  path?: string;
  created_at?: number;
  schema_version?: number;
}

export interface CollectionFile {
  name: string;
  size: number;
}

export interface LinkedFolderEntry {
  id: string;
  label: string;
  path: string;
  exists?: boolean;
  is_git?: boolean;
  mode?: "rw" | "ro" | string;
  writable?: boolean;
  build_in_place?: boolean;
}

export interface CollectionRecord {
  id: string;
  name: string;
  description?: string;
  instructions?: string;
  created_at?: number;
  updated_at?: number;
  path?: string;
  files: CollectionFile[];
  context_error?: string | null;
  folders?: LinkedFolderEntry[];
  defaults?: unknown[];
  conversations?: string[];
}

export interface ConversationAttachment {
  folder_id?: string;
  label?: string;
  path: string;
  mode?: "rw" | "ro" | string;
  writable?: boolean;
  primary?: boolean;
  exists?: boolean;
  is_git?: boolean;
  build_in_place?: boolean;
  adhoc?: boolean;
}

export interface ConversationRecord extends WorkspaceProject {
  id: string;
  name: string;
  running?: boolean;
  collection?: string | null;
  path?: string;
  cli_attached?: boolean;
  studies?: Array<{ campaign: string }>;
  attachments?: ConversationAttachment[];
}

export interface WorkspaceStateLike {
  projects?: ConversationRecord[];
  project?: ConversationRecord | null;
  view?: string;
  readonly?: boolean;
  routing?: boolean;
  hosting?: HostingState | null;
  [key: string]: unknown;
}

export interface ProjectsBootstrapData {
  workspaces?: WorkspaceSpace[];
  collections?: CollectionRecord[];
  projects?: ConversationRecord[];
  allow_mutations?: boolean;
  hosting?: HostingState | null;
  [key: string]: unknown;
}

export interface ProjectsContext {
  hosted?: boolean;
  state?: WorkspaceStateLike;
  readonly?: () => boolean;
  project?: () => ConversationRecord | null;
  projects?: () => ConversationRecord[];
  setProject?: (next: ConversationRecord | null) => void;
  api?: <T = Record<string, unknown>>(
    path: string,
    payload?: unknown,
    options?: { signal?: AbortSignal },
  ) => Promise<T>;
  notify?: (message: unknown, error?: boolean) => void;
  toast?: (message: unknown, error?: boolean) => void;
  action?: (
    button: HTMLButtonElement | HTMLSelectElement,
    fn: () => Promise<void>,
  ) => Promise<void> | void;
  openProject?: (id: string) => Promise<unknown>;
  newConversation?: (collectionId?: string | null) => void;
  refreshProject?: (id?: string) => Promise<unknown>;
  reloadProjects?: () => Promise<unknown>;
  renderProject?: (force?: boolean) => void;
  view?: (name: string) => void;
  setView?: (name: string) => void;
  getView?: () => string;
}

export interface ProjectsRuntime {
  hosted: () => boolean;
  state: () => WorkspaceStateLike | null;
  readonly: () => boolean;
  project: () => ConversationRecord | null;
  projects: () => ConversationRecord[];
  setProject: (next: ConversationRecord | null) => void;
  getView: () => string;
  setView: (name: string) => void;
  api: <T = Record<string, unknown>>(
    path: string,
    payload?: unknown,
    options?: { signal?: AbortSignal },
  ) => Promise<T>;
  notify: (message: unknown, error?: boolean) => void;
  action: (
    control: HTMLButtonElement | HTMLSelectElement,
    fn: () => Promise<void>,
  ) => Promise<void>;
  openProject: (id: string) => Promise<unknown>;
  newConversation: (collectionId?: string | null) => void;
  refreshProject: (id?: string) => Promise<unknown>;
  reloadProjects: () => Promise<unknown>;
  renderProject: (force?: boolean) => void;
}

declare const state: WorkspaceStateLike | undefined;

function readClassicState(): WorkspaceStateLike | null {
  const g = globalThis as Record<string, unknown>;
  if (g.state && typeof g.state === "object") {
    return g.state as WorkspaceStateLike;
  }
  if (typeof state !== "undefined" && state && typeof state === "object") {
    return state;
  }
  return null;
}

export function detectHosted(ctx?: ProjectsContext | null): boolean {
  if (typeof ctx?.hosted === "boolean") return ctx.hosted;
  if (typeof document !== "undefined") {
    return Boolean(document.querySelector('meta[name="simjecture-hosted"]'));
  }
  return false;
}

export function resolveProjectsRuntime(getCtx: () => ProjectsContext | null): ProjectsRuntime {
  const g = () => globalThis as Record<string, unknown>;
  const getState = (): WorkspaceStateLike | null => getCtx()?.state ?? readClassicState();
  return {
    hosted: () => detectHosted(getCtx()),
    state: getState,
    readonly: () => {
      const ctx = getCtx();
      if (typeof ctx?.readonly === "function") return Boolean(ctx.readonly());
      return Boolean(getState()?.readonly);
    },
    project: () => {
      const ctx = getCtx();
      if (typeof ctx?.project === "function") return ctx.project();
      return getState()?.project ?? null;
    },
    projects: () => {
      const ctx = getCtx();
      if (typeof ctx?.projects === "function") return ctx.projects();
      const list = getState()?.projects;
      return Array.isArray(list) ? list : [];
    },
    setProject: (next) => {
      const ctx = getCtx();
      if (typeof ctx?.setProject === "function") {
        ctx.setProject(next);
        return;
      }
      const st = getState();
      if (st) st.project = next;
    },
    getView: () => {
      const ctx = getCtx();
      if (typeof ctx?.getView === "function") return ctx.getView();
      return String(getState()?.view || "home");
    },
    setView: (name) => {
      const ctx = getCtx();
      if (typeof ctx?.setView === "function") {
        ctx.setView(name);
        return;
      }
      if (typeof ctx?.view === "function") {
        ctx.view(name);
        return;
      }
      const fn = g().view;
      if (typeof fn === "function") (fn as (n: string) => void)(name);
    },
    api: async <T = Record<string, unknown>>(
      path: string,
      payload?: unknown,
      options?: { signal?: AbortSignal },
    ): Promise<T> => {
      const ctx = getCtx();
      const fn = ctx?.api ?? (g().api as ProjectsRuntime["api"] | undefined);
      if (typeof fn !== "function") throw new Error("Workspace API is unavailable");
      return fn<T>(path, payload, options);
    },
    notify: (message, error = false) => {
      const ctx = getCtx();
      const fn = ctx?.notify ?? ctx?.toast ?? (g().toast as ProjectsRuntime["notify"] | undefined);
      if (typeof fn === "function") {
        fn(message, error);
      } else {
        sharedToast(message, error);
      }
    },
    action: async (control, fn) => {
      const ctx = getCtx();
      const hostAction = ctx?.action ?? (g().action as ProjectsContext["action"] | undefined);
      if (typeof hostAction === "function") {
        await hostAction(control, fn);
        return;
      }
      await sharedAction(control as HTMLButtonElement, fn);
    },
    openProject: async (id) => {
      const ctx = getCtx();
      const fn = ctx?.openProject ?? (g().openProject as ((i: string) => Promise<unknown>) | undefined);
      if (typeof fn === "function") return fn(id);
      return null;
    },
    newConversation: (collectionId) => {
      const ctx = getCtx();
      if (typeof ctx?.newConversation === "function") {
        ctx.newConversation(collectionId);
        return;
      }
      const fn = g().startNewConversation as
        | ((options?: { collection?: string | null }) => void)
        | undefined;
      if (typeof fn === "function") {
        fn({ collection: collectionId ?? null });
        return;
      }
      if (typeof document !== "undefined") {
        document.getElementById("new-project")?.click();
      }
    },
    refreshProject: async (id) => {
      const ctx = getCtx();
      const fn =
        ctx?.refreshProject ??
        (g().refreshProject as ((i?: string) => Promise<unknown>) | undefined);
      if (typeof fn === "function") return fn(id);
      return null;
    },
    reloadProjects: async () => {
      const ctx = getCtx();
      const fn =
        ctx?.reloadProjects ?? (g().reloadProjects as (() => Promise<unknown>) | undefined);
      if (typeof fn === "function") return fn();
      return null;
    },
    renderProject: (force) => {
      const ctx = getCtx();
      const fn = ctx?.renderProject ?? (g().renderProject as ((f?: boolean) => void) | undefined);
      if (typeof fn === "function") fn(force);
    },
  };
}

export function spaceDisplayName(space: WorkspaceSpace | null | undefined): string {
  return space?.id === "personal"
    ? SimjectureI18n.t("ui.personal")
    : space?.name || SimjectureI18n.t("ui.personal");
}

export function expandedStorageKey(search?: string): string {
  return `simjecture-expanded-collections-${activeSpace(search)}`;
}

export function loadExpandedSet(target: Set<string>, search?: string): void {
  target.clear();
  try {
    const raw = JSON.parse(localStorage.getItem(expandedStorageKey(search)) || "[]");
    if (Array.isArray(raw)) {
      for (const id of raw) {
        if (typeof id === "string" && id) target.add(id);
      }
    }
  } catch {
    // Ignore storage failures.
  }
}

export function saveExpandedSet(source: Set<string>, search?: string): void {
  try {
    localStorage.setItem(expandedStorageKey(search), JSON.stringify([...source]));
  } catch {
    // Ignore storage failures.
  }
}

export function extractContextFromInit(
  arg1?: ProjectsBootstrapData | ProjectsContext | null,
  arg2?: ProjectsContext | null,
): ProjectsContext | null {
  const candidates = [arg1, arg2].filter(
    (entry): entry is Record<string, unknown> => Boolean(entry && typeof entry === "object"),
  );
  if (!candidates.length) return null;
  const merged: ProjectsContext = {};
  const ctxKeys: Array<keyof ProjectsContext> = [
    "hosted",
    "state",
    "readonly",
    "project",
    "projects",
    "setProject",
    "api",
    "notify",
    "toast",
    "action",
    "openProject",
    "newConversation",
    "refreshProject",
    "reloadProjects",
    "renderProject",
    "view",
    "setView",
    "getView",
  ];
  let found = false;
  for (const candidate of candidates) {
    for (const key of ctxKeys) {
      if (candidate[key] !== undefined) {
        (merged as Record<string, unknown>)[key] = candidate[key];
        found = true;
      }
    }
  }
  return found ? merged : null;
}

export interface WorkspaceResourcesApi {
  apply(preferOpen?: boolean): void;
}

export function createWorkspaceResources(): WorkspaceResourcesApi {
  const key = "simjecture-resources-open";
  const saved = (): string | null => {
    try {
      return localStorage.getItem(key);
    } catch {
      return null;
    }
  };
  function apply(preferOpen = true): void {
    const group = document.querySelector<HTMLDetailsElement>(".workspace-resources");
    if (!group) return;
    const choice = saved();
    group.open = choice === null ? preferOpen && window.innerHeight >= 860 : choice === "true";
  }
  const bind = () => {
    const group = document.querySelector<HTMLDetailsElement>(".workspace-resources");
    if (!group) return;
    apply();
    const summary = group.querySelector("summary");
    summary?.addEventListener("click", () => {
      try {
        localStorage.setItem(key, String(!group.open));
      } catch {
        // Ignore storage failures.
      }
    });
  };
  if (typeof document !== "undefined") {
    if (document.readyState === "loading") {
      document.addEventListener("DOMContentLoaded", bind);
    } else {
      bind();
    }
  }
  return { apply };
}
// i18n-technical-end
