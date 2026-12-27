import type { WorkspaceComposerApi } from "../../types/window-bridge.d.ts";
import { icon } from "../shared/icons.ts";

interface ComposerEntry {
  update: () => void;
  fit: () => void;
  picker: HTMLButtonElement;
  popup: HTMLDivElement;
  summary: HTMLElement;
  controls: HTMLElement;
  cleanup: () => void;
}

export function createWorkspaceComposer(): WorkspaceComposerApi {
  const editors = new Map<string, ComposerEntry>();

  function mount(
    form: HTMLFormElement,
    input: HTMLTextAreaElement,
    controls: HTMLElement,
    scope: string,
  ): void {
    const existing = editors.get(input.id);
    if (existing) {
      existing.update();
      refresh(scope);
      return;
    }

    form.classList.add("prompt-composer");
    if (form.querySelector(".composer-attach")) form.classList.add("has-attachments");
    const toolbar = form.querySelector<HTMLElement>(".composer-bottom, .start-bottom");
    const picker = form.querySelector<HTMLButtonElement>(`#${scope}-agent-picker`);
    const summary = picker?.querySelector<HTMLElement>(".agent-picker-summary");
    if (!toolbar || !picker || !summary) return;

    const popup = document.createElement("div");
    popup.className = "agent-picker-popup";
    popup.id = `${scope}-agent-popup`;
    popup.setAttribute("popover", "auto");
    popup.setAttribute("role", "dialog");
    SimjectureI18n.attribute(popup, "aria-label", () =>
      SimjectureI18n.t("ui.agent-and-model-settings"),
    );
    picker.setAttribute("popovertarget", popup.id);
    picker.setAttribute("aria-controls", popup.id);
    controls.before(picker);
    popup.append(controls);
    toolbar.append(popup);

    const controller = new AbortController();
    const { signal } = controller;

    function positionPopup(): void {
      const box = picker!.getBoundingClientRect();
      const width = Math.min(320, window.innerWidth - 24);
      popup.style.width = `${width}px`;
      popup.style.left = `${Math.max(12, Math.min(box.right - width, window.innerWidth - width - 12))}px`;
      const spaceAbove = box.top - 22;
      const spaceBelow = window.innerHeight - box.bottom - 22;
      if (spaceAbove < 240 && spaceBelow > spaceAbove) {
        popup.style.bottom = "auto";
        popup.style.top = `${Math.max(12, box.bottom + 10)}px`;
        popup.style.maxHeight = `${Math.max(120, spaceBelow)}px`;
      } else {
        popup.style.top = "auto";
        popup.style.bottom = `${Math.max(12, window.innerHeight - box.top + 10)}px`;
        popup.style.maxHeight = `${Math.max(120, spaceAbove)}px`;
      }
    }

    let popupRaf = 0;
    const schedulePositionPopup = () => {
      if (typeof requestAnimationFrame !== "function") {
        if (popup.matches(":popover-open")) positionPopup();
        return;
      }
      if (popupRaf) return;
      popupRaf = requestAnimationFrame(() => {
        popupRaf = 0;
        if (popup.matches(":popover-open")) positionPopup();
      });
    };
    const cancelPositionPopup = () => {
      if (popupRaf && typeof cancelAnimationFrame === "function") {
        cancelAnimationFrame(popupRaf);
        popupRaf = 0;
      }
    };

    const onScroll = () => {
      if (popup.matches(":popover-open")) schedulePositionPopup();
    };

    picker.addEventListener("click", positionPopup, { signal });
    popup.addEventListener(
      "toggle",
      (event: Event) => {
        const isOpen = (event as ToggleEvent).newState === "open";
        picker.setAttribute("aria-expanded", String(isOpen));
        if (isOpen) {
          positionPopup();
          window.addEventListener("scroll", onScroll, { capture: true, passive: true });
        } else {
          cancelPositionPopup();
          window.removeEventListener("scroll", onScroll, true);
        }
      },
      { signal },
    );

    const expand = document.createElement("button");
    expand.type = "button";
    expand.className = "composer-expand";
    expand.append(icon("expand", { size: 18 }));
    SimjectureI18n.attribute(expand, "aria-label", () =>
      SimjectureI18n.t("ui.expand-message-editor"),
    );
    SimjectureI18n.attribute(expand, "title", () =>
      SimjectureI18n.t("ui.expand-message-editor"),
    );
    expand.setAttribute("aria-expanded", "false");
    expand.hidden = true;
    form.append(expand);

    let expanded = false;
    let lastBoundExpanded = false;
    let frame = 0;
    let cachedLineHeight = 0;
    let cachedPadX = 0;
    let cachedGap = 0;

    function refreshMetrics(): void {
      const formStyle = getComputedStyle(form);
      cachedPadX =
        (parseFloat(formStyle.paddingLeft) || 0) + (parseFloat(formStyle.paddingRight) || 0);
      cachedGap = parseFloat(formStyle.columnGap) || 0;
      cachedLineHeight = parseFloat(getComputedStyle(input).lineHeight) || 24;
    }

    function syncExpandButton(): void {
      if (lastBoundExpanded === expanded) return;
      lastBoundExpanded = expanded;
      expand.replaceChildren(icon(expanded ? "collapse" : "expand", { size: 18 }));
      SimjectureI18n.attribute(expand, "aria-label", () =>
        expanded
          ? SimjectureI18n.t("ui.collapse-message-editor")
          : SimjectureI18n.t("ui.expand-message-editor"),
      );
      SimjectureI18n.attribute(expand, "title", () =>
        expanded
          ? SimjectureI18n.t("ui.collapse-message-editor")
          : SimjectureI18n.t("ui.expand-message-editor"),
      );
      expand.setAttribute("aria-expanded", String(expanded));
    }

    function fit(): void {
      if (!form.getBoundingClientRect().width) return;
      if (!cachedLineHeight) refreshMetrics();
      const line = cachedLineHeight || 24;
      if (!input.value) {
        expanded = false;
        form.classList.remove("is-multiline", "is-expanded", "has-editor-expand");
        input.style.height = `${line}px`;
        input.style.overflowY = "hidden";
        expand.hidden = true;
        syncExpandButton();
        return;
      }
      const hasNewline = input.value.includes("\n");
      if (
        !expanded &&
        !hasNewline &&
        !form.classList.contains("is-multiline") &&
        input.style.height === `${line}px` &&
        input.scrollHeight <= line + 3
      ) {
        return;
      }
      let multiline = expanded || hasNewline;
      if (!multiline) {
        const attach = form.querySelector<HTMLElement>(".composer-attach");
        const available =
          form.clientWidth -
          cachedPadX -
          toolbar!.getBoundingClientRect().width -
          cachedGap -
          (attach ? attach.getBoundingClientRect().width + cachedGap : 0);
        input.style.width = `${Math.max(40, available)}px`;
        input.style.height = "0px";
        multiline = input.scrollHeight > line + 3;
        input.style.width = "";
      }
      form.classList.toggle("is-multiline", multiline || expanded);
      form.classList.toggle("is-expanded", expanded);
      input.style.height = "0px";
      const contentHeight = input.scrollHeight;
      const limit = expanded
        ? Math.min(window.innerHeight * 0.56, 560)
        : Math.min(window.innerHeight * 0.3, 220);
      input.style.height = `${Math.max(line, expanded ? limit : Math.min(contentHeight, limit))}px`;
      input.style.overflowY = contentHeight > limit ? "auto" : "hidden";
      expand.hidden = contentHeight <= line * 5 && !expanded;
      syncExpandButton();
      form.classList.toggle("has-editor-expand", !expand.hidden);
    }

    function update(): void {
      cancelAnimationFrame(frame);
      frame = requestAnimationFrame(fit);
    }

    expand.onclick = () => {
      expanded = !expanded;
      fit();
      input.focus();
    };
    input.addEventListener("input", update, { signal });
    input.addEventListener(
      "keydown",
      (event: KeyboardEvent) => {
        if (
          event.key === "Escape" &&
          expanded &&
          !event.isComposing &&
          event.keyCode !== 229 &&
          !event.defaultPrevented
        ) {
          expanded = false;
          update();
        }
      },
      { signal },
    );

    let width = 0;
    const ro = new ResizeObserver((entries) => {
      const next = entries[0]?.contentRect.width ?? 0;
      if (next !== width) {
        width = next;
        cachedLineHeight = 0;
        update();
      }
    });
    ro.observe(form);

    window.addEventListener(
      "resize",
      () => {
        if (popup.matches(":popover-open")) schedulePositionPopup();
      },
      { signal },
    );

    const cleanup = () => {
      cancelAnimationFrame(frame);
      cancelPositionPopup();
      ro.disconnect();
      controller.abort();
      window.removeEventListener("scroll", onScroll, true);
    };

    editors.set(input.id, { update, fit, picker, popup, summary, controls, cleanup });
    update();
    refresh(scope);
  }

  function refresh(scope: string): void {
    const editor = editors.get(scope === "home" ? "first-request" : "chat-input");
    if (!editor) return;
    const selects = editor.controls.querySelectorAll<HTMLSelectElement>("select");
    const backend = selects[0];
    const model = selects[1];
    const effort = document.getElementById(
      scope === "home" ? "home-effort" : "conversation-effort",
    ) as HTMLSelectElement | null;
    const swarm = document.getElementById(
      scope === "home" ? "home-swarm" : "conversation-swarm",
    ) as HTMLSelectElement | null;
    const swarmBadge = editor.picker.querySelector<HTMLElement>(".agent-swarm-badge");
    const custom = document.getElementById(
      scope === "home" ? "home-custom-model" : "custom-model",
    ) as HTMLInputElement | null;
    const name = () =>
      model?.value === "__custom__"
        ? custom?.value.trim()
        : model?.selectedOptions[0]?.textContent;
    const effortLabel = () =>
      effort && !effort.disabled && effort.value
        ? effort.selectedOptions[0]?.textContent?.trim() || effort.value
        : "";
    const backendName = () => backend?.selectedOptions[0]?.textContent || backend?.value;
    const swarmActive = Boolean(swarm && swarm.value && swarm.value !== "off");
    editor.picker.disabled = !backend?.options.length;
    editor.picker.classList.toggle("is-swarm", swarmActive);
    if (swarmBadge) swarmBadge.hidden = !swarmActive;
    SimjectureI18n.bindText(editor.summary, () => {
      if (editor.picker.disabled) return SimjectureI18n.t("ui.loading-agent");
      const base = name() || backendName() || SimjectureI18n.t("ui.choose-agent-2");
      const eff = effortLabel();
      return eff ? `${base} \u00b7 ${eff}` : base;
    });
    SimjectureI18n.attribute(editor.picker, "title", () => {
      const eff = effortLabel();
      const base = `${backendName() || SimjectureI18n.t("ui.agent-2")} \u00b7 ${name() || SimjectureI18n.t("ui.choose-model-2")}${eff ? ` \u00b7 ${eff}` : ""}`;
      return swarmActive ? `${base} \u00b7 ${SimjectureI18n.t("workspace.swarm.tab")}` : base;
    });
    editor.update();
  }

  window.addEventListener("simjecture-language", () => {
    refresh("home");
    refresh("conversation");
  });

  function open(scope: string): void {
    const editor = editors.get(scope === "home" ? "first-request" : "chat-input");
    if (!editor) return;
    if (!editor.popup.matches(":popover-open")) editor.picker.click();
  }

  function update(id: string): void {
    editors.get(id)?.update();
  }

  return { mount, refresh, open, update };
}
