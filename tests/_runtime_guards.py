"""Shared clean-runner guard helpers for pytest suites."""

from __future__ import annotations

import os
import tempfile
from functools import cache
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

import httpx
import pytest

from conjecture_solver.execution import probe_execution_backend


@cache
def has_bubblewrap() -> bool:
    """Return True only when bubblewrap can create isolated namespaces."""
    return bool(probe_execution_backend("bubblewrap")["available"])


@cache
def has_proot() -> bool:
    """Return True only when proot-cooperative passes its real preflight probe."""
    return bool(probe_execution_backend("proot-cooperative")["available"])


@cache
def has_process_cooperative() -> bool:
    """Return True only when process-cooperative passes its real preflight probe."""
    return bool(probe_execution_backend("process-cooperative")["available"])


def require_chromium_executable(playwright: Any) -> None:
    """Skip cleanly when Playwright's Chromium (or headless-shell) binary is not installed."""
    executable = Path(playwright.chromium.executable_path)
    if executable.is_file():
        return
    if len(executable.parents) >= 3:
        rev_dir = executable.parents[1]
        cache_root = executable.parents[2]
        if rev_dir.name.startswith("chromium-"):
            rev = rev_dir.name.removeprefix("chromium-")
            shell_dir = cache_root / f"chromium_headless_shell-{rev}"
            if shell_dir.is_dir():
                for candidate in shell_dir.rglob("*headless*shell*"):
                    if candidate.is_file() and os.access(candidate, os.X_OK):
                        return
    pytest.skip("Chromium browser binary is not installed")


def local_httpx_client(base_url: str, *, timeout: float = 30.0) -> httpx.Client:
    """Build a loopback httpx client isolated from proxy environment variables."""
    return httpx.Client(base_url=base_url, trust_env=False, timeout=timeout)


def atomic_write_text(path: Path, text: str) -> None:
    """Atomically write UTF-8 text via a same-directory temporary file and os.replace."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=path.parent,
            prefix=f".{path.name}.",
            delete=False,
        ) as handle:
            tmp_path = Path(handle.name)
            handle.write(text)
            handle.flush()
        os.replace(tmp_path, path)
    except BaseException:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)
        raise


def short_unix_socket_dir() -> TemporaryDirectory[str]:
    """Create a short temporary directory avoiding the 108-byte AF_UNIX path limit."""
    base = "/tmp" if Path("/tmp").is_dir() else None
    return TemporaryDirectory(prefix="sj-", dir=base)
