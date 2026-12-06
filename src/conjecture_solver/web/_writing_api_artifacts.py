"""Artifact discovery, provenance logging, and insertion for ``writing_api``."""

from __future__ import annotations

import json
import re
import shutil
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

from ..writing_engine import FIGURE_SUFFIXES, WRITING_STATE_DIR, resolve_writing_path
from ._writing_api_target import (
    WritingTarget,
    _require_writable,
    _sha256_file,
    resolve_writing_target,
)

ARTIFACT_CANDIDATE_SUFFIXES = FIGURE_SUFFIXES | frozenset({".csv", ".tsv", ".json", ".txt", ".md"})
MAX_DISCOVERED_ARTIFACTS = 150
PROVENANCE_FILENAME = "artifact_provenance.json"
_SAFE_LABEL_RE = re.compile(r"[^a-zA-Z0-9]+")


def _scan_artifact_dir(
    root: Path,
    *,
    source_kind: str,
    source_id: str,
    source_label: str,
    conv_id: str,
    space: str,
    remaining: int,
    rel_prefix: str = "",
) -> list[dict[str, Any]]:
    if remaining <= 0 or not root.is_dir() or root.is_symlink():
        return []
    resolved_root = root.resolve()
    found: list[dict[str, Any]] = []
    for path in sorted(root.rglob("*")):
        if len(found) >= remaining:
            break
        rel = path.relative_to(root)
        if (
            path.is_symlink()
            or any(part.startswith(".") for part in rel.parts)
            or not path.is_file()
        ):
            continue
        suffix = path.suffix.lower()
        if suffix not in ARTIFACT_CANDIDATE_SUFFIXES:
            continue
        try:
            if not path.resolve().is_relative_to(resolved_root):
                continue
            stat = path.stat()
        except OSError:
            continue
        rel_str = f"{rel_prefix}/{rel.as_posix()}" if rel_prefix else rel.as_posix()
        preview_url = None
        if suffix in {".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg"}:
            params: dict[str, str] = {"id": conv_id, "path": rel.as_posix()}
            if space and space != "personal":
                params["workspace"] = space
            if source_kind == "simulation":
                params["simulation"] = source_id
                params["preview"] = "1"
                preview_url = f"/api/workspace/simulation-file?{urlencode(params)}"
            elif source_kind == "file":
                preview_url = f"/api/workspace/preview?{urlencode(params)}"
        found.append(
            {
                "id": f"{source_kind}:{conv_id}:{source_id}:{rel_str}",
                "source_kind": source_kind,
                "source_id": source_id,
                "source_label": source_label,
                "conversation_id": conv_id,
                "path": rel_str,
                "name": path.name,
                "bytes": stat.st_size,
                "mtime": stat.st_mtime,
                "is_figure": suffix in FIGURE_SUFFIXES,
                "preview_url": preview_url,
            }
        )
    return found


def _discover_artifacts(target: WritingTarget, space: str) -> list[dict[str, Any]]:
    artifacts: list[dict[str, Any]] = []
    for conv_id, conv_dir in target.member_conversations:
        # 1. Interactive simulations
        sims_dir = conv_dir / "simulations"
        if sims_dir.is_dir() and not sims_dir.is_symlink():
            for sim_dir in sorted(sims_dir.iterdir(), reverse=True):
                if len(artifacts) >= MAX_DISCOVERED_ARTIFACTS:
                    break
                if sim_dir.is_symlink() or not (sim_dir / "request.json").is_file():
                    continue
                try:
                    req = json.loads((sim_dir / "request.json").read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    req = {}
                if req.get("kind") == "command":
                    continue
                artifacts.extend(
                    _scan_artifact_dir(
                        sim_dir / "workspace",
                        source_kind="simulation",
                        source_id=sim_dir.name,
                        source_label=str(req.get("name") or sim_dir.name),
                        conv_id=conv_id,
                        space=space,
                        remaining=MAX_DISCOVERED_ARTIFACTS - len(artifacts),
                    )
                )
        # 2. Studies (micro-studies & autonomous studies)
        studies_dir = conv_dir / "studies"
        if studies_dir.is_dir() and not studies_dir.is_symlink():
            for study_dir in sorted(studies_dir.iterdir(), reverse=True):
                if len(artifacts) >= MAX_DISCOVERED_ARTIFACTS:
                    break
                if study_dir.is_symlink() or not study_dir.is_dir():
                    continue
                for sub in ("research", "experiments"):
                    artifacts.extend(
                        _scan_artifact_dir(
                            study_dir / sub,
                            source_kind="study",
                            source_id=study_dir.name,
                            source_label=f"Study {study_dir.name}",
                            conv_id=conv_id,
                            space=space,
                            remaining=MAX_DISCOVERED_ARTIFACTS - len(artifacts),
                            rel_prefix=sub,
                        )
                    )
        # 3. Swarms
        swarms_dir = conv_dir / "swarms"
        if swarms_dir.is_dir() and not swarms_dir.is_symlink():
            for swarm_dir in sorted(swarms_dir.iterdir(), reverse=True):
                if len(artifacts) >= MAX_DISCOVERED_ARTIFACTS:
                    break
                if swarm_dir.is_symlink() or not (swarm_dir / "swarm.json").is_file():
                    continue
                artifacts.extend(
                    _scan_artifact_dir(
                        swarm_dir / "workers",
                        source_kind="swarm",
                        source_id=swarm_dir.name,
                        source_label=f"Swarm {swarm_dir.name}",
                        conv_id=conv_id,
                        space=space,
                        remaining=MAX_DISCOVERED_ARTIFACTS - len(artifacts),
                        rel_prefix="workers",
                    )
                )
        # 4. Existing figures inside files/
        artifacts.extend(
            _scan_artifact_dir(
                conv_dir / "files",
                source_kind="file",
                source_id="files",
                source_label="Workspace files",
                conv_id=conv_id,
                space=space,
                remaining=MAX_DISCOVERED_ARTIFACTS - len(artifacts),
            )
        )
    # Prioritize figure files first, then newest mtime
    artifacts.sort(key=lambda item: (not item["is_figure"], -float(item.get("mtime") or 0.0)))
    return artifacts[:MAX_DISCOVERED_ARTIFACTS]


def _resolve_artifact_source(
    target: WritingTarget,
    *,
    source_kind: str,
    source_id: str,
    source_path: str,
    conversation_id: str | None = None,
) -> tuple[Path, str, str]:
    """Validate and resolve an artifact inside target or one of its member conversations."""
    if source_kind not in {"simulation", "study", "swarm", "file"}:
        raise ValueError("Unsupported source_kind; use simulation, study, swarm, or file")
    members = dict(target.member_conversations)
    if source_kind == "file" and not conversation_id:
        resolved, clean_rel = resolve_writing_path(target.files_root, source_path, must_exist=True)
        return resolved, clean_rel, target.target_id
    conv_id = (conversation_id or "").strip() or (
        target.target_id if target.scope == "conversation" else ""
    )
    if conv_id not in members:
        raise ValueError("Artifact source conversation is outside this writing workspace")
    conv_dir = members[conv_id]
    if source_kind == "file":
        resolved, clean_rel = resolve_writing_path(conv_dir / "files", source_path, must_exist=True)
        return resolved, clean_rel, conv_id
    if not source_id or not re.fullmatch(r"[A-Za-z0-9._-]{1,120}", source_id) or ".." in source_id:
        raise ValueError("Invalid artifact source_id")
    if source_kind == "simulation":
        from .jobs import read as read_job
        from .jobs import resolve as resolve_job

        job_dir = resolve_job(conv_dir, source_id)
        req = read_job(job_dir / "request.json")
        base_root = conv_dir / "files" if req.get("kind") == "command" else job_dir / "workspace"
    elif source_kind == "study":
        base_root = conv_dir / "studies" / source_id
    else:
        base_root = conv_dir / "swarms" / source_id
    if base_root.is_symlink() or not base_root.is_dir():
        raise ValueError(f"Artifact source {source_kind}:{source_id} not found")
    resolved, clean_rel = resolve_writing_path(base_root, source_path, must_exist=True)
    return resolved, clean_rel, conv_id


def _append_provenance(
    files_root: Path, entry: dict[str, Any], *, state_root: Path | None = None
) -> None:
    state_dir = (
        state_root.resolve()
        if state_root is not None
        else (files_root.resolve() / WRITING_STATE_DIR)
    )
    state_dir.mkdir(parents=True, exist_ok=True)
    prov_path = state_dir / PROVENANCE_FILENAME
    records: list[dict[str, Any]] = []
    if prov_path.is_file() and not prov_path.is_symlink():
        try:
            loaded = json.loads(prov_path.read_text(encoding="utf-8"))
            if isinstance(loaded, list):
                records = loaded
        except (OSError, ValueError):
            records = []
    records.append(entry)
    tmp = prov_path.with_name(f".{PROVENANCE_FILENAME}.{time.time_ns()}.tmp")
    try:
        tmp.write_text(json.dumps(records, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        tmp.replace(prov_path)
    finally:
        tmp.unlink(missing_ok=True)


def insert_writing_artifact(workspace: Any, payload: dict[str, Any]) -> dict[str, Any]:
    target = resolve_writing_target(
        workspace,
        project_id=payload.get("project_id") or payload.get("id"),
        collection_id=payload.get("collection_id"),
        scope=payload.get("scope"),
        root=payload.get("root"),
    )
    _require_writable(target)
    source_kind = str(payload.get("source_kind") or "file").strip()
    source_id = str(payload.get("source_id") or "").strip()
    source_path = str(payload.get("source_path") or payload.get("path") or "").strip()
    src_file, clean_src, conv_id = _resolve_artifact_source(
        target,
        source_kind=source_kind,
        source_id=source_id,
        source_path=source_path,
        conversation_id=payload.get("conversation_id"),
    )
    src_sha = _sha256_file(src_file)
    src_bytes = src_file.stat().st_size
    if src_bytes > 32 * 1024 * 1024:
        raise ValueError("Artifact exceeds 32 MiB copy limit")
    already_inside = src_file.resolve().is_relative_to(target.files_root.resolve())
    if source_kind == "file" and already_inside and not payload.get("target_name"):
        clean_target = src_file.resolve().relative_to(target.files_root.resolve()).as_posix()
        copied = False
    else:
        target_dir = str(payload.get("target_dir") or "figures").strip().strip("/")
        raw_name = str(payload.get("target_name") or src_file.name).strip()
        rel_dest = f"{target_dir}/{raw_name}" if target_dir else raw_name
        dest_file, clean_target = resolve_writing_path(
            target.files_root, rel_dest, must_exist=False
        )
        if (
            dest_file.exists()
            and not bool(payload.get("overwrite", False))
            and _sha256_file(dest_file) != src_sha
        ):
            stem, suf = Path(raw_name).stem, Path(raw_name).suffix
            hashed = f"{stem}_{src_sha[:8]}{suf}"
            rel_dest = f"{target_dir}/{hashed}" if target_dir else hashed
            dest_file, clean_target = resolve_writing_path(
                target.files_root, rel_dest, must_exist=False
            )
        dest_file.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src_file, dest_file)
        copied = True
    provenance = {
        "target_path": clean_target,
        "source_kind": source_kind,
        "source_id": source_id or "files",
        "source_path": clean_src,
        "conversation_id": conv_id,
        "sha256": src_sha,
        "bytes": src_bytes,
        "copied": copied,
        "recorded_at": time.time(),
    }
    _append_provenance(target.files_root, provenance, state_root=target.state_root)
    label_slug = _SAFE_LABEL_RE.sub("-", Path(clean_target).stem).strip("-").lower() or "figure"
    label = str(payload.get("label") or f"fig:{label_slug}")
    default_caption = f"Results from {Path(clean_target).stem.replace('_', ' ')}."
    caption = str(payload.get("caption") or default_caption)
    width = str(payload.get("width") or r"0.9\linewidth")
    if src_file.suffix.lower() in FIGURE_SUFFIXES:
        inline_snippet = f"\\includegraphics[width={width}]{{{clean_target}}}"
        snippet = (
            "\\begin{figure}[htbp]\n"
            "  \\centering\n"
            f"  {inline_snippet}\n"
            f"  \\caption{{{caption}}}\n"
            f"  \\label{{{label}}}\n"
            "\\end{figure}\n"
        )
    else:
        inline_snippet = f"% Artifact {clean_target} (sha256:{src_sha[:12]})"
        snippet = f"{inline_snippet}\n"
    return {
        "project_id": target.target_id,
        "scope": target.scope,
        "target_path": clean_target,
        "sha256": src_sha,
        "bytes": src_bytes,
        "copied": copied,
        "source_kind": source_kind,
        "source_id": source_id or "files",
        "source_path": clean_src,
        "inline_snippet": inline_snippet,
        "snippet": snippet,
        "provenance": provenance,
    }
