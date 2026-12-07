import assert from "node:assert/strict";
import { mkdirSync, readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { afterEach, before, describe, it } from "node:test";
import { fileURLToPath, pathToFileURL } from "node:url";
import vm from "node:vm";
import { buildSync } from "esbuild";

const here = dirname(fileURLToPath(import.meta.url));
const frontendRoot = resolve(here, "..");
const repoRoot = resolve(frontendRoot, "..");
const outDir = resolve(frontendRoot, "dist-test/hosted-polling");
const publicAppPath = resolve(repoRoot, "src/conjecture_solver/public/static/app.js");

let bootMod;
let routerMod;
let stateMod;
let projectsMod;
let monitorMod;
let hostedSessionMod;
let apiMod;

class FakeElement {
  constructor(tag = "div") {
    this.tagName = tag.toUpperCase();
    this.id = "";
    this.children = [];
    this.attributes = new Map();
    this.dataset = {};
    this.hidden = false;
    this.disabled = false;
    this.textContent = "";
    this.value = "";
    this.scrollTop = 0;
    this.scrollHeight = 0;
    this.clientHeight = 0;
    this._listeners = new Map();
    this._classes = new Set();
    this.classList = {
      add: (...cls) => cls.forEach((c) => this._classes.add(c)),
      remove: (...cls) => cls.forEach((c) => this._classes.delete(c)),
      toggle: (c, force) => {
        if (force === undefined) {
          if (this._classes.has(c)) this._classes.delete(c);
          else this._classes.add(c);
        } else if (force) this._classes.add(c);
        else this._classes.delete(c);
      },
      contains: (c) => this._classes.has(c),
    };
  }
  get className() {
    return Array.from(this._classes).join(" ");
  }
  set className(val) {
    this._classes = new Set(String(val || "").split(/\s+/).filter(Boolean));
  }
  get firstChild() {
    return this.children[0] ?? null;
  }
  get lastChild() {
    return this.children.at(-1) ?? null;
  }
  setAttribute(name, value) {
    this.attributes.set(name, String(value));
  }
  getAttribute(name) {
    return this.attributes.has(name) ? this.attributes.get(name) : null;
  }
  hasAttribute(name) {
    return this.attributes.has(name);
  }
  removeAttribute(name) {
    this.attributes.delete(name);
  }
  toggleAttribute(name, force) {
    const present = this.attributes.has(name);
    const next = force === undefined ? !present : Boolean(force);
    if (next) this.attributes.set(name, "");
    else this.attributes.delete(name);
    return next;
  }
  append(...nodes) {
    this.children.push(...nodes);
  }
  replaceChildren(...nodes) {
    this.children = [...nodes];
  }
  insertBefore(node, ref) {
    const existing = this.children.indexOf(node);
    if (existing >= 0) this.children.splice(existing, 1);
    const idx = ref ? this.children.indexOf(ref) : -1;
    if (idx >= 0) this.children.splice(idx, 0, node);
    else this.children.push(node);
  }
  remove() {}
  querySelector() {
    return null;
  }
  querySelectorAll() {
    return [];
  }
  addEventListener(type, fn) {
    const list = this._listeners.get(type) ?? [];
    list.push(fn);
    this._listeners.set(type, list);
  }
  removeEventListener(type, fn) {
    const list = this._listeners.get(type) ?? [];
    this._listeners.set(
      type,
      list.filter((item) => item !== fn),
    );
  }
  dispatchEvent(ev) {
    const list = this._listeners.get(ev.type) ?? [];
    for (const fn of [...list]) fn(ev);
  }
  focus() {}
}

function makeI18n(ready = Promise.resolve()) {
  return {
    ready,
    t: (k) => k,
    live: (fn) => String(fn()),
    message: (k) => k,
    known: (_k, v) => String(v ?? ""),
    label: (_v, f = "") => String(f),
    content: (node, value) => {
      if (node) node.textContent = String(value ?? "");
      return node;
    },
    bindText: (node, fn) => {
      if (node) node.textContent = String(fn() ?? "");
      return node;
    },
    text: (node, k) => {
      if (node) node.textContent = k;
      return node;
    },
    attribute: (node, name, fn) => {
      node?.setAttribute?.(name, String(fn() ?? ""));
      return node;
    },
    getLanguage: () => "en",
  };
}

function makeFakeEnv({ hosted = true, ids = [], navViews = [] } = {}) {
  const byId = new Map();
  for (const id of ids) {
    const el = new FakeElement("div");
    el.id = id;
    byId.set(id, el);
  }
  const navButtons = navViews.map((viewName) => {
    const btn = new FakeElement("button");
    btn.dataset.view = viewName;
    return btn;
  });
  const docEl = new FakeElement("html");
  const docListeners = new Map();
  const winListeners = new Map();
  let knowledgePending = false;
  let hashValue = "";
  const pushStateCalls = [];

  const dispatch = (map, type, ev) => {
    for (const fn of [...(map.get(type) ?? [])]) fn(ev);
  };
  const add = (map, type, fn) => {
    const list = map.get(type) ?? [];
    list.push(fn);
    map.set(type, list);
  };
  const remove = (map, type, fn) => {
    map.set(
      type,
      (map.get(type) ?? []).filter((f) => f !== fn),
    );
  };

  const doc = {
    hidden: false,
    documentElement: docEl,
    body: new FakeElement("body"),
    createElement: (tag) => new FakeElement(tag),
    createTextNode: (text) => text,
    getElementById: (id) => byId.get(id) ?? null,
    querySelector: (sel) => {
      if (sel === 'meta[name="simjecture-hosted"]') return hosted ? {} : null;
      if (sel.includes(".knowledge-source-state.pending")) return knowledgePending ? {} : null;
      return null;
    },
    querySelectorAll: (sel) => {
      if (sel === "[data-view]") return navButtons;
      return [];
    },
    addEventListener: (t, fn) => add(docListeners, t, fn),
    removeEventListener: (t, fn) => remove(docListeners, t, fn),
    dispatch: (t, ev = {}) => dispatch(docListeners, t, ev),
    setKnowledgePending: (flag) => {
      knowledgePending = flag;
    },
  };
  const loc = {
    get hash() {
      return hashValue;
    },
    set hash(v) {
      hashValue = v.startsWith("#") ? v : `#${v}`;
    },
    search: "",
    pathname: "/workspace",
    href: "https://simjecture.com/workspace",
  };
  const hist = {
    pushState: (_s, _t, url) => {
      pushStateCalls.push(url);
      if (typeof url === "string" && url.startsWith("#")) hashValue = url;
    },
    replaceState: (_s, _t, url) => {
      if (typeof url === "string" && url.startsWith("#")) hashValue = url;
    },
  };
  const win = {
    SimjectureI18n: makeI18n(),
    StudyNavigation: { selected: (_p, req) => req ?? null },
    addEventListener: (t, fn) => add(winListeners, t, fn),
    removeEventListener: (t, fn) => remove(winListeners, t, fn),
    dispatch: (t, ev = {}) => dispatch(winListeners, t, ev),
  };
  return { byId, navButtons, docEl, doc, loc, hist, win, pushStateCalls };
}

before(async () => {
  mkdirSync(outDir, { recursive: true });
  buildSync({
    entryPoints: [
      resolve(frontendRoot, "src/workspace/boot.ts"),
      resolve(frontendRoot, "src/workspace/router.ts"),
      resolve(frontendRoot, "src/workspace/state.ts"),
      resolve(frontendRoot, "src/workspace/projects.ts"),
      resolve(frontendRoot, "src/widgets/monitor-panel.ts"),
      resolve(frontendRoot, "src/widgets/hosted-session.ts"),
      resolve(frontendRoot, "src/shared/api.ts"),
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
  [bootMod, routerMod, stateMod, projectsMod, monitorMod, hostedSessionMod, apiMod] =
    await Promise.all([
      load("workspace/boot.mjs"),
      load("workspace/router.mjs"),
      load("workspace/state.mjs"),
      load("workspace/projects.mjs"),
      load("widgets/monitor-panel.mjs"),
      load("widgets/hosted-session.mjs"),
      load("shared/api.mjs"),
    ]);
});

afterEach(() => {
  bootMod.getWorkspacePoller()?.dispose();
  routerMod.clearViewFetchInFlight();
  for (const key of Object.keys(stateMod.testOverrides)) {
    delete stateMod.testOverrides[key];
  }
  delete globalThis.__SIMJECTURE_TEST_POLL_MS__;
});

describe("Boot parallelization & adaptive hosted polling", () => {
  it("fires api('bootstrap') in parallel with SimjectureI18n.ready and skips eager tools in hosted mode", async () => {
    const env = makeFakeEnv({ hosted: true, ids: ["study-tools"] });
    let resolveI18n;
    const i18nReady = new Promise((r) => {
      resolveI18n = r;
    });
    const i18n = makeI18n(i18nReady);
    globalThis.SimjectureI18n = i18n;
    globalThis.document = env.doc;
    globalThis.window = { ...env.win, SimjectureI18n: i18n };
    globalThis.location = env.loc;
    globalThis.history = env.hist;
    globalThis.Option = class {
      constructor(text, value) {
        this.textContent = text;
        this.value = value;
      }
    };

    const st = {
      ...stateMod.state,
      token: "",
      settings: {},
      projects: [],
      project: null,
      view: "home",
      mode: "interactive",
      tools: [],
      machines: [],
      toolWatch: new Set(),
      studyCache: {},
      studyRevisions: {},
      hosting: null,
      routing: false,
      pollPausedAuth: false,
    };
    const apiCalls = [];
    let toolsRefreshed = 0;
    stateMod.testOverrides.state = st;
    stateMod.testOverrides.hosted = true;
    stateMod.testOverrides.$ = (id) => env.byId.get(id) ?? null;
    stateMod.testOverrides.api = async (path) => {
      apiCalls.push(path);
      return {
        control_token: "tok-1",
        allow_mutations: true,
        settings: {},
        projects: [],
        hosting: { wall_seconds: 600, permissions: { knowledge: true } },
      };
    };
    stateMod.testOverrides.hooks = {
      renderAccount: () => {},
      renderHosting: () => {},
      renderSettings: () => {},
      renderProjects: () => {},
      renderAgent: async () => true,
      followRoute: async () => {},
      showStudyExplainer: () => {},
      syncSelectedStudy: () => {},
      syncInspectorMode: () => {},
      refreshTools: async () => {
        toolsRefreshed += 1;
      },
      renderStudies: async () => {},
    };

    const bootPromise = bootMod.boot();
    // Bootstrap must start BEFORE SimjectureI18n.ready resolves!
    assert.deepEqual(apiCalls, ["bootstrap"]);
    resolveI18n();
    await bootPromise;

    assert.equal(env.byId.get("study-tools").disabled, true);
    assert.equal(env.byId.get("study-tools").children[0].value, "hosted-tools");

    // mode("autonomous") in hosted mode must not eagerly fetch tools.
    routerMod.mode("autonomous", { force: true });
    assert.equal(toolsRefreshed, 0);
  });

  it("skips hosted background polling on tools/benchmarks, slows idle projects to 20s, and polls knowledge only while pending", async () => {
    const env = makeFakeEnv({ hosted: true });
    globalThis.SimjectureI18n = makeI18n();
    globalThis.document = env.doc;
    globalThis.window = env.win;
    globalThis.location = env.loc;
    globalThis.history = env.hist;

    const st = {
      ...stateMod.state,
      token: "csrf-1",
      view: "tools",
      mode: "interactive",
      project: null,
      projects: [],
      tools: [],
      machines: [],
      toolWatch: new Set(),
      studyLiveActive: false,
      pollPausedAuth: false,
      lastProjectFetchAt: 0,
    };
    let toolCalls = 0;
    let benchCalls = 0;
    let knowledgeCalls = 0;
    let projectCalls = 0;
    globalThis.WorkspaceKnowledge = {
      refresh: async () => {
        knowledgeCalls += 1;
      },
      renderComposer: () => {},
    };
    stateMod.testOverrides.state = st;
    stateMod.testOverrides.hosted = true;
    stateMod.testOverrides.toast = () => {};
    stateMod.testOverrides.api = async (path) => {
      if (path.startsWith("project?")) {
        projectCalls += 1;
        return { id: "p1", name: "P1", running: Boolean(st.project?.running), messages: [], files: [], studies: [] };
      }
      return {};
    };
    stateMod.testOverrides.hooks = {
      getAgentWrite: async () => undefined,
      renderProject: () => {},
      renderStudies: async () => {},
      refreshTools: async () => {
        toolCalls += 1;
      },
      refreshBenchmarks: async () => {
        benchCalls += 1;
      },
    };

    const poller = bootMod.initPoller();
    assert.equal(bootMod.shouldRunWorkspacePollTick(st, true), false);
    for (let i = 0; i < 6; i += 1) await poller.triggerNow();
    assert.equal(toolCalls, 0);

    st.view = "benchmarks";
    assert.equal(bootMod.shouldRunWorkspacePollTick(st, true), false);
    await poller.triggerNow();
    assert.equal(benchCalls, 0);

    st.view = "knowledge";
    env.doc.setKnowledgePending(false);
    assert.equal(bootMod.shouldRunWorkspacePollTick(st, true), false);
    await poller.triggerNow();
    assert.equal(knowledgeCalls, 0);
    env.doc.setKnowledgePending(true);
    assert.equal(bootMod.shouldRunWorkspacePollTick(st, true), true);
    await poller.triggerNow();
    assert.equal(knowledgeCalls, 1);

    // Idle project slows to 20s; active running project keeps 2s (0 cadence skip).
    st.view = "project";
    st.project = { id: "p1", name: "P1", running: false, messages: [], files: [], studies: [] };
    st.lastProjectFetchAt = Date.now();
    assert.equal(bootMod.projectPollCadenceMs(st, null), 20000);
    await poller.triggerNow();
    assert.equal(projectCalls, 0, "idle project must skip tick within 20s window");

    st.lastProjectFetchAt = Date.now() - 25000;
    await poller.triggerNow();
    assert.equal(projectCalls, 1, "idle project polls after 20s elapsed");

    st.project.running = true;
    assert.equal(bootMod.projectPollCadenceMs(st, null), 0);
    await poller.triggerNow();
    assert.equal(projectCalls, 2, "running project polls immediately on tick");

    // 401 inside poller pauses workspacePoller instead of looping forever.
    stateMod.testOverrides.api = async () => {
      throw new apiMod.ApiError("Session expired", 401, null);
    };
    await poller.triggerNow();
    assert.equal(st.pollPausedAuth, true);
    assert.equal(poller.isRunning, false);
    assert.equal(bootMod.shouldRunWorkspacePollTick(st, true), false);
  });
});

describe("Tab-switch dedup, renderStudies dedup, openProject loading & send()", () => {
  it("deduplicates tools and benchmarks fetches on tab click and prevents hashchange re-entry", async () => {
    const env = makeFakeEnv({ hosted: true, navViews: ["tools", "benchmarks", "home"] });
    globalThis.SimjectureI18n = makeI18n();
    globalThis.document = env.doc;
    globalThis.window = env.win;
    globalThis.location = env.loc;
    globalThis.history = env.hist;

    const st = {
      ...stateMod.state,
      token: "t1",
      view: "home",
      mode: "interactive",
      project: null,
      tools: [],
      routing: false,
      projectRequest: 0,
    };
    let toolsCalls = 0;
    let benchCalls = 0;
    let resolveTools;
    let resolveBench;
    stateMod.testOverrides.state = st;
    stateMod.testOverrides.hosted = true;
    stateMod.testOverrides.$ = () => null;
    stateMod.testOverrides.hooks = {
      view: routerMod.view,
      followRoute: routerMod.followRoute,
      syncInspectorMode: () => {},
      refreshTools: () => {
        toolsCalls += 1;
        return new Promise((r) => {
          resolveTools = r;
        });
      },
      refreshBenchmarks: () => {
        benchCalls += 1;
        return new Promise((r) => {
          resolveBench = r;
        });
      },
    };

    const navAbort = new AbortController();
    bootMod.initNavigation({ signal: navAbort.signal });
    const [toolsBtn, benchBtn] = env.navButtons;

    toolsBtn.onclick();
    assert.deepEqual(env.pushStateCalls, ["#tools"]);
    // Simulate a duplicate hashchange / re-entry while fetch is still in flight.
    routerMod.view("tools");
    assert.equal(toolsCalls, 1, "tools fetch must deduplicate while in-flight");
    resolveTools();
    await Promise.resolve();

    benchBtn.onclick();
    assert.deepEqual(env.pushStateCalls, ["#tools", "#benchmarks"]);
    routerMod.view("benchmarks");
    assert.equal(benchCalls, 1, "benchmarks fetch must deduplicate while in-flight");
    resolveBench();
    await Promise.resolve();
    navAbort.abort();
  });

  it("deduplicates renderStudies across openProject + followRoute, switches view immediately, and skips reloadProjects in send()", async () => {
    const env = makeFakeEnv({ hosted: true, ids: ["view-project", "project-title", "messages", "chat-input"] });
    globalThis.SimjectureI18n = makeI18n();
    globalThis.document = env.doc;
    globalThis.window = env.win;
    globalThis.location = env.loc;
    globalThis.history = env.hist;
    env.loc.hash = "#project=p2&view=autonomous&study=c2";

    const st = {
      ...stateMod.state,
      token: "t1",
      view: "home",
      mode: "autonomous",
      project: null,
      projects: [{ id: "p2", name: "Existing Project", running: false }],
      projectRequest: 0,
      projectFetchSeq: 0,
      routing: false,
      routeStudy: null,
      studyCache: {},
      studyRevisions: {},
    };
    let renderStudiesCount = 0;
    let reloadCount = 0;
    let resolveProject;
    const viewsSeen = [];
    stateMod.testOverrides.state = st;
    stateMod.testOverrides.hosted = true;
    stateMod.testOverrides.$ = (id) => env.byId.get(id) ?? null;
    stateMod.testOverrides.api = async (path) => {
      if (path === "project?id=p2") {
        return new Promise((r) => {
          resolveProject = r;
        });
      }
      return { ok: true };
    };
    stateMod.testOverrides.hooks = {
      openProject: projectsMod.openProject,
      renderProject: () => {},
      renderProjects: () => {},
      renderAgent: async () => true,
      getAgentWrite: async () => undefined,
      resetReviewControls: () => {},
      saveConversationAgent: async () => undefined,
      syncSelectedStudy: () => {},
      syncInspectorMode: () => {},
      showStudyExplainer: () => {},
      projectHash: routerMod.projectHash,
      mode: routerMod.mode,
      view: (name) => {
        viewsSeen.push(name);
        routerMod.view(name);
      },
      renderStudies: async () => {
        renderStudiesCount += 1;
      },
      reloadProjects: async () => {
        reloadCount += 1;
      },
    };

    const routePromise = routerMod.followRoute();
    await Promise.resolve();
    // View switches immediately to "project" with loading state BEFORE GET project resolves!
    assert.equal(st.view, "project");
    assert.equal(env.byId.get("view-project").dataset.loading, "true");
    assert.equal(env.byId.get("project-title").textContent, "Existing Project");

    resolveProject({
      id: "p2",
      name: "Existing Project",
      running: true,
      messages: [],
      files: [],
      studies: [{ campaign: "c2" }],
    });
    await routePromise;
    assert.equal(env.byId.get("view-project").dataset.loading, undefined);
    assert.equal(renderStudiesCount, 1, "followRoute + openProject must call renderStudies once");

    // send() must skip reloadProjects when project already exists in state.projects.
    env.byId.get("chat-input").value = "Run check";
    stateMod.testOverrides.api = async (path) => {
      if (path === "project?id=p2") {
        return { id: "p2", name: "Existing Project", running: true, messages: [], files: [], studies: [] };
      }
      return { ok: true };
    };
    await projectsMod.send();
    assert.equal(reloadCount, 0);
    assert.equal(st.projects[0].running, true);
  });
});

describe("monitor-panel visibility, cache & AbortSignal gating", () => {
  it("skips GET simulation when collapsed, study mode, or inactive tab, caches terminal runs, and propagates AbortSignal", async () => {
    const env = makeFakeEnv({
      hosted: true,
      ids: [
        "research-inspector",
        "inspector-tabs",
        "simulation-count",
        "command-count",
        "simulation-list",
        "simulation-detail",
        "command-list",
        "command-detail",
      ],
    });
    globalThis.SimjectureI18n = makeI18n();
    globalThis.document = env.doc;
    globalThis.window = env.win;

    const inspector = env.byId.get("research-inspector");
    const tabs = env.byId.get("inspector-tabs");
    inspector.dataset.inspectorMode = "interactive";
    tabs.active = "files";

    let proj = {
      id: "proj-1",
      simulations: [
        { id: "sim-done", name: "Finished", kind: "simulation", status: "succeeded", live: false },
      ],
    };
    const calls = [];
    const monitor = monitorMod.createWorkspaceMonitorFactory().create({
      project: () => proj,
      link: (pid, q) => `#project=${pid}&${new URLSearchParams(q)}`,
      notify: () => {},
      readonly: () => false,
      api: async (path, _payload, opts) => {
        calls.push({ path, signal: opts?.signal });
        return { ...proj.simulations[0], output: "ok", files: [] };
      },
    });

    // Active tab is "files" -> 0 fetches.
    monitor.render(proj);
    await Promise.resolve();
    assert.equal(calls.length, 0);

    // Switch to "simulations" tab, but right inspector is collapsed -> 0 fetches.
    tabs.active = "simulations";
    env.docEl.toggleAttribute("data-right-collapsed", true);
    await monitor.update();
    assert.equal(calls.length, 0);

    // Open inspector, but study mode -> 0 fetches.
    env.docEl.toggleAttribute("data-right-collapsed", false);
    inspector.dataset.inspectorMode = "study";
    await monitor.update();
    assert.equal(calls.length, 0);

    // Interactive mode + open + matching tab -> fetches ONCE, then serves from detailCache!
    inspector.dataset.inspectorMode = "interactive";
    await monitor.update();
    assert.equal(calls.length, 1);
    await monitor.update();
    assert.equal(calls.length, 1, "cached non-live simulation must not refetch");

    // Live simulation refetches and honors AbortSignal.
    proj = {
      id: "proj-1",
      simulations: [
        { id: "sim-done", name: "Finished", kind: "simulation", status: "running", live: true },
      ],
    };
    const ac = new AbortController();
    ac.abort();
    await monitor.update({ signal: ac.signal });
    assert.equal(calls.length, 1, "pre-aborted signal must skip fetch");

    const liveAc = new AbortController();
    await monitor.update({ signal: liveAc.signal });
    assert.equal(calls.length, 2);
    monitor.destroy();
  });
});

describe("hosted-session pageshow guard, CSRF reuse, 401 stop & visibility cooldown", () => {
  it("ignores non-persisted pageshow, reuses CSRF, refreshes on 403, enforces 10s visibility cooldown, and stops on 401", async () => {
    const env = makeFakeEnv({ hosted: true });
    globalThis.document = env.doc;
    globalThis.window = env.win;

    let clock = 100_000;
    const seen = [];
    let nextHbStatus = 200;
    let csrfSeq = 0;
    const fakeFetch = async (url, init = {}) => {
      seen.push([url, init.method || "GET", init.headers?.["X-CSRF-Token"] ?? null]);
      if (url === "/api/me") {
        csrfSeq += 1;
        return new Response(JSON.stringify({ csrf_token: `csrf-${csrfSeq}`, jobs: [] }), { status: 200 });
      }
      const status = nextHbStatus;
      nextHbStatus = 200;
      return new Response(JSON.stringify({ temporary: true }), { status });
    };

    const handle = hostedSessionMod.initHostedSession({
      fetchImpl: fakeFetch,
      now: () => clock,
      intervalMs: 60_000,
      bootDelayMs: 60_000,
      visibilityCooldownMs: 10_000,
    });
    try {
      // Initial load pageshow (persisted: false) must NOT fire /api/me or heartbeat!
      env.win.dispatch("pageshow", { persisted: false });
      await Promise.resolve();
      assert.equal(seen.length, 0);

      // First heartbeat fetches /api/me once + POST heartbeat.
      await handle.heartbeat();
      assert.deepEqual(seen, [
        ["/api/me", "GET", null],
        ["/api/session/heartbeat", "POST", "csrf-1"],
      ]);

      // Second heartbeat reuses cached csrf-1 WITHOUT hitting /api/me!
      seen.length = 0;
      clock += 20_000;
      await handle.heartbeat();
      assert.deepEqual(seen, [["/api/session/heartbeat", "POST", "csrf-1"]]);

      // visibilitychange within 10s cooldown is skipped; after 10s it fires.
      seen.length = 0;
      clock += 4_000;
      await handle.heartbeat({ fromVisibility: true });
      assert.equal(seen.length, 0);
      clock += 7_000;
      await handle.heartbeat({ fromVisibility: true });
      assert.equal(seen.length, 1);

      // 403 triggers single /api/me refresh + retry with csrf-2.
      seen.length = 0;
      nextHbStatus = 403;
      await handle.heartbeat();
      assert.deepEqual(seen, [
        ["/api/session/heartbeat", "POST", "csrf-1"],
        ["/api/me", "GET", null],
        ["/api/session/heartbeat", "POST", "csrf-2"],
      ]);

      // 401 stops polling permanently.
      seen.length = 0;
      nextHbStatus = 401;
      await handle.heartbeat();
      assert.equal(handle.isStopped(), true);
      await handle.heartbeat();
      assert.equal(seen.length, 1, "no further calls after 401 stop");
    } finally {
      handle.dispose();
    }
  });
});

describe("workspace/state.ts single-flight CSRF refresh & 401 poller pause", () => {
  it("coalesces concurrent 403 CSRF refreshes into one /api/me call and pauses poller on 401", async () => {
    const st = { ...stateMod.state, token: "stale", hosting: null, pollPausedAuth: false };
    let pauseCalls = 0;
    stateMod.testOverrides.state = st;
    stateMod.testOverrides.hosted = true;
    stateMod.testOverrides.hooks = {
      pausePoller: () => {
        pauseCalls += 1;
      },
      resumePoller: () => {},
    };

    let meCalls = 0;
    let resolveMe;
    const fakeFetch = async (url, init = {}) => {
      if (url === "/api/me") {
        meCalls += 1;
        return new Promise((resolve) => {
          resolveMe = () =>
            resolve(new Response(JSON.stringify({ csrf_token: "fresh-tok" }), { status: 200 }));
        });
      }
      if (init.headers?.["X-CSRF-Token"] === "stale") {
        return new Response(JSON.stringify({ detail: "CSRF invalid" }), { status: 403 });
      }
      if (url.includes("unauthorized-endpoint")) {
        return new Response(JSON.stringify({ detail: "Session expired" }), { status: 401 });
      }
      return new Response(JSON.stringify({ ok: true }), { status: 200 });
    };

    const p1 = stateMod.api("message", { project: "p1", message: "a" }, { fetchImpl: fakeFetch });
    const p2 = stateMod.api("message", { project: "p1", message: "b" }, { fetchImpl: fakeFetch });
    await new Promise((r) => setTimeout(r, 10));
    assert.equal(meCalls, 1, "concurrent 403s must share one single-flight /api/me refresh");
    resolveMe();
    const [r1, r2] = await Promise.all([p1, p2]);
    assert.deepEqual(r1, { ok: true });
    assert.deepEqual(r2, { ok: true });
    assert.equal(st.token, "fresh-tok");

    await assert.rejects(
      stateMod.api("unauthorized-endpoint", undefined, { fetchImpl: fakeFetch }),
      (err) => err.status === 401,
    );
    assert.equal(st.pollPausedAuth, true);
    assert.equal(pauseCalls, 1);
  });
});

describe("public/static/app.js parallel bootstrap/me, parallel job/events, backoff & history dedup", () => {
  it("loads bootstrap+me and job+events in parallel, skips /api/me on steady ticks, and backs off / stops on 401", async () => {
    const ids = [
      "notice", "hypothesis", "allowance", "invitation-field", "invitation",
      "availability", "research", "reproduce", "cancel", "timeline", "outputs",
      "summary", "empty", "active", "state", "run-title", "run-detail",
      "elapsed", "requests", "tokens", "history",
    ];
    const env = makeFakeEnv({ hosted: true, ids });
    const timers = [];
    const cleared = new Set();
    let nextTimerId = 1;
    const seen = [];
    let jobStatus = "running";
    let failJobStatus = 0;
    let bootResolved = false;
    let jobResolved = false;
    let meStartedBeforeBootDone = false;
    let eventsStartedBeforeJobDone = false;

    const fakeFetch = async (url) => {
      seen.push(url);
      if (url === "/api/bootstrap") {
        await new Promise((r) => setTimeout(r, 10));
        bootResolved = true;
        return new Response(JSON.stringify({
          default_hypothesis: "test hypothesis", wall_seconds: 600,
          experiments_per_job: 4, invitation_required: false, research_ready: true, daily_jobs: 3,
        }), { status: 200 });
      }
      if (url === "/api/me") {
        if (!bootResolved) meStartedBeforeBootDone = true;
        return new Response(JSON.stringify({
          csrf_token: "pub-csrf",
          jobs: [{ id: "job-1", mode: "research", status: jobStatus, created: 1000 }],
        }), { status: 200 });
      }
      if (url === "/api/session/heartbeat") {
        return new Response(JSON.stringify({ temporary: false }), { status: 200 });
      }
      if (url === "/api/jobs/job-1") {
        if (failJobStatus) {
          const stCode = failJobStatus;
          failJobStatus = 0;
          return new Response(JSON.stringify({ detail: "err" }), { status: stCode });
        }
        jobResolved = false;
        await new Promise((r) => setTimeout(r, 10));
        jobResolved = true;
        return new Response(JSON.stringify({
          id: "job-1", mode: "research", status: jobStatus, started: 1000, usage: {},
        }), { status: 200 });
      }
      if (url.startsWith("/api/jobs/job-1/events")) {
        if (!jobResolved) eventsStartedBeforeJobDone = true;
        return new Response(JSON.stringify({ events: [] }), { status: 200 });
      }
      return new Response(JSON.stringify({ artifacts: [] }), { status: 200 });
    };

    const sandbox = {
      document: { ...env.doc, createDocumentFragment: () => new FakeElement("frag") },
      window: env.win,
      navigator: {},
      console,
      Blob,
      AbortController,
      Promise,
      Date,
      Math,
      Number,
      String,
      Array,
      Set,
      JSON,
      Error,
      Uint8Array,
      encodeURIComponent,
      fetch: fakeFetch,
      setInterval: () => 9999,
      clearInterval: () => {},
      setTimeout: (fn, delay) => {
        const id = nextTimerId++;
        timers.push({ id, fn, delay });
        return id;
      },
      clearTimeout: (id) => cleared.add(id),
    };
    vm.runInNewContext(readFileSync(publicAppPath, "utf8"), sandbox, { filename: publicAppPath });
    await new Promise((r) => setTimeout(r, 60));

    assert.equal(meStartedBeforeBootDone, true, "/api/me must start in parallel with /api/bootstrap");
    assert.equal(eventsStartedBeforeJobDone, true, "events fetch must run in parallel with job fetch");
    assert.equal(timers.length, 1, "chained setTimeout scheduled after initial refresh");
    assert.equal(timers[0].delay, 2500);

    // Steady-state poll tick with same status must NOT call /api/me.
    seen.length = 0;
    await timers[0].fn();
    assert.equal(seen.includes("/api/me"), false, "no /api/me on unchanged poll tick");
    assert.equal(timers.at(-1).delay, 2500);

    // Transient 500 error triggers backoff (5000ms).
    failJobStatus = 500;
    await timers.at(-1).fn();
    assert.equal(timers.at(-1).delay, 5000, "transient error must double backoff delay");

    // Status change triggers one /api/me refresh.
    seen.length = 0;
    jobStatus = "queued";
    await timers.at(-1).fn();
    assert.equal(seen.includes("/api/me"), true, "status change refreshes history once");

    // 401 stops polling (no new timer scheduled).
    const beforeStopTimers = timers.length;
    failJobStatus = 401;
    await timers.at(-1).fn();
    assert.equal(timers.length, beforeStopTimers, "401 must stop chained setTimeout polling");
  });
});
