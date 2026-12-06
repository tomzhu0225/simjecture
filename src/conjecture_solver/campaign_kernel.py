"""Model-independent execution kernel for a durable MVP campaign.

``MVPAgentRunner`` owns the model conversation and the report loop.  This
module owns the boundary between a typed action and the scientific workspace.
Implementation mixins live in ``conjecture_solver.kernel`` while this module
preserves the complete ``CampaignKernel`` class surface, exceptions, and
schema constants.
"""

from __future__ import annotations

import threading
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from .fs_atomic import ReentrantFileLock
from .kernel import (
    ACTION_JOURNAL_FILE,
    BUDGET_FILE,
    RESOURCE_SNAPSHOT_DIRECTORY,
    RESOURCE_SNAPSHOT_RECORD,
    RUNTIME_SCHEMA_VERSION,
    SNAPSHOT_MAX_ARTIFACTS,
    SNAPSHOT_MAX_JOBS,
    SNAPSHOT_MAX_LITERATURE_SEARCHES,
    CampaignBudgetExceededError,
    CampaignOperationFailedError,
    CampaignOperationInProgressError,
    CampaignWriterBusyError,
    KernelAdjudicationMixin,
    KernelJobsMixin,
    KernelObservationsMixin,
    KernelOperationsMixin,
    KernelResourcesMixin,
    KernelStoreMixin,
    _failed_operation_replay_message,
)

__all__ = [
    "ACTION_JOURNAL_FILE",
    "BUDGET_FILE",
    "RESOURCE_SNAPSHOT_DIRECTORY",
    "RESOURCE_SNAPSHOT_RECORD",
    "RUNTIME_SCHEMA_VERSION",
    "SNAPSHOT_MAX_ARTIFACTS",
    "SNAPSHOT_MAX_JOBS",
    "SNAPSHOT_MAX_LITERATURE_SEARCHES",
    "CampaignBudgetExceededError",
    "CampaignKernel",
    "CampaignOperationFailedError",
    "CampaignOperationInProgressError",
    "CampaignWriterBusyError",
    "_failed_operation_replay_message",
]


class CampaignKernel(
    KernelObservationsMixin,
    KernelAdjudicationMixin,
    KernelOperationsMixin,
    KernelJobsMixin,
    KernelResourcesMixin,
    KernelStoreMixin,
):
    """Execute model-neutral campaign actions against an existing MVP host."""

    def __init__(self, host: Any) -> None:
        if host is None:
            raise TypeError("CampaignKernel requires an execution host")
        self.host = host
        self._job_supervisor: Any | None = None
        self._writer_locks: dict[Path, ReentrantFileLock] = {}
        self._writer_locks_guard = threading.Lock()
        self._authenticated_worker_jobs: set[str] = set()
        self._reconciled_terminal_jobs: dict[str, str] = {}
        self._memory_journal: dict[str, Any] = {
            "schema_version": RUNTIME_SCHEMA_VERSION,
            "next_sequence": 1,
            "operations": {},
        }

    @classmethod
    def open(
        cls,
        host: Any | None = None,
        *,
        workspace: str | Path | None = None,
        root: str | Path | None = None,
        output: str | Path | None = None,
        campaign: str | Path | None = None,
        hypothesis: str | None = None,
        config: Any | Mapping[str, Any] | None = None,
        skills: Any | None = None,
        capabilities: Any | None = None,
        literature_search: Any | None = None,
        guided_commissioning: Any | None = None,
        **_ignored: Any,
    ) -> CampaignKernel:
        """Open a kernel over a runner or durable operator campaign."""

        if host is None:
            target = cls._resolve_target(
                workspace=workspace,
                root=root,
                output=output,
                campaign=campaign,
            )
            from .campaign_jobs import CampaignInterprocessLock

            if (
                guided_commissioning is not None
                and "package.json" in guided_commissioning.spec.files
            ):
                raise ValueError("Guided package uses reserved snapshot manifest path package.json")
            with CampaignInterprocessLock(target):
                host = cls._build_standalone_host(
                    workspace=workspace,
                    root=root,
                    output=output,
                    campaign=campaign,
                    hypothesis=hypothesis,
                    config=config,
                    skills=skills,
                    capabilities=capabilities,
                    literature_search=literature_search,
                    guided_commissioning=guided_commissioning,
                )
                kernel = cls(host)
                kernel.initialize()
                if guided_commissioning is not None:
                    spec_path = target / "guided_commissioning_input" / "package.json"
                    spec_path.write_text(guided_commissioning.spec.model_dump_json(indent=2))
                kernel._ensure_runtime_files()
                kernel._persist_resource_roots()
                return kernel
        kernel = cls(host)
        with kernel._writer_lock():
            kernel.initialize()
            kernel._ensure_runtime_files()
            kernel._persist_resource_roots()
        return kernel

    @classmethod
    def open_existing(
        cls,
        *,
        workspace: str | Path | None = None,
        root: str | Path | None = None,
        output: str | Path | None = None,
        campaign: str | Path | None = None,
    ) -> CampaignKernel:
        """Reopen an initialized campaign without locking during reconstruction."""

        target = cls._resolve_target(
            workspace=workspace,
            root=root,
            output=output,
            campaign=campaign,
        )
        required_files = (
            "mvp_manifest.json",
            "hypothesis_ledger.json",
            ACTION_JOURNAL_FILE,
            BUDGET_FILE,
            cls._resource_file(target).name,
        )
        for name in required_files:
            path = target / name
            if path.is_symlink() or not path.is_file():
                raise ValueError(f"existing campaign is missing initialized file: {name}")

        host = cls._build_standalone_host(
            workspace=target,
            root=None,
            output=None,
            campaign=None,
            hypothesis=None,
            config=None,
            skills=None,
            capabilities=None,
            literature_search=None,
        )
        kernel = cls(host)

        from .campaign_jobs import CampaignInterprocessLock

        with CampaignInterprocessLock(target):
            kernel.initialize()
            kernel._persist_resource_roots()
        return kernel

    @property
    def hypothesis(self) -> str:
        return self.host.hypothesis

    @property
    def manifest_path(self) -> Any:
        return self.host.manifest_path

    @property
    def artifact_provenance_path(self) -> Any:
        return self.host.artifact_provenance_path

    @property
    def claim_store(self) -> Any:
        return self.host.claim_store

    @property
    def skills(self) -> Any:
        return self.host.skills

    @property
    def capabilities(self) -> Any:
        return self.host.capabilities

    def initialize(self) -> None:
        """Validate/create the immutable run manifest and guided input."""

        self._prepare_host_resources()
        self.host._initialize()
        self._persist_resource_roots()
