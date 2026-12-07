"""Tests for live native agent activity and streaming preview parsing."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from conjecture_solver.web.activity import describe_tool, native_activity


def _write_jsonl(path: Path, events: list[dict[str, Any]]) -> Path:
    path.write_text("\n".join(json.dumps(event) for event in events) + "\n", encoding="utf-8")
    return path


def test_describe_tool_normalizes_case_and_pascal_keys() -> None:
    assert describe_tool("write_file", {"Path": "/work/sample.tex"}) == {
        "label": "Editing file",
        "detail": "/work/sample.tex",
    }
    assert describe_tool("read_file", {"TargetFile": "flash.par"}) == {
        "label": "Reading file",
        "detail": "flash.par",
    }
    assert describe_tool("run_command", {"CommandLine": "pytest -q\necho done"}) == {
        "label": "Running command",
        "detail": "pytest -q",
    }
    assert describe_tool("search_web", {"Query": "plasma dispersion relation"}) == {
        "label": "Searching the web",
        "detail": "plasma dispersion relation",
    }
    assert describe_tool("list_dir", {"DirectoryPath": "src/conjecture_solver"}) == {
        "label": "Inspecting folder",
        "detail": "src/conjecture_solver",
    }
    assert describe_tool("grep_search", {"Query": "native_activity", "SearchPath": "src/web"}) == {
        "label": "Searching files",
        "detail": "native_activity in src/web",
    }
    assert describe_tool("write_file", json.dumps({"Path": "from_json.py"})) == {
        "label": "Editing file",
        "detail": "from_json.py",
    }


def test_agy_init_and_thinking_steps_never_leak_private_reasoning(tmp_path: Path) -> None:
    log = _write_jsonl(tmp_path / "init.jsonl", [{"event": "init", "session_id": "s-1"}])
    activity, commands = native_activity(log, "t1", True)
    assert activity is not None
    assert activity["state"] == "thinking"
    assert activity["label"] == "Thinking"
    assert activity["source"] == "CLI activity"
    assert commands == []

    secret_events = [
        {"event": "init"},
        {"event": "step_update", "step_update": {"step_type": "user_input", "state": "DONE"}},
        {"event": "step_update", "step_update": {"step_type": "system_message", "state": "DONE"}},
        {
            "event": "step_update",
            "step_update": {
                "step_type": "thinking",
                "state": "RUNNING",
                "text": "SECRET_AGY_THOUGHT",
                "text_delta": "SECRET_AGY_DELTA",
            },
        },
        {
            "event": "step_update",
            "payload": {
                "step_type": "reasoning",
                "state": "RUNNING",
                "reasoning": "SECRET_AGY_REASONING",
            },
        },
    ]
    log2 = _write_jsonl(tmp_path / "thinking.jsonl", secret_events)
    activity2, commands2 = native_activity(log2, "t2", True)
    assert activity2 is not None
    assert activity2["state"] == "thinking"
    assert activity2["label"] == "Thinking"
    assert "preview" not in activity2
    dumped = json.dumps([activity2, commands2])
    assert "SECRET_AGY_THOUGHT" not in dumped
    assert "SECRET_AGY_DELTA" not in dumped
    assert "SECRET_AGY_REASONING" not in dumped


def test_agy_tool_lifecycle_and_response_streaming(tmp_path: Path) -> None:
    running_events = [
        {"event": "init"},
        {
            "event": "step_update",
            "step_update": {
                "step_index": 0,
                "step_type": "tool",
                "state": "RUNNING",
                "tool_name": "write_file",
                "tool_info": {"parameters": {"Path": "/proj/sample.tex", "Content": "hi"}},
            },
        },
    ]
    log = _write_jsonl(tmp_path / "agy_tool.jsonl", running_events)
    activity, _ = native_activity(log, "t1", True)
    assert activity is not None
    assert activity["state"] == "working"
    assert activity["label"] == "Editing file"
    assert activity["detail"] == "/proj/sample.tex"
    assert activity["recent_actions"] == [
        {"id": "0", "status": "running", "label": "Editing file", "detail": "/proj/sample.tex"}
    ]

    done_events = [
        *running_events,
        {
            "event": "step_update",
            "step_update": {"step_index": 0, "step_type": "tool", "state": "DONE"},
        },
        {
            "event": "step_update",
            "step_update": {
                "step_index": 1,
                "step_type": "tool",
                "state": "ERROR",
                "tool_info": {"name": "run_command", "parameters": {"CommandLine": "false"}},
            },
        },
    ]
    log_done = _write_jsonl(tmp_path / "agy_done.jsonl", done_events)
    activity_done, _ = native_activity(log_done, "t1", True)
    assert activity_done is not None
    assert activity_done["state"] == "thinking"
    assert activity_done["label"] == "Thinking"
    assert activity_done["recent_actions"] == [
        {"id": "0", "status": "completed", "label": "Editing file", "detail": "/proj/sample.tex"},
        {"id": "1", "status": "failed", "label": "Running command", "detail": "false"},
    ]

    stream_events = [
        *done_events,
        {
            "event": "step_update",
            "step_update": {"step_type": "agent_response", "state": "RUNNING", "text_delta": "Hi "},
        },
        {
            "event": "step_update",
            "step_update": {
                "step_type": "agent_response",
                "state": "RUNNING",
                "text_delta": "there!",
            },
        },
    ]
    log_stream = _write_jsonl(tmp_path / "agy_stream.jsonl", stream_events)
    live_act, _ = native_activity(log_stream, "t1", True)
    assert live_act is not None
    assert live_act["state"] == "responding"
    assert live_act["label"] == "Writing a response"
    assert live_act["preview"] == "Hi there!"

    finished_act, _ = native_activity(log_stream, "t1", False)
    assert finished_act is not None
    assert "preview" not in finished_act

    done_no_delta = [
        *stream_events,
        {"event": "step_update", "step_update": {"step_type": "agent_response", "state": "DONE"}},
    ]
    log_after = _write_jsonl(tmp_path / "agy_after.jsonl", done_no_delta)
    after_act, _ = native_activity(log_after, "t1", True)
    assert after_act is not None
    assert after_act["state"] == "thinking"
    assert after_act["label"] == "Thinking"
    assert after_act["preview"] == "Hi there!"


def test_acp_session_updates_stream_tools_messages_and_hide_thoughts(tmp_path: Path) -> None:
    def acp(update: dict[str, Any]) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "method": "session/update", "params": {"update": update}}

    thought_only = _write_jsonl(
        tmp_path / "acp_thought.jsonl",
        [
            acp(
                {
                    "sessionUpdate": "agent_thought_chunk",
                    "content": {"type": "text", "text": "PRIVATE_ACP_THOUGHT_SECRET"},
                }
            ),
            acp(
                {
                    "sessionUpdate": "tool_call",
                    "toolCallId": "tk0",
                    "kind": "think",
                    "title": "PRIVATE_THINK_TOOL_SECRET",
                    "status": "in_progress",
                }
            ),
        ],
    )
    thought_act, thought_cmds = native_activity(thought_only, "t2", True)
    assert thought_act is not None
    assert thought_act["state"] == "thinking"
    assert thought_act["label"] == "Thinking"
    assert thought_act["recent_actions"] == []
    assert "preview" not in thought_act
    assert thought_cmds == []
    dumped = json.dumps([thought_act, thought_cmds])
    assert "PRIVATE_ACP_THOUGHT_SECRET" not in dumped
    assert "PRIVATE_THINK_TOOL_SECRET" not in dumped

    tool_running = [
        acp(
            {
                "sessionUpdate": "tool_call",
                "toolCallId": "tc-1",
                "name": "write_file",
                "args": {"Path": "/work/notes.tex"},
                "status": "in_progress",
            }
        )
    ]
    act_run, _ = native_activity(_write_jsonl(tmp_path / "acp_run.jsonl", tool_running), "t2", True)
    assert act_run is not None
    assert act_run["state"] == "working"
    assert act_run["label"] == "Editing file"
    assert act_run["detail"] == "/work/notes.tex"
    assert act_run["recent_actions"] == [
        {"id": "tc-1", "status": "running", "label": "Editing file", "detail": "/work/notes.tex"}
    ]

    tool_finished = [
        *tool_running,
        acp({"sessionUpdate": "tool_call_update", "toolCallId": "tc-1", "status": "completed"}),
        acp(
            {
                "sessionUpdate": "tool_call",
                "toolCallId": "tc-2",
                "kind": "read",
                "locations": [{"path": "sim.py"}],
                "status": "pending",
            }
        ),
        acp({"sessionUpdate": "tool_call_update", "toolCallId": "tc-2", "status": "failed"}),
    ]
    act_done, _ = native_activity(
        _write_jsonl(tmp_path / "acp_done.jsonl", tool_finished), "t2", True
    )
    assert act_done is not None
    assert act_done["state"] == "thinking"
    assert act_done["label"] == "Thinking"
    assert act_done["recent_actions"] == [
        {"id": "tc-1", "status": "completed", "label": "Editing file", "detail": "/work/notes.tex"},
        {"id": "tc-2", "status": "failed", "label": "Reading file", "detail": "sim.py"},
    ]

    msg_events = [
        *tool_finished,
        acp(
            {
                "sessionUpdate": "agent_thought_chunk",
                "content": {"type": "text", "text": "HIDDEN_MIDTURN_THOUGHT"},
            }
        ),
        acp(
            {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "Alpha "}}
        ),
        acp({"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "Beta"}}),
    ]
    msg_log = _write_jsonl(tmp_path / "acp_msg.jsonl", msg_events)
    live_msg, _ = native_activity(msg_log, "t2", True)
    assert live_msg is not None
    assert live_msg["state"] == "responding"
    assert live_msg["label"] == "Writing a response"
    assert live_msg["preview"] == "Alpha Beta"
    assert "HIDDEN_MIDTURN_THOUGHT" not in json.dumps(live_msg)

    non_live_msg, _ = native_activity(msg_log, "t2", False)
    assert non_live_msg is not None
    assert "preview" not in non_live_msg


def test_codex_app_server_reasoning_and_command_streaming(tmp_path: Path) -> None:
    def rpc(method: str, params: dict[str, Any]) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "method": method, "params": params}

    reasoning_log = _write_jsonl(
        tmp_path / "codex_reason.jsonl",
        [
            rpc("turn/started", {"threadId": "th1", "turn": {"id": "turn1"}}),
            rpc("item/reasoning/summaryPartAdded", {"summary": "SECRET_PART_SUMMARY"}),
            rpc("item/reasoning/summaryTextDelta", {"delta": "SECRET_SUMMARY_DELTA"}),
            rpc("item/reasoning/textDelta", {"delta": "SECRET_RAW_REASONING"}),
            rpc(
                "item/started",
                {"item": {"id": "r1", "type": "reasoning", "text": "SECRET_ITEM_REASON"}},
            ),
            rpc(
                "item/completed",
                {"item": {"id": "r1", "type": "reasoning", "summary": ["SECRET_DONE_REASON"]}},
            ),
        ],
    )
    reason_act, reason_cmds = native_activity(reasoning_log, "t3", True)
    assert reason_act is not None
    assert reason_act["state"] == "thinking"
    assert reason_act["label"] == "Thinking"
    assert reason_act["recent_actions"] == []
    assert "preview" not in reason_act
    assert reason_cmds == []
    dumped = json.dumps([reason_act, reason_cmds])
    for secret in (
        "SECRET_PART_SUMMARY",
        "SECRET_SUMMARY_DELTA",
        "SECRET_RAW_REASONING",
        "SECRET_ITEM_REASON",
        "SECRET_DONE_REASON",
    ):
        assert secret not in dumped

    cmd_running = [
        rpc("turn/started", {}),
        rpc(
            "item/started",
            {"item": {"id": "cmd-1", "type": "commandExecution", "command": "python pilot.py"}},
        ),
        rpc("item/commandExecution/outputDelta", {"itemId": "cmd-1", "delta": "line 1\n"}),
        rpc(
            "item/commandExecution/outputDelta",
            {"itemId": "cmd-1", "delta": "A" * 25000 + "TAIL"},
        ),
    ]
    run_log = _write_jsonl(tmp_path / "codex_cmd_run.jsonl", cmd_running)
    act_run, cmds_run = native_activity(run_log, "t3", True)
    assert act_run is not None
    assert act_run["state"] == "running_command"
    assert act_run["label"] == "Running command"
    assert act_run["detail"] == "python pilot.py"
    assert len(cmds_run) == 1
    assert cmds_run[0]["id"] == "native-t3-cmd-1"
    assert cmds_run[0]["status"] == "running"
    assert cmds_run[0]["live"] is True
    assert len(cmds_run[0]["output"]) == 24000
    assert cmds_run[0]["output"].endswith("TAIL")
    assert act_run["recent_actions"][0]["status"] == "running"

    _, cmds_interrupted = native_activity(run_log, "t3", False)
    assert cmds_interrupted[0]["status"] == "interrupted"
    assert cmds_interrupted[0]["live"] is False

    cmd_done = [
        *cmd_running,
        rpc(
            "item/completed",
            {
                "item": {
                    "id": "cmd-1",
                    "type": "commandExecution",
                    "command": "python pilot.py",
                    "exitCode": 0,
                }
            },
        ),
    ]
    act_done, cmds_done = native_activity(
        _write_jsonl(tmp_path / "codex_cmd_done.jsonl", cmd_done), "t3", True
    )
    assert act_done is not None
    assert act_done["state"] == "thinking"
    assert act_done["label"] == "Thinking"
    assert cmds_done[0]["status"] == "succeeded"
    assert cmds_done[0]["live"] is False
    assert cmds_done[0]["output"].endswith("TAIL")
    assert act_done["recent_actions"][0]["status"] == "succeeded"


def test_codex_app_server_tools_and_agent_message_streaming(tmp_path: Path) -> None:
    def rpc(method: str, params: dict[str, Any]) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "method": method, "params": params}

    events = [
        rpc("turn/started", {}),
        rpc(
            "item/started",
            {
                "item": {
                    "id": "fc-1",
                    "type": "fileChange",
                    "changes": [{"path": "solver.py", "kind": "update"}],
                }
            },
        ),
        rpc(
            "item/completed",
            {"item": {"id": "fc-1", "type": "fileChange", "status": "completed"}},
        ),
        rpc(
            "item/started",
            {
                "item": {
                    "id": "mcp-1",
                    "type": "mcpToolCall",
                    "server": "simjecture",
                    "tool": "run_simulation",
                    "arguments": {"name": "grid-check"},
                }
            },
        ),
        rpc(
            "item/completed",
            {"item": {"id": "mcp-1", "type": "mcpToolCall", "status": "failed", "error": "boom"}},
        ),
        rpc("item/started", {"item": {"id": "ws-1", "type": "webSearch", "query": "MHD Alfven"}}),
        rpc("item/completed", {"item": {"id": "ws-1", "type": "webSearch", "status": "completed"}}),
        rpc(
            "item/started",
            {"item": {"id": "cmd-fail", "type": "commandExecution", "command": ["false"]}},
        ),
        rpc(
            "item/completed",
            {
                "item": {
                    "id": "cmd-fail",
                    "type": "commandExecution",
                    "command": ["false"],
                    "exitCode": 1,
                    "aggregatedOutput": "boom",
                }
            },
        ),
    ]
    tool_log = _write_jsonl(tmp_path / "codex_tools.jsonl", events)
    act, cmds = native_activity(tool_log, "t4", True)
    assert act is not None
    assert act["state"] == "thinking"
    assert act["label"] == "Thinking"
    assert act["recent_actions"] == [
        {"id": "fc-1", "status": "completed", "label": "Editing file", "detail": "solver.py"},
        {
            "id": "mcp-1",
            "status": "failed",
            "label": "Launching simulation",
            "detail": "grid-check",
        },
        {"id": "ws-1", "status": "completed", "label": "Searching the web", "detail": "MHD Alfven"},
        {"id": "cmd-fail", "status": "failed", "label": "Running command", "detail": "false"},
    ]
    assert cmds[0]["status"] == "failed"
    assert cmds[0]["output"] == "boom"

    msg_events = [
        *events,
        rpc("item/started", {"item": {"id": "msg-1", "type": "agentMessage", "text": ""}}),
        rpc("item/agentMessage/delta", {"itemId": "msg-1", "delta": "Energy drift "}),
        rpc("item/agentMessage/delta", {"itemId": "msg-1", "delta": "is 1e-7."}),
    ]
    msg_log = _write_jsonl(tmp_path / "codex_msg.jsonl", msg_events)
    live_act, _ = native_activity(msg_log, "t4", True)
    assert live_act is not None
    assert live_act["state"] == "responding"
    assert live_act["label"] == "Writing a response"
    assert live_act["preview"] == "Energy drift is 1e-7."

    done_act, _ = native_activity(msg_log, "t4", False)
    assert done_act is not None
    assert "preview" not in done_act

    final_log = _write_jsonl(
        tmp_path / "codex_msg_done.jsonl",
        [
            *msg_events,
            rpc(
                "item/completed",
                {
                    "item": {
                        "id": "msg-1",
                        "type": "agentMessage",
                        "text": "Energy drift is 1e-7. Verified.",
                    }
                },
            ),
        ],
    )
    final_live, _ = native_activity(final_log, "t4", True)
    assert final_live is not None
    assert final_live["preview"] == "Energy drift is 1e-7. Verified."
    final_done, _ = native_activity(final_log, "t4", False)
    assert final_done is not None
    assert "preview" not in final_done
