import assert from "node:assert/strict";
import { mkdirSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { before, describe, it } from "node:test";
import { fileURLToPath, pathToFileURL } from "node:url";
import { buildSync } from "esbuild";

const here = dirname(fileURLToPath(import.meta.url));
const frontendRoot = resolve(here, "..");
const outDir = resolve(frontendRoot, "dist-test/org-refs-swarm");

let foldersMod;
let refsMod;
let swarmMod;
let knowledgeMod;
let benchmarksMod;
let monitorMod;

function createMockElement(tag, id = "") {
  const classes = new Set();
  const attrs = new Map();
  const node = {
    tagName: tag.toUpperCase(),
    id,
    hidden: false,
    disabled: false,
    value: "",
    textContent: "",
    scrollTop: 0,
    scrollHeight: 100,
    clientHeight: 100,
    dataset: {},
    style: {
      props: {},
      setProperty(k, v) {
        this.props[k] = v;
      },
    },
    children: [],
    parentElement: null,
    isConnected: true,
    classList: {
      add(...names) {
        for (const n of names) classes.add(n);
      },
      remove(...names) {
        for (const n of names) classes.delete(n);
      },
      toggle(name, force) {
        if (force === undefined) {
          if (classes.has(name)) classes.delete(name);
          else classes.add(name);
        } else if (force) classes.add(name);
        else classes.delete(name);
      },
      contains(name) {
        return classes.has(name);
      },
    },
    get className() {
      return [...classes].join(" ");
    },
    set className(val) {
      classes.clear();
      for (const part of String(val || "").split(/\s+/).filter(Boolean)) classes.add(part);
    },
    get childElementCount() {
      return this.children.length;
    },
    get firstChild() {
      return this.children[0] || null;
    },
    setAttribute(k, v) {
      attrs.set(k, String(v));
    },
    getAttribute(k) {
      return attrs.has(k) ? attrs.get(k) : null;
    },
    removeAttribute(k) {
      attrs.delete(k);
    },
    append(...items) {
      for (const item of items) {
        if (!item) continue;
        if (typeof item === "string") {
          this.children.push({ textContent: item });
          continue;
        }
        item.parentElement = this;
        this.children.push(item);
      }
    },
    appendChild(item) {
      this.append(item);
      return item;
    },
    replaceChildren(...items) {
      this.children = [];
      this.append(...items);
    },
    remove() {
      if (this.parentElement) {
        this.parentElement.children = this.parentElement.children.filter((c) => c !== this);
        this.parentElement = null;
      }
    },
    addEventListener() {},
    removeEventListener() {},
    focus() {},
    contains(other) {
      if (other === this) return true;
      return this.children.some((c) => c.contains?.(other));
    },
    querySelector(sel) {
      const mClass = sel.match(/^\.([\w-]+)$/);
      const find = (el) => {
        for (const child of el.children) {
          if (mClass && child.classList.contains(mClass[1])) return child;
          const nested = find(child);
          if (nested) return nested;
        }
        return null;
      };
      return find(this);
    },
    querySelectorAll() {
      return [];
    },
    cloneNode() {
      return createMockElement(tag);
    },
  };
  return node;
}

function installMockDom(idList = []) {
  const byId = new Map();
  for (const id of idList) {
    byId.set(id, createMockElement("div", id));
  }
  const attrBindings = [];
  const prev = {
    document: globalThis.document,
    window: globalThis.window,
    addEventListener: globalThis.addEventListener,
    removeEventListener: globalThis.removeEventListener,
    SimjectureI18n: globalThis.SimjectureI18n,
    matchMedia: globalThis.matchMedia,
    history: globalThis.history,
    location: globalThis.location,
    Option: globalThis.Option,
  };
  globalThis.addEventListener = () => {};
  globalThis.removeEventListener = () => {};
  globalThis.Option = function Option(text = "", value = "") {
    const opt = createMockElement("option");
    opt.textContent = text;
    opt.value = value;
    return opt;
  };
  globalThis.history = { replaceState() {} };
  globalThis.location = { origin: "http://localhost:8765", search: "", hash: "", href: "http://localhost:8765/workspace" };
  globalThis.matchMedia = () => ({ matches: false });
  globalThis.document = {
    hidden: false,
    documentElement: createMockElement("html"),
    body: createMockElement("body"),
    getElementById: (id) => byId.get(id) || null,
    createElement: (tag) => createMockElement(tag),
    createElementNS: (_ns, tag) => createMockElement(tag),
    createTextNode: (text) => ({ textContent: String(text) }),
    querySelector: (sel) => {
      if (sel === "#knowledge-preview .knowledge-preview-actions") {
        const prevEl = byId.get("knowledge-preview");
        return prevEl?.querySelector(".knowledge-preview-actions") || null;
      }
      return null;
    },
    querySelectorAll: () => [],
    addEventListener() {},
    removeEventListener() {},
  };
  globalThis.window = globalThis;
  globalThis.SimjectureI18n = {
    t: (key, params = {}) =>
      Object.keys(params).length ? `${key}:${JSON.stringify(params)}` : key,
    message: (key, params = {}) => ({ toString: () => `${key}:${JSON.stringify(params)}` }),
    live: (fn) => ({ toString: () => String(fn()) }),
    label: (v) => String(v),
    text: (node, key) => {
      if (node) node.textContent = key;
      return node;
    },
    content: (node, val) => {
      if (node) node.textContent = String(val ?? "");
      return node;
    },
    bindText: (node, fn) => {
      if (node) node.textContent = String(fn());
      return node;
    },
    attribute: (node, name, fn) => {
      attrBindings.push({ node, name, fn });
      if (node) node.setAttribute(name, String(fn()));
      return node;
    },
    getLanguage: () => "en",
  };
  return {
    byId,
    attrBindings,
    restore() {
      for (const [k, v] of Object.entries(prev)) {
        if (v === undefined) delete globalThis[k];
        else globalThis[k] = v;
      }
    },
  };
}

before(async () => {
  mkdirSync(outDir, { recursive: true });
  buildSync({
    entryPoints: [
      resolve(frontendRoot, "src/projects/folders.ts"),
      resolve(frontendRoot, "src/refs/index.ts"),
      resolve(frontendRoot, "src/swarm/presets.ts"),
      resolve(frontendRoot, "src/widgets/knowledge.ts"),
      resolve(frontendRoot, "src/widgets/benchmarks.ts"),
      resolve(frontendRoot, "src/widgets/monitor-panel.ts"),
    ],
    outdir: outDir,
    outbase: resolve(frontendRoot, "src"),
    bundle: true,
    format: "esm",
    target: "node22",
    platform: "neutral",
    mainFields: ["module", "main"],
    outExtension: { ".js": ".mjs" },
  });
  const load = (rel) => import(pathToFileURL(resolve(outDir, rel)).href);
  [foldersMod, refsMod, swarmMod, knowledgeMod, benchmarksMod, monitorMod] = await Promise.all([
    load("projects/folders.mjs"),
    load("refs/index.mjs"),
    load("swarm/presets.mjs"),
    load("widgets/knowledge.mjs"),
    load("widgets/benchmarks.mjs"),
    load("widgets/monitor-panel.mjs"),
  ]);
});

describe("P0-08 hosted folder suppression", () => {
  it("short-circuits folder fetches, hides #collection-folders-section, and suppresses attach button in hosted mode", async () => {
    const dom = installMockDom([
      "collection-folders-section",
      "collection-folders-list",
      "collection-add-folder",
      "conversation-folders",
    ]);
    try {
      const calls = [];
      const folders = foldersMod.createWorkspaceFolders();
      folders.init({
        hosted: true,
        readonly: () => false,
        project: () => ({ id: "p-1", name: "Hosted chat", collection: null }),
        api: async (path) => {
          calls.push(path);
          return {};
        },
        notify: () => {},
      });

      assert.equal(dom.byId.get("collection-folders-section").hidden, true);
      folders.selectCollection("col-1");
      assert.equal(dom.byId.get("collection-folders-section").hidden, true);
      assert.equal(dom.byId.get("collection-folders-list").children.length, 0);

      folders.renderConversation({ id: "p-1", name: "Hosted chat", collection: null }, { forceFetch: true });
      await folders.refresh("p-1");

      assert.deepEqual(calls, []);
      assert.equal(dom.byId.get("conversation-folders").children.length, 0);
    } finally {
      dom.restore();
    }
  });
});

describe("P0-12 null state.project language switch in WorkspaceKnowledge", () => {
  it("never throws when state.project becomes null and bound i18n attributes re-evaluate", async () => {
    const dom = installMockDom([
      "knowledge-nav",
      "home-knowledge",
      "conversation-knowledge",
      "knowledge-connect",
      "knowledge-refresh",
      "knowledge-kinds",
      "knowledge-source-count",
      "knowledge-source-filter",
      "knowledge-sources",
      "knowledge-search-panel",
      "knowledge-sources-panel",
      "knowledge-access-panel",
      "knowledge-results",
      "knowledge-results-summary",
      "knowledge-preview",
      "knowledge-error",
      "home-knowledge-picker",
      "home-knowledge-refs",
      "conversation-knowledge-picker",
      "conversation-knowledge-refs",
      "knowledge-copy-mcp",
    ]);
    try {
      let activeProject = { id: "p-1", name: "Plasma Equilibrium", running: false };
      const know = knowledgeMod.createWorkspaceKnowledge();
      know.init(
        { knowledge_available: true, knowledge_capabilities: { connect_folders: true } },
        {
          hosted: false,
          readonly: () => false,
          project: () => activeProject,
          getView: () => "knowledge",
          api: async (path) => {
            if (path === "knowledge-status") return { sources: [] };
            if (path.startsWith("knowledge-read")) {
              return {
                id: "doc-1",
                revision: "abcdef1234567890",
                chunk: 0,
                chunks: 1,
                title: "Magnetic Diffusion",
                source: "src-1",
                source_name: "Papers",
                path: "magnetic.md",
                location: "Section 1",
                current: true,
                url: "#knowledge=doc-1",
                text: "Fixed boundary condition.",
              };
            }
            return {};
          },
          notify: () => {},
        },
      );
      await know.refresh();
      await know.openRoute(new URLSearchParams({ knowledge: "doc-1", chunk: "0" }));
      // Simulate clicking #new-project (state.project -> null) and switching UI language.
      activeProject = null;
      assert.doesNotThrow(() => {
        for (const binding of dom.attrBindings) {
          binding.fn();
        }
      });
      // Refreshing composer also updates preview actions for null project cleanly.
      know.renderComposer();
      const actions = dom.byId.get("knowledge-preview").querySelector(".knowledge-preview-actions");
      assert.ok(actions);
      const titles = actions.children.map((c) => c.getAttribute("title")).filter(Boolean);
      assert.equal(titles.length, 0);
    } finally {
      dom.restore();
    }
  });
});

describe("WorkspaceRefs IME guard, Unix-epoch timestamps, and hosted gating", () => {
  it("guards Enter/Tab during CJK IME composition and formats Unix epoch timestamps", () => {
    const dom = installMockDom(["composer-ref-trigger", "chat-input", "inspector-tabs"]);
    try {
      assert.equal(refsMod.shouldIgnoreImeKey({ isComposing: true, keyCode: 13 }), true);
      assert.equal(refsMod.shouldIgnoreImeKey({ isComposing: false, keyCode: 229 }), true);
      assert.equal(refsMod.shouldIgnoreImeKey({ isComposing: false, keyCode: 13 }), false);

      const baseSec = 1700000000;
      const fiveMinsLaterMs = baseSec * 1000 + 5 * 60 * 1000;
      assert.match(
        refsMod.formatRelativeTime(baseSec, fiveMinsLaterMs),
        /workspace\.btw\.timeMinutes.*"count":5/,
      );

      const refs = refsMod.createWorkspaceRefs();
      refs.init({
        hosted: true,
        readonly: () => false,
        project: () => ({ id: "p-1" }),
        api: async () => {
          throw new Error("Should not call API in hosted mode");
        },
        action: async () => {},
        notify: () => {},
        openProject: async () => {},
      });
      assert.equal(dom.byId.get("composer-ref-trigger").hidden, true);
      assert.equal(refs.tryHandleSlashText("/btw hello"), false);
    } finally {
      dom.restore();
    }
  });
});

describe("WorkspaceMonitor rapid switch abort", () => {
  it("aborts in-flight fetch on rapid open(id) switch and renders the second simulation", async () => {
    const dom = installMockDom([
      "subagent-panel",
      "subagent-toggle",
      "subagent-count",
      "subagent-list",
      "sidebar-simulations",
      "sidebar-run-list",
      "inspector-tabs",
      "simulation-count",
      "command-count",
      "simulation-list",
      "simulation-detail",
      "command-list",
      "command-detail",
    ]);
    try {
      const proj = {
        id: "proj-1",
        simulations: [
          { id: "sim-1", name: "First run", kind: "simulation", status: "running", live: true },
          { id: "sim-2", name: "Second run", kind: "simulation", status: "succeeded", live: false },
        ],
      };
      const requests = [];
      let resolveFirst;
      const monitor = monitorMod.createWorkspaceMonitorFactory().create({
        project: () => proj,
        link: (pid, q) => `#project=${pid}&${new URLSearchParams(q)}`,
        notify: () => {},
        readonly: () => false,
        api: (path, _payload, options) => {
          const entry = { path, signal: options?.signal };
          requests.push(entry);
          if (path.includes("sim-1")) {
            return new Promise((resolve) => {
              resolveFirst = resolve;
            });
          }
          return Promise.resolve({
            id: "sim-2",
            name: "Second run",
            kind: "simulation",
            status: "succeeded",
            live: false,
            output: "second-output",
            files: [],
          });
        },
      });

      const p1 = monitor.open("sim-1");
      const p2 = monitor.open("sim-2");
      await p2;

      assert.equal(requests.length, 2);
      assert.equal(requests[0].signal.aborted, true);
      assert.equal(requests[1].signal.aborted, false);
      assert.equal(dom.byId.get("simulation-detail").dataset.job, "proj-1/sim-2");

      // Late resolution of sim-1 must not overwrite sim-2.
      resolveFirst({
        id: "sim-1",
        name: "First run",
        kind: "simulation",
        status: "running",
        live: true,
        output: "stale-first",
        files: [],
      });
      await p1;
      assert.equal(dom.byId.get("simulation-detail").dataset.job, "proj-1/sim-2");
      monitor.destroy();
    } finally {
      dom.restore();
    }
  });
});

describe("Swarm and Benchmarks pure helpers", () => {
  it("supports skipped/blocked retry, board kind sanitization, and CJK benchmark search", () => {
    assert.equal(swarmMod.SWARM_RETRYABLE_STATUSES.has("skipped"), true);
    assert.equal(swarmMod.SWARM_RETRYABLE_STATUSES.has("blocked"), true);
    assert.equal(swarmMod.sanitizeBoardKind("finding bad token"), "finding-bad-token");
    assert.equal(benchmarksMod.normalizeBenchmarkSearch("动态路由"), "动态路由");
    assert.equal(benchmarksMod.normalizeBenchmarkSearch("GPT-6.1 Sol"), "gpt61sol");
  });
});
