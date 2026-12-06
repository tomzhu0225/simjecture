"""Owned helper process cleanup, bounded file reads and crash usage recovery."""

from __future__ import annotations

import hashlib
import io
import json
import os
import signal
import stat
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import Any, TypedDict, TypeGuard

from .process_identity import is_self_or_own_session, is_valid_pid, proc_available


class ProcessStat(TypedDict):
    pid: int
    ppid: int
    session: int
    starttime: str


@contextmanager
def regular_file(path: str | Path, *, maximum: int | None = None) -> Iterator[io.BufferedReader]:
    # NONBLOCK prevents FIFO substitution from blocking before fstat; NOFOLLOW
    # also checks the opened object rather than a racy earlier pathname check.
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or (maximum is not None and info.st_size > maximum):
            raise ValueError("Expected a regular file within the size allowance")
        yield stream


def file_sha(path: str | Path) -> str:
    with regular_file(path) as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def process_stat(pid: Any) -> ProcessStat | None:
    if not is_valid_pid(pid) or not proc_available():
        return None
    try:
        path = Path(f"/proc/{pid}")
        if path.stat().st_uid != os.getuid():
            return None
        fields = (path / "stat").read_text().rsplit(")", 1)[1].split()
        if fields[0] == "Z":
            return None
        return ProcessStat(
            pid=int(pid), ppid=int(fields[1]), session=int(fields[3]), starttime=fields[19]
        )
    except (OSError, ValueError, IndexError):
        return None


def owned_alive(identity: Any) -> TypeGuard[dict[str, Any]]:
    if not isinstance(identity, dict):
        return False
    pid = identity.get("pid")
    starttime = identity.get("starttime")
    if not is_valid_pid(pid) or starttime is None:
        return False
    current = process_stat(pid)
    return bool(current and current["starttime"] == str(starttime))


def supervisor_alive(record_path: Path | None) -> bool:
    """Verify the recorded study supervisor identity is still alive when present."""
    if record_path is None:
        return True
    path = Path(record_path)
    if path.is_symlink():
        return False
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return True
    except OSError:
        return False
    try:
        data = json.loads(raw)
    except ValueError:
        return False
    if not isinstance(data, dict):
        return False
    pid = data.get("pid")
    starttime = data.get("starttime")
    if not is_valid_pid(pid) or starttime is None:
        return False
    if str(starttime) == "unavailable":
        return process_stat(pid) is not None
    return owned_alive({"pid": pid, "starttime": str(starttime)})


def _identity_paths(directory: Path, turn: str | None) -> list[Path]:
    directory = Path(directory)
    if turn is not None:
        return [directory / turn / "child_identity.json"]
    paths: list[Path] = []
    seen: set[Path] = set()
    candidates = [
        *sorted(directory.glob("turn-*/child_identity.json")),
        *(
            sorted((directory / "supervisor").glob("turn-*/child_identity.json"))
            if (directory / "supervisor").is_dir()
            else []
        ),
        directory / "cli" / "turn" / "child_identity.json",
    ]
    for candidate in candidates:
        if not candidate.is_file() or candidate.is_symlink():
            continue
        resolved = candidate.resolve()
        if resolved not in seen:
            seen.add(resolved)
            paths.append(candidate)
    return paths


def stop_native(directory: Path, *, turn: str | None = None) -> None:
    """Reap recorded native session(s), including children surviving their leader.

    PID plus Linux start time survives exec without authorizing a reused PID.
    Helpers and swarm workers must not daemonize or detach tools into other sessions.
    """
    targets: list[tuple[int, int]] = []
    for path in _identity_paths(Path(directory), turn):
        if not path.is_file() or path.is_symlink():
            continue
        try:
            identity = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(identity, dict):
            continue
        pid = identity.get("pid")
        starttime = identity.get("starttime")
        if (
            isinstance(pid, bool)
            or not isinstance(pid, int)
            or pid < 1
            or starttime is None
            or isinstance(starttime, bool)
        ):
            continue
        try:
            start_int = int(starttime)
        except (TypeError, ValueError):
            continue
        if start_int < 0 or is_self_or_own_session(pid):
            continue
        leader = process_stat(pid)
        if leader and leader["starttime"] != str(starttime):
            continue
        targets.append((pid, start_int))
    if not targets:
        return
    proc_root = Path("/proc")
    if not proc_root.is_dir():
        return
    members: list[ProcessStat] = []
    try:
        proc_entries = list(proc_root.iterdir())
    except OSError:
        return
    for proc_entry in proc_entries:
        if not proc_entry.name.isdigit():
            continue
        entry_pid = int(proc_entry.name)
        if is_self_or_own_session(entry_pid):
            continue
        current = process_stat(entry_pid)
        if not current:
            continue
        try:
            current_start = int(current["starttime"])
        except (TypeError, ValueError):
            continue
        for pid, start_int in targets:
            if current["session"] == pid and current_start >= start_int:
                members.append(current)
                break
    for member in members:
        if is_self_or_own_session(member["pid"]):
            continue
        if owned_alive(member):
            with suppress(ProcessLookupError, PermissionError):
                os.kill(member["pid"], signal.SIGKILL)


def _turn_directories(directory: Path) -> list[Path]:
    directory = Path(directory)
    sup_dir = directory / "supervisor"
    candidates = [
        *sorted(directory.glob("turn-*")),
        *(sorted(sup_dir.glob("turn-*")) if sup_dir.is_dir() else []),
    ]
    turns: list[Path] = []
    seen: set[Path] = set()
    for candidate in candidates:
        if not candidate.is_dir() or candidate.is_symlink():
            continue
        resolved = candidate.resolve()
        if resolved not in seen:
            seen.add(resolved)
            turns.append(candidate)
    return turns


def recover_usage(directory: Path, *, role: str = "helper") -> dict[str, Any]:
    """Recover flushed counters across state.json and all turn-* dirs after controller loss."""
    from .provider_usage import request_accounting

    directory = Path(directory)
    state_data: dict[str, Any] | None = None
    for candidate in (directory / "state.json", directory / "supervisor" / "state.json"):
        if candidate.is_file() and not candidate.is_symlink():
            try:
                loaded = json.loads(candidate.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                loaded = None
            if isinstance(loaded, dict):
                state_data = loaded
                break

    usage_by_thread: dict[str, Any] = {}
    unreported: dict[str, str] = {}
    incomplete_turns = 0
    unidentified_calls = 0
    state_usage_keys: set[str] = set()
    if state_data:
        raw_threads = state_data.get("usage_by_thread")
        if isinstance(raw_threads, dict):
            for key, counts in raw_threads.items():
                if isinstance(key, str) and isinstance(counts, dict):
                    usage_by_thread[key] = counts
                    state_usage_keys.add(key)
        raw_unreported = state_data.get("usage_unreported_threads")
        if isinstance(raw_unreported, dict):
            for key in raw_unreported:
                if isinstance(key, str):
                    unreported[key] = role
        incomplete_turns = int(state_data.get("usage_incomplete_turns") or 0)
        unidentified_calls = int(state_data.get("usage_unidentified_calls") or 0)

    for turn in _turn_directories(directory):
        if not (turn / "child_identity.json").is_file():
            continue
        usage_recorded = state_data is not None and (turn / "usage.json").is_file()
        response = turn / "response.json"
        thread, usage = None, None
        if response.is_file() and not response.is_symlink():
            with suppress(OSError), response.open(encoding="utf-8", errors="replace") as stream:
                for line in stream:
                    try:
                        event = json.loads(line)
                    except ValueError:
                        continue
                    if not isinstance(event, dict):
                        continue
                    if event.get("type") == "thread.started":
                        thread = event.get("thread_id")
                    if event.get("type") == "turn.completed":
                        usage = event.get("usage")
            if not usage:
                usage = request_accounting(response)
        if usage:
            key = thread or turn.name
            usage_by_thread[key] = usage
            if thread:
                unreported.pop(thread, None)
            if (
                usage.get("requests_without_usage", 0)
                and not usage_recorded
                and key not in state_usage_keys
            ):
                incomplete_turns += 1
        elif not usage_recorded:
            incomplete_turns += 1
            if thread:
                unreported[thread] = role
            else:
                unidentified_calls += 1

    recovered: dict[str, Any] = {}
    if usage_by_thread:
        recovered["usage_by_thread"] = usage_by_thread
    if incomplete_turns:
        recovered["usage_incomplete_turns"] = incomplete_turns
    if unreported:
        recovered["usage_unreported_threads"] = unreported
    if unidentified_calls:
        recovered["usage_unidentified_calls"] = unidentified_calls
    return recovered
