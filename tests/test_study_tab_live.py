"""Backend API, CLI auto-attach, and hosted-guard tests for the Unified Live Study Tab."""

from __future__ import annotations

import hashlib
import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

import httpx
import pytest

from conjecture_solver.research_continuation import deliver, steering, submit
from conjecture_solver.research_service import ResearchService, put
from conjecture_solver.swarm_core import append_board
from conjecture_solver.web.application import SimjectureWebApplication
from conjecture_solver.web.server import create_server


@contextmanager
def serve(app: SimjectureWebApplication):
    server = create_server(app, port=0, background_maintenance=False)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _ts_value(value) -> float:
    if value is None:
        return 0.0
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str) and value:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    return 0.0


def _seed_rich_study(root: Path, *, active_swarm: bool = True) -> ResearchService:
    """Create a realistic running study with experiments, Director, swarm, imports, and guidance."""
    now = time.time()
    base_ts = now - 600.0
    service = ResearchService.create(
        root,
        "Verify second-order solver convergence across refined grids",
        wall_seconds=7200,
    )
    manifest = service.manifest | {
        "created_at": base_ts,
        "deadline": now + 7200,
        "swarm_policy": {"enabled": True, "max_workers": 8},
        "director_policy": {"enabled": True, "interval_seconds": 300},
    }
    put(root / "research.json", manifest)
    (root / "supervisor").mkdir(exist_ok=True)
    put(
        root / "supervisor/state.json",
        {
            "status": "running",
            "round": 3,
            "started_at": base_ts,
            "deadline": now + 7200,
            "updated_at": now - 5,
            "heartbeat_at": now - 2,
            "last_activity_at": now - 2,
            "activity": "Running grid convergence checks",
            "backend": "codex",
            "model": "gpt-5",
            "usage_by_thread": {
                "turn-001": {
                    "input_tokens": 12400,
                    "output_tokens": 3100,
                    "cached_input_tokens": 8200,
                    "reasoning_output_tokens": 950,
                    "requests": 3,
                }
            },
        },
    )
    return service


def _populate_live_records(service: ResearchService, *, active_swarm: bool = True) -> dict:
    root = service.root
    now = time.time()
    base_ts = now - 500.0

    # Completed experiment with outputs, console, and workspace artifact
    exp1_ws = root / "experiments/exp_001/workspace"
    exp1_ws.mkdir(parents=True, exist_ok=True)
    result_bytes = json.dumps({"max_error": 0.0012, "grid": 128}).encode("utf-8")
    (exp1_ws / "result.json").write_bytes(result_bytes)
    put(
        root / "experiments/exp_001.json",
        {
            "id": "exp_001",
            "status": "completed",
            "stage": "falsification",
            "purpose": "Compare solver residuals against uniform baseline",
            "key": "residual-check",
            "created_at": base_ts + 10,
            "started_at": base_ts + 12,
            "finished_at": base_ts + 28.2,
            "machine": "local",
            "binding": {
                "source": "run_check.py",
                "capability": "python",
                "args": ["--grid", "128"],
            },
            "execution": {
                "returncode": 0,
                "wall_seconds": 16.2,
                "stdout": "grid=128 max_error=0.0012\n",
                "stderr": "warning: fallback cache disabled\n",
                "timed_out": False,
            },
            "outputs": {"max_error": 0.0012},
            "artifacts": {
                "result.json": {"bytes": len(result_bytes), "sha256": _sha256(result_bytes)},
                "../escape.txt": {"bytes": 5, "sha256": "0" * 64},
            },
        },
    )

    # Running experiment with live stdout.log/stderr.log (no execution.stdout yet)
    exp2_dir = root / "experiments/exp_002"
    (exp2_dir / "workspace").mkdir(parents=True, exist_ok=True)
    (exp2_dir / "stdout.log").write_text("step=10 residual=0.0041\n", encoding="utf-8")
    (exp2_dir / "stderr.log").write_text("live stderr trace\n", encoding="utf-8")
    put(
        root / "experiments/exp_002.json",
        {
            "id": "exp_002",
            "status": "running",
            "stage": "exploration",
            "purpose": "Grid convergence check at N=256",
            "key": "grid-256",
            "created_at": base_ts + 40,
            "started_at": base_ts + 41,
            "machine": "local",
            "binding": {
                "source": "run_check.py",
                "capability": "python",
                "args": ["--grid", "256"],
            },
        },
    )

    # Swarm + worker + shared board entry
    swarm_id = "swarm_live_001"
    swarm_dir = root / "swarms" / swarm_id
    swarm_dir.mkdir(parents=True, exist_ok=True)
    worker_status = "running" if active_swarm else "succeeded"
    put(
        swarm_dir / "swarm.json",
        {
            "id": swarm_id,
            "title": "Parameter Sweep Swarm",
            "objective": "Sweep boundary dissipation regimes",
            "strategy": "parallel_explore",
            "status": "running" if active_swarm else "completed",
            "max_concurrent": 8,
            "created_at": base_ts + 50,
            "updated_at": base_ts + 55,
            "member_ids": ["sw_worker_1"],
        },
    )
    (root / "swarm_workers").mkdir(exist_ok=True)
    put(
        root / "swarm_workers/sw_worker_1.json",
        {
            "id": "sw_worker_1",
            "swarm_id": swarm_id,
            "name": "analyst-1",
            "slug": "analyst-1",
            "role": "analyst",
            "stage": 0,
            "status": worker_status,
            "created_at": base_ts + 51,
            "started_at": base_ts + 52,
            "finished_at": None if active_swarm else base_ts + 59,
            "depends_on": [],
            "task": "Check dissipation rate across CFL sweep",
            "outputs": ["branch_1.json"],
            "deliverables": [],
        },
    )
    append_board(
        swarm_dir,
        sender="analyst-1",
        sender_role="worker",
        content="High-CFL sweep converged with second-order slope.",
        recipient="all",
        kind="finding",
    )
    return {"base_ts": base_ts, "swarm_id": swarm_id}


def _populate_director_import_and_guidance(service: ResearchService, meta: dict) -> dict:
    root = service.root
    base_ts = meta["base_ts"]
    swarm_id = meta["swarm_id"]

    # Director decision with swarm_control_actions + leader acknowledgement
    (root / "director").mkdir(exist_ok=True)
    put(
        root / "director/dir_001.json",
        {
            "id": "dir_001",
            "created_at": base_ts + 70,
            "decision": "replan",
            "budget_feasibility": "feasible",
            "scientific_feasibility": "limited",
            "rationale": (
                "Coarse grid residual plateaued; refocus on N=256 and stop stalled branch."
            ),
            "next_action": "Run N=256 refinement and drop redundant worker.",
            "control_actions": [],
            "swarm_control_actions": [{"worker_id": "sw_worker_1", "status": "stopped"}],
        },
    )
    (root / "director-acks").mkdir(exist_ok=True)
    put(
        root / "director-acks/dir_001.json",
        {
            "id": "dir_001",
            "response": "plan",
            "reason": "Adopted N=256 refinement plan and pruned stalled worker branch.",
            "created_at": base_ts + 75,
            "authority": "Worker response",
        },
    )

    # Verified SHA-256 swarm artifact import
    (root / "swarm_imports").mkdir(exist_ok=True)
    import_digest = "a1b2c3d4" * 8
    put(
        root / "swarm_imports/imp_001.json",
        {
            "id": "imp_001",
            "swarm_id": swarm_id,
            "worker_id": "sw_worker_1",
            "worker_name": "analyst-1",
            "artifact": "branch_1.json",
            "destination": "imported/branch_1.json",
            "bytes": 256,
            "sha256": import_digest,
            "imported_at": base_ts + 80,
            "overwrite": False,
        },
    )

    # One applied (delivered) guidance and one queued guidance
    applied_rec = submit(root, "Keep independent energy conservation check.", key="seed-applied")
    deliver(ResearchService(root))
    queued_rec = submit(root, "Prioritize N=256 boundary residual sweep.", key="seed-queued")
    return {
        "import_digest": import_digest,
        "applied_id": applied_rec["id"],
        "queued_id": queued_rec["id"],
    }


def test_study_live_payload_timeline_categories_and_since_revision(tmp_path):
    service = _seed_rich_study(tmp_path / "study-rich", active_swarm=True)
    meta = _populate_live_records(service, active_swarm=True)
    extra = _populate_director_import_and_guidance(service, meta)
    app = SimjectureWebApplication(runs_root=tmp_path / "runs", scan_roots=(tmp_path,))
    token = app.registry.register(service.root)

    with serve(app) as base, httpx.Client(base_url=base) as client:
        resp = client.get(f"/api/workspace/study?id={token}")
        assert resp.status_code == 200
        data = resp.json()

        # Revision & enriched live projection
        rev1 = data["revision"]
        assert isinstance(rev1, str) and rev1
        live = data["live"]
        assert live["status"] == "running"
        assert live["round"] == 3
        now_obj = live["now"]
        assert now_obj["active"] is True
        assert now_obj["code"] == "swarm_active"
        assert now_obj["active_experiments"] == 1
        assert now_obj["active_swarm_workers"] == 1
        assert now_obj["queued_guidance"] == 1

        # Experiments summary: newest-first, no raw stdout/stderr bloat, traversal skipped
        exps = live["experiments"]
        assert [e["id"] for e in exps] == ["exp_002", "exp_001"]
        for item in exps:
            assert "stdout" not in item
            assert "stderr" not in item
            assert item["has_console"] is True
        exp1 = next(e for e in exps if e["id"] == "exp_001")
        assert exp1["stdout_bytes"] > 0
        assert exp1["stderr_bytes"] > 0
        assert "run_check.py" in exp1["command"]
        assert [a["name"] for a in exp1["artifacts"]] == ["result.json"]
        assert exp1["artifacts"][0]["path"] == "experiments/exp_001/workspace/result.json"

        # Swarm imports
        imports = live["swarm_imports"]
        assert len(imports) == 1
        assert imports[0]["sha256"] == extra["import_digest"]
        assert imports[0]["destination"] == "imported/branch_1.json"

        # Timeline: newest-first across all 4 categories
        timeline = live["timeline"]
        categories = {ev["category"] for ev in timeline}
        assert categories == {"runs", "swarm", "director", "guidance"}
        timestamps = [_ts_value(ev.get("timestamp")) for ev in timeline]
        assert timestamps == sorted(timestamps, reverse=True)

        kinds = {ev["kind"] for ev in timeline}
        assert {"experiment", "director", "swarm_event", "swarm_import", "guidance"}.issubset(kinds)

        director_ev = next(ev for ev in timeline if ev["kind"] == "director")
        assert director_ev["status"] == "replan"
        assert director_ev["data"]["acknowledgement"]["response"] == "plan"
        assert director_ev["data"]["swarm_control_actions"][0]["worker_id"] == "sw_worker_1"

        import_ev = next(ev for ev in timeline if ev["kind"] == "swarm_import")
        assert import_ev["status"] == "verified"
        assert import_ev["data"]["sha256"] == extra["import_digest"]

        guidance_events = {ev["data"]["id"]: ev for ev in timeline if ev["kind"] == "guidance"}
        assert guidance_events[extra["applied_id"]]["status"] == "applied"
        assert guidance_events[extra["queued_id"]]["status"] == "queued"

        # ?since=<rev> unchanged short-circuit
        same = client.get(f"/api/workspace/study?id={token}&since={rev1}")
        assert same.status_code == 200
        assert same.json() == {"unchanged": True, "revision": rev1}

        # Writing a new experiment flips ?since=<rev> back to full payload with new revision
        put(
            service.root / "experiments/exp_003.json",
            {
                "id": "exp_003",
                "status": "completed",
                "stage": "exploration",
                "purpose": "Post-revision check",
                "created_at": time.time(),
                "started_at": time.time(),
                "finished_at": time.time(),
                "execution": {"returncode": 0, "wall_seconds": 1.1, "stdout": "ok\n", "stderr": ""},
            },
        )
        changed = client.get(f"/api/workspace/study?id={token}&since={rev1}")
        assert changed.status_code == 200
        changed_body = changed.json()
        assert changed_body.get("unchanged") is not True
        assert changed_body["revision"] != rev1
        assert any(e["id"] == "exp_003" for e in changed_body["live"]["experiments"])

        # Submitting guidance also flips ?since=<rev2>
        rev2 = changed_body["revision"]
        submit(service.root, "Confirm convergence slope at N=512.", key="rev-flip-guidance")
        changed2 = client.get(f"/api/workspace/study?id={token}&since={rev2}")
        assert changed2.status_code == 200
        assert changed2.json().get("unchanged") is not True
        assert changed2.json()["revision"] != rev2


def test_study_experiment_console_truncation_live_tail_and_errors(tmp_path):
    service = _seed_rich_study(tmp_path / "study-exp", active_swarm=False)
    _populate_live_records(service, active_swarm=False)
    # Add a large-output experiment exceeding the 64 KiB cap
    big_stdout = "line-payload-" * 7000  # ~91 KiB
    put(
        service.root / "experiments/exp_big.json",
        {
            "id": "exp_big",
            "status": "completed",
            "stage": "exploration",
            "purpose": "Large console truncation check",
            "created_at": time.time(),
            "execution": {"returncode": 0, "wall_seconds": 2.0, "stdout": big_stdout, "stderr": ""},
        },
    )
    app = SimjectureWebApplication(runs_root=tmp_path / "runs", scan_roots=(tmp_path,))
    token = app.registry.register(service.root)

    with serve(app) as base, httpx.Client(base_url=base) as client:
        # Completed experiment with execution stdout/stderr + artifacts
        r1 = client.get(f"/api/workspace/study-experiment?id={token}&experiment=exp_001")
        assert r1.status_code == 200
        body1 = r1.json()
        assert body1["experiment_id"] == "exp_001"
        assert body1["status"] == "completed"
        assert body1["returncode"] == 0
        assert "grid=128 max_error=0.0012" in body1["stdout"]
        assert "fallback cache disabled" in body1["stderr"]
        assert "grid=128 max_error=0.0012" in body1["console_excerpt"]
        assert body1["truncated"] is False
        assert body1["outputs"] == {"max_error": 0.0012}
        assert [a["name"] for a in body1["artifacts"]] == ["result.json"]

        # Running experiment live tail fallback from stdout.log / stderr.log
        r2 = client.get(f"/api/workspace/study-experiment?id={token}&experiment=exp_002")
        assert r2.status_code == 200
        body2 = r2.json()
        assert body2["experiment_id"] == "exp_002"
        assert body2["status"] == "running"
        assert "step=10 residual=0.0041" in body2["stdout"]
        assert "live stderr trace" in body2["stderr"]
        assert "step=10 residual=0.0041" in body2["console_excerpt"]

        # Bounded truncation (>64 KiB)
        r_big = client.get(f"/api/workspace/study-experiment?id={token}&experiment=exp_big")
        assert r_big.status_code == 200
        body_big = r_big.json()
        assert body_big["truncated"] is True
        assert len(body_big["stdout"].encode("utf-8")) <= 64 * 1024
        assert len(body_big["console_excerpt"].encode("utf-8")) <= 64 * 1024 + 512

        # Path traversal and invalid experiment ids rejected with 400
        for bad_id in ["../secret", "..", "a/b", "exp$bad", "exp;rm", ""]:
            bad = client.get(
                "/api/workspace/study-experiment",
                params={"id": token, "experiment": bad_id},
            )
            assert bad.status_code == 400, f"Expected 400 for {bad_id!r}, got {bad.status_code}"

        # Nonexistent experiment rejected with 404
        missing = client.get(
            f"/api/workspace/study-experiment?id={token}&experiment=exp_missing_404"
        )
        assert missing.status_code == 404


def test_study_guidance_queue_delivery_and_readonly_guard(tmp_path):
    service = _seed_rich_study(tmp_path / "study-guide", active_swarm=False)
    app = SimjectureWebApplication(runs_root=tmp_path / "runs", scan_roots=(tmp_path,))
    token = app.registry.register(service.root)

    with serve(app) as base, httpx.Client(base_url=base) as client:
        boot = client.get("/api/workspace/bootstrap").json()
        headers = {"X-Simjecture-Token": boot["control_token"]}

        posted = client.post(
            "/api/workspace/study-guidance",
            headers=headers,
            json={
                "campaign": token,
                "message": "Check energy conservation to 1e-6 precision.",
                "request_key": "guide-key-1",
            },
        )
        assert posted.status_code == 200
        payload = posted.json()
        assert payload["message"] == "Check energy conservation to 1e-6 precision."
        assert len(payload["steering"]) == 1
        assert payload["steering"][0]["delivered_at"] is None
        guidance_id = payload["id"]

        # Timeline reflects queued status
        study_resp = client.get(f"/api/workspace/study?id={token}").json()
        rev_queued = study_resp["revision"]
        guide_ev = next(
            ev
            for ev in study_resp["live"]["timeline"]
            if ev["kind"] == "guidance" and ev["data"]["id"] == guidance_id
        )
        assert guide_ev["status"] == "queued"

        # Mark delivered -> timeline reflects applied and revision changes
        deliver(ResearchService(service.root))
        study_after = client.get(f"/api/workspace/study?id={token}&since={rev_queued}").json()
        assert study_after.get("unchanged") is not True
        assert study_after["revision"] != rev_queued
        guide_ev_after = next(
            ev
            for ev in study_after["live"]["timeline"]
            if ev["kind"] == "guidance" and ev["data"]["id"] == guidance_id
        )
        assert guide_ev_after["status"] == "applied"
        assert guide_ev_after["data"]["delivered_at"] is not None

    # Read-only session blocks POST /api/workspace/study-guidance with 403
    ro_service = _seed_rich_study(tmp_path / "study-guide-ro", active_swarm=False)
    ro_app = SimjectureWebApplication(
        runs_root=tmp_path / "runs-ro", scan_roots=(tmp_path,), allow_mutations=False
    )
    ro_token = ro_app.registry.register(ro_service.root)
    with serve(ro_app) as base, httpx.Client(base_url=base) as client:
        boot = client.get("/api/workspace/bootstrap").json()
        blocked = client.post(
            "/api/workspace/study-guidance",
            headers={"X-Simjecture-Token": boot["control_token"]},
            json={"campaign": ro_token, "message": "Should be rejected"},
        )
        assert blocked.status_code == 403
    assert steering(ro_service.root) == []


def _tree_bytes(root: Path) -> dict[Path, bytes]:
    return {p.relative_to(root): p.read_bytes() for p in root.rglob("*") if p.is_file()}


def test_cli_auto_attach_idempotency_context_delete_and_guards(tmp_path):
    # Real CLI study: has BOTH research.json AND study-launch.json
    cli_service = ResearchService.create(
        tmp_path / "cli-external-study",
        "CLI launched convergence study on shock boundary",
        wall_seconds=3600,
    )
    put(
        cli_service.root / "study-launch.json",
        {
            "hours": 1.0,
            "created_at": time.time(),
            "mode": "minimal",
            "backend": "codex",
            "model": "gpt-5",
        },
    )

    # Bare ResearchService fixture: NO study-launch.json -> MUST NOT auto-attach
    bare_service = ResearchService.create(
        tmp_path / "bare-fixture-study",
        "Bare unit test fixture without launch manifest",
        wall_seconds=3600,
    )

    app = SimjectureWebApplication(runs_root=tmp_path / "runs", scan_roots=(tmp_path,))
    cli_token = app.registry.register(cli_service.root)
    bare_token = app.registry.register(bare_service.root)

    # campaign_snapshot() MUST stay strictly read-only and never auto-attach
    before_cli = _tree_bytes(cli_service.root)
    snap_before = app.campaign_snapshot(cli_token)
    assert snap_before["workspace_context"] is None
    assert app.workspace.projects() == []
    assert _tree_bytes(cli_service.root) == before_cli

    with serve(app) as base:
        # Concurrent & repeated bootstrap calls must attach idempotently (exactly 1 conversation)
        def fetch_bootstrap(_):
            with httpx.Client(base_url=base) as c:
                r = c.get("/api/workspace/bootstrap")
                assert r.status_code == 200
                return r.json()

        with ThreadPoolExecutor(max_workers=4) as pool:
            boots = list(pool.map(fetch_bootstrap, range(4)))

        projects = boots[-1]["projects"]
        assert len(projects) == 1
        attached = projects[0]
        assert attached.get("cli_attached") is True
        assert attached.get("brief_launched") == cli_token
        assert len(attached["studies"]) == 1
        study_rec = attached["studies"][0]
        assert study_rec["campaign"] == cli_token
        assert study_rec.get("external_cli") is True
        assert Path(study_rec["path"]).resolve() == cli_service.root.resolve()

        # Bare fixture without study-launch.json was NOT attached
        assert app.workspace.campaign_context(bare_token, bare_service.root) is None

        # campaign_context() & campaign_snapshot() resolve attached CLI study cleanly
        ctx = app.workspace.campaign_context(cli_token, cli_service.root)
        assert ctx is not None
        assert ctx["project_id"] == attached["id"]
        assert ctx["campaign"] == cli_token
        assert app.campaign_snapshot(cli_token)["workspace_context"]["project_id"] == attached["id"]

        # write_index() succeeds without raising ValueError on external path
        conv_dir = app.workspace.directory(attached["id"])
        app.workspace.write_index(conv_dir)
        assert (conv_dir / "README.md").is_file()

        # Deleting the attached conversation removes the conversation but preserves CLI study folder
        app.workspace.delete_project(attached["id"], {"confirm": attached["id"]})
        assert not conv_dir.exists()
        assert cli_service.root.is_dir()
        assert (cli_service.root / "research.json").is_file()
        assert (cli_service.root / "study-launch.json").is_file()


def test_cli_auto_attach_blocked_when_readonly(tmp_path):
    cli_service = ResearchService.create(
        tmp_path / "cli-ro-study",
        "Read-only mode must never auto-attach CLI studies",
        wall_seconds=3600,
    )
    put(
        cli_service.root / "study-launch.json",
        {"hours": 1.0, "created_at": time.time(), "mode": "minimal", "backend": "codex"},
    )
    app = SimjectureWebApplication(
        runs_root=tmp_path / "runs-ro", scan_roots=(tmp_path,), allow_mutations=False
    )
    app.registry.register(cli_service.root)
    assert app.sync_cli_studies() == []
    with serve(app) as base, httpx.Client(base_url=base) as client:
        boot = client.get("/api/workspace/bootstrap")
        assert boot.status_code == 200
        assert boot.json()["projects"] == []
    assert app.workspace.projects() == []


def _hosted_session(app):
    TestClient = pytest.importorskip("fastapi.testclient").TestClient
    client = TestClient(app)
    resp = client.post("/api/session", json={}, headers={"Origin": "http://testserver"})
    assert resp.status_code == 200
    client.headers.update(
        {"Origin": "http://testserver", "X-CSRF-Token": resp.json()["csrf_token"]}
    )
    return client


def test_hosted_workspace_study_live_projection_experiment_and_guards(tmp_path):
    pytest.importorskip("fastapi.testclient")
    from conjecture_solver.public.server import create_app

    (tmp_path / "provider.json").write_text(
        json.dumps(
            {
                "api_key": "hosted-secret-key",
                "model": "hosted-model",
                "base_url": "https://provider.example/v1",
                "public_enabled": True,
            }
        )
    )
    (tmp_path / "settings.json").write_text(json.dumps({"public_origin": "http://testserver"}))
    hosted_app = create_app(tmp_path, dispatch=False, secure_cookies=False)

    tenant_a = _hosted_session(hosted_app)
    tenant_b = _hosted_session(hosted_app)

    proj = tenant_a.post("/api/workspace/projects", json={"name": "Hosted live study"}).json()
    brief_resp = tenant_a.post(
        "/api/workspace/brief",
        json={
            "project": proj["id"],
            "question": "Check hosted live projection and tenant isolation",
            "success_criteria": "Verify live experiment console",
            "constraints": "Hosted only",
        },
    )
    assert brief_resp.status_code == 200
    launch_resp = tenant_a.post("/api/workspace/launch", json={"project": proj["id"]})
    assert launch_resp.status_code == 200
    job_id = launch_resp.json()["campaign"]

    # Seed the hosted job's study directory with a recorded experiment
    study_root = hosted_app.state.store.root / "jobs" / job_id / "study"
    svc = ResearchService.create(study_root, "Check hosted live projection", wall_seconds=1800)
    ws = svc.root / "experiments/exp_hosted_1/workspace"
    ws.mkdir(parents=True, exist_ok=True)
    res_bytes = json.dumps({"energy_drift": 1e-5}).encode("utf-8")
    (ws / "result.json").write_bytes(res_bytes)
    put(
        svc.root / "experiments/exp_hosted_1.json",
        {
            "id": "exp_hosted_1",
            "status": "completed",
            "stage": "exploration",
            "purpose": "Hosted energy drift verification",
            "created_at": time.time() - 30,
            "started_at": time.time() - 29,
            "finished_at": time.time() - 20,
            "binding": {"source": "check.py", "capability": "python", "args": []},
            "execution": {
                "returncode": 0,
                "wall_seconds": 9.0,
                "stdout": "hosted_drift=1e-5\n",
                "stderr": "",
            },
            "outputs": {"energy_drift": 1e-5},
            "artifacts": {"result.json": {"bytes": len(res_bytes), "sha256": _sha256(res_bytes)}},
        },
    )

    # Tenant A receives enriched live projection with swarm strictly disabled (None)
    study_resp = tenant_a.get(f"/api/workspace/study?id={job_id}")
    assert study_resp.status_code == 200
    study_body = study_resp.json()
    live = study_body["live"]
    assert live["swarm"] is None
    assert live["swarm_policy"]["enabled"] is False
    assert isinstance(live["now"], dict)
    assert [e["id"] for e in live["experiments"]] == ["exp_hosted_1"]
    assert any(ev["kind"] == "experiment" for ev in live["timeline"])
    assert "steering" in study_body

    # Tenant A fetches tenant-scoped bounded experiment console
    exp_resp = tenant_a.get(
        f"/api/workspace/study-experiment?id={job_id}&experiment=exp_hosted_1"
    )
    assert exp_resp.status_code == 200
    exp_body = exp_resp.json()
    assert exp_body["experiment_id"] == "exp_hosted_1"
    assert "hosted_drift=1e-5" in exp_body["stdout"]
    assert "hosted_drift=1e-5" in exp_body["console_excerpt"]
    assert [a["name"] for a in exp_body["artifacts"]] == ["result.json"]

    # Path traversal (400), missing experiment (404), and cross-tenant isolation (404)
    assert (
        tenant_a.get(
            "/api/workspace/study-experiment", params={"id": job_id, "experiment": "../research"}
        ).status_code
        == 400
    )
    assert (
        tenant_a.get(
            f"/api/workspace/study-experiment?id={job_id}&experiment=exp_missing"
        ).status_code
        == 404
    )
    assert (
        tenant_b.get(
            f"/api/workspace/study-experiment?id={job_id}&experiment=exp_hosted_1"
        ).status_code
        == 404
    )
    assert tenant_b.get(f"/api/workspace/study?id={job_id}").status_code == 404

    # Hosted workspace blocks local-only steering & swarm mutations with 403
    for route, body in (
        ("study-guidance", {"campaign": job_id, "message": "Disallowed hosted guidance"}),
        ("steer-study", {"campaign": job_id, "message": "Disallowed hosted steer"}),
        (
            "study-swarm-control",
            {"campaign": job_id, "action": "stop_swarm", "swarm_id": "swarm_1"},
        ),
    ):
        assert tenant_a.post(f"/api/workspace/{route}", json=body).status_code == 403
