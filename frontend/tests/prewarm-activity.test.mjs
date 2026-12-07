import assert from "node:assert/strict";
import { mkdirSync, readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { afterEach, before, beforeEach, describe, it } from "node:test";
import { fileURLToPath, pathToFileURL } from "node:url";
import { buildSync } from "esbuild";

const here = dirname(fileURLToPath(import.meta.url));
const frontendRoot = resolve(here, "..");
const repoRoot = resolve(frontendRoot, "..");
const outDir = resolve(frontendRoot, "dist-test/prewarm-activity");
const enCatalog = JSON.parse(
  readFileSync(resolve(repoRoot, "src/conjecture_solver/web/static/language/en.json"), "utf8"),
);
const zhCatalog = JSON.parse(
  readFileSync(resolve(repoRoot, "src/conjecture_solver/web/static/language/zh-CN.json"), "utf8"),
);

let activeLanguage = "en";

function installI18n() {
  const catalogs = { en: enCatalog, "zh-CN": zhCatalog };
  const api = {
    setLanguage(lang) {
      activeLanguage = lang;
    },
    getLanguage() {
      return activeLanguage;
    },
    t(key, params = {}) {
      const template = catalogs[activeLanguage]?.[key] ?? catalogs.en[key] ?? key;
      return template.replace(/\{(\w+)\}/g, (match, name) =>
        Object.hasOwn(params, name) ? String(params[name] ?? "") : match,
      );
    },
    known(key, value) {
      return catalogs.en[key] === value ? api.t(key) : value;
    },
    live(render) {
      const read = () => String(render() ?? "");
      return { toString: read, toJSON: read };
    },
  };
  globalThis.SimjectureI18n = api;
  globalThis.window = {
    SimjectureI18n: api,
    StudyNavigation: { selected: (_p, req) => req ?? null },
  };
}

let stateMod;
let projectsMod;
let agentPickerMod;

before(async () => {
  installI18n();
  mkdirSync(outDir, { recursive: true });
  buildSync({
    entryPoints: [
      resolve(frontendRoot, "src/workspace/state.ts"),
      resolve(frontendRoot, "src/workspace/projects.ts"),
      resolve(frontendRoot, "src/workspace/agent-picker.ts"),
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
  [stateMod, projectsMod, agentPickerMod] = await Promise.all([
    load("workspace/state.mjs"),
    load("workspace/projects.mjs"),
    load("workspace/agent-picker.mjs"),
  ]);
});

function resetOverrides() {
  projectsMod.cancelScheduledPrewarm();
  for (const key of Object.keys(stateMod.testOverrides)) {
    delete stateMod.testOverrides[key];
  }
}

beforeEach(() => {
  activeLanguage = "en";
  resetOverrides();
});

afterEach(() => {
  resetOverrides();
});

describe("activityLabel localization", () => {
  it("localizes Connecting to / Warming up / static activity keys in EN and zh-CN", () => {
    const { activityLabel } = stateMod;

    activeLanguage = "en";
    assert.equal(activityLabel("Connecting to agy"), "Connecting to agy");
    assert.equal(activityLabel("connecting to codex"), "Connecting to codex");
    assert.equal(activityLabel("Warming up agy"), "Warming up agy");
    assert.equal(activityLabel("Connecting"), "Connecting");
    assert.equal(activityLabel("Waiting for agent"), "Waiting for agent");
    assert.equal(activityLabel("Using a tool"), "Using a tool");
    assert.equal(activityLabel("Using run_python"), "Using run_python");
    assert.equal(activityLabel("Thinking"), "Thinking");
    assert.equal(activityLabel("Custom status"), "Custom status");
    assert.equal(activityLabel(""), "");
    assert.equal(activityLabel(null), "");
    assert.equal(activityLabel(undefined), "");

    activeLanguage = "zh-CN";
    assert.equal(activityLabel("Connecting to agy"), "正在连接 agy");
    assert.equal(activityLabel("connecting to codex"), "正在连接 codex");
    assert.equal(activityLabel("Warming up agy"), "正在预热 agy");
    assert.equal(activityLabel("Connecting"), "正在连接");
    assert.equal(activityLabel("Waiting for agent"), "正在等待智能体");
    assert.equal(activityLabel("Using a tool"), "正在调用工具");
    assert.equal(activityLabel("Using run_python"), "正在调用 run_python");
    assert.equal(activityLabel("Thinking"), "正在思考");
    assert.equal(activityLabel("Custom status"), "Custom status");
  });
});

describe("schedulePrewarm", () => {
  it("skips missing project, side_chat, running, readonly, and hosted modes", (t) => {
    t.mock.timers.enable({ apis: ["setTimeout"] });
    const calls = [];
    const state = { readonly: false, project: null };
    stateMod.testOverrides.state = state;
    stateMod.testOverrides.hosted = false;
    stateMod.testOverrides.api = async (path, payload) => {
      calls.push([path, payload]);
      return { status: "started" };
    };

    projectsMod.schedulePrewarm(null);
    projectsMod.schedulePrewarm(undefined);
    projectsMod.schedulePrewarm({ id: "" });
    projectsMod.schedulePrewarm({ id: "side-1", side_chat: true });
    projectsMod.schedulePrewarm({ id: "run-1", running: true });

    state.readonly = true;
    projectsMod.schedulePrewarm({ id: "ro-1" });
    state.readonly = false;

    stateMod.testOverrides.hosted = true;
    projectsMod.schedulePrewarm({ id: "hosted-1" });
    stateMod.testOverrides.hosted = false;

    t.mock.timers.tick(500);
    assert.deepEqual(calls, []);
  });

  it("debounces rapid switches to fire only for the final project ID after 250ms", (t) => {
    t.mock.timers.enable({ apis: ["setTimeout"] });
    const calls = [];
    stateMod.testOverrides.state = { readonly: false, project: null };
    stateMod.testOverrides.hosted = false;
    stateMod.testOverrides.api = async (path, payload) => {
      calls.push([path, payload]);
      return { status: "started" };
    };

    projectsMod.schedulePrewarm({ id: "proj-1" });
    t.mock.timers.tick(100);
    projectsMod.schedulePrewarm({ id: "proj-2" });
    t.mock.timers.tick(150);
    projectsMod.schedulePrewarm({ id: "proj-3" });
    t.mock.timers.tick(249);
    assert.deepEqual(calls, []);

    t.mock.timers.tick(1);
    assert.deepEqual(calls, [["prewarm", { id: "proj-3" }]]);

    // Scheduling a skipped project cancels a pending eligible prewarm.
    calls.length = 0;
    projectsMod.schedulePrewarm({ id: "proj-4" });
    t.mock.timers.tick(100);
    projectsMod.schedulePrewarm({ id: "proj-side", side_chat: true });
    t.mock.timers.tick(500);
    assert.deepEqual(calls, []);
  });

  it("ignores prewarm network errors silently without toasts or unhandled rejections", async (t) => {
    t.mock.timers.enable({ apis: ["setTimeout"] });
    const toasts = [];
    const unhandled = [];
    const onUnhandled = (err) => unhandled.push(err);
    process.on("unhandledRejection", onUnhandled);
    try {
      stateMod.testOverrides.state = { readonly: false, project: null };
      stateMod.testOverrides.hosted = false;
      stateMod.testOverrides.toast = (msg, err) => toasts.push([msg, err]);
      stateMod.testOverrides.api = async () => {
        throw new Error("503 Service Unavailable");
      };

      projectsMod.schedulePrewarm({ id: "proj-err" });
      t.mock.timers.tick(250);
      await Promise.resolve();
      await Promise.resolve();

      assert.deepEqual(toasts, []);
      assert.deepEqual(unhandled, []);
    } finally {
      process.off("unhandledRejection", onUnhandled);
    }
  });
});

describe("openProject and saveConversationAgent prewarm hooks", () => {
  it("prewarms an opened conversation when still active and skips side_chat", async (t) => {
    t.mock.timers.enable({ apis: ["setTimeout"] });
    const calls = [];
    const state = {
      readonly: false,
      project: null,
      projectRequest: 0,
      projectFetchSeq: 0,
      mode: "chat",
      routing: false,
      routeStudy: null,
      studyRevisions: {},
      studyCache: {},
    };
    stateMod.testOverrides.state = state;
    stateMod.testOverrides.hosted = false;
    stateMod.testOverrides.$ = () => null;
    stateMod.testOverrides.api = async (path, payload) => {
      calls.push([path, payload]);
      if (path === "project?id=conv-1") {
        return { id: "conv-1", name: "Conv 1", messages: [], files: [], studies: [] };
      }
      if (path === "project?id=side-1") {
        return { id: "side-1", name: "Side 1", side_chat: true, messages: [], files: [], studies: [] };
      }
      return { status: "started" };
    };
    stateMod.testOverrides.hooks = {
      getAgentWrite: async () => undefined,
      resetReviewControls: () => {},
      renderProject: () => {},
      view: () => {},
      mode: () => {},
      syncInspectorMode: () => {},
      renderProjects: () => {},
      renderAgent: async () => true,
      renderStudies: async () => {},
    };

    const opened = await projectsMod.openProject("conv-1");
    assert.equal(opened, true);
    t.mock.timers.tick(250);
    assert.deepEqual(
      calls.filter(([p]) => p === "prewarm"),
      [["prewarm", { id: "conv-1" }]],
    );

    calls.length = 0;
    await projectsMod.openProject("side-1");
    t.mock.timers.tick(250);
    assert.deepEqual(
      calls.filter(([p]) => p === "prewarm"),
      [],
    );
  });

  it("prewarms current conversation after saving a new agent selection (and skips side_chat)", async (t) => {
    t.mock.timers.enable({ apis: ["setTimeout"] });
    const calls = [];
    const state = {
      readonly: false,
      project: { id: "conv-agent", name: "Conv", agent: { backend: "codex", model: "gpt-5" } },
      modelRequests: { home: 0, conversation: 1 },
      routeMemory: {},
      dismissedSwitches: new Set(),
      settings: {},
    };
    const controls = {
      "conversation-backend": { value: "agy", disabled: false },
      "conversation-model": { value: "gemini-2.5-pro", disabled: false },
      "conversation-effort": { value: "", disabled: false },
      "conversation-swarm": { value: "off", disabled: false },
      "custom-model": { value: "", disabled: false },
    };
    stateMod.testOverrides.state = state;
    stateMod.testOverrides.hosted = false;
    stateMod.testOverrides.$ = (id) => controls[id] ?? null;
    stateMod.testOverrides.api = async (path, payload) => {
      calls.push([path, payload]);
      if (path === "agent") return { backend: payload.backend, model: payload.model };
      return { status: "started" };
    };
    stateMod.testOverrides.hooks = { renderProject: () => {} };

    await agentPickerMod.saveConversationAgent("conversation");
    t.mock.timers.tick(250);
    assert.deepEqual(
      calls.filter(([p]) => p === "prewarm"),
      [["prewarm", { id: "conv-agent" }]],
    );

    // Side-chat conversations must never trigger prewarm on agent save.
    calls.length = 0;
    state.project = { id: "side-2", side_chat: true, agent: { backend: "codex", model: "gpt-5" } };
    await agentPickerMod.saveConversationAgent("conversation");
    t.mock.timers.tick(250);
    assert.deepEqual(
      calls.filter(([p]) => p === "prewarm"),
      [],
    );
  });
});
