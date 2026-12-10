"""Hosted workspace access policy, quotas, capabilities, and host protocol."""

from __future__ import annotations

import json
import threading
from collections import OrderedDict
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

from ..research_service import ResearchService
from .showcase import ShowcaseLibrary

_UNSET: Any = object()

if TYPE_CHECKING:

    class HostedWorkspaceHost(Protocol):
        store: Any
        settings: Any
        login: Any
        showcase: ShowcaseLibrary
        _cache_lock: threading.Lock
        _simulations_cache: OrderedDict[tuple[str, int | None], list[dict[str, Any]]]
        _projection_cache: OrderedDict[tuple[str, str], dict[str, Any]]
        _upload_locks: dict[str, threading.Lock]

        def provider(self) -> dict[str, Any]: ...
        def model_catalog(self) -> dict[str, Any]: ...
        def agent(self) -> dict[str, Any]: ...
        def limits(
            self,
            owner: str,
            *,
            account: Any = ...,
            is_owner: bool | None = None,
            settings: dict[str, Any] | None = None,
        ) -> dict[str, int | None]: ...
        def is_owner(
            self,
            owner: str,
            *,
            account: Any = ...,
            settings: dict[str, Any] | None = None,
        ) -> bool: ...
        def hosting(self, owner: str, *, account: Any = ...) -> dict[str, Any]: ...
        def require_project(self, identifier: Any, owner: str) -> dict[str, Any]: ...
        def require_job(self, identifier: Any, owner: str) -> dict[str, Any]: ...
        def service(self, job: dict[str, Any]) -> Any: ...
        def simulations(self, job: dict[str, Any]) -> list[dict[str, Any]]: ...
        def simulation(self, project_id: str, sim_id: Any, owner: str) -> dict[str, Any]: ...
        def project(
            self,
            identifier: str,
            owner: str,
            *,
            project: dict[str, Any] | None = None,
            account: Any = ...,
        ) -> dict[str, Any]: ...
        def citations(
            self, identifier: Any, jobs: list[dict[str, Any]]
        ) -> list[dict[str, Any]]: ...
        def files_root(self, identifier: str) -> Path: ...
        def project_files(self, identifier: str) -> list[dict[str, Any]]: ...
        def project_file(self, identifier: str, name: str, owner: str) -> Path: ...
        def _resolve_project_file(self, identifier: str, name: str) -> Path: ...
        def _file_sha256(self, path: Path) -> str: ...
        def artifact(self, identifier: str, relative: str, owner: str) -> Path: ...
        def bootstrap(
            self,
            owner: str,
            csrf: str,
            space: str = "personal",
            *,
            organization: Any = None,
        ) -> dict[str, Any]: ...
        def tools(self) -> list[dict[str, Any]]: ...
        def enqueue(
            self,
            owner: str,
            mode: str,
            text: str,
            project: str,
            action: Any = None,
            references: Any = None,
            *,
            organization: Any = None,
            project_row: dict[str, Any] | None = None,
        ) -> dict[str, Any]: ...
        def brief(self, p: dict[str, Any], values: dict[str, Any]) -> dict[str, Any]: ...
        def projection(
            self, job: dict[str, Any], *, root_revision: str | None = None
        ) -> dict[str, Any] | None: ...
        def campaigns(self, owner: str) -> list[dict[str, Any]]: ...
        def study(
            self, identifier: str, owner: str, *, since: str | None = None
        ) -> dict[str, Any]: ...
        def study_experiment(
            self, identifier: str, experiment_id: str, owner: str
        ) -> dict[str, Any]: ...
        def _forbid(self, message: str) -> PermissionError: ...
        def writing_enabled(self) -> bool: ...

    class _PolicyBase(HostedWorkspaceHost):
        pass
else:

    class _PolicyBase:
        pass


class WorkspacePolicyMixin(_PolicyBase):
    def __init__(self, store: Any, settings: Any, login: Any) -> None:
        self.store, self.login = store, login
        self._raw_settings = settings
        self._cache_lock = threading.Lock()
        self._provider_cache: tuple[tuple[int, int, int] | None, dict[str, Any]] | None = None
        self._settings_cache: tuple[tuple[int, int, int], dict[str, Any]] | None = None
        self._simulations_cache: OrderedDict[tuple[str, int | None], list[dict[str, Any]]] = (
            OrderedDict()
        )
        self._projection_cache: OrderedDict[tuple[str, str], dict[str, Any]] = OrderedDict()
        self._upload_locks: dict[str, threading.Lock] = {}
        self.settings = self._cached_settings
        self.showcase = ShowcaseLibrary(store, self.settings)

    def _cached_settings(self) -> dict[str, Any]:
        path = self.store.root / "settings.json"
        try:
            st = path.stat()
            sig = (st.st_ino, st.st_mtime_ns, st.st_size)
        except OSError:
            with self._cache_lock:
                self._settings_cache = None
            return self._raw_settings()
        with self._cache_lock:
            cached = self._settings_cache
            if cached is not None and cached[0] == sig:
                return dict(cached[1])
        data = self._raw_settings()
        with self._cache_lock:
            self._settings_cache = (sig, data)
        return dict(data)

    def provider(self) -> dict[str, Any]:
        p = self.store.root / "provider.json"
        try:
            st = p.stat()
            sig: tuple[int, int, int] | None = (st.st_ino, st.st_mtime_ns, st.st_size)
        except OSError:
            sig = None
        with self._cache_lock:
            cached = self._provider_cache
            if cached is not None and cached[0] == sig:
                return dict(cached[1])
        data = json.loads(p.read_text()) if sig is not None else {}
        with self._cache_lock:
            self._provider_cache = (sig, data)
        return dict(data)

    def model_catalog(self) -> dict[str, Any]:
        from .provider_config import public_model_catalog

        return public_model_catalog(self.provider())

    def agent(self) -> dict[str, Any]:
        from .provider_config import default_hosted_agent

        return default_hosted_agent(self.provider())

    def limits(
        self,
        owner: str,
        *,
        account: Any = _UNSET,
        is_owner: bool | None = None,
        settings: dict[str, Any] | None = None,
    ) -> dict[str, int | None]:
        cfg = self.settings() if settings is None else settings
        resolved = self.store.account(owner) if account is _UNSET else account
        owner_tier = (
            self.is_owner(owner, account=resolved, settings=cfg) if is_owner is None else is_owner
        )
        if owner_tier:
            return {"interactive": None, "research": None}
        member = bool(resolved)
        return {
            "interactive": cfg.get(
                "member_interactive" if member else "guest_interactive", 20 if member else 5
            ),
            "research": cfg.get(
                "member_research" if member else "guest_research", 2 if member else 1
            ),
        }

    def writing_enabled(self) -> bool:
        return bool(self.settings().get("writing_enabled"))

    def hosting(self, owner: str, *, account: Any = _UNSET) -> dict[str, Any]:
        cfg = self.settings()
        resolved = self.store.account(owner) if account is _UNSET else account
        owner_tier = self.is_owner(owner, account=resolved, settings=cfg)
        member = bool(resolved)
        quota = self.store.quota(
            owner,
            self.limits(owner, account=resolved, is_owner=owner_tier, settings=cfg),
        )
        quota.pop("key")
        if owner_tier:
            quota["tier"] = "owner"
        catalog = self.model_catalog()
        return {
            "account": resolved,
            "quota": quota,
            "login_available": self.login.ready(),
            "wall_seconds": None if owner_tier else cfg.get("wall_seconds", 600),
            "models": catalog["models"],
            "permissions": {
                "change_model": bool(catalog["can_change_model"]),
                "change_effort": bool(catalog["can_change_effort"]),
                "install_tools": False,
                "manage_machines": False,
                "upload_files": member,
                "general_execution": bool(cfg.get("executor_qualified")),
                "native_commands": False,
                "solver_development": False,
                "autonomous_swarm": False,
                "organize_projects": member,
                "knowledge": member,
                "project_files": False,
                "writing": bool(cfg.get("writing_enabled")),
            },
        }

    def require_project(self, identifier: Any, owner: str) -> dict[str, Any]:
        project = self.store.project(identifier, owner)
        if not project:
            raise LookupError("Project not found")
        return project

    def require_job(self, identifier: Any, owner: str) -> dict[str, Any]:
        job = self.store.job(identifier, owner=owner)
        if not job:
            raise LookupError("Study not found")
        return job

    def service(self, job: dict[str, Any]) -> Any:
        root = self.store.root / "jobs" / job["id"] / "study"
        return ResearchService(root) if (root / "research.json").exists() else None
