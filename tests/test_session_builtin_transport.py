"""Integration tests for BuiltinPersistentTransport and workspace_stdio_worker."""

from __future__ import annotations

import contextlib
import json
import os
import threading
import time
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from conjecture_solver.session_pool.builtin_transport import BuiltinPersistentTransport
from conjecture_solver.session_pool.types import (
    PersistentFallbackError,
    SessionTransport,
    TurnRequest,
    TurnResult,
)
from conjecture_solver.web.workspace import Workspace


class _MockProviderState:
    def __init__(self) -> None:
        self.requests: list[dict[str, Any]] = []
        self.slow_entered = threading.Event()
        self.slow_release = threading.Event()
        self.secret = "sk-super-secret-builtin-key"

    def reset(self) -> None:
        self.requests.clear()
        self.slow_entered.clear()
        self.slow_release.clear()


@pytest.fixture
def mock_openai_provider() -> Iterator[tuple[str, _MockProviderState]]:
    """In-process OpenAI-compatible HTTP peer supporting fast, DeepSeek, and slow turns."""
    pytest.importorskip("smolagents")
    state = _MockProviderState()

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        disable_nagle_algorithm = True

        def log_message(self, format: str, *args: Any) -> None:
            del format, args

        def _respond(self, payload: dict[str, Any], status: int = 200) -> None:
            raw = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            with contextlib.suppress(BrokenPipeError, ConnectionResetError):
                self.wfile.write(raw)

        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers.get("Content-Length", "0"))
            request = json.loads(self.rfile.read(length))
            state.requests.append(request)
            messages = request.get("messages", [])
            model_name = str(request.get("model") or "fixture-model")
            deepseek = "deepseek" in model_name.lower()
            if (
                deepseek
                and request.get("tools")
                and any(
                    m.get("role") == "assistant" and not m.get("reasoning_content")
                    for m in messages
                )
            ):
                self._respond({"error": {"message": "Missing reasoning_content"}}, status=400)
                return

            latest_text = json.dumps(messages[-1].get("content", "")) if messages else ""
            latest_request = latest_text.rsplit("CURRENT USER REQUEST:", 1)[-1]
            if "SLOW_TURN" in latest_request:
                state.slow_entered.set()
                state.slow_release.wait(timeout=10.0)
                self.close_connection = True
                return

            turn_idx = len(state.requests)
            answer = f"Reply #{turn_idx} from mock provider"
            message: dict[str, Any] = {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {
                        "id": f"call-{turn_idx}",
                        "type": "function",
                        "function": {
                            "name": "final_answer",
                            "arguments": json.dumps({"answer": answer}),
                        },
                    }
                ],
            }
            if deepseek:
                message["reasoning_content"] = f"private-reasoning-secret-{turn_idx}"
            self._respond(
                {
                    "id": f"resp-{turn_idx}",
                    "object": "chat.completion",
                    "model": model_name,
                    "choices": [
                        {"index": 0, "finish_reason": "tool_calls", "message": message}
                    ],
                    "usage": {"prompt_tokens": 12, "completion_tokens": 8, "total_tokens": 20},
                }
            )

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    host = str(server.server_address[0])
    port = int(server.server_address[1])
    try:
        yield f"http://{host}:{port}/v1", state
    finally:
        state.slow_release.set()
        server.shutdown()
        server.server_close()
        thread.join(timeout=2.0)


def _make_turn_request(
    *,
    project_dir: Path,
    workspace_root: Path,
    project_id: str,
    turn_name: str,
    prompt: str,
    config: dict[str, Any],
    wall_seconds: float | None = None,
) -> TurnRequest:
    turn_dir = project_dir / "turns" / turn_name
    turn_dir.mkdir(parents=True, exist_ok=True)
    prompt_file = turn_dir / "prompt.txt"
    prompt_file.write_text(prompt, encoding="utf-8")
    (turn_dir / "request.json").write_text(
        json.dumps({"message": prompt, "created_at": time.time()}),
        encoding="utf-8",
    )
    return TurnRequest(
        turn_dir=turn_dir,
        prompt=prompt,
        prompt_file=prompt_file,
        events_path=turn_dir / "events.jsonl",
        native_log_path=turn_dir / "cli" / "turn" / "response.json",
        config=config,
        cwd=project_dir / "files",
        extra_dirs=(),
        workspace_root=workspace_root,
        project_id=project_id,
        wall_seconds=wall_seconds,
        model=str(config["model"]),
    )


def _read_events(path: Path) -> list[dict[str, Any]]:
    return [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def test_builtin_persistent_two_turns_same_pid_exact_prefix_and_cleanup(
    tmp_path: Path,
    mock_openai_provider: tuple[str, _MockProviderState],
) -> None:
    url, state = mock_openai_provider
    ws_root = tmp_path / ".workspace"
    ws = Workspace(ws_root)
    project = ws.create({"name": "Persistent builtin continuity"})
    project_id = str(project["id"])
    project_dir = ws.directory(project_id)
    config: dict[str, Any] = {
        "backend": "builtin",
        "model": "fixture-model",
        "base_url": url,
        "api_key": state.secret,
    }
    transport: SessionTransport = BuiltinPersistentTransport(
        config=config,
        cwd=project_dir / "files",
        workspace_root=ws_root,
        project_id=project_id,
        model="fixture-model",
    )
    conn_files_before: list[Path] = []
    worker_pid: int | None = None
    try:
        assert transport.warm() is None
        assert transport.is_alive()
        worker_pid = transport.pid
        assert isinstance(worker_pid, int) and worker_pid > 1

        conn_files_before = list((ws_root / "turn-connections").glob(f"warm-{project_id}-*.json"))
        assert len(conn_files_before) == 1
        assert conn_files_before[0].stat().st_mode & 0o777 == 0o600

        req1 = _make_turn_request(
            project_dir=project_dir,
            workspace_root=ws_root,
            project_id=project_id,
            turn_name="0001",
            prompt="CURRENT USER REQUEST:\nFirst turn question.",
            config=config,
        )
        res1 = transport.run_turn(
            req1,
            emit_event_fn=lambda _evt: None,
            emit_native_line=lambda _line: None,
            steering_requested=lambda: False,
            consume_steering=list,
            stop_requested=lambda: False,
        )
        assert not res1.is_error
        assert not res1.interrupted
        assert "Reply #1" in res1.answer
        pid_after_turn1 = transport.pid
        assert pid_after_turn1 == worker_pid

        req2 = _make_turn_request(
            project_dir=project_dir,
            workspace_root=ws_root,
            project_id=project_id,
            turn_name="0002",
            prompt="CURRENT USER REQUEST:\nSecond turn follow-up.",
            config=config,
        )
        res2 = transport.run_turn(
            req2,
            emit_event_fn=lambda _evt: None,
            emit_native_line=lambda _line: None,
            steering_requested=lambda: False,
            consume_steering=list,
            stop_requested=lambda: False,
        )
        assert not res2.is_error
        assert not res2.interrupted
        assert "Reply #2" in res2.answer
        assert transport.pid == worker_pid
        assert transport.is_alive()

        assert len(state.requests) == 2
        req1_msgs = state.requests[0]["messages"]
        req2_msgs = state.requests[1]["messages"]
        assert req2_msgs[: len(req1_msgs)] == req1_msgs
        assert len(req2_msgs) > len(req1_msgs)

        session_path = project_dir / "agent-session.json"
        assert session_path.is_file()
        assert session_path.stat().st_mode & 0o777 == 0o600
        assert state.secret not in session_path.read_text(encoding="utf-8")

        for req, expected in ((req1, "Reply #1"), (req2, "Reply #2")):
            events = _read_events(req.events_path)
            result_events = [e for e in events if e.get("type") == "result"]
            assert len(result_events) == 1
            assert result_events[0]["subtype"] == "success"
            assert expected in result_events[0]["result"]
            assert state.secret not in req.events_path.read_text(encoding="utf-8")
    finally:
        transport.close()

    assert not transport.is_alive()
    assert worker_pid is not None
    with pytest.raises(ProcessLookupError):
        os.kill(worker_pid, 0)
    for conn_file in conn_files_before:
        assert not conn_file.exists()


def test_builtin_persistent_interrupt_slow_turn_and_close_cleans_up(
    tmp_path: Path,
    mock_openai_provider: tuple[str, _MockProviderState],
) -> None:
    url, state = mock_openai_provider
    ws_root = tmp_path / ".workspace"
    ws = Workspace(ws_root)
    project = ws.create({"name": "Interrupt slow turn"})
    project_id = str(project["id"])
    project_dir = ws.directory(project_id)
    config: dict[str, Any] = {
        "backend": "builtin",
        "model": "fixture-model",
        "base_url": url,
        "api_key": state.secret,
    }
    transport = BuiltinPersistentTransport(
        config=config,
        cwd=project_dir / "files",
        workspace_root=ws_root,
        project_id=project_id,
        model="fixture-model",
    )
    conn_files: list[Path] = []
    worker_pid: int | None = None
    try:
        transport.warm()
        worker_pid = transport.pid
        assert isinstance(worker_pid, int) and worker_pid > 1
        conn_files = list((ws_root / "turn-connections").glob(f"warm-{project_id}-*.json"))
        assert len(conn_files) == 1
        assert conn_files[0].stat().st_mode & 0o777 == 0o600

        slow_req = _make_turn_request(
            project_dir=project_dir,
            workspace_root=ws_root,
            project_id=project_id,
            turn_name="0001",
            prompt="CURRENT USER REQUEST:\nSLOW_TURN please wait.",
            config=config,
        )
        holder: list[TurnResult] = []
        errors: list[BaseException] = []

        def _run_slow() -> None:
            try:
                holder.append(
                    transport.run_turn(
                        slow_req,
                        emit_event_fn=lambda _evt: None,
                        emit_native_line=lambda _line: None,
                        steering_requested=lambda: False,
                        consume_steering=list,
                        stop_requested=lambda: False,
                    )
                )
            except BaseException as exc:  # pragma: no cover - assertion path
                errors.append(exc)

        runner = threading.Thread(target=_run_slow, daemon=True)
        runner.start()
        assert state.slow_entered.wait(timeout=10.0), "Slow turn did not reach mock server"
        transport.interrupt()
        runner.join(timeout=8.0)
        assert not runner.is_alive(), "Interrupted turn did not finish cleanly"
        assert not errors, errors
        assert len(holder) == 1
        assert holder[0].interrupted is True
        assert holder[0].is_error is True
        assert "stopped" in holder[0].answer.lower()

        slow_events = _read_events(slow_req.events_path)
        result_events = [e for e in slow_events if e.get("type") == "result"]
        assert len(result_events) == 1
        assert result_events[0]["is_error"] is True

        # SIGINT interrupts only the active turn; the warm worker remains reusable on the same PID.
        assert transport.is_alive()
        assert transport.pid == worker_pid

        followup_req = _make_turn_request(
            project_dir=project_dir,
            workspace_root=ws_root,
            project_id=project_id,
            turn_name="0002",
            prompt="CURRENT USER REQUEST:\nFollow up after interrupt.",
            config=config,
        )
        followup_res = transport.run_turn(
            followup_req,
            emit_event_fn=lambda _evt: None,
            emit_native_line=lambda _line: None,
            steering_requested=lambda: False,
            consume_steering=list,
            stop_requested=lambda: False,
        )
        assert not followup_res.is_error
        assert not followup_res.interrupted
        assert "Reply #2" in followup_res.answer
        assert transport.pid == worker_pid
    finally:
        state.slow_release.set()
        transport.close()

    assert not transport.is_alive()
    assert worker_pid is not None
    with pytest.raises(ProcessLookupError):
        os.kill(worker_pid, 0)
    for conn_file in conn_files:
        assert not conn_file.exists()


def test_builtin_persistent_deepseek_reasoning_preserved_privately(
    tmp_path: Path,
    mock_openai_provider: tuple[str, _MockProviderState],
) -> None:
    url, state = mock_openai_provider
    ws_root = tmp_path / ".workspace"
    ws = Workspace(ws_root)
    project = ws.create({"name": "DeepSeek persistent reasoning"})
    project_id = str(project["id"])
    project_dir = ws.directory(project_id)
    config: dict[str, Any] = {
        "backend": "builtin",
        "model": "deepseek-flash",
        "base_url": url,
        "api_key": state.secret,
    }
    transport = BuiltinPersistentTransport(
        config=config,
        cwd=project_dir / "files",
        workspace_root=ws_root,
        project_id=project_id,
        model="deepseek-flash",
    )
    try:
        transport.warm()
        pid1 = transport.pid
        for idx, text in enumerate(("First DeepSeek turn", "Second DeepSeek turn"), start=1):
            req = _make_turn_request(
                project_dir=project_dir,
                workspace_root=ws_root,
                project_id=project_id,
                turn_name=f"000{idx}",
                prompt=f"CURRENT USER REQUEST:\n{text}",
                config=config,
            )
            res = transport.run_turn(
                req,
                emit_event_fn=lambda _evt: None,
                emit_native_line=lambda _line: None,
                steering_requested=lambda: False,
                consume_steering=list,
                stop_requested=lambda: False,
            )
            assert not res.is_error
            assert "private-reasoning-secret" not in res.answer
            assert "private-reasoning-secret" not in req.events_path.read_text(encoding="utf-8")
        assert transport.pid == pid1
        assert len(state.requests) == 2
        assistant_msgs = [
            m for m in state.requests[1]["messages"] if m.get("role") == "assistant"
        ]
        assert assistant_msgs and all(m.get("reasoning_content") for m in assistant_msgs)
        session_path = project_dir / "agent-session.json"
        assert session_path.stat().st_mode & 0o777 == 0o600
        session_data = json.loads(session_path.read_text(encoding="utf-8"))
        assert session_data["reasoning_records"]
        assert "private-reasoning-secret" not in json.dumps(session_data["history"])
    finally:
        transport.close()


def test_builtin_persistent_warm_failure_raises_fallback_and_deletes_config(
    tmp_path: Path,
) -> None:
    ws_root = tmp_path / ".workspace"
    ws = Workspace(ws_root)
    project = ws.create({"name": "Invalid warm config"})
    project_id = str(project["id"])
    project_dir = ws.directory(project_id)
    bad_config: dict[str, Any] = {
        "backend": "builtin",
        "model": "fixture-model",
        "api_key": "sk-never-leak-this-secret",
        # Missing base_url triggers read_provider ValueError -> startup_error -> fallback.
    }
    transport = BuiltinPersistentTransport(
        config=bad_config,
        cwd=project_dir / "files",
        workspace_root=ws_root,
        project_id=project_id,
        model="fixture-model",
        warm_timeout=10.0,
    )
    with pytest.raises(PersistentFallbackError) as exc_info:
        transport.warm()
    assert "sk-never-leak-this-secret" not in str(exc_info.value)
    assert not transport.is_alive()
    assert list((ws_root / "turn-connections").glob(f"warm-{project_id}-*.json")) == []


def test_builtin_persistent_stop_requested_interrupts_turn(
    tmp_path: Path,
    mock_openai_provider: tuple[str, _MockProviderState],
) -> None:
    url, state = mock_openai_provider
    ws_root = tmp_path / ".workspace"
    ws = Workspace(ws_root)
    project = ws.create({"name": "Stop requested poll"})
    project_id = str(project["id"])
    project_dir = ws.directory(project_id)
    config: dict[str, Any] = {
        "backend": "builtin",
        "model": "fixture-model",
        "base_url": url,
        "api_key": state.secret,
    }
    transport = BuiltinPersistentTransport(
        config=config,
        cwd=project_dir / "files",
        workspace_root=ws_root,
        project_id=project_id,
        model="fixture-model",
    )
    stop_flag = threading.Event()
    holder: list[TurnResult] = []
    try:
        transport.warm()
        req = _make_turn_request(
            project_dir=project_dir,
            workspace_root=ws_root,
            project_id=project_id,
            turn_name="0001",
            prompt="CURRENT USER REQUEST:\nSLOW_TURN wait for stop flag.",
            config=config,
        )

        def _run() -> None:
            holder.append(
                transport.run_turn(
                    req,
                    emit_event_fn=lambda _evt: None,
                    emit_native_line=lambda _line: None,
                    steering_requested=lambda: False,
                    consume_steering=list,
                    stop_requested=stop_flag.is_set,
                )
            )

        runner = threading.Thread(target=_run, daemon=True)
        runner.start()
        assert state.slow_entered.wait(timeout=10.0)
        stop_flag.set()
        runner.join(timeout=8.0)
        assert not runner.is_alive()
        assert len(holder) == 1
        assert holder[0].interrupted is True
        assert holder[0].is_error is True
    finally:
        state.slow_release.set()
        transport.close()
