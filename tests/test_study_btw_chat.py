"""Tests for study-aware /btw side-chat snapshotting, security, and HTTP API."""

from __future__ import annotations

import json
import threading
import time
from contextlib import contextmanager
from pathlib import Path

import httpx
import pytest

from conjecture_solver.btw_chat import (
    FORKED_HISTORY_FILE,
    create_btw_side_chat,
    format_forked_history_prompt,
    read_forked_history_preview,
)
from conjecture_solver.research_service import ResearchService, put
from conjecture_solver.swarm_core import append_board
from conjecture_solver.web.application import SimjectureWebApplication
from conjecture_solver.web.server import create_server


@contextmanager
def live_server(tmp_path: Path, *, allow_mutations: bool = True):
    app = SimjectureWebApplication(
        runs_root=tmp_path / "runs",
        scan_roots=(tmp_path,),
        allow_mutations=allow_mutations,
    )
    server = create_server(app, port=0, background_maintenance=False)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        headers = {
            "X-Simjecture-Token": server.control_token,
            "Content-Type": "application/json",
        }
        with httpx.Client(
            base_url=f"http://127.0.0.1:{server.server_port}",
            trust_env=False,
            timeout=60.0,
        ) as client:
            yield app, client, headers
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def _tree_snapshot(root: Path) -> dict[Path, bytes]:
    return {
        p.relative_to(root): p.read_bytes()
        for p in sorted(root.rglob("*"))
        if p.is_file() and not p.is_symlink()
    }


def _seed_study(
    root: Path,
    *,
    question: str = "Verify second-order convergence across refined grids",
    status: str = "running",
    round_num: int = 3,
    activity: str = "Running grid convergence checks",
    report_conclusion: str | None = None,
    with_extras: bool = True,
) -> Path:
    now = time.time()
    base_ts = now - 420.0
    service = ResearchService.create(root, question, wall_seconds=3600)
    manifest = service.manifest | {
        "created_at": base_ts,
        "deadline": now + 3600,
        "swarm_policy": {"enabled": True, "max_workers": 4},
    }
    put(root / "research.json", manifest)
    (root / "supervisor").mkdir(exist_ok=True)
    put(
        root / "supervisor/state.json",
        {
            "status": status,
            "round": round_num,
            "started_at": base_ts,
            "deadline": now + 3600,
            "updated_at": now - 5,
            "heartbeat_at": now - 2,
            "last_activity_at": now - 2,
            "activity": activity,
            "backend": "codex",
            "model": "gpt-5",
        },
    )
    if not with_extras:
        return root
    put(
        root / "experiments/exp_001.json",
        {
            "id": "exp_001",
            "status": "completed",
            "stage": "falsification",
            "purpose": "Compare solver residuals on N=128 grid",
            "created_at": base_ts + 20,
            "started_at": base_ts + 22,
            "finished_at": base_ts + 40,
            "machine": "local",
            "binding": {"source": "check.py", "capability": "python", "args": ["--n", "128"]},
            "execution": {"returncode": 0, "wall_seconds": 18.0, "stdout": "err=0.0012\n"},
            "outputs": {"max_error": 0.0012, "order": 2.01},
        },
    )
    (root / "director").mkdir(exist_ok=True)
    put(
        root / "director/dir_001.json",
        {
            "id": "dir_001",
            "created_at": base_ts + 60,
            "decision": "continue",
            "rationale": "Grid N=128 confirmed 2nd-order slope; refine to N=256.",
            "next_action": "Run N=256 verification",
        },
    )
    swarm_dir = root / "swarms/swarm_live_001"
    swarm_dir.mkdir(parents=True, exist_ok=True)
    put(
        swarm_dir / "swarm.json",
        {
            "id": "swarm_live_001",
            "title": "Refinement Sweep Swarm",
            "objective": "Sweep CFL numbers",
            "strategy": "parallel_explore",
            "status": "running",
            "created_at": base_ts + 80,
            "updated_at": base_ts + 90,
            "member_ids": ["sw_worker_1"],
        },
    )
    (root / "swarm_workers").mkdir(exist_ok=True)
    put(
        root / "swarm_workers/sw_worker_1.json",
        {
            "id": "sw_worker_1",
            "swarm_id": "swarm_live_001",
            "name": "analyst-1",
            "role": "analyst",
            "status": "succeeded",
            "created_at": base_ts + 81,
            "started_at": base_ts + 82,
            "finished_at": base_ts + 95,
        },
    )
    append_board(
        swarm_dir,
        sender="analyst-1",
        sender_role="worker",
        content="CFL=0.4 sweep matched second-order convergence.",
        recipient="all",
        kind="finding",
    )
    (root / "swarm_imports").mkdir(exist_ok=True)
    put(
        root / "swarm_imports/imp_001.json",
        {
            "id": "imp_001",
            "swarm_id": "swarm_live_001",
            "worker_id": "sw_worker_1",
            "worker_name": "analyst-1",
            "artifact": "cfl_table.json",
            "destination": "data/cfl_table.json",
            "imported_at": base_ts + 100,
        },
    )
    if report_conclusion:
        put(
            root / "report.json",
            {
                "status": status,
                "conclusion": report_conclusion,
            },
        )
    return root


def _attach_study_to_project(workspace, project_id: str, entry: dict) -> None:
    proj_path = workspace.directory(project_id) / "project.json"
    rec = json.loads(proj_path.read_text(encoding="utf-8"))
    rec.setdefault("studies", []).append(entry)
    put(proj_path, rec)


def test_study_btw_snapshot_prompt_continuing_and_preview(tmp_path: Path):
    app = SimjectureWebApplication(runs_root=tmp_path / "runs", scan_roots=(tmp_path,))
    parent_id = app.workspace.create({"name": "Grid Convergence Study"})["id"]
    study_dir = _seed_study(
        app.workspace.directory(parent_id) / "studies/camp_rich",
        status="completed",
        round_num=5,
        activity="Investigation finished",
        report_conclusion="Second-order convergence verified with slope 2.01 across N=64..256.",
    )
    token = app.registry.register(study_dir)
    _attach_study_to_project(
        app.workspace,
        parent_id,
        {"campaign": token, "question": "Grid convergence", "path": str(study_dir)},
    )
    created = create_btw_side_chat(
        app.workspace,
        parent_id,
        "Why did N=128 give max_error=0.0012?",
        auto_send=False,
        campaign=token,
        application=app,
    )
    side_id = created["project_id"]
    side_dir = app.workspace.directory(side_id)
    assert created["side_chat"]["forked_study_attached"] is True
    assert created["side_chat"]["study_campaign"] == token

    fork_doc = json.loads((side_dir / FORKED_HISTORY_FILE).read_text(encoding="utf-8"))
    assert fork_doc["schema_version"] == 1
    assert fork_doc["snapshot_sha256"]
    ctx = fork_doc["study_context"]
    assert ctx["campaign"] == token
    assert ctx["status"] == "completed"
    assert ctx["round"] == 5
    assert isinstance(ctx["elapsed_seconds"], float)
    assert ctx["backend"] == "codex/gpt-5"
    assert "second-order convergence" in ctx["question"].lower()
    assert len(ctx["question"]) <= 600
    assert len(ctx["now_summary"]) <= 300
    assert 1 <= len(ctx["recent_experiments"]) <= 6
    assert ctx["recent_experiments"][0]["id"] == "exp_001"
    assert "max_error=0.0012" in ctx["recent_experiments"][0]["summary"]
    assert len(ctx["recent_experiments"][0]["summary"]) <= 240
    assert 1 <= len(ctx["recent_timeline"]) <= 8
    assert all(len(ev["summary"]) <= 240 for ev in ctx["recent_timeline"])
    assert "swarm" in ctx["swarm_summary"].lower()
    assert "import" in ctx["swarm_summary"].lower()
    assert len(ctx["swarm_summary"]) <= 300
    assert "slope 2.01" in ctx["report_summary"]
    assert len(ctx["report_summary"]) <= 2000
    assert Path(ctx["study_dir"]).resolve() == study_dir.resolve()

    turn1_prompt = format_forked_history_prompt(side_dir, continuing=False)
    assert "AUTONOMOUS STUDY CONTEXT (FORKED SNAPSHOT):" in turn1_prompt
    assert token in turn1_prompt
    assert "round=5" in turn1_prompt
    assert "max_error=0.0012" in turn1_prompt
    assert "slope 2.01" in turn1_prompt
    assert str(study_dir.resolve()) in turn1_prompt
    assert "do not modify running study state" in turn1_prompt.lower()

    cont_prompt = format_forked_history_prompt(side_dir, continuing=True)
    assert "forked conversation history" in cont_prompt.lower()
    assert "autonomous study snapshot" in cont_prompt.lower()
    assert "still apply" in cont_prompt.lower()

    preview = read_forked_history_preview(side_dir)
    assert len(preview) == 1
    assert preview[0]["role"] == "study"
    assert "completed" in preview[0]["text"]
    assert len(preview[0]["text"]) <= 300

    detail = app.workspace.project(side_id)
    assert detail["forked_study_attached"] is True
    assert detail["study_campaign"] == token
    assert detail["forked_history_preview"][0]["role"] == "study"


def test_study_btw_auto_detects_latest_and_handles_starting_study(tmp_path: Path):
    app = SimjectureWebApplication(runs_root=tmp_path / "runs", scan_roots=(tmp_path,))
    parent_id = app.workspace.create({"name": "Multi-Study Conversation"})["id"]
    p_dir = app.workspace.directory(parent_id)

    old_dir = _seed_study(
        p_dir / "studies/camp_old",
        question="Older baseline study question",
        status="completed",
        round_num=2,
        with_extras=False,
    )
    # Starting/partial study: ONLY research.json (no supervisor/state.json, no report.json)
    new_dir = p_dir / "studies/camp_new"
    new_dir.mkdir(parents=True)
    put(new_dir / "research.json", {"hypothesis": "Freshly started newest study hypothesis"})

    tok_old = app.registry.register(old_dir)
    tok_new = app.registry.register(new_dir)
    _attach_study_to_project(app.workspace, parent_id, {"campaign": tok_old, "path": str(old_dir)})
    _attach_study_to_project(app.workspace, parent_id, {"campaign": tok_new, "path": str(new_dir)})

    auto_res = create_btw_side_chat(
        app.workspace, parent_id, "", auto_send=False, application=app
    )
    assert auto_res["side_chat"]["forked_study_attached"] is True
    assert auto_res["side_chat"]["study_campaign"] == tok_new
    auto_doc = json.loads(
        (app.workspace.directory(auto_res["project_id"]) / FORKED_HISTORY_FILE).read_text("utf-8")
    )
    assert auto_doc["study_context"]["campaign"] == tok_new
    assert "newest study hypothesis" in auto_doc["study_context"]["question"].lower()
    assert auto_doc["study_context"]["status"] == "initialized"

    # Explicit older campaign selects older study
    old_res = create_btw_side_chat(
        app.workspace, parent_id, "", auto_send=False, campaign=tok_old, application=app
    )
    assert old_res["side_chat"]["study_campaign"] == tok_old


def test_cli_attached_zero_turn_study_btw_is_readonly_and_nonblocking(tmp_path: Path, monkeypatch):
    import conjecture_solver.web.workspace as ws_mod

    cli_root = _seed_study(
        tmp_path / "cli-external-study",
        question="CLI shock boundary convergence run",
        status="running",
        round_num=4,
        activity="Running N=256 refinement",
    )
    put(
        cli_root / "study-launch.json",
        {"hours": 1.0, "created_at": time.time(), "mode": "minimal", "backend": "codex"},
    )
    app = SimjectureWebApplication(runs_root=tmp_path / "runs", scan_roots=(tmp_path,))
    token = app.registry.register(cli_root)
    app.sync_cli_studies()
    projects = app.workspace.projects()
    assert len(projects) == 1
    parent_id = projects[0]["id"]
    assert projects[0].get("cli_attached") is True

    monkeypatch.setattr(
        app.workspace,
        "project_connection",
        lambda _: {"backend": "builtin", "model": "fixture", "api_key": "fixture"},
    )
    monkeypatch.setattr(app.workspace, "inventory_context", lambda: "")
    monkeypatch.setattr(ws_mod, "spawn", lambda *args: {})

    before_tree = _tree_snapshot(cli_root)
    before_names = {p.relative_to(cli_root) for p in cli_root.rglob("*")}

    res = create_btw_side_chat(
        app.workspace,
        parent_id,
        "What is the latest experiment residual?",
        auto_send=True,
        campaign=token,
        application=app,
    )
    assert res["turn_started"] is True
    assert res["side_chat"]["forked_message_count"] == 0
    assert res["side_chat"]["forked_study_attached"] is True
    assert res["side_chat"]["study_campaign"] == token

    side_dir = app.workspace.directory(res["project_id"])
    preview = read_forked_history_preview(side_dir)
    assert len(preview) == 1
    assert preview[0]["role"] == "study"
    assert "shock boundary" in preview[0]["text"].lower()

    turns = sorted((side_dir / "turns").iterdir())
    assert len(turns) == 1
    prompt_text = (turns[0] / "prompt.txt").read_text(encoding="utf-8")
    assert "AUTONOMOUS STUDY CONTEXT (FORKED SNAPSHOT):" in prompt_text
    assert "CLI shock boundary convergence run" in prompt_text
    assert prompt_text.index("AUTONOMOUS STUDY CONTEXT") < prompt_text.index(
        "CURRENT USER REQUEST:"
    )

    # Strictly zero files created or modified inside the running study directory
    after_names = {p.relative_to(cli_root) for p in cli_root.rglob("*")}
    assert after_names == before_names
    assert _tree_snapshot(cli_root) == before_tree
    assert not (cli_root / ".service.lock").exists()


def test_security_cross_conversation_campaign_never_leaks(tmp_path: Path):
    app = SimjectureWebApplication(runs_root=tmp_path / "runs", scan_roots=(tmp_path,))
    conv_a = app.workspace.create({"name": "Conversation A (no studies)"})["id"]
    conv_b = app.workspace.create({"name": "Conversation B (secret study)"})["id"]
    conv_c = app.workspace.create({"name": "Conversation C (own study)"})["id"]

    secret_study = _seed_study(
        app.workspace.directory(conv_b) / "studies/secret_camp",
        question="TOP_SECRET_HYPOTHESIS_BETA",
        report_conclusion="TOP_SECRET_CONCLUSION_BETA",
    )
    own_study = _seed_study(
        app.workspace.directory(conv_c) / "studies/own_camp",
        question="OWN_HYPOTHESIS_GAMMA",
        with_extras=False,
    )
    tok_b = app.registry.register(secret_study)
    tok_c = app.registry.register(own_study)
    _attach_study_to_project(app.workspace, conv_b, {"campaign": tok_b, "path": str(secret_study)})
    _attach_study_to_project(app.workspace, conv_c, {"campaign": tok_c, "path": str(own_study)})

    # Parent A (no studies) asking for B's campaign must NOT get B's study context
    res_a = create_btw_side_chat(
        app.workspace, conv_a, "", auto_send=False, campaign=tok_b, application=app
    )
    assert res_a["side_chat"]["forked_study_attached"] is False
    assert res_a["side_chat"]["study_campaign"] == ""
    dir_a = app.workspace.directory(res_a["project_id"])
    doc_a = json.loads((dir_a / FORKED_HISTORY_FILE).read_text(encoding="utf-8"))
    assert "study_context" not in doc_a
    assert "TOP_SECRET" not in format_forked_history_prompt(dir_a)
    assert read_forked_history_preview(dir_a) == []

    # Parent C (has own study) asking for B's campaign must NOT leak B's study
    res_c = create_btw_side_chat(
        app.workspace, conv_c, "", auto_send=False, campaign=tok_b, application=app
    )
    assert res_c["side_chat"]["forked_study_attached"] is False
    dir_c = app.workspace.directory(res_c["project_id"])
    assert "TOP_SECRET" not in format_forked_history_prompt(dir_c)


def test_security_symlinks_ignored_for_study_dir_and_json_files(tmp_path: Path):
    app = SimjectureWebApplication(runs_root=tmp_path / "runs", scan_roots=(tmp_path,))
    real_outside = _seed_study(
        tmp_path / "outside_real_study",
        question="OUTSIDE_SYMLINK_SECRET",
        report_conclusion="OUTSIDE_REPORT_SECRET",
    )

    # Case 1: Symlinked study directory (both via entry["path"] and registry token)
    conv_dir_sym = app.workspace.create({"name": "Symlink Study Dir"})["id"]
    sym_dir = app.workspace.directory(conv_dir_sym) / "studies/linked_study"
    sym_dir.parent.mkdir(parents=True, exist_ok=True)
    sym_dir.symlink_to(real_outside, target_is_directory=True)
    tok_sym = app.registry.register(sym_dir)
    _attach_study_to_project(
        app.workspace, conv_dir_sym, {"campaign": tok_sym, "path": str(sym_dir)}
    )
    res_dir = create_btw_side_chat(
        app.workspace, conv_dir_sym, "", auto_send=False, campaign=tok_sym, application=app
    )
    assert res_dir["side_chat"]["forked_study_attached"] is False
    doc_dir = json.loads(
        (app.workspace.directory(res_dir["project_id"]) / FORKED_HISTORY_FILE).read_text("utf-8")
    )
    assert "study_context" not in doc_dir

    # Also when entry omits "path" and relies solely on registry.resolve(tok_sym)
    conv_reg_sym = app.workspace.create({"name": "Symlink Registry Study"})["id"]
    _attach_study_to_project(app.workspace, conv_reg_sym, {"campaign": tok_sym})
    res_reg = create_btw_side_chat(
        app.workspace, conv_reg_sym, "", auto_send=False, campaign=tok_sym, application=app
    )
    assert res_reg["side_chat"]["forked_study_attached"] is False

    # Case 2: Symlinked research.json inside regular directory
    conv_file_sym = app.workspace.create({"name": "Symlink research.json"})["id"]
    bad_dir = app.workspace.directory(conv_file_sym) / "studies/bad_research_json"
    bad_dir.mkdir(parents=True, exist_ok=True)
    (bad_dir / "research.json").symlink_to(real_outside / "research.json")
    _attach_study_to_project(
        app.workspace, conv_file_sym, {"campaign": "tok_bad_manifest", "path": str(bad_dir)}
    )
    res_file = create_btw_side_chat(
        app.workspace, conv_file_sym, "", auto_send=False, campaign="tok_bad_manifest"
    )
    assert res_file["side_chat"]["forked_study_attached"] is False

    # Case 3: Regular research.json + symlinked report.json/state.json -> secrets skipped
    conv_inner_sym = app.workspace.create({"name": "Symlink inner report"})["id"]
    ok_dir = app.workspace.directory(conv_inner_sym) / "studies/inner_sym"
    ok_dir.mkdir(parents=True, exist_ok=True)
    put(ok_dir / "research.json", {"hypothesis": "Legitimate regular manifest"})
    (ok_dir / "report.json").symlink_to(real_outside / "report.json")
    (ok_dir / "supervisor").mkdir()
    (ok_dir / "supervisor/state.json").symlink_to(real_outside / "supervisor/state.json")
    _attach_study_to_project(
        app.workspace, conv_inner_sym, {"campaign": "tok_inner", "path": str(ok_dir)}
    )
    res_inner = create_btw_side_chat(
        app.workspace, conv_inner_sym, "", auto_send=False, campaign="tok_inner"
    )
    assert res_inner["side_chat"]["forked_study_attached"] is True
    inner_doc = json.loads(
        (app.workspace.directory(res_inner["project_id"]) / FORKED_HISTORY_FILE).read_text("utf-8")
    )
    assert inner_doc["study_context"]["report_summary"] == ""
    assert "OUTSIDE_REPORT_SECRET" not in format_forked_history_prompt(
        app.workspace.directory(res_inner["project_id"])
    )


def test_http_api_btw_create_passes_application_and_readonly_hosted_reject(tmp_path: Path):
    with live_server(tmp_path / "rw") as (app, client, headers):
        parent_id = app.workspace.create({"name": "API Study Chat"})["id"]
        study_dir = _seed_study(
            app.workspace.directory(parent_id) / "studies/api_camp",
            question="Verify HTTP API passes application registry to /btw",
            report_conclusion="HTTP API registry resolution succeeded.",
        )
        token = app.registry.register(study_dir)
        # Deliberately omit "path" so ONLY application.registry.resolve(token) can find study_dir!
        _attach_study_to_project(app.workspace, parent_id, {"campaign": token})

        resp = client.post(
            "/api/workspace/btw/create",
            headers=headers,
            json={
                "parent_project_id": parent_id,
                "campaign": token,
                "prompt": "",
                "auto_send": False,
            },
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["side_chat"]["forked_study_attached"] is True
        assert body["side_chat"]["study_campaign"] == token

        side_id = body["side_chat"]["project_id"]
        proj_resp = client.get("/api/workspace/project", params={"id": side_id})
        assert proj_resp.status_code == 200
        detail = proj_resp.json()
        assert detail["forked_study_attached"] is True
        assert detail["study_campaign"] == token
        assert detail["forked_history_preview"][0]["role"] == "study"
        assert "application registry" in detail["forked_history_preview"][0]["text"].lower()

        listed = client.get("/api/workspace/btw/list", params={"project_id": parent_id}).json()
        assert listed["side_chats"][0]["forked_study_attached"] is True
        assert listed["side_chats"][0]["study_campaign"] == token

    # Read-only local mode rejects POST /api/workspace/btw/create with 403
    with live_server(tmp_path / "ro", allow_mutations=False) as (ro_app, ro_client, ro_headers):
        ro_resp = ro_client.post(
            "/api/workspace/btw/create",
            headers=ro_headers,
            json={
                "parent_project_id": "any-project",
                "campaign": "any-campaign",
                "prompt": "Blocked in read-only mode",
            },
        )
        assert ro_resp.status_code == 403
        assert ro_app.workspace.projects() == []

    # Hosted mode also rejects POST /api/workspace/btw/create (never permits side-chat creation)
    TestClient = pytest.importorskip("fastapi.testclient").TestClient
    from conjecture_solver.public.server import create_app

    hosted_root = tmp_path / "hosted"
    hosted_root.mkdir()
    (hosted_root / "provider.json").write_text(
        json.dumps(
            {
                "api_key": "hosted-key",
                "model": "hosted-model",
                "base_url": "https://provider.example/v1",
                "public_enabled": True,
            }
        ),
        encoding="utf-8",
    )
    (hosted_root / "settings.json").write_text(
        json.dumps({"public_origin": "http://testserver"}), encoding="utf-8"
    )
    hosted_app = create_app(hosted_root, dispatch=False, secure_cookies=False)
    hc = TestClient(hosted_app)
    sess = hc.post("/api/session", json={}, headers={"Origin": "http://testserver"})
    assert sess.status_code == 200
    hc.headers.update({"Origin": "http://testserver", "X-CSRF-Token": sess.json()["csrf_token"]})
    hosted_resp = hc.post(
        "/api/workspace/btw/create",
        json={"parent_project_id": "any", "campaign": "any", "prompt": "Blocked in hosted"},
    )
    assert hosted_resp.status_code in {403, 404}
