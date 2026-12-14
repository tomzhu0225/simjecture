"""Continuity is scoped to a conversation, model and provider connection."""

import ast
import json
import os
import re
import sys
import time
from pathlib import Path

import pytest

from conjecture_solver.web.workspace import Workspace
from conjecture_solver.workspace_agent import run_external
from conjecture_solver.workspace_sessions import load_session, save_session
from tests.test_workspace import _provider_server as protocol_provider_server
from tests.test_workspace import connect


@pytest.fixture(scope="module")
def _provider_server():
    yield from protocol_provider_server.__wrapped__()


@pytest.fixture
def provider(_provider_server):
    url, requests = _provider_server
    requests.clear()
    try:
        yield url, requests
    finally:
        requests.clear()


def _wait_for(fn, seconds: float = 30.0):
    deadline = time.monotonic() + seconds
    delay = 0.01
    while time.monotonic() < deadline:
        result = fn()
        if result:
            return result
        time.sleep(min(delay, max(0.0, deadline - time.monotonic())))
        delay = min(delay * 2.0, 0.1)
    raise AssertionError("Operation did not finish within its test deadline")


def _python_s_shebang() -> str:
    if " " not in sys.executable and len(sys.executable) < 110:
        return f"#!{sys.executable} -S\n"
    return f"#!{sys.executable}\n"


def test_route_change_never_reuses_another_connection(tmp_path):
    config = dict(backend="builtin", model="m1", base_url="https://a.example/v1", api_key="secret")
    save_session(tmp_path, config, history=[{"role": "user", "content": "first"}])
    assert load_session(tmp_path, config)["history"]
    for key, value in [
        ("model", "m2"),
        ("backend", "grok"),
        ("base_url", "https://b.example"),
        ("api_key", "rotated"),
    ]:
        assert not load_session(tmp_path, config | {key: value})
    path = tmp_path / "agent-session.json"
    assert "secret" not in path.read_text()
    assert path.stat().st_mode & 0o777 == 0o600
    assert not load_session(tmp_path / "another-project", config)


@pytest.mark.parametrize(
    "backend,flag", [("grok", "--resume"), ("codex", "resume"), ("agy", "--conversation")]
)
def test_native_cli_resumes_same_project_and_model(tmp_path, monkeypatch, backend, flag):
    binary = tmp_path / "bin"
    binary.mkdir()
    command = binary / backend
    command.write_text(
        _python_s_shebang()
        + """
import json,sys
from pathlib import Path
args=sys.argv[1:]
Path('argv.json').write_text(json.dumps(args))
model=args[args.index('--model')+1]
session='session-'+model
backend=Path(sys.argv[0]).name
if backend=='codex':
 print(json.dumps({'type':'thread.started','thread_id':session}))
 print(json.dumps({'type':'item.completed','item':{'type':'agent_message','text':'done'}}))
 print(json.dumps({'type':'turn.completed','usage':{'input_tokens':1,'output_tokens':1}}))
elif backend=='grok':
 print(json.dumps({'type':'result','subtype':'success','session_id':session,'result':'done'}))
else:
 print(json.dumps({'event':'result','result':{'conversation_id':session,'response':'done'}}))
"""
    )
    command.chmod(0o755)
    monkeypatch.setenv("PATH", str(binary) + os.pathsep + os.environ["PATH"])
    w = Workspace(tmp_path / "runs/.workspace")
    project = w.create({"name": "Session test"})
    root = Path(project["files_directory"])
    config = dict(backend=backend, model="m1")
    for number in range(3):
        turn = root.parent / "turns" / str(number)
        turn.mkdir()
        if number == 2:
            config["model"] = "m2"
        assert run_external("Current request", root, config, turn, w) == "done"
        task = (turn / "cli/turn/task.txt").read_text()
        if number == 1:
            assert (
                "The Simjecture workspace Python bridge and simulation, subagent, swarm, "
                "and study tools from earlier turns still apply." in task
            )
            assert "WORKSPACE_TOOLS.md" not in task
            assert "Current request" in task
        else:
            assert "WORKSPACE_TOOLS.md" in task
            tools_ref = (root.parent / "WORKSPACE_TOOLS.md").read_text()
            assert "instrument` with its installed catalogue tool or variant ID" in tools_ref
            assert "Omitted tool fields preserve" in tools_ref
            for name in ("start_subagents", "subagent_status", "run_micro_study", "review_work"):
                sample = re.search(rf"w\.{name}\([^)]*\)", tools_ref)
                assert sample, name
                assert isinstance(ast.parse(sample[0], mode="eval").body, ast.Call)
        args = json.loads((root / "argv.json").read_text())
        assert (flag in args) == (number == 1)
    saved = load_session(root.parent, config)
    assert saved["cursor"] == "session-m2"
    assert saved["context_hashes"]["bridge"]


def test_codex_reconnect_then_completion_preserves_answer_and_session(tmp_path, monkeypatch):
    binary = tmp_path / "bin"
    binary.mkdir()
    events = [
        {"type": "thread.started", "thread_id": "recovered-session"},
        {"type": "turn.started"},
        {"type": "item.completed", "item": {"type": "agent_message", "text": "Initial idea"}},
        {"type": "error", "message": "Reconnecting... 2/5 (tls handshake eof)"},
        {"type": "item.updated", "item": {"type": "agent_message", "text": "Partial reply"}},
        {"type": "item.completed", "item": {"type": "agent_message", "text": "Saved result"}},
        {
            "type": "item.completed",
            "parent_tool_use_id": "helper",
            "item": {"type": "agent_message", "text": "Subagent reply"},
        },
        {"type": "turn.completed", "usage": {"input_tokens": 1, "output_tokens": 1}},
    ]
    stream = "\n".join(json.dumps(event) for event in events) + "\n"
    command = binary / "codex"
    command.write_text(f"#!/bin/sh\ncat <<'EOF'\n{stream}EOF\n")
    command.chmod(0o755)
    monkeypatch.setenv("PATH", str(binary) + os.pathsep + os.environ["PATH"])
    w = Workspace(tmp_path / "runs/.workspace")
    project = w.create({"name": "Recovered session"})
    root = Path(project["files_directory"])
    turn = root.parent / "turns/1"
    turn.mkdir()
    config = dict(backend="codex", model="fixture")
    assert run_external("Current request", root, config, turn, w) == "Saved result"
    assert load_session(root.parent, config)["cursor"] == "recovered-session"


def test_api_preserves_structured_history_between_turns(tmp_path, provider):
    url, requests = provider
    w = Workspace(tmp_path / ".workspace")
    connect(w, url)
    requests.clear()
    project = w.create({"name": "API continuity"})
    for message in ["Grill me to prepare a study.", "Grill me to prepare the next step."]:
        w.send(project["id"], {"message": message})
        try:
            _wait_for(lambda: not w.project(project["id"])["running"])
        finally:
            w.stop(project["id"])
    assert len(requests) == 2
    assert requests[0]["messages"][0] == requests[1]["messages"][0]
    assert requests[1]["messages"][: len(requests[0]["messages"])] == requests[0]["messages"]
    assert len(requests[1]["messages"]) > len(requests[0]["messages"])
    turns = sorted((w.directory(project["id"]) / "turns").iterdir())
    assert "Previous conversation" in (turns[0] / "prompt.txt").read_text()
    assert "Previous conversation" not in (turns[1] / "prompt.txt").read_text()
    assert "CURRENT MACHINE INVENTORY" in (turns[1] / "prompt.txt").read_text()
    turn0_prompt = (turns[0] / "prompt.txt").read_text()
    assert "When the user wants to brainstorm" in turn0_prompt
    assert "check the actual run inputs and outputs" in turn0_prompt.lower()
    assert turn0_prompt.index("When the user wants to brainstorm") < turn0_prompt.index(
        "CURRENT USER REQUEST"
    )
    turn1_prompt = (turns[1] / "prompt.txt").read_text()
    assert "When the user wants to brainstorm" not in turn1_prompt
    assert "CURRENT USER REQUEST" in turn1_prompt


def test_deepseek_thinking_tools_and_plain_answers_resume_privately(tmp_path, provider):
    url, requests = provider
    workspace = Workspace(tmp_path / ".workspace")
    workspace.save_settings(
        dict(backend="builtin", base_url=url, model="deepseek-flash", api_key="test-secret")
    )
    workspace.test_connection()
    project = workspace.create({"name": "DeepSeek compatibility"})
    for prompt in [
        "Hello",
        "Progress test: calculate and prepare a counterexample study.",
        "Hello again",
    ]:
        workspace.send(project["id"], {"message": prompt})
        try:
            result = _wait_for(
                lambda: (
                    (p if not p["running"] else None)
                    if (p := workspace.project(project["id"]))
                    else None
                )
            )
            assert result["messages"][-1]["status"] == "complete", result["messages"]
            assert "provider-private-reasoning-fixture" not in json.dumps(result)
        finally:
            workspace.stop(project["id"])
    assert result["messages"][-1]["content"] == "Hello!"
    assert (Path(result["files_directory"]) / "observations.txt").exists()
    session = workspace.directory(project["id"]) / "agent-session.json"
    data = json.loads(session.read_text())
    assert data["reasoning_records"]
    assert "provider-private-reasoning-fixture" not in json.dumps(data["history"])
    assert session.stat().st_mode & 0o777 == 0o600
    tool_requests = [r for r in requests if r.get("tools")]
    assert len(tool_requests) >= 7
    assert any(m["role"] == "tool" for r in tool_requests for m in r["messages"])
    assert all(r["tool_choice"] == "auto" for r in tool_requests)
    assert all(
        m.get("reasoning_content")
        for r in tool_requests
        for m in r["messages"]
        if m["role"] == "assistant"
    )
    prefixes = {}
    for request in tool_requests:
        public_prefix = []
        for message in request["messages"]:
            public_prefix.append({k: v for k, v in message.items() if k != "reasoning_content"})
            if message["role"] == "assistant":
                key = json.dumps(public_prefix, sort_keys=True)
                assert (
                    prefixes.setdefault(key, message["reasoning_content"])
                    == message["reasoning_content"]
                )


def test_deepseek_preambles_cannot_loop_or_complete_without_actions(monkeypatch):
    from types import SimpleNamespace

    from smolagents import OpenAIServerModel
    from smolagents.models import ChatMessage, TokenUsage

    from conjecture_solver.workspace_agent import model_for

    calls = []

    def generate(self, messages, *args, **kwargs):
        calls.append(messages)
        return ChatMessage(
            role="assistant",
            content="Let me check that now.",
            raw=SimpleNamespace(
                choices=[SimpleNamespace(message=SimpleNamespace(reasoning_content="private"))]
            ),
            token_usage=TokenUsage(input_tokens=1, output_tokens=1),
        )

    monkeypatch.setattr(OpenAIServerModel, "generate", generate)
    model = model_for(dict(model="deepseek-flash", base_url="http://127.0.0.1:1/v1"))
    with pytest.raises(RuntimeError, match="did not complete"):
        model.generate(
            [{"role": "user", "content": "Install the tool"}],
            tools_to_call_from=[SimpleNamespace(name="final_answer")],
        )
    assert len(calls) == 4
    assert "COMPLETION CHECK:" in str(calls[1])


def test_resumed_send_checks_live_process_without_rebuilding_transcript(tmp_path, monkeypatch):
    from conjecture_solver.web import workspace as module

    workspace = Workspace(tmp_path / ".workspace")
    workspace.save_api({"base_url": "http://127.0.0.1:9999/v1"})
    project = workspace.create(
        {
            "name": "Resume",
            "agent": {"backend": "builtin", "model": "fixture"},
        }
    )
    directory = workspace.directory(project["id"])
    save_session(
        directory,
        workspace.project_connection(project),
        history=[{"role": "user", "content": "old request"}],
    )
    monkeypatch.setattr(workspace, "project", lambda _: pytest.fail("reconstructed transcript"))
    monkeypatch.setattr(module, "spawn", lambda *args: {"test_turn": "live"})
    monkeypatch.setattr(module, "alive", lambda record: record.get("test_turn") == "live")
    workspace.send(project["id"], {"message": "Continue the calculation."})
    (turn,) = (directory / "turns").iterdir()
    assert "Continue the calculation." in (turn / "prompt.txt").read_text()
    assert "old request" not in (turn / "prompt.txt").read_text()
    with pytest.raises(ValueError, match="already working"):
        workspace.send(project["id"], {"message": "Start a second turn."})


def test_context_hash_update_session_bridge_dedup_and_serve_stdio(tmp_path, monkeypatch):
    import types

    from conjecture_solver.workspace_agent import main as agent_main
    from conjecture_solver.workspace_external import (
        COMPACT_EXTERNAL_BRIDGE_REMINDER,
        build_external_bridge,
    )
    from conjecture_solver.workspace_sessions import context_hash, update_session

    digest_a = context_hash("alpha-β")
    assert len(digest_a) == 64
    assert digest_a == context_hash("alpha-β")
    assert digest_a != context_hash("alpha-γ")

    config = dict(backend="codex", model="m1", base_url="https://a.example/v1", api_key="secret")
    save_session(
        tmp_path,
        config,
        cursor="cur-1",
        history=[{"role": "user", "content": "hi"}],
        reasoning_records=[{"markers": ["hi"], "reasoning_content": "private"}],
        reasoning_messages={"k": "v"},
    )
    updated = update_session(tmp_path, config, context_hashes={"inventory": digest_a})
    assert updated["cursor"] == "cur-1"
    assert updated["history"] == [{"role": "user", "content": "hi"}]
    assert updated["reasoning_records"] == [{"markers": ["hi"], "reasoning_content": "private"}]
    assert updated["reasoning_messages"] == {"k": "v"}
    assert updated["context_hashes"] == {"inventory": digest_a}

    updated2 = update_session(tmp_path, config, context_hashes={"bridge": "h-bridge"})
    assert updated2["context_hashes"] == {"inventory": digest_a, "bridge": "h-bridge"}
    assert (tmp_path / "agent-session.json").stat().st_mode & 0o777 == 0o600

    # Route change discards prior context hashes and session state.
    switched = update_session(tmp_path, config | {"model": "m2"}, cursor="cur-2")
    assert switched["cursor"] == "cur-2"
    assert "history" not in switched and "context_hashes" not in switched

    ws = types.SimpleNamespace(root=tmp_path / ".workspace")
    full, bridge_hash = build_external_bridge(ws, "conv-1", tmp_path / "files", session={})
    assert bridge_hash == context_hash(full)
    assert "WORKSPACE_TOOLS.md" in full
    assert "Omitted tool fields preserve" in (tmp_path / "WORKSPACE_TOOLS.md").read_text()

    # Without a cursor, full bridge is still returned even if hash matches.
    text_no_cursor, _ = build_external_bridge(
        ws, "conv-1", tmp_path / "files", session={"context_hashes": {"bridge": bridge_hash}}
    )
    assert text_no_cursor == full

    # Matching cursor + hash compacts the bridge to the 1-line reminder.
    compact, hash_again = build_external_bridge(
        ws,
        "conv-1",
        tmp_path / "files",
        session={"cursor": "cur-1", "context_hashes": {"bridge": bridge_hash}},
    )
    assert compact == COMPACT_EXTERNAL_BRIDGE_REMINDER
    assert hash_again == bridge_hash

    # Changing bridge input invalidates the hash and returns the full bridge.
    changed_text, changed_hash = build_external_bridge(
        ws,
        "conv-1",
        tmp_path / "other-files",
        session={"cursor": "cur-1", "context_hashes": {"bridge": bridge_hash}},
    )
    assert changed_hash != bridge_hash
    assert "WORKSPACE_TOOLS.md" in changed_text
    assert str(tmp_path / "other-files") in changed_text

    # --serve-stdio dispatches to workspace_stdio_worker.serve_stdio without --prompt-file.
    received: dict[str, object] = {}
    fake_worker = types.ModuleType("conjecture_solver.workspace_stdio_worker")

    def _fake_serve_stdio(**kwargs: object) -> int:
        received.update(kwargs)
        return 7

    fake_worker.serve_stdio = _fake_serve_stdio  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "conjecture_solver.workspace_stdio_worker", fake_worker)
    rc = agent_main(
        [
            "--provider-config",
            "conn.json",
            "--cwd",
            str(tmp_path),
            "--workspace",
            str(tmp_path / ".workspace"),
            "--project",
            "conv-1",
            "--model",
            "m1",
            "--serve-stdio",
        ]
    )
    assert rc == 7
    assert received == {
        "provider_config": "conn.json",
        "cwd": tmp_path.resolve(),
        "workspace_root": tmp_path / ".workspace",
        "project": "conv-1",
        "model": "m1",
    }
    with pytest.raises(SystemExit) as exc_info:
        agent_main(["--provider-config", "conn.json", "--cwd", str(tmp_path)])
    assert exc_info.value.code == 2
