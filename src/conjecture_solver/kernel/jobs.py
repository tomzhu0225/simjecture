"""Durable simulation job supervision, reconciliation, and reporting for CampaignKernel."""

from __future__ import annotations

import hashlib
import json
import math
import sys
from collections.abc import Callable, Iterable, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .types import CampaignOperationInProgressError

if TYPE_CHECKING:
    from .types import KernelHostProtocol

    _JobsBase = KernelHostProtocol
else:
    _JobsBase = object

_FINAL_TERMINAL_STATUSES = frozenset({"succeeded", "failed", "cancelled"})


class KernelJobsMixin(_JobsBase):
    """Submit, reconcile, report, and cancel durable local worker jobs."""

    def _jobs(self) -> Any:
        if self._job_supervisor is None:
            from ..campaign_jobs import CampaignJobSupervisor

            output = getattr(self.host, "output", None)
            if output is None:
                raise RuntimeError("CampaignKernel host has no output directory for durable jobs")
            self._job_supervisor = CampaignJobSupervisor(Path(output) / "jobs")
        return self._job_supervisor

    @staticmethod
    def _worker_handshake_path(request_path: Path) -> Path:
        return request_path.with_suffix(".handshake.json")

    def _write_worker_handshake(self, path: Path, payload: Mapping[str, Any]) -> None:
        self._atomic_json_write(path, payload)

    def _active_job_states(self, *, exclude_operation_id: str | None = None) -> tuple[Any, ...]:
        if self._campaign_root is None and self._job_supervisor is None:
            return ()
        jobs = self._jobs()
        listing: Callable[[], Iterable[Any]] | None = getattr(jobs, "jobs", None)
        if not callable(listing):
            return ()
        return tuple(
            state
            for state in listing()
            if not state.status.terminal
            and (exclude_operation_id is None or state.operation_id != exclude_operation_id)
        )

    def _is_terminal_job_reconciled(
        self,
        job_id: str,
        status_value: str | None,
        operation_id: str | None,
        journal: Mapping[str, Any],
    ) -> bool:
        if status_value not in _FINAL_TERMINAL_STATUSES:
            return False
        if self._reconciled_terminal_jobs.get(job_id) == status_value:
            return True
        if isinstance(operation_id, str):
            operations = journal.get("operations")
            record = operations.get(operation_id) if isinstance(operations, Mapping) else None
            if (
                isinstance(record, Mapping)
                and record.get("reconciled_job_id") == job_id
                and record.get("reconciled_status") == status_value
            ):
                if record.get("reconciled_authenticated") is True:
                    self._authenticated_worker_jobs.add(job_id)
                self._reconciled_terminal_jobs[job_id] = status_value
                return True
        return False

    def _reconcile_jobs_locked(self) -> None:
        """Receipt terminal workers while this kernel owns the writer lock."""

        if self._campaign_root is None and self._job_supervisor is None:
            return
        jobs = self._jobs()
        listing: Callable[[], Iterable[Any]] | None = getattr(jobs, "jobs", None)
        reconciler: Callable[..., Any] | None = getattr(jobs, "reconcile", None)
        status_reader: Callable[[str], Any] | None = getattr(jobs, "status", None)
        if not callable(listing) or (not callable(reconciler) and not callable(status_reader)):
            return

        journal = self._load_action_journal()
        operations = journal.get("operations")
        needs_index_refresh = False
        journal_dirty = False
        to_finalize: list[Any] = []

        for item in tuple(listing()):
            item_status_obj = getattr(item, "status", None)
            item_status = getattr(item_status_obj, "value", None)
            item_op_id = getattr(item, "operation_id", None)
            if self._is_terminal_job_reconciled(item.job_id, item_status, item_op_id, journal):
                continue

            if callable(reconciler):
                current = reconciler(item.job_id, wait_seconds=2.0)
            else:
                assert callable(status_reader)
                current = status_reader(item.job_id)

            current, receipt_changed = self._reconcile_worker_receipt_detail(
                item.job_id,
                current,
                journal=journal,
                persist=False,
            )
            rejected = self._reject_unverified_worker_success(current)
            if rejected is not current:
                receipt_changed = True
                current = rejected

            cur_status_obj = getattr(current, "status", None)
            if cur_status_obj is not None and getattr(cur_status_obj, "terminal", False):
                cur_status = getattr(cur_status_obj, "value", None)
                cur_op_id = getattr(current, "operation_id", None)
                record = (
                    operations.get(cur_op_id)
                    if isinstance(operations, Mapping) and isinstance(cur_op_id, str)
                    else None
                )
                already_same = (
                    isinstance(cur_status, str)
                    and self._reconciled_terminal_jobs.get(current.job_id) == cur_status
                ) or (
                    isinstance(record, Mapping)
                    and record.get("reconciled_job_id") == current.job_id
                    and record.get("reconciled_status") == cur_status
                )
                if receipt_changed or not already_same:
                    needs_index_refresh = True
                    to_finalize.append(current)
                    synced = self._sync_operation_from_job(
                        current,
                        journal=journal,
                        persist=False,
                    )
                    if receipt_changed or synced:
                        journal_dirty = True
                    if isinstance(cur_status, str):
                        self._reconciled_terminal_jobs[current.job_id] = cur_status
            elif receipt_changed:
                journal_dirty = True

        if needs_index_refresh:
            self._refresh_durable_indexes()
            for current in to_finalize:
                if self._should_finalize_job(current):
                    self._finalize_host_operation(
                        current.operation_id,
                        current.status.value,
                        job_id=current.job_id,
                    )
        if journal_dirty:
            self._persist_action_journal(journal)

    def _should_finalize_job(self, state: Any) -> bool:
        """Require an authenticated receipt before promoting worker success."""

        if getattr(getattr(state, "status", None), "value", None) != "succeeded":
            return True
        return (
            not self._job_requires_authenticated_receipt(state)
            or state.job_id in self._authenticated_worker_jobs
        )

    def _job_requires_authenticated_receipt(self, state: Any) -> bool:
        try:
            request = self._jobs().request_record(state.job_id)
        except (AttributeError, KeyError, RuntimeError, ValueError):
            return False
        metadata = getattr(request, "metadata", {})
        return all(
            isinstance(metadata.get(key), str) and metadata.get(key)
            for key in ("worker_request_sha256", "worker_result_path", "request_path")
        )

    def _reject_unverified_worker_success(self, state: Any) -> Any:
        status = getattr(getattr(state, "status", None), "value", None)
        if (
            status != "succeeded"
            or not self._job_requires_authenticated_receipt(state)
            or state.job_id in self._authenticated_worker_jobs
        ):
            return state
        reject: Callable[..., Any] | None = getattr(
            self._jobs(), "reject_unverified_success", None
        )
        if not callable(reject):
            return state
        return reject(
            state.job_id,
            detail=(
                "typed worker exited successfully without a valid authenticated "
                "receipt; scientific outcome is unknown"
            ),
        )

    def _sync_operation_from_job(
        self,
        state: Any,
        *,
        journal: dict[str, Any] | None = None,
        persist: bool = True,
    ) -> bool:
        operation_id = getattr(state, "operation_id", None)
        if not isinstance(operation_id, str):
            return False
        target_journal = journal if journal is not None else self._load_action_journal()
        record = target_journal.get("operations", {}).get(operation_id)
        if not isinstance(record, dict):
            return False
        status = getattr(getattr(state, "status", None), "value", None)
        if not isinstance(status, str):
            return False
        result_record: Any = None
        result_reader: Callable[[str], Any] | None = getattr(self._jobs(), "result_record", None)
        if callable(result_reader):
            result_record = result_reader(state.job_id)
        result = None
        if result_record is not None and "result" not in record:
            result = result_record.model_dump(mode="json")
        changed = self._update_operation_record(
            target_journal,
            operation_id,
            status=status,
            result=result,
            job_id=state.job_id,
        )
        authenticated = state.job_id in self._authenticated_worker_jobs
        if (
            record.get("reconciled_job_id") != state.job_id
            or record.get("reconciled_status") != status
            or record.get("reconciled_authenticated") != authenticated
        ):
            record["reconciled_job_id"] = state.job_id
            record["reconciled_status"] = status
            record["reconciled_authenticated"] = authenticated
            changed = True
        if persist and changed:
            self._persist_action_journal(target_journal)
        return changed

    def start_job(self, request: Mapping[str, Any] | Any) -> Any:
        """Submit one typed sandbox action behind a durable worker handshake."""

        from ..campaign_jobs import (
            KERNEL_WORKER_SCHEMA_VERSION,
            CampaignJobRequest,
            CampaignJobStatus,
            JobConflictError,
            kernel_worker_request_sha256,
            kernel_worker_result_path,
        )
        from ..mvp_agent import parse_mvp_action

        if not isinstance(request, Mapping):
            raise TypeError(
                "CampaignKernel.start_job accepts only a typed action mapping; "
                "use CampaignJobSupervisor directly for internal process tests"
            )
        payload = dict(request)
        raw_operation_id = str(payload.pop("operation_id", "") or "")
        if not raw_operation_id:
            raw_operation_id = (
                "op_"
                + hashlib.sha256(
                    json.dumps(
                        {key: value for key, value in payload.items() if key != "iteration"},
                        sort_keys=True,
                        separators=(",", ":"),
                    ).encode()
                ).hexdigest()[:32]
            )
        operation_id = self._validate_operation_id(raw_operation_id)
        raw_argv = payload.get("argv", ())
        if isinstance(raw_argv, (str, bytes)) or not isinstance(raw_argv, (list, tuple)):
            raise ValueError("job request argv must be a list of strings")
        if any(not isinstance(item, str) or not item for item in raw_argv):
            raise ValueError("job request argv must contain non-empty strings")
        original_argv = tuple(raw_argv)
        if not original_argv:
            raise ValueError("job request requires a non-empty argv")
        kind = str(payload.get("kind", "python"))
        if getattr(self.host, "sandbox", None) is None:
            raise RuntimeError("typed action jobs require a sandboxed campaign host")
        research_note = str(payload.get("research_note", f"DSH job: {kind}"))
        if kind == "python":
            action_payload: dict[str, Any] = {
                "action": "run_python",
                "research_note": research_note,
                "argv": list(original_argv),
                "active_claim_id": payload.get("active_claim_id"),
            }
        elif kind == "capability":
            action_payload = {
                "action": "run_capability",
                "research_note": research_note,
                "capability": str(payload.get("capability", "")),
                "argv": list(original_argv),
                "stage": str(payload.get("stage", "workbench")),
                "active_claim_id": payload.get("active_claim_id"),
            }
        else:
            raise ValueError("job kind must be 'python' or 'capability'")
        if "input_artifacts" in payload:
            action_payload["input_artifacts"] = payload["input_artifacts"]
        action = parse_mvp_action(json.dumps(action_payload, separators=(",", ":")))
        canonical_action = self._canonical_action(action)
        raw_timeout = payload.get("timeout_seconds")
        if raw_timeout is not None:
            if (
                isinstance(raw_timeout, bool)
                or not isinstance(raw_timeout, (int, float))
                or not math.isfinite(float(raw_timeout))
                or float(raw_timeout) <= 0
            ):
                raise ValueError("job request timeout_seconds must be positive and finite")
            requested_timeout: float | None = float(raw_timeout)
        else:
            requested_timeout = None
        output = Path(self.host.output).expanduser().resolve()
        operation_key = hashlib.sha256(operation_id.encode()).hexdigest()[:32]
        request_directory = output / "kernel_jobs"
        request_path = request_directory / f"{operation_key}.json"
        handshake_path = self._worker_handshake_path(request_path)
        worker_payload: dict[str, Any] = {
            "schema_version": KERNEL_WORKER_SCHEMA_VERSION,
            "operation_id": operation_id,
            "campaign": str(output),
            "timeout_seconds": requested_timeout,
            "action": canonical_action,
        }
        worker_digest = kernel_worker_request_sha256(worker_payload)
        worker_payload["worker_request_sha256"] = worker_digest
        result_path = kernel_worker_result_path(request_path)
        command = (
            sys.executable,
            "-m",
            "conjecture_solver.kernel_worker",
            "--request",
            str(request_path),
            "--campaign",
            str(output),
            "--handshake",
            str(handshake_path),
        )
        metadata = {
            **{key: value for key, value in payload.items() if key != "iteration"},
            "kind": kind,
            "action": canonical_action,
            "request_path": str(request_path),
            "worker_request_sha256": worker_digest,
            "worker_result_path": str(result_path),
            "handshake_path": str(handshake_path),
            "requested_timeout_seconds": requested_timeout,
        }
        with self._writer_lock():
            jobs = self._jobs()
            reload_operations = getattr(jobs, "_load_operation_index", None)
            if callable(reload_operations):
                jobs._operations = reload_operations()
            self._reconcile_jobs_locked()
            existing_job_id = getattr(jobs, "_operations", {}).get(operation_id)
            if existing_job_id is not None:
                existing_request = jobs.request_record(existing_job_id)
                existing_metadata = existing_request.metadata
                if (
                    existing_metadata.get("action") != canonical_action
                    or existing_metadata.get("requested_timeout_seconds") != requested_timeout
                ):
                    raise JobConflictError(
                        f"operation_id {operation_id!r} already names a different request"
                    )
                return self.job_status(existing_job_id)
            journal = self._load_action_journal()
            fingerprint = self._operation_fingerprint(canonical_action, requested_timeout)
            existing_record = (journal.get("operations") or {}).get(operation_id)
            if existing_record is not None:
                if existing_record.get("fingerprint") != fingerprint:
                    raise JobConflictError(
                        f"operation_id {operation_id!r} already names a different action"
                    )
                recorded_job = existing_record.get("job_id")
                if isinstance(recorded_job, str) and recorded_job:
                    return self.job_status(recorded_job)
                raise CampaignOperationInProgressError(
                    f"operation {operation_id!r} was durably submitted and cannot rerun"
                )
            self._assert_writer_available(exclude_operation_id=operation_id)
            budget = self._load_budget()
            effective_timeout = self._effective_timeout(requested_timeout, budget=budget)
            sequence, journal, budget = self._reserve_sequence()
            now = datetime.now(UTC).isoformat()
            journal["operations"][operation_id] = {
                "operation_id": operation_id,
                "sequence": sequence,
                "fingerprint": fingerprint,
                "action": canonical_action,
                "requested_timeout_seconds": requested_timeout,
                "effective_timeout_seconds": effective_timeout,
                "status": "submitted",
                "job_id": None,
                "created_at": now,
                "updated_at": now,
            }
            self._persist_budget(budget)
            self._persist_action_journal(journal)
            request_directory.mkdir(parents=True, exist_ok=True)
            self._atomic_json_write(request_path, worker_payload)
            desired_request = CampaignJobRequest(
                operation_id=operation_id,
                argv=command,
                cwd=str(output),
                timeout_seconds=effective_timeout,
                metadata=metadata,
            )
            state = jobs.start(request=desired_request)
            job_id = getattr(state, "job_id", None)
            if job_id is None and isinstance(state, Mapping):
                job_id = state.get("job_id")
            status = getattr(getattr(state, "status", None), "value", None)
            if status is None and isinstance(state, Mapping):
                status = state.get("status")
            journal = self._load_action_journal()
            record = journal["operations"].get(operation_id)
            if isinstance(record, dict):
                record["job_id"] = job_id
                record["status"] = status if status in {"failed", "cancelled"} else "queued"
                record["updated_at"] = datetime.now(UTC).isoformat()
            self._persist_action_journal(journal)
            supervisor = (
                getattr(jobs, "supervisor_record", lambda _job: None)(job_id) if job_id else None
            )
            if (
                supervisor is not None
                and status not in {"failed", "cancelled"}
                and hasattr(supervisor, "identity")
            ):
                handshake = {
                    "schema_version": KERNEL_WORKER_SCHEMA_VERSION,
                    "job_id": job_id,
                    "operation_id": operation_id,
                    "request_path": str(request_path),
                    "request_sha256": desired_request.request_sha256,
                    "worker_request_sha256": worker_digest,
                    "state_status": status or CampaignJobStatus.RUNNING.value,
                    "identity": supervisor.identity.model_dump(mode="json"),
                }
                self._write_worker_handshake(handshake_path, handshake)
            return state

    def _reconcile_worker_receipt(self, job_id: str, state: Any) -> Any:
        """Recover a known worker outcome after the MCP supervisor restarts."""

        updated, _changed = self._reconcile_worker_receipt_detail(
            job_id,
            state,
            journal=None,
            persist=True,
        )
        return updated

    def _reconcile_worker_receipt_detail(
        self,
        job_id: str,
        state: Any,
        *,
        journal: dict[str, Any] | None,
        persist: bool,
    ) -> tuple[Any, bool]:
        """Validate a durable worker receipt and report whether state or journal changed."""

        from ..campaign_jobs import (
            KERNEL_WORKER_SCHEMA_VERSION,
            CampaignJobStatus,
            kernel_worker_request_sha256,
            kernel_worker_result_path,
        )

        if getattr(state, "status", None) not in {
            CampaignJobStatus.OUTCOME_UNKNOWN,
            CampaignJobStatus.SUCCEEDED,
            CampaignJobStatus.FAILED,
            CampaignJobStatus.CANCELLED,
        }:
            return state, False
        jobs = self._jobs()
        request = jobs.request_record(job_id)
        metadata = request.metadata
        raw_request_path = metadata.get("request_path")
        raw_result_path = metadata.get("worker_result_path")
        expected_digest = metadata.get("worker_request_sha256")
        if not all(
            isinstance(value, str) and value
            for value in (raw_request_path, raw_result_path, expected_digest)
        ):
            return state, False
        output = Path(self.host.output).resolve()
        kernel_jobs = output / "kernel_jobs"
        request_path = Path(raw_request_path).expanduser()
        result_path = Path(raw_result_path).expanduser()
        if request_path.is_symlink() or result_path.is_symlink():
            return state, False
        request_path = request_path.resolve()
        result_path = result_path.resolve()
        if (
            not request_path.is_relative_to(kernel_jobs)
            or not result_path.is_relative_to(kernel_jobs)
            or result_path != kernel_worker_result_path(request_path)
            or not request_path.is_file()
            or not result_path.is_file()
            or result_path.stat().st_size > 4_000_000
        ):
            return state, False
        try:
            worker_request = json.loads(request_path.read_text(encoding="utf-8"))
            worker_receipt = json.loads(result_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return state, False
        if not isinstance(worker_request, dict) or not isinstance(worker_receipt, dict):
            return state, False
        action = metadata.get("action")
        expected_action = action.get("action") if isinstance(action, Mapping) else None
        if (
            worker_request.get("schema_version") != KERNEL_WORKER_SCHEMA_VERSION
            or worker_request.get("worker_request_sha256") != expected_digest
            or kernel_worker_request_sha256(worker_request) != expected_digest
            or worker_receipt.get("schema_version") != KERNEL_WORKER_SCHEMA_VERSION
            or worker_receipt.get("worker_request_sha256") != expected_digest
            or worker_receipt.get("operation_id") != request.operation_id
            or worker_receipt.get("action") != expected_action
            or not isinstance(worker_receipt.get("ok"), bool)
            or not isinstance(worker_receipt.get("action_executed"), bool)
            or (
                worker_receipt.get("ok") is True
                and worker_receipt.get("action_executed") is not True
            )
        ):
            return state, False
        if state.status == CampaignJobStatus.SUCCEEDED and not (
            worker_receipt.get("ok") is True and worker_receipt.get("action_executed") is True
        ):
            return state, False

        self._authenticated_worker_jobs.add(job_id)
        updated = state
        changed = False
        if state.status == CampaignJobStatus.OUTCOME_UNKNOWN:
            receipt_text = json.dumps(
                worker_receipt,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
                default=str,
            )
            updated = jobs.accept_external_result(
                job_id,
                returncode=0 if worker_receipt["ok"] else 1,
                detail="reconciled from authenticated durable kernel-worker receipt",
                receipt_text=receipt_text,
            )
            changed = True
        target_journal = journal if journal is not None else self._load_action_journal()
        record = target_journal.get("operations", {}).get(request.operation_id)
        if isinstance(record, dict):
            result_payload = (
                worker_receipt["result"]
                if isinstance(worker_receipt.get("result"), Mapping)
                else None
            )
            if self._update_operation_record(
                target_journal,
                request.operation_id,
                status=updated.status.value,
                result=result_payload,
                job_id=job_id,
            ):
                changed = True
            if persist and changed:
                self._persist_action_journal(target_journal)
        return updated, changed

    def job_status(self, job_id: str) -> Any:
        """Reconcile and return one durable action job."""

        jobs = self._jobs()
        peek: Callable[[str], Any] | None = getattr(jobs, "peek_status", None)
        state = peek(job_id) if callable(peek) else jobs.status(job_id)
        if not state.status.terminal:
            return state
        status_value = getattr(state.status, "value", None)
        if (
            isinstance(status_value, str)
            and status_value in _FINAL_TERMINAL_STATUSES
            and self._reconciled_terminal_jobs.get(job_id) == status_value
        ):
            return state

        with self._writer_lock(wait_seconds=2.0):
            journal = self._load_action_journal()
            reconciler: Callable[..., Any] | None = getattr(jobs, "reconcile", None)
            state = (
                reconciler(job_id, wait_seconds=2.0)
                if callable(reconciler)
                else jobs.status(job_id)
            )
            cur_status = getattr(getattr(state, "status", None), "value", None)
            if self._is_terminal_job_reconciled(
                job_id,
                cur_status,
                getattr(state, "operation_id", None),
                journal,
            ):
                return state
            state, receipt_changed = self._reconcile_worker_receipt_detail(
                job_id,
                state,
                journal=journal,
                persist=False,
            )
            rejected = self._reject_unverified_worker_success(state)
            if rejected is not state:
                receipt_changed = True
                state = rejected
            status_obj = getattr(state, "status", None)
            if status_obj is not None and getattr(status_obj, "terminal", False):
                final_status = getattr(status_obj, "value", None)
                op_id = getattr(state, "operation_id", None)
                operations = journal.get("operations")
                record = (
                    operations.get(op_id)
                    if isinstance(operations, Mapping) and isinstance(op_id, str)
                    else None
                )
                already_same = (
                    isinstance(final_status, str)
                    and self._reconciled_terminal_jobs.get(state.job_id) == final_status
                ) or (
                    isinstance(record, Mapping)
                    and record.get("reconciled_job_id") == state.job_id
                    and record.get("reconciled_status") == final_status
                )
                if receipt_changed or not already_same:
                    self._refresh_durable_indexes()
                    if self._should_finalize_job(state):
                        self._finalize_host_operation(
                            state.operation_id,
                            status_obj.value,
                            job_id=state.job_id,
                        )
                    synced = self._sync_operation_from_job(
                        state,
                        journal=journal,
                        persist=False,
                    )
                    if receipt_changed or synced:
                        self._persist_action_journal(journal)
                    if isinstance(final_status, str):
                        self._reconciled_terminal_jobs[state.job_id] = final_status
            elif receipt_changed:
                self._persist_action_journal(journal)
        return state

    @staticmethod
    def _job_stream_summary(text: str, *, tail_chars: int = 4_000) -> dict[str, Any]:
        """Keep failure context visible without flooding an MCP response."""

        return {
            "characters": len(text),
            "truncated": len(text) > tail_chars,
            "tail": text[-tail_chars:],
        }

    @classmethod
    def _compact_job_value(cls, value: Any, *, depth: int = 0) -> Any:
        """Bound a worker receipt while preserving status and artifact metadata."""

        if depth > 8:
            return "... depth truncated ..."
        if isinstance(value, Mapping):
            compact: dict[str, Any] = {}
            for key, item in list(value.items())[:200]:
                name = str(key)
                if name in {"stdout", "stderr"} and isinstance(item, str):
                    compact[name] = cls._job_stream_summary(item)
                else:
                    compact[name] = cls._compact_job_value(item, depth=depth + 1)
            return compact
        if isinstance(value, (list, tuple)):
            return [cls._compact_job_value(item, depth=depth + 1) for item in value[:200]]
        if isinstance(value, str) and len(value) > 4_000:
            return cls._job_stream_summary(value)
        if isinstance(value, Path):
            return value.as_posix()
        return value

    def job_report(self, job_id: str) -> dict[str, Any]:
        """Return bounded lifecycle, request identity, and diagnostic output."""

        jobs = self._jobs()
        state = self.job_status(job_id)
        request = jobs.request_record(job_id)
        receipt = jobs.result_record(job_id)
        report = state.model_dump(mode="json")
        metadata = request.metadata
        report["request"] = {
            "request_sha256": request.request_sha256,
            "timeout_seconds": request.timeout_seconds,
            "kind": metadata.get("kind"),
            "capability": metadata.get("capability"),
            "stage": metadata.get("stage"),
            "action": self._compact_job_value(metadata.get("action")),
        }
        if receipt is not None:
            report["result"] = {
                "status": receipt.status.value,
                "outcome": receipt.outcome.value if receipt.outcome is not None else None,
                "returncode": receipt.returncode,
                "timed_out": receipt.timed_out,
                "started_at": receipt.started_at,
                "finished_at": receipt.finished_at,
                "detail": receipt.detail,
                "stdout": self._job_stream_summary(receipt.stdout),
                "stderr": self._job_stream_summary(receipt.stderr),
            }
            for line in reversed(receipt.stdout.splitlines()):
                if not line.startswith("{"):
                    continue
                try:
                    worker_receipt = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(worker_receipt, dict) and "ok" in worker_receipt:
                    report["worker_receipt"] = self._compact_job_value(worker_receipt)
                    break
        return report

    def cancel_active_jobs(self) -> dict[str, Any]:
        """Cancel from the complete durable store, independently of CLI/snapshot projections."""
        errors: dict[str, str] = {}
        for state in self._active_job_states():
            try:
                self.cancel_job(state.job_id)
            except Exception as error:
                errors[state.job_id] = str(error)
        states = self._jobs().jobs()
        remaining = [state.job_id for state in states if not state.status.terminal]
        unknown = [state.job_id for state in states if state.status == "outcome_unknown"]
        return {
            "verified": not remaining and not unknown,
            "remaining_jobs": remaining,
            "unverified_jobs": unknown,
            "errors": errors,
        }

    def cancel_job(self, job_id: str) -> Any:
        """Cancel one job only after its persisted process identity verifies."""

        return self._jobs().cancel(job_id)
