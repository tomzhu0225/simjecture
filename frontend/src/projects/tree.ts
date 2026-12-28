import { $, el } from "../shared/dom.ts";
import { icon } from "../shared/icons.ts";
import type { CollectionRecord, ConversationRecord, ProjectsRuntime } from "./state.ts";

export interface TreeDeps {
  rt: ProjectsRuntime;
  collections: () => CollectionRecord[];
  selected: () => string | null;
  setSelectedSilent: (id: string | null) => void;
  expanded: Set<string>;
  isRunning: (item: ConversationRecord | null | undefined) => boolean;
  onToggleExpand: (id: string, open: boolean) => void;
  onSelectCollection: (id: string) => void;
  attachOrder: (folder: HTMLElement, row: HTMLElement, id: string) => void;
  attachDraggable: (node: HTMLElement, conversation: ConversationRecord) => void;
  attachMenu: (
    node: HTMLElement,
    target: ConversationRecord | CollectionRecord,
    isCollection?: boolean,
  ) => void;
  attachDropTarget: (node: HTMLElement, collection: string | null) => void;
  canDrag: (conversation: ConversationRecord) => boolean;
}

export function buildConversationRow(
  deps: TreeDeps,
  project: ConversationRecord,
  extraClass = "",
): HTMLDivElement {
  const button = el("button", undefined, "project-link");
  button.type = "button";
  SimjectureI18n.content(button, project.name);
  SimjectureI18n.attribute(button, "title", () => project.name);
  const active = project.id === deps.rt.project()?.id;
  button.classList.toggle("selected", active);
  if (active) button.setAttribute("aria-current", "page");
  if (project.cli_attached) button.dataset.cliAttached = "true";
  button.onclick = () => {
    deps.rt.openProject(project.id).catch((e: unknown) => {
      deps.rt.notify(e instanceof Error ? e.message : String(e), true);
    });
  };
  const row = el(
    "div",
    undefined,
    extraClass ? `conversation-row ${extraClass}` : "conversation-row",
  );
  row.dataset.projectId = project.id;
  deps.attachDraggable(row, project);
  row.append(button);
  return row;
}

export function toggleFolderInPlace(
  folder: HTMLElement,
  isExpanded: boolean,
): void {
  folder.classList.toggle("is-expanded", isExpanded);
  const toggle = folder.querySelector<HTMLButtonElement>(".collection-toggle");
  if (toggle) {
    toggle.setAttribute("aria-expanded", String(isExpanded));
    const toggleKey = isExpanded
      ? "workspace.projects.collapseFolder"
      : "workspace.projects.expandFolder";
    SimjectureI18n.attribute(toggle, "aria-label", () => SimjectureI18n.t(toggleKey));
    SimjectureI18n.attribute(toggle, "title", () => SimjectureI18n.t(toggleKey));
  }
  const link = folder.querySelector<HTMLButtonElement>(".collection-link");
  const currentIcon = link?.querySelector(".collection-folder-icon");
  const desiredKind = isExpanded ? "folder-open" : "folder";
  if (currentIcon && currentIcon.getAttribute("data-folder-icon") !== desiredKind) {
    const nextIcon = icon(desiredKind, { size: 14, className: "collection-folder-icon" });
    nextIcon.setAttribute("data-folder-icon", desiredKind);
    currentIcon.replaceWith(nextIcon);
  }
  const childList = folder.querySelector<HTMLElement>(".collection-children");
  if (childList) childList.hidden = !isExpanded;
}

export function buildCollectionListKey(
  deps: TreeDeps,
  byCollection: Map<string, ConversationRecord[]>,
): string {
  const activeProjectId = deps.rt.project()?.id || null;
  const cols = deps.collections();
  return JSON.stringify([
    deps.selected(),
    deps.rt.getView(),
    activeProjectId,
    deps.rt.readonly(),
    [...deps.expanded].sort(),
    cols.map((c) => [c.id, c.name]),
    cols.map((c) =>
      (byCollection.get(c.id) || []).map((p) => [
        p.id,
        p.name,
        deps.isRunning(p),
        Boolean(p.cli_attached),
      ]),
    ),
  ]);
}

function createCollectionFolderNode(
  deps: TreeDeps,
  collection: CollectionRecord,
  isExpanded: boolean,
): HTMLDivElement {
  const folder = el("div", undefined, "collection-folder");
  folder.dataset.collectionId = collection.id;

  const row = el("div", undefined, "collection-folder-row");
  const toggle = el("button", undefined, "collection-toggle");
  toggle.type = "button";
  toggle.append(icon("chevron-right", { size: 12, className: "collection-chevron" }));
  toggle.onclick = (e) => {
    e.stopPropagation();
    deps.onToggleExpand(collection.id, !deps.expanded.has(collection.id));
  };

  const button = el("button", undefined, "collection-link");
  button.type = "button";
  const folderSvg = icon(isExpanded ? "folder-open" : "folder", {
    size: 14,
    className: "collection-folder-icon",
  });
  folderSvg.setAttribute("data-folder-icon", isExpanded ? "folder-open" : "folder");
  button.append(folderSvg, el("span", collection.name, "collection-link-name"));
  button.onclick = () => deps.onSelectCollection(collection.id);
  deps.attachMenu(button, collection, true);
  deps.attachDropTarget(button, collection.id);

  const count = el("span", "0", "collection-count");
  count.setAttribute("aria-hidden", "true");
  row.append(toggle, button, count);
  deps.attachOrder(folder, row, collection.id);
  deps.attachMenu(row, collection, true);

  const childList = el("div", undefined, "collection-children");
  childList.setAttribute("role", "group");
  deps.attachDropTarget(folder, collection.id);
  folder.append(row, childList);
  return folder;
}

export function reconcileCollectionTree(
  deps: TreeDeps,
  byCollection: Map<string, ConversationRecord[]>,
): void {
  const host = $("collection-list");
  if (!host) return;
  const activeProjectId = deps.rt.project()?.id || null;
  const existing = new Map<string, HTMLDivElement>();
  for (const child of Array.from(host.children)) {
    const elNode = child as HTMLDivElement;
    if (elNode.dataset.collectionId) {
      existing.set(elNode.dataset.collectionId, elNode);
    }
  }

  let cursor: ChildNode | null = host.firstChild;
  for (const collection of deps.collections()) {
    const children = byCollection.get(collection.id) || [];
    const isExpanded = deps.expanded.has(collection.id);
    const hasActiveChild = Boolean(
      activeProjectId && children.some((p) => p.id === activeProjectId),
    );
    let folder = existing.get(collection.id);
    if (!folder) {
      folder = createCollectionFolderNode(deps, collection, isExpanded);
    } else {
      existing.delete(collection.id);
    }

    folder.classList.toggle("has-active-child", hasActiveChild);
    toggleFolderInPlace(folder, isExpanded);

    const button = folder.querySelector<HTMLButtonElement>(".collection-link");
    if (button) {
      const nameSpan = button.querySelector<HTMLElement>(".collection-link-name");
      if (nameSpan && nameSpan.textContent !== collection.name) {
        SimjectureI18n.content(nameSpan, collection.name);
      }
      SimjectureI18n.attribute(button, "title", () => collection.name);
      const isSelected = deps.selected() === collection.id && deps.rt.getView() === "collection";
      button.classList.toggle("selected", isSelected);
      if (isSelected) button.setAttribute("aria-current", "page");
      else button.removeAttribute("aria-current");
    }

    const count = folder.querySelector<HTMLElement>(".collection-count");
    if (count) count.textContent = String(children.length);

    const childList = folder.querySelector<HTMLElement>(".collection-children");
    if (childList) {
      childList.setAttribute("aria-label", collection.name);
      childList.replaceChildren();
      if (children.length) {
        for (const child of children) {
          childList.append(buildConversationRow(deps, child, "collection-child-row"));
        }
      } else {
        childList.append(
          SimjectureI18n.text(
            el("p", undefined, "collection-children-empty"),
            "workspace.projects.folderEmpty",
          ),
        );
      }
    }

    if (folder !== cursor) host.insertBefore(folder, cursor);
    cursor = folder.nextSibling;
  }

  while (cursor) {
    const next = cursor.nextSibling;
    cursor.remove();
    cursor = next;
  }
}

export function renderHomeAndPicker(
  deps: TreeDeps,
  lastPickerKey: string | null,
): string | null {
  const cols = deps.collections();
  const current = cols.find((c) => c.id === deps.selected()) || null;
  if (!current && deps.selected() !== null) {
    deps.setSelectedSilent(null);
  }
  const homeColBar = $("home-collection-bar");
  const homeCol = $("home-collection");
  const homeColClear = $("home-collection-clear");
  if (homeColBar) homeColBar.hidden = !current;
  if (homeColClear) homeColClear.hidden = !current;
  if (homeCol) {
    homeCol.hidden = !current;
    if (current) {
      homeCol.replaceChildren(icon("project-box", { size: 14 }), el("span", current.name));
      SimjectureI18n.attribute(homeCol, "aria-label", () => current.name);
    } else {
      homeCol.replaceChildren();
      homeCol.removeAttribute("aria-label");
    }
  }
  const pickerLabel = $("conversation-collection-label");
  if (pickerLabel) pickerLabel.hidden = !cols.length;
  const picker = $<HTMLSelectElement>("conversation-collection");
  let nextKey = lastPickerKey;
  if (picker) {
    const computedKey = JSON.stringify(cols.map((c) => [c.id, c.name]));
    if (computedKey !== lastPickerKey) {
      nextKey = computedKey;
      picker.replaceChildren(
        SimjectureI18n.bindText(new Option("", ""), () => SimjectureI18n.t("ui.no-project")),
      );
      for (const item of cols) picker.add(new Option(item.name, item.id));
    }
    picker.value = deps.rt.project()?.collection || "";
    picker.disabled =
      deps.rt.readonly() || !deps.rt.project() || Boolean(deps.rt.project()?.running);
  }
  return nextKey;
}
