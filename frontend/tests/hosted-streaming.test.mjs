import assert from "node:assert/strict";
import { mkdirSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { afterEach, before, describe, it } from "node:test";
import { fileURLToPath, pathToFileURL } from "node:url";
import { buildSync } from "esbuild";

const here = dirname(fileURLToPath(import.meta.url));
const frontendRoot = resolve(here, "..");
const outDir = resolve(frontendRoot, "dist-test/hosted-streaming");

let bootMod;
let routerMod;
let stateMod;
let projectsMod;

class FakeElement {
  constructor(tag = "div") {
    this.tagName = tag.toUpperCase();
    this.id = "";
    this.parentNode = null;
    this.children = [];
    this.attributes = new Map();
    this.dataset = {};
    this.hidden = false;
    this.disabled = false;
    this.open = false;
    this.textContent = "";
    this.value = "";
    this.scrollTop = 0;
    this.scrollHeight = 100;
    this.clientHeight = 100;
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
  get nextSibling() {
    if (!this.parentNode) return null;
    const idx = this.parentNode.children.indexOf(this);
    return idx >= 0 ? (this.parentNode.children[idx + 1] ?? null) : null;
  }
  setAttribute(name, value) {
    this.attributes.set(name, String(value));
  }
  getAttribute(name) {
    return this.attributes.has(name) ? this.attributes.get(name) : null;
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
    for (const node of nodes) {
      if (node && typeof node === "object") {
        if (node.parentNode) node.remove();
        node.parentNode = this;
      }
      this.children.push(node);
    }
  }
  replaceChildren(...nodes) {
    for (const old of this.children) {
      if (old && typeof old === "object") old.parentNode = null;
    }
    this.children = [];
    this.append(...nodes);
  }
  insertBefore(node, ref) {
    if (node && typeof node === "object") {
      if (node.parentNode) node.remove();
      node.parentNode = this;
    }
    const idx = ref ? this.children.indexOf(ref) : -1;
    if (idx >= 0) this.children.splice(idx, 0, node);
    else this.children.push(node);
  }
  remove() {
    if (!this.parentNode) return;
    const idx = this.parentNode.children.indexOf(this);
    if (idx >= 0) this.parentNode.children.splice(idx, 1);
    this.parentNode = null;
  }
  _matches(sel) {
    if (sel === "details[open]") return this.tagName === "DETAILS" && Boolean(this.open);
    if (sel === "[data-idle-since]") return this.dataset.idleSince !== undefined;
    if (sel.startsWith(".")) return this.classList.contains(sel.slice(1));
    return this.tagName === sel.toUpperCase();
  }
  querySelectorAll(sel) {
    const hits = [];
    const walk = (node) => {
      for (const child of node.children || []) {
        if (!child || typeof child !== "object") continue;
        if (child._matches(sel)) hits.push(child);
        walk(child);
      }
    };
    walk(this);
    return hits;
  }
  querySelector(sel) {
    return this.querySelectorAll(sel)[0] ?? null;
  }
  focus() {}
}

class FakeEventSource {
  static instances = [];
  constructor(url) {
    this.url = url;
    this.readyState = 0;
    this.closed = false;
    this.closeCount = 0;
    this._listeners = new Map();
    FakeEventSource.instances.push(this);
  }
  addEventListener(type, fn) {
    const list = this._listeners.get(type) ?? [];
    list.push(fn);
    this._listeners.set(type, list);
  }
  removeEventListener(type, fn) {
    this._listeners.set(
      type,
      (this._listeners.get(type) ?? []).filter((item) => item !== fn),
    );
  }
  emit(type, data) {
    if (type === "open") this.readyState = 1;
    const event =
      data === undefined
        ? { type }
        : { type, data: typeof data === "string" ? data : JSON.stringify(data) };
    for (const fn of [...(this._listeners.get(type) ?? [])]) fn(event);
  }
  close() {
    this.readyState = 2;
    this.closed = true;
    this.closeCount += 1;
  }
}

function makeI18n() {
  return {
    ready: Promise.resolve(),
    t: (k, params) => (params ? `${k}:${JSON.stringify(params)}` : k),
    live: (fn) => String(fn()),
    message: (k, params) => (params ? `${k}:${JSON.stringify(params)}` : k),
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
function makeFakeEnv({ hosted = true, ids = ["view-project", "project-title", "messages", "chat-input"], search = "" } = {}) {
  const byId = new Map();
  for (const id of ids) {
    const node = new FakeElement(id === "chat-input" ? "textarea" : "div");
    node.id = id;
    byId.set(id, node);
  }
  const docListeners = new Map();
  let hashValue = "";
  const doc = {
    hidden: false,
    visibilityState: "visible",
    documentElement: new FakeElement("html"),
    body: new FakeElement("body"),
    createElement: (tag) => new FakeElement(tag),
    createTextNode: (text) => text,
    getElementById: (id) => byId.get(id) ?? null,
    querySelector: (sel) => (sel === 'meta[name="simjecture-hosted"]' && hosted ? {} : null),
    querySelectorAll: () => [],
    addEventListener: (type, fn) => {
      const list = docListeners.get(type) ?? [];
      list.push(fn);
      docListeners.set(type, list);
    },
    removeEventListener: (type, fn) => {
      docListeners.set(
        type,
        (docListeners.get(type) ?? []).filter((f) => f !== fn),
      );
    },
    dispatch: (type, ev = { type }) => {
      for (const fn of [...(docListeners.get(type) ?? [])]) fn(ev);
    },
  };
  const i18n = makeI18n();
  const win = {
    SimjectureI18n: i18n,
    StudyNavigation: { selected: (_p, req) => req ?? null },
    WorkspaceRich: {
      render: (node, text) => {
        node.textContent = text;
      },
    },
    addEventListener: () => {},
    removeEventListener: () => {},
  };
  const loc = {
    get hash() {
      return hashValue;
    },
    set hash(v) {
      hashValue = v.startsWith("#") ? v : `#${v}`;
    },
    search,
    pathname: "/workspace",
    origin: "https://simjecture.com",
    href: `https://simjecture.com/workspace${search}`,
  };
  const hist = {
    pushState: (_s, _t, url) => {
      if (typeof url === "string" && url.startsWith("#")) hashValue = url;
    },
    replaceState: (_s, _t, url) => {
      if (typeof url === "string" && url.startsWith("#")) hashValue = url;
    },
  };
  return { byId, doc, win, loc, hist, i18n };
}

before(async () => {
  mkdirSync(outDir, { recursive: true });
  buildSync({
    entryPoints: [
      resolve(frontendRoot, "src/workspace/boot.ts"),
      resolve(frontendRoot, "src/workspace/router.ts"),
      resolve(frontendRoot, "src/workspace/state.ts"),
      resolve(frontendRoot, "src/workspace/projects.ts"),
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
  [bootMod, routerMod, stateMod, projectsMod] = await Promise.all([
    load("workspace/boot.mjs"),
    load("workspace/router.mjs"),
    load("workspace/state.mjs"),
    load("workspace/projects.mjs"),
  ]);
});

afterEach(() => {
  projectsMod.resetHostedProjectStream();
  bootMod.getWorkspacePoller()?.dispose();
  routerMod.clearViewFetchInFlight();
  FakeEventSource.instances = [];
  delete globalThis.EventSource;
  for (const key of Object.keys(stateMod.testOverrides)) {
    delete stateMod.testOverrides[key];
  }
  delete globalThis.__SIMJECTURE_TEST_POLL_MS__;
});
function setupHarness({ hosted = true, project = null, view = "project", search = "", api } = {}) {
  const env = makeFakeEnv({ hosted, search });
  globalThis.SimjectureI18n = env.i18n;
  globalThis.document = env.doc;
  globalThis.window = env.win;
  globalThis.location = env.loc;
  globalThis.history = env.hist;
  globalThis.EventSource = FakeEventSource;

  const st = {
    ...stateMod.state,
    token: "csrf-1",
    view,
    mode: "interactive",
    project,
    projects: project ? [{ id: project.id, name: project.name, running: Boolean(project.running) }] : [],
    tools: [],
    machines: [],
    toolWatch: new Set(),
    studyCache: {},
    studyRevisions: {},
    messageRevision: "",
    lastProjectFetchAt: 0,
    hostedStreamConnected: false,
    sendingProjectId: null,
    pollPausedAuth: false,
    projectRequest: 0,
    projectFetchSeq: 0,
  };
  stateMod.testOverrides.state = st;
  stateMod.testOverrides.hosted = hosted;
  stateMod.testOverrides.$ = (id) => env.byId.get(id) ?? null;
  stateMod.testOverrides.toast = () => {};
  if (api) stateMod.testOverrides.api = api;
  stateMod.testOverrides.hooks = {
    renderProject: projectsMod.renderProject,
    renderProjects: () => {},
    reloadProjects: async () => {},
    openProject: projectsMod.openProject,
    refreshProject: projectsMod.refreshProject,
    renderMachineSelection: () => {},
    syncSelectedStudy: () => {},
    syncInspectorMode: () => {},
    getMonitor: () => null,
    getAgentWrite: async () => undefined,
    saveConversationAgent: async () => undefined,
    renderAgent: async () => true,
    resetReviewControls: () => {},
    projectHash: routerMod.projectHash,
    projectLink: routerMod.projectLink,
    view: routerMod.view,
    mode: routerMod.mode,
    renderStudies: async () => {},
    refreshTools: async () => {},
  };
  return { env, st };
}

describe("Hosted live SSE streaming consumer", () => {
  it("opens EventSource only when hosted, visible, in project view, and running, and deduplicates by project.id", () => {
    const runningProject = {
      id: "proj 1",
      name: "Live Project",
      running: true,
      messages: [],
      files: [],
      studies: [],
    };
    const { env, st } = setupHarness({ hosted: false, project: runningProject, search: "?workspace=team-a" });
    projectsMod.syncHostedProjectStream(runningProject);
    assert.equal(FakeEventSource.instances.length, 0, "must not open in local mode");

    stateMod.testOverrides.hosted = true;
    st.view = "home";
    projectsMod.syncHostedProjectStream(runningProject);
    assert.equal(FakeEventSource.instances.length, 0, "must not open outside project view");

    st.view = "project";
    env.doc.visibilityState = "hidden";
    projectsMod.syncHostedProjectStream(runningProject);
    assert.equal(FakeEventSource.instances.length, 0, "must not open while tab is hidden");

    env.doc.visibilityState = "visible";
    runningProject.running = false;
    projectsMod.syncHostedProjectStream(runningProject);
    assert.equal(FakeEventSource.instances.length, 0, "must not open when project is idle");

    runningProject.running = true;
    projectsMod.syncHostedProjectStream(runningProject);
    assert.equal(FakeEventSource.instances.length, 1);
    assert.equal(
      FakeEventSource.instances[0].url,
      "/api/workspace/project/stream?id=proj+1&workspace=team-a",
    );

    // Calling syncHostedProjectStream or renderProject repeatedly deduplicates by project.id.
    projectsMod.syncHostedProjectStream(runningProject);
    projectsMod.renderProject();
    assert.equal(FakeEventSource.instances.length, 1, "must deduplicate open EventSource per project");

    // Without ?workspace= query param, URL matches /api/workspace/project/stream?id=<encoded>.
    projectsMod.closeHostedProjectStream({ resetCooldown: true });
    env.loc.search = "";
    projectsMod.syncHostedProjectStream(runningProject);
    assert.equal(
      FakeEventSource.instances[1].url,
      "/api/workspace/project/stream?id=proj%201",
    );
  });
  it("patches .live-answer and .agent-progress in place on update without recreating <article>, and falls back cleanly if missing", () => {
    const project = {
      id: "p-live",
      name: "Streaming Chat",
      running: true,
      messages: [
        { role: "user", turn: "t1", content: "Solve the wave equation" },
        {
          role: "assistant",
          turn: "t1",
          content: "",
          preview: "",
          running: true,
          started_at: 1000,
          last_activity_at: 1000,
        },
      ],
      files: [],
      studies: [],
    };
    const { env, st } = setupHarness({ hosted: true, project });
    projectsMod.renderProject(true);
    assert.equal(FakeEventSource.instances.length, 1);
    const es = FakeEventSource.instances[0];
    es.emit("open");
    assert.equal(st.hostedStreamConnected, true);

    const messagesEl = env.byId.get("messages");
    assert.equal(messagesEl.children.length, 2);
    const articleBefore = messagesEl.children[1];
    assert.equal(articleBefore.dataset.messageKey, "assistant-t1");

    // Token delta #1: adds .live-answer, updates .agent-progress label, inserts detail, tool trace, and recent actions.
    es.emit("update", {
      project_id: "p-live",
      running: true,
      job_id: "job-1",
      revision: "rev-1",
      preview: "Computing dispersion",
      activity: {
        label: "Running solver",
        detail: "grid=64",
        recent_actions: [{ label: "Loaded config", status: "done", detail: "config.json" }],
      },
      events: [{ type: "tool", name: "run_sim", arguments: { n: 64 } }],
    });
    assert.equal(messagesEl.children[1], articleBefore, "must NOT recreate assistant <article>");
    assert.equal(articleBefore.querySelector(".live-answer")?.textContent, "Computing dispersion");
    assert.equal(articleBefore.querySelector(".agent-progress")?.querySelector("span")?.textContent, "Running solver");
    assert.equal(articleBefore.querySelector(".agent-current-action")?.textContent, "grid=64");
    assert.ok(articleBefore.querySelector(".turn-activity"), "tool trace should render in place");
    assert.equal(articleBefore.querySelector(".agent-activity-history")?.querySelector("strong")?.textContent, "Loaded config");

    // Token delta #2: appends preview text and clears detail while keeping exact same <article>.
    es.emit("update", {
      project_id: "p-live",
      running: true,
      job_id: "job-1",
      revision: "rev-2",
      preview: "Computing dispersion relation omega(k).",
      activity: { label: "Drafting reply", detail: "" },
      events: [{ type: "tool", name: "run_sim", arguments: { n: 64 } }],
    });
    assert.equal(messagesEl.children[1], articleBefore, "must preserve assistant <article> identity");
    assert.equal(
      articleBefore.querySelector(".live-answer")?.textContent,
      "Computing dispersion relation omega(k).",
    );
    assert.equal(articleBefore.querySelector(".agent-progress")?.querySelector("span")?.textContent, "Drafting reply");
    assert.equal(articleBefore.querySelector(".agent-current-action"), null);

    // Fallback: if no running assistant bubble exists in #messages yet, renderMessages builds it cleanly.
    project.messages = [{ role: "user", turn: "t2", content: "Second turn" }];
    messagesEl.replaceChildren();
    es.emit("update", {
      project_id: "p-live",
      running: true,
      job_id: "job-2",
      preview: "Bootstrapped live bubble",
      activity: { label: "Thinking", detail: null },
      events: [],
    });
    assert.equal(messagesEl.children.length, 2);
    assert.equal(messagesEl.children[1].querySelector(".live-answer")?.textContent, "Bootstrapped live bubble");
  });

  it("closes EventSource on done and immediately refreshes GET /api/workspace/project", async () => {
    const apiCalls = [];
    const project = {
      id: "p-done",
      name: "Finishing Chat",
      running: true,
      messages: [
        { role: "user", turn: "t1", content: "Hello" },
        { role: "assistant", turn: "t1", content: "", preview: "Draft...", running: true, started_at: 100 },
      ],
      files: [],
      studies: [],
    };
    const { env, st } = setupHarness({
      hosted: true,
      project,
      api: async (path) => {
        apiCalls.push(path);
        return {
          id: "p-done",
          name: "Finishing Chat",
          running: false,
          messages: [
            { role: "user", turn: "t1", content: "Hello" },
            { role: "assistant", turn: "t1", content: "Final committed answer.", running: false },
          ],
          files: [{ name: "out.csv", bytes: 42 }],
          studies: [],
        };
      },
    });
    projectsMod.renderProject(true);
    const es = FakeEventSource.instances[0];
    es.emit("open");
    assert.equal(st.hostedStreamConnected, true);

    es.emit("done", { project_id: "p-done", running: false, job_id: "job-9" });
    assert.equal(es.closed, true, "done must close EventSource immediately");
    assert.equal(st.hostedStreamConnected, false);
    await new Promise((r) => setTimeout(r, 0));

    assert.deepEqual(apiCalls, ["project?id=p-done"]);
    assert.equal(st.project.running, false);
    assert.equal(st.projects[0].running, false);
    const messagesEl = env.byId.get("messages");
    assert.equal(messagesEl.querySelector(".live-answer"), null);
    assert.equal(messagesEl.querySelector(".agent-progress"), null);
    assert.equal(messagesEl.children[1].querySelector(".message-content")?.textContent, "Final committed answer.");
    assert.equal(FakeEventSource.instances.length, 1, "must not reopen EventSource after running becomes false");
  });
  it("closes EventSource on project switch, view switch, tab hide, and running=false", async () => {
    const p1 = { id: "p1", name: "P1", running: true, messages: [], files: [], studies: [] };
    const p2 = { id: "p2", name: "P2", running: false, messages: [], files: [], studies: [] };
    let resolveP2;
    const { env, st } = setupHarness({
      hosted: true,
      project: p1,
      api: async (path) => {
        if (path === "project?id=p2") {
          return new Promise((r) => {
            resolveP2 = r;
          });
        }
        return p1;
      },
    });
    st.projects = [
      { id: "p1", name: "P1", running: true },
      { id: "p2", name: "P2", running: false },
    ];

    projectsMod.renderProject(true);
    const es1 = FakeEventSource.instances[0];
    es1.emit("open");
    assert.equal(es1.closed, false);

    // Tab hide closes EventSource; becoming visible reopens it.
    env.doc.visibilityState = "hidden";
    env.doc.dispatch("visibilitychange");
    assert.equal(es1.closed, true, "tab hide must close EventSource");
    assert.equal(st.hostedStreamConnected, false);

    env.doc.visibilityState = "visible";
    env.doc.dispatch("visibilitychange");
    assert.equal(FakeEventSource.instances.length, 2, "tab visible must reopen running stream");
    const es2 = FakeEventSource.instances[1];
    es2.emit("open");

    // View switch away from project closes EventSource; switching back reopens it.
    routerMod.view("tools");
    assert.equal(es2.closed, true, "view switch away from project must close EventSource");
    routerMod.view("project");
    assert.equal(FakeEventSource.instances.length, 3, "returning to running project must reopen stream");
    const es3 = FakeEventSource.instances[2];
    es3.emit("open");

    // Switching projects via openProject closes p1's stream immediately BEFORE p2 loads.
    const openPromise = projectsMod.openProject("p2");
    assert.equal(es3.closed, true, "openProject to another project must close previous EventSource");
    await Promise.resolve();
    resolveP2(p2);
    await openPromise;
    assert.equal(FakeEventSource.instances.length, 3, "idle p2 must not open a new EventSource");

    // Switching to running=false closes an active stream.
    st.project = { ...p1, running: true };
    projectsMod.renderProject(true);
    const es4 = FakeEventSource.instances[3];
    assert.equal(es4.closed, false);
    st.project = { ...p1, running: false };
    projectsMod.renderProject(true);
    assert.equal(es4.closed, true, "running=false must close EventSource");
  });

  it("skips duplicate 2s project polls while connected and falls back to 2s polling with cooldown on error", async () => {
    let projectPolls = 0;
    const project = { id: "p-poll", name: "Poll Test", running: true, messages: [], files: [], studies: [] };
    const { st } = setupHarness({
      hosted: true,
      project,
      api: async (path) => {
        if (path.startsWith("project?")) {
          projectPolls += 1;
          return { ...project, running: true };
        }
        return {};
      },
    });
    const poller = bootMod.initPoller();
    projectsMod.renderProject(true);
    const es = FakeEventSource.instances[0];
    es.emit("open");
    assert.equal(st.hostedStreamConnected, true);
    assert.equal(bootMod.projectPollCadenceMs(st, null, true), bootMod.STREAMING_PROJECT_HEARTBEAT_MS);

    // Within 12s heartbeat window, 2s poller ticks skip GET /api/workspace/project.
    st.lastProjectFetchAt = Date.now();
    await poller.triggerNow();
    await poller.triggerNow();
    assert.equal(projectPolls, 0, "must skip redundant 2s polls while SSE is connected");

    // Once heartbeat window elapses, one safety-net poll fires.
    st.lastProjectFetchAt = Date.now() - bootMod.STREAMING_PROJECT_HEARTBEAT_MS - 1000;
    await poller.triggerNow();
    assert.equal(projectPolls, 1, "safety-net heartbeat poll must run after cooldown");

    // Error closes EventSource, suppresses reconnect storm during cooldown, and falls back to 2s polls.
    es.emit("error");
    assert.equal(es.closed, true, "error must close EventSource cleanly");
    assert.equal(st.hostedStreamConnected, false);
    assert.equal(bootMod.projectPollCadenceMs(st, null, true), 0, "must resume immediate 2s polling on SSE error");

    projectsMod.syncHostedProjectStream(project);
    assert.equal(FakeEventSource.instances.length, 1, "cooldown must prevent immediate reconnect storm");
    await poller.triggerNow();
    assert.equal(projectPolls, 2, "fallback 2s poller must fetch project immediately after SSE error");
    assert.equal(FakeEventSource.instances.length, 1, "poller tick during cooldown must not reconnect-storm");
  });
});
describe("Instant optimistic send()", () => {
  it("renders user message and running assistant placeholder immediately before POST /api/workspace/message settles", async () => {
    let resolvePost;
    let projectFetchCount = 0;
    const initialProject = {
      id: "p-opt",
      name: "Optimistic Chat",
      running: false,
      messages: [{ role: "user", turn: "t0", content: "Prior prompt" }],
      files: [],
      studies: [],
    };
    const { env, st } = setupHarness({
      hosted: true,
      project: initialProject,
      api: async (path, payload) => {
        if (path === "message") {
          assert.equal(payload.message, "Compute eigenvalues");
          return new Promise((r) => {
            resolvePost = r;
          });
        }
        if (path === "project?id=p-opt") {
          projectFetchCount += 1;
          return {
            id: "p-opt",
            name: "Optimistic Chat",
            running: true,
            messages: [
              { role: "user", turn: "t0", content: "Prior prompt" },
              { role: "user", turn: "t1", content: "Compute eigenvalues" },
              { role: "assistant", turn: "t1", content: "", preview: "", running: true, started_at: 200 },
            ],
            files: [],
            studies: [],
          };
        }
        return {};
      },
    });
    const poller = bootMod.initPoller();
    projectsMod.renderProject(true);
    const messagesEl = env.byId.get("messages");
    const chatInput = env.byId.get("chat-input");
    assert.equal(messagesEl.children.length, 1);

    chatInput.value = "Compute eigenvalues";
    const sendPromise = projectsMod.send();

    // Synchronously BEFORE POST message resolves: user + running assistant bubbles appear and input clears!
    assert.equal(chatInput.value, "");
    assert.equal(messagesEl.children.length, 3, "optimistic user + assistant bubbles must appear immediately");
    assert.equal(messagesEl.children[1].querySelector(".message-content")?.textContent, "Compute eigenvalues");
    assert.ok(messagesEl.children[2].querySelector(".agent-progress"), "running assistant placeholder must appear");
    assert.equal(FakeEventSource.instances.length, 0, "must not open SSE before POST message completes");

    // Poller tick during in-flight POST must not fetch stale state or clobber optimistic bubbles.
    await poller.triggerNow();
    assert.equal(projectFetchCount, 0);
    assert.equal(messagesEl.children.length, 3);

    // Once POST message settles, GET project reconciles server turn and opens EventSource.
    resolvePost({ ok: true });
    await sendPromise;
    assert.equal(projectFetchCount, 1);
    assert.equal(messagesEl.children.length, 3);
    assert.equal(messagesEl.children[2].dataset.messageKey, "assistant-t1");
    assert.equal(FakeEventSource.instances.length, 1, "must open hosted SSE stream once running turn starts");
  });

  it("rolls back optimistic messages and restores draft cleanly if POST /api/workspace/message fails", async () => {
    const project = {
      id: "p-err",
      name: "Rollback Chat",
      running: false,
      messages: [{ role: "user", turn: "t0", content: "Existing message" }],
      files: [],
      studies: [],
    };
    const { env, st } = setupHarness({
      hosted: true,
      project,
      api: async (path) => {
        if (path === "message") throw new Error("Quota limit reached");
        return project;
      },
    });
    projectsMod.renderProject(true);
    const messagesEl = env.byId.get("messages");
    const chatInput = env.byId.get("chat-input");
    chatInput.value = "Will fail";

    await assert.rejects(() => projectsMod.send(), /Quota limit reached/);

    assert.equal(st.project.running, false, "running flag must revert to previous value");
    assert.equal(st.project.messages.length, 1, "optimistic messages must be removed from state");
    assert.equal(messagesEl.children.length, 1, "optimistic bubbles must be removed from DOM");
    assert.equal(messagesEl.children[0].querySelector(".message-content")?.textContent, "Existing message");
    assert.equal(chatInput.value, "Will fail", "unsent draft must be restored on failure");
    assert.equal(st.sendingProjectId, null);
    assert.equal(FakeEventSource.instances.length, 0);
  });
});
