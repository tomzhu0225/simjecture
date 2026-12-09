import type { I18nLiveMessage, I18nParams, SimjectureI18nApi } from "../../types/window-bridge.d.ts";

/* Explicit UI bindings only. Never scan research content or alter API values. */
interface TextBinding {
  render: () => unknown;
  text: Text;
}

interface ViewBinding {
  render: () => string;
  renderer: (copy: string) => void;
  value: string;
}

interface AttrBinding {
  render: () => unknown;
}

type BindingEntry = TextBinding | ViewBinding | AttrBinding;

const STORAGE_KEY = "simjecture-language";
const MESSAGE_TYPE = Symbol("UI message");
const BOUND_ATTRIBUTES = [
  "placeholder",
  "title",
  "aria-label",
  "aria-valuetext",
  "alt",
  "label",
] as const;

interface TaggedLiveMessage extends I18nLiveMessage {
  [MESSAGE_TYPE]?: true;
}

function isLiveMessage(value: unknown): value is TaggedLiveMessage {
  return Boolean(value && typeof value === "object" && (value as TaggedLiveMessage)[MESSAGE_TYPE]);
}

export function createSimjectureI18n(): SimjectureI18nApi {
  const supported = (value: unknown): value is string =>
    typeof value === "string" && Object.hasOwn(window.SimjectureLanguages, value);
  const messages = window.SimjectureMessages;
  const bindings = new WeakMap<Element, Map<string, BindingEntry>>();

  function defaultLanguage(): string {
    try {
      if (typeof document === "undefined" || typeof document.querySelector !== "function") {
        return "en";
      }
      const meta = document.querySelector('meta[name="simjecture-default-language"]');
      const value = meta?.getAttribute?.("content")?.trim();
      return supported(value) ? value : "en";
    } catch {
      return "en";
    }
  }

  function storedLanguage(): string {
    try {
      const saved = localStorage.getItem(STORAGE_KEY);
      if (typeof saved === "string" && saved.length > 0) {
        return supported(saved) ? saved : defaultLanguage();
      }
    } catch {
      // Storage may be unavailable.
    }
    return defaultLanguage();
  }

  let language = storedLanguage();
  document.documentElement.lang = language;

  function t(key: string, params?: I18nParams | null): string {
    const safeParams = params && typeof params === "object" ? params : {};
    const template = messages[key]?.[language] ?? messages[key]?.en ?? key;
    // Substitute once: braces and HTML in user values are ordinary text.
    return template.replace(/\{(\w+)\}/g, (match, name: string) =>
      Object.hasOwn(safeParams, name) ? String(safeParams[name] ?? "") : match,
    );
  }

  function live(renderFn: () => unknown): I18nLiveMessage {
    const value = () => String(renderFn() ?? "");
    return { [MESSAGE_TYPE]: true, toString: value, toJSON: value } as TaggedLiveMessage;
  }

  function message(key: string, params?: I18nParams | null): I18nLiveMessage {
    const safeParams = params && typeof params === "object" ? params : {};
    return {
      ...live(() => t(key, safeParams)),
      toJSON: () => ({ key, params: safeParams }),
    };
  }

  function plural(
    count: number,
    oneKey: string,
    otherKey: string,
    params?: I18nParams | null,
  ): string {
    const key = Math.abs(Number(count)) === 1 ? oneKey : otherKey;
    return t(key, { count, ...(params && typeof params === "object" ? params : {}) });
  }

  function known(key: string, value: string): string {
    return messages[key] && messages[key].en === value ? t(key) : value;
  }

  function knownPrefix(key: string, value: string): string {
    const template = messages[key]?.en;
    const prefix = template?.endsWith("{error}") ? template.slice(0, -"{error}".length) : "";
    if (!prefix || typeof value !== "string" || !value.startsWith(prefix)) return value;
    return t(key, { error: value.slice(prefix.length) });
  }

  function label(value: unknown, fallback = String(value ?? ""), locale = language): string {
    if (locale === "en") return fallback;
    const raw = String(value ?? "");
    const key = `status.${raw.toLowerCase().replaceAll(" ", "_")}`;
    return messages[key]?.[locale] ?? fallback;
  }

  function bindingsFor(node: Element): Map<string, BindingEntry> {
    let record = bindings.get(node);
    if (!record) {
      record = new Map<string, BindingEntry>();
      bindings.set(node, record);
      node.setAttribute("data-i18n-bound", "");
    }
    return record;
  }

  function pruneIfEmpty(node: Element): void {
    const record = bindings.get(node);
    if (record && record.size === 0) {
      bindings.delete(node);
      node.removeAttribute?.("data-i18n-bound");
    }
  }

  function updateAttribute(node: Element, name: string, result: unknown): void {
    if (result == null) {
      if (node.hasAttribute(name)) node.removeAttribute(name);
    } else {
      const value = String(result);
      if (node.getAttribute(name) !== value) node.setAttribute(name, value);
    }
  }

  function bind<T extends Element>(node: T, renderFn: () => unknown, attrName?: string): T {
    const record = bindingsFor(node);
    const result = renderFn();
    if (attrName) {
      updateAttribute(node, attrName, result);
      record.set(attrName, { render: renderFn });
    } else {
      const value = String(result ?? "");
      const existing = record.get("text") as TextBinding | undefined;
      let textNode = existing?.text;
      if (!textNode || textNode.parentNode !== node) {
        textNode = document.createTextNode(value);
        node.replaceChildren(textNode);
      } else if (textNode.data !== value) {
        textNode.data = value;
      }
      record.set("text", { render: renderFn, text: textNode });
      record.delete("view");
    }
    node.removeAttribute(attrName ? `data-i18n-${attrName}` : "data-i18n");
    return node;
  }

  const bindText = <T extends Element>(node: T, renderFn: () => unknown): T => bind(node, renderFn);
  const attribute = <T extends Element>(node: T, name: string, renderFn: () => unknown): T =>
    bind(node, renderFn, name);

  function content<T extends Element | null | undefined>(node: T, value: unknown): T {
    if (!node) return node;
    if (isLiveMessage(value)) return bindText(node, () => value);
    node.removeAttribute?.("data-i18n");
    const record = bindings.get(node);
    if (record) {
      record.delete("text");
      record.delete("view");
      pruneIfEmpty(node);
    }
    node.textContent = String(value ?? "");
    return node;
  }

  function text(node: Element, key: string, params?: I18nParams | null): Element {
    return bindText(node, () => t(key, params));
  }

  function render(node: Element, value: unknown, renderer: (copy: string) => void): Element {
    const existing = bindings.get(node);
    if (existing) {
      existing.delete("view");
      existing.delete("text");
    }
    node.removeAttribute("data-i18n");
    const copy = String(value ?? "");
    renderer(copy);
    if (!isLiveMessage(value)) {
      pruneIfEmpty(node);
      return node;
    }
    bindingsFor(node).set("view", {
      render: () => String(value),
      renderer,
      value: copy,
    });
    return node;
  }

  function apply(root: Document | Element = document): void {
    const select = (selector: string): Element[] => {
      const rootMatches =
        "matches" in root && typeof root.matches === "function" && root.matches(selector);
      return [...(rootMatches ? [root] : []), ...root.querySelectorAll(selector)];
    };
    for (const node of select("[data-i18n]")) {
      const key = (node as HTMLElement).dataset.i18n;
      if (!key || (messages[key]?.[language] ?? messages[key]?.en) == null) continue;
      const value = t(key);
      if (node.textContent !== value) node.textContent = value;
    }
    for (const name of BOUND_ATTRIBUTES) {
      for (const node of select(`[data-i18n-${name}]`)) {
        const key = node.getAttribute(`data-i18n-${name}`);
        if (!key || (messages[key]?.[language] ?? messages[key]?.en) == null) continue;
        const value = t(key);
        if (node.getAttribute(name) !== value) node.setAttribute(name, value);
      }
    }
    for (const node of select("[data-i18n-bound]")) {
      const record = bindings.get(node);
      if (!record) continue;
      for (const [name, binding] of record) {
        try {
          if (name === "text") {
            const tb = binding as TextBinding;
            const value = String(tb.render() ?? "");
            if (tb.text.parentNode === node && tb.text.nodeValue !== value) {
              tb.text.nodeValue = value;
            }
          } else if (name === "view") {
            const vb = binding as ViewBinding;
            const value = vb.render();
            if (vb.value !== value) {
              vb.renderer(value);
              vb.value = value;
            }
          } else {
            updateAttribute(node, name, binding.render());
          }
        } catch (error) {
          console.warn("SimjectureI18n binding update failed:", name, error);
        }
      }
    }
    if (root === document) {
      for (const picker of document.querySelectorAll<HTMLSelectElement>("[data-language-select]")) {
        if (picker.value !== language) picker.value = language;
      }
    }
  }

  function isLocaleLoaded(value: string): boolean {
    if (value === "en") return true;
    if (typeof window.SimjectureLocaleLoaded === "function") {
      return window.SimjectureLocaleLoaded(value);
    }
    return Object.values(messages).some((entry) => Object.hasOwn(entry, value));
  }

  function readStoredPreference(): string {
    try {
      const saved = localStorage.getItem(STORAGE_KEY);
      if (typeof saved === "string" && saved.length > 0) return saved;
    } catch {
      // Storage may be unavailable.
    }
    return defaultLanguage();
  }

  function persistLanguage(value: string): void {
    try {
      localStorage.setItem(STORAGE_KEY, value);
    } catch {
      // Storage may be unavailable.
    }
  }

  function createOption(name: string, code: string): HTMLOptionElement {
    const option =
      typeof Option === "function"
        ? new Option(name, code)
        : Object.assign(document.createElement("option"), { value: code, textContent: name });
    option.lang = code;
    return option;
  }

  function syncPickers(enable = false): void {
    const entries = Object.entries(window.SimjectureLanguages);
    const next = entries.map(([code, name]) => `${code}\0${name}`);
    for (const picker of document.querySelectorAll<HTMLSelectElement>("[data-language-select]")) {
      const current = picker.options
        ? Array.from(picker.options, (opt) => `${opt.value}\0${opt.textContent ?? ""}`)
        : [];
      if (current.length !== next.length || current.some((item, index) => item !== next[index])) {
        picker.replaceChildren(...entries.map(([code, name]) => createOption(name, code)));
      }
      if (enable) picker.disabled = false;
      if (picker.value !== language && supported(language)) {
        picker.value = language;
      }
    }
  }

  function update(value: string): void {
    if (language === value) return;
    language = value;
    document.documentElement.lang = language;
    syncPickers();
    apply();
    window.dispatchEvent(new Event("simjecture-language"));
  }

  let initialized = false;
  let requestSeq = 0;
  let pendingLocale: string | null = null;
  let pendingPersist = false;
  let pendingPromise: Promise<void> | null = null;

  function applyResolvedLocale(target: string, persist: boolean): Promise<void> | void {
    if (supported(target) && isLocaleLoaded(target)) {
      requestSeq += 1;
      pendingLocale = null;
      pendingPersist = false;
      pendingPromise = null;
      if (persist) persistLanguage(target);
      update(target);
      return;
    }
    if (pendingLocale === target && pendingPromise) {
      if (persist) pendingPersist = true;
      return pendingPromise;
    }
    if (typeof window.SimjectureLoadLocale !== "function") {
      if (!persist) {
        requestSeq += 1;
        pendingLocale = null;
        pendingPersist = false;
        pendingPromise = null;
        update(supported(target) ? target : "en");
      }
      return;
    }
    const seq = ++requestSeq;
    pendingLocale = target;
    pendingPersist = persist;
    const task = window.SimjectureLoadLocale(target).then((ok) => {
      if (seq !== requestSeq) return;
      const shouldPersist = pendingPersist;
      pendingLocale = null;
      pendingPersist = false;
      pendingPromise = null;
      syncPickers();
      if (!ok || !supported(target)) {
        if (shouldPersist) {
          for (const picker of document.querySelectorAll<HTMLSelectElement>("[data-language-select]")) {
            if (picker.value !== language) picker.value = language;
          }
        } else {
          update("en");
        }
        return;
      }
      if (shouldPersist) persistLanguage(target);
      update(target);
    });
    pendingPromise = task;
    return task;
  }

  function setLanguage(value: string): Promise<void> | void {
    if (!initialized) return ready.then(() => setLanguage(value));
    if (typeof value !== "string" || !value) return;
    if (value === language && isLocaleLoaded(value) && pendingLocale === null) return;
    return applyResolvedLocale(value, true);
  }

  document.addEventListener("change", (event) => {
    if (
      typeof HTMLSelectElement === "function" &&
      event.target instanceof HTMLSelectElement &&
      event.target.matches("[data-language-select]")
    ) {
      void setLanguage(event.target.value);
    }
  });
  window.addEventListener("storage", (event) => {
    if (event.key === STORAGE_KEY || event.key === null) {
      void applyResolvedLocale(readStoredPreference(), false);
    }
  });
  window.addEventListener("pageshow", (event) => {
    if ("persisted" in event && !(event as PageTransitionEvent).persisted) return;
    void applyResolvedLocale(readStoredPreference(), false);
  });
  window.addEventListener("simjecture-languages-updated", () => {
    if (initialized) syncPickers();
  });

  const ready = window.SimjectureMessagesReady.then(async () => {
    if (document.readyState === "loading") {
      await new Promise<void>((resolve) =>
        document.addEventListener("DOMContentLoaded", () => resolve(), { once: true }),
      );
    }
    language = storedLanguage();
    document.documentElement.lang = language;
    syncPickers(true);
    initialized = true;
    apply();
    if (language !== "en") {
      window.dispatchEvent(new Event("simjecture-language"));
    }
  });

  return {
    t,
    message,
    plural,
    live,
    label,
    known,
    knownPrefix,
    text,
    content,
    render,
    bindText,
    attribute,
    apply,
    setLanguage,
    ready,
    getLanguage: () => language,
  };
}
