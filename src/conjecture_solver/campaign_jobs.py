"""Small durable supervisor for local simulation jobs.

The MVP runner has a durable campaign transcript, but a simulation action also
needs a restart-safe process boundary.  This module keeps that boundary small:
one request, state, result, and verified supervisor record per job, plus an
operation-id index for idempotent submission.  A generic unreceipted process
remains ``outcome_unknown`` and is never rerun automatically; the campaign
kernel may promote that state only after validating its own authenticated
worker receipt.
"""

from __future__ import annotations

import os
import subprocess
import time
from collections.abc import Mapping, Sequence
from contextlib import suppress
from pathlib import Path
from typing import IO, Any

from .campaign_job_models import (
    CAMPAIGN_LOCK_FILE,
    JOB_SCHEMA_VERSION,
    KERNEL_WORKER_SCHEMA_VERSION,
    OPERATION_INDEX_FILE,
    REQUEST_FILE,
    RESULT_FILE,
    STATE_FILE,
    SUPERVISOR_FILE,
    CampaignJobRequest,
    CampaignJobResult,
    CampaignJobState,
    CampaignJobStatus,
    CampaignJobSupervisorRecord,
    CampaignLockBusyError,
    JobConflictError,
    UnknownJobError,
    kernel_worker_request_sha256,
    kernel_worker_result_path,
)
from .campaign_job_store import CampaignJobStoreMixin
from .campaign_locks import CampaignInterprocessLock, fcntl
from .fs_atomic import LockBusyError, ReentrantFileLock
from .models import utc_now
from .mvp_launch import (
    ProcessIdentity,
    process_identity_matches,
    read_process_identity,
    request_graceful_cancel,
)

__all__ = [
    "CAMPAIGN_LOCK_FILE",
    "JOB_SCHEMA_VERSION",
    "KERNEL_WORKER_SCHEMA_VERSION",
    "OPERATION_INDEX_FILE",
    "REQUEST_FILE",
    "RESULT_FILE",
    "STATE_FILE",
    "SUPERVISOR_FILE",
    "CampaignInterprocessLock",
    "CampaignJobRequest",
    "CampaignJobResult",
    "CampaignJobState",
    "CampaignJobStatus",
    "CampaignJobStore",
    "CampaignJobSupervisor",
    "CampaignJobSupervisorRecord",
    "CampaignLockBusyError",
    "JobConflictError",
    "JobSupervisor",
    "ProcessIdentity",
    "UnknownJobError",
    "fcntl",
    "kernel_worker_request_sha256",
    "kernel_worker_result_path",
]


def _open_log_stream(path: Path) -> IO[bytes]:
    """Open a job log file without following symlinks."""

    flags = (
        os.O_WRONLY
        | os.O_CREAT
        | os.O_APPEND
        | getattr(os, "O_CLOEXEC", 0)
        | getattr(os, "O_NOFOLLOW", 0)
    )
    fd = os.open(path, flags, 0o600)
    return os.fdopen(fd, "ab", buffering=0)


class CampaignJobSupervisor(CampaignJobStoreMixin):
    """Restart-safe local process supervisor.

    ``start`` is idempotent by ``operation_id``.  Reopening a supervisor from
    the same root only reads durable records; it never starts a process for an
    existing request.  A custom ``popen`` is accepted for deterministic tests
    and embedding, but production callers use ``subprocess.Popen``.
    """

    def __init__(
        self,
        root: str | Path,
        *,
        popen: Any = subprocess.Popen,
    ) -> None:
        self.root = Path(root).expanduser().resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.jobs_root = self.root / "jobs"
        self.jobs_root.mkdir(parents=True, exist_ok=True)
        self.popen = popen
        self._processes: dict[str, Any] = {}
        self._streams: dict[str, tuple[Any, Any]] = {}
        self._lock = ReentrantFileLock(self.root / CAMPAIGN_LOCK_FILE, wait_seconds=5.0)
        self._spawning_jobs: set[str] = set()
        self._operations = self._load_operation_index()

    def start(
        self,
        request: CampaignJobRequest | Mapping[str, Any] | None = None,
        *,
        operation_id: str | None = None,
        argv: Sequence[str] | None = None,
        command: Sequence[str] | None = None,
        cwd: str | Path | None = None,
        env: Mapping[str, str] | None = None,
        timeout_seconds: float = 600.0,
        metadata: Mapping[str, Any] | None = None,
    ) -> CampaignJobState:
        """Create or replay a job, starting at most one process."""

        normalized = self._coerce_request(
            request,
            operation_id=operation_id,
            argv=argv,
            command=command,
            cwd=cwd,
            env=env,
            timeout_seconds=timeout_seconds,
            metadata=metadata,
        )
        with self._lock.hold(wait_seconds=5.0):
            return self._start_locked(normalized)

    def _start_locked(self, normalized: CampaignJobRequest) -> CampaignJobState:
        self._operations = self._load_operation_index()
        existing_job_id = self._operations.get(normalized.operation_id)
        if existing_job_id is None:
            existing_job_id = self._find_operation_job(normalized.operation_id)
            if existing_job_id is not None:
                self._operations[normalized.operation_id] = existing_job_id
                self._persist_operation_index()
        if existing_job_id is not None:
            existing_request = self._load_request(existing_job_id)
            if existing_request.request_sha256 != normalized.request_sha256:
                raise JobConflictError(
                    f"operation_id {normalized.operation_id!r} already names a "
                    "different request"
                )
            return self.reconcile(existing_job_id)

        job_id = "job_" + normalized.request_sha256[:32]
        job_dir = self._job_dir(job_id)
        if job_dir.exists():
            existing_request = self._load_request(job_id)
            if existing_request.request_sha256 != normalized.request_sha256:
                raise JobConflictError(f"job id collision for {job_id}")
            self._operations[normalized.operation_id] = job_id
            self._persist_operation_index()
            return self.reconcile(job_id)

        job_dir.mkdir(parents=True, exist_ok=False)
        self._spawning_jobs.add(job_id)
        try:
            return self._spawn_job_locked(job_id, job_dir, normalized)
        finally:
            self._spawning_jobs.discard(job_id)

    def _spawn_job_locked(
        self,
        job_id: str,
        job_dir: Path,
        normalized: CampaignJobRequest,
    ) -> CampaignJobState:
        created = utc_now()
        self._write_request(job_id, normalized)
        state = CampaignJobState(
            job_id=job_id,
            operation_id=normalized.operation_id,
            request_sha256=normalized.request_sha256,
            status=CampaignJobStatus.QUEUED,
            created_at=created,
            updated_at=created,
        )
        self._write_state(state)
        self._operations[normalized.operation_id] = job_id
        self._persist_operation_index()

        stdout_path = job_dir / "stdout.log"
        stderr_path = job_dir / "stderr.log"
        stdout_handle = _open_log_stream(stdout_path)
        stderr_handle = _open_log_stream(stderr_path)
        try:
            popen_kwargs: dict[str, Any] = {
                "stdout": stdout_handle,
                "stderr": stderr_handle,
                "start_new_session": True,
            }
            if normalized.cwd is not None:
                popen_kwargs["cwd"] = str(Path(normalized.cwd).expanduser().resolve())
            if normalized.env is not None:
                popen_kwargs["env"] = dict(normalized.env)
            process = self.popen(list(normalized.argv), **popen_kwargs)
        except Exception as error:
            stdout_handle.close()
            stderr_handle.close()
            self._write_result(
                CampaignJobResult(
                    job_id=job_id,
                    operation_id=normalized.operation_id,
                    status=CampaignJobStatus.FAILED,
                    outcome=CampaignJobStatus.FAILED,
                    started_at=created,
                    finished_at=utc_now(),
                    detail=f"process start failed: {type(error).__name__}: {error}",
                )
            )
            self._write_state(
                state.model_copy(
                    update={
                        "status": CampaignJobStatus.FAILED,
                        "updated_at": utc_now(),
                        "reconciliation_note": "process failed before supervisor receipt",
                    }
                )
            )
            return self.status(job_id)

        identity = read_process_identity(
            process.pid,
            normalized.argv,
            run_directory=job_dir,
        )
        if identity is None:
            identity = ProcessIdentity(
                pid=process.pid,
                starttime="unavailable",
                argv=tuple(normalized.argv),
                launched_at=utc_now().isoformat(),
                run_directory=str(job_dir),
            )
        supervisor = CampaignJobSupervisorRecord(
            job_id=job_id,
            operation_id=normalized.operation_id,
            identity=identity,
            stdout_path=stdout_path.name,
            stderr_path=stderr_path.name,
            written_at=utc_now(),
        )
        self._write_supervisor(supervisor)
        self._processes[job_id] = process
        self._streams[job_id] = (stdout_handle, stderr_handle)
        running = state.model_copy(
            update={
                "status": CampaignJobStatus.RUNNING,
                "updated_at": utc_now(),
                "pid": process.pid,
            }
        )
        self._write_state(running)
        return running

    def peek_status(self, job_id: str) -> CampaignJobState:
        """Read-only projection of one durable job state (never mutates disk)."""

        state = self._load_state(job_id)
        if state.status.terminal:
            return state
        supervisor = self._load_supervisor(job_id)
        if supervisor is None:
            if state.status == CampaignJobStatus.QUEUED:
                return state
            return state.model_copy(
                update={
                    "status": CampaignJobStatus.OUTCOME_UNKNOWN,
                    "reconciliation_note": "missing supervisor receipt",
                }
            )
        process = self._processes.get(job_id)
        if process is not None:
            returncode = self._poll(process)
            if returncode is not None:
                projected = (
                    CampaignJobStatus.CANCELLED
                    if state.cancellation_requested_at is not None
                    else CampaignJobStatus.SUCCEEDED
                    if returncode == 0
                    else CampaignJobStatus.FAILED
                )
                return state.model_copy(update={"status": projected})
            return state
        if not process_identity_matches(supervisor.identity):
            return state.model_copy(
                update={
                    "status": CampaignJobStatus.OUTCOME_UNKNOWN,
                    "reconciliation_note": (
                        "process identity is absent, dead, or no longer matches "
                        "pid/starttime/argv"
                    ),
                }
            )
        return state

    def reconcile(self, job_id: str, *, wait_seconds: float = 0.0) -> CampaignJobState:
        """Acquire the supervisor lock, reconcile durable state, and persist transitions."""

        with self._lock.hold(wait_seconds=wait_seconds):
            state = self._load_state(job_id)
            if state.status.terminal:
                return state
            supervisor = self._load_supervisor(job_id)
            if supervisor is None:
                if state.status == CampaignJobStatus.QUEUED and job_id in self._spawning_jobs:
                    return state
                return self._mark_unknown(state, "missing supervisor receipt")

            process = self._processes.get(job_id)
            if process is not None:
                returncode = self._poll(process)
                if returncode is not None:
                    return self._receipt_process_result(state, supervisor, returncode)
                if state.status not in {
                    CampaignJobStatus.RUNNING,
                    CampaignJobStatus.CANCEL_REQUESTED,
                }:
                    state = state.model_copy(
                        update={"status": CampaignJobStatus.RUNNING, "updated_at": utc_now()}
                    )
                    self._write_state(state)
                return state

            verified = process_identity_matches(supervisor.identity)
            if not verified:
                return self._mark_unknown(
                    state,
                    "process identity is absent, dead, or no longer matches pid/starttime/argv",
                )
            if state.status not in {
                CampaignJobStatus.RUNNING,
                CampaignJobStatus.CANCEL_REQUESTED,
            }:
                state = state.model_copy(
                    update={"status": CampaignJobStatus.RUNNING, "updated_at": utc_now()}
                )
                self._write_state(state)
            return state

    def status(self, job_id: str) -> CampaignJobState:
        """Return one durable job state, reconciling only when the writer lock is free."""

        try:
            return self.reconcile(job_id, wait_seconds=0.0)
        except LockBusyError:
            return self.peek_status(job_id)

    def cancel(
        self,
        job_id: str,
        *,
        wait_interrupt_seconds: float = 20.0,
        wait_terminate_seconds: float = 10.0,
        sleep: Any = time.sleep,
    ) -> CampaignJobState:
        """Request cancellation only after verifying process identity."""

        with self._lock.hold(wait_seconds=5.0):
            state = self._load_state(job_id)
            if state.status.terminal:
                return state
            supervisor = self._load_supervisor(job_id)
            if supervisor is None or not process_identity_matches(supervisor.identity):
                if (
                    supervisor is None
                    and state.status == CampaignJobStatus.QUEUED
                    and job_id in self._spawning_jobs
                ):
                    return state
                return self._mark_unknown(
                    state,
                    "cancel refused: process identity does not match; no signal sent",
                )
            requested = state.model_copy(
                update={
                    "status": CampaignJobStatus.CANCEL_REQUESTED,
                    "updated_at": utc_now(),
                    "cancellation_requested_at": utc_now(),
                }
            )
            self._write_state(requested)
        detail = request_graceful_cancel(
            supervisor.identity,
            wait_interrupt_seconds=wait_interrupt_seconds,
            wait_terminate_seconds=wait_terminate_seconds,
            sleep=sleep,
        )
        if detail in {"interrupted", "terminated"}:
            with self._lock.hold(wait_seconds=5.0):
                return self._receipt_verified_cancellation(
                    requested,
                    supervisor,
                    detail=detail,
                )
        current = self.reconcile(job_id, wait_seconds=5.0)
        if current.status in {CampaignJobStatus.RUNNING, CampaignJobStatus.CANCEL_REQUESTED}:
            with self._lock.hold(wait_seconds=5.0):
                current = current.model_copy(
                    update={
                        "status": CampaignJobStatus.CANCEL_REQUESTED,
                        "reconciliation_note": detail,
                    }
                )
                self._write_state(current)
        return current

    def reopen(self) -> CampaignJobSupervisor:
        """Return a fresh read-only process view over the same durable root."""

        return type(self)(self.root, popen=self.popen)

    start_job = start
    job_status = status
    cancel_job = cancel

    def accept_external_result(
        self,
        job_id: str,
        *,
        returncode: int,
        detail: str,
        receipt_text: str = "",
    ) -> CampaignJobState:
        """Promote an unknown process outcome using a validated worker receipt."""

        with self._lock.hold(wait_seconds=5.0):
            state = self._load_state(job_id)
            if state.status != CampaignJobStatus.OUTCOME_UNKNOWN:
                raise ValueError(
                    "an external result can only reconcile an outcome_unknown job"
                )
            supervisor = self._load_supervisor(job_id)
            stdout = ""
            stderr = ""
            if supervisor is not None:
                job_dir = self._job_dir(job_id)
                stdout = self._read_log(job_dir / supervisor.stdout_path)
                stderr = self._read_log(job_dir / supervisor.stderr_path)
            if receipt_text and receipt_text not in stdout:
                stdout = f"{stdout.rstrip()}\n{receipt_text}\n" if stdout else receipt_text + "\n"
            status = (
                CampaignJobStatus.CANCELLED
                if state.cancellation_requested_at is not None
                else CampaignJobStatus.SUCCEEDED
                if returncode == 0
                else CampaignJobStatus.FAILED
            )
            finished = utc_now()
            self._write_result(
                CampaignJobResult(
                    job_id=state.job_id,
                    operation_id=state.operation_id,
                    status=status,
                    outcome=status,
                    returncode=returncode,
                    stdout=stdout,
                    stderr=stderr,
                    started_at=state.created_at,
                    finished_at=finished,
                    detail=detail,
                )
            )
            updated = state.model_copy(
                update={
                    "status": status,
                    "updated_at": finished,
                    "reconciliation_note": detail,
                }
            )
            self._write_state(updated)
            return updated

    def reject_unverified_success(self, job_id: str, *, detail: str) -> CampaignJobState:
        """Downgrade a process-level success lacking a valid worker receipt."""

        with self._lock.hold(wait_seconds=5.0):
            state = self._load_state(job_id)
            if state.status != CampaignJobStatus.SUCCEEDED:
                return state
            previous = self.result_record(job_id)
            finished = utc_now()
            self._write_result(
                CampaignJobResult(
                    job_id=state.job_id,
                    operation_id=state.operation_id,
                    status=CampaignJobStatus.OUTCOME_UNKNOWN,
                    outcome=CampaignJobStatus.OUTCOME_UNKNOWN,
                    returncode=previous.returncode if previous is not None else None,
                    stdout=previous.stdout if previous is not None else "",
                    stderr=previous.stderr if previous is not None else "",
                    timed_out=previous.timed_out if previous is not None else False,
                    started_at=(
                        previous.started_at if previous is not None else state.created_at
                    ),
                    finished_at=finished,
                    detail=detail,
                )
            )
            updated = state.model_copy(
                update={
                    "status": CampaignJobStatus.OUTCOME_UNKNOWN,
                    "updated_at": finished,
                    "reconciliation_note": detail,
                }
            )
            self._write_state(updated)
            return updated

    def _mark_unknown(self, state: CampaignJobState, note: str) -> CampaignJobState:
        if state.status.terminal and state.status != CampaignJobStatus.OUTCOME_UNKNOWN:
            return state
        if state.status == CampaignJobStatus.QUEUED and (
            self._lock.depth <= 0 or state.job_id in self._spawning_jobs
        ):
            return state
        updated = state.model_copy(
            update={
                "status": CampaignJobStatus.OUTCOME_UNKNOWN,
                "updated_at": utc_now(),
                "reconciliation_note": note,
            }
        )
        self._write_state(updated)
        if self.result_record(state.job_id) is None:
            self._write_result(
                CampaignJobResult(
                    job_id=state.job_id,
                    operation_id=state.operation_id,
                    status=CampaignJobStatus.OUTCOME_UNKNOWN,
                    outcome=CampaignJobStatus.OUTCOME_UNKNOWN,
                    started_at=state.created_at,
                    finished_at=utc_now(),
                    detail=note,
                )
            )
        return updated

    def _receipt_process_result(
        self,
        state: CampaignJobState,
        supervisor: CampaignJobSupervisorRecord,
        returncode: int,
    ) -> CampaignJobState:
        handles = self._streams.pop(state.job_id, ())
        for handle in handles:
            with suppress(OSError):
                handle.close()
        stdout = self._read_log(self._job_dir(state.job_id) / supervisor.stdout_path)
        stderr = self._read_log(self._job_dir(state.job_id) / supervisor.stderr_path)
        status = (
            CampaignJobStatus.CANCELLED
            if state.cancellation_requested_at is not None
            else CampaignJobStatus.SUCCEEDED
            if returncode == 0
            else CampaignJobStatus.FAILED
        )
        result = CampaignJobResult(
            job_id=state.job_id,
            operation_id=state.operation_id,
            status=status,
            outcome=status,
            returncode=returncode,
            stdout=stdout,
            stderr=stderr,
            started_at=state.created_at,
            finished_at=utc_now(),
        )
        self._write_result(result)
        updated = state.model_copy(
            update={"status": status, "updated_at": result.finished_at}
        )
        self._write_state(updated)
        return updated

    def _receipt_verified_cancellation(
        self,
        state: CampaignJobState,
        supervisor: CampaignJobSupervisorRecord,
        *,
        detail: str,
    ) -> CampaignJobState:
        """Receipt a verified signal-and-death cancellation without Popen."""

        process = self._processes.pop(state.job_id, None)
        returncode = None
        if process is not None:
            with suppress(Exception):
                returncode = process.wait(timeout=0)
        handles = self._streams.pop(state.job_id, ())
        for handle in handles:
            with suppress(OSError):
                handle.close()
        job_dir = self._job_dir(state.job_id)
        finished = utc_now()
        self._write_result(
            CampaignJobResult(
                job_id=state.job_id,
                operation_id=state.operation_id,
                status=CampaignJobStatus.CANCELLED,
                outcome=CampaignJobStatus.CANCELLED,
                returncode=returncode,
                stdout=self._read_log(job_dir / supervisor.stdout_path),
                stderr=self._read_log(job_dir / supervisor.stderr_path),
                started_at=state.created_at,
                finished_at=finished,
                detail=f"verified cancellation: {detail}",
            )
        )
        updated = state.model_copy(
            update={
                "status": CampaignJobStatus.CANCELLED,
                "updated_at": finished,
                "reconciliation_note": f"verified cancellation: {detail}",
            }
        )
        self._write_state(updated)
        return updated


CampaignJobStore = CampaignJobSupervisor
JobSupervisor = CampaignJobSupervisor
