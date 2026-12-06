"""Layer-0 storage primitives for research receipts and content digests.

Provides ``sha``, ``fingerprint``, and ``put`` backed by ``fs_atomic`` with
exact byte-for-byte JSON formatting and SHA-256 hash semantics matching
``research_service.py`` (``indent=2``, insertion key order, trailing newline,
``allow_nan=False``, and ``fsync=True``).
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

from .fs_atomic import (
    atomic_write_json,
    canonical_sha256,
    read_json_safe,
    sha256_file,
)


def sha(path: str | Path) -> str:
    """Return the lowercase hex SHA-256 digest of the file at *path*."""
    return sha256_file(Path(path))


def fingerprint(value: Any) -> str:
    """Return the SHA-256 hex digest of sorted-key finite JSON for *value*."""
    return canonical_sha256(value)


def put(path: str | Path, value: Any) -> None:
    """Atomically write *value* as pretty-printed finite JSON with trailing newline."""
    atomic_write_json(
        Path(path),
        value,
        fsync=True,
        allow_nan=False,
        indent=2,
        sort_keys=False,
    )


def dispatch_put(path: str | Path, value: Any) -> None:
    """Write JSON while honoring monkeypatches installed on ``research_service.put``."""
    service_mod = sys.modules.get("conjecture_solver.research_service")
    override = getattr(service_mod, "put", None) if service_mod is not None else None
    if callable(override) and override is not put:
        override(path, value)
        return
    put(path, value)


def read_json(
    path: str | Path,
    *,
    default: Any = None,
    max_bytes: int | None = None,
    reject_symlink: bool = True,
    strict_finite: bool = False,
) -> Any:
    """Read UTF-8 JSON safely, returning *default* for missing or invalid files."""
    return read_json_safe(
        Path(path),
        default=default,
        max_bytes=max_bytes,
        reject_symlink=reject_symlink,
        strict_finite=strict_finite,
    )
