"""Tests for hosted standby worker, lazy PIC init, BudgetModel streaming/timeouts, and callbacks."""

from __future__ import annotations

import json
import signal
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from conjecture_solver.public.store import Store
from conjecture_solver.public.worker import execute, materialize_pic_inputs
from conjecture_solver.public.worker_model import _retry_backoff_seconds, budget_model


def _sse_payload(chunks: list[dict[str, Any]]) -> bytes:
    lines = [f"data: {json.dumps(chunk)}\n\n" for chunk in chunks]
    lines.append("data: [DONE]\n\n")
    return "".join(lines).encode()


@contextmanager
def _serve_sse(chunks: list[dict[str, Any]]):
    requests: list[dict[str, Any]] = []
    body = _sse_payload(chunks)

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *_: Any) -> None:
            pass

        def do_POST(self) -> None:  # noqa: N802
            raw = self.rfile.read(int(self.headers["Content-Length"]))
            requests.append(json.loads(raw))
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    thread = threading.Thread(
        target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True
    )
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/v1", requests
    finally:
        server.shutdown()
        thread.join(timeout=5)
        server.server_close()


def _make_running_job(
    tmp_path: Any,
    *,
    mode: str = "interactive",
    hypothesis: str = "Explain Landau damping",
    wall_seconds: int | None = 120,
    privileged: bool = False,
) -> tuple[Store, dict[str, Any], dict[str, Any]]:
    store = Store(tmp_path)
    _, owner = store.create_visitor("worker-test")
    proj = store.create_project(owner["id"], "Streaming test")
    store.enqueue(
        owner["id"],
        mode,
        hypothesis,
        wall_seconds=wall_seconds,
        project=proj["id"],
        privileged=privileged,
    )
    claimed = store.claim()
    assert claimed is not None
    return store, proj, claimed


def test_standby_worker_subprocess_executes_job_and_skips_pic_copy(tmp_path):
    pytest.importorskip("smolagents")
    chunks = [
        {
            "id": "cmpl-standby",
            "object": "chat.completion.chunk",
            "created": 1,
            "model": "test-model",
            "choices": [
                {
                    "index": 0,
                    "delta": {"role": "assistant", "content": "Landau "},
                    "finish_reason": None,
                }
            ],
        },
        {
            "id": "cmpl-standby",
            "object": "chat.completion.chunk",
            "created": 1,
            "model": "test-model",
            "choices": [{"index": 0, "delta": {"content": "damping."}, "finish_reason": "stop"}],
        },
        {
            "id": "cmpl-standby",
            "object": "chat.completion.chunk",
            "created": 1,
            "model": "test-model",
            "choices": [],
            "usage": {"prompt_tokens": 12, "completion_tokens": 4, "total_tokens": 16},
        },
    ]
    with _serve_sse(chunks) as (url, requests):
        (tmp_path / "provider.json").write_text(
            json.dumps(
                {
                    "api_key": "test-key",
                    "model": "test-model",
                    "base_url": url,
                    "public_enabled": True,
                }
            )
        )
        (tmp_path / "settings.json").write_text(json.dumps({}))
        store, _, job = _make_running_job(tmp_path)
        proc = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "conjecture_solver.public.worker",
                "--standby",
                "--root",
                str(tmp_path),
            ],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            assert proc.stdout is not None and proc.stdin is not None
            ready_line = proc.stdout.readline()
            assert json.loads(ready_line) == {"ready": True}
            proc.stdin.write(json.dumps({"job_id": job["id"]}) + "\n")
            proc.stdin.flush()
            proc.stdin.close()
            exit_code = proc.wait(timeout=30)
            assert exit_code == 0, proc.stderr.read() if proc.stderr else ""
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5)

    assert requests and requests[0].get("stream") is True
    finished = store.job(job["id"])
    assert finished is not None and finished["status"] == "completed"
    assert finished["summary"] == "Landau damping."
    assert (tmp_path / "jobs" / job["id"] / "worker.log").is_file()
    work_dir = tmp_path / "jobs" / job["id"] / "study" / "work"
    assert not (work_dir / "public_pic.py").exists()
    assert not (work_dir / "trial_numeric").exists()
    previews = [e["text"] for e in store.events(job["id"]) if e["kind"] == "preview"]
    assert previews and previews[-1] == "Landau damping."


def test_standby_worker_exits_cleanly_on_eof_and_sigterm(tmp_path):
    for mode in ("eof", "sigterm"):
        proc = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "conjecture_solver.public.worker",
                "--standby",
                "--root",
                str(tmp_path),
            ],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            assert proc.stdout is not None and proc.stdin is not None
            assert json.loads(proc.stdout.readline()) == {"ready": True}
            if mode == "eof":
                proc.stdin.close()
            else:
                proc.send_signal(signal.SIGTERM)
            assert proc.wait(timeout=15) == 0
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5)


def test_execute_uses_initialize_false_and_lazy_pic_materialization(tmp_path, monkeypatch):
    pytest.importorskip("smolagents")
    from smolagents.models import (
        ChatMessage,
        ChatMessageToolCall,
        ChatMessageToolCallFunction,
        Model,
    )

    from conjecture_solver.public import worker as worker_mod
    from conjecture_solver.research_service import ResearchService

    (tmp_path / "provider.json").write_text(
        json.dumps(
            {
                "api_key": "k",
                "model": "test-model",
                "base_url": "https://provider.example/v1",
                "public_enabled": True,
            }
        )
    )
    (tmp_path / "settings.json").write_text(json.dumps({}))
    _, _, job = _make_running_job(tmp_path)

    init_flags: list[bool] = []
    real_store = worker_mod.Store

    def spy_store(root: Any, *, initialize: bool = True) -> Store:
        init_flags.append(initialize)
        return real_store(root, initialize=initialize)

    class OneShot(Model):
        def generate(self, *args: Any, **kwargs: Any) -> Any:
            return ChatMessage(
                role="assistant",
                content=None,
                tool_calls=[
                    ChatMessageToolCall(
                        id="1",
                        type="function",
                        function=ChatMessageToolCallFunction(
                            name="final_answer", arguments={"answer": "Quick reply."}
                        ),
                    )
                ],
            )

    monkeypatch.setattr(worker_mod, "Store", spy_store)
    monkeypatch.setattr(worker_mod, "budget_model", lambda *args: OneShot())
    execute(tmp_path, job["id"])

    assert init_flags == [False]
    study_dir = tmp_path / "jobs" / job["id"] / "study"
    assert not (study_dir / "work" / "public_pic.py").exists()
    assert not (study_dir / "work" / "trial_numeric").exists()

    service = ResearchService(study_dir)
    materialize_pic_inputs(service)
    assert (service.work / "public_pic.py").is_file()
    for rel in worker_mod.NUMERICAL_INPUTS:
        assert (service.work / rel).is_file()


def test_budget_model_timeout_max_attempts_backoff_and_single_serialization(tmp_path, monkeypatch):
    pytest.importorskip("smolagents")
    from openai import APITimeoutError, OpenAI
    from smolagents import OpenAIServerModel

    from conjecture_solver.public import worker_model

    store, _, job = _make_running_job(tmp_path, wall_seconds=0, privileged=True)
    assert store.job(job["id"])["deadline"] is None

    seen_timeouts: list[float] = []
    attempts = 0

    def timeout_provider(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        raise httpx.ReadTimeout("timed out", request=request)

    def fake_create_client(self: Any) -> Any:
        client = OpenAI(
            **self.client_kwargs,
            http_client=httpx.Client(transport=httpx.MockTransport(timeout_provider)),
        )
        orig_with_options = client.with_options

        def spy_with_options(**kw: Any) -> Any:
            if "timeout" in kw:
                seen_timeouts.append(float(kw["timeout"]))
            return orig_with_options(**kw)

        client.with_options = spy_with_options  # type: ignore[method-assign]
        return client

    monkeypatch.setattr(OpenAIServerModel, "create_client", fake_create_client)
    monkeypatch.setenv("SIMJECTURE_RETRY_BACKOFF_SCALE", "0")
    model = budget_model(
        store,
        job["id"],
        {
            "base_url": "https://provider.example/v1",
            "api_key": "secret",
            "model": "test-model",
            "request_timeout_seconds": 180,
        },
        "researcher",
    )
    with pytest.raises(APITimeoutError):
        model.generate([{"role": "user", "content": "Slow query"}])

    assert attempts == 5
    assert seen_timeouts == [180.0] * 5
    errors = [e for e in store.events(job["id"]) if e["kind"] == "provider_error"]
    assert [e["retryable"] for e in errors] == [True, True, True, True, False]

    # Verify jittered exponential backoff bounds when scale=1.
    monkeypatch.setenv("SIMJECTURE_RETRY_BACKOFF_SCALE", "1")
    for idx in range(5):
        delay = _retry_backoff_seconds(idx)
        base = min(8.0, 0.5 * (2**idx))
        assert base <= delay <= base + 0.25

    # Verify single JSON serialization in worker_model per generate() call (even across 5 retries).
    payload_dumps = 0
    real_dumps = worker_model.json.dumps

    def spy_dumps(obj: Any, *a: Any, **kw: Any) -> str:
        nonlocal payload_dumps
        caller = sys._getframe(1).f_code.co_filename
        if caller.endswith("worker_model.py") and isinstance(obj, dict) and "messages" in obj:
            payload_dumps += 1
        return real_dumps(obj, *a, **kw)

    monkeypatch.setattr(worker_model.json, "dumps", spy_dumps)
    monkeypatch.setenv("SIMJECTURE_RETRY_BACKOFF_SCALE", "0")
    with pytest.raises(APITimeoutError):
        model.generate([{"role": "user", "content": "Check single serialize"}])
    assert payload_dumps == 1


def test_budget_model_streams_throttled_preview_and_final_flush(tmp_path, monkeypatch):
    pytest.importorskip("smolagents")
    from openai import OpenAI
    from smolagents import OpenAIServerModel

    from conjecture_solver.public import worker_model

    store, _, job = _make_running_job(tmp_path)
    chunks = [
        {
            "id": "stream-1",
            "object": "chat.completion.chunk",
            "created": 1,
            "model": "test-model",
            "choices": [
                {
                    "index": 0,
                    "delta": {"role": "assistant", "content": "One "},
                    "finish_reason": None,
                }
            ],
        },
        {
            "id": "stream-1",
            "object": "chat.completion.chunk",
            "created": 1,
            "model": "test-model",
            "choices": [{"index": 0, "delta": {"content": "two "}, "finish_reason": None}],
        },
        {
            "id": "stream-1",
            "object": "chat.completion.chunk",
            "created": 1,
            "model": "test-model",
            "choices": [{"index": 0, "delta": {"content": "three "}, "finish_reason": None}],
        },
        {
            "id": "stream-1",
            "object": "chat.completion.chunk",
            "created": 1,
            "model": "test-model",
            "choices": [{"index": 0, "delta": {"content": "four."}, "finish_reason": "stop"}],
        },
        {
            "id": "stream-1",
            "object": "chat.completion.chunk",
            "created": 1,
            "model": "test-model",
            "choices": [],
            "usage": {
                "prompt_tokens": 21,
                "completion_tokens": 9,
                "total_tokens": 30,
                "prompt_tokens_details": {"cached_tokens": 11},
                "completion_tokens_details": {"reasoning_tokens": 3},
            },
        },
    ]

    def sse_provider(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        assert body["stream"] is True
        assert body["stream_options"] == {"include_usage": True}
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            content=_sse_payload(chunks),
        )

    monkeypatch.setattr(
        OpenAIServerModel,
        "create_client",
        lambda self: OpenAI(
            **self.client_kwargs,
            http_client=httpx.Client(transport=httpx.MockTransport(sse_provider)),
        ),
    )
    # Advance monotonic clock by 0.05s per chunk check so chunk 2 is throttled (<0.2s)
    # and chunk 3 triggers a throttled preview, followed by final flush on chunk 4.
    clock = iter([10.0, 10.0, 10.05, 10.05, 10.25, 10.25, 10.30, 10.30, 10.30, 10.30, 10.30])
    monkeypatch.setattr(worker_model.time, "monotonic", lambda: next(clock, 11.0))

    cb_previews: list[str] = []
    model = budget_model(
        store,
        job["id"],
        {
            "base_url": "https://provider.example/v1",
            "api_key": "secret",
            "model": "test-model",
        },
        "researcher",
        on_preview=cb_previews.append,
    )
    reply = model.generate([{"role": "user", "content": "Count to four"}])

    assert reply.tool_calls is not None
    assert reply.tool_calls[0].function.name == "final_answer"
    assert reply.tool_calls[0].function.arguments == {"answer": "One two three four."}
    assert reply.token_usage is not None
    assert reply.token_usage.input_tokens == 21 and reply.token_usage.output_tokens == 9
    db_previews = [e["text"] for e in store.events(job["id"]) if e["kind"] == "preview"]
    assert db_previews == cb_previews
    assert db_previews[0] == "One "
    assert db_previews[-1] == "One two three four."
    assert len(db_previews) < 4  # Throttled instead of emitting every single chunk
    with store.connect() as db:
        row = dict(db.execute("SELECT * FROM requests").fetchone())
    assert row["status"] == "succeeded"
    assert row["cached_input_tokens"] == 11 and row["reasoning_tokens"] == 3


def test_budget_model_streaming_fallbacks_and_tool_call_chunks(tmp_path, monkeypatch):
    pytest.importorskip("smolagents")
    from openai import OpenAI
    from smolagents import OpenAIServerModel

    store, _, job = _make_running_job(tmp_path, mode="research")
    seen_payloads: list[dict[str, Any]] = []

    def fallback_provider(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        seen_payloads.append(body)
        if "stream_options" in body:
            return httpx.Response(
                400, json={"error": {"message": "Unknown parameter: stream_options"}}
            )
        if body.get("stream"):
            # Return streamed tool call chunks across multiple deltas.
            chunks = [
                {
                    "id": "tc-stream",
                    "object": "chat.completion.chunk",
                    "created": 1,
                    "model": "test-model",
                    "choices": [
                        {
                            "index": 0,
                            "delta": {
                                "role": "assistant",
                                "tool_calls": [
                                    {
                                        "index": 0,
                                        "id": "call_abc",
                                        "type": "function",
                                        "function": {"name": "final_answer", "arguments": '{"ans'},
                                    }
                                ],
                            },
                            "finish_reason": None,
                        }
                    ],
                },
                {
                    "id": "tc-stream",
                    "object": "chat.completion.chunk",
                    "created": 1,
                    "model": "test-model",
                    "choices": [
                        {
                            "index": 0,
                            "delta": {
                                "tool_calls": [
                                    {
                                        "index": 0,
                                        "function": {"arguments": 'wer": "Streamed tool reply"}'},
                                    }
                                ]
                            },
                            "finish_reason": "tool_calls",
                        }
                    ],
                },
            ]
            return httpx.Response(
                200, headers={"content-type": "text/event-stream"}, content=_sse_payload(chunks)
            )
        return httpx.Response(
            200,
            json={
                "id": "non-stream",
                "object": "chat.completion",
                "created": 1,
                "model": "test-model",
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": "stop",
                        "message": {"role": "assistant", "content": "Non-streaming reply"},
                    }
                ],
                "usage": {"prompt_tokens": 5, "completion_tokens": 3, "total_tokens": 8},
            },
        )

    monkeypatch.setattr(
        OpenAIServerModel,
        "create_client",
        lambda self: OpenAI(
            **self.client_kwargs,
            http_client=httpx.Client(transport=httpx.MockTransport(fallback_provider)),
        ),
    )
    previews: list[str] = []
    model = budget_model(
        store,
        job["id"],
        {
            "base_url": "https://provider.example/v1",
            "api_key": "secret",
            "model": "test-model",
        },
        "researcher",
        on_preview=previews.append,
    )
    res = model.generate([{"role": "user", "content": "Call tool"}])
    assert len(seen_payloads) == 2
    assert "stream_options" in seen_payloads[0]
    assert seen_payloads[1].get("stream") is True and "stream_options" not in seen_payloads[1]
    assert res.tool_calls is not None and res.tool_calls[0].id == "call_abc"
    assert res.tool_calls[0].function.name == "final_answer"
    assert json.loads(res.tool_calls[0].function.arguments) == {"answer": "Streamed tool reply"}
    assert previews and previews[-1] == "Streamed tool reply"

    # Also verify non-streaming stub object returned directly (and TypeError on stream kwarg).
    stub_calls: list[dict[str, Any]] = []

    class StubCompletions:
        def create(self, **kw: Any) -> Any:
            stub_calls.append(kw)
            if "stream" in kw:
                raise TypeError("create() got an unexpected keyword argument 'stream'")
            return SimpleNamespace(
                id="stub-1",
                model="test-model",
                usage=SimpleNamespace(prompt_tokens=4, completion_tokens=2),
                choices=[
                    SimpleNamespace(
                        finish_reason="stop",
                        message=SimpleNamespace(
                            role="assistant", content="Stub answer", tool_calls=None
                        ),
                    )
                ],
            )

    model.client = SimpleNamespace(chat=SimpleNamespace(completions=StubCompletions()))
    stub_reply = model.generate([{"role": "user", "content": "Use stub"}])
    assert stub_reply.content == "Stub answer"
    assert len(stub_calls) == 2 and "stream" not in stub_calls[1]
    # Streaming is now disabled on this model instance; next call skips stream=True.
    stub_reply2 = model.generate([{"role": "user", "content": "Second stub call"}])
    assert stub_reply2.content == "Stub answer"
    assert len(stub_calls) == 3 and "stream" not in stub_calls[2]


def test_interactive_emits_tool_events_and_preserves_kv_prefix(tmp_path, monkeypatch):
    pytest.importorskip("smolagents")
    from smolagents.models import (
        ChatMessage,
        ChatMessageToolCall,
        ChatMessageToolCallFunction,
        Model,
    )

    from conjecture_solver.workspace_protocol import native_messages

    (tmp_path / "provider.json").write_text(
        json.dumps(
            {
                "api_key": "k",
                "model": "test-model",
                "base_url": "https://provider.example/v1",
                "public_enabled": True,
            }
        )
    )
    (tmp_path / "settings.json").write_text(
        json.dumps({"executor_qualified": True, "executor_socket": "/tmp/unused.sock"})
    )
    store = Store(tmp_path)
    _, owner = store.create_visitor("worker-tools")
    proj = store.create_project(owner["id"], "KV Cache & Tools")

    captured_turns: list[list[dict[str, Any]]] = []
    turn_scripts = [
        [
            ("c1", "write_file", {"path": "notes.txt", "content": "secret-payload-not-in-detail"}),
            ("c2", "read_file", {"path": "notes.txt"}),
            ("c3", "read_file", {"path": "missing.txt"}),
            ("c4", "inspect_project", {}),
            ("c5", "final_answer", {"answer": "Turn 1 complete."}),
        ],
        [
            ("c6", "final_answer", {"answer": "Turn 2 complete."}),
        ],
    ]
    script_idx = {"turn": 0, "step": 0}

    class Scripted(Model):
        def generate(self, messages: Any, *args: Any, **kwargs: Any) -> Any:
            if script_idx["step"] == 0:
                captured_turns.append(native_messages(messages))
            call_id, name, arguments = turn_scripts[script_idx["turn"]][script_idx["step"]]
            script_idx["step"] += 1
            return ChatMessage(
                role="assistant",
                content=None,
                tool_calls=[
                    ChatMessageToolCall(
                        id=call_id,
                        type="function",
                        function=ChatMessageToolCallFunction(name=name, arguments=arguments),
                    )
                ],
            )

    monkeypatch.setattr("conjecture_solver.public.worker.budget_model", lambda *args: Scripted())

    job1 = store.enqueue(owner["id"], "interactive", "First question", project=proj["id"])
    store.claim()
    execute(tmp_path, job1["id"])
    assert store.job(job1["id"])["status"] == "completed"

    events1 = store.events(job1["id"])
    started = [(e["tool"], e["detail"]) for e in events1 if e["kind"] == "tool_started"]
    finished = [(e["tool"], e["ok"]) for e in events1 if e["kind"] == "tool_finished"]
    assert started == [
        ("write_file", "notes.txt"),
        ("read_file", "notes.txt"),
        ("read_file", "missing.txt"),
        ("inspect_project", ""),
    ]
    assert finished == [
        ("write_file", True),
        ("read_file", True),
        ("read_file", False),
        ("inspect_project", True),
    ]
    assert "secret-payload-not-in-detail" not in json.dumps(events1)

    script_idx["turn"] = 1
    script_idx["step"] = 0
    job2 = store.enqueue(owner["id"], "interactive", "Second question", project=proj["id"])
    store.claim()
    execute(tmp_path, job2["id"])
    assert store.job(job2["id"])["status"] == "completed"

    assert len(captured_turns) == 2
    turn1_msgs, turn2_msgs = captured_turns
    # Byte-exact prefix stability: system prompt + Turn 1 user message are identical!
    assert turn2_msgs[0] == turn1_msgs[0]
    assert turn2_msgs[1] == turn1_msgs[1]
    # Native tool calls and observations from Turn 1 persist verbatim into Turn 2!
    turn2_dump = json.dumps(turn2_msgs)
    assert "secret-payload-not-in-detail" in turn2_dump
    assert any(m.get("role") == "tool" and m.get("tool_call_id") == "c2" for m in turn2_msgs)
    assert any(
        m.get("role") == "tool" and m.get("content") == "Turn 1 complete." for m in turn2_msgs
    )
    assert "Second question" in json.dumps(turn2_msgs[-1])
    assert "notes.txt" in json.dumps(turn2_msgs[-1])
    session_file = tmp_path / "projects" / proj["id"] / "interactive-session.json"
    assert session_file.is_file()
    assert session_file.stat().st_mode & 0o777 == 0o600


def test_hosted_history_preserves_long_replies_and_trims_cleanly_at_turn_boundaries(tmp_path):
    from conjecture_solver.public.lab_archive import CONSOLE_MAX_BYTES, console_text
    from conjecture_solver.public.worker_history import (
        build_text_history,
        fit_history_to_budget,
        load_interactive_history,
    )

    long_review = "A" * 8500 + " FIVE_RESULTS_MARKER"
    db_msgs = [
        {"job": "j1", "role": "user", "content": "Review main.pdf"},
        {"job": "j1", "role": "assistant", "content": long_review},
        {"job": "j2", "role": "user", "content": "List all 5 Results titles"},
    ]
    # Legacy fallback must NOT silently chop at 4,000 chars.
    loaded = load_interactive_history(tmp_path / "proj", db_msgs, "j2", max_bytes=1_500_000)
    assert len(loaded) == 2
    assert "FIVE_RESULTS_MARKER" in loaded[1]["content"]

    # Budget trimming drops oldest whole turns without splitting assistant(tool_calls)/tool pairs.
    turns = [
        {"role": "user", "content": [{"type": "text", "text": "New task:\nTurn 1"}]},
        {
            "role": "assistant",
            "content": None,
            "tool_calls": [
                {"id": "t1", "type": "function", "function": {"name": "read", "arguments": "{}"}}
            ],
        },
        {"role": "tool", "tool_call_id": "t1", "content": "X" * 3000},
        {"role": "assistant", "content": "Turn 1 done"},
        {"role": "user", "content": [{"type": "text", "text": "New task:\nTurn 2"}]},
        {"role": "assistant", "content": "Turn 2 kept intact"},
    ]
    fitted = fit_history_to_budget(turns, max_bytes=600)
    assert "Earlier turns were omitted" in json.dumps(fitted[0])
    assert any("Turn 2 kept intact" in json.dumps(m) for m in fitted)
    assert not any(m.get("tool_call_id") == "t1" for m in fitted)

    # Console capture preserves >4 KB (up to 64 KiB) and marks truncation explicitly when exceeded.
    medium = tmp_path / "medium.log"
    with medium.open("w+b") as stream:
        stream.write(b"line\n" * 4000)  # 20 KB
        stream.flush()
        text = console_text(stream)
        assert len(text) == 20_000
        assert "omitted earlier" not in text

    huge = tmp_path / "huge.log"
    with huge.open("w+b") as stream:
        stream.write(b"B" * (CONSOLE_MAX_BYTES + 1234))
        stream.flush()
        text = console_text(stream)
        assert "omitted earlier 1234 bytes" in text
        assert text.endswith("B" * 100)

    # Explicit max_chars still annotates truncation instead of silently slicing.
    explicit = build_text_history(db_msgs, "j2", max_chars=50)
    assert "truncated" in explicit[1]["content"]


def test_rwlock_parallel_reads_and_serialized_writes():
    from conjecture_solver.public.worker_agents import _RWLock

    lock = _RWLock()
    both_reading = threading.Barrier(2, timeout=3.0)
    reader_overlap = False

    def reader() -> None:
        nonlocal reader_overlap
        with lock.read():
            both_reading.wait()
            reader_overlap = True

    t1 = threading.Thread(target=reader)
    t2 = threading.Thread(target=reader)
    t1.start()
    t2.start()
    t1.join(timeout=5)
    t2.join(timeout=5)
    assert reader_overlap is True

    active_writers = 0
    max_concurrent_writers = 0
    guard = threading.Lock()

    def writer() -> None:
        nonlocal active_writers, max_concurrent_writers
        with lock.write():
            with guard:
                active_writers += 1
                max_concurrent_writers = max(max_concurrent_writers, active_writers)
            time.sleep(0.03)
            with guard:
                active_writers -= 1

    writers = [threading.Thread(target=writer) for _ in range(3)]
    for w in writers:
        w.start()
    for w in writers:
        w.join(timeout=5)
    assert max_concurrent_writers == 1
