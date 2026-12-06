"""Filesystem validation, git inspection, and folder enrichment for linked host folders."""

from __future__ import annotations

import hashlib
import os
import platform
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

CONVERSATION_ROOT_ID = "conversation"
STUDY_ROOT_PREFIX = "study:"
DEFAULT_FILE_LIST_LIMIT = 200
MAX_FOLDER_LABEL_CHARS = 80
MAX_FOLDER_PATH_CHARS = 2000

IGNORED_DIR_NAMES = frozenset(
    {
        ".git",
        ".hg",
        ".svn",
        "node_modules",
        "__pycache__",
        ".simjecture_writing",
        ".venv",
        "venv",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
        ".tox",
        "dist",
        "build",
        "_minted",
    }
)
IGNORED_BUILD_SUFFIXES = frozenset(
    {
        ".aux",
        ".log",
        ".out",
        ".toc",
        ".lof",
        ".lot",
        ".fls",
        ".fdb_latexmk",
        ".bbl",
        ".blg",
        ".bcf",
        ".nav",
        ".snm",
        ".vrb",
        ".idx",
        ".ilg",
        ".ind",
        ".dvi",
        ".xdv",
        ".pyc",
        ".pyo",
        ".o",
        ".lo",
        ".la",
    }
)
IGNORED_MULTI_SUFFIXES = (".synctex.gz", ".run.xml", ".aux.bak")

_BLOCKED_EXACT_DIRS = frozenset(
    {
        "/",
        "/home",
        "/Users",
        "/root",
        "/etc",
        "/usr",
        "/var",
        "/tmp",
        "/private/tmp",
        "/private/var",
        "/proc",
        "/sys",
        "/dev",
        "/bin",
        "/sbin",
        "/lib",
        "/lib64",
        "/boot",
        "/opt",
        "/mnt",
        "/media",
    }
)
_BLOCKED_PREFIX_DIRS = (
    "/proc",
    "/sys",
    "/dev",
    "/etc",
    "/usr",
    "/bin",
    "/sbin",
    "/lib",
    "/lib64",
    "/boot",
)
_GIT_CACHE: dict[str, tuple[float, bool]] = {}


@dataclass(frozen=True)
class ResolvedRoot:
    root_id: str
    label: str
    base_dir: Path
    state_root: Path
    mode: str  # "rw" or "ro"
    is_linked: bool
    is_git: bool
    exists: bool
    build_in_place: bool
    primary: bool = False
    also_editing: tuple[dict[str, str], ...] = ()

    @property
    def writable(self) -> bool:
        return self.mode == "rw"


def validate_folder_label(label: Any) -> str:
    if not isinstance(label, str):
        raise ValueError("Folder label must be text")
    cleaned = label.strip()
    if not cleaned or len(cleaned) > MAX_FOLDER_LABEL_CHARS:
        raise ValueError(f"Folder label must be 1 to {MAX_FOLDER_LABEL_CHARS} characters")
    if any(ord(c) < 32 or ord(c) == 127 or c in "\u0085\u2028\u2029" for c in cleaned):
        raise ValueError("Folder label must be a single line")
    return cleaned


def slugify_folder_label(label: str, existing_ids: set[str] | frozenset[str] = frozenset()) -> str:
    base = re.sub(r"[^a-z0-9]+", "-", label.lower()).strip("-")[:48] or "folder"
    if base == CONVERSATION_ROOT_ID:
        base = "folder"
    candidate = base
    n = 2
    while candidate in existing_ids or candidate == CONVERSATION_ROOT_ID:
        candidate = f"{base[:42]}-{n}"
        n += 1
    return candidate


def validate_linked_folder_path(raw_path: Any, runs_root: Path) -> Path:
    """Validate an external folder path strictly against security & broad-directory rules."""
    if not isinstance(raw_path, str) or not raw_path.strip() or "\x00" in raw_path:
        raise ValueError("Specify a valid folder path")
    cleaned = raw_path.strip()
    if len(cleaned) > MAX_FOLDER_PATH_CHARS:
        raise ValueError("Folder path is too long")
    candidate = Path(cleaned)
    if not candidate.is_absolute():
        raise ValueError("Folder path must be an absolute path")
    if ".." in candidate.parts:
        raise ValueError("Folder path cannot contain '..' segments")
    if not candidate.exists():
        raise ValueError(f"Folder does not exist: {cleaned}")
    # Reject symlinks on the target or any user path component (symlink escape guard).
    darwin_sys_links = {"/tmp", "/var", "/etc"} if platform.system() == "Darwin" else set()
    cursor = Path(candidate.anchor)
    for part in candidate.parts[1:]:
        cursor = cursor / part
        if cursor.is_symlink() and str(cursor) not in darwin_sys_links:
            raise ValueError("Symlinked folders or symlink path segments are not allowed")
    resolved = candidate.resolve()
    if not resolved.is_dir():
        raise ValueError(f"Path is not a directory: {cleaned}")
    resolved_str = str(resolved)
    home = Path.home().resolve()
    if resolved == home:
        raise ValueError("Cannot link your home directory directly; choose a specific subfolder")
    if resolved_str in _BLOCKED_EXACT_DIRS:
        raise ValueError(f"Cannot link broad system directory: {resolved_str}")
    for prefix in _BLOCKED_PREFIX_DIRS:
        prefix_path = Path(prefix)
        if resolved == prefix_path or resolved.is_relative_to(prefix_path):
            raise ValueError(f"Cannot link system directory: {resolved_str}")
    runs_resolved = Path(runs_root).resolve()
    if resolved == runs_resolved or resolved.is_relative_to(runs_resolved):
        raise ValueError("Cannot link a folder inside Simjecture's workspace data directory")
    if runs_resolved.is_relative_to(resolved):
        raise ValueError("Cannot link a folder that encloses Simjecture's workspace data directory")
    return resolved


def linked_state_root(runs_root: Path, folder_path: Path) -> Path:
    """Return out-of-tree Simjecture state directory for a linked folder."""
    digest = hashlib.sha256(str(folder_path.resolve()).encode("utf-8")).hexdigest()[:24]
    return Path(runs_root).resolve() / ".linked_state" / digest


def is_git_repo(folder_path: Path) -> bool:
    """Detect whether ``folder_path`` is inside a git working tree (cached 10s, read-only)."""
    if not folder_path.is_dir():
        return False
    key = str(folder_path)
    now = os.times().elapsed
    cached = _GIT_CACHE.get(key)
    if cached is not None and (now - cached[0]) < 10.0:
        return cached[1]
    result = (folder_path / ".git").exists()
    if not result:
        try:
            proc = subprocess.run(
                ["git", "-C", str(folder_path), "rev-parse", "--is-inside-work-tree"],
                capture_output=True,
                text=True,
                timeout=3,
                check=False,
                env=os.environ | {"GIT_TERMINAL_PROMPT": "0"},
            )
            result = proc.returncode == 0 and proc.stdout.strip() == "true"
        except (OSError, subprocess.SubprocessError):
            result = False
    if len(_GIT_CACHE) > 256:
        _GIT_CACHE.clear()
    _GIT_CACHE[key] = (now, result)
    return result


def read_git_head_file(
    folder_path: Path, rel_path: str, *, max_bytes: int = 512 * 1024, timeout_seconds: int = 5
) -> tuple[str | None, bool]:
    """Read ``rel_path`` at ``git HEAD`` (strictly read-only).

    Returns ``(text_or_none, existed_in_head)``.
    """
    if not is_git_repo(folder_path):
        raise ValueError("Folder is not a git repository")
    clean = rel_path.strip().replace("\\", "/").lstrip("./")
    if not clean or clean.startswith("/") or ".." in Path(clean).parts or "\x00" in clean:
        raise ValueError("Specify a valid relative path")
    env = os.environ | {"GIT_TERMINAL_PROMPT": "0", "GIT_OPTIONAL_LOCKS": "0"}
    try:
        proc = subprocess.run(
            ["git", "--no-pager", "-C", str(folder_path), "show", f"HEAD:./{clean}"],
            capture_output=True,
            timeout=timeout_seconds,
            check=False,
            env=env,
        )
    except subprocess.TimeoutExpired as error:
        raise ValueError("git show HEAD timed out") from error
    except OSError as error:
        raise ValueError(f"git is unavailable: {error}") from error
    if proc.returncode != 0:
        err = proc.stderr.decode("utf-8", errors="replace").lower()
        missing_markers = (
            "does not exist",
            "exists on disk, but not in",
            "invalid object name",
            "unknown revision",
            "not a valid object name",
        )
        if any(m in err for m in missing_markers):
            return None, False
        raise ValueError(f"git show HEAD failed: {err.strip()[:240]}")
    raw = proc.stdout[:max_bytes]
    if b"\x00" in raw[:8192]:
        return None, True
    try:
        return raw.decode("utf-8"), True
    except UnicodeDecodeError:
        return None, True


def should_ignore_rel(rel: Path, *, ignore_build_artifacts: bool = True) -> bool:
    """Return True if a relative path should be skipped in listings/baselines."""
    if not rel.parts:
        return True
    for part in rel.parts[:-1]:
        if part.startswith(".") or part in IGNORED_DIR_NAMES:
            return True
    name = rel.name
    if name.startswith("."):
        return True
    if ignore_build_artifacts:
        low = name.lower()
        if any(low.endswith(suf) for suf in IGNORED_MULTI_SUFFIXES):
            return True
        if rel.suffix.lower() in IGNORED_BUILD_SUFFIXES:
            return True
    return False


def iter_workspace_files(
    root_dir: Path,
    *,
    limit: int = DEFAULT_FILE_LIST_LIMIT,
    ignore_build_artifacts: bool = True,
) -> list[tuple[Path, Path]]:
    """Safely walk ``root_dir``, pruning ignored dirs, rejecting symlinks, capped at ``limit``."""
    if not root_dir.is_dir() or root_dir.is_symlink():
        return []
    resolved_root = root_dir.resolve()
    results: list[tuple[Path, Path]] = []
    for dirpath, dirnames, filenames in os.walk(resolved_root, followlinks=False):
        current = Path(dirpath)
        kept_dirs: list[str] = []
        for d in sorted(dirnames):
            if d.startswith(".") or d in IGNORED_DIR_NAMES:
                continue
            cand = current / d
            if cand.is_symlink():
                continue
            kept_dirs.append(d)
        dirnames[:] = kept_dirs
        for fname in sorted(filenames):
            if len(results) >= limit:
                return results
            cand = current / fname
            if cand.is_symlink() or not cand.is_file():
                continue
            rel = cand.relative_to(resolved_root)
            if should_ignore_rel(rel, ignore_build_artifacts=ignore_build_artifacts):
                continue
            try:
                if not cand.resolve().is_relative_to(resolved_root):
                    continue
            except OSError:
                continue
            results.append((cand, rel))
    return results


def is_folder_writable(folder_path: Path) -> bool:
    """Detect whether ``folder_path`` is writable by the OS without creating any probe file."""
    if not folder_path.is_dir() or folder_path.is_symlink():
        return False
    try:
        st = folder_path.stat()
    except OSError:
        return False
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        return bool(st.st_mode & 0o222)
    return os.access(folder_path, os.W_OK | os.X_OK)


def deduplicate_label(label: str, existing_labels: set[str] | frozenset[str]) -> str:
    """Return ``label`` or ``label (2)``, ``label (3)``, ... if already taken."""
    cleaned = validate_folder_label(label)
    lowered = {x.lower() for x in existing_labels}
    if cleaned.lower() not in lowered:
        return cleaned
    n = 2
    while True:
        suffix = f" ({n})"
        candidate = f"{cleaned[: MAX_FOLDER_LABEL_CHARS - len(suffix)]}{suffix}"
        if candidate.lower() not in lowered:
            return candidate
        n += 1


def enrich_folder_entry(entry: dict[str, Any]) -> dict[str, Any]:
    path_str = str(entry.get("path") or "")
    path_obj = Path(path_str) if path_str else None
    exists = bool(path_obj and not path_obj.is_symlink() and path_obj.is_dir())
    writable = is_folder_writable(path_obj) if exists and path_obj is not None else False
    mode = "rw" if writable else "ro"
    git = is_git_repo(path_obj) if exists and path_obj is not None else False
    return {
        "id": str(entry.get("id") or ""),
        "label": str(entry.get("label") or ""),
        "path": path_str,
        "exists": exists,
        "is_git": git,
        "mode": mode,
        "writable": writable,
        "build_in_place": writable,
    }
