"""HTTP handlers for the Simjecture Writing (Overleaf-style) workbench API.

All file reads, writes, compiles, diffs, and artifact promotions are strictly
contained inside the active Conversation or Project ``files/`` directory and
never serve raw PDFs inline (only CSP-safe rasterized PNG pages).
"""

from __future__ import annotations

from typing import Any
from urllib.parse import quote

from ._writing_api_artifacts import (
    _SAFE_LABEL_RE as _SAFE_LABEL_RE,
)
from ._writing_api_artifacts import (
    ARTIFACT_CANDIDATE_SUFFIXES,
    MAX_DISCOVERED_ARTIFACTS,
    PROVENANCE_FILENAME,
    insert_writing_artifact,
)
from ._writing_api_artifacts import (
    _append_provenance as _append_provenance,
)
from ._writing_api_artifacts import (
    _discover_artifacts as _discover_artifacts,
)
from ._writing_api_artifacts import (
    _resolve_artifact_source as _resolve_artifact_source,
)
from ._writing_api_artifacts import (
    _scan_artifact_dir as _scan_artifact_dir,
)
from ._writing_api_comments import (
    _merge_comments as _merge_comments,
)
from ._writing_api_comments import (
    handle_writing_comments,
)
from ._writing_api_documents import (
    EDITABLE_SUFFIXES,
    MAX_WORKSPACE_FILES,
    compile_writing_file,
    diff_writing_file,
    read_writing_file,
    resolve_pdf_page_png,
    save_writing_file,
    seed_writing_sample,
    snapshot_writing_files,
    writing_snapshots,
    writing_workspace,
)
from ._writing_api_documents import (
    _list_writing_files as _list_writing_files,
)
from ._writing_api_plugin_state import (
    PLUGIN_STATE_FILENAME,
    get_writing_plugin_enabled,
    set_writing_plugin_enabled,
    writing_plugin_card,
    writing_plugin_state_path,
    writing_status,
)
from ._writing_api_target import (
    WritingTarget,
    resolve_writing_target,
)
from ._writing_api_target import (
    _download_url as _download_url,
)
from ._writing_api_target import (
    _enrich_pages as _enrich_pages,
)
from ._writing_api_target import (
    _is_binary_sample as _is_binary_sample,
)
from ._writing_api_target import (
    _one_opt as _one_opt,
)
from ._writing_api_target import (
    _pdf_page_url as _pdf_page_url,
)
from ._writing_api_target import (
    _sha256_file as _sha256_file,
)
from .application import WebApplicationError


def _require_writable(target: WritingTarget) -> None:
    if target.mode != "rw":
        raise WebApplicationError(
            f"Folder '{target.root_label}' is attached read-only", status=403
        )


def handle_writing_get(
    handler: Any, workspace: Any, space: str, endpoint: str, query: dict[str, list[str]]
) -> None:
    if endpoint == "writing/status":
        refresh = _one_opt(query, "refresh") in {"1", "true", "yes"}
        handler._json(writing_status(workspace, force_refresh=refresh))
    elif endpoint == "writing/snapshots":
        handler._json(writing_snapshots(workspace, query))
    elif endpoint == "writing/workspace":
        handler._json(writing_workspace(workspace, space, query))
    elif endpoint == "writing/file":
        handler._json(read_writing_file(workspace, query))
    elif endpoint == "writing/pdf-page":
        from .server import ARTIFACT_SECURITY_HEADERS

        png_path, filename = resolve_pdf_page_png(workspace, query)
        size = png_path.stat().st_size
        handler.send_response(200)
        handler.send_header("Content-Type", "image/png")
        handler.send_header(
            "Content-Disposition", f"inline; filename*=UTF-8''{quote(filename)}"
        )
        handler.send_header("Content-Length", str(size))
        handler.send_header("Cache-Control", "private, max-age=60")
        for key, value in ARTIFACT_SECURITY_HEADERS.items():
            handler.send_header(key, value)
        handler.end_headers()
        if getattr(handler, "command", "GET") == "HEAD":
            return
        with png_path.open("rb") as stream:
            while chunk := stream.read(64 * 1024):
                handler.wfile.write(chunk)
    else:
        raise WebApplicationError("Workspace endpoint not found", status=404)


def handle_writing_post(
    workspace: Any, space: str, endpoint: str, payload: dict[str, Any]
) -> dict[str, Any]:
    if endpoint == "writing/plugin":
        return set_writing_plugin_enabled(workspace, payload.get("enabled"))
    if endpoint == "writing/file":
        return save_writing_file(workspace, payload)
    if endpoint == "writing/compile":
        return compile_writing_file(workspace, space, payload)
    if endpoint == "writing/snapshot":
        return snapshot_writing_files(workspace, payload)
    if endpoint == "writing/diff":
        return diff_writing_file(workspace, space, payload)
    if endpoint == "writing/insert-artifact":
        return insert_writing_artifact(workspace, payload)
    if endpoint == "writing/comments":
        return handle_writing_comments(workspace, payload)
    if endpoint == "writing/seed-sample":
        return seed_writing_sample(workspace, payload)
    raise WebApplicationError("Workspace endpoint not found", status=404)


__all__ = [
    "ARTIFACT_CANDIDATE_SUFFIXES",
    "EDITABLE_SUFFIXES",
    "MAX_DISCOVERED_ARTIFACTS",
    "MAX_WORKSPACE_FILES",
    "PLUGIN_STATE_FILENAME",
    "PROVENANCE_FILENAME",
    "WritingTarget",
    "compile_writing_file",
    "diff_writing_file",
    "get_writing_plugin_enabled",
    "handle_writing_comments",
    "handle_writing_get",
    "handle_writing_post",
    "insert_writing_artifact",
    "read_writing_file",
    "resolve_pdf_page_png",
    "resolve_writing_target",
    "save_writing_file",
    "seed_writing_sample",
    "set_writing_plugin_enabled",
    "snapshot_writing_files",
    "writing_plugin_card",
    "writing_plugin_state_path",
    "writing_snapshots",
    "writing_status",
    "writing_workspace",
]
