"""Linked host folder registry, path validation, root resolution, and git diff helpers.

A Simjecture Project (``collection``) can register named folders on the local
filesystem. Conversations attach a subset of those folders (read-write or
read-only, with at most one marked ``primary``), or ad-hoc paths when outside a
Project. Simjecture never writes its own caches, snapshots, or build scratch
inside a linked folder; all Simjecture state for linked folders lives under
``<runs_root>/.linked_state/<folder_hash>/``.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .linked_folder_fs import (
    CONVERSATION_ROOT_ID,
    DEFAULT_FILE_LIST_LIMIT,
    IGNORED_BUILD_SUFFIXES,
    IGNORED_DIR_NAMES,
    IGNORED_MULTI_SUFFIXES,
    MAX_FOLDER_LABEL_CHARS,
    MAX_FOLDER_PATH_CHARS,
    STUDY_ROOT_PREFIX,
    ResolvedRoot,
    deduplicate_label,
    enrich_folder_entry,
    is_folder_writable,
    is_git_repo,
    iter_workspace_files,
    linked_state_root,
    read_git_head_file,
    should_ignore_rel,
    slugify_folder_label,
    validate_folder_label,
    validate_linked_folder_path,
)

__all__ = [
    "CONVERSATION_ROOT_ID",
    "DEFAULT_FILE_LIST_LIMIT",
    "IGNORED_BUILD_SUFFIXES",
    "IGNORED_DIR_NAMES",
    "IGNORED_MULTI_SUFFIXES",
    "MAX_FOLDER_LABEL_CHARS",
    "MAX_FOLDER_PATH_CHARS",
    "STUDY_ROOT_PREFIX",
    "ResolvedRoot",
    "agent_folders_prompt",
    "conversation_attachments",
    "conversation_roots",
    "deduplicate_label",
    "enrich_folder_entry",
    "is_folder_writable",
    "is_git_repo",
    "iter_workspace_files",
    "linked_state_root",
    "read_git_head_file",
    "resolve_conversation_root",
    "should_ignore_rel",
    "slugify_folder_label",
    "study_roots_for_conversation",
    "validate_folder_label",
    "validate_linked_folder_path",
]


def _collection_folder_list(workspace: Any, collection_id: str | None) -> list[dict[str, Any]]:
    if not collection_id:
        return []
    try:
        col_path = workspace.collection_path(collection_id)
    except ValueError:
        return []
    record_file = col_path / "collection.json"
    if not record_file.is_file() or record_file.is_symlink():
        return []
    try:
        record = json.loads(record_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return [
        item
        for item in (record.get("folders") or [])
        if isinstance(item, dict) and item.get("id")
    ]


def _build_attachment_entry(
    fid: str, label: str, path_str: str, *, primary: bool, adhoc: bool
) -> dict[str, Any]:
    path_obj = Path(path_str) if path_str else None
    exists = bool(path_obj and not path_obj.is_symlink() and path_obj.is_dir())
    writable = is_folder_writable(path_obj) if exists and path_obj is not None else False
    mode = "rw" if writable else "ro"
    git = is_git_repo(path_obj) if exists and path_obj is not None else False
    return {
        "folder_id": fid,
        "label": label,
        "path": path_str,
        "mode": mode,
        "writable": writable,
        "primary": primary,
        "exists": exists,
        "is_git": git,
        "build_in_place": writable,
        "adhoc": adhoc,
    }


def _resolve_raw_attachments(workspace: Any, record: dict[str, Any]) -> list[dict[str, Any]]:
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
        seen_ids.add(fid)
        resolved.append(
            _build_attachment_entry(
                fid,
                str(entry.get("label") or fid),
                str(entry.get("path") or ""),
                primary=len(resolved) == 0,
                adhoc=False,
            )
        )
    # 2. Ad-hoc folders (used by conversations outside any Project).
    for raw in record.get("folder_attachments") or []:
        if not isinstance(raw, dict) or not (raw.get("adhoc") or raw.get("path")):
            continue
        fid = str(raw.get("folder_id") or "").strip()
        if not fid or fid == CONVERSATION_ROOT_ID or fid in seen_ids:
            continue
        seen_ids.add(fid)
        resolved.append(
            _build_attachment_entry(
                fid,
                str(raw.get("label") or fid),
                str(raw.get("path") or ""),
                primary=len(resolved) == 0,
                adhoc=True,
            )
        )
    return resolved


def conversation_attachments(workspace: Any, conv_id: str) -> list[dict[str, Any]]:
    """Return enriched attachments for ``conv_id`` including ``also_editing`` warnings."""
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


def study_roots_for_conversation(workspace: Any, conv_id: str) -> list[ResolvedRoot]:
    """Return read-only ``ResolvedRoot`` entries for autonomous studies owned by ``conv_id``."""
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
    workspace: Any, conv_id: str, root: str | None = None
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


def conversation_roots(workspace: Any, conv_id: str) -> list[ResolvedRoot]:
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
