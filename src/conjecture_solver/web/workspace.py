"""Persistent local projects, provider setup and the existing research/installer bridge."""

from __future__ import annotations

import fcntl
import json
import os
import re
import shutil as shutil
import subprocess as subprocess
import threading
import time as time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from functools import cached_property
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from ..process_identity import ProcessIdentity, process_identity_matches, read_process_identity
from ..research_storage import put
from ..workspace_agent import contained, model_for, public_error
from ..workspace_projects import ProjectCollections
from .workspace_benchmarks import BenchmarkWorkspaceMixin
from .workspace_io import (
    CATALOGUE,
    SWARM_MODES,
    alive,
    folder_name,
    latest_activity,
    load,
    readable_log,
    record_setup_duration,
    spawn,
    swarm_coordination_prompt,
    text,
    tool_estimate,
)
from .workspace_machines import MachineWorkspace
from .workspace_providers import ProviderWorkspaceMixin
from .workspace_studies import StudyWorkspaceMixin
from .workspace_tools import ToolWorkspaceMixin, _write_install_result, run_tool_cli
from .workspace_turns import ConversationTurnMixin

__all__ = [
    "CATALOGUE",
    "SWARM_MODES",
    "ProcessIdentity",
    "Workspace",
    "_write_install_result",
    "alive",
    "contained",
    "folder_name",
    "latest_activity",
    "load",
    "main",
    "model_for",
    "private_json",
    "process_identity_matches",
    "public_error",
    "put",
    "read_process_identity",
    "readable_log",
    "record_setup_duration",
    "spawn",
    "swarm_coordination_prompt",
    "text",
    "tool_estimate",
]


def private_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    # Keep the temporary basename short even for existing long conversation IDs.
    temporary = path.with_name("." + uuid.uuid4().hex + ".tmp")
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "w") as stream:
            json.dump(value, stream)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


class Workspace(
    MachineWorkspace,
    ProjectCollections,
    ProviderWorkspaceMixin,
    ToolWorkspaceMixin,
    BenchmarkWorkspaceMixin,
    StudyWorkspaceMixin,
    ConversationTurnMixin,
):
    _lock_state: tuple[threading.RLock, dict[int, int]] | None = None

    def __init__(self, root: str | Path, *, runs_root: str | Path | None = None) -> None:
        self.root = Path(root).resolve()
        if runs_root is not None:
            self.runs_root = Path(runs_root).expanduser().resolve()
        elif (
            self.root.parent.parent.name == "workspaces"
            and (self.root.parent / "space.json").is_file()
        ):
            self.runs_root = self.root.parent.parent.parent.resolve()
        else:
            self.runs_root = self.root.parent
        self.settings_path = self.root / "connection.json"
        self.api_path = self.root / "api-connection.json"
        self.preferences_path = self.root / "agent-preferences.json"
        self.projects_root = self.root.parent / "projects"
        self._session_pool: Any = None
        self._lock_state = (threading.RLock(), {})

    def enable_session_pool(self, pool: Any = None) -> Any:
        if getattr(self, "hosted", False):
            return None
        if pool is not None:
            self._session_pool = pool
            return self._session_pool
        if self._session_pool is None:
            from ..session_pool import WorkspaceSessionPool

            self._session_pool = WorkspaceSessionPool()
        return self._session_pool

    def close_session_pool(self) -> None:
        pool = self._session_pool
        self._session_pool = None
        if pool is not None:
            with suppress(Exception):
                pool.shutdown()

    def evict_session(self, identifier: Any) -> None:
        pool = self._session_pool
        if pool is not None and isinstance(identifier, str) and identifier:
            with suppress(Exception):
                pool.evict(self.root, identifier)

    def _evict_all_sessions(self) -> None:
        if self._session_pool is None:
            return
        for path in self.projects_root.glob("*/project.json"):
            self.evict_session(path.parent.name)

    def _resolve_knowledge(self) -> Any:
        from ..knowledge import Knowledge

        return Knowledge(self)

    def sync_knowledge(self) -> None:
        self.knowledge.sync()

    def _resolve_execution(self) -> dict[str, Any]:
        from ..execution import select_execution_backend

        return select_execution_backend(
            os.environ.get("SIMJECTURE_DEFAULT_EXECUTION_BACKEND", "auto")
        )

    if TYPE_CHECKING:
        knowledge: Any
        execution: dict[str, Any]
    else:
        knowledge = cached_property(_resolve_knowledge)
        execution = cached_property(_resolve_execution)

    @contextmanager
    def lock(self) -> Iterator[None]:
        lock_state = self._lock_state
        if lock_state is None:
            lock_state = (threading.RLock(), {})
            self._lock_state = lock_state
        thread_lock, depths = lock_state
        tid = threading.get_ident()
        with thread_lock:
            depth = depths.get(tid, 0)
            if depth > 0:
                depths[tid] = depth + 1
                try:
                    yield
                finally:
                    depths[tid] -= 1
                return
            self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
            with (self.root / ".lock").open("a") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                depths[tid] = 1
                try:
                    yield
                finally:
                    depths.pop(tid, None)

    def directory(self, identifier: Any) -> Path:
        if not isinstance(identifier, str) or not re.fullmatch(r"[\w-]{1,100}", identifier):
            raise ValueError("Unknown project")
        path = self.projects_root / identifier
        meta = path / "project.json"
        if path.is_symlink() or meta.is_symlink() or not meta.is_file():
            raise ValueError("Unknown project")
        return path


    def select_agent(self, identifier: Any, payload: dict[str, Any]) -> dict[str, Any]:
        agent = super().select_agent(identifier, payload)
        if identifier is not None and self._session_pool is not None:
            self._session_pool.evict_matching(
                self.root,
                lambda key: (payload.get("update_all_models") or key.project_id == identifier)
                and (key.backend, key.model, key.reasoning_effort)
                != (agent["backend"], agent["model"], agent.get("reasoning_effort") or ""),
                finish_active=True,
            )
        return agent

    def _retire_api_sessions(self, old: dict[str, Any]) -> None:
        if self._session_pool is None:
            return
        current = self.api_config()
        if any(old.get(k) != current.get(k) for k in ("base_url", "api_key")):
            self._session_pool.evict_matching(
                self.root, lambda key: key.backend == "builtin", finish_active=True
            )

    def save_settings(self, payload: dict[str, Any]) -> dict[str, Any]:
        old = self.api_config()
        result = super().save_settings(payload)
        self._retire_api_sessions(old)
        return result

    def save_api(self, payload: dict[str, Any]) -> dict[str, Any]:
        # Reuse endpoint/key validation without overwriting the default CLI selection.
        base_url = text(payload, "base_url", 2000).rstrip("/")
        parsed = urlsplit(base_url)
        if (
            parsed.scheme not in {"http", "https"}
            or not parsed.hostname
            or parsed.username
            or parsed.password
            or parsed.query
            or parsed.fragment
        ):
            raise ValueError("Enter an HTTP(S) API base URL without embedded credentials")
        if parsed.scheme == "http" and parsed.hostname not in {"localhost", "127.0.0.1", "::1"}:
            raise ValueError("Use HTTPS for remote API endpoints")
        with self.lock():
            old = self.api_config()
            key = text(payload, "api_key", 8192)
            if not key and old.get("base_url") == base_url:
                key = old.get("api_key", "")
            private_json(self.api_path, dict(backend="builtin", base_url=base_url, api_key=key))
        self._retire_api_sessions(old)
        return self.settings()


def main() -> int:
    return run_tool_cli()


if __name__ == "__main__":
    raise SystemExit(main())
