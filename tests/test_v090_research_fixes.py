"""Regression tests for Simjecture v0.9.0 Wave 3A-1 research/monitor/audit fixes."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import time
from contextlib import suppress
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from conjecture_solver import research_helper_runtime, research_helpers
from conjecture_solver.corrective_audit import append_corrective_audit, load_corrective_audits
from conjecture_solver.mvp_launch import process_identity_matches, read_process_identity
from conjecture_solver.mvp_monitor import (
    MVPRunMonitor,
    TranscriptCursor,
    contained_path,
    load_json_object,
    read_new_transcript_records,
)
from conjecture_solver.research_audit import output_findings, review_documents
from conjecture_solver.research_helpers import execute_helper, finish_helper
from conjecture_solver.research_service import ResearchService, put
from conjecture_solver.research_swarm import finish_swarm_worker
from conjecture_solver.review_assets import freeze_file
from conjecture_solver.study_status import (
    USAGE_COST_NOTE,
    _read_director_decisions_readonly,
    native_snapshot_overlay,
    study_status,
)
from tests.test_research_director import supervisor as make_director_supervisor
from tests.test_research_finalization import answer as finalization_answer
from tests.test_research_finalization import fixture as finalization_fixture
from tests.test_research_helpers import assignment as make_helper_assignment
from tests.test_research_helpers import request as make_help_request
from tests.test_research_swarm import _make_study


def _member(
    name: str,
    *,
    outputs: list[str] | None = None,
    depends_on: list[str] | None = None,
) -> dict:
    return {
        "name": name,
        "role": "worker",
        "task": f"Execute bounded test task for {name}.",
        "completion_criteria": f"Deliver outputs for {name}.",
        "outputs": outputs or ["out.txt"],
        "depends_on": depends_on or [],
        "timeout_seconds": 60.0,
    }


def test_p0_13_swarm_import_rejects_dir_symlink_to_reserved_and_anchor(tmp_path: Path) -> None:
    _, service = _make_study(tmp_path)
    (service.work / "RESULTS.md").write_text("original results\n", encoding="utf-8")
    (service.work / "anchor.py").write_text("ANCHOR = 1\n", encoding="utf-8")
    service.manifest["guided_commissioning"] = {"files": [{"path": "anchor.py"}]}
    put(service.root / "research.json", service.manifest)
    (service.work / "alias").symlink_to(".", target_is_directory=True)

    spawned = service.swarm_spawn([_member("alpha", outputs=["out.txt"])])
    swarm_id = spawned["id"]
    worker_id = spawned["members"][0]["id"]
    w = service._read("swarm_workers", worker_id)
    work = service.root / w["workspace"]
    work.mkdir(parents=True, exist_ok=True)
    (work / "out.txt").write_text("hijacked\n", encoding="utf-8")
    (work / "CONTEXT.json").write_text("{}", encoding="utf-8")
    w["context_sha256"] = hashlib.sha256(b"{}").hexdigest()
    put(service.root / "swarm_workers" / f"{worker_id}.json", w)
    (work / "HELPER_RESULT.json").write_text(
        json.dumps(
            {
                "status": "completed",
                "summary": "Produced deliverable for symlink import check.",
                "artifacts": ["out.txt"],
                "checks": ["ok"],
                "unresolved": [],
            }
        ),
        encoding="utf-8",
    )
    finish_swarm_worker(service, worker_id, 0)

    with pytest.raises(ValueError, match="(?i)symlink|symbolic link"):
        service.swarm_import(swarm_id, worker_id, "out.txt", "alias/RESULTS.md", overwrite=True)
    with pytest.raises(ValueError, match="(?i)symlink|symbolic link"):
        service.swarm_import(swarm_id, worker_id, "out.txt", "alias/anchor.py", overwrite=True)
    assert (service.work / "RESULTS.md").read_text(encoding="utf-8") == "original results\n"
    assert (service.work / "anchor.py").read_text(encoding="utf-8") == "ANCHOR = 1\n"


def test_p0_14_cancelled_swarm_cancels_unlaunched_queued_workers_no_livelock(
    tmp_path: Path,
) -> None:
    _, service = _make_study(tmp_path)
    spawned = service.swarm_spawn(
        [
            _member("root_worker", outputs=["a.txt"]),
            _member("child_worker", outputs=["b.txt"], depends_on=["root_worker"]),
        ]
    )
    swarm_id = spawned["id"]
    swarm_dir = service.root / "swarms" / swarm_id
    put(swarm_dir / "control.json", {"command": "cancel", "reason": "External cancel", "at": 1.0})

    service.reconcile_swarms()
    status = service.swarm_status(swarm_id)
    assert status["status"] == "cancelled"
    assert all(m["status"] == "cancelled" for m in status["members"])
    assert service.pending_swarm_work() is False


def test_p0_15_swarm_retry_rejects_running_dependent_and_cleans_reopened_dependents(
    tmp_path: Path,
) -> None:
    _, service = _make_study(tmp_path)
    spawned = service.swarm_spawn(
        [
            _member("step_a", outputs=["a.txt"]),
            _member("step_b", outputs=["b.txt"], depends_on=["step_a"]),
            _member("step_c", outputs=["c.txt"], depends_on=["step_b"]),
        ]
    )
    swarm_id = spawned["id"]
    ids = {m["name"]: m["id"] for m in spawned["members"]}

    # Running transitive dependent blocks retrying step_a.
    rec_a = service._read("swarm_workers", ids["step_a"])
    rec_a["status"] = "failed"
    put(service.root / "swarm_workers" / f"{ids['step_a']}.json", rec_a)
    rec_c = service._read("swarm_workers", ids["step_c"])
    rec_c["status"] = "running"
    put(service.root / "swarm_workers" / f"{ids['step_c']}.json", rec_c)
    with pytest.raises(ValueError, match="still running"):
        service.swarm_retry(swarm_id, ids["step_a"])

    # Queued dependent is demoted; skipped transitive dependent has attempt state cleared.
    rec_b = service._read("swarm_workers", ids["step_b"])
    rec_b["status"] = "queued"
    rec_b["summary"] = "stale queued summary"
    put(service.root / "swarm_workers" / f"{ids['step_b']}.json", rec_b)

    dir_c = service.root / rec_c["worker_dir"]
    (dir_c / "supervisor").mkdir(parents=True, exist_ok=True)
    (dir_c / "supervisor" / "state.json").write_text("{}", encoding="utf-8")
    (dir_c / "steering.json").write_text('{"items":[]}', encoding="utf-8")
    rec_c.update(
        status="skipped",
        cancel_requested=True,
        deliverables=[{"name": "c.txt", "path": "x", "sha256": "0" * 64}],
        result={"status": "completed"},
        summary="stale",
        returncode=1,
        started_at=10.0,
        deadline=20.0,
        process_identity={"pid": 99999, "starttime": "1"},
        drain_notified=True,
    )
    put(service.root / "swarm_workers" / f"{ids['step_c']}.json", rec_c)

    service.swarm_retry(swarm_id, ids["step_a"])
    new_b = service._read("swarm_workers", ids["step_b"])
    new_c = service._read("swarm_workers", ids["step_c"])
    assert new_b["status"] == "waiting_deps"
    assert new_b["summary"] is None
    assert new_c["status"] == "waiting_deps"
    for field, expected in (
        ("cancel_requested", False),
        ("deliverables", []),
        ("result", None),
        ("summary", None),
        ("returncode", None),
        ("started_at", None),
        ("deadline", None),
        ("process_identity", None),
        ("drain_notified", False),
    ):
        assert new_c[field] == expected
    assert not (dir_c / "supervisor").exists()
    assert not (dir_c / "steering.json").exists()


def test_p1_swarm_completed_guard_long_post_and_slug_collisions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, service = _make_study(tmp_path)
    spawned = service.swarm_spawn(
        [
            _member("case_1", outputs=["a.txt"]),
            _member("case-1", outputs=["a.txt"]),
            _member("synth", outputs=["out.txt"], depends_on=["case_1", "case-1"]),
        ]
    )
    swarm_id = spawned["id"]
    slugs = [m["slug"] for m in spawned["members"]]
    assert len(set(slugs)) == 3

    # Verify upstream deliverables with originally-colliding names stage cleanly into synth.
    by_name = {m["name"]: service._read("swarm_workers", m["id"]) for m in spawned["members"]}
    for idx, uname in enumerate(("case_1", "case-1"), 1):
        rec = by_name[uname]
        res_file = service.root / "swarm_results" / swarm_id / rec["id"] / "a.txt"
        res_file.parent.mkdir(parents=True, exist_ok=True)
        body = f"payload-{idx}\n".encode()
        res_file.write_bytes(body)
        rec["status"] = "completed"
        rec["deliverables"] = [
            {
                "name": "a.txt",
                "path": str(res_file.relative_to(service.root)),
                "sha256": hashlib.sha256(body).hexdigest(),
            }
        ]
        put(service.root / "swarm_workers" / f"{rec['id']}.json", rec)
    swarm_rec = json.loads((service.root / "swarms" / swarm_id / "swarm.json").read_text())
    service._prepare_worker_workspace(swarm_rec, by_name["synth"], by_name)
    staged_files = list(
        (service.root / by_name["synth"]["workspace"] / "inputs" / "upstream").rglob("a.txt")
    )
    assert len(staged_files) == 2

    # Long ~8000-char board post with steer_live=True does not crash submit_worker_steering.
    w0 = service._read("swarm_workers", spawned["members"][0]["id"])
    w0["status"] = "running"
    w0["process_identity"] = {"pid": os.getpid(), "starttime": "1"}
    put(service.root / "swarm_workers" / f"{w0['id']}.json", w0)
    monkeypatch.setattr("conjecture_solver.research_swarm.owned_alive", lambda ident: True)
    posted = service.swarm_post(swarm_id, "x" * 7998, recipient="all", steer_live=True)
    assert w0["id"] in posted["steered_workers"]

    # Completed swarms are never clobbered to cancelled by swarm_stop or cancel_swarms.
    for m in spawned["members"]:
        rec = service._read("swarm_workers", m["id"])
        rec["status"] = "completed"
        rec["process_identity"] = None
        put(service.root / "swarm_workers" / f"{m['id']}.json", rec)
    assert service.swarm_status(swarm_id)["status"] == "completed"
    stop_res = service.swarm_stop(swarm_id=swarm_id, reason="Late stop")
    assert stop_res["stopped_swarms"] == []
    assert service.swarm_status(swarm_id)["status"] == "completed"
    cancel_res = service.cancel_swarms("Late cancel")
    assert swarm_id not in cancel_res["stopped_swarms"]
    assert service.swarm_status(swarm_id)["status"] == "completed"


def test_p0_16_and_p0_17_monitor_symlinks_nul_loops_and_nonfinite(tmp_path: Path) -> None:
    secret = tmp_path / "host_secret.txt"
    secret.write_text("TOP SECRET HYPOTHESIS", encoding="utf-8")
    secret_json = tmp_path / "secret.json"
    secret_json.write_text('{"hypothesis": "SECRET_MANIFEST"}\n', encoding="utf-8")

    run_dir = tmp_path / "run"
    (run_dir / "operator_input").mkdir(parents=True)
    (run_dir / "operator_input" / "hypothesis.txt").symlink_to(secret)
    (run_dir / "transcript.jsonl").symlink_to(secret_json)
    (run_dir / "mvp_manifest.json").symlink_to(secret_json)
    (run_dir / "loop_state.json").write_text(
        '{"active_claim_id": "BAD-CLAIM", "score": NaN}\n', encoding="utf-8"
    )
    (run_dir / "a").symlink_to(run_dir / "b")
    (run_dir / "b").symlink_to(run_dir / "a")
    (run_dir / "inside.txt").write_text("ok", encoding="utf-8")

    assert contained_path(run_dir, "bad\x00path") is None
    assert contained_path(run_dir, "a") is None
    assert contained_path(run_dir, str(run_dir / "inside.txt")) is None
    assert contained_path(run_dir, run_dir / "inside.txt") is None
    assert load_json_object(run_dir / "mvp_manifest.json", root=run_dir) is None
    assert load_json_object(run_dir / "loop_state.json", root=run_dir) is None
    recs, _, _ = read_new_transcript_records(
        run_dir / "transcript.jsonl", TranscriptCursor(), root=run_dir
    )
    assert recs == []

    monitor = MVPRunMonitor(run_dir)
    assert monitor._dsh_job_request("bad\x00id") is None
    snap = monitor.snapshot()
    assert snap.identity.hypothesis is None
    assert snap.loop_state.active_claim_id == "claim_root"

    bad_t = run_dir / "good_transcript.jsonl"
    bad_t.write_text('{"kind":"note","x":NaN}\n{"kind":"note","x":1}\n', encoding="utf-8")
    good_recs, _, warnings = read_new_transcript_records(bad_t, TranscriptCursor(), root=run_dir)
    assert len(good_recs) == 1
    assert len(warnings) == 1


def test_p0_21_study_status_strictly_readonly_on_0555_dir(tmp_path: Path) -> None:
    assert USAGE_COST_NOTE == "Token counts only; check your provider for billing."
    sup = finalization_fixture(tmp_path)
    s = sup.service
    (s.work / "RESULTS.md").write_text("Read-only status test findings.\n", encoding="utf-8")
    req = s.assess_report()
    s.wait("Wait for report assessment", reports=[req["id"]])
    frozen = (s.root / req["packet"]).parent
    put(
        s.root / "finalization.json",
        {
            "phase": "finished",
            "report_status": "reviewed",
            "assessment": {"decision": "accepted", "summary": "Good report.", "issues": []},
            "report": req["report"],
            "packet": req["packet"],
            "report_sha256": req["report_sha256"],
            "packet_sha256": req["packet_sha256"],
            "finished_at": time.time(),
            "updated_at": time.time(),
        },
    )
    assert (frozen / "RESULTS.md").is_file()
    (s.root / ".service.lock").unlink(missing_ok=True)
    req_path = s.root / "report_requests" / f"{req['id']}.json"
    wait_path = s.root / "worker_wait.json"
    req_before = req_path.read_bytes()
    wait_before = wait_path.read_bytes()

    dirs = [s.root, s.root / "report_requests"]
    try:
        for d in dirs:
            d.chmod(0o555)
        status = study_status(s.root)
    finally:
        for d in dirs:
            d.chmod(0o755)

    assert not (s.root / ".service.lock").exists()
    assert req_path.read_bytes() == req_before
    assert wait_path.read_bytes() == wait_before
    assert status["report_assessments"][0]["status"] == "resolved"
    assert status["worker_wait"]["status"] == "woken"


def test_p0_22_study_status_rejects_traversal_in_director_acks_and_job_ids(
    tmp_path: Path,
) -> None:
    (tmp_path / "provider.json").write_text('{"api_key": "secret-token"}\n', encoding="utf-8")
    study = tmp_path / "run" / "study"
    (study / "director").mkdir(parents=True)
    (study / "director-acks").mkdir(parents=True)
    put(study / "director" / "d1.json", {"id": "../../provider", "created_at": 1.0})
    decisions = _read_director_decisions_readonly(study)
    assert len(decisions) == 1
    assert "acknowledgement" not in decisions[0]

    # Crafted job_id="/etc/passwd" or "../../provider" must be ignored in native_snapshot_overlay.
    job_dir = study / "jobs" / "jobs" / "job_ok"
    job_dir.mkdir(parents=True)
    put(job_dir / "state.json", {"job_id": "/etc/passwd", "status": "running", "created_at": 1.0})
    put(study / "study-launch.json", {"mode": "structured"})
    base_snap = MVPRunMonitor(study).snapshot()
    overlaid = native_snapshot_overlay(study, base_snap)
    assert all(e.id != "/etc/passwd" for e in overlaid.executions)


def test_p0_32_recover_swarms_and_helpers_reap_orphans_with_same_run_id(tmp_path: Path) -> None:
    sup1, service = _make_study(tmp_path)
    service.manifest["director_policy"] = {"enabled": True}
    put(service.root / "research.json", service.manifest)
    run_id = sup1.state["run_id"]
    spawned = service.swarm_spawn([_member("orphan_w", outputs=["a.txt"])])
    w_id = spawned["members"][0]["id"]
    req = make_help_request(service)
    h_id = service.assign_helpers(
        [make_helper_assignment(req["id"], timeout_seconds=30)], [], director="director_probe"
    )[0]

    child_w = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(60)"], start_new_session=True
    )
    child_h = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(60)"], start_new_session=True
    )
    ident_w = read_process_identity(child_w.pid)
    ident_h = read_process_identity(child_h.pid)
    assert ident_w is not None and ident_h is not None
    try:
        w_rec = service._read("swarm_workers", w_id)
        w_rec.update(status="running", process_identity=ident_w.model_dump(mode="json"))
        put(service.root / "swarm_workers" / f"{w_id}.json", w_rec)
        w_dir = service.root / w_rec["worker_dir"]
        w_dir.mkdir(parents=True, exist_ok=True)
        put(w_dir / "launch.json", sup1._swarm_launch_options())

        h_rec = service._read("helper_tasks", h_id)
        h_rec.update(status="running", process_identity=ident_h.model_dump(mode="json"))
        put(service.root / "helper_tasks" / f"{h_id}.json", h_rec)
        h_dir = service.root / "helpers" / h_id
        h_dir.mkdir(parents=True, exist_ok=True)
        put(
            h_dir / "launch.json",
            {"supervisor_boot_id": sup1._supervisor_boot_id, "supervisor_run_id": run_id},
        )

        # Simulate supervisor restart with the EXACT SAME persisted run_id.
        sup2 = make_director_supervisor(tmp_path / "study_reopened")
        sup2.root = sup1.root
        sup2.service = ResearchService(sup1.root)
        sup2.state["run_id"] = run_id

        sup2.recover_swarms()
        assert service._read("swarm_workers", w_id)["status"] == "failed"
        assert service._read("helper_tasks", h_id)["status"] == "failed"
        assert not process_identity_matches(ident_w)
        assert not process_identity_matches(ident_h)
    finally:
        for proc in (child_w, child_h):
            with suppress(OSError):
                proc.kill()
            with suppress(OSError):
                proc.wait(timeout=5)


def test_p0_33_stop_native_rejects_invalid_pids_self_session_and_missing_proc(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    killed: list[int] = []
    monkeypatch.setattr(os, "kill", lambda pid, sig: killed.append(pid))

    bad_payloads = [
        {"pid": True, "starttime": "10"},
        {"pid": 0, "starttime": "10"},
        {"pid": -1, "starttime": "10"},
        {"pid": 12345, "starttime": "-5"},
        {"pid": os.getpid(), "starttime": "0"},
        {"pid": os.getsid(0), "starttime": "0"},
    ]
    for idx, payload in enumerate(bad_payloads, 1):
        turn = tmp_path / f"turn-{idx:05d}"
        turn.mkdir()
        (turn / "child_identity.json").write_text(json.dumps(payload), encoding="utf-8")
    research_helper_runtime.stop_native(tmp_path)
    assert killed == []

    # PermissionError on os.kill is suppressed cleanly without aborting.
    perm_dir = tmp_path / "perm_err"
    (perm_dir / "turn-00001").mkdir(parents=True)
    (perm_dir / "turn-00001" / "child_identity.json").write_text(
        '{"pid": 555555, "starttime": "1"}', encoding="utf-8"
    )
    monkeypatch.setattr(
        research_helper_runtime,
        "process_stat",
        lambda pid: (
            {"pid": 555555, "ppid": 1, "session": 555555, "starttime": "1"}
            if pid == 555555
            else None
        ),
    )
    monkeypatch.setattr(
        Path,
        "iterdir",
        lambda self: [Path("/proc/555555")] if str(self) == "/proc" else [],
    )
    monkeypatch.setattr(
        os,
        "kill",
        lambda pid, sig: (_ for _ in ()).throw(PermissionError("denied")),
    )
    research_helper_runtime.stop_native(perm_dir)

    # Missing /proc must return cleanly without raising.
    turn_ok = tmp_path / "missing_proc" / "turn-00001"
    turn_ok.mkdir(parents=True)
    (turn_ok / "child_identity.json").write_text('{"pid": 999999, "starttime": "1"}')
    orig_is_dir = Path.is_dir
    monkeypatch.setattr(
        Path,
        "is_dir",
        lambda self: False if str(self) == "/proc" else orig_is_dir(self),
    )
    research_helper_runtime.stop_native(tmp_path / "missing_proc")


def test_p0_34_director_empty_operating_limits_and_failed_precommit_cleanup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sup = make_director_supervisor(tmp_path)
    packet = sup.director_packet()
    sig = sup.director_strategy_signature(packet)

    def write_response(folder: Path, verdict: dict) -> None:
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "response.json").write_text(
            json.dumps(
                {
                    "type": "item.completed",
                    "item": {"type": "agent_message", "text": json.dumps(verdict)},
                }
            )
            + "\n"
            + json.dumps({"type": "turn.completed", "usage": {}})
            + "\n",
            encoding="utf-8",
        )

    # 1. Empty operating_limits={} normalizes to None without crashing configure_limits.
    d1 = sup.directory / "director-empty-limits"
    write_response(
        d1,
        {
            "decision": "continue",
            "rationale": "All limits remain appropriate; empty operating_limits object.",
            "scientific_feasibility": "adequate",
            "budget_feasibility": "feasible",
            "next_action": "Continue executing the planned validation cases.",
            "operating_limits": {},
        },
    )
    sup.finish_director(d1, packet, sig, 0)
    assert sup.state["last_director_error"] is None
    assert sup.state["director_feedback"]["operating_limits"] is None

    # 2. Failed finish (worker turn active) leaves NO poisoned director/<id>.json.
    d2 = sup.directory / "director-bad-finish"
    write_response(
        d2,
        {
            "decision": "finish",
            "rationale": "Attempt finish while worker turn is still active.",
            "scientific_feasibility": "adequate",
            "budget_feasibility": "feasible",
            "closeout_report": "report_" + "a" * 24,
            "next_action": "Close study once idle.",
        },
    )
    sup._worker_turn_active = True
    before_files = set((sup.root / "director").glob("*.json"))
    assert sup.finish_director(d2, packet, sig, 0) is False
    sup._worker_turn_active = False
    assert set((sup.root / "director").glob("*.json")) == before_files

    # 3. Pre-commit failure during replan unlinks director/<id>.json so replan is not poisoned.
    d3 = sup.directory / "director-bad-replan"
    write_response(
        d3,
        {
            "decision": "replan",
            "rationale": "Request time fails pre-commit and must clean up director file.",
            "scientific_feasibility": "limited",
            "budget_feasibility": "at_risk",
            "next_action": "Await additional wall-clock time before continuing.",
            "time_request": {
                "hours": 2.0,
                "reason": "Need two additional hours for convergence confirmation.",
            },
        },
    )
    monkeypatch.setattr(
        sup.service,
        "request_time",
        lambda **kw: (_ for _ in ()).throw(ValueError("Injected pre-commit failure")),
    )
    assert sup.finish_director(d3, packet, sig, 0) is False
    assert set((sup.root / "director").glob("*.json")) == before_files
    assert sup.service.pending_director_replan() is None


def test_p0_35_helper_returncode_zero_past_deadline_preserves_deliverables(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sup = make_director_supervisor(tmp_path)
    s = sup.service
    req = make_help_request(s)
    task_id = s.assign_helpers(
        [make_helper_assignment(req["id"], "deliverable.txt", timeout_seconds=30)],
        [],
        director="director_probe",
    )[0]
    work = s.root / "helpers" / task_id / "research"
    (work / "deliverable.txt").write_text("valid analysis output\n", encoding="utf-8")
    (work / "HELPER_RESULT.json").write_text(
        json.dumps(
            {
                "status": "completed",
                "summary": "Delivered validated output just before deadline.",
                "artifacts": ["deliverable.txt"],
                "checks": ["verified"],
                "unresolved": [],
            }
        ),
        encoding="utf-8",
    )

    # Direct finish_helper with returncode=0 and timed_out=True still succeeds.
    rec = finish_helper(s, task_id, 0, timed_out=True)
    assert rec["status"] == "completed"
    assert "deliverable.txt" in rec["result"]["artifacts"]

    # execute_helper crossing deadline during cleanup still preserves returncode=0 deliverables.
    req2 = make_help_request(s, key="second")
    task2 = s.assign_helpers(
        [make_helper_assignment(req2["id"], "deliverable2.txt", timeout_seconds=30)],
        [],
        director="director_probe",
    )[0]
    h2_dir = s.root / "helpers" / task2
    work2 = h2_dir / "research"
    now = time.time()
    rec2 = s._read("helper_tasks", task2)
    self_ident = read_process_identity(os.getpid())
    assert self_ident is not None
    rec2["deadline"] = now + 10.0
    rec2["process_identity"] = self_ident.model_dump(mode="json")
    put(s.root / "helper_tasks" / f"{task2}.json", rec2)
    put(h2_dir / "launch.json", {"backend": "codex", "model": "fixture"})

    clock = [now]

    def fake_launch(self, turn, prompt):
        (work2 / "deliverable2.txt").write_text("second valid deliverable\n", encoding="utf-8")
        (work2 / "HELPER_RESULT.json").write_text(
            json.dumps(
                {
                    "status": "completed",
                    "summary": "Finished before deadline; cleanup crossed deadline.",
                    "artifacts": ["deliverable2.txt"],
                    "checks": ["ok"],
                    "unresolved": [],
                }
            ),
            encoding="utf-8",
        )
        clock[0] = rec2["deadline"] + 5.0
        return 0

    monkeypatch.setattr("conjecture_solver.agent_supervisor.AgentSupervisor.launch", fake_launch)
    monkeypatch.setattr(research_helpers, "stop_native", lambda _d: None)
    monkeypatch.setattr(
        research_helpers,
        "time",
        SimpleNamespace(time=lambda: clock[0], sleep=lambda _s: None),
    )
    execute_helper(s.root, task2)
    final2 = s._read("helper_tasks", task2)
    assert final2["status"] == "completed"
    assert "deliverable2.txt" in final2["result"]["artifacts"]


def test_p0_42_finalization_pause_resume_and_revision_clears_stale_assessment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sup = finalization_fixture(tmp_path / "pause_case")
    (sup.service.work / "RESULTS.md").write_text("Initial draft before pause.\n", encoding="utf-8")
    req = sup.service.assess_report()
    paused = [True]

    monkeypatch.setattr(sup, "boundary", lambda: "paused" if paused[0] else None)

    def launch_pause(directory, prompt, judge=False):
        if judge:
            finalization_answer(directory, "accepted")
        else:
            (sup.service.work / "RESULTS.md").write_text(
                "Initial draft before pause.\n", encoding="utf-8"
            )
        return 0

    monkeypatch.setattr(sup, "launch", launch_pause)
    sup.finalize_report()
    state_paused = json.loads((sup.root / "finalization.json").read_text(encoding="utf-8"))
    assert state_paused["phase"] == "paused"
    assert state_paused.get("finished_at") is None
    assert sup.service.report_assessment_status(req["id"])["status"] == "queued"

    # Resume clears pause and completes drafting, review, and report request resolution.
    paused[0] = False
    sup.finalize_report()
    state_done = json.loads((sup.root / "finalization.json").read_text(encoding="utf-8"))
    assert state_done["phase"] == "finished"
    assert state_done["report_status"] == "reviewed"
    assert sup.service.report_assessment_status(req["id"])["status"] == "resolved"

    # Revision failure clears stale first-pass assessment and guards <10s remaining.
    sup2 = finalization_fixture(tmp_path / "rev_fail")
    calls = []

    def launch_rev(directory, prompt, judge=False):
        calls.append(judge)
        if judge:
            if len(calls) == 2:
                finalization_answer(directory, "needs_revision")
                return 0
            return 124
        (sup2.service.work / "RESULTS.md").write_text(
            f"Draft pass {len(calls)}\n", encoding="utf-8"
        )
        return 0

    monkeypatch.setattr(sup2, "launch", launch_rev)
    sup2.finalize_report()
    state2 = json.loads((sup2.root / "finalization.json").read_text(encoding="utf-8"))
    assert state2["report_status"] == "unreviewed"
    assert state2["assessment"] is None
    assert state2["previous_assessment"]["decision"] == "needs_revision"


def test_p0_43_corrective_audit_strips_whitespace_before_digest(tmp_path: Path) -> None:
    campaign = tmp_path / "campaign"
    campaign.mkdir()
    (campaign / "mvp_report.json").write_text('{"status":"completed"}\n', encoding="utf-8")
    rec = append_corrective_audit(
        campaign,
        reviewer="  operator-review \n",
        finding="  The conclusion requires correction due to unvalidated regime. \n",
        corrected_interpretation="\n  Treat the output as exploratory only, not support.  \n",
        artifacts=("mvp_report.json",),
        recorded_at=datetime(2026, 8, 26, tzinfo=UTC),
    )
    loaded = load_corrective_audits(campaign)
    assert loaded.records == (rec,)
    assert rec.reviewer == "operator-review"


def test_p0_44_audit_and_freeze_reject_symlinks_traversal_and_tampered_inline_docs(
    tmp_path: Path,
) -> None:
    outside = tmp_path / "outside.json"
    outside.write_text('{"secret": true}\n', encoding="utf-8")
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "link.json").symlink_to(outside)

    with pytest.raises(ValueError):
        output_findings(ws, ["link.json"])
    with pytest.raises(ValueError):
        output_findings(ws, ["../outside.json"])
    with pytest.raises(ValueError):
        freeze_file(ws, ws / "link.json")
    with pytest.raises(ValueError):
        freeze_file(ws, "../outside.json")

    good = ws / "result.json"
    good.write_text('{"ok": true}\n', encoding="utf-8")
    expected_sha = hashlib.sha256(good.read_bytes()).hexdigest()
    good.write_text('{"ok": false}\n', encoding="utf-8")
    record = {
        "outputs": ["result.json"],
        "artifacts": {"result.json": {"sha256": expected_sha, "bytes": len(b'{"ok": true}\n')}},
    }
    with pytest.raises(ValueError, match="changed from its recorded identity"):
        review_documents(ws, record, review_root=tmp_path)
    with pytest.raises(ValueError):
        review_documents(ws, {"outputs": ["link.json"]}, review_root=tmp_path)
    with pytest.raises(ValueError):
        review_documents(ws, {"outputs": ["../outside.json"]}, review_root=tmp_path)
