import { $, createDialog, el } from "../shared/dom.ts";
import { icon } from "../shared/icons.ts";
import type { IconName } from "../shared/icons.ts";
import { closeProjectMenus, openProjectContextMenu } from "./menus.ts";
import { confirmAction } from "./dialogs.ts";
import { extractContextFromInit, resolveProjectsRuntime } from "./state.ts";
import type {
  ConversationAttachment,
  ConversationRecord,
  LinkedFolderEntry,
  ProjectsContext,
} from "./state.ts";

interface CollectionFolderCache {
  folders: LinkedFolderEntry[];
}

interface ConvFolderMeta {
  fetched: boolean;
  loading: boolean;
  promise: Promise<void> | null;
}

export interface WorkspaceFoldersApi {
  init(ctx?: ProjectsContext | null): void;
  selectCollection(collectionId: string | null | undefined): void;
  renderConversation(
    project: ConversationRecord | null | undefined,
    options?: { forceFetch?: boolean },
  ): void;
  getAttachments(projectId: string): ConversationAttachment[];
  getAttachment(projectId: string, rootId: string): ConversationAttachment | null;
  icon(name: string, cls?: string): SVGSVGElement;
  refresh(projectId: string): Promise<void>;
  clearCollectionCache(collectionId: string): void;
}

export function toAttachmentPayload(
  list: ConversationAttachment[] | null | undefined,
  hasCollection: boolean,
): Array<Record<string, unknown>> {
  return (list || []).map((a) => {
    const entry: Record<string, unknown> = {
      mode: a.mode || "rw",
      primary: Boolean(a.primary),
    };
    if (a.folder_id) entry.folder_id = a.folder_id;
    if ((a.adhoc || !hasCollection || !a.folder_id) && a.path) {
      entry.path = a.path;
      if (a.label) entry.label = a.label;
    }
    return entry;
  });
}

// i18n-technical-start: folder icon mapping to shared SVG registry
function folderIcon(name: string, cls = "folder-svg-icon"): SVGSVGElement {
  const mapped: IconName =
    name === "lock" ? "lock" : name === "file" ? "file" : "folder";
  return icon(mapped, { size: 12, className: cls });
}
// i18n-technical-end

function folderErrorMessage(err: unknown): unknown {
  const e = err as { status?: number; message?: string; data?: { detail?: unknown } } | null;
  const msgText = typeof e?.message === "string" ? e.message : "";
  const isRouteMissing =
    e?.status === 404 &&
    (!msgText || /^not found$/i.test(msgText.trim()) || /^request failed \(404\)$/i.test(msgText));
  if (isRouteMissing) {
    return SimjectureI18n.message("workspace.folders.serverRestartNeeded");
  }
  return msgText || SimjectureI18n.message("workspace.folders.loadFailed", { error: String(err || "") });
}

function buildPathNode(raw: unknown): HTMLElement {
  const str = String(raw || "");
  const code = el("code", undefined, "folder-path");
  SimjectureI18n.attribute(code, "title", () => str);
  const idx = str.lastIndexOf("/");
  if (idx > 1 && idx < str.length - 1) {
    code.append(
      el("span", str.slice(0, idx), "folder-path-head"),
      el("span", str.slice(idx), "folder-path-tail"),
    );
  } else {
    code.append(el("span", str, "folder-path-head"));
  }
  return code;
}

export function createWorkspaceFolders(): WorkspaceFoldersApi {
  let ctx: ProjectsContext | null = null;
  const rt = resolveProjectsRuntime(() => ctx);
  const collectionData = new Map<string, CollectionFolderCache>();
  const collectionErrors = new Map<string, unknown>();
  const collectionControllers = new Map<string, AbortController>();
  const collectionSeqs = new Map<string, number>();
  const convAttachments = new Map<string, ConversationAttachment[]>();
  const convMeta = new Map<string, ConvFolderMeta>();
  const convControllers = new Map<string, AbortController>();
  const convSeqs = new Map<string, number>();

  let activeCollectionId: string | null = null;
  let lastConvId: string | null = null;
  let lastRenderedHostSig = "";
  let lastClosedFolderId: string | null = null;
  let lastClosedAt = 0;

  const t = (key: string, params?: Record<string, string | number>) => SimjectureI18n.t(key, params);
  const msg = (key: string, params?: Record<string, string | number>) =>
    SimjectureI18n.message(key, params);

  function init(options?: ProjectsContext | null): void {
    const extracted = extractContextFromInit(options);
    if (extracted) ctx = { ...(ctx || {}), ...extracted };
    if (rt.hosted()) {
      const section = $("collection-folders-section");
      if (section) section.hidden = true;
    }
  }

  function getAttachments(projectId: string): ConversationAttachment[] {
    return [...(convAttachments.get(projectId) || [])];
  }

  function getAttachment(projectId: string, rootId: string): ConversationAttachment | null {
    if (!projectId || !rootId || rootId === "conversation") return null;
    return (convAttachments.get(projectId) || []).find((a) => a.folder_id === rootId) || null;
  }

  function clearCollectionCache(collectionId: string): void {
    if (!collectionId) return;
    collectionControllers.get(collectionId)?.abort();
    collectionControllers.delete(collectionId);
    collectionData.delete(collectionId);
    collectionErrors.delete(collectionId);
  }

  async function loadCollectionFolders(
    collectionId: string,
  ): Promise<CollectionFolderCache | null> {
    if (!collectionId || rt.hosted()) return null;
    collectionControllers.get(collectionId)?.abort();
    const controller = new AbortController();
    collectionControllers.set(collectionId, controller);
    const seq = (collectionSeqs.get(collectionId) || 0) + 1;
    collectionSeqs.set(collectionId, seq);
    try {
      const data = await rt.api<{ folders?: LinkedFolderEntry[] }>(
        `folders?collection_id=${encodeURIComponent(collectionId)}`,
        undefined,
        { signal: controller.signal },
      );
      if (collectionSeqs.get(collectionId) !== seq || controller.signal.aborted) return null;
      collectionErrors.delete(collectionId);
      const cache: CollectionFolderCache = {
        folders: Array.isArray(data.folders) ? data.folders : [],
      };
      collectionData.set(collectionId, cache);
      if (activeCollectionId === collectionId) renderCollectionFolders(collectionId);
      return cache;
    } catch (err) {
      if (controller.signal.aborted || collectionSeqs.get(collectionId) !== seq) return null;
      collectionErrors.set(collectionId, folderErrorMessage(err));
      if (activeCollectionId === collectionId) renderCollectionFolders(collectionId);
      return null;
    } finally {
      if (collectionControllers.get(collectionId) === controller) {
        collectionControllers.delete(collectionId);
      }
    }
  }

  function openFolderMenu(
    anchor: HTMLElement,
    collectionId: string,
    folder: LinkedFolderEntry,
  ): void {
    if (rt.readonly() || rt.hosted()) return;
    if (lastClosedFolderId === folder.id && Date.now() - lastClosedAt < 250) {
      lastClosedFolderId = null;
      return;
    }
    const existing = document.querySelector<HTMLElement>(".conversation-context-menu");
    if (existing?.dataset.folderMenu === folder.id) {
      closeProjectMenus();
      return;
    }
    const rect = anchor.getBoundingClientRect();
    openProjectContextMenu({
      x: rect.right - 176,
      y: rect.bottom + 4,
      anchor,
      ariaLabel: folder.label,
      dataset: { folderMenu: folder.id },
      onClose: () => {
        lastClosedFolderId = folder.id;
        lastClosedAt = Date.now();
      },
      items: [
        {
          label: msg("workspace.folders.renameMenu"),
          onSelect: () => openRenameFolderDialog(collectionId, folder),
        },
        {
          label: msg("workspace.folders.removeMenu"),
          danger: true,
          onSelect: async () => {
            const ok = await confirmAction({
              title: msg("workspace.folders.removeMenu"),
              message: msg("workspace.folders.confirmRemove", { label: folder.label }),
              confirmLabel: msg("workspace.folders.removeMenu"),
              danger: true,
              opener: anchor,
            });
            if (!ok) return;
            try {
              await rt.api("folders/remove", {
                collection_id: collectionId,
                folder_id: folder.id,
              });
              rt.notify(msg("workspace.folders.removed", { label: folder.label }));
              await loadCollectionFolders(collectionId);
              const activeProj = rt.project();
              if (activeProj?.collection === collectionId) {
                await rt.refreshProject(activeProj.id);
              }
            } catch (err) {
              rt.notify(folderErrorMessage(err), true);
            }
          },
        },
      ],
    });
  }

  function renderCollectionFolders(collectionId: string): void {
    const section = $("collection-folders-section");
    const list = $("collection-folders-list");
    const addBtn = $<HTMLButtonElement>("collection-add-folder");
    if (rt.hosted()) {
      if (section) section.hidden = true;
      if (addBtn) addBtn.disabled = true;
      list?.replaceChildren();
      return;
    }
    if (section) section.hidden = false;
    if (!list) return;
    if (addBtn) {
      addBtn.disabled = rt.readonly();
      addBtn.onclick = () => openAddFolderDialog(collectionId);
    }
    const rec = collectionData.get(collectionId) || { folders: [] };
    const loadErr = collectionErrors.get(collectionId);
    list.replaceChildren();
    if (loadErr) {
      const errNode = el("p", loadErr, "error-text");
      errNode.setAttribute("role", "alert");
      list.append(errNode);
      if (!rec.folders.length) return;
    }
    if (!rec.folders.length) {
      list.append(el("p", msg("workspace.folders.empty"), "folder-empty"));
      return;
    }
    for (const folder of rec.folders) {
      const row = el("div", undefined, "folder-row");
      row.dataset.folderId = folder.id;
      const info = el("div", undefined, "folder-row-info");
      const titleRow = el("div", undefined, "folder-row-title");
      titleRow.append(el("span", folder.label, "folder-row-name"));
      if (folder.is_git) titleRow.append(el("span", msg("workspace.folders.gitBadge"), "folder-badge"));
      if (folder.mode === "ro") titleRow.append(el("span", msg("workspace.folders.modeRo"), "folder-badge"));
      if (folder.exists === false) {
        titleRow.append(el("span", msg("workspace.folders.missingBadge"), "folder-badge is-missing"));
      }
      info.append(titleRow, buildPathNode(folder.path));

      const menuBtn = el("button", undefined, "folder-row-menu-btn");
      menuBtn.type = "button";
      menuBtn.disabled = rt.readonly();
      menuBtn.append(icon("more-horizontal", { size: 14 }));
      SimjectureI18n.attribute(menuBtn, "aria-label", () => t("workspace.files.moreActions"));
      SimjectureI18n.attribute(menuBtn, "title", () => t("workspace.files.moreActions"));
      menuBtn.onclick = (e) => {
        e.stopPropagation();
        openFolderMenu(menuBtn, collectionId, folder);
      };
      row.onclick = () => {
        if (!rt.readonly()) openFolderMenu(menuBtn, collectionId, folder);
      };
      row.append(folderIcon("folder", "folder-row-icon"), info, menuBtn);
      list.append(row);
    }
  }

  function createFolderManagedDialog(titleKey: string, titleId: string) {
    const managed = createDialog({
      className: "organization-dialog folder-dialog",
      ariaLabelledBy: titleId,
    });
    const heading = el("div", undefined, "dialog-heading");
    const h2 = el("h2", msg(titleKey));
    h2.id = titleId;
    const dismiss = el("button");
    dismiss.type = "button";
    dismiss.append(icon("close", { size: 14 }));
    SimjectureI18n.attribute(dismiss, "aria-label", () => t("ui.close"));
    dismiss.onclick = () => {
      if (!managed.isBusy()) managed.close();
    };
    heading.append(h2, dismiss);
    const form = el("form");
    const errEl = managed.errorNode;
    errEl.classList.add("error-text");
    errEl.hidden = true;
    managed.element.append(heading, form);
    return { managed, form, errEl, dismiss };
  }

  function openAddFolderDialog(collectionId: string): void {
    if (rt.readonly() || rt.hosted() || document.querySelector(".folder-dialog")) return;
    const { managed, form, errEl, dismiss } = createFolderManagedDialog(
      "workspace.folders.addTitle",
      "folder-add-dialog-title",
    );
    const pathL = el("label", msg("workspace.folders.pathField"));
    const pathInput = el("input", undefined, "folder-path-input");
    pathInput.id = "folder-add-path";
    pathInput.required = true;
    pathL.htmlFor = pathInput.id;
    SimjectureI18n.attribute(pathInput, "placeholder", () => t("workspace.folders.pathPlaceholder"));
    const hint = el("p", msg("workspace.folders.pathHint"), "field-help");
    const actions = el("div", undefined, "form-actions");
    const cancel = el("button", msg("ui.cancel"), "secondary");
    cancel.type = "button";
    cancel.onclick = () => {
      if (!managed.isBusy()) managed.close();
    };
    const save = el("button", msg("workspace.folders.addTitle"), "primary");
    save.type = "submit";
    actions.append(cancel, save);
    form.append(pathL, pathInput, hint, errEl, actions);
    form.onsubmit = async (event) => {
      event.preventDefault();
      if (managed.isBusy()) return;
      const rawPath = pathInput.value.trim();
      if (!rawPath) {
        pathInput.focus();
        return;
      }
      errEl.hidden = true;
      managed.setBusy(true);
      save.disabled = true;
      cancel.disabled = true;
      dismiss.disabled = true;
      try {
        const res = await rt.api<LinkedFolderEntry>("folders", {
          collection_id: collectionId,
          path: rawPath,
        });
        managed.setBusy(false);
        managed.close();
        rt.notify(
          msg("workspace.folders.added", {
            label: res.label || rawPath.split("/").filter(Boolean).pop() || rawPath,
          }),
        );
        await loadCollectionFolders(collectionId);
        const activeProj = rt.project();
        if (activeProj?.collection === collectionId) {
          await rt.refreshProject(activeProj.id);
        }
      } catch (err) {
        managed.setError(folderErrorMessage(err));
        errEl.hidden = false;
        managed.setBusy(false);
        save.disabled = false;
        cancel.disabled = false;
        dismiss.disabled = false;
      }
    };
    managed.open(pathInput);
  }

  function openRenameFolderDialog(collectionId: string, folder: LinkedFolderEntry): void {
    if (rt.readonly() || rt.hosted() || document.querySelector(".folder-dialog")) return;
    const { managed, form, errEl, dismiss } = createFolderManagedDialog(
      "workspace.folders.renameTitle",
      "folder-rename-dialog-title",
    );
    const lblL = el("label", msg("workspace.folders.labelField"));
    const input = el("input");
    input.id = "folder-rename-label";
    input.required = true;
    input.maxLength = 64;
    input.value = folder.label || "";
    lblL.htmlFor = input.id;
    const actions = el("div", undefined, "form-actions");
    const cancel = el("button", msg("ui.cancel"), "secondary");
    cancel.type = "button";
    cancel.onclick = () => {
      if (!managed.isBusy()) managed.close();
    };
    const save = el("button", msg("ui.save"), "primary");
    save.type = "submit";
    actions.append(cancel, save);
    form.append(lblL, input, errEl, actions);
    form.onsubmit = async (event) => {
      event.preventDefault();
      if (managed.isBusy()) return;
      const nextLabel = input.value.trim();
      if (!nextLabel) {
        input.focus();
        return;
      }
      errEl.hidden = true;
      managed.setBusy(true);
      save.disabled = true;
      cancel.disabled = true;
      dismiss.disabled = true;
      try {
        await rt.api("folders/update", {
          collection_id: collectionId,
          folder_id: folder.id,
          label: nextLabel,
        });
        managed.setBusy(false);
        managed.close();
        rt.notify(msg("workspace.folders.renamed", { label: nextLabel }));
        await loadCollectionFolders(collectionId);
        const activeProj = rt.project();
        if (activeProj?.collection === collectionId) {
          await rt.refreshProject(activeProj.id);
        }
      } catch (err) {
        managed.setError(folderErrorMessage(err));
        errEl.hidden = false;
        managed.setBusy(false);
        save.disabled = false;
        cancel.disabled = false;
        dismiss.disabled = false;
      }
    };
    managed.open(input);
    input.select();
  }

  async function fetchConversationFolders(
    projectId: string,
    { force = false }: { force?: boolean } = {},
  ): Promise<void> {
    if (!projectId || rt.hosted()) return;
    const meta = convMeta.get(projectId) || { fetched: false, loading: false, promise: null };
    if (!force && meta.fetched) return;
    if (!force && meta.loading && meta.promise) {
      await meta.promise;
      return;
    }
    convControllers.get(projectId)?.abort();
    const controller = new AbortController();
    convControllers.set(projectId, controller);
    const seq = (convSeqs.get(projectId) || 0) + 1;
    convSeqs.set(projectId, seq);
    meta.loading = true;
    convMeta.set(projectId, meta);
    const task = (async () => {
      try {
        const res = await rt.api<{ attachments?: ConversationAttachment[] }>(
          `conversation-folders?project_id=${encodeURIComponent(projectId)}`,
          undefined,
          { signal: controller.signal },
        );
        if (convSeqs.get(projectId) !== seq || controller.signal.aborted) return;
        convAttachments.set(projectId, Array.isArray(res.attachments) ? res.attachments : []);
        meta.fetched = true;
        lastRenderedHostSig = "";
        const currentProj = rt.project();
        if (currentProj?.id === projectId) {
          renderConversationChips(currentProj);
          (window.WorkspaceFiles as { render?: (p: unknown) => void } | undefined)?.render?.(
            currentProj,
          );
          window.WorkspaceFiles?.refreshPluginUI?.();
        }
      } catch {
        // Optional when backend lacks linked-folder state, aborted, or offline.
      } finally {
        if (convSeqs.get(projectId) === seq) {
          meta.loading = false;
          meta.promise = null;
        }
        if (convControllers.get(projectId) === controller) {
          convControllers.delete(projectId);
        }
      }
    })();
    meta.promise = task;
    await task;
  }

  async function saveConversationAttachments(
    project: ConversationRecord,
    nextList: ConversationAttachment[],
  ): Promise<void> {
    if (rt.hosted()) return;
    convControllers.get(project.id)?.abort();
    convControllers.delete(project.id);
    const nextSeq = (convSeqs.get(project.id) || 0) + 1;
    convSeqs.set(project.id, nextSeq);
    const payload = toAttachmentPayload(nextList, Boolean(project?.collection));
    const res = await rt.api<{ attachments?: ConversationAttachment[] }>("conversation-folders", {
      project_id: project.id,
      attachments: payload,
    });
    convAttachments.set(project.id, Array.isArray(res.attachments) ? res.attachments : []);
    const meta = convMeta.get(project.id) || { fetched: true, loading: false, promise: null };
    meta.fetched = true;
    meta.loading = false;
    meta.promise = null;
    convMeta.set(project.id, meta);
    lastRenderedHostSig = "";
    renderConversationChips(project);
    await rt.refreshProject(project.id);
    window.WorkspaceFiles?.refreshPluginUI?.();
  }

  function renderConversationChips(project: ConversationRecord | null | undefined): void {
    const host = $("conversation-folders");
    if (!host || !project) return;
    if (rt.hosted()) {
      lastRenderedHostSig = "";
      host.replaceChildren();
      return;
    }
    const attachments = getAttachments(project.id);
    const sig = JSON.stringify([
      project.id,
      project.collection || "",
      rt.readonly(),
      attachments.map((a) => [a.folder_id || "", a.label || "", a.path || "", a.mode || "", a.exists]),
    ]);
    if (sig === lastRenderedHostSig) return;
    lastRenderedHostSig = sig;
    host.replaceChildren();
    for (const att of attachments) {
      const chip = el("button", undefined, "folder-chip");
      chip.type = "button";
      const fid = att.folder_id || "";
      chip.dataset.folderChip = fid;
      chip.classList.toggle("is-missing", att.exists === false);
      chip.append(folderIcon("folder"), el("span", att.label || att.path, "folder-chip-label"));
      if (att.mode === "ro") chip.append(folderIcon("lock"));
      SimjectureI18n.attribute(
        chip,
        "title",
        () => `${att.path} · ${t("workspace.folders.jumpToFolder", { label: att.label || att.path })}`,
      );
      chip.onclick = () => {
        const filesBridge = window.WorkspaceFiles as { focusRoot?: (id: string) => void } | undefined;
        filesBridge?.focusRoot?.(fid);
      };
      if (att.adhoc && !rt.readonly()) {
        chip.addEventListener("contextmenu", (event) => {
          event.preventDefault();
          event.stopPropagation();
          openProjectContextMenu({
            x: event.clientX,
            y: event.clientY,
            anchor: chip,
            ariaLabel: att.label || att.path,
            items: [
              {
                label: msg("workspace.folders.removeMenu"),
                danger: true,
                onSelect: async () => {
                  try {
                    const remaining = getAttachments(project.id).filter(
                      (item) => (item.folder_id || item.path) !== (att.folder_id || att.path),
                    );
                    await saveConversationAttachments(project, remaining);
                    rt.notify(msg("workspace.folders.removed", { label: att.label || att.path }));
                  } catch (err) {
                    rt.notify(folderErrorMessage(err), true);
                  }
                },
              },
            ],
          });
        });
      }
      host.append(chip);
    }
    if (!project.collection && !rt.readonly()) {
      const attachBtn = el(
        "button",
        attachments.length ? undefined : msg("workspace.folders.quietAttach"),
        "folder-attach-btn",
      );
      if (attachments.length) attachBtn.append(icon("plus", { size: 12 }));
      attachBtn.type = "button";
      SimjectureI18n.attribute(attachBtn, "title", () => t("workspace.folders.attachAction"));
      SimjectureI18n.attribute(attachBtn, "aria-label", () => t("workspace.folders.attachAction"));
      attachBtn.onclick = () => openAdhocAttachDialog(project);
      host.append(attachBtn);
    }
  }

  function renderConversation(
    project: ConversationRecord | null | undefined,
    { forceFetch = false }: { forceFetch?: boolean } = {},
  ): void {
    if (!project) return;
    if (rt.hosted()) {
      renderConversationChips(project);
      return;
    }
    const switched = project.id !== lastConvId;
    lastConvId = project.id;
    if (Array.isArray(project.attachments)) {
      convAttachments.set(project.id, project.attachments);
    }
    renderConversationChips(project);
    void fetchConversationFolders(project.id, { force: forceFetch || switched });
  }

  function openAdhocAttachDialog(project: ConversationRecord): void {
    if (rt.readonly() || rt.hosted() || document.querySelector(".folder-dialog")) return;
    const { managed, form, errEl, dismiss } = createFolderManagedDialog(
      "workspace.folders.attachTitle",
      "folder-adhoc-dialog-title",
    );
    const pathL = el("label", msg("workspace.folders.pathField"));
    const pathInput = el("input", undefined, "folder-path-input");
    pathInput.id = "folder-adhoc-path";
    pathInput.required = true;
    pathL.htmlFor = pathInput.id;
    SimjectureI18n.attribute(pathInput, "placeholder", () => t("workspace.folders.pathPlaceholder"));
    const hint = el("p", msg("workspace.folders.pathHint"), "field-help");
    const actions = el("div", undefined, "form-actions");
    const cancel = el("button", msg("ui.cancel"), "secondary");
    cancel.type = "button";
    cancel.onclick = () => {
      if (!managed.isBusy()) managed.close();
    };
    const save = el("button", msg("workspace.folders.attachSubmit"), "primary");
    save.type = "submit";
    actions.append(cancel, save);
    form.append(pathL, pathInput, hint, errEl, actions);
    form.onsubmit = async (event) => {
      event.preventDefault();
      if (managed.isBusy()) return;
      const trimmed = pathInput.value.trim();
      if (!trimmed) {
        pathInput.focus();
        return;
      }
      errEl.hidden = true;
      managed.setBusy(true);
      save.disabled = true;
      cancel.disabled = true;
      dismiss.disabled = true;
      try {
        await fetchConversationFolders(project.id, { force: false });
        const cur = getAttachments(project.id);
        cur.push({ path: trimmed, adhoc: true });
        await saveConversationAttachments(project, cur);
        managed.setBusy(false);
        managed.close();
      } catch (err) {
        managed.setError(folderErrorMessage(err));
        errEl.hidden = false;
        managed.setBusy(false);
        save.disabled = false;
        cancel.disabled = false;
        dismiss.disabled = false;
      }
    };
    managed.open(pathInput);
  }

  function selectCollection(collectionId: string | null | undefined): void {
    activeCollectionId = collectionId || null;
    if (rt.hosted()) {
      const section = $("collection-folders-section");
      if (section) section.hidden = true;
      $("collection-folders-list")?.replaceChildren();
      return;
    }
    if (!activeCollectionId) return;
    collectionErrors.delete(activeCollectionId);
    renderCollectionFolders(activeCollectionId);
    void loadCollectionFolders(activeCollectionId);
  }

  return {
    init,
    selectCollection,
    renderConversation,
    getAttachments,
    getAttachment,
    icon: folderIcon,
    refresh: (projectId: string) => fetchConversationFolders(projectId, { force: true }),
    clearCollectionCache,
  };
}
