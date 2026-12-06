import { el } from "../shared/dom.ts";
import { rafCoalesce } from "../shared/motion.ts";
import { resetIfProjectChanged, type WritingStore } from "./state.ts";
import {
  type DraftRecord,
  isTex,
  msg,
  normRoot,
  rKey,
  type WritingExtHelpers,
  type WritingFileData,
} from "./types.ts";

export function cursorLineAndCol(text: string, pos: number): { line: number; col: number } {
  const limit = Math.max(0, Math.min(text.length, pos));
  let line = 1;
  let lastBreak = -1;
  let idx = text.indexOf("\n");
  while (idx !== -1 && idx < limit) {
    line += 1;
    lastBreak = idx;
    idx = text.indexOf("\n", idx + 1);
  }
  return { line, col: limit - lastBreak };
}

export function jumpToLine(lineNum: number | null | undefined): void {
  const ta = document.querySelector<HTMLTextAreaElement>(
    "#file-viewer-pane .writing-editor-textarea",
  );
  if (!ta || !ta.isConnected || !lineNum) return;
  const lines = ta.value.split("\n");
  const idx = Math.max(0, Math.min(lines.length - 1, Number(lineNum) - 1));
  let offset = 0;
  for (let i = 0; i < idx; i += 1) offset += lines[i].length + 1;
  const endOffset = offset + lines[idx].length;
  ta.focus();
  ta.setSelectionRange(offset, endOffset);
  const computedLineHeight = Number.parseFloat(getComputedStyle(ta).lineHeight);
  const lineH = Number.isFinite(computedLineHeight) && computedLineHeight > 0 ? computedLineHeight : 19;
  const ratio = lines.length > 1 ? idx / (lines.length - 1) : 0;
  const maxScroll = Math.max(0, ta.scrollHeight - ta.clientHeight);
  const estimated = Math.max(0, idx * lineH - 60);
  ta.scrollTop = ta.classList.contains("is-wrapped") && maxScroll > 0
    ? Math.max(0, Math.min(maxScroll, Math.round(ratio * maxScroll) - 40))
    : Math.min(maxScroll || estimated, estimated);
}

export function insertTabSpaces(ta: HTMLTextAreaElement): void {
  let inserted = false;
  try {
    if (typeof document !== "undefined" && typeof document.execCommand === "function") {
      inserted = document.execCommand("insertText", false, "  ");
    }
  } catch {
    inserted = false;
  }
  if (!inserted) {
    const start = ta.selectionStart ?? ta.value.length;
    const end = ta.selectionEnd ?? start;
    if (typeof ta.setRangeText === "function") {
      ta.setRangeText("  ", start, end, "end");
    } else {
      ta.value = `${ta.value.slice(0, start)}  ${ta.value.slice(end)}`;
      ta.selectionStart = ta.selectionEnd = start + 2;
    }
    ta.dispatchEvent(new Event("input", { bubbles: true }));
  }
}

export interface DirectEditorActions {
  onSave: (root: string, path: string, content: string, helpers: WritingExtHelpers) => Promise<boolean>;
  onCompile: (root: string, path: string, helpers: WritingExtHelpers) => Promise<void>;
}

export function buildDirectEditor(
  store: WritingStore,
  data: WritingFileData,
  helpers: WritingExtHelpers,
  actions: DirectEditorActions,
): HTMLTextAreaElement {
  resetIfProjectChanged(store);
  const root = normRoot(helpers?.getRoot?.());
  const key = rKey(root, data.path);
  const diskText = data.content || "";
  const diskSha = data.sha256 || data.content_sha256 || helpers?.getBaseSha256?.() || null;

  let initialDraft = store.draftByPath.get(key);
  if (!initialDraft || initialDraft.savedText !== diskText) {
    if (!initialDraft || initialDraft.text === initialDraft.savedText) {
      initialDraft = { text: diskText, savedText: diskText, baseSha256: diskSha };
      store.draftByPath.set(key, initialDraft);
    } else {
      initialDraft.savedText = diskText;
    }
  } else if (!initialDraft.baseSha256 && diskSha) {
    initialDraft.baseSha256 = diskSha;
  }

  const ta = el(
    "textarea",
    undefined,
    `file-viewer-code writing-editor-textarea${helpers.isWrapped() ? " is-wrapped" : ""}`,
  );
  ta.spellcheck = false;
  ta.value = initialDraft.text;

  const updateStatusNow = (): void => {
    const { line, col } = cursorLineAndCol(ta.value, ta.selectionStart || 0);
    helpers.setStatusText(msg("workspace.writing.cursorHint", { line, col }));
  };
  const statusScheduler =
    typeof requestAnimationFrame === "function" ? rafCoalesce(updateStatusNow) : null;
  const scheduleStatus = (): void => {
    if (statusScheduler) statusScheduler.schedule();
    else updateStatusNow();
  };

  helpers.setLiveTextGetter(() => ta.value);
  helpers.setDirty(ta.value !== initialDraft.savedText);

  ta.addEventListener("input", () => {
    const current: DraftRecord | undefined = store.draftByPath.get(key);
    if (current) {
      current.text = ta.value;
      helpers.setDirty(ta.value !== current.savedText);
    } else {
      const recreated: DraftRecord = {
        text: ta.value,
        savedText: diskText,
        baseSha256: helpers?.getBaseSha256?.() ?? diskSha,
      };
      store.draftByPath.set(key, recreated);
      helpers.setDirty(ta.value !== recreated.savedText);
    }
    scheduleStatus();
  });
  ta.addEventListener("keyup", scheduleStatus);
  ta.addEventListener("click", scheduleStatus);
  ta.addEventListener("keydown", (e: KeyboardEvent) => {
    if (e.isComposing || e.keyCode === 229) return;
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "s") {
      e.preventDefault();
      void actions.onSave(root, data.path, ta.value, helpers);
    } else if ((e.ctrlKey || e.metaKey) && e.key === "Enter" && isTex(data.path)) {
      e.preventDefault();
      void actions.onCompile(root, data.path, helpers);
    } else if (e.key === "Tab" && !e.shiftKey && !e.ctrlKey && !e.metaKey && !e.altKey) {
      e.preventDefault();
      insertTabSpaces(ta);
    }
  });
  updateStatusNow();
  return ta;
}
