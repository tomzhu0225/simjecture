"""Safe inline file viewer, diff tracking, and turn baselines for workspace files.

All file reads enforce strict directory containment, reject symlinks at every path
segment, bound inline payloads, and never execute or unsafely render file contents.
"""

from __future__ import annotations

import csv
import difflib
import hashlib
import io
import json
import mimetypes
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

from ..linked_folders import STUDY_ROOT_PREFIX
from ..research_service import put

STUDY_TOP_LEVEL_REPORTS = frozenset(
    {
        "RESULTS_INDEX.md",
        "STUDY_LEDGER.md",
        "claim_summary.md",
        "report.md",
        "research_report.json",
    }
)
STUDY_VISIBLE_DIR_PREFIXES = (
    "research/",
    "workspace/",
    "swarm_results/",
    "figures/",
    "plots/",
    "paper/",
    "artifacts/",
    "deliverables/",
)
_STUDY_VISIBLE_TOP_DIRS = frozenset(p.rstrip("/") for p in STUDY_VISIBLE_DIR_PREFIXES)
_STUDY_PRIMARY_RANK = {
    "research/RESULTS.md": 0,
    "RESULTS_INDEX.md": 1,
    "STUDY_LEDGER.md": 2,
    "claim_summary.md": 3,
    "report.md": 4,
    "research_report.json": 5,
}

MAX_INLINE_BYTES = 512 * 1024
MAX_BASELINE_BYTES = 512 * 1024
MAX_DIFF_LINES = 1500
MAX_CSV_ROWS = 200
MAX_CSV_COLS = 50
IMAGE_SUFFIXES = frozenset({".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg"})
MARKDOWN_SUFFIXES = frozenset({".md", ".markdown"})
TABLE_SUFFIXES = frozenset({".csv", ".tsv"})
WRITING_EDITABLE_SUFFIXES = frozenset({".tex", ".bib", ".sty", ".cls", ".bst", ".md", ".markdown"})
LANGUAGE_BY_SUFFIX = {
    ".py": "python",
    ".pyi": "python",
    ".lean": "lean",
    ".tex": "latex",
    ".bib": "bibtex",
    ".md": "markdown",
    ".markdown": "markdown",
    ".json": "json",
    ".jsonl": "json",
    ".yaml": "yaml",
    ".yml": "yaml",
    ".toml": "ini",
    ".ini": "ini",
    ".cfg": "ini",
    ".sh": "bash",
    ".bash": "bash",
    ".zsh": "bash",
    ".c": "c",
    ".h": "c",
    ".cc": "cpp",
    ".cpp": "cpp",
    ".cxx": "cpp",
    ".hpp": "cpp",
    ".f": "fortran",
    ".f90": "fortran",
    ".f95": "fortran",
    ".rs": "rust",
    ".go": "go",
    ".js": "javascript",
    ".mjs": "javascript",
    ".ts": "typescript",
    ".css": "css",
    ".html": "xml",
    ".htm": "xml",
    ".xml": "xml",
    ".sql": "sql",
    ".par": "ini",
    ".in": "plaintext",
    ".out": "plaintext",
    ".log": "plaintext",
    ".txt": "plaintext",
    ".csv": "plaintext",
    ".tsv": "plaintext",
}

_DIFF_STAT_CACHE: dict[tuple[str, int, int, str], tuple[int, int]] = {}


def _load_json(path: Path, default: Any = None) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError, OSError):
        return {} if default is None else default


def _file_sha256(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _is_binary_bytes(sample: bytes) -> bool:
    if not sample:
        return False
    if b"\x00" in sample[:8192]:
        return True
    try:
        sample.decode("utf-8")
        return False
    except UnicodeDecodeError:
        return True


def file_category(suffix: str) -> str:
    low = suffix.lower()
    if low in IMAGE_SUFFIXES:
        return "image"
    if low in MARKDOWN_SUFFIXES:
        return "markdown"
    if low in TABLE_SUFFIXES:
        return "data"
    if low == ".pdf":
        return "pdf"
    if low in LANGUAGE_BY_SUFFIX:
        return "code"
    return "binary"


def file_language(name: str) -> str:
    low = Path(name).suffix.lower()
    if low in LANGUAGE_BY_SUFFIX:
        return LANGUAGE_BY_SUFFIX[low]
    if Path(name).name.lower() in {"makefile", "dockerfile", "cmakelists.txt"}:
        return "makefile"
    return "plaintext"


def _normalize_study_rel_path(requested: str) -> str:
    """Strip whitespace and leading ``./`` prefixes without mutating dotfile names."""
    if not isinstance(requested, str):
        return ""
    cleaned = requested.strip()
    while cleaned.startswith("./"):
        cleaned = cleaned[2:]
    return cleaned


def is_visible_study_file(rel_posix: str) -> bool:
    """Return True iff ``rel_posix`` is a user-facing study file allowed in the Files tab."""
    if (
        not isinstance(rel_posix, str)
        or not rel_posix
        or "\x00" in rel_posix
        or "\\" in rel_posix
        or rel_posix.startswith("/")
        or rel_posix.endswith("/")
    ):
        return False
    parts = rel_posix.split("/")
    for part in parts:
        if not part or part in {".", ".."} or part.startswith(".") or part == "__pycache__":
            return False
    if parts[-1].lower().endswith(".pid"):
        return False
    if len(parts) == 1:
        return parts[0] in STUDY_TOP_LEVEL_REPORTS
    if parts[0] in _STUDY_VISIBLE_TOP_DIRS:
        return True
    return len(parts) >= 4 and parts[0] == "experiments" and parts[2] == "workspace"


def _study_file_sort_key(rel_posix: str) -> tuple[int, str]:
    rank = _STUDY_PRIMARY_RANK.get(rel_posix)
    if rank is not None:
        return (rank, rel_posix.lower())
    if rel_posix.startswith("research/imported/"):
        return (6, rel_posix.lower())
    if rel_posix.startswith("research/project_inputs/"):
        return (8, rel_posix.lower())
    if rel_posix.startswith("research/"):
        return (7, rel_posix.lower())
    if rel_posix.startswith("paper/"):
        return (9, rel_posix.lower())
    if rel_posix.startswith(("figures/", "plots/")):
        return (10, rel_posix.lower())
    if rel_posix.startswith("workspace/"):
        return (11, rel_posix.lower())
    if rel_posix.startswith(("deliverables/", "artifacts/")):
        return (12, rel_posix.lower())
    if rel_posix.startswith("experiments/"):
        return (13, rel_posix.lower())
    if rel_posix.startswith("swarm_results/"):
        return (14, rel_posix.lower())
    return (15, rel_posix.lower())


def _iter_study_files(base_dir: Path, *, limit: int) -> list[tuple[Path, Path]]:
    """Collect user-facing files in a study directory in priority order, rejecting symlinks."""
    from ..linked_folders import iter_workspace_files

    if limit <= 0 or not base_dir.is_dir() or base_dir.is_symlink():
        return []
    resolved_root = base_dir.resolve()
    candidates: list[tuple[Path, Path]] = []
    seen: set[str] = set()

    def _add(cand: Path, rel: Path) -> None:
        if len(candidates) >= limit:
            return
        rel_posix = rel.as_posix()
        if rel_posix in seen or not is_visible_study_file(rel_posix):
            return
        try:
            if cand.is_symlink() or not cand.is_file():
                return
            if not cand.resolve().is_relative_to(resolved_root):
                return
        except OSError:
            return
        seen.add(rel_posix)
        candidates.append((cand, rel))

    for name in (
        "RESULTS_INDEX.md",
        "STUDY_LEDGER.md",
        "claim_summary.md",
        "report.md",
        "research_report.json",
    ):
        _add(resolved_root / name, Path(name))

    def _walk_subdir(sub_dir: Path, rel_prefix: Path) -> None:
        if len(candidates) >= limit:
            return
        try:
            if sub_dir.is_symlink() or not sub_dir.is_dir():
                return
            if not sub_dir.resolve().is_relative_to(resolved_root):
                return
        except OSError:
            return
        for cand, rel in iter_workspace_files(
            sub_dir, limit=limit - len(candidates), ignore_build_artifacts=False
        ):
            _add(cand, rel_prefix / rel)

    for folder in (
        "research",
        "paper",
        "figures",
        "plots",
        "workspace",
        "deliverables",
        "artifacts",
    ):
        _walk_subdir(resolved_root / folder, Path(folder))

    exp_root = resolved_root / "experiments"
    try:
        exp_ok = (
            len(candidates) < limit
            and not exp_root.is_symlink()
            and exp_root.is_dir()
            and exp_root.resolve().is_relative_to(resolved_root)
        )
    except OSError:
        exp_ok = False
    if exp_ok:
        for exp_dir in sorted(exp_root.iterdir()):
            if len(candidates) >= limit:
                break
            if exp_dir.name.startswith(".") or exp_dir.is_symlink() or not exp_dir.is_dir():
                continue
            _walk_subdir(exp_dir / "workspace", Path("experiments") / exp_dir.name / "workspace")

    _walk_subdir(resolved_root / "swarm_results", Path("swarm_results"))
    candidates.sort(key=lambda pair: _study_file_sort_key(pair[1].as_posix()))
    return candidates


def resolve_safe_file(root: Path, requested: str) -> tuple[Path, str]:
    """Validate and resolve a relative path strictly inside ``root`` without symlinks."""
    if not isinstance(requested, str) or not requested.strip() or "\x00" in requested:
        raise ValueError("Specify a valid relative file path")
    cleaned = requested.strip().lstrip("./")
    if not cleaned:
        raise ValueError("Specify a valid relative file path")
    relative = Path(cleaned)
    if relative.is_absolute() or ".." in relative.parts or not relative.parts:
        raise ValueError("File path must remain inside the workspace directory")
    if any(part.startswith(".") for part in relative.parts):
        raise ValueError("Hidden workspace files cannot be viewed inline")
    resolved_root = root.resolve()
    if root.is_symlink():
        raise ValueError("Workspace root cannot be a symlink")
    cursor = root
    for part in relative.parts:
        cursor = cursor / part
        if cursor.is_symlink():
            raise ValueError("Symlinked workspace files cannot be viewed inline")
    resolved = cursor.resolve()
    if not resolved.is_relative_to(resolved_root):
        raise ValueError("File path escapes the workspace directory")
    if not resolved.is_file():
        raise ValueError("File is missing")
    return resolved, relative.as_posix()


def _capture_dir_baseline(
    root_dir: Path,
    snapshots_root: Path,
    *,
    limit: int = 400,
    ignore_build_artifacts: bool = False,
) -> dict[str, dict[str, Any]]:
    from ..linked_folders import iter_workspace_files

    manifest: dict[str, dict[str, Any]] = {}
    if not root_dir.is_dir() or root_dir.is_symlink():
        return manifest
    for path, rel in iter_workspace_files(
        root_dir, limit=limit, ignore_build_artifacts=ignore_build_artifacts
    ):
        try:
            stat = path.stat()
            digest = _file_sha256(path)
            entry: dict[str, Any] = {
                "sha256": digest,
                "bytes": stat.st_size,
                "mtime_ns": stat.st_mtime_ns,
            }
            if stat.st_size <= MAX_BASELINE_BYTES:
                raw = path.read_bytes()
                if not _is_binary_bytes(raw):
                    snap = snapshots_root / digest
                    if not snap.exists():
                        snap.write_bytes(raw)
                    entry["snapshot"] = digest
            manifest[rel.as_posix()] = entry
        except OSError:
            continue
    return manifest


def capture_file_baseline(
    project_dir: Path, turn_dir: Path, linked_roots: list[Any] | None = None
) -> dict[str, Any]:
    """Record content hashes and text snapshots of ``files/`` and attached roots before a turn."""
    files_root = project_dir / "files"
    snapshots_root = project_dir / "file_snapshots"
    snapshots_root.mkdir(parents=True, exist_ok=True)
    manifest = _capture_dir_baseline(
        files_root, snapshots_root, limit=400, ignore_build_artifacts=False
    )
    roots_manifest: dict[str, dict[str, dict[str, Any]]] = {}
    for lr in linked_roots or []:
        if not getattr(lr, "is_linked", False) or not getattr(lr, "exists", False):
            continue
        roots_manifest[lr.root_id] = _capture_dir_baseline(
            lr.base_dir, snapshots_root, limit=400, ignore_build_artifacts=True
        )
    payload: dict[str, Any] = {"captured_at": time.time(), "files": manifest}
    if roots_manifest:
        payload["roots"] = roots_manifest
    put(turn_dir / "file_baseline.json", payload)
    return payload


def _latest_baseline(
    project_dir: Path, root_id: str = "conversation"
) -> tuple[dict[str, dict[str, Any]], float, bool]:
    turns_dir = project_dir / "turns"
    if not turns_dir.is_dir():
        return {}, 0.0, False
    for turn in sorted(turns_dir.iterdir(), reverse=True):
        baseline_file = turn / "file_baseline.json"
        if baseline_file.is_file() and not baseline_file.is_symlink():
            data = _load_json(baseline_file)
            if not isinstance(data, dict):
                continue
            if root_id == "conversation":
                files = data.get("files")
                if isinstance(files, dict):
                    return files, float(data.get("captured_at") or 0.0), True
            else:
                roots = data.get("roots")
                if isinstance(roots, dict) and isinstance(roots.get(root_id), dict):
                    return roots[root_id], float(data.get("captured_at") or 0.0), True
    return {}, 0.0, False


def _snapshot_text(project_dir: Path, digest: str | None) -> str | None:
    if not digest or len(digest) != 64:
        return None
    snap = project_dir / "file_snapshots" / digest
    if not snap.is_file() or snap.is_symlink():
        return None
    try:
        return snap.read_bytes()[:MAX_INLINE_BYTES].decode("utf-8", errors="replace")
    except OSError:
        return None


def _compute_diff_stats(old_text: str, new_text: str) -> tuple[int, int]:
    added = removed = 0
    diff_iter = difflib.unified_diff(
        old_text.splitlines(), new_text.splitlines(), lineterm="", n=0
    )
    for line in diff_iter:
        if line.startswith(("+++", "---", "@@")):
            continue
        if line.startswith("+"):
            added += 1
        elif line.startswith("-"):
            removed += 1
    return added, removed


def _structured_diff(old_text: str, new_text: str, rel_path: str) -> dict[str, Any]:
    old_lines = old_text.splitlines()
    new_lines = new_text.splitlines()
    rows: list[dict[str, Any]] = []
    added = removed = 0
    old_no = new_no = 0
    truncated = False
    for raw in difflib.unified_diff(
        old_lines,
        new_lines,
        fromfile=f"a/{rel_path}",
        tofile=f"b/{rel_path}",
        lineterm="",
        n=3,
    ):
        if raw.startswith(("--- ", "+++ ")):
            continue
        if len(rows) >= MAX_DIFF_LINES:
            truncated = True
            break
        if raw.startswith("@@"):
            parts = raw.split(" ")
            with_old = parts[1].lstrip("-").split(",")[0] if len(parts) > 1 else "1"
            with_new = parts[2].lstrip("+").split(",")[0] if len(parts) > 2 else "1"
            old_no = int(with_old) if with_old.isdigit() else 1
            new_no = int(with_new) if with_new.isdigit() else 1
            rows.append({"type": "hunk", "old_line": None, "new_line": None, "text": raw})
        elif raw.startswith("+"):
            added += 1
            rows.append({"type": "add", "old_line": None, "new_line": new_no, "text": raw[1:]})
            new_no += 1
        elif raw.startswith("-"):
            removed += 1
            rows.append({"type": "del", "old_line": old_no, "new_line": None, "text": raw[1:]})
            old_no += 1
        else:
            rows.append(
                {
                    "type": "ctx",
                    "old_line": old_no,
                    "new_line": new_no,
                    "text": raw[1:] if raw.startswith(" ") else raw,
                }
            )
            old_no += 1
            new_no += 1
    return {
        "has_diff": bool(rows),
        "added_lines": added,
        "removed_lines": removed,
        "truncated": truncated,
        "lines": rows,
    }


def _describe_single_root(
    project_dir: Path,
    base_dir: Path,
    *,
    root_id: str,
    root_label: str,
    mode: str,
    is_git: bool,
    is_linked: bool,
    limit: int,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    from ..linked_folders import iter_workspace_files

    is_study = root_id.startswith(STUDY_ROOT_PREFIX)
    baseline, _, has_baseline = (
        ({}, 0.0, False) if is_study else _latest_baseline(project_dir, root_id)
    )
    entries: list[dict[str, Any]] = []
    edited: list[dict[str, Any]] = []
    if not base_dir.is_dir() or base_dir.is_symlink():
        return entries, edited
    file_pairs = (
        _iter_study_files(base_dir, limit=limit)
        if is_study
        else iter_workspace_files(base_dir, limit=limit, ignore_build_artifacts=is_linked)
    )
    for path, rel in file_pairs:
        name = rel.as_posix()
        if is_study and not is_visible_study_file(name):
            continue
        try:
            stat = path.stat()
        except OSError:
            continue
        change = "unchanged"
        added_lines = 0
        removed_lines = 0
        if has_baseline:
            base = baseline.get(name)
            if base is None:
                change = "created"
                if stat.st_size <= MAX_INLINE_BYTES:
                    cache_key = (str(path), stat.st_mtime_ns, stat.st_size, "created")
                    cached = _DIFF_STAT_CACHE.get(cache_key)
                    if cached is None:
                        try:
                            raw = path.read_bytes()
                            if not _is_binary_bytes(raw):
                                line_count = len(raw.decode("utf-8", errors="replace").splitlines())
                                cached = (line_count, 0)
                            else:
                                cached = (0, 0)
                        except OSError:
                            cached = (0, 0)
                        if len(_DIFF_STAT_CACHE) > 2048:
                            _DIFF_STAT_CACHE.clear()
                        _DIFF_STAT_CACHE[cache_key] = cached
                    added_lines, removed_lines = cached
            elif (
                stat.st_size != base.get("bytes")
                or stat.st_mtime_ns != base.get("mtime_ns")
            ):
                try:
                    current_sha = _file_sha256(path)
                except OSError:
                    current_sha = base.get("sha256", "")
                if current_sha != base.get("sha256"):
                    change = "modified"
                    if stat.st_size <= MAX_INLINE_BYTES and base.get("snapshot"):
                        cache_key = (str(path), stat.st_mtime_ns, stat.st_size, base["snapshot"])
                        cached = _DIFF_STAT_CACHE.get(cache_key)
                        if cached is None:
                            old_text = _snapshot_text(project_dir, base.get("snapshot"))
                            try:
                                raw = path.read_bytes()
                                if old_text is not None and not _is_binary_bytes(raw):
                                    new_text = raw.decode("utf-8", errors="replace")
                                    cached = _compute_diff_stats(old_text, new_text)
                                else:
                                    cached = (0, 0)
                            except OSError:
                                cached = (0, 0)
                            if len(_DIFF_STAT_CACHE) > 2048:
                                _DIFF_STAT_CACHE.clear()
                            _DIFF_STAT_CACHE[cache_key] = cached
                        added_lines, removed_lines = cached
        record = {
            "name": name,
            "root": root_id,
            "root_label": root_label,
            "mode": mode,
            "is_git": is_git,
            "bytes": stat.st_size,
            "mtime": stat.st_mtime,
            "change": change,
            "added_lines": added_lines,
            "removed_lines": removed_lines,
            "category": file_category(path.suffix),
            "language": file_language(name),
            "editable": mode == "rw" and path.suffix.lower() in WRITING_EDITABLE_SUFFIXES,
        }
        entries.append(record)
        if change != "unchanged":
            edited.append(record)
    if is_study:
        entries.sort(key=lambda item: _study_file_sort_key(item["name"]))
    return entries, edited


def describe_project_files(
    project_dir: Path,
    *,
    limit: int = 200,
    linked_roots: list[Any] | None = None,
) -> tuple[list[dict], list[dict]]:
    """Return enriched file entries (across attached roots + scratch) and edited-files summary."""
    if not linked_roots:
        entries, edited = _describe_single_root(
            project_dir,
            project_dir / "files",
            root_id="conversation",
            root_label="Conversation files",
            mode="rw",
            is_git=False,
            is_linked=False,
            limit=limit,
        )
        edited.sort(key=lambda item: (item["mtime"], item["name"]), reverse=True)
        return entries, edited
    all_entries: list[dict[str, Any]] = []
    all_edited: list[dict[str, Any]] = []
    for lr in linked_roots:
        if not getattr(lr, "exists", False):
            continue
        r_entries, r_edited = _describe_single_root(
            project_dir,
            lr.base_dir,
            root_id=lr.root_id,
            root_label=lr.label,
            mode=lr.mode,
            is_git=lr.is_git,
            is_linked=lr.is_linked,
            limit=limit,
        )
        all_entries.extend(r_entries)
        all_edited.extend(r_edited)
    all_edited.sort(key=lambda item: (item["mtime"], item["name"]), reverse=True)
    return all_entries, all_edited


def _parse_table(text_content: str, delimiter: str) -> dict[str, Any]:
    reader = csv.reader(io.StringIO(text_content), delimiter=delimiter)
    headers: list[str] = []
    rows: list[list[str]] = []
    total_rows = 0
    for idx, row in enumerate(reader):
        if idx == 0:
            headers = [cell[:200] for cell in row[:MAX_CSV_COLS]]
            continue
        total_rows += 1
        if len(rows) < MAX_CSV_ROWS:
            rows.append([cell[:200] for cell in row[:MAX_CSV_COLS]])
    return {
        "headers": headers,
        "rows": rows,
        "total_rows": total_rows,
        "truncated_rows": total_rows > len(rows),
    }


def _read_pdf_view(
    project_dir: Path,
    project_id: str,
    resolved: Path,
    clean_path: str,
    base_info: dict[str, Any],
    *,
    source: str,
    simulation: str | None,
    workspace_space: str | None,
    root_id: str = "conversation",
    base_dir: Path | None = None,
    state_root: Path | None = None,
    prefer_compiled: bool = False,
) -> dict[str, Any]:
    """Return CSP-safe inline PNG page metadata for a workspace, linked, or simulation PDF."""
    if root_id.startswith(STUDY_ROOT_PREFIX) and not is_visible_study_file(clean_path):
        raise ValueError("File is not accessible in study files")
    from ..writing_engine import _render_pdf_file_cached, render_pdf_pages

    files_root = base_dir if base_dir is not None else (project_dir / "files")
    if state_root is None:
        files_root.mkdir(parents=True, exist_ok=True)
    try:
        if source == "files":
            meta = render_pdf_pages(
                files_root,
                clean_path,
                state_root=state_root,
                prefer_compiled=prefer_compiled,
            )
        else:
            meta = _render_pdf_file_cached(files_root, resolved, state_root=state_root)
    except (OSError, ValueError, RuntimeError) as error:
        meta = {"ok": False, "error": str(error)}

    sha = meta.get("sha256")
    if not sha and resolved.is_file() and resolved.stat().st_size <= 32 * 1024 * 1024:
        sha = _file_sha256(resolved)
    if not meta.get("ok"):
        return base_info | {
            "kind": "pdf",
            "sha256": sha,
            "page_count": 0,
            "total_pages": 0,
            "pages": [],
            "truncated": False,
            "render_error": str(meta.get("error") or "PDF renderer unavailable"),
        }

    pages: list[dict[str, Any]] = []
    for entry in meta.get("pages") or []:
        page_num = int(entry["page"])
        params: dict[str, str] = {"project_id": project_id, "page": str(page_num)}
        if root_id and root_id != "conversation":
            params["root"] = root_id
        rkey = str(entry.get("render_key") or sha or "").strip()
        if rkey:
            params["render_key"] = rkey
        else:
            params["path"] = clean_path
            if source == "simulation" and simulation:
                params["source"] = "simulation"
                params["simulation"] = simulation
        if workspace_space and workspace_space != "personal":
            params["workspace"] = workspace_space
        pages.append(
            dict(entry) | {"url": f"/api/workspace/writing/pdf-page?{urlencode(params)}"}
        )
    return base_info | {
        "kind": "pdf",
        "sha256": sha,
        "page_count": int(meta.get("page_count") or len(pages)),
        "total_pages": int(meta.get("total_pages") or len(pages)),
        "dpi": int(meta.get("dpi") or 150),
        "renderer": meta.get("backend"),
        "pages": pages,
        "truncated": bool(meta.get("truncated")),
    }


def _read_snapshot_version_text(
    files_root: Path,
    snapshot_name: str,
    clean_path: str,
    *,
    state_root: Path | None = None,
) -> tuple[str, str | None, bool]:
    """Read ``clean_path`` from a named writing snapshot without following symlinks."""
    from ..writing_engine import WRITING_STATE_DIR, _validate_snapshot_name

    clean_name = _validate_snapshot_name(snapshot_name)
    snaps_root = (
        (state_root / "snapshots")
        if state_root is not None
        else (files_root / WRITING_STATE_DIR / "snapshots")
    )
    snap_dir = snaps_root / clean_name
    if snap_dir.is_symlink() or not (snap_dir / "manifest.json").is_file():
        raise ValueError(f"Snapshot not found: {clean_name}")
    snap_files = snap_dir / "files"
    if snap_files.is_symlink() or not snap_files.is_dir():
        return clean_name, None, False
    candidate = snap_files
    for part in Path(clean_path).parts:
        candidate = candidate / part
        if candidate.is_symlink():
            raise ValueError("Symlinked snapshot entry is not allowed")
    resolved_root = snap_files.resolve()
    resolved_target = candidate.resolve()
    if not resolved_target.is_relative_to(resolved_root):
        raise ValueError("Invalid snapshot file path")
    if not resolved_target.is_file():
        return clean_name, None, False
    raw = resolved_target.read_bytes()[:MAX_BASELINE_BYTES]
    if _is_binary_bytes(raw):
        return clean_name, None, True
    return clean_name, raw.decode("utf-8", errors="replace"), True


def read_file_view(
    project_dir: Path,
    project_id: str,
    rel_path: str,
    *,
    source: str = "files",
    simulation: str | None = None,
    workspace_space: str | None = None,
    against: str | None = None,
    resolved_root: Any = None,
    compiled: bool = False,
) -> dict[str, Any]:
    """Return a safe, structured inline view (content, table, image URL, and diff)."""
    root_id = "conversation"
    mode = "rw"
    is_git = False
    is_linked = False
    also_editing: list[dict[str, str]] = []
    state_root: Path | None = None
    if source == "simulation":
        from .jobs import read as read_job
        from .jobs import resolve as resolve_job

        if not simulation:
            raise ValueError("Specify a simulation or worker identifier")
        job_dir = resolve_job(project_dir, simulation)
        job_req = read_job(job_dir / "request.json")
        root = (
            project_dir / "files"
            if job_req.get("kind") == "command"
            else job_dir / "workspace"
        )
        source_label = job_req.get("name") or simulation
    elif source == "files":
        if resolved_root is not None:
            root = resolved_root.base_dir
            root_id = resolved_root.root_id
            source_label = resolved_root.label
            mode = resolved_root.mode
            is_git = bool(resolved_root.is_git)
            is_linked = bool(resolved_root.is_linked)
            also_editing = list(resolved_root.also_editing)
            state_root = resolved_root.state_root
        else:
            root = project_dir / "files"
            source_label = "Conversation files"
    else:
        raise ValueError("Unsupported file source")

    is_study_root = source == "files" and root_id.startswith(STUDY_ROOT_PREFIX)
    prefer_compiled = bool(compiled) and not is_study_root
    if is_study_root:
        if not isinstance(rel_path, str) or not rel_path.strip() or "\x00" in rel_path:
            raise ValueError("Specify a valid relative file path")
        if not is_visible_study_file(_normalize_study_rel_path(rel_path)):
            raise ValueError("File is not accessible in study files")
        resolved, clean_path = resolve_safe_file(root, rel_path)
        if not is_visible_study_file(clean_path):
            raise ValueError("File is not accessible in study files")
    elif source == "files" and state_root is not None and rel_path.lower().endswith(".pdf"):
        from ..writing_engine import get_compiled_pdf_path

        comp_pdf = get_compiled_pdf_path(root, rel_path, state_root=state_root)
        if prefer_compiled and comp_pdf is not None:
            resolved = comp_pdf
            clean_path = rel_path.strip().replace("\\", "/").lstrip("./")
        else:
            try:
                resolved, clean_path = resolve_safe_file(root, rel_path)
            except ValueError:
                if comp_pdf is not None:
                    resolved = comp_pdf
                    clean_path = rel_path.strip().replace("\\", "/").lstrip("./")
                    prefer_compiled = True
                else:
                    raise
    else:
        resolved, clean_path = resolve_safe_file(root, rel_path)
    stat = resolved.stat()
    suffix = resolved.suffix.lower()
    mime = mimetypes.guess_type(resolved.name)[0] or "application/octet-stream"
    query_params: dict[str, str] = {"id": project_id, "path": clean_path}
    if source == "files" and root_id != "conversation":
        query_params["root"] = root_id
    if prefer_compiled:
        query_params["compiled"] = "1"
    if workspace_space and workspace_space != "personal":
        query_params["workspace"] = workspace_space
    if source == "simulation" and simulation:
        query_params["simulation"] = simulation
        download_url = f"/api/workspace/simulation-file?{urlencode(query_params)}"
        preview_url = f"/api/workspace/simulation-file?{urlencode(query_params | {'preview': '1'})}"
    else:
        download_url = f"/api/workspace/file?{urlencode(query_params)}"
        preview_url = f"/api/workspace/preview?{urlencode(query_params)}"

    base_info: dict[str, Any] = {
        "path": clean_path,
        "name": resolved.name,
        "root": root_id,
        "root_label": source_label,
        "mode": mode,
        "is_git": is_git,
        "is_linked": is_linked,
        "also_editing": also_editing,
        "source": source,
        "source_label": source_label,
        "simulation": simulation,
        "bytes": stat.st_size,
        "mtime": stat.st_mtime,
        "mime_type": mime,
        "language": file_language(clean_path),
        "category": file_category(suffix),
        "editable": source == "files" and mode == "rw" and suffix in WRITING_EDITABLE_SUFFIXES,
        "can_open_in_writer": source == "files"
        and not is_study_root
        and (suffix in WRITING_EDITABLE_SUFFIXES or suffix == ".pdf"),
        "download_url": download_url,
        "change": "unchanged",
        "diff": {"has_diff": False, "added_lines": 0, "removed_lines": 0, "lines": []},
    }
    if suffix in IMAGE_SUFFIXES:
        return base_info | {
            "kind": "image",
            "preview_url": preview_url,
            "truncated": False,
        }
    if suffix == ".pdf":
        return _read_pdf_view(
            project_dir,
            project_id,
            resolved,
            clean_path,
            base_info,
            source=source,
            simulation=simulation,
            workspace_space=workspace_space,
            root_id=root_id,
            base_dir=root,
            state_root=state_root,
            prefer_compiled=prefer_compiled,
        )

    with resolved.open("rb") as stream:
        raw = stream.read(MAX_INLINE_BYTES + 1)
    truncated = len(raw) > MAX_INLINE_BYTES
    payload_bytes = raw[:MAX_INLINE_BYTES]
    if _is_binary_bytes(payload_bytes):
        return base_info | {
            "kind": "binary",
            "sha256": _file_sha256(resolved) if stat.st_size <= 32 * 1024 * 1024 else None,
            "truncated": truncated,
        }

    text_content = payload_bytes.decode("utf-8", errors="replace")
    file_sha = _file_sha256(resolved) if stat.st_size <= 32 * 1024 * 1024 else None
    diff_info = {"has_diff": False, "added_lines": 0, "removed_lines": 0, "lines": []}
    change = "unchanged"
    clean_against: str | None = None
    existed_in_against: bool | None = None
    against_mode = (against or "").strip()
    if source == "files" and against_mode == "git:HEAD":
        from ..linked_folders import read_git_head_file

        if not is_git:
            raise ValueError("git:HEAD diff is only available for git repository folders")
        clean_against = "git:HEAD"
        old_text, existed_in_against = read_git_head_file(root, clean_path)
        if not existed_in_against:
            change = "created"
            diff_info = _structured_diff("", text_content, clean_path)
        elif old_text is not None and old_text != text_content:
            change = "modified"
            diff_info = _structured_diff(old_text, text_content, clean_path)
    elif source == "files" and against_mode and against_mode != "turn":
        clean_against, old_text, existed_in_against = _read_snapshot_version_text(
            root, against_mode, clean_path, state_root=state_root
        )
        if not existed_in_against:
            change = "created"
            diff_info = _structured_diff("", text_content, clean_path)
        elif old_text is not None and old_text != text_content:
            change = "modified"
            diff_info = _structured_diff(old_text, text_content, clean_path)
    elif source == "files" and not is_study_root:
        baseline, _, has_baseline = _latest_baseline(project_dir, root_id)
        if has_baseline:
            base_entry = baseline.get(clean_path)
            if base_entry is None:
                change = "created"
                diff_info = _structured_diff("", text_content, clean_path)
            else:
                old_text = _snapshot_text(project_dir, base_entry.get("snapshot"))
                if old_text is not None and old_text != text_content:
                    change = "modified"
                    diff_info = _structured_diff(old_text, text_content, clean_path)

    kind = (
        "markdown"
        if suffix in MARKDOWN_SUFFIXES
        else "table"
        if suffix in TABLE_SUFFIXES
        else "text"
    )
    result = base_info | {
        "kind": kind,
        "sha256": file_sha,
        "content": text_content,
        "line_count": len(text_content.splitlines()),
        "truncated": truncated,
        "change": change,
        "diff": diff_info,
    }
    if clean_against is not None:
        result["against"] = clean_against
        result["existed_in_against"] = existed_in_against
    if kind == "table":
        result["table"] = _parse_table(text_content, "\t" if suffix == ".tsv" else ",")
    return result
