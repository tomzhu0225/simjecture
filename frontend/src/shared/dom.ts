// i18n-technical-start: shared DOM helpers, top-layer toast, dialogs, and context menus
export function $<T extends HTMLElement = HTMLElement>(id: string): T | null {
  return document.getElementById(id) as T | null;
}

export function el<K extends keyof HTMLElementTagNameMap>(
  tag: K,
  text?: unknown,
  className?: string,
): HTMLElementTagNameMap[K] {
  const node = document.createElement(tag);
  if (text !== undefined) {
    if (globalThis.SimjectureI18n?.content) {
      globalThis.SimjectureI18n.content(node, text);
    } else {
      node.textContent = String(text ?? "");
    }
  }
  if (className) node.className = className;
  return node;
}

export function dataEl<K extends keyof HTMLElementTagNameMap>(
  tag: K,
  text?: unknown,
  className?: string,
): HTMLElementTagNameMap[K] {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = String(text ?? "");
  if (className) node.className = className;
  return node;
}

let toastTimer: ReturnType<typeof setTimeout> | undefined;

export function toast(message: unknown, error = false): void {
  const target = $("toast");
  if (!target) return;
  if (globalThis.SimjectureI18n?.content) {
    globalThis.SimjectureI18n.content(target, message);
  } else {
    target.textContent = String(message ?? "");
  }
  target.className = `toast${error ? " error" : ""}`;
  target.hidden = false;
  if (target.getAttribute("popover") === "manual" && typeof target.showPopover === "function") {
    try {
      if (!target.matches(":popover-open")) target.showPopover();
    } catch {
      // Fallback to normal flow when top-layer popover is unavailable.
    }
  }
  if (toastTimer !== undefined) clearTimeout(toastTimer);
  toastTimer = setTimeout(() => {
    target.hidden = true;
    if (target.getAttribute("popover") === "manual" && typeof target.hidePopover === "function") {
      try {
        if (target.matches(":popover-open")) target.hidePopover();
      } catch {
        // Ignore already-closed popover.
      }
    }
  }, error ? 13000 : 5500);
}

export async function action(
  button: HTMLButtonElement,
  fn: () => Promise<void>,
  isDisabledAfter?: () => boolean,
): Promise<void> {
  if (button.disabled) return;
  button.disabled = true;
  try {
    await fn();
  } catch (err) {
    toast(err instanceof Error ? err.message : String(err), true);
  } finally {
    button.disabled = isDisabledAfter ? isDisabledAfter() : false;
  }
}
// i18n-technical-end

// i18n-technical-start: shared modal dialog primitive with submitting lock and focus restore
export interface DialogOptions {
  className?: string;
  ariaLabel?: () => string;
  ariaLabelledBy?: string;
  closeOnBackdrop?: boolean;
  closeOnHashChange?: boolean;
  onClose?: () => void;
}

export interface ManagedDialog {
  readonly element: HTMLDialogElement;
  readonly errorNode: HTMLParagraphElement;
  setBusy(busy: boolean): void;
  isBusy(): boolean;
  setError(message: unknown): void;
  clearError(): void;
  open(initialFocus?: HTMLElement | null): void;
  close(): void;
}

export function createDialog(options: DialogOptions = {}): ManagedDialog {
  const opener = document.activeElement instanceof HTMLElement ? document.activeElement : null;
  const dialog = document.createElement("dialog");
  if (options.className) dialog.className = options.className;
  if (options.ariaLabelledBy) {
    dialog.setAttribute("aria-labelledby", options.ariaLabelledBy);
  } else if (options.ariaLabel && globalThis.SimjectureI18n?.attribute) {
    globalThis.SimjectureI18n.attribute(dialog, "aria-label", options.ariaLabel);
  } else if (options.ariaLabel) {
    dialog.setAttribute("aria-label", options.ariaLabel());
  }

  const errorNode = el("p", "", "form-error");
  errorNode.setAttribute("role", "alert");

  let busy = false;
  let pointerDownOnBackdrop = false;

  dialog.addEventListener("cancel", (event) => {
    if (busy) event.preventDefault();
  });

  if (options.closeOnBackdrop !== false) {
    dialog.addEventListener("pointerdown", (event) => {
      pointerDownOnBackdrop = event.target === dialog;
    });
    dialog.addEventListener("click", (event) => {
      if (pointerDownOnBackdrop && event.target === dialog && !busy) {
        dialog.close();
      }
      pointerDownOnBackdrop = false;
    });
  }

  const routeChanged = () => {
    if (!busy && dialog.open) dialog.close();
  };
  if (options.closeOnHashChange !== false) {
    window.addEventListener("hashchange", routeChanged);
  }

  dialog.addEventListener("close", () => {
    if (options.closeOnHashChange !== false) {
      window.removeEventListener("hashchange", routeChanged);
    }
    dialog.remove();
    options.onClose?.();
    if (opener && opener.isConnected) {
      opener.focus({ preventScroll: true });
    }
  });

  return {
    element: dialog,
    errorNode,
    setBusy(next: boolean) {
      busy = next;
    },
    isBusy() {
      return busy;
    },
    setError(message: unknown) {
      if (globalThis.SimjectureI18n?.content) {
        globalThis.SimjectureI18n.content(errorNode, message);
      } else {
        errorNode.textContent = String(message ?? "");
      }
    },
    clearError() {
      errorNode.textContent = "";
    },
    open(initialFocus?: HTMLElement | null) {
      errorNode.textContent = "";
      if (!dialog.isConnected) document.body.append(dialog);
      if (!dialog.open) dialog.showModal();
      initialFocus?.focus();
    },
    close() {
      if (dialog.open) dialog.close();
    },
  };
}
// i18n-technical-end

// i18n-technical-start: AbortController-backed single-open context menu primitive
export interface ContextMenuItem {
  label: unknown;
  danger?: boolean;
  disabled?: boolean;
  onSelect: () => void | Promise<void>;
}

export interface ContextMenuOptions {
  x: number;
  y: number;
  items: ContextMenuItem[];
  className?: string;
  anchor?: HTMLElement | null;
  onClose?: () => void;
}

let activeMenuClose: (() => void) | null = null;

export function closeActiveContextMenu(): void {
  activeMenuClose?.();
}

export function openContextMenu(options: ContextMenuOptions): () => void {
  closeActiveContextMenu();
  const controller = new AbortController();
  const { signal } = controller;
  const opener = options.anchor ?? (document.activeElement instanceof HTMLElement ? document.activeElement : null);

  const menu = document.createElement("div");
  menu.className = options.className ? `context-menu ${options.className}` : "context-menu";
  menu.setAttribute("role", "menu");
  menu.style.position = "fixed";
  menu.style.left = `${Math.max(8, options.x)}px`;
  menu.style.top = `${Math.max(8, options.y)}px`;

  const buttons: HTMLButtonElement[] = [];
  const close = () => {
    if (signal.aborted) return;
    controller.abort();
    menu.remove();
    if (activeMenuClose === close) activeMenuClose = null;
    options.onClose?.();
    if (opener && opener.isConnected) opener.focus({ preventScroll: true });
  };
  activeMenuClose = close;

  for (const item of options.items) {
    const btn = el("button", item.label, item.danger ? "danger-item" : undefined);
    btn.type = "button";
    btn.setAttribute("role", "menuitem");
    if (item.disabled) btn.disabled = true;
    btn.addEventListener("click", () => {
      close();
      void item.onSelect();
    });
    menu.append(btn);
    if (!item.disabled) buttons.push(btn);
  }

  document.body.append(menu);
  const rect = menu.getBoundingClientRect();
  const clampedLeft = Math.max(8, Math.min(options.x, window.innerWidth - rect.width - 8));
  const clampedTop = Math.max(8, Math.min(options.y, window.innerHeight - rect.height - 8));
  menu.style.left = `${clampedLeft}px`;
  menu.style.top = `${clampedTop}px`;
  buttons[0]?.focus({ preventScroll: true });

  menu.addEventListener("keydown", (event) => {
    if (!buttons.length) return;
    const current = buttons.indexOf(document.activeElement as HTMLButtonElement);
    if (event.key === "ArrowDown") {
      event.preventDefault();
      buttons[(current + 1) % buttons.length].focus();
    } else if (event.key === "ArrowUp") {
      event.preventDefault();
      buttons[(current - 1 + buttons.length) % buttons.length].focus();
    } else if (event.key === "Home") {
      event.preventDefault();
      buttons[0].focus();
    } else if (event.key === "End") {
      event.preventDefault();
      buttons[buttons.length - 1].focus();
    } else if (event.key === "Escape") {
      event.preventDefault();
      close();
    }
  }, { signal });

  document.addEventListener("pointerdown", (event) => {
    if (!menu.contains(event.target as Node)) close();
  }, { capture: true, signal });
  window.addEventListener("resize", close, { signal });
  window.addEventListener("scroll", close, { capture: true, signal });
  window.addEventListener("blur", close, { signal });
  return close;
}
// i18n-technical-end
