"""Document CRUD, TeX compilation, snapshots, diffs, and PDF page rendering APIs."""

from __future__ import annotations

import hashlib
import os
import uuid
from contextlib import nullcontext
from pathlib import Path
from typing import Any

from .. import writing_engine
from ..writing_engine import (
    DEFAULT_RENDER_DPI,
    FIGURE_SUFFIXES,
    MAX_SOURCE_BYTES,
    compile_tex,
    create_from_template,
    create_snapshot,
    diff_against_snapshot,
    get_render_artifact_path,
    get_rendered_pdf_page,
    list_snapshots,
    list_templates,
    load_ledger,
    resolve_writing_path,
    seed_sample_paper,
)
from ._writing_api_artifacts import _discover_artifacts
from ._writing_api_plugin_state import get_writing_plugin_enabled
from ._writing_api_target import (
    WritingTarget,
    _download_url,
    _enrich_pages,
    _is_binary_sample,
    _one_opt,
    _require_writable,
    _sha256_file,
    resolve_writing_target,
)
from .application import WebApplicationError
from .file_viewer import file_category, file_language

EDITABLE_SUFFIXES = frozenset(
    {".tex", ".bib", ".sty", ".cls", ".bst", ".md", ".markdown", ".txt", ".json", ".csv", ".tsv"}
)
MAX_WORKSPACE_FILES = 400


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


def writing_workspace(workspace: Any, space: str, query: dict[str, list[str]]) -> dict[str, Any]:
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
        "toolchain": writing_engine.detect_writing_toolchain(),
        "files": files,
        "active_tex_candidates": tex_candidates,
        "artifacts": _discover_artifacts(target, space),
        "snapshots": list_snapshots(target.files_root, state_root=target.state_root),
        "ledger": load_ledger(target.files_root, state_root=target.state_root),
        "templates": list_templates(),
    }


def read_writing_file(workspace: Any, query: dict[str, list[str]]) -> dict[str, Any]:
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


def save_writing_file(workspace: Any, payload: dict[str, Any]) -> dict[str, Any]:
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
    lock_cm = workspace.lock() if hasattr(workspace, "lock") else nullcontext()
    with lock_cm:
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
        # Keep the temp basename short so ~240-byte filenames never hit NAME_MAX (255).
        tmp = resolved.with_name(f".write.{uuid.uuid4().hex}.tmp")
        # Create with restricted permissions before writing any private content.
        # Preserve normal mode bits across replacement, never set-id bits.
        mode = resolved.stat().st_mode & 0o777 if existed else None
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600 if existed else 0o666)
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(raw)
                if mode is not None and os.name == "posix":
                    os.fchmod(stream.fileno(), mode)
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


def compile_writing_file(workspace: Any, space: str, payload: dict[str, Any]) -> dict[str, Any]:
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


def snapshot_writing_files(workspace: Any, payload: dict[str, Any]) -> dict[str, Any]:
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


def diff_writing_file(workspace: Any, space: str, payload: dict[str, Any]) -> dict[str, Any]:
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


def seed_writing_sample(workspace: Any, payload: dict[str, Any]) -> dict[str, Any]:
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


def resolve_pdf_page_png(workspace: Any, query: dict[str, list[str]]) -> tuple[Path, str]:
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


def writing_snapshots(workspace: Any, query: dict[str, list[str]]) -> dict[str, Any]:
    """Return lightweight snapshot metadata and latexdiff availability for a project."""
    target = resolve_writing_target(
        workspace,
        project_id=_one_opt(query, "project_id") or _one_opt(query, "id"),
        collection_id=_one_opt(query, "collection_id"),
        scope=_one_opt(query, "scope"),
        root=_one_opt(query, "root"),
    )
    tc = writing_engine.detect_writing_toolchain()
    return {
        "project_id": target.target_id,
        "scope": target.scope,
        "root": target.root_id,
        "enabled": get_writing_plugin_enabled(workspace),
        "can_latexdiff": bool(tc.get("can_latexdiff")),
        "snapshots": list_snapshots(target.files_root, state_root=target.state_root),
    }
