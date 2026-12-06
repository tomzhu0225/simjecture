import type { WaTabGroupElement } from "../../types/webawesome.d.ts";

// i18n-technical-start: wheel scrolling normalization for clipped inspector tabs
export function initInspectorTabWheelScroll(): void {
  if (typeof customElements === "undefined") return;
  customElements.whenDefined("wa-tab-group").then(async () => {
    const inspector = document.getElementById("inspector-tabs") as WaTabGroupElement | null;
    if (!inspector) return;
    await inspector.updateComplete;
    const nav = inspector.nav;
    if (!nav) return;
    nav.addEventListener(
      "wheel",
      (event: WheelEvent) => {
        if (event.ctrlKey || nav.scrollWidth <= nav.clientWidth) return;
        // Let native trackpad horizontal scroll pass through unmodified.
        if (Math.abs(event.deltaX) > Math.abs(event.deltaY)) return;
        if (!event.deltaY) return;
        let delta = event.deltaY;
        if (event.deltaMode === 1) {
          delta *= 16;
        } else if (event.deltaMode === 2) {
          delta *= nav.clientWidth || 300;
        }
        const before = nav.scrollLeft;
        nav.scrollLeft += delta;
        if (nav.scrollLeft !== before) event.preventDefault();
      },
      { passive: false },
    );
  });
}
// i18n-technical-end
