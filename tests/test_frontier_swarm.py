"""Unit and parallel mock integration tests for `--profile frontier --swarm`."""

from __future__ import annotations

import argparse
import json
import stat
import sys
import time
from pathlib import Path

from conjecture_solver._study_status.usage import aggregate_study_usage
from conjecture_solver.research_review_runner import is_worker_checkpoint_requested
from conjecture_solver.research_service import ResearchService
from conjecture_solver.research_supervisor import ResearchSupervisor
from conjecture_solver.research_swarm_staging import _build_worker_prompt
from conjecture_solver.research_swarm_worker import _make_swarm_runner
from conjecture_solver.study_cli import configure_parser
from conjecture_solver.study_contract import prepare_study_launch


def _make_executable(tmp_path: Path, body: str, name: str = "mock-agy") -> Path:
    exe = tmp_path / name
    exe.write_text(f"#!{sys.executable}\n{body}\n", encoding="utf-8")
    exe.chmod(exe.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return exe


def test_frontier_swarm_cli_contract_and_concise_prompt_hint(tmp_path: Path) -> None:
    fake_agy = _make_executable(tmp_path, "import sys; sys.exit(0)")
    hyp = tmp_path / "hyp.txt"
    inst = tmp_path / "inst.txt"
    hyp.write_text("Commission 4 independent subsystems.", encoding="utf-8")
    inst.write_text("Decompose and verify all 4 subsystems.", encoding="utf-8")
    parser = argparse.ArgumentParser()
    configure_parser(parser)

    # 1. --profile frontier WITHOUT --swarm keeps swarm OFF and omits swarm hint
    c_off = tmp_path / "frontier_no_swarm"
    args_off = parser.parse_args(
        [
            "--campaign",
            str(c_off),
            "--hypothesis-file",
            str(hyp),
            "--instructions-file",
            str(inst),
            "--backend",
            "agy",
            "--model",
            "gemini-4-neon-medium",
            "--executable",
            str(fake_agy),
            "--execution-backend",
            "process-cooperative",
            "--capabilities",
            "none",
            "--profile",
            "frontier",
        ]
    )
    prepare_study_launch(args_off)
    sup_off = ResearchSupervisor(args_off)
    assert sup_off.service.manifest["swarm_policy"]["enabled"] is False
    prompt_off = sup_off._full_prompt()
    assert "lab.swarm_spawn" not in prompt_off

    # 2. --profile frontier --swarm enables uncapped swarm + concise <=300ch 4-method hint
    c_on = tmp_path / "frontier_with_swarm"
    args_on = parser.parse_args(
        [
            "--campaign",
            str(c_on),
            "--hypothesis-file",
            str(hyp),
            "--instructions-file",
            str(inst),
            "--backend",
            "agy",
            "--model",
            "gemini-4-neon-medium",
            "--executable",
            str(fake_agy),
            "--execution-backend",
            "process-cooperative",
            "--capabilities",
            "none",
            "--profile",
            "frontier",
            "--swarm",
        ]
    )
    prepare_study_launch(args_on)
    sup_on = ResearchSupervisor(args_on)
    policy = sup_on.service.manifest["swarm_policy"]
    assert policy["enabled"] is True and policy["max_workers"] is None
    prompt_on = sup_on._full_prompt()
    swarm_lines = [line for line in prompt_on.splitlines() if "Parallel swarm" in line]
    assert len(swarm_lines) == 1
    assert len(swarm_lines[0]) <= 300
    for method in ("lab.swarm_spawn", "lab.swarm_wait", "lab.swarm_status", "lab.swarm_import"):
        assert method in swarm_lines[0]
    lab_src = (sup_on.service.work / "lab.py").read_text(encoding="utf-8")
    for method in ("def swarm_spawn", "def swarm_launch", "def swarm_wait"):
        assert method in lab_src


def test_swarm_subworker_lean_prompt_stable_add_dir_dir_inputs_and_no_sigterm(
    tmp_path: Path,
) -> None:
    campaign = tmp_path / "swarm_unit"
    svc = ResearchService.create(
        campaign,
        "Commission 4 modules.",
        wall_seconds=900.0,
        execution_backend="process-cooperative",
        swarm_enabled=True,
    )
    svc.freeze_protocol("Commission sub1.")
    manifest = dict(svc.manifest, harness_profile="frontier")
    (campaign / "research.json").write_text(json.dumps(manifest), encoding="utf-8")
    svc.manifest = manifest

    # Create a directory sub-package with __pycache__ noise
    sub1 = svc.work / "sub1_heat"
    (sub1 / "__pycache__").mkdir(parents=True)
    (sub1 / "solver.py").write_text("VALUE = 42\n", encoding="utf-8")
    (sub1 / "diag.py").write_text("OK = True\n", encoding="utf-8")
    (sub1 / "__pycache__" / "solver.cpython-312.pyc").write_bytes(b"junk")

    # Directory entry in input_files expands cleanly to regular files (skipping __pycache__)
    swarm = svc.swarm_spawn(
        [
            {
                "name": "heat-worker",
                "role": "solver",
                "task": "Fix heat solver and verify convergence.",
                "completion_criteria": "Write heat_metrics.json with error < 1e-4.",
                "outputs": ["heat_metrics.json"],
                "input_files": ["sub1_heat"],
            }
        ],
        title="Subsystem swarm",
    )
    wid = swarm["members"][0]["id"]
    wrec = svc._read("swarm_workers", wid)
    assert sorted(wrec["input_files"]) == ["sub1_heat/diag.py", "sub1_heat/solver.py"]
    wrec["deadline"] = time.time() + 400.0
    swarm_rec = json.loads((campaign / "swarms" / swarm["id"] / "swarm.json").read_text())

    # Lean sub-worker prompt has ZERO countdowns and avoids verbose JSON schema bloat
    ws = campaign / wrec["workspace"]
    ws.mkdir(parents=True, exist_ok=True)
    prompt_frontier = _build_worker_prompt(swarm_rec, wrec, ws, [], manifest=manifest)
    prompt_legacy = _build_worker_prompt(
        swarm_rec, wrec, ws, [], manifest={"harness_profile": "legacy"}
    )
    assert "Time remaining:" not in prompt_frontier
    assert "HELPER_RESULT.json" in prompt_frontier
    assert len(prompt_frontier) < len(prompt_legacy) * 0.55

    # Runner inherits explicit stable_add_dir pointing to supervisor_dir
    sup_dir = campaign / wrec["worker_dir"] / "supervisor"
    sup_dir.mkdir(parents=True, exist_ok=True)
    runner = _make_swarm_runner(
        service=svc,
        member_id=wid,
        record=wrec,
        swarm_dir=campaign / "swarms" / swarm["id"],
        worker_dir=campaign / wrec["worker_dir"],
        supervisor_dir=sup_dir,
        options={"backend": "agy", "model": "gemini-4-neon-medium"},
    )
    assert runner.args.stable_add_dir == str(sup_dir.resolve())

    # Async lab.wait on swarm_workers does NOT trigger premature review_handoff SIGTERM under D2
    inst = tmp_path / "inst.txt"
    inst.write_text("Commission sub1.", encoding="utf-8")
    sup = ResearchSupervisor(
        argparse.Namespace(
            campaign=campaign,
            state_dir=campaign / "supervisor",
            instructions_file=inst,
            backend="agy",
            model="gemini-4-neon-medium",
            judge_model="gemini-4-neon-medium",
            wall_seconds=900.0,
            turn_seconds=60.0,
            director_enabled=False,
            quiet=True,
        )
    )
    svc.wait("Wait for parallel swarm worker", swarm_workers=[swarm["id"]])
    assert is_worker_checkpoint_requested(sup) is False

    # Drain countdown notice is suppressed under --profile frontier
    manifest["finalization_policy"] = {"compute_deadline": time.time() + 30.0}
    svc.manifest = manifest
    wrec["status"] = "running"
    (campaign / "swarm_workers" / f"{wid}.json").write_text(json.dumps(wrec), encoding="utf-8")
    sup._maybe_send_swarm_drain_notice(time.time())
    assert svc._read("swarm_workers", wid)["drain_notified"] is False


_MOCK_SWARM_AGY = """\
import json, os, sys, time
from pathlib import Path

cwd = Path.cwd()
argv = sys.argv[1:]
prompt = argv[argv.index("--print") + 1] if "--print" in argv else ""
add_dirs = [argv[i + 1] for i, a in enumerate(argv) if a == "--add-dir" and i + 1 < len(argv)]

def emit(cid, response, inp, cache, out):
    ev = {
        "event": "result",
        "result": {
            "conversation_id": cid,
            "status": "SUCCESS",
            "response": response,
            "usage": {"input_tokens": inp, "cache_read_tokens": cache, "output_tokens": out},
        },
    }
    sys.stdout.write(json.dumps(ev) + "\\n")
    sys.stdout.flush()

if "independent, skeptical scientific evaluator" in prompt:
    verdict = {
        "decision": "approved",
        "original_disposition": "supported",
        "repair_disposition": "not_applicable",
        "scientific_rigor_ok": True,
        "provenance_ok": True,
        "report_ok": True,
        "rationale": "All 4 parallel subsystem deliverables and synthesis verified cleanly.",
        "blocking_issues": [],
        "priority_fixes": [],
    }
    emit("conv-judge-1", json.dumps(verdict), 200, 100, 40)
    sys.exit(0)

if (cwd / "CONTEXT.json").is_file():
    ctx = json.loads((cwd / "CONTEXT.json").read_text(encoding="utf-8"))
    name = ctx["member_name"]
    assert "Time remaining:" not in prompt, f"Countdown leaked into {name}"
    assert any(d.endswith("/supervisor") for d in add_dirs), f"Unstable add_dir: {add_dirs}"
    time.sleep(0.05)
    out_file = ctx["outputs"][0]
    (cwd / out_file).write_text(
        json.dumps({"subsystem": name, "ok": True, "t": time.time()}),
        encoding="utf-8",
    )
    (cwd / "HELPER_RESULT.json").write_text(
        json.dumps({
            "status": "completed",
            "summary": f"{name} commissioned cleanly.",
            "artifacts": [out_file],
            "unresolved": [],
        }),
        encoding="utf-8",
    )
    emit(f"conv-swarm-{name}", f"{name} done", 150, 50, 25)
    sys.exit(0)

# Leader Turn 1: spawn 4 parallel workers, block on lab.swarm_wait, import, synthesize, submit
sys.path.insert(0, str(cwd))
from lab import lab

members = [
    {
        "name": f"sub{i}",
        "role": "solver",
        "task": f"Commission subsystem {i} and emit metrics.",
        "completion_criteria": f"Write sub{i}_metrics.json.",
        "outputs": [f"sub{i}_metrics.json"],
        "input_files": [f"sub{i}"],
    }
    for i in range(1, 5)
]
t0 = time.monotonic()
s = lab.swarm_spawn(members, title="4-way parallel commissioning")
res = lab.swarm_wait(s["id"], timeout=60, poll_seconds=0.05)
elapsed = time.monotonic() - t0
assert res["status"] == "completed", res
assert res["counts"]["succeeded"] == 4
assert res["timed_out"] is False
for m in res["members"]:
    lab.swarm_import(
        s["id"], m["id"], f"{m['name']}_metrics.json", f"{m['name']}_metrics.json", overwrite=True
    )
(cwd / "reproduce_all.py").write_text(
    "import json\\nfrom pathlib import Path\\n"
    "vals = {f'sub{i}': json.loads(Path(f'sub{i}_metrics.json').read_text()) "
    "for i in range(1, 5)}\\n"
    "Path('system_metrics.json').write_text("
    "json.dumps({'all_ok': True, 'count': len(vals)}))\\n",
    encoding="utf-8",
)
rec = lab.run("reproduce_all.py", timeout=30, sync_outputs=True)
assert rec["status"] == "succeeded", rec
(cwd / "RESULTS.md").write_text(
    f"# Summary\\nCommissioned 4 subsystems in {elapsed:.2f}s ({rec['id']}).\\n",
    encoding="utf-8",
)
lab.submit(
    summary="Commissioned all 4 subsystems via parallel swarm.",
    report="RESULTS.md",
    evidence=[rec["id"]],
    disposition="supported",
)
emit("conv-leader-1", "All 4 subsystems commissioned.", 500, 300, 80)
"""


def test_frontier_four_way_parallel_swarm_end_to_end_usage_and_completion(
    tmp_path: Path,
) -> None:
    fake_agy = _make_executable(tmp_path, _MOCK_SWARM_AGY, name="mock-swarm-agy")
    hyp = tmp_path / "hyp.txt"
    inst = tmp_path / "inst.txt"
    hyp.write_text("Commission 4 independent physical subsystems.", encoding="utf-8")
    inst.write_text(
        "Produce `system_metrics.json` and `RESULTS.md` in the workspace.", encoding="utf-8"
    )
    campaign = tmp_path / "parallel_swarm_study"

    parser = argparse.ArgumentParser()
    configure_parser(parser)
    args = parser.parse_args(
        [
            "--campaign",
            str(campaign),
            "--hypothesis-file",
            str(hyp),
            "--instructions-file",
            str(inst),
            "--backend",
            "agy",
            "--model",
            "gemini-4-neon-medium",
            "--executable",
            str(fake_agy),
            "--execution-backend",
            "process-cooperative",
            "--capabilities",
            "none",
            "--profile",
            "frontier",
            "--swarm",
            "--wall-seconds",
            "300",
            "--turn-seconds",
            "60",
            "--quiet",
        ]
    )
    prepared = prepare_study_launch(args)
    for i in range(1, 5):
        pkg = prepared.service.work / f"sub{i}"
        pkg.mkdir()
        (pkg / "solver.py").write_text(f"SUB = {i}\n", encoding="utf-8")

    sup = ResearchSupervisor(args)
    sup.launch_poll_seconds = 0.02
    rc = sup.run()
    assert rc == 0
    assert sup.state["status"] == "completed"
    assert json.loads((prepared.service.work / "system_metrics.json").read_text()) == {
        "all_ok": True,
        "count": 4,
    }

    # Verify all 6 response.json files (leader + 4 parallel swarm workers + 1 cold judge) exist
    # inside campaign/ with 6 distinct conversation_ids for transparent token accounting!
    response_files = sorted(campaign.rglob("response.json"))
    cids: set[str] = set()
    for rf in response_files:
        for line in rf.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            ev = json.loads(line)
            cid = (ev.get("result") or {}).get("conversation_id")
            if cid:
                cids.add(cid)
    assert cids == {
        "conv-leader-1",
        "conv-swarm-sub1",
        "conv-swarm-sub2",
        "conv-swarm-sub3",
        "conv-swarm-sub4",
        "conv-judge-1",
    }

    # Verify supervisor usage rollup accounts for worker + 4 swarm_workers + reviewer cleanly!
    totals, details, _ = aggregate_study_usage(
        campaign, sup.directory, sup.state, mode="minimal", status="completed"
    )
    assert details["by_role"]["worker"]["uncached_input_tokens"] == 500
    assert details["by_role"]["swarm_worker"]["uncached_input_tokens"] == 600  # 4 * 150
    assert details["by_role"]["reviewer"]["uncached_input_tokens"] == 200
    assert totals["input_tokens"] == (500 + 300) + 4 * (150 + 50) + (200 + 100)
    assert totals["output_tokens"] == 80 + 4 * 25 + 40
