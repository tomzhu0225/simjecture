import type { KnowledgeCapabilities, WorkspaceProject } from "../../types/api-workspace.d.ts";
import { copyToClipboard } from "../shared/clipboard.ts";
import { $, action as sharedAction, el, toast as sharedToast } from "../shared/dom.ts";
import { icon } from "../shared/icons.ts";
import { scrollIntoViewSafe } from "../shared/motion.ts";
import { workspaceURL } from "../shared/url.ts";
import { safeExternalHttpUrl, safeHref } from "../shared/url-safety.ts";

export interface KnowledgeSourceRecord {
  id: string;
  name: string;
  kind?: string;
  path?: string;
  state: string;
  enabled: boolean;
  excludes?: string[];
  documents?: number;
  progress?: number;
  checked?: number;
  error?: string;
  issues?: Array<{ path: string; message: string }>;
}

export interface KnowledgeSearchItem {
  id: string;
  revision?: string;
  chunk?: number;
  kind: string;
  source_name: string;
  title: string;
  snippet?: string;
  location?: string;
  path?: string;
}

export interface KnowledgeDocumentRecord {
  id: string;
  revision?: string;
  chunk: number;
  chunks: number;
  title: string;
  source: string;
  source_name: string;
  source_state?: string;
  path: string;
  location: string;
  indexed?: number;
  current?: boolean;
  url: string;
  text: string;
  warning?: string;
  downloadable?: boolean;
  conversation?: string;
  turn?: string | number;
}

export interface KnowledgeReference {
  id: string;
  revision?: string;
  chunk: number;
  title: string;
  source: string;
}

export interface KnowledgeCitation {
  title: string;
  location: string;
  url: string;
}

export interface KnowledgeProjectRecord extends WorkspaceProject {
  id: string;
  name?: string;
  running?: boolean;
  knowledge_sources?: string[] | null;
}

export interface KnowledgeBootstrapData {
  knowledge_available?: boolean;
  knowledge_capabilities?: KnowledgeCapabilities & {
    external_access?: boolean;
    kinds?: string[];
  };
  [key: string]: unknown;
}

export interface KnowledgeContext {
  hosted?: boolean;
  state?: {
    project?: KnowledgeProjectRecord | null;
    view?: string;
    readonly?: boolean;
    [key: string]: unknown;
  };
  readonly?: () => boolean;
  project?: () => KnowledgeProjectRecord | null;
  getView?: () => string;
  api?: <T = Record<string, unknown>>(
    path: string,
    payload?: unknown,
    options?: { signal?: AbortSignal },
  ) => Promise<T>;
  notify?: (message: unknown, error?: boolean) => void;
  toast?: (message: unknown, error?: boolean) => void;
  action?: (button: HTMLButtonElement, fn: () => Promise<void>) => Promise<void> | void;
  openProject?: (id: string) => Promise<unknown>;
  mode?: (next: string) => void;
}

export interface WorkspaceKnowledgeApi {
  init(
    dataOrCtx?: KnowledgeBootstrapData | KnowledgeContext | null,
    maybeCtx?: KnowledgeContext | null,
  ): void;
  show(): Promise<void>;
  refresh(): Promise<void>;
  renderComposer(): void;
  renderCitations(article: HTMLElement, citations?: KnowledgeCitation[] | null): void;
  openRoute(params: URLSearchParams): Promise<void>;
  selection(): string[] | null;
  references(id: string | null | undefined): KnowledgeReference[];
  clear(id: string | null | undefined, sent: KnowledgeReference[]): void;
  newConversation(): void;
  transferHome(id: string): void;
}

declare const state: KnowledgeContext["state"] | undefined;

function readClassicState(): KnowledgeContext["state"] | null {
  const g = globalThis as Record<string, unknown>;
  if (g.state && typeof g.state === "object") {
    return g.state as KnowledgeContext["state"];
  }
  if (typeof state !== "undefined" && state && typeof state === "object") {
    return state;
  }
  return null;
}

// i18n-technical-start: DI context key extraction for WorkspaceKnowledge
function extractKnowledgeCtx(
  arg1?: KnowledgeBootstrapData | KnowledgeContext | null,
  arg2?: KnowledgeContext | null,
): KnowledgeContext | null {
  const merged: KnowledgeContext = {};
  const keys: Array<keyof KnowledgeContext> = [
    "hosted",
    "state",
    "readonly",
    "project",
    "getView",
    "api",
    "notify",
    "toast",
    "action",
    "openProject",
    "mode",
  ];
  let found = false;
  for (const cand of [arg1, arg2]) {
    if (!cand || typeof cand !== "object") continue;
    const rec = cand as Record<string, unknown>;
    for (const k of keys) {
      if (rec[k] !== undefined) {
        (merged as Record<string, unknown>)[k] = rec[k];
        found = true;
      }
    }
  }
  return found ? merged : null;
}
// i18n-technical-end

export function createWorkspaceKnowledge(): WorkspaceKnowledgeApi {
  let ctx: KnowledgeContext | null = null;
  let enabled = false;
  let boundEvents = false;
  let sources: KnowledgeSourceRecord[] = [];
  let category = "all";
  let selected: KnowledgeDocumentRecord | null = null;
  let requestSeq = 0;
  let previewSeq = 0;
  let refreshSeq = 0;
  let accessSeq = 0;
  let searchController: AbortController | null = null;
  let previewController: AbortController | null = null;
  let refreshController: AbortController | null = null;
  let accessController: AbortController | null = null;
  let homeSelection: string[] | null = null;
  let pickerScope: "home" | "conversation" = "home";
  let pickerProject: string | null = null;
  let access: { mcp?: Record<string, unknown>; cli?: string; sync?: string } | null = null;
  let sourceRevision = "";
  let composerSig = "";
  let lastPreviewProjectSig = "";
  let choosing = false;
  const drafts = new Map<string, KnowledgeReference[]>();

  const g = () => globalThis as Record<string, unknown>;
  const getState = () => ctx?.state ?? readClassicState();
  const isHosted = () =>
    typeof ctx?.hosted === "boolean"
      ? ctx.hosted
      : typeof document !== "undefined" &&
        Boolean(document.querySelector('meta[name="simjecture-hosted"]'));
  const isReadonly = () =>
    typeof ctx?.readonly === "function" ? Boolean(ctx.readonly()) : Boolean(getState()?.readonly);
  const currentProject = () =>
    typeof ctx?.project === "function" ? ctx.project() : (getState()?.project ?? null);
  const currentView = () =>
    typeof ctx?.getView === "function" ? ctx.getView() : String(getState()?.view || "home");
  const callApi = async <T = Record<string, unknown>>(
    path: string,
    payload?: unknown,
    options?: { signal?: AbortSignal },
  ): Promise<T> => {
    const fn = ctx?.api ?? (g().api as KnowledgeContext["api"] | undefined);
    if (typeof fn !== "function") throw new Error(SimjectureI18n.t("ui.request-failed", { p0: 0 }));
    return fn<T>(path, payload, options);
  };
  const notify = (message: unknown, isError = false) => {
    const fn = ctx?.notify ?? ctx?.toast ?? (g().toast as KnowledgeContext["notify"] | undefined);
    if (typeof fn === "function") fn(message, isError);
    else sharedToast(message, isError);
  };
  const runAction = async (btn: HTMLButtonElement, fn: () => Promise<void>) => {
    const hostAction = ctx?.action ?? (g().action as KnowledgeContext["action"] | undefined);
    if (typeof hostAction === "function") {
      await hostAction(btn, fn);
      return;
    }
    await sharedAction(btn, fn);
  };
  const openProject = async (id: string) => {
    const fn = ctx?.openProject ?? (g().openProject as ((i: string) => Promise<unknown>) | undefined);
    if (typeof fn === "function") return fn(id);
    return null;
  };
  const setMode = (next: string) => {
    const fn = ctx?.mode ?? (g().mode as ((m: string) => void) | undefined);
    if (typeof fn === "function") fn(next);
  };

  const names: Record<string, unknown> = {
    all: SimjectureI18n.message("ui.all"),
    code: SimjectureI18n.message("ui.code"),
    papers: SimjectureI18n.message("ui.papers"),
    slides: SimjectureI18n.message("ui.slides"),
    documents: SimjectureI18n.message("ui.documents"),
    conversations: SimjectureI18n.message("ui.conversations"),
    studies: SimjectureI18n.message("ui.studies"),
  };

  const refs = (key: string | null | undefined): KnowledgeReference[] =>
    key ? drafts.get(key) || [] : [];

  const ago = (value: number | undefined): string =>
    value ? new Date(value * 1000).toLocaleString() : SimjectureI18n.t("ui.not-indexed-yet");

  function setError(message: unknown): void {
    const errEl = $("knowledge-error");
    if (!errEl) return;
    errEl.hidden = !message;
    SimjectureI18n.content(errEl, message);
  }

  function makeButton(
    label: unknown,
    handler: () => void | Promise<void>,
    cls = "secondary",
  ): HTMLButtonElement {
    const node = el("button", label, cls);
    node.type = "button";
    node.onclick = () => {
      void handler();
    };
    return node;
  }

  function renderPreviewActions(
    container: HTMLElement,
    result: KnowledgeDocumentRecord,
  ): void {
    container.replaceChildren();
    const ro = isReadonly();
    const proj = currentProject();
    const discuss = makeButton(
      SimjectureI18n.message("ui.discuss-this"),
      () => attach(result, true),
      "primary",
    );
    discuss.disabled = ro;
    container.append(discuss);
    if (proj) {
      const add = makeButton(
        SimjectureI18n.message("ui.use-in-conversation"),
        () => attach(result, false),
      );
      add.disabled = ro || Boolean(proj.running);
      SimjectureI18n.attribute(add, "title", () =>
        SimjectureI18n.t("ui.add-to", { p0: currentProject()?.name || "" }),
      );
      container.append(add);
    }
    if (result.downloadable) {
      const link = el("a", SimjectureI18n.message("ui.download-original"), "secondary");
      link.href = workspaceURL(
        `/api/workspace/knowledge-original?${new URLSearchParams({ id: result.id, revision: result.revision || "" })}`,
      );
      container.append(link);
    } else if (result.conversation) {
      const link = el("a", SimjectureI18n.message("ui.open-conversation"), "secondary");
      const hashParams = new URLSearchParams({
        project: result.conversation,
        ...(result.turn ? { turn: String(result.turn) } : {}),
      });
      link.href = `${workspaceURL("/workspace")}#${hashParams}`;
      container.append(link);
    }
    container.append(
      makeButton(
        SimjectureI18n.message("ui.copy-citation"),
        async () => {
          const outcome = await copyToClipboard(
            `[${result.title} \u00b7 ${result.location}](${result.url})`,
          );
          if (outcome === "copied") {
            notify(SimjectureI18n.message("ui.citation-copied"));
          } else {
            notify(SimjectureI18n.t("ui.request-failed", { p0: 0 }), true);
          }
        },
        "quiet",
      ),
    );
  }

  function syncPreviewActionsForProject(): void {
    if (!selected) return;
    const proj = currentProject();
    const sig = `${proj?.id || ""}:${proj?.name || ""}:${Boolean(proj?.running)}:${isReadonly()}`;
    if (sig === lastPreviewProjectSig) return;
    lastPreviewProjectSig = sig;
    const actionsEl = document.querySelector<HTMLElement>(
      "#knowledge-preview .knowledge-preview-actions",
    );
    if (actionsEl) {
      renderPreviewActions(actionsEl, selected);
    }
  }

  async function refresh(): Promise<void> {
    if (!enabled) return;
    if (refreshController) refreshController.abort();
    const controller = new AbortController();
    refreshController = controller;
    const seq = ++refreshSeq;
    const data = await callApi<{ sources?: KnowledgeSourceRecord[] }>(
      "knowledge-status",
      undefined,
      { signal: controller.signal },
    );
    if (seq !== refreshSeq || controller.signal.aborted) return;
    sources = Array.isArray(data.sources) ? data.sources : [];
    const countEl = $("knowledge-source-count");
    if (countEl) {
      SimjectureI18n.content(countEl, sources.filter((s) => s.enabled).length);
    }
    const revision = JSON.stringify(sources);
    if (revision !== sourceRevision) {
      sourceRevision = revision;
      const filterEl = $<HTMLSelectElement>("knowledge-source-filter");
      if (filterEl) {
        const previous = filterEl.value;
        filterEl.replaceChildren(
          SimjectureI18n.bindText(new Option("", ""), () =>
            SimjectureI18n.t("ui.all-connected-sources"),
          ),
        );
        for (const source of sources.filter((s) => s.enabled)) {
          filterEl.add(new Option(source.name, source.id));
        }
        if (sources.some((s) => s.id === previous && s.enabled)) {
          filterEl.value = previous;
        }
      }
      renderSources();
      const searchPanel = $("knowledge-search-panel");
      if (currentView() === "knowledge" && searchPanel && !searchPanel.hidden) {
        await search();
      }
    }
    renderComposer();
  }

  function tab(name: string): void {
    for (const node of document.querySelectorAll<HTMLElement>("[data-knowledge-tab]")) {
      if (node.dataset.knowledgeTab === name) node.setAttribute("aria-current", "page");
      else node.removeAttribute("aria-current");
    }
    for (const section of ["search", "sources", "access"]) {
      const panel = $(`knowledge-${section}-panel`);
      if (panel) panel.hidden = name !== section;
    }
    if (name !== "access") {
      if (accessController) {
        accessController.abort();
        accessController = null;
      }
      return;
    }
    if (accessController) accessController.abort();
    const controller = new AbortController();
    accessController = controller;
    const seq = ++accessSeq;
    const copyBtn = $<HTMLButtonElement>("knowledge-copy-mcp");
    if (copyBtn) copyBtn.disabled = !access?.mcp;
    callApi<{ mcp?: Record<string, unknown>; cli?: string; sync?: string }>(
      "knowledge-access",
      undefined,
      { signal: controller.signal },
    )
      .then((data) => {
        if (seq !== accessSeq || controller.signal.aborted) return;
        access = data;
        const mcpEl = $("knowledge-mcp-config");
        if (mcpEl) SimjectureI18n.content(mcpEl, JSON.stringify(data.mcp, null, 2));
        const cliEl = $("knowledge-cli");
        if (cliEl) SimjectureI18n.content(cliEl, data.cli || "");
        const syncEl = $("knowledge-sync-cli");
        if (syncEl) SimjectureI18n.content(syncEl, data.sync || "");
        if (copyBtn) copyBtn.disabled = !access?.mcp;
      })
      .catch((err: unknown) => {
        if (controller.signal.aborted || seq !== accessSeq) return;
        setError(err instanceof Error ? err.message : String(err));
      });
  }

  async function show(): Promise<void> {
    if (!enabled) return;
    setError("");
    await refresh();
    const results = $("knowledge-results");
    if (results && !results.children.length) await search();
  }

  async function search(): Promise<void> {
    if (!enabled) return;
    if (searchController) searchController.abort();
    const controller = new AbortController();
    searchController = controller;
    const serial = ++requestSeq;
    const query = $<HTMLInputElement>("knowledge-query")?.value.trim() || "";
    const params = new URLSearchParams({ q: query, kind: category });
    const sourceFilter = $<HTMLSelectElement>("knowledge-source-filter")?.value || "";
    if (sourceFilter) params.set("source", sourceFilter);
    const summaryEl = $("knowledge-results-summary");
    if (summaryEl) SimjectureI18n.bindText(summaryEl, () => SimjectureI18n.t("ui.searching"));
    try {
      const data = await callApi<{ results?: KnowledgeSearchItem[] }>(
        `knowledge-search?${params}`,
        undefined,
        { signal: controller.signal },
      );
      if (serial !== requestSeq || controller.signal.aborted) return;
      const items = Array.isArray(data.results) ? data.results : [];
      setError("");
      const resultsEl = $("knowledge-results");
      resultsEl?.replaceChildren();
      const indexing = sources.some((s) => s.enabled && ["pending", "indexing"].includes(s.state));
      if (summaryEl) {
        SimjectureI18n.bindText(summaryEl, () => {
          const count = items.length;
          const label = SimjectureI18n.t(query ? "ui.matching-sources" : "ui.recent-sources");
          const noun =
            SimjectureI18n.getLanguage() === "en" && count === 1
              ? label.replace(/s$/, "")
              : label;
          return `${count}${count === 30 ? "+" : ""} ${noun}${indexing ? SimjectureI18n.t("ui.library-is-updating") : ""}`;
        });
      }
      for (const item of items) {
        const node = makeButton("", () => preview(item), "knowledge-result");
        node.classList.toggle("selected", selected?.id === item.id);
        node.dataset.document = item.id;
        node.append(
          el(
            "span",
            SimjectureI18n.live(() => `${names[item.kind] || item.kind} \u00b7 ${item.source_name}`),
            "knowledge-result-meta",
          ),
          el("h3", item.title),
          el("p", item.snippet || item.location || ""),
          el("p", item.path || "", "knowledge-result-path"),
        );
        resultsEl?.append(node);
      }
      if (!items.length && resultsEl) {
        const empty = el("div", undefined, "knowledge-empty");
        empty.append(
          el(
            "h2",
            SimjectureI18n.live(() =>
              query
                ? SimjectureI18n.t("ui.no-matching-sources-yet")
                : SimjectureI18n.t("ui.your-research-within-reach"),
            ),
          ),
          el(
            "p",
            SimjectureI18n.live(() =>
              query
                ? SimjectureI18n.t(
                    "ui.try-a-distinctive-phrase-a-filename-or-fewer-words-check-sources-if-",
                  )
                : isHosted()
                  ? SimjectureI18n.t(
                      "ui.completed-replies-from-your-conversations-in-this-workspace-will-app",
                    )
                  : SimjectureI18n.t(
                      "ui.connect-a-research-folder-to-find-papers-code-and-notes-completed-co",
                    ),
            ),
          ),
          makeButton(SimjectureI18n.message("ui.view-connected-sources"), () => tab("sources")),
        );
        resultsEl.append(empty);
      }
    } catch (err) {
      if (serial === requestSeq && !controller.signal.aborted) {
        setError(err instanceof Error ? err.message : String(err));
        if (summaryEl) {
          SimjectureI18n.bindText(summaryEl, () => SimjectureI18n.t("ui.search-could-not-finish"));
        }
      }
    }
  }

  async function preview(
    item: { id: string | null; revision?: string | null; chunk?: number },
    navigate = true,
  ): Promise<void> {
    if (!enabled || !item.id) return;
    if (previewController) previewController.abort();
    const controller = new AbortController();
    previewController = controller;
    const serial = ++previewSeq;
    const params = new URLSearchParams({ id: item.id, chunk: String(item.chunk || 0) });
    if (item.revision) params.set("revision", item.revision);
    try {
      const result = await callApi<KnowledgeDocumentRecord>(
        `knowledge-read?${params}`,
        undefined,
        { signal: controller.signal },
      );
      if (serial !== previewSeq || controller.signal.aborted) return;
      selected = result;
      lastPreviewProjectSig = "";
      setError("");
      tab("search");
      if (navigate && result.url) history.replaceState(null, "", result.url);
      const resultsEl = $("knowledge-results");
      if (resultsEl) {
        for (const node of Array.from(resultsEl.children)) {
          (node as HTMLElement).classList.toggle(
            "selected",
            (node as HTMLElement).dataset.document === result.id,
          );
        }
      }
      const header = el("div", undefined, "knowledge-preview-header");
      const revShort = String(result.revision || "").slice(0, 12);
      header.append(
        el("h2", result.title),
        el("p", `${result.source_name} / ${result.path}`),
        el(
          "p",
          SimjectureI18n.live(() =>
            result.indexed
              ? SimjectureI18n.t("ui.indexed", { p0: result.location, p1: ago(result.indexed) })
              : `${result.location} \u00b7 ${SimjectureI18n.t("ui.not-indexed-yet")}`,
          ),
        ),
        el(
          "p",
          SimjectureI18n.live(() =>
            SimjectureI18n.t("ui.revision", {
              p0: revShort,
              p1: result.current ? "" : SimjectureI18n.t("ui.preserved-earlier-version"),
            }),
          ),
        ),
      );
      const actions = el("div", undefined, "knowledge-preview-actions");
      renderPreviewActions(actions, result);
      const proj = currentProject();
      lastPreviewProjectSig = `${proj?.id || ""}:${proj?.name || ""}:${Boolean(proj?.running)}:${isReadonly()}`;
      header.append(actions);

      const pager = el("div", undefined, "knowledge-pagination");
      const previous = makeButton(SimjectureI18n.message("ui.previous"), () =>
        preview({ ...result, chunk: result.chunk - 1 }),
      );
      const next = makeButton(SimjectureI18n.message("ui.next-2"), () =>
        preview({ ...result, chunk: result.chunk + 1 }),
      );
      previous.disabled = result.chunk === 0;
      next.disabled = result.chunk + 1 >= result.chunks;
      pager.append(
        previous,
        el(
          "span",
          SimjectureI18n.live(() =>
            SimjectureI18n.t("ui.section-of", { p0: result.chunk + 1, p1: result.chunks }),
          ),
        ),
        next,
      );
      const previewEl = $("knowledge-preview");
      if (previewEl) {
        previewEl.replaceChildren(header, el("pre", result.text, "knowledge-preview-body"), pager);
        if (result.warning) previewEl.append(el("p", result.warning, "knowledge-note"));
        if (!result.current || result.source_state === "unavailable") {
          previewEl.append(
            el(
              "p",
              SimjectureI18n.message(
                "ui.this-is-a-retained-indexed-passage-the-current-source-has-changed-wa",
              ),
              "knowledge-note",
            ),
          );
        }
        if (matchMedia("(max-width:1100px)").matches && navigate) {
          scrollIntoViewSafe(previewEl, { behavior: "smooth", block: "start" });
        }
      }
    } catch (err) {
      if (serial === previewSeq && !controller.signal.aborted) {
        setError(err instanceof Error ? err.message : String(err));
      }
    }
  }

  function renderSources(): void {
    const host = $("knowledge-sources");
    if (!host) return;
    host.replaceChildren();
    const states: Record<string, unknown> = {
      pending: SimjectureI18n.message("ui.queued"),
      indexing: SimjectureI18n.message("ui.updating"),
      ready: SimjectureI18n.message("ui.up-to-date"),
      attention: SimjectureI18n.message("ui.needs-attention"),
      unavailable: SimjectureI18n.message("ui.unavailable-2"),
    };
    const ro = isReadonly();
    for (const source of sources) {
      const card = el("article", undefined, "knowledge-source-card");
      const header = el("header");
      const title = el("div");
      title.append(
        el("h3", source.name),
        el(
          "p",
          SimjectureI18n.live(() =>
            source.kind === "folder"
              ? source.path || ""
              : SimjectureI18n.t("ui.available-within-this-workspace"),
          ),
        ),
      );
      const stateClass = source.enabled
        ? `knowledge-source-state ${source.state}`
        : "knowledge-source-state";
      header.append(
        title,
        el(
          "span",
          SimjectureI18n.live(() =>
            source.enabled ? states[source.state] || source.state : SimjectureI18n.t("ui.disabled"),
          ),
          stateClass,
        ),
      );
      card.append(header);
      if (source.excludes?.length) {
        const excludes = source.excludes;
        card.append(
          el(
            "p",
            SimjectureI18n.live(() =>
              SimjectureI18n.t("ui.excluded-paths", { p0: excludes.join(", ") }),
            ),
          ),
        );
      }
      const footer = el("footer");
      footer.append(
        el(
          "p",
          SimjectureI18n.live(() =>
            SimjectureI18n.t("ui.indexed-items", {
              p0: (source.documents || 0).toLocaleString(),
              p1:
                source.state === "indexing"
                  ? SimjectureI18n.t("ui.items-checked", {
                      p0: (source.progress || 0).toLocaleString(),
                    })
                  : source.checked
                    ? SimjectureI18n.t("ui.checked", { p0: ago(source.checked) })
                    : SimjectureI18n.t("ui.not-indexed-yet"),
            }),
          ),
        ),
      );
      const controls = el("div");
      const toggle = makeButton(
        SimjectureI18n.live(() =>
          source.enabled ? SimjectureI18n.t("ui.disable") : SimjectureI18n.t("ui.enable"),
        ),
        () =>
          runAction(toggle, async () => {
            await callApi("knowledge-configure", { id: source.id, enabled: !source.enabled });
            await refresh();
            await search();
          }),
        "quiet",
      );
      toggle.disabled = ro;
      controls.append(toggle);
      if (source.kind === "folder") {
        const remove = makeButton(
          SimjectureI18n.message("ui.disconnect"),
          () =>
            runAction(remove, async () => {
              await callApi("knowledge-configure", { id: source.id, remove: true });
              await refresh();
              await search();
              notify(
                SimjectureI18n.message(
                  "ui.folder-disconnected-from-this-workspace-original-files-are-unchanged",
                ),
              );
            }),
          "quiet",
        );
        remove.disabled = ro;
        controls.append(remove);
      }
      footer.append(controls);
      card.append(footer);
      if (source.error) card.append(el("p", source.error, "error-text"));
      if (source.issues?.length) {
        const issues = source.issues;
        const details = el("details");
        const list = el("ul");
        details.append(
          el(
            "summary",
            SimjectureI18n.live(() =>
              SimjectureI18n.t("ui.indexing-notes", {
                p0: issues.length,
                p1: issues.length === 30 ? "+" : "",
              }),
            ),
          ),
        );
        for (const issue of issues) list.append(el("li", `${issue.path}: ${issue.message}`));
        details.append(list);
        card.append(details);
      }
      host.append(card);
    }
  }

  async function choose(scope: "home" | "conversation"): Promise<void> {
    const dialog = $<HTMLDialogElement>("knowledge-selection-dialog");
    if (choosing || !dialog || dialog.open) return;
    choosing = true;
    try {
      await refresh();
      if (dialog.open) return;
      const proj = currentProject();
      if (scope === "conversation" && !proj) return;
      pickerScope = scope;
      pickerProject = proj?.id || null;
      const selection = scope === "home" ? homeSelection : (proj?.knowledge_sources ?? null);
      const errEl = $("knowledge-selection-error");
      if (errEl) SimjectureI18n.content(errEl, "");
      const inheritEl = $<HTMLInputElement>("knowledge-inherit");
      if (inheritEl) inheritEl.checked = selection === null;
      const listEl = $("knowledge-selection-list");
      listEl?.replaceChildren();
      for (const source of sources.filter((s) => s.enabled)) {
        const label = el("label", undefined, "knowledge-source-choice");
        const input = document.createElement("input");
        input.type = "checkbox";
        input.value = source.id;
        input.checked = selection === null || selection.includes(source.id);
        input.disabled = selection === null;
        label.append(input, el("span", source.name));
        listEl?.append(label);
      }
      dialog.showModal();
    } catch (err) {
      notify(err instanceof Error ? err.message : String(err), true);
    } finally {
      choosing = false;
    }
  }

  function renderComposer(): void {
    if (!enabled) return;
    syncPreviewActionsForProject();
    const proj = currentProject();
    const ro = isReadonly();
    const nextSig = JSON.stringify([
      ro,
      proj?.id || "",
      Boolean(proj?.running),
      homeSelection,
      proj?.knowledge_sources ?? null,
      sources.map((s) => [s.id, s.enabled]),
      refs("home").map((r) => [r.id, r.revision || "", r.chunk, r.title]),
      refs(proj?.id).map((r) => [r.id, r.revision || "", r.chunk, r.title]),
    ]);
    if (nextSig === composerSig) return;
    composerSig = nextSig;

    for (const scope of ["home", "conversation"] as const) {
      const selection = scope === "home" ? homeSelection : (proj?.knowledge_sources ?? null);
      const count = sources.filter(
        (s) => s.enabled && (selection === null || selection.includes(s.id)),
      ).length;
      const picker = $<HTMLButtonElement>(`${scope}-knowledge-picker`);
      if (picker) {
        const label = document.createElement("span");
        SimjectureI18n.bindText(label, () =>
          SimjectureI18n.t("ui.knowledge", {
            p0: count,
            p1: SimjectureI18n.t(count === 1 ? "ui.knowledge-source" : "ui.knowledge-sources-count"),
          }),
        );
        picker.replaceChildren(icon("library", { size: 14 }), document.createTextNode(" "), label);
        picker.disabled = ro || (scope === "conversation" && Boolean(proj?.running));
      }
      const target = $(`${scope}-knowledge-refs`);
      const draftKey = scope === "home" ? "home" : proj?.id || null;
      if (!target) continue;
      target.replaceChildren();
      for (const ref of refs(draftKey)) {
        const chip = el("span", undefined, "knowledge-reference-chip");
        chip.append(el("span", ref.title));
        const remove = makeButton(
          undefined,
          () => {
            if (!draftKey) return;
            drafts.set(
              draftKey,
              refs(draftKey).filter((r) => r !== ref),
            );
            composerSig = "";
            renderComposer();
          },
          "",
        );
        remove.append(icon("close", { size: 12 }));
        SimjectureI18n.attribute(remove, "aria-label", () =>
          SimjectureI18n.t("ui.remove-reference", { p0: ref.title }),
        );
        chip.append(remove);
        target.append(chip);
      }
    }
  }

  async function attach(result: KnowledgeDocumentRecord, fresh: boolean): Promise<void> {
    try {
      const proj = currentProject();
      const target = fresh || !proj ? "home" : proj.id;
      let selection = target === "home" ? homeSelection : (proj?.knowledge_sources ?? null);
      if (selection && !selection.includes(result.source)) {
        selection = [...selection, result.source];
        if (target === "home") {
          homeSelection = selection;
        } else if (proj) {
          await callApi("knowledge-selection", { project: target, sources: selection });
          proj.knowledge_sources = selection;
        }
      }
      const reference: KnowledgeReference = {
        id: result.id,
        revision: result.revision,
        chunk: result.chunk,
        title: result.title,
        source: result.source,
      };
      if (target === "home") {
        $("new-project")?.click();
        drafts.set("home", [reference]);
        const firstReq = $<HTMLTextAreaElement>("first-request");
        if (firstReq) {
          firstReq.value = SimjectureI18n.t("ui.discuss-source-prompt", { title: result.title });
          globalThis.WorkspaceComposer?.update("first-request");
          firstReq.focus();
        }
      } else {
        const deduped = refs(target).filter(
          (r) => r.id !== result.id || r.chunk !== result.chunk,
        );
        if (deduped.length >= 8) {
          throw new Error(SimjectureI18n.t("ui.choose-at-most-eight-reference-passages"));
        }
        drafts.set(target, [...deduped, reference]);
        const opened = await openProject(target);
        if (opened === false) return;
        setMode("interactive");
        const chatInput = $<HTMLTextAreaElement>("chat-input");
        if (chatInput) {
          if (!chatInput.value.trim()) {
            chatInput.value = SimjectureI18n.t("ui.use-source-prompt", { title: result.title });
          }
          globalThis.WorkspaceComposer?.update("chat-input");
          chatInput.focus();
        }
      }
      composerSig = "";
      renderComposer();
      notify(SimjectureI18n.message("ui.source-attached-edit-your-question-and-send-when-ready"));
    } catch (err) {
      notify(err instanceof Error ? err.message : String(err), true);
    }
  }

  function renderCitations(
    article: HTMLElement,
    citations?: KnowledgeCitation[] | null,
  ): void {
    if (!citations?.length) return;
    const details = el("details", undefined, "knowledge-citations");
    details.append(
      el(
        "summary",
        SimjectureI18n.live(() => SimjectureI18n.t("ui.sources-used", { p0: citations.length })),
      ),
    );
    for (const citation of citations) {
      const label = `${citation.title} \u00b7 ${citation.location}`;
      const href = safeHref(citation.url);
      if (href) {
        const link = el("a", label);
        link.href = href;
        if (safeExternalHttpUrl(href)) {
          link.target = "_blank";
          link.rel = "noopener noreferrer";
        }
        details.append(link);
      } else {
        details.append(el("span", label));
      }
    }
    article.append(details);
  }

  function init(
    dataOrCtx?: KnowledgeBootstrapData | KnowledgeContext | null,
    maybeCtx?: KnowledgeContext | null,
  ): void {
    const extracted = extractKnowledgeCtx(dataOrCtx, maybeCtx);
    if (extracted) ctx = { ...(ctx || {}), ...extracted };
    const data =
      dataOrCtx && typeof dataOrCtx === "object" ? (dataOrCtx as KnowledgeBootstrapData) : null;
    if (!data || data.knowledge_available === undefined) return;
    enabled = Boolean(data.knowledge_available);
    if (!enabled) return;

    const nav = $("knowledge-nav");
    if (nav) nav.hidden = false;
    const homeKnow = $("home-knowledge");
    if (homeKnow) homeKnow.hidden = false;
    const convKnow = $("conversation-knowledge");
    if (convKnow) convKnow.hidden = false;
    const connectBtn = $<HTMLButtonElement>("knowledge-connect");
    if (connectBtn) {
      connectBtn.disabled = isReadonly();
      connectBtn.hidden = data.knowledge_capabilities?.connect_folders === false;
    }
    const accessTab = document.querySelector<HTMLElement>('[data-knowledge-tab="access"]');
    if (accessTab) accessTab.hidden = data.knowledge_capabilities?.external_access === false;
    if (isHosted()) {
      const introP = document.querySelector<HTMLElement>(
        "#knowledge-sources-panel .knowledge-section-intro p",
      );
      if (introP) {
        SimjectureI18n.bindText(introP, () =>
          SimjectureI18n.t(
            "ui.completed-replies-from-your-conversations-in-this-workspace-search-a",
          ),
        );
      }
      const priv = $("knowledge-privacy-note");
      if (priv) {
        SimjectureI18n.bindText(priv, () =>
          SimjectureI18n.t("ui.private-to-your-account-and-workspace"),
        );
      }
    }
    const refreshBtn = $<HTMLButtonElement>("knowledge-refresh");
    if (refreshBtn) refreshBtn.disabled = isReadonly();

    const kindsHost = $("knowledge-kinds");
    if (kindsHost) {
      kindsHost.replaceChildren();
      for (const [value, name] of Object.entries(names)) {
        if (data.knowledge_capabilities?.kinds && !data.knowledge_capabilities.kinds.includes(value)) {
          continue;
        }
        const node = makeButton(name, () => {
          category = value;
          for (const child of Array.from(kindsHost.children)) {
            child.setAttribute("aria-pressed", String(child === node));
          }
          void search();
        });
        node.setAttribute("aria-pressed", String(value === category));
        kindsHost.append(node);
      }
    }

    if (!boundEvents) {
      boundEvents = true;
      for (const node of document.querySelectorAll<HTMLElement>("[data-knowledge-tab]")) {
        node.onclick = () => {
          if (node.dataset.knowledgeTab) tab(node.dataset.knowledgeTab);
        };
      }
      if (connectBtn) {
        connectBtn.onclick = () => {
          const errEl = $("knowledge-folder-error");
          if (errEl) SimjectureI18n.content(errEl, "");
          $<HTMLDialogElement>("knowledge-folder-dialog")?.showModal();
          $("knowledge-folder-path")?.focus();
        };
      }
      const folderClose = $("knowledge-folder-close");
      if (folderClose) {
        folderClose.onclick = () => $<HTMLDialogElement>("knowledge-folder-dialog")?.close();
      }
      const folderForm = $<HTMLFormElement>("knowledge-folder-form");
      if (folderForm) {
        folderForm.onsubmit = async (event) => {
          event.preventDefault();
          const submit =
            (event.submitter as HTMLButtonElement | null) ||
            folderForm.querySelector<HTMLButtonElement>('button[type="submit"]');
          if (submit) submit.disabled = true;
          try {
            await callApi("knowledge-source", {
              path: $<HTMLInputElement>("knowledge-folder-path")?.value || "",
              name: $<HTMLInputElement>("knowledge-folder-name")?.value || "",
              excludes: ($<HTMLTextAreaElement>("knowledge-folder-excludes")?.value || "")
                .split("\n")
                .map((x) => x.trim())
                .filter(Boolean),
            });
            $<HTMLDialogElement>("knowledge-folder-dialog")?.close();
            folderForm.reset();
            await refresh();
            tab("sources");
            notify(SimjectureI18n.message("ui.folder-connected-indexing-has-started"));
          } catch (err) {
            const errEl = $("knowledge-folder-error");
            if (errEl) {
              SimjectureI18n.content(errEl, err instanceof Error ? err.message : String(err));
            }
          } finally {
            if (submit) submit.disabled = false;
          }
        };
      }
      const searchForm = $<HTMLFormElement>("knowledge-search-form");
      if (searchForm) {
        searchForm.onsubmit = (event) => {
          event.preventDefault();
          void search();
        };
      }
      const filterEl = $<HTMLSelectElement>("knowledge-source-filter");
      if (filterEl) filterEl.onchange = () => void search();
      if (refreshBtn) {
        refreshBtn.onclick = () => {
          void runAction(refreshBtn, async () => {
            await callApi("knowledge-refresh", {});
            notify(SimjectureI18n.message("ui.checking-connected-sources-for-changes"));
            await refresh();
          });
        };
      }
      const homePicker = $("home-knowledge-picker");
      if (homePicker) homePicker.onclick = () => void choose("home");
      const convPicker = $("conversation-knowledge-picker");
      if (convPicker) convPicker.onclick = () => void choose("conversation");
      const selClose = $("knowledge-selection-close");
      if (selClose) {
        selClose.onclick = () => $<HTMLDialogElement>("knowledge-selection-dialog")?.close();
      }
      const inheritEl = $<HTMLInputElement>("knowledge-inherit");
      if (inheritEl) {
        inheritEl.onchange = () => {
          for (const input of document.querySelectorAll<HTMLInputElement>(
            "#knowledge-selection-list input",
          )) {
            input.disabled = inheritEl.checked;
          }
        };
      }
      const saveSelBtn = $<HTMLButtonElement>("knowledge-save-selection");
      if (saveSelBtn) {
        saveSelBtn.onclick = async () => {
          saveSelBtn.disabled = true;
          try {
            const inherit = Boolean($<HTMLInputElement>("knowledge-inherit")?.checked);
            const selection = inherit
              ? null
              : Array.from(
                  document.querySelectorAll<HTMLInputElement>(
                    "#knowledge-selection-list input:checked",
                  ),
                ).map((n) => n.value);
            if (pickerScope === "home") {
              homeSelection = selection;
            } else if (pickerProject) {
              await callApi("knowledge-selection", {
                project: pickerProject,
                sources: selection,
              });
              const proj = currentProject();
              if (proj?.id === pickerProject) proj.knowledge_sources = selection;
            }
            const draftKey = pickerScope === "home" ? "home" : pickerProject;
            if (selection !== null && draftKey) {
              drafts.set(
                draftKey,
                refs(draftKey).filter((ref) => selection.includes(ref.source)),
              );
            }
            $<HTMLDialogElement>("knowledge-selection-dialog")?.close();
            composerSig = "";
            renderComposer();
          } catch (err) {
            const errEl = $("knowledge-selection-error");
            if (errEl) {
              SimjectureI18n.content(errEl, err instanceof Error ? err.message : String(err));
            }
          } finally {
            saveSelBtn.disabled = false;
          }
        };
      }
      const copyMcp = $<HTMLButtonElement>("knowledge-copy-mcp");
      if (copyMcp) {
        copyMcp.disabled = !access?.mcp;
        copyMcp.onclick = async () => {
          if (!access?.mcp) return;
          copyMcp.disabled = true;
          try {
            const outcome = await copyToClipboard(JSON.stringify(access.mcp, null, 2));
            if (outcome === "copied") {
              notify(SimjectureI18n.message("ui.mcp-configuration-copied"));
            } else {
              notify(SimjectureI18n.t("ui.request-failed", { p0: 0 }), true);
            }
          } finally {
            copyMcp.disabled = !access?.mcp;
          }
        };
      }
    }
    refresh().catch((err: unknown) => setError(err instanceof Error ? err.message : String(err)));
  }

  return {
    init,
    show,
    refresh,
    renderComposer,
    renderCitations,
    openRoute: async (params: URLSearchParams) => {
      if (!enabled) return;
      await preview(
        {
          id: params.get("knowledge"),
          revision: params.get("revision"),
          chunk: Number(params.get("chunk") || 0),
        },
        false,
      );
    },
    selection: () => homeSelection,
    references: (id) => refs(id),
    clear: (id, sent) => {
      if (!id) return;
      drafts.set(
        id,
        refs(id).filter(
          (ref) =>
            !sent.some(
              (item) =>
                item.id === ref.id && item.revision === ref.revision && item.chunk === ref.chunk,
            ),
        ),
      );
      composerSig = "";
      renderComposer();
    },
    newConversation: () => {
      drafts.delete("home");
      composerSig = "";
      renderComposer();
    },
    transferHome: (id: string) => {
      drafts.set(id, refs("home"));
      drafts.delete("home");
      composerSig = "";
      renderComposer();
    },
  };
}
