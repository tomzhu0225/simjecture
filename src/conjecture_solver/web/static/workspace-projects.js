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
  const isRunning = item => !!(item?.running || (state.project?.id === item?.id && state.project.running));
  const restoreFocus = node => {
    if (node?.isConnected) (node.matches("button") ? node : node.querySelector("button"))?.focus();
  };
  const isInteracting = () => Boolean(
    dragging || moving ||
    document.querySelector(".conversation-context-menu, #organization-confirm-dialog, #rename-conversation-dialog")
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
      for (const item of [renameItem, deleteItem]) {
        item.type = "button"; item.setAttribute("role", "menuitem"); item.tabIndex = -1;
      }
      menu.append(renameItem, deleteItem); document.body.append(menu);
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
          const items = [renameItem, deleteItem];
          let index = items.indexOf(document.activeElement);
          index = e.key === "Home" ? 0 : e.key === "End" ? 1 : (index + (e.key === "ArrowUp" ? -1 : 1) + 2) % 2;
          items[index].focus();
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
      await reloadProjects(); if (state.project?.id === id) {state.project = result; selected = result.collection || null; render();}
    });
    for (const link of document.querySelectorAll('.rail-brand,.rail-monitor,.sidebar .brand')) link.href = workspaceURL(link.getAttribute("href"));
    dropTarget($("conversation-drop-target"));
    SimjectureI18n.attribute($("conversation-drop-target"), "title", () => SimjectureI18n.t("ui.drop-conversation-here"));
    dropTarget($("project-list"));
    render();
  }
  function update(data) { if (!enabled) return; collections = data.collections || []; spaces = data.workspaces || spaces; render(); }
  function render() {
    if (!enabled) return;
    const nextListKey = JSON.stringify([
      selected,
      state.readonly,
      collections.map(c => [c.id, c.name, c.description || "", c.instructions || ""]),
    ]);
    if (nextListKey !== collectionListKey) {
      collectionListKey = nextListKey;
      $("collection-list").replaceChildren();
      for (const collection of collections) {
        const button = el("button", undefined, "collection-link"); button.append(el("span", "▱"), el("span", collection.name));
        button.classList.toggle("selected", selected === collection.id); button.onclick = () => select(collection.id);
        conversationMenu(button, collection, true);
        dropTarget(button, collection.id);
        $("collection-list").append(button);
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
    render(); return true;
  }
  return {init, update, render, select, draggable, rename, isInteracting, selected:() => selected, setSelected:id => {selected=id || null; render();}};
})();
