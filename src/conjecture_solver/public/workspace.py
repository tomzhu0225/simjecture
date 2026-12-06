"""A tenant-scoped adapter for the normal workspace's presentation contract."""

from __future__ import annotations

from .workspace_dispatch import WorkspaceDispatchMixin
from .workspace_files import WorkspaceFilesMixin
from .workspace_policy import WorkspacePolicyMixin
from .workspace_studies import WorkspaceStudiesMixin

__all__ = ["HostedWorkspace"]


class HostedWorkspace(
    WorkspacePolicyMixin,
    WorkspaceFilesMixin,
    WorkspaceStudiesMixin,
    WorkspaceDispatchMixin,
):
    def is_owner(self, owner: str) -> bool:
        account = self.store.account(owner)
        return bool(
            account
            and str(account["github_id"])
            in {str(value) for value in self.settings().get("owner_github_ids", [])}
        )

    def _forbid(self, message: str) -> PermissionError:
        return PermissionError(message)
