"""Comprehensive tests for autonomous swarm workers, compute slots, retry/cooldown, and recovery."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import signal
import subprocess
import sys
import threading
import time
from contextlib import suppress
from pathlib import Path

import pytest

from conjecture_solver.execution import detect_local_compute_slots, local_compute_slot
from conjecture_solver.mvp_launch import (
    ProcessIdentity,
    process_identity_matches,
    read_process_identity,
    write_supervisor_record,
)
from conjecture_solver.provider_retry import (
    ProviderFailure,
    clear_provider_cooldown,
    jittered_retry_delay,
    provider_cooldown_remaining,
    provider_failure,
    record_provider_cooldown,
    retry_delay,
)
from conjecture_solver.research_helper_runtime import (
    owned_alive,
    recover_usage,
    stop_native,
    supervisor_alive,
)
from conjecture_solver.research_limits import configure_limits
from conjecture_solver.research_service import ResearchService, put
from conjecture_solver.research_supervisor import ResearchSupervisor
from conjecture_solver.research_swarm import (
    SWARM_WORKER_ACTIVE,
    active_swarm_usage_overlay,
    finish_swarm_worker,
    read_swarm_status,
)


def _wait_until(predicate, timeout: float = 20.0):
    until = time.monotonic() + timeout
    delay = 0.01
    while time.monotonic() < until:
        value = predicate()
        if value:
            return value
        time.sleep(min(delay, max(0.0, until - time.monotonic())))
        delay = min(delay * 2.0, 0.05)
    pytest.fail("Condition did not become true before timeout")


def _python_s_shebang() -> str:
    if " " not in sys.executable and len(sys.executable) < 110:
        return f"#!{sys.executable} -S\n"
    return f"#!{sys.executable}\n"


def _sleep_command(seconds: int = 60) -> list[str]:
    sleep_bin = shutil.which("sleep")
    if sleep_bin:
        return [sleep_bin, str(seconds)]
    return [sys.executable, "-S", "-c", f"import time; time.sleep({seconds})"]


def _sh_backend(tmp_path: Path, body: str, *, name: str) -> dict:
    executable = tmp_path / name
    executable.write_text(
        "#!/bin/sh\n"
        'tid=$(basename "$(dirname "$PWD")")\n'
        'printf \'{"type":"thread.started","thread_id":"%s"}\\n\' "$tid"\n'
        + body,
        encoding="utf-8",
    )
    executable.chmod(0o700)
    return {
        "backend": "codex",
        "model": "fixture",
        "executable": str(executable),
        "launch_poll_seconds": 0.05,
    }


def _make_study(tmp_path: Path, *, wall_seconds: float = 600.0, **kwargs):
    service = ResearchService.create(
        tmp_path / "study",
        "Verify autonomous swarm execution and isolation guarantees.",
        wall_seconds=wall_seconds,
        **kwargs,
    )
    (service.work / "calc.py").write_text("VALUE = 42\n", encoding="utf-8")
    instructions = tmp_path / "instructions.txt"
    instructions.write_text("Run bounded autonomous research.", encoding="utf-8")
    args = argparse.Namespace(
        campaign=service.root,
        state_dir=service.root / "supervisor",
        wall_seconds=wall_seconds,
        instructions_file=instructions,
        backend="codex",
        model="fixture",
        judge_model="fixture",
        director_enabled=False,
    )
    sup = ResearchSupervisor(args)
    return sup, service


def _fake_backend(tmp_path: Path, body: str, *, name: str = "swarm-backend") -> dict:
    executable = tmp_path / name
    executable.write_text(
        _python_s_shebang()
        + "import json, os, sys, time\n"
        "from pathlib import Path\n"
        "tid = Path.cwd().parent.name\n"
        "print(json.dumps({'type': 'thread.started', 'thread_id': tid}), flush=True)\n"
        + body
        + "\nprint(json.dumps({'type': 'turn.completed', "
        "'usage': {'input_tokens': 20, 'output_tokens': 5}}), flush=True)\n",
        encoding="utf-8",
    )
    executable.chmod(0o700)
    return {
        "backend": "codex",
        "model": "fixture",
        "executable": str(executable),
        "launch_poll_seconds": 0.05,
    }


def test_uncapped_35_worker_burst_dag_upstream_staging_and_usage_rollup(tmp_path):
    sup, service = _make_study(tmp_path)
    members = [
        {
            "name": f"analyst-{idx:02d}",
            "role": "analyst",
            "task": f"Compute shard {idx} from frozen inputs/calc.py and write shard.json",
            "completion_criteria": "Deliver valid shard.json with shard index",
            "outputs": [f"shard_{idx:02d}.json"],
            "timeout_seconds": 45.0,
        }
        for idx in range(34)
    ]
    members.append(
        {
            "name": "synthesizer",
            "role": "synthesizer",
            "task": "Aggregate staged upstream shards into synthesis.json",
            "completion_criteria": (
                "Verify all upstream shards exist under inputs/upstream/ and summarize"
            ),
            "outputs": ["synthesis.json"],
            "depends_on": ["analyst-00", "analyst-17", "analyst-33"],
            "timeout_seconds": 45.0,
        }
    )
    spawned = service.swarm_spawn(
        members,
        title="35-worker uncapped burst",
        objective="Test uncapped concurrent swarm execution and DAG staging.",
        strategy="divide_and_conquer",
        max_concurrent=None,
        input_files=["calc.py"],
        key="burst-35",
    )
    swarm_id = spawned["id"]
    assert spawned["counts"]["total"] == 35
    assert spawned["counts"]["queued"] == 34
    assert spawned["counts"]["waiting"] == 1
    assert service.swarm_spawn(
        members,
        title="35-worker uncapped burst",
        objective="Test uncapped concurrent swarm execution and DAG staging.",
        strategy="divide_and_conquer",
        max_concurrent=None,
        input_files=["calc.py"],
        key="burst-35",
    )["id"] == swarm_id

    options = _fake_backend(
        tmp_path,
        "ctx = json.loads(Path('CONTEXT.json').read_text())\n"
        "assert (Path('inputs/calc.py').stat().st_mode & 0o222) == 0\n"
        "out = ctx['outputs'][0]\n"
        "upstream_files = sorted(str(p.relative_to(Path('inputs'))) "
        "for p in Path('inputs/upstream').rglob('*') if p.is_file()) "
        "if Path('inputs/upstream').is_dir() else []\n"
        "payload = {'member': ctx['member_name'], 'upstream': upstream_files}\n"
        "Path(out).write_text(json.dumps(payload))\n"
        "Path('HELPER_RESULT.json').write_text(json.dumps({\n"
        "  'status': 'completed',\n"
        "  'summary': 'Finished assigned shard cleanly for ' + ctx['member_name'],\n"
        "  'artifacts': [out],\n"
        "  'checks': ['Verified frozen inputs'],\n"
        "  'unresolved': [],\n"
        "}))\n",
    )
    try:
        started_stage0 = service.dispatch_swarms(options, maximum=None)
        assert len(started_stage0) == 34
        _wait_until(
            lambda: service.swarm_status(swarm_id)["counts"]["succeeded"] == 34,
            timeout=30.0,
        )
        mid = service.swarm_status(swarm_id)
        assert mid["counts"]["queued"] == 1
        started_stage1 = service.dispatch_swarms(options, maximum=None)
        assert len(started_stage1) == 1 and started_stage1[0]["name"] == "synthesizer"
        _wait_until(
            lambda: service.swarm_status(swarm_id)["status"] == "completed",
            timeout=20.0,
        )
        readonly = read_swarm_status(service.root, manifest=service.manifest)
        assert readonly["enabled"] is True
        assert readonly["effective_max_workers"] is None
        assert readonly["counts"]["total"] == 35
        assert readonly["counts"]["succeeded"] == 35
        assert readonly["counts"]["active"] == 0
        synth = next(m for m in readonly["swarms"][0]["members"] if m["name"] == "synthesizer")
        synth_data = json.loads((service.root / synth["deliverables"][0]["path"]).read_text())
        assert sorted(synth_data["upstream"]) == [
            "upstream/analyst-00/shard_00.json",
            "upstream/analyst-17/shard_17.json",
            "upstream/analyst-33/shard_33.json",
        ]
        sup._next_swarm_poll = 0.0
        sup.process_swarms(dispatch=False)
        assert len(sup.state["swarm_usage_collected"]) == 35
        assert sum(v["input_tokens"] for v in sup.state["usage_by_thread"].values()) == 35 * 20
        assert set(sup.state["usage_roles_by_thread"].values()) == {"swarm_worker"}
    finally:
        service.cancel_swarms("Test cleanup")


def test_dag_failure_skip_and_retry_preserves_usage_and_unblocks_dependents(tmp_path):
    sup, service = _make_study(tmp_path)
    spawned = service.swarm_spawn(
        [
            {
                "name": "stage0",
                "role": "solver",
                "task": "Produce stage0_out.txt for downstream consumers",
                "completion_criteria": "Write stage0_out.txt",
                "outputs": ["stage0_out.txt"],
            },
            {
                "name": "stage1",
                "role": "analyst",
                "task": "Consume stage0_out.txt and write stage1_out.txt",
                "completion_criteria": "Write stage1_out.txt",
                "outputs": ["stage1_out.txt"],
                "depends_on": ["stage0"],
            },
            {
                "name": "stage2",
                "role": "synthesizer",
                "task": "Consume stage1_out.txt and write stage2_out.txt",
                "completion_criteria": "Write stage2_out.txt",
                "outputs": ["stage2_out.txt"],
                "depends_on": ["stage1"],
            },
        ],
        title="Three stage DAG",
    )
    swarm_id = spawned["id"]
    w0 = next(m["id"] for m in spawned["members"] if m["name"] == "stage0")
    w0_dir = service.root / service._read("swarm_workers", w0)["worker_dir"]
    stale_sup = w0_dir / "supervisor"
    stale_sup.mkdir(parents=True, exist_ok=True)
    put(stale_sup / "state.json", {"worker_cursor": "stale-thread-0"})
    put(w0_dir / "steering.json", {"items": [{"id": "s1", "status": "pending", "message": "old"}]})
    finish_swarm_worker(
        service,
        w0,
        1,
        usage={"usage_by_thread": {"attempt1": {"input_tokens": 50, "output_tokens": 10}}},
    )
    after_fail = service.swarm_status(swarm_id)
    statuses = {m["name"]: m["status"] for m in after_fail["members"]}
    assert statuses == {"stage0": "failed", "stage1": "skipped", "stage2": "skipped"}

    # Process attempt 0 failure BEFORE retrying (reproduces real 1s supervisor polling).
    sup._next_swarm_poll = 0.0
    sup.process_swarms(dispatch=False)
    assert f"{w0}:attempt:0" in sup.state["swarm_usage_collected"]
    assert f"{w0}:attempt:0" in sup.state["swarm_feedback_notified"]
    assert swarm_id in sup.state["swarm_completed_notified"]
    assert sum(v["input_tokens"] for v in sup.state["usage_by_thread"].values()) == 50

    retried = service.swarm_retry(swarm_id, w0, reason="Transient script bug fixed")
    statuses_after_retry = {m["name"]: m["status"] for m in retried["members"]}
    assert statuses_after_retry == {
        "stage0": "queued",
        "stage1": "waiting_deps",
        "stage2": "waiting_deps",
    }
    # Stale supervisor/ was archived and steering.json cleared on retry.
    assert (w0_dir / "supervisor_attempt_0" / "state.json").is_file()
    assert not (w0_dir / "supervisor").exists()
    assert not (w0_dir / "steering.json").exists()
    w0_rec = service._read("swarm_workers", w0)
    assert len(w0_rec["usage_attempts"]) == 1
    assert w0_rec["usage_attempts"][0]["usage_by_thread"]["attempt1"]["input_tokens"] == 50
    # Re-polling while running clears swarm_completed_notified so completion wakes leader again.
    sup._next_swarm_poll = 0.0
    sup.process_swarms(dispatch=False)
    assert swarm_id not in sup.state["swarm_completed_notified"]

    options = _fake_backend(
        tmp_path,
        "ctx = json.loads(Path('CONTEXT.json').read_text())\n"
        "out = ctx['outputs'][0]\n"
        "Path(out).write_text('ok:' + ctx['member_name'])\n"
        "Path('HELPER_RESULT.json').write_text(json.dumps({\n"
        "  'status': 'completed', 'summary': 'Completed ' + ctx['member_name'] + ' cleanly.',\n"
        "  'artifacts': [out], 'checks': ['ok'], 'unresolved': []\n"
        "}))\n",
    )
    try:
        for expected_name in ("stage0", "stage1", "stage2"):
            started = service.dispatch_swarms(options)
            assert len(started) == 1 and started[0]["name"] == expected_name
            wid = started[0]["id"]
            _wait_until(
                lambda wid=wid: service._read("swarm_workers", wid)["status"] == "succeeded",
                timeout=15.0,
            )
        final = service.swarm_status(swarm_id)
        assert final["status"] == "completed"
        assert final["counts"]["succeeded"] == 3
        sup._next_swarm_poll = 0.0
        sup.process_swarms(dispatch=False)
        # Attempt 0 (50, NOT double-counted) + 3 successful workers (20 each = 60) == 110 tokens.
        assert f"{w0}:attempt:0" in sup.state["swarm_usage_collected"]
        assert f"{w0}:attempt:1" in sup.state["swarm_usage_collected"]
        assert f"{w0}:attempt:1" in sup.state["swarm_feedback_notified"]
        assert swarm_id in sup.state["swarm_completed_notified"]
        assert sum(v["input_tokens"] for v in sup.state["usage_by_thread"].values()) == 110
    finally:
        service.cancel_swarms("Test cleanup")


def test_live_board_and_mid_turn_steering_multi_turn_resume(tmp_path):
    _, service = _make_study(tmp_path)
    spawned = service.swarm_spawn(
        [
            {
                "name": "steerable",
                "role": "explorer",
                "task": "Wait for live leader steering and record the directive in note.txt",
                "completion_criteria": "Write note.txt reflecting leader steering",
                "outputs": ["note.txt"],
                "timeout_seconds": 30.0,
            }
        ],
        title="Live steering test",
    )
    swarm_id = spawned["id"]
    worker_id = spawned["members"][0]["id"]
    workspace = service.root / service._read("swarm_workers", worker_id)["workspace"]
    options = _fake_backend(
        tmp_path,
        "prompt = sys.argv[-1]\n"
        "if 'resume' not in sys.argv:\n"
        "    Path('turn1_ready').write_text('waiting')\n"
        "    time.sleep(30)\n"
        "else:\n"
        "    Path('note.txt').write_text(prompt)\n"
        "    Path('HELPER_RESULT.json').write_text(json.dumps({\n"
        "        'status': 'completed',\n"
        "        'summary': 'Applied live steering directive on resumed turn.',\n"
        "        'artifacts': ['note.txt'],\n"
        "        'checks': ['Received steering prompt'],\n"
        "        'unresolved': [],\n"
        "    }))\n",
        name="steer-backend",
    )
    try:
        assert len(service.dispatch_swarms(options)) == 1
        _wait_until(lambda: (workspace / "turn1_ready").exists(), timeout=15.0)
        head_before = service.swarm_read_board(swarm_id)["head_seq"]
        posted = service.swarm_post(
            swarm_id,
            "Pivot immediately to marker PIVOT_ALPHA_99.",
            recipient="steerable",
            kind="steering",
            steer_live=True,
        )
        assert worker_id in posted["steered_workers"]
        assert posted["message"]["seq"] > head_before
        delta = service.swarm_read_board(swarm_id, since_seq=head_before)
        assert any("PIVOT_ALPHA_99" in m["content"] for m in delta["messages"])
        _wait_until(
            lambda: service.swarm_status(swarm_id)["status"] == "completed",
            timeout=15.0,
        )
        result_path = service.root / "swarm_results" / swarm_id / worker_id / "note.txt"
        assert "PIVOT_ALPHA_99" in result_path.read_text()
    finally:
        service.cancel_swarms("Test cleanup")


def test_swarm_add_stop_zero_cap_pause_and_import_guards(tmp_path):
    sup, service = _make_study(tmp_path)
    # Seed a guided commissioning descriptor entry to verify anchor overwrite protection.
    manifest = json.loads((service.root / "research.json").read_text())
    (service.work / "anchor.py").write_text("ANCHOR = 1\n", encoding="utf-8")
    anchor_dir = service.root / "guided_commissioning_input"
    anchor_dir.mkdir(exist_ok=True)
    (anchor_dir / "anchor.py").write_text("ANCHOR = 1\n", encoding="utf-8")
    from conjecture_solver.research_service import sha as file_sha

    manifest["guided_commissioning"] = {
        "files": [{"path": "anchor.py", "sha256": file_sha(anchor_dir / "anchor.py")}]
    }
    put(service.root / "research.json", manifest)
    service = ResearchService(service.root)

    spawned = service.swarm_spawn(
        [
            {
                "name": "worker-a",
                "role": "analyst",
                "task": "Write deliverable_a.txt for import verification",
                "completion_criteria": "Deliverable exists",
                "outputs": ["deliverable_a.txt"],
            }
        ],
        title="Add stop import test",
    )
    swarm_id = spawned["id"]
    wa = spawned["members"][0]["id"]
    work_a = service.root / service._read("swarm_workers", wa)["workspace"]
    work_a.mkdir(parents=True, exist_ok=True)
    (work_a / "deliverable_a.txt").write_text("verified payload\n", encoding="utf-8")
    put(
        work_a / "HELPER_RESULT.json",
        {
            "status": "completed",
            "summary": "Produced deliverable_a.txt cleanly.",
            "artifacts": ["deliverable_a.txt"],
            "checks": ["ok"],
            "unresolved": [],
        },
    )
    assert finish_swarm_worker(service, wa, 0)["status"] == "succeeded"

    # Reserved destination paths & anchor file MUST be rejected.
    blocked = ("RESULTS.md", "lab.py", "RESEARCH_GUIDE.md", "anchor.py", "inherited/a.txt")
    for blocked_dest in blocked:
        with pytest.raises(ValueError, match="protected|anchor"):
            service.swarm_import(swarm_id, wa, "deliverable_a.txt", blocked_dest)

    receipt = service.swarm_import(swarm_id, wa, "deliverable_a.txt", "imported_a.txt")
    assert receipt["scientific_status"] == "unreviewed"
    assert (service.work / "imported_a.txt").read_text() == "verified payload\n"
    with pytest.raises(FileExistsError):
        service.swarm_import(swarm_id, wa, "deliverable_a.txt", "imported_a.txt", overwrite=False)
    receipt2 = service.swarm_import(
        swarm_id, wa, "deliverable_a.txt", "imported_a.txt", overwrite=True
    )
    assert receipt2["overwrite"] is True

    # Tampered swarm_results file MUST fail SHA-256 verification.
    frozen = service.root / "swarm_results" / swarm_id / wa / "deliverable_a.txt"
    frozen.chmod(0o600)
    frozen.write_text("tampered\n", encoding="utf-8")
    with pytest.raises(ValueError, match="changed after handoff"):
        service.swarm_import(swarm_id, wa, "deliverable_a.txt", "other.txt")


def test_swarm_add_stop_and_zero_cap_pauses_dispatch(tmp_path):
    sup, service = _make_study(tmp_path)
    spawned = service.swarm_spawn(
        [
            {
                "name": "base-worker",
                "role": "explorer",
                "task": "Run long enough to verify stop and pause semantics",
                "completion_criteria": "Produce base.txt",
                "outputs": ["base.txt"],
                "timeout_seconds": 30.0,
            }
        ],
        title="Pause and stop test",
    )
    swarm_id = spawned["id"]
    added = service.swarm_add(
        swarm_id,
        {
            "name": "added-worker",
            "role": "analyst",
            "task": "Second worker added dynamically after spawn",
            "completion_criteria": "Produce added.txt",
            "outputs": ["added.txt"],
            "timeout_seconds": 30.0,
        },
    )
    assert added["counts"]["total"] == 2
    configure_limits(service.root, {"swarm_workers": 0}, reason="Pause new swarm spawns")
    with pytest.raises(ValueError, match="paused"):
        service.swarm_spawn(
            [
                {
                    "name": "blocked-zero",
                    "role": "worker",
                    "task": "Should be rejected when swarm_workers is 0",
                    "completion_criteria": "Never enqueued",
                    "outputs": ["blocked.txt"],
                }
            ]
        )
    with pytest.raises(ValueError, match="paused"):
        service.swarm_add(
            swarm_id,
            {
                "name": "blocked-add-zero",
                "role": "worker",
                "task": "Should be rejected when swarm_workers is 0",
                "completion_criteria": "Never enqueued",
                "outputs": ["blocked2.txt"],
            },
        )
    options = _sh_backend(
        tmp_path,
        "printf ready > started\nsleep 30\n",
        name="sleep-backend",
    )
    try:
        assert service.dispatch_swarms(options) == []
        configure_limits(service.root, {"swarm_workers": None}, reason="Resume uncapped")
        started = service.dispatch_swarms(options)
        assert len(started) == 2
        w0 = started[0]["id"]
        work0 = service.root / service._read("swarm_workers", w0)["workspace"]
        _wait_until(lambda: (work0 / "started").exists(), timeout=15.0)
        stop_res = service.swarm_stop(swarm_id=swarm_id, worker_id=w0, reason="Operator stop")
        assert w0 in stop_res["stopped_workers"]
        _wait_until(
            lambda: service._read("swarm_workers", w0)["status"] == "cancelled",
            timeout=15.0,
        )
        sup.stop_swarms("Shutdown all remaining swarm workers", wait_seconds=5.0)
        assert not any(
            w["status"] in SWARM_WORKER_ACTIVE for w in service._all("swarm_workers")
        )
        assert service.swarm_status(swarm_id)["status"] == "cancelled"
    finally:
        service.cancel_swarms("Test cleanup")


def test_multi_turn_stop_native_and_crash_recover_usage(tmp_path):
    worker_dir = tmp_path / "sw_multiturn"
    sup_dir = worker_dir / "supervisor"
    turn1 = sup_dir / "turn-00001"
    turn2 = sup_dir / "turn-00002"
    cli_turn = worker_dir / "cli" / "turn"
    for d in (turn1, turn2, cli_turn):
        d.mkdir(parents=True)

    # Spawn two independent session leaders in turn-00001 and turn-00002 plus cli/turn.
    procs = []
    try:
        for turn_dir in (turn1, turn2, cli_turn):
            p = subprocess.Popen(
                _sleep_command(60),
                start_new_session=True,
            )
            procs.append((turn_dir, p))
            ident = read_process_identity(p.pid)
            assert ident is not None
            put(turn_dir / "child_identity.json", ident.model_dump(mode="json"))

        # Explicit turn="cli/turn" only reaps cli/turn, leaving turn-00001 and turn-00002 alive.
        stop_native(worker_dir, turn="cli/turn")
        procs[2][1].wait(timeout=5)
        assert procs[0][1].poll() is None and procs[1][1].poll() is None

        # Default turn=None reaps ALL remaining turns across supervisor/turn-*.
        stop_native(worker_dir)
        procs[0][1].wait(timeout=5)
        procs[1][1].wait(timeout=5)
    finally:
        for _, p in procs:
            if p.poll() is None:
                with suppress(ProcessLookupError):
                    os.kill(p.pid, signal.SIGKILL)
                p.wait(timeout=5)

    # Multi-turn crash usage recovery: turn-00001 completed & recorded in state.json;
    # turn-00002 crashed before turn.completed with a new thread_id.
    put(
        sup_dir / "state.json",
        {
            "usage_by_thread": {"t1": {"input_tokens": 80, "output_tokens": 12}},
            "usage_unreported_threads": {},
            "usage_incomplete_turns": 0,
            "usage_unidentified_calls": 0,
        },
    )
    put(
        turn1 / "usage.json",
        {"thread_id": "t1", "usage": {"input_tokens": 80, "output_tokens": 12}},
    )
    (turn1 / "response.json").write_text(
        json.dumps({"type": "thread.started", "thread_id": "t1"})
        + "\n"
        + json.dumps({"type": "turn.completed", "usage": {"input_tokens": 80, "output_tokens": 12}})
        + "\n",
        encoding="utf-8",
    )
    (turn2 / "response.json").write_text(
        json.dumps({"type": "thread.started", "thread_id": "t2"}) + "\n",
        encoding="utf-8",
    )
    recovered = recover_usage(worker_dir, role="swarm_worker")
    assert recovered["usage_by_thread"]["t1"]["input_tokens"] == 80
    assert recovered["usage_incomplete_turns"] == 1
    assert recovered["usage_unreported_threads"] == {"t2": "swarm_worker"}


def test_supervisor_sigkill_triggers_swarm_worker_self_exit(tmp_path):
    _, service = _make_study(tmp_path)
    # Spawn a stand-in supervisor process and write operator_input/supervisor.json.
    fake_sup = subprocess.Popen(
        _sleep_command(60),
        start_new_session=True,
    )
    try:
        sup_identity = read_process_identity(fake_sup.pid, run_directory=service.root)
        assert sup_identity is not None
        sup_path = write_supervisor_record(service.root, sup_identity)
        assert supervisor_alive(sup_path) is True

        spawned = service.swarm_spawn(
            [
                {
                    "name": "orphan-check",
                    "role": "explorer",
                    "task": "Stay alive until supervisor dies and verify self-termination",
                    "completion_criteria": "Write out.txt",
                    "outputs": ["out.txt"],
                    "timeout_seconds": 60.0,
                }
            ],
            title="Supervisor SIGKILL self-exit",
        )
        worker_id = spawned["members"][0]["id"]
        work = service.root / service._read("swarm_workers", worker_id)["workspace"]
        options = _sh_backend(
            tmp_path,
            "printf ready > started\nsleep 60\n",
            name="sigkill-backend",
        )
        assert len(service.dispatch_swarms(options)) == 1
        worker_rec = service._read("swarm_workers", worker_id)
        native_path = (
            service.root
            / worker_rec["worker_dir"]
            / "supervisor"
            / "turn-00001"
            / "child_identity.json"
        )
        _wait_until(lambda: (work / "started").exists() and native_path.exists(), timeout=15.0)
        worker_rec = service._read("swarm_workers", worker_id)
        native_ident = ProcessIdentity.model_validate_json(native_path.read_text())
        assert owned_alive(worker_rec["process_identity"])

        # SIGKILL the supervisor without calling cancel_swarms; worker MUST self-exit!
        os.kill(fake_sup.pid, signal.SIGKILL)
        fake_sup.wait(timeout=5)
        assert supervisor_alive(sup_path) is False
        _wait_until(
            lambda: service._read("swarm_workers", worker_id)["status"] == "cancelled",
            timeout=15.0,
        )
        _wait_until(lambda: not process_identity_matches(native_ident), timeout=10.0)
    finally:
        if fake_sup.poll() is None:
            with suppress(ProcessLookupError):
                os.kill(fake_sup.pid, signal.SIGKILL)
            fake_sup.wait(timeout=5)
        service.cancel_swarms("Test cleanup")


def test_local_compute_slot_single_gpu_mutual_exclusion_under_8_callers(tmp_path, monkeypatch):
    monkeypatch.setenv("CUDA_VISIBLE_DEVICES", "0")
    monkeypatch.delenv("SIMJECTURE_LOCAL_MAX_COMPUTE_SLOTS", raising=False)
    slots = detect_local_compute_slots()
    assert slots["gpu_ids"] == ["0"] and slots["gpu_count"] == 1

    active_now = 0
    max_concurrent = 0
    lock = threading.Lock()
    barrier = threading.Barrier(8)
    acquired_records: list[dict] = []
    errors: list[BaseException] = []

    def worker(idx: int) -> None:
        nonlocal active_now, max_concurrent
        try:
            barrier.wait(timeout=10.0)
            with local_compute_slot(
                tmp_path,
                job_id=f"job-{idx}",
                needs_gpu=True,
                deadline=time.time() + 15.0,
                poll_seconds=0.01,
            ) as lease:
                with lock:
                    active_now += 1
                    max_concurrent = max(max_concurrent, active_now)
                assert lease["kind"] == "gpu"
                assert lease["gpu_id"] == "0"
                assert lease["slot_id"] == 0
                time.sleep(0.015)
                with lock:
                    acquired_records.append(lease)
                    active_now -= 1
        except BaseException as exc:  # pragma: no cover
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=20.0)
    assert not errors
    assert len(acquired_records) == 8
    assert max_concurrent == 1

    # Verify deadline timeout and cancel_check interruption while slot is held.
    with local_compute_slot(tmp_path, job_id="holder", needs_gpu=True, poll_seconds=0.01):
        with (
            pytest.raises(TimeoutError),
            local_compute_slot(
                tmp_path,
                job_id="waiter-timeout",
                needs_gpu=True,
                deadline=time.time() + 0.02,
                poll_seconds=0.01,
            ),
        ):
            pass
        with (
            pytest.raises(InterruptedError),
            local_compute_slot(
                tmp_path,
                job_id="waiter-cancel",
                needs_gpu=True,
                cancel_check=lambda: True,
                poll_seconds=0.01,
            ),
        ):
            pass


def test_provider_429_retry_after_jitter_and_shared_cooldown(tmp_path, monkeypatch):
    # 1. Classification preserves transient category while flagging rate_limited + retry_after.
    (tmp_path / "stderr.log").write_text("HTTP 429 Too Many Requests\nRetry-After: 4\n")
    err = provider_failure(tmp_path, 1)
    assert err is not None
    assert err.category == "transient"
    assert err.retryable is True
    assert err.rate_limited is True
    assert err.retry_after == pytest.approx(4.0)

    explicit_rl = ProviderFailure("rate_limit", returncode=1, retry_after=3.0)
    assert explicit_rl.retryable is True and explicit_rl.rate_limited is True

    # 2. Deterministic retry_delay vs jittered_retry_delay (including monkeypatch == 0).
    assert retry_delay(100000) == 60.0
    jittered = jittered_retry_delay(1, retry_after=10.0)
    assert 5.0 <= jittered <= 10.0
    with monkeypatch.context() as patch:
        patch.setattr("conjecture_solver.provider_retry.retry_delay", lambda _attempt: 0.0)
        assert jittered_retry_delay(1) == 0.0

    # 3. Study-scoped shared cooldown lifecycle.
    study_dir = tmp_path / "cooldown_study"
    study_dir.mkdir()
    assert provider_cooldown_remaining(study_dir)["remaining_seconds"] == 0.0
    record_provider_cooldown(study_dir, delay_seconds=3.0, category="rate_limit", source="w1")
    active = provider_cooldown_remaining(study_dir)
    assert active["remaining_seconds"] > 0.0
    assert active["category"] == "rate_limit"
    assert active["fatal"] is False
    clear_provider_cooldown(study_dir)
    assert provider_cooldown_remaining(study_dir)["remaining_seconds"] == 0.0

    # 4. End-to-end swarm worker hits HTTP 429 on attempt 1, records cooldown, retries & succeeds.
    monkeypatch.setenv("SIMJECTURE_RETRY_BACKOFF_SCALE", "0.05")
    _, service = _make_study(tmp_path)
    spawned = service.swarm_spawn(
        [
            {
                "name": "retry-429",
                "role": "analyst",
                "task": "Retry after 429 rate limit and produce ok.txt",
                "completion_criteria": "Write ok.txt after retrying",
                "outputs": ["ok.txt"],
                "timeout_seconds": 30.0,
            }
        ],
        title="429 retry test",
    )
    swarm_id = spawned["id"]
    worker_id = spawned["members"][0]["id"]
    executable = tmp_path / "backend-429"
    executable.write_text(
        "#!/bin/sh\n"
        "if [ ! -f attempt1_done ]; then\n"
        "  printf '1' > attempt1_done\n"
        "  printf 'HTTP 429 rate limit Retry-After: 0.2\\n' >&2\n"
        "  exit 1\n"
        "fi\n"
        'printf \'{"type": "thread.started", "thread_id": "th429"}\\n\'\n'
        "printf 'recovered after 429' > ok.txt\n"
        "cat <<'EOF' > HELPER_RESULT.json\n"
        '{"status": "completed", "summary": "Succeeded on second attempt after 429 backoff.", '
        '"artifacts": ["ok.txt"], "checks": ["retried"], "unresolved": []}\n'
        "EOF\n"
        'printf \'{"type": "turn.completed", '
        '"usage": {"input_tokens": 15, "output_tokens": 4}}\\n\'\n',
        encoding="utf-8",
    )
    executable.chmod(0o700)
    options = {
        "backend": "codex",
        "model": "fixture",
        "executable": str(executable),
        "launch_poll_seconds": 0.05,
    }
    try:
        assert len(service.dispatch_swarms(options)) == 1
        _wait_until(
            lambda: service._read("swarm_workers", worker_id)["status"] == "succeeded",
            timeout=20.0,
        )
        assert (service.root / "provider_backoff.json").exists()
        assert (service.root / "swarm_results" / swarm_id / worker_id / "ok.txt").read_text() == (
            "recovered after 429"
        )

        # Fatal quota cooldown blocks new swarm spawns immediately.
        record_provider_cooldown(service.root, delay_seconds=0.0, category="quota", source="test")
        with pytest.raises(ValueError, match="quota"):
            service.swarm_spawn(
                [
                    {
                        "name": "blocked-after-quota",
                        "role": "worker",
                        "task": "Should be rejected when fatal quota cooldown is active",
                        "completion_criteria": "Never launched",
                        "outputs": ["never.txt"],
                    }
                ]
            )
        clear_provider_cooldown(service.root)
    finally:
        service.cancel_swarms("Test cleanup")


def test_active_swarm_usage_overlay_and_helper_zero_cap(tmp_path):
    sup, service = _make_study(tmp_path)
    spawned = service.swarm_spawn(
        [
            {
                "name": "live-usage",
                "role": "analyst",
                "task": "Verify live usage overlay reads supervisor/state.json read-only",
                "completion_criteria": "Write out.txt",
                "outputs": ["out.txt"],
            }
        ]
    )
    wid = spawned["members"][0]["id"]
    rec = service._read("swarm_workers", wid)
    rec["status"] = "running"
    put(service.root / "swarm_workers" / f"{wid}.json", rec)
    sup_dir = service.root / rec["worker_dir"] / "supervisor"
    sup_dir.mkdir(parents=True, exist_ok=True)
    put(
        sup_dir / "state.json",
        {"usage_by_thread": {"live_t": {"input_tokens": 77, "output_tokens": 11}}},
    )
    overlay = active_swarm_usage_overlay(service.root, set())
    assert overlay[f"{wid}:a0:live_t"]["input_tokens"] == 77
    assert active_swarm_usage_overlay(service.root, {f"{wid}:attempt:0"}) == {}
    assert active_swarm_usage_overlay(service.root, {f"{wid}:a0:live_t"}) == {}
    # Retried worker (attempt 1) is NOT masked by attempt 0's collected marker.
    rec["retry_count"] = 1
    put(service.root / "swarm_workers" / f"{wid}.json", rec)
    retried_overlay = active_swarm_usage_overlay(service.root, {f"{wid}:attempt:0"})
    assert retried_overlay[f"{wid}:a1:live_t"]["input_tokens"] == 77


def test_helper_zero_cap_pause_and_helper_429_retry(tmp_path, monkeypatch):
    from conjecture_solver.research_helpers import HelperAssignment

    sup, service = _make_study(tmp_path)
    manifest = json.loads((service.root / "research.json").read_text())
    manifest["director_policy"] = {
        "enabled": True,
        "interval_seconds": 300,
        "review_seconds": None,
        "unchanged_review_seconds": 900,
    }
    put(service.root / "research.json", manifest)
    service = ResearchService(service.root)
    sup.service = service

    req = service.request_help(
        "Verify helper zero cap and 429 retry behavior cleanly",
        success_criteria="Produce helper_out.txt",
        files=["calc.py"],
    )
    task_id = service.assign_helpers(
        [
            HelperAssignment(
                request=req["id"],
                task="Produce helper_out.txt even if the first provider call returns HTTP 429",
                completion_criteria="Write helper_out.txt",
                outputs=["helper_out.txt"],
                timeout_seconds=30.0,
            )
        ],
        [],
        director="director_test",
    )[0]

    configure_limits(service.root, {"helper_workers": 0}, reason="Pause helper dispatch")
    dispatched: list[int] = []
    orig_dispatch = service.dispatch_helpers

    def spy_dispatch(options, *, maximum=2):
        dispatched.append(maximum)
        return orig_dispatch(options, maximum=maximum)

    monkeypatch.setattr(service, "dispatch_helpers", spy_dispatch)
    sup._next_helper_poll = 0.0
    sup.process_helpers(dispatch=True)
    assert dispatched == [0]
    assert service._read("helper_tasks", task_id)["status"] == "queued"

    # Now verify legacy execute_helper catches ProviderFailure (429) and retries cleanly.
    monkeypatch.setenv("SIMJECTURE_RETRY_BACKOFF_SCALE", "0.05")
    configure_limits(service.root, {"helper_workers": None}, reason="Resume helper dispatch")
    executable = tmp_path / "helper-429"
    executable.write_text(
        "#!/bin/sh\n"
        "if [ ! -f h_attempt1 ]; then\n"
        "  printf '1' > h_attempt1\n"
        "  printf 'HTTP 429 rate limit Retry-After: 0.1\\n' >&2\n"
        "  exit 1\n"
        "fi\n"
        'printf \'{"type": "thread.started", "thread_id": "ht429"}\\n\'\n'
        "printf 'helper recovered' > helper_out.txt\n"
        "cat <<'EOF' > HELPER_RESULT.json\n"
        '{"status": "completed", "summary": "Legacy helper retried after 429 cleanly.", '
        '"artifacts": ["helper_out.txt"], "checks": ["ok"], "unresolved": []}\n'
        "EOF\n"
        'printf \'{"type": "turn.completed", '
        '"usage": {"input_tokens": 11, "output_tokens": 3}}\\n\'\n',
        encoding="utf-8",
    )
    executable.chmod(0o700)
    try:
        assert orig_dispatch(
            {
                "backend": "codex",
                "model": "fixture",
                "executable": str(executable),
                "launch_poll_seconds": 0.05,
            },
            maximum=1,
        ) == [task_id]
        _wait_until(
            lambda: service._read("helper_tasks", task_id)["status"] == "completed",
            timeout=20.0,
        )
    finally:
        service.cancel_helpers("Test cleanup")


def test_handoff_tolerates_redundant_helper_result_and_enforces_guide_rules(tmp_path):
    from conjecture_solver.research_swarm import _build_worker_prompt

    _, service = _make_study(tmp_path)
    for bad_outputs in (["HELPER_RESULT.json"], ["metrics.json", "HELPER_RESULT.json"]):
        with pytest.raises(ValueError, match="Do not include HELPER_RESULT.json in outputs"):
            service.swarm_spawn(
                [
                    {
                        "name": "bad-out",
                        "role": "analyst",
                        "task": "Attempt to declare HELPER_RESULT.json in outputs",
                        "completion_criteria": "Should fail at spawn validation",
                        "outputs": bad_outputs,
                    }
                ]
            )

    spawned = service.swarm_spawn(
        [
            {
                "name": "handoff-worker",
                "role": "analyst",
                "task": "Write metrics.json and test handoff tolerance",
                "completion_criteria": "Deliver metrics.json cleanly",
                "outputs": ["metrics.json"],
            }
        ],
        title="Handoff tolerance test",
        input_files=["calc.py"],
    )
    swarm_id = spawned["id"]
    wid = spawned["members"][0]["id"]
    swarm_rec = json.loads((service.root / "swarms" / swarm_id / "swarm.json").read_text())
    worker_rec = service._read("swarm_workers", wid)
    worker_rec["deadline"] = time.time() + 120.0
    service._prepare_worker_workspace(swarm_rec, worker_rec, {worker_rec["name"]: worker_rec})
    put(service.root / "swarm_workers" / f"{wid}.json", worker_rec)

    work = service.root / worker_rec["workspace"]
    guide = (work / "SWARM_GUIDE.md").read_text(encoding="utf-8")
    assert "lab.run('script.py', outputs=['metrics.json'], timeout=60)" in guide
    assert "lab.swarm_post(" in guide
    assert "do NOT `import swarm_lab` inside those scripts" in guide
    assert "do NOT list `HELPER_RESULT.json` or `inputs/...`" in guide

    prompt = _build_worker_prompt(swarm_rec, worker_rec, work, [])
    assert "do NOT list `HELPER_RESULT.json` or `inputs/...`" in prompt

    # Verify generated swarm_lab.py works with both `import swarm_lab as lab` and `from ...`.
    probe = subprocess.run(
        [
            sys.executable,
            "-S",
            "-c",
            "import swarm_lab as lab; from swarm_lab import lab as lab2; "
            "assert callable(lab.run) and callable(lab.swarm_post) and callable(lab2.run)",
        ],
        cwd=work,
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert probe.returncode == 0, probe.stderr

    (work / "metrics.json").write_text('{"ok": true}\n', encoding="utf-8")
    link = work / "sym.txt"
    link.symlink_to(work / "metrics.json")

    def run_handoff(artifacts: list[str], *, declared_outputs: list[str] | None = None) -> dict:
        rec = service._read("swarm_workers", wid)
        rec["status"] = "running"
        rec["outputs"] = list(declared_outputs or ["metrics.json"])
        put(service.root / "swarm_workers" / f"{wid}.json", rec)
        put(
            work / "HELPER_RESULT.json",
            {
                "status": "completed",
                "summary": "Computed metrics cleanly for handoff validation.",
                "artifacts": artifacts,
                "checks": ["ok"],
                "unresolved": [],
            },
        )
        return finish_swarm_worker(service, wid, 0)

    # Redundant HELPER_RESULT.json alongside real deliverable is filtered cleanly.
    for redundant in ("HELPER_RESULT.json", "./HELPER_RESULT.json"):
        ok_res = run_handoff(["metrics.json", redundant])
        assert ok_res["status"] == "succeeded", ok_res.get("error")
        assert [d["name"] for d in ok_res["deliverables"]] == ["metrics.json"]
        assert list(ok_res["result"]["artifacts"]) == ["metrics.json"]

    # Declared outputs containing HELPER_RESULT.json alongside real deliverable still succeeds,
    # while only-HELPER_RESULT.json declared outputs fails.
    mixed_out = run_handoff(
        ["metrics.json"], declared_outputs=["metrics.json", "HELPER_RESULT.json"]
    )
    assert mixed_out["status"] == "succeeded"
    only_handoff_out = run_handoff(["metrics.json"], declared_outputs=["HELPER_RESULT.json"])
    assert only_handoff_out["status"] == "failed"

    # Strict rejections: only HELPER_RESULT.json, empty list, inputs/..., traversal, symlink.
    for bad_artifacts in (
        ["HELPER_RESULT.json"],
        ["./HELPER_RESULT.json"],
        [],
        ["metrics.json", "inputs/calc.py"],
        ["metrics.json", "../escape.txt"],
        ["metrics.json", "sym.txt"],
        ["metrics.json", "missing.txt"],
    ):
        failed = run_handoff(bad_artifacts)
        assert failed["status"] == "failed", f"Expected failure for {bad_artifacts}"
