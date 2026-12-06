"""Cross-conversation @ references and verified artifact promotion.

Provides:
- Candidate discovery (same-project/recent conversations, artifacts with SHA-256, saved versions)
- Frozen turn reference snapshotting (``turns/<ts>/conversation_refs.json``) and prompt formatting
- Bidirectional ``referenced_by`` back-links
- Verified artifact promotion (SHA-256 check, 409 conflict, 403 OS-RO, out-of-tree provenance)
"""

from __future__ import annotations

import hashlib
import json
import re
import time
import uuid
from pathlib import Path
from typing import Any

from .linked_folders import (
    CONVERSATION_ROOT_ID,
    STUDY_ROOT_PREFIX,
    conversation_roots,
    iter_workspace_files,
    resolve_conversation_root,
)
from .research_service import put
from .web.application import WebApplicationError
from .web.file_viewer import (
    _normalize_study_rel_path,
    file_category,
    is_visible_study_file,
    resolve_safe_file,
)
from .writing_engine import (
    WRITING_STATE_DIR,
    list_snapshots,
    resolve_writing_path,
)

MAX_REFS_PER_TURN = 8
MAX_CANDIDATE_CONVERSATIONS = 40
MAX_CANDIDATE_ARTIFACTS = 60
MAX_CANDIDATE_VERSIONS = 40
MAX_PROMOTE_BYTES = 64 * 1024 * 1024
MAX_BACKLINKS = 50
PROVENANCE_FILE = "provenance.json"


def _read_json(path: Path, default: Any = None) -> Any:
    if path.is_symlink() or not path.is_file():
        return {} if default is None else default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {} if default is None else default


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _canonical_sha256(payload: Any) -> str:
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode(
        "utf-8"
    )
    return hashlib.sha256(raw).hexdigest()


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


def _resolve_source_artifact_file(
    workspace, source_project_id: str, source_path: str, source_root: str = CONVERSATION_ROOT_ID
) -> tuple[Path, str, str]:
    """Validate and resolve an artifact inside ``source_project_id`` (zero traversal/symlinks)."""
    conv_dir = workspace.directory(source_project_id)
    clean_root = (source_root or "").strip() or CONVERSATION_ROOT_ID
    if clean_root == CONVERSATION_ROOT_ID:
        resolved, clean_rel = resolve_safe_file(conv_dir / "files", source_path)
        return resolved, clean_rel, CONVERSATION_ROOT_ID
    if clean_root.startswith("simulation:"):
        from .web.jobs import read as read_job
        from .web.jobs import resolve as resolve_job

        sim_id = clean_root.removeprefix("simulation:")
        job_dir = resolve_job(conv_dir, sim_id)
        req = read_job(job_dir / "request.json")
        base = conv_dir / "files" if req.get("kind") == "command" else job_dir / "workspace"
        resolved, clean_rel = resolve_safe_file(base, source_path)
        return resolved, clean_rel, clean_root
    rr = resolve_conversation_root(workspace, source_project_id, clean_root)
    if rr.root_id.startswith(STUDY_ROOT_PREFIX):
        if not isinstance(source_path, str) or not source_path.strip() or "\x00" in source_path:
            raise ValueError("Specify a valid relative file path")
        if not is_visible_study_file(_normalize_study_rel_path(source_path)):
            raise ValueError("File is not accessible in study files")
    resolved, clean_rel = resolve_safe_file(rr.base_dir, source_path)
    if rr.root_id.startswith(STUDY_ROOT_PREFIX) and not is_visible_study_file(clean_rel):
        raise ValueError("File is not accessible in study files")
    return resolved, clean_rel, rr.root_id


def list_ref_candidates(workspace, project_id: str, query: str = "") -> dict[str, Any]:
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

    # Collect saved versions from current conversation first (conversation + linked roots)
    seen_ver_keys: set[tuple[str, str, str]] = set()

    def _collect_versions_for(cid: str, title: str):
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

    _collect_versions_for(project_id, str(current_rec.get("name") or project_id))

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
        _collect_versions_for(cid, title)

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


def freeze_conversation_refs(
    workspace,
    project_id: str,
    turn_dir: Path,
    raw_refs: list[dict[str, Any]] | None,
) -> list[dict[str, Any]]:
    """Freeze verified snapshots of ``@`` references into ``turn_dir/conversation_refs.json``."""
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
        elif kind == "btw":
            req_turn = str(item.get("turn") or "").strip() or None
            raw_idx = item.get("message_index")
            msg_idx = (
                raw_idx if isinstance(raw_idx, int) and not isinstance(raw_idx, bool) else None
            )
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
        else:  # version
            snap_name = str(item.get("snapshot_name") or "").strip()
            src_root = str(item.get("root") or CONVERSATION_ROOT_ID).strip()
            if not snap_name:
                raise ValueError("Version reference requires snapshot_name")
            rr = resolve_conversation_root(workspace, src_id, src_root)
            snaps = list_snapshots(
                rr.base_dir, state_root=rr.state_root if rr.is_linked else None
            )
            match = next((s for s in snaps if s["name"] == snap_name), None)
            entry.update(
                root=rr.root_id,
                snapshot_name=snap_name,
                missing=match is None,
                file_count=match["file_count"] if match else 0,
            )
            if not entry["label"]:
                entry["label"] = f"{src_title}@{snap_name}"
        entry["snapshot_sha256"] = _canonical_sha256(entry)
        frozen.append(entry)
    put(turn_dir / "conversation_refs.json", {"schema_version": 1, "refs": frozen})
    _record_backlinks(workspace, project_id, turn_dir.name, frozen)
    return frozen


def _record_backlinks(
    workspace, source_conv_id: str, turn_id: str, frozen_refs: list[dict[str, Any]]
) -> None:
    """Record bidirectional ``referenced_by`` back-links on referenced conversations."""
    src_rec = _read_json(workspace.directory(source_conv_id) / "project.json")
    src_title = str(src_rec.get("name") or source_conv_id)
    now = time.time()
    grouped: dict[str, list[dict[str, Any]]] = {}
    for ref in frozen_refs:
        target_id = str(ref.get("source_project_id") or "")
        if not target_id or target_id == source_conv_id:
            continue
        grouped.setdefault(target_id, []).append(ref)
    for target_id, refs in grouped.items():
        try:
            t_dir = workspace.directory(target_id)
        except ValueError:
            continue
        rec_path = t_dir / "project.json"
        rec = _read_json(rec_path)
        if not rec:
            continue
        existing = list(rec.get("referenced_by") or [])
        seen = {
            (
                str(b.get("project_id")),
                str(b.get("turn_id")),
                str(b.get("kind")),
                str(b.get("label")),
            )
            for b in existing
            if isinstance(b, dict)
        }
        changed = False
        for ref in refs:
            key = (source_conv_id, turn_id, str(ref["kind"]), str(ref["label"]))
            if key in seen:
                continue
            seen.add(key)
            existing.append(
                {
                    "project_id": source_conv_id,
                    "title": src_title,
                    "turn_id": turn_id,
                    "kind": ref["kind"],
                    "label": ref["label"],
                    "created_at": now,
                }
            )
            changed = True
        if changed:
            rec["referenced_by"] = existing[-MAX_BACKLINKS:]
            put(rec_path, rec)


def format_conversation_refs_prompt(frozen_refs: list[dict[str, Any]]) -> str:
    """Format verified frozen references compactly for the agent prompt (no full transcripts)."""
    if not frozen_refs:
        return ""
    lines = ["\nREFERENCED CONVERSATIONS & ARTIFACTS (frozen verified context snapshots):"]
    for ref in frozen_refs:
        kind = ref.get("kind", "conversation")
        sha_short = str(ref.get("snapshot_sha256") or "")[:12]
        if ref.get("missing"):
            lines.append(
                f"- [{kind}] {ref.get('label')} (source={ref.get('source_project_id')}, MISSING)"
            )
            continue
        if kind == "conversation":
            lines.append(
                f"- [conversation] \"{ref.get('source_title')}\" "
                f"(id={ref.get('source_project_id')}, snapshot={sha_short})"
            )
            if ref.get("summary_excerpt"):
                lines.append(f"  Summary: {ref['summary_excerpt']}")
            for art in (ref.get("artifacts") or [])[:8]:
                a_sha = str(art.get("sha256") or "")[:12]
                lines.append(
                    f"  * artifact: {art['path']} (root={art['root']}, "
                    f"{art['bytes']} B, sha256={a_sha})"
                )
        elif kind == "artifact":
            a_sha = str(ref.get("sha256") or "")[:16]
            lines.append(
                f"- [artifact] {ref.get('path')} from \"{ref.get('source_title')}\" "
                f"(id={ref.get('source_project_id')}, root={ref.get('root')}, "
                f"{ref.get('bytes', 0)} B, sha256={a_sha})"
            )
        elif kind == "btw":
            lines.append(
                f"- [side-chat] \"{ref.get('source_title')}\" "
                f"(id={ref.get('source_project_id')}, snapshot={sha_short})"
            )
            body = str(ref.get("reply_excerpt") or ref.get("excerpt") or "").strip()
            if body:
                lines.append(f"  Side-chat reply: {body}")
            for art in (ref.get("artifacts") or [])[:8]:
                a_sha = str(art.get("sha256") or "")[:12]
                lines.append(
                    f"  * artifact: {art['path']} (root={art['root']}, "
                    f"{art['bytes']} B, sha256={a_sha})"
                )
        else:
            lines.append(
                f"- [version] snapshot \"{ref.get('snapshot_name')}\" from "
                f"\"{ref.get('source_title')}\" (id={ref.get('source_project_id')}, "
                f"root={ref.get('root')}, files={ref.get('file_count', 0)})"
            )
    lines.append(
        "Use verified artifacts and SHA-256 hashes above; promote figures into the active folder "
        "before citing them in manuscripts. Prior conversation summaries are context, not proof."
    )
    return "\n".join(lines) + "\n"


def _record_provenance(state_root: Path, entry: dict[str, Any]) -> None:
    if state_root.is_symlink():
        raise ValueError("State root cannot be a symlink")
    state_root.mkdir(parents=True, exist_ok=True)
    prov_path = state_root / PROVENANCE_FILE
    existing = _read_json(prov_path, default=[])
    records = list(existing) if isinstance(existing, list) else []
    records.append(entry)
    put(prov_path, records[-500:])


def promote_referenced_artifact(workspace, payload: dict[str, Any]) -> dict[str, Any]:
    """Copy a verified artifact from another conversation into this conversation's target root."""
    project_id = str(payload.get("project_id") or payload.get("id") or "").strip()
    source_project_id = str(payload.get("source_project_id") or "").strip()
    source_path = str(payload.get("source_path") or "").strip()
    source_root = str(payload.get("source_root") or CONVERSATION_ROOT_ID).strip()
    if not project_id or not source_project_id or not source_path:
        raise ValueError("Specify project_id, source_project_id, and source_path")

    src_file, clean_src, clean_src_root = _resolve_source_artifact_file(
        workspace, source_project_id, source_path, source_root
    )
    src_size = src_file.stat().st_size
    if src_size > MAX_PROMOTE_BYTES:
        raise ValueError("Artifact exceeds 64 MiB promotion limit")
    actual_sha = _sha256_file(src_file)
    expected_sha = str(payload.get("expected_sha256") or "").strip()
    if expected_sha and actual_sha != expected_sha:
        raise WebApplicationError(
            "conflict",
            status=409,
            payload={
                "error": "conflict",
                "reason": "source_sha256_mismatch",
                "expected_sha256": expected_sha,
                "current_sha256": actual_sha,
            },
        )

    req_target_root = str(payload.get("target_root") or "primary_or_conversation").strip()
    if req_target_root in {"", "primary_or_conversation"}:
        roots = conversation_roots(workspace, project_id)
        primary_rw = next(
            (r for r in roots if r.is_linked and r.primary and r.exists and r.mode == "rw"),
            None,
        )
        target = primary_rw or resolve_conversation_root(
            workspace, project_id, CONVERSATION_ROOT_ID
        )
    else:
        target = resolve_conversation_root(workspace, project_id, req_target_root)

    if target.mode != "rw":
        raise WebApplicationError(
            f"Folder '{target.label}' is attached read-only", status=403
        )

    raw_target_path = str(payload.get("target_path") or "").strip() or f"figures/{src_file.name}"
    dest_file, clean_target = resolve_writing_path(
        target.base_dir, raw_target_path, must_exist=False
    )
    overwrite = bool(payload.get("overwrite", False))
    if dest_file.exists() and not overwrite:
        existing_sha = _sha256_file(dest_file)
        if existing_sha != actual_sha:
            raise WebApplicationError(
                "conflict",
                status=409,
                payload={
                    "error": "conflict",
                    "reason": "target_exists",
                    "target_path": clean_target,
                    "current_sha256": existing_sha,
                    "current_mtime": dest_file.stat().st_mtime,
                },
            )

    raw_bytes = src_file.read_bytes()
    dest_file.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest_file.with_name(f".{dest_file.name}.{time.time_ns()}.tmp")
    try:
        tmp.write_bytes(raw_bytes)
        tmp.replace(dest_file)
    finally:
        tmp.unlink(missing_ok=True)

    src_rec = _read_json(workspace.directory(source_project_id) / "project.json")
    src_title = str(src_rec.get("name") or source_project_id)
    provenance = {
        "target_path": clean_target,
        "sha256": actual_sha,
        "bytes": src_size,
        "source_project_id": source_project_id,
        "source_title": src_title,
        "source_path": clean_src,
        "source_root": clean_src_root,
        "promoted_at": time.time(),
    }
    state_root = (
        target.state_root
        if target.is_linked
        else (target.base_dir / WRITING_STATE_DIR)
    )
    _record_provenance(state_root, provenance)
    return {
        "promoted": True,
        "target_root": target.root_id,
        "target_root_label": target.label,
        "target_path": clean_target,
        "sha256": actual_sha,
        "bytes": src_size,
        "provenance": provenance,
    }

