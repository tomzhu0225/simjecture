"""Layer-0 path normalization, containment, symlink, and identifier checks.

Stdlib-only leaf module shared across workspace, sandbox, monitor, writing, and
storage boundaries. All helpers raise ``ValueError`` for unsafe paths and
preserve ``FileNotFoundError`` for missing regular-file targets.
"""

from __future__ import annotations

import os
import re
import stat
from pathlib import Path, PureWindowsPath

DEFAULT_IDENTIFIER_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$"
_WINDOWS_RESERVED_DEVICE_NAMES = frozenset(
    {
        "con",
        "prn",
        "aux",
        "nul",
        *(f"com{i}" for i in range(1, 10)),
        *(f"lpt{i}" for i in range(1, 10)),
    }
)


def normalize_relative_path(
    raw: str | Path,
    *,
    allow_hidden: bool = True,
    allow_root: bool = False,
) -> Path:
    """Validate and normalize a relative path without touching the filesystem.

    Rejects NUL bytes, empty paths, absolute paths, parent traversal (``..``),
    backslashes, drive/ADS colons, Windows reserved DOS device names, trailing
    dots/spaces in path segments, and Windows drive/UNC prefixes. Repeated
    leading ``./`` prefixes are stripped using
    ``while s.startswith("./"): s = s[2:]`` (never ``lstrip``).
    """
    if not isinstance(raw, (str, Path)):
        raise ValueError("Path must be a string or Path")
    text = raw.as_posix() if isinstance(raw, Path) else raw
    if not text:
        raise ValueError("Path must not be empty")
    if "\x00" in text:
        raise ValueError("Path must not contain NUL bytes")
    if "\\" in text:
        raise ValueError(f"Path must not contain backslashes: {raw!r}")
    if ":" in text:
        raise ValueError(f"Path must not contain drive or ADS colons: {raw!r}")
    if text.startswith("/") or bool(PureWindowsPath(text).drive):
        raise ValueError(f"Path must be relative without a drive prefix: {raw!r}")

    cleaned = text
    stripped_dot_slash = False
    while cleaned.startswith("./"):
        cleaned = cleaned[2:]
        stripped_dot_slash = True

    if cleaned == "":
        if stripped_dot_slash and allow_root:
            return Path(".")
        raise ValueError("Path must not refer to the root directory")

    candidate = Path(cleaned)
    if candidate.is_absolute():
        raise ValueError(f"Path must be relative: {raw!r}")
    parts = candidate.parts
    if not parts:
        if allow_root:
            return Path(".")
        raise ValueError("Path must not refer to the root directory")
    if any(part == ".." for part in parts):
        raise ValueError(f"Path must not contain parent traversal ('..'): {raw!r}")
    for part in parts:
        if part.endswith((".", " ")):
            raise ValueError(f"Path segment must not end with a dot or space: {raw!r}")
        device_stem = part.split(".", 1)[0].rstrip(" ").lower()
        if device_stem in _WINDOWS_RESERVED_DEVICE_NAMES:
            raise ValueError(f"Path segment uses a reserved Windows device name: {raw!r}")
    if not allow_hidden and any(part.startswith(".") for part in parts):
        raise ValueError(f"Hidden path components are not allowed: {raw!r}")
    return Path(*parts)


def assert_no_symlink_ancestors(
    root: Path,
    rel: Path,
    *,
    check_root: bool = True,
) -> None:
    """Walk every prefix from *root* through *rel* checking ``is_symlink()`` before resolve."""
    root_path = Path(root)
    rel_path = Path(rel)
    if rel_path.is_absolute() or ".." in rel_path.parts:
        raise ValueError(f"Relative path required for symlink check: {rel!r}")
    current = root_path
    try:
        if check_root and current.is_symlink():
            raise ValueError(f"Containment root must not be a symlink: {current}")
        for part in rel_path.parts:
            if part in ("", "."):
                continue
            current = current / part
            if current.is_symlink():
                raise ValueError(f"Symbolic link component is not allowed: {current}")
    except OSError as exc:
        raise ValueError(f"Unable to inspect path component {current}: {exc}") from exc


def resolve_contained_path(
    root: Path,
    relative: str | Path,
    *,
    allow_root: bool = False,
    allow_hidden: bool = True,
    allow_symlinks: bool = False,
) -> Path:
    """Normalize and resolve *relative* under *root*, enforcing containment."""
    rel = normalize_relative_path(relative, allow_hidden=allow_hidden, allow_root=allow_root)
    root_path = Path(root)
    if not allow_symlinks:
        assert_no_symlink_ancestors(root_path, rel, check_root=True)
    try:
        resolved_root = root_path.resolve()
        candidate = resolved_root if rel == Path(".") else (root_path / rel)
        resolved = candidate.resolve()
    except (OSError, RuntimeError) as exc:
        raise ValueError(f"Unable to resolve contained path {relative!r}: {exc}") from exc
    if not resolved.is_relative_to(resolved_root):
        raise ValueError(f"Path escapes containment root: {relative!r}")
    if not allow_root and resolved == resolved_root:
        raise ValueError(f"Path must not resolve to containment root: {relative!r}")
    return resolved


def resolve_contained_file(
    root: Path,
    relative: str | Path,
    *,
    max_bytes: int | None = None,
    regular_only: bool = True,
    allow_hidden: bool = True,
) -> Path:
    """Resolve a contained regular file via ``os.lstat`` (rejects symlinks and FIFOs)."""
    if max_bytes is not None and (
        isinstance(max_bytes, bool) or not isinstance(max_bytes, int) or max_bytes < 0
    ):
        raise ValueError("max_bytes must be a non-negative integer")
    resolved = resolve_contained_path(
        root,
        relative,
        allow_root=False,
        allow_hidden=allow_hidden,
        allow_symlinks=False,
    )
    try:
        info = os.lstat(resolved)
    except FileNotFoundError:
        raise
    except OSError as exc:
        raise ValueError(f"Unable to stat contained file {relative!r}: {exc}") from exc
    if stat.S_ISLNK(info.st_mode):
        raise ValueError(f"Symbolic link files are not allowed: {relative!r}")
    if regular_only and not stat.S_ISREG(info.st_mode):
        raise ValueError(f"Path must be a regular file: {relative!r}")
    if max_bytes is not None and info.st_size > max_bytes:
        raise ValueError(
            f"File exceeds maximum size of {max_bytes} bytes: {relative!r} ({info.st_size} bytes)"
        )
    return resolved


def validate_identifier(
    value: object,
    *,
    pattern: str = DEFAULT_IDENTIFIER_PATTERN,
    label: str = "identifier",
) -> str:
    """Validate a safe path-segment identifier (rejects non-str, NUL, dots, slashes)."""
    if not isinstance(value, str):
        raise ValueError(f"{label} must be a string")
    if (
        not value
        or "\x00" in value
        or "/" in value
        or "\\" in value
        or "\n" in value
        or "\r" in value
        or value in {".", ".."}
    ):
        raise ValueError(f"Invalid {label}: {value!r}")
    if re.fullmatch(pattern, value) is None:
        raise ValueError(f"Invalid {label}: {value!r}")
    return value
