"""Persistent Codex app-server (JSON-RPC 2.0 over stdio) transport for codex and codex-glm."""

from __future__ import annotations

import contextlib
import json
import os
import queue
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
import tomllib
from collections import deque
from pathlib import Path
from typing import IO, Any

from ..process_identity import is_self_or_own_session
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

_INIT_TIMEOUT_SECONDS = 15.0
_THREAD_TIMEOUT_SECONDS = 15.0
_POLL_INTERVAL_SECONDS = 0.15
_INTERRUPT_WAIT_SECONDS = 3.0
_STEER_ACK_WAIT_SECONDS = 0.5
_CLOSE_WAIT_SECONDS = 1.0
_MAX_STDERR_BYTES = 16384
_MAX_STEER_ROUNDS = 24
_WRAPPER_SNIPPET_BYTES = 4096

_EMPTY_REPLY_MESSAGE = (
    "The agent finished without a text reply. Check your conversation files for saved output."
)
_STOPPED_MESSAGE = "The agent turn was stopped."
_TIMEOUT_MESSAGE = "The agent turn reached its time limit."

_SECRET_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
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


class _JsonRpcError(RuntimeError):
    def __init__(self, error: Any) -> None:
        if isinstance(error, dict):
            code = error.get("code")
            message = str(error.get("message") or error)
            super().__init__(f"JSON-RPC error {code}: {message}" if code is not None else message)
            self.code: Any = code
            self.raw_message: str = message
        else:
            super().__init__(str(error))
            self.code = None
            self.raw_message = str(error)


class _NonJsonOutputError(RuntimeError):
    """Raised when the child emits non-JSON output during protocol startup."""


class _TransportEOFError(RuntimeError):
    """Raised when the child process closes stdout unexpectedly."""


def _sanitize_error_text(text: str, config: dict[str, Any] | None = None) -> str:
    cleaned = text
    if config:
        api_key = config.get("api_key")
        if isinstance(api_key, str) and api_key:
            cleaned = cleaned.replace(api_key, "[redacted]")
    for pattern, replacement in _SECRET_PATTERNS:
        cleaned = pattern.sub(replacement, cleaned)
    return cleaned[:1500]


def _sanitize_item(item: Any) -> Any:
    if isinstance(item, dict) and item.get("type") == "reasoning":
        sanitized: dict[str, Any] = {"type": "reasoning"}
        if "id" in item:
            sanitized["id"] = item["id"]
        return sanitized
    return item


def _sanitize_notification(msg: dict[str, Any]) -> dict[str, Any]:
    """Strip hidden reasoning text before writing notifications to public native logs."""
    method = msg.get("method")
    params = msg.get("params")
    if not isinstance(method, str) or not isinstance(params, dict):
        return msg
    if method.startswith("item/reasoning/"):
        safe_params = {
            key: params[key]
            for key in ("threadId", "turnId", "itemId", "summaryIndex", "contentIndex")
            if key in params
        }
        return {**msg, "params": safe_params}
    if method in {"item/started", "item/completed"}:
        item = params.get("item")
        if isinstance(item, dict) and item.get("type") == "reasoning":
            return {**msg, "params": {**params, "item": _sanitize_item(item)}}
    if method == "turn/completed":
        turn = params.get("turn")
        if isinstance(turn, dict) and isinstance(turn.get("items"), list):
            has_reasoning = any(
                isinstance(entry, dict) and entry.get("type") == "reasoning"
                for entry in turn["items"]
            )
            if has_reasoning:
                safe_items = [_sanitize_item(entry) for entry in turn["items"]]
                return {**msg, "params": {**params, "turn": {**turn, "items": safe_items}}}
    return msg


def _read_glm_profile_config() -> tuple[str | None, str | None]:
    """Read only non-secret model_provider and model_catalog_json from glm.config.toml."""
    codex_home = Path(os.environ.get("CODEX_HOME") or (Path.home() / ".codex"))
    config_path = codex_home / "glm.config.toml"
    try:
        if not config_path.is_file():
            return None, None
        raw = config_path.read_text(encoding="utf-8")
        data = tomllib.loads(raw)
    except (OSError, tomllib.TOMLDecodeError, UnicodeDecodeError):
        return None, None
    provider = data.get("model_provider")
    catalog = data.get("model_catalog_json")
    clean_provider = provider.strip() if isinstance(provider, str) and provider.strip() else None
    clean_catalog = catalog.strip() if isinstance(catalog, str) and catalog.strip() else None
    return clean_provider, clean_catalog


def _read_wrapper_snippet(path: str) -> str:
    try:
        candidate = Path(path)
        if not candidate.is_file():
            return ""
        with candidate.open("rb") as stream:
            chunk = stream.read(_WRAPPER_SNIPPET_BYTES)
        return chunk.decode("utf-8", errors="ignore")
    except OSError:
        return ""


def _resolve_app_server_command(
    backend: str, executable: str | None = None
) -> tuple[list[str], str | None]:
    """Resolve the stdio app-server launch command and optional modelProvider."""
    if backend == "codex":
        return [executable or "codex", "app-server", "--stdio"], None
    if backend != "codex-glm":
        raise PersistentFallbackError(f"Unsupported backend for CodexAppServerTransport: {backend}")

    target = executable or "codex-glm"
    resolved = shutil.which(target)
    if resolved is None and executable is not None and Path(executable).is_file():
        resolved = executable
    if resolved is None:
        raise PersistentFallbackError(f"Unable to locate {target} for codex-glm app-server")

    snippet = _read_wrapper_snippet(resolved)
    wraps_glm = (
        "--profile glm" in snippet
        or "--profile=glm" in snippet
        or ("direct-cn" in snippet and "codex" in snippet)
    )
    if wraps_glm:
        provider, catalog = _read_glm_profile_config()
        if not provider:
            raise PersistentFallbackError("codex-glm glm.config.toml is missing model_provider")
        codex_bin = shutil.which("codex")
        if not codex_bin:
            raise PersistentFallbackError("codex-glm app-server requires codex on PATH")
        if "direct-cn" in snippet:
            if not shutil.which("direct-cn"):
                raise PersistentFallbackError("codex-glm app-server requires direct-cn on PATH")
            cmd = ["direct-cn", codex_bin, "app-server"]
        else:
            cmd = [codex_bin, "app-server"]
        cmd += ["-c", f"model_provider={json.dumps(provider)}"]
        if catalog:
            cmd += ["-c", f"model_catalog_json={json.dumps(catalog)}"]
        cmd.append("--stdio")
        return cmd, provider

    if executable is not None and executable != "codex-glm":
        return [executable, "app-server", "--stdio"], None
    raise PersistentFallbackError("codex-glm wrapper does not expose a supported app-server target")


def _extract_turn_id(payload: Any) -> str | None:
    if not isinstance(payload, dict):
        return None
    turn = payload.get("turn")
    if isinstance(turn, dict):
        turn_id = turn.get("id")
        if isinstance(turn_id, str) and turn_id:
            return turn_id
    turn_id = payload.get("turnId")
    if isinstance(turn_id, str) and turn_id:
        return turn_id
    return None


def _extract_usage(last: Any) -> dict[str, int]:
    if not isinstance(last, dict):
        return {}
    mapping = (
        ("inputTokens", "input_tokens"),
        ("cachedInputTokens", "cached_input_tokens"),
        ("outputTokens", "output_tokens"),
        ("reasoningOutputTokens", "reasoning_output_tokens"),
    )
    usage: dict[str, int] = {}
    for src, dst in mapping:
        val = last.get(src)
        if isinstance(val, int) and not isinstance(val, bool) and val >= 0:
            usage[dst] = val
    return usage


def _merge_usage(total: dict[str, int], addition: dict[str, int]) -> None:
    for key, val in addition.items():
        total[key] = total.get(key, 0) + val


def _extract_agent_message_from_items(items: Any) -> str:
    if not isinstance(items, list):
        return ""
    last_text = ""
    for item in items:
        if isinstance(item, dict) and item.get("type") == "agentMessage":
            text = item.get("text")
            if isinstance(text, str) and text.strip():
                last_text = text.strip()
    return last_text


class CodexAppServerTransport:
    """Persistent JSON-RPC 2.0 stdio transport for ``codex`` and ``codex-glm`` app-server."""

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
        mcp_servers: tuple[MCPServerSpec, ...] = (),
    ) -> None:
        self.backend: str = backend
        self._cwd: Path = Path(cwd)
        self._model: str = model
        self._reasoning_effort: str = reasoning_effort
        self._executable: str | None = executable
        self._extra_dirs: tuple[str, ...] = tuple(extra_dirs)
        self._initial_cursor: str | None = initial_cursor
        self._mcp_servers: tuple[MCPServerSpec, ...] = tuple(mcp_servers)
        self._cursor: str | None = None
        self._model_provider: str | None = None

        self._lock = threading.RLock()
        self._proc: subprocess.Popen[str] | None = None
        self._close_gen: int = 0
        self._msg_queue: queue.Queue[dict[str, Any] | None] = queue.Queue()
        self._stdout_thread: threading.Thread | None = None
        self._stderr_thread: threading.Thread | None = None
        self._stderr_lock = threading.Lock()
        self._stderr_chunks: deque[str] = deque()
        self._stderr_bytes: int = 0
        self._req_seq: int = 0
        self._active_turn_id: str | None = None
        self._interrupted_turn_id: str | None = None

    @property
    def pid(self) -> int | None:
        with self._lock:
            if self._proc is not None and self._proc.poll() is None:
                return self._proc.pid
            return None

    @property
    def cursor(self) -> str | None:
        return self._cursor

    def is_alive(self) -> bool:
        with self._lock:
            return self._proc is not None and self._proc.poll() is None

    def _set_active_turn_id(self, turn_id: str | None) -> None:
        with self._lock:
            self._active_turn_id = turn_id
            if turn_id is None:
                self._interrupted_turn_id = None

    def _next_id_locked(self) -> int:
        self._req_seq += 1
        return self._req_seq

    def _stdout_reader(
        self, stream: IO[str], msg_queue: queue.Queue[dict[str, Any] | None]
    ) -> None:
        try:
            for raw_line in stream:
                line = raw_line.strip()
                if not line:
                    continue
                try:
                    parsed = json.loads(line)
                except ValueError:
                    msg_queue.put({"__non_json__": line[:200]})
                    continue
                if isinstance(parsed, dict):
                    msg_queue.put(parsed)
                else:
                    msg_queue.put({"__non_json__": line[:200]})
        except (OSError, ValueError):
            pass
        finally:
            msg_queue.put(None)

    def _stderr_reader(self, stream: IO[str]) -> None:
        try:
            for chunk in stream:
                if not chunk:
                    continue
                chunk_bytes = len(chunk.encode("utf-8", errors="replace"))
                with self._stderr_lock:
                    self._stderr_chunks.append(chunk)
                    self._stderr_bytes += chunk_bytes
                    while self._stderr_bytes > _MAX_STDERR_BYTES and len(self._stderr_chunks) > 1:
                        removed = self._stderr_chunks.popleft()
                        self._stderr_bytes -= len(removed.encode("utf-8", errors="replace"))
        except (OSError, ValueError):
            pass


    def _stderr_tail(self, config: dict[str, Any] | None = None) -> str:
        with self._stderr_lock:
            raw = "".join(self._stderr_chunks)
        if not raw:
            return ""
        return _sanitize_error_text(raw[-2000:].strip(), config)

    def _write_json_locked(self, payload: dict[str, Any]) -> None:
        proc = self._proc
        if proc is None or proc.stdin is None or proc.poll() is not None:
            raise _TransportEOFError(f"{self.backend} app-server process is not running")
        try:
            proc.stdin.write(json.dumps(payload, separators=(",", ":")) + "\n")
            proc.stdin.flush()
        except (BrokenPipeError, OSError, ValueError) as exc:
            raise _TransportEOFError(f"{self.backend} app-server stdin closed") from exc

    def _send_request(self, method: str, params: dict[str, Any]) -> int:
        with self._lock:
            req_id = self._next_id_locked()
            self._write_json_locked(
                {"jsonrpc": "2.0", "id": req_id, "method": method, "params": params}
            )
            return req_id

    def _send_notification(self, method: str, params: dict[str, Any] | None = None) -> None:
        payload: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            payload["params"] = params
        with self._lock:
            self._write_json_locked(payload)

    def _reply_unsupported_server_request(self, req_id: Any) -> None:
        with self._lock, contextlib.suppress(_TransportEOFError, OSError, ValueError):
            self._write_json_locked(
                {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {
                        "code": -32601,
                        "message": "Client does not support interactive server requests",
                    },
                }
            )

    def _rpc_call(
        self,
        method: str,
        params: dict[str, Any],
        *,
        timeout: float,
        reject_non_json: bool = False,
    ) -> Any:
        req_id = self._send_request(method, params)
        deadline = time.monotonic() + timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(f"{self.backend} app-server timed out waiting for {method}")
            try:
                msg = self._msg_queue.get(timeout=min(_POLL_INTERVAL_SECONDS, remaining))
            except queue.Empty:
                continue
            if msg is None:
                tail = self._stderr_tail()
                suffix = f": {tail}" if tail else ""
                raise _TransportEOFError(
                    f"{self.backend} app-server exited during {method}{suffix}"
                )
            if "__non_json__" in msg:
                if reject_non_json:
                    raise _NonJsonOutputError(
                        f"{self.backend} app-server emitted non-JSON output during {method}"
                    )
                continue
            if (
                reject_non_json
                and "jsonrpc" not in msg
                and "id" not in msg
                and "method" not in msg
            ):
                raise _NonJsonOutputError(
                    f"{self.backend} app-server emitted non-JSON-RPC output during {method}"
                )
            if "id" in msg and "method" in msg:
                self._reply_unsupported_server_request(msg["id"])
                continue
            if "id" in msg and "method" not in msg and msg["id"] == req_id:
                if "error" in msg:
                    raise _JsonRpcError(msg["error"])
                return msg.get("result")

    def warm(self) -> str | None:
        """Start the Codex app-server subprocess, complete handshake, and attach a thread."""
        if self.is_alive() and self._cursor:
            return self._cursor
        resume_cursor = self._cursor or self._initial_cursor
        if self._proc is not None:
            self.close()
        with self._lock:
            gen = self._close_gen

        cmd, model_provider = _resolve_app_server_command(self.backend, self._executable)
        if self._mcp_servers:
            mcp_flags: list[str] = []
            for spec in self._mcp_servers:
                key_name = re.sub(r"[^A-Za-z0-9_]+", "_", spec.name).strip("_") or "mcp"
                mcp_flags += ["-c", f"mcp_servers.{key_name}.command={json.dumps(spec.command)}"]
                if spec.name == "playwright":
                    # Allow time for the workspace prompt (180s), then the extension (60s).
                    mcp_flags += ["-c", f"mcp_servers.{key_name}.tool_timeout_sec=300"]
                if spec.args:
                    args_json = json.dumps(list(spec.args))
                    mcp_flags += ["-c", f"mcp_servers.{key_name}.args={args_json}"]
                for env_k, env_v in spec.env:
                    if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", env_k):
                        mcp_flags += [
                            "-c",
                            f"mcp_servers.{key_name}.env.{env_k}={json.dumps(env_v)}",
                        ]
            if cmd and cmd[-1] == "--stdio":
                cmd = [*cmd[:-1], *mcp_flags, "--stdio"]
            else:
                cmd = [*cmd, *mcp_flags]
        try:
            proc = subprocess.Popen(
                cmd,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                cwd=str(self._cwd),
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                start_new_session=True,
            )
        except OSError as exc:
            raise PersistentFallbackError(
                f"Failed to start {self.backend} app-server: {_sanitize_error_text(str(exc))}"
            ) from exc

        if proc.stdin is None or proc.stdout is None or proc.stderr is None:
            with contextlib.suppress(OSError):
                proc.kill()
            raise PersistentFallbackError(f"{self.backend} app-server pipes unavailable")

        msg_queue: queue.Queue[dict[str, Any] | None] = queue.Queue()
        with self._lock:
            if self._close_gen != gen:
                self._proc = proc
                aborted = True
            else:
                self._proc = proc
                self._msg_queue = msg_queue
                self._req_seq = 0
                self._active_turn_id = None
                self._interrupted_turn_id = None
                self._model_provider = model_provider
                aborted = False
        if aborted:
            self.close()
            raise PersistentFallbackError(f"{self.backend} app-server closed during startup")
        with self._stderr_lock:
            self._stderr_chunks.clear()
            self._stderr_bytes = 0

        self._stdout_thread = threading.Thread(
            target=self._stdout_reader,
            args=(proc.stdout, msg_queue),
            name=f"{self.backend}-stdout",
            daemon=True,
        )
        self._stderr_thread = threading.Thread(
            target=self._stderr_reader,
            args=(proc.stderr,),
            name=f"{self.backend}-stderr",
            daemon=True,
        )
        self._stdout_thread.start()
        self._stderr_thread.start()

        try:
            self._rpc_call(
                "initialize",
                {"clientInfo": {"name": "simjecture", "version": "0.9.6rc1"}},
                timeout=_INIT_TIMEOUT_SECONDS,
                reject_non_json=True,
            )
            self._send_notification("initialized")
            thread_params: dict[str, Any] = {
                "cwd": str(self._cwd),
                "approvalPolicy": "never",
                "sandbox": "danger-full-access",
            }
            if self._model:
                thread_params["model"] = self._model
            if model_provider:
                thread_params["modelProvider"] = model_provider

            result: Any
            if resume_cursor:
                try:
                    result = self._rpc_call(
                        "thread/resume",
                        {"threadId": resume_cursor, **thread_params},
                        timeout=_THREAD_TIMEOUT_SECONDS,
                    )
                except _JsonRpcError:
                    result = self._rpc_call(
                        "thread/start",
                        thread_params,
                        timeout=_THREAD_TIMEOUT_SECONDS,
                    )
            else:
                result = self._rpc_call(
                    "thread/start",
                    thread_params,
                    timeout=_THREAD_TIMEOUT_SECONDS,
                )
        except (
            _JsonRpcError,
            _NonJsonOutputError,
            _TransportEOFError,
            TimeoutError,
            OSError,
        ) as exc:
            self.close()
            raise PersistentFallbackError(
                f"{self.backend} app-server startup failed: {_sanitize_error_text(str(exc))}"
            ) from exc

        thread_obj = result.get("thread") if isinstance(result, dict) else None
        thread_id = thread_obj.get("id") if isinstance(thread_obj, dict) else None
        if not isinstance(thread_id, str) or not thread_id:
            self.close()
            raise PersistentFallbackError(
                f"{self.backend} app-server did not return a valid thread id"
            )
        self._cursor = thread_id
        return thread_id

    def _drain_stale_messages(self) -> None:
        while True:
            try:
                msg = self._msg_queue.get_nowait()
            except queue.Empty:
                return
            if msg is None:
                self._msg_queue.put(None)
                return
            if "id" in msg and "method" in msg:
                self._reply_unsupported_server_request(msg["id"])

    def _send_turn_interrupt_once(self, thread_id: str, turn_id: str | None) -> bool:
        if not turn_id:
            return False
        with self._lock:
            if self._interrupted_turn_id == turn_id:
                return False
            self._interrupted_turn_id = turn_id
            req_id = self._next_id_locked()
            try:
                self._write_json_locked(
                    {
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "method": "turn/interrupt",
                        "params": {"threadId": thread_id, "turnId": turn_id},
                    }
                )
            except _TransportEOFError:
                return False
            return True

    def _emit_item_started(self, item: dict[str, Any], emit_event_fn: EventSink) -> None:
        item_type = item.get("type")
        if item_type == "commandExecution":
            command = str(item.get("command") or "")[:300]
            emit_event_fn(
                {"type": "tool", "name": "command_execution", "arguments": {"command": command}}
            )
            emit_event_fn(
                {
                    "type": "activity",
                    "state": "running_command",
                    "label": "Running command",
                    "detail": command,
                }
            )
        elif item_type == "fileChange":
            emit_event_fn({"type": "activity", "state": "working", "label": "Editing files"})
        elif item_type == "webSearch":
            emit_event_fn({"type": "activity", "state": "working", "label": "Searching"})
        elif item_type == "mcpToolCall":
            tool_name = str(item.get("tool") or "mcp_tool_call")
            emit_event_fn({"type": "tool", "name": tool_name, "arguments": {}})
        elif item_type == "reasoning":
            emit_event_fn({"type": "activity", "state": "thinking", "label": "Thinking"})

    def _drain_pending_steer_acks(
        self,
        pending_steers: dict[int, str],
        queued_followups: list[str],
    ) -> None:
        if not pending_steers:
            return
        ack_deadline = time.monotonic() + _STEER_ACK_WAIT_SECONDS
        while pending_steers:
            remaining = ack_deadline - time.monotonic()
            if remaining <= 0:
                break
            try:
                msg = self._msg_queue.get(timeout=min(_POLL_INTERVAL_SECONDS, remaining))
            except queue.Empty:
                continue
            if msg is None:
                self._msg_queue.put(None)
                break
            if "id" in msg and "method" in msg:
                self._reply_unsupported_server_request(msg["id"])
                continue
            if "id" in msg and "method" not in msg and msg["id"] in pending_steers:
                steer_text = pending_steers.pop(msg["id"])
                if "error" in msg:
                    queued_followups.append(steer_text)
        for steer_text in pending_steers.values():
            queued_followups.append(steer_text)
        pending_steers.clear()

    def _apply_notification(
        self,
        msg: dict[str, Any],
        state: dict[str, Any],
        *,
        request_config: dict[str, Any],
        emit_event_fn: EventSink,
        emit_native_line: LineSink,
    ) -> dict[str, Any] | None:
        """Process one JSON-RPC notification; return turn payload if turn/completed matched."""
        sanitized = _sanitize_notification(msg)
        emit_native_line(json.dumps(sanitized))
        method = msg.get("method")
        params = msg.get("params")
        if not isinstance(method, str) or not isinstance(params, dict):
            return None
        tid = state["thread_id"]
        if params.get("threadId") and params.get("threadId") != tid:
            return None

        if method == "turn/started":
            turn_id = _extract_turn_id(params)
            if turn_id and state["active_turn_id"] is None:
                state["active_turn_id"] = turn_id
                self._set_active_turn_id(turn_id)
            return None

        if method == "item/agentMessage/delta":
            delta = params.get("delta")
            if isinstance(delta, str) and delta:
                state["uncompleted_deltas"].append(delta)
                state["all_deltas"].append(delta)
                if not state["responding_emitted"]:
                    state["responding_emitted"] = True
                    emit_event_fn(
                        {"type": "activity", "state": "responding", "label": "Writing a response"}
                    )
            return None

        if method == "item/started":
            item = params.get("item")
            if isinstance(item, dict):
                self._emit_item_started(item, emit_event_fn)
            return None

        if method.startswith("item/reasoning/"):
            if not state["thinking_emitted"]:
                state["thinking_emitted"] = True
                emit_event_fn({"type": "activity", "state": "thinking", "label": "Thinking"})
            return None

        if method == "item/completed":
            item = params.get("item")
            if isinstance(item, dict) and item.get("type") == "agentMessage":
                text = item.get("text")
                if isinstance(text, str) and text.strip():
                    state["last_completed_message"] = text
                    state["uncompleted_deltas"].clear()
            return None

        if method == "thread/tokenUsage/updated":
            token_usage = params.get("tokenUsage")
            last = token_usage.get("last") if isinstance(token_usage, dict) else None
            extracted = _extract_usage(last)
            if extracted:
                state["usage"] = extracted
            return None

        if method == "error":
            if not params.get("willRetry"):
                err_obj = params.get("error")
                raw_msg = err_obj.get("message") if isinstance(err_obj, dict) else str(err_obj)
                if raw_msg:
                    state["error_msg"] = _sanitize_error_text(str(raw_msg), request_config)
            return None

        if method == "turn/completed":
            turn_id = _extract_turn_id(params)
            active = state["active_turn_id"]
            if active and turn_id and turn_id != active:
                return None
            turn_obj = params.get("turn")
            return turn_obj if isinstance(turn_obj, dict) else {}

        return None


    def _compose_round_answer(
        self, state: dict[str, Any], turn_obj: dict[str, Any] | None = None
    ) -> str:
        uncompleted = "".join(state["uncompleted_deltas"]).strip()
        if uncompleted:
            return uncompleted
        completed = str(state["last_completed_message"]).strip()
        if completed:
            return completed
        all_deltas = "".join(state["all_deltas"]).strip()
        if all_deltas:
            return all_deltas
        if turn_obj is not None:
            return _extract_agent_message_from_items(turn_obj.get("items"))
        return ""

    def _await_interrupt_completion(
        self,
        state: dict[str, Any],
        *,
        request_config: dict[str, Any],
        emit_event_fn: EventSink,
        emit_native_line: LineSink,
    ) -> dict[str, Any] | None:
        tid: str = state["thread_id"]
        self._send_turn_interrupt_once(tid, state["active_turn_id"])
        wait_deadline = time.monotonic() + _INTERRUPT_WAIT_SECONDS
        completed_turn: dict[str, Any] | None = None
        while True:
            remaining = wait_deadline - time.monotonic()
            if remaining <= 0:
                break
            try:
                msg = self._msg_queue.get(timeout=min(_POLL_INTERVAL_SECONDS, remaining))
            except queue.Empty:
                continue
            if msg is None:
                break
            if "__non_json__" in msg:
                continue
            if "id" in msg and "method" in msg:
                self._reply_unsupported_server_request(msg["id"])
                continue
            if "id" in msg and "method" not in msg:
                if msg["id"] == state["pending_start_id"]:
                    state["pending_start_id"] = None
                    if "error" not in msg:
                        turn_id = _extract_turn_id(msg.get("result"))
                        if turn_id and state["active_turn_id"] is None:
                            state["active_turn_id"] = turn_id
                            self._set_active_turn_id(turn_id)
                            self._send_turn_interrupt_once(tid, turn_id)
                continue
            if "method" in msg:
                turn_obj = self._apply_notification(
                    msg,
                    state,
                    request_config=request_config,
                    emit_event_fn=emit_event_fn,
                    emit_native_line=emit_native_line,
                )
                if state["active_turn_id"]:
                    self._send_turn_interrupt_once(tid, state["active_turn_id"])
                if turn_obj is not None:
                    completed_turn = turn_obj
                    break
        self._set_active_turn_id(None)
        if completed_turn is None and self.is_alive():
            self.close()
        return completed_turn

    def _inject_mid_turn_steering(
        self,
        state: dict[str, Any],
        *,
        emit_event_fn: EventSink,
        consume_steering: SteeringConsumer,
    ) -> None:
        records = consume_steering()
        if not records:
            return
        formatted = format_steering_injection(records)
        emit_event_fn(
            {
                "type": "activity",
                "state": "steering",
                "label": "Applying steering",
                "detail": str(records[-1].get("message", ""))[:240],
            }
        )
        active_turn_id: str | None = state["active_turn_id"]
        if active_turn_id:
            try:
                steer_req_id = self._send_request(
                    "turn/steer",
                    {
                        "threadId": state["thread_id"],
                        "expectedTurnId": active_turn_id,
                        "input": [{"type": "text", "text": formatted}],
                    },
                )
                state["pending_steers"][steer_req_id] = formatted
            except _TransportEOFError:
                state["queued_followups"].append(formatted)
        else:
            state["queued_followups"].append(formatted)

    def _run_turn_round(
        self,
        thread_id: str,
        prompt_text: str,
        request: TurnRequest,
        *,
        deadline: float | None,
        emit_event_fn: EventSink,
        emit_native_line: LineSink,
        steering_requested: BoolCheck,
        consume_steering: SteeringConsumer,
        stop_requested: BoolCheck,
    ) -> tuple[str, dict[str, int], bool, list[str]]:
        emit_event_fn({"type": "activity", "state": "thinking", "label": "Thinking"})
        self._drain_stale_messages()

        turn_params: dict[str, Any] = {
            "threadId": thread_id,
            "input": [{"type": "text", "text": prompt_text}],
        }
        effective_model = request.model or self._model
        effective_effort = request.reasoning_effort or self._reasoning_effort
        if effective_model:
            turn_params["model"] = effective_model
        if effective_effort:
            turn_params["effort"] = effective_effort

        try:
            start_req_id = self._send_request("turn/start", turn_params)
        except _TransportEOFError as exc:
            raise RuntimeError(_sanitize_error_text(str(exc), request.config)) from exc

        state: dict[str, Any] = {
            "thread_id": thread_id,
            "pending_start_id": start_req_id,
            "active_turn_id": None,
            "uncompleted_deltas": [],
            "all_deltas": [],
            "last_completed_message": "",
            "usage": {},
            "error_msg": None,
            "responding_emitted": False,
            "thinking_emitted": True,
            "pending_steers": {},
            "queued_followups": [],
        }

        try:
            while True:
                timed_out = deadline is not None and time.monotonic() >= deadline
                if stop_requested() or timed_out:
                    completed_turn = self._await_interrupt_completion(
                        state,
                        request_config=request.config,
                        emit_event_fn=emit_event_fn,
                        emit_native_line=emit_native_line,
                    )
                    answer = self._compose_round_answer(state, completed_turn)
                    default_msg = _TIMEOUT_MESSAGE if timed_out else _STOPPED_MESSAGE
                    return answer or default_msg, dict(state["usage"]), True, []

                if (
                    state["active_turn_id"] is not None or state["pending_start_id"] is None
                ) and steering_requested():
                    self._inject_mid_turn_steering(
                        state,
                        emit_event_fn=emit_event_fn,
                        consume_steering=consume_steering,
                    )

                wait_timeout = _POLL_INTERVAL_SECONDS
                if deadline is not None:
                    wait_timeout = min(wait_timeout, max(0.01, deadline - time.monotonic()))
                try:
                    msg = self._msg_queue.get(timeout=wait_timeout)
                except queue.Empty:
                    continue

                if msg is None:
                    tail = self._stderr_tail(request.config)
                    suffix = f": {tail}" if tail else ""
                    raise RuntimeError(
                        f"{self.backend} app-server exited unexpectedly during turn{suffix}"
                    )
                if "__non_json__" in msg:
                    continue
                if "id" in msg and "method" in msg:
                    self._reply_unsupported_server_request(msg["id"])
                    continue
                if "id" in msg and "method" not in msg:
                    if msg["id"] == state["pending_start_id"]:
                        state["pending_start_id"] = None
                        if "error" in msg:
                            err_text = _sanitize_error_text(
                                str(_JsonRpcError(msg["error"])), request.config
                            )
                            raise RuntimeError(err_text)
                        turn_id = _extract_turn_id(msg.get("result"))
                        if turn_id and state["active_turn_id"] is None:
                            state["active_turn_id"] = turn_id
                            self._set_active_turn_id(turn_id)
                    elif msg["id"] in state["pending_steers"]:
                        steer_text = state["pending_steers"].pop(msg["id"])
                        if "error" in msg:
                            state["queued_followups"].append(steer_text)
                    continue
                if "method" in msg:
                    turn_obj = self._apply_notification(
                        msg,
                        state,
                        request_config=request.config,
                        emit_event_fn=emit_event_fn,
                        emit_native_line=emit_native_line,
                    )
                    if turn_obj is not None:
                        self._drain_pending_steer_acks(
                            state["pending_steers"], state["queued_followups"]
                        )
                        status = turn_obj.get("status")
                        if status == "failed":
                            turn_err = turn_obj.get("error")
                            err_detail = (
                                turn_err.get("message") if isinstance(turn_err, dict) else None
                            )
                            err_text = _sanitize_error_text(
                                str(err_detail or state["error_msg"] or "Codex turn failed"),
                                request.config,
                            )
                            raise RuntimeError(err_text)
                        answer = self._compose_round_answer(state, turn_obj)
                        if status == "interrupted":
                            return answer or _STOPPED_MESSAGE, dict(state["usage"]), True, []
                        return (
                            answer,
                            dict(state["usage"]),
                            False,
                            list(state["queued_followups"]),
                        )
        finally:
            self._set_active_turn_id(None)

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
        """Execute one interactive turn (plus any mid-turn/boundary steering) on the warm thread."""
        if not self.is_alive() or not self._cursor:
            self.warm()
        tid = self._cursor
        if not tid:
            raise RuntimeError(f"{self.backend} app-server has no active thread")

        deadline = (
            time.monotonic() + request.wall_seconds
            if request.wall_seconds is not None and request.wall_seconds > 0
            else None
        )
        total_usage: dict[str, int] = {}
        current_prompt = request.prompt
        last_answer = ""
        followup_prompts: deque[str] = deque()

        for steer_round in range(_MAX_STEER_ROUNDS + 1):
            round_answer, round_usage, interrupted, round_followups = self._run_turn_round(
                tid,
                current_prompt,
                request,
                deadline=deadline,
                emit_event_fn=emit_event_fn,
                emit_native_line=emit_native_line,
                steering_requested=steering_requested,
                consume_steering=consume_steering,
                stop_requested=stop_requested,
            )
            _merge_usage(total_usage, round_usage)
            if round_answer:
                last_answer = round_answer
            if interrupted:
                if total_usage:
                    emit_event_fn({"type": "usage", **total_usage})
                return TurnResult(
                    answer=last_answer or _STOPPED_MESSAGE,
                    cursor=tid,
                    usage=dict(total_usage),
                    interrupted=True,
                )

            followup_prompts.extend(round_followups)
            boundary_records = consume_steering()
            if boundary_records:
                emit_event_fn(
                    {
                        "type": "activity",
                        "state": "steering",
                        "label": "Applying steering",
                        "detail": str(boundary_records[-1].get("message", ""))[:240],
                    }
                )
                followup_prompts.append(format_steering_injection(boundary_records))

            if followup_prompts and steer_round < _MAX_STEER_ROUNDS:
                current_prompt = followup_prompts.popleft()
                continue
            break

        if total_usage:
            emit_event_fn({"type": "usage", **total_usage})
        return TurnResult(
            answer=last_answer or _EMPTY_REPLY_MESSAGE,
            cursor=tid,
            usage=dict(total_usage),
        )

    def interrupt(self) -> None:
        """Send turn/interrupt for the active turn, if any (thread-safe)."""
        with self._lock:
            tid = self._cursor
            turn_id = self._active_turn_id
        if tid and turn_id:
            self._send_turn_interrupt_once(tid, turn_id)

    def close(self) -> None:
        """Gracefully close stdin, wait briefly, then terminate/kill the child process group."""
        with self._lock:
            self._close_gen += 1
            proc = self._proc
            self._proc = None
            self._active_turn_id = None
            self._interrupted_turn_id = None
            stdout_thread = self._stdout_thread
            stderr_thread = self._stderr_thread
            self._stdout_thread = None
            self._stderr_thread = None
        if proc is None:
            return
        if proc.stdin is not None:
            with contextlib.suppress(OSError, ValueError):
                proc.stdin.close()
        try:
            proc.wait(timeout=_CLOSE_WAIT_SECONDS)
        except subprocess.TimeoutExpired:
            if not is_self_or_own_session(proc.pid):
                if sys.platform == "win32":
                    with contextlib.suppress(ProcessLookupError, PermissionError, OSError):
                        proc.terminate()
                else:
                    with contextlib.suppress(ProcessLookupError, PermissionError, OSError):
                        if proc.pid != os.getpgrp():
                            os.killpg(proc.pid, signal.SIGTERM)
            try:
                proc.wait(timeout=_CLOSE_WAIT_SECONDS)
            except subprocess.TimeoutExpired:
                if not is_self_or_own_session(proc.pid):
                    if sys.platform == "win32":
                        with contextlib.suppress(ProcessLookupError, PermissionError, OSError):
                            proc.kill()
                    else:
                        with contextlib.suppress(ProcessLookupError, PermissionError, OSError):
                            if proc.pid != os.getpgrp():
                                os.killpg(proc.pid, signal.SIGKILL)
                with contextlib.suppress(subprocess.TimeoutExpired, OSError):
                    proc.wait(timeout=2.0)
        for stream in (proc.stdout, proc.stderr):
            if stream is not None:
                with contextlib.suppress(OSError, ValueError):
                    stream.close()
        for thread in (stdout_thread, stderr_thread):
            if (
                thread is not None
                and thread.is_alive()
                and thread is not threading.current_thread()
            ):
                thread.join(timeout=0.5)


__all__ = ["CodexAppServerTransport"]
