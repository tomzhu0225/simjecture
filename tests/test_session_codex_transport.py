"""Tests for persistent CodexAppServerTransport (codex and codex-glm)."""

from __future__ import annotations

import json
import os
import stat
import sys
import threading
from pathlib import Path
from typing import Any

import pytest

from conjecture_solver.session_pool.codex_transport import (
    CodexAppServerTransport,
    _resolve_app_server_command,
)
from conjecture_solver.session_pool.types import (
    PersistentFallbackError,
    SessionTransport,
    TurnRequest,
)

_MOCK_SERVER_BODY = '''\
import json
import os
import sys
from pathlib import Path

mode = os.environ.get("MOCK_CODEX_MODE", "normal")
trace_path = Path(os.environ["MOCK_CODEX_TRACE"])


def record(entry: dict) -> None:
    with trace_path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry) + "\\n")


def send(obj: dict) -> None:
    sys.stdout.write(json.dumps(obj) + "\\n")
    sys.stdout.flush()


record({"event": "started", "pid": os.getpid(), "argv": sys.argv[1:]})

if mode == "non_json":
    sys.stdout.write("error: unrecognized subcommand 'app-server'\\n")
    sys.stdout.flush()
    sys.exit(2)

if mode == "exit_immediately":
    sys.stderr.write("fatal startup failure\\n")
    sys.stderr.flush()
    sys.exit(1)

active_thread_id = "thr_mock_1"
active_turn_id = ""
turn_seq = 0

for raw in sys.stdin:
    line = raw.strip()
    if not line:
        continue
    msg = json.loads(line)
    record({"event": "recv", "pid": os.getpid(), "msg": msg})
    method = msg.get("method")
    req_id = msg.get("id")
    params = msg.get("params") or {}

    if method == "initialize":
        if mode == "init_error":
            send({"id": req_id, "error": {"code": -32000, "message": "init rejected"}})
            continue
        send({"id": req_id, "result": {"userAgent": "mock-codex/0.172.0"}})
    elif method == "initialized":
        continue
    elif method == "thread/start":
        active_thread_id = "thr_started_1"
        send({"id": req_id, "result": {"thread": {"id": active_thread_id}}})
    elif method == "thread/resume":
        if mode == "resume_error":
            send({"id": req_id, "error": {"code": -32001, "message": "thread not found"}})
            continue
        active_thread_id = params["threadId"]
        send({"id": req_id, "result": {"thread": {"id": active_thread_id}}})
    elif method == "turn/start":
        turn_seq += 1
        active_turn_id = f"turn_{turn_seq}"
        text = params["input"][0]["text"]
        send({"id": req_id, "result": {"turn": {"id": active_turn_id, "status": "inProgress"}}})
        send(
            {
                "method": "turn/started",
                "params": {
                    "threadId": active_thread_id,
                    "turn": {"id": active_turn_id, "status": "inProgress"},
                },
            }
        )
        if "WAIT_FOR_STEER" in text:
            send(
                {
                    "method": "item/agentMessage/delta",
                    "params": {
                        "threadId": active_thread_id,
                        "turnId": active_turn_id,
                        "itemId": f"msg_{turn_seq}",
                        "delta": "Working on initial task. ",
                    },
                }
            )
            continue
        if "WAIT_FOR_INTERRUPT" in text:
            send(
                {
                    "method": "item/agentMessage/delta",
                    "params": {
                        "threadId": active_thread_id,
                        "turnId": active_turn_id,
                        "itemId": f"msg_{turn_seq}",
                        "delta": "Partial before stop",
                    },
                }
            )
            continue
'''

_MOCK_SERVER_BODY += '''\
        if "NON_DELTA_ONLY" in text:
            send(
                {
                    "method": "item/completed",
                    "params": {
                        "threadId": active_thread_id,
                        "turnId": active_turn_id,
                        "item": {
                            "type": "agentMessage",
                            "id": f"msg_{turn_seq}",
                            "text": "Non-delta final answer",
                        },
                    },
                }
            )
            send(
                {
                    "method": "turn/completed",
                    "params": {
                        "threadId": active_thread_id,
                        "turn": {"id": active_turn_id, "status": "completed", "items": []},
                    },
                }
            )
            continue
        if "WITH_REASONING" in text:
            send(
                {
                    "method": "item/reasoning/textDelta",
                    "params": {
                        "threadId": active_thread_id,
                        "turnId": active_turn_id,
                        "itemId": "r1",
                        "delta": "TOP_SECRET_COT_1",
                    },
                }
            )
            send(
                {
                    "method": "item/reasoning/summaryTextDelta",
                    "params": {
                        "threadId": active_thread_id,
                        "turnId": active_turn_id,
                        "itemId": "r1",
                        "delta": "TOP_SECRET_COT_2",
                    },
                }
            )
            send(
                {
                    "method": "item/completed",
                    "params": {
                        "threadId": active_thread_id,
                        "turnId": active_turn_id,
                        "item": {
                            "type": "reasoning",
                            "id": "r1",
                            "content": ["TOP_SECRET_COT_3"],
                            "summary": ["TOP_SECRET_COT_4"],
                        },
                    },
                }
            )
            send(
                {
                    "method": "item/agentMessage/delta",
                    "params": {
                        "threadId": active_thread_id,
                        "turnId": active_turn_id,
                        "itemId": "m1",
                        "delta": "Public answer only",
                    },
                }
            )
            send(
                {
                    "method": "turn/completed",
                    "params": {
                        "threadId": active_thread_id,
                        "turn": {
                            "id": active_turn_id,
                            "status": "completed",
                            "items": [
                                {
                                    "type": "reasoning",
                                    "id": "r1",
                                    "content": ["TOP_SECRET_COT_5"],
                                    "summary": ["TOP_SECRET_COT_6"],
                                },
                                {
                                    "type": "agentMessage",
                                    "id": "m1",
                                    "text": "Public answer only",
                                },
                            ],
                        },
                    },
                }
            )
            continue
        if "FAIL_TURN" in text:
            send(
                {
                    "method": "error",
                    "params": {
                        "threadId": active_thread_id,
                        "turnId": active_turn_id,
                        "willRetry": False,
                        "error": {"message": "Upstream rejected sk-supersecret1234567890"},
                    },
                }
            )
            send(
                {
                    "method": "turn/completed",
                    "params": {
                        "threadId": active_thread_id,
                        "turn": {"id": active_turn_id, "status": "failed", "items": []},
                    },
                }
            )
            continue
'''

_MOCK_SERVER_BODY += '''\
        reply = f"Reply #{turn_seq}: {text}"
        send(
            {
                "method": "item/agentMessage/delta",
                "params": {
                    "threadId": active_thread_id,
                    "turnId": active_turn_id,
                    "itemId": f"msg_{turn_seq}",
                    "delta": f"Reply #{turn_seq}: ",
                },
            }
        )
        send(
            {
                "method": "item/agentMessage/delta",
                "params": {
                    "threadId": active_thread_id,
                    "turnId": active_turn_id,
                    "itemId": f"msg_{turn_seq}",
                    "delta": text,
                },
            }
        )
        send(
            {
                "method": "item/completed",
                "params": {
                    "threadId": active_thread_id,
                    "turnId": active_turn_id,
                    "item": {"type": "agentMessage", "id": f"msg_{turn_seq}", "text": reply},
                },
            }
        )
        send(
            {
                "method": "thread/tokenUsage/updated",
                "params": {
                    "threadId": active_thread_id,
                    "turnId": active_turn_id,
                    "tokenUsage": {
                        "last": {
                            "inputTokens": 120 * turn_seq,
                            "cachedInputTokens": 80 * turn_seq,
                            "outputTokens": 45 * turn_seq,
                            "reasoningOutputTokens": 15 * turn_seq,
                            "totalTokens": 165 * turn_seq,
                        },
                        "total": {
                            "inputTokens": 120 * turn_seq,
                            "cachedInputTokens": 80 * turn_seq,
                            "outputTokens": 45 * turn_seq,
                            "reasoningOutputTokens": 15 * turn_seq,
                            "totalTokens": 165 * turn_seq,
                        },
                    },
                },
            }
        )
        send(
            {
                "method": "turn/completed",
                "params": {
                    "threadId": active_thread_id,
                    "turn": {"id": active_turn_id, "status": "completed", "items": []},
                },
            }
        )
    elif method == "turn/steer":
        if mode == "steer_error":
            send({"id": req_id, "error": {"code": -32002, "message": "turn already closing"}})
            send(
                {
                    "method": "turn/completed",
                    "params": {
                        "threadId": active_thread_id,
                        "turn": {"id": active_turn_id, "status": "completed", "items": []},
                    },
                }
            )
            continue
        steer_text = params["input"][0]["text"]
        send({"id": req_id, "result": {"turnId": active_turn_id}})
        send(
            {
                "method": "item/agentMessage/delta",
                "params": {
                    "threadId": active_thread_id,
                    "turnId": active_turn_id,
                    "itemId": f"msg_steer_{turn_seq}",
                    "delta": f"Steered -> {steer_text}",
                },
            }
        )
        send(
            {
                "method": "item/completed",
                "params": {
                    "threadId": active_thread_id,
                    "turnId": active_turn_id,
                    "item": {
                        "type": "agentMessage",
                        "id": f"msg_steer_{turn_seq}",
                        "text": f"Steered -> {steer_text}",
                    },
                },
            }
        )
        send(
            {
                "method": "turn/completed",
                "params": {
                    "threadId": active_thread_id,
                    "turn": {"id": active_turn_id, "status": "completed", "items": []},
                },
            }
        )
    elif method == "turn/interrupt":
        send({"id": req_id, "result": {}})
        send(
            {
                "method": "turn/completed",
                "params": {
                    "threadId": active_thread_id,
                    "turn": {"id": active_turn_id, "status": "interrupted", "items": []},
                },
            }
        )
'''


def _write_mock_codex(tmp_path: Path, name: str = "mock-codex") -> Path:
    script = tmp_path / name
    script.write_text(f"#!{sys.executable}\n{_MOCK_SERVER_BODY}", encoding="utf-8")
    script.chmod(script.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return script


def _make_request(
    tmp_path: Path,
    prompt: str,
    *,
    wall_seconds: float | None = None,
    model: str | None = None,
    reasoning_effort: str | None = None,
    config: dict[str, Any] | None = None,
) -> TurnRequest:
    turn_dir = tmp_path / "turn"
    turn_dir.mkdir(exist_ok=True)
    prompt_file = turn_dir / "prompt.txt"
    prompt_file.write_text(prompt, encoding="utf-8")
    return TurnRequest(
        turn_dir=turn_dir,
        prompt=prompt,
        prompt_file=prompt_file,
        events_path=turn_dir / "events.jsonl",
        native_log_path=turn_dir / "response.json",
        config=config or {"backend": "codex"},
        cwd=tmp_path,
        extra_dirs=(),
        workspace_root=tmp_path,
        project_id="proj-1",
        wall_seconds=wall_seconds,
        model=model,
        reasoning_effort=reasoning_effort,
    )


def _read_trace(trace_path: Path) -> list[dict[str, Any]]:
    if not trace_path.exists():
        return []
    return [
        json.loads(line)
        for line in trace_path.read_text(encoding="utf-8").splitlines()
        if line
    ]


def test_codex_warm_and_multi_turn_single_pid(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mock_bin = _write_mock_codex(tmp_path)
    trace = tmp_path / "trace.jsonl"
    monkeypatch.setenv("MOCK_CODEX_TRACE", str(trace))
    monkeypatch.setenv("MOCK_CODEX_MODE", "normal")

    transport: SessionTransport = CodexAppServerTransport(
        "codex",
        cwd=tmp_path,
        model="gpt-5.3-codex",
        reasoning_effort="high",
        executable=str(mock_bin),
    )
    try:
        tid = transport.warm()
        assert tid == "thr_started_1"
        assert transport.cursor == "thr_started_1"
        assert transport.is_alive()
        first_pid = transport.pid
        assert isinstance(first_pid, int) and first_pid > 0

        events1: list[dict[str, Any]] = []
        native1: list[str] = []
        res1 = transport.run_turn(
            _make_request(tmp_path, "first question"),
            emit_event_fn=events1.append,
            emit_native_line=native1.append,
            steering_requested=lambda: False,
            consume_steering=lambda: [],
            stop_requested=lambda: False,
        )
        assert res1.answer == "Reply #1: first question"
        assert res1.cursor == "thr_started_1"
        assert res1.interrupted is False
        assert res1.usage == {
            "input_tokens": 120,
            "cached_input_tokens": 80,
            "output_tokens": 45,
            "reasoning_output_tokens": 15,
        }
        assert any(e.get("type") == "usage" and e.get("cached_input_tokens") == 80 for e in events1)
        assert any("item/agentMessage/delta" in line for line in native1)

        events2: list[dict[str, Any]] = []
        native2: list[str] = []
        res2 = transport.run_turn(
            _make_request(tmp_path, "second question"),
            emit_event_fn=events2.append,
            emit_native_line=native2.append,
            steering_requested=lambda: False,
            consume_steering=lambda: [],
            stop_requested=lambda: False,
        )
        assert res2.answer == "Reply #2: second question"
        assert transport.pid == first_pid
        assert res2.usage["input_tokens"] == 240
    finally:
        transport.close()

    assert not transport.is_alive()
    assert transport.pid is None
    records = _read_trace(trace)
    started = [r for r in records if r["event"] == "started"]
    assert len(started) == 1
    assert started[0]["argv"] == ["app-server", "--stdio"]
    methods = [r["msg"]["method"] for r in records if r["event"] == "recv"]
    assert methods == ["initialize", "initialized", "thread/start", "turn/start", "turn/start"]
    recv_by_method = {r["msg"]["method"]: r["msg"] for r in records if r["event"] == "recv"}
    assert recv_by_method["thread/start"]["params"]["approvalPolicy"] == "never"
    assert recv_by_method["thread/start"]["params"]["sandbox"] == "danger-full-access"
    assert recv_by_method["thread/start"]["params"]["model"] == "gpt-5.3-codex"
    assert recv_by_method["turn/start"]["params"]["effort"] == "high"


def test_codex_thread_resume_and_fallback_to_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mock_bin = _write_mock_codex(tmp_path)
    trace = tmp_path / "resume_trace.jsonl"
    monkeypatch.setenv("MOCK_CODEX_TRACE", str(trace))
    monkeypatch.setenv("MOCK_CODEX_MODE", "normal")

    transport = CodexAppServerTransport(
        "codex",
        cwd=tmp_path,
        executable=str(mock_bin),
        initial_cursor="thr_existing_42",
    )
    try:
        assert transport.warm() == "thr_existing_42"
        assert transport.cursor == "thr_existing_42"
    finally:
        transport.close()

    methods = [r["msg"]["method"] for r in _read_trace(trace) if r["event"] == "recv"]
    assert methods == ["initialize", "initialized", "thread/resume"]

    # When thread/resume returns JSON-RPC error, warm() falls back to thread/start.
    fallback_trace = tmp_path / "resume_fallback_trace.jsonl"
    monkeypatch.setenv("MOCK_CODEX_TRACE", str(fallback_trace))
    monkeypatch.setenv("MOCK_CODEX_MODE", "resume_error")
    transport2 = CodexAppServerTransport(
        "codex",
        cwd=tmp_path,
        executable=str(mock_bin),
        initial_cursor="thr_missing",
    )
    try:
        assert transport2.warm() == "thr_started_1"
    finally:
        transport2.close()
    fb_methods = [r["msg"]["method"] for r in _read_trace(fallback_trace) if r["event"] == "recv"]
    assert fb_methods == ["initialize", "initialized", "thread/resume", "thread/start"]


def test_codex_native_turn_steer_and_error_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mock_bin = _write_mock_codex(tmp_path)
    trace = tmp_path / "steer_trace.jsonl"
    monkeypatch.setenv("MOCK_CODEX_TRACE", str(trace))
    monkeypatch.setenv("MOCK_CODEX_MODE", "normal")

    steer_ready = threading.Event()
    steer_items = [{"id": "s1", "mode": "steer", "message": "Switch to RK4"}]

    def emit_native(line: str) -> None:
        if "Working on initial task." in line:
            steer_ready.set()

    def consume() -> list[dict[str, Any]]:
        if steer_ready.is_set() and steer_items:
            items = list(steer_items)
            steer_items.clear()
            return items
        return []

    events: list[dict[str, Any]] = []
    transport = CodexAppServerTransport("codex", cwd=tmp_path, executable=str(mock_bin))
    try:
        res = transport.run_turn(
            _make_request(tmp_path, "WAIT_FOR_STEER"),
            emit_event_fn=events.append,
            emit_native_line=emit_native,
            steering_requested=lambda: steer_ready.is_set() and bool(steer_items),
            consume_steering=consume,
            stop_requested=lambda: False,
        )
    finally:
        transport.close()

    assert "Switch to RK4" in res.answer
    assert any(e.get("type") == "activity" and e.get("state") == "steering" for e in events)
    recvs = [r["msg"] for r in _read_trace(trace) if r["event"] == "recv"]
    steer_reqs = [m for m in recvs if m.get("method") == "turn/steer"]
    assert len(steer_reqs) == 1
    assert steer_reqs[0]["params"]["expectedTurnId"] == "turn_1"
    assert steer_reqs[0]["params"]["threadId"] == "thr_started_1"
    assert "Switch to RK4" in steer_reqs[0]["params"]["input"][0]["text"]

    # When turn/steer returns a JSON-RPC error, transport starts a follow-up turn/start.
    fb_trace = tmp_path / "steer_fallback_trace.jsonl"
    monkeypatch.setenv("MOCK_CODEX_TRACE", str(fb_trace))
    monkeypatch.setenv("MOCK_CODEX_MODE", "steer_error")
    fb_ready = threading.Event()
    fb_items = [{"id": "s2", "mode": "steer", "message": "Fallback steer"}]

    def fb_native(line: str) -> None:
        if "Working on initial task." in line:
            fb_ready.set()

    def fb_consume() -> list[dict[str, Any]]:
        if fb_ready.is_set() and fb_items:
            items = list(fb_items)
            fb_items.clear()
            return items
        return []

    transport2 = CodexAppServerTransport("codex", cwd=tmp_path, executable=str(mock_bin))
    try:
        res2 = transport2.run_turn(
            _make_request(tmp_path, "WAIT_FOR_STEER"),
            emit_event_fn=lambda _: None,
            emit_native_line=fb_native,
            steering_requested=lambda: fb_ready.is_set() and bool(fb_items),
            consume_steering=fb_consume,
            stop_requested=lambda: False,
        )
    finally:
        transport2.close()

    assert "Fallback steer" in res2.answer
    fb_methods = [r["msg"]["method"] for r in _read_trace(fb_trace) if r["event"] == "recv"]
    assert fb_methods.count("turn/steer") == 1
    assert fb_methods.count("turn/start") == 2


def test_codex_boundary_steering_runs_followup_turn(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mock_bin = _write_mock_codex(tmp_path)
    trace = tmp_path / "boundary_steer.jsonl"
    monkeypatch.setenv("MOCK_CODEX_TRACE", str(trace))
    monkeypatch.setenv("MOCK_CODEX_MODE", "normal")

    boundary_items = [{"id": "b1", "mode": "steer", "message": "Also check conservation"}]
    calls = {"consume": 0}

    def consume() -> list[dict[str, Any]]:
        calls["consume"] += 1
        if calls["consume"] == 1:
            items = list(boundary_items)
            boundary_items.clear()
            return items
        return []

    transport = CodexAppServerTransport("codex", cwd=tmp_path, executable=str(mock_bin))
    try:
        res = transport.run_turn(
            _make_request(tmp_path, "initial run"),
            emit_event_fn=lambda _: None,
            emit_native_line=lambda _: None,
            steering_requested=lambda: False,
            consume_steering=consume,
            stop_requested=lambda: False,
        )
    finally:
        transport.close()

    assert "Also check conservation" in res.answer
    methods = [r["msg"]["method"] for r in _read_trace(trace) if r["event"] == "recv"]
    assert methods.count("turn/start") == 2


def test_codex_turn_interrupt_on_stop_and_timeout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mock_bin = _write_mock_codex(tmp_path)
    trace = tmp_path / "interrupt_trace.jsonl"
    monkeypatch.setenv("MOCK_CODEX_TRACE", str(trace))
    monkeypatch.setenv("MOCK_CODEX_MODE", "normal")

    stop_flag = threading.Event()

    def on_native(line: str) -> None:
        if "Partial before stop" in line:
            stop_flag.set()

    transport = CodexAppServerTransport("codex", cwd=tmp_path, executable=str(mock_bin))
    try:
        pid_before = None
        transport.warm()
        pid_before = transport.pid
        res = transport.run_turn(
            _make_request(tmp_path, "WAIT_FOR_INTERRUPT"),
            emit_event_fn=lambda _: None,
            emit_native_line=on_native,
            steering_requested=lambda: False,
            consume_steering=lambda: [],
            stop_requested=stop_flag.is_set,
        )
        assert res.interrupted is True
        assert res.cursor == "thr_started_1"
        assert "Partial before stop" in res.answer
        assert transport.is_alive()
        assert transport.pid == pid_before

        # Wall-seconds timeout also triggers turn/interrupt cleanly.
        res_to = transport.run_turn(
            _make_request(tmp_path, "WAIT_FOR_INTERRUPT", wall_seconds=0.1),
            emit_event_fn=lambda _: None,
            emit_native_line=lambda _: None,
            steering_requested=lambda: False,
            consume_steering=lambda: [],
            stop_requested=lambda: False,
        )
        assert res_to.interrupted is True
        assert transport.is_alive()
    finally:
        transport.close()

    interrupts = [
        r["msg"]
        for r in _read_trace(trace)
        if r["event"] == "recv" and r["msg"].get("method") == "turn/interrupt"
    ]
    assert len(interrupts) == 2
    assert interrupts[0]["params"] == {"threadId": "thr_started_1", "turnId": "turn_1"}


def test_codex_non_delta_reasoning_sanitization_and_failed_turn(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mock_bin = _write_mock_codex(tmp_path)
    trace = tmp_path / "misc_trace.jsonl"
    monkeypatch.setenv("MOCK_CODEX_TRACE", str(trace))
    monkeypatch.setenv("MOCK_CODEX_MODE", "normal")

    transport = CodexAppServerTransport("codex", cwd=tmp_path, executable=str(mock_bin))
    try:
        res_nd = transport.run_turn(
            _make_request(tmp_path, "NON_DELTA_ONLY"),
            emit_event_fn=lambda _: None,
            emit_native_line=lambda _: None,
            steering_requested=lambda: False,
            consume_steering=lambda: [],
            stop_requested=lambda: False,
        )
        assert res_nd.answer == "Non-delta final answer"

        events_r: list[dict[str, Any]] = []
        native_r: list[str] = []
        res_r = transport.run_turn(
            _make_request(tmp_path, "WITH_REASONING"),
            emit_event_fn=events_r.append,
            emit_native_line=native_r.append,
            steering_requested=lambda: False,
            consume_steering=lambda: [],
            stop_requested=lambda: False,
        )
        assert res_r.answer == "Public answer only"
        combined_logs = "\n".join(native_r) + "\n" + json.dumps(events_r)
        assert "TOP_SECRET_COT" not in combined_logs

        with pytest.raises(RuntimeError) as exc_info:
            transport.run_turn(
                _make_request(tmp_path, "FAIL_TURN"),
                emit_event_fn=lambda _: None,
                emit_native_line=lambda _: None,
                steering_requested=lambda: False,
                consume_steering=lambda: [],
                stop_requested=lambda: False,
            )
        assert "sk-supersecret1234567890" not in str(exc_info.value)
        assert "[redacted]" in str(exc_info.value)
    finally:
        transport.close()


def test_codex_glm_profile_resolution_and_model_provider(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    codex_home = tmp_path / "codex_home"
    codex_home.mkdir()
    catalog_path = codex_home / "glm.json"
    catalog_path.write_text("{}", encoding="utf-8")
    (codex_home / "glm.config.toml").write_text(
        'model_provider = "ZAI"\n'
        f'model_catalog_json = "{catalog_path}"\n'
        'api_key = "sk-never-touch-this-secret"\n',
        encoding="utf-8",
    )

    # Mock codex executable, direct-cn pass-through wrapper, and codex-glm wrapper.
    mock_codex = _write_mock_codex(bin_dir, name="codex")
    direct_cn = bin_dir / "direct-cn"
    direct_cn.write_text('#!/usr/bin/env bash\nexec "$@"\n', encoding="utf-8")
    direct_cn.chmod(0o755)
    codex_glm = bin_dir / "codex-glm"
    codex_glm.write_text(
        f'#!/usr/bin/env bash\nexec {direct_cn} {mock_codex} --profile glm "$@"\n',
        encoding="utf-8",
    )
    codex_glm.chmod(0o755)

    monkeypatch.setenv("CODEX_HOME", str(codex_home))
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}")

    cmd, provider = _resolve_app_server_command("codex-glm")
    assert provider == "ZAI"
    assert cmd == [
        "direct-cn",
        str(mock_codex),
        "app-server",
        "-c",
        'model_provider="ZAI"',
        "-c",
        f'model_catalog_json="{catalog_path}"',
        "--stdio",
    ]
    assert "sk-never-touch-this-secret" not in " ".join(cmd)

    # End-to-end warm + turn passes modelProvider="ZAI" in thread/start.
    trace = tmp_path / "glm_trace.jsonl"
    monkeypatch.setenv("MOCK_CODEX_TRACE", str(trace))
    monkeypatch.setenv("MOCK_CODEX_MODE", "normal")
    transport = CodexAppServerTransport("codex-glm", cwd=tmp_path, model="glm-5")
    try:
        assert transport.warm() == "thr_started_1"
    finally:
        transport.close()

    recvs = [r["msg"] for r in _read_trace(trace) if r["event"] == "recv"]
    thread_start = next(m for m in recvs if m["method"] == "thread/start")
    assert thread_start["params"]["modelProvider"] == "ZAI"
    assert thread_start["params"]["model"] == "glm-5"

    # Custom test binary (not wrapping --profile glm) runs directly.
    custom_bin = _write_mock_codex(tmp_path, name="custom-glm-server")
    custom_cmd, custom_provider = _resolve_app_server_command("codex-glm", str(custom_bin))
    assert custom_cmd == [str(custom_bin), "app-server", "--stdio"]
    assert custom_provider is None

    # Missing glm.config.toml -> PersistentFallbackError.
    (codex_home / "glm.config.toml").unlink()
    with pytest.raises(PersistentFallbackError):
        _resolve_app_server_command("codex-glm")

    # Missing direct-cn -> PersistentFallbackError.
    (codex_home / "glm.config.toml").write_text('model_provider = "ZAI"\n', encoding="utf-8")
    direct_cn.unlink()
    monkeypatch.setenv("PATH", str(bin_dir))
    with pytest.raises(PersistentFallbackError):
        _resolve_app_server_command("codex-glm")


@pytest.mark.parametrize("mode", ["non_json", "exit_immediately", "init_error"])
def test_codex_startup_failures_raise_persistent_fallback_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    mock_bin = _write_mock_codex(tmp_path)
    trace = tmp_path / f"fail_{mode}.jsonl"
    monkeypatch.setenv("MOCK_CODEX_TRACE", str(trace))
    monkeypatch.setenv("MOCK_CODEX_MODE", mode)

    transport = CodexAppServerTransport("codex", cwd=tmp_path, executable=str(mock_bin))
    with pytest.raises(PersistentFallbackError):
        transport.warm()
    assert not transport.is_alive()
    assert transport.pid is None


def test_codex_missing_executable_and_direct_interrupt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    missing = CodexAppServerTransport(
        "codex", cwd=tmp_path, executable=str(tmp_path / "does-not-exist")
    )
    with pytest.raises(PersistentFallbackError):
        missing.warm()

    mock_bin = _write_mock_codex(tmp_path)
    trace = tmp_path / "direct_interrupt.jsonl"
    monkeypatch.setenv("MOCK_CODEX_TRACE", str(trace))
    monkeypatch.setenv("MOCK_CODEX_MODE", "normal")

    transport = CodexAppServerTransport("codex", cwd=tmp_path, executable=str(mock_bin))
    try:
        def trigger_interrupt(line: str) -> None:
            if "Partial before stop" in line:
                threading.Thread(target=transport.interrupt, daemon=True).start()

        res = transport.run_turn(
            _make_request(tmp_path, "WAIT_FOR_INTERRUPT"),
            emit_event_fn=lambda _: None,
            emit_native_line=trigger_interrupt,
            steering_requested=lambda: False,
            consume_steering=lambda: [],
            stop_requested=lambda: False,
        )
        assert res.interrupted is True
        assert transport.is_alive()
    finally:
        transport.close()
