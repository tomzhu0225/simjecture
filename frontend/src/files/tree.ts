import type { IconName } from "../shared/icons.ts";
import type { ProjectFileItem } from "./types.ts";

export type FileKindCategory = "docs" | "figures" | "code" | "data" | "other";
export type FileKindFilter = "all" | "docs" | "figures" | "code" | "data";
export type FileViewMode = "auto" | "tree" | "flat";

export interface FileTreeDirNode {
  /** Display segment name (may be compacted like "src/iter_pts"). */
  name: string;
  /** Canonical slash-joined path from root (e.g. "src/iter_pts"). */
  path: string;
  dirs: FileTreeDirNode[];
  files: ProjectFileItem[];
  totalFiles: number;
  editedCount: number;
}

const DOC_EXTS = new Set([
  "tex",
  "pdf",
  "md",
  "markdown",
  "bib",
  "txt",
  "rst",
  "org",
  "docx",
  "doc",
  "rtf",
  "html",
  "htm",
]);

const FIGURE_EXTS = new Set([
  "png",
  "jpg",
  "jpeg",
  "svg",
  "webp",
  "gif",
  "bmp",
  "tif",
  "tiff",
  "eps",
]);

const CODE_EXTS = new Set([
  "py",
  "lean",
  "ts",
  "tsx",
  "js",
  "jsx",
  "mjs",
  "cjs",
  "c",
  "cc",
  "cpp",
  "cxx",
  "h",
  "hh",
  "hpp",
  "f",
  "f90",
  "f95",
  "cu",
  "cuh",
  "rs",
  "go",
  "jl",
  "m",
  "r",
  "sh",
  "bash",
  "zsh",
  "sql",
  "css",
  "scss",
  "toml",
  "yaml",
  "yml",
  "ini",
  "cfg",
  "cmake",
  "mk",
]);

const DATA_EXTS = new Set([
  "json",
  "jsonl",
  "ndjson",
  "csv",
  "tsv",
  "npz",
  "npy",
  "h5",
  "hdf5",
  "nc",
  "parquet",
  "feather",
  "dat",
  "xlsx",
  "xls",
  "vtk",
  "vtu",
  "vtp",
  "ply",
  "stl",
  "obj",
  "msh",
  "xdmf",
  "xml",
  "log",
]);

const PRIORITY_OPEN_DIRS = new Set([
  "report",
  "reports",
  "paper",
  "papers",
  "manuscript",
  "docs",
  "doc",
  "figures",
  "figure",
  "figs",
  "fig",
  "plots",
  "charts",
  "lean",
  "proofs",
  "formal",
]);

export const AUTO_TREE_MIN_FILES = 6;
export const KIND_BAR_MIN_FILES = 12;

export function fileExtension(path: string): string {
  const base = path.split("/").pop() || path;
  const dot = base.lastIndexOf(".");
  if (dot <= 0 || dot === base.length - 1) return "";
  return base.slice(dot + 1).toLowerCase();
}

export function classifyFileKind(path: string): FileKindCategory {
  const ext = fileExtension(path);
  if (DOC_EXTS.has(ext)) return "docs";
  if (FIGURE_EXTS.has(ext)) return "figures";
  if (CODE_EXTS.has(ext)) return "code";
  if (DATA_EXTS.has(ext)) return "data";
  const base = (path.split("/").pop() || "").toLowerCase();
  if (base === "makefile" || base === "dockerfile" || base === "cmakelists.txt") return "code";
  if (base === "readme" || base === "license") return "docs";
  return "other";
}

export function fileKindIcon(path: string): IconName {
  const kind = classifyFileKind(path);
  if (kind === "docs") return "file-text";
  if (kind === "figures") return "image";
  if (kind === "code") return "code";
  if (kind === "data") return "database";
  return "file";
}

export function splitPathParts(path: string): { dir: string; base: string } {
  const idx = path.lastIndexOf("/");
  if (idx === -1) return { dir: "", base: path };
  return { dir: path.slice(0, idx + 1), base: path.slice(idx + 1) };
}

export function hasNestedDirectories(files: readonly ProjectFileItem[]): boolean {
  for (const f of files) {
    const slash = f.name.indexOf("/");
    if (slash > 0 && slash < f.name.length - 1) return true;
  }
  return false;
}

export function shouldUseDirectoryTree(
  items: readonly ProjectFileItem[],
  opts: {
    viewMode: FileViewMode;
    searchQuery: string;
    filterMode: "all" | "edited";
    kindFilter: FileKindFilter;
  },
): boolean {
  if (opts.searchQuery || opts.filterMode === "edited" || opts.kindFilter !== "all") {
    return false;
  }
  if (opts.viewMode === "flat") return false;
  if (!hasNestedDirectories(items)) return false;
  if (opts.viewMode === "tree") return true;
  return items.length >= AUTO_TREE_MIN_FILES;
}

const naturalCompare = (a: string, b: string): number =>
  a.localeCompare(b, undefined, { numeric: true, sensitivity: "base" });

interface MutableDirNode {
  name: string;
  path: string;
  dirMap: Map<string, MutableDirNode>;
  files: ProjectFileItem[];
}

function isFileEdited(file: ProjectFileItem): boolean {
  return Boolean(file.change && file.change !== "unchanged");
}

function finalizeNode(node: MutableDirNode, isRoot: boolean): FileTreeDirNode {
  let dirs = [...node.dirMap.values()].map((child) => finalizeNode(child, false));
  let files = [...node.files].sort((a, b) => naturalCompare(a.name, b.name));
  let name = node.name;
  let path = node.path;

  // Compact single-child directory chains (VS Code compactFolders style) for narrow sidebars.
  if (!isRoot && files.length === 0 && dirs.length === 1) {
    const only = dirs[0];
    name = `${name}/${only.name}`;
    path = only.path;
    dirs = only.dirs;
    files = only.files;
  }

  dirs.sort((a, b) => naturalCompare(a.name, b.name));
  let totalFiles = files.length;
  let editedCount = files.filter(isFileEdited).length;
  for (const d of dirs) {
    totalFiles += d.totalFiles;
    editedCount += d.editedCount;
  }
  return {
    name,
    path,
    dirs,
    files,
    totalFiles,
    editedCount,
  };
}

export function buildDirectoryTree(files: readonly ProjectFileItem[]): FileTreeDirNode {
  const root: MutableDirNode = { name: "", path: "", dirMap: new Map(), files: [] };
  for (const file of files) {
    const parts = file.name.split("/").filter(Boolean);
    if (parts.length <= 1) {
      root.files.push(file);
      continue;
    }
    let cursor = root;
    for (let i = 0; i < parts.length - 1; i += 1) {
      const seg = parts[i];
      let next = cursor.dirMap.get(seg);
      if (!next) {
        next = {
          name: seg,
          path: cursor.path ? `${cursor.path}/${seg}` : seg,
          dirMap: new Map(),
          files: [],
        };
        cursor.dirMap.set(seg, next);
      }
      cursor = next;
    }
    cursor.files.push(file);
  }
  return finalizeNode(root, true);
}

export function dirContainsPath(dirPath: string, filePath: string | null | undefined): boolean {
  if (!dirPath || !filePath) return false;
  return filePath.startsWith(`${dirPath}/`);
}

export function defaultFolderOpen(
  dir: FileTreeDirNode,
  opts: {
    rootTotalFiles: number;
    depth: number;
    activeFilePath: string | null;
  },
): boolean {
  if (dirContainsPath(dir.path, opts.activeFilePath)) return true;
  if (dir.editedCount > 0) return true;
  if (opts.rootTotalFiles <= 16) {
    return opts.depth === 0 || dir.totalFiles <= 4;
  }
  if (opts.depth === 0) {
    const topSeg = (dir.path.split("/")[0] || "").toLowerCase();
    if (PRIORITY_OPEN_DIRS.has(topSeg) && dir.totalFiles <= 12) return true;
  }
  return false;
}

export function countFileKinds(
  files: readonly ProjectFileItem[],
): Record<FileKindCategory, number> {
  const counts: Record<FileKindCategory, number> = {
    docs: 0,
    figures: 0,
    code: 0,
    data: 0,
    other: 0,
  };
  for (const f of files) {
    counts[classifyFileKind(f.name)] += 1;
  }
  return counts;
}
