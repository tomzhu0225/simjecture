"use strict";
window.WorkspacePanels = (() => {
  const $ = (id) => document.getElementById(id);
  const collapsed = { left: false, right: false };
  const sizes = { left: 224, right: 380 };
  const mobileNavigation = matchMedia("(max-width: 600px)");
  const clamp = (n, min, max) => Math.min(max, Math.max(min, n));
  const store = (key, value) => {
    try {
      localStorage.setItem(key, String(value));
    } catch {}
  };
  for (const side of Object.keys(collapsed)) {
    try {
      collapsed[side] =
        localStorage.getItem(`simjecture-${side}-collapsed`) === "true";
      const saved = Number(localStorage.getItem(`simjecture-${side}-width`));
      if (Number.isFinite(saved) && saved >= 160 && saved <= 800)
        sizes[side] = saved;
    } catch {}
  }
  function positionTab() {
    const inspector = $("research-inspector");
    if (
      inspector &&
      !collapsed.right &&
      inspector.getBoundingClientRect().width
    )
      document.documentElement.style.setProperty(
        "--inspector-edge",
        `${inspector.getBoundingClientRect().left}px`,
      );
  }
  function apply() {
    document.documentElement.style.setProperty(
      "--navigation-width",
      `${sizes.left}px`,
    );
    for (const side of Object.keys(collapsed)) {
      document.documentElement.toggleAttribute(
        `data-${side}-collapsed`,
        collapsed[side],
      );
      const button = $(`${side}-sidebar-toggle`);
      if (button) {
        const label = SimjectureI18n.live(() => SimjectureI18n.t(`panels.${collapsed[side] ? "expand" : "collapse"}.${side}`));
        SimjectureI18n.attribute(button, "aria-label", () => label);
        button.setAttribute("aria-expanded", String(!collapsed[side]));
        SimjectureI18n.attribute(button, "title", () => SimjectureI18n.t("ui.drag-to-resize", {p0: label}));
        SimjectureI18n.content(button.querySelector("span"), (side === "left") === collapsed[side] ? "›" : "‹");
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
    requestAnimationFrame(positionTab);
  }
  let widthMode = "normal"; // normal | wide | focus
  let savedNormalRight = 380;
  function canFocus() {
    return Boolean(
      window.WorkspacePlugins?.isEnabled?.("writing") &&
      document.querySelector("#file-viewer-pane .writing-split-grid, #file-viewer-pane .writing-pdf-wrap"),
    );
  }
  function syncWideButton() {
    document.documentElement.dataset.inspectorWidth = widthMode;
    const btn = $("inspector-wide-toggle");
    if (!btn) return;
    btn.setAttribute("aria-pressed", String(widthMode !== "normal"));
    btn.dataset.widthMode = widthMode;
    btn.textContent = widthMode === "focus" ? "⇥" : widthMode === "wide" ? "⤢" : "⇔";
    const key =
      widthMode === "focus"
        ? "workspace.panels.widthFocus"
        : widthMode === "wide" && canFocus()
          ? "workspace.panels.widthWide"
          : "workspace.files.toggleWide";
    SimjectureI18n.attribute(btn, "title", () => SimjectureI18n.t(key));
    SimjectureI18n.attribute(btn, "aria-label", () => SimjectureI18n.t(key));
  }
  function resize() {
    const split = $("research-layout");
    if (
      !split ||
      !split.getBoundingClientRect().width ||
      split.orientation === "vertical"
    )
      return;
    const total = split.getBoundingClientRect().width;
    const target =
      widthMode === "focus"
        ? Math.max(sizes.right, total * 0.72)
        : widthMode === "wide"
          ? Math.max(sizes.right, total * 0.6)
          : sizes.right;
    if (!collapsed.right)
      split.positionInPixels = clamp(
        target,
        220,
        Math.min(Math.max(220, total - 330), total * 0.74),
      );
    syncWideButton();
    requestAnimationFrame(positionTab);
  }
  function setWideMode(next) {
    const split = $("research-layout");
    if (!split || split.orientation === "vertical") return widthMode;
    const valid = next === "wide" || next === "focus" ? next : "normal";
    if (valid !== "normal") set("right", false);
    if (widthMode === "normal" && valid !== "normal") savedNormalRight = sizes.right;
    widthMode = valid;
    if (valid === "normal") sizes.right = savedNormalRight;
    resize();
    return widthMode;
  }
  function toggleWide() {
    const next =
      widthMode === "normal"
        ? "wide"
        : widthMode === "wide" && canFocus()
          ? "focus"
          : "normal";
    const result = setWideMode(next);
    return result === "normal" ? false : result;
  }
  function getWideMode() {
    return widthMode;
  }
  function set(side, value) {
    const changed = collapsed[side] !== value;
    collapsed[side] = value;
    store(`simjecture-${side}-collapsed`, value);
    apply();
    if (side === "right" && !value && changed) resize();
  }
  function dragSize(side, x) {
    const rail = document.querySelector(".account-rail")?.getBoundingClientRect().width || 0;
    const width =
      side === "left"
        ? x - rail
        : $("research-layout").getBoundingClientRect().right - x;
    if (width < 56) {
      set(side, true);
      return;
    }
    set(side, false);
    sizes[side] = clamp(
      width,
      side === "left" ? 176 : 220,
      side === "left" ? 380 : 800,
    );
    store(`simjecture-${side}-width`, sizes[side]);
    apply();
    if (side === "right") resize();
  }
  function draggable(element, side, clickable) {
    let suppressClick = false;
    element.addEventListener("pointerdown", (event) => {
      if (event.button !== 0) return;
      event.preventDefault();
      const origin = event.clientX;
      let moved = false;
      const move = (e) => {
        if (!moved && Math.abs(e.clientX - origin) < 5) return;
        moved = true;
        document.documentElement.classList.add("resizing-panels");
        dragSize(side, e.clientX);
      };
      const finish = () => {
        window.removeEventListener("pointermove", move);
        window.removeEventListener("pointerup", finish);
        window.removeEventListener("pointercancel", finish);
        document.documentElement.classList.remove("resizing-panels");
        suppressClick = moved;
        setTimeout(() => {
          suppressClick = false;
        }, 0);
      };
      window.addEventListener("pointermove", move);
      window.addEventListener("pointerup", finish);
      window.addEventListener("pointercancel", finish);
    });
    if (clickable)
      element.onclick = () => {
        if (!suppressClick) set(side, !collapsed[side]);
      };
  }
  apply();
  document.addEventListener("DOMContentLoaded", () => {
    for (const side of Object.keys(collapsed))
      draggable($(`${side}-sidebar-toggle`), side, true);
    const handle = $("left-sidebar-resizer");
    draggable(handle, "left", false);
    handle.ondblclick = () => set("left", true);
    handle.onkeydown = (e) => {
      if (!["ArrowLeft", "ArrowRight", "Home", "End", "Enter"].includes(e.key))
        return;
      e.preventDefault();
      if (e.key === "Home" || e.key === "Enter") {
        set("left", true);
        $("left-sidebar-toggle").focus();
      } else
        dragSize(
          "left",
          e.key === "End"
            ? 224 + (document.querySelector(".account-rail")?.getBoundingClientRect().width || 0)
            : sizes.left + (e.key === "ArrowLeft" ? -24 : 24) + (document.querySelector(".account-rail")?.getBoundingClientRect().width || 0),
        );
    };
    customElements.whenDefined("wa-split-panel").then(() => {
      const split = $("research-layout");
      let initialized = false;
      new ResizeObserver(() => {
        if (
          !initialized &&
          split.getBoundingClientRect().width &&
          split.orientation !== "vertical"
        ) {
          initialized = true;
          requestAnimationFrame(resize);
        }
        positionTab();
      }).observe(split);
      new ResizeObserver(positionTab).observe($("research-inspector"));
      split.addEventListener("wa-reposition", () => {
        if (
          !initialized ||
          collapsed.right ||
          split.orientation === "vertical" ||
          !split.getBoundingClientRect().width
        )
          return;
        const width =
          (split.position / 100) * split.getBoundingClientRect().width;
        if (width < 56) set("right", true);
        else if (width >= 220 && width <= 800) {
          sizes.right = width;
          store("simjecture-right-width", width);
        }
        requestAnimationFrame(positionTab);
      });
    });
    if (mobileNavigation.matches) collapsed.left = true;
    mobileNavigation.addEventListener("change", () => {
      if (mobileNavigation.matches) collapsed.left = true;
      else {
        try { collapsed.left = localStorage.getItem("simjecture-left-collapsed") === "true"; }
        catch { collapsed.left = false; }
      }
      apply();
    });
    window.addEventListener("resize", positionTab);
    apply();
  });
  return { set, resize, toggleWide, cycleWide: toggleWide, setWideMode, getWideMode };
})();
