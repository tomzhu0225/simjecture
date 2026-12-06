import { closeProjectMenus } from "./menus.ts";
import { confirmAction } from "./dialogs.ts";
import type { CollectionRecord, ConversationRecord, ProjectsRuntime } from "./state.ts";

// i18n-technical-start: sidebar drag-and-drop conversation organization controller
export const CONVERSATION_DRAG_TYPE = "application/x-simjecture-conversation";

export interface DndDeps {
  rt: ProjectsRuntime;
  isEnabled: () => boolean;
  collections: () => CollectionRecord[];
  isRunning: (item: ConversationRecord | null | undefined) => boolean;
  isMoving: () => boolean;
  setMoving: (next: boolean) => void;
  getDragging: () => string | null;
  setDragging: (next: string | null) => void;
  onExpandCollection: (id: string) => void;
  selected: () => string | null;
  setSelected: (id: string | null) => void;
  selectCollection: (id: string | null, navigate?: boolean) => boolean;
  attachMenu: (
    node: HTMLElement,
    target: ConversationRecord | CollectionRecord,
    isCollection?: boolean,
  ) => void;
  refreshConversationFolders: (project: ConversationRecord) => void;
}

export function canDragConversation(deps: DndDeps, conversation: ConversationRecord): boolean {
  return Boolean(
    deps.isEnabled() &&
      deps.collections().length > 0 &&
      !deps.rt.readonly() &&
      !deps.isRunning(conversation),
  );
}

export function bindConversationDraggable(
  deps: DndDeps,
  node: HTMLElement,
  conversation: ConversationRecord,
): void {
  deps.attachMenu(node, conversation, false);
  node.draggable = canDragConversation(deps, conversation);
  node.addEventListener("dragstart", (event) => {
    if (!canDragConversation(deps, conversation) || !event.dataTransfer) {
      event.preventDefault();
      return;
    }
    closeProjectMenus();
    deps.setDragging(conversation.id);
    event.dataTransfer.setData(CONVERSATION_DRAG_TYPE, conversation.id);
    event.dataTransfer.effectAllowed = "move";
  });
  node.addEventListener("dragend", () => {
    deps.setDragging(null);
    document
      .querySelectorAll(".conversation-drop-active")
      .forEach((n) => n.classList.remove("conversation-drop-active"));
  });
}

function highlightNodeFor(node: HTMLElement): HTMLElement {
  if (node.classList.contains("collection-folder")) {
    return node.querySelector<HTMLElement>(".collection-link") || node;
  }
  return node;
}

export function bindDropTarget(
  deps: DndDeps,
  node: HTMLElement | null,
  collection: string | null = null,
): void {
  if (!node) return;
  const allowed = (event: DragEvent): boolean => {
    if (
      deps.rt.readonly() ||
      deps.isMoving() ||
      !Array.from(event.dataTransfer?.types || []).includes(CONVERSATION_DRAG_TYPE)
    ) {
      return false;
    }
    const dragging = deps.getDragging();
    const conversation = dragging ? deps.rt.projects().find((p) => p.id === dragging) : null;
    if (!conversation || deps.isRunning(conversation) || (conversation.collection || null) === collection) {
      return false;
    }
    return !collection || deps.collections().some((c) => c.id === collection);
  };
  node.ondragover = (event) => {
    if (!allowed(event) || !event.dataTransfer) return;
    event.preventDefault();
    event.stopPropagation();
    event.dataTransfer.dropEffect = "move";
    const highlight = highlightNodeFor(node);
    for (const other of document.querySelectorAll(".conversation-drop-active")) {
      if (other !== highlight) other.classList.remove("conversation-drop-active");
    }
    highlight.classList.add("conversation-drop-active");
  };
  node.ondragleave = (event) => {
    if (!node.contains(event.relatedTarget as Node | null)) {
      highlightNodeFor(node).classList.remove("conversation-drop-active");
    }
  };
  // i18n-technical-end
  node.ondrop = async (event) => {
    highlightNodeFor(node).classList.remove("conversation-drop-active");
    node.classList.remove("conversation-drop-active");
    if (!allowed(event) || !event.dataTransfer) return;
    event.preventDefault();
    event.stopPropagation();
    const id = event.dataTransfer.getData(CONVERSATION_DRAG_TYPE);
    if (id !== deps.getDragging()) return;
    const conversation = deps.rt.projects().find((p) => p.id === id);
    if (!conversation || deps.isRunning(conversation) || (conversation.collection || null) === collection) {
      return;
    }
    const target = collection ? deps.collections().find((c) => c.id === collection)?.name : null;
    if (collection && !target) return;
    const message = collection
      ? SimjectureI18n.message("ui.confirm-move-conversation", {
          name: conversation.name,
          target: target || "",
        })
      : SimjectureI18n.message("ui.confirm-ungroup-conversation", { name: conversation.name });
    deps.setMoving(true);
    try {
      const confirmed = await confirmAction({
        title: SimjectureI18n.message(
          collection ? "ui.move-conversation" : "ui.remove-from-project",
        ),
        message,
        confirmLabel: SimjectureI18n.message(collection ? "ui.move" : "ui.remove"),
        opener: node,
      });
      if (!confirmed) return;
      const result = await deps.rt.api<ConversationRecord>("assign-collection", {
        project: id,
        collection,
      });
      if (collection) {
        deps.onExpandCollection(collection);
      }
      if (deps.rt.project()?.id === id) {
        deps.rt.setProject(result);
        if (deps.rt.getView() === "project") deps.setSelected(result.collection || null);
      }
      await deps.rt.reloadProjects();
      if (deps.rt.project()?.id === id) {
        deps.rt.renderProject(true);
        deps.refreshConversationFolders(result);
      }
      if (deps.rt.getView() === "collection") deps.selectCollection(deps.selected(), false);
      deps.rt.notify(
        SimjectureI18n.message(
          collection ? "ui.conversation-moved" : "ui.conversation-removed-from-project",
        ),
      );
    } catch (error) {
      deps.rt.notify(error instanceof Error ? error.message : String(error), true);
    } finally {
      deps.setMoving(false);
      deps.setDragging(null);
    }
  };
}
