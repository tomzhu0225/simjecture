import { el } from "../shared/dom.ts";
import { t } from "./types.ts";

export const WRITING_SPLIT_RATIO_KEY = "simjecture-writing-split-ratio";
export const WRITING_SPLIT_DEFAULT = 50;
export const WRITING_SPLIT_MIN = 20;
export const WRITING_SPLIT_MAX = 80;

export function clampSplitRatio(value: number): number {
  if (!Number.isFinite(value)) return WRITING_SPLIT_DEFAULT;
  return Math.round(Math.min(WRITING_SPLIT_MAX, Math.max(WRITING_SPLIT_MIN, value)) * 10) / 10;
}

export function loadSplitRatio(): number {
  try {
    const raw = localStorage.getItem(WRITING_SPLIT_RATIO_KEY);
    if (raw != null && raw.trim() !== "") {
      return clampSplitRatio(Number(raw));
    }
  } catch {
    // Storage may be unavailable.
  }
  return WRITING_SPLIT_DEFAULT;
}

export function saveSplitRatio(ratio: number): void {
  try {
    localStorage.setItem(WRITING_SPLIT_RATIO_KEY, String(clampSplitRatio(ratio)));
  } catch {
    // Storage may be unavailable.
  }
}

export function attachWritingSplitResizer(grid: HTMLElement): HTMLElement {
  const resizer = el("div", undefined, "writing-split-resizer");
  resizer.setAttribute("role", "separator");
  resizer.setAttribute("aria-orientation", "vertical");
  resizer.setAttribute("aria-valuemin", String(WRITING_SPLIT_MIN));
  resizer.setAttribute("aria-valuemax", String(WRITING_SPLIT_MAX));
  resizer.setAttribute("tabindex", "0");
  const label = t("workspace.writing.resizeSplit");
  resizer.setAttribute("aria-label", label);
  resizer.title = label;

  let current = loadSplitRatio();
  const applyRatio = (next: number, persist = false): void => {
    current = clampSplitRatio(next);
    grid.style.setProperty("--writing-split-ratio", `${current}%`);
    resizer.setAttribute("aria-valuenow", String(Math.round(current)));
    if (persist) saveSplitRatio(current);
  };
  applyRatio(current, false);

  let dragging = false;
  let activePointerId: number | null = null;
  let pendingClientX: number | null = null;
  let moveRaf = 0;

  const ratioFromClientX = (clientX: number): number | null => {
    const rect = grid.getBoundingClientRect();
    if (!rect || rect.width <= 0) return null;
    return ((clientX - rect.left) / rect.width) * 100;
  };

  const flushMove = (): void => {
    moveRaf = 0;
    if (pendingClientX === null) return;
    const x = pendingClientX;
    pendingClientX = null;
    const next = ratioFromClientX(x);
    if (next !== null) applyRatio(next, false);
  };

  const endDrag = (): void => {
    if (!dragging) return;
    if (moveRaf && typeof cancelAnimationFrame === "function") {
      cancelAnimationFrame(moveRaf);
      moveRaf = 0;
    }
    if (pendingClientX !== null) flushMove();
    dragging = false;
    activePointerId = null;
    resizer.classList.remove("is-dragging");
    document.body?.classList?.remove("writing-split-dragging");
    window.removeEventListener("pointermove", onPointerMove);
    window.removeEventListener("pointerup", onPointerUp);
    window.removeEventListener("pointercancel", onPointerUp);
    saveSplitRatio(current);
  };

  const onPointerMove = (event: PointerEvent): void => {
    if (!dragging) return;
    if (activePointerId !== null && event.pointerId !== activePointerId) return;
    pendingClientX = event.clientX;
    if (typeof requestAnimationFrame === "function") {
      if (!moveRaf) moveRaf = requestAnimationFrame(flushMove);
    } else {
      flushMove();
    }
  };

  const onPointerUp = (event: PointerEvent): void => {
    if (activePointerId !== null && event.pointerId !== activePointerId) return;
    if (activePointerId !== null) {
      try {
        resizer.releasePointerCapture?.(activePointerId);
      } catch {
        // Ignore if capture was already released.
      }
    }
    endDrag();
  };

  resizer.addEventListener("pointerdown", (event: PointerEvent) => {
    if (event.button !== 0) return;
    event.preventDefault();
    dragging = true;
    activePointerId = event.pointerId ?? null;
    resizer.classList.add("is-dragging");
    document.body?.classList?.add("writing-split-dragging");
    if (activePointerId !== null) {
      try {
        resizer.setPointerCapture?.(activePointerId);
      } catch {
        // Fallback to window listeners.
      }
    }
    window.addEventListener("pointermove", onPointerMove);
    window.addEventListener("pointerup", onPointerUp);
    window.addEventListener("pointercancel", onPointerUp);
  });

  resizer.addEventListener("dblclick", () => {
    applyRatio(WRITING_SPLIT_DEFAULT, true);
  });

  resizer.addEventListener("keydown", (event: KeyboardEvent) => {
    const step = event.shiftKey ? 5 : 2;
    if (event.key === "ArrowLeft") {
      event.preventDefault();
      applyRatio(current - step, true);
    } else if (event.key === "ArrowRight") {
      event.preventDefault();
      applyRatio(current + step, true);
    } else if (event.key === "Home") {
      event.preventDefault();
      applyRatio(WRITING_SPLIT_DEFAULT, true);
    }
  });

  return resizer;
}
