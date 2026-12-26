"""Public activity from built-in and native agents; never expose hidden reasoning text."""

from __future__ import annotations

import copy
import json
import os
import stat
import threading
from collections import OrderedDict, deque
from pathlib import Path
from typing import Any

from ..session_title import MAX_RAW_TAG_CHARS, strip_title_from_stream

_CACHE_LOCK = threading.Lock()
_EVENTS_CACHE_MAX_ENTRIES = 64
_EVENTS_CACHE_MAX_BYTES = 16 * 1024 * 1024
_EVENTS_CACHE: OrderedDict[
    tuple[str, int, int, int, int], tuple[int, list[dict[str, Any]]]
] = OrderedDict()
_EVENTS_CACHE_BYTES = 0

_NATIVE_CACHE_MAX_ENTRIES = 256
_NATIVE_CACHE: OrderedDict[
    tuple[str, int, int, int, str, bool],
    tuple[dict[str, Any] | None, list[dict[str, Any]]],
] = OrderedDict()


def _clone_json(value: Any) -> Any:
    value_type = type(value)
    if (
        value is None
        or value_type is str
        or value_type is int
        or value_type is float
        or value_type is bool
    ):
        return value
    if value_type is dict:
        return {k: _clone_json(v) for k, v in value.items()}
    if value_type is list:
        return [_clone_json(item) for item in value]
    return copy.deepcopy(value)


def _clone_native_result(
    result: tuple[dict[str, Any] | None, list[dict[str, Any]]],
) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    activity, commands = result
    return (_clone_json(activity) if activity is not None else None, _clone_json(commands))


class _BoundedTextTail:
    """Amortized O(1) bounded-tail text accumulator avoiding O(K^2) string slicing."""

    __slots__ = ("_chunks", "_length", "_limit")

    def __init__(self, limit: int) -> None:
        self._limit = limit
        self._chunks: deque[str] = deque()
        self._length = 0

    def append(self, text: str) -> None:
        if not text or self._limit <= 0:
            return
        if len(text) >= self._limit:
            self._chunks.clear()
            tail = text[-self._limit :]
            self._chunks.append(tail)
            self._length = len(tail)
            return
        self._chunks.append(text)
        self._length += len(text)
        while len(self._chunks) > 1 and self._length - len(self._chunks[0]) >= self._limit:
            self._length -= len(self._chunks.popleft())

    def reset(self, text: str = "") -> None:
        self._chunks.clear()
        self._length = 0
        if text:
            self.append(text)

    def render(self) -> str:
        if not self._chunks or self._limit <= 0:
            return ""
        if len(self._chunks) == 1:
            chunk = self._chunks[0]
            if len(chunk) > self._limit:
                chunk = chunk[-self._limit :]
                self._chunks[0] = chunk
                self._length = len(chunk)
            return chunk
        joined = "".join(self._chunks)
        if len(joined) > self._limit:
            joined = joined[-self._limit :]
        self._chunks.clear()
        if joined:
            self._chunks.append(joined)
        self._length = len(joined)
        return joined

_ACP_KIND_TO_TOOL: dict[str, str] = {
    "read": "read_file",
    "edit": "write_file",
    "delete": "write_file",
    "move": "write_file",
    "search": "grep",
    "execute": "run_command",
    "fetch": "fetch_page",
}


def _thinking() -> dict[str, Any]:
    return dict(state="thinking", label="Thinking", source="CLI activity")


def _responding() -> dict[str, Any]:
    return dict(state="responding", label="Writing a response", source="CLI activity")


def _as_dict(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return value
    if isinstance(value, str) and value.strip().startswith("{"):
        try:
            parsed = json.loads(value)
            if isinstance(parsed, dict):
                return parsed
        except ValueError:
            return {}
    return {}


def _normalize_args(arguments: Any) -> dict[str, Any]:
    raw = _as_dict(arguments)
    normalized: dict[str, Any] = {}
    for key, value in raw.items():
        if not isinstance(key, str):
            continue
        nk = key.lower().replace("_", "").replace("-", "")
        if nk not in normalized or (normalized[nk] in (None, "") and value not in (None, "")):
            normalized[nk] = value
    return normalized


def _format_command(value: Any) -> str:
    if isinstance(value, list):
        return " ".join(str(part) for part in value)
    return str(value or "")


def _read_events_cached(path: str | Path, limit: int = 512000) -> list[dict[str, Any]]:
    global _EVENTS_CACHE_BYTES
    path_obj = Path(path)
    try:
        st = os.lstat(path_obj)
    except OSError:
        return []
    if not stat.S_ISREG(st.st_mode):
        return []
    key = (str(path_obj), st.st_ino, st.st_mtime_ns, st.st_size, limit)
    with _CACHE_LOCK:
        cached = _EVENTS_CACHE.get(key)
        if cached is not None:
            _EVENTS_CACHE.move_to_end(key)
            return cached[1]
    try:
        with path_obj.open("rb") as stream:
            try:
                fd: int | None = stream.fileno()
            except (AttributeError, OSError):
                fd = None
            fstat_before = os.fstat(fd) if fd is not None else os.lstat(path_obj)
            if not stat.S_ISREG(fstat_before.st_mode):
                return []
            size = fstat_before.st_size
            stream.seek(max(0, size - limit))
            raw = stream.read(limit)
            fstat_after = os.fstat(fd) if fd is not None else os.lstat(path_obj)
    except OSError:
        return []
    if size > limit:
        raw = raw.partition(b"\n")[2]
    events: list[dict[str, Any]] = []
    for line in raw.decode(errors="replace").splitlines():
        try:
            event = json.loads(line)
            if isinstance(event, dict):
                events.append(event)
        except ValueError:
            continue
    if (
        fstat_before.st_ino == fstat_after.st_ino
        and fstat_before.st_mtime_ns == fstat_after.st_mtime_ns
        and fstat_before.st_size == fstat_after.st_size
    ):
        store_key = (
            str(path_obj),
            fstat_before.st_ino,
            fstat_before.st_mtime_ns,
            fstat_before.st_size,
            limit,
        )
        raw_bytes = len(raw)
        if raw_bytes <= _EVENTS_CACHE_MAX_BYTES:
            with _CACHE_LOCK:
                if store_key in _EVENTS_CACHE:
                    old_bytes, _ = _EVENTS_CACHE.pop(store_key)
                    _EVENTS_CACHE_BYTES -= old_bytes
                _EVENTS_CACHE[store_key] = (raw_bytes, events)
                _EVENTS_CACHE_BYTES += raw_bytes
                while (
                    len(_EVENTS_CACHE) > _EVENTS_CACHE_MAX_ENTRIES
                    or _EVENTS_CACHE_BYTES > _EVENTS_CACHE_MAX_BYTES
                ):
                    _, (evicted_bytes, _) = _EVENTS_CACHE.popitem(last=False)
                    _EVENTS_CACHE_BYTES -= evicted_bytes
    return events


def read_events(path: str | Path, limit: int = 512000) -> list[dict[str, Any]]:
    return _clone_json(_read_events_cached(path, limit=limit))


_DEFAULT_READ_EVENTS = read_events


def describe_tool(name: Any, arguments: Any) -> dict[str, str]:
    """Describe public operations; never surface model reasoning blocks."""
    args = _normalize_args(arguments)
    normalized = str(name).lower()
    path = (
        args.get("targetfile")
        or args.get("filepath")
        or args.get("path")
        or args.get("absolutepath")
        or args.get("targetdirectory")
        or args.get("directorypath")
        or args.get("searchpath")
    )
    if normalized in {"read_file", "read_skill", "view_file"}:
        label = "Reading skill" if normalized == "read_skill" else "Reading file"
        detail = path or args.get("name", "")
    elif normalized in {"grep", "grep_search", "search", "glob", "find_by_name"}:
        query = str(args.get("pattern") or args.get("query") or "")
        label = "Searching files"
        detail = query + (" in " + str(path) if path else "")
    elif normalized in {
        "write",
        "write_file",
        "write_to_file",
        "edit_file",
        "replace_file_content",
        "multi_replace_file_content",
        "search_replace",
        "apply_patch",
    }:
        label, detail = "Editing file", path or "Project files"
    elif normalized in {"list_dir", "list_directory"}:
        label, detail = "Inspecting folder", path or "Project files"
    elif normalized in {
        "run_terminal_command",
        "run_command",
        "terminal",
        "bash",
        "shell",
        "command_execution",
    }:
        label = "Running command"
        cmd_line = _format_command(
            args.get("command") or args.get("commandline") or args.get("cmd") or ""
        )
        detail = args.get("description") or cmd_line.split("\n", 1)[0]
    elif normalized in {"run_simulation", "simulation_status"}:
        label = "Launching simulation" if normalized == "run_simulation" else "Checking simulation"
        detail = args.get("name") or args.get("identifier", "")
    elif normalized in {"run_subagents", "subagent_status"}:
        raw_tasks = args.get("tasks")
        tasks = raw_tasks if isinstance(raw_tasks, list) else []
        names = ", ".join(
            str(t.get("name", "")) for t in tasks if isinstance(t, dict) and t.get("name")
        )
        label = "Running subagents" if normalized == "run_subagents" else "Checking subagent"
        detail = names or args.get("identifier", "")
    elif normalized in {
        "launch_swarm",
        "swarm_status",
        "swarm_message",
        "swarm_import",
        "swarm_control",
    }:
        label = {
            "launch_swarm": "Launching swarm",
            "swarm_status": "Checking swarm",
            "swarm_message": "Messaging swarm",
            "swarm_import": "Importing swarm artifact",
            "swarm_control": "Controlling swarm",
        }[normalized]
        detail = args.get("title") or args.get("swarmid") or args.get("recipient") or ""
    elif normalized in {"swarm_board_read", "swarm_board_post"}:
        label = (
            "Reading swarm board" if normalized == "swarm_board_read" else "Posting to swarm board"
        )
        detail = args.get("recipient") or args.get("kind") or ""
    elif normalized == "run_micro_study":
        label = "Running micro-study"
        detail = args.get("question", "")
    elif normalized == "review_work":
        label = "Independent review"
        detail = args.get("claim", "")
    elif normalized.startswith(
        ("browser_", "mcp_simjecture-computer_browser_", "mcp_playwright_browser_")
    ):
        short = normalized.rsplit("browser_", 1)[-1]
        label = {
            "navigate": "Opening web page",
            "navigate_back": "Navigating back",
            "snapshot": "Reading page structure",
            "click": "Clicking in browser",
            "type": "Typing in browser",
            "fill_form": "Filling browser form",
            "press": "Pressing key in browser",
            "press_key": "Pressing key in browser",
            "select": "Selecting option in browser",
            "select_option": "Selecting option in browser",
            "scroll": "Scrolling browser",
            "wait": "Waiting for page",
            "wait_for": "Waiting for page",
            "tabs": "Managing browser tabs",
            "back": "Navigating back",
            "forward": "Navigating forward",
            "extract_text": "Extracting page text",
            "screenshot": "Capturing browser view",
            "take_screenshot": "Capturing browser view",
            "close": "Closing browser",
            "status": "Checking browser status",
            "request_permission": "Requesting browser permission",
        }.get(short, "Using browser")
        detail = (
            args.get("url")
            or args.get("ref")
            or args.get("selector")
            or args.get("reason")
            or ""
        )
    elif normalized.startswith(
        (
            "desktop_",
            "mcp_simjecture-computer_desktop_",
            "mcp_windows-mcp_",
            "mcp_windows_mcp_",
        )
    ):
        if "windows-mcp_" in normalized:
            short = normalized.split("windows-mcp_", 1)[-1]
        elif "windows_mcp_" in normalized:
            short = normalized.split("windows_mcp_", 1)[-1]
        else:
            short = normalized.rsplit("desktop_", 1)[-1]
        label = {
            "status": "Checking desktop status",
            "controlstatus": "Checking desktop control",
            "control_status": "Checking desktop control",
            "request_permission": "Requesting desktop permission",
            "snapshot": "Inspecting desktop UI",
            "screenshot": "Capturing desktop screen",
            "click": "Clicking on desktop",
            "move": "Moving desktop cursor",
            "scroll": "Scrolling on desktop",
            "type": "Typing on desktop",
            "shortcut": "Sending desktop shortcut",
            "hotkey": "Sending desktop shortcut",
            "app": "Controlling Windows app",
            "wait": "Waiting on desktop",
            "waitfor": "Waiting for desktop state",
            "displayinventory": "Checking displays",
            "multiselect": "Selecting desktop items",
            "multiedit": "Editing desktop fields",
            "clipboard": "Accessing desktop clipboard",
            "notification": "Sending Windows notification",
            "call": "Running desktop action",
            "close": "Stopping desktop session",
        }.get(short, "Using desktop")
        detail = (
            args.get("name")
            or args.get("shortcut")
            or args.get("keys")
            or args.get("tool")
            or args.get("reason")
            or ""
        )
    elif "web" in normalized or normalized in {"fetch_page", "read_url_content"}:
        label = (
            "Reading web page"
            if normalized in {"fetch_page", "read_url_content"}
            else "Searching the web"
        )
        detail = args.get("query") or args.get("url", "")
    elif normalized == "progress_update":
        label, detail = "Progress update", args.get("message", "")
    elif normalized == "call_mcp_tool":
        mcp_tool = str(args.get("toolname") or args.get("tool") or "").strip()
        mcp_args = _normalize_args(args.get("arguments"))
        if mcp_tool == "knowledge_search":
            label, detail = "Searching knowledge", str(mcp_args.get("query") or "")
        elif mcp_tool == "knowledge_read":
            label, detail = "Reading knowledge", str(mcp_args.get("id") or "")
        elif mcp_tool == "knowledge_outline":
            label, detail = "Inspecting document outline", str(mcp_args.get("id") or "")
        elif mcp_tool == "knowledge_find_in_doc":
            label = "Searching inside document"
            detail = str(mcp_args.get("pattern") or mcp_args.get("id") or "")
        elif mcp_tool == "knowledge_status":
            label, detail = "Checking knowledge sources", ""
        else:
            label = "Using " + (mcp_tool or "MCP tool")
            detail = str(args.get("servername") or "")
    else:
        label, detail = "Using " + str(name), args.get("description", "")
    return dict(label=label, detail=str(detail)[:300])


def public_tool_output(content: Any) -> str:
    if isinstance(content, str):
        try:
            value = json.loads(content)
        except ValueError:
            return content[-24000:]
        if isinstance(value, dict):
            output = value.get(
                "output_for_prompt", value.get("stdout", value.get("output", content))
            )
            if isinstance(output, list) and all(
                isinstance(v, int) and 0 <= v < 256 for v in output
            ):
                return bytes(output).decode(errors="replace")[-24000:]
            return str(output)[-24000:]
        return content[-24000:]
    return str(content)[-24000:]


def _merge_descriptor(
    actions: dict[str, dict[str, Any]],
    identifier: str,
    raw_name: Any,
    raw_args: dict[str, Any],
    fallback_name: str = "tool",
) -> dict[str, str]:
    existing = actions.get(identifier)
    has_name = isinstance(raw_name, str) and bool(raw_name.strip())
    if not has_name and existing:
        return dict(label=str(existing.get("label", "")), detail=str(existing.get("detail", "")))
    descriptor = describe_tool(raw_name if has_name else fallback_name, raw_args)
    if (
        existing
        and not raw_args
        and existing.get("detail")
        and descriptor["label"] == existing.get("label")
    ):
        descriptor["detail"] = str(existing["detail"])
    return descriptor


_PREVIEW_LIMIT = 16_000
# Retain enough of the prefix to recognize a marker straddling the cutoff.
_PREVIEW_BUFFER = _PREVIEW_LIMIT + MAX_RAW_TAG_CHARS


class _ActivityState:
    def __init__(self, turn: str, live: bool) -> None:
        self.turn = turn
        self.live = live
        self.activity: dict[str, Any] | None = None
        self.commands: dict[str, dict[str, Any]] = {}
        self.actions: dict[str, dict[str, Any]] = {}
        self._block_tail = _BoundedTextTail(_PREVIEW_BUFFER)
        self._preview_override = ""
        self._preview_source = "override"
        self._command_outputs: dict[str, _BoundedTextTail] = {}
        self.extracted_title: str | None = None
        self._title_buf = ""

    def _observe_title_text(self, text: str, *, reset: bool = False) -> None:
        if self.extracted_title is not None:
            return
        if reset:
            self._title_buf = text[:512]
        elif text and len(self._title_buf) < 512:
            self._title_buf += text[: 512 - len(self._title_buf)]
        if self._title_buf and ("-->" in self._title_buf or "\n" in self._title_buf):
            title, _ = strip_title_from_stream(self._title_buf)
            if title:
                self.extracted_title = title

    @property
    def preview(self) -> str:
        return (
            self._block_tail.render()
            if self._preview_source == "block"
            else self._preview_override
        )

    @property
    def block_text(self) -> str:
        return self._block_tail.render()

    def _set_preview_override(self, text: str) -> None:
        self._observe_title_text(text, reset=True)
        self._preview_override = text[-_PREVIEW_BUFFER:]
        self._preview_source = "override"

    def _reset_block(self, text: str = "") -> None:
        if not text and self._preview_source == "block":
            self._preview_override = self._block_tail.render()
            self._preview_source = "override"
        self._observe_title_text(text, reset=True)
        self._block_tail.reset(text)
        if text:
            self._preview_source = "block"

    def append_preview(self, text: str, *, allow_preview: bool = True) -> None:
        if self.live and allow_preview and text:
            self._observe_title_text(text)
            self._block_tail.append(text)
            self._preview_source = "block"

    def finalize_outputs(self) -> None:
        for key, tail in self._command_outputs.items():
            if key in self.commands:
                self.commands[key]["output"] = tail.render()
        self._command_outputs.clear()

    def handle_agy(self, event: dict[str, Any]) -> bool:
        evt_name = event.get("event")
        if evt_name == "init":
            self.activity = _thinking()
            return True
        if evt_name != "step_update":
            return False
        raw_payload = event.get("step_update")
        if not isinstance(raw_payload, dict):
            raw_payload = event.get("payload")
        payload = raw_payload if isinstance(raw_payload, dict) else {}
        step = payload.get("step_type")
        step_state = str(payload.get("state") or "").upper()
        if step in {"user_input", "system_message", "thinking", "reasoning"}:
            self.activity = _thinking()
            return True
        if step == "tool":
            info = payload.get("tool_info")
            tool_info = info if isinstance(info, dict) else {}
            raw_name = payload.get("tool_name") or tool_info.get("name")
            raw_args = _as_dict(
                tool_info.get("parameters")
                or tool_info.get("arguments")
                or payload.get("parameters")
                or payload.get("arguments")
            )
            raw_idx = payload.get("step_index")
            identifier = (
                str(raw_idx) if raw_idx is not None and raw_idx != "" else str(len(self.actions))
            )
            descriptor = _merge_descriptor(self.actions, identifier, raw_name, raw_args)
            if step_state == "DONE":
                status = "completed"
            elif step_state in {"ERROR", "FAILED", "CANCELLED", "CANCELED"}:
                status = "failed"
            else:
                status = "running"
            self.actions[identifier] = dict(id=identifier, status=status, **descriptor)
            self.activity = (
                _thinking()
                if status in {"completed", "failed"}
                else dict(state="working", source="CLI activity", **descriptor)
            )
            return True
        if step == "agent_response":
            text_delta = payload.get("text_delta")
            if isinstance(text_delta, str) and text_delta:
                self.activity = _responding()
                self.append_preview(text_delta, allow_preview=not event.get("parent_tool_use_id"))
            elif step_state == "DONE":
                self.activity = _thinking()
            return True
        return True

    def handle_acp(self, event: dict[str, Any]) -> bool:
        if event.get("method") != "session/update":
            return False
        params = event.get("params")
        if not isinstance(params, dict):
            return True
        upd = params.get("update")
        if not isinstance(upd, dict):
            return True
        kind = upd.get("sessionUpdate")
        if kind == "agent_thought_chunk":
            self.activity = _thinking()
            return True
        if kind in {"tool_call", "tool_call_update"}:
            if str(upd.get("kind") or "").lower() == "think":
                self.activity = _thinking()
                return True
            raw_id = upd.get("toolCallId")
            if raw_id is None or raw_id == "":
                raw_id = upd.get("id")
            identifier = (
                str(raw_id) if raw_id is not None and raw_id != "" else str(len(self.actions))
            )
            acp_kind = _ACP_KIND_TO_TOOL.get(str(upd.get("kind") or "").lower())
            raw_name = upd.get("name") or upd.get("toolName") or acp_kind or upd.get("title")
            raw_args = _as_dict(
                upd.get("args")
                or upd.get("rawInput")
                or upd.get("arguments")
                or upd.get("input")
            )
            if not raw_args and isinstance(upd.get("locations"), list):
                first_loc = next(
                    (
                        loc.get("path")
                        for loc in upd["locations"]
                        if isinstance(loc, dict)
                        and isinstance(loc.get("path"), str)
                        and loc["path"]
                    ),
                    None,
                )
                if first_loc:
                    raw_args = {"path": first_loc}
            descriptor = _merge_descriptor(self.actions, identifier, raw_name, raw_args)
            raw_status = str(upd.get("status") or "").lower()
            if raw_status in {"completed", "done", "succeeded", "success"}:
                status = "completed"
            elif raw_status in {"failed", "error", "cancelled", "canceled"}:
                status = "failed"
            else:
                status = "running"
            self.actions[identifier] = dict(id=identifier, status=status, **descriptor)
            self.activity = (
                _thinking()
                if status in {"completed", "failed"}
                else dict(state="working", source="CLI activity", **descriptor)
            )
            return True
        if kind == "agent_message_chunk":
            content = upd.get("content")
            if isinstance(content, dict) and content.get("type") == "text":
                text = content.get("text")
                if isinstance(text, str):
                    self.activity = _responding()
                    if text:
                        self.append_preview(text, allow_preview=not event.get("parent_tool_use_id"))
            return True
        return True

    def handle_codex_rpc(self, event: dict[str, Any]) -> bool:
        method = event.get("method")
        if not isinstance(method, str):
            return False
        raw_params = event.get("params")
        params: dict[str, Any] = raw_params if isinstance(raw_params, dict) else {}
        if method == "turn/started":
            self.activity = _thinking()
            return True
        if method in {
            "item/reasoning/summaryTextDelta",
            "item/reasoning/textDelta",
            "item/reasoning/summaryPartAdded",
        } or method.startswith("item/reasoning/"):
            self.activity = _thinking()
            return True
        if method == "item/agentMessage/delta":
            delta_txt = params.get("delta", "")
            self.activity = _responding()
            if isinstance(delta_txt, str) and delta_txt:
                self.append_preview(delta_txt, allow_preview=not event.get("parent_tool_use_id"))
            return True
        if method == "item/commandExecution/outputDelta":
            self._handle_codex_output_delta(params)
            return True
        if method in {"item/started", "item/completed"}:
            rpc_item = params.get("item")
            if isinstance(rpc_item, dict):
                self._handle_codex_item(
                    rpc_item,
                    completed=(method == "item/completed"),
                    allow_preview=not event.get("parent_tool_use_id"),
                )
            return True
        return False

    def _handle_codex_output_delta(self, params: dict[str, Any]) -> None:
        item_id = params.get("itemId")
        if item_id is None:
            item_id = params.get("item_id")
        if item_id is None:
            item_id = params.get("id")
        delta_out = params.get("delta")
        if delta_out is None:
            delta_out = params.get("output")
        if item_id is not None and isinstance(delta_out, str):
            key = str(item_id)
            if key in self.commands:
                tail = self._command_outputs.get(key)
                if tail is None:
                    tail = _BoundedTextTail(24000)
                    existing = self.commands[key].get("output")
                    if isinstance(existing, str) and existing:
                        tail.reset(existing)
                    self._command_outputs[key] = tail
                tail.append(delta_out)

    def _handle_codex_item(
        self, rpc_item: dict[str, Any], *, completed: bool, allow_preview: bool
    ) -> None:
        item_type = rpc_item.get("type")
        if item_type == "reasoning":
            self.activity = _thinking()
            return
        if item_type == "agentMessage":
            self.activity = _responding()
            text = rpc_item.get("text")
            if isinstance(text, str) and text:
                if self.live and allow_preview:
                    self._observe_title_text(text, reset=True)
                    self._block_tail.reset(text)
                    self._preview_source = "block"
            elif not completed:
                self._reset_block()
            return
        if item_type == "commandExecution":
            self._handle_codex_command(rpc_item, completed=completed)
            return
        if item_type == "fileChange":
            self._handle_codex_file_change(rpc_item, completed=completed)
            return
        if item_type == "mcpToolCall":
            self._handle_codex_mcp_tool(rpc_item, completed=completed)
            return
        if item_type == "webSearch":
            self._handle_codex_web_search(rpc_item, completed=completed)

    def _handle_codex_command(self, rpc_item: dict[str, Any], *, completed: bool) -> None:
        raw_id = rpc_item.get("id")
        identifier = (
            str(raw_id) if raw_id is not None and raw_id != "" else str(len(self.commands))
        )
        existing_cmd = self.commands.get(identifier)
        raw_cmd = rpc_item.get("command")
        cmd_str = (
            _format_command(raw_cmd)
            if raw_cmd
            else (str(existing_cmd["command"]) if existing_cmd else "")
        )
        raw_status = str(rpc_item.get("status") or "").lower()
        exit_code = (
            rpc_item.get("exitCode") if "exitCode" in rpc_item else rpc_item.get("exit_code")
        )
        if completed:
            failed = raw_status in {"failed", "declined", "error", "cancelled", "canceled"} or (
                isinstance(exit_code, int) and exit_code != 0
            )
            status = "failed" if failed else "succeeded"
        else:
            status = "running"
        agg = rpc_item.get("aggregatedOutput")
        if agg is None:
            agg = rpc_item.get("aggregated_output")
        if isinstance(agg, str) and agg:
            self._command_outputs.pop(identifier, None)
            output_text = agg[-24000:]
        elif identifier in self._command_outputs:
            output_text = ""
        else:
            output_text = str(existing_cmd["output"]) if existing_cmd else ""
        self.commands[identifier] = dict(
            id="native-" + self.turn + "-" + identifier,
            name=(cmd_str or "CLI command")[:90],
            command=cmd_str,
            status=status if self.live or status != "running" else "interrupted",
            output=output_text,
            native=True,
            source_turn=self.turn,
            kind="command",
            live=self.live and status == "running",
            scientific_status="exploration",
        )
        descriptor = describe_tool(
            "command_execution",
            {"command": cmd_str, "description": rpc_item.get("description", "")},
        )
        self.actions[identifier] = dict(id=identifier, status=status, **descriptor)
        self.activity = (
            _thinking()
            if completed
            else dict(state="running_command", source="CLI activity", **descriptor)
        )

    def _handle_codex_file_change(self, rpc_item: dict[str, Any], *, completed: bool) -> None:
        raw_id = rpc_item.get("id")
        identifier = (
            str(raw_id) if raw_id is not None and raw_id != "" else str(len(self.actions))
        )
        changes = rpc_item.get("changes")
        paths = (
            [str(c["path"]) for c in changes if isinstance(c, dict) and c.get("path")]
            if isinstance(changes, list)
            else []
        )
        direct_path = (
            rpc_item.get("path") or rpc_item.get("file_path") or rpc_item.get("target_file") or ""
        )
        if paths:
            label = "Editing file" if len(paths) == 1 else "Editing files"
            descriptor = dict(label=label, detail=", ".join(paths[:3])[:300])
        elif direct_path:
            descriptor = dict(label="Editing file", detail=str(direct_path)[:300])
        elif identifier in self.actions:
            existing = self.actions[identifier]
            descriptor = dict(
                label=str(existing.get("label", "Editing files")),
                detail=str(existing.get("detail", "")),
            )
        else:
            descriptor = dict(label="Editing files", detail="")
        raw_status = str(rpc_item.get("status") or "").lower()
        status = (
            ("failed" if raw_status in {"failed", "declined", "error"} else "completed")
            if completed
            else "running"
        )
        self.actions[identifier] = dict(id=identifier, status=status, **descriptor)
        self.activity = (
            _thinking()
            if completed
            else dict(state="working", source="CLI activity", **descriptor)
        )

    def _handle_codex_mcp_tool(self, rpc_item: dict[str, Any], *, completed: bool) -> None:
        raw_id = rpc_item.get("id")
        identifier = (
            str(raw_id) if raw_id is not None and raw_id != "" else str(len(self.actions))
        )
        raw_name = rpc_item.get("tool") or rpc_item.get("name")
        raw_args = _as_dict(rpc_item.get("arguments") or rpc_item.get("args"))
        if raw_name:
            descriptor = _merge_descriptor(self.actions, identifier, raw_name, raw_args)
        elif identifier in self.actions:
            existing = self.actions[identifier]
            descriptor = dict(
                label=str(existing.get("label", "Using a tool")),
                detail=str(existing.get("detail", "")),
            )
        else:
            descriptor = dict(label="Using a tool", detail=str(rpc_item.get("server") or "")[:300])
        raw_status = str(rpc_item.get("status") or "").lower()
        failed = bool(rpc_item.get("error")) or raw_status in {"failed", "error"}
        status = ("failed" if failed else "completed") if completed else "running"
        self.actions[identifier] = dict(id=identifier, status=status, **descriptor)
        self.activity = (
            _thinking()
            if completed
            else dict(state="working", source="CLI activity", **descriptor)
        )

    def _handle_codex_web_search(self, rpc_item: dict[str, Any], *, completed: bool) -> None:
        raw_id = rpc_item.get("id")
        identifier = (
            str(raw_id) if raw_id is not None and raw_id != "" else str(len(self.actions))
        )
        raw_action = rpc_item.get("action")
        action_obj: dict[str, Any] = raw_action if isinstance(raw_action, dict) else {}
        query = rpc_item.get("query") or action_obj.get("query") or action_obj.get("url") or ""
        if query:
            descriptor = describe_tool("web_search", {"query": query})
        elif identifier in self.actions:
            existing = self.actions[identifier]
            descriptor = dict(
                label=str(existing.get("label", "Searching the web")),
                detail=str(existing.get("detail", "")),
            )
        else:
            descriptor = describe_tool("web_search", {})
        raw_status = str(rpc_item.get("status") or "").lower()
        status = (
            ("failed" if raw_status in {"failed", "error"} else "completed")
            if completed
            else "running"
        )
        self.actions[identifier] = dict(id=identifier, status=status, **descriptor)
        self.activity = (
            _thinking()
            if completed
            else dict(state="working", source="CLI activity", **descriptor)
        )

    def handle_legacy(self, event: dict[str, Any]) -> None:
        raw_item = event.get("item")
        item = raw_item if isinstance(raw_item, dict) else {}
        kind = item.get("type")
        if kind == "reasoning" or event.get("type") == "thinking":
            self.activity = _thinking()
        elif kind == "command_execution":
            identifier = str(item.get("id") or len(self.commands))
            self._command_outputs.pop(identifier, None)
            status = (
                "running"
                if event.get("type") != "item.completed"
                else ("succeeded" if item.get("exit_code", 0) == 0 else "failed")
            )
            self.commands[identifier] = dict(
                id="native-" + self.turn + "-" + identifier,
                name=str(item.get("command", "CLI command"))[:90],
                command=str(item.get("command", "")),
                status=status if self.live or status != "running" else "interrupted",
                output=str(item.get("aggregated_output", ""))[-24000:],
                native=True,
                source_turn=self.turn,
                kind="command",
                live=self.live and status == "running",
                scientific_status="exploration",
            )
            descriptor = describe_tool("command_execution", item)
            self.activity = dict(state="running_command", source="CLI activity", **descriptor)
            self.actions[identifier] = dict(id=identifier, status=status, **descriptor)
        elif kind in {"file_change", "web_search", "mcp_tool_call"}:
            self.activity = dict(
                state="working",
                label={
                    "file_change": "Editing files",
                    "web_search": "Searching",
                    "mcp_tool_call": "Using a tool",
                }[str(kind)],
                source="CLI activity",
            )
        elif kind == "agent_message":
            self.activity = _responding()
            if (
                self.live
                and not event.get("parent_tool_use_id")
                and isinstance(item.get("text"), str)
            ):
                self._set_preview_override(item["text"])
        # Anthropic-compatible public stream events (Grok and some CLI adapters).
        raw_stream = event.get("event")
        stream: dict[str, Any] = raw_stream if isinstance(raw_stream, dict) else event
        raw_delta = stream.get("delta")
        delta = raw_delta if isinstance(raw_delta, dict) else {}
        public_message = self.live and not event.get("parent_tool_use_id")
        if public_message and stream.get("type") in {"message_start", "content_block_start"}:
            raw_block = stream.get("content_block")
            block = raw_block if isinstance(raw_block, dict) else {}
            block_text = block.get("text", "") if block.get("type") == "text" else ""
            initial = block_text if isinstance(block_text, str) else ""
            self._reset_block(initial)
        if delta.get("type") in {"thinking_delta", "reasoning_delta"}:
            self.activity = _thinking()
        elif delta.get("type") == "text_delta":
            self.activity = _responding()
            if public_message and isinstance(delta.get("text"), str):
                self._observe_title_text(delta["text"])
                self._block_tail.append(delta["text"])
                self._preview_source = "block"
        self._handle_legacy_blocks(event, public_message=public_message)

    def _handle_legacy_blocks(self, event: dict[str, Any], *, public_message: bool) -> None:
        raw_message = event.get("message")
        raw_blocks = raw_message.get("content", []) if isinstance(raw_message, dict) else []
        blocks = raw_blocks if isinstance(raw_blocks, list) else []
        if public_message and event.get("type") == "assistant":
            full_text = "\n".join(
                b["text"]
                for b in blocks
                if isinstance(b, dict)
                and b.get("type") == "text"
                and isinstance(b.get("text"), str)
            )
            if full_text:
                self._set_preview_override(full_text)
                self.activity = _responding()
        for block in blocks:
            if not isinstance(block, dict):
                continue
            if block.get("type") == "thinking":
                self.activity = _thinking()
            if block.get("type") == "tool_use":
                name = block.get("name", "tool")
                arguments = _as_dict(block.get("input"))
                identifier = str(block.get("id") or len(self.actions))
                descriptor = describe_tool(name, arguments)
                self.actions[identifier] = dict(id=identifier, status="running", **descriptor)
                self.activity = dict(state="working", source="CLI activity", **descriptor)
                if name in {"run_terminal_command", "bash", "terminal"}:
                    self._command_outputs.pop(identifier, None)
                    self.commands[identifier] = dict(
                        id="native-" + self.turn + "-" + identifier,
                        name=descriptor["detail"][:90] or "CLI command",
                        command=str(arguments.get("command", "")),
                        status="running",
                        output="",
                        native=True,
                        source_turn=self.turn,
                        kind="command",
                        live=self.live,
                        scientific_status="exploration",
                    )
            elif block.get("type") == "tool_result":
                identifier = str(block.get("tool_use_id"))
                status = "failed" if block.get("is_error") else "completed"
                if identifier in self.actions:
                    self.actions[identifier]["status"] = status
                if identifier in self.commands:
                    self._command_outputs.pop(identifier, None)
                    self.commands[identifier].update(
                        status="failed" if block.get("is_error") else "succeeded",
                        live=False,
                        output=public_tool_output(block.get("content", "")),
                    )


def native_activity(
    path: str | Path, turn: str, live: bool
) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    use_cache = read_events is _DEFAULT_READ_EVENTS
    cache_key: tuple[str, int, int, int, str, bool] | None = None
    path_obj = Path(path)
    if use_cache:
        try:
            st = os.lstat(path_obj)
        except OSError:
            return None, []
        if not stat.S_ISREG(st.st_mode):
            return None, []
        cache_key = (str(path_obj), st.st_ino, st.st_mtime_ns, st.st_size, turn, live)
        with _CACHE_LOCK:
            cached = _NATIVE_CACHE.get(cache_key)
            if cached is not None:
                _NATIVE_CACHE.move_to_end(cache_key)
                return _clone_native_result(cached)
        events = _read_events_cached(path_obj)
    else:
        events = read_events(path)
    state = _ActivityState(turn, live)
    for event in events:
        if state.handle_agy(event) or state.handle_acp(event) or state.handle_codex_rpc(event):
            continue
        state.handle_legacy(event)
    state.finalize_outputs()
    if state.activity is not None:
        raw_preview = state.preview
        if raw_preview:
            stream_title, clean_preview = strip_title_from_stream(raw_preview)
            if stream_title and not state.extracted_title:
                state.extracted_title = stream_title
            if clean_preview:
                state.activity["preview"] = clean_preview[-_PREVIEW_LIMIT:]
        if live and state.extracted_title:
            state.activity["session_title"] = state.extracted_title
        state.activity["recent_actions"] = list(state.actions.values())[-8:]
    if not live:
        for command in state.commands.values():
            if command["status"] == "running":
                command.update(status="interrupted", live=False)
    result = (state.activity, list(state.commands.values()))
    if cache_key is not None:
        try:
            st_after = os.lstat(path_obj)
        except OSError:
            st_after = None
        if (
            st_after is not None
            and stat.S_ISREG(st_after.st_mode)
            and (st_after.st_ino, st_after.st_mtime_ns, st_after.st_size) == cache_key[1:4]
        ):
            with _CACHE_LOCK:
                _NATIVE_CACHE[cache_key] = _clone_native_result(result)
                _NATIVE_CACHE.move_to_end(cache_key)
                while len(_NATIVE_CACHE) > _NATIVE_CACHE_MAX_ENTRIES:
                    _NATIVE_CACHE.popitem(last=False)
    return result


def extract_native_title(path: str | Path) -> str | None:
    """Extract a hidden session title from a turn's native response stream log, if any."""
    activity, _ = native_activity(path, "title", True)
    if isinstance(activity, dict):
        title = activity.get("session_title")
        if isinstance(title, str) and title:
            return title
    return None
