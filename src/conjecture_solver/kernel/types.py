"""Exceptions, constants, and typing protocols for the campaign kernel."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from contextlib import AbstractContextManager
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

if TYPE_CHECKING:
    import threading

    from ..fs_atomic import ReentrantFileLock


class CampaignWriterBusyError(RuntimeError):
    """A second mutating action would race a durable campaign writer."""


class CampaignOperationInProgressError(RuntimeError):
    """An operation id names an action whose outcome is not yet known."""


class CampaignOperationFailedError(RuntimeError):
    """An idempotent operation previously failed and must not be rerun."""


class CampaignBudgetExceededError(RuntimeError):
    """The durable campaign action or wall-clock budget is exhausted."""


def _failed_operation_replay_message(operation_id: str, error: object) -> str:
    """Explain immutable failed receipts without inviting an unsafe replay."""

    detail = str(error).strip() or "the earlier action failed"
    return (
        f"operation_id {operation_id!r} is a durable failed receipt and cannot be "
        f"rerun: {detail}. Reusing this operation_id only replays that failure; "
        "after correcting the action or changing campaign preconditions, submit "
        "the action with a new operation_id."
    )


ACTION_JOURNAL_FILE = "action_journal.json"
BUDGET_FILE = "kernel_budget.json"
RUNTIME_SCHEMA_VERSION = "0.1.0"
SNAPSHOT_MAX_ARTIFACTS = 12
SNAPSHOT_MAX_JOBS = 16
SNAPSHOT_MAX_LITERATURE_SEARCHES = 4
RESOURCE_SNAPSHOT_DIRECTORY = "kernel_resource_snapshot"
RESOURCE_SNAPSHOT_RECORD = "snapshot.json"


if TYPE_CHECKING:

    class KernelHostProtocol(Protocol):
        """Structural contract shared across CampaignKernel mixins."""

        host: Any
        _job_supervisor: Any | None
        _writer_locks: dict[Path, ReentrantFileLock]
        _writer_locks_guard: threading.Lock
        _authenticated_worker_jobs: set[str]
        _reconciled_terminal_jobs: dict[str, str]
        _memory_journal: dict[str, Any]
        _memory_budget: dict[str, Any]

        @property
        def hypothesis(self) -> str: ...
        @property
        def claim_store(self) -> Any: ...
        @property
        def skills(self) -> Any: ...
        @property
        def capabilities(self) -> Any: ...
        @property
        def _campaign_root(self) -> Path | None: ...
        def _writer_lock(
            self, *, wait_seconds: float = 0.0
        ) -> AbstractContextManager[None]: ...
        @staticmethod
        def _atomic_json_write(path: Path, payload: Mapping[str, Any]) -> None: ...
        def _load_action_journal(self) -> dict[str, Any]: ...
        def _persist_action_journal(self, payload: Mapping[str, Any]) -> None: ...
        def _load_budget(self) -> dict[str, Any]: ...
        def _persist_budget(self, payload: Mapping[str, Any]) -> None: ...
        @staticmethod
        def _canonical_action(action: Any) -> dict[str, Any]: ...
        @staticmethod
        def _operation_fingerprint(
            action_payload: Mapping[str, Any], timeout_seconds: float | None
        ) -> str: ...
        @staticmethod
        def _validate_operation_id(operation_id: str) -> str: ...
        @staticmethod
        def _action_result_succeeded(result: Any) -> bool: ...
        def _remaining_wall_seconds(self, budget: Mapping[str, Any]) -> float: ...
        def _charge_active_seconds(self, elapsed_seconds: float) -> None: ...
        def _effective_timeout(
            self, requested: float | None, *, budget: Mapping[str, Any] | None = None
        ) -> float: ...
        def _reserve_sequence(
            self, *, enforce_budget: bool = True
        ) -> tuple[int, dict[str, Any], dict[str, Any]]: ...
        def _update_operation_record(
            self,
            journal: dict[str, Any],
            operation_id: str,
            *,
            status: str | None = None,
            result: Any = None,
            error: str | None = None,
            job_id: str | None = None,
        ) -> bool: ...
        def _refresh_durable_indexes(self) -> None: ...
        def _finalize_host_operation(
            self, operation_id: str, status: str, *, job_id: str | None
        ) -> None: ...
        def _reconcile_jobs_locked(self) -> None: ...
        def _jobs(self) -> Any: ...
        def _active_job_states(
            self, *, exclude_operation_id: str | None = None
        ) -> tuple[Any, ...]: ...
        def _assert_writer_available(
            self, *, exclude_operation_id: str | None = None
        ) -> None: ...
        def job_status(self, job_id: str) -> Any: ...
        def job_report(self, job_id: str) -> dict[str, Any]: ...
        def cancel_job(self, job_id: str) -> Any: ...
        @staticmethod
        def _normalize_action(action: Any) -> Any: ...
        def _execute_operation_locked(
            self,
            operation_id: str,
            action: Any,
            *,
            timeout_seconds: float | None,
            progress_callback: Callable[[dict[str, Any]], None] | None,
            legacy_iteration: int | None = None,
            job_id: str | None = None,
            defer_provenance: bool = False,
        ) -> dict[str, Any]: ...
