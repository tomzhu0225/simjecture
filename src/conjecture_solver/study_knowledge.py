"""Study-scoped Knowledge Base indexing, manifest metadata, and native MCP wiring."""

from __future__ import annotations

import os
import sys
import time
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from .autonomous_flags import autonomous_kb_mcp_enabled
from .session_pool.types import MCPServerSpec
from .workspace_projects import DEFAULT_SPACE, WorkspaceDirectory

_PACKAGE_SRC_ROOT = Path(__file__).resolve().parents[1]
_MAX_PROMPT_NOTE_CHARS = 295


def normalize_knowledge_paths(paths: Sequence[str | Path] | None) -> list[str]:
    """Validate and deduplicate `--knowledge` directory or pre-indexed KB store paths."""
    if not paths:
        return []
    out: list[str] = []
    seen: set[str] = set()
    for raw in paths:
        text = str(raw).strip()
        if not text:
            continue
        candidate = Path(text).expanduser()
        if candidate.is_symlink() or not candidate.is_dir():
            raise ValueError(
                f"Knowledge path must be an existing directory (not a symlink): {candidate}"
            )
        resolved = candidate.resolve()
        if resolved == Path(resolved.anchor) or resolved == Path.home():
            raise ValueError(
                "Choose a specific research archive folder rather than the filesystem root or home"
            )
        key = str(resolved)
        if key not in seen:
            seen.add(key)
            out.append(key)
    return out


def _pick_preindexed_workspace(runs_root: Path) -> str:
    directory = WorkspaceDirectory(runs_root)
    spaces = [row["id"] for row in directory.list()]
    if DEFAULT_SPACE in spaces:
        kb = directory.open(DEFAULT_SPACE).knowledge
        allowed = set(kb.allowed())
        sources = [s for s in kb.sources() if s["id"] in allowed]
        if any(s["kind"] == "folder" or int(s.get("documents") or 0) > 0 for s in sources):
            return DEFAULT_SPACE
    for space in spaces:
        if space == DEFAULT_SPACE:
            continue
        kb = directory.open(space).knowledge
        allowed = set(kb.allowed())
        sources = [s for s in kb.sources() if s["id"] in allowed]
        if any(s["kind"] == "folder" or int(s.get("documents") or 0) > 0 for s in sources):
            return space
    return DEFAULT_SPACE


def _detect_preindexed_store(path: Path) -> tuple[Path, str] | None:
    if (
        (path / "space.json").is_file()
        and path.parent.name == "workspaces"
        and (path.parent.parent / ".knowledge" / "index.sqlite").is_file()
    ):
        return path.parent.parent, path.name
    if path.name == ".knowledge" and (path / "index.sqlite").is_file():
        return path.parent, _pick_preindexed_workspace(path.parent)
    if (path / ".knowledge" / "index.sqlite").is_file():
        return path, _pick_preindexed_workspace(path)
    return None


def _collect_kb_stats(kb: Any) -> tuple[list[dict[str, Any]], int, int]:
    with kb.db() as db:
        allowed_ids = kb.allowed(db=db)
        allowed_set = set(allowed_ids)
        sources = [s for s in kb.sources(db=db) if s["id"] in allowed_set]
        if not allowed_ids:
            return [], 0, 0
        marks = ",".join("?" for _ in allowed_ids)
        doc_row = db.execute(
            f"SELECT COUNT(*) FROM documents WHERE active=1 AND source IN ({marks})",
            allowed_ids,
        ).fetchone()
        chunk_row = db.execute(
            f"SELECT COUNT(*) FROM passages p JOIN documents d ON d.id = p.document "
            f"WHERE d.active=1 AND d.source IN ({marks})",
            allowed_ids,
        ).fetchone()
    doc_count = int(doc_row[0]) if doc_row else 0
    chunk_count = int(chunk_row[0]) if chunk_row else 0
    return sources, doc_count, chunk_count


def _join_kb_thread(kb: Any) -> None:
    thread = getattr(kb, "_thread", None)
    if thread is not None and thread.is_alive():
        thread.join()


def prepare_study_knowledge(
    campaign_root: Path, paths: Sequence[str | Path]
) -> dict[str, Any]:
    """Attach a pre-indexed KB store or synchronously index raw archive folders for a study."""
    resolved = normalize_knowledge_paths(paths)
    if not resolved:
        raise ValueError("At least one --knowledge path is required")
    preindexed = [_detect_preindexed_store(Path(p)) for p in resolved]
    if any(item is not None for item in preindexed):
        if len(resolved) != 1 or preindexed[0] is None:
            raise ValueError(
                "Pass either one pre-indexed knowledge store or one or more raw document folders"
            )
        runs_root, workspace = preindexed[0]
        kb = WorkspaceDirectory(runs_root).open(workspace).knowledge
        mode = "preindexed"
        cold_index_seconds = 0.0
    else:
        started = time.monotonic()
        runs_root = (campaign_root / "knowledge_store").resolve()
        runs_root.mkdir(parents=True, exist_ok=True)
        workspace = DEFAULT_SPACE
        kb = WorkspaceDirectory(runs_root).open(workspace).knowledge
        with kb.db() as db:
            db.execute(
                "UPDATE bindings SET enabled=0 WHERE scope=? "
                "AND source IN (SELECT id FROM sources WHERE kind != 'folder')",
                (kb.scope,),
            )
        used_names: set[str] = set()
        for entry in resolved:
            folder = Path(entry)
            label = folder.name
            if label in used_names:
                label = f"{folder.parent.name}/{folder.name}"
            used_names.add(label)
            kb.add({"path": str(folder), "name": label})
        _join_kb_thread(kb)
        kb.sync(force=True)
        _join_kb_thread(kb)
        cold_index_seconds = round(time.monotonic() - started, 4)
        mode = "indexed"

    sources, doc_count, chunk_count = _collect_kb_stats(kb)
    return {
        "enabled": True,
        "mode": mode,
        "runs_root": str(runs_root),
        "workspace": workspace,
        "input_paths": resolved,
        "cold_index_seconds": cold_index_seconds,
        "document_count": doc_count,
        "chunk_count": chunk_count,
        "sources": [
            {
                "id": s["id"],
                "name": s["name"],
                "path": s["path"],
                "kind": s["kind"],
                "documents": int(s.get("documents") or 0),
                "state": s.get("state"),
                "issues": len(s.get("issues") or ()),
            }
            for s in sources
        ],
    }


def build_study_knowledge_mcp_spec(
    manifest: Mapping[str, Any] | None,
) -> MCPServerSpec | None:
    """Return the read-only ``simjecture-knowledge`` stdio MCP spec when enabled for a study."""
    if not isinstance(manifest, Mapping) or not autonomous_kb_mcp_enabled(manifest):
        return None
    kb = manifest.get("knowledge")
    if not isinstance(kb, Mapping) or not kb.get("enabled"):
        return None
    runs_root = kb.get("runs_root")
    workspace = kb.get("workspace") or DEFAULT_SPACE
    if not isinstance(runs_root, str) or not runs_root.strip():
        return None
    index_file = Path(runs_root) / ".knowledge" / "index.sqlite"
    if not index_file.is_file():
        return None
    src_root = str(_PACKAGE_SRC_ROOT)
    raw_py_path = os.environ.get("PYTHONPATH", "").strip()
    if raw_py_path:
        parts = [p for p in raw_py_path.split(os.pathsep) if p]
        if src_root not in parts:
            parts.insert(0, src_root)
        py_path = os.pathsep.join(parts)
    else:
        py_path = src_root
    return MCPServerSpec(
        name="simjecture-knowledge",
        command=sys.executable,
        args=(
            "-m",
            "conjecture_solver.cli",
            "knowledge",
            "--runs-root",
            str(runs_root),
            "--workspace",
            str(workspace),
            "mcp",
        ),
        env=(("PYTHONPATH", py_path),),
    )


def study_knowledge_prompt_note(manifest: Mapping[str, Any] | None) -> str:
    """Return a concise <=300-char prompt note for native KB MCP tools (zero CLI instructions)."""
    if build_study_knowledge_mcp_spec(manifest) is None or not isinstance(manifest, Mapping):
        return ""
    kb = manifest.get("knowledge")
    if not isinstance(kb, Mapping):
        return ""
    docs = int(kb.get("document_count") or 0)
    raw_sources = kb.get("sources") or ()
    names = [str(s.get("name")) for s in raw_sources if isinstance(s, Mapping) and s.get("name")]
    suffix = (
        ": use native `knowledge_search`, `knowledge_outline`, `knowledge_find_in_doc`, "
        "`knowledge_read`, `knowledge_status` to search/read archive files."
    )
    prefix = f"- Knowledge Base MCP (`simjecture-knowledge`, {docs} docs"
    if names:
        joined = ", ".join(names)
        room = _MAX_PROMPT_NOTE_CHARS - len(prefix) - len(" in ") - len(")") - len(suffix)
        if room > 8:
            if len(joined) > room:
                joined = joined[: max(1, room - 3)].rstrip(", ") + "..."
            return f"{prefix} in {joined}){suffix}"
    return f"{prefix}){suffix}"


__all__ = [
    "build_study_knowledge_mcp_spec",
    "normalize_knowledge_paths",
    "prepare_study_knowledge",
    "study_knowledge_prompt_note",
]
