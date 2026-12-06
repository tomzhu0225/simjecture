import argparse
import json
import sys
import time

import pytest

from conjecture_solver.research_control import ExperimentMonitor, read_monitor
from conjecture_solver.research_director import DirectorVerdict
from conjecture_solver.research_service import ResearchService, put
from conjecture_solver.research_supervisor import ResearchSupervisor


def _python_s_shebang():
    if " " not in sys.executable and len(sys.executable) < 110:
        return f"#!{sys.executable} -S\n"
    return f"#!{sys.executable}\n"


def supervisor(tmp_path, *, wall_seconds=900):
    s = ResearchService.create(
        tmp_path / "study", "A full physical trajectory", wall_seconds=wall_seconds
    )
    instructions = tmp_path / "instructions.txt"
    instructions.write_text(
        "Complete an affordable trajectory then refine; no fixed phase schedule."
    )
    args = argparse.Namespace(
        campaign=s.root,
        state_dir=s.root / "supervisor",
        wall_seconds=wall_seconds,
        instructions_file=instructions,
        backend="codex",
        model="worker",
        judge_model="director",
        director_enabled=True,
    )
    sup = ResearchSupervisor(args)
    (s.work / "calc.py").write_text("print(1)\n")
    return sup


def test_director_sees_read_activity_separately_from_recorded_work(tmp_path):
    from conjecture_solver.research_oversight import durable_signature

    sup = supervisor(tmp_path)
    for i in range(2):
        turn = sup.directory / f"inspect-{i}"
        turn.mkdir()
        (turn / "response.json").write_text(
            json.dumps(
                dict(
                    type="tool",
                    name="terminal",
                    arguments={"command": f"sed -n '{i + 1},20p' calc.py"},
                )
            )
            + "\n"
            + json.dumps(dict(type="reasoning", text="PRIVATE"))
            + "\n"
        )
        sup.observe_turn(turn, durable_signature(sup.service))
        activity = sup.director_packet()["worker_activity"]
        assert activity["turns_without_recorded_change"] == i + 1
        assert activity["provisional_no_progress_streak"] == 0
        assert "sed -n" in str(activity["recent_actions"])
        assert "PRIVATE" not in json.dumps(activity)
    before = durable_signature(sup.service)
    (sup.service.work / "calc.py").write_text("print(2)\n")
    sup.observe_turn(turn, before)
    assert sup.director_packet()["worker_activity"]["turns_without_recorded_change"] == 0


def active(sup, monkeypatch, *, timeout=700):
    monkeypatch.setattr(sup.service, "_spawn_experiment", lambda record: None)
    r = sup.service.run("calc.py", outputs=["result.json"], stage="exploration", timeout=timeout)
    return r


def answer(
    sup,
    monkeypatch,
    stops,
    decision="replan",
    *,
    budget="infeasible",
    wake_worker=False,
    time_request=None,
    park_worker=False,
):
    verdict = dict(
        decision=decision,
        rationale="The measured configuration cannot cover the target in budget.",
        scientific_feasibility="limited",
        budget_feasibility=budget,
        stop_experiments=stops,
        wake_worker=wake_worker,
        park_worker=park_worker,
        time_request=time_request,
        next_action=(
            "Commission a cheaper complete trajectory with adaptive stepping and accuracy checks."
        ),
    )

    def launch(directory, prompt, **kwargs):
        assert kwargs["judge"] and kwargs["director"]
        assert "research director responsible for study strategy" in prompt
        (directory / "response.json").write_text(
            json.dumps(
                {
                    "type": "item.completed",
                    "item": {"type": "agent_message", "text": json.dumps(verdict)},
                }
            )
            + "\n"
            + json.dumps({"type": "turn.completed", "usage": {}})
            + "\n"
        )
        return 0

    monkeypatch.setattr(sup, "launch", launch)


def test_director_requests_time_but_cannot_apply_a_stale_budget_decision(tmp_path, monkeypatch):
    from conjecture_solver.research_budget import extend_budget

    sup = supervisor(tmp_path)
    job = active(sup, monkeypatch)
    original = sup.state["deadline"]
    answer(
        sup,
        monkeypatch,
        [],
        decision="continue",
        time_request={
            "hours": 6,
            "reason": "Allow the measured collision and relaxation window",
        },
    )
    assert not sup.run_director(force=True)
    assert sup.service._all("budget_requests")[0]["hours"] == 6
    assert sup.state["deadline"] == original
    assert not sup.service._read("experiments", job["id"]).get("cancel_requested")
    prior_launch = sup.launch

    def changing_budget(*args, **kwargs):
        extend_budget(sup.root, hours=6, key="operator-grant")
        return prior_launch(*args, **kwargs)

    monkeypatch.setattr(sup, "launch", changing_budget)
    assert not sup.run_director(force=True)
    assert sup.state["deadline"] == original + 21600
    assert len(sup.service._all("director")) == 1
    assert sup.state["last_director_at"] == 0


def test_director_stops_named_experiment_and_requires_artifact_plan(tmp_path, monkeypatch):
    sup = supervisor(tmp_path)
    sup.args.turn_seconds = 1200
    r = active(sup, monkeypatch)
    answer(sup, monkeypatch, [r["id"]])
    assert sup.run_director(force=True)
    assert sup.args.turn_seconds == 1200
    assert sup.service._read("experiments", r["id"])["cancel_requested"]
    d = sup.service.director_status()[0]
    assert d["control_actions"][0]["experiment"] == r["id"]
    with pytest.raises(ValueError, match="Director requested"):
        sup.service.run("calc.py", outputs=["result.json"], stage="exploration", key="new")
    with pytest.raises(ValueError, match="Record lab.note"):
        sup.service.director_ack(d["id"], response="plan", reason="Use a cheaper timing pilot.")
    plan = sup.service.note(
        "Adaptive trajectory with a bounded accuracy comparison.",
        kind="next_test",
        estimated_seconds=60,
    )
    sup.service.director_ack(
        d["id"],
        response="plan",
        plan=plan["id"],
        reason="This short pilot will test the proposed affordable path.",
    )
    assert (
        sup.service.run("calc.py", outputs=["result.json"], stage="exploration", key="new")[
            "status"
        ]
        == "queued"
    )
    assert not sup.service.status()["completed"]


def test_director_rejects_unknown_stop_before_any_actions(tmp_path, monkeypatch):
    sup = supervisor(tmp_path)
    r = active(sup, monkeypatch)
    answer(sup, monkeypatch, [r["id"], "exp_unknown"])
    assert not sup.run_director(force=True)
    assert not sup.service._read("experiments", r["id"]).get("cancel_requested")
    assert sup.service.director_status() == []


def test_continue_cannot_waive_unacknowledged_replan(tmp_path, monkeypatch):
    sup = supervisor(tmp_path)
    active(sup, monkeypatch)
    answer(sup, monkeypatch, [])
    assert sup.run_director(force=True)
    pending = sup.service.pending_director_replan()
    answer(sup, monkeypatch, [], decision="continue")
    assert not sup.run_director(force=True)
    assert sup.service.director_status()[0]["decision"] == "continue"
    assert sup.director_packet()["pending_replan"]["id"] == pending["id"]
    with pytest.raises(ValueError, match="Director requested"):
        sup.service.run("calc.py", outputs=["result.json"], stage="exploration", key="new")
    plan = sup.service.note("A bounded refinement pilot using measured costs.", kind="next_test")
    sup.service.director_ack(
        pending["id"], response="plan", plan=plan["id"], reason="Measure refinement before scaling."
    )
    assert sup.service.pending_director_replan() is None
    assert (
        sup.service.run("calc.py", outputs=["result.json"], stage="exploration", key="new")[
            "status"
        ]
        == "queued"
    )


@pytest.mark.parametrize("arrives_midturn", [False, True])
def test_replan_interrupts_old_turn_but_successor_can_acknowledge(
    tmp_path, monkeypatch, arrives_midturn
):
    import sys

    sup = supervisor(tmp_path)
    sup.handoff_grace_seconds = 0.1
    sup.launch_poll_seconds = 0.02
    directive = dict(
        id="director_recovery",
        decision="replan",
        created_at=time.time(),
        next_action="Record a bounded plan and acknowledge before continuing.",
    )
    folder = sup.root / "director"
    folder.mkdir(exist_ok=True)

    def deliver(_directory=None):
        put(folder / (directive["id"] + ".json"), directive)

    executable = tmp_path / "worker"
    executable.write_text(
        f"#!{sys.executable}\nimport json,sys,time\n"
        "from conjecture_solver.research_service import ResearchService\n"
        "print(json.dumps({'type':'thread.started','thread_id':'replan-worker'}),flush=True)\n"
        "if 'Start before the new directive' in sys.argv[-1]: time.sleep(60)\n"
        # The broken harness kills this worker after handoff_grace_seconds, before it can respond.
        "time.sleep(0.25)\n"
        f"service=ResearchService({str(sup.root)!r})\n"
        "pending=service.pending_director_replan()\n"
        "try: service.check_director('evidence',None,600)\n"
        "except ValueError: pass\n"
        "else: raise AssertionError('Replan gate was waived')\n"
        "plan=service.note('Reanalyze the recorded outputs with corrected denominators.',"
        "kind='next_test')\n"
        "service.director_ack(pending['id'],response='plan',plan=plan['id'],"
        "reason='Use the existing trajectory for source-bound reanalysis.')\n"
        "service.check_director('evidence',None,600)\n"
        "service.note('Worker recovered and completed useful work after acknowledgement.')\n"
        "print(json.dumps({'type':'turn.completed','usage':{'input_tokens':1,'output_tokens':1}}),flush=True)\n"
    )
    executable.chmod(0o700)
    sup.args.executable = str(executable)
    sup.args.turn_seconds = 20
    if arrives_midturn:
        monkeypatch.setattr(sup, "supervise_worker", deliver)
        old = sup.directory / "turn-before-directive"
        old.mkdir()
        assert sup.launch(old, "Start before the new directive") == 124
        assert sup.service.pending_director_replan()["id"] == directive["id"]
    else:
        deliver()
    monkeypatch.setattr(sup, "supervise_worker", lambda directory: None)
    for _ in range(10):
        assert sup.worker_checkpoint_requested()  # Relaunching alone never clears the gate.
    successor = sup.directory / "turn-respond-to-directive"
    successor.mkdir()
    assert directive["id"] in (prompt := sup.prompt())
    assert sup.launch(successor, prompt) == 0
    assert sup.service.pending_director_replan() is None
    assert not sup.worker_checkpoint_requested()
    assert len(sup.service._all("director-acks")) == 1
    assert not sup.service.status()["completed"]


def test_pending_replan_survives_bounded_director_history(tmp_path, monkeypatch):
    sup = supervisor(tmp_path)
    active(sup, monkeypatch)
    answer(sup, monkeypatch, [])
    sup.run_director(force=True)
    pending = sup.service.pending_director_replan()
    for _ in range(10):
        answer(sup, monkeypatch, [], decision="continue")
        sup.run_director(force=True)
    decisions = sup.service.director_status()
    assert len(decisions) == 8
    assert any(d["id"] == pending["id"] for d in decisions)
    with pytest.raises(ValueError, match="Director requested"):
        sup.service.run("calc.py", outputs=["result.json"], stage="exploration", key="new")


def test_stop_error_preserves_valid_directive_and_other_stops(tmp_path, monkeypatch):
    sup = supervisor(tmp_path)
    first = active(sup, monkeypatch)
    second = sup.service.run(
        "calc.py", args=["second"], outputs=["result.json"], stage="exploration", key="second"
    )
    answer(sup, monkeypatch, [first["id"], second["id"]])
    original = sup.service.cancel

    def cancel(experiment, **kwargs):
        if experiment == first["id"]:
            raise OSError(22, "Invalid argument")
        return original(experiment, **kwargs)

    monkeypatch.setattr(sup.service, "cancel", cancel)
    assert sup.run_director(force=True)
    record = sup.service.pending_director_replan()
    assert record["control_actions"][0]["status"] == "stop_failed"
    assert "Invalid argument" in record["control_actions"][0]["error"]
    assert not record["control_actions"][0]["cancellation_confirmed"]
    assert sup.service._read("experiments", second["id"])["cancel_requested"]
    assert sup.state["director_wake_worker"]
    assert sup.state["last_director_error"] is None
    directory = sup.directory / "director-00001"
    assert json.loads((directory / "verdict.json").read_text())["id"] == record["id"]
    assert record["control_actions"][0]["error"] in json.dumps(sup.service.director_status())
    with pytest.raises(ValueError, match="Director requested"):
        sup.service.run("calc.py", outputs=["result.json"], stage="exploration", key="new")


def test_director_io_failure_recovers_and_clears_error(tmp_path, monkeypatch):
    sup = supervisor(tmp_path)
    active(sup, monkeypatch)

    def fail(*args, **kwargs):
        raise OSError(22, "Invalid argument")

    monkeypatch.setattr(sup, "launch", fail)
    assert not sup.run_director(force=True)
    assert "Invalid argument" in sup.state["last_director_error"]
    assert sup.service.director_status() == []
    assert sup.state["director_retry_after"] > time.time()
    sup.state["director_retry_after"] = 0
    answer(sup, monkeypatch, [], decision="continue")
    sup.run_director(force=True)
    assert sup.state["last_director_error"] is None
    assert sup.state["director_retry_after"] == 0


def test_director_can_redirect_planning_without_experiments(tmp_path, monkeypatch):
    sup = supervisor(tmp_path)
    sup.state.update(round=2, last_director_at=time.time() - 400)
    answer(sup, monkeypatch, [])
    assert sup.run_director()
    assert sup.service.director_status()[0]["decision"] == "replan"
    assert not sup.service._all("experiments")


def healthy_director(tmp_path, monkeypatch):
    from conjecture_solver.research_service import put

    clock = [1000.0]
    monkeypatch.setattr("time.time", lambda: clock[0])
    sup = supervisor(tmp_path, wall_seconds=7200)
    r = active(sup, monkeypatch, timeout=6000)
    r.update(status="running", started_at=clock[0])

    def refresh():
        r["telemetry"] = dict(
            available=True, observed_at=clock[0], value=10.0, estimated_additional_seconds=100.0
        )
        put(sup.service.root / "experiments" / (r["id"] + ".json"), r)

    refresh()
    answer(sup, monkeypatch, [], decision="continue", budget="feasible")
    sup.run_director(force=True)
    return sup, r, clock, refresh


def test_unchanged_healthy_job_has_bounded_fewer_model_reviews(tmp_path, monkeypatch):
    sup, _, clock, refresh = healthy_director(tmp_path, monkeypatch)
    for elapsed in [300, 600]:
        clock[0] = 1000 + elapsed
        refresh()
        assert not sup.run_director()
    assert sup.state["director_count"] == 1
    clock[0] = 1900
    refresh()
    sup.run_director()
    assert sup.state["director_count"] == 2
    assert sup.state["director_deferred_count"] == 2


def test_director_parking_does_not_trigger_another_strategy_review(tmp_path, monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr("time.time", lambda: clock[0])
    sup = supervisor(tmp_path, wall_seconds=7200)
    sup.state["round"] = 2
    answer(sup, monkeypatch, [], decision="continue", park_worker=True)
    sup.run_director(force=True)
    assert sup.service.waiting_status()["status"] == "waiting"
    for now in [1300, 1600]:
        clock[0] = now
        assert not sup.run_director()
    assert sup.state["director_count"] == 1

    clock[0] = 1900
    sup.run_director()
    assert sup.state["director_count"] == 2
    clock[0] = 2200
    assert not sup.run_director()
    assert sup.state["director_count"] == 2

    # A real new plan must still interrupt the longer idle review cadence.
    sup.service.note("A new bounded diagnostic fits within the remaining budget.", kind="next_test")
    clock[0] = 2500
    sup.run_director()
    assert sup.state["director_count"] == 3


@pytest.mark.parametrize("change", ["new_plan", "stale_monitor", "runtime_risk", "transport"])
def test_strategy_change_or_budget_alert_bypasses_deferral(tmp_path, monkeypatch, change):
    from conjecture_solver.research_service import put

    sup, r, clock, refresh = healthy_director(tmp_path, monkeypatch)
    clock[0] = 1400
    refresh()
    if change == "new_plan":
        sup.service.note("A new targeted numerical qualification.", kind="next_test")
    elif change == "stale_monitor":
        r["telemetry"]["observed_at"] -= 100
    elif change == "runtime_risk":
        r["telemetry"]["estimated_additional_seconds"] = 6000
    else:
        r["transport_status"] = "unreachable"
    put(sup.service.root / "experiments" / (r["id"] + ".json"), r)
    sup.run_director()
    assert sup.state["director_count"] == 2


def test_old_director_policy_retains_five_minute_reviews(tmp_path, monkeypatch):
    sup, _, clock, refresh = healthy_director(tmp_path, monkeypatch)
    sup.service.manifest["director_policy"].pop("unchanged_review_seconds")
    clock[0] = 1400
    refresh()
    sup.run_director()
    assert sup.state["director_count"] == 2


@pytest.mark.parametrize("decision,wake", [("replan", False), ("continue", True)])
def test_strategy_review_runs_while_waiting_and_wakes_worker(tmp_path, monkeypatch, decision, wake):
    sup = supervisor(tmp_path)
    r = active(sup, monkeypatch)
    sup.state["waiting_for"] = [r["id"]]
    sup.state["last_director_at"] = time.time() - 400
    packet = sup.director_packet()
    assert packet["worker_waiting_for"] == [r["id"]]
    assert "`next_action`\n  alone does not wake a parked worker" in sup.director_prompt(packet)
    answer(sup, monkeypatch, [], decision=decision, wake_worker=wake)
    original = sup.launch
    worker = []

    def launch(directory, prompt, **kwargs):
        if kwargs.get("judge"):
            return original(directory, prompt, **kwargs)
        worker.append(prompt)
        sup.cancelled = True
        return 0

    monkeypatch.setattr(sup, "launch", launch)
    monkeypatch.setattr(sup, "maintain_journal", lambda: None)
    monkeypatch.setattr("conjecture_solver.research_supervisor.write_report", lambda *args: None)
    monkeypatch.setattr(sup.service, "cancel_active", lambda: None)
    assert sup.run() == 0
    assert worker and sup.service.director_status()[0]["decision"] == decision
    assert sup.service._read("experiments", r["id"])["status"] == "queued"
    if decision == "continue":
        assert sup.service.pending_director_replan() is None


def test_continue_without_wakeup_leaves_worker_parked(tmp_path, monkeypatch):
    sup = supervisor(tmp_path)
    r = active(sup, monkeypatch)
    sup.state["waiting_for"] = [r["id"]]
    answer(sup, monkeypatch, [], decision="continue")
    assert not sup.run_director(force=True)
    assert not sup.state.get("director_wake_worker")
    assert sup.state["waiting_for"] == [r["id"]]
    assert not sup.service._read("experiments", r["id"]).get("cancel_requested")


def test_director_routes_report_and_parks_worker_without_closing_claim(tmp_path, monkeypatch):
    sup = supervisor(tmp_path)
    (sup.service.work / "RESULTS.md").write_text("Unresolved; inspect the retained failed control.")
    result = dict(
        decision="continue",
        rationale="The bounded report is ready for independent assessment.",
        scientific_feasibility="limited",
        budget_feasibility="feasible",
        stop_experiments=[],
        park_worker=True,
        report_assessment="RESULTS.md",
        next_action="Await independent assessment of the retained report before resuming work.",
    )

    def launch(directory, prompt, **kwargs):
        (directory / "response.json").write_text(
            json.dumps(
                dict(
                    type="item.completed", item=dict(type="agent_message", text=json.dumps(result))
                )
            )
            + "\n"
            + json.dumps(dict(type="turn.completed", usage={}))
            + "\n"
        )
        return 0

    monkeypatch.setattr(sup, "launch", launch)
    sup.run_director(force=True)
    decision = sup.service.director_status()[0]
    assert decision["report_assessment_action"]["request"]["status"] == "queued"
    assert decision["worker_wait_action"]["status"] == "parked"
    assert sup.service.waiting_status()["status"] == "waiting"
    assert not sup.service.status()["completed"] and not sup.service.status()["reviews"]


def test_director_cannot_park_and_wake_or_replan_simultaneously():
    for extras in [dict(wake_worker=True), dict(decision="replan")]:
        value = (
            dict(
                decision="continue",
                rationale="A concrete reason to wait for review feedback.",
                scientific_feasibility="limited",
                budget_feasibility="feasible",
                next_action="Await independent report review while the campaign clock runs.",
                park_worker=True,
            )
            | extras
        )
        with pytest.raises(ValueError, match="Parking"):
            DirectorVerdict(**value)


def test_flash_live_timing_is_not_claim_evidence(tmp_path):
    (tmp_path / "execution.log").write_text("1 2.0000E-12 2.0000E-12 ( 0, 0, 0 ) | 1e-10\n")
    m = {"path": "execution.log", "format": "flash", "target": 20.0, "unit": "ns"}
    r = read_monitor(tmp_path, m, 100)
    assert r["value"] == pytest.approx(0.002)
    assert r["estimated_additional_seconds"] == pytest.approx(999900)
    assert "Live operational telemetry" in r["authority"]
    (tmp_path / "execution.log").write_text("incomplete log")
    assert not read_monitor(tmp_path, m, 100)["available"]


@pytest.mark.parametrize("path", ["../outside", "/etc/passwd"])
def test_monitor_cannot_escape_workspace(path):
    with pytest.raises(ValueError):
        ExperimentMonitor(path=path, target=20.0)


def test_continue_cannot_stop_jobs():
    with pytest.raises(ValueError):
        DirectorVerdict(
            decision="continue",
            rationale="A valid science rationale.",
            scientific_feasibility="unknown",
            budget_feasibility="unknown",
            stop_experiments=["exp_a"],
            next_action="Keep this useful bounded experiment running.",
        )


def test_director_receives_operator_steering_and_claim_remains_fixed(tmp_path):
    from conjecture_solver.research_continuation import submit

    sup = supervisor(tmp_path)
    submit(sup.root, "Keep this bounded accuracy comparison; stop the costly refinement.")
    p = sup.director_packet()
    assert p["operator_steering"][0]["message"].startswith("Keep this bounded")
    assert p["original_hypothesis"] == "A full physical trajectory"


def test_director_delta_uses_last_successful_review_not_last_attempt(tmp_path, monkeypatch):
    sup = supervisor(tmp_path)
    r = active(sup, monkeypatch)
    answer(sup, monkeypatch, [], decision="continue", budget="feasible")
    assert not sup.run_director(force=True)
    assert sup.state["director_feedback"]["decision"] == "continue"
    p = sup.director_packet()
    assert not p["first_strategy_review"]
    assert all(not rows for rows in p["evidence_changes"].values())
    put(sup.root / "experiments" / (r["id"] + ".json"), r | {"status": "succeeded"})
    note = sup.service.note("A new measured diagnostic needs review", kind="observation")
    p = sup.director_packet()
    assert p["evidence_changes"]["experiments"] == [dict(id=r["id"], status="succeeded")]
    assert p["evidence_changes"]["notebook"] == [dict(id=note["id"], status=None)]
    answer(sup, monkeypatch, ["exp_unknown"])
    assert not sup.run_director(force=True)
    assert sup.director_packet()["evidence_changes"] == p["evidence_changes"]
    assert "record_index" not in sup.director_prompt(p)


def test_director_launch_policy_is_explicit_and_boolean():
    from conjecture_solver.study_launch import NativeStudyRequest

    arguments = dict(
        hypothesis="A finite claim.", output_directory="new-study", campaign_id="new-study"
    )
    assert NativeStudyRequest(**arguments).director_enabled
    assert not NativeStudyRequest(**arguments, director_enabled=False).director_enabled
    with pytest.raises(ValueError):
        NativeStudyRequest(**arguments, director_enabled="false")


def test_pre_director_launch_resumes_with_its_old_policy(tmp_path, monkeypatch):
    from conjecture_solver import execution
    from conjecture_solver.research_service import put
    from conjecture_solver.study_launch import NativeStudyRequest, materialize_native, resume_native

    monkeypatch.setattr(
        execution,
        "require_execution_backend",
        lambda backend="auto": {"selected": "bubblewrap"},
    )
    request = NativeStudyRequest(
        hypothesis="A finite claim.",
        campaign_id="legacy",
        output_directory=str(tmp_path / "study"),
        model="fixture",
        agent_executable=sys.executable,
        capability_directory="none",
        director_enabled=False,
    )
    materialize_native(request)
    p = tmp_path / "study" / "study-launch.json"
    saved = json.loads(p.read_text())
    saved["request"].pop("director_enabled")
    saved["argv"].remove("--no-director")
    put(p, saved)
    resumed = resume_native(p.parent)
    assert resumed.request.director_enabled is False
    assert "--no-director" in resumed.argv
    with pytest.raises(ValueError, match="contract differs"):
        materialize_native(request.model_copy(update={"director_enabled": True}), resume=True)


def test_real_live_monitor_and_targeted_stop_preserve_partial_data(tmp_path, monkeypatch):
    import os

    if os.geteuid() == 0:
        pytest.skip("Native cooperative execution requires an unprivileged account")
    monkeypatch.setenv("SIMJECTURE_MONITOR_HEARTBEAT_SECONDS", "0.1")
    s = ResearchService.create(
        tmp_path / "native",
        "A complete trajectory",
        wall_seconds=90,
        execution_backend="process-cooperative",
    )
    (s.work / "slow.py").write_text(
        "import time,json\nfrom pathlib import Path\n"
        "Path('progress.json').write_text(json.dumps({'value':2}))\n"
        "time.sleep(60)\nPath('final.json').write_text('{}')\n"
    )
    (s.work / "fast.py").write_text(
        "from pathlib import Path\nPath('result.json').write_text('{}')\n"
    )
    first = s.run(
        "slow.py",
        outputs=["progress.json", "final.json"],
        timeout=65,
        monitor={"path": "progress.json", "target": 40.0},
        stage="exploration",
    )
    second = s.run("fast.py", outputs=["result.json"], stage="exploration")
    deadline = time.monotonic() + 20
    try:
        while time.monotonic() < deadline:
            r = s._read("experiments", first["id"])
            if r.get("telemetry", {}).get("available"):
                break
            time.sleep(0.02)
        assert r["telemetry"]["value"] == 2
        assert r["telemetry"]["estimated_additional_seconds"] > 0
        s.cancel(first["id"], reason="Measured trajectory exceeds the remaining budget.")
        while time.monotonic() < deadline:
            r = s._read("experiments", first["id"])
            other = s._read("experiments", second["id"])
            if r["status"] == "cancelled" and other["status"] == "succeeded":
                break
            time.sleep(0.02)
        assert r["cancellation_confirmed"]
        assert r["execution"]["cancelled"]
        assert "progress.json" in r["artifacts"]
        assert "final.json" not in r["artifacts"]
        assert other["status"] == "succeeded"
        assert not s.status()["completed"]
    finally:
        s.cancel_active()


def test_legacy_worker_request_identity_omits_absent_monitor():
    from conjecture_solver.worker_protocol import Experiment, fingerprint

    body = dict(
        id="job_" + "a" * 40,
        binding={"source": "calc.py", "inputs": {"calc.py": "b" * 64}, "args": []},
        outputs=["result.json"],
        deadline=time.time() + 100,
        timeout=30,
        config_sha256="c" * 64,
    )
    old = Experiment.model_validate(body).model_dump(mode="json")
    assert "monitor" not in old
    assert fingerprint(Experiment.model_validate(old).model_dump(mode="json")) == fingerprint(old)
    monitored = Experiment.model_validate(
        body | {"monitor": {"path": "progress.json", "target": 40.0}}
    )
    assert fingerprint(monitored.model_dump(mode="json")) != fingerprint(old)


def test_native_uuid_usage_retains_its_director_role(tmp_path):
    from conjecture_solver.study_status import study_status

    sup = supervisor(tmp_path)
    agent = tmp_path / "codex-fixture"
    agent.write_text(
        _python_s_shebang()
        + "import json\n"
        "print(json.dumps({'type':'thread.started','thread_id':'native-uuid'}))\n"
        "print(json.dumps({'type':'turn.completed','usage':{'input_tokens':123,'output_tokens':7}}))\n"
    )
    agent.chmod(0o755)
    sup.args.executable = str(agent)
    sup.args.turn_seconds = 10
    d = sup.directory / "director-00001"
    d.mkdir()
    assert sup.launch(d, "Return a fixture decision.", judge=True) == 0
    totals = study_status(sup.root)
    assert totals["usage"]["input_tokens"] == 123
    assert totals["usage_details"]["by_role"]["director"]["input_tokens"] == 123
    assert totals["usage_details"]["request_count_complete"] is False
    assert "other" not in totals["usage_details"]["by_role"]


def test_director_and_reviewer_use_separate_read_only_models(tmp_path):
    sup = supervisor(tmp_path)
    capture = tmp_path / "argv.jsonl"
    agent = tmp_path / "codex-fixture"
    agent.write_text(
        _python_s_shebang()
        + "import json, sys\n"
        f"with open({str(capture)!r}, 'a') as f: f.write(json.dumps(sys.argv[1:]) + '\\n')\n"
        "print(json.dumps({'type':'turn.completed','usage':{}}))\n"
    )
    agent.chmod(0o755)
    sup.args.executable = str(agent)
    sup.args.turn_seconds = 10
    sup.args.model = "worker"
    sup.args.judge_model = "reviewer"
    sup.args.judge_reasoning_effort = "medium"
    sup.args.director_model = "director"
    sup.args.director_reasoning_effort = "high"
    for name, options in [("director", dict(judge=True, director=True)),
                          ("reviewer", dict(judge=True)), ("worker", {})]:
        directory = sup.directory / name
        directory.mkdir()
        assert sup.launch(directory, "fixture", **options) == 0
    director, reviewer, worker = [json.loads(line) for line in capture.read_text().splitlines()]
    assert director[director.index("--model") + 1] == "director"
    assert 'model_reasoning_effort="high"' in director
    assert reviewer[reviewer.index("--model") + 1] == "reviewer"
    assert 'model_reasoning_effort="medium"' in reviewer
    assert worker[worker.index("--model") + 1] == "worker"
    for command in (director, reviewer):
        assert command[command.index("--sandbox") + 1] == "read-only"
        assert "--ephemeral" in command
    del sup.args.director_model
    del sup.args.director_reasoning_effort
    directory = sup.directory / "inherited"
    directory.mkdir()
    assert sup.launch(directory, "fixture", judge=True, director=True) == 0
    inherited = json.loads(capture.read_text().splitlines()[-1])
    assert inherited[inherited.index("--model") + 1] == "reviewer"
    assert 'model_reasoning_effort="medium"' in inherited
