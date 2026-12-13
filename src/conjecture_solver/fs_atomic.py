"""Layer-0 atomic filesystem I/O, reentrant file locking, safe JSON reads, and hashing.

Stdlib-only leaf module with cross-platform (POSIX/Windows) typing safety.
"""

from __future__ import annotations

import errno
import hashlib
import json
import math
import os
import stat
import sys
import tempfile
import threading
import time
from collections.abc import Iterator
from contextlib import AbstractContextManager, contextmanager, suppress
from pathlib import Path
from typing import Any

if sys.platform != "win32":
    import fcntl as _fcntl

    _msvcrt: Any = None
else:
    _fcntl = None
    import msvcrt as _msvcrt

_WINDOWS_TRANSIENT_REPLACE_ERRORS = frozenset({5, 32, 33})
_WINDOWS_REPLACE_RETRY_SECONDS = 5.0
_WINDOWS_REPLACE_RETRY_SLEEP = 0.01
_WIN_LOCK_BUSY_ERRNOS = frozenset(
    code
    for code in (
        errno.EACCES,
        errno.EAGAIN,
        getattr(errno, "EDEADLK", None),
        getattr(errno, "EDEADLOCK", None),
    )
    if code is not None
)


class LockBusyError(TimeoutError):
    """Raised when an advisory file lock cannot be acquired within the timeout."""


class ReentrantFileLock:
    """Thread-safe, reentrant, cross-process advisory file lock.

    Combines a per-instance ``threading.RLock`` with POSIX ``fcntl.flock`` (or
    ``msvcrt.locking`` on Windows) and tracks owner thread ID + nesting depth so
    concurrent threads on one lock instance serialize cleanly and nesting depth
    can never go negative.
    """

    def __init__(
        self,
        path: str | Path,
        *,
        wait_seconds: float = 0.0,
        poll_interval: float = 0.01,
    ) -> None:
        self.path = Path(path)
        self._default_wait_seconds = max(0.0, float(wait_seconds))
        self._poll_interval = max(0.001, float(poll_interval))
        self._thread_lock = threading.RLock()
        self._owner_tid: int | None = None
        self._depth: int = 0
        self._fd: int | None = None

    @property
    def depth(self) -> int:
        return self._depth

    @property
    def owner_tid(self) -> int | None:
        return self._owner_tid

    def acquire(self, wait_seconds: float | None = None) -> None:
        """Acquire the lock, waiting up to *wait_seconds* before raising ``LockBusyError``."""
        timeout = (
            self._default_wait_seconds
            if wait_seconds is None
            else max(0.0, float(wait_seconds))
        )
        deadline = time.monotonic() + timeout
        acquired = (
            self._thread_lock.acquire(blocking=False)
            if timeout <= 0.0
            else self._thread_lock.acquire(blocking=True, timeout=timeout)
        )
        if not acquired:
            raise LockBusyError(f"Lock is busy: {self.path}")

        tid = threading.get_ident()
        if self._depth > 0:
            if self._owner_tid != tid:
                self._thread_lock.release()
                raise RuntimeError("ReentrantFileLock internal owner mismatch")
            self._depth += 1
            return

        fd: int | None = None
        try:
            if self.path.is_symlink():
                raise ValueError(f"Lock path must not be a symlink: {self.path}")
            self.path.parent.mkdir(parents=True, exist_ok=True)
            flags = (
                os.O_RDWR
                | os.O_CREAT
                | getattr(os, "O_BINARY", 0)
                | getattr(os, "O_CLOEXEC", 0)
                | getattr(os, "O_NOFOLLOW", 0)
            )
            fd = os.open(self.path, flags, 0o600)
            self._lock_fd(fd, deadline)
            self._fd = fd
            self._owner_tid = tid
            self._depth = 1
        except BaseException:
            if fd is not None:
                with suppress(OSError):
                    os.close(fd)
            self._thread_lock.release()
            raise

    def _lock_fd(self, fd: int, deadline: float) -> None:
        backoff = min(self._poll_interval, 0.005)
        max_backoff = max(self._poll_interval, 0.05)
        if _fcntl is not None:
            while True:
                try:
                    _fcntl.flock(fd, _fcntl.LOCK_EX | _fcntl.LOCK_NB)
                    return
                except BlockingIOError as exc:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0.0:
                        raise LockBusyError(f"Lock is busy: {self.path}") from exc
                    time.sleep(min(backoff, remaining))
                    backoff = min(max_backoff, backoff * 1.5)
        if _msvcrt is not None:
            if os.fstat(fd).st_size == 0:
                with suppress(OSError):
                    os.lseek(fd, 0, os.SEEK_END)
                    os.write(fd, b"0")
            while True:
                try:
                    os.lseek(fd, 0, os.SEEK_SET)
                    _msvcrt.locking(fd, _msvcrt.LK_NBLCK, 1)
                    return
                except OSError as exc:
                    if not (
                        isinstance(exc, (BlockingIOError, PermissionError))
                        or exc.errno in _WIN_LOCK_BUSY_ERRNOS
                        or getattr(exc, "winerror", None) in _WINDOWS_TRANSIENT_REPLACE_ERRORS
                    ):
                        raise
                    remaining = deadline - time.monotonic()
                    if remaining <= 0.0:
                        raise LockBusyError(f"Lock is busy: {self.path}") from exc
                    time.sleep(min(backoff, remaining))
                    backoff = min(max_backoff, backoff * 1.5)

    def release(self) -> None:
        """Release one nesting level; unlock and close the OS descriptor at depth 0."""
        tid = threading.get_ident()
        if self._owner_tid != tid or self._depth <= 0:
            raise RuntimeError(
                "Cannot release a ReentrantFileLock not owned by the current thread"
            )
        self._depth -= 1
        if self._depth == 0:
            fd = self._fd
            self._fd = None
            self._owner_tid = None
            if fd is not None:
                try:
                    if _fcntl is not None:
                        with suppress(OSError):
                            _fcntl.flock(fd, _fcntl.LOCK_UN)
                    elif _msvcrt is not None:
                        with suppress(OSError):
                            os.lseek(fd, 0, os.SEEK_SET)
                            _msvcrt.locking(fd, _msvcrt.LK_UNLCK, 1)
                finally:
                    with suppress(OSError):
                        os.close(fd)
        self._thread_lock.release()

    def __enter__(self) -> ReentrantFileLock:
        self.acquire()
        return self

    def __exit__(self, *_args: object) -> None:
        self.release()

    @contextmanager
    def hold(self, wait_seconds: float | None = None) -> Iterator[ReentrantFileLock]:
        """Context manager acquiring the lock with an explicit wait timeout."""
        self.acquire(wait_seconds=wait_seconds)
        try:
            yield self
        finally:
            self.release()

    def __call__(
        self, *, wait_seconds: float | None = None
    ) -> AbstractContextManager[ReentrantFileLock]:
        return self.hold(wait_seconds=wait_seconds)


def atomic_write_bytes(
    path: Path,
    data: bytes,
    *,
    mode: int | None = None,
    fsync: bool = True,
) -> None:
    """Atomically write *data* to *path* via temp file + optional fchmod/fsync + replace."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{target.name[:64]}.tmp-", dir=target.parent)
    tmp_path = Path(tmp_name)
    fd_owned = True
    try:
        if mode is not None and sys.platform != "win32":
            os.fchmod(fd, mode)
        with os.fdopen(fd, "wb") as stream:
            fd_owned = False
            stream.write(data)
            stream.flush()
            if fsync:
                os.fsync(stream.fileno())
        if sys.platform == "win32":
            deadline = time.monotonic() + _WINDOWS_REPLACE_RETRY_SECONDS
            while True:
                try:
                    os.replace(tmp_path, target)
                    break
                except OSError as exc:
                    if (
                        getattr(exc, "winerror", None) not in _WINDOWS_TRANSIENT_REPLACE_ERRORS
                        or time.monotonic() >= deadline
                    ):
                        raise
                    time.sleep(_WINDOWS_REPLACE_RETRY_SLEEP)
        else:
            os.replace(tmp_path, target)
    finally:
        if fd_owned:
            with suppress(OSError):
                os.close(fd)
        with suppress(OSError):
            tmp_path.unlink()


def atomic_write_text(
    path: Path,
    text: str,
    *,
    mode: int | None = None,
    fsync: bool = True,
    encoding: str = "utf-8",
) -> None:
    """Atomically write UTF-8 (or specified encoding) text to *path*."""
    atomic_write_bytes(path, text.encode(encoding), mode=mode, fsync=fsync)


def atomic_write_json(
    path: Path,
    payload: Any,
    *,
    mode: int | None = None,
    fsync: bool = True,
    allow_nan: bool = False,
    indent: int | None = 2,
    sort_keys: bool = True,
) -> None:
    """Atomically serialize *payload* as JSON with trailing newline to *path*."""
    encoded = json.dumps(payload, indent=indent, sort_keys=sort_keys, allow_nan=allow_nan) + "\n"
    atomic_write_text(path, encoded, mode=mode, fsync=fsync, encoding="utf-8")


def parse_json_strict(text: str) -> Any:
    """Parse JSON while rejecting NaN, Infinity, -Infinity, and overflowing floats."""

    def _reject_constant(value: str) -> Any:
        raise ValueError(f"Non-finite JSON constant: {value}")

    def _finite_float(value: str) -> float:
        number = float(value)
        if not math.isfinite(number):
            raise ValueError(f"Non-finite JSON float: {value}")
        return number

    return json.loads(text, parse_constant=_reject_constant, parse_float=_finite_float)


def read_json_safe(
    path: Path,
    *,
    default: Any = None,
    max_bytes: int | None = None,
    reject_symlink: bool = True,
    strict_finite: bool = False,
) -> Any:
    """Read UTF-8 JSON safely, returning *default* on missing, unsafe, or invalid files."""
    if max_bytes is not None and (
        isinstance(max_bytes, bool) or not isinstance(max_bytes, int) or max_bytes < 0
    ):
        raise ValueError("max_bytes must be a non-negative integer")
    target = Path(path)
    try:
        if reject_symlink and target.is_symlink():
            return default
        flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NONBLOCK", 0)
        if reject_symlink:
            flags |= getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(target, flags)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode):
                return default
            if max_bytes is not None and info.st_size > max_bytes:
                return default
            with os.fdopen(fd, "rb") as stream:
                fd = -1
                raw = stream.read(max_bytes + 1) if max_bytes is not None else stream.read()
        finally:
            if fd >= 0:
                with suppress(OSError):
                    os.close(fd)
        if max_bytes is not None and len(raw) > max_bytes:
            return default
        text = raw.decode("utf-8")
        return parse_json_strict(text) if strict_finite else json.loads(text)
    except (OSError, UnicodeError, ValueError):
        return default


def sha256_file(path: Path) -> str:
    """Compute the lowercase hex SHA-256 digest of a file."""
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def canonical_sha256(payload: Any) -> str:
    """Compute the lowercase hex SHA-256 digest of sorted-key finite JSON."""
    encoded = json.dumps(payload, sort_keys=True, allow_nan=False).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()
