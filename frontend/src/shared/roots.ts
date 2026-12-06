// i18n-technical-start: workspace file root and extension allowlist constants
export const GIT_HEAD = "git:HEAD";
export const STUDY_ROOT_PREFIX = "study:";
export const STUDY_DEFAULT_LABEL = "Study files";
export const STUDY_NAMED_PREFIX = "Study \u00b7 ";

export const IMAGE_SUFFIXES = new Set([".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg"]);
export const MARKDOWN_SUFFIXES = new Set([".md", ".markdown"]);
export const TABLE_SUFFIXES = new Set([".csv", ".tsv"]);
export const WRITING_EDITABLE_SUFFIXES = new Set([
  ".tex",
  ".bib",
  ".sty",
  ".cls",
  ".bst",
  ".md",
  ".markdown",
]);

export const SAFE_FILE_EXTENSIONS = new Set([
  ...IMAGE_SUFFIXES,
  ...MARKDOWN_SUFFIXES,
  ...TABLE_SUFFIXES,
  ...WRITING_EDITABLE_SUFFIXES,
  ".pdf",
  ".py",
  ".pyi",
  ".lean",
  ".json",
  ".jsonl",
  ".yaml",
  ".yml",
  ".toml",
  ".ini",
  ".cfg",
  ".sh",
  ".bash",
  ".zsh",
  ".c",
  ".h",
  ".cc",
  ".cpp",
  ".cxx",
  ".hpp",
  ".f",
  ".f90",
  ".f95",
  ".rs",
  ".go",
  ".js",
  ".mjs",
  ".ts",
  ".tsx",
  ".css",
  ".html",
  ".xml",
  ".sql",
  ".txt",
  ".log",
  ".out",
  ".err",
  ".dat",
  ".pid",
]);

export function isStudyRootId(rootId: string | null | undefined): boolean {
  return String(rootId || "").startsWith(STUDY_ROOT_PREFIX);
}

export function extractStudyShortId(
  rootId: string | null | undefined,
  rawLabel?: string | null,
): string {
  const label = String(rawLabel || "").trim();
  if (label.startsWith(STUDY_NAMED_PREFIX)) {
    const stripped = label.slice(STUDY_NAMED_PREFIX.length).trim();
    if (stripped) return stripped;
  }
  if (label && label !== STUDY_DEFAULT_LABEL && label !== rootId) {
    return label;
  }
  const id = String(rootId || "");
  return id.startsWith(STUDY_ROOT_PREFIX) ? id.slice(STUDY_ROOT_PREFIX.length) : id;
}

export function isSafeRelativePath(path: string | null | undefined): boolean {
  if (!path || typeof path !== "string") return false;
  if (path.startsWith("/") || path.startsWith("#") || path.includes("\\") || path.includes("\0")) {
    return false;
  }
  if (/^[a-z][a-z0-9+.-]*:/i.test(path)) return false;
  const segments = path.split("/");
  return !segments.some((seg) => seg === "..");
}

export function fileExtension(path: string): string {
  const clean = path.split("?")[0].split("#")[0];
  const base = clean.split("/").pop() || "";
  const dot = base.lastIndexOf(".");
  return dot > 0 ? base.slice(dot).toLowerCase() : "";
}

export function isAllowedViewerFile(path: string): boolean {
  if (!isSafeRelativePath(path)) return false;
  const ext = fileExtension(path);
  return ext.length > 0 && SAFE_FILE_EXTENSIONS.has(ext);
}
// i18n-technical-end
