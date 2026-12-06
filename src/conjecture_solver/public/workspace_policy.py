"""Hosted workspace access policy, quotas, capabilities, and host protocol."""

from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

from ..research_service import ResearchService

if TYPE_CHECKING:

    class HostedWorkspaceHost(Protocol):
        store: Any
        settings: Any
        login: Any

        def provider(self) -> dict[str, Any]: ...
        def agent(self) -> dict[str, Any]: ...
        def limits(self, owner: str) -> dict[str, int | None]: ...
        def is_owner(self, owner: str) -> bool: ...
        def hosting(self, owner: str) -> dict[str, Any]: ...
        def require_project(self, identifier: Any, owner: str) -> dict[str, Any]: ...
        def require_job(self, identifier: Any, owner: str) -> dict[str, Any]: ...
        def service(self, job: dict[str, Any]) -> Any: ...
        def simulations(self, job: dict[str, Any]) -> list[dict[str, Any]]: ...
        def project(self, identifier: str, owner: str) -> dict[str, Any]: ...
        def citations(
            self, identifier: Any, jobs: list[dict[str, Any]]
        ) -> list[dict[str, Any]]: ...
        def files_root(self, identifier: str) -> Path: ...
        def project_files(self, identifier: str) -> list[dict[str, Any]]: ...
        def project_file(self, identifier: str, name: str, owner: str) -> Path: ...
        def artifact(self, identifier: str, relative: str, owner: str) -> Path: ...
        def bootstrap(self, owner: str, csrf: str, space: str = "personal") -> dict[str, Any]: ...
        def tools(self) -> list[dict[str, Any]]: ...
        def enqueue(
            self,
            owner: str,
            mode: str,
            text: str,
            project: str,
            action: Any = None,
            references: Any = None,
        ) -> dict[str, Any]: ...
        def brief(self, p: dict[str, Any], values: dict[str, Any]) -> dict[str, Any]: ...
        def projection(self, job: dict[str, Any]) -> dict[str, Any] | None: ...
        def campaigns(self, owner: str) -> list[dict[str, Any]]: ...
        def study(self, identifier: str, owner: str) -> dict[str, Any]: ...
        def study_experiment(
            self, identifier: str, experiment_id: str, owner: str
        ) -> dict[str, Any]: ...
        def _forbid(self, message: str) -> PermissionError: ...

    class _PolicyBase(HostedWorkspaceHost):
        pass
else:

    class _PolicyBase:
        pass


class WorkspacePolicyMixin(_PolicyBase):
    def __init__(self, store: Any, settings: Any, login: Any) -> None:
        self.store, self.settings, self.login = store, settings, login

    def provider(self) -> dict[str, Any]:
        p = self.store.root / "provider.json"
        return json.loads(p.read_text()) if p.exists() else {}

    def agent(self) -> dict[str, Any]:
        return {
            "backend": "builtin",
            "model": self.provider().get("model", ""),
            "reasoning_effort": "",
        }

    def limits(self, owner: str) -> dict[str, int | None]:
        p = self.settings()
        if self.is_owner(owner):
            return {"interactive": None, "research": None}
        member = bool(self.store.account(owner))
        return {
            "interactive": p.get(
                "member_interactive" if member else "guest_interactive", 20 if member else 5
            ),
            "research": p.get(
                "member_research" if member else "guest_research", 2 if member else 1
            ),
        }

    def hosting(self, owner: str) -> dict[str, Any]:
        quota = self.store.quota(owner, self.limits(owner))
        quota.pop("key")
        if self.is_owner(owner):
            quota["tier"] = "owner"
        return {
            "account": self.store.account(owner),
            "quota": quota,
            "login_available": self.login.ready(),
            "wall_seconds": None
            if self.is_owner(owner)
            else self.settings().get("wall_seconds", 600),
            "permissions": {
                "change_model": False,
                "install_tools": False,
                "manage_machines": False,
                "upload_files": bool(self.store.account(owner)),
                "general_execution": bool(self.settings().get("executor_qualified")),
                "native_commands": False,
                "solver_development": False,
                "autonomous_swarm": False,
                "organize_projects": bool(self.store.account(owner)),
                "knowledge": bool(self.store.account(owner)),
                "project_files": False,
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
