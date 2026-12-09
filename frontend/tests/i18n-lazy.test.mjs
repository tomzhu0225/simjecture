import assert from "node:assert/strict";
import { describe, it } from "node:test";
import { initI18nMessages } from "../src/widgets/i18n-messages.ts";
import { createSimjectureI18n } from "../src/widgets/i18n.ts";

class FakeText {
  parentNode = null;
  #data = "";
  constructor(value) {
    this.#data = String(value);
  }
  get data() {
    return this.#data;
  }
  set data(v) {
    this.#data = String(v);
  }
  get nodeValue() {
    return this.#data;
  }
  set nodeValue(v) {
    this.#data = String(v);
  }
}

class FakeElement {
  tagName;
  attrs = new Map();
  dataset = {};
  children = [];
  disabled = false;
  value = "";
  lang = "";
  #text = "";
  constructor(tag) {
    this.tagName = String(tag).toUpperCase();
  }
  get textContent() {
    if (this.children.length === 1 && this.children[0] instanceof FakeText) {
      return this.children[0].data;
    }
    return this.#text;
  }
  set textContent(v) {
    this.children = [];
    this.#text = String(v);
  }
  get options() {
    return this.children;
  }
  setAttribute(name, value) {
    this.attrs.set(name, String(value));
  }
  getAttribute(name) {
    return this.attrs.has(name) ? this.attrs.get(name) : null;
  }
  hasAttribute(name) {
    return this.attrs.has(name);
  }
  removeAttribute(name) {
    this.attrs.delete(name);
  }
  replaceChildren(...nodes) {
    for (const child of this.children) {
      if (child instanceof FakeText) child.parentNode = null;
    }
    this.children = nodes;
    for (const node of nodes) {
      if (node instanceof FakeText) node.parentNode = this;
    }
  }
  matches(selector) {
    if (selector === "[data-language-select]") return this.hasAttribute("data-language-select");
    if (selector === "[data-i18n]") return Boolean(this.dataset.i18n);
    if (selector === "[data-i18n-bound]") return this.hasAttribute("data-i18n-bound");
    const attrMatch = selector.match(/^\[(data-i18n-[a-z-]+)\]$/);
    if (attrMatch) return this.hasAttribute(attrMatch[1]);
    return false;
  }
  querySelectorAll() {
    return [];
  }
}

class FakeOption extends FakeElement {
  constructor(text = "", value = "") {
    super("option");
    this.textContent = text;
    this.value = value;
  }
}

async function withDomEnv(
  { savedLanguage = null, defaultLanguage = null, responses = {}, fetchImpl } = {},
  fn,
) {
  const prev = {
    window: globalThis.window,
    document: globalThis.document,
    localStorage: globalThis.localStorage,
    fetch: globalThis.fetch,
    Option: globalThis.Option,
    Event: globalThis.Event,
    consoleWarn: console.warn,
  };
  const storage = new Map();
  if (savedLanguage !== null) storage.set("simjecture-language", savedLanguage);

  const elements = [];
  const docListeners = new Map();
  const winListeners = new Map();
  const eventsFired = [];
  const fetchCalls = [];

  const picker = new FakeElement("select");
  picker.setAttribute("data-language-select", "");
  picker.disabled = true;
  picker.replaceChildren(new FakeOption("English", "en"));
  elements.push(picker);

  const addNode = (el) => {
    elements.push(el);
    return el;
  };

  const metaDefaultLang =
    defaultLanguage !== null
      ? Object.assign(new FakeElement("meta"), {
          getAttribute: (name) =>
            name === "content" ? String(defaultLanguage) : name === "name" ? "simjecture-default-language" : null,
        })
      : null;

  const doc = {
    readyState: "complete",
    documentElement: { lang: "en" },
    createElement: (tag) => new FakeElement(tag),
    createTextNode: (text) => new FakeText(text),
    querySelector: (selector) =>
      selector === 'meta[name="simjecture-default-language"]' ? metaDefaultLang : null,
    querySelectorAll: (selector) => elements.filter((el) => el.matches(selector)),
    addEventListener(type, listener) {
      const list = docListeners.get(type) || [];
      list.push(listener);
      docListeners.set(type, list);
    },
  };

  const win = {
    addEventListener(type, listener) {
      const list = winListeners.get(type) || [];
      list.push(listener);
      winListeners.set(type, list);
    },
    dispatchEvent(event) {
      eventsFired.push(event.type);
      for (const listener of [...(winListeners.get(event.type) || [])]) listener(event);
      return true;
    },
  };

  globalThis.window = win;
  globalThis.document = doc;
  globalThis.Option = FakeOption;
  globalThis.Event = globalThis.Event || class { constructor(type) { this.type = type; } };
  globalThis.localStorage = {
    getItem: (k) => (storage.has(k) ? storage.get(k) : null),
    setItem: (k, v) => storage.set(k, String(v)),
    removeItem: (k) => storage.delete(k),
  };
  console.warn = () => {};
  globalThis.fetch = async (url) => {
    fetchCalls.push(String(url));
    if (fetchImpl) return fetchImpl(String(url));
    if (!Object.hasOwn(responses, url)) {
      return { ok: false, status: 404, async json() { return null; } };
    }
    const payload = responses[url];
    if (payload instanceof Error) throw payload;
    return { ok: true, status: 200, async json() { return payload; } };
  };

  try {
    return await fn({ win, doc, storage, picker, addNode, fetchCalls, eventsFired });
  } finally {
    globalThis.window = prev.window;
    globalThis.document = prev.document;
    globalThis.localStorage = prev.localStorage;
    globalThis.fetch = prev.fetch;
    globalThis.Option = prev.Option;
    globalThis.Event = prev.Event;
    console.warn = prev.consoleWarn;
  }
}

const EN_CATALOG = {
  "ui.greeting": "What are we investigating?",
  "ui.reason": "Reason",
  "ui.placeholder": "Ask a question",
};
const ZH_CATALOG = {
  "ui.greeting": "我们要研究什么？",
  "ui.reason": "原因",
  "ui.placeholder": "提出一个问题",
};
const MANIFEST = { en: "English", "zh-CN": "简体中文" };

describe("lazy non-English i18n loading", () => {
  it("resolves English boot immediately without fetching zh-CN.json when English is inlined", async () => {
    let releaseManifest;
    const manifestGate = new Promise((resolve) => {
      releaseManifest = resolve;
    });
    await withDomEnv(
      {
        fetchImpl: async (url) => {
          if (url === "/assets/language/manifest.json") {
            await manifestGate;
            return { ok: true, status: 200, async json() { return MANIFEST; } };
          }
          return { ok: true, status: 200, async json() { return ZH_CATALOG; } };
        },
      },
      async ({ win, doc, picker, addNode, fetchCalls }) => {
        const heading = addNode(new FakeElement("h1"));
        heading.dataset.i18n = "ui.greeting";
        heading.textContent = "Fallback";

        initI18nMessages(EN_CATALOG);
        const i18n = createSimjectureI18n();
        await win.SimjectureMessagesReady;
        await i18n.ready;

        // Startup resolved while manifest.json was still held, and zh-CN.json was never fetched.
        assert.deepEqual(fetchCalls, ["/assets/language/manifest.json"]);
        assert.equal(i18n.getLanguage(), "en");
        assert.equal(doc.documentElement.lang, "en");
        assert.equal(i18n.t("ui.greeting"), "What are we investigating?");
        assert.equal(heading.textContent, "What are we investigating?");
        assert.equal(picker.disabled, false);
        assert.deepEqual(
          picker.options.map((o) => o.value),
          ["en", "zh-CN"],
        );
        assert.deepEqual(Object.keys(win.SimjectureMessages).sort(), Object.keys(EN_CATALOG).sort());
        releaseManifest();
        await new Promise((resolve) => setTimeout(resolve, 0));
      },
    );
  });

  it("loads zh-CN on demand via setLanguage, re-applies bindings, and caches subsequent switches", async () => {
    await withDomEnv(
      {
        responses: {
          "/assets/language/manifest.json": MANIFEST,
          "/assets/language/zh-CN.json": ZH_CATALOG,
        },
      },
      async ({ win, doc, storage, picker, addNode, fetchCalls, eventsFired }) => {
        const heading = addNode(new FakeElement("h1"));
        heading.dataset.i18n = "ui.greeting";
        const input = addNode(new FakeElement("input"));
        input.setAttribute("data-i18n-placeholder", "ui.placeholder");
        const bound = addNode(new FakeElement("span"));

        initI18nMessages(EN_CATALOG);
        const i18n = createSimjectureI18n();
        await i18n.ready;
        i18n.text(bound, "ui.reason");
        assert.equal(bound.textContent, "Reason");
        assert.equal(fetchCalls.includes("/assets/language/zh-CN.json"), false);

        await i18n.setLanguage("zh-CN");
        assert.deepEqual(fetchCalls.slice().sort(), [
          "/assets/language/manifest.json",
          "/assets/language/zh-CN.json",
        ]);
        assert.equal(i18n.getLanguage(), "zh-CN");
        assert.equal(doc.documentElement.lang, "zh-CN");
        assert.equal(storage.get("simjecture-language"), "zh-CN");
        assert.equal(heading.textContent, "我们要研究什么？");
        assert.equal(input.getAttribute("placeholder"), "提出一个问题");
        assert.equal(bound.textContent, "原因");
        assert.equal(picker.value, "zh-CN");
        assert.deepEqual(
          eventsFired.filter((name) => name === "simjecture-language"),
          ["simjecture-language"],
        );

        // Switching back to en and returning to zh-CN makes 0 extra fetches.
        i18n.setLanguage("en");
        assert.equal(i18n.getLanguage(), "en");
        assert.equal(bound.textContent, "Reason");
        i18n.setLanguage("zh-CN");
        assert.equal(i18n.getLanguage(), "zh-CN");
        assert.equal(bound.textContent, "原因");
        assert.equal(fetchCalls.length, 2);
      },
    );
  });

  it("awaits saved non-English locale on boot without fetching en.json", async () => {
    await withDomEnv(
      {
        savedLanguage: "zh-CN",
        responses: {
          "/assets/language/manifest.json": MANIFEST,
          "/assets/language/zh-CN.json": ZH_CATALOG,
        },
      },
      async ({ doc, addNode, fetchCalls, eventsFired }) => {
        const heading = addNode(new FakeElement("h1"));
        heading.dataset.i18n = "ui.greeting";

        initI18nMessages(EN_CATALOG);
        const i18n = createSimjectureI18n();
        await i18n.ready;

        assert.equal(fetchCalls.includes("/assets/language/en.json"), false);
        assert.deepEqual(fetchCalls.slice().sort(), [
          "/assets/language/manifest.json",
          "/assets/language/zh-CN.json",
        ]);
        assert.equal(i18n.getLanguage(), "zh-CN");
        assert.equal(doc.documentElement.lang, "zh-CN");
        assert.equal(heading.textContent, "我们要研究什么？");
        assert.deepEqual(
          eventsFired.filter((name) => name === "simjecture-language"),
          ["simjecture-language"],
        );
      },
    );
  });

  it("preserves standalone empty-catalog fallback both online and when all language fetches fail", async () => {
    await withDomEnv(
      {
        responses: {
          "/assets/language/en.json": EN_CATALOG,
          "/assets/language/manifest.json": MANIFEST,
          "/assets/language/zh-CN.json": ZH_CATALOG,
        },
      },
      async ({ addNode, fetchCalls }) => {
        const heading = addNode(new FakeElement("h1"));
        heading.dataset.i18n = "ui.greeting";
        heading.textContent = "Static English";

        initI18nMessages({});
        const i18n = createSimjectureI18n();
        await i18n.ready;

        assert.deepEqual(fetchCalls, ["/assets/language/en.json"]);
        assert.equal(heading.textContent, "What are we investigating?");

        await i18n.setLanguage("zh-CN");
        assert.equal(heading.textContent, "我们要研究什么？");
      },
    );

    await withDomEnv(
      {
        savedLanguage: "zh-CN",
        responses: {
          "/assets/language/en.json": new Error("network aborted"),
          "/assets/language/manifest.json": new Error("network aborted"),
          "/assets/language/zh-CN.json": new Error("network aborted"),
        },
      },
      async ({ doc, picker, addNode }) => {
        const heading = addNode(new FakeElement("h1"));
        heading.dataset.i18n = "ui.greeting";
        heading.textContent = "What are we investigating?";
        const input = addNode(new FakeElement("input"));
        input.setAttribute("data-i18n-placeholder", "ui.placeholder");
        input.setAttribute("placeholder", "Ask a question");

        initI18nMessages({});
        const i18n = createSimjectureI18n();
        await i18n.ready;

        assert.equal(i18n.getLanguage(), "en");
        assert.equal(doc.documentElement.lang, "en");
        assert.equal(heading.textContent, "What are we investigating?");
        assert.equal(input.getAttribute("placeholder"), "Ask a question");
        assert.deepEqual(
          picker.options.map((o) => o.value),
          ["en"],
        );
      },
    );
  });

  it("deduplicates concurrent locale loads and supports dynamic manifest locales while rejecting unknown ones", async () => {
    let releaseFr;
    let markFrStarted;
    const frStarted = new Promise((resolve) => {
      markFrStarted = resolve;
    });
    await withDomEnv(
      {
        fetchImpl: async (url) => {
          if (url === "/assets/language/manifest.json") {
            return {
              ok: true,
              status: 200,
              async json() {
                return { ...MANIFEST, fr: "Français" };
              },
            };
          }
          if (url === "/assets/language/fr.json") {
            markFrStarted();
            await new Promise((resolve) => {
              releaseFr = resolve;
            });
            return {
              ok: true,
              status: 200,
              async json() {
                return { "ui.reason": "Raison" };
              },
            };
          }
          return { ok: false, status: 404, async json() { return null; } };
        },
      },
      async ({ win, picker, fetchCalls }) => {
        initI18nMessages(EN_CATALOG);
        const i18n = createSimjectureI18n();
        await i18n.ready;

        const p1 = win.SimjectureLoadLocale("fr");
        const p2 = win.SimjectureLoadLocale("fr");
        assert.equal(p1, p2);
        await frStarted;
        releaseFr();
        assert.equal(await p1, true);
        assert.equal(fetchCalls.filter((u) => u === "/assets/language/fr.json").length, 1);

        await i18n.setLanguage("fr");
        assert.equal(i18n.getLanguage(), "fr");
        assert.equal(i18n.t("ui.reason"), "Raison");
        assert.equal(i18n.t("ui.greeting"), "What are we investigating?");
        assert.ok(picker.options.some((o) => o.value === "fr"));

        await i18n.setLanguage("xx-unknown");
        assert.equal(i18n.getLanguage(), "fr");
        assert.equal(fetchCalls.some((u) => u.includes("xx-unknown")), false);
      },
    );
  });

  it("ignores stale locale resolutions when a newer language switch supersedes them", async () => {
    let releaseZh;
    await withDomEnv(
      {
        fetchImpl: async (url) => {
          if (url === "/assets/language/manifest.json") {
            return { ok: true, status: 200, async json() { return MANIFEST; } };
          }
          if (url === "/assets/language/zh-CN.json") {
            await new Promise((resolve) => {
              releaseZh = resolve;
            });
            return { ok: true, status: 200, async json() { return ZH_CATALOG; } };
          }
          return { ok: false, status: 404, async json() { return null; } };
        },
      },
      async ({ doc }) => {
        initI18nMessages(EN_CATALOG);
        const i18n = createSimjectureI18n();
        await i18n.ready;

        const slowZh = i18n.setLanguage("zh-CN");
        i18n.setLanguage("en");
        releaseZh();
        await slowZh;

        assert.equal(i18n.getLanguage(), "en");
        assert.equal(doc.documentElement.lang, "en");
      },
    );
  });

  it("uses server IP default language meta tag when no saved preference exists, and respects saved override", async () => {
    await withDomEnv(
      {
        defaultLanguage: "zh-CN",
        responses: {
          "/assets/language/manifest.json": MANIFEST,
          "/assets/language/zh-CN.json": ZH_CATALOG,
        },
      },
      async ({ doc, picker, addNode, fetchCalls, storage, eventsFired }) => {
        const heading = addNode(new FakeElement("h1"));
        heading.dataset.i18n = "ui.greeting";
        heading.textContent = "What are we investigating?";

        initI18nMessages(EN_CATALOG);
        const i18n = createSimjectureI18n();
        await i18n.ready;

        assert.equal(i18n.getLanguage(), "zh-CN");
        assert.equal(doc.documentElement.lang, "zh-CN");
        assert.equal(picker.value, "zh-CN");
        assert.equal(heading.textContent, "我们要研究什么？");
        assert.ok(fetchCalls.includes("/assets/language/zh-CN.json"));
        assert.equal(storage.has("simjecture-language"), false);
        assert.ok(eventsFired.includes("simjecture-language"));
      },
    );

    await withDomEnv(
      {
        defaultLanguage: "zh-CN",
        savedLanguage: "en",
        responses: {
          "/assets/language/manifest.json": MANIFEST,
          "/assets/language/zh-CN.json": ZH_CATALOG,
        },
      },
      async ({ doc, picker, fetchCalls }) => {
        initI18nMessages(EN_CATALOG);
        const i18n = createSimjectureI18n();
        await i18n.ready;

        assert.equal(i18n.getLanguage(), "en");
        assert.equal(doc.documentElement.lang, "en");
        assert.equal(picker.value, "en");
        assert.equal(fetchCalls.includes("/assets/language/zh-CN.json"), false);
      },
    );
  });
});
