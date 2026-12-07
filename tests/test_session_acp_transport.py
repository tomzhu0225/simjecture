"""Unit tests for ACPPersistentTransport (agy and grok ACP stdio protocol)."""

from __future__ import annotations

import json
import stat
import sys
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from conjecture_solver.session_pool.acp_transport import (
    _STDERR_CAP_BYTES,
    ACPPersistentTransport,
)
from conjecture_solver.session_pool.types import (
    PersistentFallbackError,
    SessionTransport,
    TurnRequest,
)


def _write_executable(path: Path, body: str) -> Path:
    path.write_text(f"#!{sys.executable}\n{body}", encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return path


def _make_turn_request(tmp_path: Path, prompt: str, **kwargs: Any) -> TurnRequest:
    turn_dir = tmp_path / "turn"
    turn_dir.mkdir(exist_ok=True)
    prompt_file = turn_dir / "prompt.txt"
    prompt_file.write_text(prompt, encoding="utf-8")
    return TurnRequest(
        turn_dir=turn_dir,
        prompt=prompt,
        prompt_file=prompt_file,
        events_path=turn_dir / "events.jsonl",
        native_log_path=turn_dir / "native.jsonl",
        config={},
        cwd=tmp_path,
        extra_dirs=(),
        workspace_root=tmp_path,
        project_id="proj-1",
        **kwargs,
    )


_MOCK_ACP_HEADER = """\
import json
import os
import queue
import sys
import threading
import time

MODE = os.environ.get("MOCK_ACP_MODE", "normal")
TRACE_PATH = os.environ.get("MOCK_ACP_TRACE", "")
CURRENT_MODEL = os.environ.get("MOCK_ACP_CURRENT_MODEL", "default-model")
SET_MODEL_MODE = os.environ.get("MOCK_ACP_SET_MODEL", "ok")
RESUME_MODE = os.environ.get("MOCK_ACP_RESUME", "ok")
LOAD_MODE = os.environ.get("MOCK_ACP_LOAD", "ok")
AUTH_REQUIRED = os.environ.get("MOCK_ACP_AUTH_REQUIRED", "0") == "1"
PROMPT_ERROR = os.environ.get("MOCK_ACP_PROMPT_ERROR", "0") == "1"
ASK_PERM = os.environ.get("MOCK_ACP_ASK_PERM", "0") == "1"
STDERR_FLOOD = os.environ.get("MOCK_ACP_STDERR_FLOOD", "0") == "1"
OUT_LOCK = threading.Lock()
CANCEL_EVT = threading.Event()
IN_QUEUE: "queue.Queue[dict | None]" = queue.Queue()
PERM_RESPONSES: "queue.Queue[dict]" = queue.Queue()
"""

_MOCK_ACP_BODY = """\
def trace(entry):
    if TRACE_PATH:
        with open(TRACE_PATH, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry) + "\\n")

def send(obj):
    with OUT_LOCK:
        sys.stdout.write(json.dumps(obj) + "\\n")
        sys.stdout.flush()

def reader():
    for raw in sys.stdin:
        line = raw.strip()
        if not line:
            continue
        msg = json.loads(line)
        trace({"rx": msg})
        if msg.get("method") == "session/cancel":
            CANCEL_EVT.set()
        elif "method" not in msg and "id" in msg:
            PERM_RESPONSES.put(msg)
        else:
            IN_QUEUE.put(msg)
    IN_QUEUE.put(None)

trace({"argv": sys.argv, "pid": os.getpid()})
if STDERR_FLOOD:
    sys.stderr.write("X" * 30000 + "TAIL_MARKER_END\\n")
    sys.stderr.flush()
if MODE == "non_json":
    sys.stdout.write("Warning: not valid json-rpc output\\n")
    sys.stdout.flush()
    time.sleep(2.0)
    sys.exit(0)
if MODE == "exit_immediately":
    sys.stderr.write("fatal startup failure\\n")
    sys.stderr.flush()
    sys.exit(1)
if MODE == "hang_init":
    time.sleep(30.0)
    sys.exit(0)

threading.Thread(target=reader, daemon=True).start()
turn_count = 0
session_id = "sess-new-1"

def handle_prompt(req_id, params):
    global turn_count
    turn_count += 1
    sid = params["sessionId"]
    prompt_text = params["prompt"][0]["text"]
    CANCEL_EVT.clear()
    if PROMPT_ERROR:
        send({"jsonrpc": "2.0", "id": req_id, "error": {"code": -32001, "message": "model boom"}})
        return
    if ASK_PERM:
        send({
            "jsonrpc": "2.0",
            "id": 900 + turn_count,
            "method": "session/request_permission",
            "params": {
                "sessionId": sid,
                "options": [{"optionId": "allow-1", "kind": "allow_once"}],
            },
        })
        perm_reply = PERM_RESPONSES.get(timeout=5.0)
        trace({"perm_reply": perm_reply})
    send({
        "jsonrpc": "2.0",
        "method": "session/update",
        "params": {
            "sessionId": sid,
            "update": {
                "sessionUpdate": "agent_thought_chunk",
                "content": {"type": "text", "text": "SECRET_THOUGHT_DO_NOT_LEAK"},
            },
        },
    })
    send({
        "jsonrpc": "2.0",
        "method": "session/update",
        "params": {
            "sessionId": sid,
            "update": {
                "sessionUpdate": "tool_call",
                "toolCallId": f"tc-{turn_count}",
                "name": "read_file",
                "args": {"path": "notes.md"},
            },
        },
    })
    if MODE == "slow_cancel" and turn_count == 1:
        send({
            "jsonrpc": "2.0",
            "method": "session/update",
            "params": {
                "sessionId": sid,
                "update": {
                    "sessionUpdate": "agent_message_chunk",
                    "content": {"type": "text", "text": "partial-before-cancel"},
                },
            },
        })
        CANCEL_EVT.wait(timeout=10.0)
        send({"jsonrpc": "2.0", "id": req_id, "result": {"stopReason": "cancelled"}})
        return
    if MODE == "ignore_cancel":
        time.sleep(30.0)
        return
    send({
        "jsonrpc": "2.0",
        "method": "session/update",
        "params": {
            "sessionId": sid,
            "update": {
                "sessionUpdate": "agent_message_chunk",
                "content": {"type": "text", "text": f"turn={turn_count} pid={os.getpid()} "},
            },
        },
    })
    send({
        "jsonrpc": "2.0",
        "method": "session/update",
        "params": {
            "sessionId": sid,
            "update": {
                "sessionUpdate": "agent_message_chunk",
                "content": {"type": "text", "text": f"reply:{prompt_text}"},
            },
        },
    })
    send({
        "jsonrpc": "2.0",
        "id": req_id,
        "result": {
            "stopReason": "end_turn",
            "usage": {
                "inputTokens": 100 * turn_count,
                "outputTokens": 25 * turn_count,
                "cachedReadTokens": 40 * turn_count,
            },
        },
    })
"""

_MOCK_ACP_MAIN = """\
while True:
    msg = IN_QUEUE.get()
    if msg is None:
        break
    method = msg.get("method")
    req_id = msg.get("id")
    params = msg.get("params") or {}
    if method == "initialize":
        auth = [{"id": "google", "name": "Google"}] if AUTH_REQUIRED else []
        send({
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {"protocolVersion": 1, "authMethods": auth},
        })
    elif method == "session/resume":
        if RESUME_MODE == "ok":
            session_id = params["sessionId"]
            send({
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {"sessionId": session_id, "models": {"currentModelId": CURRENT_MODEL}},
            })
        else:
            err = {"code": -32601, "message": "no resume"}
            send({"jsonrpc": "2.0", "id": req_id, "error": err})
    elif method == "session/load":
        if LOAD_MODE == "ok":
            session_id = params["sessionId"]
            send({
                "jsonrpc": "2.0",
                "method": "session/update",
                "params": {
                    "sessionId": session_id,
                    "update": {
                        "sessionUpdate": "agent_message_chunk",
                        "content": {"type": "text", "text": "HISTORICAL_REPLAY_IGNORED"},
                    },
                },
            })
            res = {"models": {"currentModelId": CURRENT_MODEL}}
            send({"jsonrpc": "2.0", "id": req_id, "result": res})
        else:
            err = {"code": -32004, "message": "not found"}
            send({"jsonrpc": "2.0", "id": req_id, "error": err})
    elif method == "session/new":
        if AUTH_REQUIRED:
            err = {"code": -32000, "message": "login needed"}
            send({"jsonrpc": "2.0", "id": req_id, "error": err})
        else:
            session_id = "sess-new-1"
            send({
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {"sessionId": session_id, "models": {"currentModelId": CURRENT_MODEL}},
            })
    elif method == "session/set_model":
        if SET_MODEL_MODE == "unsupported":
            err = {"code": -32601, "message": "Method not found"}
            send({"jsonrpc": "2.0", "id": req_id, "error": err})
        else:
            send({"jsonrpc": "2.0", "id": req_id, "result": {"modelId": params["modelId"]}})
    elif method == "session/prompt":
        handle_prompt(req_id, params)
    else:
        send({"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": "unknown"}})
"""


def _make_mock_acp(tmp_path: Path) -> tuple[Path, Path]:
    script = _write_executable(
        tmp_path / "mock_acp.py",
        _MOCK_ACP_HEADER + "\n" + _MOCK_ACP_BODY + "\n" + _MOCK_ACP_MAIN,
    )
    trace_file = tmp_path / "trace.jsonl"
    return script, trace_file


def _read_trace(trace_file: Path) -> list[dict[str, Any]]:
    if not trace_file.is_file():
        return []
    return [
        json.loads(line)
        for line in trace_file.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def test_command_builders_and_protocol_conformance(tmp_path: Path) -> None:
    extra = str(tmp_path / "extra")
    agy: SessionTransport = ACPPersistentTransport(
        "agy",
        cwd=tmp_path,
        model="gemini-3-pro",
        executable="/usr/local/bin/agy",
        extra_dirs=(str(tmp_path), extra, extra),
    )
    assert isinstance(agy, ACPPersistentTransport)
    assert agy._build_command() == [
        "/usr/local/bin/agy",
        "acp",
        "--dangerously-skip-permissions",
        "--add-dir",
        str(tmp_path),
        "--add-dir",
        extra,
    ]
    grok: SessionTransport = ACPPersistentTransport(
        "grok",
        cwd=tmp_path,
        model="grok-4.7",
        reasoning_effort="high",
        executable="/usr/local/bin/grok",
    )
    assert isinstance(grok, ACPPersistentTransport)
    assert grok._build_command() == [
        "/usr/local/bin/grok",
        "agent",
        "--always-approve",
        "-m",
        "grok-4.7",
        "--reasoning-effort",
        "high",
        "stdio",
    ]
    with pytest.raises(ValueError, match="Unsupported ACP backend"):
        ACPPersistentTransport("codex", cwd=tmp_path)


def test_warm_set_model_and_multi_turn_same_pid(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    script, trace_file = _make_mock_acp(tmp_path)
    monkeypatch.setenv("MOCK_ACP_TRACE", str(trace_file))
    monkeypatch.setenv("MOCK_ACP_CURRENT_MODEL", "default-model")

    transport = ACPPersistentTransport(
        "agy",
        cwd=tmp_path,
        model="gemini-3.1-pro",
        executable=str(script),
        extra_dirs=(str(tmp_path / "linked"),),
    )
    try:
        sid = transport.warm()
        assert sid == "sess-new-1"
        assert transport.cursor == "sess-new-1"
        assert transport.is_alive()
        warm_pid = transport.pid
        assert isinstance(warm_pid, int)

        events1: list[dict[str, Any]] = []
        native1: list[str] = []
        res1 = transport.run_turn(
            _make_turn_request(tmp_path, "first question"),
            emit_event_fn=events1.append,
            emit_native_line=native1.append,
            steering_requested=lambda: False,
            consume_steering=lambda: [],
            stop_requested=lambda: False,
        )
        assert transport.pid == warm_pid
        assert f"turn=1 pid={warm_pid} reply:first question" == res1.answer
        assert res1.cursor == "sess-new-1"
        assert res1.interrupted is False
        assert res1.usage == {
            "input_tokens": 100,
            "output_tokens": 25,
            "cached_read_tokens": 40,
        }
        assert any(e.get("type") == "usage" and e.get("input_tokens") == 100 for e in events1)
        assert any(e.get("type") == "tool" and e.get("name") == "read_file" for e in events1)
        assert "SECRET_THOUGHT_DO_NOT_LEAK" not in res1.answer
        assert "SECRET_THOUGHT_DO_NOT_LEAK" not in json.dumps(events1)
        assert "SECRET_THOUGHT_DO_NOT_LEAK" not in "\n".join(native1)
        assert any("agent_thought_chunk" in line for line in native1)

        events2: list[dict[str, Any]] = []
        native2: list[str] = []
        res2 = transport.run_turn(
            _make_turn_request(tmp_path, "second question"),
            emit_event_fn=events2.append,
            emit_native_line=native2.append,
            steering_requested=lambda: False,
            consume_steering=lambda: [],
            stop_requested=lambda: False,
        )
        assert transport.pid == warm_pid
        assert f"turn=2 pid={warm_pid} reply:second question" == res2.answer
        assert res2.cursor == "sess-new-1"
    finally:
        transport.close()

    assert not transport.is_alive()
    assert transport.pid is None
    records = _read_trace(trace_file)
    methods = [r["rx"]["method"] for r in records if "rx" in r and "method" in r["rx"]]
    assert methods == [
        "initialize",
        "session/new",
        "session/set_model",
        "session/prompt",
        "session/prompt",
    ]
    set_model_msg = next(
        r["rx"] for r in records if "rx" in r and r["rx"].get("method") == "session/set_model"
    )
    assert set_model_msg["params"] == {"sessionId": "sess-new-1", "modelId": "gemini-3.1-pro"}
    prompt_msgs = [
        r["rx"] for r in records if "rx" in r and r["rx"].get("method") == "session/prompt"
    ]
    assert prompt_msgs[1]["params"]["prompt"] == [{"type": "text", "text": "second question"}]


def test_grok_backend_and_unsupported_set_model_ignored(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    script, trace_file = _make_mock_acp(tmp_path)
    monkeypatch.setenv("MOCK_ACP_TRACE", str(trace_file))
    monkeypatch.setenv("MOCK_ACP_SET_MODEL", "unsupported")

    transport = ACPPersistentTransport(
        "grok",
        cwd=tmp_path,
        model="grok-4.7",
        reasoning_effort="medium",
        executable=str(script),
    )
    try:
        assert transport.warm() == "sess-new-1"
        res = transport.run_turn(
            _make_turn_request(tmp_path, "hello grok"),
            emit_event_fn=lambda _: None,
            emit_native_line=lambda _: None,
            steering_requested=lambda: False,
            consume_steering=lambda: [],
            stop_requested=lambda: False,
        )
        assert "reply:hello grok" in res.answer
    finally:
        transport.close()

    records = _read_trace(trace_file)
    argv = records[0]["argv"]
    assert argv[1:] == [
        "agent",
        "--always-approve",
        "-m",
        "grok-4.7",
        "--reasoning-effort",
        "medium",
        "stdio",
    ]


def test_session_resume_and_load_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    script, trace_file = _make_mock_acp(tmp_path)
    monkeypatch.setenv("MOCK_ACP_TRACE", str(trace_file))

    t1 = ACPPersistentTransport(
        "agy", cwd=tmp_path, executable=str(script), initial_cursor="sess-existing-42"
    )
    try:
        assert t1.warm() == "sess-existing-42"
    finally:
        t1.close()
    methods1 = [
        r["rx"]["method"]
        for r in _read_trace(trace_file)
        if "rx" in r and "method" in r["rx"]
    ]
    assert methods1 == ["initialize", "session/resume"]

    trace_file.unlink()
    monkeypatch.setenv("MOCK_ACP_RESUME", "fail")
    monkeypatch.setenv("MOCK_ACP_LOAD", "ok")
    t2 = ACPPersistentTransport(
        "agy", cwd=tmp_path, executable=str(script), initial_cursor="sess-loaded-7"
    )
    try:
        assert t2.warm() == "sess-loaded-7"
        res = t2.run_turn(
            _make_turn_request(tmp_path, "after load"),
            emit_event_fn=lambda _: None,
            emit_native_line=lambda _: None,
            steering_requested=lambda: False,
            consume_steering=lambda: [],
            stop_requested=lambda: False,
        )
        assert "HISTORICAL_REPLAY_IGNORED" not in res.answer
        assert "reply:after load" in res.answer
    finally:
        t2.close()
    methods2 = [
        r["rx"]["method"]
        for r in _read_trace(trace_file)
        if "rx" in r and "method" in r["rx"]
    ]
    assert methods2 == ["initialize", "session/resume", "session/load", "session/prompt"]

    trace_file.unlink()
    monkeypatch.setenv("MOCK_ACP_LOAD", "fail")
    t3 = ACPPersistentTransport(
        "agy", cwd=tmp_path, executable=str(script), initial_cursor="sess-gone-9"
    )
    try:
        assert t3.warm() == "sess-new-1"
    finally:
        t3.close()
    methods3 = [
        r["rx"]["method"]
        for r in _read_trace(trace_file)
        if "rx" in r and "method" in r["rx"]
    ]
    assert methods3 == ["initialize", "session/resume", "session/load", "session/new"]


def test_session_cancel_on_stop_requested_and_interrupt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    script, trace_file = _make_mock_acp(tmp_path)
    monkeypatch.setenv("MOCK_ACP_TRACE", str(trace_file))
    monkeypatch.setenv("MOCK_ACP_MODE", "slow_cancel")

    transport = ACPPersistentTransport("agy", cwd=tmp_path, executable=str(script))
    stop_flag = threading.Event()
    native_lines: list[str] = []

    def on_native(line: str) -> None:
        native_lines.append(line)
        if "partial-before-cancel" in line:
            stop_flag.set()

    try:
        transport.warm()
        warm_pid = transport.pid
        res = transport.run_turn(
            _make_turn_request(tmp_path, "long task"),
            emit_event_fn=lambda _: None,
            emit_native_line=on_native,
            steering_requested=lambda: False,
            consume_steering=lambda: [],
            stop_requested=stop_flag.is_set,
        )
        assert res.interrupted is True
        assert res.cursor == "sess-new-1"
        assert "partial-before-cancel" in res.answer
        # Session remains warm after clean cancel and can run a follow-up turn.
        assert transport.is_alive()
        assert transport.pid == warm_pid
        res2 = transport.run_turn(
            _make_turn_request(tmp_path, "next turn"),
            emit_event_fn=lambda _: None,
            emit_native_line=lambda _: None,
            steering_requested=lambda: False,
            consume_steering=lambda: [],
            stop_requested=lambda: False,
        )
        assert res2.interrupted is False
        assert "reply:next turn" in res2.answer
    finally:
        transport.close()

    methods = [
        r["rx"]["method"]
        for r in _read_trace(trace_file)
        if "rx" in r and "method" in r["rx"]
    ]
    assert "session/cancel" in methods


def test_wedged_cancel_kills_process_group_and_interrupt_is_thread_safe(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    script, _ = _make_mock_acp(tmp_path)
    monkeypatch.setenv("MOCK_ACP_MODE", "ignore_cancel")
    transport = ACPPersistentTransport("agy", cwd=tmp_path, executable=str(script))
    monkeypatch.setattr(transport, "_CANCEL_STOP_TIMEOUT_SECONDS", 0.35)
    monkeypatch.setattr(transport, "_POLL_INTERVAL_SECONDS", 0.05)

    try:
        transport.warm()
        assert transport.is_alive()
        res = transport.run_turn(
            _make_turn_request(tmp_path, "wedged", wall_seconds=0.1),
            emit_event_fn=lambda _: None,
            emit_native_line=lambda _: None,
            steering_requested=lambda: False,
            consume_steering=lambda: [],
            stop_requested=lambda: False,
        )
        assert res.interrupted is True
        assert "time limit" in res.answer.lower()
        assert not transport.is_alive()
    finally:
        transport.close()

    monkeypatch.setenv("MOCK_ACP_MODE", "slow_cancel")
    t_int = ACPPersistentTransport("agy", cwd=tmp_path, executable=str(script))
    try:
        t_int.warm()
        saw_partial = threading.Event()
        stop_evt = threading.Event()

        def trigger_interrupt() -> None:
            if saw_partial.wait(timeout=5.0):
                stop_evt.set()
                t_int.interrupt()

        worker = threading.Thread(target=trigger_interrupt, daemon=True)
        worker.start()

        def on_native(line: str) -> None:
            if "partial-before-cancel" in line:
                saw_partial.set()

        res_int = t_int.run_turn(
            _make_turn_request(tmp_path, "cancel via interrupt"),
            emit_event_fn=lambda _: None,
            emit_native_line=on_native,
            steering_requested=lambda: False,
            consume_steering=lambda: [],
            stop_requested=stop_evt.is_set,
        )
        worker.join(timeout=2.0)
        assert res_int.interrupted is True
    finally:
        t_int.close()


def test_mid_turn_steering_reprompts_same_warm_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    script, trace_file = _make_mock_acp(tmp_path)
    monkeypatch.setenv("MOCK_ACP_TRACE", str(trace_file))
    monkeypatch.setenv("MOCK_ACP_MODE", "slow_cancel")

    transport = ACPPersistentTransport("agy", cwd=tmp_path, executable=str(script))
    steer_ready = threading.Event()
    pending_steers: list[dict[str, Any]] = [
        {"id": "steer-1", "mode": "steer", "message": "Switch to method B immediately"}
    ]
    events: list[dict[str, Any]] = []

    def on_native(line: str) -> None:
        if "partial-before-cancel" in line:
            steer_ready.set()

    def consume() -> list[dict[str, Any]]:
        if not steer_ready.is_set() or not pending_steers:
            return []
        claimed = list(pending_steers)
        pending_steers.clear()
        return claimed

    try:
        transport.warm()
        warm_pid = transport.pid
        res = transport.run_turn(
            _make_turn_request(tmp_path, "initial plan A"),
            emit_event_fn=events.append,
            emit_native_line=on_native,
            steering_requested=lambda: steer_ready.is_set() and bool(pending_steers),
            consume_steering=consume,
            stop_requested=lambda: False,
        )
        assert transport.pid == warm_pid
        assert res.interrupted is False
        assert "Switch to method B immediately" in res.answer
        assert f"turn=2 pid={warm_pid}" in res.answer
        assert "partial-before-cancel" not in res.answer
    finally:
        transport.close()

    assert any(
        e.get("type") == "activity" and e.get("state") == "steering" for e in events
    )
    records = _read_trace(trace_file)
    methods = [r["rx"]["method"] for r in records if "rx" in r and "method" in r["rx"]]
    assert methods == [
        "initialize",
        "session/new",
        "session/prompt",
        "session/cancel",
        "session/prompt",
    ]
    prompts = [
        r["rx"]["params"]["prompt"][0]["text"]
        for r in records
        if "rx" in r and r["rx"].get("method") == "session/prompt"
    ]
    assert prompts[0] == "initial plan A"
    assert "DIRECT USER STEERING" in prompts[1]
    assert "Switch to method B immediately" in prompts[1]


@pytest.mark.parametrize("mode", ["non_json", "exit_immediately"])
def test_persistent_fallback_on_non_json_or_immediate_exit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    script, _ = _make_mock_acp(tmp_path)
    monkeypatch.setenv("MOCK_ACP_MODE", mode)
    transport = ACPPersistentTransport("agy", cwd=tmp_path, executable=str(script))
    t0 = time.monotonic()
    with pytest.raises(PersistentFallbackError):
        transport.warm()
    assert time.monotonic() - t0 < 5.0
    assert not transport.is_alive()


def test_auth_required_missing_binary_permission_error_and_stderr_cap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    script, trace_file = _make_mock_acp(tmp_path)
    monkeypatch.setenv("MOCK_ACP_TRACE", str(trace_file))
    monkeypatch.setenv("MOCK_ACP_AUTH_REQUIRED", "1")
    t_auth = ACPPersistentTransport("agy", cwd=tmp_path, executable=str(script))
    with pytest.raises(PersistentFallbackError, match="authentication"):
        t_auth.warm()
    assert not t_auth.is_alive()

    t_missing = ACPPersistentTransport(
        "grok", cwd=tmp_path, executable=str(tmp_path / "does-not-exist-acp")
    )
    with pytest.raises(PersistentFallbackError, match="Failed to launch"):
        t_missing.warm()

    monkeypatch.delenv("MOCK_ACP_AUTH_REQUIRED", raising=False)
    monkeypatch.setenv("MOCK_ACP_ASK_PERM", "1")
    monkeypatch.setenv("MOCK_ACP_STDERR_FLOOD", "1")
    trace_file.unlink(missing_ok=True)
    t_perm = ACPPersistentTransport("agy", cwd=tmp_path, executable=str(script))
    try:
        t_perm.warm()
        res = t_perm.run_turn(
            _make_turn_request(tmp_path, "perm check"),
            emit_event_fn=lambda _: None,
            emit_native_line=lambda _: None,
            steering_requested=lambda: False,
            consume_steering=lambda: [],
            stop_requested=lambda: False,
        )
        assert "reply:perm check" in res.answer
        # Allow stderr reader thread to finish draining the 30KB flood.
        deadline = time.monotonic() + 2.0
        while "TAIL_MARKER_END" not in t_perm._stderr_tail(200) and time.monotonic() < deadline:
            time.sleep(0.02)
        assert len(t_perm._stderr_buf) <= _STDERR_CAP_BYTES
        assert "TAIL_MARKER_END" in t_perm._stderr_tail(200)
    finally:
        t_perm.close()

    records = _read_trace(trace_file)
    perm_replies = [r["perm_reply"] for r in records if "perm_reply" in r]
    assert len(perm_replies) == 1
    assert perm_replies[0]["result"]["outcome"] == {
        "outcome": "selected",
        "optionId": "allow-1",
    }

    monkeypatch.delenv("MOCK_ACP_ASK_PERM", raising=False)
    monkeypatch.delenv("MOCK_ACP_STDERR_FLOOD", raising=False)
    monkeypatch.setenv("MOCK_ACP_PROMPT_ERROR", "1")
    t_err = ACPPersistentTransport("agy", cwd=tmp_path, executable=str(script))
    try:
        t_err.warm()
        with pytest.raises(RuntimeError, match="model boom"):
            t_err.run_turn(
                _make_turn_request(tmp_path, "fail turn"),
                emit_event_fn=lambda _: None,
                emit_native_line=lambda _: None,
                steering_requested=lambda: False,
                consume_steering=lambda: [],
                stop_requested=lambda: False,
            )
    finally:
        t_err.close()


def test_post_completion_steering_and_initialize_timeout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    script, trace_file = _make_mock_acp(tmp_path)
    monkeypatch.setenv("MOCK_ACP_TRACE", str(trace_file))
    transport = ACPPersistentTransport("agy", cwd=tmp_path, executable=str(script))
    boundary_steers: list[dict[str, Any]] = [
        {"id": "steer-b1", "mode": "steer", "message": "Also verify boundary condition"}
    ]

    def consume() -> list[dict[str, Any]]:
        if not boundary_steers:
            return []
        items = list(boundary_steers)
        boundary_steers.clear()
        return items

    try:
        transport.warm()
        warm_pid = transport.pid
        res = transport.run_turn(
            _make_turn_request(tmp_path, "base calculation"),
            emit_event_fn=lambda _: None,
            emit_native_line=lambda _: None,
            steering_requested=lambda: False,
            consume_steering=consume,
            stop_requested=lambda: False,
        )
        assert transport.pid == warm_pid
        assert "Also verify boundary condition" in res.answer
        assert f"turn=2 pid={warm_pid}" in res.answer
        # Total usage summed across both rounds: (100+200, 25+50, 40+80).
        assert res.usage == {
            "input_tokens": 300,
            "output_tokens": 75,
            "cached_read_tokens": 120,
        }
    finally:
        transport.close()

    monkeypatch.setenv("MOCK_ACP_MODE", "hang_init")
    t_hang = ACPPersistentTransport("agy", cwd=tmp_path, executable=str(script))
    monkeypatch.setattr(t_hang, "_INIT_TIMEOUT_SECONDS", 0.25)
    monkeypatch.setattr(t_hang, "_POLL_INTERVAL_SECONDS", 0.05)
    with pytest.raises(PersistentFallbackError, match="timed out"):
        t_hang.warm()
    assert not t_hang.is_alive()
