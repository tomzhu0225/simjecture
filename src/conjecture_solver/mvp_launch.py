"""Minimal study process lifecycle and read-only historical launch contracts.

The launcher materializes operator inputs as files and never builds a shell
string. Hypothesis text stays out of argv except as a path to those files.
"""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
import sys
import time
from collections.abc import Sequence
from contextlib import suppress
from datetime import UTC, datetime
from pathlib import Path
from typing import IO, Any, Literal

from pydantic import Field, model_validator

from .fs_atomic import atomic_write_text
from .models import StrictModel
from .mvp_control import ControlCommand, write_control
from .process_identity import (
    ProcessIdentity,
    _argv_targets_run,
    _read_process_argv,
    _starttime_from_stat,
    process_identity_matches,
    request_graceful_cancel,
)
from .process_identity import (
    _read_process_argv as _pi_read_process_argv,
)
from .process_identity import (
    read_process_identity as _pi_read_process_identity,
)
from .run_lock import (
    OPERATOR_INPUT_DIR,
    RUN_LOCK_NAME,
    MVPOutputLock,
    RunAlreadyActiveError,
    _load_secure_json,
    _secure_operator_directory,
    output_lock_is_held,
)

CONTROLLER_LOG_NAME = "controller.log"
LAUNCH_RECORD_NAME = "launch.json"
SUPERVISOR_RECORD_NAME = "supervisor.json"
HYPOTHESIS_FILE_NAME = "hypothesis.txt"
INSTRUCTION_FILE_NAME = "instruction.txt"
GUIDED_COMMISSIONING_DIR_NAME = "guided_commissioning"
CAMPAIGN_ID_PATTERN = r"^[A-Za-z][A-Za-z0-9_.-]{0,127}$"
DSH_SESSION_ID_PATTERN = r"^[A-Za-z][A-Za-z0-9_.-]{0,127}$"
# Historical engine values remain readable in archived launch records.
ReasoningEngine = Literal["native", "dsh"]
REMOVED_WORKFLOW_MESSAGE = (
    "Legacy workflow formats have been removed. "
    "Start a new study with 'simjecture study' or in the workspace; "
    "existing records remain readable."
)


class MVPLaunchRequest(StrictModel):
    hypothesis: str = Field(min_length=1)
    instruction: str | None = None
    campaign_id: str = Field(pattern=CAMPAIGN_ID_PATTERN)
    output_directory: str
    max_wall_seconds: float = Field(default=21_600.0, gt=0)
    max_command_seconds: float = Field(default=600.0, gt=0)
    max_workspace_mb: int = Field(default=512, ge=1)
    max_file_mb: int = Field(default=64, ge=1)
    max_memory_mb: int = Field(default=4096, ge=1)
    max_iterations: int | None = Field(default=None, ge=1)
    max_tool_output_chars: int = Field(default=30_000, ge=1)
    command_heartbeat_seconds: float = Field(default=30.0, gt=0)
    literature_search_timeout_seconds: float = Field(default=20.0, gt=0)
    recent_full_turns: int = Field(default=8, ge=1)
    max_model_retries: int = Field(default=3, ge=0)
    model_failover_after: int = Field(default=2, ge=1)
    ledger: str | None = None
    guided_commission: str | None = None
    skills_directory: str | None = None
    capability_directory: str | None = None
    use_glm: bool = False
    reason: str | None = None
    engine: ReasoningEngine = "native"
    dsh_session_id: str | None = Field(default=None, pattern=DSH_SESSION_ID_PATTERN)
    executable: tuple[str, ...] = ()

    @model_validator(mode="after")
    def validate_route(self) -> MVPLaunchRequest:
        if self.use_glm and not (self.reason and self.reason.strip()):
            raise ValueError("use_glm requires a non-empty reason")
        if self.engine == "native" and self.dsh_session_id is not None:
            raise ValueError("dsh_session_id requires engine='dsh'")
        return self


class MVPLaunchPlan(StrictModel):
    request: MVPLaunchRequest
    output_directory: str
    hypothesis_file: str
    instruction_file: str | None = None
    guided_commission_file: str | None = None
    launch_record: str
    controller_log: str
    argv: tuple[str, ...]
    engine: ReasoningEngine = "native"
    dsh_session_id: str | None = None


class LaunchConflictError(ValueError):
    """An output directory already contains a different launch contract."""


class ResumeError(ValueError):
    """A campaign cannot be resumed from the stored operator launch record."""


def default_mvp_executable() -> tuple[str, ...]:
    return (sys.executable, "-m", "conjecture_solver")


def validate_campaign_id(value: str) -> str:
    candidate = value.strip()
    if not re.fullmatch(CAMPAIGN_ID_PATTERN, candidate):
        raise ValueError(
            "campaign id must start with a letter and use only letters, digits, '_', '.', or '-'"
        )
    return candidate


def materialize_operator_input(
    request: MVPLaunchRequest,
    *,
    create_output: bool = True,
    resume: bool = False,
) -> MVPLaunchPlan:
    from .study_launch import NativeStudyRequest, materialize_native

    if isinstance(request, NativeStudyRequest):
        return materialize_native(request, resume=resume)
    raise ValueError(REMOVED_WORKFLOW_MESSAGE)


def read_process_identity(
    pid: int,
    argv: Sequence[str] = (),
    *,
    run_directory: str | Path | None = None,
) -> ProcessIdentity | None:
    if _read_process_argv is _pi_read_process_argv:
        return _pi_read_process_identity(pid, argv, run_directory=run_directory)
    stat_path = Path(f"/proc/{pid}/stat")
    if not stat_path.is_file():
        return None
    try:
        stat_text = stat_path.read_text()
    except OSError:
        return None
    starttime = _starttime_from_stat(stat_text)
    if starttime is None:
        return None
    actual_argv = _read_process_argv(pid)
    for _ in range(5):
        if actual_argv is not None or not stat_path.is_file():
            break
        time.sleep(0.01)
        actual_argv = _read_process_argv(pid)
    if actual_argv is None and argv:
        actual_argv = tuple(argv)
    if actual_argv is None:
        return None
    return ProcessIdentity(
        pid=pid,
        starttime=starttime,
        argv=actual_argv,
        launched_at=datetime.now(UTC).isoformat(),
        run_directory=(
            str(Path(run_directory).expanduser().resolve()) if run_directory is not None else None
        ),
    )


def write_supervisor_record(output_directory: str | Path, identity: ProcessIdentity) -> Path:
    root = Path(output_directory).expanduser().resolve()
    operator = _secure_operator_directory(root, create=True)
    path = operator / SUPERVISOR_RECORD_NAME
    bound = identity.model_copy(update={"run_directory": str(root)})
    payload = {
        "schema_version": "0.2.0",
        "pid": bound.pid,
        "starttime": bound.starttime,
        "argv": list(bound.argv),
        "launched_at": bound.launched_at,
        "run_directory": bound.run_directory,
    }
    atomic_write_text(path, json.dumps(payload, indent=2, sort_keys=True) + "\n")
    return path


def load_supervisor_record(output_directory: str | Path) -> ProcessIdentity | None:
    root = Path(output_directory).expanduser().resolve()
    try:
        operator = _secure_operator_directory(root, create=False)
    except (FileNotFoundError, ValueError):
        return None
    path = operator / SUPERVISOR_RECORD_NAME
    payload = _load_secure_json(path, root=root)
    if payload is None or payload.get("schema_version") != "0.2.0":
        return None
    pid = payload.get("pid")
    starttime = payload.get("starttime")
    argv = payload.get("argv")
    launched_at = payload.get("launched_at")
    run_directory = payload.get("run_directory")
    if isinstance(pid, bool) or not isinstance(pid, int) or pid < 1:
        return None
    if not isinstance(starttime, str) or not isinstance(launched_at, str):
        return None
    if not isinstance(argv, list) or not all(isinstance(item, str) for item in argv):
        return None
    if not isinstance(run_directory, str):
        return None
    try:
        recorded_root = Path(run_directory).expanduser().resolve()
    except OSError:
        return None
    if recorded_root != root or not _argv_targets_run(tuple(argv), root):
        return None
    identity = ProcessIdentity(
        pid=pid,
        starttime=starttime,
        argv=tuple(argv),
        launched_at=launched_at,
        run_directory=str(root),
    )
    return identity if process_identity_matches(identity) else None


class ManagedCampaign:
    """A runner subprocess started by this operator interface."""

    def __init__(
        self,
        plan: MVPLaunchPlan,
        process: subprocess.Popen[bytes],
        identity: ProcessIdentity,
        log_handle: IO[bytes],
    ) -> None:
        self.plan = plan
        self.process = process
        self.identity = identity
        self.log_handle = log_handle

    def poll(self) -> int | None:
        return self.process.poll()

    def is_alive(self) -> bool:
        if self.process.poll() is not None:
            return False
        return process_identity_matches(self.identity)

    def cancel(
        self,
        *,
        wait_interrupt_seconds: float = 20.0,
        wait_terminate_seconds: float = 10.0,
        sleep: Any = time.sleep,
    ) -> str:
        result = request_graceful_cancel(
            self.identity,
            wait_interrupt_seconds=wait_interrupt_seconds,
            wait_terminate_seconds=wait_terminate_seconds,
            sleep=sleep,
        )
        with suppress(Exception):
            self.process.poll()
        return result

    def close(self) -> None:
        with suppress(OSError):
            self.log_handle.close()


def start_managed_campaign(
    plan: MVPLaunchPlan,
    *,
    popen: Any = subprocess.Popen,
) -> ManagedCampaign:
    from .study_launch import NativeStudyRequest

    if not isinstance(plan.request, NativeStudyRequest) or plan.request.mode != "minimal":
        raise ValueError(REMOVED_WORKFLOW_MESSAGE)
    log_path = Path(plan.controller_log)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    log_handle = log_path.open("ab", buffering=0)
    try:
        process = popen(
            list(plan.argv),
            stdout=log_handle,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
    except Exception:
        log_handle.close()
        raise
    identity = read_process_identity(
        process.pid,
        plan.argv,
        run_directory=plan.output_directory,
    )
    if identity is None:
        identity = ProcessIdentity(
            pid=process.pid,
            starttime="unavailable",
            argv=plan.argv,
            launched_at=datetime.now(UTC).isoformat(),
            run_directory=plan.output_directory,
        )
    if not (Path(plan.output_directory) / "study-launch.json").exists():
        write_supervisor_record(plan.output_directory, identity)
    return ManagedCampaign(
        plan=plan,
        process=process,
        identity=identity,
        log_handle=log_handle,
    )


def load_launch_request(run_directory: str | Path) -> MVPLaunchRequest | None:
    root = Path(run_directory).expanduser().resolve()
    try:
        operator = _secure_operator_directory(root, create=False)
    except (FileNotFoundError, ValueError):
        return None
    path = operator / LAUNCH_RECORD_NAME
    payload = _load_secure_json(path, root=root)
    if payload is None:
        return None
    schema_version = payload.get("schema_version")
    if schema_version == "0.1.0":
        raise ResumeError(
            "legacy launch record does not contain the complete MVP contract; "
            "repeat the reviewed original command"
        )
    if schema_version not in {"0.2.0", "0.3.0"}:
        raise ResumeError(f"unsupported launch record schema: {schema_version!r}")
    blockers = payload.get("automatic_resume_blockers") or []
    if not isinstance(blockers, list) or not all(isinstance(item, str) for item in blockers):
        raise ResumeError("launch record has invalid automatic_resume_blockers")
    if blockers:
        raise ResumeError(
            "automatic resume is disabled for this non-self-contained contract: "
            + "; ".join(blockers)
            + ". Repeat the reviewed original command instead."
        )
    hypothesis_name = payload.get("hypothesis_file") or HYPOTHESIS_FILE_NAME
    if hypothesis_name != HYPOTHESIS_FILE_NAME:
        raise ResumeError("launch record hypothesis_file must be hypothesis.txt")
    hypothesis_path = _contained_regular_file(
        root,
        operator / HYPOTHESIS_FILE_NAME,
        description="stored hypothesis",
    )
    try:
        hypothesis = hypothesis_path.read_text()
    except OSError:
        raise ResumeError("stored hypothesis could not be read") from None
    expected_hypothesis_hash = payload.get("hypothesis_sha256")
    if expected_hypothesis_hash != _sha256_text(hypothesis):
        raise ResumeError("stored hypothesis identity does not match launch.json")
    instruction = None
    instruction_name = payload.get("instruction_file")
    if instruction_name is not None:
        if instruction_name != INSTRUCTION_FILE_NAME:
            raise ResumeError("launch record instruction_file must be instruction.txt")
        instruction_path = _contained_regular_file(
            root,
            operator / INSTRUCTION_FILE_NAME,
            description="stored instruction",
        )
        instruction = instruction_path.read_text()
        if payload.get("instruction_sha256") != _sha256_text(instruction):
            raise ResumeError("stored instruction identity does not match launch.json")

    guided_commission = None
    guided_name = payload.get("guided_commission")
    if guided_name is not None:
        expected = f"{GUIDED_COMMISSIONING_DIR_NAME}/manifest.json"
        if guided_name != expected:
            raise ResumeError("guided commissioning path is not self-contained")
        guided_path = _contained_regular_file(
            root,
            operator / GUIDED_COMMISSIONING_DIR_NAME / "manifest.json",
            description="guided commissioning manifest",
        )
        from .mvp_guidance import MVPGuidedCommissioningPackage

        package = MVPGuidedCommissioningPackage.read(guided_path)
        if payload.get("guided_commission_sha256") != package.package_sha256:
            raise ResumeError("guided commissioning identity does not match launch.json")
        guided_commission = str(guided_path)
    return _build_launch_request(
        payload,
        root=root,
        schema_version=schema_version,
        hypothesis=hypothesis,
        instruction=instruction,
        guided_commission=guided_commission,
    )


def _build_launch_request(
    payload: dict[str, Any],
    *,
    root: Path,
    schema_version: str,
    hypothesis: str,
    instruction: str | None,
    guided_commission: str | None,
) -> MVPLaunchRequest:
    raw_engine = str(payload.get("engine") or "native") if schema_version == "0.3.0" else "native"
    if raw_engine == "dsh":
        engine: ReasoningEngine = "dsh"
    elif raw_engine == "native":
        engine = "native"
    else:
        raise ResumeError(f"stored launch contract is invalid: unsupported engine {raw_engine!r}")
    try:
        return MVPLaunchRequest(
            hypothesis=hypothesis,
            instruction=instruction,
            campaign_id=str(payload.get("campaign_id") or root.name),
            output_directory=str(root),
            max_wall_seconds=float(payload.get("max_wall_seconds", 21_600.0)),
            max_command_seconds=float(payload.get("max_command_seconds", 600.0)),
            max_workspace_mb=int(payload.get("max_workspace_mb", 512)),
            max_file_mb=int(payload.get("max_file_mb", 64)),
            max_memory_mb=int(payload.get("max_memory_mb", 4096)),
            max_iterations=(
                int(payload["max_iterations"])
                if payload.get("max_iterations") is not None
                else None
            ),
            max_tool_output_chars=int(payload.get("max_tool_output_chars", 30_000)),
            command_heartbeat_seconds=float(payload.get("command_heartbeat_seconds", 30.0)),
            literature_search_timeout_seconds=float(
                payload.get("literature_search_timeout_seconds", 20.0)
            ),
            recent_full_turns=int(payload.get("recent_full_turns", 12)),
            max_model_retries=int(payload.get("max_model_retries", 3)),
            model_failover_after=int(payload.get("model_failover_after", 2)),
            ledger=_load_recorded_path(payload.get("ledger"), root, "ledger"),
            guided_commission=guided_commission,
            skills_directory=_load_recorded_path(
                payload.get("skills_directory"), root, "skills directory"
            ),
            capability_directory=_load_recorded_path(
                payload.get("capability_directory"), root, "capability directory"
            ),
            use_glm=payload.get("use_glm") is True,
            reason=(str(payload["reason"]) if isinstance(payload.get("reason"), str) else None),
            engine=engine,
            dsh_session_id=(
                str(payload["dsh_session_id"])
                if schema_version == "0.3.0" and isinstance(payload.get("dsh_session_id"), str)
                else None
            ),
        )
    except ResumeError:
        raise
    except Exception as error:
        raise ResumeError(f"stored launch contract is invalid: {error}") from error


def request_verified_pause(
    run_directory: str | Path,
    *,
    source: str = "operator",
) -> str:
    """Ask a verified live runner to pause after the current action."""

    if (Path(run_directory) / "study-launch.json").exists():
        from .study_launch import control_native

        return control_native(run_directory, "pause")
    record = load_supervisor_record(run_directory)
    if record is None or not process_identity_matches(record):
        return "No running study to pause."
    write_control(run_directory, ControlCommand.PAUSE, source=source)
    return "pause requested at the next action boundary"


def prepare_resume(run_directory: str | Path) -> MVPLaunchPlan:
    root = Path(run_directory).expanduser().resolve()
    if (root / "study-launch.json").exists():
        from .study_launch import resume_native

        return resume_native(root)
    if not root.is_dir():
        raise ResumeError(f"run directory does not exist: {root}")
    raise ResumeError(REMOVED_WORKFLOW_MESSAGE)


def _contained_regular_file(root: Path, path: Path, *, description: str) -> Path:
    if path.is_symlink():
        raise ResumeError(f"{description} must not be a symlink")
    try:
        resolved = path.resolve(strict=True)
    except (OSError, FileNotFoundError) as error:
        raise ResumeError(f"{description} is missing or unreadable") from error
    if not resolved.is_relative_to(root) or not resolved.is_file():
        raise ResumeError(f"{description} must be a regular file inside the run")
    return resolved


def _load_recorded_path(value: Any, root: Path, description: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or not value:
        raise ResumeError(f"stored {description} path is invalid")
    candidate = Path(value)
    resolved = (root / candidate).resolve() if not candidate.is_absolute() else candidate.resolve()
    if not resolved.is_relative_to(root):
        raise ResumeError(f"stored {description} path escapes the run directory")
    return str(resolved)


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


__all__ = [
    "CAMPAIGN_ID_PATTERN",
    "CONTROLLER_LOG_NAME",
    "DSH_SESSION_ID_PATTERN",
    "GUIDED_COMMISSIONING_DIR_NAME",
    "HYPOTHESIS_FILE_NAME",
    "INSTRUCTION_FILE_NAME",
    "LAUNCH_RECORD_NAME",
    "OPERATOR_INPUT_DIR",
    "REMOVED_WORKFLOW_MESSAGE",
    "RUN_LOCK_NAME",
    "SUPERVISOR_RECORD_NAME",
    "LaunchConflictError",
    "MVPLaunchPlan",
    "MVPLaunchRequest",
    "MVPOutputLock",
    "ManagedCampaign",
    "ProcessIdentity",
    "ReasoningEngine",
    "ResumeError",
    "RunAlreadyActiveError",
    "_argv_targets_run",
    "_read_process_argv",
    "default_mvp_executable",
    "load_launch_request",
    "load_supervisor_record",
    "materialize_operator_input",
    "output_lock_is_held",
    "prepare_resume",
    "process_identity_matches",
    "read_process_identity",
    "request_graceful_cancel",
    "request_verified_pause",
    "start_managed_campaign",
    "validate_campaign_id",
    "write_supervisor_record",
]
