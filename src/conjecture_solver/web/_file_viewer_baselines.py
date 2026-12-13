"""Turn file baselines, snapshot diffs, and project file descriptors."""

from __future__ import annotations

import difflib
import os
import re
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from ..linked_folders import STUDY_ROOT_PREFIX
from ..research_service import put
from ._file_viewer_paths import (
    MAX_BASELINE_BYTES,
    MAX_DIFF_LINES,
    MAX_INLINE_BYTES,
    WRITING_EDITABLE_SUFFIXES,
    _file_sha256,
    _is_binary_bytes,
    _iter_study_files,
    _load_json,
    _study_file_sort_key,
    _trim_incomplete_utf8_tail,
    file_category,
    file_language,
    is_visible_study_file,
)

_DIFF_STAT_CACHE_LOCK = threading.Lock()
_DIFF_STAT_CACHE: dict[tuple[str, int, int, str], tuple[int, int]] = {}
_SHA256_HEX_RE = re.compile(r"^[0-9a-fA-F]{64}$")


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
                        tmp = snapshots_root / f".{digest}.{uuid.uuid4().hex}.tmp"
                        try:
                            tmp.write_bytes(raw)
                            os.replace(tmp, snap)
                        finally:
                            tmp.unlink(missing_ok=True)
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
    if not isinstance(digest, str) or not _SHA256_HEX_RE.fullmatch(digest):
        return None
    snap = project_dir / "file_snapshots" / digest
    if not snap.is_file() or snap.is_symlink():
        return None
    try:
        with snap.open("rb") as stream:
            raw_full = stream.read(MAX_INLINE_BYTES + 1)
        payload = (
            _trim_incomplete_utf8_tail(raw_full[:MAX_INLINE_BYTES])
            if len(raw_full) > MAX_INLINE_BYTES
            else raw_full
        )
        return payload.decode("utf-8", errors="replace")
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
                    with _DIFF_STAT_CACHE_LOCK:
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
                        with _DIFF_STAT_CACHE_LOCK:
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
                        with _DIFF_STAT_CACHE_LOCK:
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
                            with _DIFF_STAT_CACHE_LOCK:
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
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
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
