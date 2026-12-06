import { el } from "../shared/dom.ts";
import { icon } from "../shared/icons.ts";
import {
  isSafeAppUrl,
  type PdfViewerHandle,
  type PdfViewerOptions,
  type PdfViewerState,
} from "./types.ts";

// i18n-technical-start: PDF zoom stops, URL builder, and active viewer lifecycle registry
const PDF_ZOOM_STOPS = [0.5, 0.75, 1.0, 1.25, 1.5, 2.0, 2.5, 3.0, 4.0];

interface MountedPdfRecord {
  shell: HTMLElement;
  destroy: () => void;
}

const mountedPdfRecords = new Set<MountedPdfRecord>();

export function cleanupPdfViewers(container?: ParentNode | null): void {
  for (const record of [...mountedPdfRecords]) {
    if (!container || !record.shell.isConnected || container.contains(record.shell)) {
      record.destroy();
    }
  }
}

export function urlHasRenderKey(rawUrl: string | null | undefined): boolean {
  if (!rawUrl) return false;
  try {
    const base = typeof location !== "undefined" && location.origin ? location.origin : "http://localhost";
    const parsed = new URL(rawUrl, base);
    return parsed.searchParams.has("render_key");
  } catch {
    return rawUrl.includes("render_key=");
  }
}

export function isFixedDpiPdf(opts: PdfViewerOptions, firstBaseUrl: string | null): boolean {
  if (opts.fixedDpi) return true;
  if (firstBaseUrl && urlHasRenderKey(firstBaseUrl) && (!opts.pdfPath || !opts.projectId)) {
    return true;
  }
  return false;
}

export function buildPdfPageUrl(
  workspaceURL: (path: string) => string,
  opts: PdfViewerOptions,
  pageNum: string | number,
  dpi: number,
  baseUrl: string | null = null,
): string {
  if (baseUrl) {
    try {
      const base = typeof location !== "undefined" && location.origin ? location.origin : "http://localhost";
      const u = new URL(baseUrl, base);
      if (u.searchParams.has("render_key")) {
        if (!opts.pdfPath || !opts.projectId || opts.fixedDpi) {
          return u.pathname + u.search + u.hash;
        }
      } else {
        u.searchParams.set("dpi", String(dpi));
        return u.pathname + u.search + u.hash;
      }
    } catch {
      // Fall back to constructing path-based pdf-page URL below.
    }
  }
  const params = new URLSearchParams({
    project_id: opts.projectId || "",
    path: opts.pdfPath || "",
    page: String(pageNum),
    dpi: String(dpi),
  });
  if (opts.root && opts.root !== "conversation") params.set("root", opts.root);
  if (opts.compiled) params.set("compiled", "1");
  if (opts.sha256) params.set("v", opts.sha256);
  if (opts.source === "simulation" && opts.simulation) {
    params.set("source", "simulation");
    params.set("simulation", opts.simulation);
  }
  return workspaceURL(`/api/workspace/writing/pdf-page?${params}`);
}

function isEditableElement(node: Element | null): boolean {
  if (!node) return false;
  const tag = node.tagName;
  if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT") return true;
  return (node as HTMLElement).isContentEditable === true;
}
// i18n-technical-end

export function renderPdfViewer(
  host: HTMLElement,
  opts: PdfViewerOptions,
  workspaceURL: (path: string) => string,
): PdfViewerHandle {
  const pages = Array.isArray(opts.pages) ? opts.pages : [];
  const total = opts.totalPages || pages.length;
  const st: PdfViewerState = opts.state || {
    mode: "fit-width",
    scale: 1,
    scrollTop: 0,
    scrollLeft: 0,
    hasScroll: false,
  };
  if (!st.mode) st.mode = "fit-width";
  if (!Number.isFinite(st.scale) || st.scale < 0.5) st.scale = 1;

  const shell = el("div", undefined, "file-viewer-pdf-shell");
  const pagesWrap = el("div", undefined, "file-viewer-pdf-pages");
  pagesWrap.tabIndex = 0;
  SimjectureI18n.attribute(pagesWrap, "aria-label", () =>
    SimjectureI18n.t("workspace.files.viewerLabel"),
  );

  if (!pages.length) {
    pagesWrap.append(
      el(
        "p",
        opts.emptyMessage || SimjectureI18n.message("workspace.writing.emptyPdf"),
        "writing-empty-note",
      ),
    );
    shell.append(pagesWrap);
    if (opts.footerEl) shell.append(opts.footerEl);
    host.append(shell);
    return { shell, pagesWrap, destroy: () => {} };
  }

  const hoverBar = el("div", undefined, "pdf-hover-controls");
  const readout = el("span", `${Math.round(st.scale * 100)}%`, "pdf-zoom-readout");
  const cards: HTMLElement[] = [];
  const imgs: HTMLImageElement[] = [];

  for (const pg of pages) {
    const card = el("figure", undefined, "file-viewer-pdf-page");
    const img = el("img");
    const baseSrc = isSafeAppUrl(pg.url) ? workspaceURL(pg.url) : "";
    if (baseSrc) {
      img.src = baseSrc;
      img.dataset.baseUrl = baseSrc;
    }
    img.dataset.page = String(pg.page);
    img.dataset.baseW = String(pg.width || 1275);
    img.dataset.baseH = String(pg.height || 1650);
    img.dataset.loadedDpi = "150";
    img.dataset.wantedDpi = "150";
    img.style.aspectRatio = `${pg.width || 1275} / ${pg.height || 1650}`;
    SimjectureI18n.attribute(img, "alt", () =>
      SimjectureI18n.t("workspace.files.pdfPageOf", { page: pg.page, total }),
    );
    const cap = el(
      "figcaption",
      SimjectureI18n.message("workspace.files.pdfPageOf", { page: pg.page, total }),
      "file-viewer-pdf-caption",
    );
    card.append(img, cap);
    pagesWrap.append(card);
    cards.push(card);
    imgs.push(img);
  }

  const fixedDpi = isFixedDpiPdf(opts, imgs[0]?.dataset.baseUrl || null);
  const visibleImgs = new Set<HTMLImageElement>();
  const activePreloads = new Set<HTMLImageElement>();
  let dpiTimer: ReturnType<typeof setTimeout> | null = null;
  let currentWantedDpi = 150;
  let destroyed = false;

  const upgradeImage = (img: HTMLImageElement, dpi: number): void => {
    if (destroyed || fixedDpi || !img.isConnected) return;
    img.dataset.wantedDpi = String(dpi);
    const loaded = Number(img.dataset.loadedDpi || 150);
    if (dpi <= loaded) return;
    const hiUrl = buildPdfPageUrl(
      workspaceURL,
      opts,
      img.dataset.page || "1",
      dpi,
      img.dataset.baseUrl || null,
    );
    if (!hiUrl || hiUrl === img.src) return;
    const pre = new Image();
    activePreloads.add(pre);
    pre.onload = () => {
      activePreloads.delete(pre);
      if (destroyed || !img.isConnected) return;
      if (Number(img.dataset.wantedDpi) >= dpi && Number(img.dataset.loadedDpi) < dpi) {
        img.src = hiUrl;
        img.dataset.loadedDpi = String(dpi);
      }
    };
    pre.onerror = () => {
      activePreloads.delete(pre);
    };
    pre.src = hiUrl;
  };

  let io: IntersectionObserver | null = null;
  if (!fixedDpi && typeof IntersectionObserver !== "undefined") {
    // i18n-technical-start: IntersectionObserver rootMargin CSS length value
    const observerOpts: IntersectionObserverInit = { root: pagesWrap, rootMargin: "400px 0px" };
    // i18n-technical-end
    io = new IntersectionObserver((entries) => {
      if (destroyed) return;
      for (const entry of entries) {
        const img = entry.target as HTMLImageElement;
        if (entry.isIntersecting) {
          visibleImgs.add(img);
          if (currentWantedDpi > Number(img.dataset.loadedDpi || 150)) {
            upgradeImage(img, currentWantedDpi);
          }
        } else {
          visibleImgs.delete(img);
        }
      }
    }, observerOpts);
    for (const img of imgs) io.observe(img);
  }

  const scheduleDpi = (scale: number, cardW: number): void => {
    if (destroyed || fixedDpi) return;
    if (!imgs[0]?.dataset.baseUrl && (!opts.pdfPath || !opts.projectId)) return;
    const baseW = Number(imgs[0]?.dataset.baseW || 1275);
    const neededPx = cardW * (window.devicePixelRatio || 1);
    const dpi =
      scale > 2.25 || neededPx > baseW * 1.5
        ? 300
        : scale > 1.25 || neededPx > baseW * 1.05
          ? 225
          : 150;
    currentWantedDpi = dpi;
    if (dpiTimer !== null) clearTimeout(dpiTimer);
    dpiTimer = setTimeout(() => {
      dpiTimer = null;
      if (destroyed || !shell.isConnected) return;
      const targets = io && visibleImgs.size > 0 ? [...visibleImgs] : imgs;
      for (const img of targets) upgradeImage(img, dpi);
    }, 110);
  };

  const fitWidthPx = (): number =>
    Math.max(180, (pagesWrap.clientWidth || host.getBoundingClientRect().width || 400) - 24);
  const fitPageScale = (): number => {
    const fw = fitWidthPx();
    const aspect =
      Number(imgs[0]?.dataset.baseW || 1275) / Math.max(1, Number(imgs[0]?.dataset.baseH || 1650));
    const availH = Math.max(
      160,
      (pagesWrap.clientHeight || host.getBoundingClientRect().height || 500) - 48,
    );
    return Math.min(4.0, Math.max(0.5, (availH * aspect) / fw));
  };

  let fitWidthBtn: HTMLButtonElement | null = null;
  let fitPageBtn: HTMLButtonElement | null = null;

  const syncButtons = (): void => {
    readout.textContent = `${Math.round(st.scale * 100)}%`;
    fitWidthBtn?.setAttribute("aria-pressed", String(st.mode === "fit-width"));
    fitPageBtn?.setAttribute("aria-pressed", String(st.mode === "fit-page"));
  };

  const applyLayout = ({
    anchorX = null as number | null,
    anchorY = null as number | null,
    preserveAnchor = false,
  } = {}): void => {
    if (destroyed) return;
    const fw = fitWidthPx();
    if (st.mode === "fit-width") st.scale = 1;
    else if (st.mode === "fit-page") st.scale = fitPageScale();
    else st.scale = Math.min(4.0, Math.max(0.5, st.scale));

    const oldSW = Math.max(1, pagesWrap.scrollWidth);
    const oldSH = Math.max(1, pagesWrap.scrollHeight);
    const ax = anchorX !== null ? anchorX : pagesWrap.clientWidth / 2;
    const ay = anchorY !== null ? anchorY : pagesWrap.clientHeight / 2;
    const relX = (pagesWrap.scrollLeft + ax) / oldSW;
    const relY = (pagesWrap.scrollTop + ay) / oldSH;

    const cardW = Math.round(fw * st.scale);
    for (const card of cards) card.style.width = `${cardW}px`;
    if (preserveAnchor) {
      pagesWrap.scrollLeft = Math.max(0, relX * pagesWrap.scrollWidth - ax);
      pagesWrap.scrollTop = Math.max(0, relY * pagesWrap.scrollHeight - ay);
      st.scrollLeft = pagesWrap.scrollLeft;
      st.scrollTop = pagesWrap.scrollTop;
    }
    syncButtons();
    scheduleDpi(st.scale, cardW);
  };

  const stepZoom = (dir: number, anchor: { anchorX?: number; anchorY?: number } = {}): void => {
    st.mode = "custom";
    const cur = st.scale;
    const next =
      dir > 0
        ? (PDF_ZOOM_STOPS.find((s) => s > cur + 0.01) ?? 4.0)
        : ([...PDF_ZOOM_STOPS].reverse().find((s) => s < cur - 0.01) ?? 0.5);
    st.scale = next;
    st.hasScroll = true;
    applyLayout({ ...anchor, preserveAnchor: true });
  };

  const mkBtn = (
    content: unknown,
    key: string,
    action: string,
    onclick: () => void,
  ): HTMLButtonElement => {
    const b = el("button", content instanceof Node ? undefined : content);
    if (content instanceof Node) b.append(content);
    b.type = "button";
    b.dataset.pdfAction = action;
    SimjectureI18n.attribute(b, "title", () => SimjectureI18n.t(key));
    SimjectureI18n.attribute(b, "aria-label", () => SimjectureI18n.t(key));
    b.onclick = onclick;
    return b;
  };

  fitWidthBtn = mkBtn(
    SimjectureI18n.message("workspace.files.pdfFit"),
    "workspace.files.pdfFit",
    "fit-width",
    () => {
      st.mode = "fit-width";
      st.scale = 1;
      applyLayout({ preserveAnchor: true });
    },
  );
  fitPageBtn = mkBtn(
    SimjectureI18n.message("workspace.files.pdfFitPage"),
    "workspace.files.pdfFitPage",
    "fit-page",
    () => {
      st.mode = "fit-page";
      applyLayout({ preserveAnchor: true });
    },
  );

  hoverBar.append(
    mkBtn(icon("minus", { size: 12 }), "workspace.files.pdfZoomOut", "zoom-out", () => stepZoom(-1)),
    readout,
    mkBtn(icon("plus", { size: 12 }), "workspace.files.pdfZoomIn", "zoom-in", () => stepZoom(1)),
    fitWidthBtn,
    fitPageBtn,
  );

  const onScroll = (): void => {
    st.scrollTop = pagesWrap.scrollTop;
    st.scrollLeft = pagesWrap.scrollLeft;
    st.hasScroll = true;
  };
  pagesWrap.addEventListener("scroll", onScroll, { passive: true });

  const onWheel = (e: WheelEvent): void => {
    if (!e.ctrlKey && !e.metaKey) return;
    e.preventDefault();
    const rect = pagesWrap.getBoundingClientRect();
    st.mode = "custom";
    st.scale = Math.min(4.0, Math.max(0.5, st.scale * (e.deltaY < 0 ? 1.15 : 1 / 1.15)));
    st.hasScroll = true;
    applyLayout({
      anchorX: e.clientX - rect.left,
      anchorY: e.clientY - rect.top,
      preserveAnchor: true,
    });
  };
  pagesWrap.addEventListener("wheel", onWheel, { passive: false });

  let ro: ResizeObserver | null = null;
  let rafId = 0;

  const onKeyDown = (e: KeyboardEvent): void => {
    if (destroyed || !shell.isConnected) {
      destroy();
      return;
    }
    if (e.isComposing || e.keyCode === 229) return;
    if (!e.ctrlKey && !e.metaKey) return;
    const activeEl = document.activeElement;
    const insideShell = Boolean(activeEl && shell.contains(activeEl));
    const hoveredWithoutEditor = !insideShell && shell.matches(":hover") && !isEditableElement(activeEl);
    if (!insideShell && !hoveredWithoutEditor) return;
    if (e.key === "=" || e.key === "+") {
      e.preventDefault();
      stepZoom(1);
    } else if (e.key === "-" || e.key === "_") {
      e.preventDefault();
      stepZoom(-1);
    } else if (e.key === "0") {
      e.preventDefault();
      st.mode = "fit-width";
      st.scale = 1;
      applyLayout({ preserveAnchor: true });
    }
  };

  const record: MountedPdfRecord = { shell, destroy: () => {} };
  const destroy = (): void => {
    if (destroyed) return;
    destroyed = true;
    mountedPdfRecords.delete(record);
    if (dpiTimer !== null) {
      clearTimeout(dpiTimer);
      dpiTimer = null;
    }
    if (rafId) {
      cancelAnimationFrame(rafId);
      rafId = 0;
    }
    for (const pre of activePreloads) {
      pre.onload = null;
      pre.onerror = null;
    }
    activePreloads.clear();
    visibleImgs.clear();
    io?.disconnect();
    io = null;
    ro?.disconnect();
    ro = null;
    window.removeEventListener("keydown", onKeyDown);
    pagesWrap.removeEventListener("scroll", onScroll);
    pagesWrap.removeEventListener("wheel", onWheel);
  };
  record.destroy = destroy;
  mountedPdfRecords.add(record);
  window.addEventListener("keydown", onKeyDown);

  shell.append(hoverBar, pagesWrap);
  if (opts.footerEl) shell.append(opts.footerEl);
  host.append(shell);

  const savedTop = st.scrollTop || 0;
  const savedLeft = st.scrollLeft || 0;
  const shouldRestore = Boolean(st.hasScroll);
  applyLayout({ preserveAnchor: false });
  if (shouldRestore) {
    pagesWrap.scrollTop = savedTop;
    pagesWrap.scrollLeft = savedLeft;
    rafId = requestAnimationFrame(() => {
      rafId = 0;
      if (destroyed || !shell.isConnected) return;
      applyLayout({ preserveAnchor: false });
      pagesWrap.scrollTop = savedTop;
      pagesWrap.scrollLeft = savedLeft;
      st.scrollTop = pagesWrap.scrollTop;
      st.scrollLeft = pagesWrap.scrollLeft;
    });
  } else {
    rafId = requestAnimationFrame(() => {
      rafId = 0;
      if (!destroyed && shell.isConnected) applyLayout({ preserveAnchor: false });
    });
  }

  if (typeof ResizeObserver !== "undefined") {
    let lastW = pagesWrap.clientWidth;
    let lastH = pagesWrap.clientHeight;
    ro = new ResizeObserver(() => {
      if (destroyed || !shell.isConnected) {
        destroy();
        return;
      }
      const nextW = pagesWrap.clientWidth;
      const nextH = pagesWrap.clientHeight;
      if (Math.abs(nextW - lastW) < 2 && Math.abs(nextH - lastH) < 2) return;
      lastW = nextW;
      lastH = nextH;
      applyLayout({ preserveAnchor: true });
    });
    ro.observe(pagesWrap);
  }
  return { shell, pagesWrap, destroy };
}
