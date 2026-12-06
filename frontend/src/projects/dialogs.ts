import { $, createDialog, el } from "../shared/dom.ts";
import { icon } from "../shared/icons.ts";
import { activeSpace } from "../shared/url.ts";
import { workspaceURL } from "../shared/url.ts";
import { restoreButtonFocus } from "./menus.ts";
import type {
  CollectionRecord,
  ConversationRecord,
  ProjectsRuntime,
  WorkspaceSpace,
} from "./state.ts";

export interface ConfirmActionOptions {
  title: unknown;
  message: unknown;
  confirmLabel: unknown;
  danger?: boolean;
  opener?: Element | null;
}

export function confirmAction(options: ConfirmActionOptions): Promise<boolean> {
  if (document.getElementById("organization-confirm-dialog")) return Promise.resolve(false);
  return new Promise((resolve) => {
    let settled = false;
    const done = (value: boolean) => {
      if (!settled) {
        settled = true;
        resolve(value);
      }
    };
    const managed = createDialog({
      className: "organization-dialog",
      ariaLabelledBy: "organization-confirm-title",
      onClose: () => {
        if (!settled) {
          done(false);
          restoreButtonFocus(options.opener);
        }
      },
    });
    const dialog = managed.element;
    dialog.id = "organization-confirm-dialog";

    const heading = el("div", undefined, "dialog-heading");
    const headingTitle = el("h2", options.title);
    headingTitle.id = "organization-confirm-title";
    const dismiss = el("button");
    dismiss.type = "button";
    dismiss.append(icon("close", { size: 14 }));
    SimjectureI18n.attribute(dismiss, "aria-label", () => SimjectureI18n.t("ui.close"));
    dismiss.onclick = () => managed.close();
    heading.append(headingTitle, dismiss);

    const body = el("p", options.message, "organization-confirm-message");
    const actions = el("div", undefined, "form-actions");
    const cancel = el("button", SimjectureI18n.message("ui.cancel"), "secondary");
    cancel.type = "button";
    cancel.id = "organization-confirm-cancel";
    cancel.onclick = () => managed.close();

    const accept = el(
      "button",
      options.confirmLabel,
      options.danger ? "danger-button" : "primary",
    );
    accept.type = "button";
    accept.id = "organization-confirm-accept";
    accept.onclick = () => {
      done(true);
      managed.close();
    };
    actions.append(cancel, accept);
    dialog.append(heading, body, actions);
    managed.open(options.danger ? cancel : accept);
  });
}

export interface RenameDialogDeps {
  rt: ProjectsRuntime;
  collections: () => CollectionRecord[];
  selected: () => string | null;
  selectCollection: (id: string | null, navigate?: boolean) => boolean;
}

export function openRenameDialog(
  deps: RenameDialogDeps,
  conversation: ConversationRecord | CollectionRecord,
  isCollection = false,
  opener: Element | null = null,
): void {
  if (deps.rt.readonly() || document.getElementById("rename-conversation-dialog")) return;
  let saved = false;
  const managed = createDialog({
    className: "organization-dialog",
    ariaLabelledBy: "rename-conversation-title",
    onClose: () => {
      if (!saved) restoreButtonFocus(opener);
    },
  });
  const dialog = managed.element;
  dialog.id = "rename-conversation-dialog";

  const heading = el("div", undefined, "dialog-heading");
  const title = el(
    "h2",
    SimjectureI18n.message(isCollection ? "ui.rename-project" : "ui.rename-conversation"),
  );
  title.id = "rename-conversation-title";
  const dismiss = el("button");
  dismiss.type = "button";
  dismiss.append(icon("close", { size: 14 }));
  SimjectureI18n.attribute(dismiss, "aria-label", () => SimjectureI18n.t("ui.close"));
  heading.append(title, dismiss);

  const form = el("form");
  const label = el("label", SimjectureI18n.message("ui.name"));
  const input = el("input");
  input.id = "rename-conversation-name";
  label.htmlFor = input.id;
  input.value = conversation.name;
  input.maxLength = isCollection ? (deps.rt.hosted() ? 100 : 160) : 200;
  input.required = true;

  const error = managed.errorNode;
  error.hidden = true;

  const actions = el("div", undefined, "form-actions");
  const cancel = el("button", SimjectureI18n.message("ui.cancel"), "secondary");
  cancel.type = "button";
  const save = el("button", SimjectureI18n.message("ui.save"), "primary");
  save.type = "submit";
  actions.append(cancel, save);

  const closeDialog = () => {
    if (!managed.isBusy()) managed.close();
  };
  dismiss.onclick = closeDialog;
  cancel.onclick = closeDialog;

  form.append(label, input, error, actions);
  dialog.append(heading, form);

  form.onsubmit = async (event) => {
    event.preventDefault();
    if (managed.isBusy()) return;
    const trimmed = input.value.trim();
    if (!trimmed) {
      input.focus();
      return;
    }
    managed.setBusy(true);
    save.disabled = true;
    cancel.disabled = true;
    dismiss.disabled = true;
    error.hidden = true;
    try {
      const latest = isCollection
        ? deps.collections().find((c) => c.id === conversation.id) ||
          (conversation as CollectionRecord)
        : conversation;
      const result = isCollection
        ? await deps.rt.api<CollectionRecord>("collections", {
            id: conversation.id,
            name: trimmed,
            description: (latest as CollectionRecord).description || "",
            instructions: (latest as CollectionRecord).instructions || "",
          })
        : await deps.rt.api<ConversationRecord>("rename-conversation", {
            project: conversation.id,
            name: trimmed,
          });
      if (!isCollection && deps.rt.project()?.id === conversation.id) {
        deps.rt.setProject(result as ConversationRecord);
      }
      await deps.rt.reloadProjects();
      if (!isCollection && deps.rt.project()?.id === conversation.id) {
        deps.rt.renderProject(true);
      }
      if (deps.rt.getView() === "collection") {
        deps.selectCollection(deps.selected(), false);
      }
      saved = true;
      managed.setBusy(false);
      managed.close();
    } catch (err) {
      managed.setError(err instanceof Error ? err.message : String(err));
      error.hidden = false;
      managed.setBusy(false);
      save.disabled = false;
      cancel.disabled = false;
      dismiss.disabled = false;
    }
  };
  managed.open(input);
  input.select();
}

export function switchSpace(id: string): void {
  let hash = "";
  try {
    localStorage.setItem(`simjecture-route-${activeSpace()}`, location.hash);
    hash = localStorage.getItem(`simjecture-route-${id}`) || "";
  } catch {
    // Ignore storage failures.
  }
  location.href = workspaceURL("/workspace", id) + hash;
}

export function openCollectionEditor(
  rt: ProjectsRuntime,
  setEditing: (id: string | null) => void,
  record: CollectionRecord | null = null,
): void {
  setEditing(record?.id || null);
  const titleEl = $("collection-editor-title");
  if (titleEl) {
    SimjectureI18n.bindText(titleEl, () =>
      record ? SimjectureI18n.t("ui.project-settings") : SimjectureI18n.t("ui.new-project"),
    );
  }
  const nameInput = $<HTMLInputElement>("collection-name");
  const summaryInput = $<HTMLTextAreaElement>("collection-summary");
  const guidanceInput = $<HTMLTextAreaElement>("collection-guidance");
  const errorEl = $("collection-error");
  const dialog = $<HTMLDialogElement>("collection-dialog");
  if (nameInput) {
    nameInput.maxLength = rt.hosted() ? 100 : 160;
    nameInput.value = record?.name || "";
  }
  if (summaryInput) summaryInput.value = record?.description || "";
  if (guidanceInput) guidanceInput.value = record?.instructions || "";
  if (errorEl) SimjectureI18n.content(errorEl, "");
  if (dialog && !dialog.open) dialog.showModal();
  nameInput?.focus();
}

export function openSpacesDialog(
  rt: ProjectsRuntime,
  spaces: WorkspaceSpace[],
  spaceNameFn: (space: WorkspaceSpace) => string,
): void {
  const list = $("spaces-list");
  const dialog = $<HTMLDialogElement>("spaces-dialog");
  if (!list || !dialog) return;
  list.replaceChildren();
  const current = activeSpace();
  for (const space of spaces) {
    const button = el("button", undefined, "space-choice");
    button.type = "button";
    const isCurrent = space.id === current;
    button.append(
      el("span", SimjectureI18n.live(() => spaceNameFn(space))),
      icon(isCurrent ? "check" : "external", { size: 14 }),
    );
    if (isCurrent) button.setAttribute("aria-current", "true");
    button.onclick = () => (isCurrent ? dialog.close() : switchSpace(space.id));
    list.append(button);
  }
  const form = $<HTMLFormElement>("create-space-form");
  if (form) form.hidden = rt.readonly();
  const newSpaceInput = $<HTMLInputElement>("new-space-name");
  if (newSpaceInput) {
    newSpaceInput.value = "";
    newSpaceInput.maxLength = rt.hosted() ? 100 : 160;
  }
  const spaceError = $("space-error");
  if (spaceError) SimjectureI18n.content(spaceError, "");
  if (!dialog.open) dialog.showModal();
}
