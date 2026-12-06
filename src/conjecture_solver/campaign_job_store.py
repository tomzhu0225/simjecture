"""Durable record storage and validation mixin for CampaignJobSupervisor."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from contextlib import suppress
from pathlib import Path
from typing import Any

from .campaign_job_models import (
    JOB_SCHEMA_VERSION,
    OPERATION_INDEX_FILE,
    REQUEST_FILE,
    RESULT_FILE,
    STATE_FILE,
    SUPERVISOR_FILE,
    CampaignJobRequest,
    CampaignJobResult,
    CampaignJobState,
    CampaignJobSupervisorRecord,
    UnknownJobError,
)
from .fs_atomic import atomic_write_text
from .path_safety import resolve_contained_path


class CampaignJobStoreMixin:
    """Durable JSON record persistence and validation helpers for local jobs."""

    root: Path
    jobs_root: Path
    _operations: dict[str, str]

    def jobs(self) -> tuple[CampaignJobState, ...]:
        """List durable jobs without starting or rerunning any process."""

        states: list[CampaignJobState] = []
        for path in sorted(self.jobs_root.glob(f"*/{STATE_FILE}")):
            with suppress(ValueError, OSError):
                states.append(CampaignJobState.model_validate_json(path.read_text()))
        return tuple(states)

    def request_record(self, job_id: str) -> CampaignJobRequest:
        return self._load_request(job_id)

    def result_record(self, job_id: str) -> CampaignJobResult | None:
        path = self._job_dir(job_id) / RESULT_FILE
        if path.is_symlink() or not path.is_file():
            return None
        return CampaignJobResult.model_validate_json(path.read_text())

    def supervisor_record(self, job_id: str) -> CampaignJobSupervisorRecord | None:
        return self._load_supervisor(job_id)

    def _coerce_request(
        self,
        request: CampaignJobRequest | Mapping[str, Any] | None,
        *,
        operation_id: str | None,
        argv: Sequence[str] | None,
        command: Sequence[str] | None,
        cwd: str | Path | None,
        env: Mapping[str, str] | None,
        timeout_seconds: float,
        metadata: Mapping[str, Any] | None,
    ) -> CampaignJobRequest:
        if request is not None:
            if any(
                value is not None
                for value in (operation_id, argv, command, cwd, env, metadata)
            ):
                raise TypeError("request cannot be combined with request keyword fields")
            return (
                request
                if isinstance(request, CampaignJobRequest)
                else CampaignJobRequest.model_validate(request)
            )
        if operation_id is None:
            raise TypeError("operation_id is required when request is omitted")
        selected = tuple(argv or command or ())
        return CampaignJobRequest(
            operation_id=operation_id,
            argv=selected,
            cwd=str(cwd) if cwd is not None else None,
            env=dict(env) if env is not None else None,
            timeout_seconds=timeout_seconds,
            metadata=dict(metadata or {}),
        )

    def _job_dir(self, job_id: str) -> Path:
        if not job_id or "/" in job_id or "\\" in job_id or job_id in {".", ".."}:
            raise ValueError("invalid campaign job id")
        return self.jobs_root / job_id

    def _load_operation_index(self) -> dict[str, str]:
        path = self.root / OPERATION_INDEX_FILE
        if not path.is_file():
            return {}
        payload = json.loads(path.read_text())
        if payload.get("schema_version") != JOB_SCHEMA_VERSION:
            raise ValueError("invalid campaign job operation index schema")
        operations = payload.get("operations")
        if not isinstance(operations, dict) or not all(
            isinstance(key, str) and isinstance(value, str)
            for key, value in operations.items()
        ):
            raise ValueError("invalid campaign job operation index")
        return dict(operations)

    def _find_operation_job(self, operation_id: str) -> str | None:
        for request_path in sorted(self.jobs_root.glob(f"*/{REQUEST_FILE}")):
            if request_path.is_symlink():
                continue
            with suppress(OSError, ValueError):
                request = CampaignJobRequest.model_validate_json(request_path.read_text())
                if request.operation_id == operation_id:
                    return request_path.parent.name
        return None

    def _persist_operation_index(self) -> None:
        self._atomic_write(
            self.root / OPERATION_INDEX_FILE,
            {"schema_version": JOB_SCHEMA_VERSION, "operations": self._operations},
        )

    def _load_request(self, job_id: str) -> CampaignJobRequest:
        path = self._job_dir(job_id) / REQUEST_FILE
        if path.is_symlink() or not path.is_file():
            raise UnknownJobError(job_id)
        return CampaignJobRequest.model_validate_json(path.read_text())

    def _load_state(self, job_id: str) -> CampaignJobState:
        path = self._job_dir(job_id) / STATE_FILE
        if path.is_symlink() or not path.is_file():
            raise UnknownJobError(job_id)
        return CampaignJobState.model_validate_json(path.read_text())

    def _load_supervisor(self, job_id: str) -> CampaignJobSupervisorRecord | None:
        path = self._job_dir(job_id) / SUPERVISOR_FILE
        if path.is_symlink() or not path.is_file():
            return None
        with suppress(OSError, ValueError):
            record = CampaignJobSupervisorRecord.model_validate_json(path.read_text())
            request = self._load_request(job_id)
            identity = record.identity
            job_dir = self._job_dir(job_id)
            raw_stdout = Path(record.stdout_path)
            raw_stderr = Path(record.stderr_path)
            if raw_stdout.is_symlink() or raw_stderr.is_symlink():
                return None
            resolve_contained_path(job_dir, record.stdout_path, allow_root=False)
            resolve_contained_path(job_dir, record.stderr_path, allow_root=False)
            if (
                record.job_id != job_id
                or record.operation_id != request.operation_id
                or identity.argv != request.argv
                or identity.run_directory != str(job_dir)
            ):
                return None
            return record
        return None

    def _write_request(self, job_id: str, request: CampaignJobRequest) -> None:
        self._atomic_write(
            self._job_dir(job_id) / REQUEST_FILE,
            request.model_dump(mode="json"),
        )

    def _write_state(self, state: CampaignJobState) -> None:
        self._atomic_write(
            self._job_dir(state.job_id) / STATE_FILE,
            state.model_dump(mode="json"),
        )

    def _write_supervisor(self, supervisor: CampaignJobSupervisorRecord) -> None:
        self._atomic_write(
            self._job_dir(supervisor.job_id) / SUPERVISOR_FILE,
            supervisor.model_dump(mode="json"),
        )

    def _write_result(self, result: CampaignJobResult) -> None:
        self._atomic_write(
            self._job_dir(result.job_id) / RESULT_FILE,
            result.model_dump(mode="json"),
        )

    @staticmethod
    def _atomic_write(path: Path, payload: Mapping[str, Any]) -> None:
        encoded = json.dumps(payload, indent=2, sort_keys=True, default=str) + "\n"
        atomic_write_text(path, encoded, fsync=True)

    @staticmethod
    def _poll(process: Any) -> int | None:
        with suppress(Exception):
            return process.poll()
        return None

    @staticmethod
    def _read_log(path: Path) -> str:
        with suppress(OSError):
            if path.is_symlink() or not path.is_file():
                return ""
            return path.read_text(errors="replace")
        return ""
