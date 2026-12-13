"""Inline file view renderers (tables, PDF pages, snapshots, and text diffs)."""

from __future__ import annotations

import csv
import io
import mimetypes
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

from ..linked_folders import STUDY_ROOT_PREFIX
from ..path_safety import normalize_relative_path
from ._file_viewer_baselines import _latest_baseline, _snapshot_text, _structured_diff
from ._file_viewer_paths import (
    IMAGE_SUFFIXES,
    MARKDOWN_SUFFIXES,
    MAX_BASELINE_BYTES,
    MAX_CSV_COLS,
    MAX_CSV_ROWS,
    MAX_INLINE_BYTES,
    TABLE_SUFFIXES,
    WRITING_EDITABLE_SUFFIXES,
    _file_sha256,
    _is_binary_bytes,
    _normalize_study_rel_path,
    _trim_incomplete_utf8_tail,
    file_category,
    file_language,
    is_visible_study_file,
    resolve_safe_file,
)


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
    with resolved_target.open("rb") as stream:
        raw_full = stream.read(MAX_BASELINE_BYTES + 1)
    raw = (
        _trim_incomplete_utf8_tail(raw_full[:MAX_BASELINE_BYTES])
        if len(raw_full) > MAX_BASELINE_BYTES
        else raw_full
    )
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
            clean_path = normalize_relative_path(
                rel_path.strip().replace("\\", "/"), allow_hidden=False, allow_root=False
            ).as_posix()
        else:
            try:
                resolved, clean_path = resolve_safe_file(root, rel_path)
            except ValueError:
                if comp_pdf is not None:
                    resolved = comp_pdf
                    clean_path = normalize_relative_path(
                        rel_path.strip().replace("\\", "/"), allow_hidden=False, allow_root=False
                    ).as_posix()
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
            base_dir=root if source == "files" else (project_dir / "files"),
            state_root=state_root,
            prefer_compiled=prefer_compiled,
        )

    with resolved.open("rb") as stream:
        raw = stream.read(MAX_INLINE_BYTES + 1)
    truncated = len(raw) > MAX_INLINE_BYTES
    payload_bytes = (
        _trim_incomplete_utf8_tail(raw[:MAX_INLINE_BYTES]) if truncated else raw[:MAX_INLINE_BYTES]
    )
    if _is_binary_bytes(payload_bytes):
        return base_info | {
            "kind": "binary",
            "sha256": _file_sha256(resolved) if stat.st_size <= 32 * 1024 * 1024 else None,
            "truncated": truncated,
        }

    text_content = payload_bytes.decode("utf-8", errors="replace")
    file_sha = _file_sha256(resolved) if stat.st_size <= 32 * 1024 * 1024 else None
    diff_info: dict[str, Any] = {
        "has_diff": False,
        "added_lines": 0,
        "removed_lines": 0,
        "lines": [],
    }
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
