"""Tests for Director swarm control, launch/CLI config, hosted guards, and status/web APIs."""

from __future__ import annotations

import json
import threading
import time
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener

import pytest

from conjecture_solver import execution
from conjecture_solver.cli import build_parser
from conjecture_solver.research_continuation import preview
from conjecture_solver.research_director import DirectorVerdict
from conjecture_solver.research_limits import operating_limits
from conjecture_solver.research_service import ResearchService, put
from conjecture_solver.study import run as run_study_cli
from conjecture_solver.study_launch import NativeStudyRequest, materialize_native, resume_native
from conjecture_solver.study_status import status_line, study_status
from tests.test_research_director import supervisor


def _fake_swarm_snapshot(*, active_workers=None, swarms=None, enabled=True, cap=None):
    active_workers = list(active_workers or [])
    swarms = list(swarms or [])
    return dict(
        enabled=enabled,
        effective_max_workers=cap,
        policy_cap=cap,
        counts=dict(
            total=len(active_workers),
            active=len(active_workers),
            queued=0,
            waiting=0,
            running=len(active_workers),
            succeeded=0,
            failed=0,
            cancelled=0,
            skipped=0,
        ),
        swarms=swarms,
        active_workers=active_workers,
        recent_completed=[],
        recent_board=[],
    )


def _mock_director_verdict(sup, monkeypatch, verdict):
    def launch(directory, prompt, **kwargs):
        assert kwargs["judge"] and kwargs["director"]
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


def test_director_verdict_swarm_fields_uncapped_and_coherent():
    base = dict(
        rationale="Swarm workers are diverging from the primary numerical control.",
        scientific_feasibility="adequate",
        budget_feasibility="feasible",
        next_action="Focus remaining budget on the verified convergence test.",
    )
    many_ids = [f"sw_{i:03d}" for i in range(20)]
    v_cont = DirectorVerdict.model_validate(
        base | {"decision": "continue", "stop_swarm_workers": many_ids}
    )
    assert len(v_cont.stop_swarm_workers) == 20
    v_replan = DirectorVerdict.model_validate(base | {"decision": "replan", "stop_swarm": True})
    assert v_replan.stop_swarm is True
    v_cont_all = DirectorVerdict.model_validate(base | {"decision": "continue", "stop_swarm": True})
    assert v_cont_all.stop_swarm is True

    with pytest.raises(ValueError, match="distinct"):
        DirectorVerdict.model_validate(
            base | {"decision": "continue", "stop_swarm_workers": ["sw_1", "sw_1"]}
        )
    with pytest.raises(ValueError, match="Finish"):
        DirectorVerdict.model_validate(
            base | {"decision": "finish", "closeout_report": "rep_1", "stop_swarm": True}
        )
    with pytest.raises(ValueError, match="Finish"):
        DirectorVerdict.model_validate(
            base
            | {"decision": "finish", "closeout_report": "rep_1", "stop_swarm_workers": ["sw_1"]}
        )


def test_director_observes_swarm_signature_is_clock_free_and_skips_deferral(tmp_path, monkeypatch):
    sup = supervisor(tmp_path, wall_seconds=7200)
    (sup.root / "swarm_workers").mkdir(exist_ok=True)
    put(sup.root / "swarm_workers" / "sw_001.json", {"id": "sw_001", "status": "running"})
    elapsed = [12.0]

    def fake_swarm_status(*args, **kwargs):
        return _fake_swarm_snapshot(
            active_workers=[
                {
                    "id": "sw_001",
                    "swarm_id": "swarm_1",
                    "name": "worker-1",
                    "role": "analyst",
                    "stage": 0,
                    "status": "running",
                    "elapsed_seconds": elapsed[0],
                    "cancel_requested": False,
                }
            ],
            swarms=[{"id": "swarm_1", "status": "running", "counts": {"active": 1}, "members": []}],
        )

    monkeypatch.setattr(sup.service, "swarm_status", fake_swarm_status, raising=False)
    packet1 = sup.director_packet()
    assert "swarm" in packet1 and packet1["swarm"]["counts"]["running"] == 1
    assert packet1["record_index"]["swarm_workers"] == {"sw_001": "running"}
    assert packet1["evidence_changes"]["swarm_workers"] == [{"id": "sw_001", "status": "running"}]
    prompt = sup.director_prompt(packet1)
    assert "operating_limits.swarm_workers" in prompt and "stop_swarm_workers" in prompt

    sig1 = sup.director_strategy_signature(packet1)
    elapsed[0] = 999.0
    sig2 = sup.director_strategy_signature(sup.director_packet())
    assert sig1 == sig2  # Clock-free signature ignores elapsed_seconds.

    # Never defer 900s review while active_swarm is non-empty.
    sup.state["director_strategy_signature"] = sig1
    sup.state["director_feedback"] = {"decision": "continue", "budget_feasibility": "feasible"}
    assert not sup.defer_unchanged_director(packet1, sig1, now=1300.0, last=1000.0)


def test_supervise_worker_finalizing_guard_and_process_swarms(tmp_path, monkeypatch):
    sup = supervisor(tmp_path)
    calls = []
    monkeypatch.setattr(sup, "attention_tick", lambda d: calls.append("attention"), raising=False)
    monkeypatch.setattr(sup, "process_helpers", lambda: calls.append("helpers"), raising=False)
    monkeypatch.setattr(sup, "process_swarms", lambda: calls.append("swarms"), raising=False)
    monkeypatch.setattr(sup, "run_director", lambda **kw: calls.append("director"), raising=False)
    sup._next_live_director_check = time.time() + 9999
    turn_dir = sup.directory / "turn-00001"
    turn_dir.mkdir(exist_ok=True)
    sup.supervise_worker(turn_dir)
    assert calls == ["attention", "helpers", "swarms"]

    calls.clear()
    sup._finalizing = True
    sup.supervise_worker(turn_dir)
    assert calls == []


def test_director_cap_stop_fault_tolerance_board_notice_and_park_worker(tmp_path, monkeypatch):
    sup = supervisor(tmp_path)
    (sup.root / "swarm_workers").mkdir(exist_ok=True)
    for wid in ("sw_a", "sw_b"):
        put(sup.root / "swarm_workers" / f"{wid}.json", {"id": wid, "status": "running"})
    snap = _fake_swarm_snapshot(
        active_workers=[
            {
                "id": "sw_a",
                "swarm_id": "swarm_1",
                "name": "a",
                "role": "analyst",
                "stage": 0,
                "status": "running",
                "cancel_requested": False,
            },
            {
                "id": "sw_b",
                "swarm_id": "swarm_1",
                "name": "b",
                "role": "analyst",
                "stage": 0,
                "status": "running",
                "cancel_requested": False,
            },
        ],
        swarms=[{"id": "swarm_1", "status": "running", "counts": {"active": 2}, "members": []}],
    )
    monkeypatch.setattr(sup.service, "swarm_status", lambda *a, **kw: snap, raising=False)
    posted = []
    monkeypatch.setattr(
        sup.service,
        "swarm_post",
        lambda sid, msg, **kw: posted.append((sid, msg, kw)) or {"seq": len(posted)},
        raising=False,
    )

    # Unknown worker ID rejected before writing any decision or posting anything.
    _mock_director_verdict(
        sup,
        monkeypatch,
        dict(
            decision="continue",
            rationale="Stop an unknown swarm worker that was not in packet.",
            scientific_feasibility="adequate",
            budget_feasibility="feasible",
            stop_swarm_workers=["sw_unknown"],
            next_action="Continue verifying the baseline solver convergence.",
        ),
    )
    assert not sup.run_director(force=True)
    assert sup.service.director_status() == []
    assert posted == []

    # Fault-tolerant stop_swarm_workers + operating_limits.swarm_workers=0 + board notices.
    def fake_swarm_stop(*, swarm_id=None, worker_id=None, reason="", actor="leader"):
        if worker_id == "sw_a":
            raise OSError("worker stop transport failure")
        return {"stopped_workers": [worker_id or "*"]}

    monkeypatch.setattr(sup.service, "swarm_stop", fake_swarm_stop, raising=False)
    sup.state["director_retry_after"] = 0
    _mock_director_verdict(
        sup,
        monkeypatch,
        dict(
            decision="replan",
            rationale="Halt new swarm spawns and stop diverging parallel workers.",
            scientific_feasibility="limited",
            budget_feasibility="at_risk",
            operating_limits={"swarm_workers": 0},
            stop_swarm_workers=["sw_a", "sw_b"],
            next_action="Replan around the verified reduced-order baseline.",
        ),
    )
    assert sup.run_director(force=True)
    assert operating_limits(sup.root)["swarm_workers"] == 0
    decision = sup.service.director_status()[0]
    actions = {a["worker_id"]: a for a in decision["swarm_control_actions"]}
    assert (
        actions["sw_a"]["status"] == "stop_failed"
        and "transport failure" in actions["sw_a"]["error"]
    )
    assert actions["sw_b"]["status"] == "stopped"
    assert len(posted) == 2
    assert any("swarm_workers=0 (paused)" in msg for _, msg, _ in posted)
    assert any("sw_b" in msg for _, msg, _ in posted)

    # Pending Director replan blocks new swarm work via check_director_swarm().
    if hasattr(sup.service, "check_director_swarm"):
        with pytest.raises(ValueError, match="Director requested"):
            sup.service.check_director_swarm()
    plan = sup.service.note("Focused convergence plan after replan.", kind="next_test")
    sup.service.director_ack(
        decision["id"], response="plan", plan=plan["id"], reason="Acknowledged replan directive."
    )
    if hasattr(sup.service, "check_director_swarm"):
        sup.service.check_director_swarm()

    # park_worker passes active swarm_workers into service.wait().
    wait_calls = []
    orig_wait = sup.service.wait

    def capture_wait(*a, **kw):
        wait_calls.append(kw)
        return orig_wait(*a, **kw)

    monkeypatch.setattr(sup.service, "wait", capture_wait)
    _mock_director_verdict(
        sup,
        monkeypatch,
        dict(
            decision="continue",
            rationale="Park leader while remaining swarm worker completes.",
            scientific_feasibility="adequate",
            budget_feasibility="feasible",
            park_worker=True,
            stop_swarm=True,
            next_action="Wait for swarm completion before reviewing deliverables.",
        ),
    )
    assert not sup.run_director(force=True)
    assert wait_calls and set(wait_calls[-1]["swarm_workers"]) == {"sw_a", "sw_b"}
    assert sup.service.director_status()[0]["swarm_control_actions"][0]["swarm_id"] == "*"


def test_native_study_request_legacy_resume_backfill_cli_and_continuation(tmp_path, monkeypatch):
    monkeypatch.setattr(
        execution,
        "require_execution_backend",
        lambda backend: {"backend": backend, "available": True},
    )
    req = NativeStudyRequest(
        hypothesis="Test default swarm enabled on native study request",
        campaign_id="study-default-swarm",
        output_directory=str(tmp_path / "study_default"),
        model="gpt-5",
        backend="codex",
        execution_backend="process-cooperative",
        capability_directory="none",
    )
    assert req.swarm_enabled is True and req.max_swarm_workers is None
    req35 = req.model_copy(update={"max_swarm_workers": 35})
    assert req35.max_swarm_workers == 35
    with pytest.raises(ValueError, match="max_swarm_workers"):
        NativeStudyRequest(
            hypothesis="Invalid disabled swarm with cap",
            campaign_id="study-invalid",
            output_directory=str(tmp_path / "study_invalid"),
            model="gpt-5",
            backend="codex",
            swarm_enabled=False,
            max_swarm_workers=4,
        )

    # Materialize + resume legacy study-launch.json without swarm_enabled -> backfills False!
    fake_bin = tmp_path / "codex"
    fake_bin.write_text("#!/bin/sh\nexit 0\n")
    fake_bin.chmod(0o700)
    study_dir = tmp_path / "legacy_study"
    plan = materialize_native(
        NativeStudyRequest(
            hypothesis="Legacy pre-PR study contract test",
            campaign_id="study-legacy",
            output_directory=str(study_dir),
            model="gpt-5",
            backend="codex",
            agent_executable=str(fake_bin),
            execution_backend="process-cooperative",
            capability_directory="none",
            swarm_enabled=False,
        )
    )
    assert "--no-swarm" in plan.argv
    launch_path = study_dir / "study-launch.json"
    saved = json.loads(launch_path.read_text())
    saved["request"].pop("swarm_enabled", None)
    saved["request"].pop("max_swarm_workers", None)
    put(launch_path, saved)
    resumed = resume_native(study_dir)
    assert resumed.request.swarm_enabled is False
    assert "--no-swarm" in resumed.argv

    # Materialize with max_swarm_workers=35 and resume with omitted max_swarm_workers inherits 35.
    capped_dir = tmp_path / "capped_study"
    plan35 = materialize_native(
        NativeStudyRequest(
            hypothesis="Uncapped 35-worker study launch test",
            campaign_id="study-35",
            output_directory=str(capped_dir),
            model="gpt-5",
            backend="codex",
            agent_executable=str(fake_bin),
            execution_backend="process-cooperative",
            capability_directory="none",
            swarm_enabled=True,
            max_swarm_workers=35,
        )
    )
    assert "--swarm" in plan35.argv and "--max-swarm-workers" in plan35.argv
    assert "35" in plan35.argv
    inherited = materialize_native(
        NativeStudyRequest(
            hypothesis="Uncapped 35-worker study launch test",
            campaign_id="study-35",
            output_directory=str(capped_dir),
            model="gpt-5",
            backend="codex",
            agent_executable=str(fake_bin),
            execution_backend="process-cooperative",
            capability_directory="none",
            swarm_enabled=True,
        ),
        resume=True,
    )
    assert inherited.request.max_swarm_workers == 35

    # Continuation preview inherits swarm_enabled & max_swarm_workers.
    cont = preview(capped_dir)
    assert cont["swarm_enabled"] is True and cont["max_swarm_workers"] == 35
    cont_off = preview(study_dir)
    assert cont_off["swarm_enabled"] is False and cont_off["max_swarm_workers"] is None

    # CLI parser flags + study swarm-stop operation.
    parser = build_parser()
    parsed = parser.parse_args(
        ["study", "--campaign", str(capped_dir), "--no-swarm", "--max-swarm-workers", "12"]
    )
    assert parsed.swarm_enabled is False and parsed.max_swarm_workers == 12
    stop_args = parser.parse_args(
        [
            "study",
            "swarm-stop",
            "--campaign",
            str(capped_dir),
            "--swarm-id",
            "swarm_1",
            "--worker-id",
            "sw_1",
            "--reason",
            "Stopping noisy worker",
        ]
    )
    stop_calls = []
    monkeypatch.setattr(
        ResearchService,
        "swarm_stop",
        lambda self, **kw: stop_calls.append(kw) or {"stopped_workers": ["sw_1"]},
        raising=False,
    )
    assert run_study_cli(stop_args) == 0
    assert stop_calls == [
        {
            "swarm_id": "swarm_1",
            "worker_id": "sw_1",
            "reason": "Stopping noisy worker",
            "actor": "operator",
        }
    ]


def test_micro_study_disables_swarm_by_default(tmp_path, monkeypatch):
    from conjecture_solver.web.micro_study import MicroStudySpec, materialize_micro_study
    from conjecture_solver.web.workspace import Workspace

    ws = Workspace(tmp_path / "workspace-data")
    fake_bin = tmp_path / "codex"
    fake_bin.write_text("#!/bin/sh\nexit 0\n")
    fake_bin.chmod(0o700)
    monkeypatch.setattr("shutil.which", lambda name: str(fake_bin) if name == "codex" else None)
    ws.execution = {"backend": "process-cooperative", "available": True}
    proj = ws.create({"name": "Micro study test", "agent": {"backend": "codex", "model": "gpt-5"}})
    captured = {}

    def fake_materialize(req):
        from pathlib import Path

        captured["request"] = req
        root = Path(req.output_directory)
        (root / "research").mkdir(parents=True, exist_ok=True)
        return type("Plan", (), {"output_directory": str(root)})()

    monkeypatch.setattr("conjecture_solver.study_launch.materialize_native", fake_materialize)
    monkeypatch.setattr(
        "conjecture_solver.mvp_launch.start_managed_campaign",
        lambda plan: type("C", (), {"close": lambda self: None})(),
    )
    spec = MicroStudySpec(
        question="Verify one bounded conservation check quickly",
        success_criteria="Compute residual and confirm convergence",
        minutes=5.0,
    )
    materialize_micro_study(ws, proj["id"], spec)
    assert captured["request"].swarm_enabled is False
    assert captured["request"].director_enabled is False


def test_hosted_workspace_and_worker_disable_and_forbid_autonomous_swarm(tmp_path, monkeypatch):
    pytest.importorskip("fastapi.testclient")
    from conjecture_solver.public.server import create_app
    from conjecture_solver.public.worker import execute as execute_hosted
    from tests.test_public_workspace import project as make_project
    from tests.test_public_workspace import session as make_session
    (tmp_path / "provider.json").write_text(
        json.dumps(
            {
                "api_key": "k",
                "model": "provided-model",
                "base_url": "https://provider.example/v1",
                "public_enabled": True,
            }
        )
    )
    (tmp_path / "settings.json").write_text(json.dumps({"public_origin": "http://testserver"}))
    app = create_app(tmp_path, dispatch=False, secure_cookies=False)
    client = make_session(app)
    boot = client.get("/api/workspace/bootstrap").json()
    assert boot["hosting"]["permissions"]["autonomous_swarm"] is False

    p = make_project(client)
    base_brief = dict(
        project=p["id"],
        question="Test a bounded hosted hypothesis safely",
        success_criteria="Recorded numerical controls",
        constraints="Use host tools",
    )
    # Allowlisted -> returns 403 (NOT 400!) when enabling or capping swarm.
    assert (
        client.post("/api/workspace/brief", json=base_brief | {"swarm_enabled": True}).status_code
        == 403
    )
    assert (
        client.post("/api/workspace/brief", json=base_brief | {"max_swarm_workers": 4}).status_code
        == 403
    )
    ok_brief = client.post("/api/workspace/brief", json=base_brief | {"swarm_enabled": False})
    assert ok_brief.status_code == 200 and ok_brief.json()["swarm_enabled"] is False
    assert (
        client.post(
            "/api/workspace/launch", json={"project": p["id"], "swarm_enabled": True}
        ).status_code
        == 403
    )
    assert (
        client.post(
            "/api/workspace/launch", json={"project": p["id"], "max_swarm_workers": 4}
        ).status_code
        == 403
    )
    assert (
        client.post(
            "/api/workspace/study-swarm-control",
            json={"campaign": "c1", "action": "stop_swarm"},
        ).status_code
        == 403
    )

    ok_launch = client.post(
        "/api/workspace/launch", json={"project": p["id"], "swarm_enabled": False}
    )
    assert ok_launch.status_code == 200
    job_id = ok_launch.json()["campaign"]

    # Verify public/worker.py passes swarm_enabled=False to ResearchService.create.
    captured_kwargs = {}
    orig_create = ResearchService.create

    def spy_create(*args, **kwargs):
        captured_kwargs.update(kwargs)
        return orig_create(*args, **kwargs)

    monkeypatch.setattr(
        ResearchService, "create", classmethod(lambda cls, *a, **kw: spy_create(*a, **kw))
    )
    with app.state.store.connect(write=True) as db:
        db.execute("UPDATE jobs SET mode='reproduce', status='running' WHERE id=?", (job_id,))
    monkeypatch.setattr(
        "conjecture_solver.public.worker.run_case",
        lambda *a, **kw: {
            "status": "succeeded",
            "moments_match": True,
            "hypothesis_falsified_in_registered_benchmark": False,
        },
    )
    execute_hosted(tmp_path, job_id)
    assert captured_kwargs.get("swarm_enabled") is False


def test_study_status_swarm_projection_live_usage_and_application_revision(tmp_path, monkeypatch):
    from conjecture_solver.web.application import SimjectureWebApplication
    from conjecture_solver.web.workspace import Workspace

    s = ResearchService.create(
        tmp_path / "study_live",
        "Verify live swarm status, usage overlay, revision watching, and artifacts",
        wall_seconds=900,
        swarm_enabled=True,
        max_swarm_workers=12,
    )
    (s.root / "supervisor").mkdir(exist_ok=True)
    put(s.root / "supervisor" / "state.json", {"status": "running", "round": 1})
    fake_snap = _fake_swarm_snapshot(
        active_workers=[
            {"id": "sw_live1", "swarm_id": "swarm_1", "name": "w1", "status": "running"}
        ],
        swarms=[
            {
                "id": "swarm_1",
                "status": "running",
                "counts": {"total": 1, "running": 1, "succeeded": 0, "failed": 0, "active": 1},
                "members": [],
                "board": [],
            }
        ],
        enabled=True,
        cap=12,
    )
    monkeypatch.setattr(
        "conjecture_solver.research_swarm.read_swarm_status",
        lambda root, **kw: fake_snap,
        raising=False,
    )
    monkeypatch.setattr(
        "conjecture_solver.research_swarm.active_swarm_usage_overlay",
        lambda root, collected: {
            "sw_live1:turn-00001": {
                "input_tokens": 500,
                "output_tokens": 200,
                "cached_input_tokens": 100,
                "reasoning_output_tokens": 50,
                "requests": 2,
            }
        },
        raising=False,
    )

    st = study_status(s.root)
    assert st["swarm"]["counts"]["running"] == 1
    assert st["swarm_policy"]["enabled"] is True and st["swarm_policy"]["max_workers"] == 12
    assert st["budget_control"]["swarm_enabled"] is True
    assert st["budget_control"]["swarm_policy_cap"] == 12
    assert st["usage"]["input_tokens"] == 500 and st["usage"]["output_tokens"] == 200
    assert st["usage_details"]["by_role"]["swarm_worker"]["input_tokens"] == 500
    assert "| swarm 1 running / 0 done / 0 failed (1 total)" in status_line(st)

    # _engine_projection, _artifact_index (swarm_results/), and _revision() watching.
    deliverable = s.root / "swarm_results" / "swarm_1" / "sw_live1" / "summary.json"
    deliverable.parent.mkdir(parents=True, exist_ok=True)
    deliverable.write_text('{"ok": true}\n')
    app = SimjectureWebApplication(runs_root=tmp_path / "runs", scan_roots=(tmp_path,))
    token = app.registry.register(s.root)
    snap1 = app.campaign_snapshot(token)
    assert snap1["engine"]["swarm"]["counts"]["running"] == 1
    assert snap1["engine"]["swarm_policy"]["max_workers"] == 12
    assert any(
        a["path"] == "swarm_results/swarm_1/sw_live1/summary.json" for a in snap1["artifacts"]
    )

    rev1 = snap1["revision"]
    board = s.root / "swarms" / "swarm_1" / "board.jsonl"
    board.parent.mkdir(parents=True, exist_ok=True)
    board.write_text('{"seq": 1, "content": "hi"}\n')
    rev2 = app.campaign_snapshot(token)["revision"]
    assert rev2 != rev1
    put(s.root / "operating_limits.json", {"limits": {"swarm_workers": 4}})
    rev3 = app.campaign_snapshot(token)["revision"]
    assert rev3 != rev2
    (s.root / "swarm_workers").mkdir(exist_ok=True)
    put(s.root / "swarm_workers" / "sw_live1.json", {"id": "sw_live1", "status": "succeeded"})
    rev4 = app.campaign_snapshot(token)["revision"]
    assert rev4 != rev3

    # Workspace save_brief persists swarm fields; swarm_control forwards set_max_concurrent.
    ws = Workspace(tmp_path / "ws")
    proj = ws.create({"name": "Swarm brief test"})
    saved_brief = ws.save_brief(
        proj["id"],
        {
            "question": "Check uncapped brief persistence",
            "success_criteria": "Verify all fields round-trip",
            "swarm_enabled": True,
            "max_swarm_workers": 35,
        },
    )
    assert saved_brief["swarm_enabled"] is True and saved_brief["max_swarm_workers"] == 35
    with pytest.raises(ValueError, match="max_swarm_workers"):
        ws.save_brief(
            proj["id"],
            {
                "question": "Invalid brief combination",
                "success_criteria": "Should raise error",
                "swarm_enabled": False,
                "max_swarm_workers": 4,
            },
        )
    ctrl_calls = []
    monkeypatch.setattr(
        "conjecture_solver.web.swarm.control_swarm",
        lambda w, pid, sid, action, **kw: ctrl_calls.append((action, kw)) or {"ok": True},
    )
    ws.swarm_control(
        proj["id"], {"swarm": "sw1", "action": "set_max_concurrent", "max_concurrent": ""}
    )
    ws.swarm_control(
        proj["id"], {"swarm": "sw1", "action": "set_max_concurrent", "max_concurrent": 16}
    )
    assert ctrl_calls[0] == (
        "set_max_concurrent",
        {"worker_id": None, "worker_spec": None, "max_concurrent": None},
    )
    assert ctrl_calls[1] == (
        "set_max_concurrent",
        {"worker_id": None, "worker_spec": None, "max_concurrent": 16},
    )


def test_http_study_swarm_live_and_control_endpoints(tmp_path, monkeypatch):
    from conjecture_solver.web.application import SimjectureWebApplication
    from conjecture_solver.web.server import create_server

    s = ResearchService.create(
        tmp_path / "study_http",
        "Verify HTTP study swarm live and control endpoints",
        wall_seconds=900,
        swarm_enabled=True,
        max_swarm_workers=None,
    )
    fake_snap = _fake_swarm_snapshot(
        active_workers=[{"id": "sw_h1", "swarm_id": "swarm_h", "name": "h1", "status": "running"}],
        swarms=[
            {
                "id": "swarm_h",
                "status": "running",
                "counts": {"total": 1, "active": 1, "running": 1, "succeeded": 0, "failed": 0},
                "members": [],
                "board": [],
            }
        ],
        enabled=True,
        cap=None,
    )
    monkeypatch.setattr(
        "conjecture_solver.research_swarm.read_swarm_status",
        lambda root, **kw: fake_snap,
        raising=False,
    )
    monkeypatch.setattr(
        "conjecture_solver.research_swarm.active_swarm_usage_overlay",
        lambda root, collected: {},
        raising=False,
    )
    actions = []
    monkeypatch.setattr(
        ResearchService,
        "swarm_stop",
        lambda self, **kw: (
            actions.append(("stop", kw)) or {"stopped_workers": [kw.get("worker_id") or "*"]}
        ),
        raising=False,
    )
    monkeypatch.setattr(
        ResearchService,
        "swarm_post",
        lambda self, sid, msg, **kw: actions.append(("post", sid, msg, kw)) or {"seq": 1},
        raising=False,
    )

    app = SimjectureWebApplication(runs_root=tmp_path / "runs", scan_roots=(tmp_path,))
    token = app.registry.register(s.root)
    server = create_server(app, port=0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_port}"
    opener = build_opener(ProxyHandler({}))
    try:
        with opener.open(f"{base}/api/workspace/study?id={token}", timeout=30) as resp:
            body = json.loads(resp.read())
        assert body["live"]["swarm"]["counts"]["running"] == 1
        assert body["live"]["swarm_policy"]["enabled"] is True
        assert body["live"]["swarm_policy"]["max_workers"] is None

        def post_json(path, payload, *, with_token=True):
            headers = {"Content-Type": "application/json"}
            if with_token:
                headers["X-Simjecture-Token"] = server.control_token
            req = Request(
                f"{base}{path}",
                data=json.dumps(payload).encode(),
                headers=headers,
                method="POST",
            )
            with opener.open(req, timeout=30) as resp:
                return resp.status, json.loads(resp.read())

        with pytest.raises(HTTPError) as missing_tok:
            post_json(
                "/api/workspace/study-swarm-control",
                {"campaign": token, "action": "stop_swarm"},
                with_token=False,
            )
        assert missing_tok.value.code == 403

        code, res = post_json(
            "/api/workspace/study-swarm-control",
            {
                "campaign": token,
                "action": "stop_worker",
                "swarm_id": "swarm_h",
                "worker_id": "sw_h1",
            },
        )
        assert code == 200 and res["action"] == "stop_worker" and res["swarm"]["enabled"] is True

        code, res = post_json(
            "/api/workspace/study-swarm-control",
            {
                "campaign": token,
                "action": "post_board",
                "swarm_id": "swarm_h",
                "message": "Focus on k=0.5",
            },
        )
        assert code == 200 and res["action"] == "post_board"

        code, res = post_json(
            "/api/workspace/study-swarm-control",
            {"campaign": token, "action": "stop_swarm", "reason": "Operator stop"},
        )
        assert code == 200 and res["action"] == "stop_swarm"
        assert [a[0] for a in actions] == ["stop", "post", "stop"]

        # Read-only application rejects study-swarm-control with 403.
        app.allow_mutations = False
        with pytest.raises(HTTPError) as ro:
            post_json(
                "/api/workspace/study-swarm-control",
                {"campaign": token, "action": "stop_swarm"},
            )
        assert ro.value.code == 403
    finally:
        server.shutdown()
        thread.join(timeout=5)
        server.server_close()

    # create_campaign forwards swarm_enabled, max_swarm_workers, and director_enabled.
    app.allow_mutations = True
    captured = {}

    def fake_materialize_op(req):
        captured["request"] = req
        out = tmp_path / "runs" / req.campaign_id
        out.mkdir(parents=True, exist_ok=True)
        return type("Plan", (), {"output_directory": str(out)})()

    monkeypatch.setattr(
        "conjecture_solver.web.application.materialize_operator_input", fake_materialize_op
    )
    monkeypatch.setattr(
        "conjecture_solver.web.application.start_managed_campaign",
        lambda plan: type(
            "C", (), {"identity": type("I", (), {"pid": 123})(), "close": lambda self: None}
        )(),
    )
    app.create_campaign(
        {
            "hypothesis": "Verify create_campaign forwards swarm and director settings",
            "model": "gpt-5",
            "backend": "codex",
            "director_enabled": False,
            "swarm_enabled": True,
            "max_swarm_workers": 35,
        }
    )
    assert captured["request"].director_enabled is False
    assert captured["request"].swarm_enabled is True
    assert captured["request"].max_swarm_workers == 35


def test_director_prompt_instructs_json_only_before_schema(tmp_path):
    sup = supervisor(tmp_path, wall_seconds=7200)
    packet = sup.director_packet()
    prompt = sup.director_prompt(packet)
    before_schema, sep, _ = prompt.partition("\nSCHEMA:\n")
    assert sep == "\nSCHEMA:\n"
    assert "Return ONLY a single valid JSON object matching SCHEMA" in before_schema
    assert "no prose, no markdown code fences" in before_schema
    assert before_schema.rstrip().endswith(
        "Return ONLY a single valid JSON object matching SCHEMA "
        "(no prose, no markdown code fences)."
    )
