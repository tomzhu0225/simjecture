"""Exclusive per-run directory locking and secure operator_input path helpers."""

from __future__ import annotations

import fcntl
import json
import os
from contextlib import suppress
from pathlib import Path
from typing import Any

OPERATOR_INPUT_DIR = "operator_input"
RUN_LOCK_NAME = "runner.lock"


class RunAlreadyActiveError(RuntimeError):
    """A runner already owns the output-directory lock."""


def _secure_operator_directory(root: Path, *, create: bool) -> Path:
    if not root.is_dir():
        raise FileNotFoundError(f"run directory does not exist: {root}")
    operator = root / OPERATOR_INPUT_DIR
    if operator.is_symlink():
        raise ValueError("operator_input must not be a symlink")
    if not operator.exists():
        if not create:
            raise FileNotFoundError(operator)
        operator.mkdir(mode=0o700)
    if not operator.is_dir() or operator.resolve() != operator:
        raise ValueError("operator_input must be a contained regular directory")
    return operator


def _load_secure_json(path: Path, *, root: Path) -> dict[str, Any] | None:
    if not path.exists() or path.is_symlink():
        return None
    try:
        resolved = path.resolve(strict=True)
        if not resolved.is_relative_to(root) or not resolved.is_file():
            return None
        payload = json.loads(resolved.read_text())
    except (OSError, json.JSONDecodeError, UnicodeDecodeError):
        return None
    return payload if isinstance(payload, dict) else None


class MVPOutputLock:
    """Non-blocking exclusive ownership of one durable run directory."""

    def __init__(self, run_directory: str | Path) -> None:
        self.root = Path(run_directory).expanduser().resolve()
        self._fd: int | None = None

    def __enter__(self) -> MVPOutputLock:
        self.root.mkdir(parents=True, exist_ok=True)
        operator = _secure_operator_directory(self.root, create=True)
        path = operator / RUN_LOCK_NAME
        flags = os.O_RDWR | os.O_CREAT | os.O_CLOEXEC
        if hasattr(os, "O_NOFOLLOW"):
            flags |= os.O_NOFOLLOW
        try:
            fd = os.open(path, flags, 0o600)
        except OSError as error:
            raise RunAlreadyActiveError(
                f"cannot safely open the run lock: {path}: {error}"
            ) from error
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            os.close(fd)
            raise RunAlreadyActiveError(
                f"another runner owns the output directory: {self.root}"
            ) from error
        self._fd = fd
        os.ftruncate(fd, 0)
        os.write(fd, f"pid={os.getpid()}\n".encode())
        os.fsync(fd)
        return self

    def __exit__(self, *_args: object) -> None:
        if self._fd is None:
            return
        with suppress(OSError):
            fcntl.flock(self._fd, fcntl.LOCK_UN)
        with suppress(OSError):
            os.close(self._fd)
        self._fd = None


def output_lock_is_held(run_directory: str | Path) -> bool:
    """Return true when another process owns the durable runner lock."""

    root = Path(run_directory).expanduser().resolve()
    try:
        operator = _secure_operator_directory(root, create=False)
    except FileNotFoundError:
        return False
    except ValueError:
        return True
    path = operator / RUN_LOCK_NAME
    if path.is_symlink():
        return True
    if not path.exists():
        return False
    flags = os.O_RDWR | os.O_CLOEXEC
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    try:
        fd = os.open(path, flags)
    except OSError:
        return True
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        fcntl.flock(fd, fcntl.LOCK_UN)
        return False
    finally:
        os.close(fd)
