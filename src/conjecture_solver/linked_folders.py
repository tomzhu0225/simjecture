"""Linked host folder registry, path validation, root resolution, and git diff helpers.

A Simjecture Project (``collection``) can register named folders on the local
filesystem. Conversations attach a subset of those folders (read-write or
read-only, with at most one marked ``primary``), or ad-hoc paths when outside a
Project. Simjecture never writes its own caches, snapshots, or build scratch
inside a linked folder; all Simjecture state for linked folders lives under
``<runs_root>/.linked_state/<folder_hash>/``.
"""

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


def _collection_folder_list(workspace, collection_id: str | None) -> list[dict[str, Any]]:
    if not collection_id:
        return []
    try:
        col_path = workspace.collection_path(collection_id)
    except ValueError:
        return []
    record_file = col_path / "collection.json"
    if not record_file.is_file() or record_file.is_symlink():
        return []
    import json

    try:
        record = json.loads(record_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return [
        item
        for item in (record.get("folders") or [])
        if isinstance(item, dict) and item.get("id")
    ]


def _resolve_raw_attachments(workspace, record: dict[str, Any]) -> list[dict[str, Any]]:
    """Derive attachments from Project folders (in add order) plus any ad-hoc attachments.

    Mode is automatic from OS writability (rw if writable on disk, else ro).
    Primary is automatically the first folder in the resolved list.
    """
    resolved: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    # 1. Project folders apply automatically to every conversation in that Project.
    for entry in _collection_folder_list(workspace, record.get("collection")):
        fid = str(entry.get("id") or "").strip()
        if not fid or fid == CONVERSATION_ROOT_ID or fid in seen_ids:
            continue
        path_str = str(entry.get("path") or "")
        path_obj = Path(path_str) if path_str else None
        exists = bool(path_obj and not path_obj.is_symlink() and path_obj.is_dir())
        writable = is_folder_writable(path_obj) if exists and path_obj is not None else False
        mode = "rw" if writable else "ro"
        git = is_git_repo(path_obj) if exists and path_obj is not None else False
        seen_ids.add(fid)
        resolved.append(
            {
                "folder_id": fid,
                "label": str(entry.get("label") or fid),
                "path": path_str,
                "mode": mode,
                "writable": writable,
                "primary": len(resolved) == 0,
                "exists": exists,
                "is_git": git,
                "build_in_place": writable,
                "adhoc": False,
            }
        )
    # 2. Ad-hoc folders (used by conversations outside any Project).
    for raw in record.get("folder_attachments") or []:
        if not isinstance(raw, dict) or not (raw.get("adhoc") or raw.get("path")):
            continue
        fid = str(raw.get("folder_id") or "").strip()
        if not fid or fid == CONVERSATION_ROOT_ID or fid in seen_ids:
            continue
        path_str = str(raw.get("path") or "")
        path_obj = Path(path_str) if path_str else None
        exists = bool(path_obj and not path_obj.is_symlink() and path_obj.is_dir())
        writable = is_folder_writable(path_obj) if exists and path_obj is not None else False
        mode = "rw" if writable else "ro"
        git = is_git_repo(path_obj) if exists and path_obj is not None else False
        seen_ids.add(fid)
        resolved.append(
            {
                "folder_id": fid,
                "label": str(raw.get("label") or fid),
                "path": path_str,
                "mode": mode,
                "writable": writable,
                "primary": len(resolved) == 0,
                "exists": exists,
                "is_git": git,
                "build_in_place": writable,
                "adhoc": True,
            }
        )
    return resolved


def conversation_attachments(workspace, conv_id: str) -> list[dict[str, Any]]:
    """Return enriched attachments for ``conv_id`` including ``also_editing`` warnings."""
    import json

    conv_dir = workspace.directory(conv_id)
    record = json.loads((conv_dir / "project.json").read_text(encoding="utf-8"))
    mine = _resolve_raw_attachments(workspace, record)
    if not mine:
        return []
    # Scan sibling conversations for concurrent rw attachments to the same resolved path.
    rw_by_path: dict[str, list[dict[str, str]]] = {}
    if workspace.projects_root.is_dir():
        for proj_file in sorted(workspace.projects_root.glob("*/project.json")):
            other_id = proj_file.parent.name
            if other_id == conv_id or proj_file.is_symlink():
                continue
            try:
                other = json.loads(proj_file.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if other.get("side_chat"):
                continue
            other_title = str(other.get("name") or other_id)
            for att in _resolve_raw_attachments(workspace, other):
                if att["mode"] != "rw" or not att["path"]:
                    continue
                norm = str(Path(att["path"]).resolve()) if att["exists"] else att["path"]
                rw_by_path.setdefault(norm, []).append(
                    {"project_id": other_id, "title": other_title}
                )
    enriched: list[dict[str, Any]] = []
    for att in mine:
        norm = str(Path(att["path"]).resolve()) if att["exists"] else att["path"]
        enriched.append(att | {"also_editing": rw_by_path.get(norm, [])})
    return enriched


def study_roots_for_conversation(workspace, conv_id: str) -> list[ResolvedRoot]:
    """Return read-only ``ResolvedRoot`` entries for autonomous studies owned by ``conv_id``."""
    import json

    conv_dir = workspace.directory(conv_id)
    proj_file = conv_dir / "project.json"
    if not proj_file.is_file() or proj_file.is_symlink():
        return []
    try:
        rec = json.loads(proj_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    if not isinstance(rec, dict):
        return []
    raw_studies = rec.get("studies") or []
    if not isinstance(raw_studies, list):
        return []
    runs_root = workspace.root.parent.resolve()
    valid: list[tuple[str, str, Path]] = []
    seen_campaigns: set[str] = set()
    for entry in reversed(raw_studies):
        if not isinstance(entry, dict):
            continue
        campaign = str(entry.get("campaign") or "").strip()
        if (
            not campaign
            or campaign in seen_campaigns
            or "/" in campaign
            or "\\" in campaign
            or ".." in campaign
            or "\x00" in campaign
        ):
            continue
        raw_path = str(entry.get("path") or "").strip()
        if not raw_path or "\x00" in raw_path:
            continue
        study_dir = Path(raw_path)
        try:
            if study_dir.is_symlink() or not study_dir.is_dir():
                continue
            research_file = study_dir / "research.json"
            if research_file.is_symlink() or not research_file.is_file():
                continue
            resolved_dir = study_dir.resolve()
        except OSError:
            continue
        seen_campaigns.add(campaign)
        short_id = str(entry.get("campaign_id") or "").strip() or campaign[:8]
        valid.append((campaign, short_id, resolved_dir))
    single = len(valid) == 1
    return [
        ResolvedRoot(
            root_id=f"{STUDY_ROOT_PREFIX}{campaign}",
            label="Study files" if single else f"Study · {short_id}",
            base_dir=resolved_dir,
            state_root=(runs_root / ".study_state" / campaign),
            mode="ro",
            is_linked=False,
            is_git=False,
            exists=True,
            build_in_place=False,
            primary=False,
            also_editing=(),
        )
        for campaign, short_id, resolved_dir in valid
    ]


def resolve_conversation_root(
    workspace, conv_id: str, root: str | None = None
) -> ResolvedRoot:
    """Resolve ``root`` (``"conversation"``, attached ``folder_id``, or ``study:<campaign>``)."""
    conv_dir = workspace.directory(conv_id)
    files_dir = conv_dir / "files"
    files_dir.mkdir(parents=True, exist_ok=True)
    clean_root = (root or "").strip() or CONVERSATION_ROOT_ID
    if clean_root == CONVERSATION_ROOT_ID:
        return ResolvedRoot(
            root_id=CONVERSATION_ROOT_ID,
            label="Conversation files",
            base_dir=files_dir.resolve(),
            state_root=(files_dir / ".simjecture_writing").resolve(),
            mode="rw",
            is_linked=False,
            is_git=False,
            exists=True,
            build_in_place=True,
            primary=False,
            also_editing=(),
        )
    if clean_root.startswith(STUDY_ROOT_PREFIX):
        for study_root in study_roots_for_conversation(workspace, conv_id):
            if study_root.root_id == clean_root:
                return study_root
        raise ValueError(f"Study '{clean_root}' is not attached to this conversation")
    attachments = conversation_attachments(workspace, conv_id)
    match = next((a for a in attachments if a["folder_id"] == clean_root), None)
    if match is None:
        raise ValueError(f"Folder '{clean_root}' is not attached to this conversation")
    base_dir = Path(match["path"])
    if not match["exists"] or base_dir.is_symlink() or not base_dir.is_dir():
        raise ValueError(f"Attached folder '{match['label']}' is unavailable on disk")
    resolved_dir = base_dir.resolve()
    runs_root = workspace.root.parent.resolve()
    mode = "ro" if match["mode"] == "ro" else "rw"
    return ResolvedRoot(
        root_id=clean_root,
        label=match["label"],
        base_dir=resolved_dir,
        state_root=linked_state_root(runs_root, resolved_dir),
        mode=mode,
        is_linked=True,
        is_git=bool(match["is_git"]),
        exists=True,
        build_in_place=bool(match.get("build_in_place", False)) and mode == "rw",
        primary=bool(match.get("primary", False)),
        also_editing=tuple(match.get("also_editing") or ()),
    )


def conversation_roots(workspace, conv_id: str) -> list[ResolvedRoot]:
    """Return ordered roots for listing: primary first, other attachments, then conversation."""
    conv_dir = workspace.directory(conv_id)
    files_dir = conv_dir / "files"
    files_dir.mkdir(parents=True, exist_ok=True)
    runs_root = workspace.root.parent.resolve()
    attachments = conversation_attachments(workspace, conv_id)
    ordered = sorted(attachments, key=lambda a: (not a.get("primary", False),))
    roots: list[ResolvedRoot] = []
    for att in ordered:
        base_dir = Path(att["path"]) if att.get("path") else Path()
        exists = bool(att.get("exists")) and not base_dir.is_symlink() and base_dir.is_dir()
        resolved_dir = base_dir.resolve() if exists else base_dir
        mode = "ro" if att.get("mode") == "ro" else "rw"
        state_root = (
            linked_state_root(runs_root, resolved_dir)
            if exists
            else runs_root / ".linked_state" / "missing"
        )
        roots.append(
            ResolvedRoot(
                root_id=att["folder_id"],
                label=att["label"],
                base_dir=resolved_dir,
                state_root=state_root,
                mode=mode,
                is_linked=True,
                is_git=bool(att.get("is_git", False)),
                exists=exists,
                build_in_place=bool(att.get("build_in_place", False)) and mode == "rw",
                primary=bool(att.get("primary", False)),
                also_editing=tuple(att.get("also_editing") or ()),
            )
        )
    roots.append(
        ResolvedRoot(
            root_id=CONVERSATION_ROOT_ID,
            label="Conversation files",
            base_dir=files_dir.resolve(),
            state_root=(files_dir / ".simjecture_writing").resolve(),
            mode="rw",
            is_linked=False,
            is_git=False,
            exists=True,
            build_in_place=True,
            primary=False,
            also_editing=(),
        )
    )
    return roots


def agent_folders_prompt(scratch_dir: Path, attachments: list[dict[str, Any]]) -> str:
    """Build explicit prompt context describing attached linked folders and access modes."""
    if not attachments:
        return ""
    lines = [
        "\nATTACHED LINKED FOLDERS (host directories attached to this conversation):",
        f"- Conversation scratch directory (read-write): {scratch_dir}",
    ]
    for att in attachments:
        mode_desc = (
            "READ-ONLY (do NOT modify or create files here)"
            if att["mode"] == "ro"
            else "read-write"
        )
        tags = []
        if att.get("primary"):
            tags.append("PRIMARY working directory")
        if att.get("is_git"):
            tags.append("git repo")
        if not att.get("exists"):
            tags.append("MISSING ON DISK")
        suffix = f" [{', '.join(tags)}]" if tags else ""
        fid = att["folder_id"]
        lines.append(f"- {att['label']} (id={fid}): {att['path']} ({mode_desc}){suffix}")
    lines.append(
        "Respect access modes strictly: never write into read-only folders. "
        "Keep scratch scripts, temporary outputs, and STUDY_BRIEF.json in "
        "the conversation scratch directory."
    )
    return "\n".join(lines) + "\n"
