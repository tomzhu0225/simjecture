import { projectOrdering } from "./order.ts";
import { $, el } from "../shared/dom.ts";
import { workspaceURL } from "../shared/url.ts";
import {
  confirmAction,
  openCollectionEditor,
  openRenameDialog,
  openSpacesDialog,
  switchSpace,
} from "./dialogs.ts";
import { bindConversationDraggable, bindDropTarget, canDragConversation } from "./dnd.ts";
import type { DndDeps } from "./dnd.ts";
import { createWorkspaceFolders } from "./folders.ts";
import type { WorkspaceFoldersApi } from "./folders.ts";
import { closeProjectMenus, openProjectContextMenu, restoreButtonFocus } from "./menus.ts";
import {
  createWorkspaceResources,
  extractContextFromInit,
  loadExpandedSet,
  resolveProjectsRuntime,
  saveExpandedSet,
  spaceDisplayName,
} from "./state.ts";
import type {
  CollectionRecord,
  ConversationRecord,
  ProjectsBootstrapData,
  ProjectsContext,
  WorkspaceResourcesApi,
  WorkspaceSpace,
} from "./state.ts";
import {
  buildCollectionListKey,
  buildConversationRow,
  reconcileCollectionTree,
  renderHomeAndPicker,
  toggleFolderInPlace,
} from "./tree.ts";
import type { TreeDeps } from "./tree.ts";

export { createWorkspaceFolders, createWorkspaceResources, workspaceURL };
export type { ProjectsBootstrapData, ProjectsContext, WorkspaceFoldersApi, WorkspaceResourcesApi };

export interface WorkspaceProjectsApi {
  init(
    dataOrCtx?: ProjectsBootstrapData | ProjectsContext | null,
    maybeCtx?: ProjectsContext | null,
  ): void;
  update(data: ProjectsBootstrapData): void;
  render(): void;
  promote(id: string | null | undefined): void;
  select(id: string | null | undefined, navigate?: boolean): boolean;
  draggable(node: HTMLElement, conversation: ConversationRecord): void;
  rename(
    conversation: ConversationRecord | CollectionRecord,
    collection?: boolean,
    opener?: Element | null,
  ): void;
  confirmAction: typeof confirmAction;
  isInteracting(): boolean;
  isGrouped(project: ConversationRecord | null | undefined): boolean;
  conversationRow(project: ConversationRecord, extraClass?: string): HTMLDivElement;
  selected(): string | null;
  setSelected(id: string | null | undefined): void;
}

export function createWorkspaceProjects(
  foldersApi?: WorkspaceFoldersApi,
): WorkspaceProjectsApi {
  let ctx: ProjectsContext | null = null;
  const rt = resolveProjectsRuntime(() => ctx);
  let enabled = false;
  let boundDom = false;
  let spaces: WorkspaceSpace[] = [];
  let collections: CollectionRecord[] = [];
  const order = projectOrdering(() => collections, render);
  let selected: string | null = null;
  let editing: string | null = null;
  let dragging: string | null = null;
  let moving = false;
  let collectionListKey: string | null = null;
  let collectionPickerKey: string | null = null;
  let lastAutoExpandedProject: string | null = null;
  let lastAutoExpandedCollection: string | null = null;
  let deleteOpener: Element | null = null;
  const expandedCollections = new Set<string>();

  const folders = (): WorkspaceFoldersApi | undefined =>
    foldersApi ?? (window as unknown as { WorkspaceFolders?: WorkspaceFoldersApi }).WorkspaceFolders;

  const isGrouped = (project: ConversationRecord | null | undefined): boolean =>
    Boolean(enabled && project?.collection && collections.some((c) => c.id === project.collection));

  const isRunning = (item: ConversationRecord | null | undefined): boolean =>
    Boolean(item?.running || (rt.project()?.id === item?.id && rt.project()?.running));

  const isInteracting = (): boolean =>
    Boolean(
      order.dragging() ||
        dragging ||
        moving ||
        document.querySelector(
          ".conversation-context-menu, #organization-confirm-dialog, #rename-conversation-dialog, .folder-dialog, .refs-autocomplete",
        ),
    );

  function setExpanded(id: string, open: boolean): void {
    if (!id) return;
    if (open) expandedCollections.add(id);
    else expandedCollections.delete(id);
    saveExpandedSet(expandedCollections);
    const folder = document.querySelector<HTMLElement>(
      `#collection-list .collection-folder[data-collection-id="${CSS.escape(id)}"]`,
    );
    if (folder) {
      toggleFolderInPlace(folder, open);
      collectionListKey = null;
      return;
    }
    collectionListKey = null;
    render();
  }

  async function deleteCollection(
    collection: CollectionRecord,
    opener: Element | null = null,
  ): Promise<void> {
    if (rt.readonly() || moving) return;
    moving = true;
    try {
      const confirmed = await confirmAction({
        title: SimjectureI18n.message("ui.delete-project-menu"),
        message: SimjectureI18n.message(
          rt.hosted() ? "ui.confirm-delete-project-hosted" : "ui.confirm-delete-project",
          { name: collection.name },
        ),
        confirmLabel: SimjectureI18n.message("ui.delete-project-menu"),
        danger: true,
        opener,
      });
      if (!confirmed) return;
      await rt.api("delete-collection", { id: collection.id, confirm: collection.id });
      expandedCollections.delete(collection.id);
      saveExpandedSet(expandedCollections);
      folders()?.clearCollectionCache?.(collection.id);
      const viewingDeleted = selected === collection.id;
      if (rt.project()?.collection === collection.id) await rt.refreshProject();
      if (viewingDeleted) selected = null;
      await rt.reloadProjects();
      if (viewingDeleted && rt.getView() === "collection") rt.setView("home");
      else if (rt.getView() === "collection") select(selected, false);
      rt.notify(SimjectureI18n.message("ui.project-deleted-kept-conversations"));
    } catch (error) {
      rt.notify(error instanceof Error ? error.message : String(error), true);
    } finally {
      moving = false;
    }
  }

  function attachConversationMenu(
    node: HTMLElement,
    target: ConversationRecord | CollectionRecord,
    isCollection = false,
  ): void {
    const open = (event: MouseEvent | KeyboardEvent) => {
      if (rt.readonly()) return;
      event.preventDefault();
      event.stopPropagation();
      const rect = node.getBoundingClientRect();
      const isMouse = event instanceof MouseEvent;
      const anchored =
        event.type === "keydown" || (isMouse && event.clientX === 0 && event.clientY === 0);
      const x = anchored ? rect.left : (event as MouseEvent).clientX;
      const y = anchored ? rect.bottom : (event as MouseEvent).clientY;
      openProjectContextMenu({
        x,
        y,
        anchor: node,
        id: isCollection ? "collection-context-menu" : "conversation-context-menu",
        ariaLabel: target.name,
        items: [
          {
            label: SimjectureI18n.message(
              isCollection ? "ui.rename-project" : "ui.rename-conversation",
            ),
            onSelect: () => {
              rename(target, isCollection, node);
            },
          },
          {
            label: SimjectureI18n.message(
              isCollection ? "ui.delete-project-menu" : "ui.conversation-menu-delete",
            ),
            danger: true,
            onSelect: () => {
              if (isCollection) {
                void deleteCollection(target as CollectionRecord, node);
                return;
              }
              const conv = target as ConversationRecord;
              deleteOpener = node;
              const delForm = $("delete-form");
              if (delForm) delForm.dataset.project = conv.id;
              const delName = $("delete-name");
              if (delName) SimjectureI18n.content(delName, conv.name);
              const delPath = $("delete-path");
              if (delPath) SimjectureI18n.content(delPath, conv.path || conv.id);
              const delErr = $("delete-error");
              if (delErr) delErr.hidden = true;
              const delDialog = $<HTMLDialogElement>("delete-dialog");
              if (delDialog && !delDialog.open) delDialog.showModal();
              $("cancel-delete")?.focus();
            },
          },
        ],
      });
    };
    node.addEventListener("contextmenu", open);
    node.addEventListener("keydown", (event) => {
      if (event.key === "ContextMenu" || (event.shiftKey && event.key === "F10")) {
        open(event);
      }
    });
  }

  const dndDeps: DndDeps = {
    rt,
    isEnabled: () => enabled,
    collections: () => collections,
    isRunning,
    isMoving: () => moving,
    setMoving: (next) => {
      moving = next;
    },
    getDragging: () => dragging,
    setDragging: (next) => {
      dragging = next;
    },
    onExpandCollection: (id) => {
      expandedCollections.add(id);
      saveExpandedSet(expandedCollections);
    },
    selected: () => selected,
    setSelected: (id) => {
      selected = id;
    },
    selectCollection: (id, navigate) => select(id, navigate),
    attachMenu: attachConversationMenu,
    refreshConversationFolders: (proj) => {
      folders()?.renderConversation?.(proj, { forceFetch: true });
    },
  };

  const treeDeps: TreeDeps = {
    attachOrder: order.attach,
    rt,
    collections: () => collections,
    selected: () => selected,
    setSelectedSilent: (id) => {
      selected = id;
    },
    expanded: expandedCollections,
    isRunning,
    onToggleExpand: setExpanded,
    onSelectCollection: (id) => {
      select(id);
    },
    attachDraggable: (node, conv) => bindConversationDraggable(dndDeps, node, conv),
    attachMenu: attachConversationMenu,
    attachDropTarget: (node, col) => bindDropTarget(dndDeps, node, col),
    canDrag: (conv) => canDragConversation(dndDeps, conv),
  };

  function draggable(node: HTMLElement, conversation: ConversationRecord): void {
    bindConversationDraggable(dndDeps, node, conversation);
  }

  function rename(
    conversation: ConversationRecord | CollectionRecord,
    collection = false,
    opener: Element | null = null,
  ): void {
    openRenameDialog(
      {
        rt,
        collections: () => collections,
        selected: () => selected,
        selectCollection: (id, navigate) => select(id, navigate),
      },
      conversation,
      collection,
      opener,
    );
  }

  function bindDomEvents(): void {
    if (boundDom) return;
    boundDom = true;
    const switcher = $("workspace-switcher");
    if (switcher) switcher.onclick = () => openSpacesDialog(rt, spaces, spaceDisplayName);
    const newColBtn = $("new-collection");
    if (newColBtn) newColBtn.onclick = () => openCollectionEditor(rt, (id) => { editing = id; });
    const colNewChat = $("collection-new-chat");
    if (colNewChat) colNewChat.onclick = () => rt.newConversation(selected);
    const editCol = $("edit-collection");
    if (editCol) {
      editCol.onclick = () => {
        const found = collections.find((c) => c.id === selected);
        if (!found) return;
        openCollectionEditor(rt, (id) => { editing = id; }, found);
      };
    }
    const homeCol = $("home-collection");
    if (homeCol) homeCol.onclick = () => select(selected);
    const homeColClear = $("home-collection-clear");
    if (homeColClear) {
      homeColClear.onclick = () => {
        selected = null;
        render();
        if (typeof location !== "undefined" && location.hash !== "#home") {
          if (typeof history !== "undefined" && typeof history.replaceState === "function") {
            history.replaceState(null, "", "#home");
          } else {
            location.hash = "#home";
          }
        }
        $<HTMLTextAreaElement>("first-request")?.focus();
      };
    }
    for (const button of document.querySelectorAll<HTMLElement>("[data-close-organization]")) {
      button.onclick = () => {
        const targetId = button.dataset.closeOrganization;
        if (targetId) $<HTMLDialogElement>(targetId)?.close();
      };
    }
    const delDialog = $<HTMLDialogElement>("delete-dialog");
    delDialog?.addEventListener("close", () => {
      if (deleteOpener) {
        restoreButtonFocus(deleteOpener);
        deleteOpener = null;
      }
    });

    const createSpaceForm = $<HTMLFormElement>("create-space-form");
    if (createSpaceForm) {
      createSpaceForm.onsubmit = async (event) => {
        event.preventDefault();
        const button =
          (event.submitter as HTMLButtonElement | null) ||
          createSpaceForm.querySelector<HTMLButtonElement>("button[type=submit]");
        if (!button || button.disabled) return;
        const nameInput = $<HTMLInputElement>("new-space-name");
        const trimmed = nameInput?.value.trim() || "";
        if (!trimmed) {
          nameInput?.focus();
          return;
        }
        const errEl = $("space-error");
        if (errEl) SimjectureI18n.content(errEl, "");
        button.disabled = true;
        try {
          const result = await rt.api<WorkspaceSpace>("workspaces", { name: trimmed });
          switchSpace(result.id);
        } catch (error) {
          if (errEl) SimjectureI18n.content(errEl, error instanceof Error ? error.message : String(error));
          button.disabled = false;
        }
      };
    }

    const colForm = $<HTMLFormElement>("collection-form");
    if (colForm) {
      let colSubmitting = false;
      colForm.onsubmit = async (event) => {
        event.preventDefault();
        const button =
          (event.submitter as HTMLButtonElement | null) ||
          colForm.querySelector<HTMLButtonElement>("button[type=submit]");
        if (colSubmitting || button?.disabled) return;
        const nameInput = $<HTMLInputElement>("collection-name");
        const trimmed = nameInput?.value.trim() || "";
        if (!trimmed) {
          nameInput?.focus();
          return;
        }
        const errEl = $("collection-error");
        if (errEl) SimjectureI18n.content(errEl, "");
        colSubmitting = true;
        if (button) button.disabled = true;
        const dialog = $<HTMLDialogElement>("collection-dialog");
        try {
          const result = await rt.api<CollectionRecord>("collections", {
            ...(editing ? { id: editing } : {}),
            name: trimmed,
            description: $<HTMLTextAreaElement>("collection-summary")?.value || "",
            instructions: $<HTMLTextAreaElement>("collection-guidance")?.value || "",
          });
          const stillOpen = Boolean(dialog?.open);
          await rt.reloadProjects();
          if (stillOpen) {
            dialog?.close();
            select(result.id);
          }
        } catch (error) {
          if (errEl) SimjectureI18n.content(errEl, error instanceof Error ? error.message : String(error));
        } finally {
          colSubmitting = false;
          if (button) button.disabled = false;
        }
      };
    }

    const upload = $<HTMLInputElement>("collection-upload");
    if (upload) {
      upload.onchange = async () => {
        const key = selected;
        const files = Array.from(upload.files || []);
        if (!key || !files.length || rt.readonly()) {
          upload.value = "";
          return;
        }
        let uploadedCount = 0;
        try {
          for (const file of files) {
            if (file.size > 20 * 1024 ** 2) {
              throw new Error(SimjectureI18n.t("ui.shared-files-may-be-at-most-20-mb-each"));
            }
            const content = await new Promise<string>((resolve, reject) => {
              const reader = new FileReader();
              reader.onload = () => {
                const raw = typeof reader.result === "string" ? reader.result : "";
                resolve(raw.split(",")[1] || "");
              };
              reader.onerror = () => reject(reader.error || new Error(SimjectureI18n.t("ui.request-failed", { p0: 0 })));
              reader.readAsDataURL(file);
            });
            await rt.api("collection-file", { id: key, name: file.name, content });
            uploadedCount += 1;
          }
        } catch (error) {
          rt.notify(error instanceof Error ? error.message : String(error), true);
        } finally {
          upload.value = "";
          if (uploadedCount > 0) {
            try {
              await rt.reloadProjects();
              if (selected === key && rt.getView() === "collection") select(key);
            } catch (err) {
              rt.notify(err instanceof Error ? err.message : String(err), true);
            }
          }
        }
      };
    }

    const picker = $<HTMLSelectElement>("conversation-collection");
    if (picker) {
      picker.onchange = () => {
        const activeProj = rt.project();
        if (!activeProj) return;
        const id = activeProj.id;
        const previous = activeProj.collection || "";
        const nextCollection = picker.value || null;
        void (async () => {
          picker.disabled = true;
          try {
            const result = await rt.api<ConversationRecord>("assign-collection", {
              project: id,
              collection: nextCollection,
            });
            await rt.reloadProjects();
            if (rt.project()?.id === id) {
              rt.setProject(result);
              selected = result.collection || null;
              render();
              folders()?.renderConversation?.(result, { forceFetch: true });
            }
          } catch (error) {
            if (rt.project()?.id === id) picker.value = previous;
            rt.notify(error instanceof Error ? error.message : String(error), true);
          } finally {
            picker.disabled = rt.readonly() || Boolean(rt.project()?.running);
          }
        })();
      };
    }

    const links = document.querySelectorAll<HTMLAnchorElement>(
      '.rail-brand, .rail-monitor, .sidebar .brand, #workspace-details-dialog a[href^="/"], .workspace-detail-links a[href^="/"]',
    );
    for (const link of links) {
      const href = link.getAttribute("href");
      if (href) link.href = workspaceURL(href);
    }
    const dropLabel = $("conversation-drop-target");
    bindDropTarget(dndDeps, dropLabel, null);
    if (dropLabel) {
      SimjectureI18n.attribute(dropLabel, "title", () =>
        SimjectureI18n.t("ui.drop-conversation-here"),
      );
    }
    bindDropTarget(dndDeps, $("project-list"), null);
  }

  function init(
    dataOrCtx?: ProjectsBootstrapData | ProjectsContext | null,
    maybeCtx?: ProjectsContext | null,
  ): void {
    const extracted = extractContextFromInit(dataOrCtx, maybeCtx);
    if (extracted) {
      ctx = { ...(ctx || {}), ...extracted };
      folders()?.init?.(ctx);
    }
    const data =
      dataOrCtx && typeof dataOrCtx === "object" ? (dataOrCtx as ProjectsBootstrapData) : null;
    if (!data || !Array.isArray(data.workspaces)) return;
    enabled = true;
    spaces = data.workspaces;
    collections = order.sort(data.collections || []);
    const active = new URLSearchParams(location.search).get("workspace") || "personal";
    window.WorkspaceResources?.apply(active === "personal" && !collections.length);
    const switcher = $("workspace-switcher");
    if (switcher) switcher.hidden = false;
    const wsName = $("workspace-name");
    if (wsName) {
      SimjectureI18n.bindText(wsName, () =>
        spaceDisplayName(spaces.find((s) => s.id === (new URLSearchParams(location.search).get("workspace") || "personal"))),
      );
    }
    const sidebar = $("collection-sidebar");
    if (sidebar) sidebar.hidden = false;
    const newColBtn = $<HTMLButtonElement>("new-collection");
    if (newColBtn) newColBtn.disabled = rt.readonly();
    bindDomEvents();
    loadExpandedSet(expandedCollections);
    render();
  }

  function update(data: ProjectsBootstrapData): void {
    if (!enabled) return;
    collections = order.sort(data.collections || []);
    spaces = data.workspaces || spaces;
    const validIds = new Set(collections.map((c) => c.id));
    let pruned = false;
    for (const id of [...expandedCollections]) {
      if (!validIds.has(id)) {
        expandedCollections.delete(id);
        pruned = true;
      }
    }
    if (pruned) saveExpandedSet(expandedCollections);
    render();
  }

  function render(): void {
    if (!enabled) return;
    const activeProj = rt.project();
    const activeProjectId = activeProj?.id || null;
    const activeCollectionId = activeProj?.collection || null;
    if (
      activeProjectId &&
      activeCollectionId &&
      collections.some((c) => c.id === activeCollectionId)
    ) {
      if (
        activeProjectId !== lastAutoExpandedProject ||
        activeCollectionId !== lastAutoExpandedCollection
      ) {
        lastAutoExpandedProject = activeProjectId;
        lastAutoExpandedCollection = activeCollectionId;
        if (!expandedCollections.has(activeCollectionId)) {
          expandedCollections.add(activeCollectionId);
          saveExpandedSet(expandedCollections);
        }
      }
    } else if (!activeProjectId) {
      lastAutoExpandedProject = null;
      lastAutoExpandedCollection = null;
    }

    const byCollection = new Map<string, ConversationRecord[]>();
    for (const project of rt.projects()) {
      if (!project.collection) continue;
      let group = byCollection.get(project.collection);
      if (!group) {
        group = [];
        byCollection.set(project.collection, group);
      }
      group.push(project);
    }

    const nextListKey = buildCollectionListKey(treeDeps, byCollection);
    if (nextListKey !== collectionListKey) {
      collectionListKey = nextListKey;
      reconcileCollectionTree(treeDeps, byCollection);
    }
    collectionPickerKey = renderHomeAndPicker(treeDeps, collectionPickerKey);
  }

  function select(id: string | null | undefined, navigate = true): boolean {
    const collection = collections.find((c) => c.id === id);
    if (!collection) {
      selected = null;
      return false;
    }
    selected = collection.id;
    closeProjectMenus();
    rt.setView("collection");
    if (navigate && !rt.state()?.routing) {
      location.hash = new URLSearchParams({ collection: collection.id }).toString();
    }
    const titleEl = $("collection-title");
    if (titleEl) SimjectureI18n.content(titleEl, collection.name);
    const descEl = $("collection-description");
    if (descEl) {
      SimjectureI18n.content(
        descEl,
        SimjectureI18n.live(
          () =>
            collection.description ||
            SimjectureI18n.t("ui.conversations-shared-context-and-research-studies"),
        ),
      );
    }
    const convHost = $("collection-conversations");
    if (convHost) {
      convHost.replaceChildren();
      for (const conversation of rt.projects().filter((p) => p.collection === collection.id)) {
        const button = el("button", undefined, "collection-conversation");
        button.type = "button";
        button.append(
          el("span", conversation.name),
          el(
            "small",
            SimjectureI18n.live(() =>
              SimjectureI18n.t("ui.studies-2", { p0: conversation.studies?.length || 0 }),
            ),
          ),
        );
        draggable(button, conversation);
        button.onclick = () => {
          rt.openProject(conversation.id).catch((e: unknown) => {
            rt.notify(e instanceof Error ? e.message : String(e), true);
          });
        };
        convHost.append(button);
      }
      if (!convHost.children.length) {
        convHost.append(
          el(
            "p",
            SimjectureI18n.message("ui.start-a-conversation-to-explore-a-question-in-this-project"),
            "muted",
          ),
        );
      }
    }
    const filesHost = $("collection-files");
    if (filesHost) {
      filesHost.replaceChildren();
      for (const file of collection.files || []) {
        const link = el("a", file.name);
        link.href = workspaceURL(
          `/api/workspace/collection-download?id=${encodeURIComponent(collection.id)}&path=${encodeURIComponent(file.name)}`,
        );
        filesHost.append(link);
      }
    }
    const instEl = $("collection-instructions");
    if (instEl) {
      SimjectureI18n.content(instEl, collection.context_error || collection.instructions || "");
    }
    const editBtn = $<HTMLButtonElement>("edit-collection");
    if (editBtn) editBtn.disabled = rt.readonly();
    const isHosted = rt.hosted();
    const canProjectFiles = Boolean(rt.state()?.hosting?.permissions?.project_files);
    const upload = $<HTMLInputElement>("collection-upload");
    const uploadDisabled = rt.readonly() || (isHosted && !canProjectFiles);
    if (upload) upload.disabled = uploadDisabled;
    const uploadLabel = document.querySelector<HTMLLabelElement>('label[for="collection-upload"]');
    if (uploadLabel) {
      uploadLabel.hidden = isHosted && !canProjectFiles;
      uploadLabel.classList.toggle("is-disabled", uploadDisabled);
      if (isHosted && !canProjectFiles) {
        SimjectureI18n.attribute(uploadLabel, "title", () =>
          SimjectureI18n.t("ui.add-scientific-files-within-a-conversation"),
        );
      }
    }
    const newChatBtn = $<HTMLButtonElement>("collection-new-chat");
    if (newChatBtn) newChatBtn.disabled = rt.readonly();
    folders()?.selectCollection?.(collection.id);
    render();
    return true;
  }

  return {
    init,
    update,
    render,
    promote: order.move,
    select,
    draggable,
    rename,
    confirmAction,
    isInteracting,
    isGrouped,
    conversationRow: (project, extraClass) => buildConversationRow(treeDeps, project, extraClass),
    selected: () => selected,
    setSelected: (id) => {
      selected = id || null;
      render();
    },
  };
}
