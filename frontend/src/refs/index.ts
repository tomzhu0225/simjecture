import { $ } from "../shared/dom.ts";
import { createAutocompleteController } from "./autocomplete.ts";
import { createBtwSideChatController } from "./btw-side-chat.ts";
import { createChipsController } from "./chips.ts";
import {
  btwLinkLabel,
  formatRelativeTime,
  parseTimestampMs,
  refKey,
  refLabel,
  shouldIgnoreImeKey,
  stripMarkdown,
} from "./types.ts";
import type { RefsContext, RefsProjectRecord, WorkspaceRefsApi } from "./types.ts";

export {
  btwLinkLabel,
  formatRelativeTime,
  parseTimestampMs,
  refKey,
  refLabel,
  shouldIgnoreImeKey,
  stripMarkdown,
};
export type { RefsContext, RefsProjectRecord, WorkspaceRefsApi };

export function createWorkspaceRefs(): WorkspaceRefsApi {
  let ctx: RefsContext | null = null;
  let initController: AbortController | null = null;

  const btw = createBtwSideChatController({
    getCtx: () => ctx,
    onAddReference: (item) => chips.addReference(item),
    onBuildPromoteButton: (opts) => chips.buildPromoteButton(opts),
    onCloseAutocomplete: () => autocomplete.close(),
  });

  const chips = createChipsController({
    getCtx: () => ctx,
    onInvalidateCandidates: () => autocomplete.invalidateCache(),
    onOpenSideChat: (sideChatId, target) => btw.openSideChatById(sideChatId, target),
  });

  const autocomplete = createAutocompleteController({
    getCtx: () => ctx,
    onAddReference: (item) => chips.addReference(item),
    onTryHandleSlashCommand: () => btw.tryHandleSlashCommand(),
    onTryHandleSlashText: (raw, opts) => btw.tryHandleSlashText(raw, opts),
  });

  function render(project: RefsProjectRecord | null | undefined): void {
    if (!project) return;
    chips.renderHeader(project);
    chips.renderComposerChips(project.id);
    btw.syncSideChats(project);
  }

  function init(options: RefsContext): void {
    if (initController) initController.abort();
    initController = new AbortController();
    const { signal } = initController;
    ctx = options;

    const input = $<HTMLTextAreaElement>("chat-input");
    const trigger = $<HTMLButtonElement>("composer-ref-trigger");
    if (trigger) {
      trigger.hidden = Boolean(ctx?.hosted);
      trigger.addEventListener(
        "click",
        () => {
          if (ctx?.hosted || ctx?.readonly?.()) return;
          if (autocomplete.isOpen() && !autocomplete.isFromTyping()) {
            autocomplete.close();
          } else {
            autocomplete.openRefAutocomplete({ fromTyping: false, query: "" });
            input?.focus();
          }
        },
        { signal },
      );
    }

    autocomplete.bindMainInput(signal);

    $("inspector-tabs")?.addEventListener(
      "wa-tab-show",
      (e) => {
        const detail = (e as CustomEvent<{ name?: string }>).detail;
        btw.onInspectorTabChange(detail?.name || "");
      },
      { signal },
    );

    document.addEventListener(
      "visibilitychange",
      () => {
        btw.onVisibilityChange();
      },
      { signal },
    );

    document.addEventListener(
      "mousedown",
      (e) => {
        if (!autocomplete.isOpen()) return;
        const target = e.target;
        if (
          autocomplete.containsTarget(target) ||
          (trigger && target instanceof Node && trigger.contains(target)) ||
          target === input ||
          target === autocomplete.getAnchorInput()
        ) {
          return;
        }
        autocomplete.close();
      },
      { signal },
    );

    window.addEventListener(
      "resize",
      () => {
        if (autocomplete.isOpen()) autocomplete.position();
      },
      { signal },
    );
  }

  return {
    init,
    render,
    references: (projectId) => chips.references(projectId),
    clear: (projectId, sent) => chips.clear(projectId, sent),
    renderMessageRefs: (article, refs, project) => chips.renderMessageRefs(article, refs, project),
    tryHandleSlashCommand: () => btw.tryHandleSlashCommand(),
    tryHandleSlashText: (rawText, opts) => btw.tryHandleSlashText(rawText, opts),
    launchBtw: (promptText, opts) => btw.launchBtw(promptText, opts),
    bindSlashBtw: (inputEl, formEl, opts) => autocomplete.bindSlashBtw(inputEl, formEl, opts),
  };
}
