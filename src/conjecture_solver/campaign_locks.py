"""Advisory interprocess writer lock for campaign mutation boundaries."""

from __future__ import annotations

import os
from contextlib import suppress
from pathlib import Path
from types import ModuleType
from typing import Any

from .campaign_job_models import CAMPAIGN_LOCK_FILE, CampaignLockBusyError

fcntl: ModuleType | None
try:  # pragma: no cover - exercised on POSIX in production/tests
    import fcntl as _fcntl
except ImportError:  # pragma: no cover - retained for importability on Windows
    fcntl = None
else:
    fcntl = _fcntl


class CampaignInterprocessLock:
    """Advisory writer lock scoped to one campaign output directory.

    The lock lives beside the campaign's durable indexes rather than below
    ``jobs/``. Kernel action execution, journal updates, and worker spawn
    handshakes therefore share one writer boundary. Callers hold the context
    for the complete mutation.
    """

    def __init__(self, campaign_root: str | Path) -> None:
        self.root = Path(campaign_root).expanduser().resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.path = self.root / CAMPAIGN_LOCK_FILE
        self._fd: int | None = None

    def acquire(self) -> CampaignInterprocessLock:
        if self._fd is not None:
            return self
        if fcntl is None:
            raise RuntimeError(
                "CampaignInterprocessLock requires a POSIX file-lock backend"
            )
        if self.path.is_symlink():
            raise ValueError("campaign writer lock must not be a symlink")
        fd = os.open(
            self.path,
            os.O_RDWR
            | os.O_CREAT
            | getattr(os, "O_CLOEXEC", 0)
            | getattr(os, "O_NOFOLLOW", 0),
            0o600,
        )
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except (BlockingIOError, OSError) as error:
            with suppress(OSError):
                os.close(fd)
            if isinstance(error, BlockingIOError) or getattr(error, "errno", None) in {
                11,
                13,
            }:
                raise CampaignLockBusyError(
                    f"campaign writer lock is held: {self.path}"
                ) from None
            raise
        self._fd = fd
        return self

    def release(self) -> None:
        fd, self._fd = self._fd, None
        if fd is None:
            return
        try:
            if fcntl is not None:
                with suppress(OSError):
                    fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            with suppress(OSError):
                os.close(fd)

    def __enter__(self) -> CampaignInterprocessLock:
        return self.acquire()

    def __exit__(self, _exc_type: Any, _exc: Any, _tb: Any) -> None:
        self.release()
