"""Backend, DAG staging, board messaging, worker control, and HTTP tests for v0.8 swarms."""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

import httpx
import pytest

from conjecture_solver.web.activity import describe_tool
from conjecture_solver.web.application import SimjectureWebApplication
from conjecture_solver.web.swarm import _validate_swarm_spec
from conjecture_solver.web.workspace import Workspace
from tests.conftest import serve_http


def _wait_for(fn, seconds: float = 30.0):
    deadline = time.monotonic() + seconds
    delay = 0.01
    while time.monotonic() < deadline:
        result = fn()
        if result:
            return result
        time.sleep(min(delay, max(0.0, deadline - time.monotonic())))
        delay = min(delay * 2.0, 0.1)
    raise AssertionError("Operation did not finish within its test deadline")


def _python_s_shebang() -> str:
    if " " not in sys.executable and len(sys.executable) < 110:
        return f"#!{sys.executable} -S\n"
    return f"#!{sys.executable}\n"


def _write_swarm_codex_stub(binary: Path) -> None:
    """Fake CLI worker that reads upstream artifacts, board/steering, and writes outputs."""
    binary.write_text(
        _python_s_shebang()
        + """
import json, os, sys, time
from pathlib import Path

context = json.loads(Path("CONTEXT.json").read_text(encoding="utf-8"))
name = context["name"]
outputs = context["outputs"]
Path("worker_started").touch()

# Optional gate for testing live steering / stop controls
gate = os.environ.get("SIMJECTURE_SWARM_GATE")
if gate and name == os.environ.get("SIMJECTURE_SWARM_HOLD_MEMBER", ""):
    deadline = time.time() + 15
    while time.time() < deadline and not Path(gate).exists():
        time.sleep(0.01)

# Optional failure injection for retry testing
fail_flag = os.environ.get("SIMJECTURE_SWARM_FAIL_ONCE")
fail_member = os.environ.get("SIMJECTURE_SWARM_FAIL_MEMBER", "")
if fail_flag and Path(fail_flag).exists() and name == fail_member:
    Path(fail_flag).unlink(missing_ok=True)
    err_ev = {"type": "item.completed", "item": {"type": "agent_message", "text": "Fail once"}}
    print(json.dumps(err_ev), flush=True)
    sys.exit(1)

upstream_dir = Path("inputs/upstream")
upstream_files = {}
if upstream_dir.is_dir():
    for path in sorted(upstream_dir.rglob("*")):
        if path.is_file():
            rel_key = path.relative_to(upstream_dir).as_posix()
            upstream_files[rel_key] = path.read_text(encoding="utf-8")

payload = {
    "member": name,
    "upstream": upstream_files,
    "prompt_has_steering": "LIVE USER STEERING" in sys.argv[-1] or "SWARM" in sys.argv[-1],
}
for rel in outputs:
    target = Path(rel)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(payload, indent=2) + "\\n", encoding="utf-8")

Path("HELPER_RESULT.json").write_text(
    json.dumps(
        {
            "status": "completed",
            "summary": f"{name} completed with {len(upstream_files)} upstream files.",
            "artifacts": outputs,
            "checks": ["outputs written"],
            "unresolved": [],
        }
    ),
    encoding="utf-8",
)
done_ev = {"type": "item.completed", "item": {"type": "agent_message", "text": f"{name} done."}}
print(json.dumps(done_ev), flush=True)
print(json.dumps({"type": "turn.completed", "usage": {"input_tokens": 2}}), flush=True)
""",
        encoding="utf-8",
    )
    binary.chmod(0o755)


def test_swarm_dag_validation_and_stage_assignment():
    spec, stages = _validate_swarm_spec(
        {
            "title": "Euler DAG",
            "strategy": "adversarial_verify",
            "members": [
                {
                    "name": "Solver",
                    "role": "solver",
                    "task": "Compute the primal numerical solution.",
                    "completion_criteria": "Write solution.json.",
                    "outputs": ["solution.json"],
                },
                {
                    "name": "Falsifier",
                    "role": "falsifier",
                    "task": "Probe for boundary counterexamples.",
                    "completion_criteria": "Write falsify.json.",
                    "outputs": ["falsify.json"],
                },
                {
                    "name": "Verifier",
                    "role": "verifier",
                    "task": "Verify Solver and Falsifier outputs.",
                    "completion_criteria": "Write verdict.json.",
                    "outputs": ["verdict.json"],
                    "depends_on": ["Solver", "Falsifier"],
                },
            ],
        }
    )
    assert spec.title == "Euler DAG"
    assert stages == {"Solver": 0, "Falsifier": 0, "Verifier": 1}

    # Cycle detection
    with pytest.raises(ValueError, match="cycle"):
        _validate_swarm_spec(
            {
                "title": "Cyclic",
                "members": [
                    {
                        "name": "Alpha",
                        "task": "Step A depends on B.",
                        "completion_criteria": "Write a.txt.",
                        "outputs": ["a.txt"],
                        "depends_on": ["Beta"],
                    },
                    {
                        "name": "Beta",
                        "task": "Step B depends on A.",
                        "completion_criteria": "Write b.txt.",
                        "outputs": ["b.txt"],
                        "depends_on": ["Alpha"],
                    },
                ],
            }
        )

    # Unknown dependency & duplicate name
    with pytest.raises(ValueError, match="unknown member"):
        _validate_swarm_spec(
            {
                "title": "Missing dep",
                "members": [
                    {
                        "name": "Solo",
                        "task": "Depends on ghost.",
                        "completion_criteria": "Write s.txt.",
                        "outputs": ["s.txt"],
                        "depends_on": ["Ghost"],
                    }
                ],
            }
        )


def test_swarm_activity_labels():
    assert describe_tool("launch_swarm", {"title": "Scan"})["label"] == "Launching swarm"
    assert describe_tool("swarm_status", {"swarm_id": "swarm-1"})["label"] == "Checking swarm"
    assert describe_tool("swarm_message", {"recipient": "all"})["label"] == "Messaging swarm"
    assert describe_tool("swarm_import", {})["label"] == "Importing swarm artifact"
    assert describe_tool("swarm_control", {})["label"] == "Controlling swarm"
    assert describe_tool("swarm_board_read", {})["label"] == "Reading swarm board"
    assert describe_tool("swarm_board_post", {})["label"] == "Posting to swarm board"


def test_composer_swarm_mode_persists_and_injects_coordinator_directive(tmp_path: Path):
    ws = Workspace(tmp_path / ".workspace")
    ws.save_api({"base_url": "http://127.0.0.1:9999/v1"})
    proj = ws.create(
        {
            "name": "Auto Swarm",
            "agent": {"backend": "builtin", "model": "test-model"},
            "swarm_mode": "auto",
        }
    )
    pid = proj["id"]
    assert ws.project(pid)["swarm_mode"] == "auto"
    assert set(ws.project(pid)["agent"]) == {"backend", "model", "reasoning_effort"}

    ws.select_agent(
        pid,
        {
            "backend": "builtin",
            "model": "test-model",
            "reasoning_effort": "high",
            "swarm_mode": "adversarial_verify",
        },
    )
    assert ws.project(pid)["swarm_mode"] == "adversarial_verify"
    assert ws.project(pid)["agent"] == {
        "backend": "builtin",
        "model": "test-model",
        "reasoning_effort": "high",
    }

    from conjecture_solver.web.workspace import swarm_coordination_prompt

    directive = swarm_coordination_prompt("adversarial_verify")
    assert "SWARM COORDINATION MODE IS ENABLED (adversarial_verify)" in directive
    assert "launch_swarm" in directive


def test_swarm_dag_execution_upstream_staging_board_and_import(tmp_path: Path, monkeypatch):
    binary = tmp_path / "codex"
    _write_swarm_codex_stub(binary)
    monkeypatch.setenv("PATH", str(tmp_path) + os.pathsep + os.environ["PATH"])

    ws = Workspace(tmp_path / ".workspace")
    project = ws.create({"name": "DAG Swarm", "agent": {"backend": "codex", "model": "test"}})
    pid = project["id"]
    pdir = ws.directory(pid)
    (pdir / "files/seed.txt").write_text("seed=42\n", encoding="utf-8")

    created = ws.launch_swarm(
        pid,
        {
            "title": "Two-stage exploration",
            "objective": "Compare branch A and branch B, then synthesize.",
            "strategy": "parallel_explore",
            "wait": False,
            "members": [
                {
                    "name": "Explorer A",
                    "role": "explorer",
                    "task": "Explore numerical scheme A.",
                    "completion_criteria": "Produce branch_a.json.",
                    "outputs": ["branch_a.json"],
                    "timeout_seconds": 30,
                },
                {
                    "name": "Explorer B",
                    "role": "explorer",
                    "task": "Explore numerical scheme B.",
                    "completion_criteria": "Produce branch_b.json.",
                    "outputs": ["branch_b.json"],
                    "timeout_seconds": 30,
                },
                {
                    "name": "Synthesizer",
                    "role": "synthesizer",
                    "task": "Combine upstream branch A and branch B.",
                    "completion_criteria": "Produce synthesis.json.",
                    "outputs": ["synthesis.json"],
                    "depends_on": ["Explorer A", "Explorer B"],
                    "timeout_seconds": 30,
                },
            ],
        },
    )
    swarm_id = created["id"]
    assert created["scientific_status"] == "exploration"
    try:
        _wait_for(lambda: ws.swarm_detail(pid, swarm_id)["status"] == "completed", seconds=25)
    except BaseException:
        from conjecture_solver.web.swarm import control_swarm

        control_swarm(ws, pid, swarm_id, "stop_swarm")
        raise

    detail = ws.swarm_detail(pid, swarm_id)
    assert detail["counts"]["succeeded"] == 3
    synth = next(m for m in detail["members"] if m["name"] == "Synthesizer")
    assert synth["stage"] == 1
    assert synth["job_id"]
    synth_file = pdir / "simulations" / synth["job_id"] / "workspace" / "synthesis.json"
    synth_payload = json.loads(synth_file.read_text(encoding="utf-8"))
    # Verify upstream deliverables were automatically staged into inputs/upstream/<slug>/
    assert "explorer-a/branch_a.json" in synth_payload["upstream"]
    assert "explorer-b/branch_b.json" in synth_payload["upstream"]

    # Post a board message and verify it persists
    msg = ws.swarm_message(
        pid, {"swarm": swarm_id, "message": "Synthesizer findings verified", "recipient": "all"}
    )
    assert msg["message"]["content"] == "Synthesizer findings verified"
    board = ws.swarm_detail(pid, swarm_id)["board"]
    assert any(b["content"] == "Synthesizer findings verified" for b in board)

    # Import verified deliverable into project files/
    imported = ws.swarm_import(
        pid, {"swarm": swarm_id, "worker": synth["job_id"], "files": ["synthesis.json"]}
    )
    assert len(imported["imported"]) == 1
    assert (pdir / "files/synthesis.json").is_file()


def test_swarm_retry_worker_add_worker_and_http_routes(tmp_path: Path, monkeypatch):
    binary = tmp_path / "codex"
    _write_swarm_codex_stub(binary)
    fail_flag = tmp_path / "fail_once"
    fail_flag.touch()
    monkeypatch.setenv("PATH", str(tmp_path) + os.pathsep + os.environ["PATH"])
    monkeypatch.setenv("SIMJECTURE_SWARM_FAIL_ONCE", str(fail_flag))
    monkeypatch.setenv("SIMJECTURE_SWARM_FAIL_MEMBER", "Flaky")

    app = SimjectureWebApplication(runs_root=tmp_path / "runs", scan_roots=(tmp_path,))
    project = app.workspace.create(
        {"name": "Swarm HTTP Control", "agent": {"backend": "codex", "model": "test"}}
    )
    pid = project["id"]
    swarm_id: str | None = None
    with (
        serve_http(app, background_maintenance=False) as base_url,
        httpx.Client(base_url=base_url, trust_env=False) as c,
    ):
        try:
            token = c.get("/api/workspace/bootstrap").json()["control_token"]
            headers = {"X-Simjecture-Token": token}

            # Unauthenticated launch must be rejected
            unauth = c.post(
                "/api/workspace/swarm-launch",
                json={
                    "project": pid,
                    "title": "Blocked",
                    "members": [
                        {
                            "name": "Flaky",
                            "role": "worker",
                            "task": "Attempt a transient task.",
                            "completion_criteria": "Write flaky.json.",
                            "outputs": ["flaky.json"],
                        }
                    ],
                },
            )
            assert unauth.status_code == 403

            launched = c.post(
                "/api/workspace/swarm-launch",
                headers=headers,
                json={
                    "project": pid,
                    "title": "Retryable swarm",
                    "strategy": "custom",
                    "wait": False,
                    "members": [
                        {
                            "name": "Flaky",
                            "role": "solver",
                            "task": "Fail once then succeed on retry.",
                            "completion_criteria": "Write flaky.json.",
                            "outputs": ["flaky.json"],
                            "timeout_seconds": 30,
                        }
                    ],
                },
            )
            assert launched.status_code == 200
            swarm_id = launched.json()["id"]

            _wait_for(
                lambda: c.get("/api/workspace/swarm", params={"id": pid, "swarm": swarm_id})
                .json()["members"][0]["status"]
                == "failed",
                seconds=15,
            )

            # Retry the failed worker through HTTP control endpoint
            retried = c.post(
                "/api/workspace/swarm-control",
                headers=headers,
                json={
                    "project": pid,
                    "swarm": swarm_id,
                    "action": "retry_worker",
                    "worker_id": "Flaky",
                },
            )
            assert retried.status_code == 200
            _wait_for(
                lambda: c.get("/api/workspace/swarm", params={"id": pid, "swarm": swarm_id})
                .json()["members"][0]["status"]
                == "succeeded",
                seconds=15,
            )

            # Dynamically add a second worker and wait for completion
            added = c.post(
                "/api/workspace/swarm-control",
                headers=headers,
                json={
                    "project": pid,
                    "swarm": swarm_id,
                    "action": "add_worker",
                    "member": {
                        "name": "Auditor",
                        "role": "verifier",
                        "task": "Audit Flaky's deliverable.",
                        "completion_criteria": "Write audit.json.",
                        "outputs": ["audit.json"],
                        "depends_on": ["Flaky"],
                        "timeout_seconds": 30,
                    },
                },
            )
            assert added.status_code == 200
            _wait_for(
                lambda: c.get("/api/workspace/swarm", params={"id": pid, "swarm": swarm_id})
                .json()["counts"]["succeeded"]
                == 2,
                seconds=20,
            )
        except BaseException:
            if swarm_id is not None:
                from conjecture_solver.web.swarm import control_swarm

                control_swarm(app.workspace, pid, swarm_id, "stop_swarm")
            raise


def test_swarm_core_board_seq_mentions_status_and_thread_safety(tmp_path: Path):
    from concurrent.futures import ThreadPoolExecutor

    from conjecture_solver import swarm_core
    from conjecture_solver.web import swarm as web_swarm

    assert swarm_core.DEFAULT_MAX_CONCURRENT is None
    assert web_swarm.SwarmSpec is swarm_core.SwarmSpec
    assert web_swarm.SwarmMemberSpec is swarm_core.SwarmMemberSpec
    assert web_swarm.read_board is swarm_core.read_board
    assert web_swarm.append_board is swarm_core.append_board
    assert web_swarm._validate_swarm_spec is swarm_core.validate_swarm_spec

    assert swarm_core.extract_mentions("Ask @all, @worker-1., and @Worker-1; skip a@b.com") == [
        "all",
        "worker-1",
    ]
    assert swarm_core.slugify("Worker #35 / Alpha!") == "worker-35-alpha"

    counts = swarm_core.summarize_member_counts(
        [
            "queued",
            "waiting_deps",
            "running",
            "succeeded",
            "completed",
            "failed",
            "blocked",
            "cancelled",
            "skipped",
        ]
    )
    assert counts == {
        "total": 9,
        "active": 3,
        "queued": 1,
        "waiting": 1,
        "running": 1,
        "succeeded": 2,
        "failed": 2,
        "cancelled": 1,
        "skipped": 1,
    }
    assert swarm_core.aggregate_swarm_status(["succeeded", "waiting_deps"]) == "running"
    assert swarm_core.aggregate_swarm_status(["succeeded", "completed"]) == "completed"
    assert swarm_core.aggregate_swarm_status(["succeeded", "skipped"]) == "partial"
    assert swarm_core.aggregate_swarm_status(["blocked", "skipped"]) == "failed"
    assert swarm_core.aggregate_swarm_status(["cancelled", "skipped"]) == "cancelled"

    with pytest.raises(ValueError):
        swarm_core.validate_swarm_spec(
            {
                "title": "Bool cap rejected",
                "max_concurrent": True,
                "members": [
                    {
                        "name": "Worker 1",
                        "task": "Run a valid check.",
                        "completion_criteria": "Write out.json.",
                        "outputs": ["out.json"],
                    }
                ],
            }
        )

    swarm_dir = tmp_path / "swarm-board"
    assert swarm_core.board_head_seq(swarm_dir) == 0

    def post(idx: int) -> int:
        entry = swarm_core.append_board(
            swarm_dir,
            sender=f"worker-{idx}",
            sender_role="analyst",
            content=f"Finding #{idx}",
        )
        return entry["seq"]

    with ThreadPoolExecutor(max_workers=8) as pool:
        seqs = list(pool.map(post, range(20)))
    assert sorted(seqs) == list(range(1, 21))
    assert swarm_core.board_head_seq(swarm_dir) == 20
    assert [e["seq"] for e in swarm_core.read_board(swarm_dir, since_seq=15, limit=3)] == [
        16,
        17,
        18,
    ]
    assert [e["seq"] for e in swarm_core.read_board(swarm_dir, since_seq=0, limit=3)] == [
        18,
        19,
        20,
    ]
    with swarm_core.swarm_lock(swarm_dir):
        locked_entry = swarm_core.append_board(
            swarm_dir, sender="coord", content="Under held lock", lock_held=True
        )
    assert locked_entry["seq"] == 21


def _write_fast_burst_codex_stub(binary: Path) -> None:
    """Zero-fork POSIX sh codex stub for high-fanout 35-worker burst DAG tests."""
    script = (
        "#!/bin/sh\n"
        "set -eu\n"
        ": > worker_started\n"
        'name=""\n'
        'out=""\n'
        "in_out=0\n"
        "while IFS= read -r line; do\n"
        '  case "$line" in\n'
        '    *\'"name": "\'*)\n'
        '      if [ -z "$name" ]; then\n'
        '        tmp=${line#*\'"name": "\'}\n'
        '        name=${tmp%%\\"*}\n'
        "      fi ;;\n"
        '    *\'"outputs": [\'*) in_out=1 ;;\n'
        "    *\"]\"*) in_out=0 ;;\n"
        "    *)\n"
        '      if [ "$in_out" = 1 ] && [ -z "$out" ]; then\n'
        '        tmp=${line#*\\"}\n'
        '        out=${tmp%%\\"*}\n'
        "      fi ;;\n"
        "  esac\n"
        "done < CONTEXT.json\n"
        'upstream_json="{"\n'
        "count=0\n"
        'sep=""\n'
        "if [ -d inputs/upstream ]; then\n"
        "  for d in inputs/upstream/*; do\n"
        '    [ -d "$d" ] || continue\n'
        '    for f in "$d"/*; do\n'
        '      [ -f "$f" ] || continue\n'
        "      rel=${f#inputs/upstream/}\n"
        '      upstream_json="${upstream_json}${sep}\\"${rel}\\":\\"ok\\""\n'
        '      sep=","\n'
        "      count=$((count + 1))\n"
        "    done\n"
        "  done\n"
        "fi\n"
        'upstream_json="${upstream_json}}"\n'
        'printf \'{"member":"%s","upstream":%s}\\n\' "$name" "$upstream_json" > "$out"\n'
        'printf \'{"status":"completed","summary":"%s completed with %s upstream files.",'
        '"artifacts":["%s"],"checks":["outputs written"],"unresolved":[]}\\n\' '
        '"$name" "$count" "$out" > HELPER_RESULT.json\n'
        'printf \'{"type":"item.completed","item":{"type":"agent_message",'
        '"text":"%s done."}}\\n\' "$name"\n'
        'printf \'{"type":"turn.completed","usage":{"input_tokens":2}}\\n\'\n'
    )
    binary.write_text(script, encoding="utf-8")
    binary.chmod(0o755)


def test_uncapped_35_member_two_stage_dag_validation_and_execution(tmp_path: Path, monkeypatch):
    binary = tmp_path / "codex"
    _write_fast_burst_codex_stub(binary)
    monkeypatch.setenv("PATH", str(tmp_path) + os.pathsep + os.environ["PATH"])
    # Avoid writing/merging 70 identical subprocess coverage SQLite DBs during the 35-worker
    # fanout burst; the other tests in this module cover the same worker code paths under cov.
    for key in ("COV_CORE_SOURCE", "COV_CORE_CONFIG", "COV_CORE_DATAFILE"):
        monkeypatch.delenv(key, raising=False)

    analysts = [
        {
            "name": f"Analyst {i:02d}",
            "role": "analyst",
            "task": f"Analyze parameter slice {i:02d}.",
            "completion_criteria": f"Write slice_{i:02d}.json.",
            "outputs": [f"slice_{i:02d}.json"],
            "timeout_seconds": 120,
        }
        for i in range(1, 35)
    ]
    synthesizer = {
        "name": "Synthesizer",
        "role": "synthesizer",
        "task": "Aggregate all 34 upstream analyst slices.",
        "completion_criteria": "Write combined.json.",
        "outputs": ["combined.json"],
        "depends_on": [m["name"] for m in analysts],
        "timeout_seconds": 120,
    }
    payload = {
        "title": "35-worker uncapped burst",
        "objective": "Verify zero upper caps on members, depends_on, and concurrency.",
        "strategy": "divide_and_conquer",
        "max_concurrent": None,
        "wait": True,
        "members": [*analysts, synthesizer],
    }

    spec, stages = _validate_swarm_spec(payload)
    assert len(spec.members) == 35
    assert spec.max_concurrent is None
    assert stages["Synthesizer"] == 1
    assert all(stages[m["name"]] == 0 for m in analysts)

    ws = Workspace(tmp_path / ".workspace")
    project = ws.create({"name": "Uncapped 35", "agent": {"backend": "codex", "model": "test"}})
    pid = project["id"]
    pdir = ws.directory(pid)

    finished = ws.launch_swarm(pid, payload)
    assert finished["status"] == "completed"
    assert finished["max_concurrent"] is None
    assert finished["counts"]["total"] == 35
    assert finished["counts"]["succeeded"] == 35
    assert finished["head_seq"] >= 36

    synth = next(m for m in finished["members"] if m["name"] == "Synthesizer")
    assert synth["stage"] == 1
    synth_file = pdir / "simulations" / synth["job_id"] / "workspace" / "combined.json"
    synth_data = json.loads(synth_file.read_text(encoding="utf-8"))
    assert len(synth_data["upstream"]) == 34
    assert "analyst-01/slice_01.json" in synth_data["upstream"]
    assert "analyst-34/slice_34.json" in synth_data["upstream"]


def test_add_worker_past_eight_members_and_set_max_concurrent(tmp_path: Path, monkeypatch):
    from conjecture_solver.web.swarm import control_swarm

    binary = tmp_path / "codex"
    _write_swarm_codex_stub(binary)
    monkeypatch.setenv("PATH", str(tmp_path) + os.pathsep + os.environ["PATH"])

    ws = Workspace(tmp_path / ".workspace")
    project = ws.create({"name": "Dynamic Scale", "agent": {"backend": "codex", "model": "test"}})
    pid = project["id"]

    initial_members = [
        {
            "name": f"Worker {i:02d}",
            "role": "worker",
            "task": f"Execute baseline task {i:02d}.",
            "completion_criteria": f"Write w{i:02d}.json.",
            "outputs": [f"w{i:02d}.json"],
            "timeout_seconds": 30,
        }
        for i in range(1, 9)
    ]
    launched = ws.launch_swarm(
        pid,
        {
            "title": "Grow past 8",
            "strategy": "parallel_explore",
            "max_concurrent": 4,
            "wait": True,
            "members": initial_members,
        },
    )
    swarm_id = launched["id"]
    assert launched["counts"]["succeeded"] == 8
    assert launched["max_concurrent"] == 4

    # Toggle max_concurrent between None (uncapped) and 4, rejecting invalid caps.
    uncapped = control_swarm(ws, pid, swarm_id, "set_max_concurrent", max_concurrent=None)
    assert uncapped["max_concurrent"] is None
    recapped = control_swarm(ws, pid, swarm_id, "set_max_concurrent", max_concurrent=4)
    assert recapped["max_concurrent"] == 4
    uncapped_again = control_swarm(ws, pid, swarm_id, "set_max_concurrent", max_concurrent=None)
    assert uncapped_again["max_concurrent"] is None
    for bad in (0, -2, True):
        with pytest.raises(ValueError, match="max_concurrent"):
            control_swarm(ws, pid, swarm_id, "set_max_concurrent", max_concurrent=bad)

    # Dynamically add 9th and 10th workers past the former MAX_SWARM_MEMBERS=8 limit.
    for extra_idx in (9, 10):
        added = control_swarm(
            ws,
            pid,
            swarm_id,
            "add_worker",
            worker_spec={
                "name": f"Worker {extra_idx:02d}",
                "role": "verifier",
                "task": f"Verify earlier batch in extra slot {extra_idx:02d}.",
                "completion_criteria": f"Write w{extra_idx:02d}.json.",
                "outputs": [f"w{extra_idx:02d}.json"],
                "depends_on": ["Worker 01", "Worker 08"],
                "timeout_seconds": 30,
            },
        )
        assert len(added["members"]) == extra_idx

    try:
        _wait_for(lambda: ws.swarm_detail(pid, swarm_id)["status"] == "completed", seconds=25)
    except BaseException:
        control_swarm(ws, pid, swarm_id, "stop_swarm")
        raise
    final = ws.swarm_detail(pid, swarm_id)
    assert final["counts"]["total"] == 10
    assert final["counts"]["succeeded"] == 10
    assert any("Updated max concurrent workers to uncapped" in m["content"] for m in final["board"])
    assert any("Updated max concurrent workers to 4" in m["content"] for m in final["board"])


def test_subagent_sigusr1_forwarded_safely_without_killing_controller(tmp_path: Path):
    import signal
    import subprocess
    import time

    from conjecture_solver.research_helper_runtime import file_sha
    from conjecture_solver.research_service import put
    from conjecture_solver.web.steering import submit_worker_steering

    root = tmp_path / "subagent-run"
    work = root / "workspace"
    (work / "inputs").mkdir(parents=True)
    conn = tmp_path / "conn.json"
    conn.write_text("{}", encoding="utf-8")
    put(
        work / "CONTEXT.json",
        {
            "name": "Steered Worker",
            "task": "Wait for SIGUSR1 steering signal.",
            "completion_criteria": "Write result.json after SIGUSR1.",
            "outputs": ["result.json"],
            "inputs": {},
        },
    )
    put(
        root / "request.json",
        {
            "id": "001-subagent-steered",
            "name": "Steered Worker",
            "command": "subagent: steered",
            "kind": "simulation",
            "subagent": True,
            "task": "Wait for SIGUSR1 steering signal.",
            "completion_criteria": "Write result.json after SIGUSR1.",
            "expected_outputs": ["result.json"],
            "timeout_seconds": 30.0,
            "work_directory": str(work),
            "inputs": [],
            "input_manifest": {},
            "context_sha256": file_sha(work / "CONTEXT.json"),
            "connection_file": str(conn),
            "created_at": time.time(),
        },
    )
    child_script = tmp_path / "child_worker.py"
    child_script.write_text(
        """
import json, signal, time
from pathlib import Path

got_usr1 = False

def on_usr1(*_):
    global got_usr1
    got_usr1 = True

signal.signal(signal.SIGUSR1, on_usr1)
Path("child_ready").touch()
deadline = time.time() + 10
while not got_usr1 and time.time() < deadline:
    time.sleep(0.02)
if not got_usr1:
    raise SystemExit(2)
Path("sigusr1_received.txt").write_text("ok", encoding="utf-8")
Path("result.json").write_text('{"steered": true}\\n', encoding="utf-8")
Path("HELPER_RESULT.json").write_text(
    json.dumps({
        "status": "completed",
        "summary": "Received forwarded SIGUSR1 steering signal cleanly.",
        "artifacts": ["result.json"],
        "checks": ["SIGUSR1 forwarded"],
        "unresolved": [],
    }),
    encoding="utf-8",
)
""",
        encoding="utf-8",
    )
    runner = tmp_path / "run_controller.py"
    runner.write_text(
        f"""
import subprocess, sys
from pathlib import Path
from conjecture_solver.web import subagents

real_popen = subprocess.Popen
def fake_popen(cmd, **kw):
    return real_popen([sys.executable, "-S", {str(child_script)!r}], **kw)

subagents.subprocess.Popen = fake_popen
raise SystemExit(subagents.run_subagent(Path({str(root)!r})))
""",
        encoding="utf-8",
    )
    env = os.environ.copy()
    env["PYTHONPATH"] = str(Path(__file__).resolve().parents[1] / "src")
    proc = subprocess.Popen([sys.executable, str(runner)], env=env)
    try:
        _wait_for(
            lambda: (work / "child_ready").exists() and (root / "process.json").exists(),
            seconds=10,
        )
        submit_worker_steering(root, "Pivot immediately", sender="Operator", mode="interrupt")
        rc = proc.wait(timeout=10)
    finally:
        if proc.poll() is None:
            proc.send_signal(signal.SIGKILL)
            proc.wait()
    assert rc == 0
    assert (work / "sigusr1_received.txt").read_text(encoding="utf-8") == "ok"
    state = json.loads((root / "state.json").read_text(encoding="utf-8"))
    assert state["status"] == "succeeded"


def test_workspace_agent_swarm_tools_readable_path_and_external_bridge(tmp_path: Path, monkeypatch):
    from conjecture_solver.workspace_agent import agent_tools, readable_study_path, run_external

    # 1. readable_study_path allowlists study_root / "swarm_results"
    study = tmp_path / "study"
    research = study / "research"
    research.mkdir(parents=True)
    (study / "research.json").write_text("{}", encoding="utf-8")
    swarm_out = study / "swarm_results" / "swarm_1" / "sw_1" / "out.json"
    swarm_out.parent.mkdir(parents=True)
    swarm_out.write_text('{"ok": true}\n', encoding="utf-8")
    assert readable_study_path(research, "../swarm_results/swarm_1/sw_1/out.json") == swarm_out
    with pytest.raises(ValueError, match="project's files directory"):
        readable_study_path(research, "../secret.txt")

    # 2. agent_tools uncapped launch_swarm & swarm_core board tools with since_seq
    ws = Workspace(tmp_path / ".workspace")
    ws.save_api({"base_url": "http://127.0.0.1:9999/v1"})
    project = ws.create({"name": "Tool Check", "agent": {"backend": "builtin", "model": "test"}})
    pid = project["id"]
    pdir = ws.directory(pid)
    board_dir = tmp_path / "board-test"
    tools = {
        t.name: t
        for t in agent_tools(
            pdir / "files",
            deadline=1e12,
            project=pid,
            workspace=ws,
            swarm_dir=board_dir,
            swarm_member="Analyst 1",
            swarm_role="analyst",
        )
    }
    launch_tool = tools["launch_swarm"]
    assert "1 to 8" not in launch_tool.description
    assert "1..8" not in json.dumps(launch_tool.inputs)
    assert "1..4" not in json.dumps(launch_tool.inputs)
    assert launch_tool.inputs["max_concurrent"]["nullable"] is True
    assert "set_max_concurrent" in tools["swarm_control"].description

    first = json.loads(tools["swarm_board_post"](message="Alpha result", kind="finding"))
    second = json.loads(tools["swarm_board_post"](message="Beta result", kind="finding"))
    assert first["seq"] == 1
    assert second["seq"] == 2
    after_first = json.loads(tools["swarm_board_read"](limit=10, since_seq=1))
    assert [m["seq"] for m in after_first] == [2]

    # 3. run_external omits STUDY_BRIEF.json bridge when workspace is None,
    #    and includes w.swarm_control inside interactive workspace bridge.
    captured_prompts: list[str] = []

    class FakeSupervisor:
        def __init__(self, args):
            args.state_dir.mkdir(parents=True, exist_ok=True)
            self.state = {}
            self.steering_requested = None
            self.record_review_identity = False

        def launch(self, output_dir, prompt_text):
            captured_prompts.append(prompt_text)
            (output_dir / "response.json").write_text(
                json.dumps({"type": "result", "result": "ok"}) + "\n", encoding="utf-8"
            )
            (output_dir / "stderr.log").write_text("", encoding="utf-8")
            return 0

    import conjecture_solver.agent_supervisor as agent_sup

    monkeypatch.setattr(agent_sup, "AgentSupervisor", FakeSupervisor)
    cfg = {"backend": "codex", "model": "test"}

    isolated_work = tmp_path / "isolated" / "workspace"
    isolated_work.mkdir(parents=True)
    isolated_turn = tmp_path / "isolated" / "turn1"
    isolated_turn.mkdir(parents=True)
    run_external("Worker prompt only", isolated_work, cfg, isolated_turn, workspace=None)
    assert captured_prompts[-1] == "Worker prompt only"
    assert "STUDY_BRIEF.json" not in captured_prompts[-1]

    ws_turn = tmp_path / "ws_turn"
    ws_turn.mkdir(parents=True)
    run_external("Interactive request", pdir / "files", cfg, ws_turn, workspace=ws)
    assert "STUDY_BRIEF.json" in captured_prompts[-1]
    assert "w.swarm_control" in captured_prompts[-1]
