import { dualAgent, initDualAgent } from "./dual-agent.ts";
import {
  $,
  action,
  api,
  h,
  isAbortError,
  isHosted,
  toast,
  workspaceHooks,
  ws,
  type AgentConfig,
  type AgentSelection,
} from "./state.ts";
import { schedulePrewarm } from "./projects.ts";

let agentWrite: Promise<unknown> = Promise.resolve();
let bulkAgentPending = false;
let conversationAgentSelection: AgentSelection | null = null;
const modelAbortControllers: Record<string, AbortController | null> = {
  home: null,
  conversation: null,
};

export function getAgentWrite(): Promise<unknown> {
  return agentWrite;
}

export function getConversationAgentSelection(): AgentSelection | null {
  return conversationAgentSelection;
}

export interface AgentControlRefs {
  backend: HTMLSelectElement | null;
  model: HTMLSelectElement | null;
  effort: HTMLSelectElement | null;
  swarm: HTMLSelectElement | null;
  swarmBox: HTMLElement | null;
  custom: HTMLInputElement | null;
  customBox: HTMLElement | null;
  refresh: HTMLButtonElement | null;
  note: HTMLElement | null;
}

export function agentControls(scope = "conversation"): AgentControlRefs {
  const home = scope === "home";
  return {
    backend: $<HTMLSelectElement>(home ? "home-backend" : "conversation-backend"),
    model: $<HTMLSelectElement>(home ? "home-model" : "conversation-model"),
    effort: $<HTMLSelectElement>(home ? "home-effort" : "conversation-effort"),
    swarm: $<HTMLSelectElement>(home ? "home-swarm" : "conversation-swarm"),
    swarmBox: $(home ? "home-swarm-mode-control" : "swarm-mode-control"),
    custom: $<HTMLInputElement>(home ? "home-custom-model" : "custom-model"),
    customBox: $(home ? "home-custom-model-control" : "custom-model-control"),
    refresh: $<HTMLButtonElement>(home ? "home-refresh-models" : "refresh-models"),
    note: $(home ? "home-model-note" : "model-note"),
  };
}

export function mountHomeAgent(): void {
  const source = document.querySelector<HTMLElement>(".agent-controls");
  const host = $("home-agent-host");
  if (!source || !host) return;
  const copy = source.cloneNode(true) as HTMLElement;
  copy.querySelector("#bulk-model-controls")?.remove();
  copy.querySelector("#dual-agent-control")?.remove();
  const ids: Record<string, string> = {
    "conversation-backend": "home-backend",
    "conversation-model": "home-model",
    "conversation-effort": "home-effort",
    "conversation-swarm": "home-swarm",
    "swarm-mode-control": "home-swarm-mode-control",
    "custom-model": "home-custom-model",
    "custom-model-control": "home-custom-model-control",
    "refresh-models": "home-refresh-models",
    "model-note": "home-model-note",
  };
  for (const node of copy.querySelectorAll<HTMLElement>("[id]")) {
    node.id = ids[node.id] || node.id;
  }
  for (const label of copy.querySelectorAll<HTMLLabelElement>("label[for]")) {
    label.htmlFor = ids[label.htmlFor] || label.htmlFor;
  }
  SimjectureI18n.attribute(copy, "aria-label", () =>
    SimjectureI18n.t("ui.agent-for-a-new-conversation"),
  );
  SimjectureI18n.apply(copy);
  host.append(copy);
}

const MODEL_NOTE_KEYS = [
  "workspace.modelNote.local",
  "workspace.modelNote.agy",
  "workspace.modelNote.agyError",
  "workspace.modelNote.noApi",
  "workspace.modelNote.api",
] as const;

export function localizeModelNote(note: unknown): unknown {
  if (typeof note !== "string") return note;
  return SimjectureI18n.live(() => {
    for (const key of MODEL_NOTE_KEYS) {
      const translated: string = SimjectureI18n.known(key, note);
      if (translated !== note) return translated;
    }
    return SimjectureI18n.knownPrefix("workspace.modelNote.apiListError", note);
  });
}

const EFFORT_OPTION_KEYS: ReadonlyArray<readonly [string, string]> = [
  ["", "ui.default"],
  ["low", "ui.low"],
  ["medium", "ui.medium"],
  ["high", "ui.high"],
  ["xhigh", "ui.extra-high"],
  ["max", "ui.max"],
  ["ultra", "ui.ultra"],
];

function syncEffortOptions(
  effortSelect: HTMLSelectElement,
  allowedValues: string[] | null,
  desiredValue: string,
  fallbackDefault = "",
): void {
  const allowedSet = allowedValues ? new Set(["", ...allowedValues]) : null;
  effortSelect.replaceChildren();
  for (const [val, i18nKey] of EFFORT_OPTION_KEYS) {
    if (allowedSet && !allowedSet.has(val)) continue;
    effortSelect.add(
      SimjectureI18n.bindText(new Option("", val), () =>
        SimjectureI18n.t(i18nKey),
      ) as HTMLOptionElement,
    );
  }
  const normalized = desiredValue || "";
  if (!allowedSet || allowedSet.has(normalized)) {
    effortSelect.value = normalized;
  } else if (fallbackDefault && allowedSet.has(fallbackDefault)) {
    effortSelect.value = fallbackDefault;
  } else {
    effortSelect.value = "";
  }
}

function localEffort(select: HTMLSelectElement, backend: string, desired: string): string {
  if (backend === "agy") {
    select.replaceChildren(SimjectureI18n.bindText(new Option("", ""), () =>
      SimjectureI18n.t("workspace.dual.fixedEffort"),
    ));
  } else {
    syncEffortOptions(select, null, desired);
  }
  select.disabled = backend === "agy" || ws().readonly;
  return select.value;
}

export interface ModelsResponse {
  models: Array<{ id: string; name: string }>;
  default?: string;
  note?: unknown;
  warning?: boolean;
}

export async function renderAgent(
  backend?: string,
  scope = "conversation",
): Promise<boolean | undefined> {
  const currentState = ws();
  const hostedMode = isHosted();
  const home = scope === "home";
  const p = home
    ? {
        id: "overview",
        agent: currentState.homeAgent || currentState.settings.default_agent,
        swarm_mode: currentState.homeAgent?.swarm_mode,
      }
    : currentState.project;
  if (!p) return undefined;

  const controls = agentControls(scope);
  if (!controls.backend || !controls.model || !controls.effort || !controls.custom || !controls.customBox || !controls.refresh || !controls.note) {
    return undefined;
  }
  const id = p.id;
  const request = ++currentState.modelRequests[scope];
  modelAbortControllers[scope]?.abort();
  const controller = new AbortController();
  modelAbortControllers[scope] = controller;

  const selected =
    backend || p.agent?.backend || currentState.settings.default_agent?.backend || "builtin";
  controls.backend.replaceChildren();
  for (const cli of currentState.settings.clis || []) {
    if (cli.path) {
      controls.backend.add(
        SimjectureI18n.bindText(new Option("", cli.id), () =>
          SimjectureI18n.t("ui.local-cli", { p0: cli.id }),
        ) as HTMLOptionElement,
      );
    }
  }
  controls.backend.add(
    SimjectureI18n.bindText(new Option("", "builtin"), () =>
      currentState.settings.api_configured
        ? SimjectureI18n.t("ui.compatible-api")
        : SimjectureI18n.t("ui.compatible-api-add-endpoint"),
    ) as HTMLOptionElement,
  );
  controls.backend.value = selected;
  if (!controls.backend.value) {
    controls.backend.add(
      SimjectureI18n.bindText(new Option("", selected), () =>
        SimjectureI18n.t("ui.unavailable", { p0: selected }),
      ) as HTMLOptionElement,
    );
    controls.backend.value = selected;
  }
  if (!hostedMode) localEffort(controls.effort, selected, "");
  controls.model.replaceChildren(
    SimjectureI18n.bindText(new Option("", ""), () =>
      SimjectureI18n.t("ui.loading-model-choices"),
    ) as HTMLOptionElement,
  );
  controls.model.disabled = true;
  const applyBulkBtn = $<HTMLButtonElement>("apply-bulk-model");
  if (!home && applyBulkBtn) applyBulkBtn.disabled = true;
  controls.customBox.hidden = true;
  controls.custom.value = "";
  SimjectureI18n.bindText(controls.note, () => SimjectureI18n.t("ui.reading-model-choices"));
  controls.backend.disabled = currentState.readonly || hostedMode;
  controls.custom.disabled = currentState.readonly;
  controls.refresh.disabled = currentState.readonly;

  const hostedModels = hostedMode ? currentState.hosting?.models || [] : [];
  const hostedCanChangeModel = Boolean(
    hostedMode && currentState.hosting?.permissions?.change_model && hostedModels.length > 1,
  );
  const hostedCanChangeEffort = Boolean(
    hostedMode && currentState.hosting?.permissions?.change_effort,
  );

  let choices: ModelsResponse;
  if (currentState.readonly || hostedMode) {
    const modelsList =
      hostedMode && hostedModels.length > 0
        ? hostedModels.map((m) => ({ id: m.id, name: m.name || m.id }))
        : p.agent?.model
          ? [{ id: p.agent.model, name: p.agent.model }]
          : [];
    const defaultModelId =
      p.agent?.model ||
      currentState.settings.default_agent?.model ||
      modelsList[0]?.id ||
      "";
    choices = {
      models: modelsList,
      default: defaultModelId,
      note: SimjectureI18n.live(() =>
        hostedMode
          ? hostedCanChangeModel || hostedCanChangeEffort
            ? SimjectureI18n.t("ui.hosted-model-choices-note")
            : SimjectureI18n.t("ui.provided-by-simjecture-model-settings-managed-by-the-host")
          : SimjectureI18n.t("ui.recorded-conversation-agent-read-only-session"),
      ),
    };
  } else {
    try {
      choices = await api<ModelsResponse>(
        "models",
        { backend: selected },
        { signal: controller.signal },
      );
    } catch (error) {
      if (isAbortError(error) || request !== currentState.modelRequests[scope]) return false;
      const errMsg = error instanceof Error ? error.message : String(error);
      const fallbackModel =
        (p.agent?.backend === selected ? p.agent?.model : currentState.routeMemory[selected]?.model) ||
        "";
      controls.model.replaceChildren(
        SimjectureI18n.bindText(new Option("", "__custom__"), () =>
          SimjectureI18n.t("ui.other-model"),
        ) as HTMLOptionElement,
      );
      controls.model.value = "__custom__";
      controls.model.disabled = currentState.readonly;
      controls.customBox.hidden = false;
      controls.custom.value = fallbackModel;
      controls.refresh.disabled = currentState.readonly;
      if (!home && applyBulkBtn) applyBulkBtn.disabled = controls.model.disabled || bulkAgentPending;
      SimjectureI18n.content(controls.note, errMsg);
      controls.note.hidden = false;
      globalThis.WorkspaceComposer?.refresh(scope);
      return false;
    }
  }
  if (request !== currentState.modelRequests[scope] || (!home && currentState.project?.id !== id)) {
    return false;
  }
  const current = p.agent?.backend === selected ? p.agent : currentState.routeMemory[selected];
  const model = current?.model || choices.default || "";
  controls.model.replaceChildren(
    ...choices.models.map((m) => new Option(m.name, m.id)),
    ...(hostedMode
      ? []
      : [
          SimjectureI18n.bindText(new Option("", "__custom__"), () =>
            SimjectureI18n.t("ui.other-model"),
          ) as HTMLOptionElement,
        ]),
  );
  const known = choices.models.some((m) => m.id === model);
  controls.model.value = known ? model : hostedMode ? choices.models[0]?.id || "" : "__custom__";
  controls.customBox.hidden = known || hostedMode;
  controls.custom.value = known || hostedMode ? "" : model;
  if (hostedMode) {
    const selectedMeta = hostedModels.find((m) => m.id === controls.model!.value);
    const allowedEfforts = selectedMeta?.reasoning_efforts || [];
    syncEffortOptions(
      controls.effort,
      allowedEfforts,
      current?.reasoning_effort ?? selectedMeta?.default_reasoning_effort ?? "",
      selectedMeta?.default_reasoning_effort || "",
    );
    controls.effort.disabled =
      currentState.readonly || !hostedCanChangeEffort || allowedEfforts.length === 0;
  } else {
    localEffort(controls.effort, selected, current?.reasoning_effort || "");
  }
  if (controls.swarm) {
    controls.swarm.value = home
      ? currentState.homeAgent?.swarm_mode || controls.swarm.value || "off"
      : p.swarm_mode || "off";
    controls.swarm.disabled = currentState.readonly || hostedMode;
  }
  if (controls.swarmBox) controls.swarmBox.hidden = hostedMode;
  controls.model.disabled = currentState.readonly || (hostedMode && !hostedCanChangeModel);
  if (!home) {
    if (!backend || backend === p.agent?.backend) {
      conversationAgentSelection = agentPayload();
    }
    const bulkBox = $("bulk-model-controls");
    if (bulkBox) bulkBox.hidden = hostedMode || controls.model.disabled;
    if (applyBulkBtn) applyBulkBtn.disabled = hostedMode || controls.model.disabled || bulkAgentPending;
  }
  if (hostedMode) {
    controls.refresh.hidden = true;
    controls.customBox.hidden = true;
  }
  SimjectureI18n.content(controls.note, localizeModelNote(choices.note));
  controls.note.hidden = !choices.warning;
  globalThis.WorkspaceComposer?.refresh(scope);
  return true;
}

export function agentPayload(scope = "conversation"): AgentSelection {
  const c = agentControls(scope);
  const hostedMode = isHosted();
  const modelVal = c.model?.value ?? "";
  return {
    project: scope === "home" ? null : ws().project?.id ?? null,
    backend: c.backend?.value ?? "",
    model: modelVal === "__custom__" ? (c.custom?.value ?? "").trim() : modelVal,
    reasoning_effort: c.effort?.value ?? "",
    ...(c.swarm && !hostedMode ? { swarm_mode: c.swarm.value || "off" } : {}),
  };
}

export function sameAgentSelection(
  left: Partial<AgentSelection> | null | undefined,
  right: Partial<AgentSelection> | null | undefined,
): boolean {
  return Boolean(
    left &&
      right &&
      left.project === right.project &&
      left.backend === right.backend &&
      left.model === right.model &&
      (left.reasoning_effort || "") === (right.reasoning_effort || "") &&
      (left.swarm_mode || "off") === (right.swarm_mode || "off"),
  );
}

export async function saveConversationAgent(
  scope = "conversation",
  { updateAll = false, onlyIfChanged = false }: { updateAll?: boolean; onlyIfChanged?: boolean } = {},
): Promise<AgentConfig | undefined> {
  const currentState = ws();
  if (isHosted()) {
    const perms = currentState.hosting?.permissions;
    if (!perms?.change_model && !perms?.change_effort) {
      return currentState.settings.default_agent;
    }
  }
  const c = agentControls(scope);
  if (c.model?.disabled && !currentState.readonly && !isHosted()) {
    throw new Error(
      SimjectureI18n.t("ui.model-choices-are-still-loading-please-try-again-in-a-moment"),
    );
  }
  const payload = agentPayload(scope);
  if (updateAll) payload.update_all_models = true;
  if (!payload.model) {
    throw new Error(
      SimjectureI18n.t("ui.choose-a-model-or-enter-its-exact-id-in-other-model"),
    );
  }
  const modelRequest = currentState.modelRequests[scope];
  const write = agentWrite.then(async () => {
    const activeState = ws();
    const current =
      activeState.project?.id === payload.project ? activeState.project?.agent ?? null : null;
    if (onlyIfChanged && sameAgentSelection(conversationAgentSelection, payload)) {
      if (current?.model) return current;
      payload.only_if_model_missing = true;
    }
    const changes = { ...payload };
    if (updateAll) delete changes.swarm_mode;
    const result = await api<AgentConfig>("agent", changes);
    activeState.routeMemory[result.backend] = result;
    const savedAgent: AgentConfig = payload.swarm_mode
      ? { ...result, swarm_mode: payload.swarm_mode }
      : result;
    if (scope === "home") {
      activeState.homeAgent = savedAgent;
    } else if (activeState.project?.id === payload.project && activeState.project) {
      if (modelRequest === activeState.modelRequests.conversation) {
        conversationAgentSelection = payload;
      }
      if (current && (current.backend !== result.backend || current.model !== result.model)) {
        activeState.dismissedSwitches.delete(payload.project!);
      }
      activeState.project.agent = result;
      if (payload.swarm_mode) activeState.project.swarm_mode = payload.swarm_mode;
      activeState.homeAgent = savedAgent;
      h.renderProject();
      if (!onlyIfChanged && !activeState.project.side_chat) {
        schedulePrewarm(ws().project);
      }
    }
    globalThis.WorkspaceComposer?.refresh(scope);
    return result;
  });
  agentWrite = write.catch(() => {});
  return write;
}

export function renderAgentSwitchWarning(): void {
  const currentState = ws();
  const p = currentState.project;
  const original = p?.messages
    ?.slice()
    .reverse()
    .find((m) => m.agent)?.agent;
  const changed = Boolean(
    original &&
      p?.agent &&
      (original.backend !== p.agent.backend || original.model !== p.agent.model),
  );
  if (!changed && p) currentState.dismissedSwitches.delete(p.id);
  const banner = $("agent-switch-warning");
  if (banner) {
    banner.hidden = !changed || Boolean(p && currentState.dismissedSwitches.has(p.id));
  }
}

export function initAgentPickerUi(): void {
  workspaceHooks.renderAgent = renderAgent;
  workspaceHooks.saveConversationAgent = saveConversationAgent;
  workspaceHooks.getAgentWrite = getAgentWrite;

  const dismissBtn = $("dismiss-agent-switch-warning");
  if (dismissBtn) {
    dismissBtn.onclick = () => {
      const currentState = ws();
      if (currentState.project) currentState.dismissedSwitches.add(currentState.project.id);
      const banner = $("agent-switch-warning");
      if (banner) banner.hidden = true;
    };
  }

  mountHomeAgent();
  const chatForm = $<HTMLFormElement>("chat-form");
  const chatInput = $<HTMLTextAreaElement>("chat-input");
  const chatControls = document.querySelector<HTMLElement>("#chat-form .agent-controls");
  if (chatForm && chatInput && chatControls) {
    globalThis.WorkspaceComposer?.mount(chatForm, chatInput, chatControls, "conversation");
  }
  const quickStart = $<HTMLFormElement>("quick-start");
  const firstRequest = $<HTMLTextAreaElement>("first-request");
  const homeControls = document.querySelector<HTMLElement>("#quick-start .agent-controls");
  if (quickStart && firstRequest && homeControls) {
    globalThis.WorkspaceComposer?.mount(quickStart, firstRequest, homeControls, "home");
  }

  if (!isHosted() && $("dual-agent-control")) initDualAgent(localEffort);

  const bulkBtn = $<HTMLButtonElement>("apply-bulk-model");
  if (bulkBtn) {
    bulkBtn.onclick = async () => {
      if (bulkBtn.disabled) return;
      bulkAgentPending = true;
      bulkBtn.disabled = true;
      try {
        const selection = dualAgent?.snapshot(ws().project);
        await saveConversationAgent("conversation", { updateAll: true });
        if (selection && dualAgent) {
          await workspaceHooks.reloadProjects();
          if (!dualAgent.applyToAll(ws().projects, selection)) {
            throw new Error(SimjectureI18n.t("workspace.dual.storageError"));
          }
        }
        toast(SimjectureI18n.message("workspace.bulkModelSaved"));
      } catch (error) {
        toast(error instanceof Error ? error.message : String(error), true);
      } finally {
        bulkAgentPending = false;
        const convModel = $<HTMLSelectElement>("conversation-model");
        bulkBtn.disabled = Boolean(convModel?.disabled);
      }
    };
  }

  for (const scope of ["home", "conversation"]) {
    const c = agentControls(scope);
    const saveSelection = () => {
      globalThis.WorkspaceComposer?.refresh(scope);
      return saveConversationAgent(scope).catch((e) =>
        toast(e instanceof Error ? e.message : String(e), true),
      );
    };
    if (c.backend) {
      c.backend.onchange = () => {
        void renderAgent(c.backend!.value, scope)
          .then((ready) => {
            if (ready && agentPayload(scope).model) return saveSelection();
            return undefined;
          })
          .catch((e) => toast(e instanceof Error ? e.message : String(e), true));
      };
    }
    if (c.model) {
      c.model.onchange = () => {
        if (isHosted() && c.effort) {
          const activeState = ws();
          const hostedModels = activeState.hosting?.models || [];
          const meta = hostedModels.find((m) => m.id === c.model!.value);
          const allowedEfforts = meta?.reasoning_efforts || [];
          const canEffort = Boolean(activeState.hosting?.permissions?.change_effort);
          syncEffortOptions(
            c.effort,
            allowedEfforts,
            c.effort.value,
            meta?.default_reasoning_effort || "",
          );
          c.effort.disabled = activeState.readonly || !canEffort || allowedEfforts.length === 0;
        }
        globalThis.WorkspaceComposer?.refresh(scope);
        if (c.customBox) c.customBox.hidden = isHosted() || c.model!.value !== "__custom__";
        if (c.customBox && !c.customBox.hidden) {
          c.custom?.focus();
          return;
        }
        void saveSelection();
      };
    }
    if (c.custom) c.custom.onchange = () => void saveSelection();
    if (c.effort) c.effort.onchange = () => void saveSelection();
    if (c.swarm) c.swarm.onchange = () => void saveSelection();
    if (c.refresh) {
      c.refresh.onclick = () =>
        action(c.refresh, async () => {
          await renderAgent(c.backend?.value, scope);
        });
    }
  }
}
