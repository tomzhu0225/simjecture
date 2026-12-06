import assert from "node:assert/strict";
import { mkdirSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { before, describe, it } from "node:test";
import { fileURLToPath, pathToFileURL } from "node:url";
import { buildSync } from "esbuild";

const here = dirname(fileURLToPath(import.meta.url));
const frontendRoot = resolve(here, "..");
const outDir = resolve(frontendRoot, "dist-test");

let stateMod;
let traceMod;
let graphMod;
let launchMod;
let mainMod;

class FakeElement {
  constructor(tag) {
    this.tagName = tag.toUpperCase();
    this.children = [];
    this.attributes = {};
    this.dataset = {};
    this.hidden = false;
    this.disabled = false;
    this.required = false;
    this.value = "";
    this.textContent = "";
    this.className = "";
    this.href = "";
    this.checked = true;
    this.options = [];
    this.listeners = new Map();
    this.classList = {
      _set: new Set(),
      add: (...cls) => cls.forEach((c) => this.classList._set.add(c)),
      remove: (...cls) => cls.forEach((c) => this.classList._set.delete(c)),
      toggle: (c, force) => {
        if (force === undefined) {
          if (this.classList._set.has(c)) {
            this.classList._set.delete(c);
            return false;
          }
          this.classList._set.add(c);
          return true;
        }
        if (force) this.classList._set.add(c);
        else this.classList._set.delete(c);
        return Boolean(force);
      },
      contains: (c) => this.classList._set.has(c),
    };
  }
  append(...nodes) {
    for (const node of nodes) {
      this.children.push(node);
      if (this.tagName === "SELECT" && node?.tagName === "OPTION") {
        this.options.push(node);
      }
    }
  }
  prepend(...nodes) {
    this.children.unshift(...nodes);
  }
  replaceChildren(...nodes) {
    this.children = [];
    if (this.tagName === "SELECT") this.options = [];
    this.append(...nodes);
  }
  setAttribute(name, value) {
    this.attributes[name] = String(value);
  }
  getAttribute(name) {
    return this.attributes[name] ?? null;
  }
  addEventListener(type, fn) {
    if (!this.listeners.has(type)) this.listeners.set(type, []);
    this.listeners.get(type).push(fn);
  }
  dispatch(type, event = {}) {
    for (const fn of this.listeners.get(type) || []) fn(event);
  }
  querySelector() {
    return null;
  }
  querySelectorAll() {
    return [];
  }
  focus() {}
  remove() {}
}

function installFakeI18n() {
  globalThis.SimjectureI18n = {
    ready: Promise.resolve(),
    getLanguage: () => "en",
    t: (key, params = {}) =>
      Object.entries(params).reduce((acc, [k, v]) => `${acc}:${k}=${v}`, String(key)),
    live: (fn) => ({ toString: () => String(fn() ?? ""), toJSON: () => String(fn() ?? "") }),
    message: (key, params = {}) => ({
      toString: () => globalThis.SimjectureI18n.t(key, params),
      toJSON: () => globalThis.SimjectureI18n.t(key, params),
    }),
    label: (v, fallback) => String(fallback ?? v ?? ""),
    known: (_k, v) => String(v ?? ""),
    content: (node, value) => {
      if (node) node.textContent = String(value ?? "");
      return node;
    },
    bindText: (node, fn) => {
      if (node) node.textContent = String(fn() ?? "");
      return node;
    },
    text: (node, key) => {
      if (node) node.textContent = String(key);
      return node;
    },
    attribute: (node, name, fn) => {
      const val = fn();
      if (node && val != null) node.setAttribute(name, String(val));
      return node;
    },
    render: (node, value, fn) => {
      fn(String(value ?? ""));
      return node;
    },
  };
}

before(async () => {
  installFakeI18n();
  mkdirSync(outDir, { recursive: true });
  buildSync({
    entryPoints: [
      resolve(frontendRoot, "src/monitor/state.ts"),
      resolve(frontendRoot, "src/monitor/research-trace.ts"),
      resolve(frontendRoot, "src/monitor/claim-graph.ts"),
      resolve(frontendRoot, "src/monitor/launch-dialog.ts"),
      resolve(frontendRoot, "src/monitor/main.ts"),
    ],
    outdir: outDir,
    outbase: resolve(frontendRoot, "src"),
    bundle: true,
    splitting: true,
    format: "esm",
    target: "node22",
    platform: "neutral",
    mainFields: ["module", "main"],
    outExtension: { ".js": ".mjs" },
  });
  const load = (rel) => import(pathToFileURL(resolve(outDir, rel)).href);
  [stateMod, traceMod, graphMod, launchMod, mainMod] = await Promise.all([
    load("monitor/state.mjs"),
    load("monitor/research-trace.mjs"),
    load("monitor/claim-graph.mjs"),
    load("monitor/launch-dialog.mjs"),
    load("monitor/main.mjs"),
  ]);
});

describe("P0-03: traceSignature ignores volatile countdowns", () => {
  it("keeps traceSignature identical across 1s remaining_seconds and elapsed_seconds ticks", () => {
    const snap = { recent_events: [{ kind: "tool", summary: "run" }], warnings: [], token_usage: { total_tokens: 10 } };
    const engineT1 = {
      mode: "minimal",
      status: "running",
      remaining_seconds: 599,
      elapsed_seconds: 1,
      updated_at: 1000,
      budget_control: { supported: true, deadline: 2000, remaining_seconds: 599 },
      swarm: {
        enabled: true,
        swarms: [{ id: "sw1", members: [{ id: "w1", status: "running", elapsed_seconds: 12 }], board: [] }],
      },
    };
    const engineT2 = {
      ...engineT1,
      remaining_seconds: 598,
      elapsed_seconds: 2,
      updated_at: 1001,
      budget_control: { supported: true, deadline: 2000, remaining_seconds: 598 },
      swarm: {
        enabled: true,
        swarms: [{ id: "sw1", members: [{ id: "w1", status: "running", elapsed_seconds: 13 }], board: [] }],
      },
    };
    const sig1 = traceMod.computeTraceSignature(snap, engineT1);
    const sig2 = traceMod.computeTraceSignature(snap, engineT2);
    assert.equal(sig1, sig2);

    const engineBoardUpdate = {
      ...engineT2,
      swarm: {
        enabled: true,
        swarms: [
          {
            id: "sw1",
            members: [{ id: "w1", status: "running", elapsed_seconds: 14 }],
            board: [{ sender: "w1", content: "found instability" }],
          },
        ],
      },
    };
    assert.notEqual(sig1, traceMod.computeTraceSignature(snap, engineBoardUpdate));
  });
});

function makeFakeMonitorEnv(initialUrl = "http://localhost/monitor") {
  const elements = new Map();
  const getEl = (id) => {
    if (!elements.has(id)) {
      const tag = id.includes("select") || id.endsWith("backend") ? "select" : "div";
      elements.set(id, new FakeElement(tag));
    }
    return elements.get(id);
  };
  let currentUrl = new URL(initialUrl);
  const historyCalls = [];
  const location = {
    get href() {
      return currentUrl.href;
    },
    get search() {
      return currentUrl.search;
    },
  };
  const history = {
    pushState(_s, _t, url) {
      historyCalls.push(["pushState", String(url)]);
      currentUrl = new URL(url, currentUrl);
    },
    replaceState(_s, _t, url) {
      historyCalls.push(["replaceState", String(url)]);
      currentUrl = new URL(url, currentUrl);
    },
  };
  const document = {
    createElement: (tag) => new FakeElement(tag),
    getElementById: getEl,
    querySelector: (sel) => (sel === '[name="capability_directory"]' ? getEl("capability_directory") : null),
    querySelectorAll: () => [],
  };
  const windowObj = {
    StudyNavigation: {
      workspace: (p, c, v) => `/workspace#project=${p}&study=${c}&view=${v}`,
    },
    StudyBudget: { render: () => {} },
    localStorage: { getItem: () => "{}", setItem: () => {}, removeItem: () => {} },
  };
  const ui = new Proxy({}, { get: (_t, prop) => getEl(String(prop)) });
  return { elements, getEl, location, history, historyCalls, getUrl: () => currentUrl, document, windowObj, ui };
}

describe("P0-04: pollTick recovers from offline bootstrap and empty campaign list", () => {
  it("retries /api/bootstrap while !bootstrapped and polls /api/campaigns when selectedCampaign is null", async () => {
    const env = makeFakeMonitorEnv();
    const st = {
      ...stateMod.state,
      campaigns: [],
      selectedCampaign: null,
      snapshot: null,
      bootstrapped: false,
      pollInFlight: false,
      snapshotRequest: 0,
      pollCount: 0,
      expandedDetails: new Set(),
      executionConsoleCache: new Map(),
      executionConsoleErrors: new Map(),
      executionLoads: new Set(),
      swarmCollapsedStages: new Set(),
      swarmStopInFlight: new Set(),
      graphPositions: new Map(),
    };
    const calls = [];
    const rendered = [];
    let bootstrapOnline = false;
    let availableCampaigns = [];

    Object.assign(stateMod.testOverrides, {
      state: st,
      ui: env.ui,
      location: env.location,
      history: env.history,
      document: env.document,
      window: env.windowObj,
      renderSnapshot: () => rendered.push(st.selectedCampaign),
      setSync: () => {},
      showToast: () => {},
      loadGraphPositions: () => {},
      api: async (path) => {
        calls.push(path);
        if (path === "/api/bootstrap") {
          if (!bootstrapOnline) throw new Error("Server offline");
          return {
            allow_mutations: true,
            control_token: "tok",
            default_backend: "codex-glm",
            selected_campaign: null,
            campaigns: [],
          };
        }
        if (path === "/api/campaigns") {
          return { campaigns: availableCampaigns };
        }
        if (path.startsWith("/api/snapshot?campaign=")) {
          return { snapshot: { execution_status: "running" }, campaign: st.selectedCampaign };
        }
        return {};
      },
    });

    try {
      // 1. Offline initial load leaves bootstrapped=false; pollTick retries and throws for backoff.
      await assert.rejects(() => mainMod.pollTick(), /Server offline/);
      assert.equal(st.bootstrapped, false);

      // 2. Server comes online with 0 campaigns -> bootstrapped=true, selectedCampaign=null.
      bootstrapOnline = true;
      await mainMod.pollTick();
      assert.equal(st.bootstrapped, true);
      assert.equal(st.selectedCampaign, null);

      // 3. Even with selectedCampaign === null, pollTick polls /api/campaigns and auto-loads new study.
      availableCampaigns = [{ id: "camp-new", display_name: "New Study", execution_status: "running" }];
      await mainMod.pollTick();
      assert.equal(st.selectedCampaign, "camp-new");
      assert.equal(env.getUrl().searchParams.get("campaign"), "camp-new");
      assert.deepEqual(rendered, ["camp-new"]);
      assert.ok(calls.includes("/api/campaigns"));
    } finally {
      for (const k of Object.keys(stateMod.testOverrides)) delete stateMod.testOverrides[k];
    }
  });
});

describe("P0-05: launchCampaign resets defaults, updates route/state, and toasts post-close errors", () => {
  it("restores bootstrap defaults, clears #launch-model.required, syncs URL, and clears old snapshot", async () => {
    const env = makeFakeMonitorEnv("http://localhost/monitor?campaign=old-camp");
    const backend = env.getEl("launch-backend");
    for (const val of ["codex-glm", "codex", "grok", "agy"]) {
      const opt = new FakeElement("option");
      opt.value = val;
      backend.append(opt);
    }
    const model = env.getEl("launch-model");
    const execBackend = env.getEl("launch-execution-backend");
    const capDir = env.getEl("capability_directory");
    const dialog = env.getEl("new-run-dialog");
    let dialogClosed = false;
    dialog.close = () => {
      dialogClosed = true;
    };
    const form = env.getEl("new-run-form");
    form.reset = () => {
      backend.value = "codex-glm";
      model.value = "";
      execBackend.value = "bubblewrap";
      capDir.value = "";
    };
    const origFormData = globalThis.FormData;
    globalThis.FormData = class {
      get(key) {
        const vals = {
          mode: "minimal",
          backend: "codex",
          model: "gpt-5",
          execution_backend: "bubblewrap",
          hypothesis: "Test hypothesis",
          max_wall_seconds: "3600",
          max_command_seconds: "600",
        };
        return vals[key] ?? "";
      }
    };

    const st = {
      ...stateMod.state,
      selectedCampaign: "old-camp",
      snapshot: { snapshot: { execution_status: "running" }, campaign: "old-camp" },
      graphZoom: 2.2,
      allowMutations: true,
      launchSubmitting: false,
      expandedDetails: new Set(["old"]),
      executionConsoleCache: new Map([["old", "text"]]),
      executionConsoleErrors: new Map(),
      executionLoads: new Set(),
      swarmCollapsedStages: new Set(),
      swarmStopInFlight: new Set(),
      graphPositions: new Map(),
    };
    const toasts = [];

    Object.assign(stateMod.testOverrides, {
      state: st,
      ui: env.ui,
      location: env.location,
      history: env.history,
      document: env.document,
      window: env.windowObj,
      setSync: () => {},
      loadGraphPositions: () => {},
      showToast: (msg, err) => toasts.push([String(msg), Boolean(err)]),
      api: async (path, opts) => {
        if (path === "/api/campaigns" && opts?.method === "POST") {
          return { campaign: "new-camp", campaign_id: "new-camp" };
        }
        if (path === "/api/campaigns") {
          return { campaigns: [{ id: "new-camp", display_name: "New", execution_status: "running" }] };
        }
        if (path.startsWith("/api/snapshot?campaign=new-camp")) {
          throw new Error("Transient snapshot timeout");
        }
        return {};
      },
    });
    mainMod.wireMonitorCallbacks();
    launchMod.applyBootstrapLaunchDefaults({
      default_backend: "codex-glm",
      default_model: "",
      default_execution_backend: "bubblewrap",
      default_capabilities: "/tools",
    });

    try {
      backend.value = "codex";
      launchMod.updateLaunchRoute();
      assert.equal(model.required, true);

      await launchMod.launchCampaign({ preventDefault() {} });
      assert.equal(dialogClosed, true);
      assert.equal(backend.value, "codex-glm");
      assert.equal(capDir.value, "/tools");
      assert.equal(model.required, false, "#launch-model.required must reset for codex-glm");
      assert.equal(st.selectedCampaign, "new-camp");
      assert.equal(env.getUrl().searchParams.get("campaign"), "new-camp");
      assert.equal(st.snapshot, null, "stale old snapshot must be cleared");
      assert.equal(st.graphZoom, 1);
      assert.equal(env.getEl("new-run-error").hidden, true, "closed dialog error must stay hidden");
      assert.ok(
        toasts.some(([msg, isErr]) => isErr && msg.includes("Transient snapshot timeout")),
        "post-close snapshot failure must toast visibly",
      );
    } finally {
      globalThis.FormData = origFormData;
      for (const k of Object.keys(stateMod.testOverrides)) delete stateMod.testOverrides[k];
    }
  });
});

describe("P1 fixes: CJK graph wrapping, dynamic backend options, and null remaining_seconds guard", () => {
  it("wraps spaceless CJK text across multiple lines within weighted width", () => {
    const cjk = "当系统雷诺数超过临界值时会出现周期性涡脱落现象并且阻力系数显著增大";
    const lines = graphMod.wrapText(cjk, 20, 3);
    assert.ok(lines.length >= 2, "spaceless CJK must wrap instead of collapsing to 1 line");
    for (const line of lines) {
      assert.ok(graphMod.textDisplayWidth(line) <= 20, `line exceeds width: ${line}`);
    }
  });

  it("keeps steer-study-link visible when engine.remaining_seconds is null", () => {
    const env = makeFakeMonitorEnv("http://localhost/monitor?campaign=c1");
    const st = {
      ...stateMod.state,
      selectedCampaign: "c1",
      allowMutations: true,
      snapshot: {
        snapshot: {},
        engine: { mode: "minimal", status: "running", remaining_seconds: null },
      },
    };
    Object.assign(stateMod.testOverrides, {
      state: st,
      ui: env.ui,
      location: env.location,
      document: env.document,
      window: env.windowObj,
    });
    try {
      mainMod.renderControls({ can_pause: true, can_resume: false, can_cancel: true });
      assert.equal(env.getEl("steer-study-link").hidden, false);
    } finally {
      for (const k of Object.keys(stateMod.testOverrides)) delete stateMod.testOverrides[k];
    }
  });

  it("appends non-default bootstrap backend option without altering default 4 options", () => {
    const env = makeFakeMonitorEnv("http://localhost/monitor");
    Object.assign(stateMod.testOverrides, { document: env.document });
    try {
      const select = new FakeElement("select");
      for (const val of ["codex-glm", "codex", "grok", "agy"]) {
        const opt = new FakeElement("option");
        opt.value = val;
        select.append(opt);
      }
      launchMod.syncBackendOptions(select, {
        backend: "codex-glm",
        model: "",
        execution_backend: "bubblewrap",
        capabilities: "",
        backends: [],
      });
      assert.equal(select.options.length, 4);

      launchMod.syncBackendOptions(select, {
        backend: "claude",
        model: "",
        execution_backend: "bubblewrap",
        capabilities: "",
        backends: [],
      });
      assert.equal(select.options.length, 5);
      assert.equal(select.options[4].value, "claude");
    } finally {
      for (const k of Object.keys(stateMod.testOverrides)) delete stateMod.testOverrides[k];
    }
  });
});

describe("Emitted app.js compat bridge and __simjectureMonitorTest", () => {
  it("loads emitted app.js with __SIMJECTURE_TEST_NO_BOOT__ and exposes compat globals", async () => {
    const { readFileSync } = await import("node:fs");
    const vm = await import("node:vm");
    const bundlePath = resolve(frontendRoot, "../src/conjecture_solver/web/static/app.js");
    const source = readFileSync(bundlePath, "utf8");
    const sandbox = {
      __SIMJECTURE_TEST_NO_BOOT__: true,
      SimjectureI18n: globalThis.SimjectureI18n,
      URL,
      URLSearchParams,
      Set,
      Map,
      Promise,
      Object,
      Array,
      String,
      Number,
      Boolean,
      Math,
      Date,
      JSON,
      Error,
      TypeError,
      AbortController,
      console,
      setTimeout,
      clearTimeout,
    };
    sandbox.globalThis = sandbox;
    vm.runInNewContext(source, sandbox);

    const expectedGlobals = [
      "state",
      "showToast",
      "renderExecutions",
      "setBadge",
      "renderCampaignPicker",
      "renderGraph",
      "renderLoopProgress",
      "renderResearchTrace",
      "renderMetrics",
      "evidenceCard",
      "renderInspector",
      "graphData",
      "renderCommissioningInspector",
      "engineEventSummary",
      "__simjectureMonitorTest",
    ];
    for (const name of expectedGlobals) {
      assert.ok(sandbox[name] !== undefined, `missing global ${name}`);
    }
    const env = makeFakeMonitorEnv("http://localhost/monitor?campaign=old");
    const testState = { ...sandbox.state, selectedCampaign: "old" };
    sandbox.__simjectureMonitorTest.configure({
      state: testState,
      ui: env.ui,
      location: env.location,
      history: env.history,
      document: env.document,
      window: env.windowObj,
    });
    testState.selectedCampaign = "next";
    sandbox.__simjectureMonitorTest.writeCampaignRoute();
    assert.equal(env.getUrl().searchParams.get("campaign"), "next");
    sandbox.__simjectureMonitorTest.reset();
  });
});
