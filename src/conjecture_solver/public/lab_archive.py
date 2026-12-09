"""Archive unpacking, output collection, and console capture for hosted lab jobs."""

from __future__ import annotations

import fnmatch
import io
import os
import stat
import zipfile
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path
from typing import Any

MAX_FRAME = 256 * 1024**2
MAX_FILES = 50000
MAX_BYTES = 512 * 1024**2
MAX_FILE_BYTES = 128 * 1024**2
UNPACK_CHUNK_BYTES = 64 * 1024


def safe_name(name: Any) -> Path:
    if not isinstance(name, str):
        raise ValueError("Use a filename string")
    p = Path(name)
    if (
        not p.parts
        or p.is_absolute()
        or ".." in p.parts
        or "\x00" in name
        or len(name) > 512
        or any(part.startswith(".executor-") for part in p.parts)
    ):
        raise ValueError("Files must remain in the experiment workspace")
    return p


def unpack_archive(
    data: bytes,
    directory: Path,
    uid: int,
    *,
    max_file_bytes: int = MAX_FILE_BYTES,
    max_bytes: int = MAX_BYTES,
    max_files: int = MAX_FILES,
    chown: Callable[..., Any] = os.chown,
) -> None:
    total = 0
    created_files: list[Path] = []
    try:
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as archive:
                if len(archive.infolist()) > max_files:
                    raise ValueError("Too many input files")
                for entry in archive.infolist():
                    name = safe_name(entry.filename)
                    mode = entry.external_attr >> 16
                    if (
                        entry.is_dir()
                        or stat.S_ISLNK(mode)
                        or (stat.S_IFMT(mode) not in (0, stat.S_IFREG))
                    ):
                        raise ValueError("Only regular input files are allowed")
                    if entry.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
                        raise ValueError("Only stored or deflated input files are allowed")
                    if entry.file_size > max_file_bytes or total + entry.file_size > max_bytes:
                        raise ValueError("Input size limit exceeded")
                    path = directory / name
                    path.parent.mkdir(parents=True, exist_ok=True)
                    written = 0
                    with archive.open(entry) as source, path.open("xb") as target:
                        created_files.append(path)
                        while True:
                            chunk = source.read(UNPACK_CHUNK_BYTES)
                            if not chunk:
                                break
                            written += len(chunk)
                            total += len(chunk)
                            if written > max_file_bytes or total > max_bytes:
                                raise ValueError("Input size limit exceeded")
                            target.write(chunk)
                    path.chmod(0o700 if mode & 0o111 else 0o600)
        except zipfile.BadZipFile as error:
            raise ValueError("Invalid input archive") from error
        for path in [directory, *directory.rglob("*")]:
            chown(path, uid, uid, follow_symlinks=False)
            if path.is_dir():
                path.chmod(0o700)
    except BaseException:
        for created in reversed(created_files):
            with suppress(OSError):
                created.unlink(missing_ok=True)
            parent = created.parent
            while parent != directory and parent.is_relative_to(directory):
                try:
                    parent.rmdir()
                except OSError:
                    break
                parent = parent.parent
        raise


def collect_outputs(
    directory: Path,
    outputs: list[str],
    *,
    max_bytes: int = MAX_BYTES,
    max_files: int = MAX_FILES,
    validate_stat: Callable[[os.stat_result], bool] | None = None,
) -> bytes:
    stream = io.BytesIO()
    if not outputs:
        with zipfile.ZipFile(stream, "w", compression=zipfile.ZIP_STORED):
            pass
        return stream.getvalue()
    total, count = 0, 0
    with zipfile.ZipFile(stream, "w", compression=zipfile.ZIP_STORED) as archive:
        for path in sorted(directory.rglob("*")):
            rel_path = path.relative_to(directory)
            if any(part.startswith(".executor-") for part in rel_path.parts):
                continue
            relative = rel_path.as_posix()
            if not any(
                fnmatch.fnmatchcase(relative, p) or relative.startswith(p.rstrip("/") + "/")
                for p in outputs
            ):
                continue
            # All job-UID processes are dead before collection, eliminating the
            # attacker-controlled path/symlink race while the root collector reads.
            if path.is_symlink() or not path.is_file():
                continue
            info = path.stat()
            valid = (
                validate_stat(info)
                if validate_stat is not None
                else (stat.S_ISREG(info.st_mode) and info.st_nlink == 1)
            )
            if not valid:
                raise ValueError("Outputs must be regular, unlinked files")
            total += info.st_size
            count += 1
            if total > max_bytes or count > max_files:
                raise ValueError("Output size limit exceeded")
            archive.write(path, relative)
    return stream.getvalue()


CONSOLE_MAX_BYTES = 65_536


def console_text(stream: Any, *, max_bytes: int = CONSOLE_MAX_BYTES) -> str:
    # Read the original root-owned descriptor. The job owns its working
    # directory and can replace pathnames, including the console filename.
    # Reopening that path as root would cross the filesystem boundary.
    stream.seek(0, os.SEEK_END)
    length = stream.tell()
    omitted = max(0, length - max_bytes)
    stream.seek(omitted)
    tail = stream.read()
    try:
        text = tail.decode("utf-8")
    except UnicodeDecodeError:
        text = tail.decode("utf-8", errors="replace")
        if text.count("\ufffd") > 3:
            return (
                f"Binary console output omitted ({length} bytes). "
                "Redirect it to a declared output file."
            )
    if b"\x00" in tail:
        return (
            f"Binary console output omitted ({length} bytes). "
            "Redirect it to a declared output file."
        )
    if omitted > 0:
        return f"[... omitted earlier {omitted} bytes of console output ...]\n{text}"
    return text
