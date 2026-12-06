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
