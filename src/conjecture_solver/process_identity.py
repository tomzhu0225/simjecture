"""Layer-0 verified process identity inspection and safe cancellation helpers.

Mirrors the process-identity contract used by ``mvp_launch.py`` and
``research_helper_runtime.py`` with strict PID validation (rejecting ``bool``
and ``pid <= 0``), self-PID/session protection, and ``/proc`` availability
guards so callers can re-export or delegate without circular imports.
"""

from __future__ import annotations

import os
import signal
import sys
import time
from collections.abc import Sequence
from contextlib import suppress
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, TypeGuard

from pydantic import Field, field_validator

from .models import StrictModel

PROC_ROOT = Path("/proc")


class ProcessIdentity(StrictModel):
    """Durable identity for a launched process surviving PID reuse checks."""

    pid: int = Field(ge=1)
    starttime: str
    argv: tuple[str, ...]
    launched_at: str
    run_directory: str | None = None

    @field_validator("pid", mode="before")
    @classmethod
    def _reject_bool_pid(cls, value: object) -> object:
        if isinstance(value, bool):
            raise ValueError("pid must be a positive integer, not bool")
        return value


def is_valid_pid(pid: object) -> TypeGuard[int]:
    """Return True iff *pid* is a real integer >= 1 (explicitly rejecting ``bool``)."""
    return not isinstance(pid, bool) and isinstance(pid, int) and pid >= 1


def is_self_or_own_session(pid: object) -> bool:
    """Return True when *pid* is invalid, equals this process, or equals this session leader."""
    if not is_valid_pid(pid):
        return True
    if pid == os.getpid():
        return True
    if sys.platform != "win32":
        with suppress(OSError):
            if pid == os.getsid(0):
                return True
    return False


def proc_available(proc_root: Path = PROC_ROOT) -> bool:
    """Return True when the Linux ``/proc`` filesystem root is accessible."""
    try:
        return proc_root.is_dir()
    except OSError:
        return False


def _stat_fields(stat_text: str) -> list[str] | None:
    close = stat_text.rfind(")")
    if close < 0:
        return None
    return stat_text[close + 2 :].split()


def _starttime_from_stat(stat_text: str) -> str | None:
    fields = _stat_fields(stat_text)
    if fields is None or len(fields) < 20:
        return None
    return fields[19]


def _state_from_stat_path(pid: object, *, proc_root: Path = PROC_ROOT) -> str | None:
    if not is_valid_pid(pid) or not proc_available(proc_root):
        return None
    path = proc_root / str(pid) / "stat"
    if not path.is_file():
        return None
    try:
        fields = _stat_fields(path.read_text())
    except OSError:
        return None
    if not fields:
        return None
    return fields[0]


def _read_process_argv(
    pid: int, *, proc_root: Path = PROC_ROOT
) -> tuple[str, ...] | None:
    if not is_valid_pid(pid) or not proc_available(proc_root):
        return None
    path = proc_root / str(pid) / "cmdline"
    try:
        encoded = path.read_bytes()
    except OSError:
        return None
    parts = encoded.rstrip(b"\0").split(b"\0") if encoded else []
    if not parts:
        return None
    return tuple(part.decode(errors="surrogateescape") for part in parts)


def read_process_stat(
    pid: object, *, proc_root: Path = PROC_ROOT
) -> dict[str, Any] | None:
    """Read basic UID-owned ``/proc/<pid>/stat`` metadata, ignoring zombies/exited."""
    if not is_valid_pid(pid) or not proc_available(proc_root):
        return None
    try:
        path = proc_root / str(pid)
        if sys.platform != "win32" and path.stat().st_uid != os.getuid():
            return None
        fields = _stat_fields((path / "stat").read_text())
        if fields is None or len(fields) < 20 or fields[0] in {"Z", "X"}:
            return None
        return {
            "pid": pid,
            "ppid": int(fields[1]),
            "session": int(fields[3]),
            "starttime": fields[19],
        }
    except (OSError, ValueError, IndexError):
        return None


def read_process_identity(
    pid: int,
    argv: Sequence[str] = (),
    *,
    run_directory: str | Path | None = None,
    proc_root: Path = PROC_ROOT,
) -> ProcessIdentity | None:
    """Read a verified ``ProcessIdentity`` for *pid* from ``/proc``."""
    if not is_valid_pid(pid) or not proc_available(proc_root):
        return None
    stat_path = proc_root / str(pid) / "stat"
    if not stat_path.is_file():
        return None
    try:
        stat_text = stat_path.read_text()
    except OSError:
        return None
    starttime = _starttime_from_stat(stat_text)
    if starttime is None:
        return None
    actual_argv = _read_process_argv(pid, proc_root=proc_root)
    for _ in range(5):
        if actual_argv is not None or not stat_path.is_file():
            break
        time.sleep(0.01)
        actual_argv = _read_process_argv(pid, proc_root=proc_root)
    if actual_argv is None and argv:
        actual_argv = tuple(argv)
    if actual_argv is None:
        return None
    resolved_dir = (
        str(Path(run_directory).expanduser().resolve()) if run_directory is not None else None
    )
    return ProcessIdentity(
        pid=pid,
        starttime=starttime,
        argv=actual_argv,
        launched_at=datetime.now(UTC).isoformat(),
        run_directory=resolved_dir,
    )


def process_identity_matches(
    expected: ProcessIdentity, *, proc_root: Path = PROC_ROOT
) -> bool:
    """Return True iff *expected* still matches a live non-zombie process."""
    if not is_valid_pid(expected.pid) or not proc_available(proc_root):
        return False
    current = read_process_identity(expected.pid, proc_root=proc_root)
    if current is None:
        return False
    if current.starttime != expected.starttime or current.argv != expected.argv:
        return False
    # Re-verify both state and starttime after cmdline read to close PID-reuse TOCTOU.
    stat_path = proc_root / str(expected.pid) / "stat"
    try:
        recheck = _stat_fields(stat_path.read_text())
    except OSError:
        return False
    return (
        recheck is not None
        and len(recheck) >= 20
        and recheck[0] not in {"Z", "X"}
        and recheck[19] == expected.starttime
    )


def request_graceful_cancel(
    identity: ProcessIdentity,
    *,
    wait_interrupt_seconds: float = 20.0,
    wait_terminate_seconds: float = 10.0,
    sleep: Any = time.sleep,
) -> str:
    """Cancel a verified campaign tree and its supervisor without using SIGKILL."""
    if is_self_or_own_session(identity.pid):
        return "Refusing to cancel current process or session leader."
    if not process_identity_matches(identity):
        return "Study process is no longer running."
    _cancel_active_campaign_jobs(
        identity,
        wait_interrupt_seconds=wait_interrupt_seconds,
        wait_terminate_seconds=wait_terminate_seconds,
        sleep=sleep,
    )
    if not _signal_verified(identity, signal.SIGINT):
        result = "process already exited"
    elif _wait_for_exit(identity, wait_interrupt_seconds, sleep=sleep):
        result = "interrupted"
    elif not process_identity_matches(identity):
        result = "Study process exited after interrupt."
    elif not _signal_verified(identity, signal.SIGTERM):
        result = "interrupted"
    elif _wait_for_exit(identity, wait_terminate_seconds, sleep=sleep):
        result = "terminated"
    else:
        result = "Cancel requested; waiting for process to stop."
    _cancel_active_campaign_jobs(
        identity,
        wait_interrupt_seconds=wait_interrupt_seconds,
        wait_terminate_seconds=wait_terminate_seconds,
        sleep=sleep,
    )
    return result


def _cancel_active_campaign_jobs(
    identity: ProcessIdentity,
    *,
    wait_interrupt_seconds: float,
    wait_terminate_seconds: float,
    sleep: Any,
) -> tuple[str, ...]:
    """Best-effort cancellation of verified durable jobs under ``identity.run_directory``."""
    if identity.run_directory is None:
        return ()
    try:
        root = Path(identity.run_directory).expanduser().resolve()
    except OSError:
        return ()
    if (root / "research.json").exists():
        try:
            from .research_service import ResearchService

            ResearchService(root).cancel_active()
        except Exception:  # noqa: BLE001 - parent cancellation must still proceed
            pass
    jobs_root = root / "jobs"
    if not (jobs_root / "jobs").is_dir():
        return ()
    try:
        from .campaign_jobs import CampaignJobSupervisor

        supervisor = CampaignJobSupervisor(jobs_root)
        outcomes: list[str] = []
        for state in supervisor.jobs():
            if state.status.terminal:
                continue
            cancelled = supervisor.cancel(
                state.job_id,
                wait_interrupt_seconds=min(max(0.0, wait_interrupt_seconds), 5.0),
                wait_terminate_seconds=min(max(0.0, wait_terminate_seconds), 2.0),
                sleep=sleep,
            )
            outcomes.append(f"{state.operation_id}:{cancelled.status.value}")
        return tuple(outcomes)
    except Exception:  # noqa: BLE001 - parent cancellation must still proceed
        return ()


def _signal_verified(identity: ProcessIdentity, sig: signal.Signals) -> bool:
    if is_self_or_own_session(identity.pid) or not process_identity_matches(identity):
        return False
    if sys.platform == "win32":
        with suppress(ProcessLookupError, PermissionError, OSError):
            os.kill(identity.pid, sig)
            return True
        return False
    try:
        group = os.getpgid(identity.pid)
        if group == identity.pid:
            if group == os.getpgrp() or group == os.getsid(0):
                return False
            os.killpg(group, sig)
        else:
            os.kill(identity.pid, sig)
    except (ProcessLookupError, PermissionError, OSError):
        return False
    return True


def _wait_for_exit(
    identity: ProcessIdentity,
    timeout_seconds: float,
    *,
    sleep: Any,
) -> bool:
    deadline = time.monotonic() + max(0.0, timeout_seconds)
    while time.monotonic() < deadline:
        if not process_identity_matches(identity):
            return True
        sleep(0.05)
    return not process_identity_matches(identity)


def _argv_targets_run(argv: tuple[str, ...], root: Path) -> bool:
    native_modules = {
        "conjecture_solver.study",
        "conjecture_solver.agent_supervisor",
        "conjecture_solver.research_supervisor",
    }
    native_aliases = {"simjecture-supervise", "simjecture-research"}
    module = argv[2] if len(argv) > 2 and argv[1] == "-m" else None
    native = module in native_modules or any(
        Path(item).name in native_aliases for item in argv[:2]
    )
    if not native:
        command = next((item for item in ("study", "mvp", "dsh-run") if item in argv), None)
        if command is None:
            return False
        prefix = argv[: argv.index(command)]
        module_entry = module == "conjecture_solver"
        console_entry = any(
            Path(item).name in {"acs", "conjecture-solver", "simjecture"} for item in prefix[:2]
        )
        if not module_entry and not console_entry:
            return False
        native = command == "study"
    flag = "--campaign" if native else "--output"
    output_value = None
    for index, item in enumerate(argv):
        if item == flag and index + 1 < len(argv):
            output_value = argv[index + 1]
            break
        if item.startswith(flag + "="):
            output_value = item.split("=", 1)[1]
            break
    if not output_value:
        return False
    try:
        return Path(output_value).expanduser().resolve() == root
    except OSError:
        return False


def collect_session_members(
    targets: Sequence[tuple[int, int]],
    *,
    proc_root: Path = PROC_ROOT,
) -> list[dict[str, Any]]:
    """Return safe session members matching *(session_pid, min_starttime)* pairs."""
    safe_targets = [
        (pid, start)
        for pid, start in targets
        if is_valid_pid(pid)
        and not isinstance(start, bool)
        and isinstance(start, int)
        and start >= 0
        and not is_self_or_own_session(pid)
    ]
    if not safe_targets or not proc_available(proc_root):
        return []
    active_targets: list[tuple[int, int]] = []
    for target_pid, min_start in safe_targets:
        leader = read_process_stat(target_pid, proc_root=proc_root)
        if leader is not None:
            try:
                leader_start = int(leader["starttime"])
            except (TypeError, ValueError):
                continue
            if leader_start != min_start:
                continue
        active_targets.append((target_pid, min_start))
    if not active_targets:
        return []
    members: list[dict[str, Any]] = []
    try:
        entries = list(proc_root.iterdir())
    except OSError:
        return []
    for entry in entries:
        if not entry.name.isdigit():
            continue
        pid = int(entry.name)
        if is_self_or_own_session(pid):
            continue
        current = read_process_stat(pid, proc_root=proc_root)
        if current is None:
            continue
        try:
            current_start = int(current["starttime"])
        except (TypeError, ValueError):
            continue
        for target_pid, min_start in active_targets:
            if current["session"] != target_pid:
                continue
            if pid == target_pid:
                if current_start == min_start:
                    members.append(current)
                    break
            elif current_start >= min_start:
                members.append(current)
                break
    return members
