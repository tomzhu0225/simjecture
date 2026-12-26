"""Lifecycle manager for persistent per-conversation warm agent sessions."""

from __future__ import annotations

import atexit
import contextlib
import importlib
import json
import os
import threading
import time
import weakref
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from ..process_identity import read_process_identity
from ..research_storage import put
from ..session_title import EMPTY_AGENT_REPLY, extract_and_strip_session_title
from ..web.steering import consume_pending_steering, has_pending_steering
from ..workspace_paths import _save_brief_with_inherited_fallback, public_error
from .types import (
    PersistentFallbackError,
    SessionKey,
    SessionTransport,
    TurnRequest,
    TurnResult,
)

EntryState = Literal["warming", "ready", "busy", "closed"]
TransportFactory = Callable[[SessionKey, dict[str, Any], str | None], SessionTransport]


@dataclass
class _SessionEntry:
    """Mutable pool slot for one conversation's warm agent transport."""

    key: SessionKey
    transport: SessionTransport | None
    state: EntryState
    is_side_chat: bool
    last_used_at: float
    active_turn_dir: Path | None = None
    stop_event: threading.Event = field(default_factory=threading.Event)
    warm_done: threading.Event = field(default_factory=threading.Event)
    warm_error: Exception | None = None
    retire_after_turn: bool = False


def _pool_id(workspace_root: Path | str, project_id: str) -> tuple[str, str]:
    return (str(Path(workspace_root).resolve()), project_id)


def _resolve_project_dir(
    workspace: Any,
    workspace_root: Path | str,
    project_id: str,
    turn_dir: Path | None = None,
) -> Path | None:
    if workspace is not None:
        directory_fn = getattr(workspace, "directory", None)
        if callable(directory_fn):
            with contextlib.suppress(OSError, ValueError):
                candidate = directory_fn(project_id)
                if isinstance(candidate, (str, Path)):
                    return Path(candidate)
    if turn_dir is not None and turn_dir.parent.name == "turns":
        return turn_dir.parent.parent
    inferred = Path(workspace_root).resolve().parent / "projects" / project_id
    return inferred if (inferred / "project.json").is_file() else None


def _build_process_record(
    pid: int | None,
    *,
    turn_dir: Path,
    completed: bool,
    warming: bool = False,
) -> dict[str, Any]:
    target_pid = pid if (isinstance(pid, int) and not isinstance(pid, bool) and pid >= 1) else None
    lookup_pid = target_pid if target_pid is not None else os.getpid()
    run_dir = turn_dir.parent.parent if turn_dir.parent.name == "turns" else turn_dir.parent
    identity = read_process_identity(lookup_pid, run_directory=run_dir)
    if identity is not None:
        record: dict[str, Any] = identity.model_dump(mode="json")
    else:
        record = {"pid": lookup_pid}
    record["persistent"] = True
    record["completed"] = completed
    if warming:
        record["warming"] = True
    return record


def _write_process_json(
    turn_dir: Path,
    pid: int | None,
    *,
    completed: bool,
    warming: bool = False,
) -> dict[str, Any]:
    turn_dir.mkdir(parents=True, exist_ok=True)
    record = _build_process_record(pid, turn_dir=turn_dir, completed=completed, warming=warming)
    put(turn_dir / "process.json", record)
    return record


def _mark_process_completed(turn_dir: Path, pid: int | None) -> None:
    path = turn_dir / "process.json"
    record: dict[str, Any] | None = None
    with contextlib.suppress(OSError, ValueError):
        if path.is_file() and not path.is_symlink():
            loaded = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                record = dict(loaded)
    if record is None:
        record = _build_process_record(pid, turn_dir=turn_dir, completed=True)
    record["persistent"] = True
    record["completed"] = True
    record.pop("warming", None)
    turn_dir.mkdir(parents=True, exist_ok=True)
    put(path, record)


def _append_event(events_path: Path, event: dict[str, Any], lock: threading.Lock) -> None:
    payload = dict(event)
    payload.setdefault("time", time.time())
    line = json.dumps(payload, default=str) + "\n"
    with lock:
        events_path.parent.mkdir(parents=True, exist_ok=True)
        with events_path.open("a", encoding="utf-8") as stream:
            stream.write(line)
            stream.flush()


def _append_native_line(native_log_path: Path, line: str, lock: threading.Lock) -> None:
    text_line = line if line.endswith("\n") else line + "\n"
    with lock:
        native_log_path.parent.mkdir(parents=True, exist_ok=True)
        with native_log_path.open("a", encoding="utf-8") as stream:
            stream.write(text_line)
            stream.flush()


def _has_terminal_result_event(events_path: Path) -> bool:
    if not events_path.is_file() or events_path.is_symlink():
        return False
    with (
        contextlib.suppress(OSError),
        events_path.open("r", encoding="utf-8", errors="replace") as stream,
    ):
        for line in stream:
            with contextlib.suppress(ValueError):
                parsed = json.loads(line)
                if isinstance(parsed, dict) and parsed.get("type") == "result":
                    return True
    return False


def _persist_session_cursor(
    project_dir: Path | None,
    config: dict[str, Any],
    cursor: str | None,
) -> None:
    if not cursor or project_dir is None or not project_dir.is_dir():
        return
    from .. import workspace_sessions as ws_sessions

    updater = getattr(ws_sessions, "update_session", None)
    with contextlib.suppress(OSError, ValueError):
        if callable(updater):
            updater(project_dir, config, cursor=cursor)
        else:
            existing = ws_sessions.load_session(project_dir, config)
            merged = {k: v for k, v in existing.items() if k != "route"}
            merged["cursor"] = cursor
            ws_sessions.save_session(project_dir, config, **merged)


def _make_atexit_callback(pool: WorkspaceSessionPool) -> Callable[[], None]:
    pool_ref = weakref.ref(pool)

    def _on_exit() -> None:
        target = pool_ref()
        if target is not None:
            with contextlib.suppress(Exception):
                target.shutdown()

    return _on_exit


class WorkspaceSessionPool:
    """Thread-safe LRU pool of warm persistent agent transports per conversation."""

    def __init__(
        self,
        *,
        max_warm_sessions: int = 3,
        idle_ttl_seconds: float = 1200.0,
        side_chat_idle_ttl_seconds: float = 600.0,
        reaper_interval_seconds: float = 30.0,
        transport_factory: TransportFactory | None = None,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self._max_warm_sessions = max(0, int(max_warm_sessions))
        self._idle_ttl_seconds = float(idle_ttl_seconds)
        self._side_chat_idle_ttl_seconds = float(side_chat_idle_ttl_seconds)
        self._reaper_interval_seconds = float(reaper_interval_seconds)
        self._transport_factory = transport_factory
        self._clock: Callable[[], float] = clock or time.monotonic
        self._lock = threading.RLock()
        self._entries: OrderedDict[tuple[str, str], _SessionEntry] = OrderedDict()
        self._closed = False
        self._reaper_stop = threading.Event()
        self._reaper_thread: threading.Thread | None = None
        if self._reaper_interval_seconds > 0:
            self._reaper_thread = threading.Thread(
                target=self._reaper_loop,
                name="simjecture-session-reaper",
                daemon=True,
            )
            self._reaper_thread.start()

        self._atexit_cb = _make_atexit_callback(self)
        atexit.register(self._atexit_cb)

    def _build_transport(
        self,
        key: SessionKey,
        config: dict[str, Any],
        initial_cursor: str | None = None,
    ) -> SessionTransport:
        if self._transport_factory is not None:
            return self._transport_factory(key, config, initial_cursor)
        backend = key.backend
        executable = str(config["executable"]) if config.get("executable") else None
        package = __package__ or "conjecture_solver.session_pool"
        if backend in {"agy", "grok"}:
            try:
                module = importlib.import_module(f"{package}.acp_transport")
            except ImportError as exc:
                raise PersistentFallbackError(
                    f"ACP persistent transport unavailable for {backend!r}: {exc}"
                ) from exc
            acp_cls: Any = module.ACPPersistentTransport
            return acp_cls(
                backend,
                cwd=Path(key.cwd),
                model=key.model,
                reasoning_effort=key.reasoning_effort,
                executable=executable,
                extra_dirs=key.extra_dirs,
                initial_cursor=initial_cursor,
                mcp_servers=key.mcp_servers,
            )
        if backend in {"codex", "codex-glm"}:
            try:
                module = importlib.import_module(f"{package}.codex_transport")
            except ImportError as exc:
                raise PersistentFallbackError(
                    f"Codex persistent transport unavailable for {backend!r}: {exc}"
                ) from exc
            codex_cls: Any = module.CodexAppServerTransport
            return codex_cls(
                backend,
                cwd=Path(key.cwd),
                model=key.model,
                reasoning_effort=key.reasoning_effort,
                executable=executable,
                extra_dirs=key.extra_dirs,
                initial_cursor=initial_cursor,
                mcp_servers=key.mcp_servers,
            )
        if backend == "builtin":
            try:
                module = importlib.import_module(f"{package}.builtin_transport")
            except ImportError as exc:
                raise PersistentFallbackError(
                    f"Builtin persistent transport unavailable: {exc}"
                ) from exc
            builtin_cls: Any = module.BuiltinPersistentTransport
            return builtin_cls(
                config=config,
                cwd=Path(key.cwd),
                workspace_root=Path(key.workspace_root),
                project_id=key.project_id,
                model=key.model,
                reasoning_effort=key.reasoning_effort,
            )
        raise PersistentFallbackError(f"Persistent sessions are unsupported for {backend!r}")


    @staticmethod
    def _safe_is_alive(transport: SessionTransport | None) -> bool:
        if transport is None:
            return False
        try:
            return bool(transport.is_alive())
        except Exception:
            return False

    @staticmethod
    def _safe_close(transport: SessionTransport | None) -> None:
        if transport is None:
            return
        with contextlib.suppress(Exception):
            transport.close()

    def _evict_lru_locked(self, *, reserve: int = 0) -> list[SessionTransport]:
        target = max(0, self._max_warm_sessions - reserve)
        evicted: list[SessionTransport] = []
        while len(self._entries) > target:
            victim_id: tuple[str, str] | None = None
            victim: _SessionEntry | None = None
            for candidate_id, candidate in self._entries.items():
                if candidate.state != "busy":
                    victim_id = candidate_id
                    victim = candidate
                    break
            if victim_id is None or victim is None:
                break
            self._entries.pop(victim_id, None)
            victim.state = "closed"
            victim.stop_event.set()
            victim.warm_done.set()
            if victim.transport is not None:
                evicted.append(victim.transport)
        return evicted

    def _reaper_loop(self) -> None:
        interval = max(0.01, self._reaper_interval_seconds)
        while not self._reaper_stop.wait(interval):
            with contextlib.suppress(Exception):
                self._reap_once()

    def _reap_once(self) -> int:
        to_close: list[SessionTransport] = []
        with self._lock:
            now = self._clock()
            for pool_id, entry in list(self._entries.items()):
                if entry.state == "closed":
                    self._entries.pop(pool_id, None)
                    if entry.transport is not None:
                        to_close.append(entry.transport)
                    continue
                if entry.state != "ready":
                    continue
                ttl = (
                    self._side_chat_idle_ttl_seconds
                    if entry.is_side_chat
                    else self._idle_ttl_seconds
                )
                expired = (now - entry.last_used_at) >= ttl
                dead = not self._safe_is_alive(entry.transport)
                if expired or dead:
                    self._entries.pop(pool_id, None)
                    entry.state = "closed"
                    entry.stop_event.set()
                    entry.warm_done.set()
                    if entry.transport is not None:
                        to_close.append(entry.transport)
        for transport in to_close:
            self._safe_close(transport)
        return len(to_close)

    def prewarm(
        self,
        workspace_root: Path,
        project_id: str,
        *,
        key: SessionKey,
        config: dict[str, Any],
        initial_cursor: str | None = None,
        is_side_chat: bool = False,
    ) -> dict[str, Any]:
        if is_side_chat:
            return {"status": "skipped", "reason": "side_chat"}
        pool_id = _pool_id(workspace_root, project_id)
        to_close: list[SessionTransport] = []
        entry: _SessionEntry | None = None
        config_copy = dict(config)
        with self._lock:
            if self._closed:
                return {"status": "skipped", "reason": "closed"}
            if self._max_warm_sessions <= 0:
                return {"status": "skipped", "reason": "capacity"}
            existing = self._entries.get(pool_id)
            if existing is not None:
                if existing.key == key:
                    if existing.state == "warming":
                        existing.last_used_at = self._clock()
                        self._entries.move_to_end(pool_id)
                        return {"status": "warming", "backend": key.backend}
                    if existing.state == "busy" or (
                        existing.state == "ready" and self._safe_is_alive(existing.transport)
                    ):
                        existing.last_used_at = self._clock()
                        self._entries.move_to_end(pool_id)
                        return {"status": existing.state, "backend": key.backend}
                elif existing.state == "busy":
                    return {"status": "busy"}
                self._entries.pop(pool_id, None)
                existing.state = "closed"
                existing.stop_event.set()
                existing.warm_done.set()
                if existing.transport is not None:
                    to_close.append(existing.transport)
            try:
                transport = self._build_transport(key, config_copy, initial_cursor)
            except PersistentFallbackError:
                transport = None
            if transport is not None:
                to_close.extend(self._evict_lru_locked(reserve=1))
                entry = _SessionEntry(
                    key=key,
                    transport=transport,
                    state="warming",
                    is_side_chat=False,
                    last_used_at=self._clock(),
                )
                self._entries[pool_id] = entry
                self._entries.move_to_end(pool_id)
        for old_transport in to_close:
            self._safe_close(old_transport)
        if entry is None:
            return {"status": "skipped", "reason": "unsupported", "backend": key.backend}
        threading.Thread(
            target=self._warm_worker,
            args=(pool_id, entry, workspace_root, project_id, config_copy),
            name=f"simjecture-prewarm-{project_id[:24]}",
            daemon=True,
        ).start()
        return {"status": "warming", "backend": key.backend}


    def _warm_worker(
        self,
        pool_id: tuple[str, str],
        entry: _SessionEntry,
        workspace_root: Path,
        project_id: str,
        config: dict[str, Any],
    ) -> None:
        transport = entry.transport
        if transport is None:
            entry.warm_done.set()
            return
        cursor: str | None = None
        error: Exception | None = None
        try:
            cursor = transport.warm()
            if not self._safe_is_alive(transport):
                error = PersistentFallbackError(
                    f"{entry.key.backend} transport is not alive after warm"
                )
        except Exception as exc:
            error = exc
        close_transport = False
        with self._lock:
            is_current = self._entries.get(pool_id) is entry and not self._closed
            if error is not None:
                entry.warm_error = error
                if entry.state == "warming":
                    entry.state = "closed"
                    if self._entries.get(pool_id) is entry:
                        self._entries.pop(pool_id, None)
                close_transport = True
            elif is_current and entry.state == "warming":
                entry.state = "ready"
                entry.last_used_at = self._clock()
            elif is_current and entry.state == "busy":
                entry.last_used_at = self._clock()
            else:
                entry.state = "closed"
                close_transport = True
            entry.warm_done.set()
        if close_transport:
            self._safe_close(transport)
            return
        if entry.key.backend != "builtin":
            saved_cursor = cursor or transport.cursor
            if saved_cursor:
                project_dir = _resolve_project_dir(None, workspace_root, project_id)
                _persist_session_cursor(project_dir, config, saved_cursor)

    def stop(self, workspace_root: Path, project_id: str) -> bool:
        pool_id = _pool_id(workspace_root, project_id)
        with self._lock:
            entry = self._entries.get(pool_id)
            if entry is None or entry.state != "busy":
                return False
            entry.stop_event.set()
            transport = entry.transport
        if transport is not None:
            with contextlib.suppress(Exception):
                transport.interrupt()
        return True

    def is_busy(self, workspace_root: Path, project_id: str) -> bool:
        pool_id = _pool_id(workspace_root, project_id)
        with self._lock:
            entry = self._entries.get(pool_id)
            return entry is not None and entry.state == "busy"

    def evict_matching(
        self,
        workspace_root: Path,
        matches: Callable[[SessionKey], bool],
        *,
        finish_active: bool = False,
    ) -> None:
        """Close matching transports without interrupting unrelated conversations."""
        root = str(workspace_root.resolve())
        with self._lock:
            candidates = [
                (project, entry)
                for (workspace, project), entry in self._entries.items()
                if workspace == root and matches(entry.key)
            ]
        for project, entry in candidates:
            self._evict(workspace_root, project, expected=entry, finish_active=finish_active)

    def evict(self, workspace_root: Path, project_id: str) -> None:
        self._evict(workspace_root, project_id)

    def _evict(
        self,
        workspace_root: Path,
        project_id: str,
        *,
        expected: _SessionEntry | None = None,
        finish_active: bool = False,
    ) -> None:
        pool_id = _pool_id(workspace_root, project_id)
        was_busy = False
        transport: SessionTransport | None = None
        with self._lock:
            if expected is not None and self._entries.get(pool_id) is not expected:
                return
            entry = self._entries.get(pool_id)
            if entry is None:
                return
            was_busy = entry.state == "busy"
            if finish_active and was_busy:
                entry.retire_after_turn = True
                return
            self._entries.pop(pool_id)
            entry.state = "closed"
            entry.stop_event.set()
            entry.warm_done.set()
            transport = entry.transport
        if transport is not None:
            if was_busy:
                with contextlib.suppress(Exception):
                    transport.interrupt()
            self._safe_close(transport)


    def status(self) -> dict[str, Any]:
        with self._lock:
            now = self._clock()
            sessions: list[dict[str, Any]] = []
            for entry in self._entries.values():
                transport = entry.transport
                sessions.append(
                    {
                        "workspace_root": entry.key.workspace_root,
                        "project_id": entry.key.project_id,
                        "backend": entry.key.backend,
                        "model": entry.key.model,
                        "state": entry.state,
                        "is_side_chat": entry.is_side_chat,
                        "pid": transport.pid if transport is not None else None,
                        "alive": self._safe_is_alive(transport),
                        "idle_seconds": round(max(0.0, now - entry.last_used_at), 2),
                        "active_turn": (
                            entry.active_turn_dir.name
                            if entry.active_turn_dir is not None
                            else None
                        ),
                    }
                )
            return {
                "closed": self._closed,
                "max_warm_sessions": self._max_warm_sessions,
                "idle_ttl_seconds": self._idle_ttl_seconds,
                "side_chat_idle_ttl_seconds": self._side_chat_idle_ttl_seconds,
                "count": len(sessions),
                "busy_count": sum(1 for item in sessions if item["state"] == "busy"),
                "sessions": sessions,
            }

    def shutdown(self) -> None:
        with contextlib.suppress(Exception):
            atexit.unregister(self._atexit_cb)
        to_close: list[tuple[SessionTransport, bool]] = []
        with self._lock:
            if self._closed:
                return
            self._closed = True
            self._reaper_stop.set()
            entries = list(self._entries.values())
            self._entries.clear()
            for entry in entries:
                was_busy = entry.state == "busy"
                entry.state = "closed"
                entry.stop_event.set()
                entry.warm_done.set()
                if entry.transport is not None:
                    to_close.append((entry.transport, was_busy))
        for transport, was_busy in to_close:
            if was_busy:
                with contextlib.suppress(Exception):
                    transport.interrupt()
            self._safe_close(transport)
        reaper = self._reaper_thread
        if (
            reaper is not None
            and reaper.is_alive()
            and reaper is not threading.current_thread()
        ):
            reaper.join(timeout=2.0)


    def start_turn(
        self,
        workspace: Any,
        project_id: str,
        *,
        key: SessionKey,
        request: TurnRequest,
        initial_cursor: str | None = None,
        on_fallback: Callable[[], dict[str, Any]],
    ) -> dict[str, Any]:
        pool_id = _pool_id(request.workspace_root, project_id)
        to_close: list[SessionTransport] = []
        entry: _SessionEntry | None = None
        was_ready = False
        needs_warm = False
        fallback_now = False
        with self._lock:
            if self._closed:
                fallback_now = True
            else:
                existing = self._entries.get(pool_id)
                if existing is not None and existing.state == "busy":
                    raise ValueError(
                        "The agent is already working; stop it before sending another request"
                    )
                reusable = (
                    existing is not None
                    and existing.key == key
                    and (
                        existing.state == "warming"
                        or (existing.state == "ready" and self._safe_is_alive(existing.transport))
                    )
                )
                if reusable and existing is not None:
                    entry = existing
                    was_ready = existing.state == "ready"
                    needs_warm = False
                    entry.state = "busy"
                    entry.is_side_chat = request.is_side_chat
                    entry.last_used_at = self._clock()
                    entry.active_turn_dir = request.turn_dir
                    entry.stop_event.clear()
                    self._entries.move_to_end(pool_id)
                else:
                    if existing is not None:
                        self._entries.pop(pool_id, None)
                        existing.state = "closed"
                        existing.stop_event.set()
                        existing.warm_done.set()
                        if existing.transport is not None:
                            to_close.append(existing.transport)
                    try:
                        transport = self._build_transport(
                            key, dict(request.config), initial_cursor
                        )
                    except PersistentFallbackError:
                        fallback_now = True
                    else:
                        to_close.extend(self._evict_lru_locked(reserve=1))
                        entry = _SessionEntry(
                            key=key,
                            transport=transport,
                            state="busy",
                            is_side_chat=request.is_side_chat,
                            last_used_at=self._clock(),
                            active_turn_dir=request.turn_dir,
                        )
                        needs_warm = True
                        self._entries[pool_id] = entry
                        self._entries.move_to_end(pool_id)
        for old_transport in to_close:
            self._safe_close(old_transport)
        if fallback_now or entry is None:
            return on_fallback()
        initial_pid = entry.transport.pid if (was_ready and entry.transport is not None) else None
        _write_process_json(
            request.turn_dir,
            initial_pid,
            completed=False,
            warming=not was_ready,
        )
        threading.Thread(
            target=self._run_turn_thread,
            args=(
                pool_id,
                entry,
                workspace,
                project_id,
                request,
                initial_cursor,
                on_fallback,
                was_ready,
                needs_warm,
            ),
            name=f"simjecture-turn-{project_id[:24]}",
            daemon=True,
        ).start()
        return {"message": "Agent started", "project": project_id, "persistent": True}


    def _discard_entry(self, pool_id: tuple[str, str], entry: _SessionEntry) -> None:
        transport: SessionTransport | None = None
        with self._lock:
            if self._entries.get(pool_id) is entry:
                self._entries.pop(pool_id, None)
            entry.state = "closed"
            entry.active_turn_dir = None
            entry.stop_event.set()
            entry.warm_done.set()
            transport = entry.transport
        self._safe_close(transport)

    def _ensure_entry_warm(
        self,
        entry: _SessionEntry,
        request: TurnRequest,
        project_dir: Path | None,
        emit_event: Callable[[dict[str, Any]], None],
        *,
        was_ready: bool,
        needs_warm: bool,
    ) -> bool:
        transport = entry.transport
        if transport is None:
            raise PersistentFallbackError(f"Missing transport for {entry.key.backend}")
        if was_ready and entry.warm_done.is_set():
            if entry.stop_event.is_set() or self._closed:
                return False
            if not self._safe_is_alive(transport):
                raise PersistentFallbackError(
                    f"Warm {entry.key.backend} transport is no longer alive"
                )
            return True
        emit_event(
            {
                "type": "activity",
                "state": "connecting",
                "label": f"Connecting to {entry.key.backend}",
            }
        )
        if needs_warm:
            try:
                cursor = transport.warm()
                if not self._safe_is_alive(transport):
                    raise PersistentFallbackError(
                        f"{entry.key.backend} transport is not alive after warm"
                    )
            except Exception as exc:
                entry.warm_error = exc
                entry.warm_done.set()
                raise
            entry.warm_done.set()
            if entry.key.backend != "builtin":
                _persist_session_cursor(project_dir, request.config, cursor or transport.cursor)
            return not entry.stop_event.is_set()
        while not entry.warm_done.wait(timeout=0.05):
            if entry.stop_event.is_set() or self._closed:
                return False
        if entry.stop_event.is_set() or self._closed:
            return False
        if entry.warm_error is not None:
            raise entry.warm_error
        if not self._safe_is_alive(transport):
            raise PersistentFallbackError(
                f"Pre-warmed {entry.key.backend} transport is no longer alive"
            )
        return not entry.stop_event.is_set()


    def _run_turn_thread(
        self,
        pool_id: tuple[str, str],
        entry: _SessionEntry,
        workspace: Any,
        project_id: str,
        request: TurnRequest,
        initial_cursor: str | None,
        on_fallback: Callable[[], dict[str, Any]],
        was_ready: bool,
        needs_warm: bool,
    ) -> None:
        io_lock = threading.Lock()

        def emit_event(event: dict[str, Any]) -> None:
            _append_event(request.events_path, event, io_lock)

        def emit_native(line: str) -> None:
            _append_native_line(request.native_log_path, line, io_lock)

        project_dir = _resolve_project_dir(
            workspace, request.workspace_root, project_id, request.turn_dir
        )
        pre_warm_brief_path: Path | None = None
        pre_warm_brief: bytes | None = None
        if entry.key.backend != "builtin":
            scratch_dir = (
                (project_dir / "files").resolve()
                if (project_dir is not None and (project_dir / "files").is_dir())
                else request.cwd.resolve()
            )
            pre_warm_brief_path = scratch_dir / "STUDY_BRIEF.json"
            if pre_warm_brief_path.is_file() and not pre_warm_brief_path.is_symlink():
                with contextlib.suppress(OSError):
                    pre_warm_brief = pre_warm_brief_path.read_bytes()
        fell_back = False
        turn_errored = False
        clean_completion = False
        try:
            ready = self._ensure_entry_warm(
                entry,
                request,
                project_dir,
                emit_event,
                was_ready=was_ready,
                needs_warm=needs_warm,
            )
            if not ready:
                turn_errored = True
                emit_event(
                    {
                        "type": "result",
                        "subtype": "error",
                        "is_error": True,
                        "result": "The agent turn was stopped.",
                    }
                )
                return
            clean_completion = self._execute_warm_turn(
                entry,
                workspace,
                project_id,
                project_dir,
                request,
                initial_cursor,
                emit_event,
                emit_native,
            )
        except PersistentFallbackError:
            self._safe_close(entry.transport)
            if entry.stop_event.is_set() or self._closed:
                turn_errored = True
                emit_event(
                    {
                        "type": "result",
                        "subtype": "error",
                        "is_error": True,
                        "result": "The agent turn was stopped.",
                    }
                )
                self._discard_entry(pool_id, entry)
                return
            if pre_warm_brief_path is not None and not pre_warm_brief_path.is_symlink():
                with contextlib.suppress(OSError):
                    if pre_warm_brief is None:
                        pre_warm_brief_path.unlink(missing_ok=True)
                    elif (
                        not pre_warm_brief_path.is_file()
                        or pre_warm_brief_path.read_bytes() != pre_warm_brief
                    ):
                        pre_warm_brief_path.write_bytes(pre_warm_brief)
            try:
                on_fallback()
                fell_back = True
            except Exception as fb_exc:
                turn_errored = True
                emit_event(
                    {
                        "type": "result",
                        "subtype": "error",
                        "is_error": True,
                        "result": public_error(fb_exc, request.config),
                    }
                )
            finally:
                self._discard_entry(pool_id, entry)
        except Exception as exc:
            turn_errored = True
            emit_event(
                {
                    "type": "result",
                    "subtype": "error",
                    "is_error": True,
                    "result": public_error(exc, request.config),
                }
            )
        finally:
            if not fell_back:
                self._finish_turn(
                    pool_id,
                    entry,
                    workspace,
                    project_id,
                    request.turn_dir,
                    turn_errored=turn_errored,
                    clean_completion=clean_completion,
                )


    def _execute_warm_turn(
        self,
        entry: _SessionEntry,
        workspace: Any,
        project_id: str,
        project_dir: Path | None,
        request: TurnRequest,
        initial_cursor: str | None,
        emit_event: Callable[[dict[str, Any]], None],
        emit_native: Callable[[str], None],
    ) -> bool:
        transport = entry.transport
        if transport is None:
            raise PersistentFallbackError(f"Missing transport for {entry.key.backend}")
        is_builtin = entry.key.backend == "builtin"
        _write_process_json(
            request.turn_dir,
            transport.pid,
            completed=False,
            warming=False,
        )
        emit_event(
            {
                "type": "session",
                "resumed": bool(initial_cursor or request.is_resumed_session),
                "backend": entry.key.backend,
                "persistent": True,
            }
        )
        brief_path: Path | None = None
        before_brief: bytes | None = None
        if not is_builtin:
            scratch_dir = (
                (project_dir / "files").resolve()
                if (project_dir is not None and (project_dir / "files").is_dir())
                else request.cwd.resolve()
            )
            brief_path = scratch_dir / "STUDY_BRIEF.json"
            if brief_path.is_file() and not brief_path.is_symlink():
                with contextlib.suppress(OSError):
                    before_brief = brief_path.read_bytes()
        try:
            result: TurnResult = transport.run_turn(
                request,
                emit_event_fn=emit_event,
                emit_native_line=emit_native,
                steering_requested=lambda: has_pending_steering(request.turn_dir),
                consume_steering=lambda: consume_pending_steering(request.turn_dir),
                stop_requested=entry.stop_event.is_set,
            )
        finally:
            if not is_builtin:
                _persist_session_cursor(project_dir, request.config, transport.cursor)
        answer = result.answer
        extracted_title: str | None = None
        if isinstance(answer, str) and answer:
            extracted_title, answer = extract_and_strip_session_title(answer)
        is_error = bool(result.is_error or result.interrupted)
        if not answer or not answer.strip():
            is_error = True
            answer = "The agent turn was stopped." if result.interrupted else EMPTY_AGENT_REPLY
        if not is_builtin:
            if result.cursor and result.cursor != transport.cursor:
                _persist_session_cursor(project_dir, request.config, result.cursor)
            if (
                workspace is not None
                and brief_path is not None
                and brief_path.is_file()
                and not brief_path.is_symlink()
            ):
                after_brief: bytes | None = None
                with contextlib.suppress(OSError):
                    after_brief = brief_path.read_bytes()
                if after_brief is not None and after_brief != before_brief:
                    brief_payload: Any = None
                    with contextlib.suppress(UnicodeDecodeError, ValueError):
                        brief_payload = json.loads(after_brief.decode("utf-8"))
                    if isinstance(brief_payload, dict):
                        _, note = _save_brief_with_inherited_fallback(
                            workspace, project_id, brief_payload
                        )
                        if note:
                            answer = f"{answer}\n\n{note}" if answer else note
        if workspace is not None:
            finalize_title = getattr(workspace, "finalize_turn_title", None)
            if callable(finalize_title):
                with contextlib.suppress(Exception):
                    finalize_title(
                        project_id,
                        extracted_title=extracted_title,
                        turn_dir=request.turn_dir,
                        is_error=is_error,
                    )
        if not (is_builtin and _has_terminal_result_event(request.events_path)):
            emit_event(
                {
                    "type": "result",
                    "subtype": "error" if is_error else "success",
                    "is_error": is_error,
                    "result": answer,
                }
            )
        return not is_error


    def _finish_turn(
        self,
        pool_id: tuple[str, str],
        entry: _SessionEntry,
        workspace: Any,
        project_id: str,
        turn_dir: Path,
        *,
        turn_errored: bool,
        clean_completion: bool,
    ) -> None:
        pid = entry.transport.pid if entry.transport is not None else None
        with contextlib.suppress(OSError):
            _mark_process_completed(turn_dir, pid)
        to_close: list[SessionTransport] = []
        with self._lock:
            entry.active_turn_dir = None
            entry.last_used_at = self._clock()
            if self._entries.get(pool_id) is entry:
                keep_alive = (
                    not self._closed
                    and not entry.retire_after_turn
                    and not turn_errored
                    and entry.state == "busy"
                    and self._safe_is_alive(entry.transport)
                )
                if keep_alive:
                    entry.state = "ready"
                    self._entries.move_to_end(pool_id)
                    to_close.extend(self._evict_lru_locked(reserve=0))
                else:
                    self._entries.pop(pool_id, None)
                    entry.state = "closed"
                    if entry.transport is not None:
                        to_close.append(entry.transport)
            else:
                entry.state = "closed"
                entry.stop_event.set()
                if entry.transport is not None:
                    to_close.append(entry.transport)
        for transport in to_close:
            self._safe_close(transport)
        if workspace is not None:
            write_conv = getattr(workspace, "write_conversation", None)
            if callable(write_conv):
                with contextlib.suppress(Exception):
                    write_conv(project_id)
            if clean_completion:
                dispatch_fn = getattr(workspace, "dispatch_queued_steering", None)
                if callable(dispatch_fn):
                    with contextlib.suppress(Exception):
                        dispatch_fn(project_id)


__all__ = ["TransportFactory", "WorkspaceSessionPool"]
