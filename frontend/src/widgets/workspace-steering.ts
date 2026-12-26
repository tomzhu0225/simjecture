import type { SteerEvent, SteerQueueItem, WorkspaceProject } from "../../types/api-workspace.d.ts";
import type {
  WorkspaceExtensionContext,
  WorkspaceSteeringApi,
} from "../../types/window-bridge.d.ts";
import { captureMessage } from "../shared/composer-message.ts";
import { $, el } from "../shared/dom.ts";
import { icon } from "../shared/icons.ts";
import { createRequestKey } from "../shared/uuid.ts";

/* Codex-style instant mid-turn direct steering and follow-up queue UI. */
export function createWorkspaceSteering(): WorkspaceSteeringApi {
  let ctx: WorkspaceExtensionContext | null = null;
  let queueSignature = "";
  let pendingKey: string | null = null;
  let pendingFingerprint = "";

  function currentMode(): string {
    const mode = ctx?.settings?.()?.steering_mode || "steer";
    return ["steer", "interrupt", "queue"].includes(mode) ? mode : "steer";
  }

  function init(options: WorkspaceExtensionContext): void {
    ctx = options;
    const steerButton = $<HTMLButtonElement>("steer-message");
    if (steerButton) {
      steerButton.onclick = () => {
        if (window.WorkspaceRefs?.tryHandleSlashCommand?.()) return;
        ctx?.action(steerButton, () => submit(currentMode()));
      };
    }
  }

  function updateComposerControls(p: WorkspaceProject | null | undefined): void {
    if (!ctx) return;
    const canSteer = Boolean(p && p.running && !ctx.hosted && !ctx.readonly());
    const panel = $("steering-panel");
    const sendBtn = $<HTMLButtonElement>("send-message");
    const steerBtn = $<HTMLButtonElement>("steer-message");
    const queued = p?.steering?.queued || [];

    if (panel) panel.hidden = queued.length === 0;
    if (sendBtn && steerBtn) {
      sendBtn.hidden = canSteer;
      steerBtn.hidden = !canSteer;
      steerBtn.disabled = !canSteer;
    }
    renderQueue(p, queued);
  }

  function renderQueue(p: WorkspaceProject | null | undefined, queued: SteerQueueItem[]): void {
    const host = $("steering-queue");
    if (!host || !ctx) return;
    const readonly = Boolean(ctx.readonly());
    const items = queued.map((item) => ({ ...item, bucket: "queued" }));
    const sig = JSON.stringify([
      p?.id,
      Boolean(p?.running),
      readonly,
      items.map((i) => [i.id, i.mode, i.status, i.message]),
    ]);
    if (sig === queueSignature) return;
    queueSignature = sig;
    host.replaceChildren();
    host.hidden = items.length === 0;
    for (const item of items) {
      const chip = el("div", undefined, "steering-chip");
      chip.dataset.steerId = item.id;
      const badge = el(
        "span",
        SimjectureI18n.message("workspace.steering.statusQueued"),
        "steering-chip-badge",
      );
      badge.classList.add("queue");
      chip.append(badge, el("span", item.message, "steering-chip-text"));
      if (!readonly && p) {
        const actions = el("div", undefined, "steering-chip-actions");
        if (p.running) {
          const promote = el("button", SimjectureI18n.message("workspace.steering.steerNow"));
          promote.type = "button";
          promote.onclick = () =>
            ctx!.action(promote, async () => {
              await ctx!.api("promote-steer", { project: p.id, id: item.id, mode: "steer" });
              await ctx!.refreshProject(p.id);
              ctx!.notify(SimjectureI18n.message("workspace.steering.sentDirect"));
            });
          actions.append(promote);
        }
        const cancelBtn = el("button");
        cancelBtn.type = "button";
        cancelBtn.append(icon("close", { size: 14 }));
        SimjectureI18n.attribute(cancelBtn, "aria-label", () =>
          SimjectureI18n.t("workspace.steering.removeQueued"),
        );
        cancelBtn.onclick = () =>
          ctx!.action(cancelBtn, async () => {
            await ctx!.api("cancel-steer", { project: p.id, id: item.id });
            await ctx!.refreshProject(p.id);
          });
        actions.append(cancelBtn);
        chip.append(actions);
      }
      host.append(chip);
    }
  }

  async function submit(modeOverride?: string): Promise<void> {
    if (!ctx) return;
    const p = ctx.project();
    const input = $<HTMLTextAreaElement>("chat-input");
    if (!p || !input || ctx.composerReady?.(p.id) === false) return;
    const draft = input.value;
    const captured = captureMessage(p.id, draft);
    if (!captured.payload.message) return;
    const mode = modeOverride || currentMode();
    const fingerprint = JSON.stringify([mode, captured.payload]);
    if (!pendingKey || pendingFingerprint !== fingerprint) {
      pendingKey = createRequestKey();
      pendingFingerprint = fingerprint;
    }
    const key = pendingKey;
    const result = await ctx.api<{ mode?: string }>("steer", {
      ...captured.payload,
      mode,
      request_key: key,
    });
    captured.clear();
    if (pendingKey === key) {
      pendingKey = null;
      pendingFingerprint = "";
    }
    if (ctx.project()?.id === p.id && input.value === draft) {
      input.value = "";
      globalThis.WorkspaceComposer?.update("chat-input");
    }
    const toastKey =
      result.mode === "queue"
        ? "workspace.steering.queuedNotice"
        : result.mode === "interrupt"
          ? "workspace.steering.interruptNotice"
          : "workspace.steering.sentDirect";
    ctx.notify(SimjectureI18n.message(toastKey));
    await ctx.refreshProject(p.id);
  }

  function renderTimelineMarkers(
    article: HTMLElement,
    events: SteerEvent[] | null | undefined,
  ): void {
    const steers = (events || []).filter((e) => e.type === "steer" || e.type === "steer_applied");
    if (!steers.length) return;
    const appliedIds = new Set(
      steers.filter((e) => e.type === "steer_applied" && e.id != null).map((e) => e.id),
    );
    const seen = new Set<string | number>();
    for (let idx = 0; idx < steers.length; idx += 1) {
      const event = steers[idx];
      const dedupeKey = event.id ?? idx;
      if (event.type !== "steer" || seen.has(dedupeKey)) continue;
      seen.add(dedupeKey);
      const isInterrupt = event.mode === "interrupt";
      const marker = el(
        "div",
        undefined,
        `steer-timeline-marker${isInterrupt ? " is-interrupt" : ""}`,
      );
      const isApplied = event.id != null && appliedIds.has(event.id);
      const labelKey = isApplied
        ? isInterrupt
          ? "workspace.steering.markerInterruptApplied"
          : "workspace.steering.markerApplied"
        : isInterrupt
          ? "workspace.steering.markerInterruptPending"
          : "workspace.steering.markerPending";
      const box = el("div");
      box.append(el("strong", SimjectureI18n.message(labelKey)), el("p", event.message || ""));
      marker.append(box);
      article.append(marker);
    }
  }

  function isActive(): boolean {
    const p = ctx?.project();
    return Boolean(ctx && p && p.running && !ctx.hosted && !ctx.readonly());
  }

  function submitFromKeyboard(urgent = false): void {
    if (!ctx) return;
    const btn = $<HTMLButtonElement>("steer-message");
    if (!btn || btn.disabled) return;
    ctx.action(btn, () => submit(urgent ? "interrupt" : currentMode()));
  }

  return { init, render: updateComposerControls, renderTimelineMarkers, isActive, submitFromKeyboard };
}
