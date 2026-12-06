"""Lifecycle, isolation, sync-drain, closeout, and concurrency tests for autonomous swarms."""

from __future__ import annotations

import argparse
import concurrent.futures
import io
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from conjecture_solver import research_service as research_service_module
from conjecture_solver.agent_supervisor import atomic_json
from conjecture_solver.research_audit import _write_navigation, write_report
from conjecture_solver.research_journal import sync_journal
from conjecture_solver.research_oversight import durable_signature
from conjecture_solver.research_service import ResearchService, put
from conjecture_solver.research_supervisor import ResearchSupervisor

SRC_DIR = str(Path(__file__).resolve().parents[1] / "src")


def _make_supervisor(
    tmp_path: Path,
    *,
    name: str = "study",
    director_enabled: bool = False,
    wall_seconds: float = 600,
    report_reserve_seconds: float | None = 200,
    swarm_enabled: bool | None = None,
    max_swarm_workers: int | None = None,
) -> ResearchSupervisor:
    service = ResearchService.create(
        tmp_path / name,
        "Original physical conjecture under study",
        wall_seconds=wall_seconds,
        report_reserve_seconds=report_reserve_seconds,
        swarm_enabled=swarm_enabled,
        max_swarm_workers=max_swarm_workers,
    )
    instructions = tmp_path / f"{name}-instructions.txt"
    instructions.write_text("Evaluate the conjecture with reproducible quantitative checks.")
    args = argparse.Namespace(
        campaign=service.root,
        state_dir=service.root / "supervisor",
        wall_seconds=wall_seconds,
        instructions_file=instructions,
        backend="codex",
        model="fixture",
        judge_model="fixture",
        turn_seconds=120,
        director_enabled=director_enabled,
    )
    sup = ResearchSupervisor(args)
    (service.work / "calc.py").write_text(
        "import json; open('out.json', 'w').write('{\"v\": 1}')\n"
    )
    return sup


def _invoke_cli(root: Path, flag: str, op: str, payload: dict, *extra: str) -> tuple[int, dict]:
    env = dict(os.environ, PYTHONPATH=SRC_DIR)
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "conjecture_solver.research_service",
            "--root",
            str(root),
            flag,
            op,
            *extra,
        ],
        input=json.dumps(payload),
        capture_output=True,
        text=True,
        env=env,
        timeout=30,
    )
    return proc.returncode, json.loads(proc.stdout)


def _invoke_cli_inproc(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    root: Path,
    flag: str,
    op: str,
    payload: dict,
    *extra: str,
) -> tuple[int, dict]:
    argv = ["research_service", "--root", str(root), flag, op, *extra]
    with monkeypatch.context() as patch:
        patch.setattr(sys, "argv", argv)
        patch.setattr(sys, "stdin", io.StringIO(json.dumps(payload)))
        rc = 0
        try:
            research_service_module.main()
        except SystemExit as exc:
            rc = int(exc.code) if isinstance(exc.code, int) else 1
    out = capsys.readouterr().out
    return rc, json.loads(out)


def _sample_member(name: str = "analyst-1") -> dict:
    return {
        "name": name,
        "role": "analyst",
        "task": "Analyze the baseline calculation output and produce summary metrics.",
        "completion_criteria": "Write verified metrics to out.json and report findings.",
        "outputs": ["out.json"],
        "depends_on": [],
    }


def test_swarm_policy_default_and_legacy_resume_safety(tmp_path: Path) -> None:
    service = ResearchService.create(tmp_path / "fresh", "Default swarm study")
    assert service.manifest["swarm_policy"] == {"enabled": True, "max_workers": None}

    capped = ResearchService.create(
        tmp_path / "capped", "Capped swarm study", swarm_enabled=True, max_swarm_workers=12
    )
    assert capped.manifest["swarm_policy"] == {"enabled": True, "max_workers": 12}
    with pytest.raises(ValueError, match="immutable"):
        ResearchService.create(capped.root, "Capped swarm study", max_swarm_workers=4)
    with pytest.raises(ValueError, match="Cannot set max_swarm_workers"):
        ResearchService.create(
            tmp_path / "bad", "Invalid", swarm_enabled=False, max_swarm_workers=2
        )

    # Pre-PR legacy research.json lacking swarm_policy resumes cleanly as disabled.
    legacy = ResearchService.create(tmp_path / "legacy", "Legacy question")
    manifest = json.loads((legacy.root / "research.json").read_text())
    manifest.pop("swarm_policy", None)
    put(legacy.root / "research.json", manifest)
    before = (legacy.root / "research.json").read_bytes()
    resumed = ResearchService.create(legacy.root, "Legacy question")
    assert (resumed.root / "research.json").read_bytes() == before
    assert ResearchService.create(legacy.root, "Legacy question", swarm_enabled=False).root == (
        legacy.root
    )
    with pytest.raises(ValueError, match="immutable"):
        ResearchService.create(legacy.root, "Legacy question", swarm_enabled=True)


def test_run_fingerprint_legacy_unchanged_and_orphan_workspace_cleanup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = ResearchService.create(tmp_path / "study", "Identity and orphan cleanup")
    (service.work / "calc.py").write_text("print('ok')\n")

    # Simulate spawn failure: orphan workspace and receipt must be cleaned so retry succeeds.
    def fail_spawn(record: dict) -> None:
        raise OSError("synthetic spawn failure")

    monkeypatch.setattr(service, "_spawn_experiment", fail_spawn)
    with pytest.raises(OSError, match="synthetic spawn failure"):
        service.run("calc.py", outputs=["out.json"], stage="exploration")
    assert list((service.root / "experiments").iterdir()) == []

    monkeypatch.setattr(service, "_spawn_experiment", lambda record: None)
    normal = service.run("calc.py", outputs=["out.json"], stage="exploration")
    assert "swarm_id" not in normal and "swarm_member" not in normal

    # Worker run from private swarm workspace forces stage="exploration" and tags swarm metadata.
    worker_ws = service.root / "swarms" / "swarm_1" / "workers" / "sw_1" / "workspace"
    worker_ws.mkdir(parents=True)
    (worker_ws / "probe.py").write_text("print('probe')\n")
    swarm_exp = service.run(
        "probe.py",
        outputs=["out.json"],
        stage="evidence",
        _source_root=worker_ws,
        _swarm_id="swarm_1",
        _swarm_member="sw_1",
    )
    assert swarm_exp["stage"] == "exploration"
    assert swarm_exp["swarm_id"] == "swarm_1"
    assert swarm_exp["swarm_member"] == "sw_1"


@pytest.mark.parametrize("director_enabled", [False, True])
def test_leader_swarm_works_with_and_without_director(
    tmp_path: Path, director_enabled: bool
) -> None:
    sup = _make_supervisor(
        tmp_path, name=f"d-{director_enabled}", director_enabled=director_enabled
    )
    guide = (sup.service.work / "RESEARCH_GUIDE.md").read_text()
    assert "lab.swarm_spawn" in guide and "swarm_workers" in guide

    # Invoke real generated research/lab.py in a subprocess (same path used by all 5 backends).
    if not director_enabled:
        script = (
            "import json; from lab import lab; "
            f"r = lab.swarm_spawn([{_sample_member()!r}], title='Explore'); "
            "s = lab.swarm_status(r['id']); "
            "p = lab.swarm_post(r['id'], 'Focus on edge cases'); "
            "b = lab.swarm_read_board(r['id']); "
            "print(json.dumps({'spawn': r, 'status': s, 'post': p, 'board': b}))"
        )
        proc = subprocess.run(
            [sys.executable, "-S", "-c", script],
            cwd=sup.service.work,
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert proc.returncode == 0, proc.stderr
        out = json.loads(proc.stdout)
        swarm_id = out["spawn"]["id"]
        assert out["status"]["id"] == swarm_id
        assert any("Focus on edge cases" in m["content"] for m in out["board"]["messages"])
    else:
        script = (
            "import json; from lab import lab; "
            f"r = lab.swarm_spawn([{_sample_member()!r}], title='Explore'); "
            "print(json.dumps({'spawn': r}))"
        )
        proc = subprocess.run(
            [sys.executable, "-S", "-c", script],
            cwd=sup.service.work,
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert proc.returncode == 0, proc.stderr
        swarm_id = json.loads(proc.stdout)["spawn"]["id"]
        assert sup.service.swarm_status(swarm_id)["id"] == swarm_id
        sup.service.swarm_post(swarm_id, "Focus on edge cases")
        board = sup.service.swarm_read_board(swarm_id)
        assert any("Focus on edge cases" in m["content"] for m in board["messages"])

    prompt_text = sup.prompt()
    assert "Swarm workers and unread board updates:" in prompt_text
    assert swarm_id in prompt_text


def test_restricted_swarm_call_allowlist_and_hard_blocks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    service = ResearchService.create(
        tmp_path / "study",
        "Original physical conjecture under study",
        wall_seconds=600,
        report_reserve_seconds=200,
    )
    (service.work / "calc.py").write_text(
        "import json; open('out.json', 'w').write('{\"v\": 1}')\n"
    )
    spawned = service.swarm_spawn([_sample_member("worker-a")], title="Isolated swarm")
    swarm_id = spawned["id"]
    member_id = spawned["members"][0]["id"]
    worker_ws = service.root / "swarms" / swarm_id / "workers" / member_id / "workspace"
    worker_ws.mkdir(parents=True, exist_ok=True)
    (worker_ws / "local_probe.py").write_text("import json; open('res.json','w').write('{}')\n")

    # Every hard-blocked operation from design_spec §3.7 MUST fail via --swarm-call.
    blocked = (
        "commit",
        "method",
        "review",
        "review_status",
        "assess_report",
        "report_assessment_status",
        "wait",
        "waiting_status",
        "director_ack",
        "request_time",
        "register_capability",
        "request_help",
        "swarm_spawn",
        "swarm_add",
        "swarm_stop",
        "swarm_retry",
        "swarm_import",
    )
    # Keep a real subprocess smoke test for blocked --swarm-call, then run remaining via main().
    rc, body = _invoke_cli(
        service.root, "--swarm-call", blocked[0], {}, "--swarm-id", swarm_id, "--member", member_id
    )
    assert rc == 1 and not body["ok"] and "not permitted" in body["error"]
    for op in blocked[1:]:
        rc, body = _invoke_cli_inproc(
            monkeypatch,
            capsys,
            service.root,
            "--swarm-call",
            op,
            {},
            "--swarm-id",
            swarm_id,
            "--member",
            member_id,
        )
        assert rc == 1 and not body["ok"] and "not permitted" in body["error"]

    # Leader --call must also block internal _-prefixed parameters (real subprocess smoke).
    rc, body = _invoke_cli(
        service.root,
        "--call",
        "run",
        {"source": "calc.py", "outputs": ["out.json"], "_source_root": str(worker_ws)},
    )
    assert rc == 1 and not body["ok"]

    # Allowlisted ops work with forced restrictions (real subprocess smoke for note).
    rc, note_res = _invoke_cli(
        service.root,
        "--swarm-call",
        "note",
        {"statement": "Observed transient residual", "kind": "observation", "author": "spoofed"},
        "--swarm-id",
        swarm_id,
        "--member",
        member_id,
    )
    assert rc == 0 and note_res["ok"]
    assert note_res["result"]["author"] == f"swarm:{swarm_id}:worker-a"

    rc, post_res = _invoke_cli_inproc(
        monkeypatch,
        capsys,
        service.root,
        "--swarm-call",
        "swarm_post",
        {"message": "Reporting finding from isolated worker", "sender": "leader"},
        "--swarm-id",
        swarm_id,
        "--member",
        member_id,
    )
    assert rc == 0 and post_res["ok"]
    assert post_res["result"]["message"]["sender"] == "worker-a"
    assert post_res["result"]["message"]["sender_role"] == "analyst"

    # Cross-swarm access is rejected.
    rc, cross = _invoke_cli_inproc(
        monkeypatch,
        capsys,
        service.root,
        "--swarm-call",
        "swarm_read_board",
        {"swarm_id": "swarm_other"},
        "--swarm-id",
        swarm_id,
        "--member",
        member_id,
    )
    assert rc == 1 and not cross["ok"]

    # Swarm worker run snapshots from worker workspace & forces stage='exploration'.
    monkeypatch.setattr(service, "_spawn_experiment", lambda record: None)
    with pytest.raises(PermissionError, match="committed claim"):
        service.dispatch_swarm_call(
            "run",
            swarm_id=swarm_id,
            member_id=member_id,
            arguments={"source": "local_probe.py", "outputs": ["res.json"], "commitment": "c1"},
        )
    rec = service.dispatch_swarm_call(
        "run",
        swarm_id=swarm_id,
        member_id=member_id,
        arguments={"source": "local_probe.py", "outputs": ["res.json"], "stage": "evidence"},
    )
    assert rec["stage"] == "exploration"
    assert rec["swarm_id"] == swarm_id and rec["swarm_member"] == member_id


def test_wait_swarm_workers_uncapped_and_director_replan_gate(tmp_path: Path) -> None:
    service = ResearchService.create(tmp_path / "study", "Uncapped wait & director gate")
    workers_dir = service.root / "swarm_workers"
    workers_dir.mkdir(exist_ok=True)
    ids = []
    for idx in range(72):
        wid = f"sw_{idx:03d}"
        status = ("queued", "running", "waiting_deps")[idx % 3]
        (workers_dir / f"{wid}.json").write_text(
            json.dumps({"id": wid, "swarm_id": "swarm_1", "status": status})
        )
        ids.append(wid)

    # More than 64 swarm worker IDs must succeed with zero artificial cap.
    wait_state = service.wait("Await 72 parallel swarm workers", swarm_workers=ids)
    assert wait_state["status"] == "waiting"
    assert len(wait_state["subjects"]["swarm_workers"]) == 72

    # Transitioning one worker to terminal immediately wakes the leader.
    put(workers_dir / "sw_010.json", {"id": "sw_010", "swarm_id": "swarm_1", "status": "succeeded"})
    woken = service.waiting_status()
    assert woken["status"] == "woken"
    assert any(
        ev["kind"] == "swarm_workers" and ev["id"] == "sw_010" for ev in woken["wake_events"]
    )

    # Director replan blocks check_director_swarm() and director_status() enriches swarm actions.
    director_dir = service.root / "director"
    director_dir.mkdir(exist_ok=True)
    put(
        director_dir / "director_01.json",
        {
            "id": "director_01",
            "decision": "replan",
            "created_at": time.time(),
            "rationale": "Switch discretization before more parallel runs.",
            "swarm_control_actions": [
                {"worker_id": "sw_010", "status": "stopped"},
                {"worker_id": "sw_missing", "status": "stop_failed", "error": "gone"},
            ],
        },
    )
    with pytest.raises(ValueError, match="Director requested a replan"):
        service.check_director_swarm()
    decisions = service.director_status()
    actions = decisions[0]["swarm_control_actions"]
    assert actions[0]["status"] == "stopped" and actions[0]["worker_status"] == "succeeded"
    assert actions[1]["status"] == "stop_failed"


def test_finalize_report_drains_swarms_and_helpers_before_draft_report(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sup = _make_supervisor(tmp_path)
    (sup.service.work / "RESULTS.md").write_text("Bounded scientific findings.")
    events: list[str] = []

    orig_stop_dir = sup.stop_background_director

    def spy_stop_dir() -> None:
        events.append("stop_director")
        orig_stop_dir()

    def spy_stop_swarms(reason: str = "Research supervisor stopped", **kw: object) -> None:
        events.append(f"stop_swarms:{reason}")

    def spy_stop_helpers() -> None:
        events.append("stop_helpers")

    def spy_draft(prompt: str, seconds: float) -> None:
        events.append("draft_report")

    def spy_assess(seconds: float) -> object:
        events.append("assess_report")
        return argparse.Namespace(decision="accepted")

    monkeypatch.setattr(sup, "stop_background_director", spy_stop_dir)
    monkeypatch.setattr(sup, "stop_swarms", spy_stop_swarms)
    monkeypatch.setattr(sup, "stop_helpers", spy_stop_helpers)
    monkeypatch.setattr(sup, "_draft_report", spy_draft)
    monkeypatch.setattr(sup, "_assess_report", spy_assess)

    sup.finalize_report()
    assert events[:5] == [
        "stop_director",
        "stop_swarms:Protected report time",
        "stop_helpers",
        "draft_report",
        "assess_report",
    ]


@pytest.mark.parametrize(
    ("kind", "active_status"),
    [
        ("swarm_workers", "running"),
        ("swarm_workers", "waiting_deps"),
        ("helper_tasks", "queued"),
    ],
)
def test_close_campaign_blocks_pending_swarm_and_helper_workers(
    tmp_path: Path, kind: str, active_status: str
) -> None:
    service = ResearchService.create(
        tmp_path / "study",
        "Original physical conjecture under study",
        wall_seconds=600,
        report_reserve_seconds=200,
    )
    manifest = json.loads((service.root / "research.json").read_text())
    manifest["director_policy"] = {
        "enabled": True,
        "interval_seconds": 300,
        "review_seconds": None,
        "unchanged_review_seconds": 900,
    }
    put(service.root / "research.json", manifest)
    service = ResearchService(service.root)
    (service.work / "RESULTS.md").write_text("Unresolved findings with concrete next test.")
    report = service.assess_report()
    report.update(
        status="resolved",
        assessment={"decision": "accepted", "summary": "Clear unresolved summary.", "issues": []},
    )
    put(service.root / "report_requests" / f"{report['id']}.json", report)
    director_dir = service.root / "director"
    director_dir.mkdir(exist_ok=True)
    put(
        director_dir / "director_finish.json",
        {
            "id": "director_finish",
            "decision": "finish",
            "closeout_report": report["id"],
            "created_at": time.time(),
            "rationale": "All affordable work is done and summarized in the accepted report.",
        },
    )

    folder = service.root / kind
    folder.mkdir(exist_ok=True)
    rec_path = folder / "item_001.json"
    put(rec_path, {"id": "item_001", "status": active_status})
    with pytest.raises(ValueError, match=f"Cannot finish with pending {kind}"):
        service.close_campaign(
            report["id"],
            reason="All affordable experiments completed and accepted.",
            director_decision="director_finish",
        )

    put(rec_path, {"id": "item_001", "status": "succeeded"})
    closed = service.close_campaign(
        report["id"],
        reason="All affordable experiments completed and accepted.",
        director_decision="director_finish",
    )
    assert closed["status"] == "closed"


def test_completion_report_usage_rollup_storage_and_stall_integrity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sup = _make_supervisor(tmp_path, report_reserve_seconds=None)
    service = sup.service

    # Artifact storage counts swarms/ and swarm_results/ bytes.
    before_bytes = service.artifact_storage()["used_bytes"]
    swarm_blob = service.root / "swarms" / "swarm_1" / "blob.bin"
    result_blob = service.root / "swarm_results" / "swarm_1" / "sw_1" / "out.bin"
    swarm_blob.parent.mkdir(parents=True, exist_ok=True)
    result_blob.parent.mkdir(parents=True, exist_ok=True)
    swarm_blob.write_bytes(b"x" * 1000)
    result_blob.write_bytes(b"y" * 2000)
    assert service.artifact_storage()["used_bytes"] == before_bytes + 3000

    # durable_signature ignores non-succeeded swarm workers and updates on verified succeeded.
    sig_base = durable_signature(service)
    workers_dir = service.root / "swarm_workers"
    workers_dir.mkdir(exist_ok=True)
    for status in ("queued", "running", "failed", "cancelled"):
        put(
            workers_dir / "sw_a.json",
            {"id": "sw_a", "name": "worker-a", "swarm_id": "swarm_1", "status": status},
        )
        assert durable_signature(service) == sig_base
    put(
        workers_dir / "sw_a.json",
        {
            "id": "sw_a",
            "name": "worker-a",
            "swarm_id": "swarm_1",
            "status": "succeeded",
            "deliverables": [{"name": "out.json", "sha256": "abc123"}],
        },
    )
    assert durable_signature(service) != sig_base

    # observe_turn classifies swarm_status/swarm_read_board as polling, swarm_spawn as write.
    poll_dir = sup.directory / "turn-poll"
    poll_dir.mkdir(exist_ok=True)
    (poll_dir / "response.json").write_text(
        json.dumps(
            {
                "type": "item.completed",
                "item": {
                    "type": "command_execution",
                    "command": "python -c 'from lab import lab; lab.swarm_status()'",
                    "exit_code": 0,
                },
            }
        )
        + "\n"
    )
    sup.observe_turn(poll_dir, durable_signature(service))
    assert sup.state["no_progress_streak"] == 1
    write_dir = sup.directory / "turn-write"
    write_dir.mkdir(exist_ok=True)
    (write_dir / "response.json").write_text(
        json.dumps(
            {
                "type": "item.completed",
                "item": {
                    "type": "command_execution",
                    "command": "python -c 'from lab import lab; lab.swarm_spawn([])'",
                    "exit_code": 0,
                },
            }
        )
        + "\n"
    )
    sup.observe_turn(write_dir, durable_signature(service))
    assert sup.state["no_progress_streak"] == 0

    # On completion, stop_swarms drains usage into state BEFORE write_report() publishes report.
    order: list[str] = []

    def fake_stop_swarms(reason: str = "stopped", **kw: object) -> None:
        order.append("stop_swarms")
        sup.state.setdefault("usage_by_thread", {})["sw_a:thread_1"] = {
            "input_tokens": 1200,
            "output_tokens": 300,
        }
        sup.state.setdefault("usage_roles_by_thread", {})["sw_a:thread_1"] = "swarm_worker"
        sup.state.setdefault("usage_unreported_threads", {})["sw_b:t2"] = "swarm_worker"
        sup.state["usage_unidentified_calls"] = 1

    monkeypatch.setattr(sup, "process_methods", lambda: None)
    monkeypatch.setattr(sup, "process_reviews", lambda: None)
    monkeypatch.setattr(sup, "stop_swarms", fake_stop_swarms)
    monkeypatch.setattr(sup, "stop_helpers", lambda: order.append("stop_helpers"))
    monkeypatch.setattr(sup.service, "cancel_active", lambda **kw: None)
    orig_status = sup.service.status
    monkeypatch.setattr(
        sup.service,
        "status",
        lambda *, compact=False: orig_status(compact=compact) | {"completed": True},
    )
    assert sup.run() == 0
    assert order[:2] == ["stop_swarms", "stop_helpers"]
    published = json.loads((service.root / "research_report.json").read_text())
    supervision = published["supervision"]
    assert supervision["usage_roles_by_thread"]["sw_a:thread_1"] == "swarm_worker"
    assert supervision["usage_unreported_threads"]["sw_b:t2"] == "swarm_worker"
    assert supervision["usage_unidentified_calls"] == 1


def test_concurrency_stress_brief_waiting_journal_navigation_and_atomic_json(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sup = _make_supervisor(tmp_path)
    service = sup.service
    results_md = service.work / "RESULTS.md"
    results_md.write_text("Immutable leader findings report.\n")
    original_results = results_md.read_bytes()

    monkeypatch.setattr(service, "_spawn_experiment", lambda record: None)
    exp = service.run("calc.py", outputs=["out.json"], stage="exploration")
    service.wait("Wait during stress test", experiments=[exp["id"]])
    state = dict(sup.state, status="running")
    snapshot = service.status(compact=True)
    shared_json = service.root / "shared_atomic.json"

    def hammer(worker_idx: int) -> None:
        svc = ResearchService(service.root)
        for step in range(15):
            kind = (worker_idx + step) % 6
            if kind == 0:
                svc.write_brief()
            elif kind == 1:
                svc.waiting_status()
            elif kind == 2:
                svc.wake_worker(f"wake-{worker_idx}-{step}")
            elif kind == 3:
                sync_journal(svc)
            elif kind == 4:
                _write_navigation(svc, state, snapshot)
            else:
                atomic_json(shared_json, {"worker": worker_idx, "step": step})
                svc.reconcile_report_assessments()

    with concurrent.futures.ThreadPoolExecutor(max_workers=12) as pool:
        futures = [pool.submit(hammer, i) for i in range(12)]
        for fut in futures:
            fut.result()

    # Verify zero corruption, valid outputs, no leftover temp files, and untouched RESULTS.md.
    assert results_md.read_bytes() == original_results
    assert json.loads((service.root / "research_brief.json").read_text())["hypothesis"]
    assert "Current research brief" in (service.work / "RESEARCH_BRIEF.md").read_text()
    assert json.loads(shared_json.read_text())["worker"] in range(12)
    assert "Study results" in (service.root / "RESULTS_INDEX.md").read_text()
    assert "Evidence ledger" in (service.root / "STUDY_LEDGER.md").read_text()
    assert exp["id"] in (service.root / "experiments.tsv").read_text()
    assert json.loads((service.root / "worker_wait.json").read_text())["status"] == "woken"
    assert not list(service.root.glob(".*.tmp"))
    assert not list(service.work.glob(".*.tmp"))

    # Direct write_report sanity check for supervision usage rollup keys.
    rep = write_report(
        service,
        state
        | {
            "usage_roles_by_thread": {"sw_1:t1": "swarm_worker"},
            "usage_unreported_threads": {"sw_2:t2": "swarm_worker"},
            "usage_unidentified_calls": 2,
        },
    )
    assert rep["supervision"]["usage_roles_by_thread"] == {"sw_1:t1": "swarm_worker"}
    assert rep["supervision"]["usage_unreported_threads"] == {"sw_2:t2": "swarm_worker"}
    assert rep["supervision"]["usage_unidentified_calls"] == 2


def test_worker_source_root_error_and_wait_swarm_id_expansion(tmp_path: Path) -> None:
    sup = _make_supervisor(tmp_path)
    service = sup.service

    guide = (service.work / "RESEARCH_GUIDE.md").read_text(encoding="utf-8")
    assert "do NOT list `HELPER_RESULT.json` or `inputs/...`" in guide
    assert "accepts `sw_*` or `swarm_*` IDs and wakes as soon as any" in guide

    # _source with source_root emits a worker-workspace error, not "research directory".
    worker_ws = service.root / "swarms" / "swarm_demo" / "workers" / "sw_demo" / "workspace"
    worker_ws.mkdir(parents=True, exist_ok=True)
    with pytest.raises(ValueError) as worker_err:
        service._source("/abs/script.py", source_root=worker_ws)
    assert "worker workspace" in str(worker_err.value)
    assert "research directory" not in str(worker_err.value)
    with pytest.raises(ValueError, match="research directory"):
        service._source("/abs/script.py")

    # lab.wait(swarm_workers=[swarm_id]) expands swarm_* to its member sw_* IDs.
    spawned = service.swarm_spawn(
        [_sample_member("worker-1"), _sample_member("worker-2")],
        title="Expand wait test",
    )
    swarm_id = spawned["id"]
    member_ids = [m["id"] for m in spawned["members"]]

    wait_state = service.wait("Await full swarm via swarm ID", swarm_workers=[swarm_id])
    assert wait_state["status"] == "waiting"
    assert wait_state["subjects"]["swarm_workers"] == member_ids

    dedup_state = service.wait(
        "Await swarm ID plus explicit member", swarm_workers=[swarm_id, member_ids[0]]
    )
    assert dedup_state["subjects"]["swarm_workers"] == member_ids

    # Settling one member immediately wakes the leader.
    first = service._read("swarm_workers", member_ids[0])
    first["status"] = "succeeded"
    put(service.root / "swarm_workers" / f"{member_ids[0]}.json", first)
    woken = service.waiting_status()
    assert woken["status"] == "woken"
    assert any(ev["id"] == member_ids[0] for ev in woken["wake_events"])

    # Unknown swarm/worker IDs raise ValueError (never raw FileNotFoundError).
    for unknown in ("swarm_does_not_exist", "sw_does_not_exist", "../escape"):
        with pytest.raises(ValueError, match="Unknown swarm worker or swarm ID"):
            service.wait("Await unknown swarm item", swarm_workers=[unknown])
