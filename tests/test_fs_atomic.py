"""Unit tests for Layer-0 ``conjecture_solver.fs_atomic`` and ``research_storage``."""

from __future__ import annotations

import json
import os
import stat
import threading
import time
from pathlib import Path

import pytest

from conjecture_solver import research_service, research_storage
from conjecture_solver.fs_atomic import (
    LockBusyError,
    ReentrantFileLock,
    atomic_write_bytes,
    atomic_write_json,
    atomic_write_text,
    canonical_sha256,
    parse_json_strict,
    read_json_safe,
    sha256_file,
)


def test_reentrant_file_lock_reentrancy_and_depth_zero(tmp_path: Path) -> None:
    lock = ReentrantFileLock(tmp_path / ".state.lock")
    assert lock.depth == 0
    assert lock.owner_tid is None

    with lock:
        assert lock.depth == 1
        assert lock.owner_tid == threading.get_ident()
        with lock:
            assert lock.depth == 2
            with lock(wait_seconds=0.5):
                assert lock.depth == 3
            assert lock.depth == 2
        assert lock.depth == 1

    assert lock.depth == 0
    assert lock.owner_tid is None
    with pytest.raises(RuntimeError):
        lock.release()
    assert lock.depth == 0


def test_reentrant_file_lock_multithreaded_mutual_exclusion(tmp_path: Path) -> None:
    lock = ReentrantFileLock(tmp_path / ".shared.lock", wait_seconds=5.0, poll_interval=0.005)
    active = 0
    max_active = 0
    completed = 0
    errors: list[BaseException] = []
    guard = threading.Lock()

    def worker() -> None:
        nonlocal active, max_active, completed
        try:
            for _ in range(15):
                with lock:
                    with guard:
                        active += 1
                        max_active = max(max_active, active)
                    # Nested reentrant entry inside critical section.
                    with lock:
                        assert lock.depth == 2
                        time.sleep(0.001)
                    with guard:
                        active -= 1
                        completed += 1
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=worker) for _ in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=15.0)
        assert not t.is_alive()

    assert not errors
    assert max_active == 1
    assert completed == 90
    assert lock.depth == 0
    assert lock.owner_tid is None


def test_reentrant_file_lock_busy_timeout_cross_thread_and_cross_instance(tmp_path: Path) -> None:
    lock_path = tmp_path / ".busy.lock"
    lock_a = ReentrantFileLock(lock_path)
    lock_b = ReentrantFileLock(lock_path)
    entered = threading.Event()
    release = threading.Event()

    def hold_in_other_thread() -> None:
        with lock_a:
            entered.set()
            release.wait(timeout=5.0)

    t = threading.Thread(target=hold_in_other_thread)
    t.start()
    try:
        assert entered.wait(timeout=5.0)
        # Same instance from a different thread raises LockBusyError cleanly.
        with pytest.raises(LockBusyError):
            lock_a.acquire(wait_seconds=0.02)
        # Distinct instance on same path also raises LockBusyError via flock.
        with pytest.raises(LockBusyError):
            lock_b.acquire(wait_seconds=0.02)
        assert lock_b.depth == 0
    finally:
        release.set()
        t.join(timeout=5.0)

    # Once released, both instances acquire cleanly.
    with lock_b(wait_seconds=0.5):
        assert lock_b.depth == 1
    assert lock_a.depth == 0
    assert lock_b.depth == 0


def test_atomic_write_bytes_mode_and_orphan_cleanup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    secret = tmp_path / "nested" / "secret.json"
    atomic_write_bytes(secret, b'{"token": "abc"}\n', mode=0o600)
    assert secret.read_bytes() == b'{"token": "abc"}\n'
    if os.name == "posix":
        assert stat.S_IMODE(secret.stat().st_mode) == 0o600

    # Replace failure (target is a directory) must not leak temp files.
    target_dir = tmp_path / "existing_dir"
    target_dir.mkdir()
    with pytest.raises(OSError):
        atomic_write_bytes(target_dir, b"payload")
    assert [p.name for p in tmp_path.iterdir() if ".tmp-" in p.name] == []

    # Forced os.replace error must also clean up the temporary file.
    def fail_replace(_src: Path, _dst: Path) -> None:
        raise OSError("simulated replace failure")

    monkeypatch.setattr(os, "replace", fail_replace)
    with pytest.raises(OSError, match="simulated replace failure"):
        atomic_write_text(tmp_path / "clean.txt", "hello")
    assert [p.name for p in tmp_path.iterdir() if ".tmp-" in p.name] == []


def test_read_json_safe_symlink_fifo_nan_and_max_bytes(tmp_path: Path) -> None:
    good = tmp_path / "good.json"
    atomic_write_json(good, {"b": 2, "a": 1})
    assert read_json_safe(good) == {"a": 1, "b": 2}
    assert read_json_safe(tmp_path / "missing.json", default={"empty": True}) == {"empty": True}

    # Symlink rejection by default, allowed when reject_symlink=False.
    link = tmp_path / "link.json"
    link.symlink_to(good)
    assert read_json_safe(link, default=None, reject_symlink=True) is None
    assert read_json_safe(link, default=None, reject_symlink=False) == {"a": 1, "b": 2}

    # max_bytes enforcement.
    assert read_json_safe(good, default=None, max_bytes=4) is None
    assert read_json_safe(good, default=None, max_bytes=1024) == {"a": 1, "b": 2}

    # NaN / Infinity / overflowing float rejection under strict_finite=True.
    for raw in ('{"x": NaN}', '{"x": Infinity}', '{"x": -Infinity}', '{"x": 1e500}'):
        bad = tmp_path / "nonfinite.json"
        bad.write_text(raw, encoding="utf-8")
        assert read_json_safe(bad, default="FALLBACK", strict_finite=True) == "FALLBACK"
        with pytest.raises(ValueError):
            parse_json_strict(raw)

    # Corrupt UTF-8 and malformed JSON return default safely.
    bad_utf8 = tmp_path / "bad_utf8.json"
    bad_utf8.write_bytes(b"\xff\xfe{}")
    assert read_json_safe(bad_utf8, default="BAD") == "BAD"

    # Non-regular file (FIFO) returns default immediately without blocking.
    if hasattr(os, "mkfifo"):
        fifo = tmp_path / "hang.json"
        os.mkfifo(fifo)
        assert read_json_safe(fifo, default="FIFO") == "FIFO"


def test_hashing_and_research_storage_parity(tmp_path: Path) -> None:
    payload = {"z": 1, "a": [2, 3], "nested": {"k": "v"}}
    p_svc = tmp_path / "svc.json"
    p_new = tmp_path / "new.json"
    research_service.put(p_svc, payload)
    research_storage.put(p_new, payload)

    # Exact byte-for-byte JSON formatting parity (key order, indent=2, trailing newline).
    assert p_new.read_bytes() == p_svc.read_bytes()
    assert json.loads(p_new.read_text(encoding="utf-8")) == payload

    # Exact SHA-256 file & fingerprint parity.
    assert sha256_file(p_new) == research_service.sha(p_svc)
    assert research_storage.sha(p_new) == research_service.sha(p_svc)
    assert canonical_sha256(payload) == research_service.fingerprint(payload)
    assert research_storage.fingerprint(payload) == research_service.fingerprint(payload)

    # Non-finite values rejected by atomic_write_json and research_storage.put.
    with pytest.raises(ValueError):
        research_storage.put(tmp_path / "nan.json", {"x": float("nan")})
    with pytest.raises(ValueError):
        atomic_write_json(tmp_path / "inf.json", {"x": float("inf")})


def test_read_json_safe_passes_o_binary_when_available(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from conjecture_solver import fs_atomic

    sample = tmp_path / "binary_check.json"
    atomic_write_json(sample, {"ok": True})
    seen_flags: list[int] = []
    real_open = os.open
    sentinel_binary = 0x800000

    def tracking_open(path: object, flags: int, *args: object, **kwargs: object) -> int:
        seen_flags.append(flags)
        return real_open(path, flags & ~sentinel_binary, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(fs_atomic.os, "O_BINARY", sentinel_binary, raising=False)
    monkeypatch.setattr(fs_atomic.os, "open", tracking_open)
    assert read_json_safe(sample) == {"ok": True}
    assert seen_flags and (seen_flags[0] & sentinel_binary) == sentinel_binary


@pytest.mark.parametrize("code", [5, 32, 33])
def test_atomic_write_bytes_retries_transient_winerrors_on_win32(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, code: int
) -> None:
    from conjecture_solver import fs_atomic

    target = tmp_path / "receipt.json"
    atomic_write_bytes(target, b'{"v": 1}\n')
    real_replace = os.replace
    attempts: list[int] = []

    def flaky_replace(src: Path, dst: Path) -> None:
        attempts.append(1)
        if len(attempts) == 1:
            err = PermissionError("Transient Windows lock")
            err.winerror = code  # type: ignore[attr-defined]
            raise err
        real_replace(src, dst)

    monkeypatch.setattr(fs_atomic.sys, "platform", "win32")
    monkeypatch.setattr(fs_atomic.os, "replace", flaky_replace)
    monkeypatch.setattr(fs_atomic.time, "sleep", lambda _: None)
    atomic_write_bytes(target, b'{"v": 2}\n')
    assert len(attempts) == 2
    assert target.read_bytes() == b'{"v": 2}\n'
    assert [p.name for p in tmp_path.iterdir() if ".tmp-" in p.name] == []


def test_atomic_write_bytes_bounds_win32_retries_and_cleans_temp(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from conjecture_solver import fs_atomic

    target = tmp_path / "receipt.json"
    atomic_write_bytes(target, b"original")
    err = PermissionError("Persistent Windows sharing error")
    err.winerror = 32  # type: ignore[attr-defined]
    attempts: list[int] = []

    def always_locked(_src: Path, _dst: Path) -> None:
        attempts.append(1)
        raise err

    clock = iter((0.0, 0.0, 5.0))
    monkeypatch.setattr(fs_atomic.sys, "platform", "win32")
    monkeypatch.setattr(fs_atomic.os, "replace", always_locked)
    monkeypatch.setattr(fs_atomic.time, "monotonic", lambda: next(clock))
    monkeypatch.setattr(fs_atomic.time, "sleep", lambda _: None)
    with pytest.raises(PermissionError):
        atomic_write_bytes(target, b"updated")
    assert len(attempts) == 2
    assert target.read_bytes() == b"original"
    assert [p.name for p in tmp_path.iterdir() if ".tmp-" in p.name] == []


def test_reentrant_file_lock_uses_msvcrt_fallback_on_win32(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import errno as _errno
    from types import SimpleNamespace

    from conjecture_solver import fs_atomic

    lock_path = tmp_path / ".win.lock"
    calls: list[tuple[int, int, int, int]] = []
    held_by_other = [True]

    def fake_locking(fd: int, mode: int, nbytes: int) -> None:
        pos = os.lseek(fd, 0, os.SEEK_CUR)
        calls.append((fd, mode, nbytes, pos))
        if mode == 1 and held_by_other[0]:
            raise PermissionError(_errno.EACCES, "locked")

    fake_msvcrt = SimpleNamespace(LK_NBLCK=1, LK_UNLCK=2, locking=fake_locking)
    monkeypatch.setattr(fs_atomic, "_fcntl", None)
    monkeypatch.setattr(fs_atomic, "_msvcrt", fake_msvcrt)
    monkeypatch.setattr(fs_atomic.time, "sleep", lambda _: None)

    lock = ReentrantFileLock(lock_path, wait_seconds=0.0)
    with pytest.raises(LockBusyError):
        lock.acquire()
    assert lock.depth == 0
    assert lock_path.stat().st_size == 1

    held_by_other[0] = False
    calls.clear()
    with lock:
        assert lock.depth == 1
        with lock:
            assert lock.depth == 2
    assert lock.depth == 0
    assert [(m, n, p) for _, m, n, p in calls] == [(1, 1, 0), (2, 1, 0)]
