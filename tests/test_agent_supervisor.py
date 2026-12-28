from __future__ import annotations

import argparse
import json
import sys

import pytest

from conjecture_solver.agent_supervisor import AgentSupervisor, next_assignment, parse_judge_stream


def _python_s_shebang() -> str:
    if " " not in sys.executable and len(sys.executable) < 110:
        return f"#!{sys.executable} -S\n"
    return f"#!{sys.executable}\n"


def claim(name="claim_root", status="open", **extra):
    return dict(id=name, kind="scientific", status=status, relation="root") | extra


def test_falsification_requires_repair_then_tests_repair():
    root = claim(status="falsified")
    assert next_assignment([root]) == ("claim_root", "repair_scientist")
    child = claim("claim_repair", parent_id="claim_root")
    child["relation"] = "repairs"
    assert next_assignment([root, child]) == ("claim_repair", "falsifier")


@pytest.mark.parametrize("status", ["unresolved", "instrument_limited", "supported"])
def test_no_worker_status_can_self_certify_completion(status):
    with pytest.raises(RuntimeError):
        next_assignment([claim(status=status)])


def test_judge_rejects_any_tool_event(tmp_path):
    p = tmp_path / "stream"
    p.write_text(
        json.dumps({"event": "step_update", "step_update": {"step_type": "tool", "state": "ERROR"}})
        + "\n"
        + json.dumps({"event": "result", "result": {"status": "SUCCESS", "response": "{}"}})
    )
    with pytest.raises(ValueError, match="used a tool"):
        parse_judge_stream(p)
    p.write_text(
        json.dumps(
            {
                "event": "result",
                "result": {"status": "SUCCESS", "response": '{"decision":"insufficient"}'},
            }
        )
    )
    assert parse_judge_stream(p)["decision"] == "insufficient"
    p.write_text("")
    with pytest.raises(ValueError):
        parse_judge_stream(p)


def test_inconclusive_and_clean_exit_continue_until_host_deadline(tmp_path, monkeypatch):
    root = tmp_path / "campaign"
    root.mkdir()
    args = argparse.Namespace(
        campaign=root,
        state_dir=tmp_path / "supervisor",
        wall_seconds=100,
        instructions_file=tmp_path / "instructions",
    )
    supervisor = AgentSupervisor(args)
    turns = []
    monkeypatch.setattr(supervisor, "inspect", lambda: ("open claims", [claim()], {"jobs": []}))
    monkeypatch.setattr(supervisor, "assign", lambda claims: {"spec": {"assignment_id": "worker"}})
    monkeypatch.setattr(supervisor, "worker_files", lambda directory, record: "continue")
    monkeypatch.setattr(supervisor, "review", lambda *a: None)

    def launch(directory, prompt):
        turns.append(directory)
        supervisor.state["next_test"] = "inconclusive; refine the grid"
        if len(turns) == 3:
            supervisor.state["deadline"] = 0
        return 0

    monkeypatch.setattr(supervisor, "launch", launch)
    assert supervisor.run() == 124
    assert len(turns) == 3
    assert supervisor.state["status"] == "budget_exhausted"
    assert not (root / "mvp_report.json").exists()
    deadline = supervisor.state["deadline"]
    assert AgentSupervisor(args).state["deadline"] == deadline


def test_completion_requires_kernel_gate_not_exit(tmp_path, monkeypatch):
    root = tmp_path / "campaign"
    root.mkdir()
    args = argparse.Namespace(campaign=root, state_dir=tmp_path / "supervisor", wall_seconds=100)
    s = AgentSupervisor(args)
    monkeypatch.setattr(s, "inspect", lambda: (None, [claim(status="supported")], {"jobs": []}))
    calls = []
    monkeypatch.setattr(s, "call", lambda name, args: calls.append(name) or {"status": "completed"})
    assert s.run() == 0
    assert calls == ["finalize_campaign"]
    assert s.state["status"] == "completed"


def test_real_handoff_starts_successor_without_completion(tmp_path):
    from conjecture_solver.campaign_kernel import CampaignKernel
    from conjecture_solver.mvp_agent import MVPAgentConfig

    root = tmp_path / "campaign"
    CampaignKernel.open(
        workspace=root,
        hypothesis="A finite scientific claim remains untested.",
        config=MVPAgentConfig(require_independent_contract_review=True),
    )
    instructions = tmp_path / "instructions.txt"
    instructions.write_text("Continue testing.")
    fake = tmp_path / "fake-agy"
    fake.write_text(
        f"#!{sys.executable}\n"
        "import json, runpy, sys\nfrom pathlib import Path\n"
        "def _run_kc(*argv):\n"
        " sys.argv=[str(Path.cwd()/'kernel_call.py'),*argv]\n"
        " try:\n  runpy.run_path(sys.argv[0],run_name='__main__')\n"
        " except SystemExit as exc:\n  assert exc.code in (None,0), exc.code\n"
        "cwd=Path.cwd(); state=json.loads((cwd.parent/'state.json').read_text())\n"
        "if state['round']==1:\n"
        " _run_kc('snapshot')\n"
        "payload=dict(assignment_id=state['assignment_id'],claim_id='claim_root',"
        "outcome='inconclusive',evidence_paths=[],next_test='Refine the experiment')\n"
        "(cwd/'handoff.json').write_text(json.dumps(payload))\n"
        "_run_kc('handoff',str(cwd/'handoff.json'))\n"
        "if not state['assignment_id'].endswith('-1'):\n"
        " (cwd.parent/'control.json').write_text('{\"command\":\"pause\"}')\n"
    )
    fake.chmod(0o700)
    args = argparse.Namespace(
        campaign=root,
        state_dir=tmp_path / "supervisor",
        instructions_file=instructions,
        wall_seconds=30,
        turn_seconds=20,
        handoff_grace_seconds=0.05,
        launch_poll_seconds=0.02,
        executable=str(fake),
        model="fake",
        judge_model="fake",
    )
    s = AgentSupervisor(args)
    assert s.run() == 0
    assert s.state["status"] == "paused"
    assignments = json.loads((root / "role_assignments.json").read_text())["assignments"]
    assert len(assignments) == 2
    assert all(a["handoff"]["outcome"] == "inconclusive" for a in assignments.values())
    assert not (root / "mvp_report.json").exists()


def test_host_turn_timeout_is_a_checkpoint_not_provider_failure(tmp_path):
    root = tmp_path / "campaign"
    root.mkdir()
    fake = tmp_path / "slow-agy"
    fake.write_text("#!/bin/sh\nsleep 30\n")
    fake.chmod(0o700)
    args = argparse.Namespace(
        campaign=root,
        state_dir=tmp_path / "supervisor",
        wall_seconds=20,
        turn_seconds=0.1,
        launch_poll_seconds=0.02,
        executable=str(fake),
        model="fake",
        judge_model="fake",
    )
    s = AgentSupervisor(args)
    turn = s.directory / "turn"
    turn.mkdir()
    assert s.launch(turn, "continue working") == 124
    assert s.boundary() is None
    assert "worker_turn_timeout" in (s.directory / "events.jsonl").read_text()
    assert "child_pid" not in s.state


def test_grok_judge_transport_and_fences(tmp_path):
    p = tmp_path / "response.json"
    p.write_text(
        json.dumps(
            {
                "type": "result",
                "subtype": "success",
                "is_error": False,
                "result": (
                    '```json\n{"decision":"insufficient","scientific_disposition":"open"}\n```'
                ),
            }
        )
    )
    result = parse_judge_stream(p, "grok")
    assert result["scientific_disposition"] == "open"  # Parser must NOT fix scientific semantics.
    from conjecture_solver.mvp_agent import MVPJudgeVerdict

    with pytest.raises(ValueError):
        MVPJudgeVerdict.model_validate(result)
    p.write_text(
        json.dumps({"type": "assistant", "message": {"content": [{"type": "tool_use"}]}})
        + "\n"
        + p.read_text()
    )
    with pytest.raises(ValueError, match="used a tool"):
        parse_judge_stream(p, "grok")


def test_judge_schema_retry_preserves_case_and_rejects_invalid_disposition(tmp_path, monkeypatch):
    from conjecture_solver.mvp_agent import MVPJudgeVerdict

    root = tmp_path / "campaign"
    root.mkdir()
    args = argparse.Namespace(
        campaign=root, state_dir=tmp_path / "supervisor", wall_seconds=60, backend="grok"
    )
    supervisor = AgentSupervisor(args)
    responses = [
        {
            "claim_id": "claim_root",
            "contract_version": 1,
            "decision": "insufficient",
            "scientific_disposition": "open",
            "claim_tested": False,
            "contract_preserves_claim_semantics": False,
            "rationale": "The measurements do not resolve the original claim.",
            "evidence_gaps": ["No qualifying onset observed"],
            "next_test": "Extend the shared horizon",
        }
    ]
    responses.append({**responses[0], "scientific_disposition": None})
    prompts = []

    def launch(directory, prompt, judge=False):
        prompts.append(prompt)
        (directory / "response.json").write_text(
            json.dumps(
                {
                    "type": "result",
                    "subtype": "success",
                    "result": json.dumps(responses[len(prompts) - 1]),
                }
            )
        )
        return 0

    monkeypatch.setattr(supervisor, "launch", launch)
    parent = tmp_path / "review"
    parent.mkdir()
    result, _ = supervisor.judge_case(
        parent,
        {"original_claim": "all18 cases"},
        MVPJudgeVerdict.model_json_schema(),
        "adjudication",
    )
    assert len(prompts) == 2
    assert all("all18 cases" in p for p in prompts)
    assert result["scientific_disposition"] is None
    assert result["decision"] == "insufficient"


def test_large_codex_case_uses_stdin_without_changing_prompt(tmp_path):
    root = tmp_path / "campaign"
    root.mkdir()
    fake = tmp_path / "codex-transport-probe"
    fake.write_text(
        _python_s_shebang()
        + "import sys,json,hashlib\n"
        'assert sys.argv[-1] == "-"\n'
        "raw=sys.stdin.read()\n"
        'print(json.dumps({"sha256":hashlib.sha256(raw.encode()).hexdigest()}))\n'
    )
    fake.chmod(0o700)
    args = argparse.Namespace(
        campaign=root,
        state_dir=tmp_path / "supervisor",
        wall_seconds=20,
        turn_seconds=10,
        executable=str(fake),
        model="fake",
        judge_model="fake",
        backend="codex-glm",
        workflow="structured",
    )
    s = AgentSupervisor(args)
    directory = s.directory / "judge"
    directory.mkdir()
    prompt = "A complete scientific case.\n" * 10000
    assert s.launch(directory, prompt, judge=True) == 0
    import hashlib

    assert (
        json.loads((directory / "response.json").read_text())["sha256"]
        == hashlib.sha256(prompt.encode()).hexdigest()
    )


def test_codex_worker_and_reviewer_use_distinct_efforts(tmp_path):
    root = tmp_path / "campaign"
    root.mkdir()
    executable = tmp_path / "codex-role-probe"
    executable.write_text(
        _python_s_shebang()
        + "import sys,json\nprint(json.dumps({'argv':sys.argv[1:]}))\n"
    )
    executable.chmod(0o700)
    args = argparse.Namespace(
        campaign=root, state_dir=tmp_path / "supervisor", wall_seconds=30,
        turn_seconds=10, executable=str(executable), backend="codex",
        judge_backend="codex",
        model="gpt-6-luna", judge_model="gpt-6.1-sol", workflow="structured",
        reasoning_effort="medium", judge_reasoning_effort="high",
    )
    supervisor = AgentSupervisor(args)
    for judge, model, effort in [(False, args.model, "medium"), (True, args.judge_model, "high")]:
        directory = supervisor.directory / ("reviewer" if judge else "worker")
        directory.mkdir()
        assert supervisor.launch(directory, "Inspect the evidence.", judge=judge) == 0
        argv = json.loads((directory / "response.json").read_text())["argv"]
        assert argv[argv.index("--model") + 1] == model
        assert f'model_reasoning_effort="{effort}"' in argv


def test_builtin_worker_uses_native_codex_reviewer_without_crossing_routes(tmp_path, monkeypatch):
    import sys

    root = tmp_path / "campaign"
    root.mkdir()
    worker, reviewer = tmp_path / "worker-python", tmp_path / "reviewer-codex"
    worker.write_text(
        _python_s_shebang()
        + "import json,sys\n"
        "print(json.dumps({'argv':sys.argv[1:]}))\n"
        "print(json.dumps({'type':'provider_request','request_id':'worker-request',"
        "'status':'succeeded','usage':{'input_tokens':11,'output_tokens':3}}))\n"
    )
    reviewer.write_text(
        _python_s_shebang()
        + "import json,sys\n"
        "print(json.dumps({'argv':sys.argv[1:]}))\n"
        "print(json.dumps({'type':'thread.started','thread_id':'review-thread'}))\n"
        "print(json.dumps({'type':'item.completed','item':"
        "{'type':'agent_message','text':'{\"decision\":\"needs_revision\"}'}}))\n"
        "print(json.dumps({'type':'turn.completed','usage':{'input_tokens':7,'output_tokens':2}}))\n"
    )
    for path in (worker, reviewer):
        path.chmod(0o700)
    args = argparse.Namespace(
        campaign=root, state_dir=root / "supervisor", wall_seconds=30, turn_seconds=10,
        backend="builtin", model="deepseek-flash", provider_config="private-provider.json",
        judge_backend="codex", judge_model="gpt-6.1-sol", judge_executable=str(reviewer),
        judge_reasoning_effort="high", workflow="frontier",
    )
    supervisor = AgentSupervisor(args)
    monkeypatch.setattr(sys, "executable", str(worker))
    for judge in (False, True):
        directory = supervisor.directory / ("judge" if judge else "worker")
        directory.mkdir()
        assert supervisor.launch(directory, "Inspect existing evidence.", judge=judge) == 0
        argv = json.loads((directory / "response.json").read_text().splitlines()[0])["argv"]
        if judge:
            assert argv[0] == "exec"
            assert "--ephemeral" in argv and "read-only" in argv
            assert argv[argv.index("--model") + 1] == "gpt-6.1-sol"
            assert 'model_reasoning_effort="high"' in argv
            assert "--provider-config" not in argv
            assert parse_judge_stream(directory / "response.json", supervisor.review_backend()) == {
                "decision": "needs_revision"
            }
        else:
            assert argv[:2] == ["-m", "conjecture_solver.workspace_agent"]
            assert argv[argv.index("--model") + 1] == "deepseek-flash"
            assert argv[argv.index("--provider-config") + 1] == "private-provider.json"
            assert "--judge" not in argv
            assert argv[argv.index("--session-dir") + 1] == str(
                supervisor.directory / "worker-session"
            )
    assert supervisor.state["usage_by_thread"]["worker"]["input_tokens"] == 11
    assert supervisor.state["usage_by_thread"]["review-thread"]["input_tokens"] == 7
    assert supervisor.state["usage_roles_by_thread"] == {
        "worker": "worker", "review-thread": "reviewer",
    }
    assert not supervisor.state.get("worker_cursor")


def test_native_worker_and_api_reviewer_keep_separate_connections_and_cursor(tmp_path, monkeypatch):
    import sys

    root = tmp_path / "campaign"
    root.mkdir()
    native, api = tmp_path / "native", tmp_path / "api-python"
    native.write_text(
        _python_s_shebang()
        + "import json,sys\n"
        "print(json.dumps({'argv':sys.argv[1:]}))\n"
        "print(json.dumps({'type':'thread.started','thread_id':'worker-thread'}))\n"
        "print(json.dumps({'type':'turn.completed','usage':{'input_tokens':7,'output_tokens':2}}))\n"
    )
    api.write_text(
        _python_s_shebang()
        + "import json,sys\n"
        "print(json.dumps({'argv':sys.argv[1:]}))\n"
        "print(json.dumps({'type':'provider_request','request_id':'review-request',"
        "'status':'succeeded','usage':{'input_tokens':11,'output_tokens':3}}))\n"
        "print(json.dumps({'type':'result','subtype':'success','result':'{\"decision\":\"ok\"}'}))\n"
    )
    for path in (native, api):
        path.chmod(0o700)
    args = argparse.Namespace(
        campaign=root, state_dir=root / "supervisor", wall_seconds=30, turn_seconds=10,
        backend="codex", executable=str(native), model="worker", judge_model="reviewer",
        judge_backend="builtin", judge_provider_config="private-reviewer.json", workflow="frontier",
    )
    supervisor = AgentSupervisor(args)
    monkeypatch.setattr(sys, "executable", str(api))
    for name, judge in [("worker", False), ("reviewer", True), ("worker-resume", False)]:
        directory = supervisor.directory / name
        directory.mkdir()
        assert supervisor.launch(directory, "Transport fixture, no model call.", judge=judge) == 0
        argv = json.loads((directory / "response.json").read_text().splitlines()[0])["argv"]
        if judge:
            assert "--judge" in argv
            assert argv[argv.index("--provider-config") + 1] == "private-reviewer.json"
            assert parse_judge_stream(directory / "response.json", supervisor.review_backend()) == {
                "decision": "ok"
            }
        elif name == "worker-resume":
            assert argv[:3] == ["exec", "resume", "worker-thread"]
    assert supervisor.state["worker_cursor"] == "worker-thread"
    assert supervisor.state["usage_roles_by_thread"]["reviewer"] == "reviewer"
    assert supervisor.state["usage_by_thread"]["reviewer"]["input_tokens"] == 11


@pytest.mark.parametrize(
    "backend,output_format", [("grok", "streaming-messages-json"), ("agy", "stream-json")]
)
def test_native_backends_stream_activity_for_watchdog(tmp_path, backend, output_format):
    root = tmp_path / "campaign"
    root.mkdir()
    executable = tmp_path / "transport-fixture"
    executable.write_text(
        _python_s_shebang() + "import json,sys\nprint(json.dumps(sys.argv[1:]))\n"
    )
    executable.chmod(0o755)
    args = argparse.Namespace(
        campaign=root,
        state_dir=root / "supervisor",
        wall_seconds=30,
        turn_seconds=5,
        backend=backend,
        model="fixture",
        judge_model="fixture",
        executable=str(executable),
        workflow="frontier",
        reasoning_effort="high" if backend == "grok" else None,
    )
    supervisor = AgentSupervisor(args)
    directory = supervisor.directory / "turn-00001"
    directory.mkdir()
    assert supervisor.launch(directory, "Transport fixture; no model call.") == 0
    argv = json.loads((directory / "response.json").read_text())
    assert argv[argv.index("--output-format") + 1] == output_format
    if backend == "grok":
        assert argv[argv.index("--reasoning-effort") + 1] == "high"


def test_codex_startup_diagnostic_is_not_judge_tool_use(tmp_path):
    path = tmp_path / "response.json"
    events = [
        {"type": "item.completed", "item": {"type": "error", "message": "Ignored setting"}},
        {
            "type": "item.completed",
            "item": {"type": "agent_message", "text": '{"decision":"approved"}'},
        },
        {"type": "turn.completed"},
    ]
    path.write_text("\n".join(json.dumps(e) for e in events))
    assert parse_judge_stream(path, "codex") == {"decision": "approved"}
    events[-1] = {"type": "turn.failed", "error": {"message": "connection lost"}}
    path.write_text("\n".join(json.dumps(e) for e in events))
    with pytest.raises(ValueError, match="successful complete"):
        parse_judge_stream(path, "codex")
    events[-1] = {"type": "turn.completed"}
    events.insert(
        2,
        {
            "type": "item.updated",
            "item": {"type": "agent_message", "text": "partial draft"},
        },
    )
    path.write_text("\n".join(json.dumps(e) for e in events))
    assert parse_judge_stream(path, "codex") == {"decision": "approved"}
    events.pop(2)
    events.insert(1, {"type": "item.completed", "item": {"type": "command_execution"}})
    path.write_text("\n".join(json.dumps(e) for e in events))
    with pytest.raises(ValueError, match="used a tool"):
        parse_judge_stream(path, "codex")
    assert parse_judge_stream(path, "codex", allow_readonly_tools=True) == {
        "decision": "approved"
    }
    events.insert(1, {"type": "item.completed", "item": {"type": "file_change"}})
    path.write_text("\n".join(json.dumps(e) for e in events))
    with pytest.raises(ValueError, match="used a tool"):
        parse_judge_stream(path, "codex", allow_readonly_tools=True)


def _codex_tool_event(stage, tool="exec", call_id="item_1", **extra):
    return {
        "type": f"item.{stage}",
        "item": {"type": "tool_call", "id": call_id, "tool": tool, **extra},
    }


def _codex_judge_stream(tmp_path, events, *, phase="final_answer"):
    path = tmp_path / "response.json"
    final = {"type": "agent_message", "phase": phase, "text": '{"decision":"continue"}'}
    turns = [*events, {"type": "item.completed", "item": final}, {"type": "turn.completed"}]
    path.write_text("\n".join(json.dumps(event) for event in turns))
    return path


@pytest.mark.parametrize("backend", ["codex", "codex-glm"])
def test_codex_judge_readonly_tool_markers(tmp_path, backend):
    events = [
        _codex_tool_event("started"),
        {"type": "item.started", "item": {"type": "command_execution", "id": "item_2"}},
        _codex_tool_event("started", "view_image", "item_3"),
        {"type": "item.completed", "item": {"type": "command_execution", "id": "item_2"}},
        _codex_tool_event("completed"),
        _codex_tool_event("completed", "view_image", "item_3"),
    ]
    path = _codex_judge_stream(tmp_path, events)
    with pytest.raises(ValueError, match="used a tool"):
        parse_judge_stream(path, backend)
    assert parse_judge_stream(path, backend, allow_readonly_tools=True) == {"decision": "continue"}


@pytest.mark.parametrize(
    "events",
    [
        [
            _codex_tool_event("started", "apply_patch"),
            _codex_tool_event("completed", "apply_patch"),
        ],
        [_codex_tool_event("started", name="other"), _codex_tool_event("completed")],
        [_codex_tool_event("started", call_id=""), _codex_tool_event("completed", call_id="")],
        [_codex_tool_event("started")],
        [_codex_tool_event("completed")],
        [_codex_tool_event("started"), _codex_tool_event("completed", "view_image")],
        [_codex_tool_event("started"), _codex_tool_event("completed", call_id="other")],
        [
            _codex_tool_event("started"),
            _codex_tool_event("started"),
            _codex_tool_event("completed"),
        ],
        [
            _codex_tool_event("started"),
            {"type": "item.completed", "item": {"type": "file_change"}},
            _codex_tool_event("completed"),
        ],
        [{"type": "tool_call", "tool": "exec"}],
    ],
)
def test_codex_judge_rejects_unsafe_or_unmatched_tool_markers(tmp_path, events):
    path = _codex_judge_stream(tmp_path, events)
    with pytest.raises(ValueError, match="verdict rejected"):
        parse_judge_stream(path, "codex", allow_readonly_tools=True)


def test_codex_judge_commentary_is_not_a_verdict(tmp_path):
    path = _codex_judge_stream(tmp_path, [], phase="commentary")
    with pytest.raises(ValueError, match="successful complete"):
        parse_judge_stream(path, "codex", allow_readonly_tools=True)


@pytest.mark.parametrize("workflow", ["structured", "frontier"])
def test_rollover_reuses_instrument_descendants_without_granting_other_branches(tmp_path, workflow):
    from conjecture_solver.role_assignments import AssignmentStore

    root = tmp_path / "campaign"
    root.mkdir()
    s = AgentSupervisor(
        argparse.Namespace(
            campaign=root,
            state_dir=tmp_path / "supervisor",
            wall_seconds=100,
            workflow=workflow,
        )
    )
    claims = [
        claim(),
        claim("claim_instrument", parent_id="claim_root", kind="instrument"),
        claim("claim_validation", parent_id="claim_instrument", kind="instrument"),
        claim("claim_unrelated", parent_id="elsewhere", kind="instrument"),
    ]
    s.state["round"] = 1
    first = s.assign(claims)
    store = AssignmentStore(root)
    record = store.data["assignments"][first["spec"]["assignment_id"]]
    record["operations"] = {str(n): {} for n in range(80)}
    store.save()
    s.state["round"] = 2
    second = s.assign(claims)
    assert first["spec"]["assignment_id"] != second["spec"]["assignment_id"]
    assert second["children"] == ["claim_instrument", "claim_validation"]
    store.authorize(second, "run_python", {"active_claim_id": "claim_instrument"})
    with pytest.raises(ValueError, match="assigned active_claim_id"):
        store.authorize(second, "run_python", {"active_claim_id": "claim_unrelated"})


def test_cancellation_uses_all_durable_jobs_and_continues_after_one_error():
    from types import SimpleNamespace

    from conjecture_solver.campaign_jobs import CampaignJobStatus
    from conjecture_solver.campaign_kernel import CampaignKernel

    jobs = [
        SimpleNamespace(job_id=f"job_{i}", status=CampaignJobStatus.RUNNING) for i in range(150)
    ]

    class Kernel:
        def _active_job_states(self):
            return tuple(j for j in jobs if not j.status.terminal)

        def _jobs(self):
            return SimpleNamespace(jobs=lambda: tuple(jobs))

        def cancel_job(self, identifier):
            if identifier == "job_0":
                raise ValueError("process identity could not be verified")
            jobs[:] = [j for j in jobs if j.job_id != identifier]

    result = CampaignKernel.cancel_active_jobs(Kernel())
    assert result["verified"] is False
    assert result["remaining_jobs"] == ["job_0"]
    assert list(result["errors"]) == ["job_0"]
    jobs.clear()
    assert CampaignKernel.cancel_active_jobs(Kernel())["verified"] is True
    jobs.append(SimpleNamespace(job_id="job_unknown", status=CampaignJobStatus.OUTCOME_UNKNOWN))
    uncertain = CampaignKernel.cancel_active_jobs(Kernel())
    assert uncertain["verified"] is False
    assert uncertain["unverified_jobs"] == ["job_unknown"]


def test_interactive_work_can_run_past_old_turn_allowance(tmp_path):
    root = tmp_path / "conversation"
    root.mkdir()
    executable = tmp_path / "slow-cli"
    executable.write_text("#!/bin/sh\nsleep 0.25\nprintf 'done\\n'\n")
    executable.chmod(0o755)
    args = argparse.Namespace(
        campaign=root,
        state_dir=root / "supervisor",
        wall_seconds=0.01,
        turn_seconds=0.01,
        backend="grok",
        model="fixture",
        judge_model="fixture",
        executable=str(executable),
        workflow="frontier",
        unbounded_interactive=True,
        interactive_activity=True,
    )
    supervisor = AgentSupervisor(args)
    directory = supervisor.directory / "turn"
    directory.mkdir()
    assert supervisor.state["deadline"] is None
    assert supervisor.launch(directory, "Long investigation; no provider call") == 0
    assert supervisor.boundary() is None


def test_review_handoff_records_effective_status_and_unknown_native_usage(tmp_path, monkeypatch):
    root = tmp_path / "campaign"
    root.mkdir()
    fake = tmp_path / "fake-codex"
    fake.write_text(
        _python_s_shebang()
        + "import json, signal, sys, time\n"
        "signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))\n"
        "print(json.dumps({'type': 'thread.started', "
        "'thread_id': 'synthetic-thread'}), flush=True)\n"
        "while True: time.sleep(0.01)\n"
    )
    fake.chmod(0o700)
    args = argparse.Namespace(
        campaign=root,
        state_dir=tmp_path / "supervisor",
        wall_seconds=30,
        turn_seconds=20,
        handoff_grace_seconds=0.05,
        launch_poll_seconds=0.02,
        executable=str(fake),
        backend="codex",
        model="synthetic",
        judge_model="synthetic",
        workflow="frontier",
    )
    supervisor = AgentSupervisor(args)
    directory = supervisor.directory / "turn-00001"
    directory.mkdir()
    response_path = directory / "response.json"
    monkeypatch.setattr(
        supervisor,
        "worker_checkpoint_requested",
        lambda: response_path.exists() and response_path.stat().st_size > 0,
        raising=False,
    )
    assert supervisor.launch(directory, "synthetic handoff") == 124
    receipt = json.loads((directory / "usage.json").read_text())
    assert receipt["returncode"] == 0  # Process handled SIGTERM cleanly.
    assert receipt["effective_returncode"] == 124
    assert receipt["interruption_reason"] == "review_handoff"
    assert receipt["usage"] is None and receipt["missing_usage"]
    assert supervisor.state["usage_unreported_threads"] == {"synthetic-thread": "worker"}


def test_consume_stream_activity_ignores_non_dict_json_lines(tmp_path):
    from conjecture_solver.supervisor_launch import _consume_stream_activity

    root = tmp_path / "campaign"
    root.mkdir()
    args = argparse.Namespace(
        campaign=root,
        state_dir=root / "supervisor",
        wall_seconds=30,
        turn_seconds=5,
        backend="agy",
        model="fixture",
        judge_model="fixture",
        executable="agy",
        workflow="frontier",
    )
    supervisor = AgentSupervisor(args)
    directory = supervisor.directory / "turn-00001"
    directory.mkdir()
    response_path = directory / "response.json"
    response_path.write_text(
        "\n".join(
            [
                json.dumps(["--output-format", "stream-json"]),
                json.dumps("plain-string"),
                json.dumps(42),
                json.dumps(None),
                json.dumps({"type": "item.started", "item": None}),
                json.dumps({"type": "item.started", "item": ["not-a-dict"]}),
                json.dumps({"type": "item.started", "item": {"type": "command_execution"}}),
            ]
        )
        + "\n"
    )

    observed, offset, pending = _consume_stream_activity(
        supervisor,
        directory,
        judge=False,
        observed_bytes=0,
        stream_offset=0,
        pending_line="",
    )
    assert observed == response_path.stat().st_size
    assert offset == observed
    assert pending == ""
    assert supervisor.state["output_bytes"] == observed
    assert supervisor.state["activity"] == "Running a command"


def test_launch_handles_live_non_dict_json_stdout_and_codex_usage(tmp_path):
    root = tmp_path / "campaign"
    root.mkdir()
    executable = tmp_path / "slow-array-fixture"
    executable.write_text(
        _python_s_shebang()
        + "import json, sys, time\n"
        "print(json.dumps(sys.argv[1:]), flush=True)\n"
        "print(json.dumps({'type': 'thread.started', 'thread_id': 'th-1'}), flush=True)\n"
        "print(json.dumps({'type': 'turn.completed', 'usage': "
        "{'input_tokens': 3, 'output_tokens': 5}}), flush=True)\n"
        "time.sleep(0.1)\n"
    )
    executable.chmod(0o755)
    args = argparse.Namespace(
        campaign=root,
        state_dir=root / "supervisor",
        wall_seconds=30,
        turn_seconds=5,
        launch_poll_seconds=0.01,
        backend="codex",
        model="fixture",
        judge_model="fixture",
        executable=str(executable),
        workflow="frontier",
    )
    supervisor = AgentSupervisor(args)
    directory = supervisor.directory / "turn-00001"
    directory.mkdir()
    assert supervisor.launch(directory, "Non-dict JSON stream fixture.") == 0
    assert supervisor.state["worker_cursor"] == "th-1"
    assert supervisor.state["usage_by_thread"]["th-1"] == {
        "input_tokens": 3,
        "output_tokens": 5,
    }
