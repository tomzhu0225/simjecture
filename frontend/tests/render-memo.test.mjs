import assert from "node:assert/strict";
import { mkdirSync, readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { before, describe, it } from "node:test";
import { fileURLToPath, pathToFileURL } from "node:url";
import { buildSync } from "esbuild";

const here = dirname(fileURLToPath(import.meta.url));
const frontendRoot = resolve(here, "..");
const repoRoot = resolve(frontendRoot, "..");
const outDir = resolve(frontendRoot, "dist-test/render-memo");

let studyStateMod;
let studyMountMod;
let filesMod;
let monitorStateMod;
let monitorExecMod;
let monitorMainMod;

class FakeNode {
  constructor(tagName) {
    this.tagName = String(tagName || "DIV").toUpperCase();
    this.children = [];
    this.parentElement = null;
    this.attributes = new Map();
    this.dataset = {};
    this.style = { setProperty() {} };
    this.listeners = new Map();
    this._classSet = new Set();
    this._className = "";
    this.id = "";
    this.hidden = false;
    this.disabled = false;
    this.value = "";
    this.textContent = "";
    this.scrollTop = 0;
    this.scrollLeft = 0;
    this.clientHeight = 400;
    this.scrollHeight = 400;
    this.open = false;
    this.isConnected = false;
    this.replaceCount = 0;
    this.options = [];
    this.classList = {
      add: (...t) => {
        for (const c of t) if (c) this._classSet.add(c);
        this._className = [...this._classSet].join(" ");
      },
      remove: (...t) => {
        for (const c of t) this._classSet.delete(c);
        this._className = [...this._classSet].join(" ");
      },
      toggle: (c, force) => {
        const next = force === undefined ? !this._classSet.has(c) : Boolean(force);
        if (next) this._classSet.add(c);
        else this._classSet.delete(c);
        this._className = [...this._classSet].join(" ");
        return next;
      },
      contains: (c) => this._classSet.has(c),
    };
  }
  get className() {
    return this._className;
  }
  set className(val) {
    this._className = String(val || "");
    this._classSet = new Set(this._className.split(/\s+/).filter(Boolean));
  }
  get childElementCount() {
    return this.children.length;
  }
  get childNodes() {
    return this.children;
  }
  get firstChild() {
    return this.children[0] || null;
  }
  setAttribute(k, v) {
    this.attributes.set(k, String(v));
    if (k === "id") this.id = String(v);
    if (k === "class") this.className = String(v);
  }
  getAttribute(k) {
    if (k === "id") return this.id || null;
    if (k === "class") return this.className || null;
    if (this.attributes.has(k)) return this.attributes.get(k);
    if (k.startsWith("data-")) {
      const camel = k.slice(5).replace(/-([a-z])/g, (_, ch) => ch.toUpperCase());
      if (camel in this.dataset) return String(this.dataset[camel]);
    }
    return null;
  }
  hasAttribute(k) {
    return this.getAttribute(k) !== null;
  }
  removeAttribute(k) {
    this.attributes.delete(k);
  }
  append(...nodes) {
    for (const n of nodes) {
      if (n == null) continue;
      if (n.tagName === "#FRAGMENT") {
        this.append(...n.children);
        n.children = [];
        continue;
      }
      if (n instanceof FakeNode) {
        if (n.parentElement) n.remove();
        n.parentElement = this;
        n._setConnected(this.isConnected);
        this.children.push(n);
        if (this.tagName === "SELECT" && n.tagName === "OPTION") this.options.push(n);
      } else {
        this.textContent += String(n);
      }
    }
  }
  appendChild(node) {
    this.append(node);
    return node;
  }
  cloneNode(deep = false) {
    const copy = new FakeNode(this.tagName);
    copy.className = this.className;
    for (const [k, v] of this.attributes.entries()) copy.setAttribute(k, v);
    if (deep) {
      for (const c of this.children) copy.append(c.cloneNode(true));
    }
    return copy;
  }
  prepend(...nodes) {
    for (const n of [...nodes].reverse()) {
      if (n instanceof FakeNode) {
        n.parentElement = this;
        n._setConnected(this.isConnected);
        this.children.unshift(n);
      }
    }
  }
  replaceChildren(...nodes) {
    this.replaceCount += 1;
    for (const c of this.children) {
      c.parentElement = null;
      c._setConnected(false);
    }
    this.children = [];
    if (this.tagName === "SELECT") this.options = [];
    this.textContent = "";
    this.append(...nodes);
  }
  remove() {
    if (!this.parentElement) return;
    const idx = this.parentElement.children.indexOf(this);
    if (idx >= 0) this.parentElement.children.splice(idx, 1);
    this.parentElement = null;
    this._setConnected(false);
  }
  _setConnected(connected) {
    this.isConnected = connected;
    for (const c of this.children) c._setConnected(connected);
  }
  contains(other) {
    let cur = other;
    while (cur) {
      if (cur === this) return true;
      cur = cur.parentElement;
    }
    return false;
  }
  addEventListener(type, fn) {
    if (!this.listeners.has(type)) this.listeners.set(type, new Set());
    this.listeners.get(type).add(fn);
  }
  removeEventListener(type, fn) {
    this.listeners.get(type)?.delete(fn);
  }
  add(opt) {
    this.append(opt);
  }
  closest(sel) {
    let cur = this;
    while (cur) {
      if (matchSimple(cur, sel)) return cur;
      cur = cur.parentElement;
    }
    return null;
  }
  matches(sel) {
    return matchSimple(this, sel);
  }
  querySelector(sel) {
    return this.querySelectorAll(sel)[0] || null;
  }
  querySelectorAll(sel) {
    const out = [];
    const directScope = sel.trim().startsWith(":scope >");
    if (directScope) {
      const sub = sel.trim().slice(":scope >".length).trim();
      for (const c of this.children) if (matchSimple(c, sub)) out.push(c);
      return out;
    }
    const parts = sel.trim().split(/\s+/);
    const walk = (node) => {
      for (const c of node.children) {
        if (matchDescendant(c, parts)) out.push(c);
        walk(c);
      }
    };
    walk(this);
    return out;
  }
}

function matchSimple(node, sel) {
  let rest = sel.trim();
  const tagMatch = rest.match(/^[a-zA-Z0-9-]+/);
  if (tagMatch) {
    if (node.tagName !== tagMatch[0].toUpperCase()) return false;
    rest = rest.slice(tagMatch[0].length);
  }
  for (const m of rest.matchAll(/#([a-zA-Z0-9_-]+)/g)) {
    if (node.id !== m[1]) return false;
  }
  for (const m of rest.matchAll(/\.([a-zA-Z0-9_-]+)/g)) {
    if (!node._classSet.has(m[1])) return false;
  }
  for (const m of rest.matchAll(/\[([^=\]]+)(?:="([^"]*)")?\]/g)) {
    const val = node.getAttribute(m[1]);
    if (m[2] === undefined ? val === null : val !== m[2]) return false;
  }
  return true;
}

function matchDescendant(node, parts) {
  if (!matchSimple(node, parts[parts.length - 1])) return false;
  let idx = parts.length - 2;
  let cur = node.parentElement;
  while (idx >= 0 && cur) {
    if (matchSimple(cur, parts[idx])) idx -= 1;
    cur = cur.parentElement;
  }
  return idx < 0;
}

function setupFakeDom() {
  const root = new FakeNode("html");
  root.isConnected = true;
  const body = new FakeNode("body");
  root.append(body);
  const doc = {
    body,
    documentElement: root,
    activeElement: null,
    createElement: (tag) => new FakeNode(tag),
    createElementNS: (_ns, tag) => new FakeNode(tag),
    createDocumentFragment: () => new FakeNode("#FRAGMENT"),
    getElementById: (id) => root.querySelector(`#${id}`),
    querySelector: (sel) => root.querySelector(sel),
    querySelectorAll: (sel) => root.querySelectorAll(sel),
    addEventListener: () => {},
    removeEventListener: () => {},
  };
  const i18n = {
    ready: Promise.resolve(),
    getLanguage: () => "en",
    t: (key, params = {}) =>
      Object.keys(params).length ? `${key}:${JSON.stringify(params)}` : String(key),
    live: (fn) => ({ toString: () => String(fn() ?? ""), toJSON: () => String(fn() ?? "") }),
    message: (key, params = {}) => ({
      toString: () => i18n.t(key, params),
      toJSON: () => i18n.t(key, params),
    }),
    label: (v, fb) => String(fb ?? v ?? ""),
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
      if (!node) return node;
      if (val == null) node.removeAttribute(name);
      else node.setAttribute(name, String(val));
      return node;
    },
    render: (node, value, fn) => {
      fn(String(value ?? ""));
      return node;
    },
    apply: () => {},
  };
  globalThis.document = doc;
  globalThis.window = {
    document: doc,
    innerWidth: 1280,
    location: { origin: "http://127.0.0.1:8765", href: "http://127.0.0.1:8765/workspace", search: "" },
    addEventListener: () => {},
    removeEventListener: () => {},
  };
  globalThis.location = globalThis.window.location;
  globalThis.Node = FakeNode;
  globalThis.Element = FakeNode;
  globalThis.HTMLElement = FakeNode;
  globalThis.Option = function Option(text, value) {
    const o = new FakeNode("option");
    o.textContent = String(text ?? "");
    o.value = String(value ?? "");
    return o;
  };
  globalThis.SimjectureI18n = i18n;
  globalThis.matchMedia = () => ({ matches: false });
  return { root, body, doc, i18n };
}

before(async () => {
  setupFakeDom();
  mkdirSync(outDir, { recursive: true });
  buildSync({
    entryPoints: [
      resolve(frontendRoot, "src/study-live/state.ts"),
      resolve(frontendRoot, "src/study-live/mount.ts"),
      resolve(frontendRoot, "src/files/index.ts"),
      resolve(frontendRoot, "src/monitor/state.ts"),
      resolve(frontendRoot, "src/monitor/executions.ts"),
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
  [studyStateMod, studyMountMod, filesMod, monitorStateMod, monitorExecMod, monitorMainMod] =
    await Promise.all([
      load("study-live/state.mjs"),
      load("study-live/mount.mjs"),
      load("files/index.mjs"),
      load("monitor/state.mjs"),
      load("monitor/executions.mjs"),
      load("monitor/main.mjs"),
    ]);
});

describe("Study-Live signature stability and in-place timer patching", () => {
  const makeCtx = (overrides = {}) => ({
    study: { campaign: "camp-memo", question: "Verify heat flux", path: "/tmp/s1" },
    studies: [{ campaign: "camp-memo", question: "Verify heat flux" }],
    readonly: false,
    hosted: false,
    api: async () => ({}),
    data: {
      snapshot: { snapshot: { phase: "running", round: 2, deadline: 1_800_000_000 } },
      live: {
        status: "running",
        round: 2,
        remaining: 3600,
        elapsed: 120,
        activity: "Solving grid N=128",
        last_activity: 1_700_000_000,
        now: { active: true, code: "running_experiments", detail: "N=128", updated_at: 1_700_000_000 },
        budget_control: { supported: true, deadline: 1_800_000_000, remaining_seconds: 3600 },
        usage: { input_tokens: 1000, output_tokens: 400 },
        ...overrides,
      },
      report: { status: "running", experiments: [], reviews: [] },
      results: "# Findings\nStable.",
    },
  });

  it("keeps computeHeaderSig, computeStudySig, and computeStreamSig stable across 1s countdown ticks", () => {
    const uiState = studyStateMod.getCampaignState("camp-memo");
    const ctx1 = makeCtx({ remaining: 3600, elapsed: 120 });
    const ctx2 = makeCtx({
      remaining: 3599,
      elapsed: 121,
      last_activity: 1_700_000_001,
      now: { active: true, code: "running_experiments", detail: "N=128", updated_at: 1_700_000_001 },
      budget_control: { supported: true, deadline: 1_800_000_000, remaining_seconds: 3599 },
    });
    const items1 = [{ id: "exp:1", kind: "experiment", status: "running", data: { id: "1", elapsed_seconds: 10 } }];
    const items2 = [{ id: "exp:1", kind: "experiment", status: "running", data: { id: "1", elapsed_seconds: 11 } }];

    assert.equal(studyStateMod.computeHeaderSig(ctx1, "running"), studyStateMod.computeHeaderSig(ctx2, "running"));
    assert.equal(studyStateMod.computeStudySig(ctx1, uiState, "running"), studyStateMod.computeStudySig(ctx2, uiState, "running"));
    assert.equal(
      studyStateMod.computeStreamSig(ctx1, uiState, "running", items1),
      studyStateMod.computeStreamSig(ctx2, uiState, "running", items2),
    );

    // Structural changes must still invalidate signatures.
    const ctxStatus = makeCtx({ status: "completed", remaining: 0, elapsed: 3600 });
    assert.notEqual(studyStateMod.computeHeaderSig(ctx1, "running"), studyStateMod.computeHeaderSig(ctxStatus, "completed"));
    const ctxZeroBudget = makeCtx({
      budget_control: { supported: true, deadline: 1_800_000_000, remaining_seconds: 0 },
    });
    assert.notEqual(studyStateMod.computeStudySig(ctx1, uiState, "running"), studyStateMod.computeStudySig(ctxZeroBudget, uiState, "running"));
    const ctxDetail = makeCtx({
      now: { active: true, code: "running_experiments", detail: "N=256", updated_at: 1_700_000_002 },
    });
    assert.notEqual(
      studyStateMod.computeStreamSig(ctx1, uiState, "running", items1),
      studyStateMod.computeStreamSig(ctxDetail, uiState, "running", items1),
    );
  });

  it("patches slim header, center stream Now time, and Study KV time in place without replaceChildren", () => {
    const { body } = setupFakeDom();
    const centerHost = new FakeNode("div");
    const studySlot = new FakeNode("div");
    const swarmSlot = new FakeNode("div");
    const simsSlot = new FakeNode("div");
    body.append(centerHost, studySlot, swarmSlot, simsSlot);
    const rightSlots = { study: studySlot, swarm: swarmSlot, simulations: simsSlot };
    const api = studyMountMod.createStudyLiveApi();

    api.render(centerHost, rightSlots, makeCtx({ remaining: 3600 }));
    const root = centerHost.querySelector(":scope > .study-live-center");
    const slotHeader = root.children[0];
    const slotStream = root.children[1];
    const studyRoot = studySlot.querySelector(":scope > .study-slot-root");
    assert.equal(slotHeader.replaceCount, 1);
    assert.equal(slotStream.replaceCount, 1);
    assert.equal(studyRoot.replaceCount, 1);

    const headerTimeNode = slotHeader.querySelector(".study-live-time");
    const studyTimeNode = studyRoot.querySelector(".study-kv-value.is-tabular");
    const streamNowTimeNode = slotStream.querySelector("time.study-live-now-time");
    assert.ok(headerTimeNode && studyTimeNode && streamNowTimeNode);

    // Poll tick: remaining drops 3600 -> 3540 and updated_at advances by 1s.
    api.render(
      centerHost,
      rightSlots,
      makeCtx({
        remaining: 3540,
        elapsed: 180,
        last_activity: 1_700_000_060,
        now: { active: true, code: "running_experiments", detail: "N=128", updated_at: 1_700_000_060 },
        budget_control: { supported: true, deadline: 1_800_000_000, remaining_seconds: 3540 },
      }),
    );

    assert.equal(slotHeader.replaceCount, 1, "header slot must not rebuild on countdown tick");
    assert.equal(slotStream.replaceCount, 1, "stream slot must not rebuild on heartbeat tick");
    assert.equal(studyRoot.replaceCount, 1, "study tab slot must not rebuild on countdown tick");
    assert.equal(slotHeader.querySelector(".study-live-time"), headerTimeNode, "same header timer node");
    assert.equal(studyRoot.querySelector(".study-kv-value.is-tabular"), studyTimeNode, "same KV timer node");
    assert.ok(headerTimeNode.textContent.includes("59m"), "header countdown patched in place");
    assert.ok(studyTimeNode.textContent.includes("59m"), "study KV countdown patched in place");

    // triggerStreamRender must also skip replaceChildren when streamSig is unchanged.
    studyStateMod.triggerStreamRender("camp-memo");
    assert.equal(slotStream.replaceCount, 1, "renderStreamForCampaign skips unchanged streamSig");
    api.destroy(centerHost);
  });
});

describe("files/index.ts preserves listSignature across same-project polls", () => {
  it("does not rebuild #project-files DOM on same-project poll ticks, and rebuilds on change or switch", () => {
    const { body } = setupFakeDom();
    const projectFiles = new FakeNode("div");
    projectFiles.id = "project-files";
    const viewerPane = new FakeNode("div");
    viewerPane.id = "file-viewer-pane";
    viewerPane.hidden = true;
    body.append(projectFiles, viewerPane);

    const projectA = {
      id: "proj-A",
      files: [
        { name: "solver.py", root: "conversation", bytes: 120, change: "unchanged" },
        { name: "README.md", root: "conversation", bytes: 48, change: "modified" },
      ],
    };
    const wf = filesMod.createWorkspaceFiles();
    wf.init({
      project: () => projectA,
      readonly: () => false,
      workspaceURL: (u) => u,
      notify: () => {},
      action: () => {},
      refreshProject: async () => {},
      api: async () => ({}),
    });

    wf.render(projectA);
    assert.equal(projectFiles.replaceCount, 1);
    const firstRow = projectFiles.children[0];
    assert.ok(firstRow);

    // Three 2s polls for the exact same project & files must keep the exact DOM nodes.
    wf.render(projectA);
    wf.render(projectA);
    wf.render(projectA);
    assert.equal(projectFiles.replaceCount, 1, "same-project poll must not tear down #project-files");
    assert.equal(projectFiles.children[0], firstRow);

    // Updating file metadata or switching project must rebuild.
    wf.render({ ...projectA, files: [{ ...projectA.files[0], bytes: 256 }, projectA.files[1]] });
    assert.equal(projectFiles.replaceCount, 2, "file size change triggers rebuild");
    wf.render({ id: "proj-B", files: [{ name: "other.py", root: "conversation", bytes: 10 }] });
    assert.equal(projectFiles.replaceCount, 3, "project switch triggers rebuild");
  });
});

describe("/monitor memoization, in-place execution patching, picker diff, and poller lifecycle", () => {
  it("memoizes renderCurrentAction markdown/plainText across 1s wait ticks and patches wait label", () => {
    const { body, doc } = setupFakeDom();
    const actionEl = new FakeNode("div");
    actionEl.id = "current-action";
    const symbol = new FakeNode("span");
    symbol.className = "action-symbol";
    const small = new FakeNode("small");
    const strong = new FakeNode("strong");
    actionEl.append(symbol, small, strong);
    body.append(actionEl);

    let mdRenderCalls = 0;
    let plainTextCalls = 0;
    const win = {
      ...globalThis.window,
      SimjectureMarkdown: {
        render: (target, value) => {
          mdRenderCalls += 1;
          target.textContent = String(value);
        },
        plainText: (value) => {
          plainTextCalls += 1;
          return String(value);
        },
      },
    };
    const st = { ...monitorStateMod.state, snapshot: { engine: { status: "running" } } };
    Object.assign(monitorStateMod.testOverrides, {
      state: st,
      ui: { "current-action": actionEl },
      document: doc,
      window: win,
    });
    try {
      const snap = (waitSec, desc = "Solve $\\nabla^2 u = 0$") => ({
        current_action: {
          pending: false,
          durable_job_id: "job_1234567890abcdef",
          iteration: 3,
          wait_elapsed_seconds: waitSec,
          description: desc,
        },
      });
      monitorMainMod.renderCurrentAction(snap(10));
      assert.equal(mdRenderCalls, 1);
      assert.equal(plainTextCalls, 1);
      assert.equal(symbol.replaceCount, 1);
      assert.ok(small.textContent.includes("10s"));

      monitorMainMod.renderCurrentAction(snap(11));
      monitorMainMod.renderCurrentAction(snap(12));
      assert.equal(mdRenderCalls, 1, "markdown render skipped across wait_elapsed_seconds ticks");
      assert.equal(plainTextCalls, 1, "markdownPlainText skipped across wait_elapsed_seconds ticks");
      assert.equal(symbol.replaceCount, 1, "icon SVG not rebuilt across wait ticks");
      assert.ok(small.textContent.includes("12s"), "wait-time text patched in place");

      monitorMainMod.renderCurrentAction(snap(13, "Verify $L^2$ error"));
      assert.equal(mdRenderCalls, 2, "description change triggers markdown re-render");
      assert.equal(plainTextCalls, 2);
    } finally {
      for (const k of Object.keys(monitorStateMod.testOverrides)) delete monitorStateMod.testOverrides[k];
    }
  });

  it("strips elapsed_wall_seconds/stdout_bytes from executionSig and patches selected stats/console in place", () => {
    const { body, doc } = setupFakeDom();
    const list = new FakeNode("div");
    list.id = "execution-list";
    const consolePanel = new FakeNode("div");
    consolePanel.id = "execution-console";
    body.append(list, consolePanel);

    const makeProjection = (elapsed, stdoutBytes) => ({
      total: 1,
      active_id: "exec-1",
      status_counts: { running: 1 },
      items: [
        {
          id: "exec-1",
          label: "Grid run",
          status: "running",
          iteration: 1,
          elapsed_wall_seconds: elapsed,
          stdout_bytes: stdoutBytes,
          stderr_bytes: 0,
          workspace_bytes: 1024,
          console_available: false,
        },
      ],
    });
    const sig1 = monitorExecMod.computeExecutionSignature(makeProjection(10, 512));
    const sig2 = monitorExecMod.computeExecutionSignature(makeProjection(11, 2048));
    assert.equal(sig1, sig2, "executionSig ignores ticking elapsed_wall_seconds and stdout_bytes");

    const st = {
      ...monitorStateMod.state,
      selectedCampaign: "c1",
      selectedExecution: "exec-1",
      snapshot: { snapshot: {}, executions: makeProjection(10, 512) },
      executionConsoleCache: new Map(),
      executionConsoleErrors: new Map(),
      executionLoads: new Set(),
    };
    Object.assign(monitorStateMod.testOverrides, {
      state: st,
      ui: { "execution-list": list, "execution-console": consolePanel },
      document: doc,
      window: globalThis.window,
    });
    try {
      monitorExecMod.renderExecutions();
      assert.equal(list.replaceCount, 1);
      assert.equal(consolePanel.replaceCount, 1);
      const preNode = consolePanel.querySelector("pre.console-output");
      preNode.scrollTop = 140;

      st.snapshot = { snapshot: {}, executions: makeProjection(25, 4096) };
      monitorExecMod.patchExecutionLive();
      assert.equal(list.replaceCount, 1, "execution list not torn down on stat tick");
      assert.equal(consolePanel.replaceCount, 1, "console panel not torn down on stat tick");
      assert.equal(consolePanel.querySelector("pre.console-output"), preNode);
      assert.equal(preNode.scrollTop, 140, "console scrollTop preserved across ticks");
      assert.equal(consolePanel.querySelector('strong[data-stat="elapsed"]').textContent, "25s");
      assert.ok(consolePanel.querySelector('strong[data-stat="stdout"]').textContent.includes("4"));
    } finally {
      for (const k of Object.keys(monitorStateMod.testOverrides)) delete monitorStateMod.testOverrides[k];
    }
  });

  it("diffs #campaign-select options before clearing and slows/pauses monitorPoller on terminal or 401", async () => {
    const { body, doc } = setupFakeDom();
    const select = new FakeNode("select");
    select.id = "campaign-select";
    body.append(select);
    const st = {
      ...monitorStateMod.state,
      selectedCampaign: "c1",
      campaigns: [
        { id: "c1", display_name: "Study 1", execution_status: "running", hypothesis: "H1" },
        { id: "c2", display_name: "Study 2", execution_status: "terminal", hypothesis: "H2" },
      ],
      snapshot: null,
      bootstrapped: false,
      pollInFlight: false,
      snapshotRequest: 0,
      pollCount: 0,
    };
    let nextSnapshotPayload = { snapshot: { execution_status: "running", process_live: true } };
    let fail401 = false;
    Object.assign(monitorStateMod.testOverrides, {
      state: st,
      ui: { "campaign-select": select },
      document: doc,
      window: globalThis.window,
      location: { href: "http://localhost/monitor?campaign=c1", search: "?campaign=c1" },
      history: { pushState() {}, replaceState() {} },
      renderSnapshot: () => {},
      setSync: () => {},
      showToast: () => {},
      loadGraphPositions: () => {},
      api: async (path) => {
        if (fail401) {
          const err = new Error("Unauthorized");
          err.status = 401;
          throw err;
        }
        if (path === "/api/bootstrap") {
          return { allow_mutations: true, selected_campaign: "c1", campaigns: st.campaigns };
        }
        if (path.startsWith("/api/snapshot")) return nextSnapshotPayload;
        return { campaigns: st.campaigns };
      },
    });
    try {
      monitorMainMod.renderCampaignPicker();
      assert.equal(select.replaceCount, 1);
      const opt0 = select.options[0];
      monitorMainMod.renderCampaignPicker();
      assert.equal(select.replaceCount, 1, "identical campaign list skips clear(select)");
      assert.equal(select.options[0], opt0);

      // Status-only change patches option text in place without clearing.
      st.campaigns = [
        { id: "c1", display_name: "Study 1", execution_status: "terminal", hypothesis: "H1" },
        { id: "c2", display_name: "Study 2", execution_status: "terminal", hypothesis: "H2" },
      ];
      monitorMainMod.renderCampaignPicker();
      assert.equal(select.replaceCount, 1, "in-place status update avoids clear(select)");
      assert.equal(select.options[0], opt0);
      assert.ok(opt0.textContent.includes("terminal"));

      // Active campaign uses fast polling; terminal slows down; 401 pauses poller.
      await monitorMainMod.initialize();
      const activeInterval = monitorMainMod.getMonitorPollerIntervalMs();
      assert.equal(activeInterval, 1000);
      assert.equal(monitorMainMod.getMonitorPoller()?.isRunning, true);

      nextSnapshotPayload = { snapshot: { execution_status: "terminal", phase: "completed", process_live: false } };
      await monitorMainMod.refreshSnapshot(false);
      assert.ok(monitorMainMod.getMonitorPollerIntervalMs() > activeInterval, "terminal campaign slows poller");

      fail401 = true;
      await monitorMainMod.refreshSnapshot(false);
      assert.equal(monitorMainMod.getMonitorPoller()?.isRunning, false, "401 pauses monitorPoller");
    } finally {
      monitorMainMod.getMonitorPoller()?.dispose();
      for (const k of Object.keys(monitorStateMod.testOverrides)) delete monitorStateMod.testOverrides[k];
    }
  });
});

describe("Expensive CSS removal checks", () => {
  it("removes .topbar backdrop-filter blur and redundant swarm :has(.run-state.*) selectors", () => {
    const stylesCss = readFileSync(resolve(repoRoot, "src/conjecture_solver/web/static/styles.css"), "utf8");
    const topbarMatch = stylesCss.match(/\.topbar\s*\{[^}]*\}/);
    assert.ok(topbarMatch, ".topbar rule must exist");
    assert.equal(topbarMatch[0].includes("backdrop-filter"), false, ".topbar must not use backdrop-filter");
    assert.ok(topbarMatch[0].includes("96%"), ".topbar uses 96% opaque surface");

    const swarmCss = readFileSync(resolve(repoRoot, "src/conjecture_solver/web/static/workspace-swarm.css"), "utf8");
    assert.equal(swarmCss.includes(":has(.run-state."), false, "redundant :has(.run-state.*) removed");
    assert.ok(swarmCss.includes('.swarm-worker-card[data-status="succeeded"]::before'));
  });
});
