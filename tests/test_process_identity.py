"""Unit tests for Layer-0 ``process_identity`` and ``web._runtime_common``."""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest
from pydantic import ValidationError

from conjecture_solver.process_identity import (
    ProcessIdentity,
    _argv_targets_run,
    _signal_verified,
    collect_session_members,
    is_self_or_own_session,
    is_valid_pid,
    process_identity_matches,
    read_process_identity,
    read_process_stat,
    request_graceful_cancel,
)
from conjecture_solver.web._runtime_common import (
    is_process_alive,
    safe_read_json,
    terminate_process_group,
)


@pytest.mark.parametrize("bad_pid", [0, -1, -999, True, False, "123", 1.5, None])
def test_pid_validation_rejects_non_positive_and_bool(bad_pid: object) -> None:
    assert is_valid_pid(bad_pid) is False
    assert is_self_or_own_session(bad_pid) is True
    assert read_process_identity(bad_pid) is None  # type: ignore[arg-type]
    assert read_process_stat(bad_pid) is None


@pytest.mark.parametrize("bad_pid", [0, -1, True, False])
def test_process_identity_model_rejects_bool_and_non_positive_pid(bad_pid: object) -> None:
    with pytest.raises(ValidationError):
        ProcessIdentity(
            pid=bad_pid,  # type: ignore[arg-type]
            starttime="100",
            argv=("python",),
            launched_at="2026-01-01T00:00:00+00:00",
        )
    with pytest.raises(ValidationError):
        ProcessIdentity.model_validate(
            {
                "pid": bad_pid,
                "starttime": "100",
                "argv": ["python"],
                "launched_at": "2026-01-01T00:00:00+00:00",
            }
        )


def test_self_pid_and_session_protection_never_signals_self(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    self_pid = os.getpid()
    assert is_valid_pid(self_pid) is True
    assert is_self_or_own_session(self_pid) is True

    if hasattr(os, "getsid"):
        assert is_self_or_own_session(os.getsid(0)) is True

    ident = read_process_identity(self_pid)
    assert ident is not None
    assert ident.pid == self_pid
    assert process_identity_matches(ident) is True

    kill_calls: list[tuple[int, int]] = []
    monkeypatch.setattr(os, "kill", lambda p, s: kill_calls.append((p, int(s))))
    if hasattr(os, "killpg"):
        monkeypatch.setattr(os, "killpg", lambda g, s: kill_calls.append((g, int(s))))

    assert _signal_verified(ident, signal.SIGTERM) is False
    outcome = request_graceful_cancel(
        ident, wait_interrupt_seconds=0.05, wait_terminate_seconds=0.05
    )
    assert "Refusing" in outcome
    assert kill_calls == []


def test_proc_missing_guard_and_collect_session_members_excludes_self(tmp_path: Path) -> None:
    missing_proc = tmp_path / "no_proc"
    assert read_process_identity(os.getpid(), proc_root=missing_proc) is None
    assert read_process_stat(os.getpid(), proc_root=missing_proc) is None
    assert collect_session_members([(os.getpid(), 0)], proc_root=missing_proc) == []

    # Self PID, own session leader, bool, and non-positive targets are all filtered out.
    targets: list[tuple[int, int]] = [(os.getpid(), 0), (0, 0), (-5, 0), (True, 0)]
    if hasattr(os, "getsid"):
        targets.append((os.getsid(0), 0))
    assert collect_session_members(targets) == []


def test_read_and_match_live_child_and_forged_identity(tmp_path: Path) -> None:
    cmd = (sys.executable, "-c", "import time; time.sleep(30)")
    proc = subprocess.Popen(list(cmd), start_new_session=True)
    try:
        ident = read_process_identity(proc.pid, cmd, run_directory=tmp_path)
        assert ident is not None
        assert ident.pid == proc.pid
        assert ident.run_directory == str(tmp_path.resolve())
        assert process_identity_matches(ident) is True
        assert is_process_alive(ident.model_dump(mode="json")) is True

        forged_start = ident.model_copy(update={"starttime": "999999999"})
        assert process_identity_matches(forged_start) is False
        assert is_process_alive(forged_start.model_dump(mode="json")) is False

        forged_argv = ident.model_copy(update={"argv": ("unrelated",)})
        assert process_identity_matches(forged_argv) is False

        outcome = request_graceful_cancel(
            ident, wait_interrupt_seconds=2.0, wait_terminate_seconds=1.0
        )
        assert outcome in {"interrupted", "terminated"}
        proc.wait(timeout=3.0)
        assert process_identity_matches(ident) is False
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=3.0)


def test_argv_targets_run_and_web_runtime_common_grandchild_reap(tmp_path: Path) -> None:
    run_dir = tmp_path / "study_a"
    run_dir.mkdir()
    argv = (sys.executable, "-m", "conjecture_solver.study", "--campaign", str(run_dir))
    assert _argv_targets_run(argv, run_dir.resolve()) is True
    assert _argv_targets_run(argv, tmp_path.resolve()) is False

    assert safe_read_json(tmp_path / "absent.json") == {}
    assert safe_read_json(tmp_path / "absent.json", {"items": []}) == {"items": []}

    # P0-30 regression: child spawns a long-lived grandchild inheriting stdout then exits.
    # terminate_process_group must unconditionally SIGKILL the process group so stdout closes.
    script = (
        "import subprocess, sys; "
        "subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)']); "
        "print('leader_done', flush=True)"
    )
    child = subprocess.Popen(
        [sys.executable, "-c", script],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        start_new_session=True,
    )
    assert child.stdout is not None
    child.wait(timeout=5.0)
    assert child.poll() == 0

    t0 = time.monotonic()
    rc = terminate_process_group(child, timeout=1.0)
    assert rc == 0
    # Reading to EOF must complete immediately once the grandchild is reaped.
    output = child.stdout.read()
    assert b"leader_done" in output
    assert time.monotonic() - t0 < 5.0
