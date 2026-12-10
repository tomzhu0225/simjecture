// i18n-technical-start: shared inline currentColor SVG icon registry
export const ICON_PATHS = {
  menu: ["M2.5 4.5h11", "M2.5 8h11", "M2.5 11.5h11"],
  plus: ["M8 3v10", "M3 8h10"],
  settings: [
    "M8 5.5a2.5 2.5 0 1 0 0 5 2.5 2.5 0 0 0 0-5z",
    "M8 2v1.5M8 12.5V14M2 8h1.5M12.5 8H14M3.8 3.8l1 1M11.2 11.2l1 1M12.2 3.8l-1 1M4.8 11.2l-1 1",
  ],
  monitor: ["M2.5 3.5h11v7.5h-11z", "M5.5 13.5h5", "M8 11v2.5"],
  home: ["M2.5 7.5L8 3l5.5 4.5", "M4 6.8V13h8V6.8"],
  library: ["M3 3.5h10v9H3z", "M6 3.5v9", "M8.5 6.5h2.5", "M8.5 9h2.5"],
  tools: ["M9.5 3.5a3 3 0 0 0 3 3l-6 6a1.5 1.5 0 1 1-2.1-2.1l6-6a3 3 0 0 0-.9-.9z"],
  benchmarks: ["M3 13V8.5", "M7.5 13V5", "M12 13V3"],
  server: ["M2.5 3.5h11v4h-11z", "M2.5 9h11v4h-11z", "M5 5.5h.01", "M5 11h.01"],
  folder: ["M2.5 4.5h4l1.5 1.5h5.5v6.5h-11z"],
  "folder-open": ["M2.5 4.5h4l1.5 1.5h5.5v2", "M2.5 7.5h11l-1 5h-9z"],
  "folder-tree": ["M3.5 3v9.5h3", "M3.5 7h3", "M8 5.5h5", "M8 11h5"],
  list: ["M3 4.5h10", "M3 8h10", "M3 11.5h10"],
  file: ["M4 2.5h5.5l3 3v8H4z", "M9.5 2.5v3h3"],
  "file-text": ["M4 2.5h5.5l3 3v8H4z", "M9.5 2.5v3h3", "M6 8h4", "M6 10.5h3"],
  image: ["M2.5 3.5h11v9h-11z", "M5.5 6.5h.01", "M3.5 11.5l3-3 2 2 2-2.5 2 3.5"],
  code: ["M5.5 5L2.5 8l3 3", "M10.5 5l3 3-3 3", "M9 3.5l-2 9"],
  database: [
    "M3.5 4.5c0-1 2-1.8 4.5-1.8s4.5.8 4.5 1.8-2 1.8-4.5 1.8-4.5-.8-4.5-1.8z",
    "M3.5 4.5v7c0 1 2 1.8 4.5 1.8s4.5-.8 4.5-1.8v-7",
    "M3.5 8c0 1 2 1.8 4.5 1.8s4.5-.8 4.5-1.8",
  ],
  lock: ["M4.5 7.5h7v5.5h-7z", "M6 7.5V5.5a2 2 0 1 1 4 0v2"],
  close: ["M4 4l8 8", "M12 4l-8 8"],
  "chevron-left": ["M10 3.5L5.5 8 10 12.5"],
  "chevron-right": ["M6 3.5L10.5 8 6 12.5"],
  "chevron-down": ["M3.5 6L8 10.5 12.5 6"],
  "more-horizontal": ["M4 8h.01", "M8 8h.01", "M12 8h.01"],
  "more-vertical": ["M8 4h.01", "M8 8h.01", "M8 12h.01"],
  search: ["M7 11.5a4.5 4.5 0 1 0 0-9 4.5 4.5 0 0 0 0 9z", "M10.5 10.5L13.5 13.5"],
  refresh: ["M13 8a5 5 0 1 1-1.4-3.5", "M13 3v2.5h-2.5"],
  expand: ["M9.5 2.5h4v4", "M13.5 2.5L9 7", "M6.5 13.5h-4v-4", "M2.5 13.5L7 9"],
  collapse: ["M13.5 6.5h-4v-4", "M9.5 6.5L14 2", "M2.5 9.5h4v4", "M6.5 9.5L2 14"],
  "arrow-up": ["M8 12.5V3.5", "M4.5 7L8 3.5 11.5 7"],
  "arrow-down": ["M8 3.5v9", "M4.5 9L8 12.5 11.5 9"],
  "arrow-right": ["M3.5 8h9", "M9 4.5L12.5 8 9 11.5"],
  external: ["M9.5 3h3.5v3.5", "M13 3L7.5 8.5", "M12 9v4H3V4h4"],
  check: ["M3.5 8.5l3 3 6-6.5"],
  minus: ["M3.5 8h9"],
  play: ["M5 3.5l7.5 4.5L5 12.5z"],
  pause: ["M5.5 3.5v9", "M10.5 3.5v9"],
  copy: ["M5.5 5.5h7v8h-7z", "M3.5 10.5V3.5h7"],
  link: [
    "M6.5 9.5l3-3",
    "M8.5 4.5l1-1a2.1 2.1 0 0 1 3 3l-1 1",
    "M7.5 11.5l-1 1a2.1 2.1 0 0 1-3-3l1-1",
  ],
  branch: ["M5 3.5v9", "M11 4.5a1.5 1.5 0 1 0 0 3 1.5 1.5 0 0 0 0-3z", "M5 10.5c0-2 6-1.5 6-3"],
  sun: [
    "M8 5.2a2.8 2.8 0 1 0 0 5.6 2.8 2.8 0 0 0 0-5.6z",
    "M8 2v1.2M8 12.8V14M2 8h1.2M12.8 8H14M3.8 3.8l.9.9M11.3 11.3l.9.9M12.2 3.8l-.9.9M4.7 11.3l-.9.9",
  ],
  moon: ["M12.5 10.2A5 5 0 0 1 5.8 3.5a5 5 0 1 0 6.7 6.7z"],
  swarm: ["M8 3l4.5 8.5h-9z", "M8 7.5v4"],
  terminal: ["M3.5 5l3 3-3 3", "M8 11h4.5"],
  wave: ["M2 8c1.5-3 3-3 4.5 0s3 3 4.5 0 2.5-3 3 0"],
  edit: ["M10.5 3l2.5 2.5-7 7H3.5V10z"],
  clock: ["M8 13.5a5.5 5.5 0 1 0 0-11 5.5 5.5 0 0 0 0 11z", "M8 5v3.5l2.5 1.5"],
  "project-box": ["M3 4.5h10v7H3z", "M5.5 4.5v7"],
  "role-director": ["M8 2.5l5 3v5l-5 3-5-3v-5z", "M8 6.5v3"],
  "role-agent": ["M8 3.5a2.5 2.5 0 1 0 0 5 2.5 2.5 0 0 0 0-5z", "M3.5 13a4.5 4.5 0 0 1 9 0"],
  "role-swarm": ["M8 2.5l4.5 7.5h-9z", "M6 12.5h4"],
  "role-brief": ["M4 2.5h8v11H4z", "M6 5.5h4", "M6 8h4", "M6 10.5h2.5"],
} as const;

export type IconName = keyof typeof ICON_PATHS;
export type IconSize = 12 | 14 | 16 | 18 | 20;

export const ICON_NAMES = Object.keys(ICON_PATHS) as IconName[];

const SVG_NS = "http://www.w3.org/2000/svg";
const templateCache = new Map<IconName, SVGSVGElement>();
// i18n-technical-end

// i18n-technical-start: SVG icon element template cache and factory
export function hasIcon(name: string): name is IconName {
  return Object.hasOwn(ICON_PATHS, name);
}

export function iconMarkup(
  name: IconName,
  options: { size?: IconSize; className?: string } = {},
): string {
  const size = options.size ?? 16;
  const cls = options.className ? `ui-icon ${options.className}` : "ui-icon";
  const paths = ICON_PATHS[name].map((d) => `<path d="${d}"/>`).join("");
  return `<svg width="${size}" height="${size}" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" class="${cls}">${paths}</svg>`;
}

function getTemplate(name: IconName): SVGSVGElement {
  let cached = templateCache.get(name);
  if (!cached) {
    cached = document.createElementNS(SVG_NS, "svg");
    cached.setAttribute("viewBox", "0 0 16 16");
    cached.setAttribute("fill", "none");
    cached.setAttribute("stroke", "currentColor");
    cached.setAttribute("stroke-width", "1.5");
    cached.setAttribute("stroke-linecap", "round");
    cached.setAttribute("stroke-linejoin", "round");
    cached.setAttribute("aria-hidden", "true");
    cached.setAttribute("class", "ui-icon");
    for (const d of ICON_PATHS[name]) {
      const path = document.createElementNS(SVG_NS, "path");
      path.setAttribute("d", d);
      cached.appendChild(path);
    }
    templateCache.set(name, cached);
  }
  return cached;
}

export function icon(
  name: IconName,
  options: { size?: IconSize; className?: string } = {},
): SVGSVGElement {
  const svg = getTemplate(name).cloneNode(true) as SVGSVGElement;
  const size = String(options.size ?? 16);
  svg.setAttribute("width", size);
  svg.setAttribute("height", size);
  if (options.className) {
    svg.setAttribute("class", `ui-icon ${options.className}`);
  }
  return svg;
}
// i18n-technical-end
