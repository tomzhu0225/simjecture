"""Comprehensive tests for D1, D2, and D3 autonomous study harness unhobbling upgrades."""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any

import pytest

from conjecture_solver.autonomous_flags import (
    consolidated_eval_enabled,
    lean_autonomous_enabled,
    lean_autonomous_safe_enabled,
    unhobble_core_enabled,
    unhobble_core_safe_enabled,
)
from conjecture_solver.consolidated_evaluator import (
    ConsolidatedVerdict,
    build_consolidated_packet,
    consolidated_evaluator_prompt,
)
from conjecture_solver.provenance_audit import audit_study_provenance
from conjecture_solver.report_state import (
    build_finalization_draft_prompt,
    build_report_review_prompt,
    default_report_reserve,
)
from conjecture_solver.research_development import development_guidance
from conjecture_solver.research_lab import Lab
from conjecture_solver.research_oversight import durable_signature
from conjecture_solver.research_prompts import research_review_prompt
from conjecture_solver.research_service import ResearchService, put
from conjecture_solver.research_storage import sha
from conjecture_solver.research_supervisor import ResearchSupervisor
from conjecture_solver.review_assets import packet_view
from conjecture_solver.study_contract import prepare_study_launch
from conjecture_solver.supervisor_io import extract_judge_json_object, parse_judge_stream


def _agy_stream(text: str, *, conv_id: str = "conv-1", tool_name: str | None = None) -> str:
    lines: list[str] = []
    if tool_name is not None:
        lines.append(
            json.dumps(
                {
                    "event": "step_update",
                    "step_update": {"step_type": "tool", "tool_name": tool_name, "state": "DONE"},
                }
            )
        )
    lines.append(
        json.dumps(
            {
                "event": "result",
                "result": {
                    "conversation_id": conv_id,
                    "status": "SUCCESS",
                    "response": text,
                    "usage": {"input_tokens": 100, "output_tokens": 20},
                },
            }
        )
    )
    return "\n".join(lines) + "\n"


def _make_study(
    tmp_path: Path,
    *,
    name: str = "study",
    wall_seconds: float = 1800.0,
    report_reserve_seconds: float | None = None,
    swarm_enabled: bool = False,
    director_enabled: bool = False,
    allow_solver_development: bool = False,
    backend: str = "agy",
) -> tuple[ResearchService, ResearchSupervisor]:
    svc = ResearchService.create(
        tmp_path / name,
        "The baseline solver preserves conservation to 1e-10.",
        wall_seconds=wall_seconds,
        report_reserve_seconds=report_reserve_seconds,
        swarm_enabled=swarm_enabled,
        allow_solver_development=allow_solver_development,
        execution_backend="process-cooperative",
    )
    inst = tmp_path / f"{name}_inst.txt"
    inst.write_text("Verify conservation and report findings in RESULTS.md.")
    sup = ResearchSupervisor(
        argparse.Namespace(
            campaign=svc.root,
            state_dir=svc.root / "supervisor",
            instructions_file=inst,
            backend=backend,
            executable=sys.executable,
            model="gemini-4-neon-medium",
            judge_model="gemini-4-neon-medium",
            wall_seconds=wall_seconds,
            turn_seconds=600.0,
            director_enabled=director_enabled,
        )
    )
    return svc, sup


def test_autonomous_flags_default_on_and_independently_toggleable(monkeypatch):
    for var in (
        "SIMJECTURE_UNHOBBLE_CORE",
        "SIMJECTURE_CONSOLIDATED_EVAL",
        "SIMJECTURE_LEAN_AUTONOMOUS",
        "SIMJECTURE_STUDY_PROFILE",
    ):
        monkeypatch.delenv(var, raising=False)
    # Safe defaults are ON without env vars; full breaking-contract flags require =1 or frontier.
    assert unhobble_core_safe_enabled() is True
    assert lean_autonomous_safe_enabled() is True
    assert unhobble_core_enabled() is False
    assert consolidated_eval_enabled() is False
    assert lean_autonomous_enabled() is False

    # --profile frontier activates all three cleanly via manifest or env!
    frontier = {"harness_profile": "frontier"}
    assert unhobble_core_enabled(frontier) is True
    assert consolidated_eval_enabled(frontier) is True
    assert lean_autonomous_enabled(frontier) is True

    # Single-variable env toggles override profile cleanly (e.g. D1 only).
    monkeypatch.setenv("SIMJECTURE_UNHOBBLE_CORE", "1")
    monkeypatch.setenv("SIMJECTURE_CONSOLIDATED_EVAL", "0")
    monkeypatch.setenv("SIMJECTURE_LEAN_AUTONOMOUS", "false")
    assert unhobble_core_enabled(frontier) is True
    assert consolidated_eval_enabled(frontier) is False
    assert lean_autonomous_enabled(frontier) is False
    assert lean_autonomous_safe_enabled(frontier) is False

    monkeypatch.setenv("SIMJECTURE_UNHOBBLE_CORE", "off")
    assert unhobble_core_enabled(frontier) is False
    assert unhobble_core_safe_enabled(frontier) is False


def test_d1_study_contract_defaults_and_gates(tmp_path: Path, monkeypatch):
    import conjecture_solver.execution as execution

    monkeypatch.setattr(execution, "require_execution_backend", lambda _: {"available": True})
    hyp = tmp_path / "hyp.txt"
    inst = tmp_path / "inst.txt"
    hyp.write_text("Test default policies.")
    inst.write_text("Run tests.")

    def _args(
        name: str,
        *,
        director: bool | None = None,
        swarm: bool | None = None,
        profile: str | None = None,
    ):
        return argparse.Namespace(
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
            wall_seconds=1800.0,
            turn_seconds=600.0,
            report_reserve_seconds=None,
            director_enabled=director,
            swarm_enabled=swarm,
            max_swarm_workers=None,
            allow_solver_development=None,
            profile=profile,
        )

    # Default CLI: safe defaults director=False, swarm=False; --profile frontier adds soft reserve!
    a_def = _args("default_cli")
    prepare_study_launch(a_def)
    assert a_def.director_enabled is False
    assert a_def.swarm_enabled is False

    a_on = _args("on", profile="frontier")
    p_on = prepare_study_launch(a_on)
    assert a_on.director_enabled is False
    assert a_on.swarm_enabled is False
    assert p_on.reserve == 120.0
    assert p_on.service.manifest["harness_profile"] == "frontier"

    # Explicit opt-in still works.
    a_opt = _args("opt", director=True, swarm=True, profile="frontier")
    prepare_study_launch(a_opt)
    assert a_opt.director_enabled is True
    assert a_opt.swarm_enabled is True

    # Legacy OFF (--profile legacy or env=0): director=True, swarm=True, legacy reserve=450s.
    monkeypatch.setenv("SIMJECTURE_UNHOBBLE_CORE", "0")
    monkeypatch.setenv("SIMJECTURE_LEAN_AUTONOMOUS", "0")
    a_off = _args("off")
    p_off = prepare_study_launch(a_off)
    assert a_off.director_enabled is True
    assert a_off.swarm_enabled is True
    assert p_off.reserve == 450.0


def test_d1_journal_gate_no_countdown_no_cursor_wipe_and_soft_reserve(
    tmp_path: Path, monkeypatch
):
    monkeypatch.setenv("SIMJECTURE_UNHOBBLE_CORE", "1")
    svc, sup = _make_study(tmp_path, wall_seconds=3600.0, report_reserve_seconds=120.0)
    (svc.work / "calc.py").write_text("print(1)\n")
    monkeypatch.setattr(svc, "_spawn_experiment", lambda r: None)
    # 1. Journal maintains deterministic sync without cold LLM synthesis by default.
    monkeypatch.setattr(sup, "launch", lambda *a, **k: pytest.fail("Cold LLM journal must not run"))
    for k in ("a", "b", "c"):
        exp = svc.run("calc.py", outputs=["out.json"], key=k)
        exp.update(status="succeeded", finished_at=time.time())
        put(svc.root / "experiments" / (exp["id"] + ".json"), exp)
    sup.maintain_journal()
    assert len(list((svc.root / "journal/attempts").glob("*.json"))) == 3

    # 2. Zero countdown anxiety across Turn 1, Turn 2+, brief, audit, draft, and review prompts.
    monkeypatch.setenv("SIMJECTURE_LEAN_AUTONOMOUS", "0")
    t1 = sup._full_prompt()
    assert "seconds remaining" not in t1
    assert "Protected report policy" not in t1
    sup.state["worker_cursor"] = "warm-conv-1"
    sup.state["budget_warning"] = "Should be suppressed"
    t2 = sup.prompt()
    assert "Remaining wall budget" not in t2
    assert "Should be suppressed" not in t2
    brief = svc.brief()
    assert "remaining_seconds" not in brief
    assert "budget_warning" not in brief
    assert svc.status()["audit"]["budget_warning"] is None
    assert "You have at most" not in build_finalization_draft_prompt("Base", 120.0)
    (svc.work / "RESULTS.md").write_text("# Results\nVerified.\n")
    frozen, _ = svc.freeze_report()
    rp = build_report_review_prompt(svc.root, frozen, 90.0, backend="agy")
    assert "within 90 seconds" not in rp
    assert default_report_reserve(600) == 60.0
    assert default_report_reserve(1800) == 120.0
    assert default_report_reserve(2700) == 120.0

    # 3. Quick verification lab.run (timeout<=120) allowed during soft reserve; long run blocked.
    cutoff = svc.manifest["finalization_policy"]["compute_deadline"]
    import conjecture_solver.research_service as rs_mod

    monkeypatch.setattr(rs_mod.time, "time", lambda: cutoff + 5.0)
    quick = svc.run("calc.py", outputs=["q.json"], timeout=60, key="quick-check")
    assert quick["id"].startswith("exp_")
    with pytest.raises(ValueError, match="Protected report time"):
        svc.run("calc.py", outputs=["long.json"], timeout=600, key="too-long")

    # 4. No destructive worker_cursor wipe at no_progress_streak >= 3.
    sup.state["worker_cursor"] = "warm-conv-1"
    for idx in range(4):
        d = sup.directory / f"stall-{idx}"
        d.mkdir()
        (d / "response.json").write_text(_agy_stream("Thinking about next step."))
        sup.observe_turn(d, durable_signature(svc))
    assert sup.state["no_progress_streak"] == 4
    assert sup.state["worker_cursor"] == "warm-conv-1"


def test_d1_packet_view_48kb_agy_no_read_review_asset_and_json_repair(tmp_path: Path):
    big_packet = {"target_claim": {"id": "root", "statement": "X"}, "blob": "a" * (52 * 1024)}
    view_agy = packet_view(tmp_path, big_packet, backend="agy")
    assert "packet_reference" in view_agy
    assert "read_review_asset" not in view_agy["retrieval"]
    prompt_agy = research_review_prompt(view_agy, backend="agy")
    assert "read_review_asset" not in prompt_agy
    view_builtin = packet_view(tmp_path, big_packet, backend="builtin")
    assert "read_review_asset" in view_builtin["retrieval"]

    # Exact B_current_t2 failure mode: unescaped interior double quotes in judge rationale!
    malformed_quotes = (
        '{"claim_id": "commit_1", "decision": "approved", "disposition": "supported", '
        '"rationale": "The "fixed" solver converged with "second-order", verified accuracy.", '
        '"evidence_gaps": [], "next_test": null}'
    )
    parsed = extract_judge_json_object(malformed_quotes)
    assert parsed["decision"] == "approved"
    assert '"fixed"' in parsed["rationale"]

    # LaTeX invalid escapes + markdown fence + surrounding prose + trailing comma.
    latex_fenced = (
        "Here is my verdict:\n```json\n"
        '{"decision": "needs_revision", "rationale": "At \\Delta t = 1e-3, \\alpha = 0.578.", '
        '"issues": ["Re-run \\nu = 1e-4",],}\n```\nDone.'
    )
    parsed_latex = extract_judge_json_object(latex_fenced)
    assert parsed_latex["decision"] == "needs_revision"
    assert "\\Delta" in parsed_latex["rationale"]
    assert len(parsed_latex["issues"]) == 1

    # parse_judge_stream repairs valid malformed JSON while rejecting bad prose / tools.
    stream_ok = tmp_path / "ok.json"
    stream_ok.write_text(_agy_stream(malformed_quotes, tool_name="read_file"))
    assert parse_judge_stream(stream_ok, "agy", allow_readonly_tools=True)["decision"] == "approved"

    stream_bad = tmp_path / "bad.json"
    stream_bad.write_text(_agy_stream("Not JSON at all, sorry."))
    with pytest.raises(ValueError):
        parse_judge_stream(stream_bad, "agy", allow_readonly_tools=True)

    stream_tool = tmp_path / "tool.json"
    stream_tool.write_text(_agy_stream(malformed_quotes, tool_name="run_command"))
    with pytest.raises(ValueError, match="used a tool"):
        parse_judge_stream(stream_tool, "agy", allow_readonly_tools=True)


def test_d2_provenance_audit_detects_stale_nonfinite_missing_and_mismatch(
    tmp_path: Path, monkeypatch
):
    svc, _ = _make_study(tmp_path)
    monkeypatch.setattr(svc, "_spawn_experiment", lambda r: None)
    (svc.work / "solver.py").write_text("beta = 0.5\n")
    exp = svc.run("solver.py", outputs=["metrics.json"], key="v1")
    ws = svc.root / "experiments" / exp["id"] / "workspace"
    metrics_payload = json.dumps({"beta": 0.788, "order": 2.0})
    (ws / "metrics.json").write_text(metrics_payload)
    exp.update(
        status="succeeded",
        finished_at=time.time(),
        artifacts={
            "metrics.json": {"sha256": sha(ws / "metrics.json"), "bytes": len(metrics_payload)}
        },
    )
    put(svc.root / "experiments" / (exp["id"] + ".json"), exp)
    (svc.work / "metrics.json").write_text(metrics_payload)
    (svc.work / "RESULTS.md").write_text(
        f"# Findings\nVerified in {exp['id']}: `beta = 0.788`, `order = 2.0`.\n"
    )
    clean = audit_study_provenance(svc.root)
    assert clean["summary"]["blocking_finding_count"] == 0
    assert clean["deliverables"]["metrics_json"]["verified_by_receipt"] == exp["id"]

    # 1. Edit solver.py on disk without re-running -> stale pre-fix receipt detected!
    (svc.work / "solver.py").write_text("beta = 0.788  # edited after run\n")
    stale = audit_study_provenance(svc.root)
    kinds = {f["kind"] for f in stale["blocking_findings"]}
    assert "all_receipts_stale_pre_fix" in kinds
    assert "cited_stale_receipt" in kinds

    # 2. Mismatched metrics.json + missing referenced figure + non-finite sweep_table.json.
    (svc.work / "solver.py").write_text("beta = 0.5\n")
    (svc.work / "metrics.json").write_text(json.dumps({"beta": 0.123, "order": 2.0}))
    (svc.work / "sweep_table.json").write_text('{"energy": NaN}')
    (svc.work / "RESULTS.md").write_text(
        f"# Findings\nSee ![plot](missing_fig.png) and {exp['id']}: `beta = 0.999`.\n"
    )
    broken = audit_study_provenance(svc.root)
    broken_kinds = {f["kind"] for f in broken["blocking_findings"]}
    assert "numerical_discrepancy" in broken_kinds
    assert "deliverable_non_finite_or_invalid_json" in broken_kinds
    assert "missing_referenced_file" in broken_kinds
    assert "report_numerical_discrepancy" in broken_kinds


def test_d2_consolidated_eval_end_to_end_approve_and_warm_revision(
    tmp_path: Path, monkeypatch
):
    monkeypatch.setenv("SIMJECTURE_UNHOBBLE_CORE", "1")
    monkeypatch.setenv("SIMJECTURE_CONSOLIDATED_EVAL", "1")
    monkeypatch.setenv("SIMJECTURE_LEAN_AUTONOMOUS", "1")
    # Path A: Clean 1-turn worker + 1 cold consolidated evaluator -> completed immediately (rc=0)!
    svc, sup = _make_study(
        tmp_path, name="approve", wall_seconds=1800.0, report_reserve_seconds=120.0
    )
    monkeypatch.setattr(svc, "_spawn_experiment", lambda r: None)
    (svc.work / "solver.py").write_text("print('ok')\n")

    launches: list[tuple[str, bool, str | None]] = []

    def fake_launch_approve(
        directory: Path, prompt: str, *, judge: bool = False, director: bool = False
    ):
        launches.append((directory.name, judge, sup.state.get("worker_cursor")))
        if not judge:
            sup.state["worker_cursor"] = "warm-worker-conv-1"
            exp = svc.run("solver.py", outputs=["metrics.json"], key="clean")
            ws = svc.root / "experiments" / exp["id"] / "workspace"
            payload = json.dumps({"beta": 0.788})
            (ws / "metrics.json").write_text(payload)
            exp.update(
                status="succeeded",
                finished_at=time.time(),
                artifacts={
                    "metrics.json": {"sha256": sha(ws / "metrics.json"), "bytes": len(payload)}
                },
            )
            put(svc.root / "experiments" / (exp["id"] + ".json"), exp)
            (svc.work / "metrics.json").write_text(payload)
            (svc.work / "RESULTS.md").write_text(
                f"# Results\nVerified {exp['id']}: beta = 0.788.\n"
            )
            svc.submit("Solver verified cleanly.", evidence=[exp["id"]], disposition="supported")
            # Zero mid-turn SIGTERM handoff while solving!
            assert not sup.worker_checkpoint_requested()
            (directory / "response.json").write_text(
                _agy_stream("Submitted.", conv_id="warm-worker-conv-1")
            )
            return 0
        assert "provenance_audit" in prompt
        assert "read_review_asset" not in prompt
        verdict = ConsolidatedVerdict(
            decision="approved",
            original_disposition="supported",
            scientific_rigor_ok=True,
            provenance_ok=True,
            report_ok=True,
            rationale="Convergence, conservation, and SHA-256 provenance all verified.",
        ).model_dump(mode="json")
        (directory / "response.json").write_text(
            _agy_stream(json.dumps(verdict), conv_id="cold-eval-1")
        )
        return 0

    monkeypatch.setattr(sup, "launch", fake_launch_approve)
    rc = sup.run()
    assert rc == 0
    assert sup.state["status"] == "completed"
    assert svc.status()["completed"] is True
    # Exactly 1 worker turn + 1 cold consolidated evaluator (ZERO duplicate report judge!).
    assert [j for _, j, _ in launches] == [False, True]
    assert launches[1][0].startswith("judge-consolidated-")

    # Path B: Evaluator rejects stale/weak work -> SAME warm worker repairs -> final approval!
    svc2, sup2 = _make_study(
        tmp_path, name="revise", wall_seconds=1800.0, report_reserve_seconds=120.0
    )
    monkeypatch.setattr(svc2, "_spawn_experiment", lambda r: None)
    (svc2.work / "solver.py").write_text("v = 1\n")
    worker_cursors_seen: list[str | None] = []
    worker_prompts_seen: list[str] = []
    eval_calls = 0

    def fake_launch_revise(
        directory: Path, prompt: str, *, judge: bool = False, director: bool = False
    ):
        nonlocal eval_calls
        if not judge:
            worker_cursors_seen.append(sup2.state.get("worker_cursor"))
            worker_prompts_seen.append(prompt)
            sup2.state["worker_cursor"] = "warm-worker-conv-2"
            tag = f"r{len(worker_cursors_seen)}"
            (svc2.work / "solver.py").write_text(f"v = '{tag}'\n")
            exp = svc2.run("solver.py", outputs=["metrics.json"], key=tag)
            ws = svc2.root / "experiments" / exp["id"] / "workspace"
            payload = json.dumps({"residual": 1e-12 if tag == "r2" else 0.5})
            (ws / "metrics.json").write_text(payload)
            exp.update(
                status="succeeded",
                finished_at=time.time(),
                artifacts={
                    "metrics.json": {"sha256": sha(ws / "metrics.json"), "bytes": len(payload)}
                },
            )
            put(svc2.root / "experiments" / (exp["id"] + ".json"), exp)
            (svc2.work / "metrics.json").write_text(payload)
            (svc2.work / "RESULTS.md").write_text(f"# Results ({tag})\nRun {exp['id']}.\n")
            svc2.submit(f"Submission {tag}", evidence=[exp["id"]], disposition="falsified")
            (directory / "response.json").write_text(
                _agy_stream("Done.", conv_id="warm-worker-conv-2")
            )
            return 0
        eval_calls += 1
        if eval_calls == 1:
            verdict = ConsolidatedVerdict(
                decision="needs_revision",
                original_disposition="unresolved",
                scientific_rigor_ok=False,
                provenance_ok=True,
                report_ok=False,
                rationale="Residual 0.5 is unconverged; refine grid and re-verify.",
                blocking_issues=["Residual 0.5 exceeds convergence target"],
                priority_fixes=["Refine grid resolution and re-run solver.py"],
            ).model_dump(mode="json")
        else:
            verdict = ConsolidatedVerdict(
                decision="approved",
                original_disposition="falsified",
                repair_disposition="supported",
                scientific_rigor_ok=True,
                provenance_ok=True,
                report_ok=True,
                rationale="Refined run achieved 1e-12 residual with matching receipts.",
            ).model_dump(mode="json")
        (directory / "response.json").write_text(
            _agy_stream(json.dumps(verdict), conv_id=f"eval-{eval_calls}")
        )
        return 0

    monkeypatch.setattr(sup2, "launch", fake_launch_revise)
    assert sup2.run() == 0
    assert sup2.state["status"] == "completed"
    assert eval_calls == 2
    assert worker_cursors_seen == [None, "warm-worker-conv-2"]
    assert "Refine grid resolution" in worker_prompts_seen[1]


def test_d3_lean_prompt_stripping_and_development_guidance_suppression(tmp_path: Path, monkeypatch):
    # Bug fix: development_guidance(allowed=False) must be empty under D3 (not larger than True!).
    assert development_guidance({"allowed": False}) == ""
    assert development_guidance({"allowed": True}, has_capabilities=False) == ""
    assert "ALLOWED" in development_guidance({"allowed": True}, has_capabilities=True)
    monkeypatch.setenv("SIMJECTURE_LEAN_AUTONOMOUS", "0")
    assert "DISABLED" in development_guidance({"allowed": False})
    monkeypatch.setenv("SIMJECTURE_UNHOBBLE_CORE", "1")
    monkeypatch.setenv("SIMJECTURE_LEAN_AUTONOMOUS", "1")

    svc, sup = _make_study(tmp_path, wall_seconds=1800.0, report_reserve_seconds=120.0)
    lean = sup._full_prompt()
    # Full reference guide remains on disk!
    on_disk = (svc.work / "RESEARCH_GUIDE.md").read_text()
    assert len(on_disk) > 7000
    assert len(lean) < 2500
    for core_api in ("lab.run(", "lab.status()", "lab.submit(", "lab.note(", "RESEARCH_GUIDE.md"):
        assert core_api in lean
    # Compare against full legacy prompt (>80% reduction).
    monkeypatch.setenv("SIMJECTURE_UNHOBBLE_CORE", "0")
    monkeypatch.setenv("SIMJECTURE_LEAN_AUTONOMOUS", "0")
    svc_leg, sup_leg = _make_study(
        tmp_path,
        name="legacy",
        wall_seconds=1800.0,
        report_reserve_seconds=450.0,
        swarm_enabled=True,
        director_enabled=True,
        allow_solver_development=True,
    )
    legacy = sup_leg._full_prompt()
    assert len(lean) <= len(legacy) * 0.22


def test_d3_zero_ceremony_runner_auto_inputs_outputs_sync_wait_and_submit(tmp_path: Path):
    svc, _ = _make_study(tmp_path, wall_seconds=300.0)
    (svc.work / "helper_mod.py").write_text("FACTOR = 7\n")
    (svc.work / "data").mkdir()
    (svc.work / "data/params.txt").write_text("6\n")
    (svc.work / "calc.py").write_text(
        "import json\n"
        "from pathlib import Path\n"
        "import helper_mod\n"
        "val = int(Path('data/params.txt').read_text().strip()) * helper_mod.FACTOR\n"
        "Path('metrics.json').write_text(json.dumps({'product': val, 'ok': True}))\n"
    )
    # Zero ceremony: no inputs=, no outputs=, no wait= -> auto-snapshots helper_mod.py & data/,
    # executes in sandbox, waits synchronously, auto-harvests metrics.json with SHA-256 receipt!
    rec = svc.run("calc.py", timeout=30, stage="exploration")
    assert rec["status"] == "succeeded", rec
    assert "helper_mod.py" in rec["binding"]["inputs"]
    assert "data/params.txt" in rec["binding"]["inputs"]
    assert "metrics.json" in rec["outputs"]
    assert "metrics.json" in rec["artifacts"]
    out_path = svc.root / "experiments" / rec["id"] / "workspace" / "metrics.json"
    assert json.loads(out_path.read_text()) == {"product": 42, "ok": True}
    assert rec["output_findings"] == []

    # Direct lab.submit() works on stage='exploration' runs without lab.commit!
    (svc.work / "metrics.json").write_text(out_path.read_text())
    (svc.work / "RESULTS.md").write_text(f"# Findings\nComputed product = 42 in {rec['id']}.\n")
    sub = svc.submit("Verified product=42.", evidence=[rec["id"]], disposition="supported")
    assert sub["id"].startswith("sub_")
    assert sub["status"] == "queued"
    assert sub["provenance_summary"]["blocking_finding_count"] == 0
    # Worker submit NEVER self-approves!
    assert svc.status()["completed"] is False

    # Strict finite-JSON check catches NaN in auto-harvested JSON and provenance audit flags it!
    (svc.work / "bad_nan.py").write_text(
        "from pathlib import Path\nPath('bad.json').write_text('{\"x\": NaN}')\n"
    )
    bad = svc.run("bad_nan.py", timeout=30, stage="exploration")
    assert bad["status"] == "succeeded"
    assert any(f["kind"] == "invalid_json" for f in bad["output_findings"])
    assert any(
        f["kind"] == "non_finite_or_invalid_experiment_json"
        for f in audit_study_provenance(svc.root)["blocking_findings"]
    )

    # Worker-facing Lab.run() also defaults wait=True for local runs <= 120s (even with outputs=).
    lab_client = Lab(svc.root)
    lab_rec = lab_client.run("calc.py", outputs=["metrics.json"], timeout=30, key="lab-sync")
    assert lab_rec["status"] == "succeeded"

    # Consolidated evaluator packet & prompt assemble cleanly from this submission.
    _, sup = _make_study(tmp_path, name="pkt_check")
    pkt = build_consolidated_packet(sup)
    prompt = consolidated_evaluator_prompt(sup.root, pkt, backend="agy")
    assert "provenance_audit" in prompt and "read_review_asset" not in prompt


def test_d2_consolidated_eval_clean_exit_and_bounded_revision_cap(
    tmp_path: Path, monkeypatch
):
    monkeypatch.setenv("SIMJECTURE_STUDY_PROFILE", "frontier")
    # Path C: Clean worker exit WITHOUT calling lab.submit still triggers consolidated eval!
    svc, sup = _make_study(tmp_path, name="implicit_exit", wall_seconds=1800.0)
    monkeypatch.setattr(svc, "_spawn_experiment", lambda r: None)
    (svc.work / "solver.py").write_text("print('ok')\n")
    eval_seen = 0

    def fake_launch_implicit(
        directory: Path, prompt: str, *, judge: bool = False, director: bool = False
    ):
        nonlocal eval_seen
        if not judge:
            exp = svc.run("solver.py", outputs=["metrics.json"], key="k1")
            ws = svc.root / "experiments" / exp["id"] / "workspace"
            (ws / "metrics.json").write_text('{"ok": true}')
            exp.update(
                status="succeeded",
                finished_at=time.time(),
                artifacts={"metrics.json": {"sha256": sha(ws / "metrics.json"), "bytes": 12}},
            )
            put(svc.root / "experiments" / (exp["id"] + ".json"), exp)
            (svc.work / "RESULTS.md").write_text(f"# Findings\nVerified in {exp['id']}.\n")
            (directory / "response.json").write_text(_agy_stream("All deliverables written."))
            return 0
        eval_seen += 1
        verdict = ConsolidatedVerdict(
            decision="approved",
            original_disposition="supported",
            scientific_rigor_ok=True,
            provenance_ok=True,
            report_ok=True,
            rationale="Clean implicit exit verified with matching sealed receipt.",
        ).model_dump(mode="json")
        (directory / "response.json").write_text(_agy_stream(json.dumps(verdict)))
        return 0

    monkeypatch.setattr(sup, "launch", fake_launch_implicit)
    assert sup.run() == 0
    assert eval_seen == 1
    assert sup.state["status"] == "completed"

    # Path D: Repeated needs_revision stops after initial eval + 2 bounded repair rounds (3 evals).
    svc2, sup2 = _make_study(tmp_path, name="cap", wall_seconds=1800.0)
    monkeypatch.setattr(svc2, "_spawn_experiment", lambda r: None)
    (svc2.work / "solver.py").write_text("x = 0\n")
    cap_evals = 0
    cap_workers = 0

    def fake_launch_cap(
        directory: Path, prompt: str, *, judge: bool = False, director: bool = False
    ):
        nonlocal cap_evals, cap_workers
        if not judge:
            cap_workers += 1
            (svc2.work / "solver.py").write_text(f"x = {cap_workers}\n")
            exp = svc2.run("solver.py", outputs=["metrics.json"], key=f"k{cap_workers}")
            ws = svc2.root / "experiments" / exp["id"] / "workspace"
            (ws / "metrics.json").write_text(json.dumps({"x": cap_workers}))
            m_file = ws / "metrics.json"
            exp.update(
                status="succeeded",
                finished_at=time.time(),
                artifacts={
                    "metrics.json": {"sha256": sha(m_file), "bytes": m_file.stat().st_size}
                },
            )
            put(svc2.root / "experiments" / (exp["id"] + ".json"), exp)
            (svc2.work / "RESULTS.md").write_text(f"# Attempt {cap_workers}\n{exp['id']}\n")
            svc2.submit(f"Attempt {cap_workers}", evidence=[exp["id"]], disposition="supported")
            (directory / "response.json").write_text(_agy_stream("Submitted."))
            return 0
        cap_evals += 1
        verdict = ConsolidatedVerdict(
            decision="needs_revision",
            original_disposition="unresolved",
            scientific_rigor_ok=False,
            provenance_ok=True,
            report_ok=False,
            rationale="Still missing required independent convergence check.",
            blocking_issues=["Convergence not yet demonstrated"],
            priority_fixes=["Run higher resolution verification"],
        ).model_dump(mode="json")
        (directory / "response.json").write_text(_agy_stream(json.dumps(verdict)))
        return 0

    monkeypatch.setattr(sup2, "launch", fake_launch_cap)
    assert sup2.run() == 0
    assert cap_workers == 3
    assert cap_evals == 3
    assert sup2.state["status"] == "needs_revision"


def test_d1_periodic_oversight_gated_on_explicit_opt_in(tmp_path: Path, monkeypatch):
    # Default D1=1 with director_enabled=False: periodic run_oversight() must NOT run.
    _, sup_off = _make_study(tmp_path, name="oversight_off", director_enabled=False)
    calls_off: list[bool] = []
    monkeypatch.setattr(sup_off, "run_oversight", lambda: calls_off.append(True))
    monkeypatch.setattr(sup_off, "maintain_journal", lambda: None)

    def stop_worker(directory: Path, prompt: str, *, judge: bool = False, director: bool = False):
        sup_off.cancelled = True
        (directory / "response.json").write_text(_agy_stream("Stopping."))
        return 0

    monkeypatch.setattr(sup_off, "launch", stop_worker)
    sup_off.run()
    assert calls_off == []

    # Explicit opt-in manifest flag periodic_oversight_enabled=True DOES invoke run_oversight().
    svc_on, sup_on = _make_study(tmp_path, name="oversight_on", director_enabled=False)
    manifest = dict(svc_on.manifest, periodic_oversight_enabled=True)
    put(svc_on.root / "research.json", manifest)
    svc_on.manifest = manifest
    calls_on: list[bool] = []
    monkeypatch.setattr(sup_on, "run_oversight", lambda: calls_on.append(True))
    monkeypatch.setattr(sup_on, "maintain_journal", lambda: None)

    def stop_worker_on(
        directory: Path, prompt: str, *, judge: bool = False, director: bool = False
    ):
        sup_on.cancelled = True
        (directory / "response.json").write_text(_agy_stream("Stopping."))
        return 0

    monkeypatch.setattr(sup_on, "launch", stop_worker_on)
    sup_on.run()
    assert calls_on == [True]


def test_p0_trapped_sandbox_deliverable_audit_and_sync_outputs(tmp_path: Path):
    svc = ResearchService.create(
        tmp_path / "trapped",
        "Check required workspace deliverables.",
        wall_seconds=300.0,
        swarm_enabled=False,
        execution_backend="process-cooperative",
    )
    svc.freeze_protocol(
        "Produce `./metrics.json`, `sweep_table.json`, and `RESULTS.md` in the workspace."
    )
    (svc.work / "reproduce.py").write_text(
        "import json\n"
        "from pathlib import Path\n"
        "Path('metrics.json').write_text(json.dumps({'omega_opt': 2.046}))\n"
        "Path('sweep_table.json').write_text(json.dumps({'rows': [{'N': 64, 'J': 0.0056}]}))\n"
    )
    # 1. Run WITHOUT sync_outputs -> deliverables trapped inside experiments/<id>/workspace/!
    rec = svc.run("reproduce.py", timeout=30, stage="exploration")
    assert rec["status"] == "succeeded"
    (svc.work / "RESULTS.md").write_text(
        f"# Results\nVerified in {rec['id']}: omega_opt = 2.046.\n"
    )
    audit_trapped = audit_study_provenance(svc.root)
    missing = [
        f
        for f in audit_trapped["blocking_findings"]
        if f["kind"] == "missing_workspace_deliverable"
    ]
    missing_paths = {f["path"]: f["trapped_in_experiment"] for f in missing}
    assert missing_paths == {"metrics.json": rec["id"], "sweep_table.json": rec["id"]}

    # 2. Run WITH sync_outputs=True -> verified SHA-256 outputs copied atomically to research/!
    rec2 = svc.run("reproduce.py", timeout=30, stage="exploration", key="sync", sync_outputs=True)
    assert rec2["status"] == "succeeded"
    assert (svc.work / "metrics.json").is_file()
    assert (svc.work / "sweep_table.json").is_file()
    assert json.loads((svc.work / "metrics.json").read_text()) == {"omega_opt": 2.046}
    audit_clean = audit_study_provenance(svc.root)
    assert audit_clean["summary"]["blocking_finding_count"] == 0
    assert audit_clean["deliverables"]["metrics_json"]["verified_by_receipt"] in {
        rec["id"],
        rec2["id"],
    }



def test_d2_consolidated_eval_no_deadlock_on_review_report_wait(
    tmp_path: Path, monkeypatch
):
    from conjecture_solver.research_review_runner import (
        _consolidated_review_wait_ready,
        is_worker_checkpoint_requested,
    )

    monkeypatch.setenv("SIMJECTURE_CONSOLIDATED_EVAL", "1")
    monkeypatch.setenv("SIMJECTURE_UNHOBBLE_CORE", "1")
    monkeypatch.setenv("SIMJECTURE_LEAN_AUTONOMOUS", "0")
    svc, sup = _make_study(tmp_path, name="d2_wait_nodeadlock", wall_seconds=1800.0)
    monkeypatch.setattr(svc, "_spawn_experiment", lambda r: None)
    (svc.work / "solver.py").write_text("print('ok')\n")

    # Active experiment + review wait MUST NOT bypass wait while experiment is running.
    active_exp = svc.run("solver.py", outputs=["metrics.json"], key="active", wait=False)
    done_exp = svc.run("solver.py", outputs=["metrics.json"], key="done", wait=False)

    def _mark_done(rec: dict) -> None:
        ws = svc.root / "experiments" / rec["id"] / "workspace"
        (ws / "metrics.json").write_text('{"ok": true}')
        rec.update(
            status="succeeded",
            finished_at=time.time(),
            artifacts={"metrics.json": {"sha256": sha(ws / "metrics.json"), "bytes": 12}},
        )
        put(svc.root / "experiments" / (rec["id"] + ".json"), rec)

    _mark_done(done_exp)
    rev_check = svc.review([done_exp["id"]], "Check mixed wait behavior.", disposition="falsified")
    w_mixed = svc.wait(
        "Wait on active experiment and review",
        experiments=[active_exp["id"]],
        reviews=[rev_check["id"]],
    )
    assert _consolidated_review_wait_ready(sup, w_mixed) is False
    # Mark active experiment finished so wait becomes review-only -> bypass ready!
    _mark_done(active_exp)
    assert _consolidated_review_wait_ready(sup, svc.waiting_status()) is False  # already woken!
    w_rev_only = svc.wait("Wait only on review", reviews=[rev_check["id"]])
    assert _consolidated_review_wait_ready(sup, w_rev_only) is True
    # Mark rev_check resolved before starting loop so Turn 1 runs before Eval 1.
    rev_check["status"] = "needs_revision"
    put(svc.root / "reviews" / f"{rev_check['id']}.json", rev_check)
    svc.wake_worker("Reset before loop test")

    worker_turns = 0
    eval_calls = 0

    def fake_launch(
        directory: Path, prompt: str, *, judge: bool = False, director: bool = False
    ) -> int:
        nonlocal worker_turns, eval_calls
        if not judge:
            worker_turns += 1
            (svc.work / "metrics.json").write_text(f'{{"ok": true, "turn": {worker_turns}}}')
            (svc.work / "RESULTS.md").write_text(
                f"# Results (turn {worker_turns})\nVerified {done_exp['id']}.\n"
            )
            rev = svc.review(
                [done_exp["id"]],
                f"Turn {worker_turns} falsification argument.",
                disposition="falsified",
            )
            rep = svc.assess_report(report="RESULTS.md", reason="Request final report evaluation")
            svc.wait(
                "Wait for host review and report feedback",
                reviews=[rev["id"]],
                reports=[rep["id"]],
            )
            # Review/report-only wait must NOT trigger mid-turn SIGTERM handoff under D2!
            assert is_worker_checkpoint_requested(sup) is False
            (directory / "response.json").write_text(_agy_stream(f"turn {worker_turns} done"))
            # Simulate Turn 1 exiting 124 (top-of-loop path) and Turn 2 exiting 0 (post-turn path).
            return 124 if worker_turns == 1 else 0
        eval_calls += 1
        assert directory.name.startswith("judge-consolidated-")
        if eval_calls == 1:
            verdict = {
                "decision": "needs_revision",
                "original_disposition": "falsified",
                "repair_disposition": "not_applicable",
                "scientific_rigor_ok": True,
                "provenance_ok": False,
                "report_ok": False,
                "rationale": "First pass needs updated deliverable table.",
                "blocking_issues": ["Update RESULTS.md table"],
                "priority_fixes": ["Refresh RESULTS.md and resubmit"],
            }
        else:
            verdict = {
                "decision": "approved",
                "original_disposition": "falsified",
                "repair_disposition": "not_applicable",
                "scientific_rigor_ok": True,
                "provenance_ok": True,
                "report_ok": True,
                "rationale": "Deliverables and receipts are verified cleanly.",
                "blocking_issues": [],
                "priority_fixes": [],
            }
        (directory / "response.json").write_text(_agy_stream(json.dumps(verdict)))
        return 0

    monkeypatch.setattr(sup, "launch", fake_launch)
    rc = sup.run()
    assert rc == 0
    assert sup.state["status"] == "completed"
    assert worker_turns == 2
    assert eval_calls == 2



def test_d2_compact_consolidated_packet_stays_inline_under_48kb(tmp_path: Path):
    from conjecture_solver.review_assets import UNHOBBLED_INLINE_PACKET_BYTES, packet_view

    svc, sup = _make_study(tmp_path, name="compact_pkt_200kb", wall_seconds=1800.0)
    # Create >200 KB of distinct source code across 5 sequential experiments + large sweep tables.
    for run_idx in range(5):
        for mod_idx in range(4):
            body = f"# run={run_idx} mod={mod_idx}\nDATA_{mod_idx} = " + repr(
                f"x{run_idx}_{mod_idx}_" * 900
            )
            (svc.work / f"module_{mod_idx}.py").write_text(body + "\n")
        (svc.work / "driver.py").write_text(
            "import json\n"
            "from pathlib import Path\n"
            f"Path('metrics.json').write_text(json.dumps({{'run': {run_idx}, 'omega': 2.046}}))\n"
            "rows = [{'i': i, 'val': i * 0.125, 'tag': 'row_' * 8} for i in range(160)]\n"
            "Path('sweep_table.json').write_text(json.dumps({'rows': rows}))\n"
        )
        rec = svc.run(
            "driver.py",
            timeout=30,
            stage="exploration",
            key=f"r{run_idx}",
            sync_outputs=(run_idx == 4),
        )
        assert rec["status"] == "succeeded"

    (svc.work / "RESULTS.md").write_text(
        "# Findings\n\nVerified omega = 2.046 across 5 runs.\n" + ("Summary detail.\n" * 60)
    )
    pkt = build_consolidated_packet(sup)
    pkt_bytes = len(json.dumps(pkt).encode("utf-8"))
    assert pkt_bytes <= UNHOBBLED_INLINE_PACKET_BYTES, f"packet was {pkt_bytes} bytes (>48 KB)"

    # packet_view MUST stay 100% inline (no packet_reference spill)!
    view = packet_view(svc.root, pkt, backend="agy")
    assert "packet_reference" not in view
    assert isinstance(view["report"], str) and "omega = 2.046" in view["report"]
    assert "provenance_audit" in view

    # Latest experiment keeps small metrics.json inline and freezes >4 KB sweep_table.json & sources
    latest = view["experiments"][-1]
    assert "sources" not in latest
    assert latest["source_references"]
    for ref in latest["source_references"].values():
        assert (svc.root / ref["path"]).is_file()
    assert isinstance(latest["documents"]["metrics.json"], str)
    assert "2.046" in latest["documents"]["metrics.json"]
    sweep_doc = latest["documents"]["sweep_table.json"]
    assert isinstance(sweep_doc, dict) and ("reference" in sweep_doc or "same_as" in sweep_doc)
    if "reference" in sweep_doc:
        assert (svc.root / sweep_doc["reference"]["path"]).is_file()


def test_d2_zero_budget_guard_prevents_doomed_draft_and_double_fail_judge(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """When <20s wall budget remains, skip doomed 0-step draft and double-failing judge cleanly."""
    from conjecture_solver.consolidated_evaluator import (
        MIN_EVAL_BUDGET_SECONDS,
        run_consolidated_evaluation,
    )

    monkeypatch.setenv("SIMJECTURE_CONSOLIDATED_EVAL", "1")
    svc, sup = _make_study(
        tmp_path, name="low_budget_guard", wall_seconds=1800.0, report_reserve_seconds=120.0
    )
    (svc.work / "calc.py").write_text("print('ok')\n", encoding="utf-8")
    assert svc.run("calc.py", timeout=30, stage="exploration")["status"] == "succeeded"

    launch_calls: list[tuple[str, bool]] = []

    def fail_if_launched(directory: Path, prompt: str, **kw: Any) -> int:
        launch_calls.append((directory.name, bool(kw.get("judge"))))
        return 1

    monkeypatch.setattr(sup, "launch", fail_if_launched)

    # Case 1: launch_deadline has <20s left (e.g. 5s) while study deadline is still in future.
    sup.launch_deadline = time.time() + 5.0
    assert run_consolidated_evaluation(sup) is None
    assert launch_calls == []

    # Case 2: finalize_report with <20s left before study deadline skips draft AND judge cleanly.
    sup.launch_deadline = None
    sup.state["deadline"] = time.time() + (MIN_EVAL_BUDGET_SECONDS - 4.0)
    sup.save()
    sup.finalize_report()
    assert launch_calls == []
    fin = json.loads((svc.root / "finalization.json").read_text(encoding="utf-8"))
    assert fin.get("error") is None
    events = (sup.directory / "events.jsonl").read_text(encoding="utf-8")
    assert "finalization_skipped_low_budget" in events

    # Case 3: Attempt 0 consumes remaining budget and exits non-zero -> no 18ms attempt-1 crash.
    sup2, svc2 = None, None
    svc2, sup2 = _make_study(tmp_path, name="attempt0_exhausts", wall_seconds=1800.0)
    (svc2.work / "calc.py").write_text("print('ok')\n", encoding="utf-8")
    assert svc2.run("calc.py", timeout=30, stage="exploration")["status"] == "succeeded"
    (svc2.work / "RESULTS.md").write_text("# Report\n", encoding="utf-8")
    attempts: list[int] = []

    def timeout_on_first(directory: Path, prompt: str, **kw: Any) -> int:
        attempts.append(1)
        sup2.launch_deadline = time.time() + 1.0
        return 124

    monkeypatch.setattr(sup2, "launch", timeout_on_first)
    sup2.launch_deadline = time.time() + 60.0
    assert run_consolidated_evaluation(sup2) is None
    assert len(attempts) == 1


def _make_capability_dir(tmp_path: Path) -> Path:
    rt = tmp_path / "cap_rt"
    (rt / "bin").mkdir(parents=True)
    py_link = rt / "bin/python"
    py_link.symlink_to(sys.executable)
    cap_dir = tmp_path / "caps"
    cap_dir.mkdir()
    (cap_dir / "cpu-dft-7.4.json").write_text(
        json.dumps(
            {
                "runtime_root": str(rt),
                "executable": "bin/python",
                "device_paths": [],
                "manifest": {
                    "schema_version": "0.1.0",
                    "name": "cpu-dft-7.4",
                    "version": "1.0",
                    "skill": "quantum-espresso",
                    "executable_kind": "python",
                    "description": "Test CPU DFT capability",
                },
            }
        ),
        encoding="utf-8",
    )
    return cap_dir


def test_cpu_capability_runs_concurrently_without_gpu_lock_and_accepts_local_resources(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """CPU capabilities & plain Python never serialize behind gpu-0.lock on 1-GPU hosts."""
    monkeypatch.setenv("CUDA_VISIBLE_DEVICES", "0")
    monkeypatch.setenv("SIMJECTURE_STUDY_PROFILE", "frontier")
    cap_dir = _make_capability_dir(tmp_path)
    svc = ResearchService.create(
        tmp_path / "cpu_par",
        "CPU DFT sweeps run in parallel.",
        wall_seconds=300.0,
        capabilities=cap_dir,
        execution_backend="process-cooperative",
        max_total_bytes=24 * 1024**3,
    )
    slots = {"gpu_ids": ["0"], "gpu_count": 1, "cpu_slots": 4, "cpus_per_slot": 2}
    assert svc._local_job_needs_gpu({"binding": {"capability": "cpu-dft-7.4"}}, slots) is False
    assert svc._local_job_needs_gpu({"binding": {"capability": None}}, slots) is False
    assert (
        svc._local_job_needs_gpu(
            {"binding": {"capability": "cpu-dft-7.4"}, "resources": {"cpus": 4, "gpus": 0}},
            slots,
        )
        is False
    )
    from types import SimpleNamespace

    from conjecture_solver.mvp_skills import MVPCapabilityRegistry

    assert (
        svc._local_job_needs_gpu(
            {"binding": {"capability": "cpu-dft-7.4"}, "resources": {"cpus": 2, "gpus": 1}},
            slots,
        )
        is True
    )
    orig_discover = MVPCapabilityRegistry.discover
    monkeypatch.setattr(
        MVPCapabilityRegistry,
        "discover",
        classmethod(
            lambda cls, root, names=None: (
                SimpleNamespace(get=lambda n: SimpleNamespace(device_paths=["/dev/nvidia0"]))
                if names == ("gpu-sim-1.0",)
                else orig_discover(root, names=names)
            )
        ),
    )
    assert svc._local_job_needs_gpu({"binding": {"capability": "gpu-sim-1.0"}}, slots) is True
    monkeypatch.setattr(MVPCapabilityRegistry, "discover", orig_discover)
    # Ensure 3 CPU slots are available even on 2-4 core CI runners so gpu-0.lock absence is tested.
    monkeypatch.setenv("SIMJECTURE_CPU_SLOTS", "3")
    # Launch 3 concurrent CPU capability runs with local resources={cpus:2, gpus:0}!
    (svc.work / "sleep_run.py").write_text(
        "import json, sys, time\n"
        "from pathlib import Path\n"
        "t0 = time.time(); time.sleep(0.8); t1 = time.time()\n"
        "Path('timing.json').write_text(json.dumps({'tag': sys.argv[1], 't0': t0, 't1': t1}))\n",
        encoding="utf-8",
    )
    recs = [
        svc.run(
            "sleep_run.py",
            args=[f"job{i}"],
            capability="cpu-dft-7.4",
            resources={"cpus": 2, "gpus": 0},
            stage="evidence",
            timeout=30,
            wait=False,
        )
        for i in range(3)
    ]
    deadline = time.time() + 20.0
    while time.time() < deadline:
        done = [svc._read("experiments", r["id"]) for r in recs]
        if all(d["status"] not in {"queued", "running"} for d in done):
            break
        time.sleep(0.05)
    done = [svc._read("experiments", r["id"]) for r in recs]
    assert all(d["status"] == "succeeded" for d in done), done
    assert not (svc.root / "compute_slots/gpu-0.lock").exists()
    timings = [
        json.loads((svc.root / "experiments" / d["id"] / "workspace/timing.json").read_text())
        for d in done
    ]
    # All 3 overlapped concurrently (max(t0) < min(t1)) rather than running serially!
    assert max(t["t0"] for t in timings) < min(t["t1"] for t in timings)


def test_frontier_profile_skips_midrun_method_oversight_raises_storage_and_slims_cap_prompt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    from conjecture_solver import execution
    from conjecture_solver.research_review_runner import is_worker_checkpoint_requested
    from conjecture_solver.study import configure_parser, prepare_study_launch

    monkeypatch.setattr(execution, "require_execution_backend", lambda _: {"available": True})
    monkeypatch.delenv("SIMJECTURE_CONSOLIDATED_EVAL", raising=False)
    monkeypatch.delenv("SIMJECTURE_UNHOBBLE_CORE", raising=False)
    monkeypatch.delenv("SIMJECTURE_LEAN_AUTONOMOUS", raising=False)
    monkeypatch.delenv("SIMJECTURE_STUDY_PROFILE", raising=False)

    cap_dir = _make_capability_dir(tmp_path)
    hyp = tmp_path / "hyp.txt"
    hyp.write_text("NiO AFM-II is stabilized by U=5.0 eV.", encoding="utf-8")
    inst = tmp_path / "inst.txt"
    inst.write_text("Compute EOS and magnetic ordering.", encoding="utf-8")
    parser = argparse.ArgumentParser()
    configure_parser(parser)
    args = parser.parse_args(
        [
            "--campaign",
            str(tmp_path / "frontier_cap_study"),
            "--hypothesis-file",
            str(hyp),
            "--instructions-file",
            str(inst),
            "--wall-seconds",
            "1800",
            "--capabilities",
            str(cap_dir),
            "--execution-backend",
            "process-cooperative",
            "--backend",
            "agy",
            "--executable",
            sys.executable,
            "--model",
            "gemini-4-neon-medium",
            "--judge-model",
            "gemini-4-neon-medium",
            "--profile",
            "frontier",
        ]
    )
    prepared = prepare_study_launch(args)
    svc = prepared.service
    assert svc.storage_limits()["max_total_bytes"] >= 24 * 1024**3

    sup = ResearchSupervisor(
        argparse.Namespace(
            campaign=svc.root,
            state_dir=svc.root / "supervisor",
            instructions_file=inst,
            backend="agy",
            executable=sys.executable,
            model="gemini-4-neon-medium",
            judge_model="gemini-4-neon-medium",
            wall_seconds=1800.0,
            turn_seconds=600.0,
            director_enabled=False,
            profile="frontier",
        )
    )
    prompt = sup._full_prompt()
    assert "cpu-dft-7.4" in prompt
    assert "quantum-espresso/SKILL.md" in prompt
    assert "Experimental solver development is ALLOWED" not in prompt
    assert "Submit `lab.method(" not in (svc.work / "RESEARCH_GUIDE.md").read_text()

    # Direct stage='evidence' succeeds without mid-run lab.method() block!
    (svc.work / "run_eos.py").write_text("print('eos ok')\n", encoding="utf-8")
    ev = svc.run("run_eos.py", capability="cpu-dft-7.4", stage="evidence", timeout=30)
    assert ev["status"] == "succeeded"

    # Voluntary lab.method() records cleanly without queuing mid-run oversight or SIGTERM.
    m = svc.method(
        source="run_eos.py",
        capability="cpu-dft-7.4",
        model="PBE+U",
        geometry="NiO AFM-II",
        observable="a0, B0",
        validation="smoke",
        rationale="Direct DFT+U production",
        validation_experiments=[ev["id"]],
    )
    assert m["status"] == "recorded"
    assert is_worker_checkpoint_requested(sup) is False
    pkt = build_consolidated_packet(sup)
    assert any(rm["id"] == m["id"] for rm in pkt.get("recorded_methods", []))

    # Explicit require_method_review=True or legacy profile still enforces Submit lab.method!
    svc_leg = ResearchService.create(
        tmp_path / "legacy_cap_study",
        "Legacy method check.",
        wall_seconds=300.0,
        capabilities=cap_dir,
        execution_backend="process-cooperative",
    )
    (svc_leg.work / "run_eos.py").write_text("print('eos ok')\n", encoding="utf-8")
    with pytest.raises(ValueError, match="Submit lab.method"):
        svc_leg.run(
            "run_eos.py",
            outputs=["out.txt"],
            capability="cpu-dft-7.4",
            stage="evidence",
            timeout=30,
        )


def test_bug6_paused_external_error_and_unhandled_exit_terminate_local_experiments(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """Exiting on ProviderFailure (403), 3x errors, or KeyboardInterrupt leaves zero orphans."""
    from conjecture_solver.mvp_launch import ProcessIdentity, process_identity_matches
    from conjecture_solver.provider_retry import ProviderFailure

    # Case 1: Non-retryable ProviderFailure (403 permission) terminates active local job cleanly.
    svc1, sup1 = _make_study(tmp_path, name="bug6_403", wall_seconds=300.0)
    (svc1.work / "sleeper.py").write_text("import time\ntime.sleep(60)\n", encoding="utf-8")
    rec1 = svc1.run("sleeper.py", stage="exploration", timeout=60, wait=False)
    ident1 = ProcessIdentity.model_validate(rec1["worker_identity"])
    assert process_identity_matches(ident1)

    def raise_403(directory: Path, prompt: str, **kw: Any) -> int:
        raise ProviderFailure("permission", returncode=1)

    monkeypatch.setattr(sup1, "launch", raise_403)
    try:
        rc = sup1.run()
        assert rc == 1
        assert sup1.state["status"] == "paused_external_error"
        assert not process_identity_matches(ident1)
        assert svc1._read("experiments", rec1["id"])["status"] == "cancelled"
    finally:
        svc1.cancel_active()

    # Case 2: Unhandled KeyboardInterrupt terminates active local job via finally cleanup.
    svc2, sup2 = _make_study(tmp_path, name="bug6_sigint", wall_seconds=300.0)
    (svc2.work / "sleeper.py").write_text("import time\ntime.sleep(60)\n", encoding="utf-8")
    rec2 = svc2.run("sleeper.py", stage="exploration", timeout=60, wait=False)
    ident2 = ProcessIdentity.model_validate(rec2["worker_identity"])
    assert process_identity_matches(ident2)

    def raise_kb(directory: Path, prompt: str, **kw: Any) -> int:
        raise KeyboardInterrupt("aborted")

    monkeypatch.setattr(sup2, "launch", raise_kb)
    try:
        with pytest.raises(KeyboardInterrupt):
            sup2.run()
        assert not process_identity_matches(ident2)
        assert svc2._read("experiments", rec2["id"])["status"] == "cancelled"
    finally:
        svc2.cancel_active()

    # Case 3: Intentional operator pause preserves active local experiment cleanly.
    svc3, sup3 = _make_study(tmp_path, name="bug6_pause", wall_seconds=300.0)
    (svc3.work / "sleeper.py").write_text("import time\ntime.sleep(60)\n", encoding="utf-8")
    rec3 = svc3.run("sleeper.py", stage="exploration", timeout=60, wait=False)
    ident3 = ProcessIdentity.model_validate(rec3["worker_identity"])
    assert process_identity_matches(ident3)
    (sup3.directory / "control.json").write_text(json.dumps({"command": "pause"}))
    try:
        assert sup3.run() == 0
        assert sup3.state["status"] == "paused"
        assert process_identity_matches(ident3)
        assert svc3._read("experiments", rec3["id"])["status"] in {"queued", "running"}
    finally:
        svc3.cancel_active()
        assert not process_identity_matches(ident3)


def test_bug7a_inactivity_timer_defers_while_local_experiment_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """Active running experiments defer CLI & ACP inactivity timeouts without false kills."""
    import stat

    from conjecture_solver.supervisor_acp import _make_acp_stop_checker

    fake_agy = tmp_path / "slow-agy"
    fake_agy.write_text(
        f"#!{sys.executable}\n"
        "import json, time\n"
        "time.sleep(0.85)\n"
        "print(json.dumps({'event':'result','result':{'conversation_id':'c1','status':'SUCCESS',"
        "'response':'ok','usage':{'input_tokens':10,'output_tokens':5}}}))\n",
        encoding="utf-8",
    )
    fake_agy.chmod(fake_agy.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)

    svc, sup = _make_study(tmp_path, name="bug7a_active_exp", wall_seconds=300.0)
    sup.args.executable = str(fake_agy)
    sup.args.turn_seconds = 0.35
    sup.launch_poll_seconds = 0.05

    # Active running experiment prevents false inactivity kill during 0.85s quiet wait.
    (svc.root / "experiments/exp_live.json").write_text(
        json.dumps({"id": "exp_live", "status": "running", "created_at": time.time()})
    )
    assert svc.has_active_experiments() is True
    t1 = sup.directory / "turn-active"
    t1.mkdir()
    assert sup.launch(t1, "wait for active experiment") == 0

    # ACP stop-checker also defers inactivity while has_active_experiments() is True.
    state_bag: dict[str, Any] = {
        "activity_bumped": False,
        "judge_violation": None,
        "turn_timed_out": False,
        "interruption_reason": None,
    }
    stop_fn = _make_acp_stop_checker(
        sup, t1, judge=False, unbounded=False, duration=0.05, state_bag=state_bag
    )
    time.sleep(0.08)
    assert stop_fn() is False

    # Once experiment completes, inactivity timer fires cleanly on a quiet worker.
    (svc.root / "experiments/exp_live.json").write_text(
        json.dumps({"id": "exp_live", "status": "succeeded", "created_at": time.time()})
    )
    assert svc.has_active_experiments() is False
    t2 = sup.directory / "turn-idle"
    t2.mkdir()
    assert sup.launch(t2, "idle without experiment") == 124
    events = (sup.directory / "events.jsonl").read_text(encoding="utf-8")
    assert '"reason": "inactivity"' in events


def test_bug7b_frontier_finalization_runway_skips_empty_judge_and_caps_cpu_slots(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """Frontier defers early kill when report missing, avoids empty judge, caps CPU slots=4."""
    from contextlib import ExitStack

    from conjecture_solver import execution
    from conjecture_solver.research_experiments import FRONTIER_MAX_CONCURRENT_LOCAL_CPU_RUNS

    monkeypatch.setenv("SIMJECTURE_CONSOLIDATED_EVAL", "1")
    monkeypatch.setenv("SIMJECTURE_UNHOBBLE_CORE", "1")
    svc, sup = _make_study(
        tmp_path, name="bug7b_runway", wall_seconds=1800.0, report_reserve_seconds=120.0
    )
    now = time.time()
    # 100s remain (past compute_deadline = deadline-120s, before deadline-75s): no report yet!
    sup.state["deadline"] = now + 100.0
    sup.service.manifest["deadline"] = now + 100.0
    sup.service.manifest["finalization_policy"] = {
        "reserve_seconds": 120.0,
        "compute_deadline": now - 20.0,
    }
    assert sup.finalization_due() is False
    # Writing RESULTS.md makes finalization_due() True immediately so cold judge gets full 100s.
    (svc.work / "RESULTS.md").write_text("# Report\n\nVerified.\n", encoding="utf-8")
    assert sup.finalization_due() is True
    (svc.work / "RESULTS.md").unlink()
    # Past deadline - 75s, finalization_due() becomes True even without report.
    sup.state["deadline"] = now + 70.0
    assert sup.finalization_due() is True

    # Finalize with 115s left and no report: draft gets >80s (not 45s) & empty dir skips judge!
    sup.state["deadline"] = time.time() + 120.0
    draft_windows: list[float] = []
    judge_calls: list[int] = []
    monkeypatch.setattr(sup, "_draft_report", lambda p, secs: draft_windows.append(secs))
    monkeypatch.setattr(
        "conjecture_solver.consolidated_evaluator.run_consolidated_evaluation",
        lambda _s: judge_calls.append(1),
    )
    sup.finalize_report()
    assert len(draft_windows) == 1 and draft_windows[0] >= 85.0
    assert judge_calls == []
    assert "consolidated_eval_skipped_no_report" in (sup.directory / "events.jsonl").read_text()

    # Frontier default concurrent local CPU slots capped cleanly at 4 (24 CPUs -> 6 CPUs/slot).
    monkeypatch.delenv("SIMJECTURE_CPU_SLOTS", raising=False)
    monkeypatch.delenv("SIMJECTURE_LOCAL_MAX_COMPUTE_SLOTS", raising=False)
    monkeypatch.setattr("os.cpu_count", lambda: 24)
    assert FRONTIER_MAX_CONCURRENT_LOCAL_CPU_RUNS == 4
    with ExitStack() as stack:
        leases = [
            stack.enter_context(
                execution.local_compute_slot(
                    tmp_path / "slots",
                    job_id=f"j{i}",
                    needs_gpu=False,
                    max_cpu_slots=FRONTIER_MAX_CONCURRENT_LOCAL_CPU_RUNS,
                    poll_seconds=0.01,
                )
            )
            for i in range(4)
        ]
        assert [lease["slot_id"] for lease in leases] == [0, 1, 2, 3]
        assert all(lease["cpus_per_slot"] == 6 for lease in leases)
        with (
            pytest.raises(TimeoutError),
            execution.local_compute_slot(
                tmp_path / "slots",
                job_id="j4",
                needs_gpu=False,
                max_cpu_slots=FRONTIER_MAX_CONCURRENT_LOCAL_CPU_RUNS,
                deadline=time.time() + 0.04,
                poll_seconds=0.01,
            ),
        ):
            pass
