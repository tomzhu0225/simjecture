"""Durable storage, writer lock, journal, budget, and index helpers for CampaignKernel."""

from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Iterator, Mapping
from contextlib import contextmanager, suppress
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ..fs_atomic import LockBusyError, ReentrantFileLock, atomic_write_text
from .types import (
    ACTION_JOURNAL_FILE,
    BUDGET_FILE,
    RUNTIME_SCHEMA_VERSION,
    CampaignBudgetExceededError,
)

if TYPE_CHECKING:
    from .types import KernelHostProtocol

    _StoreBase = KernelHostProtocol
else:
    _StoreBase = object


class KernelStoreMixin(_StoreBase):
    """Durable campaign journal, budget, writer locking, and index refresh."""

    @property
    def _campaign_root(self) -> Path | None:
        output = getattr(self.host, "output", None)
        if output is None:
            return None
        return Path(output).expanduser().resolve()

    def _get_writer_lock(self, root: Path) -> ReentrantFileLock:
        from ..campaign_jobs import CAMPAIGN_LOCK_FILE

        lock_path = root / CAMPAIGN_LOCK_FILE
        with self._writer_locks_guard:
            lock = self._writer_locks.get(lock_path)
            if lock is None:
                lock = ReentrantFileLock(lock_path, wait_seconds=0.0)
                self._writer_locks[lock_path] = lock
            return lock

    @property
    def _writer_lock_depth(self) -> int:
        root = self._campaign_root
        if root is None:
            return 0
        from ..campaign_jobs import CAMPAIGN_LOCK_FILE

        with self._writer_locks_guard:
            lock = self._writer_locks.get(root / CAMPAIGN_LOCK_FILE)
        return lock.depth if lock is not None else 0

    @contextmanager
    def _writer_lock(self, *, wait_seconds: float = 0.0) -> Iterator[None]:
        """Hold the campaign mutation lock, re-entrant and thread-safe within one kernel."""

        root = self._campaign_root
        if root is None:
            yield
            return
        from ..campaign_jobs import CampaignLockBusyError

        lock = self._get_writer_lock(root)
        try:
            lock.acquire(wait_seconds=max(0.0, wait_seconds))
        except LockBusyError as exc:
            raise CampaignLockBusyError(f"campaign writer lock is held: {lock.path}") from exc
        try:
            yield
        finally:
            lock.release()

    @staticmethod
    def _atomic_json_write(
        path: Path,
        payload: Mapping[str, Any],
        *,
        skip_if_unchanged: bool = False,
    ) -> None:
        encoded = (
            json.dumps(
                payload,
                ensure_ascii=False,
                allow_nan=False,
                indent=2,
                sort_keys=True,
                default=str,
            )
            + "\n"
        )
        if skip_if_unchanged and path.is_file() and not path.is_symlink():
            with suppress(OSError):
                if path.read_text(encoding="utf-8") == encoded:
                    return
        atomic_write_text(path, encoded, fsync=True, encoding="utf-8")

    def _load_action_journal(self) -> dict[str, Any]:
        root = self._campaign_root
        if root is None:
            return self._memory_journal
        path = root / ACTION_JOURNAL_FILE
        if not path.exists():
            return {
                "schema_version": RUNTIME_SCHEMA_VERSION,
                "next_sequence": 1,
                "operations": {},
            }
        if path.is_symlink() or not path.is_file():
            raise ValueError("action journal is not a regular file")
        payload = json.loads(path.read_text(encoding="utf-8"))
        if (
            payload.get("schema_version") != RUNTIME_SCHEMA_VERSION
            or not isinstance(payload.get("next_sequence"), int)
            or isinstance(payload.get("next_sequence"), bool)
            or payload["next_sequence"] < 1
            or not isinstance(payload.get("operations"), dict)
        ):
            raise ValueError("invalid durable action journal")
        valid_sequences: list[int] = []
        for record in payload["operations"].values():
            if not isinstance(record, Mapping):
                continue
            sequence = record.get("sequence")
            if isinstance(sequence, bool) or not isinstance(sequence, int) or sequence < 1:
                raise ValueError("action journal contains an invalid sequence")
            valid_sequences.append(sequence)
        if valid_sequences and max(valid_sequences) >= payload["next_sequence"]:
            raise ValueError("action journal sequence is not monotonic")
        return payload

    def _persist_action_journal(self, payload: Mapping[str, Any]) -> None:
        root = self._campaign_root
        if root is None:
            self._memory_journal = dict(payload)
            return
        self._atomic_json_write(
            root / ACTION_JOURNAL_FILE,
            payload,
            skip_if_unchanged=True,
        )

    def _load_budget(self) -> dict[str, Any]:
        root = self._campaign_root
        config = getattr(self.host, "config", None)
        max_actions = getattr(config, "max_iterations", None)
        max_wall = float(getattr(config, "max_wall_seconds", 21_600.0))
        max_command = float(getattr(config, "max_command_seconds", 600.0))
        defaults = {
            "schema_version": RUNTIME_SCHEMA_VERSION,
            "max_actions": max_actions,
            "max_wall_seconds": max_wall,
            "max_command_seconds": max_command,
            "action_count": 0,
            "accumulated_active_seconds": 0.0,
        }
        if root is None:
            return getattr(self, "_memory_budget", defaults)
        path = root / BUDGET_FILE
        if not path.exists():
            return defaults
        if path.is_symlink() or not path.is_file():
            raise ValueError("kernel budget is not a regular file")
        payload = json.loads(path.read_text(encoding="utf-8"))
        if payload.get("schema_version") != RUNTIME_SCHEMA_VERSION:
            raise ValueError("invalid kernel budget schema")
        if "accumulated_active_seconds" not in payload and "started_at" in payload:
            payload["accumulated_active_seconds"] = 0.0
            payload.pop("started_at", None)
        required = {
            "max_actions",
            "max_wall_seconds",
            "max_command_seconds",
            "action_count",
            "accumulated_active_seconds",
        }
        if not required.issubset(payload):
            raise ValueError("kernel budget is missing required fields")
        if not isinstance(payload["action_count"], int) or payload["action_count"] < 0:
            raise ValueError("kernel budget action_count is invalid")
        active_seconds = payload["accumulated_active_seconds"]
        if (
            isinstance(active_seconds, bool)
            or not isinstance(active_seconds, (int, float))
            or not math.isfinite(float(active_seconds))
            or float(active_seconds) < 0
        ):
            raise ValueError("kernel budget accumulated_active_seconds is invalid")
        if payload["max_actions"] != max_actions:
            raise ValueError("kernel action budget does not match the run contract")
        for key, expected in (
            ("max_wall_seconds", max_wall),
            ("max_command_seconds", max_command),
        ):
            if float(payload[key]) != expected:
                raise ValueError(f"kernel budget {key} does not match the run contract")
        return payload

    def _persist_budget(self, payload: Mapping[str, Any]) -> None:
        root = self._campaign_root
        if root is None:
            self._memory_budget = dict(payload)
            return
        self._atomic_json_write(root / BUDGET_FILE, payload, skip_if_unchanged=True)

    def _ensure_runtime_files(self) -> None:
        """Create the durable journal/budget without consuming an action."""

        journal = self._load_action_journal()
        if (
            self._campaign_root is not None
            and not (self._campaign_root / ACTION_JOURNAL_FILE).exists()
        ):
            self._persist_action_journal(journal)
        budget = self._load_budget()
        if self._campaign_root is not None and not (self._campaign_root / BUDGET_FILE).exists():
            self._persist_budget(budget)

    @staticmethod
    def _canonical_action(action: Any) -> dict[str, Any]:
        dumped = dict(action) if isinstance(action, Mapping) else action.model_dump(mode="json")
        if not isinstance(dumped, dict):
            raise TypeError("campaign action must serialize to an object")
        if dumped.get("input_artifacts") is None:
            dumped.pop("input_artifacts", None)
        return dumped

    @staticmethod
    def _operation_fingerprint(
        action_payload: Mapping[str, Any],
        timeout_seconds: float | None,
    ) -> str:
        encoded = json.dumps(
            {
                "action": dict(action_payload),
                "timeout_seconds": timeout_seconds,
            },
            ensure_ascii=False,
            allow_nan=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode()
        return hashlib.sha256(encoded).hexdigest()

    @staticmethod
    def _validate_operation_id(operation_id: str) -> str:
        if not isinstance(operation_id, str) or not operation_id.strip():
            raise ValueError("operation_id must be a non-empty string")
        if len(operation_id) > 256 or "\x00" in operation_id:
            raise ValueError("operation_id is invalid")
        return operation_id

    @staticmethod
    def _action_result_succeeded(result: Any) -> bool:
        if not isinstance(result, dict):
            return True
        execution = result.get("execution_result")
        if isinstance(execution, dict) and not KernelStoreMixin._action_result_succeeded(
            execution
        ):
            return False
        return not (
            result.get("timed_out") is True
            or result.get("workspace_exceeded") is True
            or (isinstance(result.get("returncode"), int) and result["returncode"] != 0)
        )

    def _remaining_wall_seconds(self, budget: Mapping[str, Any]) -> float:
        active = float(budget.get("accumulated_active_seconds", 0.0))
        return max(0.0, float(budget["max_wall_seconds"]) - active)

    def _charge_active_seconds(self, elapsed_seconds: float) -> None:
        """Persist actual action runtime without charging process downtime."""

        elapsed = max(0.0, float(elapsed_seconds))
        if not math.isfinite(elapsed):
            raise ValueError("active budget charge must be finite")
        budget = self._load_budget()
        budget["accumulated_active_seconds"] = (
            float(budget.get("accumulated_active_seconds", 0.0)) + elapsed
        )
        self._persist_budget(budget)

    def _effective_timeout(
        self,
        requested: float | None,
        *,
        budget: Mapping[str, Any] | None = None,
    ) -> float:
        current = budget or self._load_budget()
        remaining = self._remaining_wall_seconds(current)
        if remaining <= 0:
            raise CampaignBudgetExceededError("campaign wall-clock budget is exhausted")
        max_command = float(current["max_command_seconds"])
        selected = max_command if requested is None else float(requested)
        if not math.isfinite(selected) or selected <= 0:
            raise ValueError("timeout_seconds must be positive and finite")
        return min(selected, max_command, remaining)

    def _reserve_sequence(
        self,
        *,
        enforce_budget: bool = True,
    ) -> tuple[int, dict[str, Any], dict[str, Any]]:
        journal = self._load_action_journal()
        budget = self._load_budget()
        max_actions = budget.get("max_actions")
        count = int(budget.get("action_count", 0))
        if enforce_budget and max_actions is not None and count >= int(max_actions):
            raise CampaignBudgetExceededError("campaign action budget is exhausted")
        sequence = int(journal["next_sequence"])
        journal["next_sequence"] = sequence + 1
        if enforce_budget:
            budget["action_count"] = count + 1
        return sequence, journal, budget

    def _update_operation_record(
        self,
        journal: dict[str, Any],
        operation_id: str,
        *,
        status: str | None = None,
        result: Any = None,
        error: str | None = None,
        job_id: str | None = None,
    ) -> bool:
        record = journal["operations"].get(operation_id)
        if not isinstance(record, dict):
            return False
        changed = False
        if status is not None and record.get("status") != status:
            record["status"] = status
            changed = True
        if result is not None and record.get("result") != result:
            record["result"] = result
            changed = True
        if error is not None and record.get("error") != error:
            record["error"] = error
            changed = True
        if job_id is not None and record.get("job_id") != job_id:
            record["job_id"] = job_id
            changed = True
        if changed:
            record["updated_at"] = datetime.now(UTC).isoformat()
        return changed

    def _refresh_durable_indexes(self) -> None:
        """Reload worker-written indexes before the parent mutates or observes."""

        for attribute, loader_name in (
            ("_artifact_provenance", "_load_artifact_provenance"),
            ("_capability_preflights", "_load_capability_preflights"),
            ("_literature_searches", "_load_literature_searches"),
        ):
            loader = getattr(self.host, loader_name, None)
            if callable(loader):
                setattr(self.host, attribute, loader())
        claim_store = getattr(self.host, "claim_store", None)
        reload_ledger = getattr(claim_store, "_load_or_create", None)
        if claim_store is not None and callable(reload_ledger):
            claim_store._ledger = reload_ledger()
