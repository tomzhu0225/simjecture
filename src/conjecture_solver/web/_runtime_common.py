"""Shared process lifecycle and safe JSON helpers for ``conjecture_solver.web``."""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import threading
from collections.abc import Callable, Mapping, Sequence
from contextlib import suppress
from pathlib import Path
from typing import Any

from ..fs_atomic import read_json_safe
from ..process_identity import (
    ProcessIdentity,
    is_self_or_own_session,
    process_identity_matches,
    read_process_identity,
)
from ..research_storage import put


def is_process_alive(record: Mapping[str, Any] | None) -> bool:
    """Return True iff *record* validates to a live, matching process identity."""
    if not record:
        return False
    try:
        return process_identity_matches(ProcessIdentity.model_validate(record))
    except ValueError:
        return False


def safe_read_json(
    path: str | Path,
    default: Any = None,
    *,
    max_bytes: int | None = None,
    reject_symlink: bool = True,
    strict_finite: bool = False,
) -> Any:
    """Read UTF-8 JSON safely for web state files, defaulting to ``{}`` when *default* is None."""
    fallback = {} if default is None else default
    return read_json_safe(
        Path(path),
        default=fallback,
        max_bytes=max_bytes,
        reject_symlink=reject_symlink,
        strict_finite=strict_finite,
    )


def _send_process_group_signal(pid: int, sig: signal.Signals) -> None:
    if is_self_or_own_session(pid):
        return
    if sys.platform == "win32":
        with suppress(ProcessLookupError, PermissionError, OSError):
            os.kill(pid, sig)
        return
    with suppress(ProcessLookupError, PermissionError, OSError):
        if pid != os.getpgrp():
            os.killpg(pid, sig)


def kill_process_group(
    child: subprocess.Popen[Any],
    *,
    wait_timeout: float | None = None,
) -> int | None:
    """Unconditionally SIGKILL *child*'s process group (reaping grandchildren) and wait."""
    if sys.platform == "win32":
        with suppress(ProcessLookupError, PermissionError, OSError):
            if child.poll() is None:
                child.kill()
    else:
        _send_process_group_signal(child.pid, signal.SIGKILL)
    with suppress(subprocess.TimeoutExpired, OSError):
        child.wait(timeout=wait_timeout)
    return child.returncode


def terminate_process_group(
    child: subprocess.Popen[Any],
    *,
    timeout: float = 3.0,
) -> int | None:
    """Stop *child* gracefully and always SIGKILL its process group to reap grandchildren.

    Unconditionally signals the child's process group even when ``child.poll()``
    is already non-None so surviving grandchildren holding stdout/stderr pipes
    cannot hang ``ConsoleLog.join()`` (P0-30).
    """
    grace = max(0.0, float(timeout))
    if child.poll() is None:
        if sys.platform == "win32":
            with suppress(ProcessLookupError, PermissionError, OSError):
                child.terminate()
        else:
            _send_process_group_signal(child.pid, signal.SIGTERM)
        with suppress(subprocess.TimeoutExpired):
            child.wait(timeout=grace)
    return kill_process_group(child)


def spawn_detached_controller(
    command: Sequence[str],
    *,
    cwd: str | Path,
    log_path: str | Path,
    run_directory: str | Path | None = None,
    process_record_path: str | Path | None = None,
    extra_env: Mapping[str, str] | None = None,
    popen: Any = subprocess.Popen,
    on_spawn: Callable[[subprocess.Popen[Any]], None] | None = None,
) -> ProcessIdentity | None:
    """Spawn a detached session controller, record its identity, and reap asynchronously."""
    env = os.environ.copy()
    env["PYTHONPATH"] = str(Path(__file__).resolve().parents[2])
    env["PATH"] = str(Path(sys.executable).parent) + os.pathsep + env.get("PATH", "")
    if extra_env:
        env.update(extra_env)

    log_target = Path(log_path)
    log_target.parent.mkdir(parents=True, exist_ok=True)
    with log_target.open("ab") as log_stream:
        process: subprocess.Popen[Any] = popen(
            list(command),
            env=env,
            cwd=cwd,
            stdout=log_stream,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            start_new_session=True,
        )
    if on_spawn is not None:
        on_spawn(process)
    identity = read_process_identity(
        process.pid,
        command,
        run_directory=run_directory if run_directory is not None else cwd,
    )
    if identity is not None and process_record_path is not None:
        put(process_record_path, identity.model_dump(mode="json"))
    threading.Thread(target=process.wait, daemon=True).start()
    return identity
