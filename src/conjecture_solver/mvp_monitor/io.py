"""Containment-safe read-only I/O and filesystem scanning for ``mvp_monitor``."""

from __future__ import annotations

import math
import os
import stat
from contextlib import suppress
from datetime import UTC, datetime
from pathlib import Path, PurePath
from typing import Any

from ..fs_atomic import parse_json_strict, read_json_safe
from ..path_safety import resolve_contained_file, resolve_contained_path
from .models import ContainedArtifact, TranscriptCursor


def _resolve_regular_file(path: Path, *, root: Path | None = None) -> Path | None:
    target = Path(path)
    if root is not None:
        base = Path(root)
        if target.is_absolute():
            rel: Path | None = None
            for candidate_root in (base, base.resolve()):
                try:
                    rel = target.relative_to(candidate_root)
                    break
                except ValueError:
                    continue
            if rel is None:
                return None
        else:
            rel = target
        try:
            return resolve_contained_file(base, rel)
        except (FileNotFoundError, ValueError, OSError):
            return None
    try:
        if target.is_symlink():
            return None
        info = os.lstat(target)
        if not stat.S_ISREG(info.st_mode):
            return None
    except OSError:
        return None
    return target


def read_new_transcript_records(
    path: Path,
    cursor: TranscriptCursor,
    *,
    root: Path | None = None,
) -> tuple[list[dict[str, Any]], TranscriptCursor, tuple[str, ...]]:
    """Read newly completed JSONL records without consuming a partial last line."""

    target = _resolve_regular_file(path, root=root)
    if target is None:
        return [], TranscriptCursor(), ()
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(target, flags)
    except OSError:
        return [], TranscriptCursor(), ()
    try:
        file_stat = os.fstat(fd)
        if not stat.S_ISREG(file_stat.st_mode):
            return [], TranscriptCursor(), ()
        inode = getattr(file_stat, "st_ino", None)
        reset = False
        if cursor.inode is not None and inode != cursor.inode:
            reset = True
        if file_stat.st_size < cursor.offset:
            reset = True
        start = 0 if reset else cursor.offset
        with os.fdopen(fd, "rb") as stream:
            fd = -1
            stream.seek(start)
            chunk = stream.read()
    except OSError:
        return [], TranscriptCursor(), ()
    finally:
        if fd >= 0:
            with suppress(OSError):
                os.close(fd)
    newline_at = chunk.rfind(b"\n")
    if newline_at < 0:
        return (
            [],
            TranscriptCursor(
                inode=inode,
                offset=start,
                size=file_stat.st_size,
                mtime_ns=file_stat.st_mtime_ns,
            ),
            (),
        )
    complete = chunk[: newline_at + 1]
    records: list[dict[str, Any]] = []
    warnings: list[str] = []
    for raw_line in complete.split(b"\n"):
        if not raw_line.strip():
            continue
        try:
            payload = parse_json_strict(raw_line.decode("utf-8"))
        except (ValueError, UnicodeDecodeError) as error:
            warnings.append(f"skipped malformed transcript line: {error}")
            continue
        if isinstance(payload, dict):
            records.append(payload)
        else:
            warnings.append("skipped non-object transcript line")
    return (
        records,
        TranscriptCursor(
            inode=inode,
            offset=start + len(complete),
            size=file_stat.st_size,
            mtime_ns=file_stat.st_mtime_ns,
        ),
        tuple(warnings),
    )


def load_json_object(path: Path, *, root: Path | None = None) -> dict[str, Any] | None:
    target = _resolve_regular_file(path, root=root)
    if target is None:
        return None
    payload = read_json_safe(target, default=None, reject_symlink=True, strict_finite=True)
    return payload if isinstance(payload, dict) else None


def directory_bytes(root: Path) -> int:
    if not root.is_dir():
        return 0
    resolved = root.resolve()
    total = 0
    stack: list[Path] = [resolved]
    while stack:
        current = stack.pop()
        try:
            with os.scandir(current) as entries:
                for entry in entries:
                    try:
                        if entry.is_symlink():
                            continue
                        if entry.is_dir(follow_symlinks=False):
                            stack.append(Path(entry.path))
                        elif entry.is_file(follow_symlinks=False):
                            total += entry.stat(follow_symlinks=False).st_size
                    except OSError:
                        continue
        except OSError:
            continue
    return total


def contained_path(root: Path, relative: str | PurePath) -> Path | None:
    if isinstance(relative, PurePath):
        if relative.is_absolute():
            return None
        raw = relative.as_posix()
    elif isinstance(relative, str):
        raw = relative
    else:
        return None
    if "\x00" in raw or Path(raw).is_absolute():
        return None
    try:
        return resolve_contained_path(root, raw, allow_root=False, allow_symlinks=False)
    except (OSError, ValueError):
        return None


def list_contained_artifacts(
    run_directory: Path,
    *,
    max_entries: int = 200,
) -> tuple[ContainedArtifact, ...]:
    if max_entries <= 0:
        return ()
    root = Path(run_directory).resolve()
    if not root.is_dir():
        return ()
    entries: list[ContainedArtifact] = []
    stack: list[Path] = [root]
    while stack:
        current = stack.pop()
        subdirs: list[tuple[str, Path]] = []
        files: list[tuple[str, str, int, Path]] = []
        try:
            with os.scandir(current) as it:
                for entry in it:
                    try:
                        if entry.is_symlink():
                            files.append((entry.name, "symlink", 0, Path(entry.path)))
                        elif entry.is_dir(follow_symlinks=False):
                            subdirs.append((entry.name, Path(entry.path)))
                        elif entry.is_file(follow_symlinks=False):
                            try:
                                size = entry.stat(follow_symlinks=False).st_size
                            except OSError:
                                size = 0
                            files.append((entry.name, "file", size, Path(entry.path)))
                    except OSError:
                        continue
        except OSError:
            continue
        files.sort(key=lambda item: item[0])
        for _name, kind, size, path in files:
            relative = path.relative_to(root).as_posix()
            entries.append(ContainedArtifact(relative_path=relative, bytes=size, kind=kind))
            if len(entries) >= max_entries:
                return tuple(entries)
        subdirs.sort(key=lambda item: item[0], reverse=True)
        for _name, subdir in subdirs:
            stack.append(subdir)
    return tuple(entries)


def _latest_mtime(run_directory: Path) -> datetime | None:
    newest: int | None = None
    for name in ("mvp_report.json", "transcript.jsonl", "mvp_manifest.json"):
        path = run_directory / name
        if not path.exists():
            continue
        try:
            stamp = path.stat().st_mtime_ns
        except OSError:
            continue
        newest = stamp if newest is None else max(newest, stamp)
    if newest is None:
        return None
    return datetime.fromtimestamp(newest / 1_000_000_000, UTC)


def _existing_path(path: Path) -> str | None:
    return str(path) if path.exists() else None


def _as_int(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return None
    return int(value)


def _as_float(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return None
    return float(value)


def _parse_datetime(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=UTC)
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)
