import assert from "node:assert/strict";
import { mkdirSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { before, describe, it } from "node:test";
import { fileURLToPath, pathToFileURL } from "node:url";
import { buildSync } from "esbuild";

const here = dirname(fileURLToPath(import.meta.url));
const frontendRoot = resolve(here, "..");
const outDir = resolve(frontendRoot, "dist-test");

let panelsMod;

before(async () => {
  mkdirSync(outDir, { recursive: true });
  buildSync({
    entryPoints: [resolve(frontendRoot, "src/widgets/workspace-panels.ts")],
    outfile: resolve(outDir, "workspace-panels.mjs"),
    bundle: true,
    format: "esm",
    target: "es2022",
    platform: "neutral",
  });
  panelsMod = await import(pathToFileURL(resolve(outDir, "workspace-panels.mjs")).href);
});

function setupDom({ narrow = false, mobile = false, storedRight = null } = {}) {
  const storage = new Map();
  if (storedRight !== null) storage.set("simjecture-right-collapsed", String(storedRight));

  const attrs = new Map();
  const docEl = {
    dataset: {},
    style: { setProperty() {} },
    classList: { add() {}, remove() {} },
    toggleAttribute(name, force) {
      if (force) attrs.set(name, "");
      else attrs.delete(name);
      return Boolean(force);
    },
    hasAttribute(name) {
      return attrs.has(name);
    },
  };

  const makeButton = (pane) => {
    const classes = new Set(pane === "conversation" ? ["selected"] : []);
    const btnAttrs = new Map([["aria-pressed", String(pane === "conversation")]]);
    const listeners = [];
    return {
      dataset: { mobilePane: pane },
      classList: {
        toggle(c, force) {
          if (force) classes.add(c);
          else classes.delete(c);
        },
        contains(c) {
          return classes.has(c);
        },
      },
      setAttribute(k, v) {
        btnAttrs.set(k, String(v));
      },
      getAttribute(k) {
        return btnAttrs.get(k) ?? null;
      },
      addEventListener(type, fn) {
        if (type === "click") listeners.push(fn);
      },
      click() {
        for (const fn of listeners) fn();
      },
    };
  };

  const chatBtn = makeButton("conversation");
  const inspectorBtn = makeButton("inspector");
  const switcher = {
    querySelectorAll: () => [chatBtn, inspectorBtn],
  };
  const elements = new Map([["mobile-pane-switch", switcher]]);
  const domReady = [];
  const mqListeners = new Map();
  const mqState = { "(max-width: 1000px)": narrow, "(max-width: 600px)": mobile };

  globalThis.localStorage = {
    getItem: (k) => (storage.has(k) ? storage.get(k) : null),
    setItem: (k, v) => storage.set(k, String(v)),
  };
  globalThis.matchMedia = (query) => ({
    get matches() {
      return Boolean(mqState[query]);
    },
    addEventListener(type, fn) {
      if (type !== "change") return;
      if (!mqListeners.has(query)) mqListeners.set(query, []);
      mqListeners.get(query).push(fn);
    },
  });
  globalThis.document = {
    documentElement: docEl,
    getElementById: (id) => elements.get(id) ?? null,
    querySelector: () => null,
    addEventListener(type, fn) {
      if (type === "DOMContentLoaded") domReady.push(fn);
    },
  };
  globalThis.window = {
    innerWidth: narrow ? 390 : 1440,
    addEventListener() {},
  };
  globalThis.customElements = { whenDefined: () => Promise.resolve() };
  globalThis.requestAnimationFrame = (fn) => {
    fn();
    return 1;
  };
  globalThis.SimjectureI18n = {
    live: (fn) => fn(),
    t: (k) => k,
    attribute() {},
  };

  const api = panelsMod.createWorkspacePanels();
  for (const fn of domReady) fn();

  const setNarrow = (nextNarrow) => {
    mqState["(max-width: 1000px)"] = nextNarrow;
    for (const fn of mqListeners.get("(max-width: 1000px)") || []) fn();
  };

  return { api, attrs, docEl, storage, chatBtn, inspectorBtn, setNarrow };
}

describe("workspace-panels mobile pane switching", () => {
  it("switches mobile panes without clobbering desktop right-collapsed preference", () => {
    const { api, attrs, docEl, storage, chatBtn, inspectorBtn, setNarrow } = setupDom({
      narrow: true,
      mobile: true,
      storedRight: "false",
    });

    // Starts in conversation pane; data-right-collapsed is active so inspector polling pauses.
    assert.equal(api.getMobilePane(), "conversation");
    assert.equal(docEl.dataset.mobilePane, "conversation");
    assert.equal(attrs.has("data-right-collapsed"), true);
    assert.equal(chatBtn.getAttribute("aria-pressed"), "true");
    assert.equal(inspectorBtn.getAttribute("aria-pressed"), "false");

    // Clicking Files & runs switches to inspector and clears data-right-collapsed.
    inspectorBtn.click();
    assert.equal(api.getMobilePane(), "inspector");
    assert.equal(docEl.dataset.mobilePane, "inspector");
    assert.equal(attrs.has("data-right-collapsed"), false);
    assert.equal(inspectorBtn.getAttribute("aria-pressed"), "true");

    // Programmatic set("right", true) switches back to conversation without altering desktop storage.
    api.set("right", true);
    assert.equal(api.getMobilePane(), "conversation");
    assert.equal(attrs.has("data-right-collapsed"), true);
    assert.equal(storage.get("simjecture-right-collapsed"), "false");

    // Programmatic set("right", false) (e.g. opening a file link) reveals inspector pane.
    api.set("right", false);
    assert.equal(api.getMobilePane(), "inspector");
    assert.equal(attrs.has("data-right-collapsed"), false);

    // Returning to desktop restores desktop's saved collapsed.right=false state.
    api.setMobilePane("conversation");
    assert.equal(attrs.has("data-right-collapsed"), true);
    setNarrow(false);
    assert.equal(attrs.has("data-right-collapsed"), false);
  });

  it("resets mobile pane to conversation when entering narrow layout from desktop", () => {
    const { api, attrs, docEl, setNarrow } = setupDom({
      narrow: false,
      mobile: false,
      storedRight: "true",
    });

    assert.equal(attrs.has("data-right-collapsed"), true);
    api.setMobilePane("inspector");
    setNarrow(true);
    assert.equal(api.getMobilePane(), "conversation");
    assert.equal(docEl.dataset.mobilePane, "conversation");
    assert.equal(attrs.has("data-right-collapsed"), true);

    // Clicking Files & runs still opens inspector even though desktop saved right-collapsed=true.
    api.setMobilePane("inspector");
    assert.equal(attrs.has("data-right-collapsed"), false);
    // Returning to desktop restores right-collapsed=true.
    setNarrow(false);
    assert.equal(attrs.has("data-right-collapsed"), true);
  });
});
