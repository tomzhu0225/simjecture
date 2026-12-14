"""Persistent stdio transport for the built-in smolagents agent backend."""

from __future__ import annotations

import contextlib
import json
import os
import queue
import re
import signal
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Any, TextIO

from ..process_identity import is_self_or_own_session
from ..workspace_paths import public_error
from .types import (
    BoolCheck,
    EventSink,
    LineSink,
    PersistentFallbackError,
    SteeringConsumer,
    TurnRequest,
    TurnResult,
)

_MAX_STDERR_BYTES = 16384
_POLL_INTERVAL_SECONDS = 0.15
_SIGINT_ESCALATION_SECONDS = 3.0
_SIGTERM_ESCALATION_SECONDS = 2.0
_CLOSE_WAIT_SECONDS = 2.0


def _safe_project_slug(project_id: str) -> str:
    slug = re.sub(r"[^A-Za-z0-9._-]+", "-", str(project_id)).strip("-.")
    return slug or "session"


def _write_private_config(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with contextlib.suppress(OSError):
        path.parent.chmod(0o700)
    temporary = path.with_name("." + uuid.uuid4().hex + ".tmp")
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(payload, stream)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def _worker_env() -> dict[str, str]:
    env = os.environ.copy()
    src_root = str(Path(__file__).resolve().parents[2])
    existing_pp = env.get("PYTHONPATH", "")
    if existing_pp:
        parts = existing_pp.split(os.pathsep)
        if src_root not in parts:
            env["PYTHONPATH"] = src_root + os.pathsep + existing_pp
    else:
        env["PYTHONPATH"] = src_root
    env["PATH"] = str(Path(sys.executable).parent) + os.pathsep + env.get("PATH", "")
    env["PYTHONUNBUFFERED"] = "1"
    return env


class BuiltinPersistentTransport:
    """Manages one warm ``workspace_agent --serve-stdio`` child process."""

    backend: str = "builtin"

    def __init__(
        self,
        *,
        config: dict[str, Any],
        cwd: Path,
        workspace_root: Path,
        project_id: str,
        model: str = "",
        reasoning_effort: str = "",
        warm_timeout: float = 20.0,
    ) -> None:
        self._config: dict[str, Any] = dict(config)
        self._cwd = Path(cwd).resolve()
        self._workspace_root = Path(workspace_root).resolve()
        self._project_id = project_id
        self._model = model or str(config.get("model") or "")
        self._reasoning_effort = reasoning_effort or str(config.get("reasoning_effort") or "")
        self._warm_timeout = float(warm_timeout)
        self._lock = threading.RLock()
        self._proc: subprocess.Popen[str] | None = None
        self._conn_path: Path | None = None
        self._worker_pid: int | None = None
        self._ready = False
        self._closed = False
        self._last_interrupt_at: float | None = None
        self._events_queue: queue.Queue[dict[str, Any] | None] = queue.Queue()
        self._stderr_lock = threading.Lock()
        self._stderr_chunks: list[str] = []
        self._stderr_size = 0

    @property
    def pid(self) -> int | None:
        with self._lock:
            if self._worker_pid is not None:
                return self._worker_pid
            return self._proc.pid if self._proc is not None else None

    @property
    def cursor(self) -> str | None:
        return None

    def is_alive(self) -> bool:
        with self._lock:
            proc = self._proc
            closed = self._closed
        return (not closed) and proc is not None and proc.poll() is None

    def _stdout_reader(
        self,
        stream: TextIO,
        target_queue: queue.Queue[dict[str, Any] | None],
    ) -> None:
        try:
            for line in stream:
                stripped = line.strip()
                if not stripped:
                    continue
                try:
                    parsed = json.loads(stripped)
                except ValueError:
                    continue
                if isinstance(parsed, dict):
                    target_queue.put(parsed)
        except (OSError, ValueError):
            pass
        finally:
            target_queue.put(None)

    def _stderr_reader(self, stream: TextIO) -> None:
        try:
            for line in stream:
                with self._stderr_lock:
                    self._stderr_chunks.append(line)
                    self._stderr_size += len(line)
                    while self._stderr_size > _MAX_STDERR_BYTES and len(self._stderr_chunks) > 1:
                        removed = self._stderr_chunks.pop(0)
                        self._stderr_size -= len(removed)
        except (OSError, ValueError):
            pass

    def _stderr_tail(self) -> str:
        with self._stderr_lock:
            raw = "".join(self._stderr_chunks).strip()
        if not raw:
            return ""
        return public_error(raw[-2000:], self._config)


    def _signal_group(self, sig: int) -> None:
        with self._lock:
            proc = self._proc
        if proc is None or proc.poll() is not None or is_self_or_own_session(proc.pid):
            return
        if sys.platform == "win32":
            with contextlib.suppress(ProcessLookupError, PermissionError, OSError):
                os.kill(proc.pid, sig)
            return
        with contextlib.suppress(ProcessLookupError, PermissionError, OSError):
            if proc.pid != os.getpgrp():
                os.killpg(proc.pid, sig)

    def warm(self) -> str | None:
        with self._lock:
            if self._closed:
                raise PersistentFallbackError("Builtin persistent transport is closed")
            if self._ready and self._proc is not None and self._proc.poll() is None:
                return None

        conn_dir = self._workspace_root / "turn-connections"
        slug = _safe_project_slug(self._project_id)
        conn_path = conn_dir / f"warm-{slug}-{uuid.uuid4().hex}.json"
        payload = dict(self._config)
        if self._model:
            payload["model"] = self._model
        if self._reasoning_effort:
            payload["reasoning_effort"] = self._reasoning_effort

        events_queue: queue.Queue[dict[str, Any] | None] = queue.Queue()
        proc: subprocess.Popen[str] | None = None
        try:
            _write_private_config(conn_path, payload)
            with self._lock:
                if self._closed:
                    raise PersistentFallbackError("Builtin persistent transport is closed")
                self._conn_path = conn_path
                self._events_queue = events_queue
            command = [
                sys.executable,
                "-m",
                "conjecture_solver.workspace_agent",
                "--serve-stdio",
                "--provider-config",
                str(conn_path),
                "--cwd",
                str(self._cwd),
                "--workspace",
                str(self._workspace_root),
                "--project",
                self._project_id,
                *(["--model", self._model] if self._model else []),
            ]
            proc = subprocess.Popen(
                command,
                cwd=str(self._cwd),
                env=_worker_env(),
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                start_new_session=True,
            )
            with self._lock:
                if self._closed:
                    self._proc = proc
                    self._conn_path = conn_path
                    raise PersistentFallbackError("Builtin persistent transport closed during warm")
                self._proc = proc
            assert proc.stdout is not None and proc.stderr is not None
            threading.Thread(
                target=self._stdout_reader, args=(proc.stdout, events_queue), daemon=True
            ).start()
            threading.Thread(target=self._stderr_reader, args=(proc.stderr,), daemon=True).start()

            deadline = time.monotonic() + self._warm_timeout
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    note = self._stderr_tail()
                    raise PersistentFallbackError(
                        "Timed out waiting for warm builtin worker"
                        + (f": {note}" if note else "")
                    )
                try:
                    msg = events_queue.get(timeout=min(remaining, 0.25))
                except queue.Empty:
                    if proc.poll() is not None:
                        note = self._stderr_tail()
                        raise PersistentFallbackError(
                            f"Warm builtin worker exited during startup (code={proc.returncode})"
                            + (f": {note}" if note else "")
                        ) from None
                    continue
                if msg is None:
                    note = self._stderr_tail()
                    raise PersistentFallbackError(
                        f"Warm builtin worker closed stdout during startup (code={proc.poll()})"
                        + (f": {note}" if note else "")
                    )
                if msg.get("event") == "ready":
                    with self._lock:
                        if self._closed:
                            raise PersistentFallbackError(
                                "Builtin persistent transport closed during warm"
                            )
                        raw_pid = msg.get("pid")
                        valid_pid = (
                            isinstance(raw_pid, int)
                            and not isinstance(raw_pid, bool)
                            and raw_pid >= 1
                        )
                        self._worker_pid = raw_pid if valid_pid else proc.pid
                        self._ready = True
                    return None
                if msg.get("event") == "startup_error":
                    detail = public_error(msg.get("error", "startup failed"), self._config)
                    raise PersistentFallbackError(f"Warm builtin worker failed: {detail}")
        except PersistentFallbackError:
            self.close()
            with contextlib.suppress(OSError):
                conn_path.unlink(missing_ok=True)
            raise
        except Exception as error:
            self.close()
            with contextlib.suppress(OSError):
                conn_path.unlink(missing_ok=True)
            raise PersistentFallbackError(public_error(error, self._config)) from error


    def run_turn(
        self,
        request: TurnRequest,
        *,
        emit_event_fn: EventSink,
        emit_native_line: LineSink,
        steering_requested: BoolCheck,
        consume_steering: SteeringConsumer,
        stop_requested: BoolCheck,
    ) -> TurnResult:
        # The stdio worker writes events.jsonl directly and handles turn steering natively.
        del emit_event_fn, emit_native_line, steering_requested, consume_steering
        with self._lock:
            if self._closed:
                raise PersistentFallbackError("Builtin persistent transport is closed")
            needs_warm = not self._ready
        if needs_warm:
            self.warm()
        with self._lock:
            proc = self._proc
            events_queue = self._events_queue
            self._last_interrupt_at = None
        if proc is None or proc.poll() is not None or proc.stdin is None:
            self.close()
            raise PersistentFallbackError("Warm builtin worker is not running")

        if not request.prompt_file.is_file() and request.prompt:
            request.prompt_file.parent.mkdir(parents=True, exist_ok=True)
            request.prompt_file.write_text(request.prompt, encoding="utf-8")

        while True:
            try:
                events_queue.get_nowait()
            except queue.Empty:
                break

        prefix = request.turn_dir.name or "turn"
        turn_id = f"{prefix}-{uuid.uuid4().hex[:8]}"
        command = {
            "cmd": "turn",
            "turn_id": turn_id,
            "prompt_file": str(request.prompt_file),
            "turn_dir": str(request.turn_dir),
            "events_path": str(request.events_path),
            "wall_seconds": request.wall_seconds,
            "model": request.model or None,
        }
        try:
            proc.stdin.write(json.dumps(command) + "\n")
            proc.stdin.flush()
        except (BrokenPipeError, OSError, ValueError) as error:
            self.close()
            raise PersistentFallbackError(
                f"Failed to send turn to warm builtin worker: {public_error(error, self._config)}"
            ) from error

        return self._wait_for_turn_done(proc, events_queue, turn_id, stop_requested)


    def _wait_for_turn_done(
        self,
        proc: subprocess.Popen[str],
        events_queue: queue.Queue[dict[str, Any] | None],
        turn_id: str,
        stop_requested: BoolCheck,
    ) -> TurnResult:
        stop_sent_at: float | None = None
        sigterm_sent_at: float | None = None
        while True:
            if stop_requested():
                if stop_sent_at is None:
                    with self._lock:
                        recent = self._last_interrupt_at
                    now = time.monotonic()
                    if recent is not None and (now - recent) < 0.5:
                        stop_sent_at = recent
                    else:
                        self.interrupt()
                        stop_sent_at = now
                elapsed = time.monotonic() - stop_sent_at
                if elapsed >= _SIGINT_ESCALATION_SECONDS and sigterm_sent_at is None:
                    self._signal_group(signal.SIGTERM)
                    sigterm_sent_at = time.monotonic()
                elif (
                    sigterm_sent_at is not None
                    and (time.monotonic() - sigterm_sent_at) >= _SIGTERM_ESCALATION_SECONDS
                ):
                    self.close()
                    return TurnResult(
                        answer="The agent turn was stopped.",
                        is_error=True,
                        interrupted=True,
                    )
            try:
                msg = events_queue.get(timeout=_POLL_INTERVAL_SECONDS)
            except queue.Empty:
                continue

            if msg is None:
                with contextlib.suppress(subprocess.TimeoutExpired, OSError):
                    proc.wait(timeout=1.0)
                code = proc.returncode
                note = self._stderr_tail()
                self.close()
                if stop_sent_at is not None or stop_requested():
                    return TurnResult(
                        answer="The agent turn was stopped.",
                        is_error=True,
                        interrupted=True,
                    )
                detail = f": {note}" if note else ""
                raise RuntimeError(
                    f"Persistent builtin worker exited unexpectedly (code={code}){detail}"
                )

            if msg.get("event") == "turn_done" and msg.get("turn_id") == turn_id:
                raw_usage = msg.get("usage")
                usage: dict[str, Any] = dict(raw_usage) if isinstance(raw_usage, dict) else {}
                return TurnResult(
                    answer=str(msg.get("answer") or ""),
                    is_error=bool(msg.get("is_error", not msg.get("ok", True))),
                    cursor=None,
                    usage=usage,
                    interrupted=bool(msg.get("interrupted", False)),
                )

    def interrupt(self) -> None:
        with self._lock:
            self._last_interrupt_at = time.monotonic()
        self._signal_group(signal.SIGINT)

    def close(self) -> None:
        with self._lock:
            self._closed = True
            self._ready = False
            proc = self._proc
            self._proc = None
            conn_path = self._conn_path
            self._conn_path = None
        try:
            if proc is not None:
                if proc.poll() is None:
                    if proc.stdin is not None:
                        with contextlib.suppress(BrokenPipeError, OSError, ValueError):
                            proc.stdin.write(json.dumps({"cmd": "shutdown"}) + "\n")
                            proc.stdin.flush()
                        with contextlib.suppress(OSError, ValueError):
                            proc.stdin.close()
                    try:
                        proc.wait(timeout=_CLOSE_WAIT_SECONDS)
                    except subprocess.TimeoutExpired:
                        if not is_self_or_own_session(proc.pid):
                            if sys.platform == "win32":
                                with contextlib.suppress(
                                    ProcessLookupError, PermissionError, OSError
                                ):
                                    proc.terminate()
                            else:
                                with contextlib.suppress(
                                    ProcessLookupError, PermissionError, OSError
                                ):
                                    if proc.pid != os.getpgrp():
                                        os.killpg(proc.pid, signal.SIGTERM)
                        try:
                            proc.wait(timeout=1.0)
                        except subprocess.TimeoutExpired:
                            if not is_self_or_own_session(proc.pid):
                                if sys.platform == "win32":
                                    with contextlib.suppress(
                                        ProcessLookupError, PermissionError, OSError
                                    ):
                                        proc.kill()
                                else:
                                    with contextlib.suppress(
                                        ProcessLookupError, PermissionError, OSError
                                    ):
                                        if proc.pid != os.getpgrp():
                                            os.killpg(proc.pid, signal.SIGKILL)
                            with contextlib.suppress(subprocess.TimeoutExpired, OSError):
                                proc.wait(timeout=1.0)
                for stream in (proc.stdin, proc.stdout, proc.stderr):
                    if stream is not None:
                        with contextlib.suppress(OSError, ValueError):
                            stream.close()
        finally:
            if conn_path is not None:
                with contextlib.suppress(OSError):
                    conn_path.unlink(missing_ok=True)


__all__ = ["BuiltinPersistentTransport"]
