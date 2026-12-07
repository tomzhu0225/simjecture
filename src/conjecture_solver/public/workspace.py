"""A tenant-scoped adapter for the normal workspace's presentation contract."""

from __future__ import annotations

from typing import Any

from .workspace_dispatch import WorkspaceDispatchMixin
from .workspace_files import WorkspaceFilesMixin
from .workspace_policy import _UNSET, WorkspacePolicyMixin
from .workspace_studies import WorkspaceStudiesMixin

__all__ = ["HostedWorkspace"]


class HostedWorkspace(
    WorkspacePolicyMixin,
    WorkspaceFilesMixin,
    WorkspaceStudiesMixin,
    WorkspaceDispatchMixin,
):
    def is_owner(
        self,
        owner: str,
        *,
        account: Any = _UNSET,
        settings: dict[str, Any] | None = None,
    ) -> bool:
        resolved = self.store.account(owner) if account is _UNSET else account
        if not resolved:
            return False
        cfg = self.settings() if settings is None else settings
        return str(resolved["github_id"]) in {
            str(value) for value in cfg.get("owner_github_ids", [])
        }

    def _forbid(self, message: str) -> PermissionError:
        return PermissionError(message)
