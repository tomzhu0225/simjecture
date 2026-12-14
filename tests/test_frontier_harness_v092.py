"""Regression & unit tests for v0.9.2 evidence-gated frontier harness improvements."""

from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

import pytest

from conjecture_solver.research_prompts import generate_lab_client_source
from conjecture_solver.research_service import ResearchService, put
from conjecture_solver.research_supervisor import ResearchSupervisor


def _make_sup(
    tmp_path: Path,
    *,
    wall_seconds: float = 1200.0,
    completion_policy: str = "repair",
    report_reserve_seconds: float | None = 300.0,
    director_enabled: bool = True,
) -> tuple[ResearchService, ResearchSupervisor]:
    svc = ResearchService.create(
        tmp_path / "study",
        "The starter solver satisfies all physics requirements.",
        wall_seconds=wall_seconds,
        completion_policy=completion_policy,
        report_reserve_seconds=report_reserve_seconds,
        capabilities=None,
    )
    inst = tmp_path / "instructions.txt"
    inst.write_text("Verify and repair the solver.")
    sup = ResearchSupervisor(
        argparse.Namespace(
            campaign=svc.root,
            state_dir=svc.root / "supervisor",
            instructions_file=inst,
            backend="agy",
            model="gemini-4-neon-medium",
            judge_model="gemini-4-neon-medium",
            wall_seconds=wall_seconds,
            turn_seconds=600,
            director_enabled=director_enabled,
        )
    )
    return sup.service, sup


def _agy_verdict_stream(payload: dict) -> str:
    return (
        json.dumps(
            {
                "event": "result",
                "result": {
                    "conversation_id": "conv-judge-1",
                    "status": "SUCCESS",
                    "response": json.dumps(payload),
                    "usage": {"input_tokens": 100, "output_tokens": 20},
                },
            }
        )
        + "\n"
    )


def test_lab_run_wait_true_returns_completed_receipt_synchronously(tmp_path: Path, monkeypatch):
    import threading

    svc = ResearchService.create(tmp_path / "study", "Sync wait test", wall_seconds=120)
    (svc.work / "quick.py").write_text("import json\nopen('out.json','w').write('{\"ok\":1}')\n")

    def fake_spawn(record):
        def _finish():
            time.sleep(0.05)
            rec = dict(record, status="succeeded", finished_at=time.time())
            put(svc.root / "experiments" / (record["id"] + ".json"), rec)

        threading.Thread(target=_finish, daemon=True).start()

    monkeypatch.setattr(svc, "_spawn_experiment", fake_spawn)
    res = svc.run("quick.py", outputs=["out.json"], timeout=30, wait=True)
    assert res["status"] == "succeeded"
    # Replaying the same identity with wait=True also returns the settled receipt cleanly.
    replayed = svc.run("quick.py", outputs=["out.json"], timeout=30, wait=True)
    assert replayed["id"] == res["id"] and replayed["status"] == "succeeded"

    before_exps = {p.name for p in (svc.root / "experiments").glob("*.json")}
    for bad_timeout in (0, -5, True, False, float("nan")):
        with pytest.raises(ValueError, match="wait_timeout"):
            svc.run(
                "quick.py",
                outputs=["out.json"],
                timeout=30,
                key=f"bad-{bad_timeout!r}",
                wait=True,
                wait_timeout=bad_timeout,
            )
    after_exps = {p.name for p in (svc.root / "experiments").glob("*.json")}
    assert after_exps == before_exps, "Invalid wait_timeout must not spawn or record experiments"


def _fake_succeeded_exp(svc: ResearchService, source: str, inputs: list[str], key: str) -> str:
    exp = svc.run(source, inputs=inputs, outputs=["out.json"], timeout=30, key=key)
    ws = svc.root / "experiments" / exp["id"] / "workspace"
    out_file = ws / "out.json"
    out_file.write_text('{"ok": true}\n')
    from conjecture_solver.research_storage import sha

    exp.update(
        status="succeeded",
        finished_at=time.time(),
        artifacts={"out.json": {"sha256": sha(out_file), "bytes": out_file.stat().st_size}},
    )
    put(svc.root / "experiments" / (exp["id"] + ".json"), exp)
    return exp["id"]


def test_review_packet_deduplicates_identical_sources_across_experiments(
    tmp_path: Path, monkeypatch
):
    svc = ResearchService.create(tmp_path / "study", "Dedup test", wall_seconds=300)
    monkeypatch.setattr(svc, "_spawn_experiment", lambda r: None)
    (svc.work / "shared_solver.py").write_text("# solver\n" + "x = 1\n" * 60)
    (svc.work / "runner.py").write_text("import shared_solver\n")
    e1 = _fake_succeeded_exp(svc, "runner.py", ["shared_solver.py"], "case1")
    e2 = _fake_succeeded_exp(svc, "runner.py", ["shared_solver.py"], "case2")
    e3 = _fake_succeeded_exp(svc, "runner.py", ["shared_solver.py"], "case3")

    packet = svc.packet(
        {
            "experiments": [e1, e2, e3],
            "conclusion": "All three cases share the solver.",
            "claim": "root",
            "disposition": "falsified",
        }
    )
    s1 = packet["experiments"][0]["sources"]["shared_solver.py"]
    s2 = packet["experiments"][1]["sources"]["shared_solver.py"]
    s3 = packet["experiments"][2]["sources"]["shared_solver.py"]
    assert "# solver" in s1
    assert s2.startswith(f"[identical to {e1}:shared_solver.py sha256=")
    assert s3.startswith(f"[identical to {e1}:shared_solver.py sha256=")
    # Binding SHA-256 hashes remain fully preserved for every experiment.
    h1 = packet["experiments"][0]["record"]["binding"]["inputs"]["shared_solver.py"]
    assert packet["experiments"][1]["record"]["binding"]["inputs"]["shared_solver.py"] == h1
    assert packet["experiments"][2]["record"]["binding"]["inputs"]["shared_solver.py"] == h1


def test_repair_policy_allows_single_turn_falsify_and_repair_without_midturn_sigterm(
    tmp_path: Path, monkeypatch
):
    svc, sup = _make_sup(tmp_path / "rep", completion_policy="repair")
    monkeypatch.setattr(svc, "_spawn_experiment", lambda r: None)
    (svc.work / "calc.py").write_text("print('falsify')\n")
    e1 = _fake_succeeded_exp(svc, "calc.py", [], "baseline")
    svc.review([e1], "Starter failed conservation.", claim="root", disposition="falsified")
    # Under completion_policy="repair", root falsification alone must NOT SIGTERM mid-repair.
    assert not sup.worker_checkpoint_requested()

    # Once a repair commitment + supported review is also queued, checkpoint triggers immediately.
    commit = svc.commit(
        "Repaired conservative solver passes all gates.",
        source="calc.py",
        cases=[[]],
        acceptance="err < 1e-10",
        rationale="Conservative exchange",
    )
    e2 = svc.run("calc.py", outputs=["out.json"], timeout=30, commitment=commit["id"])
    ws = svc.root / "experiments" / e2["id"] / "workspace"
    (ws / "out.json").write_text('{"ok": true}\n')
    from conjecture_solver.research_storage import sha

    e2.update(
        status="succeeded",
        finished_at=time.time(),
        artifacts={"out.json": {"sha256": sha(ws / "out.json"), "bytes": 13}},
    )
    put(svc.root / "experiments" / (e2["id"] + ".json"), e2)
    svc.review(
        [e2["id"]],
        "Repaired solver verified.",
        claim=commit["id"],
        disposition="supported",
        challenge={"strategy": "adversarial", "experiments": [e2["id"]], "outcome": "passed"},
    )
    assert sup.worker_checkpoint_requested()

    # Under completion_policy="answer", root falsification IS terminal and checkpoints immediately.
    svc_ans, sup_ans = _make_sup(tmp_path / "ans", completion_policy="answer")
    monkeypatch.setattr(svc_ans, "_spawn_experiment", lambda r: None)
    (svc_ans.work / "calc.py").write_text("print('falsify')\n")
    ea = _fake_succeeded_exp(svc_ans, "calc.py", [], "baseline")
    svc_ans.review([ea], "Starter failed.", claim="root", disposition="falsified")
    assert sup_ans.worker_checkpoint_requested()


def test_launch_deadline_expiry_in_process_reviews_does_not_double_fail(
    tmp_path: Path, monkeypatch
):
    svc, sup = _make_sup(tmp_path)
    monkeypatch.setattr(svc, "_spawn_experiment", lambda r: None)
    (svc.work / "calc.py").write_text("print('x')\n")
    e1 = _fake_succeeded_exp(svc, "calc.py", [], "k1")
    rev = svc.review([e1], "Falsified starter.", claim="root", disposition="falsified")
    launches = []

    def fake_launch(directory, prompt, judge=False, director=False):
        launches.append(directory.name)
        # Simulate judge hitting launch_deadline cleanly on attempt 0.
        sup.launch_deadline = time.time() - 1.0
        return 124

    monkeypatch.setattr(sup, "launch", fake_launch)
    sup._finalizing = True
    sup.launch_deadline = time.time() + 10.0
    sup.process_reviews()
    # Must return cleanly after attempt 0 instead of launching attempt 1 with 0s left!
    assert len(launches) == 1
    assert svc.review_status(rev["id"])["status"] == "queued"


def test_finalize_report_settles_queued_claim_first_and_skips_draft_when_completed(
    tmp_path: Path, monkeypatch
):
    svc, sup = _make_sup(tmp_path, completion_policy="answer")
    monkeypatch.setattr(svc, "_spawn_experiment", lambda r: None)
    (svc.work / "calc.py").write_text("print('x')\n")
    e1 = _fake_succeeded_exp(svc, "calc.py", [], "k1")
    svc.review([e1], "Falsified starter.", claim="root", disposition="falsified")
    (svc.work / "RESULTS.md").write_text("# Results\nStarter falsified by " + e1 + ".\n")

    seen: list[str] = []

    def fake_launch(directory, prompt, judge=False, director=False):
        seen.append(directory.name)
        assert judge, f"Expected no redundant worker draft, got {directory.name}"
        if directory.name.startswith("judge-review_"):
            verdict = {
                "claim_id": "root",
                "decision": "approved",
                "disposition": "falsified",
                "rationale": "Counterexample verified against immutable experiment receipt.",
                "evidence_gaps": [],
                "next_test": None,
            }
        else:
            verdict = {
                "decision": "accepted",
                "summary": "Clear, accurate report reflecting falsified claim.",
                "issues": [],
            }
        (directory / "response.json").write_text(_agy_verdict_stream(verdict))
        return 0

    monkeypatch.setattr(sup, "launch", fake_launch)
    sup.finalize_report()
    assert len(seen) == 2
    assert seen[0].startswith("judge-review_")
    assert seen[1].startswith("judge-report-")
    assert svc.status()["completed"] is True
    assert svc.status()["finalization"]["report_status"] == "reviewed"


def test_journal_summary_skips_under_60s_allowance_and_raises_turn_cap(
    tmp_path: Path, monkeypatch
):
    # 1200s study -> 0.03 * 1200 = 36s allowance (< 60s) -> deterministic facts only, 0 LLM calls.
    svc12, sup12 = _make_sup(tmp_path / "s1200", wall_seconds=1200.0)
    monkeypatch.setattr(svc12, "_spawn_experiment", lambda r: None)
    (svc12.work / "calc.py").write_text("print('x')\n")
    for k in ("a", "b", "c"):
        _fake_succeeded_exp(svc12, "calc.py", [], k)
    monkeypatch.setattr(
        sup12, "launch", lambda *a, **k: pytest.fail("Must not launch doomed 36s journal summary")
    )
    sup12.maintain_journal()

    # 3600s study -> 0.03*3600 = 108s allowance (>= 60s) -> launches with >=100s cap.
    svc36, sup36 = _make_sup(tmp_path / "s3600", wall_seconds=3600.0)
    monkeypatch.setattr(svc36, "_spawn_experiment", lambda r: None)
    (svc36.work / "calc.py").write_text("print('x')\n")
    ids = [_fake_succeeded_exp(svc36, "calc.py", [], k) for k in ("a", "b", "c")]
    observed_limits: list[float] = []

    def fake_launch(directory, prompt, judge=False, director=False):
        observed_limits.append(float(sup36.args.turn_seconds))
        (directory / "response.json").write_text(
            _agy_verdict_stream(
                {
                    "notes": [
                        {
                            "kind": "observation",
                            "statement": "Three runs completed.",
                            "experiments": [ids[0]],
                        }
                    ]
                }
            )
        )
        return 0

    monkeypatch.setattr(sup36, "launch", fake_launch)
    sup36.maintain_journal()
    assert len(observed_limits) == 1 and observed_limits[0] >= 100.0


def test_background_director_defers_healthy_active_worker_and_fires_on_failure(
    tmp_path: Path, monkeypatch
):
    svc, sup = _make_sup(tmp_path, wall_seconds=2700.0, director_enabled=True)
    turn_dir = sup.directory / "turn-00001"
    turn_dir.mkdir(parents=True)
    # Active AGY worker trace with real tool usage.
    (turn_dir / "response.json").write_text(
        json.dumps(
            {
                "event": "step_update",
                "step_update": {
                    "step_type": "tool",
                    "state": "DONE",
                    "tool_name": "run_command",
                    "tool_info": {"name": "run_command"},
                },
            }
        )
        + "\n"
    )
    called: list[bool] = []
    monkeypatch.setattr(sup, "run_director", lambda **kw: called.append(True) or True)
    sup.state["started_at"] = time.time() - 350.0  # 350s elapsed (< 600s healthy first-turn gate)
    sup.state["no_progress_streak"] = 0
    sup._next_live_director_check = 0
    sup.supervise_worker(turn_dir)
    assert not called, "Healthy active Turn 1 should defer past 300s up to 600s"

    # Once a failed experiment exists, healthy deferral stops and director triggers at >300s.
    put(
        svc.root / "experiments" / "exp_failed.json",
        {"id": "exp_failed", "status": "failed", "created_at": time.time()},
    )
    sup._next_live_director_check = 0
    sup.supervise_worker(turn_dir)
    assert called == [True]


def test_generated_lab_client_in_process_fast_and_blocks_private_args(tmp_path: Path):
    svc = ResearchService.create(tmp_path / "study", "In-process lab client test", wall_seconds=120)
    lab_path = svc.work / "lab.py"
    lab_path.write_text(generate_lab_client_source(svc.root))
    ns: dict = {}
    exec(compile(lab_path.read_text(), str(lab_path), "exec"), ns)
    client = ns["lab"]
    status1 = client.status()
    assert status1["hypothesis"] == "In-process lab client test"
    assert client._inproc is not None and not client._inproc_failed

    t0 = time.perf_counter()
    for _ in range(10):
        client.status()
    elapsed = time.perf_counter() - t0
    assert elapsed < 0.5, f"In-process lab.status() too slow: {elapsed:.3f}s for 10 calls"

    with pytest.raises(RuntimeError, match="public parameter"):
        client._call("status", _private=1)


def test_review_work_supports_external_cli_without_api_endpoint(tmp_path: Path, monkeypatch):
    from conjecture_solver.web.workspace import Workspace

    workspace = Workspace(tmp_path / ".workspace")
    project = workspace.create({"name": "AGY CLI audit"})
    project_dir = workspace.directory(project["id"])
    (project_dir / "files/result.json").write_text('{"error": 1e-12}\n')
    monkeypatch.setattr(
        workspace,
        "project_connection",
        lambda _: {"backend": "agy", "model": "gemini-4-neon-medium"},
    )
    monkeypatch.setattr("conjecture_solver.web.micro_study.shutil.which", lambda exe: "/bin/agy")

    captured: dict = {}

    def fake_ext_review(prompt, review_dir, config, *, model, wall_seconds=180.0):
        captured["model"] = model
        captured["backend"] = config["backend"]
        captured["review_dir"] = review_dir
        assert "result.json" in prompt
        return {
            "status": "accepted",
            "summary": "Verified frozen result.json on external AGY reviewer.",
            "missing_controls": [],
            "unverified_assumptions": [],
        }

    monkeypatch.setattr(
        "conjecture_solver.web.micro_study._run_external_cli_review", fake_ext_review
    )
    res = workspace.review_work(
        project["id"],
        {"claim": "Residual error is below 1e-11.", "evidence_files": ["result.json"]},
    )
    assert res["status"] == "accepted"
    assert captured["backend"] == "agy" and captured["model"] == "gemini-4-neon-medium"
    assert (project_dir / "files" / res["report_file"]).is_file()


def test_agy_oversized_prompt_uses_task_file_pointer_avoiding_errno7(tmp_path: Path):
    from conjecture_solver.supervisor_launch import _build_launch_command

    svc, sup = _make_sup(tmp_path)
    turn_dir = sup.directory / "judge-big"
    turn_dir.mkdir(parents=True)
    huge_prompt = "A" * 140_000
    (turn_dir / "task.txt").write_text(huge_prompt)

    cmd, on_stdin = _build_launch_command(
        sup,
        turn_dir,
        turn_dir,
        huge_prompt,
        backend="agy",
        executable="agy",
        provider_config=None,
        model="gemini-4-neon-medium",
        effort=None,
        remaining=600.0,
        judge=True,
    )
    assert not on_stdin
    print_idx = cmd.index("--print")
    assert len(cmd[print_idx + 1].encode("utf-8")) < 1024
    assert str(turn_dir / "task.txt") in cmd[print_idx + 1]
    assert "--add-dir" in cmd


def test_completed_study_skips_duplicate_report_request_before_finalization(
    tmp_path: Path, monkeypatch
):
    svc, sup = _make_sup(tmp_path, completion_policy="answer")
    monkeypatch.setattr(svc, "_spawn_experiment", lambda r: None)
    (svc.work / "calc.py").write_text("print('x')\n")
    e1 = _fake_succeeded_exp(svc, "calc.py", [], "k1")
    svc.review([e1], "Falsified starter.", claim="root", disposition="falsified")
    (svc.work / "RESULTS.md").write_text("# Results\nStarter falsified by " + e1 + ".\n")
    rep_req = svc.assess_report("RESULTS.md")

    judge_dirs: list[str] = []

    def fake_launch(directory, prompt, judge=False, director=False):
        judge_dirs.append(directory.name)
        assert judge
        if directory.name.startswith("judge-review_"):
            verdict = {
                "claim_id": "root",
                "decision": "approved",
                "disposition": "falsified",
                "rationale": "Counterexample verified against immutable experiment receipt.",
                "evidence_gaps": [],
                "next_test": None,
            }
        else:
            verdict = {
                "decision": "accepted",
                "summary": "Clear, accurate report matching settled claim verdict.",
                "issues": [],
            }
        (directory / "response.json").write_text(_agy_verdict_stream(verdict))
        return 0

    monkeypatch.setattr(sup, "launch", fake_launch)
    assert sup.run() == 0
    # Must invoke exactly 1 claim judge + 1 final report judge (NO duplicate report-request judge!)
    assert len(judge_dirs) == 2
    assert judge_dirs[0].startswith("judge-review_")
    assert judge_dirs[1].startswith("judge-report-")
    assert svc.report_assessment_status(rep_req["id"])["status"] == "resolved"


def test_agy_oversized_prompt_external_state_dir_and_structured_judge_readonly_tools(
    tmp_path: Path, monkeypatch
):
    from conjecture_solver.agent_supervisor import AgentSupervisor
    from conjecture_solver.supervisor_launch import _build_launch_command
    from conjecture_solver.supervisor_reviews import run_judge_case

    # 1. External --state-dir outside campaign root must still receive --add-dir for task.txt.
    campaign_dir = tmp_path / "campaign"
    ext_state = tmp_path / "external_state"
    campaign_dir.mkdir()
    sup = AgentSupervisor(
        argparse.Namespace(
            campaign=campaign_dir,
            state_dir=ext_state,
            backend="agy",
            model="gemini-4-neon-medium",
            judge_model="gemini-4-neon-medium",
            wall_seconds=300,
            turn_seconds=120,
            workflow="frontier",
        )
    )
    turn_dir = ext_state / "judge-ext"
    turn_dir.mkdir(parents=True)
    huge = "B" * 70_000
    (turn_dir / "task.txt").write_text(huge)
    cmd, _ = _build_launch_command(
        sup,
        turn_dir,
        turn_dir,
        huge,
        backend="agy",
        executable="agy",
        provider_config=None,
        model="gemini-4-neon-medium",
        effort=None,
        remaining=120.0,
        judge=True,
    )
    add_dirs = [cmd[i + 1] for i, tok in enumerate(cmd) if tok == "--add-dir"]
    assert str(turn_dir) in add_dirs

    # 2. Structured-mode AGY judge with >64 KB task.txt must allow read_file on task.txt.
    sup_s = AgentSupervisor(
        argparse.Namespace(
            campaign=campaign_dir,
            state_dir=tmp_path / "structured_state",
            backend="agy",
            model="gemini-4-neon-medium",
            judge_model="gemini-4-neon-medium",
            wall_seconds=300,
            turn_seconds=120,
            workflow="structured",
        )
    )
    verdict_obj = {
        "decision": "approved",
        "rationale": "Read oversized task.txt and verified all quantitative evidence checks.",
        "evidence_gaps": [],
    }
    stream = (
        json.dumps(
            {
                "event": "step_update",
                "step_update": {
                    "step_type": "tool",
                    "state": "DONE",
                    "tool_name": "read_file",
                    "tool_info": {"name": "read_file"},
                },
            }
        )
        + "\n"
        + _agy_verdict_stream(verdict_obj)
    )

    def fake_launch(directory, prompt, *, judge=False, director=False):
        (directory / "task.txt").write_text("C" * 70_000)
        (directory / "response.json").write_text(stream)
        return 0

    monkeypatch.setattr(sup_s, "launch", fake_launch)
    out_dir = sup_s.directory / "turn-s"
    out_dir.mkdir(parents=True)
    payload, _ = run_judge_case(sup_s, out_dir, {"big": "C" * 70_000}, {}, "contract")
    assert payload["decision"] == "approved"


def test_finalize_report_reuses_accepted_report_and_writes_assessment_json(
    tmp_path: Path, monkeypatch
):
    svc, sup = _make_sup(tmp_path, completion_policy="answer")
    monkeypatch.setattr(svc, "_spawn_experiment", lambda r: None)
    (svc.work / "calc.py").write_text("print('x')\n")
    e1 = _fake_succeeded_exp(svc, "calc.py", [], "k1")
    rev = svc.review([e1], "Falsified starter.", claim="root", disposition="falsified")
    pkt = svc.packet(svc.review_body(rev))
    from conjecture_solver.research_service import fingerprint

    svc.record_verdict(
        rev["id"],
        {
            "claim_id": "root",
            "decision": "approved",
            "disposition": "falsified",
            "rationale": "Counterexample verified against immutable experiment receipt.",
            "evidence_gaps": [],
            "next_test": None,
        },
        packet_sha256=fingerprint(pkt),
    )
    (svc.work / "RESULTS.md").write_text("# Results\nStarter falsified by " + e1 + ".\n")
    rep = svc.assess_report("RESULTS.md")
    rep.update(
        status="resolved",
        assessment={"decision": "accepted", "summary": "Verified accepted report.", "issues": []},
        resolved_at=time.time(),
    )
    put(svc.root / "report_requests" / (rep["id"] + ".json"), rep)

    monkeypatch.setattr(sup, "launch", lambda *a, **k: pytest.fail("Should reuse accepted report"))
    sup.finalize_report()
    fin = svc.status()["finalization"]
    assert fin["report_status"] == "reviewed"
    frozen_dir = (svc.root / fin["report"]).parent
    assert (frozen_dir / "assessment.json").is_file()
    saved = json.loads((frozen_dir / "assessment.json").read_text())
    assert saved["decision"] == "accepted"


def test_generated_lab_client_rejects_private_or_nonstring_operations(tmp_path: Path):
    svc = ResearchService.create(tmp_path / "study", "Private op guard test", wall_seconds=120)
    lab_path = svc.work / "lab.py"
    lab_path.write_text(generate_lab_client_source(svc.root))
    ns: dict = {}
    exec(compile(lab_path.read_text(), str(lab_path), "exec"), ns)
    client = ns["lab"]
    with pytest.raises(RuntimeError, match="public method"):
        client._call("_service")
    with pytest.raises(RuntimeError, match="public method"):
        client._call(123)


def test_run_external_cli_review_direct_subprocess_roundtrip(tmp_path: Path, monkeypatch):
    import sys

    from conjecture_solver.web.micro_study import _run_external_cli_review

    fake_cli = tmp_path / "fake-agy"
    verdict = {
        "status": "accepted",
        "summary": "Direct subprocess external CLI reviewer verified frozen evidence.",
        "missing_controls": [],
        "unverified_assumptions": [],
    }
    fake_cli.write_text(
        f"#!{sys.executable}\n"
        "import json\n"
        f"print(json.dumps({{'event':'result','result':{{'conversation_id':'ext-1',"
        f"'status':'SUCCESS','response':json.dumps({verdict!r}),"
        f"'usage':{{'input_tokens':50,'output_tokens':20}}}}}}), flush=True)\n"
    )
    fake_cli.chmod(0o755)
    monkeypatch.setattr("conjecture_solver.web.micro_study.shutil.which", lambda _: str(fake_cli))
    review_dir = tmp_path / "rev-001"
    review_dir.mkdir()
    parsed = _run_external_cli_review(
        "Audit the frozen evidence.",
        review_dir,
        {"backend": "agy", "executable": str(fake_cli), "model": "gemini-4-neon-medium"},
        model="gemini-4-neon-medium",
        wall_seconds=30.0,
    )
    assert parsed["status"] == "accepted"
    assert "Direct subprocess" in parsed["summary"]
