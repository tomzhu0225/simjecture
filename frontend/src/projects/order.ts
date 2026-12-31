import { activeSpace } from "../shared/url.ts";
import type { CollectionRecord } from "./state.ts";

export function projectOrdering(get: () => CollectionRecord[], render: () => void) {
  // i18n-technical-start: workspace storage key
  const key = "simjecture.projectOrder.v1:" + activeSpace();
  // i18n-technical-end
  let saved: string[] = [];
  let source: string | null = null;
  let marker: HTMLElement | null = null;

  function read() {
    try {
      const ids = JSON.parse(localStorage.getItem(key) || "[]");
      if (Array.isArray(ids)) saved = ids;
    } catch { /* Storage may be unavailable in private browsing. */ }
  }
  read();

  function sort(items: CollectionRecord[]) {
    const rank = new Map(saved.map((id, i) => [id, i]));
    return [...items].sort((a, b) => (rank.get(a.id) ?? -1) - (rank.get(b.id) ?? -1));
  }

  window.addEventListener("storage", (event) => {
    if (event.key !== key) return;
    read();
    const items = get();
    items.splice(0, items.length, ...sort(items));
    render();
  });

  function move(id: string | null | undefined, target?: string, after = false) {
    const items = get();
    const from = items.findIndex((item) => item.id === id);
    if (from < 0 || target === id) return;
    const at = target ? items.findIndex(x => x.id === target) : 0;
    if (at < 0) return;
    // Removing an earlier row shifts the insertion point left by one.
    const index = at + Number(after) - Number(from < at);
    if (index === from) return;
    const [moved] = items.splice(from, 1);
    items.splice(index, 0, moved);
    saved = items.map(x => x.id);
    try {
      localStorage.setItem(key, JSON.stringify(saved));
    } catch {
      // Keep the in-memory order when storage is unavailable.
    }
    render();
  }

  function clear() {
    if (marker) marker.style.removeProperty("box-shadow");
    marker = null;
  }

  function finish() {
    clear();
    source = null;
  }

  function attach(folder: HTMLElement, row: HTMLElement, id: string) {
    row.draggable = true;
    row.addEventListener("dragstart", (event) => {
      if (!event.dataTransfer) return;
      source = id;
      event.dataTransfer.setData("application/x-simjecture-project", id);
      event.dataTransfer.effectAllowed = "move";
    });
    row.addEventListener("dragend", finish);

    function isBelow(event: DragEvent) {
      const rect = row.getBoundingClientRect();
      return event.clientY > rect.top + rect.height / 2;
    }
    folder.addEventListener("dragover", (event) => {
      if (!source) return;
      clear();
      if (source === id) return;
      event.preventDefault();
      event.stopPropagation();
      if (event.dataTransfer) event.dataTransfer.dropEffect = "move";
      marker = folder;
      // i18n-technical-start: CSS drop indicator shadow
      marker.style.boxShadow = "inset 0 " + (isBelow(event) ? "-2px" : "2px") + " #839aff";
      // i18n-technical-end
    }, true);
    folder.addEventListener("dragleave", (event) => {
      if (event.relatedTarget instanceof Node && folder.contains(event.relatedTarget)) return;
      if (marker === folder) clear();
    });
    folder.addEventListener("drop", (event) => {
      if (!source) return;
      event.preventDefault();
      event.stopPropagation();
      const dragged = source;
      finish();
      move(dragged, id, isBelow(event));
    }, true);
  }
  return { sort, move, attach, dragging: () => Boolean(source) };
}
