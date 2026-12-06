"""HTTP handlers for the Simjecture Writing (Overleaf-style) workbench API.

All file reads, writes, compiles, diffs, and artifact promotions are strictly
contained inside the active Conversation or Project ``files/`` directory and
never serve raw PDFs inline (only CSP-safe rasterized PNG pages).
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlencode

from ..writing_engine import (
    DEFAULT_RENDER_DPI,
    FIGURE_SUFFIXES,
    MAX_SOURCE_BYTES,
    WRITING_STATE_DIR,
    compile_tex,
    create_from_template,
    create_snapshot,
    detect_writing_toolchain,
    diff_against_snapshot,
    extract_review_file_comments,
    get_render_artifact_path,
    get_rendered_pdf_page,
    list_snapshots,
    list_templates,
    load_ledger,
    parse_review_comments,
    resolve_writing_path,
    save_ledger,
    scaffold_response_letter,
    seed_sample_paper,
)
from .application import WebApplicationError
from .file_viewer import file_category, file_language

EDITABLE_SUFFIXES = frozenset(
    {".tex", ".bib", ".sty", ".cls", ".bst", ".md", ".markdown", ".txt", ".json", ".csv", ".tsv"}
)
ARTIFACT_CANDIDATE_SUFFIXES = FIGURE_SUFFIXES | frozenset({".csv", ".tsv", ".json", ".txt", ".md"})
MAX_WORKSPACE_FILES = 400
MAX_DISCOVERED_ARTIFACTS = 150
PROVENANCE_FILENAME = "artifact_provenance.json"
PLUGIN_STATE_FILENAME = ".simjecture_writing_plugin.json"
_SAFE_LABEL_RE = re.compile(r"[^a-zA-Z0-9]+")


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
    workspace,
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


def _list_writing_files(target: WritingTarget, space: str) -> list[dict[str, Any]]:
    from ..linked_folders import iter_workspace_files

    files_root = target.files_root
    if not files_root.is_dir() or files_root.is_symlink():
        return []
    rows: list[dict[str, Any]] = []
    for path, rel in iter_workspace_files(
        files_root, limit=MAX_WORKSPACE_FILES, ignore_build_artifacts=target.is_linked
    ):
        try:
            stat = path.stat()
        except OSError:
            continue
        rel_str = rel.as_posix()
        suffix = path.suffix.lower()
        rows.append(
            {
                "path": rel_str,
                "name": path.name,
                "root": target.root_id,
                "root_label": target.root_label,
                "mode": target.mode,
                "is_git": target.is_git,
                "bytes": stat.st_size,
                "mtime": stat.st_mtime,
                "category": file_category(suffix),
                "language": file_language(rel_str),
                "editable": (
                    target.mode == "rw"
                    and suffix in EDITABLE_SUFFIXES
                    and stat.st_size <= MAX_SOURCE_BYTES
                ),
                "is_tex": suffix == ".tex",
                "is_pdf": suffix == ".pdf",
                "is_figure": suffix in FIGURE_SUFFIXES,
                "download_url": _download_url(target, rel_str, space),
            }
        )
    return rows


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


def writing_workspace(workspace, space: str, query: dict[str, list[str]]) -> dict[str, Any]:
    target = resolve_writing_target(
        workspace,
        project_id=_one_opt(query, "project_id") or _one_opt(query, "id"),
        collection_id=_one_opt(query, "collection_id"),
        scope=_one_opt(query, "scope"),
        root=_one_opt(query, "root"),
    )
    files = _list_writing_files(target, space)
    tex_candidates = [f["path"] for f in files if f["is_tex"]]
    return {
        "project_id": target.target_id,
        "scope": target.scope,
        "root": target.root_id,
        "root_label": target.root_label,
        "mode": target.mode,
        "is_git": target.is_git,
        "is_linked": target.is_linked,
        "build_in_place": target.build_in_place,
        "also_editing": list(target.also_editing),
        "name": target.name,
        "enabled": get_writing_plugin_enabled(workspace),
        "toolchain": detect_writing_toolchain(),
        "files": files,
        "active_tex_candidates": tex_candidates,
        "artifacts": _discover_artifacts(target, space),
        "snapshots": list_snapshots(target.files_root, state_root=target.state_root),
        "ledger": load_ledger(target.files_root, state_root=target.state_root),
        "templates": list_templates(),
    }


def read_writing_file(workspace, query: dict[str, list[str]]) -> dict[str, Any]:
    target = resolve_writing_target(
        workspace,
        project_id=_one_opt(query, "project_id") or _one_opt(query, "id"),
        collection_id=_one_opt(query, "collection_id"),
        scope=_one_opt(query, "scope"),
        root=_one_opt(query, "root"),
    )
    rel_path = _one_opt(query, "path") or ""
    resolved, clean_path = resolve_writing_path(target.files_root, rel_path, must_exist=True)
    stat = resolved.stat()
    if stat.st_size > MAX_SOURCE_BYTES:
        raise ValueError(f"File exceeds the {MAX_SOURCE_BYTES // (1024 * 1024)} MiB editor limit")
    raw = resolved.read_bytes()
    if _is_binary_sample(raw):
        raise ValueError("Binary files cannot be opened in the text editor")
    content = raw.decode("utf-8", errors="replace")
    return {
        "project_id": target.target_id,
        "scope": target.scope,
        "root": target.root_id,
        "root_label": target.root_label,
        "mode": target.mode,
        "is_git": target.is_git,
        "also_editing": list(target.also_editing),
        "path": clean_path,
        "name": resolved.name,
        "bytes": len(raw),
        "mtime": stat.st_mtime,
        "sha256": hashlib.sha256(raw).hexdigest(),
        "language": file_language(clean_path),
        "editable": target.mode == "rw",
        "content": content,
    }


def save_writing_file(workspace, payload: dict[str, Any]) -> dict[str, Any]:
    target = resolve_writing_target(
        workspace,
        project_id=payload.get("project_id") or payload.get("id"),
        collection_id=payload.get("collection_id"),
        scope=payload.get("scope"),
        root=payload.get("root"),
    )
    _require_writable(target)
    template_id = payload.get("template_id")
    if template_id:
        created = create_from_template(
            target.files_root,
            str(template_id),
            payload.get("filename") or payload.get("path"),
            overwrite=bool(payload.get("overwrite", False)),
        )
        resolved, clean_path = resolve_writing_path(
            target.files_root, created["path"], must_exist=True
        )
        return created | {
            "project_id": target.target_id,
            "scope": target.scope,
            "root": target.root_id,
            "name": resolved.name,
            "mtime": resolved.stat().st_mtime,
            "language": file_language(clean_path),
            "created": True,
        }
    rel_path = payload.get("path")
    content = payload.get("content")
    if not isinstance(rel_path, str) or not rel_path.strip():
        raise ValueError("Specify path or template_id")
    if not isinstance(content, str):
        raise ValueError("content must be a string")
    raw = content.encode("utf-8")
    if len(raw) > MAX_SOURCE_BYTES:
        raise ValueError(f"File content exceeds {MAX_SOURCE_BYTES // (1024 * 1024)} MiB limit")
    resolved, clean_path = resolve_writing_path(target.files_root, rel_path, must_exist=False)
    existed = resolved.is_file()
    base_sha = payload.get("base_sha256")
    if base_sha is None:
        base_sha = payload.get("expected_sha256")
    if base_sha is not None and str(base_sha).strip():
        current_sha = _sha256_file(resolved) if existed else None
        current_mtime = resolved.stat().st_mtime if existed else None
        if current_sha != str(base_sha).strip():
            raise WebApplicationError(
                "conflict",
                status=409,
                payload={
                    "error": "conflict",
                    "current_sha256": current_sha,
                    "current_mtime": current_mtime,
                },
            )
    resolved.parent.mkdir(parents=True, exist_ok=True)
    tmp = resolved.with_name(f".{resolved.name}.{time.time_ns()}.tmp")
    try:
        tmp.write_bytes(raw)
        tmp.replace(resolved)
    finally:
        tmp.unlink(missing_ok=True)
    stat = resolved.stat()
    return {
        "project_id": target.target_id,
        "scope": target.scope,
        "root": target.root_id,
        "path": clean_path,
        "name": resolved.name,
        "bytes": len(raw),
        "mtime": stat.st_mtime,
        "sha256": hashlib.sha256(raw).hexdigest(),
        "language": file_language(clean_path),
        "created": not existed,
        "content": content,
    }


def compile_writing_file(workspace, space: str, payload: dict[str, Any]) -> dict[str, Any]:
    target = resolve_writing_target(
        workspace,
        project_id=payload.get("project_id") or payload.get("id"),
        collection_id=payload.get("collection_id"),
        scope=payload.get("scope"),
        root=payload.get("root"),
    )
    tex_path = payload.get("path") or payload.get("tex_relpath") or ""
    if not isinstance(tex_path, str) or not tex_path.strip():
        raise ValueError("Specify path of a .tex file to compile")
    engine = str(payload.get("engine") or "auto")
    dpi = int(payload.get("dpi") or DEFAULT_RENDER_DPI)
    dpi = max(72, min(300, dpi))
    timeout = int(payload.get("timeout_seconds") or 90)
    timeout = max(5, min(300, timeout))
    result = compile_tex(
        target.files_root,
        tex_path,
        engine=engine,
        timeout_seconds=timeout,
        render_pages=True,
        dpi=dpi,
        state_root=target.state_root,
        build_in_place=target.build_in_place,
    )
    pdf_rel = result.get("pdf_relpath")
    out_of_tree = bool(result.get("out_of_tree", not target.build_in_place))
    pages = _enrich_pages(
        target,
        result.get("pages") or [],
        space,
        path=pdf_rel,
        default_render_key=result.get("sha256"),
        dpi=dpi,
    )
    return result | {
        "project_id": target.target_id,
        "scope": target.scope,
        "root": target.root_id,
        "pages": pages,
        "pdf_download_url": (
            _download_url(target, pdf_rel, space, compiled=out_of_tree) if pdf_rel else None
        ),
    }


def snapshot_writing_files(workspace, payload: dict[str, Any]) -> dict[str, Any]:
    target = resolve_writing_target(
        workspace,
        project_id=payload.get("project_id") or payload.get("id"),
        collection_id=payload.get("collection_id"),
        scope=payload.get("scope"),
        root=payload.get("root"),
    )
    name = str(payload.get("name") or "").strip()
    description = str(payload.get("description") or "")[:400]
    manifest = create_snapshot(
        target.files_root,
        name,
        description=description,
        overwrite=bool(payload.get("overwrite", False)),
        state_root=target.state_root,
    )
    return {
        "project_id": target.target_id,
        "scope": target.scope,
        "root": target.root_id,
        "snapshot": manifest,
        "snapshots": list_snapshots(target.files_root, state_root=target.state_root),
    }


def diff_writing_file(workspace, space: str, payload: dict[str, Any]) -> dict[str, Any]:
    target = resolve_writing_target(
        workspace,
        project_id=payload.get("project_id") or payload.get("id"),
        collection_id=payload.get("collection_id"),
        scope=payload.get("scope"),
        root=payload.get("root"),
    )
    tex_path = payload.get("path") or payload.get("tex_relpath") or ""
    snapshot = (
        payload.get("snapshot")
        or payload.get("snapshot_name")
        or payload.get("against")
        or ""
    )
    if not isinstance(tex_path, str) or not tex_path.strip():
        raise ValueError("Specify path to diff")
    if not isinstance(snapshot, str) or not snapshot.strip():
        raise ValueError("Specify snapshot name or 'git:HEAD' to diff against")
    result = diff_against_snapshot(
        target.files_root,
        tex_path,
        snapshot,
        compile_latexdiff=bool(payload.get("compile_latexdiff", True)),
        include_visual_diff=bool(payload.get("include_visual_diff", True)),
        state_root=target.state_root,
    )
    ld = dict(result.get("latexdiff") or {})
    if ld.get("pages"):
        ld["pages"] = _enrich_pages(
            target, ld["pages"], space, default_render_key=ld.get("render_key")
        )
    vd = dict(result.get("visual_diff") or {})
    if vd.get("pages"):
        vd["pages"] = _enrich_pages(
            target, vd["pages"], space, default_render_key=vd.get("render_key")
        )
    return result | {
        "project_id": target.target_id,
        "scope": target.scope,
        "root": target.root_id,
        "latexdiff": ld,
        "visual_diff": vd,
    }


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


def insert_writing_artifact(workspace, payload: dict[str, Any]) -> dict[str, Any]:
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


def _merge_comments(
    existing: list[dict[str, Any]], incoming: list[dict[str, Any]], mode: str
) -> list[dict[str, Any]]:
    if mode == "replace":
        return list(incoming)
    merged = list(existing)
    seen_ids = {str(c.get("id") or "") for c in merged}
    for item in incoming:
        cid = str(item.get("id") or f"R1-{len(merged) + 1}")
        if cid in seen_ids:
            suffix = 2
            while f"{cid}-{suffix}" in seen_ids:
                suffix += 1
            item = dict(item) | {"id": f"{cid}-{suffix}"}
            cid = item["id"]
        seen_ids.add(cid)
        merged.append(item)
    return merged


def handle_writing_comments(workspace, payload: dict[str, Any]) -> dict[str, Any]:
    target = resolve_writing_target(
        workspace,
        project_id=payload.get("project_id") or payload.get("id"),
        collection_id=payload.get("collection_id"),
        scope=payload.get("scope"),
        root=payload.get("root"),
    )
    action = str(payload.get("action") or "").strip().lower()
    ledger = load_ledger(target.files_root, state_root=target.state_root)
    if action == "import_text":
        raw_text = payload.get("text")
        if not isinstance(raw_text, str) or not raw_text.strip():
            raise ValueError("Paste reviewer comment text to import")
        source_name = str(payload.get("source_name") or "pasted")[:120]
        parsed = parse_review_comments(raw_text, source_name=source_name)
        mode = str(payload.get("mode") or "merge").strip().lower()
        if mode not in {"merge", "replace"}:
            raise ValueError("mode must be 'merge' or 'replace'")
        ledger["comments"] = _merge_comments(ledger["comments"], parsed, mode)
        if payload.get("manuscript"):
            ledger["manuscript"] = str(payload["manuscript"])
        if payload.get("baseline_snapshot") is not None:
            ledger["baseline_snapshot"] = payload.get("baseline_snapshot")
        saved = save_ledger(target.files_root, ledger, state_root=target.state_root)
        return {
            "project_id": target.target_id,
            "scope": target.scope,
            "action": action,
            "added_count": len(parsed),
            "ledger": saved,
        }
    if action == "import_file":
        rel_path = str(payload.get("path") or "").strip()
        if not rel_path:
            raise ValueError("Specify path of an uploaded review document")
        parsed = extract_review_file_comments(target.files_root, rel_path)
        mode = str(payload.get("mode") or "merge").strip().lower()
        if mode not in {"merge", "replace"}:
            raise ValueError("mode must be 'merge' or 'replace'")
        ledger["comments"] = _merge_comments(ledger["comments"], parsed, mode)
        saved = save_ledger(target.files_root, ledger, state_root=target.state_root)
        return {
            "project_id": target.target_id,
            "scope": target.scope,
            "action": action,
            "added_count": len(parsed),
            "ledger": saved,
        }
    if action == "update_status":
        cid = str(payload.get("comment_id") or "").strip()
        if not cid:
            raise ValueError("Specify comment_id to update")
        updated = None
        for item in ledger["comments"]:
            if str(item.get("id")) == cid:
                for key in ("status", "category", "notes", "title"):
                    if key in payload and payload[key] is not None:
                        item[key] = str(payload[key])
                if "linked_runs" in payload and isinstance(payload["linked_runs"], list):
                    item["linked_runs"] = [str(r) for r in payload["linked_runs"][:32]]
                updated = item
                break
        if updated is None:
            raise ValueError(f"Comment not found: {cid}")
        saved = save_ledger(target.files_root, ledger, state_root=target.state_root)
        return {
            "project_id": target.target_id,
            "scope": target.scope,
            "action": action,
            "comment": updated,
            "ledger": saved,
        }
    if action == "scaffold_response_letter":
        _require_writable(target)
        filename = str(payload.get("filename") or "response_letter.tex").strip()
        res = scaffold_response_letter(
            target.files_root,
            ledger,
            filename=filename,
            overwrite=bool(payload.get("overwrite", False)),
        )
        return res | {
            "project_id": target.target_id,
            "scope": target.scope,
            "action": action,
            "ledger": ledger,
        }
    if action == "save_ledger":
        incoming_ledger = payload.get("ledger")
        saved = save_ledger(target.files_root, incoming_ledger, state_root=target.state_root)
        return {
            "project_id": target.target_id,
            "scope": target.scope,
            "action": action,
            "ledger": saved,
        }
    raise ValueError(
        "Unsupported comments action; use import_text, import_file, update_status, "
        "scaffold_response_letter, or save_ledger"
    )


def seed_writing_sample(workspace, payload: dict[str, Any]) -> dict[str, Any]:
    target = resolve_writing_target(
        workspace,
        project_id=payload.get("project_id") or payload.get("id"),
        collection_id=payload.get("collection_id"),
        scope=payload.get("scope"),
        root=payload.get("root"),
    )
    _require_writable(target)
    seeded = seed_sample_paper(
        target.files_root, overwrite=bool(payload.get("overwrite", False))
    )
    return seeded | {
        "project_id": target.target_id,
        "scope": target.scope,
        "root": target.root_id,
        "snapshots": list_snapshots(target.files_root, state_root=target.state_root),
    }


def resolve_pdf_page_png(workspace, query: dict[str, list[str]]) -> tuple[Path, str]:
    """Resolve a rendered PDF page PNG safely (never returns raw PDF bytes)."""
    target = resolve_writing_target(
        workspace,
        project_id=_one_opt(query, "project_id") or _one_opt(query, "id"),
        collection_id=_one_opt(query, "collection_id"),
        scope=_one_opt(query, "scope"),
        root=_one_opt(query, "root"),
    )
    raw_page = _one_opt(query, "page") or "1"
    try:
        page = int(raw_page)
    except ValueError as error:
        raise ValueError("page must be a positive integer") from error
    render_key = _one_opt(query, "render_key")
    if render_key:
        png_path = get_render_artifact_path(
            target.files_root, render_key, page, state_root=target.state_root
        )
        return png_path, f"page_{page:03d}.png"
    rel_path = _one_opt(query, "path") or ""
    if not rel_path:
        raise ValueError("Specify path or render_key for PDF page preview")
    raw_dpi = _one_opt(query, "dpi")
    if raw_dpi:
        try:
            dpi = max(72, min(300, int(raw_dpi)))
        except ValueError as error:
            raise ValueError("dpi must be an integer") from error
    else:
        dpi = DEFAULT_RENDER_DPI
    source = (_one_opt(query, "source") or "files").strip()
    prefer_compiled = _one_opt(query, "compiled") in {"1", "true"}
    if source == "simulation":
        from ..writing_engine import _render_pdf_file_cached
        from .jobs import read as read_job
        from .jobs import resolve as resolve_job

        sim_id = _one_opt(query, "simulation") or ""
        if target.scope != "conversation" or not sim_id:
            raise ValueError("Specify a conversation and simulation for simulation PDF previews")
        job_dir = resolve_job(target.root_dir, sim_id)
        req = read_job(job_dir / "request.json")
        sim_root = target.files_root if req.get("kind") == "command" else job_dir / "workspace"
        pdf_path, _ = resolve_writing_path(sim_root, rel_path, must_exist=True)
        if pdf_path.suffix.lower() != ".pdf":
            raise ValueError("Only .pdf files can be rendered")
        with workspace.lock():
            meta = _render_pdf_file_cached(
                target.files_root, pdf_path, dpi=dpi, state_root=target.state_root
            )
            if not meta.get("ok"):
                raise ValueError(meta.get("error") or "Unable to render PDF")
            png_path = get_render_artifact_path(
                target.files_root, meta["sha256"], page, state_root=target.state_root
            )
        return png_path, f"page_{page:03d}.png"
    with workspace.lock():
        png_path = get_rendered_pdf_page(
            target.files_root,
            rel_path,
            page,
            dpi=dpi,
            state_root=target.state_root,
            prefer_compiled=prefer_compiled,
        )
    return png_path, f"page_{page:03d}.png"


def _one_opt(query: dict[str, list[str]], key: str) -> str | None:
    values = query.get(key)
    if not values:
        return None
    if len(values) != 1:
        raise ValueError(f"Duplicate query parameter: {key}")
    return values[0]


def writing_plugin_state_path(workspace) -> Path:
    """Return ``<runs_root>/.simjecture_writing_plugin.json`` (never a symlink)."""
    runs_root = workspace.root.parent
    if runs_root.is_symlink():
        raise ValueError("Workspace root cannot be a symlink")
    path = runs_root / PLUGIN_STATE_FILENAME
    if path.is_symlink():
        raise ValueError("Linked plugin configuration is not supported")
    return path


def get_writing_plugin_enabled(workspace) -> bool:
    """Read persisted Writing plugin toggle (defaults True so preview works out of the box)."""
    path = writing_plugin_state_path(workspace)
    if not path.is_file():
        return True
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return True
    if isinstance(data, dict) and isinstance(data.get("enabled"), bool):
        return data["enabled"]
    return True


def set_writing_plugin_enabled(workspace, enabled: Any) -> dict[str, Any]:
    if not isinstance(enabled, bool):
        raise ValueError("Specify boolean 'enabled' (true or false)")
    path = writing_plugin_state_path(workspace)
    path.parent.mkdir(parents=True, exist_ok=True)
    record = {
        "schema_version": 1,
        "plugin": "writing",
        "enabled": enabled,
        "updated_at": time.time(),
    }
    tmp = path.with_name(f".writing-plugin.{time.time_ns()}.tmp")
    with workspace.lock():
        try:
            tmp.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
            tmp.replace(path)
        finally:
            tmp.unlink(missing_ok=True)
    return writing_status(workspace) | {"updated_at": record["updated_at"]}


def writing_status(workspace, *, force_refresh: bool = False) -> dict[str, Any]:
    tc = detect_writing_toolchain(force_refresh=force_refresh)
    return tc | {
        "plugin_id": "writing",
        "enabled": get_writing_plugin_enabled(workspace),
    }


def writing_plugin_card(workspace) -> dict[str, Any]:
    """Build the Research tools (#view-tools) card for the Writing (LaTeX & PDF) plugin."""
    tc = detect_writing_toolchain()
    enabled = get_writing_plugin_enabled(workspace)
    installed = bool(tc.get("can_compile"))
    return {
        "id": "writing",
        "name": "Writing (LaTeX & PDF)",
        "kind": "plugin",
        "plugin_id": "writing",
        "category": "Workflow assistance",
        "action": "plugin",
        "enabled": enabled,
        "installed": installed,
        "registered": installed,
        "state": "enabled" if enabled else "disabled",
        "readiness": "passed" if tc.get("ready") else "unchecked",
        "toolchain": tc,
        "description": (
            "Edit and compile LaTeX files, preview rendered PDF pages, compare saved "
            "versions, and track reviewer comments in the Files tab."
        ),
    }


def writing_snapshots(workspace, query: dict[str, list[str]]) -> dict[str, Any]:
    """Return lightweight snapshot metadata and latexdiff availability for a project."""
    target = resolve_writing_target(
        workspace,
        project_id=_one_opt(query, "project_id") or _one_opt(query, "id"),
        collection_id=_one_opt(query, "collection_id"),
        scope=_one_opt(query, "scope"),
    )
    tc = detect_writing_toolchain()
    return {
        "project_id": target.target_id,
        "scope": target.scope,
        "enabled": get_writing_plugin_enabled(workspace),
        "can_latexdiff": bool(tc.get("can_latexdiff")),
        "snapshots": list_snapshots(target.files_root),
    }


def handle_writing_get(
    handler, workspace, space: str, endpoint: str, query: dict[str, list[str]]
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
        with png_path.open("rb") as stream:
            while chunk := stream.read(64 * 1024):
                handler.wfile.write(chunk)
    else:
        raise WebApplicationError("Workspace endpoint not found", status=404)


def handle_writing_post(
    workspace, space: str, endpoint: str, payload: dict[str, Any]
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
