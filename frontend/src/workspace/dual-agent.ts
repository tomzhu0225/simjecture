import type { ModelsResponse } from "./agent-picker.ts";
import { api, ws } from "./state.ts";

type Conversation = {
  id: string;
  created_at?: unknown;
  readonly?: boolean;
  showcase?: unknown;
};
type EffortPicker = (select: HTMLSelectElement, backend: string, desired: string) => string;

export let dualAgent: ReturnType<typeof createPicker> | undefined;

export function initDualAgent(localEffort: EffortPicker): void {
  dualAgent = createPicker(localEffort);
}

function createPicker(localEffort: EffortPicker) {
  const workspace = new URLSearchParams(location.search).get("workspace") || "personal";
  const prefix = "simjecture.dual_agent.v2." + encodeURIComponent(workspace) + ".";
  // A deleted conversation's slug can be reused, even on the same day.
  const keyFor = (project?: Conversation | null) => project?.id
    ? prefix + encodeURIComponent(project.id) + ":" + (project.created_at ?? "")
    : null;

  const slots = ["1", "2"] as const;
  const preferenceLimit = Number($("dual-preference-1")?.getAttribute("maxlength")) || 2000;
  const nativeSizing = CSS.supports("field-sizing", "content");

  function preferenceText(value: unknown) {
    if (typeof value !== "string") return "";
    if (value.length <= preferenceLimit) return value;
    // Stored settings and programmatic edits can bypass the browser's maxlength.
    return value.slice(0, preferenceLimit).replace(/[\uD800-\uDBFF]$/, "");
  }

  function fitPreference(field: HTMLTextAreaElement) {
    if (nativeSizing) return;
    requestAnimationFrame(() => {
      if (!field.offsetWidth) return;
      field.style.height = "auto";
      // scrollHeight excludes the border. CSS limits the resulting box to 108px.
      field.style.height = (field.scrollHeight + field.offsetHeight - field.clientHeight) + "px";
    });
  }

  const defaultConfig = () => ({
    enabled: false,
    preferences: { "1": "", "2": "" },
    agent2: { backend: "", model: "", effort: "", swarm_mode: "off" },
    mode: "adversarial",
    adversarial: { first: "1", rounds: 2 },
    parallel: { judge: "2" },
    pipeline: { frontend: "1", backend: "2", review: "1" },
  });

  type Selection = ReturnType<typeof defaultConfig>;

  function normalize(value?: Selection | null): Selection {
    const result = defaultConfig();
    if (!value) return result;
    result.enabled = value.enabled === true;
    if (["adversarial", "parallel_judge", "pipeline"].includes(value?.mode)) result.mode = value.mode;
    result.agent2 = { ...result.agent2, ...value.agent2 };
    result.adversarial = { ...result.adversarial, ...value.adversarial };
    result.parallel = { ...result.parallel, ...value.parallel };
    result.pipeline = { ...result.pipeline, ...value.pipeline };
    for (const slot of slots) {
      result.preferences[slot] = preferenceText(value?.preferences?.[slot]);
    }
    if (result.agent2.backend === "agy") result.agent2.effort = "";
    return result;
  }

  // If storage is unavailable, keep the state isolated for this page's lifetime.
  const unsaved = new Map<string, Selection>();
  function read(key: string): Selection | null | undefined {
    if (unsaved.has(key)) return unsaved.get(key);
    try { return JSON.parse(localStorage.getItem(key) || "null"); } catch { return null; }
  }
  function write(key: string, value: Selection) {
    try {
      localStorage.setItem(key, JSON.stringify(value));
      unsaved.delete(key);
    } catch {
      unsaved.set(key, normalize(value));
    }
  }
  // v1 had no conversation ID. Keep the selections, never inherit the opt-in.
  const legacy = normalize(workspace === "personal" ? read("simjecture.dual_agent.v1") : null);
  legacy.enabled = false;
  let draft = normalize(legacy);
  let activeKey: string | null = null;
  let cfg = draft;
  let scope = "home";

  function saveConfig() {
    if (activeKey) write(activeKey, cfg);
    else draft = cfg;
  }

  function activate(project?: Conversation | null) {
    const key = keyFor(project);
    if (key === activeKey) return;
    activeKey = key;
    scope = key ? "conversation" : "home";
    restore();
  }

  function restore() {
    ++modelRequest;
    routes.clear();
    cfg = activeKey ? normalize(read(activeKey) || legacy) : draft;
    applyUIState();
    if (cfg.enabled) syncBackendsFromAgent1();
  }

  function snapshot(project?: Conversation | null) {
    const key = keyFor(project);
    if (!key) return normalize(draft);
    return normalize(key === activeKey ? cfg : read(key) || legacy);
  }

  function commitDraft(project: Conversation, selection: Selection) {
    const key = keyFor(project);
    if (!key) return;
    write(key, selection);
    draft = normalize(legacy);
    if (!activeKey || activeKey === key) restore();
  }

  function applyToAll(projects: Conversation[], selection: Selection) {
    let refresh = false;
    let persisted = true;
    for (const project of projects) {
      const key = keyFor(project);
      if (!key || project.readonly || project.showcase) continue;
      // Turning off collaboration should not erase other conversations' choices.
      let next = selection;
      if (!selection.enabled) {
        next = snapshot(project);
        if (!next.enabled && !unsaved.has(key)) continue;
        next.enabled = false;
      }
      write(key, next);
      if (unsaved.has(key)) persisted = false;
      if (key === activeKey && JSON.stringify(cfg) !== JSON.stringify(next)) refresh = true;
    }
    if (refresh) restore();
    return persisted;
  }

  window.addEventListener("storage", event => {
    if (activeKey && (event.key === activeKey || event.key === null)) {
      unsaved.delete(activeKey);
      restore();
    }
  });

  function $<T extends HTMLElement = HTMLElement>(id: string): T {
    if (id === "conversation-backend") id = scope + "-backend";
    return document.getElementById(id) as T;
  }

  const agentName = (slot: string) => slot === "1"
    ? SimjectureI18n.t("workspace.dual.agent1")
    : SimjectureI18n.t("workspace.dual.agent2");

  function span(className: string, text = "") {
    const el = document.createElement("span");
    el.className = className;
    el.textContent = text;
    return el;
  }

  function badge(agent: string) {
    const number = span("dual-number", agent);
    number.classList.add("dual-number-" + agent);
    return number;
  }

  // Each step keeps its agent and action together, even when a long flow wraps.
  function diagram(id: string, steps: string[][]) {
    const el = $("dual-diagram-" + id);
    const labels: string[] = [];
    const nodes = steps.map(([agent, action], index) => {
      const step = span("dual-step");
      if (index) step.append(span("dual-arrow", "→"));
      if (agent === "both") {
        step.append(badge("1"), span("dual-parallel", "∥"), badge("2"));
        labels.push(agentName("1") + ", " + agentName("2") + " " + SimjectureI18n.t(action));
      } else {
        step.append(badge(agent));
        labels.push(agentName(agent) + " " + SimjectureI18n.t(action));
      }
      step.append(SimjectureI18n.t(action));
      return step;
    });
    el.replaceChildren(...nodes);
    el.setAttribute("role", "img");
    el.setAttribute("aria-label", labels.join(" → "));
  }

  function updateKey() {
    if (!cfg.enabled) return;
    const backends = [$<HTMLSelectElement>("conversation-backend").value, $<HTMLSelectElement>("conversation-backend-2").value];
    const models = [$<HTMLSelectElement>(scope + "-model"), $<HTMLSelectElement>("conversation-model-2")];
    const ids = models.map((select, i) => {
      if (select.value !== "__custom__") return select.value;
      const input = i ? "custom-model-2" : scope === "home" ? "home-custom-model" : "custom-model";
      return $<HTMLInputElement>(input).value.trim();
    });
    const names = models.map((select, i) => {
      if (!ids[i]) return SimjectureI18n.t("workspace.dual.defaultModel");
      return select.value === "__custom__" ? ids[i] : (select.selectedOptions[0]?.text || ids[i]);
    });
    // When both agents use the same provider, keep model variants visible.
    // Keep the suffix of long names (e.g. "(High)") even in a narrow picker.
    const labels = names[0] === names[1] && ids[0] !== ids[1] ? ids : names;
    const brief = labels.map(s => s.length > 18 ? s.slice(0, 8) + "…" + s.slice(-8) : s);
    const sameBackend = backends[0] === backends[1];
    document.querySelector(".dual-preferences")?.classList.toggle("same-backend", sameBackend);
    $("dual-agent-key").replaceChildren(...backends.map((value, i) => {
      const agent = String(i + 1);
      const backend = value === "builtin" ? "API" : value || agentName(agent);
      const model = brief[0] === brief[1] && labels[0] !== labels[1] ? labels[i] : brief[i];
      const displayName = sameBackend && model ? model : backend;
      const item = span("dual-key-item");
      item.title = backend + " · " + (ids[i] || SimjectureI18n.t("workspace.dual.defaultModel"));
      item.append(badge(agent), displayName);
      const label = $<HTMLLabelElement>("dual-preference-label-" + agent);
      if (label) {
        label.replaceChildren(badge(agent), span("dual-provider", displayName));
        label.title = item.title;
        label.control?.setAttribute("aria-label", agentName(agent) + " · " + item.title);
      }
      return item;
    }));
  }

  function updateDiagrams() {
    const selection = payloadFor(cfg);
    if (!selection) return;
    updateKey();

    const { first, rounds } = selection.adversarial;
    const second = first === "1" ? "2" : "1";
    const steps = [[first, "workspace.dual.draft"]];
    for (let i = 1; i <= rounds; i++) {
      const review = i === rounds ? "workspace.dual.finalReview" : "workspace.dual.review";
      steps.push(i % 2 ? [second, review] : [first, "workspace.dual.revise"]);
    }
    diagram("adversarial", steps);
    for (const option of $<HTMLSelectElement>("dual-adv-rounds").options) {
      const count = Number(option.value);
      option.textContent = SimjectureI18n.t("workspace.dual.roundChoice", { count, agent: count % 2 ? second : first });
    }
    diagram("parallel", [["both", "workspace.dual.independent"], [selection.parallel.judge, "workspace.dual.judge"]]);
    const { frontend, backend, review } = selection.pipeline;
    diagram("pipeline", [[frontend, "workspace.dual.plan"], [backend, "workspace.dual.run"], [review, "workspace.dual.verify"]]);
  }

  function modelOption(key: string, value: string) {
    const option = new Option("", value);
    SimjectureI18n.text(option, key);
    return option;
  }

  const catalogs = new Map<string, ModelsResponse & { time: number }>();
  const routes = new Map<string, {model: string; effort: string}>();

  function syncAgentOptions() {
    const agent = cfg.agent2;
    const effort = $<HTMLSelectElement>("conversation-effort-2");
    agent.effort = localEffort(effort, agent.backend, agent.effort);
    const swarm = $<HTMLSelectElement>("conversation-swarm-2");
    const source = $<HTMLSelectElement>(scope + "-swarm") || $<HTMLSelectElement>("conversation-swarm");
    if (source) swarm.disabled = source.disabled;
    swarm.value = agent.swarm_mode;
    if (!swarm.value) agent.swarm_mode = swarm.value = "off";
  }

  function selectBackend(backend: string, persist = true) {
    const agent = cfg.agent2;
    if (backend !== agent.backend) {
      if (agent.backend) routes.set(agent.backend, {model: agent.model, effort: agent.effort});
      const saved = routes.get(backend);
      agent.backend = backend;
      agent.model = saved?.model || "";
      agent.effort = saved?.effort || "";
    }
    syncAgentOptions();
    if (persist) saveConfig();
    populateModelsForBackend2();
    updateDiagrams();
  }

  let modelRequest = 0;
  async function populateModelsForBackend2() {
    const backendSel = $<HTMLSelectElement>("conversation-backend-2");
    const modelSel = $<HTMLSelectElement>("conversation-model-2");
    const customWrap = $("custom-model-control-2");
    const customInput = $<HTMLInputElement>("custom-model-2");
    if (!backendSel || !modelSel) return;

    const backendId = backendSel.value;
    if (!backendId || !cfg.enabled) return;
    const request = ++modelRequest;
    const status = $("dual-model-status");
    const retry = $("dual-model-retry");
    retry.hidden = true;
    SimjectureI18n.content(status, "");
    modelSel.disabled = false;
    if (customInput) customInput.value = "";
    if (customWrap) customWrap.hidden = true;
    let catalog = catalogs.get(backendId);
    if (!catalog || Date.now() - catalog.time > 300000) {
      // Keep existing choices usable while the CLI refreshes its catalogue.
      const primary = $<HTMLSelectElement>(scope + "-model");
      const options = catalog ? catalog.models.map(m => new Option(m.name || m.id, m.id))
        : primary && $<HTMLSelectElement>("conversation-backend").value === backendId
          ? Array.from(primary.options).filter(o => o.value && o.value !== "__custom__" && !o.disabled)
            .map(o => new Option(o.text, o.value)) : [];
      const saved = cfg.agent2.model;
      if (saved && !options.some(o => o.value === saved)) options.unshift(new Option(saved, saved));
      modelSel.replaceChildren(modelOption("workspace.dual.defaultModel", ""), ...options, modelOption("workspace.dual.customModel", "__custom__"));
      modelSel.value = saved || "";
      SimjectureI18n.text(status, "workspace.dual.reading");
      retry.hidden = false;
      try {
        const fresh = await api<ModelsResponse>("models", { backend: backendId });
        if (request !== modelRequest || backendId !== backendSel.value) return;
        if (!fresh?.models?.length) throw Error("empty");
        catalog = { ...fresh, time: Date.now() };
        catalogs.set(backendId, catalog);
      } catch {
        if (request === modelRequest) SimjectureI18n.text(status, "workspace.dual.unavailable");
        return;
      }
      SimjectureI18n.content(status, "");
      retry.hidden = true;
      if (modelSel.value === "__custom__") return;
    }
    const models = catalog.models;
    modelSel.replaceChildren();
    if (models.length) {
      for (const m of models) {
        modelSel.add(new Option(m.name || m.id, m.id));
      }
    } else {
      modelSel.add(modelOption("workspace.dual.defaultModel", ""));
    }
    modelSel.add(modelOption("workspace.dual.customModel", "__custom__"));

    const saved = cfg.agent2.model || catalog.default || "";
    const hasSaved = Array.from(modelSel.options).some((o) => o.value === saved);
    if (saved && hasSaved) {
      modelSel.value = saved;
      if (customWrap) customWrap.hidden = saved !== "__custom__";
    } else if (saved) {
      modelSel.value = "__custom__";
      if (customWrap) customWrap.hidden = false;
      if (customInput) customInput.value = saved;
    } else {
      modelSel.selectedIndex = 0;
      if (customWrap) customWrap.hidden = true;
    }
    const model = modelSel.value === "__custom__" ? (customInput?.value.trim() || "") : modelSel.value;
    if (cfg.agent2.model !== model) {
      cfg.agent2.model = model;
      saveConfig();
    }
    updateKey();
  }

  function syncBackendsFromAgent1() {
    if (!cfg.enabled) return;
    const b1 = $<HTMLSelectElement>("conversation-backend");
    const b2 = $<HTMLSelectElement>("conversation-backend-2");
    if (!b1 || !b2 || !b1.options.length) return;

    const prev = cfg.agent2.backend;
    b2.replaceChildren();
    for (const opt of Array.from(b1.options)) {
      const cloned = new Option(opt.textContent || opt.value, opt.value);
      cloned.disabled = opt.disabled;
      b2.add(cloned);
    }

    if (prev && Array.from(b2.options).some((o) => o.value === prev && !o.disabled)) {
      b2.value = prev;
    } else {
      // Default to a different available backend than Agent 1 if possible
      const alt = Array.from(b2.options).find((o) =>
        !o.disabled && o.value !== b1.value && (o.value !== "builtin" || ws().settings.api_configured),
      );
      b2.value = alt ? alt.value : b1.value;
    }
    selectBackend(b2.value, false);
  }

  function applyUIState() {
    const toggle = $<HTMLInputElement>("conversation-dual-agent");
    const panel = $("dual-agent-panel");
    const badge = $("dual-agent-active-badge");
    if (toggle) toggle.checked = !!cfg.enabled;
    if (panel) panel.hidden = !cfg.enabled;
    if (badge) badge.hidden = !cfg.enabled;
    for (const slot of slots) {
      const field = $<HTMLTextAreaElement>("dual-preference-" + slot);
      if (field && field.value !== cfg.preferences[slot]) {
        field.value = cfg.preferences[slot];
        fitPreference(field);
      }
    }

    for (const btn of document.querySelectorAll<HTMLButtonElement>("[data-dual-mode]")) {
      const active = btn.dataset.dualMode === cfg.mode;
      btn.classList.toggle("is-active", active);
      btn.setAttribute("aria-pressed", String(active));
      $(btn.getAttribute("aria-describedby")!).hidden = !active;
      $(btn.getAttribute("aria-controls")!).hidden = !active;
    }

    syncAgentOptions();
    const advFirst = $<HTMLSelectElement>("dual-adv-first");
    if (advFirst) advFirst.value = cfg.adversarial.first || "1";
    const advRounds = $<HTMLSelectElement>("dual-adv-rounds");
    if (advRounds) advRounds.value = String(cfg.adversarial.rounds || 2);
    const parJudge = $<HTMLSelectElement>("dual-par-judge");
    if (parJudge) parJudge.value = cfg.parallel.judge || "2";
    const pipeFront = $<HTMLSelectElement>("dual-pipe-front");
    if (pipeFront) pipeFront.value = cfg.pipeline.frontend || "1";
    const pipeBack = $<HTMLSelectElement>("dual-pipe-back");
    if (pipeBack) pipeBack.value = cfg.pipeline.backend || "2";
    const pipeReview = $<HTMLSelectElement>("dual-pipe-review");
    if (pipeReview) pipeReview.value = cfg.pipeline.review || "1";

    updateDiagrams();
  }

  function getPayload(project?: Conversation | null) {
    return payloadFor(project === undefined ? cfg : snapshot(project));
  }

  function payloadFor(cfg: Selection) {
    if (!cfg.enabled) return null;
    const preferences: Record<string, string> = {};
    for (const slot of slots) {
      const text = cfg.preferences[slot].trim();
      if (text) preferences[slot] = text;
    }
    return {
      enabled: true,
      ...(Object.keys(preferences).length ? { preferences } : {}),
      agent2: {
        backend: cfg.agent2.backend || "",
        model: cfg.agent2.model || "",
        reasoning_effort: cfg.agent2.backend === "agy" ? "" : cfg.agent2.effort || "",
        swarm_mode: cfg.agent2.swarm_mode || "off",
      },
      mode: cfg.mode,
      adversarial: {
        first: cfg.adversarial.first === "2" ? "2" : "1",
        rounds: Math.max(1, Math.min(5, Number(cfg.adversarial.rounds) || 2)),
      },
      parallel: {
        judge: cfg.parallel.judge === "1" ? "1" : "2",
      },
      pipeline: {
        frontend: cfg.pipeline.frontend === "2" ? "2" : "1",
        backend: cfg.pipeline.backend === "2" ? "2" : "1",
        review: cfg.pipeline.review === "2" ? "2" : "1",
      },
    };
  }

  function init() {
    const toggle = $<HTMLInputElement>("conversation-dual-agent");
    if (!toggle) return;

    // Share the source options and translations, never the selected value.
    const swarm = $<HTMLSelectElement>("conversation-swarm-2");
    swarm.replaceChildren(...Array.from($<HTMLSelectElement>("conversation-swarm").options, o => o.cloneNode(true)));
    SimjectureI18n.apply(swarm);

    // Backend options are copies. Refresh just their text, leaving model requests
    // and the selected route untouched during a live language change.
    function translatePicker() {
      const source = $<HTMLSelectElement>("conversation-backend");
      for (const option of $<HTMLSelectElement>("conversation-backend-2").options) {
        const original = Array.from(source.options).find(o => o.value === option.value);
        if (original) option.textContent = original.textContent;
      }
      updateDiagrams();
    }
    SimjectureI18n.ready.then(translatePicker);
    window.addEventListener("simjecture-language", translatePicker);

    // Store by slot, independent of provider, role and execution order.
    for (const slot of slots) {
      const field = $<HTMLTextAreaElement>("dual-preference-" + slot);
      if (!field) continue;
      if (!nativeSizing) {
        // Also fit saved text when the popover opens or its available width changes.
        let width = 0;
        new ResizeObserver(([entry]) => {
          if (entry.contentRect.width === width) return;
          width = entry.contentRect.width;
          if (width) fitPreference(field);
        }).observe(field);
      }
      field.addEventListener("input", () => {
        const text = preferenceText(field.value);
        if (text !== field.value) field.value = text;
        cfg.preferences[slot] = text;
        saveConfig();
        fitPreference(field);
      });
    }

    toggle.addEventListener("change", () => {
      ++modelRequest;
      cfg.enabled = toggle.checked;
      if (cfg.enabled) syncBackendsFromAgent1();
      saveConfig();
      applyUIState();
      requestAnimationFrame(() => {
        window.dispatchEvent(new Event("resize"));
        if (cfg.enabled) {
          $("dual-agent-panel")?.scrollIntoView({ block: "nearest", behavior: "smooth" });
        }
      });
    });

    // Move the bound controls before the popover measures its contents.
    const control = $("dual-agent-control");
    for (const name of ["home", "conversation"]) {
      $(name + "-agent-picker")?.addEventListener("click", () => {
        const swarm = $(name === "home" ? "home-swarm-mode-control" : "swarm-mode-control");
        if (!swarm) return;
        control.hidden = ws().readonly || Boolean(name === "conversation" && ws().project?.readonly);
        swarm.after(control);
        syncBackendsFromAgent1();
        applyUIState();
      }, true);
    }
    for (const name of ["home", "conversation"]) {
      const backend = document.getElementById(name + "-backend");
      if (!backend) continue;
      const model = $(name + "-model");
      const refreshKey = () => { if (scope === name) updateKey(); };
      backend.addEventListener("change", refreshKey);
      model.addEventListener("change", refreshKey);
      $(name === "home" ? "home-custom-model" : "custom-model").addEventListener("input", refreshKey);
      // Loading the primary model list replaces the options without a change event.
      new MutationObserver(refreshKey).observe(model, { childList: true });
      new MutationObserver(() => {
        if (scope === name) syncBackendsFromAgent1();
      }).observe(backend, { childList: true });
    }

    const b2 = $<HTMLSelectElement>("conversation-backend-2");
    b2.addEventListener("change", () => selectBackend(b2.value));

    $("dual-model-retry").addEventListener("click", populateModelsForBackend2);
    const m2 = $<HTMLSelectElement>("conversation-model-2");
    const customWrap2 = $("custom-model-control-2");
    const customInput2 = $<HTMLInputElement>("custom-model-2");
    if (m2) {
      m2.addEventListener("change", () => {
        const isCustom = m2.value === "__custom__";
        if (customWrap2) customWrap2.hidden = !isCustom;
        cfg.agent2.model = isCustom ? (customInput2?.value.trim() || "") : m2.value;
        saveConfig();
        updateKey();
      });
    }
    if (customInput2) {
      customInput2.addEventListener("input", () => {
        cfg.agent2.model = customInput2.value.trim();
        saveConfig();
        updateKey();
      });
    }

    const e2 = $<HTMLSelectElement>("conversation-effort-2");
    if (e2) {
      e2.addEventListener("change", () => {
        if (e2.disabled) return;
        cfg.agent2.effort = e2.value;
        saveConfig();
      });
    }

    for (const btn of document.querySelectorAll<HTMLButtonElement>("[data-dual-mode]")) {
      btn.addEventListener("click", () => {
        cfg.mode = btn.dataset.dualMode || "adversarial";
        saveConfig();
        applyUIState();
      });
    }

    const bindSelect = (id: string, setter: (value: string) => void) => {
      const el = $<HTMLSelectElement>(id);
      if (!el) return;
      el.addEventListener("change", () => {
        setter(el.value);
        saveConfig();
        updateDiagrams();
      });
    };
    bindSelect("conversation-swarm-2", (v) => (cfg.agent2.swarm_mode = v));
    bindSelect("dual-adv-first", (v) => (cfg.adversarial.first = v));
    bindSelect("dual-adv-rounds", (v) => (cfg.adversarial.rounds = Number(v) || 2));
    bindSelect("dual-par-judge", (v) => (cfg.parallel.judge = v));
    bindSelect("dual-pipe-front", (v) => (cfg.pipeline.frontend = v));
    bindSelect("dual-pipe-back", (v) => (cfg.pipeline.backend = v));
    bindSelect("dual-pipe-review", (v) => (cfg.pipeline.review = v));

    applyUIState();
    syncBackendsFromAgent1();
  }

  init();
  const picker = { activate, snapshot, commitDraft, applyToAll, getPayload, getConfig: () => normalize(cfg) };
  Object.assign(globalThis, { WorkspaceDualAgent: { getPayload, getConfig: picker.getConfig } });
  return picker;
}
