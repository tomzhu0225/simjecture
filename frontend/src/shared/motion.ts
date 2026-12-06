// i18n-technical-start: reduced-motion query, safe smooth scroll, and rAF coalescer
export function prefersReducedMotion(): boolean {
  try {
    return Boolean(globalThis.matchMedia?.("(prefers-reduced-motion: reduce)")?.matches);
  } catch {
    return false;
  }
}

export function scrollIntoViewSafe(
  element: Element | null | undefined,
  options: ScrollIntoViewOptions = {},
): void {
  if (!element || typeof element.scrollIntoView !== "function") return;
  const reduced = prefersReducedMotion();
  const behavior: ScrollBehavior = reduced ? "auto" : (options.behavior ?? "smooth");
  element.scrollIntoView({ ...options, behavior });
}

export interface CoalescedRaf {
  schedule(): void;
  cancel(): void;
}

export function rafCoalesce(callback: () => void): CoalescedRaf {
  let handle = 0;
  return {
    schedule() {
      if (handle) return;
      handle = requestAnimationFrame(() => {
        handle = 0;
        callback();
      });
    },
    cancel() {
      if (!handle) return;
      cancelAnimationFrame(handle);
      handle = 0;
    },
  };
}
// i18n-technical-end
