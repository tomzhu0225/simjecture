"""Shared runtime state, event emission, and path containment for workspace agents."""

from __future__ import annotations

import json
import sys
import threading
import time
from pathlib import Path
from typing import Any

ACTIVE_COMMANDS: set[int] = set()
STEER_INTERRUPT = threading.Event()

FolderScope = tuple[list[tuple[str, Path]], list[tuple[str, Path]]]


def facade_attr(name: str, default: Any) -> Any:
    """Resolve an attribute dynamically through the ``workspace_agent`` facade if loaded."""
    facade = sys.modules.get("conjecture_solver.workspace_agent")
    if facade is not None:
        return getattr(facade, name, default)
    return default


def public_error(error: Any, config: dict[str, Any] | None = None) -> str:
    message = str(error)
    if config and config.get("api_key"):
        message = message.replace(config["api_key"], "[redacted]")
    return message[:1500]


def emit(kind: str, **fields: Any) -> None:
    print(
        json.dumps({"type": kind, "time": time.time(), **fields}, default=str),
        file=sys.__stdout__,
        flush=True,
    )


def emit_event(kind: str, **fields: Any) -> None:
    """Emit an event via the live ``workspace_agent.emit`` seam so tests can monkeypatch it."""
    facade_attr("emit", emit)(kind, **fields)


def _save_brief_with_inherited_fallback(
    workspace: Any, project_id: str, payload: dict[str, Any]
) -> tuple[Any, str | None]:
    """Save a study brief, falling back to the prior file selection if proposed files fail."""
    from .research_continuation import InvalidInheritedFiles

    try:
        return workspace.save_brief(project_id, payload), None
    except InvalidInheritedFiles as error:
        fallback = dict(payload)
        fallback.pop("inherited_files", None)
        brief = workspace.save_brief(project_id, fallback)
        if workspace.project(project_id).get("continuation_draft"):
            note = (
                "Saved the updated study brief and kept the previous inherited files "
                f"(the proposed selection could not be used: {error})."
            )
        else:
            note = (
                "Saved the updated study brief without inherited files because this "
                f"conversation is not continuing a prior study ({error})."
            )
        return brief, note


def contained(root: Path, name: str | Path) -> Path:
    path = (root / name).resolve()
    if not path.is_relative_to(root.resolve()):
        raise ValueError("Use a path inside this project's files directory")
    return path


def readable_study_path(root: Path, name: str | Path, project: str | None = None) -> Path:
    try:
        return contained(root, name)
    except ValueError:
        if project is not None or not (root.resolve().parent / "research.json").is_file():
            raise
    study_root = root.resolve().parent
    candidate = Path(name) if Path(name).is_absolute() else (root.resolve() / name)
    resolved = candidate.resolve()
    allowed_roots = (
        study_root / "continuation_input",
        study_root / "guided_commissioning_input",
        study_root / "experiments",
        study_root / "helper_results",
        study_root / "swarm_results",
        study_root / "STUDY_LEDGER.md",
        study_root / "research_report.json",
    )
    # Resolving an allowlisted root would also authorize its symlink destination.
    if not candidate.is_symlink() and any(
        resolved.is_relative_to(allowed) for allowed in allowed_roots
    ):
        return resolved
    raise ValueError("Use a path inside this project's files directory")


def _agent_folder_scope(root: Path, project: str | None, workspace: Any) -> FolderScope:
    """Return ``(rw_roots, ro_roots)`` of ``(label, resolved_path)`` for interactive agent tools."""
    resolved_cwd = root.resolve()
    if workspace is None or not project:
        return [("workspace", resolved_cwd)], []
    from .linked_folders import conversation_roots

    rw_roots: list[tuple[str, Path]] = []
    ro_roots: list[tuple[str, Path]] = []
    for entry in conversation_roots(workspace, project):
        if not entry.exists:
            continue
        pair = (entry.label, entry.base_dir.resolve())
        if entry.mode == "rw":
            rw_roots.append(pair)
        else:
            ro_roots.append(pair)
    if not any(resolved_cwd == p or resolved_cwd.is_relative_to(p) for _, p in rw_roots + ro_roots):
        rw_roots.append(("workspace", resolved_cwd))
    return rw_roots, ro_roots


def _file_stamp(path: Path | None) -> tuple[int, int, int] | None:
    if path is None:
        return None
    try:
        st = path.stat()
    except OSError:
        return None
    return (st.st_mtime_ns, st.st_ctime_ns, st.st_size)


def _dir_mode_stamp(path: Path) -> tuple[bool, int]:
    try:
        if path.is_symlink() or not path.is_dir():
            return (False, 0)
        return (True, path.stat().st_mode)
    except OSError:
        return (False, 0)


class FolderScopeCache:
    """Per-``agent_tools`` cache for ``(rw_roots, ro_roots)`` validated by cheap stat stamps."""

    def __init__(self, root: Path, project: str | None, workspace: Any) -> None:
        self._root = root
        self._project = project
        self._workspace = workspace
        self._scope: FolderScope | None = None
        self._proj_file: Path | None = None
        self._col_file: Path | None = None
        self._stamp: tuple[Any, ...] | None = None

    def _current_stamp(self, scope: FolderScope) -> tuple[Any, ...] | None:
        if self._proj_file is None:
            return None
        proj_stat = _file_stamp(self._proj_file)
        if proj_stat is None:
            return None
        col_stat = _file_stamp(self._col_file)
        dir_modes = tuple(_dir_mode_stamp(p) for _, p in scope[0] + scope[1])
        return (proj_stat, col_stat, dir_modes)

    def _discover_metadata_files(self) -> tuple[Path | None, Path | None]:
        if self._workspace is None or not self._project:
            return None, None
        try:
            proj_file = Path(self._workspace.directory(self._project)) / "project.json"
        except (OSError, ValueError, AttributeError):
            return None, None
        col_file: Path | None = None
        try:
            if proj_file.is_file() and not proj_file.is_symlink():
                record = json.loads(proj_file.read_text(encoding="utf-8"))
                col_id = record.get("collection") if isinstance(record, dict) else None
                if col_id:
                    col_file = Path(self._workspace.collection_path(col_id)) / "collection.json"
        except (OSError, ValueError, AttributeError):
            col_file = None
        return proj_file, col_file

    def get(self) -> FolderScope:
        if self._workspace is None or not self._project:
            return _agent_folder_scope(self._root, self._project, self._workspace)
        if (
            self._scope is not None
            and self._stamp is not None
            and self._current_stamp(self._scope) == self._stamp
        ):
            return self._scope
        scope_fn = facade_attr("_agent_folder_scope", _agent_folder_scope)
        scope: FolderScope = scope_fn(self._root, self._project, self._workspace)
        self._proj_file, self._col_file = self._discover_metadata_files()
        self._scope = scope
        self._stamp = self._current_stamp(scope)
        return scope


def _check_no_symlink_escape(base: Path, target: Path) -> None:
    rel = target.relative_to(base)
    cursor = base
    for part in rel.parts:
        cursor = cursor / part
        if cursor.is_symlink():
            raise ValueError("Symlinked paths inside workspace folders are not allowed")


def _resolve_agent_read_path(
    root: Path,
    name: str,
    project: str | None,
    workspace: Any,
    *,
    scope: FolderScope | None = None,
) -> Path:
    if workspace is None or not project:
        return readable_study_path(root, name, project=project)
    candidate = Path(name) if Path(name).is_absolute() else (root.resolve() / name)
    resolved = candidate.resolve()
    rw_roots, ro_roots = (
        scope
        if scope is not None
        else facade_attr("_agent_folder_scope", _agent_folder_scope)(root, project, workspace)
    )
    for _, base in rw_roots + ro_roots:
        if resolved == base or resolved.is_relative_to(base):
            if candidate.is_relative_to(base):
                _check_no_symlink_escape(base, candidate)
            return resolved
    raise ValueError("Use a path inside the conversation files or an attached folder")


def _resolve_agent_write_path(
    root: Path,
    name: str,
    project: str | None,
    workspace: Any,
    *,
    scope: FolderScope | None = None,
) -> Path:
    if workspace is None or not project:
        return contained(root, name)
    candidate = Path(name) if Path(name).is_absolute() else (root.resolve() / name)
    resolved = candidate.resolve()
    rw_roots, ro_roots = (
        scope
        if scope is not None
        else facade_attr("_agent_folder_scope", _agent_folder_scope)(root, project, workspace)
    )
    for label, base in ro_roots:
        if resolved == base or resolved.is_relative_to(base):
            raise PermissionError(f"Cannot write to read-only attached folder '{label}': {name}")
    for _, base in rw_roots:
        if resolved == base or resolved.is_relative_to(base):
            if candidate.is_relative_to(base):
                _check_no_symlink_escape(base, candidate)
            return resolved
    raise ValueError("Writes are restricted to conversation files and read-write attached folders")
