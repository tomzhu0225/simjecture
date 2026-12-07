"""Executable client regressions independent of installed browser binaries."""

import json
import shutil
import subprocess
from html.parser import HTMLParser
from pathlib import Path

import pytest

STATIC = Path(__file__).parents[1] / "src/conjecture_solver/web/static"


def run_js(code):
    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js is required for client state-machine checks")
    result = subprocess.run([node, "-e", code], capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, result.stderr


def load_bundle(filename="workspace.js"):
    """Load a shipped static IIFE bundle in global scope with auto-boot disabled."""
    bundle_path = json.dumps(str((STATIC / filename).resolve()))
    return (
        "globalThis.__SIMJECTURE_TEST_NO_BOOT__ = true;\n"
        f"require('node:vm').runInThisContext("
        f"require('node:fs').readFileSync({bundle_path}, 'utf8'), "
        f"{{ filename: {bundle_path} }});\n"
    )


@pytest.mark.parametrize("change", ["navigation", "typing", "none", "fetch-navigation"])
def test_send_keeps_original_destination_and_preserves_new_draft(change):
    run_js(
        load_bundle("workspace.js")
        + """
const assert = require('node:assert/strict');
const input = {value:'Original message'};
const state = {project:{id:'original'}, projectFetchSeq:0};
let rendered = 0;
const calls = [];
"""
        + f"const change = {json.dumps(change)};\n"
        + """
globalThis.__simjectureTest.configure({
  state,
  $: () => input,
  api: async (path, payload) => {
    calls.push([path, payload]);
    if (path.startsWith('project?')) {
      if (change === 'fetch-navigation') {state.project = {id:'new'}; input.value = 'New draft';}
      return {id:'original', updated:true};
    }
  },
  hooks: {
    saveConversationAgent: async () => {
      if (change === 'navigation') {state.project = {id:'new'}; input.value = 'New draft';}
      if (change === 'typing') input.value = 'Next message';
    },
    renderProject: () => rendered++,
    reloadProjects: async () => {},
  },
});
(async () => {
 await globalThis.__simjectureTest.send();
 assert.deepEqual(calls[0], ['message', {project:'original', message:'Original message'}]);
 assert.equal(calls[1][0], 'project?id=original');
 const moved = ['navigation','fetch-navigation'].includes(change);
 assert.equal(state.project.id, moved ? 'new' : 'original');
 assert.equal(rendered, moved ? 0 : 1);
 assert.equal(input.value, moved ? 'New draft' : change === 'typing' ? 'Next message' : '');
})().catch(e => {console.error(e);process.exitCode=1;});
"""
    )


def test_failed_send_preserves_draft():
    run_js(
        load_bundle("workspace.js")
        + """
const assert = require('node:assert/strict');
const input = {value:'Keep this draft'};
const state = {project:{id:'original'}};
globalThis.__simjectureTest.configure({
  state,
  $: () => input,
  api: async () => {throw Error('Offline');},
  hooks: { saveConversationAgent: async () => {} },
});
(async () => {
 await assert.rejects(globalThis.__simjectureTest.send(), /Offline/);
 assert.equal(input.value,'Keep this draft');
})().catch(e => {console.error(e);process.exitCode=1;});
"""
    )


def test_send_keeps_references_attached_to_the_original_message():
    run_js(
        load_bundle("workspace.js")
        + """
const assert = require('node:assert/strict');
const input = {value:'Original message'};
const state = {project:{id:'original'}, projectFetchSeq:0};
const original = {id:'first',revision:'v1',chunk:0};
const next = {id:'second',revision:'v2',chunk:1};
let references = [original], sent, cleared;
globalThis.WorkspaceKnowledge = {
  references: project => {assert.equal(project,'original');return references;},
  clear: (project, items) => {cleared={project,items};},
};
globalThis.__simjectureTest.configure({
  state,
  $: () => input,
  api: async (path, payload) => {
    if (path === 'message') {sent=payload; return {};}
    return {id:'original'};
  },
  hooks: {
    saveConversationAgent: async () => {
      references = [next]; input.value = 'Next message';
    },
    renderProject: () => {},
    reloadProjects: async () => {},
  },
});
(async () => {
  await globalThis.__simjectureTest.send();
  assert.deepEqual(sent, {project:'original',message:'Original message',knowledge_refs:[original]});
  assert.deepEqual(cleared, {project:'original',items:[original]});
  assert.deepEqual(references, [next]);
  assert.equal(input.value,'Next message');
})().catch(e => {console.error(e);process.exitCode=1;});
"""
    )


@pytest.mark.parametrize(
    "saved,expected", [(None, "dark"), ("invalid", "dark"), ("light", "light")]
)
def test_shared_theme_respects_system_and_explicit_choice(saved, expected):
    run_js(
        """
const assert = require('node:assert/strict');
let onSystemChange;
let prevented = false, focused = false;
const document = {documentElement:{dataset:{},classList:{toggle(){}}},
 addEventListener(name, cb) {cb();},
 querySelector() {return {addEventListener(name, cb) {cb({preventDefault(){prevented=true;}});}};},
 getElementById() {return {focus(){focused=true;}};}};
const window = {dispatchEvent(){}};
const matchMedia = () => ({matches:true,addEventListener(name,cb){onSystemChange=cb;}});
"""
        + f"const localStorage = {{getItem:()=>{json.dumps(saved)},setItem(){{}}}};\n"
        + (STATIC / "workspace-theme.js").read_text()
        + f"""
assert.equal(document.documentElement.dataset.theme,{json.dumps(expected)});
assert.ok(prevented && focused);
window.WorkspaceTheme.set('dark');
onSystemChange();
assert.equal(document.documentElement.dataset.theme,'dark');
window.WorkspaceTheme.set('invalid');
assert.equal(document.documentElement.dataset.theme,'dark');
"""
    )


def test_connection_failure_replaces_pending_status():
    run_js(
        load_bundle("workspace.js")
        + """
const assert = require('node:assert/strict');
const elements = new Map();
const $ = id => {
 if(!elements.has(id)) elements.set(id,{value:''});
 return elements.get(id);
};
globalThis.SimjectureI18n = {text(node, key, params) {node.message = [key, params];}};
const state = {};
let pending;
globalThis.__simjectureTest.configure({
  state,
  $,
  action: (button, fn) => {pending=fn();},
  api: async () => {throw Error('Connection lost');},
});
(async () => {
 globalThis.__simjectureTest.submitSettingsForm({preventDefault(){}});
 assert.deepEqual($('connection-result').message,['ui.saving-api-connection', undefined]);
 await assert.rejects(pending,/Connection lost/);
 assert.deepEqual($('connection-result').message,
   ['ui.connection-not-saved', {p0:'Connection lost'}]);
})().catch(e => {console.error(e);process.exitCode=1;});
"""
    )


class Elements(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.elements = []
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        self.elements.append((tag, dict(attrs)))


@pytest.mark.parametrize("name", ["workspace.html", "index.html"])
def test_shared_assets_dialog_names_and_keyboard_entry(name):
    parser = Elements((STATIC / name).read_text())
    ids = {attrs["id"] for _, attrs in parser.elements if "id" in attrs}
    for tag, attrs in parser.elements:
        if tag == "dialog":
            assert attrs.get("aria-label") or attrs.get("aria-labelledby") in ids
    expected_css = (
        "/assets/workspace-bundle.css" if name == "workspace.html" else "/assets/monitor-bundle.css"
    )
    assert any(attrs.get("href") == expected_css for _, attrs in parser.elements)
    assert ".brand-logo" in (STATIC / expected_css.removeprefix("/assets/")).read_text()
    assert any(attrs.get("src") == "/assets/workspace-theme.js" for _, attrs in parser.elements)
    assert any(
        attrs.get("id") == "main-content" and attrs.get("tabindex") == "-1"
        for _, attrs in parser.elements
    )


def test_repeated_action_is_ignored_while_pending():
    run_js(
        load_bundle("workspace.js")
        + """
const assert = require('node:assert/strict');
const state = {readonly:false};
globalThis.__simjectureTest.configure({ state, toast: () => {} });
const { action } = globalThis.__simjectureTest;
(async () => {
 const button = {disabled:false};
 let complete, calls = 0;
 const fn = () => {calls++;return new Promise(resolve=>complete=resolve);};
 const pending = action(button, fn);
 await action(button, fn);
 assert.equal(calls,1);
 assert.equal(button.disabled,true);
 complete();await pending;
 assert.equal(button.disabled,false);
 await action(button,async()=>{throw Error('Offline');});
 assert.equal(button.disabled,false);
 state.project = {running:true};
 const sendButton = {id:'send-message',disabled:false};
 await action(sendButton,async()=>{});
 assert.equal(sendButton.disabled,true);
})().catch(e => {console.error(e);process.exitCode=1;});
"""
    )


def test_new_shared_assets_are_served_with_existing_csp(tmp_path):
    import threading

    import httpx

    from conjecture_solver.web.application import SimjectureWebApplication
    from conjecture_solver.web.server import create_server

    app = SimjectureWebApplication(runs_root=tmp_path, scan_roots=(tmp_path,))
    server = create_server(app, port=0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with httpx.Client(
            base_url=f"http://127.0.0.1:{server.server_port}", trust_env=False
        ) as client:
            for path in [
                "/", "/monitor", "/assets/interface.css", "/assets/workspace-theme.js",
                "/assets/study-navigation.js",
            ]:
                response = client.get(path)
                assert response.status_code == 200
                assert "script-src 'self'" in response.headers["content-security-policy"]
            assert "--ui-radius" in client.get("/assets/interface.css").text
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


@pytest.mark.parametrize("destination", ["newer-project", "home"])
def test_slow_project_response_does_not_override_newer_navigation(destination):
    run_js(
        load_bundle("workspace.js")
        + """
const assert = require('node:assert/strict');
globalThis.window = {StudyNavigation:{selected:()=>null}};
const state = {project:null,projectRequest:0,projectFetchSeq:0,mode:'interactive'};
const pending = new Map();
let finishAgentWrite;
const agentWrite = new Promise(resolve => { finishAgentWrite = resolve; });
let rendered = [];
globalThis.__simjectureTest.configure({
  state,
  $: () => ({}),
  api: path => new Promise(resolve=>pending.set(path,resolve)),
  hooks: {
    getAgentWrite: () => agentWrite,
    renderProject: () => rendered.push(state.project.id),
    view: () => {},
    syncInspectorMode: () => {},
    renderProjects: () => {},
    renderAgent: async () => {},
    resetReviewControls: () => {},
  },
});
const { openProject } = globalThis.__simjectureTest;
"""
        + f"const destination = {json.dumps(destination)};\n"
        + """
(async () => {
 const first = openProject('first');
 assert.equal(pending.size,0);
 finishAgentWrite();
 await Promise.resolve();
 assert.ok(pending.has('project?id=first'));
 if (destination === 'newer-project') {
   const second = openProject('second');
   await Promise.resolve();
   pending.get('project?id=second')({id:'second'});
   assert.equal(await second,true);
 } else {
   state.projectRequest++;
 }
 pending.get('project?id=first')({id:'first'});
 assert.equal(await first,false);
 assert.equal(state.project?.id,destination === 'newer-project' ? 'second' : undefined);
 assert.deepEqual(rendered,destination === 'newer-project' ? ['second'] : []);
})().catch(e => {console.error(e);process.exitCode=1;});
"""
    )


@pytest.mark.parametrize("interrupt", ["agent", "creation", "none"])
def test_first_request_respects_navigation_interruptions(interrupt):
    run_js(
        load_bundle("workspace.js")
        + """
const assert = require('node:assert/strict');
const elements = new Map();
const $ = id => {
 if(!elements.has(id)) elements.set(id,{value:'original request'});
 return elements.get(id);
};
const state = {projectRequest:0};
let pending, created=0, opened=0, sent=0;
"""
        + f"const interrupt = {json.dumps(interrupt)};\n"
        + """
globalThis.__simjectureTest.configure({
  state,
  $,
  action: (button, fn) => {pending=fn();},
  api: async () => {
    created++;
    if(interrupt === 'creation') state.projectRequest++;
    return {id:'new'};
  },
  hooks: {
    saveConversationAgent: async () => {
      if(interrupt === 'agent') state.projectRequest++;
      return {};
    },
    mode: () => {},
    reloadProjects: async () => {},
    openProject: async () => {opened++;return true;},
    send: async () => {sent++;},
  },
});
(async () => {
 globalThis.__simjectureTest.submitQuickStart({preventDefault(){},submitter:{}});
 await pending;
 assert.equal(created,interrupt === 'agent' ? 0 : 1);
 assert.equal(opened,interrupt === 'none' ? 1 : 0);
 assert.equal(sent,interrupt === 'none' ? 1 : 0);
 assert.equal($('first-request').value,interrupt === 'none' ? '' : 'original request');
})().catch(e => {console.error(e);process.exitCode=1;});
"""
    )
