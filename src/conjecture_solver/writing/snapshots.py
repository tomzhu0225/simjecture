"""Named immutable manuscript snapshots (TeX/Bib sources and compiled PDFs)."""

from __future__ import annotations

import json
import shutil
import time
from pathlib import Path
from typing import Any

from .paths import (
    _atomic_write_json,
    _sha256_bytes,
    _snapshots_root,
    _state_root,
    _validate_snapshot_name,
)
from .types import (
    MAX_SNAPSHOT_PDF_BYTES,
    MAX_SOURCE_BYTES,
    SNAPSHOT_SOURCE_SUFFIXES,
)


def list_snapshots(
    files_root: str | Path, *, state_root: str | Path | None = None
) -> list[dict[str, Any]]:
    """List saved named snapshots sorted newest first."""
    root = _snapshots_root(files_root, state_root)
    if not root.is_dir():
        return []
    entries: list[dict[str, Any]] = []
    for child in root.iterdir():
        manifest_path = child / "manifest.json"
        if not child.is_dir() or child.is_symlink() or not manifest_path.is_file():
            continue
        try:
            data = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        entries.append(
            {
                "name": data.get("name", child.name),
                "description": data.get("description", ""),
                "created_at": float(data.get("created_at") or 0.0),
                "file_count": len(data.get("files") or {}),
                "files": data.get("files") or {},
                "pdfs": data.get("pdfs") or {},
            }
        )
    entries.sort(key=lambda item: item["created_at"], reverse=True)
    return entries


def create_snapshot(
    files_root: str | Path,
    name: str,
    *,
    description: str = "",
    overwrite: bool = False,
    state_root: str | Path | None = None,
) -> dict[str, Any]:
    """Save an immutable snapshot of ``.tex``/``.bib`` sources (and compiled PDFs)."""
    from ..linked_folders import iter_workspace_files

    clean_name = _validate_snapshot_name(name)
    root = Path(files_root)
    if root.is_symlink():
        raise ValueError("Workspace files root cannot be a symlink")
    if state_root is None:
        root.mkdir(parents=True, exist_ok=True)
    elif not root.is_dir():
        raise ValueError("Workspace folder does not exist")
    resolved_root = root.resolve()
    snaps_root = _snapshots_root(files_root, state_root)
    if snaps_root.is_symlink():
        raise ValueError("Snapshots directory cannot be a symlink")
    snap_dir = snaps_root / clean_name
    if snap_dir.is_symlink():
        raise ValueError(f"Snapshot path cannot be a symlink: {clean_name}")
    if snap_dir.exists():
        if not overwrite:
            raise ValueError(f"Snapshot already exists: {clean_name}")
        shutil.rmtree(snap_dir)
    files_copy = snap_dir / "files"
    pdfs_copy = snap_dir / "pdfs"
    files_copy.mkdir(parents=True, exist_ok=True)
    files_manifest: dict[str, dict[str, Any]] = {}
    pdfs_manifest: dict[str, dict[str, Any]] = {}
    for item, rel in iter_workspace_files(resolved_root, limit=1000, ignore_build_artifacts=False):
        suffix = item.suffix.lower()
        rel_str = rel.as_posix()
        size = item.stat().st_size
        if suffix in SNAPSHOT_SOURCE_SUFFIXES and size <= MAX_SOURCE_BYTES:
            data = item.read_bytes()
            dest = files_copy / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(data)
            files_manifest[rel_str] = {"sha256": _sha256_bytes(data), "bytes": len(data)}
        elif suffix == ".pdf" and size <= MAX_SNAPSHOT_PDF_BYTES:
            data = item.read_bytes()
            dest = pdfs_copy / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(data)
            pdfs_manifest[rel_str] = {"sha256": _sha256_bytes(data), "bytes": len(data)}
    # Also snapshot any out-of-tree compiled PDFs stored in state_root/compiled.
    compiled_dir = _state_root(files_root, state_root) / "compiled"
    if compiled_dir.is_dir() and not compiled_dir.is_symlink():
        for pdf_item, rel in iter_workspace_files(
            compiled_dir, limit=200, ignore_build_artifacts=False
        ):
            if (
                pdf_item.suffix.lower() != ".pdf"
                or pdf_item.stat().st_size > MAX_SNAPSHOT_PDF_BYTES
            ):
                continue
            data = pdf_item.read_bytes()
            dest = pdfs_copy / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(data)
            pdfs_manifest[rel.as_posix()] = {"sha256": _sha256_bytes(data), "bytes": len(data)}
    manifest = {
        "schema_version": "0.1.0",
        "name": clean_name,
        "description": (description or "")[:300],
        "created_at": time.time(),
        "file_count": len(files_manifest),
        "files": files_manifest,
        "pdfs": pdfs_manifest,
    }
    _atomic_write_json(snap_dir / "manifest.json", manifest)
    return manifest
