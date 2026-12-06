"""Typed durable models, constants, and exceptions for local simulation jobs."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from datetime import datetime
from enum import StrEnum
from pathlib import Path
from typing import Any, Literal

from pydantic import Field, model_validator

from .models import StrictModel
from .mvp_launch import ProcessIdentity

JOB_SCHEMA_VERSION = "0.1.0"
KERNEL_WORKER_SCHEMA_VERSION = "0.1.0"
REQUEST_FILE = "request.json"
STATE_FILE = "state.json"
RESULT_FILE = "result.json"
SUPERVISOR_FILE = "supervisor.json"
OPERATION_INDEX_FILE = "operation_index.json"
CAMPAIGN_LOCK_FILE = ".campaign-write.lock"


def kernel_worker_request_sha256(payload: Mapping[str, Any]) -> str:
    """Hash the immutable worker payload without its self-describing digest."""

    identity = dict(payload)
    identity.pop("worker_request_sha256", None)
    encoded = json.dumps(
        identity,
        ensure_ascii=False,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode()
    return hashlib.sha256(encoded).hexdigest()


def kernel_worker_result_path(request_path: str | Path) -> Path:
    """Return the durable receipt path paired with a kernel worker request."""

    path = Path(request_path)
    return path.with_suffix(".result.json")


class CampaignJobStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    CANCEL_REQUESTED = "cancel_requested"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"
    OUTCOME_UNKNOWN = "outcome_unknown"

    @property
    def terminal(self) -> bool:
        return self in {
            self.SUCCEEDED,
            self.FAILED,
            self.CANCELLED,
            self.OUTCOME_UNKNOWN,
        }


class CampaignJobRequest(StrictModel):
    """Immutable request identity persisted before a process is started."""

    schema_version: Literal["0.1.0"] = JOB_SCHEMA_VERSION
    operation_id: str = Field(min_length=1, max_length=256)
    argv: tuple[str, ...] = ()
    command: tuple[str, ...] | None = None
    cwd: str | None = None
    env: dict[str, str] | None = None
    timeout_seconds: float = Field(default=600.0, gt=0)
    metadata: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def normalize_command(self) -> CampaignJobRequest:
        if "\x00" in self.operation_id:
            raise ValueError("campaign job operation_id cannot contain NUL bytes")
        if not self.argv and self.command is None:
            raise ValueError("campaign job request requires a non-empty argv")
        if self.argv and self.command is not None and self.argv != self.command:
            raise ValueError("argv and command must match when both are supplied")
        selected = self.argv or self.command
        assert selected is not None
        if not all(isinstance(item, str) and item for item in selected):
            raise ValueError("campaign job argv entries must be non-empty strings")
        if any("\x00" in item for item in selected):
            raise ValueError("campaign job argv cannot contain NUL bytes")
        if self.cwd is not None:
            cwd = Path(self.cwd).expanduser().resolve()
            if not cwd.is_dir():
                raise ValueError(f"campaign job cwd is not a directory: {cwd}")
        if self.env is not None and any(
            not isinstance(key, str)
            or not key
            or "\x00" in key
            or not isinstance(value, str)
            or "\x00" in value
            for key, value in self.env.items()
        ):
            raise ValueError("campaign job environment contains an invalid entry")
        object.__setattr__(self, "argv", tuple(selected))
        object.__setattr__(self, "command", None)
        return self

    @property
    def request_sha256(self) -> str:
        payload = self.model_dump(mode="json", exclude={"schema_version"})
        return hashlib.sha256(
            json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()


class CampaignJobState(StrictModel):
    """Durable lifecycle projection for one simulation job."""

    schema_version: Literal["0.1.0"] = JOB_SCHEMA_VERSION
    job_id: str = Field(min_length=1)
    operation_id: str = Field(min_length=1)
    request_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    status: CampaignJobStatus
    created_at: datetime
    updated_at: datetime
    pid: int | None = Field(default=None, ge=1)
    cancellation_requested_at: datetime | None = None
    reconciliation_note: str | None = None


class CampaignJobResult(StrictModel):
    """Receipt written only when an outcome is known (or explicitly unknown)."""

    schema_version: Literal["0.1.0"] = JOB_SCHEMA_VERSION
    job_id: str = Field(min_length=1)
    operation_id: str = Field(min_length=1)
    status: CampaignJobStatus
    outcome: CampaignJobStatus | None = None
    returncode: int | None = None
    stdout: str = ""
    stderr: str = ""
    timed_out: bool = False
    started_at: datetime | None = None
    finished_at: datetime
    detail: str | None = None


class CampaignJobSupervisorRecord(StrictModel):
    """Verified process binding persisted separately from lifecycle state."""

    schema_version: Literal["0.1.0"] = JOB_SCHEMA_VERSION
    job_id: str = Field(min_length=1)
    operation_id: str = Field(min_length=1)
    identity: ProcessIdentity
    stdout_path: str = Field(min_length=1)
    stderr_path: str = Field(min_length=1)
    written_at: datetime


class JobConflictError(ValueError):
    """An operation id was reused for a different immutable request."""


class UnknownJobError(KeyError):
    """No durable job exists for the supplied id."""


class CampaignLockBusyError(RuntimeError):
    """Another process currently owns the campaign mutation lock."""
