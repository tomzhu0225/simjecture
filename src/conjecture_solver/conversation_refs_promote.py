"""Artifact promotion, provenance, back-links, and prompt formatting for @ references."""

from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path
from typing import Any

from .linked_folders import (
    CONVERSATION_ROOT_ID,
    STUDY_ROOT_PREFIX,
    ResolvedRoot,
    conversation_roots,
    resolve_conversation_root,
)
from .research_service import put
from .web.application import WebApplicationError
from .web.file_viewer import (
    _normalize_study_rel_path,
    is_visible_study_file,
    resolve_safe_file,
)
from .writing_engine import WRITING_STATE_DIR, resolve_writing_path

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


def _resolve_source_artifact_file(
    workspace: Any,
    source_project_id: str,
    source_path: str,
    source_root: str = CONVERSATION_ROOT_ID,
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


def _record_provenance(state_root: Path, entry: dict[str, Any]) -> None:
    if state_root.is_symlink():
        raise ValueError("State root cannot be a symlink")
    state_root.mkdir(parents=True, exist_ok=True)
    prov_path = state_root / PROVENANCE_FILE
    existing = _read_json(prov_path, default=[])
    records = list(existing) if isinstance(existing, list) else []
    records.append(entry)
    put(prov_path, records[-500:])


def _record_backlinks(
    workspace: Any, source_conv_id: str, turn_id: str, frozen_refs: list[dict[str, Any]]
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


def _resolve_promote_source(
    workspace: Any,
    source_project_id: str,
    source_path: str,
    source_root: str,
    expected_sha: str,
) -> tuple[Path, str, str, int, str]:
    """Validate source artifact size and optional expected SHA-256."""
    src_file, clean_src, clean_src_root = _resolve_source_artifact_file(
        workspace, source_project_id, source_path, source_root
    )
    src_size = src_file.stat().st_size
    if src_size > MAX_PROMOTE_BYTES:
        raise ValueError("Artifact exceeds 64 MiB promotion limit")
    actual_sha = _sha256_file(src_file)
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
    return src_file, clean_src, clean_src_root, src_size, actual_sha


def _resolve_promote_target(
    workspace: Any, project_id: str, req_target_root: str
) -> ResolvedRoot:
    """Resolve the destination root for an artifact promotion."""
    if req_target_root in {"", "primary_or_conversation"}:
        roots = conversation_roots(workspace, project_id)
        primary_rw = next(
            (r for r in roots if r.is_linked and r.primary and r.exists and r.mode == "rw"),
            None,
        )
        return primary_rw or resolve_conversation_root(
            workspace, project_id, CONVERSATION_ROOT_ID
        )
    return resolve_conversation_root(workspace, project_id, req_target_root)


def _write_promoted_artifact(
    workspace: Any,
    source_project_id: str,
    src_file: Path,
    clean_src: str,
    clean_src_root: str,
    src_size: int,
    actual_sha: str,
    target: ResolvedRoot,
    raw_target_path: str,
    overwrite: bool,
) -> dict[str, Any]:
    """Perform conflict check, atomic copy, and out-of-tree provenance recording."""
    if target.mode != "rw":
        raise WebApplicationError(
            f"Folder '{target.label}' is attached read-only", status=403
        )
    dest_file, clean_target = resolve_writing_path(
        target.base_dir, raw_target_path, must_exist=False
    )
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
