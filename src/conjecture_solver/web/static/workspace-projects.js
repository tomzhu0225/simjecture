"use strict";
// Explicit URL scope: never a process-global or cookie-selected workspace.
window.workspaceURL = (path, space = new URLSearchParams(location.search).get("workspace")) => {
  const url = new URL(path, location.origin);
  if (space && space !== "personal") url.searchParams.set("workspace", space);
  return url.pathname + url.search + url.hash;
};
// Resources keeps the reader's last choice; short screens start collapsed so
// conversations stay visible.
window.WorkspaceResources = (() => {
  const key = "simjecture-resources-open";
  const saved = () => { try { return localStorage.getItem(key); } catch { return null; } };
  function apply(preferOpen = true) {
    const group = document.querySelector(".workspace-resources");
    if (!group) return;
    const choice = saved();
    group.open = choice === null ? preferOpen && innerHeight >= 860 : choice === "true";
  }
  document.addEventListener("DOMContentLoaded", () => {
    const group = document.querySelector(".workspace-resources");
    if (!group) return;
    apply();
    group.querySelector("summary").addEventListener("click", () => {
      // The click runs before the toggle, so store the state it is about to take.
      try { localStorage.setItem(key, String(!group.open)); } catch {}
    });
  });
  return {apply};
})();
window.WorkspaceProjects = (() => {
  let enabled = false, spaces = [], collections = [], selected = null, editing = null;
  const activeSpace = () => new URLSearchParams(location.search).get("workspace") || "personal";
  const spaceName = space => space?.id === "personal"
    ? SimjectureI18n.t("ui.personal") : space?.name || SimjectureI18n.t("ui.personal");
  function switchSpace(id) {
    let hash = "";
    try { localStorage.setItem(`simjecture-route-${activeSpace()}`, location.hash); hash = localStorage.getItem(`simjecture-route-${id}`) || ""; } catch {}
    location.href = workspaceURL("/workspace", id) + hash;
  }
  function editor(record = null) {
    editing = record?.id || null;
    SimjectureI18n.bindText($("collection-editor-title"), () => record ? SimjectureI18n.t("ui.project-settings") : SimjectureI18n.t("ui.new-project"));
    $("collection-name").value = record?.name || "";
    $("collection-summary").value = record?.description || "";
    $("collection-guidance").value = record?.instructions || "";
    SimjectureI18n.content($("collection-error"), "");
    $("collection-dialog").showModal();
    $("collection-name").focus();
  }
  const dragType = "application/x-simjecture-conversation";
  let dragging = null, moving = false, collectionListKey = null, collectionPickerKey = null;
  let closeConversationMenu = () => {};
  const expandedCollections = new Set();
  let lastAutoExpandedProject = null, lastAutoExpandedCollection = null;
  const expandedStorageKey = () => `simjecture-expanded-collections-${activeSpace()}`;
  function loadExpanded() {
    expandedCollections.clear();
    try {
      const raw = JSON.parse(localStorage.getItem(expandedStorageKey()) || "[]");
      if (Array.isArray(raw)) {
        for (const id of raw) if (typeof id === "string" && id) expandedCollections.add(id);
      }
    } catch {}
  }
  function saveExpanded() {
    try { localStorage.setItem(expandedStorageKey(), JSON.stringify([...expandedCollections])); } catch {}
  }
  function setExpanded(id, open) {
    if (!id) return;
    if (open) expandedCollections.add(id);
    else expandedCollections.delete(id);
    saveExpanded();
    collectionListKey = null;
    render();
  }
  // i18n-technical-start: inline SVG icon geometry for sidebar project folders
  const TREE_SVG_NS = "http://www.w3.org/2000/svg";
  const TREE_ICON_PATHS = {
    chevron: ["M6 3.5L10.5 8L6 12.5"],
    folder: ["M1.5 3.5a1 1 0 0 1 1-1h3l1.2 1.4h6.8a1 1 0 0 1 1 1v7.6a1 1 0 0 1-1 1h-11a1 1 0 0 1-1-1z"],
    "folder-open": [
      "M1.5 4a1 1 0 0 1 1-1h2.8l1.2 1.3h5.8a1 1 0 0 1 1 1V6.8H3.4a1 1 0 0 0-.96.73L1.5 11.4z",
      "M2.44 7.53A1 1 0 0 1 3.4 6.8h10.7a.75.75 0 0 1 .72.96l-1.18 4.2a1 1 0 0 1-.96.74H2.5a1 1 0 0 1-.97-1.26z",
    ],
  };
  function treeIcon(kind, cls, size = 13) {
    const svg = document.createElementNS(TREE_SVG_NS, "svg");
    svg.setAttribute("viewBox", "0 0 16 16");
    svg.setAttribute("width", String(size));
    svg.setAttribute("height", String(size));
    svg.setAttribute("fill", "none");
    svg.setAttribute("stroke", "currentColor");
    svg.setAttribute("stroke-width", "1.6");
    svg.setAttribute("stroke-linecap", "round");
    svg.setAttribute("stroke-linejoin", "round");
    svg.setAttribute("aria-hidden", "true");
    if (cls) svg.setAttribute("class", cls);
    for (const d of TREE_ICON_PATHS[kind] || []) {
      const p = document.createElementNS(TREE_SVG_NS, "path");
      p.setAttribute("d", d);
      svg.append(p);
    }
    return svg;
  }
  // i18n-technical-end
  const isGrouped = project => Boolean(enabled && project?.collection && collections.some(c => c.id === project.collection));
  function conversationRow(project, extraClass = "") {
    const button = el("button", undefined, "project-link");
    button.type = "button";
    SimjectureI18n.content(button, project.name);
    SimjectureI18n.attribute(button, "title", () => project.name);
    const active = project.id === state.project?.id;
    button.classList.toggle("selected", active);
    if (active) button.setAttribute("aria-current", "page");
    button.onclick = () => openProject(project.id).catch(e => toast(e.message, true));
    const row = el("div", undefined, extraClass ? `conversation-row ${extraClass}` : "conversation-row");
    draggable(row, project);
    row.append(button);
    return row;
  }
  const isRunning = item => !!(item?.running || (state.project?.id === item?.id && state.project.running));
  const restoreFocus = node => {
    if (node?.isConnected) (node.matches("button") ? node : node.querySelector("button"))?.focus();
  };
  const isInteracting = () => Boolean(
    dragging || moving ||
    document.querySelector(".conversation-context-menu, #organization-confirm-dialog, #rename-conversation-dialog, .folder-dialog, .refs-autocomplete")
  );
  function confirmAction({title, message, confirmLabel, danger = false, opener = null}) {
    if (document.getElementById("organization-confirm-dialog")) return Promise.resolve(false);
    return new Promise(resolve => {
      let settled = false;
      const done = value => { if (!settled) { settled = true; resolve(value); } };
      const dialog = el("dialog", undefined, "organization-dialog");
      dialog.id = "organization-confirm-dialog";
      dialog.setAttribute("aria-labelledby", "organization-confirm-title");
      const heading = el("div", undefined, "dialog-heading");
      const headingTitle = el("h2", title);
      headingTitle.id = "organization-confirm-title";
      const dismiss = el("button", "×");
      dismiss.type = "button";
      dismiss.setAttribute("aria-label", SimjectureI18n.t("ui.close"));
      dismiss.onclick = () => dialog.close();
      heading.append(headingTitle, dismiss);
      const body = el("p", message, "organization-confirm-message");
      const actions = el("div", undefined, "form-actions");
      const cancel = el("button", SimjectureI18n.t("ui.cancel"), "secondary");
      cancel.type = "button"; cancel.id = "organization-confirm-cancel";
      cancel.onclick = () => dialog.close();
      const accept = el("button", confirmLabel, danger ? "danger-button" : "primary");
      accept.type = "button"; accept.id = "organization-confirm-accept";
      accept.onclick = () => { done(true); dialog.close(); };
      actions.append(cancel, accept);
      dialog.append(heading, body, actions); document.body.append(dialog);
      dialog.addEventListener("close", () => {
        dialog.remove();
        if (!settled) { done(false); restoreFocus(opener); }
      });
      dialog.showModal();
      (danger ? cancel : accept).focus();
    });
  }
  function conversationMenu(node, conversation, collection = false) {
    function open(event) {
      if (state.readonly) return;
      event.preventDefault(); event.stopPropagation(); closeConversationMenu();
      const menu = el("div", undefined, "conversation-context-menu");
      menu.id = collection ? "collection-context-menu" : "conversation-context-menu";
      menu.setAttribute("role", "menu");
      menu.setAttribute("aria-label", conversation.name);
      const renameItem = el("button", SimjectureI18n.t(collection ? "ui.rename-project" : "ui.rename-conversation"));
      const deleteItem = el("button", SimjectureI18n.t(collection ? "ui.delete-project-menu" : "ui.conversation-menu-delete"), "conversation-menu-delete");
      const items = [renameItem, deleteItem];
      for (const item of items) {
        item.type = "button"; item.setAttribute("role", "menuitem"); item.tabIndex = -1;
      }
      menu.append(...items); document.body.append(menu);
      const rect = node.getBoundingClientRect();
      const anchored = event.type === "keydown" || (event.clientX === 0 && event.clientY === 0);
      const x = anchored ? rect.left : event.clientX;
      const y = anchored ? rect.bottom : event.clientY;
      menu.style.left = `${Math.max(4, Math.min(x, innerWidth - menu.offsetWidth - 4))}px`;
      menu.style.top = `${Math.max(4, Math.min(y, innerHeight - menu.offsetHeight - 4))}px`;
      const events = new AbortController();
      const close = (restore = false) => {
        events.abort(); menu.remove();
        if (restore) restoreFocus(node);
        closeConversationMenu = () => {};
      };
      closeConversationMenu = close;
      renameItem.onclick = () => { close(); rename(conversation, collection, node); };
      deleteItem.onclick = () => {
        close();
        if (collection) { deleteCollection(conversation, node); return; }
        $("delete-form").dataset.project = conversation.id;
        SimjectureI18n.content($("delete-name"), conversation.name);
        SimjectureI18n.content($("delete-path"), conversation.path || conversation.id);
        $("delete-error").hidden = true;
        $("delete-dialog").showModal(); $("cancel-delete").focus();
      };
      document.addEventListener("pointerdown", e => {
        if (!menu.contains(e.target)) close();
      }, {capture:true, signal:events.signal});
      document.addEventListener("keydown", e => {
        if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); close(true); }
        else if (["ArrowDown", "ArrowUp", "Home", "End"].includes(e.key)) {
          e.preventDefault();
          const count = items.length;
          let index = items.indexOf(document.activeElement);
          index = e.key === "Home" ? 0
            : e.key === "End" ? count - 1
            : index < 0 ? (e.key === "ArrowUp" ? count - 1 : 0)
            : (index + (e.key === "ArrowUp" ? -1 : 1) + count) % count;
          items[index]?.focus();
        } else if (e.key === "Tab") close(true);
      }, {capture:true, signal:events.signal});
      window.addEventListener("resize", () => close(), {signal:events.signal});
      window.addEventListener("scroll", e => { if (!menu.contains(e.target)) close(); }, {capture:true, signal:events.signal});
      window.addEventListener("hashchange", () => close(), {signal:events.signal});
      window.addEventListener("blur", () => close(), {signal:events.signal});
      renameItem.focus();
    }
    node.addEventListener("contextmenu", open);
    node.addEventListener("keydown", event => {
      if (event.key === "ContextMenu" || (event.shiftKey && event.key === "F10")) open(event);
    });
  }
  function draggable(node, conversation) {
    conversationMenu(node, conversation);
    const canDrag = () => enabled && collections.length > 0 && !state.readonly && !isRunning(conversation);
    node.draggable = canDrag();
    node.addEventListener("dragstart", event => {
      if (!canDrag()) { event.preventDefault(); return; }
      closeConversationMenu();
      dragging = conversation.id;
      event.dataTransfer.setData(dragType, conversation.id);
      event.dataTransfer.effectAllowed = "move";
    });
    node.addEventListener("dragend", () => {
      dragging = null;
      document.querySelectorAll(".conversation-drop-active").forEach(n => n.classList.remove("conversation-drop-active"));
    });
  }
  function dropTarget(node, collection = null) {
    const allowed = event => {
      if (state.readonly || moving || !Array.from(event.dataTransfer?.types || []).includes(dragType)) return false;
      const conversation = dragging ? state.projects.find(p => p.id === dragging) : null;
      if (!conversation || isRunning(conversation) || (conversation.collection || null) === collection) return false;
      return !collection || collections.some(c => c.id === collection);
    };
    node.ondragover = event => {
      if (!allowed(event)) return;
      event.preventDefault(); event.stopPropagation();
      event.dataTransfer.dropEffect = "move";
      for (const other of document.querySelectorAll(".conversation-drop-active")) {
        if (other !== node) other.classList.remove("conversation-drop-active");
      }
      node.classList.add("conversation-drop-active");
    };
    node.ondragleave = event => {
      if (!node.contains(event.relatedTarget)) node.classList.remove("conversation-drop-active");
    };
    node.ondrop = async event => {
      node.classList.remove("conversation-drop-active");
      if (!allowed(event)) return;
      event.preventDefault(); event.stopPropagation();
      const id = event.dataTransfer.getData(dragType);
      if (id !== dragging) return;
      const conversation = state.projects.find(p => p.id === id);
      if (!conversation || isRunning(conversation) || (conversation.collection || null) === collection) return;
      const target = collection ? collections.find(c => c.id === collection)?.name : null;
      if (collection && !target) return;
      const message = collection
        ? SimjectureI18n.t("ui.confirm-move-conversation", {name:conversation.name, target})
        : SimjectureI18n.t("ui.confirm-ungroup-conversation", {name:conversation.name});
      moving = true;
      try {
        const confirmed = await confirmAction({
          title: SimjectureI18n.t(collection ? "ui.move-conversation" : "ui.remove-from-project"),
          message,
          confirmLabel: SimjectureI18n.t(collection ? "ui.move" : "ui.remove"),
          opener: node,
        });
        if (!confirmed) return;
        const result = await api("assign-collection", {project:id, collection});
        if (collection) {
          expandedCollections.add(collection);
          saveExpanded();
        }
        if (state.project?.id === id) {
          state.project = result;
          if (state.view === "project") selected = result.collection || null;
        }
        await reloadProjects();
        if (state.view === "collection") select(selected, false);
        toast(SimjectureI18n.message(collection ? "ui.conversation-moved" : "ui.conversation-removed-from-project"));
      } catch (error) { toast(error.message, true); }
      finally { moving = false; dragging = null; }
    };
  }
  async function deleteCollection(collection, opener = null) {
    if (state.readonly || moving) return;
    moving = true;
    try {
      const confirmed = await confirmAction({
        title: SimjectureI18n.t("ui.delete-project-menu"),
        message: SimjectureI18n.t(
          hosted ? "ui.confirm-delete-project-hosted" : "ui.confirm-delete-project",
          {name:collection.name},
        ),
        confirmLabel: SimjectureI18n.t("ui.delete-project-menu"),
        danger: true,
        opener,
      });
      if (!confirmed) return;
      await api("delete-collection", {id:collection.id, confirm:collection.id});
      const viewingDeleted = selected === collection.id;
      if (state.project?.collection === collection.id) await refreshProject();
      if (viewingDeleted) selected = null;
      await reloadProjects();
      if (viewingDeleted && state.view === "collection") view("home");
      else if (state.view === "collection") select(selected, false);
      toast(SimjectureI18n.t("ui.project-deleted-kept-conversations"));
    } catch (error) { toast(error.message, true); }
    finally { moving = false; }
  }
  function rename(conversation, collection = false, opener = null) {
    if (state.readonly || document.getElementById("rename-conversation-dialog")) return;
    const dialog = el("dialog", undefined, "organization-dialog");
    dialog.id = "rename-conversation-dialog";
    dialog.setAttribute("aria-labelledby", "rename-conversation-title");
    const heading = el("div", undefined, "dialog-heading");
    const title = el("h2", SimjectureI18n.t(collection ? "ui.rename-project" : "ui.rename-conversation"));
    title.id = "rename-conversation-title";
    const dismiss = el("button", "×");
    dismiss.type = "button";
    dismiss.setAttribute("aria-label", SimjectureI18n.t("ui.close"));
    heading.append(title, dismiss);
    const form = el("form");
    const label = el("label", SimjectureI18n.t("ui.name"));
    const input = el("input"); input.id = "rename-conversation-name";
    label.htmlFor = input.id; input.value = conversation.name;
    input.maxLength = collection ? (hosted ? 100 : 160) : 200; input.required = true;
    const error = el("p", "", "form-error"); error.setAttribute("role", "alert"); error.hidden = true;
    const actions = el("div", undefined, "form-actions");
    const cancel = el("button", SimjectureI18n.t("ui.cancel"), "secondary"); cancel.type = "button";
    const save = el("button", SimjectureI18n.t("ui.save"), "primary"); save.type = "submit";
    actions.append(cancel, save);
    let submitting = false, saved = false;
    const closeDialog = () => { if (!submitting) dialog.close(); };
    dismiss.onclick = closeDialog; cancel.onclick = closeDialog;
    form.append(label, input, error, actions); dialog.append(heading, form); document.body.append(dialog);
    dialog.addEventListener("cancel", event => { if (submitting) event.preventDefault(); });
    dialog.addEventListener("close", () => {
      dialog.remove();
      if (!saved) restoreFocus(opener);
    });
    form.onsubmit = async event => {
      event.preventDefault();
      if (submitting) return;
      submitting = true; save.disabled = true; cancel.disabled = true; dismiss.disabled = true;
      error.hidden = true;
      try {
        const latest = collection ? (collections.find(c => c.id === conversation.id) || conversation) : conversation;
        const result = collection
          ? await api("collections", {id:conversation.id, name:input.value,
              description:latest.description || "", instructions:latest.instructions || ""})
          : await api("rename-conversation", {project:conversation.id, name:input.value});
        if (!collection && state.project?.id === conversation.id) state.project = result;
        await reloadProjects();
        if (!collection && state.project?.id === conversation.id) renderProject(true);
        if (state.view === "collection") select(selected, false);
        saved = true; submitting = false;
        dialog.close();
      } catch (e) {
        error.textContent = e.message; error.hidden = false;
        submitting = false; save.disabled = false; cancel.disabled = false; dismiss.disabled = false;
      }
    };
    dialog.showModal(); input.focus(); input.select();
  }
  function init(data) {
    enabled = !!data.workspaces;
    if (!enabled) return;
    spaces = data.workspaces; collections = data.collections || [];
    window.WorkspaceResources.apply(activeSpace() === "personal" && !collections.length);
    $("workspace-switcher").hidden = false;
    SimjectureI18n.bindText($("workspace-name"), () => spaceName(spaces.find(s => s.id === activeSpace())));
    $("collection-sidebar").hidden = false;
    $("new-collection").disabled = state.readonly;
    $("workspace-switcher").onclick = () => {
      $("spaces-list").replaceChildren();
      for (const space of spaces) {
        const button = el("button", undefined, "space-choice");
        button.append(el("span", SimjectureI18n.live(() => spaceName(space))), el("span", space.id === activeSpace() ? "✓" : "↗"));
        if (space.id === activeSpace()) button.setAttribute("aria-current", "true");
        button.onclick = () => space.id === activeSpace() ? $("spaces-dialog").close() : switchSpace(space.id);
        $("spaces-list").append(button);
      }
      $("create-space-form").hidden = state.readonly;
      $("spaces-dialog").showModal();
    };
    $("new-collection").onclick = () => editor();
    $("collection-new-chat").onclick = () => $("new-project").click();
    $("edit-collection").onclick = () => editor(collections.find(c => c.id === selected));
    $("home-collection").onclick = () => select(selected);
    for (const button of document.querySelectorAll("[data-close-organization]")) button.onclick = () => $(button.dataset.closeOrganization).close();
    $("create-space-form").onsubmit = async (event) => {
      event.preventDefault(); const button = event.submitter || event.currentTarget.querySelector("button[type=submit]");
      button.disabled = true;
      try { const result = await api("workspaces", {name: $("new-space-name").value}); switchSpace(result.id); }
      catch (error) { SimjectureI18n.content($("space-error"), error.message); button.disabled = false; }
    };
    $("collection-form").onsubmit = async event => {
      event.preventDefault(); const button = event.submitter || event.currentTarget.querySelector("button[type=submit]"); button.disabled = true;
      try {
        const result = await api("collections", { ...(editing ? {id: editing} : {}), name: $("collection-name").value, description: $("collection-summary").value, instructions: $("collection-guidance").value});
        await reloadProjects(); $("collection-dialog").close(); select(result.id);
      } catch (error) { SimjectureI18n.content($("collection-error"), error.message); }
      finally { button.disabled = false; }
    };
    $("collection-upload").onchange = async event => {
      const key = selected;
      try {
        for (const file of event.target.files) {
          if (file.size > 20 * 1024 ** 2) throw Error(SimjectureI18n.t("ui.shared-files-may-be-at-most-20-mb-each"));
          const content = await new Promise((resolve, reject) => {const reader = new FileReader(); reader.onload = () => resolve(reader.result.split(",")[1]); reader.onerror = reject; reader.readAsDataURL(file);});
          await api("collection-file", {id:key, name:file.name, content});
        }
        await reloadProjects(); if (selected === key && state.view === "collection") select(key);
      } catch (error) { toast(error.message, true); }
      finally { event.target.value = ""; }
    };
    $("conversation-collection").onchange = () => action($("conversation-collection"), async () => {
      const id = state.project.id;
      const result = await api("assign-collection", {project:id, collection:$("conversation-collection").value || null});
      await reloadProjects(); if (state.project?.id === id) {state.project = result; selected = result.collection || null; render(); window.WorkspaceFolders?.renderConversation?.(result, {forceFetch: true});}
    });
    for (const link of document.querySelectorAll('.rail-brand,.rail-monitor,.sidebar .brand')) link.href = workspaceURL(link.getAttribute("href"));
    dropTarget($("conversation-drop-target"));
    SimjectureI18n.attribute($("conversation-drop-target"), "title", () => SimjectureI18n.t("ui.drop-conversation-here"));
    dropTarget($("project-list"));
    loadExpanded();
    render();
  }
  function update(data) { if (!enabled) return; collections = data.collections || []; spaces = data.workspaces || spaces; render(); }
  function render() {
    if (!enabled) return;
    const activeProjectId = state.project?.id || null;
    const activeCollectionId = state.project?.collection || null;
    if (activeProjectId && activeCollectionId && collections.some(c => c.id === activeCollectionId)) {
      if (activeProjectId !== lastAutoExpandedProject || activeCollectionId !== lastAutoExpandedCollection) {
        lastAutoExpandedProject = activeProjectId;
        lastAutoExpandedCollection = activeCollectionId;
        if (!expandedCollections.has(activeCollectionId)) {
          expandedCollections.add(activeCollectionId);
          saveExpanded();
        }
      }
    } else if (!activeProjectId) {
      lastAutoExpandedProject = null;
      lastAutoExpandedCollection = null;
    }
    const byCollection = new Map();
    for (const project of state.projects || []) {
      if (!project.collection) continue;
      let group = byCollection.get(project.collection);
      if (!group) {
        group = [];
        byCollection.set(project.collection, group);
      }
      group.push(project);
    }
    const nextListKey = JSON.stringify([
      selected,
      state.view,
      activeProjectId,
      state.readonly,
      [...expandedCollections].sort(),
      collections.map(c => [c.id, c.name, c.description || "", c.instructions || ""]),
      collections.map(c => (byCollection.get(c.id) || []).map(p => [p.id, p.name, Boolean(p.running)])),
    ]);
    if (nextListKey !== collectionListKey) {
      collectionListKey = nextListKey;
      $("collection-list").replaceChildren();
      for (const collection of collections) {
        const children = byCollection.get(collection.id) || [];
        const isExpanded = expandedCollections.has(collection.id);
        const hasActiveChild = Boolean(activeProjectId && children.some(p => p.id === activeProjectId));
        const folder = el("div", undefined, "collection-folder");
        folder.dataset.collectionId = collection.id;
        folder.classList.toggle("is-expanded", isExpanded);
        folder.classList.toggle("has-active-child", hasActiveChild);

        const row = el("div", undefined, "collection-folder-row");
        const toggle = el("button", undefined, "collection-toggle");
        toggle.type = "button";
        toggle.setAttribute("aria-expanded", String(isExpanded));
        const toggleKey = isExpanded ? "workspace.projects.collapseFolder" : "workspace.projects.expandFolder";
        SimjectureI18n.attribute(toggle, "aria-label", () => SimjectureI18n.t(toggleKey));
        SimjectureI18n.attribute(toggle, "title", () => SimjectureI18n.t(toggleKey));
        toggle.append(treeIcon("chevron", "collection-chevron", 12));
        toggle.onclick = e => { e.stopPropagation(); setExpanded(collection.id, !isExpanded); };

        const button = el("button", undefined, "collection-link");
        button.type = "button";
        button.append(
          treeIcon(isExpanded ? "folder-open" : "folder", "collection-folder-icon", 13),
          el("span", collection.name, "collection-link-name"),
        );
        SimjectureI18n.attribute(button, "title", () => collection.name);
        button.classList.toggle("selected", selected === collection.id && state.view === "collection");
        button.onclick = () => select(collection.id);
        conversationMenu(button, collection, true);
        dropTarget(button, collection.id);

        const count = el("span", String(children.length), "collection-count");
        count.setAttribute("aria-hidden", "true");
        row.append(toggle, button, count);
        conversationMenu(row, collection, true);

        const childList = el("div", undefined, "collection-children");
        childList.setAttribute("role", "group");
        childList.setAttribute("aria-label", collection.name);
        childList.hidden = !isExpanded;
        if (children.length) {
          for (const child of children) childList.append(conversationRow(child, "collection-child-row"));
        } else {
          childList.append(SimjectureI18n.text(el("p", undefined, "collection-children-empty"), "workspace.projects.folderEmpty"));
        }
        dropTarget(folder, collection.id);
        folder.append(row, childList);
        $("collection-list").append(folder);
      }
    }
    const current = collections.find(c => c.id === selected);
    $("home-collection").hidden = !current;
    SimjectureI18n.content($("home-collection"), current ? `▱ ${current.name}` : "");
    $("conversation-collection-label").hidden = !collections.length;
    const picker = $("conversation-collection");
    const nextPickerKey = JSON.stringify(collections.map(c => [c.id, c.name]));
    if (nextPickerKey !== collectionPickerKey) {
      collectionPickerKey = nextPickerKey;
      picker.replaceChildren(SimjectureI18n.bindText(new Option("", ""), () => SimjectureI18n.t("ui.no-project")));
      for (const item of collections) picker.add(new Option(item.name, item.id));
    }
    picker.value = state.project?.collection || ""; picker.disabled = state.readonly || !!state.project?.running;
  }
  function select(id, navigate = true) {
    const collection = collections.find(c => c.id === id);
    if (!collection) { selected = null; return false; }
    selected = id;
    view("collection");
    if (navigate && !state.routing) location.hash = new URLSearchParams({collection:id}).toString();
    SimjectureI18n.content($("collection-title"), collection.name);
    SimjectureI18n.content($("collection-description"), SimjectureI18n.live(() => collection.description || SimjectureI18n.t("ui.conversations-shared-context-and-research-studies")));
    $("collection-conversations").replaceChildren();
    for (const conversation of state.projects.filter(p => p.collection === id)) {
      const button = el("button", undefined, "collection-conversation");
      button.append(el("span", conversation.name), el("small", SimjectureI18n.live(() => SimjectureI18n.t("ui.studies-2", {p0: conversation.studies.length}))));
      draggable(button, conversation);
      button.onclick = () => openProject(conversation.id).catch(e => toast(e.message, true));
      $("collection-conversations").append(button);
    }
    if (!$("collection-conversations").children.length) $("collection-conversations").append(el("p", SimjectureI18n.message("ui.start-a-conversation-to-explore-a-question-in-this-project"), "muted"));
    $("collection-files").replaceChildren();
    for (const file of collection.files) {const link = el("a", file.name); link.href = workspaceURL(`/api/workspace/collection-download?id=${encodeURIComponent(id)}&path=${encodeURIComponent(file.name)}`); $("collection-files").append(link);}
    SimjectureI18n.content($("collection-instructions"), collection.context_error || collection.instructions || "");
    $("edit-collection").disabled = state.readonly;
    $("collection-upload").disabled = state.readonly || (hosted && !state.hosting?.permissions?.project_files);
    document.querySelector('label[for="collection-upload"]').hidden = hosted && !state.hosting?.permissions?.project_files;
    if (hosted && !state.hosting?.permissions?.project_files) SimjectureI18n.attribute($("collection-upload"), "title", () => SimjectureI18n.t("ui.add-scientific-files-within-a-conversation"));
    $("collection-new-chat").disabled = state.readonly;
    window.WorkspaceFolders?.selectCollection?.(id);
    render(); return true;
  }
  return {init, update, render, select, draggable, rename, confirmAction, isInteracting, isGrouped, conversationRow, selected:() => selected, setSelected:id => {selected=id || null; render();}};
})();

window.WorkspaceFolders = (() => {
  const collectionData = new Map();
  const collectionErrors = new Map();
  const convAttachments = new Map();
  const convMeta = new Map();
  let activeCollectionId = null;
  let lastConvId = null;
  let closePopoverFn = null;

  const t = (key, params) => SimjectureI18n.t(key, params);
  const msg = (key, params) => SimjectureI18n.message(key, params);
  const folderErrorMessage = (err) => (
    err?.status === 404
      ? msg("workspace.folders.serverRestartNeeded")
      : (err?.message || msg("workspace.folders.loadFailed", { error: String(err || "") }))
  );
  // i18n-technical-start: inline SVG icon geometry and attributes for cross-platform rendering
  const SVG_NS = "http://www.w3.org/2000/svg";
  const ICON_PATHS = {
    folder: ["M1.5 3.5a1 1 0 0 1 1-1h3l1.2 1.4h6.8a1 1 0 0 1 1 1v7.6a1 1 0 0 1-1 1h-11a1 1 0 0 1-1-1z"],
    lock: ["M3.5 7.5h9a1 1 0 0 1 1 1v4.5a1 1 0 0 1-1 1h-9a1 1 0 0 1-1-1V8.5a1 1 0 0 1 1-1z", "M5.2 7.5V5.3a2.8 2.8 0 0 1 5.6 0v2.2"],
    file: ["M4.5 1.8h4.7l3.3 3.3v8.1a1 1 0 0 1-1 1h-7a1 1 0 0 1-1-1V2.8a1 1 0 0 1 1-1z", "M9.2 1.8v3.3h3.3"],
  };

  function svgIcon(name, cls = "folder-svg-icon") {
    const svg = document.createElementNS(SVG_NS, "svg");
    svg.setAttribute("viewBox", "0 0 16 16");
    svg.setAttribute("width", "12");
    svg.setAttribute("height", "12");
    svg.setAttribute("fill", "none");
    svg.setAttribute("stroke", "currentColor");
    svg.setAttribute("stroke-width", "1.5");
    svg.setAttribute("stroke-linecap", "round");
    svg.setAttribute("stroke-linejoin", "round");
    svg.setAttribute("aria-hidden", "true");
    if (cls) svg.setAttribute("class", cls);
    for (const d of ICON_PATHS[name] || []) {
      const p = document.createElementNS(SVG_NS, "path");
      p.setAttribute("d", d);
      svg.append(p);
    }
    return svg;
  }
  // i18n-technical-end

  function dismissPopover() {
    if (!closePopoverFn) return;
    const fn = closePopoverFn;
    closePopoverFn = null;
    fn();
  }

  function getAttachments(projectId) {
    return [...(convAttachments.get(projectId) || [])];
  }

  function getAttachment(projectId, rootId) {
    if (!projectId || !rootId || rootId === "conversation") return null;
    return (convAttachments.get(projectId) || []).find((a) => a.folder_id === rootId) || null;
  }

  function buildPathNode(raw) {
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

  function mountMenu(menu, anchor) {
    document.body.append(menu);
    const rect = anchor.getBoundingClientRect();
    const w = menu.offsetWidth || 176;
    const h = menu.offsetHeight || 88;
    const left = Math.max(8, Math.min(rect.right - w, window.innerWidth - w - 8));
    const top = rect.bottom + 4 + h <= window.innerHeight
      ? rect.bottom + 4
      : Math.max(8, rect.top - h - 4);
    menu.style.left = `${left}px`;
    menu.style.top = `${top}px`;
    const onDoc = (e) => { if (!menu.contains(e.target) && !anchor.contains(e.target)) dismissPopover(); };
    const onKey = (e) => { if (e.key === "Escape") dismissPopover(); };
    closePopoverFn = () => {
      menu.remove();
      document.removeEventListener("click", onDoc, true);
      document.removeEventListener("keydown", onKey, true);
    };
    setTimeout(() => {
      document.addEventListener("click", onDoc, true);
      document.addEventListener("keydown", onKey, true);
    }, 0);
  }

  async function loadCollectionFolders(collectionId) {
    if (!collectionId) return null;
    try {
      const data = await api(`folders?collection_id=${encodeURIComponent(collectionId)}`);
      collectionErrors.delete(collectionId);
      collectionData.set(collectionId, {
        folders: Array.isArray(data.folders) ? data.folders : [],
      });
      if (activeCollectionId === collectionId) renderCollectionFolders(collectionId);
      return collectionData.get(collectionId);
    } catch (err) {
      collectionErrors.set(collectionId, folderErrorMessage(err));
      if (activeCollectionId === collectionId) renderCollectionFolders(collectionId);
      return null;
    }
  }

  function openFolderMenu(anchor, collectionId, folder) {
    const existing = document.querySelector(".conversation-context-menu")?.dataset?.folderMenu === folder.id;
    dismissPopover();
    if (existing || state.readonly) return;
    const menu = el("div", undefined, "conversation-context-menu");
    menu.dataset.folderMenu = folder.id;
    menu.setAttribute("role", "menu");
    menu.setAttribute("aria-label", folder.label);
    const renameItem = el("button", msg("workspace.folders.renameMenu"));
    renameItem.type = "button";
    renameItem.setAttribute("role", "menuitem");
    renameItem.onclick = () => { dismissPopover(); openRenameFolderDialog(collectionId, folder); };
    const removeItem = el("button", msg("workspace.folders.removeMenu"), "conversation-menu-delete");
    removeItem.type = "button";
    removeItem.setAttribute("role", "menuitem");
    removeItem.onclick = async () => {
      dismissPopover();
      const ok = await window.WorkspaceProjects.confirmAction({
        title: t("workspace.folders.removeMenu"),
        message: t("workspace.folders.confirmRemove", { label: folder.label }),
        confirmLabel: t("workspace.folders.removeMenu"),
        danger: true,
        opener: anchor,
      });
      if (!ok) return;
      try {
        await api("folders/remove", { collection_id: collectionId, folder_id: folder.id });
        toast(msg("workspace.folders.removed", { label: folder.label }));
        await loadCollectionFolders(collectionId);
        if (state.project?.collection === collectionId) {
          renderConversation(state.project, { forceFetch: true });
          await refreshProject(state.project.id);
        }
      } catch (err) {
        toast(folderErrorMessage(err), true);
      }
    };
    menu.append(renameItem, removeItem);
    mountMenu(menu, anchor);
  }

  function renderCollectionFolders(collectionId) {
    const list = $("collection-folders-list");
    const addBtn = $("collection-add-folder");
    if (!list) return;
    if (addBtn) {
      addBtn.disabled = state.readonly;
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
      row.tabIndex = 0;
      const info = el("div", undefined, "folder-row-info");
      const titleRow = el("div", undefined, "folder-row-title");
      titleRow.append(el("span", folder.label, "folder-row-name"));
      if (folder.is_git) titleRow.append(el("span", msg("workspace.folders.gitBadge"), "folder-badge"));
      if (folder.mode === "ro") titleRow.append(el("span", msg("workspace.folders.modeRo"), "folder-badge"));
      if (folder.exists === false) titleRow.append(el("span", msg("workspace.folders.missingBadge"), "folder-badge is-missing"));
      info.append(titleRow, buildPathNode(folder.path));

      const menuBtn = el("button", "⋯", "folder-row-menu-btn");
      menuBtn.type = "button";
      menuBtn.disabled = state.readonly;
      SimjectureI18n.attribute(menuBtn, "aria-label", () => t("workspace.files.moreActions"));
      SimjectureI18n.attribute(menuBtn, "title", () => t("workspace.files.moreActions"));
      menuBtn.onclick = (e) => { e.stopPropagation(); openFolderMenu(menuBtn, collectionId, folder); };
      row.onclick = () => { if (!state.readonly) openFolderMenu(menuBtn, collectionId, folder); };
      row.onkeydown = (e) => {
        if ((e.key === "Enter" || e.key === " ") && !state.readonly) {
          e.preventDefault();
          openFolderMenu(menuBtn, collectionId, folder);
        }
      };
      row.append(svgIcon("folder", "folder-row-icon"), info, menuBtn);
      list.append(row);
    }
  }

  function createFolderDialog(titleKey) {
    const dialog = el("dialog", undefined, "organization-dialog folder-dialog");
    const heading = el("div", undefined, "dialog-heading");
    heading.append(el("h2", msg(titleKey)));
    const dismiss = el("button", "×");
    dismiss.type = "button";
    SimjectureI18n.attribute(dismiss, "aria-label", () => t("ui.close"));
    dismiss.onclick = () => dialog.close();
    heading.append(dismiss);
    const form = el("form");
    const errEl = el("p", "", "form-error error-text");
    errEl.setAttribute("role", "alert");
    errEl.hidden = true;
    dialog.append(heading, form);
    dialog.addEventListener("close", () => dialog.remove());
    return { dialog, form, errEl };
  }

  function openAddFolderDialog(collectionId) {
    if (state.readonly || document.querySelector(".folder-dialog")) return;
    const { dialog, form, errEl } = createFolderDialog("workspace.folders.addTitle");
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
    cancel.onclick = () => dialog.close();
    const save = el("button", msg("workspace.folders.addTitle"), "primary");
    save.type = "submit";
    actions.append(cancel, save);
    form.append(pathL, pathInput, hint, errEl, actions);
    form.onsubmit = async (event) => {
      event.preventDefault();
      errEl.hidden = true;
      save.disabled = true;
      try {
        const rawPath = pathInput.value.trim();
        const res = await api("folders", { collection_id: collectionId, path: rawPath });
        dialog.close();
        toast(msg("workspace.folders.added", { label: res.label || rawPath.split("/").filter(Boolean).pop() || rawPath }));
        await loadCollectionFolders(collectionId);
        if (state.project?.collection === collectionId) {
          renderConversation(state.project, { forceFetch: true });
          await refreshProject(state.project.id);
        }
      } catch (err) {
        SimjectureI18n.content(errEl, folderErrorMessage(err));
        errEl.hidden = false;
        save.disabled = false;
      }
    };
    document.body.append(dialog);
    dialog.showModal();
    pathInput.focus();
  }

  function openRenameFolderDialog(collectionId, folder) {
    if (state.readonly || document.querySelector(".folder-dialog")) return;
    const { dialog, form, errEl } = createFolderDialog("workspace.folders.renameTitle");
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
    cancel.onclick = () => dialog.close();
    const save = el("button", msg("ui.save"), "primary");
    save.type = "submit";
    actions.append(cancel, save);
    form.append(lblL, input, errEl, actions);
    form.onsubmit = async (event) => {
      event.preventDefault();
      errEl.hidden = true;
      save.disabled = true;
      try {
        const nextLabel = input.value.trim();
        await api("folders/update", {
          collection_id: collectionId,
          folder_id: folder.id,
          label: nextLabel,
        });
        dialog.close();
        toast(msg("workspace.folders.renamed", { label: nextLabel }));
        await loadCollectionFolders(collectionId);
        if (state.project?.collection === collectionId) renderConversation(state.project, { forceFetch: true });
      } catch (err) {
        SimjectureI18n.content(errEl, folderErrorMessage(err));
        errEl.hidden = false;
        save.disabled = false;
      }
    };
    document.body.append(dialog);
    dialog.showModal();
    input.focus();
    input.select();
  }

  function toAttachmentPayload(list, hasCollection) {
    return (list || []).map((a) => {
      const entry = { mode: a.mode || "rw", primary: Boolean(a.primary) };
      if (a.folder_id) entry.folder_id = a.folder_id;
      if ((a.adhoc || !hasCollection || !a.folder_id) && a.path) {
        entry.path = a.path;
        if (a.label) entry.label = a.label;
      }
      return entry;
    });
  }

  async function fetchConversationFolders(projectId, { force = false } = {}) {
    if (!projectId) return;
    const meta = convMeta.get(projectId) || { fetched: false, loading: false, sig: "" };
    if (!force && (meta.fetched || meta.loading)) return;
    meta.loading = true;
    convMeta.set(projectId, meta);
    try {
      const res = await api(`conversation-folders?project_id=${encodeURIComponent(projectId)}`);
      convAttachments.set(projectId, Array.isArray(res.attachments) ? res.attachments : []);
      meta.fetched = true;
      meta.sig = "";
      if (state.project?.id === projectId) {
        renderConversationChips(state.project);
        window.WorkspaceFiles?.render?.(state.project);
        window.WorkspaceFiles?.refreshPluginUI?.();
      }
    } catch {
      // Optional when backend lacks linked-folder state or offline.
    } finally {
      meta.loading = false;
    }
  }

  async function saveConversationAttachments(project, nextList) {
    const payload = toAttachmentPayload(nextList, Boolean(project?.collection));
    const res = await api("conversation-folders", {
      project_id: project.id,
      attachments: payload,
    });
    convAttachments.set(project.id, Array.isArray(res.attachments) ? res.attachments : []);
    for (const [pid, m] of convMeta.entries()) {
      if (pid !== project.id) m.fetched = false;
    }
    const meta = convMeta.get(project.id) || { fetched: true, loading: false, sig: "" };
    meta.fetched = true;
    meta.sig = "";
    convMeta.set(project.id, meta);
    renderConversationChips(project);
    await refreshProject(project.id);
    window.WorkspaceFiles?.refreshPluginUI?.();
  }

  function renderConversationChips(project) {
    const host = $("conversation-folders");
    if (!host || !project) return;
    const attachments = getAttachments(project.id);
    const sig = JSON.stringify([
      project.id,
      project.collection || "",
      state.readonly,
      attachments.map((a) => [a.folder_id, a.label, a.mode, a.exists]),
    ]);
    const meta = convMeta.get(project.id) || { fetched: false, loading: false, sig: "" };
    if (meta.sig === sig && (host.childElementCount > 0 || (project.collection && !attachments.length))) return;
    meta.sig = sig;
    convMeta.set(project.id, meta);
    host.replaceChildren();
    for (const att of attachments) {
      const chip = el("button", undefined, "folder-chip");
      chip.type = "button";
      chip.dataset.folderChip = att.folder_id;
      chip.classList.toggle("is-missing", att.exists === false);
      chip.append(svgIcon("folder"), el("span", att.label, "folder-chip-label"));
      if (att.mode === "ro") chip.append(svgIcon("lock"));
      SimjectureI18n.attribute(chip, "title", () => `${att.path} · ${t("workspace.folders.jumpToFolder", { label: att.label })}`);
      chip.onclick = () => window.WorkspaceFiles?.focusRoot?.(att.folder_id);
      host.append(chip);
    }
    if (!project.collection && !state.readonly) {
      const attachBtn = el("button", attachments.length ? "＋" : msg("workspace.folders.quietAttach"), "folder-attach-btn");
      attachBtn.type = "button";
      SimjectureI18n.attribute(attachBtn, "title", () => t("workspace.folders.attachAction"));
      SimjectureI18n.attribute(attachBtn, "aria-label", () => t("workspace.folders.attachAction"));
      attachBtn.onclick = () => openAdhocAttachDialog(project);
      host.append(attachBtn);
    }
  }

  function renderConversation(project, { forceFetch = false } = {}) {
    if (!project) return;
    const switched = project.id !== lastConvId;
    lastConvId = project.id;
    if (Array.isArray(project.attachments)) {
      convAttachments.set(project.id, project.attachments);
    }
    renderConversationChips(project);
    fetchConversationFolders(project.id, { force: forceFetch || switched });
  }

  function openAdhocAttachDialog(project) {
    if (state.readonly || document.querySelector(".folder-dialog")) return;
    const { dialog, form, errEl } = createFolderDialog("workspace.folders.attachTitle");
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
    cancel.onclick = () => dialog.close();
    const save = el("button", msg("workspace.folders.attachSubmit"), "primary");
    save.type = "submit";
    actions.append(cancel, save);
    form.append(pathL, pathInput, hint, errEl, actions);
    form.onsubmit = async (event) => {
      event.preventDefault();
      errEl.hidden = true;
      save.disabled = true;
      try {
        const cur = getAttachments(project.id);
        cur.push({ path: pathInput.value.trim() });
        await saveConversationAttachments(project, cur);
        dialog.close();
      } catch (err) {
        SimjectureI18n.content(errEl, folderErrorMessage(err));
        errEl.hidden = false;
        save.disabled = false;
      }
    };
    document.body.append(dialog);
    dialog.showModal();
    pathInput.focus();
  }

  function selectCollection(collectionId) {
    activeCollectionId = collectionId || null;
    if (!activeCollectionId) return;
    collectionErrors.delete(activeCollectionId);
    renderCollectionFolders(activeCollectionId);
    loadCollectionFolders(activeCollectionId);
  }

  return {
    selectCollection,
    renderConversation,
    getAttachments,
    getAttachment,
    icon: svgIcon,
    refresh: (projectId) => fetchConversationFolders(projectId, { force: true }),
  };
})();
