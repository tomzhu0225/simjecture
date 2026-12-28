"""Local collaboration uses separate model and session settings for every stage."""

import json
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from conjecture_solver import multi_agent_runner as runner
from conjecture_solver.web import workspace_turns as turns
from conjecture_solver.web.workspace import Workspace
from conjecture_solver.workspace_sessions import save_session


@pytest.fixture
def chat(tmp_path, monkeypatch):
    space = Workspace(tmp_path / ".workspace", runs_root=tmp_path)
    space.save_api({"base_url": "http://127.0.0.1:1/v1", "api_key": "fixture-key"})
    agent = {"backend": "builtin", "model": "model-one"}
    pid = space.create({"name": "Test", "agent": agent, "knowledge_sources": []})["id"]
    monkeypatch.setattr(space, "inventory_context", lambda: "[]")
    monkeypatch.setattr(turns, "ws_spawn_is_default", lambda: False)
    monkeypatch.setattr(turns, "ws_spawn", lambda *args: {})
    return space, pid, space.directory(pid)


def _options(mode="adversarial"):
    return {
        "enabled": True,
        "mode": mode,
        "agent2": {"backend": "builtin", "model": "model-two", "swarm_mode": "auto"},
        "preferences": {"1": "Check the assumptions", "2": "Explore alternatives"},
        "adversarial": {"first": "2", "rounds": 2},
        "parallel": {"judge": "1"},
        "pipeline": {"frontend": "2", "backend": "1", "review": "1"},
    }


@pytest.mark.parametrize(
    ("mode", "order", "start"),
    [("adversarial", "212", 0), ("parallel_judge", "121", 1), ("pipeline", "211", 1)],
)
def test_collaboration_stages(chat, monkeypatch, mode, order, start):
    space, pid, directory = chat
    opts = _options(mode)
    space.send(pid, {"message": "Compare estimates", "dual_agent": opts})
    turn = next((directory / "turns").iterdir())
    config = turn / "dual-agent-config.json"
    assert "fixture-key" not in config.read_text()
    assert space.project(pid)["agent"]["model"] == "model-one"
    events = []
    calls = {}
    barrier = threading.Barrier(2)

    def stage(**kwargs):
        index = kwargs["stage_index"]
        calls[index] = kwargs
        if mode == "parallel_judge" and index < 3:
            barrier.wait(timeout=3)
        return f"answer-{index}"

    monkeypatch.setattr(runner, "_run_stage", stage)
    monkeypatch.setattr(runner, "emit", lambda kind, **data: events.append((kind, data)))
    assert runner.main(["--config", str(config)]) == 0
    assert len(calls) == len(order)
    for index, slot in enumerate(order, start):
        call = calls[index]
        assert call["slot"] == slot
        connection = json.loads(Path(call["connection_path"]).read_text())
        assert connection["model"] == ("model-one" if slot == "1" else "model-two")
        prompt = call["prompt_text"]
        assert ("SWARM COORDINATION MODE IS ENABLED (auto)" in prompt) == (slot == "2")
        for owner, preference in opts["preferences"].items():
            assert (preference in prompt) == (owner == slot)
            assert preference not in (turn / "prompt.txt").read_text()
            assert preference not in (turn / "request.json").read_text()
        if mode == "parallel_judge" and index < 3:
            assert "answer-" not in prompt
        elif index > start:
            assert f"answer-{index - 1}" in prompt
    if mode != "adversarial":
        assert "answer-1" in calls[3]["prompt_text"]
    assert events[-1][0] == "result"
    assert events[-1][1]["result"].endswith(f"answer-{start + 2}")


def test_failed_stage_stops_the_relay(chat, monkeypatch):
    space, pid, directory = chat
    space.send(pid, {"message": "Test", "dual_agent": _options("pipeline")})
    config = next(directory.glob("turns/*/dual-agent-config.json"))
    events = []

    def launch(command, **kwargs):
        session = Path(command[command.index("--session-dir") + 1])
        assert session == config.parent / "dual-stage-1"
        assert kwargs["env"]["SIMJECTURE_DUAL_COORDINATOR"] == f"{pid}/{config.parent.name}/2"
        return SimpleNamespace(
            stdout=['{"type":"result","is_error":true,"result":"failed"}'], wait=lambda: 1
        )

    monkeypatch.setattr(runner.subprocess, "Popen", launch)
    monkeypatch.setattr(runner, "emit", lambda kind, **data: events.append(data))
    assert runner.main(["--config", str(config)]) == 1
    assert events[-1]["is_error"] and "failed" in events[-1]["result"]
    assert not (config.parent / "dual-stage-2").exists()


def test_invalid_settings_and_launch_failure_leave_no_turn(chat, monkeypatch):
    space, pid, directory = chat
    for invalid in (
        {"mode": "unknown"},
        {"adversarial": {"rounds": 6}},
        {"pipeline": {"review": "3"}},
        {"agent2": {"model": "bad model"}},
    ):
        with pytest.raises(ValueError):
            space.send(pid, {"message": "Test", "dual_agent": _options() | invalid})

    def fail(*args):
        raise OSError("could not start")

    monkeypatch.setattr(turns, "ws_spawn", fail)
    with pytest.raises(OSError, match="could not start"):
        space.send(pid, {"message": "Test", "dual_agent": _options()})
    assert not list((directory / "turns").iterdir())
    assert not list((space.root / "turn-connections").glob("*.json"))


def test_return_to_single_agent_preserves_session_and_recent_answer(chat):
    space, pid, directory = chat
    config = space.project_connection(space.project(pid))
    save_session(directory, config, cursor="existing")
    space.send(pid, {"message": "Test", "dual_agent": _options()})
    turn = next((directory / "turns").iterdir())
    (turn / "events.jsonl").write_text('{"type":"result","result":"prior answer"}\n')
    assert json.loads((directory / "agent-session.json").read_text())["cursor"] == "existing"
    space.send(pid, {"message": "Continue", "dual_agent": {"enabled": False}})
    latest = max((directory / "turns").iterdir())
    assert not (latest / "dual-agent-config.json").exists()
    prompt = (latest / "prompt.txt").read_text()
    assert "prior answer" in prompt
    assert "Explore alternatives" not in prompt


def test_preferences_are_bounded_before_storage():
    options = runner.collaboration_options(
        {"preferences": {"1": "文" * 1999 + "📝tail", "2": " \x00 "}, "unknown": "ignored"}
    )
    assert options["preferences"] == {"1": "文" * 1999}
    assert "unknown" not in options


def test_stage_forwards_live_activity_and_tool_events(chat, monkeypatch):
    space, pid, directory = chat
    space.send(pid, {"message": "Compare estimates", "dual_agent": _options("pipeline")})
    config = next(directory.glob("turns/*/dual-agent-config.json"))
    events = []

    def launch(command, **kwargs):
        return SimpleNamespace(
            stdout=[
                json.dumps(
                    {"type": "activity", "state": "working", "label": "Thinking", "detail": "step"}
                ),
                json.dumps({"type": "tool", "name": "read_file", "arguments": {"path": "a.py"}}),
                json.dumps({"type": "progress", "time": 1.0, "text": "halfway"}),
                json.dumps({"type": "usage", "input_tokens": 10, "output_tokens": 5}),
                json.dumps({"type": "result", "subtype": "success", "result": "ok"}),
            ],
            wait=lambda: 0,
        )

    monkeypatch.setattr(runner.subprocess, "Popen", launch)
    monkeypatch.setattr(runner, "emit", lambda kind, **data: events.append((kind, data)))
    assert runner.main(["--config", str(config)]) == 0
    kinds = [kind for kind, _ in events]
    assert "status" not in kinds
    assert "activity" in kinds
    assert "tool" in kinds
    assert "progress" in kinds
    assert "usage" in kinds
    assert any("Plan" in data.get("label", "") for kind, data in events if kind == "activity")


def test_parallel_judge_terminates_sibling_on_fast_failure(chat, monkeypatch):
    space, pid, directory = chat
    space.send(pid, {"message": "Race check", "dual_agent": _options("parallel_judge")})
    config = next(directory.glob("turns/*/dual-agent-config.json"))
    events = []
    started = threading.Event()
    terminated = threading.Event()

    class SlowProc:
        def __init__(self):
            self._done = False
            self.stdout = self._lines()

        def _lines(self):
            started.set()
            terminated.wait(timeout=3)
            yield from ()

        def poll(self):
            return 0 if self._done else None

        def terminate(self):
            self._done = True
            terminated.set()

        def wait(self, timeout=None):
            terminated.wait(timeout=timeout or 3)
            return -15

    def launch(command, **kwargs):
        if kwargs["env"]["SIMJECTURE_DUAL_COORDINATOR"].endswith("/2"):
            return SlowProc()
        assert started.wait(timeout=3)
        return SimpleNamespace(
            stdout=['{"type":"result","is_error":true,"result":"boom"}'],
            wait=lambda: 1,
        )

    monkeypatch.setattr(runner.subprocess, "Popen", launch)
    monkeypatch.setattr(runner, "emit", lambda kind, **data: events.append((kind, data)))
    assert runner.main(["--config", str(config)]) == 1
    assert terminated.is_set()
    assert events[-1][0] == "result" and events[-1][1]["is_error"]
    assert "boom" in events[-1][1]["result"]


def test_transcript_escapes_summary_and_closing_details_and_fallback_title(chat):
    space, _, _ = chat
    transcript = runner._format_transcript(
        "Review loop",
        [("Agent 1 <tag>", "Draft </details> text"), ("Agent 2", "Final answer")],
        "Final answer",
    )
    assert "<summary>Agent 1 &lt;tag&gt;</summary>" in transcript
    assert "&lt;/details&gt;" in transcript
    assert transcript.count("</details>") == 1

    untitled_id = space.create({"name": "", "knowledge_sources": []})["id"]
    space.send(untitled_id, {"message": "Analyze magnetic reconnection", "dual_agent": _options()})
    turn = next((space.directory(untitled_id) / "turns").iterdir())
    stage = turn / "dual-stage-0"
    stage.mkdir()
    title = space.finalize_turn_title(untitled_id, extracted_title=None, turn_dir=stage)
    assert title and title != "Untitled research"
    assert "reconnection" in title.lower()
