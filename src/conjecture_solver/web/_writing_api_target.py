"""Target resolution, write guards, and URL helpers for ``writing_api``."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

from ..writing_engine import DEFAULT_RENDER_DPI
from .application import WebApplicationError


@dataclass(frozen=True)
class WritingTarget:
    scope: str  # "conversation" or "collection"
    target_id: str
    name: str
    root_dir: Path
    files_root: Path
    member_conversations: tuple[tuple[str, Path], ...]
    root_id: str = "conversation"
    root_label: str = "Conversation files"
    state_root: Path | None = None
    mode: str = "rw"
    is_linked: bool = False
    is_git: bool = False
    build_in_place: bool = True
    also_editing: tuple[dict[str, str], ...] = ()


def _one_opt(query: dict[str, list[str]], key: str) -> str | None:
    values = query.get(key)
    if not values:
        return None
    if len(values) != 1:
        raise ValueError(f"Duplicate query parameter: {key}")
    return values[0]


def _require_writable(target: WritingTarget) -> None:
    if target.mode != "rw":
        raise WebApplicationError(
            f"Folder '{target.root_label}' is attached read-only", status=403
        )


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _is_binary_sample(sample: bytes) -> bool:
    if not sample:
        return False
    if b"\x00" in sample[:8192]:
        return True
    try:
        sample.decode("utf-8")
        return False
    except UnicodeDecodeError:
        return True


def resolve_writing_target(
    workspace: Any,
    *,
    project_id: str | None = None,
    collection_id: str | None = None,
    scope: str | None = None,
    root: str | None = None,
) -> WritingTarget:
    """Resolve a Conversation (optionally targeting a linked folder) or Project Collection."""
    from ..linked_folders import resolve_conversation_root

    requested_scope = (scope or "").strip().lower()
    if requested_scope not in {"", "conversation", "collection"}:
        raise ValueError("Unsupported writing scope; use 'conversation' or 'collection'")
    cid = (collection_id or "").strip()
    pid = (project_id or "").strip()
    if requested_scope == "collection" or cid:
        key = cid or pid
        if not key:
            raise ValueError("Specify a project_id or collection_id")
        col_dir = workspace.collection_path(key)
        col = workspace.collection(key)
        members: list[tuple[str, Path]] = []
        for conv_id in col.get("conversations", []):
            try:
                members.append((conv_id, workspace.directory(conv_id)))
            except ValueError:
                continue
        files_root = col_dir / "files"
        files_root.mkdir(parents=True, exist_ok=True)
        return WritingTarget(
            scope="collection",
            target_id=key,
            name=str(col.get("name") or key),
            root_dir=col_dir,
            files_root=files_root,
            member_conversations=tuple(members),
            root_id="conversation",
            root_label=str(col.get("name") or key),
            state_root=None,
            mode="rw",
            is_linked=False,
            is_git=False,
            build_in_place=True,
        )
    if not pid:
        raise ValueError("Specify a project_id")
    try:
        conv_dir = workspace.directory(pid)
    except ValueError:
        if requested_scope == "conversation":
            raise
        # Auto-fallback: allow passing a Project Collection ID in project_id.
        return resolve_writing_target(workspace, collection_id=pid, scope="collection")
    meta_path = conv_dir / "project.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8")) if meta_path.is_file() else {}
    resolved_root = resolve_conversation_root(workspace, pid, root)
    return WritingTarget(
        scope="conversation",
        target_id=pid,
        name=str(meta.get("name") or pid),
        root_dir=conv_dir,
        files_root=resolved_root.base_dir,
        member_conversations=((pid, conv_dir),),
        root_id=resolved_root.root_id,
        root_label=resolved_root.label,
        state_root=resolved_root.state_root if resolved_root.is_linked else None,
        mode=resolved_root.mode,
        is_linked=resolved_root.is_linked,
        is_git=resolved_root.is_git,
        build_in_place=resolved_root.build_in_place,
        also_editing=resolved_root.also_editing,
    )


def _download_url(
    target: WritingTarget, rel_path: str, space: str, *, compiled: bool = False
) -> str:
    params: dict[str, str] = {"id": target.target_id, "path": rel_path}
    if target.scope == "conversation" and target.root_id != "conversation":
        params["root"] = target.root_id
    if compiled:
        params["compiled"] = "1"
    if space and space != "personal":
        params["workspace"] = space
    endpoint = "collection-download" if target.scope == "collection" else "file"
    return f"/api/workspace/{endpoint}?{urlencode(params)}"


def _pdf_page_url(
    target: WritingTarget,
    page: int,
    space: str,
    *,
    path: str | None = None,
    render_key: str | None = None,
    dpi: int | None = None,
) -> str:
    params: dict[str, str] = {"project_id": target.target_id, "page": str(page)}
    if target.scope == "collection":
        params["scope"] = "collection"
    elif target.root_id != "conversation":
        params["root"] = target.root_id
    if render_key:
        params["render_key"] = render_key
    elif path:
        params["path"] = path
    if dpi is not None and dpi != DEFAULT_RENDER_DPI:
        params["dpi"] = str(dpi)
    if space and space != "personal":
        params["workspace"] = space
    return f"/api/workspace/writing/pdf-page?{urlencode(params)}"


def _enrich_pages(
    target: WritingTarget,
    pages: list[dict[str, Any]],
    space: str,
    *,
    path: str | None = None,
    default_render_key: str | None = None,
    dpi: int | None = None,
) -> list[dict[str, Any]]:
    enriched: list[dict[str, Any]] = []
    for entry in pages or []:
        page_num = int(entry["page"])
        rkey = str(entry.get("render_key") or default_render_key or "").strip() or None
        enriched.append(
            dict(entry)
            | {
                "url": _pdf_page_url(
                    target, page_num, space, path=None if rkey else path, render_key=rkey, dpi=dpi
                )
            }
        )
    return enriched
