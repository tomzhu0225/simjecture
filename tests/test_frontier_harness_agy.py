"""Regression tests for AGY-1..AGY-5 frontier harness fixes and prompt slimming."""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

import pytest
from pydantic import ValidationError

from conjecture_solver.agent_skills import skill_context
from conjecture_solver.agent_supervisor import AgentSupervisor, parse_judge_stream
from conjecture_solver.report_state import default_report_reserve
from conjecture_solver.research_oversight import durable_signature, trace_summary
from conjecture_solver.research_service import ResearchService, put
from conjecture_solver.research_supervisor import ResearchSupervisor
from conjecture_solver.research_swarm_staging import _build_worker_prompt
from conjecture_solver.study_contract import prepare_study_launch
from conjecture_solver.study_launch import NativeStudyRequest, materialize_native, resume_native
from conjecture_solver.study_status import study_status


def _python_s_shebang() -> str:
    if " " not in sys.executable and len(sys.executable) < 110:
        return f"#!{sys.executable} -S\n"
    return f"#!{sys.executable}\n"


@pytest.mark.parametrize(
    "backend,resume_flag",
    [("agy", "--conversation"), ("grok", "--resume")],
)
def test_agy_and_grok_frontier_worker_persists_and_resumes_cursor(
    tmp_path: Path, backend: str, resume_flag: str
) -> None:
    """AGY-1: autonomous frontier studies save and reuse worker_cursor without interactive flag."""
    study = ResearchService.create(
        tmp_path / "study",
        "Bounded numerical claim.",
        wall_seconds=300,
        swarm_enabled=False,
    )
    instructions = tmp_path / "instructions.txt"
    instructions.write_text("Verify the claim.")
    study.freeze_protocol("Verify the claim.")

    fake = tmp_path / f"fake-{backend}"
    fake.write_text(
        _python_s_shebang()
        + "import json, sys\n"
        "from pathlib import Path\n"
        "args = sys.argv[1:]\n"
        "is_judge = '--disable-slash-commands' in args or '--max-turns' in args\n"
        "Path('captured-argv.json').write_text(json.dumps(args))\n"
        f"backend = {backend!r}\n"
        "cid = 'judge-session' if is_judge else 'worker-session-1'\n"
        "if backend == 'agy':\n"
        "    print(json.dumps({'event': 'init', 'conversation_id': cid, 'init': {'model': 'm'}}))\n"
        "    print(json.dumps({'event': 'result', 'result': {\n"
        "        'conversation_id': cid, 'status': 'SUCCESS', 'response': '{\"ok\": true}',\n"
        "        'usage': {'input_tokens': 100, 'cache_read_tokens': 50, "
        "'output_tokens': 20, 'thinking_tokens': 5}\n"
        "    }}))\n"
        "else:\n"
        "    print(json.dumps({'type': 'assistant', 'session_id': cid, 'message': {\n"
        "        'id': 'm1', 'usage': {'input_tokens': 100, 'output_tokens': 20, "
        "'cache_read_input_tokens': 50, 'cache_creation_input_tokens': 0}\n"
        "    }}))\n"
        "    print(json.dumps({'type': 'result', 'subtype': 'success', "
        "'session_id': cid, 'result': '{\"ok\": true}'}))\n"
    )
    fake.chmod(0o755)
    sup = ResearchSupervisor(
        argparse.Namespace(
            campaign=study.root,
            state_dir=study.root / "supervisor",
            instructions_file=instructions,
            wall_seconds=300,
            turn_seconds=30,
            backend=backend,
            executable=str(fake),
            model="fixture-model",
            judge_model="fixture-model",
            director_enabled=False,
        )
    )
    assert not getattr(sup.args, "interactive_activity", False)
    assert "RESEARCH_GUIDE.md" not in sup.prompt() or "# Research Guide" in sup.prompt()
    full_prompt = sup.prompt()
    assert "# Research Guide" in full_prompt

    turn1 = sup.directory / "turn-00001"
    turn1.mkdir()
    assert sup.launch(turn1, full_prompt) == 0
    assert sup.state["worker_cursor"] == "worker-session-1"
    argv1 = json.loads((sup.service.work / "captured-argv.json").read_text())
    assert resume_flag not in argv1

    # Judge launch must not pass worker_cursor and must not overwrite it.
    judge_dir = sup.directory / "judge-review-1"
    judge_dir.mkdir()
    assert sup.launch(judge_dir, "Judge prompt.", judge=True) == 0
    judge_argv = json.loads((judge_dir / "captured-argv.json").read_text())
    assert resume_flag not in judge_argv
    assert sup.state["worker_cursor"] == "worker-session-1"

    # Turn 2 resumes the saved conversation and uses the compact continuation prompt.
    resumed_prompt = sup.prompt()
    assert "Continue your investigation" in resumed_prompt
    assert "# Research Guide" not in resumed_prompt
    turn2 = sup.directory / "turn-00002"
    turn2.mkdir()
    assert sup.launch(turn2, resumed_prompt) == 0
    argv2 = json.loads((sup.service.work / "captured-argv.json").read_text())
    assert argv2[argv2.index(resume_flag) + 1] == "worker-session-1"


@pytest.mark.parametrize("backend", ["agy", "grok"])
def test_structured_workflow_does_not_persist_or_resume_cursor(
    tmp_path: Path, backend: str
) -> None:
    """AGY-1 guard: legacy structured workflow (without interactive_activity) stays stateless."""
    root = tmp_path / "campaign"
    root.mkdir()
    fake = tmp_path / f"fake-{backend}-structured"
    fake.write_text(
        _python_s_shebang()
        + "import json, sys\nfrom pathlib import Path\n"
        "Path('argv.json').write_text(json.dumps(sys.argv[1:]))\n"
        + (
            "print(json.dumps({'event': 'result', 'result': {'conversation_id': 'c1', "
            "'status': 'SUCCESS', 'response': 'ok'}}))\n"
            if backend == "agy"
            else "print(json.dumps({'type': 'result', 'subtype': 'success', "
            "'session_id': 's1', 'result': 'ok'}))\n"
        )
    )
    fake.chmod(0o755)
    sup = AgentSupervisor(
        argparse.Namespace(
            campaign=root,
            state_dir=root / "supervisor",
            wall_seconds=30,
            turn_seconds=10,
            backend=backend,
            executable=str(fake),
            model="fixture",
            judge_model="fixture",
            workflow="structured",
        )
    )
    d1 = sup.directory / "turn-1"
    d1.mkdir()
    assert sup.launch(d1, "structured turn") == 0
    assert "worker_cursor" not in sup.state


def test_agy_cumulative_multi_turn_and_interrupted_usage_no_double_count(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """AGY-2: cumulative result.usage, deduplicated interrupted steps, and zero-reset safety."""
    study = ResearchService.create(tmp_path / "study", "AGY usage claim.", wall_seconds=300)
    instructions = tmp_path / "instructions.txt"
    instructions.write_text("Check usage.")
    study.freeze_protocol("Check usage.")

    script = tmp_path / "fake-agy-usage"
    script.write_text(
        _python_s_shebang()
        + "import json, os, sys\nfrom pathlib import Path\n"
        "mode = os.environ['FAKE_AGY_MODE']\n"
        "if mode == 'turn1':\n"
        "    print(json.dumps({'event': 'init', 'conversation_id': 'conv-w'}))\n"
        "    print(json.dumps({'event': 'step_update', 'step_update': {\n"
        "        'conversation_id': 'conv-w', 'step_index': 1, 'state': 'DONE',\n"
        "        'step_type': 'agent_response',\n"
        "        'usage': {'input_tokens': 1000, 'cache_read_tokens': 2000, "
        "'output_tokens': 150, 'thinking_tokens': 50}}}))\n"
        "    print(json.dumps({'event': 'result', 'result': {'conversation_id': 'conv-w',\n"
        "        'status': 'SUCCESS', 'response': 'turn 1 done',\n"
        "        'usage': {'input_tokens': 1000, 'cache_read_tokens': 2000, "
        "'output_tokens': 150, 'thinking_tokens': 50}}}))\n"
        "elif mode == 'turn2_interrupted':\n"
        "    # Hard interrupt (no result event) + duplicate step_index 10 + new step_index 12.\n"
        "    print(json.dumps({'event': 'init', 'conversation_id': 'conv-w'}))\n"
        "    print(json.dumps({'event': 'step_update', 'step_update': {\n"
        "        'conversation_id': 'conv-w', 'step_index': 10, 'state': 'ACTIVE',\n"
        "        'step_type': 'agent_response',\n"
        "        'usage': {'input_tokens': 20, 'cache_read_tokens': 100, "
        "'output_tokens': 5, 'thinking_tokens': 2}}}))\n"
        "    print(json.dumps({'event': 'step_update', 'step_update': {\n"
        "        'conversation_id': 'conv-w', 'step_index': 10, 'state': 'DONE',\n"
        "        'step_type': 'agent_response',\n"
        "        'usage': {'input_tokens': 40, 'cache_read_tokens': 300, "
        "'output_tokens': 15, 'thinking_tokens': 5}}}))\n"
        "    print(json.dumps({'event': 'step_update', 'step_update': {\n"
        "        'conversation_id': 'conv-w', 'step_index': 12, 'state': 'DONE',\n"
        "        'step_type': 'agent_response',\n"
        "        'usage': {'input_tokens': 60, 'cache_read_tokens': 400, "
        "'output_tokens': 25, 'thinking_tokens': 15}}}))\n"
        "elif mode == 'turn3_resumed_result':\n"
        "    # Cumulative result.usage across turns 1+2+3 (must overwrite, never double-count).\n"
        "    print(json.dumps({'event': 'result', 'result': {'conversation_id': 'conv-w',\n"
        "        'status': 'SUCCESS', 'response': 'turn 3 done',\n"
        "        'usage': {'input_tokens': 1250, 'cache_read_tokens': 3500, "
        "'output_tokens': 240, 'thinking_tokens': 90}}}))\n"
        "elif mode == 'turn4_quota_zero':\n"
        "    print(json.dumps({'event': 'result', 'result': {'conversation_id': 'conv-w',\n"
        "        'status': 'ERROR', 'response': '', 'error': 'quota',\n"
        "        'usage': {'input_tokens': 0, 'cache_read_tokens': 0, "
        "'output_tokens': 0, 'thinking_tokens': 0}}}))\n"
        "elif mode == 'judge':\n"
        "    print(json.dumps({'event': 'result', 'result': {'conversation_id': 'conv-j',\n"
        "        'status': 'SUCCESS', 'response': '{\"decision\":\"approved\"}',\n"
        "        'usage': {'input_tokens': 500, 'cache_read_tokens': 0, "
        "'output_tokens': 40, 'thinking_tokens': 10}}}))\n"
    )
    script.chmod(0o755)

    sup = ResearchSupervisor(
        argparse.Namespace(
            campaign=study.root,
            state_dir=study.root / "supervisor",
            instructions_file=instructions,
            wall_seconds=300,
            turn_seconds=30,
            backend="agy",
            executable=str(script),
            model="gemini-4-neon-low",
            judge_model="gemini-4-neon-low",
            director_enabled=False,
        )
    )

    # Turn 1: initial result.usage
    monkeypatch.setenv("FAKE_AGY_MODE", "turn1")
    d1 = sup.directory / "turn-00001"
    d1.mkdir()
    assert sup.launch(d1, "t1") == 0
    assert sup.state["usage_by_thread"]["conv-w"] == {
        "input_tokens": 3000,
        "cached_input_tokens": 2000,
        "uncached_input_tokens": 1000,
        "output_tokens": 150,
        "reasoning_output_tokens": 50,
    }
    assert sup.state["usage_roles_by_thread"]["conv-w"] == "worker"
    u1 = json.loads((d1 / "usage.json").read_text())
    assert u1["scope"] == "cumulative_thread" and not u1["missing_usage"]

    # Turn 2: hard interrupt (no result); deduplicated steps merge onto Turn 1.
    monkeypatch.setenv("FAKE_AGY_MODE", "turn2_interrupted")
    d2 = sup.directory / "turn-00002"
    d2.mkdir()
    assert sup.launch(d2, "t2") == 0
    assert sup.state["usage_by_thread"]["conv-w"] == {
        "input_tokens": 3800,
        "cached_input_tokens": 2700,
        "uncached_input_tokens": 1100,
        "output_tokens": 190,
        "reasoning_output_tokens": 70,
    }

    # Turn 3: resumed result.usage reconciles cleanly (no double-counting!).
    monkeypatch.setenv("FAKE_AGY_MODE", "turn3_resumed_result")
    d3 = sup.directory / "turn-00003"
    d3.mkdir()
    assert sup.launch(d3, "t3") == 0
    assert sup.state["usage_by_thread"]["conv-w"] == {
        "input_tokens": 4750,
        "cached_input_tokens": 3500,
        "uncached_input_tokens": 1250,
        "output_tokens": 240,
        "reasoning_output_tokens": 90,
    }

    # Turn 4: all-zero error result does NOT clobber prior recorded totals.
    monkeypatch.setenv("FAKE_AGY_MODE", "turn4_quota_zero")
    d4 = sup.directory / "turn-00004"
    d4.mkdir()
    assert sup.launch(d4, "t4") == 0
    assert sup.state["usage_by_thread"]["conv-w"]["input_tokens"] == 4750
    assert sup.state["usage_incomplete_turns"] == 1
    assert sup.state["usage_unreported_threads"] == {"conv-w": "worker"}

    # Independent judge call records separate conversation under reviewer role.
    monkeypatch.setenv("FAKE_AGY_MODE", "judge")
    dj = sup.directory / "judge-review-1"
    dj.mkdir()
    assert sup.launch(dj, "judge", judge=True) == 0
    assert sup.state["usage_roles_by_thread"]["conv-j"] == "reviewer"

    status = study_status(study.root)
    assert status["usage_available"] is True
    assert status["usage"]["input_tokens"] == 4750 + 500
    assert status["usage"]["cached_input_tokens"] == 3500
    assert status["usage"]["output_tokens"] == 240 + 40
    assert status["usage"]["reasoning_output_tokens"] == 90 + 10
    assert status["usage_details"]["by_role"]["worker"]["uncached_input_tokens"] == 1250
    assert status["usage_details"]["cache_usage_complete"] is True
    assert status["usage_details"]["reasoning_usage_complete"] is True


def test_agy_trace_summary_counts_step_update_tools_and_detects_progress(tmp_path: Path) -> None:
    """AGY-3: trace_summary reads step_update tools, deduplicates ACTIVE/DONE, tracks stalls."""
    study = ResearchService.create(tmp_path / "study", "Trace claim.", wall_seconds=300)
    instructions = tmp_path / "instructions.txt"
    instructions.write_text("Check oversight.")
    study.freeze_protocol("Check oversight.")
    sup = ResearchSupervisor(
        argparse.Namespace(
            campaign=study.root,
            state_dir=study.root / "supervisor",
            instructions_file=instructions,
            wall_seconds=300,
            turn_seconds=30,
            backend="agy",
            executable="unused",
            model="fixture",
            judge_model="fixture",
            director_enabled=False,
        )
    )

    def _write_agy_stream(path: Path, events: list[dict]) -> None:
        path.write_text("\n".join(json.dumps(e) for e in events) + "\n")

    # Turn 1: live AGY step_update with ACTIVE+DONE for read_file (step 2) and run_command (step 5).
    t1 = sup.directory / "turn-1"
    t1.mkdir()
    _write_agy_stream(
        t1 / "response.json",
        [
            {"event": "init", "conversation_id": "c1"},
            {
                "event": "step_update",
                "step_update": {
                    "step_index": 1,
                    "step_type": "thinking",
                    "text": "PRIVATE_THOUGHT",
                },
            },
            {
                "event": "step_update",
                "step_update": {
                    "conversation_id": "c1",
                    "step_index": 2,
                    "state": "ACTIVE",
                    "step_type": "tool",
                    "tool_name": "read_file",
                    "tool_info": {"name": "read_file", "parameters": {"Path": "calc.py"}},
                },
            },
            {
                "event": "step_update",
                "step_update": {
                    "conversation_id": "c1",
                    "step_index": 2,
                    "state": "DONE",
                    "duration_seconds": 1.12,
                    "step_type": "tool",
                    "tool_name": "read_file",
                    "tool_info": {
                        "name": "read_file",
                        "parameters": {"Path": "calc.py"},
                        "output": "10 lines",
                    },
                },
            },
            {
                "event": "step_update",
                "step_update": {
                    "conversation_id": "c1",
                    "step_index": 5,
                    "state": "DONE",
                    "duration_seconds": 0.42,
                    "step_type": "tool",
                    "tool_name": "run_command",
                    "tool_info": {
                        "name": "run_command",
                        "parameters": {"CommandLine": "python calc.py"},
                    },
                },
            },
            {
                "event": "result",
                "result": {
                    "conversation_id": "c1",
                    "status": "SUCCESS",
                    "response": "Public reply",
                },
            },
        ],
    )
    summary = trace_summary(t1 / "response.json")
    assert summary["kinds"] == {"tool_use": 2}
    assert len(summary["actions"]) == 2
    assert summary["messages"] == ["Public reply"]
    assert "PRIVATE_THOUGHT" not in json.dumps(summary)

    sup.observe_turn(t1, durable_signature(study))
    assert sup.state["no_progress_streak"] == 0

    # Turn 2: identical tool calls with new step_index/duration must NOT spoof new progress.
    t2 = sup.directory / "turn-2"
    t2.mkdir()
    _write_agy_stream(
        t2 / "response.json",
        [
            {
                "event": "step_update",
                "step_update": {
                    "conversation_id": "c1",
                    "step_index": 12,
                    "state": "DONE",
                    "duration_seconds": 0.99,
                    "step_type": "tool",
                    "tool_name": "read_file",
                    "tool_info": {
                        "name": "read_file",
                        "parameters": {"Path": "calc.py"},
                        "output": "10 lines",
                    },
                },
            },
        ],
    )
    sup.observe_turn(t2, durable_signature(study))
    assert sup.state["no_progress_streak"] == 1

    # Turn 3: legacy payload format remains supported.
    t3 = sup.directory / "turn-3"
    t3.mkdir()
    _write_agy_stream(
        t3 / "response.json",
        [
            {
                "event": "step_update",
                "name": "read_file",
                "payload": {"step_type": "tool", "path": "other.py"},
            }
        ],
    )
    assert trace_summary(t3 / "response.json")["kinds"] == {"tool_use": 1}
    sup.observe_turn(t3, durable_signature(study))
    assert sup.state["no_progress_streak"] == 0


def test_agy_judge_readonly_tools_allowlist_and_launch_alignment(tmp_path: Path) -> None:
    """AGY-4: allow_readonly_tools permits read-only inspection and rejects mutating/shell tools."""
    stream = tmp_path / "judge.jsonl"

    def _write(tool_event: dict | None) -> None:
        lines = []
        if tool_event is not None:
            lines.append(json.dumps(tool_event))
        lines.append(
            json.dumps(
                {
                    "event": "result",
                    "result": {"status": "SUCCESS", "response": '{"decision": "approved"}'},
                }
            )
        )
        stream.write_text("\n".join(lines) + "\n")

    for readonly_tool in ("read_file", "view_file", "list_dir", "find_by_name", "grep_search"):
        _write(
            {
                "event": "step_update",
                "step_update": {
                    "step_type": "tool",
                    "state": "DONE",
                    "tool_name": readonly_tool,
                    "tool_info": {"name": readonly_tool, "parameters": {"Path": "calc.py"}},
                },
            }
        )
        with pytest.raises(ValueError, match="used a tool"):
            parse_judge_stream(stream, "agy", allow_readonly_tools=False)
        assert parse_judge_stream(stream, "agy", allow_readonly_tools=True) == {
            "decision": "approved"
        }

    for forbidden_tool in (
        "write_file",
        "write_to_file",
        "edit_file",
        "replace_file_content",
        "run_command",
        "invoke_subagent",
        None,
    ):
        payload: dict = {"step_type": "tool", "state": "DONE"}
        if forbidden_tool is not None:
            payload["tool_name"] = forbidden_tool
        _write({"event": "step_update", "step_update": payload})
        with pytest.raises(ValueError, match="used a tool"):
            parse_judge_stream(stream, "agy", allow_readonly_tools=True)

    # Verify frontier AGY judge launch adds study root read visibility without skip-permissions.
    study = ResearchService.create(tmp_path / "study", "Judge launch test.", wall_seconds=300)
    instructions = tmp_path / "instructions.txt"
    instructions.write_text("Check judge launch.")
    study.freeze_protocol("Check judge launch.")
    fake = tmp_path / "fake-agy-judge"
    fake.write_text(
        _python_s_shebang()
        + "import json, sys\nfrom pathlib import Path\n"
        "Path('argv.json').write_text(json.dumps(sys.argv[1:]))\n"
        "print(json.dumps({'event': 'result', 'result': "
        "{'status': 'SUCCESS', 'response': '{\"ok\": true}'}}))\n"
    )
    fake.chmod(0o755)
    sup = ResearchSupervisor(
        argparse.Namespace(
            campaign=study.root,
            state_dir=study.root / "supervisor",
            instructions_file=instructions,
            wall_seconds=300,
            turn_seconds=30,
            backend="agy",
            executable=str(fake),
            model="fixture",
            judge_model="fixture",
            director_enabled=False,
        )
    )
    jdir = sup.directory / "judge-review-1"
    jdir.mkdir()
    assert sup.launch(jdir, "Review the evidence.", judge=True) == 0
    argv = json.loads((jdir / "argv.json").read_text())
    assert "--disable-slash-commands" in argv
    assert "--dangerously-skip-permissions" not in argv
    assert argv[argv.index("--add-dir") + 1] == str(study.root)
    task_text = (jdir / "task.txt").read_text()
    assert "do not call run_command" in task_text


def test_zero_report_reserve_and_short_budget_default_scaling(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """AGY-5: --report-reserve-seconds 0 disables reserve and short studies default to 0."""
    import conjecture_solver.execution as execution

    monkeypatch.setattr(execution, "require_execution_backend", lambda _: {"available": True})

    assert default_report_reserve(30) == 0
    assert default_report_reserve(150) == 0
    assert default_report_reserve(599) == 0
    assert default_report_reserve(600) == 150
    assert default_report_reserve(1800) == 450
    assert default_report_reserve(43200) == 600

    # Explicit reserve=0 disables finalization_policy and enforces immutability on resume.
    s0 = ResearchService.create(
        tmp_path / "zero-reserve",
        "Zero reserve claim.",
        wall_seconds=3600,
        report_reserve_seconds=0,
    )
    assert "finalization_policy" not in s0.manifest
    reopened = ResearchService.create(s0.root, "Zero reserve claim.", report_reserve_seconds=0)
    assert reopened.root == s0.root
    with pytest.raises(ValueError, match="immutable"):
        ResearchService.create(s0.root, "Zero reserve claim.", report_reserve_seconds=60)
    with pytest.raises(ValueError):
        ResearchService.create(tmp_path / "neg", "Neg claim.", report_reserve_seconds=-5)

    # NativeStudyRequest accepts 0, materializes without finalization_policy, and resumes cleanly.
    req = NativeStudyRequest(
        hypothesis="Micro study claim.",
        campaign_id="study-micro",
        output_directory=str(tmp_path / "native-zero"),
        backend="agy",
        model="gemini-4-neon-low",
        agent_executable=sys.executable,
        capability_directory="none",
        max_wall_seconds=300,
        report_reserve_seconds=0,
    )
    plan = materialize_native(req)
    assert "finalization_policy" not in ResearchService(plan.output_directory).manifest
    assert plan.argv[plan.argv.index("--report-reserve-seconds") + 1] == "0.0"
    assert resume_native(plan.output_directory).request.report_reserve_seconds == 0.0
    with pytest.raises(ValidationError):
        NativeStudyRequest(
            hypothesis="Neg claim.",
            campaign_id="study-neg",
            output_directory=str(tmp_path / "native-neg"),
            backend="agy",
            model="m",
            max_wall_seconds=300,
            report_reserve_seconds=-1,
        )

    # prepare_study_launch: short default (<600s) disables reserve; >=600s sets scaled reserve;
    # explicit --report-reserve-seconds 0 disables reserve even on long studies.
    hyp = tmp_path / "hyp.txt"
    inst = tmp_path / "inst.txt"
    hyp.write_text("CLI reserve claim.")
    inst.write_text("Test reserve.")
    for name, wall, explicit, expected in [
        ("short-default", 300.0, None, None),
        ("long-zero", 3600.0, 0.0, None),
        ("long-default", 1800.0, None, 450.0),
    ]:
        args = argparse.Namespace(
            campaign=tmp_path / name,
            hypothesis_file=hyp,
            instructions_file=inst,
            state_dir=None,
            mode="minimal",
            backend="agy",
            model="fixture",
            judge_model=None,
            judge_backend=None,
            judge_executable=None,
            judge_provider_config=None,
            executable=sys.executable,
            capabilities=Path("none"),
            execution_backend="process-cooperative",
            wall_seconds=wall,
            turn_seconds=60.0,
            report_reserve_seconds=explicit,
            director_enabled=False,
            swarm_enabled=False,
            max_swarm_workers=None,
            allow_solver_development=True,
        )
        prepared = prepare_study_launch(args)
        policy = prepared.service.manifest.get("finalization_policy")
        if expected is None:
            assert policy is None
        else:
            assert policy["reserve_seconds"] == expected


def test_skill_context_capability_scoping_and_backward_compatibility() -> None:
    """P1 slimming: skill_context() keeps full default and filters cleanly when scoped."""
    full = skill_context()
    assert "flash-mhd" in full and "warpx" in full and "quantum-espresso" in full
    assert "python-experiment" in full and "scientific-paper-writing" in full

    python_only = skill_context(capabilities=())
    assert "python-experiment" in python_only and "scientific-markdown" in python_only
    excluded_skills = (
        "flash-mhd",
        "warpx",
        "quantum-espresso",
        "elmer",
        "cst",
        "scientific-paper-writing",
    )
    for excluded in excluded_skills:
        assert f"- {excluded}:" not in python_only
    assert len(python_only) < len(full) * 0.35

    matched = skill_context(capabilities=["warpx-cpu-26.12", "flash-custom--at-node1"])
    assert "- warpx:" in matched and "- flash-mhd:" in matched and "- python-experiment:" in matched
    assert "- quantum-espresso:" not in matched and "- elmer:" not in matched

    explicit_only = skill_context(include_skills=["optics-prt"], include_general=False)
    assert "- optics-prt:" in explicit_only
    assert "- python-experiment:" not in explicit_only and "- warpx:" not in explicit_only
    assert skill_context(include_skills=(), include_general=False) == ""


def test_research_guide_trims_unused_sections_and_keeps_active_ones(tmp_path: Path) -> None:
    """P1 slimming: RESEARCH_GUIDE.md omits SSH/MPI/director/swarm/solver sections when unused."""
    inst = tmp_path / "instructions.txt"
    inst.write_text("Verify the claim.")

    # 1. Local Python-only study without director, swarm, or solver development.
    slim_study = ResearchService.create(
        tmp_path / "slim",
        "Local Python claim.",
        wall_seconds=300,
        swarm_enabled=False,
        allow_solver_development=False,
    )
    slim_study.freeze_protocol("Verify the claim.")
    slim_sup = ResearchSupervisor(
        argparse.Namespace(
            campaign=slim_study.root,
            state_dir=slim_study.root / "supervisor",
            instructions_file=inst,
            wall_seconds=300,
            turn_seconds=60,
            backend="agy",
            executable="unused",
            model="fixture",
            judge_model="fixture",
            director_enabled=False,
        )
    )
    slim_guide = slim_sup._full_prompt()
    for omitted in (
        "lab.machines()",
        "lab.fetch_remote",
        "remote_inputs=",
        "SIMJECTURE_MPI_HELPER",
        "lab.register_capability",
        "lab.method(",
        "lab.director_ack",
        "lab.request_help",
        "lab.swarm_spawn",
        "swarm_workers",
        "- flash-mhd:",
        "- warpx:",
    ):
        assert omitted not in slim_guide, f"Unexpected section {omitted!r} in slim guide"
    for required in ("lab.run(", "lab.analyze(", "lab.review(", "lab.commit(", "python-experiment"):
        assert required in slim_guide

    # 2. Director + solver-dev enabled, swarm disabled: keeps director/help/register/method,
    #    omits swarm and remote/MPI sections.
    dir_study = ResearchService.create(
        tmp_path / "dir-noswarm",
        "Director without swarm claim.",
        wall_seconds=600,
        swarm_enabled=False,
        allow_solver_development=True,
    )
    dir_study.freeze_protocol("Verify the claim.")
    dir_sup = ResearchSupervisor(
        argparse.Namespace(
            campaign=dir_study.root,
            state_dir=dir_study.root / "supervisor",
            instructions_file=inst,
            wall_seconds=600,
            turn_seconds=60,
            backend="agy",
            executable="unused",
            model="fixture",
            judge_model="fixture",
            director_enabled=True,
        )
    )
    dir_guide = dir_sup._full_prompt()
    for present in (
        "lab.director_ack",
        "lab.request_help",
        "lab.register_capability",
        "lab.method(",
    ):
        assert present in dir_guide
    for omitted in (
        "lab.swarm_spawn",
        "swarm_workers",
        "lab.machines()",
        "lab.fetch_remote",
        "SIMJECTURE_MPI_HELPER",
    ):
        assert omitted not in dir_guide

    # 3. Full-featured study with remote pool, capability, director, and swarm.
    full_study = ResearchService.create(
        tmp_path / "full", "Full remote claim.", wall_seconds=1800, swarm_enabled=True
    )
    full_study.freeze_protocol("Verify the claim.")
    manifest = full_study.manifest
    manifest["execution_pool"] = {"workers": {"node-a": {}}, "capabilities": {}}
    manifest["capability_hashes"] = {"warpx-cpu-26.12": "abc123"}
    put(full_study.root / "research.json", manifest)
    full_sup = ResearchSupervisor(
        argparse.Namespace(
            campaign=full_study.root,
            state_dir=full_study.root / "supervisor",
            instructions_file=inst,
            wall_seconds=1800,
            turn_seconds=60,
            backend="agy",
            executable="unused",
            model="fixture",
            judge_model="fixture",
            director_enabled=True,
        )
    )
    full_guide = full_sup._full_prompt()
    for present in (
        "lab.machines()",
        "lab.fetch_remote",
        "SIMJECTURE_MPI_HELPER",
        "lab.register_capability",
        "lab.director_ack",
        "lab.request_help",
        "lab.swarm_spawn",
        "- warpx:",
    ):
        assert present in full_guide
    assert len(slim_guide) < len(full_guide) * 0.70
    assert "AGY stream reliability" in full_guide
    # Non-AGY backends must not receive the AGY-specific chunking note.
    codex_sup = ResearchSupervisor(
        argparse.Namespace(
            campaign=full_study.root,
            state_dir=full_study.root / "supervisor_codex",
            instructions_file=inst,
            wall_seconds=1800,
            turn_seconds=60,
            backend="codex",
            executable="unused",
            model="fixture",
            judge_model="fixture",
            director_enabled=True,
        )
    )
    assert "AGY stream reliability" not in codex_sup._full_prompt()


def test_swarm_worker_prompt_omits_skill_catalog_unless_requested(tmp_path: Path) -> None:
    """P1 slimming: swarm workers skip the 24-skill dump unless member spec requests skills."""
    study = ResearchService.create(
        tmp_path / "study", "Swarm skill scoping.", wall_seconds=1800, swarm_enabled=True
    )
    (study.work / "calc.py").write_text("print(1)\n")
    spawned = study.swarm_spawn(
        [
            {
                "name": "plain-worker",
                "role": "analyst",
                "task": "Analyze local numerical convergence table.",
                "completion_criteria": "Write metrics.json with convergence rates.",
                "outputs": ["metrics.json"],
            },
            {
                "name": "optics-worker",
                "role": "solver",
                "task": "Check multilayer Fresnel reflection spectra.",
                "completion_criteria": "Write optics.json with Brewster check.",
                "outputs": ["optics.json"],
                "skills": ["optics-prt"],
            },
        ],
        title="Scoped skills swarm",
    )
    swarm_rec = json.loads((study.root / "swarms" / spawned["id"] / "swarm.json").read_text())
    by_name = {m["name"]: study._read("swarm_workers", m["id"]) for m in spawned["members"]}
    for rec in by_name.values():
        rec["deadline"] = time.time() + 120.0

    plain_prompt = _build_worker_prompt(
        swarm_rec, by_name["plain-worker"], study.root / by_name["plain-worker"]["workspace"], []
    )
    assert "AVAILABLE SIMJECTURE RESEARCH SKILLS" not in plain_prompt
    assert "- flash-mhd:" not in plain_prompt
    assert len(plain_prompt) < 3000

    optics_prompt = _build_worker_prompt(
        swarm_rec, by_name["optics-worker"], study.root / by_name["optics-worker"]["workspace"], []
    )
    assert "AVAILABLE SIMJECTURE RESEARCH SKILLS" in optics_prompt
    assert "- optics-prt:" in optics_prompt
    assert "- flash-mhd:" not in optics_prompt and "- warpx:" not in optics_prompt


def test_grok_stream_usage_accounting_deduplicates_messages_and_records_status(
    tmp_path: Path,
) -> None:
    """AGY-2: Grok stream usage deduplicates assistant messages and populates study usage."""
    study = ResearchService.create(tmp_path / "study", "Grok usage claim.", wall_seconds=300)
    instructions = tmp_path / "instructions.txt"
    instructions.write_text("Verify Grok usage.")
    study.freeze_protocol("Verify Grok usage.")
    fake = tmp_path / "fake-grok-usage"
    fake.write_text(
        _python_s_shebang()
        + "import json\n"
        "msg = {'type': 'assistant', 'session_id': 'grok-s1', 'message': {\n"
        "    'id': 'msg-1', 'usage': {'input_tokens': 80, 'output_tokens': 30, "
        "'cache_read_input_tokens': 200, 'cache_creation_input_tokens': 20}\n"
        "}}\n"
        "print(json.dumps(msg))\n"
        "print(json.dumps(msg))\n"
        "print(json.dumps({'type': 'result', 'subtype': 'success', "
        "'session_id': 'grok-s1', 'result': 'done'}))\n"
    )
    fake.chmod(0o755)
    sup = ResearchSupervisor(
        argparse.Namespace(
            campaign=study.root,
            state_dir=study.root / "supervisor",
            instructions_file=instructions,
            wall_seconds=300,
            turn_seconds=30,
            backend="grok",
            executable=str(fake),
            model="grok-4.5",
            judge_model="grok-4.5",
            director_enabled=False,
        )
    )
    turn = sup.directory / "turn-00001"
    turn.mkdir()
    assert sup.launch(turn, "grok turn") == 0
    assert sup.state["worker_cursor"] == "grok-s1"
    usage = sup.state["usage_by_thread"]["turn-00001"]
    assert usage == {
        "input_tokens": 300,
        "output_tokens": 30,
        "cached_input_tokens": 200,
        "uncached_input_tokens": 100,
    }
    status = study_status(study.root)
    assert status["usage_available"] is True
    assert status["usage"]["input_tokens"] == 300
    assert status["usage"]["cached_input_tokens"] == 200
    assert status["usage_details"]["by_role"]["worker"]["uncached_input_tokens"] == 100
