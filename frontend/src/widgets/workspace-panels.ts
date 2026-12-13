import type { WaSplitPanelElement } from "../../types/webawesome.d.ts";
import type {
  InspectorWidthMode,
  MobilePane,
  PanelSide,
  WorkspacePanelsApi,
} from "../../types/window-bridge.d.ts";
import { icon } from "../shared/icons.ts";
import { rafCoalesce } from "../shared/motion.ts";

export function createWorkspacePanels(): WorkspacePanelsApi {
  const $ = (id: string) => document.getElementById(id);
  const collapsed: Record<PanelSide, boolean> = { left: false, right: false };
  const sizes: Record<PanelSide, number> = { left: 224, right: 380 };
  const mobileNavigation = matchMedia("(max-width: 600px)");
  const narrowLayout = matchMedia("(max-width: 1000px)");
  let mobilePane: MobilePane = "conversation";
  const clamp = (n: number, min: number, max: number) => Math.min(max, Math.max(min, n));

  const store = (key: string, value: string | number | boolean): void => {
    try {
      localStorage.setItem(key, String(value));
    } catch {
      // Storage may be unavailable.
    }
  };

  const maxRightWidth = (total: number): number =>
    Math.max(800, Math.round((total || window.innerWidth || 1200) * 0.75));

  for (const side of ["left", "right"] as const) {
    try {
      collapsed[side] = localStorage.getItem(`simjecture-${side}-collapsed`) === "true";
      const saved = Number(localStorage.getItem(`simjecture-${side}-width`));
      const cap = side === "left" ? 380 : maxRightWidth(window.innerWidth);
      if (Number.isFinite(saved) && saved >= 160 && saved <= cap) {
        sizes[side] = saved;
      }
    } catch {
      // Storage may be unavailable.
    }
  }

  let widthMode: InspectorWidthMode = "normal";
  let savedNormalRight = sizes.right;
  let programmaticResize = false;

  try {
    const savedMode = localStorage.getItem("simjecture-right-width-mode");
    if (savedMode === "wide" || savedMode === "focus") widthMode = "wide";
  } catch {
    // Storage may be unavailable.
  }

  function canFocus(): boolean {
    return Boolean(
      window.WorkspacePlugins?.isEnabled?.("writing") &&
        document.querySelector(
          "#file-viewer-pane .writing-split-grid, #file-viewer-pane .writing-pdf-wrap, #file-viewer-pane .writing-pdf-pane",
        ),
    );
  }

  function positionTabNow(): void {
    const inspector = $("research-inspector");
    if (!inspector || collapsed.right) return;
    const rect = inspector.getBoundingClientRect();
    if (rect.width) {
      document.documentElement.style.setProperty("--inspector-edge", `${rect.left}px`);
    }
  }

  const positionTabScheduler = rafCoalesce(positionTabNow);

  function syncWideButton(): void {
    document.documentElement.dataset.inspectorWidth = widthMode;
    const btn = $("inspector-wide-toggle");
    if (!btn) return;
    btn.setAttribute("aria-pressed", String(widthMode !== "normal"));
    btn.dataset.widthMode = widthMode;
    const glyphName =
      widthMode === "focus"
        ? "collapse"
        : widthMode === "wide" && canFocus()
          ? "arrow-right"
          : widthMode === "wide"
            ? "collapse"
            : "expand";
    btn.replaceChildren(icon(glyphName, { size: 14 }));
    const key =
      widthMode === "focus"
        ? "workspace.panels.widthFocus"
        : widthMode === "wide" && canFocus()
          ? "workspace.panels.widthWide"
          : "workspace.files.toggleWide";
    SimjectureI18n.attribute(btn, "title", () => SimjectureI18n.t(key));
    SimjectureI18n.attribute(btn, "aria-label", () => SimjectureI18n.t(key));
  }

  function syncMobilePaneButtons(): void {
    document.documentElement.dataset.mobilePane = mobilePane;
    const switcher = $("mobile-pane-switch");
    if (!switcher) return;
    for (const btn of switcher.querySelectorAll<HTMLButtonElement>("button[data-mobile-pane]")) {
      const active = btn.dataset.mobilePane === mobilePane;
      btn.classList.toggle("selected", active);
      btn.setAttribute("aria-pressed", String(active));
    }
  }

  function apply(): void {
    document.documentElement.style.setProperty("--navigation-width", `${sizes.left}px`);
    for (const side of ["left", "right"] as const) {
      const effectiveCollapsed =
        side === "right" && narrowLayout.matches ? mobilePane !== "inspector" : collapsed[side];
      document.documentElement.toggleAttribute(`data-${side}-collapsed`, effectiveCollapsed);
      const button = $(`${side}-sidebar-toggle`);
      if (button) {
        const label = SimjectureI18n.live(() =>
          SimjectureI18n.t(`panels.${effectiveCollapsed ? "expand" : "collapse"}.${side}`),
        );
        SimjectureI18n.attribute(button, "aria-label", () => label);
        button.setAttribute("aria-expanded", String(!effectiveCollapsed));
        SimjectureI18n.attribute(button, "title", () =>
          SimjectureI18n.t("ui.drag-to-resize", { p0: label }),
        );
        const span = button.querySelector("span");
        if (span) {
          span.replaceChildren(
            icon((side === "left") === effectiveCollapsed ? "chevron-right" : "chevron-left", {
              size: 14,
            }),
          );
        }
      }
    }
    const handle = $("left-sidebar-resizer");
    if (handle) {
      handle.setAttribute("aria-valuemin", "0");
      handle.setAttribute("aria-valuemax", "380");
      handle.setAttribute(
        "aria-valuenow",
        collapsed.left ? "0" : String(Math.round(sizes.left)),
      );
    }
    syncMobilePaneButtons();
    syncWideButton();
    positionTabScheduler.schedule();
  }

  function resize(): void {
    const split = $("research-layout") as WaSplitPanelElement | null;
    if (!split || split.orientation === "vertical") return;
    const total = split.getBoundingClientRect().width;
    if (!total) return;
    const target =
      widthMode === "focus"
        ? Math.max(sizes.right, total * 0.72)
        : widthMode === "wide"
          ? Math.max(sizes.right, total * 0.6)
          : sizes.right;
    if (!collapsed.right) {
      const clamped = clamp(target, 220, Math.min(Math.max(220, total - 330), total * 0.74));
      programmaticResize = true;
      split.setAttribute("position-in-pixels", String(Math.round(clamped)));
      split.positionInPixels = clamped;
      const done = split.updateComplete ?? Promise.resolve(true);
      done.then(() => {
        programmaticResize = false;
      });
    }
    syncWideButton();
    positionTabScheduler.schedule();
  }

  function setWideMode(
    next: InspectorWidthMode | string,
    options: { persist?: boolean } = {},
  ): InspectorWidthMode {
    const persist = options.persist !== false;
    const split = $("research-layout") as WaSplitPanelElement | null;
    if (!split || split.orientation === "vertical") return widthMode;
    const valid: InspectorWidthMode = next === "wide" || next === "focus" ? next : "normal";
    if (valid !== "normal") set("right", false);
    if (widthMode === "normal" && valid !== "normal") savedNormalRight = sizes.right;
    widthMode = valid;
    if (valid === "normal") sizes.right = savedNormalRight;
    if (persist) {
      store("simjecture-right-width-mode", valid === "focus" ? "wide" : valid);
    }
    resize();
    return widthMode;
  }

  function toggleWide(): false | InspectorWidthMode {
    const next: InspectorWidthMode =
      widthMode === "normal"
        ? "wide"
        : widthMode === "wide" && canFocus()
          ? "focus"
          : "normal";
    const result = setWideMode(next);
    return result === "normal" ? false : result;
  }

  function getWideMode(): InspectorWidthMode {
    return widthMode;
  }

  function setMobilePane(pane: MobilePane | string): MobilePane {
    mobilePane = pane === "inspector" ? "inspector" : "conversation";
    apply();
    return mobilePane;
  }

  function getMobilePane(): MobilePane {
    return mobilePane;
  }

  function set(side: PanelSide, value: boolean, options: { persist?: boolean } = {}): void {
    if (side === "right" && narrowLayout.matches) {
      mobilePane = value ? "conversation" : "inspector";
      apply();
      return;
    }
    const persist = options.persist !== false;
    collapsed[side] = value;
    if (persist) store(`simjecture-${side}-collapsed`, value);
    apply();
    if (side === "right" && !value) {
      resize();
      requestAnimationFrame(() => {
        if (!collapsed.right) resize();
      });
    }
  }

  function restore(): void {
    apply();
    if (!collapsed.right) {
      resize();
      requestAnimationFrame(() => {
        if (!collapsed.right) resize();
      });
    }
  }

  function dragSize(side: PanelSide, x: number, options: { persist?: boolean } = {}): void {
    const persist = options.persist !== false;
    const split = $("research-layout") as WaSplitPanelElement | null;
    const railWidth = document.querySelector(".account-rail")?.getBoundingClientRect().width || 0;
    const splitRect = side === "right" ? split?.getBoundingClientRect() : null;
    if (side === "right" && !splitRect) return;
    const width = side === "left" ? x - railWidth : splitRect!.right - x;
    if (width < 56) {
      set(side, true, { persist });
      return;
    }
    collapsed[side] = false;
    const rightCap = side === "right" ? maxRightWidth(splitRect!.width) : 380;
    sizes[side] = clamp(width, side === "left" ? 176 : 220, side === "left" ? 380 : rightCap);
    if (side === "right") {
      savedNormalRight = sizes.right;
      if (widthMode !== "normal") {
        widthMode = "normal";
        if (persist) store("simjecture-right-width-mode", "normal");
      }
    }
    if (persist) {
      store(`simjecture-${side}-collapsed`, false);
      store(`simjecture-${side}-width`, sizes[side]);
    }
    apply();
    if (side === "right") resize();
  }

  function draggable(element: HTMLElement | null, side: PanelSide, clickable: boolean): void {
    if (!element) return;
    let suppressClick = false;
    element.addEventListener("pointerdown", (event: PointerEvent) => {
      if (event.button !== 0) return;
      event.preventDefault();
      const pointerId = event.pointerId;
      const origin = event.clientX;
      let moved = false;
      try {
        element.setPointerCapture?.(pointerId);
      } catch {
        // Synthetic pointer events in tests may not support capture.
      }
      let pendingX: number | null = null;
      let dragRaf = 0;
      const flushDrag = () => {
        dragRaf = 0;
        if (pendingX === null) return;
        const x = pendingX;
        pendingX = null;
        dragSize(side, x, { persist: false });
      };
      const move = (e: PointerEvent) => {
        if (e.pointerId !== pointerId) return;
        if (!moved && Math.abs(e.clientX - origin) < 5) return;
        moved = true;
        document.documentElement.classList.add("resizing-panels");
        pendingX = e.clientX;
        if (typeof requestAnimationFrame === "function") {
          if (!dragRaf) dragRaf = requestAnimationFrame(flushDrag);
        } else {
          flushDrag();
        }
      };
      const finish = (e: PointerEvent) => {
        if (e.pointerId !== pointerId) return;
        if (dragRaf && typeof cancelAnimationFrame === "function") {
          cancelAnimationFrame(dragRaf);
          dragRaf = 0;
        }
        if (pendingX !== null) flushDrag();
        window.removeEventListener("pointermove", move);
        window.removeEventListener("pointerup", finish);
        window.removeEventListener("pointercancel", finish);
        document.documentElement.classList.remove("resizing-panels");
        if (moved) {
          store(`simjecture-${side}-collapsed`, collapsed[side]);
          if (!collapsed[side]) store(`simjecture-${side}-width`, sizes[side]);
          if (side === "right") store("simjecture-right-width-mode", widthMode === "focus" ? "wide" : widthMode);
        }
        suppressClick = moved;
        setTimeout(() => {
          suppressClick = false;
        }, 0);
      };
      window.addEventListener("pointermove", move);
      window.addEventListener("pointerup", finish);
      window.addEventListener("pointercancel", finish);
    });
    if (clickable) {
      element.onclick = () => {
        if (!suppressClick) set(side, !collapsed[side], { persist: !mobileNavigation.matches || side !== "left" });
      };
    }
  }

  apply();
  document.addEventListener("DOMContentLoaded", () => {
    for (const side of ["left", "right"] as const) {
      draggable($(`${side}-sidebar-toggle`), side, true);
    }
    const handle = $("left-sidebar-resizer");
    if (handle) {
      draggable(handle, "left", false);
      handle.ondblclick = () => set("left", true);
      handle.onkeydown = (e: KeyboardEvent) => {
        if (!["ArrowLeft", "ArrowRight", "Home", "End", "Enter"].includes(e.key)) return;
        e.preventDefault();
        if (e.key === "Home" || e.key === "Enter") {
          set("left", true);
          $("left-sidebar-toggle")?.focus();
        } else {
          const railWidth =
            document.querySelector(".account-rail")?.getBoundingClientRect().width || 0;
          const targetX =
            e.key === "End"
              ? 380 + railWidth
              : sizes.left + (e.key === "ArrowLeft" ? -24 : 24) + railWidth;
          dragSize("left", targetX, { persist: true });
        }
      };
    }

    customElements?.whenDefined?.("wa-split-panel").then(() => {
      const split = $("research-layout") as WaSplitPanelElement | null;
      if (!split) return;
      let wasVisible = false;
      let userResizingRight = false;
      let userResizeTimer: ReturnType<typeof setTimeout> | null = null;

      const isDividerEvent = (event: Event): boolean =>
        Boolean(
          event.composedPath?.().some(
            (n) =>
              n instanceof Element &&
              (n.getAttribute("part") === "divider" || n.classList.contains("resize-grip")),
          ),
        );

      const endUserResizeSoon = () => {
        if (userResizeTimer !== null) clearTimeout(userResizeTimer);
        userResizeTimer = setTimeout(() => {
          userResizingRight = false;
        }, 120);
      };

      const startUserDrag = (event: Event) => {
        if (!isDividerEvent(event)) return;
        if (userResizeTimer !== null) clearTimeout(userResizeTimer);
        userResizingRight = true;
        const release = () => {
          window.removeEventListener("mouseup", release);
          window.removeEventListener("touchend", release);
          window.removeEventListener("pointercancel", release);
          window.removeEventListener("blur", release);
          endUserResizeSoon();
        };
        window.addEventListener("mouseup", release);
        window.addEventListener("touchend", release);
        window.addEventListener("pointercancel", release);
        window.addEventListener("blur", release);
      };

      split.addEventListener("mousedown", startUserDrag);
      split.addEventListener("touchstart", startUserDrag, { passive: true });
      split.addEventListener("keydown", (event: KeyboardEvent) => {
        if (!isDividerEvent(event)) return;
        if (["ArrowLeft", "ArrowRight", "Home", "End", "Enter"].includes(event.key)) {
          if (userResizeTimer !== null) clearTimeout(userResizeTimer);
          userResizingRight = true;
          endUserResizeSoon();
        }
      });

      new ResizeObserver(() => {
        const w = split.getBoundingClientRect().width;
        if (!w) {
          wasVisible = false;
          return;
        }
        if (!wasVisible && split.orientation !== "vertical") {
          wasVisible = true;
          if (!collapsed.right) {
            resize();
            requestAnimationFrame(() => {
              if (!collapsed.right) resize();
            });
          }
        }
        positionTabScheduler.schedule();
      }).observe(split);

      const inspector = $("research-inspector");
      if (inspector) {
        new ResizeObserver(() => positionTabScheduler.schedule()).observe(inspector);
      }

      split.addEventListener("wa-reposition", () => {
        const total = split.getBoundingClientRect().width;
        if (collapsed.right || split.orientation === "vertical" || !total) return;
        const width = (split.position / 100) * total;
        if (!userResizingRight || programmaticResize) {
          if (!Number.isFinite(width) || width < 56) {
            requestAnimationFrame(() => {
              if (!collapsed.right) resize();
            });
          }
          positionTabScheduler.schedule();
          return;
        }
        const cap = maxRightWidth(total);
        if (width < 56) set("right", true);
        else if (width >= 220 && width <= cap) {
          sizes.right = width;
          savedNormalRight = width;
          if (widthMode !== "normal") {
            widthMode = "normal";
            store("simjecture-right-width-mode", "normal");
            syncWideButton();
          }
          store("simjecture-right-width", width);
          split.setAttribute("position-in-pixels", String(Math.round(width)));
        }
        positionTabScheduler.schedule();
      });
    });

    const mobileSwitcher = $("mobile-pane-switch");
    if (mobileSwitcher) {
      for (const btn of mobileSwitcher.querySelectorAll<HTMLButtonElement>(
        "button[data-mobile-pane]",
      )) {
        btn.addEventListener("click", () => {
          setMobilePane(btn.dataset.mobilePane || "conversation");
        });
      }
    }
    if (mobileNavigation.matches) collapsed.left = true;
    mobileNavigation.addEventListener("change", () => {
      if (mobileNavigation.matches) collapsed.left = true;
      else {
        try {
          collapsed.left = localStorage.getItem("simjecture-left-collapsed") === "true";
        } catch {
          collapsed.left = false;
        }
      }
      apply();
    });
    narrowLayout.addEventListener("change", () => {
      if (narrowLayout.matches) mobilePane = "conversation";
      apply();
      if (!narrowLayout.matches && !collapsed.right) {
        resize();
        requestAnimationFrame(() => {
          if (!collapsed.right) resize();
        });
      }
    });
    window.addEventListener("resize", () => positionTabScheduler.schedule());
    apply();
  });

  return {
    set,
    resize,
    restore,
    toggleWide,
    cycleWide: toggleWide,
    setWideMode,
    getWideMode,
    setMobilePane,
    getMobilePane,
  };
}
