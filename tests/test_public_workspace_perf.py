"""Performance and hot-path regression tests for hosted workspace, studies, and knowledge."""

from __future__ import annotations

import base64
import hashlib
import json
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest

from conjecture_solver.public import native as public_native
from conjecture_solver.public import organization as public_org
from conjecture_solver.public import workspace_dispatch, workspace_files
from conjecture_solver.public.server import COOKIE, create_app
from conjecture_solver.research_service import ResearchService, put, sha
from tests.test_public_workspace import project as create_project
from tests.test_public_workspace import session

pytest.importorskip("fastapi")


@pytest.fixture
def app(tmp_path: Path):
    (tmp_path / "provider.json").write_text(
        json.dumps(
            {
                "api_key": "private-model-key",
                "model": "provided-model",
                "base_url": "https://provider.example/v1",
                "public_enabled": True,
            }
        )
    )
    (tmp_path / "settings.json").write_text(json.dumps({"public_origin": "http://testserver"}))
    return create_app(tmp_path, dispatch=False, secure_cookies=False)


def _member(app: Any, github_id: int = 777):
    client = session(app)
    store = app.state.store
    visitor = store.visitor(client.cookies.get(COOKIE))
    token, row = store.authorize_identity(
        visitor["id"], github_id, f"user{github_id}", "Researcher"
    )
    client.cookies.set(COOKIE, token)
    client.headers["X-CSRF-Token"] = row["csrf"]
    return client, row["id"]


def _seed_experiment(
    service: ResearchService,
    exp_id: str,
    *,
    result: dict[str, Any] | None = None,
    extra_file: tuple[str, bytes] | None = None,
) -> None:
    work = service.root / "experiments" / exp_id / "workspace"
    work.mkdir(parents=True, exist_ok=True)
    put(work / "native-case.json", {"tool": "flash-2d", "name": f"Run {exp_id}"})
    artifacts: dict[str, Any] = {}
    if result is not None:
        put(work / "result.json", result)
        artifacts["result.json"] = {"sha256": sha(work / "result.json")}
    if extra_file is not None:
        rel, data = extra_file
        target = work / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        artifacts[rel] = {"sha256": sha(target)}
    put(
        service.root / "experiments" / f"{exp_id}.json",
        {"id": exp_id, "status": "succeeded", "artifacts": artifacts},
    )


def test_mtime_caches_for_settings_provider_registry_and_digests(app, tmp_path, monkeypatch):
    ws = app.state.workspace
    raw_calls = 0
    orig_raw = ws._raw_settings

    def counted_settings():
        nonlocal raw_calls
        raw_calls += 1
        return orig_raw()

    ws._raw_settings = counted_settings
    ws._settings_cache = None
    assert ws.settings()["public_origin"] == "http://testserver"
    assert ws.settings()["public_origin"] == "http://testserver"
    assert raw_calls == 1
    put(tmp_path / "settings.json", {"public_origin": "http://testserver", "wall_seconds": 300})
    assert ws.settings()["wall_seconds"] == 300
    assert raw_calls == 2

    # provider.json mtime cache
    reads = 0
    orig_read_text = Path.read_text

    def counted_read_text(self: Path, *args: Any, **kwargs: Any) -> str:
        nonlocal reads
        if self.name in {"provider.json", "tools.json"}:
            reads += 1
        return orig_read_text(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", counted_read_text)
    ws._provider_cache = None
    assert ws.provider()["model"] == "provided-model"
    assert ws.provider()["model"] == "provided-model"
    assert reads == 1
    put(tmp_path / "provider.json", {"model": "updated-model", "public_enabled": True})
    assert ws.provider()["model"] == "updated-model"
    assert reads == 2

    # native.registry() mtime cache
    reg_file = tmp_path / "tools.json"
    put(
        reg_file,
        {
            "tools": [
                {
                    "id": "demo-tool",
                    "name": "Demo",
                    "family": "flash",
                    "scope": "Test",
                    "qualification": "Fixture",
                    "qualified": True,
                }
            ]
        },
    )
    put(tmp_path / "settings.json", {"tools_registry": str(reg_file)})
    reads = 0
    first = public_native.registry(tmp_path)
    second = public_native.registry(tmp_path)
    assert len(first) == 1 and first[0]["id"] == "demo-tool"
    assert second[0]["id"] == "demo-tool"
    assert reads == 1

    # Stat-keyed SHA-256 caches in native.py and workspace_files.py
    sample = tmp_path / "blob.bin"
    sample.write_bytes(b"hello world")
    open_calls = 0
    orig_open = Path.open

    def counted_open(self: Path, mode: str = "r", *args: Any, **kwargs: Any):
        nonlocal open_calls
        if self == sample and "r" in mode:
            open_calls += 1
        return orig_open(self, mode, *args, **kwargs)

    monkeypatch.setattr(Path, "open", counted_open)
    d1 = public_native.digest(sample)
    d2 = public_native.digest(sample)
    assert d1 == d2 == hashlib.sha256(b"hello world").hexdigest()
    assert open_calls == 1
    sample.write_bytes(b"changed bytes!")
    assert public_native.digest(sample) == hashlib.sha256(b"changed bytes!").hexdigest()
    assert open_calls == 2

    sha_calls = 0
    orig_sha = workspace_files.sha

    def counted_sha(path: Path) -> str:
        nonlocal sha_calls
        sha_calls += 1
        return orig_sha(path)

    monkeypatch.setattr(workspace_files, "sha", counted_sha)
    assert workspace_files._cached_sha(sample) == hashlib.sha256(b"changed bytes!").hexdigest()
    assert workspace_files._cached_sha(sample) == hashlib.sha256(b"changed bytes!").hexdigest()
    assert sha_calls == 1


def test_organization_skipped_on_global_endpoints_and_hosting_single_account(app, monkeypatch):
    _, owner = _member(app)
    ws = app.state.workspace
    org_inits = 0
    orig_init = public_org.Organization.__init__

    def counted_init(self: Any, *args: Any, **kwargs: Any) -> None:
        nonlocal org_inits
        org_inits += 1
        orig_init(self, *args, **kwargs)

    monkeypatch.setattr(public_org.Organization, "__init__", counted_init)
    for endpoint in ("tools", "benchmarks", "machines", "swarms"):
        ws.get(endpoint, {}, owner, "csrf")
    assert org_inits == 0

    ws.get("bootstrap", {}, owner, "csrf")
    assert org_inits == 1
    ws.get("knowledge-status", {}, owner, "csrf")
    assert org_inits == 2

    account_calls = 0
    orig_account = app.state.store.account

    def counted_account(who: str):
        nonlocal account_calls
        account_calls += 1
        return orig_account(who)

    monkeypatch.setattr(app.state.store, "account", counted_account)
    info = ws.hosting(owner)
    assert info["account"]["login"] == "user777"
    assert account_calls == 1


def test_project_and_simulation_hot_paths(app, monkeypatch):
    client, owner = _member(app)
    ws = app.state.workspace
    store = app.state.store
    p = create_project(client)
    j1 = client.post("/api/workspace/message", json={"project": p["id"], "message": "First"}).json()
    job1 = store.claim()
    service = ResearchService.create(store.root / "jobs" / j1["id"] / "study", "Test study")
    _seed_experiment(service, "exp_one", result={"tool": "flash-2d", "name": "Exp One"})
    _seed_experiment(service, "exp_two", result={"tool": "flash-2d", "name": "Exp Two"})
    store.update(job1["id"], status="completed", finished=time.time(), summary="Done 1")
    store.finish_project_job(job1, "Done 1")

    project_loads = 0
    orig_project = store.project

    def counted_project(*args: Any, **kwargs: Any):
        nonlocal project_loads
        project_loads += 1
        return orig_project(*args, **kwargs)

    agent_calls = 0
    orig_agent = ws.agent

    def counted_agent():
        nonlocal agent_calls
        agent_calls += 1
        return orig_agent()

    event_calls = 0
    if hasattr(store, "events_for_jobs"):
        orig_events_batch = store.events_for_jobs

        def counted_events_batch(job_ids: Any, **kwargs: Any):
            nonlocal event_calls
            event_calls += 1
            return orig_events_batch(job_ids, **kwargs)

        monkeypatch.setattr(store, "events_for_jobs", counted_events_batch)
    else:
        orig_events = store.events

        def counted_events(*args: Any, **kwargs: Any):
            nonlocal event_calls
            event_calls += 1
            return orig_events(*args, **kwargs)

        monkeypatch.setattr(store, "events", counted_events)

    monkeypatch.setattr(store, "project", counted_project)
    monkeypatch.setattr(ws, "agent", counted_agent)
    payload = ws.get("project", {"id": p["id"]}, owner, "csrf")
    assert project_loads == 1
    assert agent_calls == 1
    assert event_calls == 1
    assert len(payload["messages"]) == 2
    assert len(payload["simulations"]) == 2

    # Second call reuses terminal simulations cache without constructing ResearchService
    service_calls = 0
    orig_service = ws.service

    def counted_service(job: dict[str, Any]):
        nonlocal service_calls
        service_calls += 1
        return orig_service(job)

    monkeypatch.setattr(ws, "service", counted_service)
    payload2 = ws.get("project", {"id": p["id"]}, owner, "csrf")
    assert len(payload2["simulations"]) == 2
    assert service_calls == 0

    # Targeted simulation endpoint must NOT invoke workspace.project()
    def fail_project(*args: Any, **kwargs: Any):
        raise AssertionError("simulation endpoint must not call workspace.project()")

    monkeypatch.setattr(ws, "project", fail_project)
    row = ws.get(
        "simulation",
        {"id": p["id"], "simulation": f"{j1['id']}.exp_two"},
        owner,
        "csrf",
    )
    assert row["id"] == f"{j1['id']}.exp_two"
    assert row["name"] == "Exp Two"


def test_bootstrap_resolves_agent_once_and_uses_project_summaries(app, monkeypatch):
    client, owner = _member(app)
    ws = app.state.workspace
    create_project(client)
    create_project(client)
    agent_calls = 0
    orig_agent = ws.agent

    def counted_agent():
        nonlocal agent_calls
        agent_calls += 1
        return orig_agent()

    monkeypatch.setattr(ws, "agent", counted_agent)
    if hasattr(app.state.store, "project_summaries"):
        summary_calls = 0
        orig_summaries = app.state.store.project_summaries

        def counted_summaries(*args: Any, **kwargs: Any):
            nonlocal summary_calls
            summary_calls += 1
            return orig_summaries(*args, **kwargs)

        monkeypatch.setattr(app.state.store, "project_summaries", counted_summaries)
        boot = ws.get("bootstrap", {}, owner, "csrf")
        assert summary_calls == 1
    else:
        boot = ws.get("bootstrap", {}, owner, "csrf")
    assert len(boot["projects"]) == 2
    assert agent_calls == 1


def test_study_since_short_circuit_and_projection_lru_cache(app, monkeypatch):
    from conjecture_solver.web import application as web_application

    client, owner = _member(app)
    ws = app.state.workspace
    store = app.state.store
    p = create_project(client)
    client.post(
        "/api/workspace/brief",
        json={"project": p["id"], "question": "Check numerical convergence on a 1D mesh."},
    )
    campaign_id = client.post("/api/workspace/launch", json={"project": p["id"]}).json()["campaign"]
    store.claim()
    service = ResearchService.create(
        store.root / "jobs" / campaign_id / "study", "Check numerical convergence on a 1D mesh."
    )
    _seed_experiment(service, "exp_1", result={"tool": "flash-2d", "name": "Mesh 1"})

    app_inits = 0
    orig_web_app = web_application.SimjectureWebApplication

    class CountingWebApp(orig_web_app):
        def __init__(self, *args: Any, **kwargs: Any):
            nonlocal app_inits
            app_inits += 1
            super().__init__(*args, **kwargs)

    monkeypatch.setattr(web_application, "SimjectureWebApplication", CountingWebApp)

    first = client.get(f"/api/workspace/study?id={campaign_id}").json()
    assert isinstance(first["revision"], str) and first["revision"]
    assert app_inits == 1

    # Unchanged poll with ?since= short-circuits without SimjectureWebApplication
    unchanged = client.get(
        f"/api/workspace/study?id={campaign_id}&since={first['revision']}"
    ).json()
    assert unchanged == {"unchanged": True, "revision": first["revision"]}
    assert app_inits == 1

    # Direct projection() hit also reuses bounded LRU cache
    job = store.job(campaign_id, owner=owner)
    assert ws.projection(job) is not None
    assert app_inits == 1

    # Modifying study state invalidates revision and triggers fresh snapshot
    _seed_experiment(service, "exp_2", result={"tool": "flash-2d", "name": "Mesh 2"})
    updated = client.get(f"/api/workspace/study?id={campaign_id}&since={first['revision']}").json()
    assert updated.get("unchanged") is not True
    assert updated["revision"] != first["revision"]
    assert app_inits == 2


def test_benchmarks_memoized_without_reparsing_json(app, monkeypatch):
    from conjecture_solver.llm_bench import leaderboard, official

    _, owner = _member(app)
    ws = app.state.workspace
    workspace_dispatch._BENCHMARKS_CACHE = None

    report_calls = 0
    orig_reports = leaderboard.published_reports
    orig_dashboard = official.dashboard

    def counted_reports():
        nonlocal report_calls
        report_calls += 1
        return orig_reports()

    dashboard_calls = 0

    def counted_dashboard(*args: Any, **kwargs: Any):
        nonlocal dashboard_calls
        dashboard_calls += 1
        return orig_dashboard(*args, **kwargs)

    monkeypatch.setattr(leaderboard, "published_reports", counted_reports)
    monkeypatch.setattr(official, "dashboard", counted_dashboard)

    first = ws.get("benchmarks", {}, owner, "csrf")
    second = ws.get("benchmarks", {}, owner, "csrf")
    assert report_calls == 1 and dashboard_calls == 1
    assert first["version"] == second["version"]
    assert first["published_trials"] == second["published_trials"]
    first["projects"].append("mutated")
    assert ws.get("benchmarks", {}, owner, "csrf")["projects"] == []


def test_file_content_bounded_read_and_safe_pdf_without_subprocess(app, monkeypatch):
    from conjecture_solver.web import _file_viewer_renderers as renderers
    from conjecture_solver.web.file_viewer import MAX_INLINE_BYTES

    client, owner = _member(app)
    store = app.state.store
    p = create_project(client)

    # 1. Safe PDF metadata without calling _read_pdf_view / subprocess / polluting files/
    pdf_bytes = b"%PDF-1.4\n1 0 obj << /Type /Catalog >> endobj\n%%EOF\n"
    files_dir = store.root / "projects" / p["id"] / "files"
    files_dir.mkdir(parents=True, exist_ok=True)
    (files_dir / "paper.pdf").write_bytes(pdf_bytes)

    def fail_pdf_render(*args: Any, **kwargs: Any):
        raise AssertionError("Hosted PDF file-content must not invoke synchronous PDF rendering")

    monkeypatch.setattr(renderers, "_read_pdf_view", fail_pdf_render)
    resp = client.get(f"/api/workspace/file-content?id={p['id']}&path=paper.pdf")
    assert resp.status_code == 200
    body = resp.json()
    assert body["kind"] == "binary"
    assert body["mime_type"] == "application/pdf"
    assert body["download_url"].startswith("/api/workspace/file?")
    assert not (files_dir / ".simjecture-writing").exists()

    # 2. Simulation file-content uses bounded fh.read(MAX_INLINE_BYTES + 1), never Path.read_bytes
    j = client.post("/api/workspace/message", json={"project": p["id"], "message": "Sim"}).json()
    service = ResearchService.create(store.root / "jobs" / j["id"] / "study", "Large file test")
    big_text = ("x" * 1024 + "\n") * ((MAX_INLINE_BYTES // 1024) + 8)
    _seed_experiment(service, "exp_big", extra_file=("generated/big.txt", big_text.encode()))

    def fail_read_bytes(self: Path):
        raise AssertionError("file-content must use bounded fh.read(), not Path.read_bytes()")

    monkeypatch.setattr(Path, "read_bytes", fail_read_bytes)
    sim_resp = client.get(
        f"/api/workspace/file-content?id={p['id']}&source=simulation"
        f"&simulation={j['id']}.exp_big&path=generated/big.txt"
    )
    assert sim_resp.status_code == 200
    sim_body = sim_resp.json()
    assert sim_body["kind"] == "text"
    assert sim_body["truncated"] is True
    assert len(sim_body["content"]) == MAX_INLINE_BYTES


def test_upload_hashes_in_memory_without_holding_sqlite_write_lock(app, monkeypatch):
    client, owner = _member(app)
    store = app.state.store
    p = create_project(client)

    write_locks = 0
    orig_connect = store.connect

    @contextmanager
    def tracked_connect(*, write: bool = False):
        nonlocal write_locks
        if write:
            write_locks += 1
        with orig_connect(write=write) as db:
            yield db

    monkeypatch.setattr(store, "connect", tracked_connect)
    payload = b"hello hosted upload payload"
    resp = client.post(
        "/api/workspace/upload",
        json={
            "project": p["id"],
            "name": "input.dat",
            "data": base64.b64encode(payload).decode(),
        },
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["size"] == len(payload)
    assert data["sha256"] == hashlib.sha256(payload).hexdigest()
    assert (store.root / "projects" / p["id"] / "files" / "input.dat").read_bytes() == payload
    assert write_locks == 0


def test_knowledge_reads_execute_zero_writes_when_unchanged(app, monkeypatch):
    client, owner = _member(app)
    store = app.state.store
    p = create_project(client)
    client.post("/api/workspace/message", json={"project": p["id"], "message": "Save"})
    job = store.claim()
    store.update(job["id"], status="completed", finished=time.time(), summary="Quartz sentinel")
    store.finish_project_job(job, "Quartz sentinel")

    # Initial status/search triggers one sync
    first_search = client.get("/api/workspace/knowledge-search?q=Quartz").json()
    assert len(first_search["results"]) == 1
    ref = first_search["results"][0]

    # Subsequent status, search, and read execute 0 write transactions when unchanged
    write_calls = 0
    orig_connect = store.connect

    @contextmanager
    def tracked_connect(*, write: bool = False):
        nonlocal write_calls
        if write:
            write_calls += 1
        with orig_connect(write=write) as db:
            yield db

    monkeypatch.setattr(store, "connect", tracked_connect)
    status = app.state.workspace.get("knowledge-status", {}, owner, "csrf")
    assert status["sources"][0]["documents"] == 1
    found = app.state.workspace.get("knowledge-search", {"q": "Quartz"}, owner, "csrf")
    assert len(found["results"]) == 1
    read = app.state.workspace.get(
        "knowledge-read", {"id": ref["id"], "revision": ref["revision"]}, owner, "csrf"
    )
    assert "Quartz sentinel" in read["text"]
    assert write_calls == 0

    # Renaming conversation invalidates read-only check and re-syncs cleanly
    monkeypatch.setattr(store, "connect", orig_connect)
    client.post(
        "/api/workspace/rename-conversation",
        json={"project": p["id"], "name": "Renamed Quartz Study"},
    )
    refreshed = app.state.workspace.get("knowledge-search", {"q": "Quartz"}, owner, "csrf")
    assert refreshed["results"][0]["title"] == "Renamed Quartz Study"
