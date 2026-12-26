import { el } from "../shared/dom.ts";
import { icon } from "../shared/icons.ts";
import {
  resetIfProjectChanged,
  snapBucket,
  suggestVersionName,
  type WritingStore,
} from "./state.ts";
import {
  isStudyRootId,
  msg,
  normRoot,
  t,
  type WritingExtHelpers,
  type WritingFileData,
  type WritingSnapshotCreateResponse,
} from "./types.ts";

export type ConflictChoice = "cancel" | "reload" | "overwrite";

export function openConflictDialog(path: string): Promise<ConflictChoice> {
  return new Promise((resolve) => {
    if (document.getElementById("writing-conflict-dialog")) {
      resolve("cancel");
      return;
    }
    const opener = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    let settled = false;
    const done = (choice: ConflictChoice): void => {
      if (!settled) {
        settled = true;
        resolve(choice);
      }
    };
    const dialog = el("dialog", undefined, "organization-dialog writing-version-dialog");
    dialog.id = "writing-conflict-dialog";
    dialog.setAttribute("aria-labelledby", "writing-conflict-title");

    const heading = el("div", undefined, "dialog-heading");
    const title = el("h2", msg("workspace.writing.conflictTitle"));
    title.id = "writing-conflict-title";
    const dismiss = el("button");
    dismiss.type = "button";
    dismiss.append(icon("close", { size: 14 }));
    SimjectureI18n.attribute(dismiss, "aria-label", () => t("ui.close"));
    dismiss.onclick = () => {
      done("cancel");
      dialog.close();
    };
    heading.append(title, dismiss);

    const body = el(
      "p",
      msg("workspace.writing.conflictMessage", { path }),
      "organization-confirm-message",
    );
    const actions = el("div", undefined, "form-actions");
    const cancelBtn = el("button", msg("ui.cancel"), "secondary");
    cancelBtn.type = "button";
    cancelBtn.dataset.conflictAction = "cancel";
    cancelBtn.onclick = () => {
      done("cancel");
      dialog.close();
    };
    const reloadBtn = el("button", msg("workspace.writing.conflictReload"), "secondary");
    reloadBtn.type = "button";
    reloadBtn.dataset.conflictAction = "reload";
    reloadBtn.onclick = () => {
      done("reload");
      dialog.close();
    };
    const overwriteBtn = el("button", msg("workspace.writing.conflictOverwrite"), "primary");
    overwriteBtn.type = "button";
    overwriteBtn.dataset.conflictAction = "overwrite";
    overwriteBtn.onclick = () => {
      done("overwrite");
      dialog.close();
    };
    actions.append(cancelBtn, reloadBtn, overwriteBtn);
    dialog.append(heading, body, actions);
    document.body.append(dialog);
    dialog.addEventListener("close", () => {
      dialog.remove();
      done("cancel");
      if (opener && opener.isConnected) opener.focus({ preventScroll: true });
    });
    dialog.showModal();
    reloadBtn.focus();
  });
}

export interface SaveVersionDialogDeps {
  fetchSnapshots: (pid: string, root: string, opts?: { force?: boolean }) => Promise<void>;
  flushAllDirtyDraftsInRoot: (
    root: string,
    activePath: string,
    helpers: WritingExtHelpers,
  ) => Promise<boolean>;
}

export function openSaveVersionDialog(
  store: WritingStore,
  file: WritingFileData,
  helpers: WritingExtHelpers,
  deps: SaveVersionDialogDeps,
): void {
  const ctx = store.ctx;
  const pid = resetIfProjectChanged(store);
  const root = normRoot(helpers?.getRoot?.());
  if (
    !ctx ||
    !pid ||
    ctx.readonly?.() ||
    isStudyRootId(root) ||
    helpers?.isRootReadOnly?.() ||
    document.getElementById("writing-save-version-dialog")
  ) {
    return;
  }

  const opener = document.activeElement instanceof HTMLElement ? document.activeElement : null;
  let userEdited = false;
  let submitting = false;

  const dialog = el("dialog", undefined, "organization-dialog writing-version-dialog");
  dialog.id = "writing-save-version-dialog";
  dialog.setAttribute("aria-labelledby", "writing-save-version-title");
  dialog.addEventListener("cancel", (e) => {
    if (submitting) e.preventDefault();
  });

  const heading = el("div", undefined, "dialog-heading");
  const title = el("h2", msg("workspace.writing.saveVersionTitle"));
  title.id = "writing-save-version-title";
  const dismiss = el("button");
  dismiss.type = "button";
  dismiss.append(icon("close", { size: 14 }));
  SimjectureI18n.attribute(dismiss, "aria-label", () => t("ui.close"));
  dismiss.onclick = () => {
    if (!submitting) dialog.close();
  };
  heading.append(title, dismiss);

  const form = el("form");
  const label = el("label", msg("workspace.writing.saveVersionLabel"));
  label.htmlFor = "writing-version-name";
  const input = el("input");
  input.id = "writing-version-name";
  input.type = "text";
  input.required = true;
  input.maxLength = 64;
  input.value = suggestVersionName(store, pid, root);
  input.addEventListener("input", () => {
    userEdited = true;
  });
  SimjectureI18n.attribute(input, "placeholder", () => t("workspace.writing.saveVersionPlaceholder"));

  const errEl = el("p", "", "form-error error-text");
  errEl.setAttribute("role", "alert");
  errEl.hidden = true;

  const actions = el("div", undefined, "form-actions");
  const cancel = el("button", msg("ui.cancel"), "secondary");
  cancel.type = "button";
  cancel.onclick = () => {
    if (!submitting) dialog.close();
  };
  const submit = el("button", msg("workspace.writing.saveVersionSubmit"), "primary");
  submit.type = "submit";
  actions.append(cancel, submit);
  form.append(label, input, errEl, actions);

  void deps.fetchSnapshots(pid, root).then(() => {
    if (!userEdited && pid === store.activeProjectId && dialog.isConnected && input.isConnected) {
      input.value = suggestVersionName(store, pid, root);
      if (document.activeElement === input) input.select();
    }
  });

  form.onsubmit = async (event) => {
    event.preventDefault();
    if (submitting || ctx.project()?.id !== pid) return;
    const name = input.value.trim();
    if (!name) return;
    submitting = true;
    errEl.hidden = true;
    submit.disabled = true;
    cancel.disabled = true;
    SimjectureI18n.content(submit, msg("workspace.writing.saveVersionSaving"));
    try {
      if (!(await deps.flushAllDirtyDraftsInRoot(root, file.path, helpers))) {
        submitting = false;
        submit.disabled = false;
        cancel.disabled = false;
        SimjectureI18n.content(submit, msg("workspace.writing.saveVersionSubmit"));
        return;
      }
      const payload: Record<string, unknown> = {
        project_id: pid,
        scope: "conversation",
        name,
      };
      if (root !== "conversation") payload.root = root;
      const res = await ctx.api<WritingSnapshotCreateResponse>("writing/snapshot", payload);
      if (pid !== store.activeProjectId) {
        if (dialog.open) dialog.close();
        return;
      }
      const rec = snapBucket(store, pid, root);
      rec.list = Array.isArray(res.snapshots) ? res.snapshots : rec.list;
      rec.loaded = true;
      store.latexdiffByKey.clear();
      submitting = false;
      if (dialog.open) dialog.close();
      ctx.notify(msg("workspace.writing.versionSaved", { name: res.snapshot?.name || name }));
      helpers?.rerender?.();
    } catch (err) {
      submitting = false;
      if (!dialog.isConnected) return;
      errEl.textContent = err instanceof Error ? err.message : String(err);
      errEl.hidden = false;
      submit.disabled = false;
      cancel.disabled = false;
      SimjectureI18n.content(submit, msg("workspace.writing.saveVersionSubmit"));
      input.focus();
    }
  };

  dialog.append(heading, form);
  document.body.append(dialog);
  dialog.addEventListener("close", () => {
    dialog.remove();
    if (opener && opener.isConnected) opener.focus({ preventScroll: true });
  });
  dialog.showModal();
  input.focus();
  input.select();
}
