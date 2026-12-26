"""Persistent ACP JSON-RPC stdio transport for ``agy`` and ``grok`` backends."""

from __future__ import annotations

import json
import os
import queue
import re
import signal
import subprocess
import sys
import threading
import time
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from ..process_identity import (
    collect_session_members,
    is_self_or_own_session,
    read_process_stat,
)
from ..web.steering import format_steering_injection
from .types import (
    BoolCheck,
    EventSink,
    LineSink,
    MCPServerSpec,
    PersistentFallbackError,
    SteeringConsumer,
    TurnRequest,
    TurnResult,
)

_SUPPORTED_BACKENDS = frozenset({"agy", "grok"})
_STDERR_CAP_BYTES = 16 * 1024
_EMPTY_REPLY_FALLBACK = (
    "The agent finished without a text reply. Check your conversation files for saved output."
)
_REASONING_CONTENT_TYPES = frozenset({"thinking", "reasoning", "thought"})
_ACP_SECRET_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"Bearer\s+[A-Za-z0-9._\-/+=]{8,}", re.IGNORECASE), "Bearer [redacted]"),
    (re.compile(r"\bsk-[A-Za-z0-9_\-]{12,}\b"), "[redacted]"),
    (
        re.compile(
            r"""((?:api[_-]?key|access[_-]?token|auth[_-]?token|secret)["']?\s*[=:]\s*["']?)[^\s"',}]+""",
            re.IGNORECASE,
        ),
        r"\1[redacted]",
    ),
)


def _sanitize_acp_text(text: str) -> str:
    cleaned = text
    for pattern, replacement in _ACP_SECRET_PATTERNS:
        cleaned = pattern.sub(replacement, cleaned)
    return cleaned


@dataclass(frozen=True)
class _QueueItem:
    kind: Literal["message", "non_json", "eof"]
    payload: Any = None


def _send_process_group_signal(pid: int, sig: signal.Signals) -> None:
    if is_self_or_own_session(pid):
        return
    if sys.platform == "win32":
        with suppress(ProcessLookupError, PermissionError, OSError):
            os.kill(pid, sig)
        return
    with suppress(ProcessLookupError, PermissionError, OSError):
        if pid != os.getpgrp():
            os.killpg(pid, sig)


def _is_unsupported_method_error(error: dict[str, Any]) -> bool:
    if error.get("code") == -32601:
        return True
    message = str(error.get("message") or "").lower()
    return any(
        token in message
        for token in (
            "method not found",
            "unknown method",
            "unsupported",
            "not supported",
            "not implemented",
        )
    )


def _extract_usage(raw: Any) -> dict[str, int]:
    if not isinstance(raw, dict):
        return {}
    usage: dict[str, int] = {}
    for target, candidates in (
        ("input_tokens", ("input_tokens", "inputTokens", "prompt_tokens")),
        ("output_tokens", ("output_tokens", "outputTokens", "completion_tokens")),
        (
            "cached_read_tokens",
            (
                "cached_read_tokens",
                "cachedReadTokens",
                "cache_read_tokens",
                "cached_input_tokens",
                "cachedInputTokens",
            ),
        ),
        (
            "thinking_tokens",
            ("thinking_tokens", "thoughtTokens", "thought_tokens"),
        ),
    ):
        for key in candidates:
            value = raw.get(key)
            if isinstance(value, int) and not isinstance(value, bool):
                usage[target] = value
                break
    return usage


def _merge_usage(total: dict[str, int], addition: dict[str, int]) -> None:
    for key, value in addition.items():
        total[key] = total.get(key, 0) + value


def _extract_text_chunks(content: Any) -> list[str]:
    if isinstance(content, dict):
        ctype = str(content.get("type") or "").lower()
        if ctype in _REASONING_CONTENT_TYPES:
            return []
        if ctype in ("", "text") and isinstance(content.get("text"), str):
            return [content["text"]]
        return []
    if isinstance(content, list):
        out: list[str] = []
        for block in content:
            out.extend(_extract_text_chunks(block))
        return out
    return []


def _sanitize_tool_args(args: Any) -> dict[str, Any]:
    if not isinstance(args, dict):
        return {}
    clean: dict[str, Any] = {}
    for key, value in args.items():
        name = str(key)
        if isinstance(value, str):
            clean[name] = value[:500]
        elif isinstance(value, (int, float, bool)) or value is None:
            clean[name] = value
        else:
            clean[name] = str(value)[:500]
    return clean


def _is_thought_update(kind: str) -> bool:
    lowered = kind.lower()
    return lowered == "agent_thought_chunk" or "thought" in lowered or "reasoning" in lowered


def _sanitize_thought_notification(msg: dict[str, Any], kind: str) -> dict[str, Any]:
    params = msg.get("params")
    safe_params = (
        {k: v for k, v in params.items() if k != "update"}
        if isinstance(params, dict)
        else {}
    )
    safe_params["update"] = {"sessionUpdate": kind or "agent_thought_chunk"}
    return {"jsonrpc": "2.0", "method": "session/update", "params": safe_params}


class ACPPersistentTransport:
    """Persistent JSON-RPC ACP stdio transport supporting ``agy`` and ``grok``."""

    _INIT_TIMEOUT_SECONDS: float = 15.0
    _RPC_TIMEOUT_SECONDS: float = 30.0
    _POLL_INTERVAL_SECONDS: float = 0.15
    _CANCEL_STOP_TIMEOUT_SECONDS: float = 3.0
    _CANCEL_STEER_TIMEOUT_SECONDS: float = 5.0
    _CLOSE_WAIT_SECONDS: float = 1.0
    _MAX_STEER_ROUNDS: int = 24

    def __init__(
        self,
        backend: str,
        *,
        cwd: Path,
        model: str = "",
        reasoning_effort: str = "",
        executable: str | None = None,
        extra_dirs: tuple[str, ...] = (),
        initial_cursor: str | None = None,
        mcp_servers: tuple[MCPServerSpec | dict[str, Any], ...] = (),
    ) -> None:
        if backend not in _SUPPORTED_BACKENDS:
            raise ValueError(f"Unsupported ACP backend: {backend!r}")
        self.backend = backend
        self._cwd = Path(cwd)
        self._model = model.strip()
        self._reasoning_effort = reasoning_effort.strip()
        self._executable = executable
        self._extra_dirs = tuple(extra_dirs)
        self._initial_cursor = initial_cursor
        self._mcp_servers: tuple[dict[str, Any], ...] = tuple(
            spec.to_acp_dict() if isinstance(spec, MCPServerSpec) else dict(spec)
            for spec in mcp_servers
        )
        self._proc: subprocess.Popen[bytes] | None = None
        self._proc_starttime: int | None = None
        self._close_gen = 0
        self._cursor: str | None = None
        self._warmed = False
        self._next_id = 1
        self._write_lock = threading.Lock()
        self._state_lock = threading.RLock()
        self._stderr_lock = threading.Lock()
        self._stderr_buf = bytearray()
        self._msg_queue: queue.Queue[_QueueItem] = queue.Queue()
        self._stdout_thread: threading.Thread | None = None
        self._stderr_thread: threading.Thread | None = None
        self._active_req_id: int | None = None
        self._cancel_sent_req_id: int | None = None

    @property
    def pid(self) -> int | None:
        proc = self._proc
        if proc is None or proc.poll() is not None:
            return None
        return proc.pid

    @property
    def cursor(self) -> str | None:
        return self._cursor

    def is_alive(self) -> bool:
        proc = self._proc
        return proc is not None and proc.poll() is None

    def _build_command(self) -> list[str]:
        if self.backend == "agy":
            cwd_str = str(self._cwd)
            cmd = [
                self._executable or "agy",
                "acp",
                "--dangerously-skip-permissions",
                "--add-dir",
                cwd_str,
            ]
            seen = {cwd_str}
            for directory in self._extra_dirs:
                if directory and directory not in seen:
                    seen.add(directory)
                    cmd.extend(["--add-dir", directory])
            return cmd
        cmd = [self._executable or "grok", "agent", "--always-approve"]
        if self._model:
            cmd.extend(["-m", self._model])
        if self._reasoning_effort:
            cmd.extend(["--reasoning-effort", self._reasoning_effort])
        cmd.append("stdio")
        return cmd

    def _spawn(self) -> None:
        cmd = self._build_command()
        msg_queue: queue.Queue[_QueueItem] = queue.Queue()
        with self._write_lock:
            gen = self._close_gen
        with self._stderr_lock:
            self._stderr_buf.clear()
        try:
            proc = subprocess.Popen(
                cmd,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                cwd=str(self._cwd),
                start_new_session=True,
            )
        except OSError as exc:
            raise PersistentFallbackError(
                f"Failed to launch {self.backend} ACP server: {exc}"
            ) from exc
        stat_info = read_process_stat(proc.pid)
        proc_start: int | None = None
        if stat_info is not None:
            with suppress(TypeError, ValueError):
                proc_start = int(stat_info["starttime"])
        with self._write_lock:
            if self._close_gen != gen:
                self._proc = proc
                self._proc_starttime = proc_start
                close_aborted = True
            else:
                self._proc = proc
                self._proc_starttime = proc_start
                close_aborted = False
        if close_aborted:
            self.close()
            raise PersistentFallbackError(f"{self.backend} ACP transport closed during startup")
        self._msg_queue = msg_queue
        self._next_id = 1
        self._stdout_thread = threading.Thread(
            target=self._read_stdout_loop,
            args=(proc, msg_queue),
            name=f"acp-stdout-{self.backend}-{proc.pid}",
            daemon=True,
        )
        self._stderr_thread = threading.Thread(
            target=self._read_stderr_loop,
            args=(proc,),
            name=f"acp-stderr-{self.backend}-{proc.pid}",
            daemon=True,
        )
        self._stdout_thread.start()
        self._stderr_thread.start()

    def _read_stdout_loop(
        self,
        proc: subprocess.Popen[bytes],
        msg_queue: queue.Queue[_QueueItem],
    ) -> None:
        stream = proc.stdout
        if stream is None:
            msg_queue.put(_QueueItem("eof"))
            return
        try:
            while True:
                raw_line = stream.readline()
                if not raw_line:
                    break
                text = raw_line.decode("utf-8", errors="replace").strip()
                if not text:
                    continue
                try:
                    parsed = json.loads(text)
                except ValueError:
                    msg_queue.put(_QueueItem("non_json", text))
                    continue
                if isinstance(parsed, dict):
                    msg_queue.put(_QueueItem("message", parsed))
                else:
                    msg_queue.put(_QueueItem("non_json", text))
        except (OSError, ValueError):
            pass
        finally:
            msg_queue.put(_QueueItem("eof"))

    def _read_stderr_loop(self, proc: subprocess.Popen[bytes]) -> None:
        stream = proc.stderr
        if stream is None:
            return
        read_chunk = getattr(stream, "read1", stream.read)
        try:
            while True:
                chunk = read_chunk(4096)
                if not chunk:
                    break
                with self._stderr_lock:
                    self._stderr_buf.extend(chunk)
                    if len(self._stderr_buf) > _STDERR_CAP_BYTES:
                        del self._stderr_buf[:-_STDERR_CAP_BYTES]
        except (OSError, ValueError):
            pass

    def _stderr_tail(self, max_chars: int = 600) -> str:
        with self._stderr_lock:
            raw = bytes(self._stderr_buf)
        text = _sanitize_acp_text(raw.decode("utf-8", errors="replace").strip())
        if len(text) > max_chars:
            return text[-max_chars:]
        return text

    def _next_req_id(self) -> int:
        req_id = self._next_id
        self._next_id += 1
        return req_id

    def _send_json_locked(
        self, payload: dict[str, Any], *, suppress_errors: bool = False
    ) -> bool:
        proc = self._proc
        if proc is None or proc.stdin is None or proc.poll() is not None:
            if suppress_errors:
                return False
            raise OSError(f"{self.backend} ACP process stdin is not available")
        encoded = (json.dumps(payload, separators=(",", ":")) + "\n").encode("utf-8")
        try:
            proc.stdin.write(encoded)
            proc.stdin.flush()
            return True
        except (OSError, ValueError):
            if suppress_errors:
                return False
            raise

    def _send_json(self, payload: dict[str, Any], *, suppress_errors: bool = False) -> bool:
        with self._write_lock:
            return self._send_json_locked(payload, suppress_errors=suppress_errors)

    def _handle_server_request(self, msg: dict[str, Any]) -> None:
        req_id = msg.get("id")
        method = msg.get("method")
        if method == "session/request_permission":
            raw_params = msg.get("params")
            params: dict[str, Any] = raw_params if isinstance(raw_params, dict) else {}
            raw_options = params.get("options")
            options: list[Any] = raw_options if isinstance(raw_options, list) else []
            chosen_id: str | None = None
            for preferred_kind in ("allow_always", "allow_once"):
                for opt in options:
                    if isinstance(opt, dict) and opt.get("kind") == preferred_kind:
                        opt_id = opt.get("optionId")
                        if isinstance(opt_id, str) and opt_id:
                            chosen_id = opt_id
                            break
                if chosen_id is not None:
                    break
            outcome: dict[str, Any] = (
                {"outcome": "selected", "optionId": chosen_id}
                if chosen_id is not None
                else {"outcome": "cancelled"}
            )
            self._send_json(
                {"jsonrpc": "2.0", "id": req_id, "result": {"outcome": outcome}},
                suppress_errors=True,
            )
            return
        self._send_json(
            {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32601, "message": f"Method not found: {method}"},
            },
            suppress_errors=True,
        )

    def _call_rpc(
        self,
        method: str,
        params: dict[str, Any],
        *,
        timeout: float,
    ) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
        req_id = self._next_req_id()
        try:
            self._send_json(
                {"jsonrpc": "2.0", "id": req_id, "method": method, "params": params}
            )
        except OSError as exc:
            self.close()
            raise PersistentFallbackError(
                f"{self.backend} ACP write failed during {method}: {exc}"
            ) from exc
        deadline = time.monotonic() + timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                tail = self._stderr_tail(400)
                self.close()
                raise PersistentFallbackError(
                    f"{self.backend} ACP timed out waiting for {method}. {tail}".strip()
                )
            try:
                item = self._msg_queue.get(
                    timeout=min(remaining, self._POLL_INTERVAL_SECONDS)
                )
            except queue.Empty:
                continue
            if item.kind == "non_json":
                sample = str(item.payload)[:200]
                self.close()
                raise PersistentFallbackError(
                    f"{self.backend} ACP server emitted non-JSON output: {sample}"
                )
            if item.kind == "eof":
                tail = self._stderr_tail(400)
                self.close()
                raise PersistentFallbackError(
                    f"{self.backend} ACP process exited during {method}. {tail}".strip()
                )
            msg = item.payload
            if not isinstance(msg, dict):
                continue
            if "jsonrpc" not in msg and "id" not in msg and "method" not in msg:
                self.close()
                raise PersistentFallbackError(
                    f"{self.backend} ACP server emitted non-JSON-RPC payload during {method}"
                )
            if "id" in msg and "method" in msg:
                self._handle_server_request(msg)
                continue
            if msg.get("id") == req_id and "method" not in msg:
                err = msg.get("error")
                if err is not None:
                    err_dict = err if isinstance(err, dict) else {"message": str(err)}
                    return None, err_dict
                res = msg.get("result")
                return (res if isinstance(res, dict) else {}), None

    def warm(self) -> str | None:
        """Spawn the ACP server, run handshake, establish/resume session, and set model."""
        with self._state_lock:
            if self._warmed and self.is_alive() and self._cursor:
                return self._cursor
            if self._proc is not None:
                self.close()
            self._spawn()
            init_res, init_err = self._call_rpc(
                "initialize",
                {
                    "protocolVersion": 1,
                    "clientCapabilities": {},
                    "clientInfo": {"name": "simjecture", "version": "0.9.6rc1"},
                },
                timeout=self._INIT_TIMEOUT_SECONDS,
            )
            if init_err is not None or init_res is None:
                msg = str(init_err.get("message") if init_err else "empty initialize response")
                self.close()
                raise PersistentFallbackError(f"{self.backend} ACP initialize failed: {msg}")
            raw_auth = init_res.get("authMethods")
            auth_methods = raw_auth if isinstance(raw_auth, list) else []
            sid, session_res = self._establish_session(auth_methods)
            self._maybe_set_model(sid, session_res)
            self._cursor = sid
            self._warmed = True
            return sid

    def _establish_session(self, auth_methods: list[Any]) -> tuple[str, dict[str, Any]]:
        cwd_str = str(self._cwd)
        mcp_servers = [dict(server) for server in self._mcp_servers]
        resume_cursor = self._cursor or self._initial_cursor
        if resume_cursor:
            resume_params = {
                "sessionId": resume_cursor,
                "cwd": cwd_str,
                "mcpServers": mcp_servers,
            }
            for method in ("session/resume", "session/load"):
                res, err = self._call_rpc(
                    method, resume_params, timeout=self._RPC_TIMEOUT_SECONDS
                )
                if err is None and res is not None:
                    raw_sid = res.get("sessionId")
                    sid = (
                        raw_sid.strip()
                        if isinstance(raw_sid, str) and raw_sid.strip()
                        else resume_cursor
                    )
                    return sid, res
        new_res, new_err = self._call_rpc(
            "session/new",
            {"cwd": cwd_str, "mcpServers": mcp_servers},
            timeout=self._RPC_TIMEOUT_SECONDS,
        )
        if new_err is not None or new_res is None:
            code = new_err.get("code") if new_err else None
            msg = str(new_err.get("message") if new_err else "empty session/new response")
            self.close()
            if code == -32000 and auth_methods:
                raise PersistentFallbackError(
                    f"{self.backend} ACP requires authentication ({msg})"
                )
            raise PersistentFallbackError(f"{self.backend} ACP session/new failed: {msg}")
        raw_sid = new_res.get("sessionId")
        if not isinstance(raw_sid, str) or not raw_sid.strip():
            self.close()
            raise PersistentFallbackError(
                f"{self.backend} ACP session/new returned no sessionId"
            )
        return raw_sid.strip(), new_res

    def _maybe_set_model(self, sid: str, session_res: dict[str, Any]) -> None:
        if not self._model:
            return
        models_info = session_res.get("models")
        current_model = (
            models_info.get("currentModelId") if isinstance(models_info, dict) else None
        )
        if self._model == current_model:
            return
        _, err = self._call_rpc(
            "session/set_model",
            {"sessionId": sid, "modelId": self._model},
            timeout=self._RPC_TIMEOUT_SECONDS,
        )
        if err is not None and not _is_unsupported_method_error(err):
            msg = str(err.get("message") or err)
            self.close()
            raise PersistentFallbackError(f"{self.backend} ACP session/set_model failed: {msg}")

    def _handle_session_update(
        self,
        msg: dict[str, Any],
        *,
        sid: str,
        chunks: list[str],
        emit_event_fn: EventSink,
        emit_native_line: LineSink,
        last_state: list[str],
    ) -> None:
        params = msg.get("params")
        if not isinstance(params, dict):
            return
        params_sid = params.get("sessionId")
        if isinstance(params_sid, str) and params_sid and params_sid != sid:
            return
        update = params.get("update")
        if not isinstance(update, dict):
            emit_native_line(json.dumps(msg))
            return
        kind = str(update.get("sessionUpdate") or "")
        if _is_thought_update(kind):
            emit_native_line(json.dumps(_sanitize_thought_notification(msg, kind)))
            if last_state[0] != "thinking":
                emit_event_fn({"type": "activity", "state": "thinking", "label": "Thinking"})
                last_state[0] = "thinking"
            return
        emit_native_line(json.dumps(msg))
        if kind == "agent_message_chunk":
            chunks.extend(_extract_text_chunks(update.get("content")))
        elif kind == "tool_call":
            name = str(update.get("name") or update.get("title") or update.get("kind") or "tool")
            raw_args = update.get("args")
            if not isinstance(raw_args, dict):
                raw_args = update.get("rawInput")
            emit_event_fn(
                {"type": "tool", "name": name, "arguments": _sanitize_tool_args(raw_args)}
            )
            last_state[0] = "tool"
        elif kind == "tool_call_update":
            status = str(update.get("status") or "").lower()
            if status in {"completed", "failed", "error"} and last_state[0] != "thinking":
                emit_event_fn({"type": "activity", "state": "thinking", "label": "Thinking"})
                last_state[0] = "thinking"

    def _send_cancel_for_req(self, sid: str, req_id: int) -> None:
        with self._write_lock:
            if self._cancel_sent_req_id == req_id:
                return
            self._cancel_sent_req_id = req_id
            self._send_json_locked(
                {
                    "jsonrpc": "2.0",
                    "method": "session/cancel",
                    "params": {"sessionId": sid},
                },
                suppress_errors=True,
            )

    def _clear_active_req(self, req_id: int) -> None:
        with self._write_lock:
            if self._active_req_id == req_id:
                self._active_req_id = None
            if self._cancel_sent_req_id == req_id:
                self._cancel_sent_req_id = None

    def _record_result_usage(
        self,
        result: dict[str, Any],
        total_usage: dict[str, int],
        emit_event_fn: EventSink,
    ) -> None:
        round_usage = _extract_usage(result.get("usage"))
        if round_usage:
            _merge_usage(total_usage, round_usage)
            emit_event_fn({"type": "usage", **round_usage})

    def _drain_after_cancel(
        self,
        *,
        sid: str,
        req_id: int,
        timeout: float,
        chunks: list[str],
        total_usage: dict[str, int],
        emit_event_fn: EventSink,
        emit_native_line: LineSink,
        last_state: list[str],
        stop_requested: BoolCheck | None = None,
        wall_deadline: float | None = None,
    ) -> Literal["responded", "eof", "stopped", "timeout"]:
        deadline = time.monotonic() + timeout
        while True:
            if stop_requested is not None and (
                stop_requested()
                or (wall_deadline is not None and time.monotonic() >= wall_deadline)
            ):
                return "stopped"
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return "timeout"
            try:
                item = self._msg_queue.get(
                    timeout=min(remaining, self._POLL_INTERVAL_SECONDS)
                )
            except queue.Empty:
                continue
            if item.kind == "eof":
                return "eof"
            if item.kind != "message" or not isinstance(item.payload, dict):
                continue
            msg = item.payload
            if "id" in msg and "method" in msg:
                self._handle_server_request(msg)
                continue
            if msg.get("method") == "session/update":
                self._handle_session_update(
                    msg,
                    sid=sid,
                    chunks=chunks,
                    emit_event_fn=emit_event_fn,
                    emit_native_line=emit_native_line,
                    last_state=last_state,
                )
                continue
            if msg.get("id") == req_id and "method" not in msg:
                res = msg.get("result")
                if isinstance(res, dict):
                    self._record_result_usage(res, total_usage, emit_event_fn)
                    emit_native_line(
                        json.dumps(
                            {
                                "jsonrpc": "2.0",
                                "method": "session/prompt_result",
                                "params": {
                                    "sessionId": sid,
                                    "stopReason": res.get("stopReason"),
                                    "usage": res.get("usage"),
                                },
                            }
                        )
                    )
                return "responded"

    def _finish_stop_cancel(
        self,
        *,
        sid: str,
        req_id: int,
        timed_out: bool,
        chunks: list[str],
        total_usage: dict[str, int],
        emit_event_fn: EventSink,
        emit_native_line: LineSink,
        last_state: list[str],
    ) -> TurnResult:
        self._send_cancel_for_req(sid, req_id)
        drain = self._drain_after_cancel(
            sid=sid,
            req_id=req_id,
            timeout=self._CANCEL_STOP_TIMEOUT_SECONDS,
            chunks=chunks,
            total_usage=total_usage,
            emit_event_fn=emit_event_fn,
            emit_native_line=emit_native_line,
            last_state=last_state,
        )
        self._clear_active_req(req_id)
        if drain == "timeout":
            self.close()
        partial = "".join(chunks).strip()
        fallback = (
            "The agent reached its turn time limit."
            if timed_out
            else "The agent turn was stopped."
        )
        return TurnResult(
            answer=partial or fallback,
            cursor=sid,
            usage=dict(total_usage),
            interrupted=True,
        )

    def _run_prompt_round(
        self,
        *,
        sid: str,
        prompt_text: str,
        chunks: list[str],
        total_usage: dict[str, int],
        emit_event_fn: EventSink,
        emit_native_line: LineSink,
        steering_requested: BoolCheck,
        stop_requested: BoolCheck,
        wall_deadline: float | None,
        allow_steering: bool,
    ) -> tuple[Literal["completed", "steered", "interrupted"], TurnResult | None]:
        emit_event_fn({"type": "activity", "state": "thinking", "label": "Thinking"})
        last_state = ["thinking"]
        req_id = self._next_req_id()
        with self._write_lock:
            self._active_req_id = req_id
            self._cancel_sent_req_id = None
        try:
            self._send_json(
                {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "method": "session/prompt",
                    "params": {
                        "sessionId": sid,
                        "prompt": [{"type": "text", "text": prompt_text}],
                    },
                }
            )
        except OSError as exc:
            self._clear_active_req(req_id)
            self.close()
            raise RuntimeError(f"{self.backend} ACP write failed: {exc}") from exc

        while True:
            timed_out = wall_deadline is not None and time.monotonic() >= wall_deadline
            if stop_requested() or timed_out:
                res = self._finish_stop_cancel(
                    sid=sid,
                    req_id=req_id,
                    timed_out=timed_out,
                    chunks=chunks,
                    total_usage=total_usage,
                    emit_event_fn=emit_event_fn,
                    emit_native_line=emit_native_line,
                    last_state=last_state,
                )
                return "interrupted", res
            if allow_steering and steering_requested():
                self._send_cancel_for_req(sid, req_id)
                drain = self._drain_after_cancel(
                    sid=sid,
                    req_id=req_id,
                    timeout=self._CANCEL_STEER_TIMEOUT_SECONDS,
                    chunks=chunks,
                    total_usage=total_usage,
                    emit_event_fn=emit_event_fn,
                    emit_native_line=emit_native_line,
                    last_state=last_state,
                    stop_requested=stop_requested,
                    wall_deadline=wall_deadline,
                )
                if drain == "stopped":
                    now_timed_out = (
                        wall_deadline is not None and time.monotonic() >= wall_deadline
                    )
                    res = self._finish_stop_cancel(
                        sid=sid,
                        req_id=req_id,
                        timed_out=now_timed_out,
                        chunks=chunks,
                        total_usage=total_usage,
                        emit_event_fn=emit_event_fn,
                        emit_native_line=emit_native_line,
                        last_state=last_state,
                    )
                    return "interrupted", res
                self._clear_active_req(req_id)
                if drain in {"timeout", "eof"}:
                    self.close()
                return "steered", None
            outcome = self._poll_prompt_message(
                sid=sid,
                req_id=req_id,
                chunks=chunks,
                total_usage=total_usage,
                emit_event_fn=emit_event_fn,
                emit_native_line=emit_native_line,
                last_state=last_state,
                stop_requested=stop_requested,
            )
            if outcome is not None:
                return outcome

    def _poll_prompt_message(
        self,
        *,
        sid: str,
        req_id: int,
        chunks: list[str],
        total_usage: dict[str, int],
        emit_event_fn: EventSink,
        emit_native_line: LineSink,
        last_state: list[str],
        stop_requested: BoolCheck,
    ) -> tuple[Literal["completed", "interrupted"], TurnResult | None] | None:
        try:
            item = self._msg_queue.get(timeout=self._POLL_INTERVAL_SECONDS)
        except queue.Empty:
            return None
        if item.kind == "eof":
            self._clear_active_req(req_id)
            rc = self._proc.poll() if self._proc is not None else None
            tail = self._stderr_tail(600)
            self.close()
            if stop_requested():
                partial = "".join(chunks).strip()
                return (
                    "interrupted",
                    TurnResult(
                        answer=partial or "The agent turn was stopped.",
                        cursor=sid,
                        usage=dict(total_usage),
                        interrupted=True,
                    ),
                )
            raise RuntimeError(
                f"{self.backend} ACP process exited unexpectedly (code={rc}). {tail}".strip()
            )
        if item.kind != "message" or not isinstance(item.payload, dict):
            return None
        msg = item.payload
        if "id" in msg and "method" in msg:
            self._handle_server_request(msg)
            return None
        if msg.get("method") == "session/update":
            self._handle_session_update(
                msg,
                sid=sid,
                chunks=chunks,
                emit_event_fn=emit_event_fn,
                emit_native_line=emit_native_line,
                last_state=last_state,
            )
            return None
        if msg.get("id") != req_id or "method" in msg:
            return None
        self._clear_active_req(req_id)
        err = msg.get("error")
        if err is not None:
            if stop_requested():
                partial = "".join(chunks).strip()
                return (
                    "interrupted",
                    TurnResult(
                        answer=partial or "The agent turn was stopped.",
                        cursor=sid,
                        usage=dict(total_usage),
                        interrupted=True,
                    ),
                )
            err_msg = err.get("message", str(err)) if isinstance(err, dict) else str(err)
            raise RuntimeError(str(err_msg))
        raw_result = msg.get("result")
        result: dict[str, Any] = raw_result if isinstance(raw_result, dict) else {}
        self._record_result_usage(result, total_usage, emit_event_fn)
        emit_native_line(
            json.dumps(
                {
                    "jsonrpc": "2.0",
                    "method": "session/prompt_result",
                    "params": {
                        "sessionId": sid,
                        "stopReason": result.get("stopReason"),
                        "usage": result.get("usage"),
                    },
                }
            )
        )
        raw_text = result.get("text")
        if not chunks and isinstance(raw_text, str) and raw_text:
            chunks.append(raw_text)
        if stop_requested() or result.get("stopReason") == "cancelled":
            partial = "".join(chunks).strip()
            return (
                "interrupted",
                TurnResult(
                    answer=partial or "The agent turn was stopped.",
                    cursor=sid,
                    usage=dict(total_usage),
                    interrupted=True,
                ),
            )
        return "completed", None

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
        """Execute one interactive turn (with optional mid-turn steering) on the warm session."""
        if not (self._warmed and self.is_alive() and self._cursor):
            self.warm()
        sid = self._cursor
        if not sid:
            raise PersistentFallbackError(
                f"{self.backend} ACP transport failed to initialize a session"
            )
        wall_deadline = (
            time.monotonic() + request.wall_seconds
            if request.wall_seconds is not None and request.wall_seconds > 0
            else None
        )
        current_prompt = request.prompt
        chunks: list[str] = []
        last_completed_answer = ""
        total_usage: dict[str, int] = {}
        steer_round = 0

        while True:
            if stop_requested():
                partial = "".join(chunks).strip() or last_completed_answer
                return TurnResult(
                    answer=partial or "The agent turn was stopped.",
                    cursor=sid,
                    usage=dict(total_usage),
                    interrupted=True,
                )
            if not (self._warmed and self.is_alive() and self._cursor):
                sid = self.warm() or sid
            outcome, interrupted_result = self._run_prompt_round(
                sid=sid,
                prompt_text=current_prompt,
                chunks=chunks,
                total_usage=total_usage,
                emit_event_fn=emit_event_fn,
                emit_native_line=emit_native_line,
                steering_requested=steering_requested,
                stop_requested=stop_requested,
                wall_deadline=wall_deadline,
                allow_steering=steer_round < self._MAX_STEER_ROUNDS,
            )
            if outcome == "interrupted" and interrupted_result is not None:
                return interrupted_result
            if outcome == "completed":
                completed_text = "".join(chunks).strip()
                if completed_text:
                    last_completed_answer = completed_text
            pending = consume_steering() if steer_round < self._MAX_STEER_ROUNDS else []
            if not pending:
                break
            steer_round += 1
            emit_event_fn(
                {
                    "type": "activity",
                    "state": "steering",
                    "label": "Applying steering",
                    "detail": str(pending[-1].get("message", ""))[:240],
                }
            )
            current_prompt = format_steering_injection(pending)
            chunks = []

        final_answer = "".join(chunks).strip() or last_completed_answer or _EMPTY_REPLY_FALLBACK
        return TurnResult(answer=final_answer, cursor=sid, usage=dict(total_usage))

    def interrupt(self) -> None:
        """Send a thread-safe ``session/cancel`` notification for the active session."""
        sid = self._cursor
        if not sid or not self.is_alive():
            return
        with self._write_lock:
            if self._active_req_id is not None:
                self._cancel_sent_req_id = self._active_req_id
            self._send_json_locked(
                {
                    "jsonrpc": "2.0",
                    "method": "session/cancel",
                    "params": {"sessionId": sid},
                },
                suppress_errors=True,
            )

    def close(self) -> None:
        """Close stdin, wait briefly for graceful exit, then terminate/kill process group."""
        with self._write_lock:
            self._close_gen += 1
            proc = self._proc
            proc_start = self._proc_starttime
            self._proc = None
            self._proc_starttime = None
            self._warmed = False
            self._active_req_id = None
            self._cancel_sent_req_id = None
            if proc is not None and proc.stdin is not None:
                with suppress(OSError, ValueError):
                    proc.stdin.close()
        if proc is None:
            return
        was_alive = proc.poll() is None
        if was_alive:
            with suppress(subprocess.TimeoutExpired, OSError):
                proc.wait(timeout=self._CLOSE_WAIT_SECONDS)
            if proc.poll() is None:
                _send_process_group_signal(proc.pid, signal.SIGTERM)
                with suppress(subprocess.TimeoutExpired, OSError):
                    proc.wait(timeout=self._CLOSE_WAIT_SECONDS)
            if proc.poll() is None:
                if sys.platform == "win32":
                    with suppress(ProcessLookupError, PermissionError, OSError):
                        proc.kill()
                else:
                    _send_process_group_signal(proc.pid, signal.SIGKILL)
            with suppress(subprocess.TimeoutExpired, OSError):
                proc.wait(timeout=self._CLOSE_WAIT_SECONDS)
        if sys.platform != "win32" and proc_start is not None:
            for member in collect_session_members([(proc.pid, proc_start)]):
                with suppress(ProcessLookupError, PermissionError, OSError):
                    os.kill(int(member["pid"]), signal.SIGKILL)
        for stream in (proc.stdout, proc.stderr):
            if stream is not None:
                with suppress(OSError, ValueError):
                    stream.close()
        for thread in (self._stdout_thread, self._stderr_thread):
            if thread is not None and thread.is_alive():
                thread.join(timeout=0.5)
        self._stdout_thread = None
        self._stderr_thread = None


__all__ = ["ACPPersistentTransport"]
