"""Action execution, idempotent operation chronology, and snapshots for CampaignKernel."""

from __future__ import annotations

import json
import math
import time
from collections.abc import Callable, Mapping
from contextlib import suppress
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from .types import (
    SNAPSHOT_MAX_ARTIFACTS,
    SNAPSHOT_MAX_JOBS,
    SNAPSHOT_MAX_LITERATURE_SEARCHES,
    CampaignOperationFailedError,
    CampaignOperationInProgressError,
    CampaignWriterBusyError,
    _failed_operation_replay_message,
)

if TYPE_CHECKING:
    from ..mvp_agent import MVPAgentAction
    from .types import KernelHostProtocol

    _OperationsBase = KernelHostProtocol
else:
    _OperationsBase = object


class KernelOperationsMixin(_OperationsBase):
    """Typed action execution, operation idempotency, cancellation, and campaign snapshots."""

    def _finalize_host_operation(
        self,
        operation_id: str,
        status: str,
        *,
        job_id: str | None,
    ) -> None:
        callback = getattr(self.host, "_finalize_operation_provenance", None)
        if callable(callback):
            callback(operation_id, status, job_id=job_id)

    def recover_interrupted_action(self) -> None:
        """Record an unreceipted action outcome before a resumed campaign runs."""

        self.host._recover_interrupted_action()

    def read_workspace_image(self, path: str) -> dict[str, Any]:
        """Return a bounded image for inspection without changing evidence state."""
        from ..workspace_images import read_workspace_image

        return read_workspace_image(self.host.sandbox.root, path)

    def perform(
        self,
        action: MVPAgentAction,
        *,
        iteration: int,
        timeout_seconds: float = 600.0,
        progress_callback: Callable[[dict[str, Any]], None] | None = None,
        _operation_id: str | None = None,
    ) -> dict[str, Any]:
        """Run one typed action with all existing MVP safety invariants."""

        action = self._normalize_action(action)
        if _operation_id is not None:
            operation_id = self._validate_operation_id(_operation_id)
            with self._writer_lock():
                self._reconcile_jobs_locked()
                try:
                    return self._execute_operation_locked(
                        operation_id,
                        action,
                        timeout_seconds=timeout_seconds,
                        progress_callback=progress_callback,
                        legacy_iteration=iteration,
                    )
                finally:
                    self._reconcile_jobs_locked()
        if self._action_mutates_campaign(action):
            with self._writer_lock():
                self._reconcile_jobs_locked()
                self._assert_writer_available()
                try:
                    return self._run_host_action(
                        action,
                        iteration=iteration,
                        timeout_seconds=timeout_seconds,
                        progress_callback=progress_callback,
                    )
                finally:
                    self._reconcile_jobs_locked()
        return self._run_host_action(
            action,
            iteration=iteration,
            timeout_seconds=timeout_seconds,
            progress_callback=progress_callback,
        )

    execute = perform

    @staticmethod
    def _normalize_action(action: Any) -> Any:
        if isinstance(action, Mapping):
            from ..mvp_agent import parse_mvp_action

            return parse_mvp_action(json.dumps(dict(action), separators=(",", ":")))
        return action

    def _run_host_action(
        self,
        action: Any,
        *,
        iteration: int,
        timeout_seconds: float,
        progress_callback: Callable[[dict[str, Any]], None] | None = None,
        operation_id: str | None = None,
    ) -> dict[str, Any]:
        marker = object()
        previous = getattr(self.host, "_kernel_operation_id", marker)
        if operation_id is not None:
            self.host._kernel_operation_id = operation_id
        try:
            self.host._enforce_literature_startup(action)
            if getattr(
                getattr(self.host, "config", None), "require_independent_contract_review", False
            ):
                from ..scientific_review import ScientificReviews

                ScientificReviews(self.host).guard(action)
            return self.host._perform_compat(
                action,
                iteration=iteration,
                timeout_seconds=timeout_seconds,
                progress_callback=progress_callback,
            )
        finally:
            if operation_id is not None:
                if previous is marker:
                    with suppress(AttributeError):
                        delattr(self.host, "_kernel_operation_id")
                else:
                    self.host._kernel_operation_id = previous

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
    ) -> dict[str, Any]:
        action_payload = self._canonical_action(action)
        fingerprint = self._operation_fingerprint(action_payload, timeout_seconds)
        journal = self._load_action_journal()
        existing = (journal.get("operations") or {}).get(operation_id)
        if existing is not None:
            if not isinstance(existing, Mapping) or existing.get("fingerprint") != fingerprint:
                from ..campaign_jobs import JobConflictError

                raise JobConflictError(
                    f"operation_id {operation_id!r} already names a different action"
                )
            existing_status = str(existing.get("status", ""))
            if existing_status in {"succeeded", "failed", "cancelled"}:
                if isinstance(existing.get("result"), Mapping):
                    return dict(existing["result"])
                if existing_status == "failed":
                    raise CampaignOperationFailedError(
                        _failed_operation_replay_message(
                            operation_id,
                            existing.get("error") or "the earlier action failed",
                        )
                    )
                raise CampaignOperationInProgressError(
                    f"operation {operation_id!r} has no durable replay result"
                )
            if existing_status == "outcome_unknown":
                raise CampaignOperationInProgressError(
                    f"operation {operation_id!r} has an unknown outcome and cannot rerun"
                )
            if job_id is None or existing.get("job_id") != job_id:
                raise CampaignOperationInProgressError(
                    f"operation {operation_id!r} is already {existing_status or 'in progress'}"
                )
            if existing_status not in {"submitted", "queued"}:
                raise CampaignOperationInProgressError(
                    f"operation {operation_id!r} cannot be rerun from {existing_status}"
                )
            sequence = int(existing["sequence"])
            budget = self._load_budget()
            effective_timeout = self._effective_timeout(timeout_seconds, budget=budget)
            journal["operations"][operation_id]["effective_timeout_seconds"] = effective_timeout
            journal["operations"][operation_id]["status"] = "running"
            journal["operations"][operation_id]["updated_at"] = datetime.now(UTC).isoformat()
            self._persist_action_journal(journal)
        else:
            if self._action_mutates_campaign(action):
                self._assert_writer_available(exclude_operation_id=operation_id)
            sequence, journal, budget = self._reserve_sequence()
            effective_timeout = self._effective_timeout(timeout_seconds, budget=budget)
            now = datetime.now(UTC).isoformat()
            journal["operations"][operation_id] = {
                "operation_id": operation_id,
                "sequence": sequence,
                "fingerprint": fingerprint,
                "action": action_payload,
                "requested_timeout_seconds": timeout_seconds,
                "effective_timeout_seconds": effective_timeout,
                "status": "running",
                "job_id": job_id,
                "created_at": now,
                "updated_at": now,
            }
            self._persist_budget(budget)
            self._persist_action_journal(journal)
        call_iteration = sequence if legacy_iteration is None else legacy_iteration
        try:
            result = self._run_host_action(
                action,
                iteration=call_iteration,
                timeout_seconds=effective_timeout,
                progress_callback=progress_callback,
                operation_id=operation_id,
            )
            status = "succeeded" if self._action_result_succeeded(result) else "failed"
        except Exception as error:
            detail = f"{type(error).__name__}: {error}"
            self._update_operation_record(
                journal,
                operation_id,
                status="failed",
                error=detail,
                job_id=job_id,
            )
            self._persist_action_journal(journal)
            if job_id is None and not defer_provenance:
                self._finalize_host_operation(operation_id, "failed", job_id=None)
            raise
        self._update_operation_record(
            journal,
            operation_id,
            status=status,
            result=result,
            job_id=job_id,
        )
        self._persist_action_journal(journal)
        if job_id is None and not defer_provenance:
            self._finalize_host_operation(operation_id, status, job_id=None)
        return result

    def _prepare_detached_operation_locked(
        self,
        operation_id: str,
        action: Any,
        *,
        timeout_seconds: float | None,
        job_id: str,
    ) -> tuple[int, float, str]:
        """Claim a supervisor-reserved operation without running it under flock."""

        from ..campaign_jobs import JobConflictError

        action_payload = self._canonical_action(action)
        fingerprint = self._operation_fingerprint(action_payload, timeout_seconds)
        journal = self._load_action_journal()
        record = journal.get("operations", {}).get(operation_id)
        if not isinstance(record, dict):
            raise CampaignOperationInProgressError(
                f"detached operation {operation_id!r} has no supervisor reservation"
            )
        if record.get("fingerprint") != fingerprint:
            raise JobConflictError(
                f"operation_id {operation_id!r} already names a different action"
            )
        if record.get("job_id") != job_id:
            raise CampaignOperationInProgressError(
                f"operation {operation_id!r} is bound to a different durable job"
            )
        status = str(record.get("status", ""))
        if status not in {"submitted", "queued"}:
            if status == "failed":
                raise CampaignOperationFailedError(
                    _failed_operation_replay_message(
                        operation_id,
                        record.get("error") or "the earlier action failed",
                    )
                )
            raise CampaignOperationInProgressError(
                f"operation {operation_id!r} cannot start from {status or 'unknown'}"
            )
        sequence = record.get("sequence")
        if not isinstance(sequence, int) or sequence < 1:
            raise ValueError("detached operation has an invalid durable sequence")
        budget = self._load_budget()
        effective_timeout = self._effective_timeout(timeout_seconds, budget=budget)
        record["status"] = "running"
        record["effective_timeout_seconds"] = effective_timeout
        record["updated_at"] = datetime.now(UTC).isoformat()
        self._persist_action_journal(journal)
        return sequence, effective_timeout, fingerprint

    def _finish_detached_operation_locked(
        self,
        operation_id: str,
        *,
        fingerprint: str,
        job_id: str,
        status: str,
        result: Mapping[str, Any] | None = None,
        error: str | None = None,
    ) -> None:
        """Persist a detached result without overwriting concurrent control actions."""

        journal = self._load_action_journal()
        record = journal.get("operations", {}).get(operation_id)
        if (
            not isinstance(record, dict)
            or record.get("fingerprint") != fingerprint
            or record.get("job_id") != job_id
        ):
            raise ValueError("detached operation reservation changed during execution")
        self._update_operation_record(
            journal,
            operation_id,
            status=status,
            result=dict(result) if result is not None else None,
            error=error,
            job_id=job_id,
        )
        self._persist_action_journal(journal)

    def _execute_detached_operation(
        self,
        operation_id: str,
        action: Any,
        *,
        timeout_seconds: float | None,
        progress_callback: Callable[[dict[str, Any]], None] | None,
        job_id: str,
    ) -> dict[str, Any]:
        """Run one leased writer job while leaving status/cancellation responsive."""

        with self._writer_lock(wait_seconds=30.0):
            self._reconcile_jobs_locked()
            self._assert_writer_available(exclude_operation_id=operation_id)
            sequence, effective_timeout, fingerprint = self._prepare_detached_operation_locked(
                operation_id,
                action,
                timeout_seconds=timeout_seconds,
                job_id=job_id,
            )
        active_started = time.monotonic()
        try:
            result = self._run_host_action(
                action,
                iteration=sequence,
                timeout_seconds=effective_timeout,
                progress_callback=progress_callback,
                operation_id=operation_id,
            )
            status = "succeeded" if self._action_result_succeeded(result) else "failed"
        except Exception as error:
            detail = f"{type(error).__name__}: {error}"
            with self._writer_lock(wait_seconds=30.0):
                self._finish_detached_operation_locked(
                    operation_id,
                    fingerprint=fingerprint,
                    job_id=job_id,
                    status="failed",
                    error=detail,
                )
                self._charge_active_seconds(time.monotonic() - active_started)
            raise
        with self._writer_lock(wait_seconds=30.0):
            self._finish_detached_operation_locked(
                operation_id,
                fingerprint=fingerprint,
                job_id=job_id,
                status=status,
                result=result,
            )
            self._charge_active_seconds(time.monotonic() - active_started)
        return result

    def execute_operation(
        self,
        operation_id: str,
        action: Any,
        *,
        timeout_seconds: float | None = None,
        progress_callback: Callable[[dict[str, Any]], None] | None = None,
        _job_id: str | None = None,
        _defer_provenance: bool = False,
    ) -> dict[str, Any]:
        """Execute one idempotent kernel operation with a durable sequence."""

        operation_id = self._validate_operation_id(operation_id)
        if isinstance(action, Mapping) and action.get("action") == "cancel_job":
            return self._execute_cancel_operation(
                operation_id,
                action,
                timeout_seconds=timeout_seconds,
            )
        action = self._normalize_action(action)
        if _job_id is not None:
            if not _defer_provenance:
                raise ValueError("detached operations must defer provenance finalization")
            return self._execute_detached_operation(
                operation_id,
                action,
                timeout_seconds=timeout_seconds,
                progress_callback=progress_callback,
                job_id=_job_id,
            )
        with self._writer_lock():
            self._reconcile_jobs_locked()
            if self._action_mutates_campaign(action):
                self._assert_writer_available(exclude_operation_id=operation_id)
            active_started = time.monotonic()
            try:
                return self._execute_operation_locked(
                    operation_id,
                    action,
                    timeout_seconds=timeout_seconds,
                    progress_callback=progress_callback,
                    job_id=_job_id,
                    defer_provenance=_defer_provenance,
                )
            finally:
                self._charge_active_seconds(time.monotonic() - active_started)
                self._reconcile_jobs_locked()

    def _execute_cancel_operation(
        self,
        operation_id: str,
        action: Mapping[str, Any],
        *,
        timeout_seconds: float | None,
    ) -> dict[str, Any]:
        job_id = action.get("job_id")
        if not isinstance(job_id, str) or not job_id:
            raise ValueError("cancel_job operation requires a job_id")
        action_payload = {"action": "cancel_job", "job_id": job_id}
        fingerprint = self._operation_fingerprint(action_payload, timeout_seconds)
        with self._writer_lock():
            journal = self._load_action_journal()
            existing = (journal.get("operations") or {}).get(operation_id)
            if existing is not None:
                if existing.get("fingerprint") != fingerprint:
                    from ..campaign_jobs import JobConflictError

                    raise JobConflictError(
                        f"operation_id {operation_id!r} already names a different action"
                    )
                if isinstance(existing.get("result"), Mapping):
                    return dict(existing["result"])
                if existing.get("status") == "failed":
                    raise CampaignOperationFailedError(
                        _failed_operation_replay_message(
                            operation_id,
                            existing.get("error") or "the earlier cancellation failed",
                        )
                    )
                raise CampaignOperationInProgressError(
                    f"operation {operation_id!r} is already in progress"
                )
            sequence, journal, budget = self._reserve_sequence(enforce_budget=False)
            max_command = float(budget["max_command_seconds"])
            if timeout_seconds is None:
                effective = max_command
            else:
                selected = float(timeout_seconds)
                if not math.isfinite(selected) or selected <= 0:
                    raise ValueError("timeout_seconds must be positive and finite")
                effective = min(selected, max_command)
            now = datetime.now(UTC).isoformat()
            journal["operations"][operation_id] = {
                "operation_id": operation_id,
                "sequence": sequence,
                "fingerprint": fingerprint,
                "action": action_payload,
                "requested_timeout_seconds": timeout_seconds,
                "effective_timeout_seconds": effective,
                "status": "running",
                "created_at": now,
                "updated_at": now,
            }
            self._persist_budget(budget)
            self._persist_action_journal(journal)
        active_started = time.monotonic()
        try:
            state = self.cancel_job(job_id)
        except Exception as error:
            with self._writer_lock(wait_seconds=30.0):
                journal = self._load_action_journal()
                self._update_operation_record(
                    journal,
                    operation_id,
                    status="failed",
                    error=f"{type(error).__name__}: {error}",
                )
                self._persist_action_journal(journal)
                self._charge_active_seconds(time.monotonic() - active_started)
            raise
        result = state.model_dump(mode="json") if hasattr(state, "model_dump") else dict(state)
        status = getattr(getattr(state, "status", None), "value", "failed")
        operation_status = "failed" if status in {"outcome_unknown", "failed"} else "succeeded"
        with self._writer_lock(wait_seconds=30.0):
            journal = self._load_action_journal()
            self._update_operation_record(
                journal,
                operation_id,
                status=operation_status,
                result=result,
            )
            self._persist_action_journal(journal)
            self._charge_active_seconds(time.monotonic() - active_started)
        return result

    def manifest(self) -> dict[str, Any]:
        """Return the immutable run identity that will be persisted."""

        return self.host._manifest()

    def snapshot(self) -> dict[str, Any]:
        """Return a read-only projection for supervisors and attachers."""

        all_states: list[Any] = []
        jobs_projection: list[dict[str, Any]] = []
        budget = self._load_budget()
        if self._campaign_root is not None or self._job_supervisor is not None:
            with self._writer_lock(wait_seconds=2.0):
                self._reconcile_jobs_locked()
                all_states = sorted(
                    self._jobs().jobs(),
                    key=lambda item: (item.created_at, item.job_id),
                )
                active_states = [state for state in all_states if not state.status.terminal]
                active_ids = {state.job_id for state in active_states}
                terminal_states = [
                    state for state in reversed(all_states) if state.job_id not in active_ids
                ]
                states = (
                    active_states
                    + terminal_states[: max(0, SNAPSHOT_MAX_JOBS - len(active_states))]
                )[:SNAPSHOT_MAX_JOBS]
                jobs_projection = [state.model_dump(mode="json") for state in states]
                budget = self._load_budget()
        max_actions = budget.get("max_actions")
        action_count = int(budget.get("action_count", 0))
        remaining_actions = (
            None if max_actions is None else max(0, int(max_actions) - action_count)
        )
        raw_provenance = self.host._artifact_provenance
        raw_artifacts = raw_provenance.get("artifacts", {})
        artifact_items = list(raw_artifacts.items()) if isinstance(raw_artifacts, Mapping) else []
        artifact_provenance = {
            **{key: value for key, value in raw_provenance.items() if key != "artifacts"},
            "artifact_count": len(artifact_items),
            "artifacts_truncated": len(artifact_items) > SNAPSHOT_MAX_ARTIFACTS,
            "artifacts": dict(artifact_items[-SNAPSHOT_MAX_ARTIFACTS:]),
        }
        literature_records: list[dict[str, Any]] = []
        for record in self.host._literature_searches:
            payload = record.model_dump(mode="json")
            sources = payload.pop("sources", [])
            payload["source_count"] = len(sources)
            payload["sources"] = [
                {
                    key: source.get(key)
                    for key in (
                        "id",
                        "kind",
                        "provider",
                        "title",
                        "publication_year",
                        "doi",
                        "url",
                    )
                }
                for source in sources[:5]
            ]
            literature_records.append(payload)
        claim_store = self.claim_store
        return {
            "hypothesis": self.hypothesis,
            "manifest": self.manifest(),
            "claim_ledger": claim_store.ledger.compact_summary(max_claims=12),
            "skill_hashes": dict(self.skills.hashes),
            "capability_hashes": dict(self.capabilities.hashes),
            "artifact_provenance": artifact_provenance,
            "literature_search_count": len(literature_records),
            "literature_searches_truncated": (
                len(literature_records) > SNAPSHOT_MAX_LITERATURE_SEARCHES
            ),
            "literature_searches": literature_records[-SNAPSHOT_MAX_LITERATURE_SEARCHES:],
            "job_count": len(all_states),
            "jobs_truncated": len(all_states) > len(jobs_projection),
            "jobs": jobs_projection,
            "budget": {
                "max_actions": max_actions,
                "action_count": action_count,
                "remaining_actions": remaining_actions,
                "max_wall_seconds": float(budget["max_wall_seconds"]),
                "accumulated_active_seconds": float(
                    budget.get("accumulated_active_seconds", 0.0)
                ),
                "remaining_wall_seconds": self._remaining_wall_seconds(budget),
                "max_command_seconds": float(budget["max_command_seconds"]),
            },
        }

    def enforce_startup(self, action: MVPAgentAction) -> None:
        """Apply the literature startup gate for a prospective action."""

        self.host._enforce_literature_startup(action)

    @staticmethod
    def _action_mutates_campaign(action: MVPAgentAction) -> bool:
        """Return whether an action can write campaign or claim state."""

        from ..mvp_agent import MVPActionKind

        return action.action in {
            MVPActionKind.SEARCH_LITERATURE,
            MVPActionKind.WRITE_FILE,
            MVPActionKind.RUN_PYTHON,
            MVPActionKind.MATERIALIZE_SKILL_RESOURCE,
            MVPActionKind.RUN_CAPABILITY,
            MVPActionKind.AUTHOR_AND_RUN_CAPABILITY,
            MVPActionKind.REGISTER_CLAIM,
            MVPActionKind.REGISTER_EVIDENCE_CONTRACT,
            MVPActionKind.LINK_CLAIM_EVIDENCE,
            MVPActionKind.CLOSE_CLAIM,
            MVPActionKind.REQUEST_ADJUDICATION,
        }

    def _assert_writer_available(self, *, exclude_operation_id: str | None = None) -> None:
        active = self._active_job_states(exclude_operation_id=exclude_operation_id)
        if active:
            operations = ", ".join(str(state.operation_id) for state in active)
            raise CampaignWriterBusyError(
                "campaign has a non-terminal durable writer job "
                f"({operations}); reconcile or cancel it before a mutating action"
            )
