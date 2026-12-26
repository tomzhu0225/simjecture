import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { before, beforeEach, describe, it } from "node:test";
import { fileURLToPath } from "node:url";
import vm from "node:vm";

const here = dirname(fileURLToPath(import.meta.url));
const repoRoot = resolve(here, "../..");
const workspaceBundlePath = resolve(repoRoot, "src/conjecture_solver/web/static/workspace.js");
const enMessagesPath = resolve(repoRoot, "src/conjecture_solver/web/static/language/en.json");
const messages = JSON.parse(readFileSync(enMessagesPath, "utf8"));

const UUID_V4_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i;

class StubElement {
  constructor(tag) {
    this.tagName = tag;
    this.children = [];
    this.attributes = {};
    this.dataset = {};
    this.classList = { toggle() {} };
    this.listeners = {};
    this.value = "";
    this.checked = false;
    this.hidden = false;
    this.disabled = false;
    this.open = false;
  }
  append(...nodes) {
    this.children.push(...nodes);
  }
  appendChild(node) {
    this.children.push(node);
    return node;
  }
  cloneNode() {
    const copy = new StubElement(this.tagName);
    copy.attributes = { ...this.attributes };
    copy.children = this.children.map((c) => (typeof c?.cloneNode === "function" ? c.cloneNode(true) : c));
    return copy;
  }
  replaceChildren(...nodes) {
    this.children = nodes;
  }
  setAttribute(name, value) {
    this.attributes[name] = String(value);
  }
  getAttribute(name) {
    return this.attributes[name] ?? null;
  }
  addEventListener(name, cb) {
    this.listeners[name] = cb;
  }
  showModal() {
    this.open = true;
  }
  close() {
    this.open = false;
    this.listeners.close?.({});
  }
  remove() {
    this.removed = true;
  }
  focus() {}
}

function makeI18n() {
  const api = {
    t(key, params = {}) {
      const template = messages[key] ?? key;
      return template.replace(/\{(\w+)\}/g, (m, name) =>
        Object.hasOwn(params, name) ? String(params[name] ?? "") : m,
      );
    },
    live(render) {
      const read = () => String(render() ?? "");
      return { __uiMessage: true, toString: read, toJSON: read };
    },
    message(key, params = {}) {
      return api.live(() => api.t(key, params));
    },
    content(node, value) {
      node.textContent = String(value ?? "");
      return node;
    },
    attribute(node, name, render) {
      const val = render();
      if (val != null) node.setAttribute?.(name, String(val));
      return node;
    },
  };
  return api;
}

let testBridge;

before(() => {
  globalThis.__SIMJECTURE_TEST_NO_BOOT__ = true;
  globalThis.SimjectureI18n = makeI18n();
  globalThis.document = {
    createElement: (tag) => new StubElement(tag),
    createElementNS: (_ns, tag) => new StubElement(tag),
    createTextNode: (text) => text,
    body: new StubElement("body"),
    querySelector: () => null,
    querySelectorAll: () => [],
    getElementById: () => null,
  };
  globalThis.window = {
    SimjectureI18n: globalThis.SimjectureI18n,
    StudyNavigation: { selected: (_p, req) => req ?? null },
  };
  globalThis.location = { hash: "", search: "", pathname: "/workspace" };
  vm.runInThisContext(readFileSync(workspaceBundlePath, "utf8"), {
    filename: workspaceBundlePath,
  });
  testBridge = globalThis.__simjectureTest;
});

beforeEach(() => {
  testBridge.reset();
  globalThis.document.body.children = [];
  globalThis.location = { hash: "", search: "", pathname: "/workspace" };
});

describe("P0-01 uploadProjectFiles", () => {
  it("snapshots projectId and files up front and prevents cross-project clobber", async () => {
    const state = {
      readonly: false,
      project: { id: "proj-a", name: "Project A" },
      projectFetchSeq: 0,
    };
    const uploads = [];
    const toasts = [];
    let rendered = 0;
    const input = {
      value: "C:\\fakepath\\data.csv",
      files: [{ name: "data.csv", size: 12 }],
    };

    testBridge.configure({
      state,
      toast: (msg, isErr) => toasts.push([String(msg), Boolean(isErr)]),
      api: async (path, payload) => {
        uploads.push([path, payload]);
        if (path === "upload") {
          // User navigates to another project while upload is in flight.
          state.project = { id: "proj-b", name: "Project B" };
          return { ok: true };
        }
        return { id: "proj-a", name: "Project A updated" };
      },
      hooks: {
        renderProject: () => {
          rendered += 1;
        },
      },
    });

    const readerFactory = () => {
      const reader = { result: "data:text/csv;base64,YSxiCg==" };
      reader.readAsDataURL = () => {
        queueMicrotask(() => reader.onload?.());
      };
      return reader;
    };

    await testBridge.uploadProjectFiles(input, readerFactory);
    assert.equal(input.value, "");
    assert.deepEqual(uploads[0], [
      "upload",
      { project: "proj-a", name: "data.csv", data: "YSxiCg==" },
    ]);
    assert.equal(uploads[1][0], "project?id=proj-a");
    assert.equal(state.project.id, "proj-b", "must not overwrite newly selected project");
    assert.equal(rendered, 0, "must not repaint departed project");
    assert.equal(toasts.length, 1);
    assert.equal(toasts[0][1], false);
  });

  it("bails cleanly in readonly mode, empty files, and handles FileReader/refresh errors", async () => {
    const calls = [];
    const toasts = [];
    const state = { readonly: true, project: { id: "proj-a" }, projectFetchSeq: 0 };
    testBridge.configure({
      state,
      toast: (msg, isErr) => toasts.push([String(msg), Boolean(isErr)]),
      api: async (path, payload) => {
        calls.push([path, payload]);
        if (path.startsWith("project?")) throw new Error("Refresh failed");
        return { ok: true };
      },
    });

    const roInput = { value: "a.txt", files: [{ name: "a.txt", size: 4 }] };
    await testBridge.uploadProjectFiles(roInput);
    assert.equal(roInput.value, "");
    assert.equal(calls.length, 0);

    state.readonly = false;
    const failReadInput = { value: "bad.bin", files: [{ name: "bad.bin", size: 4 }] };
    await testBridge.uploadProjectFiles(failReadInput, () => ({
      readAsDataURL() {
        queueMicrotask(() => this.onerror?.({ type: "error" }));
      },
    }));
    assert.equal(calls.length, 0);
    assert.equal(toasts.length, 1);
    assert.equal(toasts[0][1], true);
    assert.ok(toasts[0][0].includes("bad.bin"), "FileReader error must produce readable message");

    // Post-upload refresh error is caught and toasted cleanly (no unhandled rejection).
    const okInput = { value: "good.txt", files: [{ name: "good.txt", size: 4 }] };
    await testBridge.uploadProjectFiles(okInput, () => ({
      result: "data:text/plain;base64,b2s=",
      readAsDataURL() {
        queueMicrotask(() => this.onload?.());
      },
    }));
    assert.equal(calls.length, 2);
    assert.equal(toasts.at(-1)[1], true);
    assert.match(toasts.at(-1)[0], /Refresh failed/);
  });
});

describe("P0-02 LAN HTTP UUID fallback", () => {
  it("generates RFC 4122 UUIDv4 request keys in launchStudy and openResearchAction without crypto.randomUUID", async () => {
    const origCrypto = Object.getOwnPropertyDescriptor(globalThis, "crypto");
    try {
      Object.defineProperty(globalThis, "crypto", {
        configurable: true,
        value: {
          getRandomValues(arr) {
            for (let i = 0; i < arr.length; i += 1) arr[i] = (i * 29 + 7) & 0xff;
            return arr;
          },
        },
      });

      const calls = [];
      const state = {
        readonly: false,
        project: { id: "owner", brief: {}, studies: [{ campaign: "c1" }] },
        projectRequest: 0,
        projectFetchSeq: 0,
        briefDirty: false,
        launchKey: null,
        researchAction: null,
      };
      globalThis.location = { hash: "#project=owner&view=autonomous", search: "" };

      testBridge.configure({
        state,
        hosted: false,
        $: () => ({ value: "fixture", checked: false }),
        el: (tag, text, cls) => {
          const node = new StubElement(tag);
          if (text !== undefined) globalThis.SimjectureI18n.content(node, text);
          node.className = cls || "";
          return node;
        },
        bytes: (n) => `${n} B`,
        toast: () => {},
        api: async (path, payload) => {
          calls.push([path, payload]);
          if (path === "launch") return { campaign: "c2" };
          if (path.startsWith("project?")) return { id: "owner", studies: [{ campaign: "c2" }] };
          return { ok: true };
        },
        hooks: {
          saveConversationAgent: async () => undefined,
          saveBrief: async () => {},
          mode: () => {},
          renderProject: () => {},
          renderStudies: async () => {},
        },
      });

      await testBridge.launchStudy();
      assert.equal(calls[0][0], "launch");
      assert.match(calls[0][1].request_key, UUID_V4_RE);

      await testBridge.openResearchAction("c1", "steer");
      const dialog = state.researchAction.dialog;
      const form = dialog.children[0];
      const textarea = form.children
        .flatMap((n) => [n, ...(n.children || [])])
        .find((n) => n.tagName === "textarea");
      textarea.value = "Focus on boundary stability";
      await form.onsubmit({ preventDefault() {}, submitter: { value: "direct" } });
      const steerCall = calls.find(([path]) => path === "steer-study");
      assert.ok(steerCall, "steer-study must be posted");
      assert.match(steerCall[1].request_key, UUID_V4_RE);
    } finally {
      if (origCrypto) Object.defineProperty(globalThis, "crypto", origCrypto);
    }
  });
});

describe("api() proxy HTML errors and ?workspace= propagation", () => {
  it("throws structured ApiError on non-JSON reverse proxy 502 HTML responses", async () => {
    const state = { token: "tok-1", hosting: null };
    testBridge.configure({ state, hosted: false });
    const fakeFetch = async () => ({
      ok: false,
      status: 502,
      text: async () => "<html><body>502 Bad Gateway</body></html>",
    });

    await assert.rejects(
      testBridge.api("bootstrap", undefined, { fetchImpl: fakeFetch }),
      (err) => {
        assert.equal(err.name, "ApiError");
        assert.equal(err.status, 502);
        assert.ok(String(err.message).includes("502"));
        return true;
      },
    );
  });

  it("propagates ?workspace= on hosted 401 bootstrap session retry", async () => {
    globalThis.location = { hash: "", search: "?workspace=lab", pathname: "/workspace" };
    const state = { token: "expired", hosting: null };
    testBridge.configure({ state, hosted: true });

    const seen = [];
    const fakeFetch = async (url, init = {}) => {
      seen.push([url, init.method || "GET", init.headers?.["X-Simjecture-Token"]]);
      if (url === "/api/session") {
        return {
          ok: true,
          status: 200,
          text: async () => JSON.stringify({ csrf_token: "fresh-csrf" }),
        };
      }
      if (seen.length === 1) {
        return {
          ok: false,
          status: 401,
          text: async () => JSON.stringify({ error: "Session expired" }),
        };
      }
      return {
        ok: true,
        status: 200,
        text: async () => JSON.stringify({ projects: [], allow_mutations: true }),
      };
    };

    const result = await testBridge.api("bootstrap", undefined, { fetchImpl: fakeFetch });
    assert.deepEqual(result.projects, []);
    assert.equal(state.token, "fresh-csrf");
    await testBridge.api("projects", { name: "Test" }, { fetchImpl: fakeFetch });
    assert.deepEqual(seen, [
      ["/api/workspace/bootstrap?workspace=lab", "GET", undefined],
      ["/api/session", "POST", undefined],
      ["/api/workspace/bootstrap?workspace=lab", "GET", undefined],
      ["/api/workspace/projects?workspace=lab", "POST", "fresh-csrf"],
    ]);
  });
});

describe("figureRevision scoping and setupGuideText", () => {
  it("scopes figureRevision only to messages referencing images or simulations", () => {
    const check = testBridge.messageReferencesFigures;
    assert.equal(check({ content: "Check convergence for $O(h^2)$." }), false);
    assert.equal(check({ content: "See `solver.py` and `results.json`." }), false);
    assert.equal(check({ content: "Plot:\n![residual](plot.png)" }), true);
    assert.equal(check({ content: "Saved figure to mesh.svg" }), true);
    assert.equal(check({ content: "Open [run](simulation:sim_1)" }), true);
    assert.equal(check({ content: "/api/workspace/preview?id=p1&path=fig.webp" }), true);
    assert.equal(check({ content: "No inline image", links: [{ kind: "simulation" }] }), true);
  });

  it("resolves catalog and custom tool.skill via static toolSetupGuides", () => {
    const customText = testBridge.setupGuideText({
      id: "custom-elmer-runtime",
      name: "Custom Elmer",
      skill: "elmer",
    });
    assert.match(customText, /elmer skill \(SKILL\.md\)/);
    const catalogText = testBridge.setupGuideText({ id: "elmer", name: "Elmer" });
    assert.match(catalogText, /references\/installation\.md/);
    const cstText = testBridge.setupGuideText({ id: "cst", name: "CST Studio" });
    assert.match(cstText, /cst skill \(SKILL\.md\)/);
    const swText = testBridge.setupGuideText({ id: "solidworks", name: "SOLIDWORKS" });
    assert.match(swText, /windows-applications skill \(SKILL\.md\)/);
    const zemaxText = testBridge.setupGuideText({ id: "zemax", name: "Zemax OpticStudio" });
    assert.match(zemaxText, /zemax-opticstudio skill \(SKILL\.md, references\/zos-api-windows\.md/);
  });
});

describe("initial-screen file attachments and standalone conversation creation", () => {
  function makeReaderFactory(b64 = "ZGF0YQ==") {
    return () => {
      const reader = { result: `data:application/octet-stream;base64,${b64}` };
      reader.readAsDataURL = () => {
        queueMicrotask(() => reader.onload?.());
      };
      return reader;
    };
  }

  it("stages files on home composer, uploads before open/send, and supports files-only start", async () => {
    const dom = new Map();
    for (const id of ["quick-start", "first-request", "home-attachments", "chat-input", "send-message"]) {
      const el = new StubElement(id === "first-request" || id === "chat-input" ? "textarea" : "div");
      el.classList = {
        set: new Set(),
        toggle(name, force) {
          if (force) this.set.add(name);
          else this.set.delete(name);
        },
      };
      dom.set(id, el);
    }
    let chatFocused = 0;
    dom.get("chat-input").focus = () => {
      chatFocused += 1;
    };

    const calls = [];
    const toasts = [];
    let pending;
    const state = { readonly: false, project: null, projectRequest: 0, projectFetchSeq: 0 };
    testBridge.configure({
      state,
      hosted: false,
      $: (id) => dom.get(id) ?? null,
      el: (tag, text, cls) => {
        const node = new StubElement(tag);
        if (text !== undefined) globalThis.SimjectureI18n.content(node, text);
        node.className = cls || "";
        return node;
      },
      bytes: (n) => `${n} B`,
      toast: (msg, err) => toasts.push([String(msg), Boolean(err)]),
      action: (_btn, fn) => {
        pending = fn();
      },
      api: async (path, payload) => {
        calls.push([path, payload]);
        if (path === "projects") return { id: `proj-${calls.length}` };
        return { ok: true };
      },
      hooks: {
        saveConversationAgent: async () => ({ backend: "builtin", model: "step-5" }),
        reloadProjects: async () => {
          calls.push(["reloadProjects", null]);
        },
        mode: () => {},
        openProject: async (id) => {
          calls.push(["openProject", id]);
          return true;
        },
        send: async () => {
          calls.push(["send", dom.get("chat-input").value]);
        },
      },
    });

    // Reject oversized files and keep both measurements under unique names.
    const added = testBridge.stageHomeFiles([
      { name: "huge.bin", size: 65 * 1024 ** 2 },
      new File(["first"], "shot.csv"),
      new File(["second"], "shot.csv"),
    ]);
    assert.equal(added.length, 2);
    const files = testBridge.getHomePendingFiles();
    assert.deepEqual(files.map((f) => f.name), ["shot.csv", "shot-2.csv"]);
    assert.deepEqual(await Promise.all(files.map((f) => f.text())), ["first", "second"]);
    assert.equal(dom.get("first-request").required, false);
    assert.equal(dom.get("home-attachments").hidden, false);
    assert.equal(dom.get("home-attachments").children.length, 2);
    assert.equal(toasts[0][1], true);

    // Text + file start: creates project -> uploads file -> reloads -> opens -> sends.
    dom.get("first-request").value = "Analyze shot.csv";
    testBridge.submitQuickStart({ preventDefault() {}, submitter: {} }, makeReaderFactory("Y3N2"));
    await pending;
    assert.deepEqual(
      calls.map(([k]) => k),
      ["projects", "upload", "upload", "reloadProjects", "openProject", "send"],
    );
    assert.equal(calls[1][1].name, "shot.csv");
    assert.equal(calls[1][1].data, "Y3N2");
    assert.equal(calls[1][1].project, calls[4][1]);
    assert.equal(calls[2][1].name, "shot-2.csv");
    assert.equal(testBridge.getHomePendingFiles().length, 0);
    assert.equal(dom.get("first-request").required, true);

    // Files-only start (empty text): creates project named after file, uploads, opens, skips send.
    calls.length = 0;
    dom.get("first-request").value = "";
    testBridge.stageHomeFiles([{ name: "spectrum.dat", size: 64 }]);
    testBridge.submitQuickStart({ preventDefault() {}, submitter: {} }, makeReaderFactory("ZGF0"));
    await pending;
    assert.deepEqual(
      calls.map(([k]) => k),
      ["projects", "upload", "reloadProjects", "openProject"],
    );
    assert.equal(calls[0][1].name, "spectrum.dat");
    assert.equal(calls[1][1].name, "spectrum.dat");
    assert.equal(chatFocused, 1);
  });

  it("gates both chat and home file inputs for hosted guests and clears selected project for standalone chat", () => {
    const chatInput = new StubElement("input");
    const homeInput = new StubElement("input");
    const chatLabel = new StubElement("label");
    const homeLabel = new StubElement("label");
    const origQuerySelector = globalThis.document.querySelector;
    const origWorkspaceProjects = globalThis.WorkspaceProjects;
    const origHistory = globalThis.history;
    const toasts = [];
    const selectedHistory = [];
    let currentSelected = "col-alpha";
    const replacedHashes = [];

    try {
      globalThis.document.querySelector = (sel) => {
        if (sel === 'label[for="file-input"]') return chatLabel;
        if (sel === 'label[for="home-file-input"]') return homeLabel;
        return null;
      };
      globalThis.WorkspaceProjects = {
        selected: () => currentSelected,
        setSelected: (id) => {
          currentSelected = id ?? null;
          selectedHistory.push(currentSelected);
        },
      };
      globalThis.history = {
        replaceState: (_s, _t, url) => replacedHashes.push(url),
      };

      const state = {
        readonly: false,
        project: { id: "p-1" },
        projects: [],
        hosting: { permissions: { upload_files: false } },
      };
      testBridge.configure({
        state,
        hosted: true,
        $: (id) =>
          id === "file-input" ? chatInput : id === "home-file-input" ? homeInput : null,
        toast: (msg, err) => toasts.push([String(msg), Boolean(err)]),
        hooks: { renderProjects: () => {}, view: () => {} },
      });

      testBridge.renderAccount();
      assert.equal(chatInput.disabled, true);
      assert.equal(homeInput.disabled, true);
      assert.equal(chatLabel.getAttribute("aria-disabled"), "true");
      assert.equal(homeLabel.getAttribute("aria-disabled"), "true");
      assert.equal(testBridge.stageHomeFiles([{ name: "blocked.csv", size: 10 }]).length, 0);
      assert.match(toasts.at(-1)[0], /Sign in to add files/);

      // Standalone new conversation clears previously selected project.
      testBridge.startNewConversation({ collection: null });
      assert.equal(currentSelected, null);
      assert.equal(state.project, null);
      assert.equal(replacedHashes.length, 0);

      // Project-scoped new conversation keeps that project and updates hash.
      testBridge.startNewConversation({ collection: "col-alpha" });
      assert.equal(currentSelected, "col-alpha");
      assert.deepEqual(replacedHashes, ["#collection=col-alpha&view=new"]);
    } finally {
      globalThis.document.querySelector = origQuerySelector;
      globalThis.WorkspaceProjects = origWorkspaceProjects;
      globalThis.history = origHistory;
    }
  });

  it("sends title_auto on local quick-start and syncs updated project title into sidebar immediately", async () => {
    const firstInput = new StubElement("textarea");
    const chatInput = new StubElement("textarea");
    const titleEl = new StubElement("h1");
    const dom = new Map([
      ["first-request", firstInput],
      ["chat-input", chatInput],
      ["project-title", titleEl],
    ]);
    const apiCalls = [];
    let renderProjectsCalls = 0;
    let pending = Promise.resolve();
    const state = {
      readonly: false,
      projectRequest: 0,
      projectFetchSeq: 0,
      project: { id: "p-auto", name: "Analyze why WarpX diverges at t=10ns", messages: [], files: [], studies: [] },
      projects: [{ id: "p-auto", name: "Analyze why WarpX diverges at t=10ns" }],
    };

    testBridge.configure({
      state,
      hosted: false,
      $: (id) => dom.get(id) ?? null,
      action: (_btn, fn) => {
        pending = Promise.resolve().then(fn);
        return pending;
      },
      api: async (path, payload) => {
        apiCalls.push([path, payload]);
        if (path === "projects") return { id: "p-new" };
        if (path.startsWith("project?id=")) {
          return {
            id: "p-auto",
            name: "WarpX Divergence at 10 ns",
            messages: [],
            files: [],
            studies: [],
            running: true,
          };
        }
        return {};
      },
      hooks: {
        saveConversationAgent: async () => ({ backend: "agy", model: "gemini-4-neon-medium" }),
        reloadProjects: async () => {},
        mode: () => {},
        openProject: async () => true,
        send: async () => {},
        renderProject: () => {},
        renderProjects: () => {
          renderProjectsCalls += 1;
        },
      },
    });

    firstInput.value = "Analyze why WarpX diverges at t=10ns";
    testBridge.submitQuickStart({ preventDefault() {}, submitter: {} });
    await pending;
    const createCall = apiCalls.find(([path]) => path === "projects");
    assert.ok(createCall);
    assert.equal(createCall[1].title_auto, true);

    // Polling refreshProject updates state.projects name and re-renders sidebar once.
    await testBridge.refreshProject("p-auto");
    assert.equal(state.projects[0].name, "WarpX Divergence at 10 ns");
    assert.equal(renderProjectsCalls, 1);

    // Repeating with unchanged title does not trigger redundant sidebar re-renders.
    await testBridge.refreshProject("p-auto");
    assert.equal(renderProjectsCalls, 1);
  });
});
