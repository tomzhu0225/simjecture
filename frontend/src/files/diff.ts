import { dataEl, el } from "../shared/dom.ts";
import {
  type FileContentResponse,
  type FilesContext,
  type FilesDiffOption,
  type FilesExtHelpers,
  type FilesExtension,
  GIT_HEAD,
  type StructuredDiff,
} from "./types.ts";

// i18n-technical-start: structured diff line type allowlist and session diff baseline store
const VALID_DIFF_LINE_TYPES = new Set(["add", "del", "hunk", "ctx"]);

export interface SessionAgainstStore {
  byPath: Map<string, string>;
  last: { root: string; against: string };
}

export function createSessionAgainstStore(): SessionAgainstStore {
  return {
    byPath: new Map<string, string>(),
    last: { root: "", against: "" },
  };
}

export function clearSessionAgainst(store: SessionAgainstStore): void {
  store.byPath.clear();
  store.last = { root: "", against: "" };
}

export function pruneNonGitAgainst(store: SessionAgainstStore): void {
  for (const [k, v] of store.byPath.entries()) {
    if (v && v !== GIT_HEAD) store.byPath.delete(k);
  }
  if (store.last.against && store.last.against !== GIT_HEAD) {
    store.last = { root: "", against: "" };
  }
}

export function buildStructuredDiff(diff: StructuredDiff | null | undefined): HTMLElement {
  const diffWrap = el("div", undefined, "file-viewer-diff");
  for (const line of diff?.lines || []) {
    const lineType = VALID_DIFF_LINE_TYPES.has(line.type) ? line.type : "ctx";
    const row = dataEl("div", undefined, `file-diff-line ${lineType}`);
    const prefix =
      lineType === "add" ? "+" : lineType === "del" ? "-" : lineType === "hunk" ? "@" : " ";
    row.append(
      dataEl("span", line.old_line == null ? "" : String(line.old_line), "file-diff-num"),
      dataEl("span", line.new_line == null ? "" : String(line.new_line), "file-diff-num"),
      dataEl("span", prefix),
      dataEl("span", line.text || ""),
    );
    diffWrap.append(row);
  }
  if (diff?.truncated) {
    diffWrap.append(
      el("div", SimjectureI18n.message("workspace.files.truncated"), "writing-empty-note"),
    );
  }
  return diffWrap;
}
// i18n-technical-end

export function renderDiffPanel(
  body: HTMLElement,
  data: FileContentResponse,
  ctx: FilesContext,
  exts: FilesExtension[],
  extHelpers: FilesExtHelpers,
): void {
  const against = extHelpers?.getAgainst?.() || "";
  const rootIsGit = Boolean(extHelpers?.isRootGit?.());
  const extraOpts: Array<FilesDiffOption & { ext: FilesExtension }> = [];
  let customVal = "";
  let customOwner: FilesExtension | null = null;
  for (const ext of exts) {
    const opts = ext.getDiffOptions?.(data, ctx, extHelpers) || [];
    for (const o of opts) extraOpts.push({ ...o, ext });
    const activeCustom = ext.getCustomDiffValue?.(data, ctx, extHelpers);
    if (activeCustom) {
      customVal = activeCustom;
      customOwner = ext;
    }
  }
  const showBar = rootIsGit || extraOpts.length > 0 || Boolean(against) || Boolean(customVal);
  if (!showBar) {
    if (data.diff?.has_diff) body.append(buildStructuredDiff(data.diff));
    else body.append(el("p", SimjectureI18n.message("workspace.writing.noTurnDiff"), "writing-empty-note"));
    return;
  }

  const shell = el("div", undefined, "file-diff-compare-shell");
  const bar = el("div", undefined, "file-diff-compare-bar");
  const lbl = el("label", SimjectureI18n.message("workspace.writing.compareWith"));
  lbl.htmlFor = "file-diff-compare-select";
  const select = el("select", undefined, "file-diff-compare-select");
  select.id = "file-diff-compare-select";

  const optionValues = new Set<string>([""]);
  const turnOpt = el("option", SimjectureI18n.message("workspace.writing.compareThisTurn"));
  turnOpt.value = "";
  select.append(turnOpt);
  if (rootIsGit) {
    const gitOpt = el("option", SimjectureI18n.message("workspace.writing.compareGitHead"));
    gitOpt.value = GIT_HEAD;
    optionValues.add(GIT_HEAD);
    select.append(gitOpt);
  }
  for (const item of extraOpts) {
    const opt = el("option", item.label);
    opt.value = item.value;
    optionValues.add(item.value);
    select.append(opt);
  }
  const targetVal = customVal || against;
  if (targetVal && !optionValues.has(targetVal)) {
    const pendingOpt = dataEl("option", targetVal);
    pendingOpt.value = targetVal;
    select.append(pendingOpt);
  }
  select.value = targetVal;
  select.onchange = () => {
    const val = select.value;
    for (const ext of exts) {
      if (ext.onDiffOptionSelect?.(val, data, ctx, extHelpers)) return;
    }
    extHelpers?.setAgainst?.(val);
  };
  bar.append(lbl, select);

  const content = el("div", undefined, "file-diff-compare-content");
  if (customVal && customOwner?.renderCustomDiff?.(customVal, content, data, ctx, extHelpers)) {
    // Custom diff (e.g. latexdiff PDF) rendered by plugin.
  } else if (data.diff?.has_diff) {
    content.append(buildStructuredDiff(data.diff));
  } else {
    const emptyMsg =
      against === GIT_HEAD
        ? SimjectureI18n.message("workspace.writing.noChangesGitHead")
        : against
          ? SimjectureI18n.message("workspace.writing.noChangesAgainst", { name: against })
          : SimjectureI18n.message("workspace.writing.noTurnDiff");
    content.append(el("p", emptyMsg, "writing-empty-note"));
  }
  shell.append(bar, content);
  body.append(shell);
}
