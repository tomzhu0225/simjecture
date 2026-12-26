"""Cross-conversation @ references and verified artifact promotion.

Provides:
- Candidate discovery (same-project/recent conversations, artifacts with SHA-256, saved versions)
- Frozen turn reference snapshotting (``turns/<ts>/conversation_refs.json``) and prompt formatting
- Bidirectional ``referenced_by`` back-links
- Verified artifact promotion (SHA-256 check, 409 conflict, 403 OS-RO, out-of-tree provenance)
"""

from __future__ import annotations

import json
import re
import time
import uuid
from pathlib import Path
from typing import Any

from .conversation_refs_promote import (
    MAX_BACKLINKS,
    MAX_PROMOTE_BYTES,
    PROVENANCE_FILE,
    _canonical_sha256,
    _read_json,
    _record_backlinks,
    _resolve_promote_source,
    _resolve_promote_target,
    _resolve_source_artifact_file,
    _sha256_file,
    _write_promoted_artifact,
    format_conversation_refs_prompt,
)
from .linked_folders import (
    CONVERSATION_ROOT_ID,
    conversation_roots,
    iter_workspace_files,
    resolve_conversation_root,
)
from .research_service import put
from .web.application import WebApplicationError
from .web.file_viewer import file_category
from .writing_engine import list_snapshots

MAX_REFS_PER_TURN = 8
MAX_CANDIDATE_CONVERSATIONS = 40
MAX_CANDIDATE_ARTIFACTS = 60
MAX_CANDIDATE_VERSIONS = 40

__all__ = [
    "MAX_BACKLINKS",
    "MAX_CANDIDATE_ARTIFACTS",
    "MAX_CANDIDATE_CONVERSATIONS",
    "MAX_CANDIDATE_VERSIONS",
    "MAX_PROMOTE_BYTES",
    "MAX_REFS_PER_TURN",
    "PROVENANCE_FILE",
    "format_conversation_refs_prompt",
    "freeze_conversation_refs",
    "list_ref_candidates",
    "promote_referenced_artifact",
    "resolve_conversation_refs",
]


def _latest_turn_excerpts(conv_dir: Path) -> tuple[str, str]:
    """Return ``(summary_preview, latest_reply_excerpt)`` without loading full transcripts."""
    turns_dir = conv_dir / "turns"
    if not turns_dir.is_dir() or turns_dir.is_symlink():
        return "", ""
    latest_reply = ""
    latest_user = ""
    for turn in sorted(turns_dir.iterdir(), reverse=True):
        if not turn.is_dir() or turn.is_symlink():
            continue
        req = _read_json(turn / "request.json")
        if not latest_user and isinstance(req, dict) and req.get("message"):
            latest_user = str(req["message"]).strip()
        events_path = turn / "events.jsonl"
        if not latest_reply and events_path.is_file() and not events_path.is_symlink():
            try:
                raw_lines = events_path.read_text(encoding="utf-8", errors="replace").splitlines()
                for line in reversed(raw_lines):
                    if not line.strip():
                        continue
                    ev = json.loads(line)
                    if ev.get("type") == "result" and ev.get("result"):
                        latest_reply = str(ev["result"]).strip()
                        break
            except (OSError, ValueError):
                pass
        if latest_reply and latest_user:
            break
    summary_src = latest_reply or latest_user
    summary = re.sub(r"\s+", " ", summary_src).strip()[:240]
    return summary, latest_reply[:1200]


def _scan_conversation_artifacts(
    conv_dir: Path,
    source_project_id: str,
    source_title: str,
    *,
    limit: int = 24,
) -> list[dict[str, Any]]:
    """Scan ``files/`` and simulation workspaces of one conversation (strictly symlink-safe)."""
    found: list[dict[str, Any]] = []
    files_dir = conv_dir / "files"
    for path, rel in iter_workspace_files(files_dir, limit=limit, ignore_build_artifacts=False):
        try:
            stat = path.stat()
        except OSError:
            continue
        sha = _sha256_file(path) if stat.st_size <= 32 * 1024 * 1024 else None
        found.append(
            {
                "kind": "artifact",
                "source_project_id": source_project_id,
                "source_title": source_title,
                "path": rel.as_posix(),
                "root": CONVERSATION_ROOT_ID,
                "category": file_category(path.suffix),
                "bytes": stat.st_size,
                "mtime": stat.st_mtime,
                "sha256": sha,
            }
        )
    sims_dir = conv_dir / "simulations"
    if len(found) < limit and sims_dir.is_dir() and not sims_dir.is_symlink():
        for sim_dir in sorted(sims_dir.iterdir(), reverse=True):
            if len(found) >= limit:
                break
            if sim_dir.is_symlink() or not (sim_dir / "request.json").is_file():
                continue
            req = _read_json(sim_dir / "request.json")
            if req.get("kind") == "command":
                continue
            sim_work = sim_dir / "workspace"
            rem = limit - len(found)
            for path, rel in iter_workspace_files(sim_work, limit=rem, ignore_build_artifacts=True):
                try:
                    stat = path.stat()
                except OSError:
                    continue
                sha = _sha256_file(path) if stat.st_size <= 32 * 1024 * 1024 else None
                found.append(
                    {
                        "kind": "artifact",
                        "source_project_id": source_project_id,
                        "source_title": source_title,
                        "path": rel.as_posix(),
                        "root": f"simulation:{sim_dir.name}",
                        "category": file_category(path.suffix),
                        "bytes": stat.st_size,
                        "mtime": stat.st_mtime,
                        "sha256": sha,
                    }
                )
    found.sort(key=lambda item: float(item.get("mtime") or 0.0), reverse=True)
    return found[:limit]


def _collect_version_candidates(
    workspace: Any,
    cid: str,
    title: str,
    needle: str,
    versions: list[dict[str, Any]],
    seen_ver_keys: set[tuple[str, str, str]],
) -> None:
    if len(versions) >= MAX_CANDIDATE_VERSIONS:
        return
    try:
        roots = conversation_roots(workspace, cid)
    except ValueError:
        return
    for rr in roots:
        if not rr.exists or len(versions) >= MAX_CANDIDATE_VERSIONS:
            continue
        snaps = list_snapshots(
            rr.base_dir, state_root=rr.state_root if rr.is_linked else None
        )
        for snap in snaps:
            key = (cid, rr.root_id, snap["name"])
            if key in seen_ver_keys:
                continue
            if needle and needle not in f"{title} {rr.label} {snap['name']}".lower():
                continue
            seen_ver_keys.add(key)
            versions.append(
                {
                    "kind": "version",
                    "source_project_id": cid,
                    "source_title": title,
                    "root": rr.root_id,
                    "snapshot_name": snap["name"],
                    "created_at": snap["created_at"],
                    "file_count": snap["file_count"],
                }
            )
            if len(versions) >= MAX_CANDIDATE_VERSIONS:
                break


def list_ref_candidates(workspace: Any, project_id: str, query: str = "") -> dict[str, Any]:
    """Return autocomplete candidates: sibling/recent conversations, artifacts, and versions."""
    current_dir = workspace.directory(project_id)
    current_rec = _read_json(current_dir / "project.json")
    current_col = current_rec.get("collection")
    needle = (query or "").strip().lower()

    all_projects = workspace.projects()
    others = [p for p in all_projects if p.get("id") and p.get("id") != project_id]
    others.sort(
        key=lambda p: (
            not (bool(current_col) and p.get("collection") == current_col),
            -float(p.get("updated_at") or 0.0),
        )
    )

    conversations: list[dict[str, Any]] = []
    artifacts: list[dict[str, Any]] = []
    versions: list[dict[str, Any]] = []
    seen_ver_keys: set[tuple[str, str, str]] = set()

    _collect_version_candidates(
        workspace,
        project_id,
        str(current_rec.get("name") or project_id),
        needle,
        versions,
        seen_ver_keys,
    )

    for proj in others[:MAX_CANDIDATE_CONVERSATIONS]:
        cid = str(proj["id"])
        title = str(proj.get("name") or cid)
        col_id = proj.get("collection")
        same_proj = bool(current_col) and col_id == current_col
        cdir = workspace.directory(cid)
        summary_preview, _ = _latest_turn_excerpts(cdir)
        c_artifacts = _scan_conversation_artifacts(cdir, cid, title, limit=16)
        if not needle or needle in f"{title} {summary_preview}".lower():
            conversations.append(
                {
                    "kind": "conversation",
                    "source_project_id": cid,
                    "title": title,
                    "collection_id": col_id,
                    "same_project": same_proj,
                    "updated_at": float(proj.get("updated_at") or 0.0),
                    "summary_preview": summary_preview,
                    "artifact_count": len(c_artifacts),
                }
            )
        for art in c_artifacts:
            if len(artifacts) >= MAX_CANDIDATE_ARTIFACTS:
                break
            if needle and needle not in f"{title} {art['path']}".lower():
                continue
            artifacts.append({k: v for k, v in art.items() if k != "mtime"})
        _collect_version_candidates(workspace, cid, title, needle, versions, seen_ver_keys)

    return {
        "conversations": conversations[:MAX_CANDIDATE_CONVERSATIONS],
        "artifacts": artifacts[:MAX_CANDIDATE_ARTIFACTS],
        "versions": versions[:MAX_CANDIDATE_VERSIONS],
    }


def _resolve_btw_reply(
    src_dir: Path,
    *,
    turn_id: str | None = None,
    message_index: int | None = None,
) -> tuple[str, str | None]:
    """Return ``(reply_text, resolved_turn_id)`` from a side chat's verified turn logs."""
    turns_dir = src_dir / "turns"
    if not turns_dir.is_dir() or turns_dir.is_symlink():
        return "", None
    turns: list[tuple[str, str, str]] = []
    for turn in sorted(turns_dir.iterdir()):
        if not turn.is_dir() or turn.is_symlink():
            continue
        req = _read_json(turn / "request.json")
        if not isinstance(req, dict) or not req:
            continue
        user_msg = str(req.get("message") or "").strip()
        reply_text = ""
        events_path = turn / "events.jsonl"
        if events_path.is_file() and not events_path.is_symlink():
            try:
                raw_lines = events_path.read_text(encoding="utf-8", errors="replace").splitlines()
            except OSError:
                raw_lines = []
            for line in reversed(raw_lines):
                if not line.strip():
                    continue
                try:
                    ev = json.loads(line)
                except ValueError:
                    continue
                if ev.get("type") == "result" and ev.get("result"):
                    reply_text = str(ev["result"]).strip()
                    break
        turns.append((turn.name, user_msg, reply_text))
    if turn_id:
        clean_turn = str(turn_id).strip()
        for t_name, _, reply in turns:
            if t_name == clean_turn:
                return reply, t_name
    if isinstance(message_index, int) and message_index >= 0:
        flat: list[tuple[str, str]] = []
        for t_name, user_msg, reply in turns:
            flat.append((t_name, user_msg))
            flat.append((t_name, reply))
        if message_index < len(flat):
            t_name, text = flat[message_index]
            return text, t_name
    for t_name, _, reply in reversed(turns):
        if reply:
            return reply, t_name
    return "", None


def _populate_artifact_ref(
    workspace: Any,
    entry: dict[str, Any],
    item: dict[str, Any],
    src_id: str,
    src_title: str,
) -> None:
    src_path = str(item.get("path") or "").strip()
    src_root = str(item.get("root") or CONVERSATION_ROOT_ID).strip()
    if not src_path:
        raise ValueError("Artifact reference requires path")
    try:
        resolved, clean_path, clean_root = _resolve_source_artifact_file(
            workspace, src_id, src_path, src_root
        )
        stat = resolved.stat()
        sha = _sha256_file(resolved) if stat.st_size <= 32 * 1024 * 1024 else None
        cat = file_category(resolved.suffix)
        entry.update(
            path=clean_path,
            root=clean_root,
            bytes=stat.st_size,
            sha256=sha,
            category=cat,
            artifacts=[
                {
                    "path": clean_path,
                    "root": clean_root,
                    "bytes": stat.st_size,
                    "sha256": sha,
                    "category": cat,
                }
            ],
        )
        if not entry["label"]:
            entry["label"] = f"{src_title} / {clean_path}"
    except ValueError as err:
        if "missing" in str(err).lower() or "not found" in str(err).lower():
            entry.update(path=src_path, root=src_root, missing=True)
            if not entry["label"]:
                entry["label"] = f"{src_title} / {src_path}"
        else:
            raise


def _populate_btw_ref(
    entry: dict[str, Any],
    item: dict[str, Any],
    src_dir: Path,
    src_id: str,
    src_title: str,
    latest_reply: str,
) -> None:
    req_turn = str(item.get("turn") or "").strip() or None
    raw_idx = item.get("message_index")
    msg_idx = raw_idx if isinstance(raw_idx, int) and not isinstance(raw_idx, bool) else None
    verified_reply, resolved_turn = _resolve_btw_reply(
        src_dir, turn_id=req_turn, message_index=msg_idx
    )
    fallback_excerpt = str(item.get("excerpt") or "").strip()
    reply_body = (verified_reply or latest_reply or fallback_excerpt)[:2400]
    short_preview = re.sub(r"\s+", " ", reply_body).strip()[:240]
    arts = _scan_conversation_artifacts(src_dir, src_id, src_title, limit=12)
    entry.update(
        reply_excerpt=reply_body,
        excerpt=short_preview,
        turn=resolved_turn or req_turn,
        message_index=msg_idx,
        artifacts=[
            {k: a[k] for k in ("path", "root", "bytes", "sha256", "category")}
            for a in arts
        ],
    )
    if not entry["label"]:
        entry["label"] = f"Side chat: {src_title}"


def _populate_version_ref(
    workspace: Any,
    entry: dict[str, Any],
    item: dict[str, Any],
    src_id: str,
    src_title: str,
) -> None:
    snap_name = str(item.get("snapshot_name") or "").strip()
    src_root = str(item.get("root") or CONVERSATION_ROOT_ID).strip()
    if not snap_name:
        raise ValueError("Version reference requires snapshot_name")
    rr = resolve_conversation_root(workspace, src_id, src_root)
    snaps = list_snapshots(rr.base_dir, state_root=rr.state_root if rr.is_linked else None)
    match = next((s for s in snaps if s["name"] == snap_name), None)
    entry.update(
        root=rr.root_id,
        snapshot_name=snap_name,
        missing=match is None,
        file_count=match["file_count"] if match else 0,
    )
    if not entry["label"]:
        entry["label"] = f"{src_title}@{snap_name}"


def freeze_conversation_refs(
    workspace: Any,
    project_id: str,
    turn_dir: Path,
    raw_refs: list[dict[str, Any]] | None,
    *,
    append: bool = False,
) -> list[dict[str, Any]]:
    """Freeze verified snapshots of ``@`` references into ``turn_dir/conversation_refs.json``."""
    if not raw_refs:
        return []
    path = turn_dir / "conversation_refs.json"
    prior = _read_json(path).get("refs", []) if append else []
    frozen = resolve_conversation_refs(workspace, raw_refs)
    if len(prior) + len(frozen) > MAX_REFS_PER_TURN:
        raise ValueError("Too many references for the current turn. Queue a follow-up instead.")
    put(path, {"schema_version": 1, "refs": prior + frozen})
    _record_backlinks(workspace, project_id, turn_dir.name, frozen)
    return frozen


def resolve_conversation_refs(
    workspace: Any, raw_refs: list[dict[str, Any]] | None
) -> list[dict[str, Any]]:
    """Resolve selections without recording backlinks for unsent or cancelled messages."""
    if not raw_refs:
        return []
    if not isinstance(raw_refs, list) or len(raw_refs) > MAX_REFS_PER_TURN:
        raise ValueError(f"Choose at most {MAX_REFS_PER_TURN} conversation references")
    now = time.time()
    frozen: list[dict[str, Any]] = []
    for idx, item in enumerate(raw_refs):
        if not isinstance(item, dict):
            raise ValueError("Invalid conversation reference")
        kind = str(item.get("kind") or "conversation").strip().lower()
        if kind not in {"conversation", "artifact", "version", "btw"}:
            raise ValueError(f"Unsupported reference kind: {kind}")
        src_id = str(item.get("source_project_id") or "").strip()
        if not src_id:
            raise ValueError("Reference requires source_project_id")
        src_dir = workspace.directory(src_id)
        src_rec = _read_json(src_dir / "project.json")
        src_title = str(src_rec.get("name") or src_id)
        summary_excerpt, latest_reply = _latest_turn_excerpts(src_dir)
        entry: dict[str, Any] = {
            "ref_id": f"ref-{idx + 1}-{uuid.uuid4().hex[:8]}",
            "kind": kind,
            "source_project_id": src_id,
            "source_title": src_title,
            "label": str(item.get("label") or "").strip()[:160],
            "captured_at": now,
            "summary_excerpt": summary_excerpt,
            "latest_reply_excerpt": latest_reply,
            "artifacts": [],
            "missing": False,
        }
        if kind == "conversation":
            if not entry["label"]:
                entry["label"] = src_title
            arts = _scan_conversation_artifacts(src_dir, src_id, src_title, limit=12)
            entry["artifacts"] = [
                {k: a[k] for k in ("path", "root", "bytes", "sha256", "category")}
                for a in arts
            ]
        elif kind == "artifact":
            _populate_artifact_ref(workspace, entry, item, src_id, src_title)
        elif kind == "btw":
            _populate_btw_ref(entry, item, src_dir, src_id, src_title, latest_reply)
        else:
            _populate_version_ref(workspace, entry, item, src_id, src_title)
        entry["snapshot_sha256"] = _canonical_sha256(entry)
        frozen.append(entry)
    return frozen


def promote_referenced_artifact(workspace: Any, payload: dict[str, Any]) -> dict[str, Any]:
    """Copy a verified artifact from another conversation into this conversation's target root."""
    project_id = str(payload.get("project_id") or payload.get("id") or "").strip()
    source_project_id = str(payload.get("source_project_id") or "").strip()
    source_path = str(payload.get("source_path") or "").strip()
    source_root = str(payload.get("source_root") or CONVERSATION_ROOT_ID).strip()
    if not project_id or not source_project_id or not source_path:
        raise ValueError("Specify project_id, source_project_id, and source_path")
    expected_sha = str(payload.get("expected_sha256") or "").strip()
    src_file, clean_src, clean_src_root, src_size, actual_sha = _resolve_promote_source(
        workspace, source_project_id, source_path, source_root, expected_sha
    )
    req_target_root = str(payload.get("target_root") or "primary_or_conversation").strip()
    target = _resolve_promote_target(workspace, project_id, req_target_root)
    if target.mode != "rw":
        raise WebApplicationError(
            f"Folder '{target.label}' is attached read-only", status=403
        )
    raw_target_path = str(payload.get("target_path") or "").strip() or f"figures/{src_file.name}"
    overwrite = bool(payload.get("overwrite", False))
    return _write_promoted_artifact(
        workspace,
        source_project_id,
        src_file,
        clean_src,
        clean_src_root,
        src_size,
        actual_sha,
        target,
        raw_target_path,
        overwrite,
    )
