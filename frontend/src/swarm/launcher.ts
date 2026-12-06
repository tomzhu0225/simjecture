import { $, el } from "../shared/dom.ts";
import { icon } from "../shared/icons.ts";
import { SWARM_ROLES, nextWorkerIndex, presetTemplates } from "./presets.ts";
import type {
  SwarmContext,
  SwarmDraftMember,
  SwarmRecord,
  SwarmStrategy,
} from "./presets.ts";

export interface LauncherDeps {
  getCtx: () => SwarmContext | null;
  onLaunched: (created: SwarmRecord, projectId: string) => Promise<void>;
}

export interface LauncherController {
  bind(signal: AbortSignal): void;
  openLaunchDialog(): void;
}

export function createSwarmLauncher(deps: LauncherDeps): LauncherController {
  let activePreset: SwarmStrategy = "parallel_explore";
  let draftMembers: SwarmDraftMember[] = [];

  function updatePresetButtons(): void {
    const dialog = $("swarm-launch-dialog");
    const root: ParentNode = dialog || document;
    for (const btn of root.querySelectorAll<HTMLElement>("[data-swarm-preset]")) {
      btn.setAttribute("aria-pressed", String(btn.dataset.swarmPreset === activePreset));
    }
  }

  function renderDraftMembers(): void {
    const host = $("swarm-roster-editor");
    if (!host) return;
    host.replaceChildren();
    draftMembers.forEach((member, index) => {
      const card = el("div", undefined, "swarm-member-draft");
      const top = el("div", undefined, "swarm-member-draft-row");

      const nameInput = el("input");
      nameInput.value = member.name || "";
      nameInput.required = true;
      SimjectureI18n.attribute(nameInput, "placeholder", () =>
        SimjectureI18n.t("workspace.swarm.memberNamePlaceholder"),
      );
      SimjectureI18n.attribute(nameInput, "aria-label", () =>
        SimjectureI18n.t("workspace.swarm.memberNamePlaceholder"),
      );
      nameInput.oninput = () => {
        member.name = nameInput.value;
      };

      const roleSelect = el("select");
      SimjectureI18n.attribute(roleSelect, "aria-label", () =>
        SimjectureI18n.t("workspace.swarm.rosterLabel"),
      );
      for (const role of SWARM_ROLES) {
        roleSelect.add(
          SimjectureI18n.bindText(new Option("", role), () =>
            SimjectureI18n.t(`workspace.swarm.role.${role}`),
          ),
        );
      }
      roleSelect.value = (SWARM_ROLES as readonly string[]).includes(member.role)
        ? member.role
        : "worker";
      roleSelect.onchange = () => {
        member.role = roleSelect.value;
      };

      const removeBtn = el("button", undefined, "quiet");
      removeBtn.type = "button";
      removeBtn.disabled = draftMembers.length <= 1;
      removeBtn.append(icon("close", { size: 12 }));
      SimjectureI18n.attribute(removeBtn, "aria-label", () =>
        SimjectureI18n.t("workspace.swarm.removeMember"),
      );
      removeBtn.onclick = () => {
        draftMembers.splice(index, 1);
        renderDraftMembers();
      };
      top.append(nameInput, roleSelect, removeBtn);

      const taskArea = el("textarea");
      taskArea.rows = 2;
      taskArea.required = true;
      taskArea.value = member.task || "";
      SimjectureI18n.attribute(taskArea, "placeholder", () =>
        SimjectureI18n.t("workspace.swarm.memberTaskPlaceholder"),
      );
      SimjectureI18n.attribute(taskArea, "aria-label", () =>
        SimjectureI18n.t("workspace.swarm.memberTaskPlaceholder"),
      );
      taskArea.oninput = () => {
        member.task = taskArea.value;
      };

      const outputsInput = el("input");
      outputsInput.value = (member.outputs || []).join(", ");
      outputsInput.required = true;
      SimjectureI18n.attribute(outputsInput, "placeholder", () =>
        SimjectureI18n.t("workspace.swarm.memberOutputsPlaceholder"),
      );
      SimjectureI18n.attribute(outputsInput, "aria-label", () =>
        SimjectureI18n.t("workspace.swarm.memberOutputsPlaceholder"),
      );
      outputsInput.oninput = () => {
        member.outputs = outputsInput.value
          .split(",")
          .map((s) => s.trim())
          .filter(Boolean);
      };

      const depsInput = el("input");
      depsInput.value = (member.depends_on || []).join(", ");
      SimjectureI18n.attribute(depsInput, "placeholder", () =>
        SimjectureI18n.t("workspace.swarm.memberDepsPlaceholder"),
      );
      SimjectureI18n.attribute(depsInput, "aria-label", () =>
        SimjectureI18n.t("workspace.swarm.memberDepsPlaceholder"),
      );
      depsInput.oninput = () => {
        member.depends_on = depsInput.value
          .split(",")
          .map((s) => s.trim())
          .filter(Boolean);
      };

      card.append(top, taskArea, outputsInput, depsInput);
      host.append(card);
    });
  }

  function openLaunchDialog(): void {
    const ctx = deps.getCtx();
    const dialog = $<HTMLDialogElement>("swarm-launch-dialog");
    const p = ctx?.project();
    if (!dialog || !p || ctx?.readonly() || ctx?.hosted) return;
    activePreset = "parallel_explore";
    updatePresetButtons();
    const titleInput = $<HTMLInputElement>("swarm-title-input");
    const objInput = $<HTMLTextAreaElement>("swarm-objective-input");
    const maxInput = $<HTMLInputElement>("swarm-max-concurrent-input");
    const errEl = $("swarm-launch-error");
    if (titleInput) titleInput.value = "";
    if (objInput) objInput.value = "";
    if (maxInput) maxInput.value = "";
    if (errEl) errEl.hidden = true;
    draftMembers = presetTemplates(activePreset);
    renderDraftMembers();
    if (!dialog.open) dialog.showModal();
    titleInput?.focus();
  }

  async function submitLaunchDialog(): Promise<void> {
    const ctx = deps.getCtx();
    const p = ctx?.project();
    if (!ctx || !p) return;
    const errEl = $("swarm-launch-error");
    if (errEl) errEl.hidden = true;
    const title =
      $<HTMLInputElement>("swarm-title-input")?.value.trim() ||
      SimjectureI18n.t("workspace.swarm.defaultTitle");
    const objective = $<HTMLTextAreaElement>("swarm-objective-input")?.value.trim() || "";
    // i18n-technical-start: fallback completion criteria sent to worker agents
    const members = draftMembers.map((m) => ({
      name: (m.name || "").trim(),
      role: m.role || "worker",
      task: (m.task || "").trim(),
      completion_criteria:
        (m.completion_criteria || "").trim() ||
        `Deliver validated outputs: ${(m.outputs || []).join(", ")}`,
      outputs: m.outputs || [],
      depends_on: m.depends_on || [],
    }));
    // i18n-technical-end
    const rawMax = $<HTMLInputElement>("swarm-max-concurrent-input")?.value?.trim() ?? "";
    let maxConcurrent: number | null = null;
    if (rawMax !== "") {
      const parsed = Number(rawMax);
      if (!Number.isInteger(parsed) || parsed < 1) {
        if (errEl) {
          SimjectureI18n.content(errEl, SimjectureI18n.t("workspace.swarm.maxConcurrentLabel"));
          errEl.hidden = false;
        }
        return;
      }
      maxConcurrent = parsed;
    }
    try {
      const created = await ctx.api<SwarmRecord>("swarm-launch", {
        project: p.id,
        title,
        objective,
        strategy: activePreset,
        members,
        max_concurrent: maxConcurrent,
        wait: false,
      });
      $<HTMLDialogElement>("swarm-launch-dialog")?.close();
      await deps.onLaunched(created, p.id);
      ctx.notify(SimjectureI18n.message("workspace.swarm.launchedNotice", { title: created.title }));
    } catch (error) {
      if (errEl) {
        SimjectureI18n.content(errEl, error instanceof Error ? error.message : String(error));
        errEl.hidden = false;
      }
    }
  }

  function bind(signal: AbortSignal): void {
    const openLauncher = () => openLaunchDialog();
    $("swarm-launch-open")?.addEventListener("click", openLauncher, { signal });
    $("swarm-empty-launch")?.addEventListener("click", openLauncher, { signal });
    const enableModeBtn = $<HTMLButtonElement>("swarm-enable-mode");
    enableModeBtn?.addEventListener(
      "click",
      () => {
        const ctx = deps.getCtx();
        if (!ctx) return;
        void ctx.action(enableModeBtn, async () => {
          await ctx.setSwarmMode?.("auto");
          ctx.notify(SimjectureI18n.message("workspace.swarm.enabledNotice"));
        });
      },
      { signal },
    );
    $("swarm-dialog-close")?.addEventListener(
      "click",
      () => $<HTMLDialogElement>("swarm-launch-dialog")?.close(),
      { signal },
    );
    $("swarm-dialog-cancel")?.addEventListener(
      "click",
      () => $<HTMLDialogElement>("swarm-launch-dialog")?.close(),
      { signal },
    );
    $("swarm-add-member")?.addEventListener(
      "click",
      () => {
        const idx = nextWorkerIndex(draftMembers);
        draftMembers.push({
          name: SimjectureI18n.t("workspace.swarm.defaultWorkerName", { index: idx }),
          role: "worker",
          task: "",
          completion_criteria: "",
          outputs: [`worker_${idx}.md`],
          depends_on: [],
        });
        renderDraftMembers();
      },
      { signal },
    );
    const dialogRoot: ParentNode = $("swarm-launch-dialog") || document;
    for (const btn of dialogRoot.querySelectorAll<HTMLElement>("[data-swarm-preset]")) {
      btn.addEventListener(
        "click",
        () => {
          const nextPreset = (btn.dataset.swarmPreset || "parallel_explore") as SwarmStrategy;
          if (nextPreset === activePreset) return;
          activePreset = nextPreset;
          updatePresetButtons();
          if (nextPreset === "custom") {
            if (!draftMembers.length) {
              draftMembers = [
                {
                  name: SimjectureI18n.t("workspace.swarm.defaultWorkerName", { index: 1 }),
                  role: "worker",
                  task: "",
                  completion_criteria: "",
                  outputs: ["worker_1.md"],
                  depends_on: [],
                },
              ];
            }
          } else {
            draftMembers = presetTemplates(activePreset);
          }
          renderDraftMembers();
        },
        { signal },
      );
    }
    const form = $<HTMLFormElement>("swarm-launch-form");
    form?.addEventListener(
      "submit",
      (event) => {
        event.preventDefault();
        const ctx = deps.getCtx();
        const submitBtn = $<HTMLButtonElement>("swarm-launch-submit");
        if (ctx && submitBtn) void ctx.action(submitBtn, submitLaunchDialog);
      },
      { signal },
    );
  }

  return { bind, openLaunchDialog };
}
