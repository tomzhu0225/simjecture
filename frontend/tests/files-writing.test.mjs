import assert from "node:assert/strict";
import { mkdirSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { before, describe, it } from "node:test";
import { fileURLToPath, pathToFileURL } from "node:url";
import { buildSync } from "esbuild";

const here = dirname(fileURLToPath(import.meta.url));
const frontendRoot = resolve(here, "..");
const outDir = resolve(frontendRoot, "dist-test");

let filesMod;
let writingMod;
let pluginsMod;

class FakeClassList {
  constructor(owner) {
    this.owner = owner;
    this.set = new Set();
  }
  syncFrom(str) {
    this.set = new Set(String(str || "").split(/\s+/).filter(Boolean));
  }
  toString() {
    return [...this.set].join(" ");
  }
  add(...tokens) {
    for (const t of tokens) if (t) this.set.add(t);
    this.owner._className = this.toString();
  }
  remove(...tokens) {
    for (const t of tokens) this.set.delete(t);
    this.owner._className = this.toString();
  }
  toggle(token, force) {
    const next = force === undefined ? !this.set.has(token) : Boolean(force);
    if (next) this.set.add(token);
    else this.set.delete(token);
    this.owner._className = this.toString();
    return next;
  }
  contains(token) {
    return this.set.has(token);
  }
}

class FakeNode {
  constructor(tagName) {
    this.tagName = String(tagName || "DIV").toUpperCase();
    this.children = [];
    this.parentElement = null;
    this.attributes = new Map();
    this.dataset = {};
    this.style = {};
    this.listeners = new Map();
    this._className = "";
    this.classList = new FakeClassList(this);
    this.id = "";
    this.hidden = false;
    this.value = "";
    this.textContent = "";
    this.scrollTop = 0;
    this.scrollLeft = 0;
    this.clientWidth = 600;
    this.clientHeight = 500;
    this.scrollWidth = 600;
    this.scrollHeight = 500;
    this.selectionStart = 0;
    this.selectionEnd = 0;
    this.disabled = false;
    this.open = false;
    this.tabIndex = -1;
    this.isConnected = false;
  }
  get className() {
    return this._className;
  }
  set className(val) {
    this._className = String(val || "");
    this.classList.syncFrom(this._className);
  }
  get firstChild() {
    return this.children[0] || null;
  }
  get lastChild() {
    return this.children[this.children.length - 1] || null;
  }

  setAttribute(name, val) {
    this.attributes.set(name, String(val));
    if (name === "id") this.id = String(val);
    if (name === "class") this.className = String(val);
  }
  getAttribute(name) {
    if (name === "id") return this.id || null;
    if (name === "class") return this.className || null;
    if (this.attributes.has(name)) return this.attributes.get(name);
    if (name.startsWith("data-")) {
      const camel = name.slice(5).replace(/-([a-z])/g, (_, ch) => ch.toUpperCase());
      if (camel in this.dataset) return String(this.dataset[camel]);
    }
    return null;
  }
  append(...nodes) {
    for (const n of nodes) {
      if (n == null) continue;
      if (n instanceof FakeNode) {
        if (n.parentElement) n.remove();
        n.parentElement = this;
        n._setConnected(this.isConnected);
        this.children.push(n);
      } else {
        this.textContent += String(n);
      }
    }
  }
  appendChild(node) {
    this.append(node);
    return node;
  }
  replaceChildren(...nodes) {
    for (const c of this.children) {
      c.parentElement = null;
      c._setConnected(false);
    }
    this.children = [];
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
  cloneNode(deep = false) {
    const copy = new FakeNode(this.tagName);
    copy.className = this.className;
    for (const [k, v] of this.attributes.entries()) copy.setAttribute(k, v);
    if (deep) {
      for (const c of this.children) copy.append(c.cloneNode(true));
    }
    return copy;
  }
  contains(other) {
    if (!other) return false;
    let cur = other;
    while (cur) {
      if (cur === this) return true;
      cur = cur.parentElement;
    }
    return false;
  }
  addEventListener(type, fn, opts) {
    if (!this.listeners.has(type)) this.listeners.set(type, new Set());
    this.listeners.get(type).add(fn);
    const signal = typeof opts === "object" ? opts?.signal : null;
    if (signal) signal.addEventListener("abort", () => this.removeEventListener(type, fn), { once: true });
  }
  removeEventListener(type, fn) {
    this.listeners.get(type)?.delete(fn);
  }
  dispatchEvent(ev) {
    const list = this.listeners.get(ev.type);
    if (list) for (const fn of [...list]) fn(ev);
    return !ev.defaultPrevented;
  }
  focus() {
    globalThis.document.activeElement = this;
  }
  select() {}
  showModal() {
    this.open = true;
  }
  close() {
    this.open = false;
    this.dispatchEvent({ type: "close", target: this });
  }
  add(opt) {
    this.append(opt);
  }
  getBoundingClientRect() {
    return { width: this.clientWidth, height: this.clientHeight, left: 0, top: 0 };
  }
  matches(sel) {
    if (sel === ":hover") return false;
    return matchSimpleSelector(this, sel);
  }
  setRangeText(replacement, start, end) {
    const s = start ?? this.selectionStart;
    const e = end ?? this.selectionEnd;
    this.value = this.value.slice(0, s) + replacement + this.value.slice(e);
    this.selectionStart = this.selectionEnd = s + replacement.length;
  }
  querySelector(sel) {
    return this.querySelectorAll(sel)[0] || null;
  }
  querySelectorAll(sel) {
    const out = [];
    const parts = sel.trim().split(/\s+/);
    const walk = (node) => {
      for (const child of node.children) {
        if (matchesDescendant(child, parts)) out.push(child);
        walk(child);
      }
    };
    walk(this);
    return out;
  }
}

function matchSimpleSelector(node, sel) {
  let rest = sel;
  const tagMatch = rest.match(/^[a-zA-Z0-9-]+/);
  if (tagMatch) {
    if (node.tagName !== tagMatch[0].toUpperCase()) return false;
    rest = rest.slice(tagMatch[0].length);
  }
  for (const m of rest.matchAll(/#([a-zA-Z0-9_-]+)/g)) {
    if (node.id !== m[1]) return false;
  }
  for (const m of rest.matchAll(/\.([a-zA-Z0-9_-]+)/g)) {
    if (!node.classList.contains(m[1])) return false;
  }
  for (const m of rest.matchAll(/\[([^=\]]+)(?:="([^"]*)")?\]/g)) {
    const val = node.getAttribute(m[1]);
    if (m[2] === undefined ? val === null : val !== m[2]) return false;
  }
  return true;
}

function matchesDescendant(node, parts) {
  if (!matchSimpleSelector(node, parts[parts.length - 1])) return false;
  let idx = parts.length - 2;
  let cur = node.parentElement;
  while (idx >= 0 && cur) {
    if (matchSimpleSelector(cur, parts[idx])) idx -= 1;
    cur = cur.parentElement;
  }
  return idx < 0;
}

function setupEnv() {
  const root = new FakeNode("html");
  root.isConnected = true;
  const body = new FakeNode("body");
  root.append(body);

  const shell = new FakeNode("div");
  shell.className = "files-panel-shell";
  const projectFiles = new FakeNode("div");
  projectFiles.id = "project-files";
  const viewerPane = new FakeNode("div");
  viewerPane.id = "file-viewer-pane";
  viewerPane.hidden = true;
  const editedPill = new FakeNode("button");
  editedPill.id = "inspector-edited-pill";
  const allBtn = new FakeNode("button");
  allBtn.id = "files-filter-all";
  const editedBtn = new FakeNode("button");
  editedBtn.id = "files-filter-edited";
  const searchInput = new FakeNode("input");
  searchInput.id = "files-search";
  const inspector = new FakeNode("aside");
  inspector.id = "research-inspector";
  inspector.clientWidth = 520;
  const tabs = new FakeNode("wa-tab-group");
  tabs.id = "inspector-tabs";
  const tabPanel = new FakeNode("wa-tab-panel");
  tabPanel.setAttribute("name", "files");
  shell.append(projectFiles, viewerPane);
  tabPanel.append(shell);
  tabs.append(tabPanel);
  inspector.append(editedPill, allBtn, editedBtn, searchInput, tabs);
  body.append(inspector);

  const doc = {
    body,
    documentElement: root,
    activeElement: null,
    createElement: (tag) => new FakeNode(tag),
    createElementNS: (_ns, tag) => new FakeNode(tag),
    getElementById: (id) => root.querySelector(`#${id}`),
    querySelector: (sel) => root.querySelector(sel),
    querySelectorAll: (sel) => root.querySelectorAll(sel),
    addEventListener: (t, fn, opts) => root.addEventListener(t, fn, opts),
    removeEventListener: (t, fn) => root.removeEventListener(t, fn),
  };

  const winListeners = new Map();
  const win = {
    document: doc,
    innerWidth: 1440,
    devicePixelRatio: 1,
    location: { origin: "http://127.0.0.1:8765", href: "http://127.0.0.1:8765/workspace" },
    addEventListener: (t, fn) => {
      if (!winListeners.has(t)) winListeners.set(t, new Set());
      winListeners.get(t).add(fn);
    },
    removeEventListener: (t, fn) => winListeners.get(t)?.delete(fn),
    _listenerCount: (t) => winListeners.get(t)?.size || 0,
  };
  const i18n = {
    t: (key, params) => (params ? `${key}:${JSON.stringify(params)}` : key),
    message: (key, params) => ({
      key,
      params,
      toString: () => (params ? `${key}:${JSON.stringify(params)}` : key),
    }),
    live: (fn) => ({ toString: () => String(fn()) }),
    plural: (count, oneKey, otherKey) => `${count === 1 ? oneKey : otherKey}:${count}`,
    content: (node, value) => {
      if (node) node.textContent = String(value ?? "");
      return node;
    },
    attribute: (node, name, fn) => {
      if (node) node.setAttribute(name, String(fn()));
      return node;
    },
    text: (node, key) => {
      if (node) node.textContent = key;
      return node;
    },
    getLanguage: () => "en",
  };
  globalThis.window = win;
  globalThis.document = doc;
  globalThis.location = win.location;
  globalThis.Node = FakeNode;
  globalThis.Element = FakeNode;
  globalThis.HTMLElement = FakeNode;
  globalThis.HTMLTextAreaElement = FakeNode;
  globalThis.Option = function Option(text, value) {
    const o = new FakeNode("option");
    o.textContent = text;
    o.value = value;
    return o;
  };
  globalThis.SimjectureI18n = i18n;
  globalThis.matchMedia = () => ({ matches: false });
  globalThis.requestAnimationFrame = (cb) => {
    cb(0);
    return 1;
  };
  globalThis.cancelAnimationFrame = () => {};
  return { doc, win, shell, viewerPane, tabPanel, projectFiles, tabs };
}

before(async () => {
  mkdirSync(outDir, { recursive: true });
  buildSync({
    entryPoints: [
      resolve(frontendRoot, "src/files/index.ts"),
      resolve(frontendRoot, "src/writing/index.ts"),
      resolve(frontendRoot, "src/widgets/workspace-plugins.ts"),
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
  [filesMod, writingMod, pluginsMod] = await Promise.all([
    load("files/index.mjs"),
    load("writing/index.mjs"),
    load("widgets/workspace-plugins.mjs"),
  ]);
});

describe("P0-06: Files viewer loading/error states never lock user out", () => {
  it("mounts .file-viewer-head and .file-viewer-back during loading and 404 errors, and toasts on silent refresh failure", async () => {
    const { shell, viewerPane } = setupEnv();
    const notifications = [];
    let callNum = 0;
    let resolveFirst = null;
    const project = {
      id: "p1",
      files: [{ name: "missing.py", root: "conversation", bytes: 10, mtime: 100 }],
    };
    const wf = filesMod.createWorkspaceFiles();
    wf.init({
      project: () => project,
      readonly: () => false,
      workspaceURL: (u) => u,
      notify: (m, err) => notifications.push({ m: String(m), err }),
      action: () => {},
      refreshProject: async () => {},
      api: async () => {
        callNum += 1;
        if (callNum === 1) {
          return new Promise((_res, rej) => {
            resolveFirst = () => rej(new Error("404 Not Found"));
          });
        }
        if (callNum === 2) {
          return {
            kind: "text",
            path: "missing.py",
            name: "missing.py",
            content: "print(1)\n",
            bytes: 9,
            mtime: 100,
            language: "python",
            download_url: "/api/workspace/file?id=p1&path=missing.py",
          };
        }
        throw new Error("Transient 502 error");
      },
    });

    const openPromise = wf.open("missing.py");
    assert.equal(shell.classList.contains("has-active-file"), true);
    assert.ok(viewerPane.querySelector(".file-viewer-head"), "head mounted in loading state");
    assert.ok(viewerPane.querySelector(".file-viewer-back"), "back button mounted in loading state");

    resolveFirst();
    await openPromise;
    assert.ok(viewerPane.querySelector(".file-viewer-head"), "head mounted in error state");
    const backBtn = viewerPane.querySelector(".file-viewer-back");
    assert.ok(backBtn, "back button mounted in 404 error state");
    assert.ok(viewerPane.querySelector(".error-text"), "error message rendered");

    // Clicking back restores the file list cleanly.
    backBtn.onclick();
    assert.equal(shell.classList.contains("has-active-file"), false);
    assert.equal(viewerPane.hidden, true);

    // Open successfully, then trigger silent refresh failure -> viewer stays intact and notifies!
    await wf.open("missing.py");
    assert.ok(viewerPane.querySelector(".file-viewer-code"), "rendered viewer body present");
    project.files[0].mtime = 200;
    wf.render(project);
    await new Promise((r) => setTimeout(r, 10));
    assert.ok(viewerPane.querySelector(".file-viewer-code"), "silent refresh failure does NOT wipe viewer");
    assert.ok(notifications.some((n) => n.err && n.m.includes("Transient 502")));
  });
});

describe("P0-07: Single fetch on open(), zero 2s poll starvation livelock, and hljs guard", () => {
  it("never fires duplicate fetches on open() or during slow >2s loads while render() polls", async () => {
    const { viewerPane } = setupEnv();
    const calls = [];
    let finishSlowLoad = null;
    const project = {
      id: "p2",
      files: [{ name: "paper.tex", root: "conversation", bytes: 42, mtime: 500 }],
    };
    const hljsHighlighted = [];
    globalThis.window.hljs = {
      getLanguage: (lang) => (lang === "python" ? {} : undefined),
      highlightElement: (el) => hljsHighlighted.push(el.className),
    };
    const wf = filesMod.createWorkspaceFiles();
    wf.init({
      project: () => project,
      readonly: () => false,
      workspaceURL: (u) => u,
      notify: () => {},
      action: () => {},
      refreshProject: async () => {},
      api: (path, _payload, opts) => {
        calls.push({ path, signal: opts?.signal });
        return new Promise((resolve) => {
          finishSlowLoad = () =>
            resolve({
              kind: "text",
              path: "paper.tex",
              name: "paper.tex",
              content: "\\section{Intro}\n",
              bytes: 42,
              mtime: 500,
              language: "latex",
              download_url: "/api/workspace/file?id=p2&path=paper.tex",
            });
        });
      },
    });

    const opening = wf.open("paper.tex");
    assert.equal(calls.length, 1, "open() fires exactly 1 file-content fetch");

    // Simulate three 2s project polls while slow fetch is still in flight.
    wf.render(project);
    wf.render(project);
    wf.render(project);
    assert.equal(calls.length, 1, "2s polls do NOT spawn duplicate fetches or starve in-flight load");

    finishSlowLoad();
    await opening;
    assert.ok(viewerPane.querySelector(".file-viewer-code"), "slow load completes and renders");
    assert.equal(hljsHighlighted.length, 0, "hljs.highlightElement skipped for unknown 'latex' grammar");

    // Once loaded, an actual disk mtime bump triggers exactly 1 silent refresh.
    project.files[0].mtime = 600;
    wf.render(project);
    assert.equal(calls.length, 2, "mtime bump after load triggers silent refresh");
    // While that silent refresh is in flight, another poll does not duplicate it.
    wf.render(project);
    assert.equal(calls.length, 2, "in-flight silent refresh is not duplicated by next poll");
    // Closing viewer aborts the in-flight request cleanly.
    viewerPane.querySelector(".file-viewer-back").onclick();
    assert.equal(calls[1].signal.aborted, true, "closeViewer aborts in-flight fetch");
  });
});

describe("P0-09: Post-Ctrl+S edits preserved, concurrent save guard, and Tab/Shift+Tab/IME", () => {
  it("resolves draft dynamically after saveFile(), preserves concurrent edits, and flushes live text", async () => {
    setupEnv();
    const store = writingMod.createWritingStore();
    const savedPayloads = [];
    let releaseSave = null;
    store.ctx = {
      project: () => ({ id: "p3", files: [] }),
      readonly: () => false,
      workspaceURL: (u) => u,
      notify: () => {},
      action: () => {},
      refreshProject: async () => {},
      api: async (path, payload) => {
        savedPayloads.push({ path, payload });
        if (savedPayloads.length === 2) {
          return new Promise((resolve) => {
            releaseSave = () =>
              resolve({ content: payload.content, sha256: "sha-2" });
          });
        }
        return { content: payload.content, sha256: `sha-${savedPayloads.length}` };
      },
    };

    let liveGetter = null;
    let dirtyFlag = false;
    let baseSha = "sha-0";
    const helpers = {
      getMode: () => "primary",
      setMode: () => {},
      getPath: () => "main.tex",
      getRoot: () => "conversation",
      getRootLabel: () => "",
      isRootReadOnly: () => false,
      isRootGit: () => false,
      getBaseSha256: () => baseSha,
      setBaseSha256: (s) => {
        baseSha = s;
      },
      isDirty: () => dirtyFlag,
      setDirty: (v) => {
        dirtyFlag = Boolean(v);
      },
      setLiveTextGetter: (fn) => {
        liveGetter = fn;
      },
      getLiveText: () => (liveGetter ? liveGetter() : undefined),
      setStatusText: () => {},
      isWrapped: () => true,
      setWrapped: () => {},
      getAgainst: () => "",
      setAgainst: () => {},
      renderStructuredDiff: () => {},
      reload: () => {},
      rerender: () => {},
    };

    const ta = writingMod.buildDirectEditor(
      store,
      { kind: "text", path: "main.tex", name: "main.tex", content: "v1", sha256: "sha-0" },
      helpers,
      {
        onSave: (r, p, c, h) => writingMod.saveFile(store, r, p, c, h),
        onCompile: async () => {},
      },
    );

    // Edit v1 -> v2 and save (Ctrl+S), then replace Map entry externally to prove zero stale closure.
    ta.value = "v2";
    ta.dispatchEvent({ type: "input" });
    assert.equal(dirtyFlag, true);
    await writingMod.saveFile(store, "conversation", "main.tex", ta.value, helpers);
    assert.equal(dirtyFlag, false);
    assert.equal(baseSha, "sha-1");

    // Simulate Map entry replacement (exact P0-09 trigger) and keep typing "v2!".
    store.draftByPath.set("conversation::main.tex", {
      text: "v2",
      savedText: "v2",
      baseSha256: "sha-1",
    });
    ta.value = "v2!";
    ta.dispatchEvent({ type: "input" });
    assert.equal(dirtyFlag, true, "post-Ctrl+S input marks dirty on fresh Map entry");
    assert.equal(store.draftByPath.get("conversation::main.tex").text, "v2!");

    // Start in-flight save of "v2!", then user types "v3" before server responds.
    const inFlightSave = writingMod.flushDirtyDraft(store, "conversation", "main.tex", helpers);
    assert.equal(savedPayloads[1].payload.content, "v2!");
    ta.value = "v3";
    ta.dispatchEvent({ type: "input" });
    releaseSave();
    await inFlightSave;
    assert.equal(dirtyFlag, true, "dirty stays true when user typed while save was in flight");
    assert.equal(store.draftByPath.get("conversation::main.tex").text, "v3", "live edit v3 preserved");

    // Verify Shift+Tab is NOT trapped, IME is guarded, and plain Tab inserts 2 spaces via setRangeText.
    ta.selectionStart = ta.selectionEnd = ta.value.length;
    let prevented = false;
    ta.dispatchEvent({
      type: "keydown",
      key: "Tab",
      shiftKey: true,
      isComposing: false,
      preventDefault: () => { prevented = true; },
    });
    assert.equal(prevented, false, "Shift+Tab allowed to escape editor");

    ta.dispatchEvent({
      type: "keydown",
      key: "Tab",
      shiftKey: false,
      isComposing: true,
      preventDefault: () => { prevented = true; },
    });
    assert.equal(prevented, false, "IME composing Tab ignored");

    ta.dispatchEvent({
      type: "keydown",
      key: "Tab",
      shiftKey: false,
      isComposing: false,
      preventDefault: () => { prevented = true; },
    });
    assert.equal(prevented, true);
    assert.equal(ta.value, "v3  ");
  });
});

describe("P0-10: loadLatexdiffPdf reads compiled/pages/reason and skips render_key DPI upscaling", () => {
  it("succeeds on backend { compiled: true, pages } without ok/error and surfaces reason on failure", async () => {
    setupEnv();
    const store = writingMod.createWritingStore();
    store.activeProjectId = "p4";
    store.canLatexdiff = true;
    let mode = "ok";
    let rerenders = 0;
    store.ctx = {
      project: () => ({ id: "p4", files: [] }),
      readonly: () => false,
      workspaceURL: (u) => u,
      notify: () => {},
      action: () => {},
      refreshProject: async () => {},
      api: async () => {
        if (mode === "ok") {
          return {
            latexdiff: {
              available: true,
              used: true,
              compiled: true,
              mode: "UNDERLINE",
              render_key: "deadbeef1234",
              page_count: 1,
              pages: [
                {
                  page: 1,
                  width: 1275,
                  height: 1650,
                  url: "/api/workspace/writing/pdf-page?project_id=p4&render_key=deadbeef1234&page=1",
                },
              ],
            },
          };
        }
        return {
          latexdiff: {
            available: false,
            used: false,
            compiled: false,
            reason: "latexdiff/perl not installed locally",
          },
        };
      },
    };
    const helpers = { rerender: () => { rerenders += 1; } };

    await writingMod.loadLatexdiffPdf(store, "conversation", "main.tex", "v1", helpers);
    const okEntry = store.latexdiffByKey.get("conversation::main.tex::v1");
    assert.ok(okEntry?.data?.compiled, "compiled latexdiff result accepted without ok field");
    assert.equal(okEntry?.error, null);
    assert.equal(okEntry?.data?.pages?.length, 1);
    assert.equal(rerenders, 1);

    // Verify render_key URLs without pdfPath do NOT get redundant dpi query params appended.
    const rkUrl = okEntry.data.pages[0].url;
    assert.equal(filesMod.isFixedDpiPdf({ fixedDpi: true }, rkUrl), true);
    assert.equal(filesMod.isFixedDpiPdf({}, rkUrl), true);
    assert.equal(filesMod.buildPdfPageUrl((u) => u, {}, 1, 300, rkUrl), rkUrl);

    mode = "fail";
    await writingMod.loadLatexdiffPdf(store, "conversation", "main.tex", "v2", helpers);
    const failEntry = store.latexdiffByKey.get("conversation::main.tex::v2");
    assert.equal(failEntry?.data, null, "failed entry does not lock retry cache");
    assert.equal(failEntry?.error, "latexdiff/perl not installed locally");
  });
});

describe("P0-11: Hosted mode and 403/404 disable Writing plugin and short-circuit fetches", () => {
  it("silently disables writing on ctx.hosted=true with zero API calls", async () => {
    setupEnv();
    const plugins = pluginsMod.createWorkspacePlugins();
    globalThis.WorkspacePlugins = plugins;
    globalThis.window.WorkspacePlugins = plugins;
    const calls = [];
    const writing = writingMod.createWorkspaceWriting();
    writing.init({
      hosted: true,
      project: () => ({ id: "hp1", files: [] }),
      readonly: () => false,
      workspaceURL: (u) => u,
      notify: () => {},
      action: () => {},
      refreshProject: async () => {},
      api: async (path) => {
        calls.push(path);
        return {};
      },
    });
    assert.equal(plugins.isEnabled("writing"), false, "writing disabled in hosted mode");
    writing.onProjectRender({ id: "hp1", files: [] });
    assert.equal(calls.length, 0, "zero writing/* API calls in hosted mode");

    // When the host advertises permissions.writing=true, enableForHost() activates writing.
    writing.enableForHost();
    await new Promise((r) => setTimeout(r, 10));
    assert.equal(calls[0], "writing/status");
  });

  it("silently disables writing when writing/status returns 404 and short-circuits snapshots", async () => {
    setupEnv();
    const plugins = pluginsMod.createWorkspacePlugins();
    globalThis.WorkspacePlugins = plugins;
    globalThis.window.WorkspacePlugins = plugins;
    const store = writingMod.createWritingStore();
    const calls = [];
    store.ctx = {
      hosted: false,
      project: () => ({ id: "p5", files: [] }),
      readonly: () => false,
      workspaceURL: (u) => u,
      notify: () => {},
      action: () => {},
      refreshProject: async () => {},
      api: async (path) => {
        calls.push(path);
        const err = new Error("Not Found");
        err.status = 404;
        throw err;
      },
    };
    const res = await writingMod.fetchStatus(store);
    assert.equal(res, null);
    assert.equal(plugins.isEnabled("writing"), false, "404 disables writing plugin");
    await writingMod.fetchStatus(store);
    await writingMod.fetchSnapshots(store, "p5", "conversation");
    assert.equal(calls.length, 1, "subsequent fetchStatus/fetchSnapshots short-circuit cleanly");
  });
});

describe("Files & Writing P1s: deleted-file conflict overwrite, PDF cleanup, and focused editor preservation", () => {
  it("retries without base_sha256 on 409 conflict overwrite when current_sha256 is null", async () => {
    const { doc } = setupEnv();
    const store = writingMod.createWritingStore();
    store.activeProjectId = "p6";
    const payloads = [];
    store.ctx = {
      project: () => ({ id: "p6", files: [] }),
      readonly: () => false,
      workspaceURL: (u) => u,
      notify: () => {},
      action: () => {},
      refreshProject: async () => {},
      api: async (_path, payload) => {
        payloads.push(payload);
        if (payloads.length === 1) {
          const err = new Error("conflict");
          err.status = 409;
          err.data = { error: "conflict", current_sha256: null };
          throw err;
        }
        return { content: payload.content, sha256: "recreated-sha" };
      },
    };
    store.draftByPath.set("conversation::deleted.tex", {
      text: "recovered",
      savedText: "old",
      baseSha256: "stale-sha",
    });

    const savePromise = writingMod.saveFile(store, "conversation", "deleted.tex", "recovered", null);
    await new Promise((r) => setTimeout(r, 0));
    const dialog = doc.getElementById("writing-conflict-dialog");
    assert.ok(dialog, "conflict dialog opened");
    const overwriteBtn = dialog.querySelector('[data-conflict-action="overwrite"]');
    overwriteBtn.onclick();
    const ok = await savePromise;
    assert.equal(ok, true, "overwrite succeeded for deleted file");
    assert.equal(payloads.length, 2);
    assert.equal(payloads[0].base_sha256, "stale-sha");
    assert.equal("base_sha256" in payloads[1], false, "base_sha256 omitted when current_sha256 is null");
  });

  it("disconnects PDF ResizeObserver and window keydown listener when viewer closes", async () => {
    const { win, viewerPane } = setupEnv();
    let roDisconnected = 0;
    globalThis.ResizeObserver = class {
      observe() {}
      disconnect() {
        roDisconnected += 1;
      }
    };
    const project = {
      id: "p7",
      files: [{ name: "doc.pdf", root: "conversation", bytes: 100, mtime: 10 }],
    };
    const wf = filesMod.createWorkspaceFiles();
    wf.init({
      project: () => project,
      readonly: () => false,
      workspaceURL: (u) => u,
      notify: () => {},
      action: () => {},
      refreshProject: async () => {},
      api: async () => ({
        kind: "pdf",
        path: "doc.pdf",
        name: "doc.pdf",
        bytes: 100,
        mtime: 10,
        pages: [{ page: 1, width: 800, height: 1000, url: "/api/workspace/writing/pdf-page?project_id=p7&path=doc.pdf&page=1" }],
        total_pages: 1,
        download_url: "/api/workspace/file?id=p7&path=doc.pdf",
      }),
    });
    await wf.open("doc.pdf");
    assert.equal(win._listenerCount("keydown"), 1, "PDF viewer attached window keydown listener");
    viewerPane.querySelector(".file-viewer-back").onclick();
    assert.equal(win._listenerCount("keydown"), 0, "window keydown listener removed on close");
    assert.equal(roDisconnected, 1, "ResizeObserver disconnected on close");
  });

  it("preserves focused .writing-editor-textarea DOM node during refreshPluginUI()", async () => {
    const { doc, viewerPane } = setupEnv();
    const plugins = pluginsMod.createWorkspacePlugins();
    globalThis.WorkspacePlugins = plugins;
    globalThis.window.WorkspacePlugins = plugins;
    const wf = filesMod.createWorkspaceFiles();
    const writing = writingMod.createWorkspaceWriting();
    const project = {
      id: "p8",
      files: [{ name: "paper.tex", root: "conversation", bytes: 10, mtime: 10 }],
    };
    const ctx = {
      project: () => project,
      readonly: () => false,
      workspaceURL: (u) => u,
      notify: () => {},
      action: () => {},
      refreshProject: async () => {},
      api: async (path) => {
        if (path === "writing/status") return { enabled: true, can_latexdiff: false };
        if (path.startsWith("writing/snapshots")) return { snapshots: [] };
        return {
          kind: "text",
          path: "paper.tex",
          name: "paper.tex",
          content: "hello",
          bytes: 5,
          mtime: 10,
          language: "latex",
          download_url: "/api/workspace/file?id=p8&path=paper.tex",
        };
      },
    };
    globalThis.WorkspaceFiles = wf;
    globalThis.window.WorkspaceFiles = wf;
    plugins.init(ctx);
    wf.init(ctx);
    writing.init(ctx);
    await wf.open("paper.tex");
    const taBefore = viewerPane.querySelector(".writing-editor-textarea");
    assert.ok(taBefore, "writing editor textarea mounted");
    taBefore.focus();
    assert.equal(doc.activeElement, taBefore);
    wf.refreshPluginUI();
    const taAfter = viewerPane.querySelector(".writing-editor-textarea");
    assert.equal(taAfter, taBefore, "focused textarea was NOT torn down by refreshPluginUI()");
  });
});
