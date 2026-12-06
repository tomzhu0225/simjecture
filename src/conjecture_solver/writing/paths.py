"""Path containment, hashing, atomic I/O, and state-root helpers for writing."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from ..fs_atomic import atomic_write_bytes, sha256_file
from ..path_safety import (
    assert_no_symlink_ancestors,
    normalize_relative_path,
    resolve_contained_path,
)
from .types import _SNAPSHOT_NAME_RE, WRITING_STATE_DIR


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_file(path: Path) -> str:
    return sha256_file(path)


def _atomic_write_bytes(path: Path, data: bytes) -> None:
    atomic_write_bytes(path, data, fsync=False)


def _atomic_write_text(path: Path, text: str) -> None:
    _atomic_write_bytes(path, text.encode("utf-8"))


def _atomic_write_json(path: Path, payload: Any) -> None:
    _atomic_write_text(path, json.dumps(payload, indent=2, ensure_ascii=False) + "\n")


def _state_root(files_root: str | Path, state_root: str | Path | None = None) -> Path:
    if state_root is not None:
        sroot = Path(state_root)
        if sroot.is_symlink():
            raise ValueError("Writing state root cannot be a symlink")
        sroot.mkdir(parents=True, exist_ok=True)
        return sroot.resolve()
    root = Path(files_root)
    if root.is_symlink():
        raise ValueError("Workspace files root cannot be a symlink")
    root.mkdir(parents=True, exist_ok=True)
    state_dir = root.resolve() / WRITING_STATE_DIR
    if state_dir.is_symlink():
        raise ValueError("Writing state directory cannot be a symlink")
    return state_dir


def _snapshots_root(files_root: str | Path, state_root: str | Path | None = None) -> Path:
    return _state_root(files_root, state_root) / "snapshots"


def get_compiled_pdf_path(
    files_root: str | Path,
    pdf_relpath: str,
    *,
    state_root: str | Path | None = None,
) -> Path | None:
    """Resolve an out-of-tree compiled PDF inside ``<state_root>/compiled/`` if present."""
    if not isinstance(pdf_relpath, str):
        raise ValueError("Specify a valid relative PDF path")
    rel = normalize_relative_path(
        pdf_relpath.strip().replace("\\", "/"),
        allow_hidden=False,
        allow_root=False,
    )
    compiled_dir = _state_root(files_root, state_root) / "compiled"
    if compiled_dir.is_symlink():
        raise ValueError("Invalid compiled PDF path")
    if not compiled_dir.exists():
        return None
    assert_no_symlink_ancestors(compiled_dir, rel, check_root=True)
    candidate = resolve_contained_path(
        compiled_dir,
        rel,
        allow_root=False,
        allow_hidden=False,
        allow_symlinks=False,
    )
    return candidate if candidate.is_file() else None


def resolve_writing_path(
    files_root: str | Path,
    rel_path: str,
    *,
    must_exist: bool = True,
) -> tuple[Path, str]:
    """Validate and resolve a relative path strictly inside ``files_root``."""
    if not isinstance(rel_path, str) or not rel_path.strip() or "\x00" in rel_path:
        raise ValueError("Specify a valid relative file path")
    cleaned = rel_path.strip().replace("\\", "/")
    while cleaned.startswith("./"):
        cleaned = cleaned[2:]
    if not cleaned:
        raise ValueError("Specify a valid relative file path")
    relative = Path(cleaned)
    if relative.is_absolute() or ".." in relative.parts or not relative.parts:
        raise ValueError("Path must remain inside the workspace files directory")
    if any(part.startswith(".") for part in relative.parts):
        raise ValueError("Hidden files and directories are reserved")
    root = Path(files_root)
    if root.is_symlink():
        raise ValueError("Workspace files root cannot be a symlink")
    root.mkdir(parents=True, exist_ok=True)
    resolved_root = root.resolve()
    cursor = resolved_root
    for part in relative.parts:
        cursor = cursor / part
        if cursor.is_symlink():
            raise ValueError("Symlinked workspace paths are not allowed")
    resolved = cursor.resolve()
    if not resolved.is_relative_to(resolved_root):
        raise ValueError("Path escapes the workspace files directory")
    if must_exist and not resolved.is_file():
        raise ValueError(f"File not found: {relative.as_posix()}")
    return resolved, relative.as_posix()


def _validate_snapshot_name(name: str) -> str:
    cleaned = (name or "").strip()
    if not _SNAPSHOT_NAME_RE.fullmatch(cleaned) or ".." in cleaned:
        raise ValueError(
            "Snapshot name must start with a letter/digit and contain only "
            "letters, digits, '.', '_', or '-' (max 64 chars)"
        )
    return cleaned
