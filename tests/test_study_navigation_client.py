"""Run the shared study navigation state machine without browser or provider access."""

import json

import pytest

from tests.test_gui_workflows import STATIC, load_bundle, run_js

DOM = """
const assert = require('node:assert/strict');
class Element {
  constructor(tag) {
    this.tagName = tag;
    this.children = [];
    this.attributes = {};
    this.dataset = {};
    this.classList = {toggle() {}};
  }
  append(...children) { this.children.push(...children); }
  replaceChildren(...children) { this.children = children; }
  setAttribute(name, value) { this.attributes[name] = value; }
  getAttribute(name) { return this.attributes[name] ?? null; }
  remove() { this.removed = true; }
  querySelector() { return null; }
  querySelectorAll() { return []; }
}
const document = {createElement: tag => new Element(tag)};
const window = {};
globalThis.document = document;
globalThis.window = window;
"""

I18N = (
    "const _messages = JSON.parse(require('node:fs').readFileSync("
    + json.dumps(str((STATIC / "language/en.json").resolve()))
    + ", 'utf8'));\n"
    + """
const SimjectureI18n = {
  t(key, params = {}) {
    const template = _messages[key] ?? key;
    return template.replace(/\\{(\\w+)\\}/g, (match, name) =>
      Object.hasOwn(params, name) ? String(params[name] ?? '') : match);
  },
  live(render) {
    const value = () => String(render() ?? '');
    return { __uiMessage: true, toString: value, toJSON: value };
  },
  message(key, params = {}) { return SimjectureI18n.live(() => SimjectureI18n.t(key, params)); },
  known(key, value) { return _messages[key] === value ? SimjectureI18n.t(key) : value; },
  knownPrefix(key, value) { return value; },
  label(value, fallback = String(value ?? '')) { return fallback; },
  content(node, value) { node.textContent = String(value ?? ''); return node; },
  bindText(node, render) { node.textContent = String(render() ?? ''); return node; },
  text(node, key, params = {}) {
    return SimjectureI18n.bindText(node, () => SimjectureI18n.t(key, params));
  },
  attribute(node, name, render) {
    const result = render();
    if (result == null) return node;
    const value = String(result);
    node.setAttribute?.(name, value);
    if (name === 'title') node.title = value;
    return node;
  },
  apply() {},
  getLanguage() { return 'en'; },
};
globalThis.SimjectureI18n = SimjectureI18n;
if (typeof window === 'object') window.SimjectureI18n = SimjectureI18n;
"""
)

DOM += I18N


def navigation_source():
    return (STATIC / "study-navigation.js").read_text()


def test_navigation_urls_round_trip_exact_ids_without_extra_parameters():
    run_js(
        DOM
        + navigation_source()
        + """
const project = 'owner & name', campaign = 'campaign?#/=', turn = 'review & turn';
const route = new URL(window.StudyNavigation.workspace(project, campaign,
  'interactive', {turn}), 'http://localhost');
const params = new URLSearchParams(route.hash.slice(1));
assert.equal(route.pathname, '/workspace');
assert.equal(params.get('project'), project);
assert.equal(params.get('study'), campaign);
assert.equal(params.get('view'), 'interactive');
assert.equal(params.get('turn'), turn);
assert.equal([...params].length, 4);
const evidence = new URL(window.StudyNavigation.evidence(campaign), 'http://localhost');
assert.equal(evidence.pathname, '/monitor');
assert.deepEqual([...evidence.searchParams], [['campaign', campaign]]);
"""
    )


@pytest.mark.parametrize("page", ["conversation", "study", "evidence"])
def test_owned_navigation_has_one_current_step_and_keeps_study_on_return(page):
    run_js(
        DOM
        + navigation_source()
        + f"const page = {json.dumps(page)};\n"
        + """
const container = new Element('nav');
window.StudyNavigation.render(container,
  {project:'owner', campaign:'older-study', page, title:'Original question'});
const links = container.children[0].children.map(item => item.children[0]);
assert.deepEqual(links.map(link => link.textContent),
  ['Conversation', 'Study', 'Evidence & review']);
assert.equal(links.filter(link => link.attributes['aria-current'] === 'page').length, 1);
assert.equal(links[['conversation','study','evidence'].indexOf(page)].tagName, 'span');
for (const [index, link] of links.entries()) {
  if (index < 2 && link.href) {
    const params = new URLSearchParams(new URL(link.href, 'http://localhost').hash.slice(1));
    assert.equal(params.get('project'), 'owner');
    assert.equal(params.get('study'), 'older-study');
  }
}
assert.equal(links[1].title, 'Original question');
window.StudyNavigation.render(container, {project:'owner', campaign:'newer-study', page});
assert.equal(container.children.length, 1, 're-render must replace, not duplicate the trail');
"""
    )


def test_standalone_evidence_does_not_invent_an_owning_conversation():
    run_js(
        DOM
        + navigation_source()
        + """
const container = new Element('nav');
window.StudyNavigation.render(container, {project:null, campaign:'cli-study', page:'evidence'});
const links = container.children[0].children.map(item => item.children[0]);
assert.deepEqual(links.map(link => link.textContent),
  ['Workspace', 'Standalone study', 'Evidence & review']);
assert.equal(links[0].href, '/workspace');
assert.equal(links[1].tagName, 'span');
assert.equal(links[1].href, undefined);
assert.equal(links[2].attributes['aria-current'], 'page');
window.StudyNavigation.render(container, {project:'new-conversation', campaign:null,
  page:'conversation'});
const unavailable = container.children[0].children[2].children[0];
assert.equal(unavailable.tagName, 'span');
assert.equal(unavailable.href, undefined);
assert.match(unavailable.title, /after a study is started/);
"""
    )


def test_study_selection_retains_owned_history_and_rejects_foreign_campaign():
    run_js(
        DOM
        + navigation_source()
        + """
const select = window.StudyNavigation.selected;
const project = {studies:[{campaign:'older'}, {campaign:'latest'}],
  continuation_draft:{campaign:'parent'}};
assert.equal(select(project, 'older'), 'older');
assert.equal(select(project, 'latest'), 'latest');
assert.equal(select(project, 'parent'), 'parent');
assert.equal(select(project, 'foreign'), 'latest');
assert.equal(select(project, null), 'latest');
assert.equal(select({studies:[], continuation_draft:{campaign:'parent'}}, null), 'parent');
assert.equal(select({studies:[]}, 'foreign'), null);
assert.equal(select(null, 'foreign'), null);
"""
    )


def test_project_links_and_mode_switches_preserve_selected_older_study():
    run_js(
        DOM
        + navigation_source()
        + load_bundle("workspace.js")
        + """
const state = {project:{id:'owner', studies:[{campaign:'older'}, {campaign:'latest'}]},
  routeStudy:'older', mode:'autonomous', view:'project', routing:false,
  studyCache:{older:{live:{experiments:[{id:'e1'}], swarm:{counts:{total:35, active:6}}}}}};
const elements = new Map();
const $ = id => {
  if (!elements.has(id)) elements.set(id, new Element('div'));
  return elements.get(id);
};
document.querySelectorAll = () => [];
let panelSetCalls = 0;
window.WorkspacePanels = {set() { panelSetCalls++; }};
const location = {hash:''};
globalThis.location = location;
let explainerCalls = 0;
globalThis.__simjectureTest.configure({
  state,
  $,
  toast: error => {throw error;},
  hooks: {
    refreshTools: async () => {},
    renderStudies: async () => {},
    showStudyExplainer: () => explainerCalls++,
  },
});
const { projectHash, mode } = globalThis.__simjectureTest;
mode('interactive');
assert.equal(explainerCalls, 0, 'Interactive must not show the study explainer');
assert.equal($('research-inspector').dataset.inspectorMode, 'interactive');
assert.equal($('inspector-tabs').hidden, false);
for (const id of [
  'study-inspector-tab',
  'study-inspector-panel',
  'study-swarm-slot',
  'study-simulations-slot',
]) {
  assert.equal($(id).hidden, true);
}
assert.equal($('study-inspector-pane').hidden, undefined);
assert.equal($('study-files-slot').hidden, undefined);
let params = new URLSearchParams(location.hash.replace(/^#/, ''));
assert.equal(params.get('view'), 'interactive');
assert.equal(params.get('study'), 'older');
mode('autonomous');
assert.equal(explainerCalls, 1, 'Autonomous study must invoke the study explainer');
assert.equal(panelSetCalls, 0, 'Entering study mode must not force-open the right bar');
assert.equal($('research-inspector').dataset.inspectorMode, 'study');
assert.equal($('inspector-tabs').hidden, false);
assert.equal($('inspector-tabs').active, 'study');
assert.equal($('inspector-tabs').attributes.active, 'study');
for (const id of [
  'study-inspector-tab',
  'study-inspector-panel',
  'study-swarm-slot',
  'study-simulations-slot',
]) {
  assert.equal($(id).hidden, false);
}
assert.equal($('swarm-count').textContent, '35');
assert.equal($('simulation-count').textContent, '1');
params = new URLSearchParams(location.hash.replace(/^#/, ''));
assert.equal(params.get('view'), 'autonomous');
assert.equal(params.get('study'), 'older');
assert.equal(state.routeStudy, 'older');
assert.equal(new URLSearchParams(projectHash('other', {view:'autonomous'})).get('study'), null);
assert.equal(new URLSearchParams(projectHash('owner', {study:'latest'})).get('study'), 'latest');
mode('interactive');
assert.equal($('inspector-tabs').active, 'files');
assert.equal($('study-inspector-tab').hidden, true);
assert.equal($('study-inspector-panel').hidden, true);
"""
    )


@pytest.mark.parametrize("outcome", ["success", "failure"])
def test_late_monitor_snapshot_cannot_replace_new_campaign_or_clear_its_pending_flag(outcome):
    run_js(
        I18N
        + load_bundle("app.js")
        + """
const assert = require('node:assert/strict');
const state = {selectedCampaign:'old', snapshotRequest:0, pollInFlight:false};
const pending = new Map(), rendered = [], sync = [], errors = [];
globalThis.__simjectureMonitorTest.configure({
  state,
  api: path => new Promise((resolve,reject) => pending.set(path,{resolve,reject})),
  renderSnapshot: () => rendered.push(state.snapshot.id),
  setSync: (...args) => sync.push(args),
  showToast: (...args) => errors.push(args),
});
const { refreshSnapshot } = globalThis.__simjectureMonitorTest;
"""
        + f"const outcome = {json.dumps(outcome)};\n"
        + """
(async () => {
 const old = refreshSnapshot(true);
 state.selectedCampaign = 'new';
 const newer = refreshSnapshot(true);
 const request = pending.get('/api/snapshot?campaign=old');
 if (outcome === 'success') request.resolve({id:'old'});
 else request.reject(Error('Old request failed'));
 await old;
 assert.equal(state.pollInFlight,true, 'old completion must not unlock a newer poll');
 assert.equal(state.snapshot, undefined);
 assert.deepEqual(rendered, []);
 assert.deepEqual(errors, []);
 assert.deepEqual(sync, []);
 pending.get('/api/snapshot?campaign=new').resolve({id:'new'});
 await newer;
 assert.equal(state.pollInFlight,false);
 assert.equal(state.snapshot.id,'new');
 assert.deepEqual(rendered,['new']);
})().catch(error => {console.error(error);process.exitCode=1;});
"""
    )


def test_monitor_history_changes_campaign_without_creating_a_history_loop():
    run_js(
        DOM
        + load_bundle("app.js")
        + """
let current = new URL('http://localhost/monitor?campaign=old&extra=kept');
const location = {};
Object.defineProperties(location, {
 href:{get:()=>current.href}, search:{get:()=>current.search}
});
const historyCalls = [];
const history = {};
for (const method of ['pushState','replaceState']) history[method] = (_,__,url) => {
 historyCalls.push([method,String(url)]); current = new URL(url,current);
};
const elements = new Map();
const get = id => {
 if (!elements.has(id)) elements.set(id,new Element('div'));
 return elements.get(id);
};
document.getElementById = get;
const ui = new Proxy({}, {get:(_,id)=>get(id)});
const state = {selectedCampaign:'old',snapshot:{id:'old'},
 expandedDetails:new Set(['stale']),executionConsoleCache:new Map([['stale',{}]]),
 executionLoads:new Set(['stale'])};
let loaded = [];
globalThis.__simjectureMonitorTest.configure({
  state,
  ui,
  document,
  location,
  history,
  loadGraphPositions: () => {},
  resetRenderSignatures: () => {},
  setSync: () => {},
  refreshSnapshot: async () => loaded.push(state.selectedCampaign),
});
const { selectCampaign } = globalThis.__simjectureMonitorTest;
(async () => {
 await selectCampaign('new');
 assert.equal(current.searchParams.get('campaign'),'new');
 assert.equal(current.searchParams.get('extra'),'kept');
 assert.equal(historyCalls.length,1);
 assert.equal(historyCalls[0][0],'pushState');
 assert.equal(ui['campaign-select'].value,'new');
 assert.equal(ui.dashboard.hidden,true);
 assert.equal(get('study-navigation').hidden,true);
 assert.equal(get('continue-study-link').hidden,true);
 assert.equal(get('conversation-return').href,'/workspace');
 assert.equal(state.expandedDetails.size,0);
 assert.equal(state.executionConsoleCache.size,0);
 current = new URL('http://localhost/monitor?campaign=old');
 await selectCampaign('old',{history:false});
 assert.equal(state.selectedCampaign,'old');
 assert.equal(historyCalls.length,1,'popstate must not append a new history entry');
 await selectCampaign('old');
 assert.deepEqual(loaded,['new','old'],'reselecting the same campaign must be inert');
})().catch(error => {console.error(error);process.exitCode=1;});
"""
    )


@pytest.mark.parametrize("interruption", ["project", "mode", "request"])
def test_stale_study_list_response_does_not_repaint_newer_context(interruption):
    run_js(
        I18N
        + load_bundle("workspace.js")
        + """
const assert = require('node:assert/strict');
const state = {project:{id:'old',studies:[{campaign:'old'}]},
 mode:'autonomous',studyRequest:0};
let resolve;
globalThis.__simjectureTest.configure({
  state,
  api: () => new Promise(done=>resolve=done),
  $: () => {throw Error('Stale studies rendered');},
  hooks: {
    syncSelectedStudy: () => {throw Error('Stale navigation rendered');},
    syncInspectorMode: () => {throw Error('Stale inspector rendered');},
  },
});
const { renderStudies } = globalThis.__simjectureTest;
"""
        + f"const interruption = {json.dumps(interruption)};\n"
        + """
(async () => {
 const pending = renderStudies();
 if (interruption === 'project') state.project = {id:'new',studies:[]};
 if (interruption === 'mode') state.mode = 'interactive';
 if (interruption === 'request') state.studyRequest++;
 resolve({snapshot:{}});
 await pending;
 assert.equal(state.studyRevision,undefined);
})().catch(error => {console.error(error);process.exitCode=1;});
"""
    )


ACTION_DOM = """
Element.prototype.addEventListener = function(name, callback) {
 this.listeners ||= {}; this.listeners[name] = callback;
};
Element.prototype.close = function() {
 this.open = false; this.listeners?.close?.({});
};
Element.prototype.showModal = function() {this.open = true;};
Element.prototype.remove = function() {this.removed = true;};
Element.prototype.focus = function() {};
document.body = new Element('body');
document.createTextNode = text => text;
const el = (tag,text,cls) => {
 const element = new Element(tag);
 if (text !== undefined) SimjectureI18n.content(element, text);
 element.className = cls;
 return element;
};
const bytes = value => `${value} B`;
const state = {readonly:false,projectRequest:0,
 project:{id:'owner',studies:[{campaign:'parent'}]},researchAction:null};
const location = {hash:'#project=owner&view=autonomous&study=parent'};
globalThis.location = location;
let opened = [], modes = [], reloaded = 0, toasts = [];
const reloadProjects = async () => {reloaded++;};
const openProject = async id => {opened.push(id);return true;};
const mode = name => modes.push(name);
const toast = (...args) => toasts.push(args);
const renderStudies = async () => {};
const all = root => [root,...root.children.flatMap(child =>
 child instanceof Element ? all(child) : [])];
const button = (dialog,text) => all(dialog).find(item =>
 item.tagName === 'button' && item.textContent === text);
const submitEvent = dialog => ({preventDefault(){},submitter:button(dialog,'Prepare directly')});
"""


@pytest.mark.parametrize("interruption", ["hash", "project-request"])
def test_pending_continuation_preview_does_not_open_after_navigation(interruption):
    run_js(
        DOM
        + navigation_source()
        + ACTION_DOM
        + load_bundle("workspace.js")
        + """
let resolve, previews=0;
globalThis.__simjectureTest.configure({
  state,
  el,
  bytes,
  toast,
  api: () => {previews++;return new Promise(done=>resolve=done);},
  hooks: { reloadProjects, openProject, mode, renderStudies },
});
const { openResearchAction } = globalThis.__simjectureTest;
"""
        + f"const interruption = {json.dumps(interruption)};\n"
        + """
(async () => {
 const first = openResearchAction('parent','continue');
 await openResearchAction('parent','continue');
 assert.equal(previews,1,'repeated clicks must not fetch/open duplicate dialogs');
 if (interruption === 'hash') location.hash = '#home';
 else state.projectRequest++;
 resolve({files:[]}); await first;
 assert.equal(document.body.children.length,0);
 assert.equal(state.researchAction,null);
 assert.deepEqual(opened,[]);
})().catch(error => {console.error(error);process.exitCode=1;});
"""
    )


@pytest.mark.parametrize("dismissal", ["cancel", "escape"])
def test_cancelled_continuation_is_mutation_free_and_can_be_reopened(dismissal):
    run_js(
        DOM
        + navigation_source()
        + ACTION_DOM
        + load_bundle("workspace.js")
        + """
const calls = [];
globalThis.__simjectureTest.configure({
  state,
  el,
  bytes,
  toast,
  api: async (path,payload) => {calls.push([path,payload]);return {files:[]};},
  hooks: { reloadProjects, openProject, mode, renderStudies },
});
const { openResearchAction } = globalThis.__simjectureTest;
"""
        + f"const dismissal = {json.dumps(dismissal)};\n"
        + """
(async () => {
 await openResearchAction('parent','continue');
 const dialog = state.researchAction.dialog;
 if (dismissal === 'cancel') button(dialog,'Cancel').onclick();
 else {
   let prevented=false;
   dialog.listeners.cancel({preventDefault(){prevented=true;}});
   assert.equal(prevented,false);
   dialog.close();
 }
 assert.equal(state.researchAction,null);
 assert.equal(dialog.removed,true);
 await dialog.children[0].onsubmit(submitEvent(dialog));
 assert.equal(calls.length,1,'a closed dialog must not submit');
 await openResearchAction('parent','continue');
 assert.notEqual(state.researchAction.dialog,dialog);
 assert.equal(calls.length,2);
 assert.ok(calls.every(([path])=>path.startsWith('continuation-preview?')));
})().catch(error => {console.error(error);process.exitCode=1;});
"""
    )


@pytest.mark.parametrize("destination", ["new-study", "return-to-original"])
def test_departed_preview_does_not_block_new_action_or_reopen_on_same_route(destination):
    run_js(
        DOM
        + navigation_source()
        + ACTION_DOM
        + load_bundle("workspace.js")
        + f"const destination = {json.dumps(destination)};\n"
        + """
state.project.studies.push({campaign:'next'});
state.mode = 'autonomous';
state.routing = false;
const originalRoute = location.hash;
document.getElementById = () => null;
globalThis.history = {replaceState() {throw Error('Unexpected route normalization');}};
let resolveOriginal;
const previews = [];
globalThis.__simjectureTest.configure({
  state,
  el,
  bytes,
  toast,
  api: async path => {
    previews.push(path);
    if (previews.length === 1) return new Promise(resolve => {resolveOriginal=resolve;});
    return {files:[]};
  },
  hooks: { view: () => {}, reloadProjects, openProject, mode, renderStudies },
});
const { followRoute, openResearchAction } = globalThis.__simjectureTest;
(async () => {
 const original = openResearchAction('parent','continue');
 location.hash = '#project=owner&view=autonomous&study=next';
 await followRoute();
 if (destination === 'return-to-original') {
   location.hash = originalRoute;
   await followRoute();
 }
 const target = destination === 'return-to-original' ? 'parent' : 'next';
 await openResearchAction(target,'continue');
 assert.equal(previews.length,2,'a departed pending preview must not block a new action');
 const current = state.researchAction;
 assert.equal(current.dialog.open,true);
 resolveOriginal({files:[]});
 await original;
 assert.equal(state.researchAction,current,'an old reply must preserve the current action');
 const dialogs = document.body.children.filter(node => node.tagName === 'dialog' && !node.removed);
 assert.equal(dialogs.length,1,'returning to the same route must not resurrect its old dialog');
 assert.equal(dialogs[0],current.dialog);
 assert.deepEqual(opened,[]);
})().catch(error => {console.error(error);process.exitCode=1;});
"""
    )


@pytest.mark.parametrize("destination", ["owned", "foreign", "departed"])
def test_continuation_submit_captures_owner_and_ignores_duplicates_and_late_navigation(destination):
    run_js(
        DOM
        + navigation_source()
        + ACTION_DOM
        + load_bundle("workspace.js")
        + f"const destination = {json.dumps(destination)};\n"
        + """
if (destination === 'foreign') state.project = {id:'unrelated',studies:[]};
const calls = [];
let complete;
globalThis.__simjectureTest.configure({
  state,
  el,
  bytes,
  toast,
  api: async (path,payload) => {
    calls.push([path,payload]);
    if (path.startsWith('continuation-preview?')) return {files:[{path:'calculate.py',bytes:10}]};
    return new Promise(resolve=>complete=resolve);
  },
  hooks: { reloadProjects, openProject, mode, renderStudies },
});
const { openResearchAction } = globalThis.__simjectureTest;
(async () => {
 await openResearchAction('parent','continue');
 const dialog = state.researchAction.dialog, form = dialog.children[0];
 all(dialog).find(item=>item.tagName === 'textarea').value = 'Test the boundary independently';
 // Model a project refresh; the mutation must still use the captured source owner.
 state.project = {id:'later',studies:[{campaign:'parent'}]};
 const first = form.onsubmit(submitEvent(dialog));
 await form.onsubmit(submitEvent(dialog));
 assert.equal(calls.length,2,'preview and exactly one preparation request');
 const [path,payload] = calls[1];
 assert.equal(path,'prepare-continuation');
 assert.equal(payload.campaign,'parent');
 assert.equal(payload.project,destination === 'foreign' ? null : 'owner');
 assert.deepEqual(payload.files,['calculate.py']);
 assert.equal(payload.guidance,'Test the boundary independently');
 assert.equal(button(dialog,'Cancel').disabled,true);
 let prevented=false;
 dialog.listeners.cancel({preventDefault(){prevented=true;}});
 assert.equal(prevented,true,'Escape must not imply cancellation of an in-flight mutation');
 if (destination === 'departed') {
   location.hash='#home'; state.projectRequest++; dialog.close();
 }
 complete({project:'owner',view:'autonomous',message:'Prepared'});
 await first;
 assert.equal(reloaded,1);
 assert.deepEqual(opened,destination === 'departed' ? [] : ['owner']);
 assert.deepEqual(modes,destination === 'departed' ? [] : ['autonomous']);
 assert.equal(state.researchAction,null);
})().catch(error => {console.error(error);process.exitCode=1;});
"""
    )


@pytest.mark.parametrize("owned", [True, False])
@pytest.mark.parametrize("readonly", [True, False])
def test_monitor_return_and_action_links_use_server_ownership_and_respect_readonly(owned, readonly):
    run_js(
        DOM
        + navigation_source()
        + (STATIC / "study-budget.js").read_text()
        + load_bundle("app.js")
        + f"const owned={json.dumps(owned)}, readonly={json.dumps(readonly)};\n"
        + """
const elements = new Map();
document.getElementById = id => {
 if (!elements.has(id)) elements.set(id,new Element('div'));
 return elements.get(id);
};
const ui = new Proxy({}, {get:(_,id)=>document.getElementById(id)});
const location = {href:'http://localhost/monitor?campaign=parent'};
const context = owned ? {project_id:'owner',project_name:'Original conversation'} : null;
const data = {workspace_context:context, display_name:'Original study',
 engine:{mode:'minimal',status:'running',remaining_seconds:600}};
const state = {selectedCampaign:'parent',allowMutations:!readonly,snapshot:data};
globalThis.__simjectureMonitorTest.configure({ state, ui, document, window, location });
const { renderStudyNavigation, renderControls } = globalThis.__simjectureMonitorTest;
renderStudyNavigation(data);
renderControls({can_pause:true,can_resume:true,can_cancel:true});
const returned = document.getElementById('conversation-return');
assert.equal(returned.textContent,owned ? 'Back to this conversation' : 'Workspace');
const target = new URL(returned.href,location.href);
const params = new URLSearchParams(target.hash.slice(1));
assert.equal(params.get('project'),owned ? 'owner' : null);
assert.equal(params.get('study'),owned ? 'parent' : null);
for (const [id,query] of [['continue-study-link','continue-study'],
 ['steer-study-link','steer-study']]) {
 const link = document.getElementById(id);
 assert.equal(link.hidden,readonly);
 const action = new URL(link.href,location.href);
 assert.equal(action.searchParams.get(query),'parent');
 const destination = new URLSearchParams(action.hash.slice(1));
 assert.equal(destination.get('project'),owned ? 'owner' : null);
 assert.equal(destination.get('study'),owned ? 'parent' : null);
}
assert.equal(ui['pause-button'].disabled,readonly);
assert.equal(ui['resume-button'].disabled,readonly);
assert.equal(ui['cancel-button'].disabled,readonly);
"""
    )


@pytest.mark.parametrize("requested", ["older", "missing", None])
def test_route_reload_recovers_and_normalizes_selected_study(requested):
    run_js(
        DOM
        + navigation_source()
        + load_bundle("workspace.js")
        + f"const requested={json.dumps(requested)};\n"
        + """
const project = {id:'owner',studies:[{campaign:'older'},{campaign:'latest'}]};
const state = {project:null,projectRequest:0,routeStudy:null,routing:false};
const location = {hash:'#project=owner&view=autonomous' +
 (requested ? '&study=' + requested : '')};
globalThis.location = location;
globalThis.history = {replaceState(_,__,hash) {location.hash=hash;}};
const opened=[], rendered=[], scrolled=[];
document.getElementById = id => ({scrollIntoView(){scrolled.push(id);}});
globalThis.__simjectureTest.configure({
  state,
  toast: error => {throw error;},
  hooks: {
    openProject: async id => {opened.push(id);state.project=project;return true;},
    view: name => {state.view=name;},
    mode: name => {state.mode=name;},
    renderStudies: async () => rendered.push(state.routeStudy),
    getMonitor: () => ({open:async()=>{throw Error('Unexpected monitor');}}),
  },
});
(async () => {
 await globalThis.__simjectureTest.followRoute();
 await new Promise(resolve=>setImmediate(resolve));
 const expected = requested === 'older' ? 'older' : 'latest';
 assert.deepEqual(opened,['owner']);
 assert.equal(state.routeStudy,expected);
 assert.equal(state.mode,'autonomous');
 assert.equal(state.routing,false);
 assert.equal(new URLSearchParams(location.hash.slice(1)).get('study'),expected);
 assert.ok(rendered.length > 0 && rendered.every(id=>id===expected));
 assert.ok(scrolled.every(id=>id===`study-${expected}`));
})().catch(error => {console.error(error);process.exitCode=1;});
"""
    )


@pytest.mark.parametrize("interruption", ["agent", "launch", "refresh", "none"])
def test_study_launch_keeps_original_project_and_does_not_reopen_departed_route(interruption):
    run_js(
        I18N
        + load_bundle("workspace.js")
        + """
const assert = require('node:assert/strict');
const state = {project:{id:'owner',brief:{},studies:[]},projectRequest:0,
 briefDirty:false,launchKey:null};
const location = {hash:'#project=owner&view=autonomous'};
globalThis.location = location;
let renders=0, studies=0, modes=[], toasts=[], calls=[];
const leave = () => {
 state.project={id:'newer',studies:[]};state.projectRequest++;location.hash='#home';
};
"""
        + f"const interruption={json.dumps(interruption)};\n"
        + """
globalThis.__simjectureTest.configure({
  state,
  hosted: false,
  $: () => ({value:'fixture'}),
  toast: message => toasts.push(message),
  api: async (path,payload) => {
    calls.push([path,payload]);
    if(path === 'launch') {
      if(interruption === 'launch') leave();
      return {campaign:'launched'};
    }
    if(interruption === 'refresh') leave();
    return {id:'owner',studies:[{campaign:'launched'}]};
  },
  hooks: {
    saveConversationAgent: async () => {if(interruption === 'agent') leave();},
    saveBrief: async () => {throw Error('Unexpected brief save');},
    renderProject: () => {renders++;},
    renderStudies: async () => {studies++;},
    mode: name => modes.push(name),
  },
});
(async () => {
 await globalThis.__simjectureTest.launchStudy();
 if (interruption === 'agent') assert.deepEqual(calls,[]);
 else {
   assert.equal(calls[0][0],'launch');
   assert.equal(calls[0][1].project,'owner');
   assert.equal(calls[1][0],'project?id=owner');
 }
 const stayed = interruption === 'none';
 assert.equal(state.project.id,stayed ? 'owner' : 'newer');
 assert.equal(state.routeStudy,stayed ? 'launched' : undefined);
 assert.equal(renders,stayed ? 1 : 0);
 assert.equal(studies,stayed ? 1 : 0);
 assert.deepEqual(modes,stayed ? ['autonomous'] : []);
 assert.equal(toasts.length,stayed ? 1 : 0);
})().catch(error => {console.error(error);process.exitCode=1;});
"""
    )
