import { $, el } from "../shared/dom.ts";
import { formatBytes } from "../shared/format.ts";
import { SLASH_CMD_BTW, SLASH_CMD_NAME, refIcon, shouldIgnoreImeKey } from "./types.ts";
import type {
  AutocompleteEntry,
  RefCandidatesResponse,
  RefItem,
  RefsContext,
  SlashBindOptions,
} from "./types.ts";

interface SlashInputMeta {
  form: HTMLFormElement | null;
  getCampaign: (() => string | null | undefined) | null;
}

interface AutocompleteState {
  open: boolean;
  mode: "ref" | "slash";
  fromTyping: boolean;
  triggerStart: number;
  triggerEnd: number;
  query: string;
  items: AutocompleteEntry[];
  activeIndex: number;
  anchorInput: HTMLTextAreaElement | HTMLInputElement | null;
  anchorForm: HTMLFormElement | null;
  getCampaign: (() => string | null | undefined) | null;
}

export interface AutocompleteDeps {
  getCtx: () => RefsContext | null;
  onAddReference: (item: RefItem) => void;
  onTryHandleSlashCommand: () => boolean;
  onTryHandleSlashText: (rawText: string, opts?: import("./types.ts").BtwLaunchOptions) => boolean;
}

export interface AutocompleteController {
  close(): void;
  position(): void;
  invalidateCache(): void;
  openRefAutocomplete(opts: {
    fromTyping: boolean;
    query: string;
    triggerStart?: number;
    triggerEnd?: number;
  }): void;
  openSlashAutocomplete(
    query: string,
    anchor?: {
      input?: HTMLTextAreaElement | HTMLInputElement | null;
      form?: HTMLFormElement | null;
      getCampaign?: (() => string | null | undefined) | null;
    } | null,
  ): void;
  bindMainInput(signal: AbortSignal): void;
  bindSlashBtw(
    inputEl: HTMLTextAreaElement | HTMLInputElement | null,
    formEl?: HTMLFormElement | null,
    opts?: SlashBindOptions,
  ): void;
  isOpen(): boolean;
  isFromTyping(): boolean;
  containsTarget(target: EventTarget | null): boolean;
  getAnchorInput(): HTMLTextAreaElement | HTMLInputElement | null;
}

const MAX_CACHE_ENTRIES = 32;
const CACHE_TTL_MS = 8000;
const LISTBOX_ID = "refs-autocomplete-listbox";

export function createAutocompleteController(deps: AutocompleteDeps): AutocompleteController {
  let acTimer: ReturnType<typeof setTimeout> | null = null;
  let acSeq = 0;
  let acEl: HTMLDivElement | null = null;
  let fetchController: AbortController | null = null;
  const candidatesCache = new Map<string, { ts: number; data: RefCandidatesResponse }>();
  const boundSlashInputs = new WeakSet<HTMLElement>();
  const boundSlashMeta = new WeakMap<HTMLElement, SlashInputMeta>();

  const acState: AutocompleteState = {
    open: false,
    mode: "ref",
    fromTyping: false,
    triggerStart: -1,
    triggerEnd: -1,
    query: "",
    items: [],
    activeIndex: 0,
    anchorInput: null,
    anchorForm: null,
    getCampaign: null,
  };

  const t = (key: string, params?: Record<string, string | number>) => SimjectureI18n.t(key, params);
  const msg = (key: string, params?: Record<string, string | number>) =>
    SimjectureI18n.message(key, params);

  const isDisabled = (): boolean => {
    const ctx = deps.getCtx();
    return Boolean(!ctx || ctx.readonly?.() || ctx.hosted);
  };

  function clearAriaActivedescendant(): void {
    const input = acState.anchorInput || $<HTMLTextAreaElement>("chat-input");
    if (input) {
      input.removeAttribute("aria-activedescendant");
      input.removeAttribute("aria-controls");
    }
  }

  function close(): void {
    if (acTimer !== null) {
      clearTimeout(acTimer);
      acTimer = null;
    }
    if (fetchController) {
      fetchController.abort();
      fetchController = null;
    }
    clearAriaActivedescendant();
    acState.open = false;
    acState.items = [];
    acState.activeIndex = 0;
    acState.anchorInput = null;
    acState.anchorForm = null;
    acState.getCampaign = null;
    if (acEl) {
      acEl.remove();
      acEl = null;
    }
    $("composer-ref-trigger")?.setAttribute("aria-expanded", "false");
  }

  function position(): void {
    const targetInput = acState.anchorInput || $<HTMLTextAreaElement>("chat-input");
    const form =
      acState.anchorForm ||
      targetInput?.closest<HTMLFormElement>("form") ||
      $<HTMLFormElement>("chat-form");
    const isMainChat = !acState.anchorInput || acState.anchorInput.id === "chat-input";
    const bar = isMainChat ? $("conversation-refs-bar") : null;
    const anchor = bar && !bar.hidden ? bar : form || targetInput;
    if (!acEl || !anchor) return;
    const rect = anchor.getBoundingClientRect();
    const formRect = form ? form.getBoundingClientRect() : rect;
    const w = Math.min(410, window.innerWidth - 24);
    const h = acEl.offsetHeight || 220;
    const left = Math.max(12, Math.min(formRect.left, window.innerWidth - w - 12));
    const top =
      rect.top - h - 8 >= 12
        ? rect.top - h - 8
        : Math.min(window.innerHeight - h - 8, formRect.bottom + 8);
    acEl.style.left = `${left}px`;
    acEl.style.top = `${Math.max(12, top)}px`;
  }

  function setActiveIndex(idx: number): void {
    if (!acEl || !acState.items.length) return;
    acState.activeIndex = ((idx % acState.items.length) + acState.items.length) % acState.items.length;
    const targetInput = acState.anchorInput || $<HTMLTextAreaElement>("chat-input");
    for (const node of acEl.querySelectorAll<HTMLElement>(".refs-ac-item")) {
      const on = Number(node.dataset.acIndex) === acState.activeIndex;
      node.classList.toggle("is-active", on);
      node.setAttribute("aria-selected", String(on));
      if (on) {
        if (targetInput && node.id) {
          targetInput.setAttribute("aria-controls", LISTBOX_ID);
          targetInput.setAttribute("aria-activedescendant", node.id);
        }
        node.scrollIntoView({ block: "nearest" });
      }
    }
  }

  function selectAutocompleteIndex(idx: number): void {
    const item = acState.items[idx];
    if (!item) return;
    const targetInput = acState.anchorInput || $<HTMLTextAreaElement>("chat-input");
    if (acState.mode === "slash") {
      if (targetInput) {
        targetInput.value = `${SLASH_CMD_BTW} `;
        targetInput.selectionStart = targetInput.selectionEnd = targetInput.value.length;
        if (targetInput.id === "chat-input") {
          globalThis.WorkspaceComposer?.update?.("chat-input");
        } else {
          targetInput.dispatchEvent(new Event("input", { bubbles: true }));
        }
        targetInput.focus();
      }
      close();
      return;
    }
    if (acState.fromTyping && targetInput && acState.triggerStart >= 0) {
      const val = targetInput.value;
      const before = val.slice(0, acState.triggerStart);
      const after = val.slice(acState.triggerEnd);
      targetInput.value = `${before}${after}`;
      targetInput.selectionStart = targetInput.selectionEnd = before.length;
      if (targetInput.id === "chat-input") {
        globalThis.WorkspaceComposer?.update?.("chat-input");
      } else {
        targetInput.dispatchEvent(new Event("input", { bubbles: true }));
      }
    }
    if (item.kind !== "slash") {
      deps.onAddReference(item);
    }
    close();
    targetInput?.focus();
  }

  function ensureListbox(): HTMLDivElement {
    if (!acEl) {
      acEl = el("div", undefined, "refs-autocomplete");
      acEl.id = LISTBOX_ID;
      acEl.setAttribute("role", "listbox");
      document.body.append(acEl);
    }
    return acEl;
  }

  function openSlashAutocomplete(
    query: string,
    anchor?: {
      input?: HTMLTextAreaElement | HTMLInputElement | null;
      form?: HTMLFormElement | null;
      getCampaign?: (() => string | null | undefined) | null;
    } | null,
  ): void {
    const ctx = deps.getCtx();
    const pid = ctx?.project()?.id;
    if (!pid || isDisabled()) return;
    const clean = String(query || "").toLowerCase();
    if (clean && !SLASH_CMD_NAME.startsWith(clean)) {
      if (acState.open && acState.mode === "slash") close();
      return;
    }
    acState.open = true;
    acState.mode = "slash";
    acState.fromTyping = true;
    acState.query = clean;
    acState.activeIndex = 0;
    acState.anchorInput = anchor?.input || $<HTMLTextAreaElement>("chat-input");
    acState.anchorForm =
      anchor?.form ||
      acState.anchorInput?.closest<HTMLFormElement>("form") ||
      $<HTMLFormElement>("chat-form");
    acState.getCampaign = typeof anchor?.getCampaign === "function" ? anchor.getCampaign : null;

    const listEl = ensureListbox();
    listEl.replaceChildren();
    listEl.append(el("div", msg("workspace.btw.slashHeading"), "refs-ac-group"));
    const btn = el("button", undefined, "refs-ac-item");
    btn.id = `${LISTBOX_ID}-opt-0`;
    btn.type = "button";
    btn.setAttribute("role", "option");
    btn.dataset.acIndex = "0";
    btn.dataset.slashCmd = SLASH_CMD_NAME;
    const main = el("div", undefined, "refs-ac-main");
    main.append(
      el("span", SLASH_CMD_BTW, "refs-ac-cmd"),
      el("span", msg("workspace.btw.slashDesc"), "refs-ac-sub"),
    );
    btn.append(
      refIcon("btw", "ref-svg-icon", 12),
      main,
      el("span", msg("workspace.btw.slashHint"), "refs-ac-tag"),
    );
    btn.addEventListener("mousedown", (e) => {
      e.preventDefault();
      selectAutocompleteIndex(0);
    });
    btn.addEventListener("mouseenter", () => setActiveIndex(0));
    listEl.append(btn);
    acState.items = [{ kind: "slash", cmd: SLASH_CMD_NAME }];
    setActiveIndex(0);
    position();
  }

  function renderAutocomplete(data: RefCandidatesResponse | null): void {
    if (!acState.open) return;
    const listEl = ensureListbox();
    listEl.replaceChildren();
    const flat: RefItem[] = [];
    const groups: Array<[string, RefItem[], RefItem["kind"]]> = [
      ["workspace.refs.groupConversations", data?.conversations || [], "conversation"],
      ["workspace.refs.groupArtifacts", data?.artifacts || [], "artifact"],
      ["workspace.refs.groupVersions", data?.versions || [], "version"],
    ];
    for (const [labelKey, rawItems, kind] of groups) {
      if (!rawItems.length) continue;
      listEl.append(el("div", msg(labelKey), "refs-ac-group"));
      for (const raw of rawItems) {
        const item: RefItem = { ...raw, kind: raw.kind || kind };
        const idx = flat.length;
        flat.push(item);
        const btn = el("button", undefined, "refs-ac-item");
        btn.id = `${LISTBOX_ID}-opt-${idx}`;
        btn.type = "button";
        btn.setAttribute("role", "option");
        btn.dataset.acIndex = String(idx);
        const main = el("div", undefined, "refs-ac-main");
        const title =
          item.kind === "conversation"
            ? item.title || item.source_project_id
            : item.kind === "version"
              ? item.snapshot_name || ""
              : item.path || "";
        main.append(el("span", title, "refs-ac-title"));
        if (item.kind === "conversation") {
          if (item.summary_preview) main.append(el("span", item.summary_preview, "refs-ac-sub"));
        } else if (item.kind === "version") {
          main.append(
            el(
              "span",
              SimjectureI18n.live(
                () =>
                  `${item.source_title || item.source_project_id} \u00b7 ${t("workspace.refs.artifactCount", { count: item.file_count || 0 })}`,
              ),
              "refs-ac-sub",
            ),
          );
        } else {
          main.append(
            el(
              "span",
              `${item.source_title || item.source_project_id} \u00b7 ${formatBytes(item.bytes)}`,
              "refs-ac-sub",
            ),
          );
        }
        btn.append(refIcon(item.kind, "ref-svg-icon", 12), main);
        if (item.kind === "conversation" && item.same_project) {
          btn.append(el("span", msg("workspace.refs.sameProject"), "refs-ac-tag"));
        }
        btn.addEventListener("mousedown", (e) => {
          e.preventDefault();
          selectAutocompleteIndex(idx);
        });
        btn.addEventListener("mouseenter", () => setActiveIndex(idx));
        listEl.append(btn);
      }
    }
    acState.items = flat;
    acState.activeIndex = Math.min(acState.activeIndex, Math.max(0, flat.length - 1));
    if (!flat.length) {
      listEl.append(el("p", msg("workspace.refs.emptyCandidates"), "refs-ac-empty"));
    } else {
      setActiveIndex(acState.activeIndex);
    }
    $("composer-ref-trigger")?.setAttribute("aria-expanded", "true");
    position();
  }

  async function fetchCandidates(
    projectId: string,
    query: string,
    signal: AbortSignal,
  ): Promise<RefCandidatesResponse> {
    const cacheKey = `${projectId}::${query}`;
    const cached = candidatesCache.get(cacheKey);
    if (cached && Date.now() - cached.ts < CACHE_TTL_MS) {
      candidatesCache.delete(cacheKey);
      candidatesCache.set(cacheKey, cached);
      return cached.data;
    }
    const ctx = deps.getCtx();
    if (!ctx) return {};
    const params = new URLSearchParams({ project_id: projectId });
    if (query) params.set("q", query);
    const data = await ctx.api<RefCandidatesResponse>(`refs/candidates?${params}`, undefined, {
      signal,
    });
    if (candidatesCache.size >= MAX_CACHE_ENTRIES) {
      const oldest = candidatesCache.keys().next().value;
      if (oldest !== undefined) candidatesCache.delete(oldest);
    }
    candidatesCache.set(cacheKey, { ts: Date.now(), data });
    return data;
  }

  function openRefAutocomplete(opts: {
    fromTyping: boolean;
    query: string;
    triggerStart?: number;
    triggerEnd?: number;
  }): void {
    const ctx = deps.getCtx();
    const pid = ctx?.project()?.id;
    if (!pid || isDisabled()) return;
    acState.open = true;
    acState.mode = "ref";
    acState.fromTyping = Boolean(opts.fromTyping);
    acState.query = opts.query || "";
    acState.triggerStart = opts.triggerStart ?? -1;
    acState.triggerEnd = opts.triggerEnd ?? -1;
    acState.activeIndex = 0;
    acState.anchorInput = null;
    acState.anchorForm = null;
    acState.getCampaign = null;
    const seq = ++acSeq;
    if (acTimer !== null) {
      clearTimeout(acTimer);
      acTimer = null;
    }
    const run = async () => {
      if (fetchController) fetchController.abort();
      const controller = new AbortController();
      fetchController = controller;
      try {
        const data = await fetchCandidates(pid, acState.query, controller.signal);
        if (seq !== acSeq || !acState.open || controller.signal.aborted) return;
        renderAutocomplete(data);
      } catch {
        if (seq === acSeq && !controller.signal.aborted) close();
      }
    };
    if (!acState.query) void run();
    else acTimer = setTimeout(() => void run(), 70);
  }

  function handleAutocompleteKeydown(
    e: KeyboardEvent,
    inputEl: HTMLTextAreaElement | HTMLInputElement,
    isMain: boolean,
  ): void {
    if (!acState.open) return;
    if (isMain) {
      if (acState.anchorInput && acState.anchorInput !== inputEl) return;
    } else if (acState.anchorInput !== inputEl) {
      return;
    }
    if (e.key === "ArrowDown") {
      e.preventDefault();
      setActiveIndex(acState.activeIndex + 1);
    } else if (e.key === "ArrowUp") {
      e.preventDefault();
      setActiveIndex(acState.activeIndex - 1);
    } else if (e.key === "Enter" || e.key === "Tab") {
      if (shouldIgnoreImeKey(e)) return;
      if (
        e.key === "Enter" &&
        acState.mode === "slash" &&
        inputEl.value.trim().toLowerCase() === SLASH_CMD_BTW
      ) {
        e.preventDefault();
        e.stopImmediatePropagation();
        if (isMain) {
          deps.onTryHandleSlashCommand();
        } else {
          const meta = boundSlashMeta.get(inputEl);
          const campaign = meta?.getCampaign?.() || acState.getCampaign?.() || null;
          const draft = inputEl.value;
          deps.onTryHandleSlashText(SLASH_CMD_BTW, { campaign, onCreated: () => {
            if (inputEl.value !== draft) return;
            inputEl.value = "";
            inputEl.dispatchEvent(new Event("input", { bubbles: true }));
          } });
        }
        return;
      }
      if (acState.items.length) {
        e.preventDefault();
        e.stopImmediatePropagation();
        selectAutocompleteIndex(acState.activeIndex);
      }
    } else if (e.key === "Escape") {
      e.preventDefault();
      e.stopPropagation();
      close();
    }
  }

  function bindMainInput(signal: AbortSignal): void {
    const input = $<HTMLTextAreaElement>("chat-input");
    if (!input) return;
    const checkTrigger = () => {
      if (isDisabled()) {
        if (acState.open && (!acState.anchorInput || acState.anchorInput === input)) close();
        return;
      }
      const pos = input.selectionStart ?? input.value.length;
      const before = input.value.slice(0, pos);
      const slashMatch = pos === input.value.length ? before.match(/^\/([a-zA-Z]*)$/) : null;
      if (slashMatch) {
        openSlashAutocomplete(slashMatch[1]);
        return;
      }
      const match = before.match(/(^|\s)@([^\s@]*)$/);
      if (match) {
        const atIndex = pos - match[2].length - 1;
        openRefAutocomplete({
          fromTyping: true,
          query: match[2],
          triggerStart: atIndex,
          triggerEnd: pos,
        });
      } else if (
        acState.open &&
        acState.fromTyping &&
        (!acState.anchorInput || acState.anchorInput === input)
      ) {
        close();
      }
    };
    input.addEventListener("input", checkTrigger, { signal });
    input.addEventListener("click", checkTrigger, { signal });
    input.addEventListener(
      "keyup",
      (e) => {
        if (["ArrowLeft", "ArrowRight", "Home", "End"].includes(e.key)) checkTrigger();
      },
      { signal },
    );
    input.addEventListener(
      "blur",
      () => {
        if (acState.open && (!acState.anchorInput || acState.anchorInput === input)) close();
      },
      { signal },
    );
    input.addEventListener("keydown", (e) => handleAutocompleteKeydown(e, input, true), {
      capture: true,
      signal,
    });
  }

  function bindSlashBtw(
    inputEl: HTMLTextAreaElement | HTMLInputElement | null,
    formEl?: HTMLFormElement | null,
    opts?: SlashBindOptions,
  ): void {
    if (!inputEl) return;
    boundSlashMeta.set(inputEl, {
      form: formEl || inputEl.closest<HTMLFormElement>("form") || null,
      getCampaign: typeof opts?.getCampaign === "function" ? opts.getCampaign : null,
    });
    if (boundSlashInputs.has(inputEl)) return;
    boundSlashInputs.add(inputEl);
    const checkSlash = () => {
      if (inputEl.disabled || isDisabled()) {
        if (acState.open && acState.mode === "slash" && acState.anchorInput === inputEl) close();
        return;
      }
      const pos = inputEl.selectionStart ?? inputEl.value.length;
      const before = inputEl.value.slice(0, pos);
      const slashMatch = pos === inputEl.value.length ? before.match(/^\/([a-zA-Z]*)$/) : null;
      if (slashMatch) {
        const meta = boundSlashMeta.get(inputEl);
        openSlashAutocomplete(slashMatch[1], {
          input: inputEl,
          form: meta?.form || inputEl.closest<HTMLFormElement>("form") || null,
          getCampaign: meta?.getCampaign || null,
        });
      } else if (acState.open && acState.mode === "slash" && acState.anchorInput === inputEl) {
        close();
      }
    };
    inputEl.addEventListener("input", checkSlash);
    inputEl.addEventListener("click", checkSlash);
    inputEl.addEventListener("keyup", (e) => {
      const ke = e as KeyboardEvent;
      if (["ArrowLeft", "ArrowRight", "Home", "End"].includes(ke.key)) checkSlash();
    });
    inputEl.addEventListener("blur", () => {
      if (acState.open && acState.mode === "slash" && acState.anchorInput === inputEl) close();
    });
    inputEl.addEventListener(
      "keydown",
      (e) => handleAutocompleteKeydown(e as KeyboardEvent, inputEl, false),
      true,
    );
  }

  return {
    close,
    position,
    invalidateCache: () => candidatesCache.clear(),
    openRefAutocomplete,
    openSlashAutocomplete,
    bindMainInput,
    bindSlashBtw,
    isOpen: () => acState.open,
    isFromTyping: () => acState.fromTyping,
    containsTarget: (target) => Boolean(acEl && target instanceof Node && acEl.contains(target)),
    getAnchorInput: () => acState.anchorInput,
  };
}
