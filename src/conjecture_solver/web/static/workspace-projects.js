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
  let dragging = null, moving = false;
  let closeConversationMenu = () => {};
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
      const keyboard = event.type === "keydown";
      const x = keyboard ? rect.left : event.clientX;
      const y = keyboard ? rect.bottom : event.clientY;
      menu.style.left = `${Math.max(4, Math.min(x, innerWidth - menu.offsetWidth - 4))}px`;
      menu.style.top = `${Math.max(4, Math.min(y, innerHeight - menu.offsetHeight - 4))}px`;
      const events = new AbortController();
      const close = (restore = false) => {
        events.abort(); menu.remove();
        if (restore && node.isConnected) (node.matches("button") ? node : node.querySelector("button"))?.focus();
        closeConversationMenu = () => {};
      };
      closeConversationMenu = close;
      renameItem.onclick = () => { close(); rename(conversation, collection); };
      deleteItem.onclick = () => {
        close();
        if (collection) { deleteCollection(conversation); return; }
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
    node.draggable = !state.readonly && !conversation.running &&
      !(state.project?.id === conversation.id && state.project.running);
    node.addEventListener("dragstart", event => {
      if (!node.draggable) { event.preventDefault(); return; }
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
    const allowed = event => !state.readonly && !moving &&
      Array.from(event.dataTransfer.types).includes(dragType);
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
      if (!conversation || conversation.running || (conversation.collection || null) === collection) return;
      const target = collection ? collections.find(c => c.id === collection)?.name : null;
      const message = collection
        ? SimjectureI18n.t("ui.confirm-move-conversation", {name:conversation.name, target})
        : SimjectureI18n.t("ui.confirm-ungroup-conversation", {name:conversation.name});
      moving = true;
      try {
        if (!window.confirm(message)) return;
        const result = await api("assign-collection", {project:id, collection});
        if (state.project?.id === id) state.project = result;
        await reloadProjects();
        if (state.view === "collection") select(selected, false);
        toast(SimjectureI18n.t("ui.conversation-moved"));
      } catch (error) { toast(error.message, true); }
      finally { moving = false; dragging = null; }
    };
  }
  async function deleteCollection(collection) {
    if (state.readonly || !window.confirm(SimjectureI18n.t(
      hosted ? "ui.confirm-delete-project-hosted" : "ui.confirm-delete-project",
      {name:collection.name}))) return;
    try {
      await api("delete-collection", {id:collection.id, confirm:collection.id});
      if (state.project?.collection === collection.id) await refreshProject();
      if (selected === collection.id) selected = null;
      await reloadProjects();
      if (state.view === "collection") { location.hash = "home"; view("home"); }
      toast(SimjectureI18n.t("ui.project-deleted-kept-conversations"));
    } catch (error) { toast(error.message, true); }
  }
  function rename(conversation, collection = false) {
    if (state.readonly || document.getElementById("rename-conversation-dialog")) return;
    const dialog = el("dialog", undefined, "organization-dialog");
    dialog.id = "rename-conversation-dialog";
    const form = el("form");
    const label = el("label", SimjectureI18n.t(collection ? "ui.rename-project" : "ui.rename-conversation"));
    const input = el("input"); input.id = "rename-conversation-name";
    label.htmlFor = input.id; input.value = conversation.name; input.maxLength = collection ? (hosted ? 100 : 160) : 200; input.required = true;
    const error = el("p", ""); error.setAttribute("role", "alert");
    const save = el("button", SimjectureI18n.t("ui.save")); save.type = "submit";
    const cancel = el("button", SimjectureI18n.t("ui.cancel")); cancel.type = "button";
    cancel.onclick = () => dialog.close();
    form.append(label, input, error, save, cancel); dialog.append(form); document.body.append(dialog);
    dialog.addEventListener("close", () => dialog.remove());
    form.onsubmit = async event => {
      event.preventDefault(); save.disabled = true;
      try {
        const result = collection
          ? await api("collections", {id:conversation.id, name:input.value,
              description:conversation.description || "", instructions:conversation.instructions || ""})
          : await api("rename-conversation", {project:conversation.id, name:input.value});
        if (!collection && state.project?.id === conversation.id) state.project = result;
        await reloadProjects();
        if (state.project?.id === conversation.id) renderProject(true);
        if (state.view === "collection") select(selected, false);
        dialog.close();
      } catch (e) { error.textContent = e.message; }
      finally { save.disabled = false; }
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
    render();
  }
  function update(data) { if (!enabled) return; collections = data.collections || []; spaces = data.workspaces || spaces; render(); }
  function render() {
    if (!enabled) return;
    $("collection-list").replaceChildren();
    for (const collection of collections) {
      const button = el("button", undefined, "collection-link"); button.append(el("span", "▱"), el("span", collection.name));
      button.classList.toggle("selected", selected === collection.id); button.onclick = () => select(collection.id);
      conversationMenu(button, collection, true);
      dropTarget(button, collection.id);
      $("collection-list").append(button);
    }
    dropTarget($("conversation-drop-target"));
    SimjectureI18n.attribute($("conversation-drop-target"), "title", () => SimjectureI18n.t("ui.drop-conversation-here"));
    dropTarget($("project-list"));
    const current = collections.find(c => c.id === selected);
    $("home-collection").hidden = !current;
    SimjectureI18n.content($("home-collection"), current ? `▱ ${current.name}` : "");
    $("conversation-collection-label").hidden = !collections.length;
    const picker = $("conversation-collection"); picker.replaceChildren(SimjectureI18n.bindText(new Option("", ""), () => SimjectureI18n.t("ui.no-project")));
    for (const item of collections) picker.add(new Option(item.name, item.id));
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
    if (hosted) SimjectureI18n.attribute($("collection-upload"), "title", () => SimjectureI18n.t("ui.add-scientific-files-within-a-conversation"));
    $("collection-new-chat").disabled = state.readonly;
    render(); return true;
  }
  return {init, update, render, select, draggable, rename, selected:() => selected, setSelected:id => {selected=id || null; render();}};
})();
