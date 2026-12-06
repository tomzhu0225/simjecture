import { closeActiveContextMenu, openContextMenu } from "../shared/dom.ts";
import type { ContextMenuItem } from "../shared/dom.ts";

// i18n-technical-start: decorated context menu built on shared openContextMenu primitive
export interface DecoratedMenuOptions {
  x: number;
  y: number;
  items: ContextMenuItem[];
  id?: string;
  ariaLabel?: string;
  dataset?: Record<string, string>;
  anchor?: HTMLElement | null;
  onClose?: () => void;
}

export function closeProjectMenus(): void {
  closeActiveContextMenu();
}

export function openProjectContextMenu(options: DecoratedMenuOptions): () => void {
  const extraController = new AbortController();
  const close = openContextMenu({
    x: options.x,
    y: options.y,
    items: options.items,
    className: "conversation-context-menu",
    anchor: options.anchor,
    onClose: () => {
      extraController.abort();
      options.onClose?.();
    },
  });

  const menu = document.querySelector<HTMLElement>(".conversation-context-menu");
  if (menu) {
    if (options.id) menu.id = options.id;
    if (options.ariaLabel) menu.setAttribute("aria-label", options.ariaLabel);
    if (options.dataset) {
      for (const [k, v] of Object.entries(options.dataset)) {
        menu.dataset[k] = v;
      }
    }
    for (const btn of menu.querySelectorAll<HTMLButtonElement>("button.danger-item")) {
      btn.classList.add("conversation-menu-delete");
    }
    menu.addEventListener(
      "keydown",
      (event) => {
        if (event.key === "Tab") {
          event.preventDefault();
          close();
        }
      },
      { signal: extraController.signal },
    );
  }

  window.addEventListener("hashchange", close, { signal: extraController.signal });
  return close;
}

export function restoreButtonFocus(node: Element | null | undefined): void {
  if (!node || !node.isConnected) return;
  const target = node.matches("button")
    ? (node as HTMLElement)
    : node.querySelector<HTMLElement>("button");
  target?.focus({ preventScroll: true });
}
// i18n-technical-end
