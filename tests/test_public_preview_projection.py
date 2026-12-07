"""Tests for hosted live preview, activity labels, and lightweight SSE stream projection."""

from __future__ import annotations

import json
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest

from conjecture_solver.public.server import COOKIE, create_app
from conjecture_solver.research_service import ResearchService, put, sha
from tests.test_public_workspace import project as create_project
from tests.test_public_workspace import session

pytest.importorskip("fastapi")

RAW_INTERNAL_KEYS = (
    "provider_wait",
    "tool_started",
    "tool_finished",
    "preview",
    "experiment_started",
    "experiment_finished",
    "knowledge_read",
    "internal_debug_metric",
)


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


def _visitor_id(app: Any, client: Any) -> str:
    row = app.state.store.visitor(client.cookies.get(COOKIE))
    assert row is not None
    return str(row["id"])


def _assert_no_raw_keys_in_ui(
    activity: dict[str, Any] | None, events: list[dict[str, Any]]
) -> None:
    dumped = json.dumps({"activity": activity, "events": events})
    for raw_key in RAW_INTERNAL_KEYS:
        assert raw_key not in dumped, f"Raw internal event key leaked: {raw_key}"


def test_live_preview_and_activity_projection_in_project_and_stream(app):
    client = session(app)
    owner = _visitor_id(app, client)
    store = app.state.store
    ws = app.state.workspace
    p = create_project(client)

    admitted = client.post(
        "/api/workspace/message",
        json={"project": p["id"], "message": "Analyze the plasma instability"},
    )
    assert admitted.status_code == 200
    job_id = admitted.json()["id"]

    # 1. Queued state before worker claim
    proj_queued = ws.project(p["id"], owner)
    stream_queued = ws.project_stream_state(p["id"], owner)
    live_msg = proj_queued["messages"][-1]
    assert live_msg["role"] == "assistant"
    assert live_msg["running"] is True
    assert live_msg["preview"] == ""
    assert live_msg["events"] == []
    assert live_msg["activity"]["label"] == "Waiting in queue"
    assert stream_queued["running"] is True
    assert stream_queued["job_id"] == job_id
    assert stream_queued["status"] == "queued"
    assert stream_queued["preview"] == ""
    assert stream_queued["activity"]["label"] == "Waiting in queue"
    assert stream_queued["events"] == []
    _assert_no_raw_keys_in_ui(live_msg["activity"], live_msg["events"])

    # 2. Claim -> running + provider_wait + tool_started + tool_finished + experiment + knowledge
    claimed = store.claim()
    assert claimed["id"] == job_id

    store.event(job_id, "provider_wait", {"seconds": 4})
    proj_wait = ws.project(p["id"], owner)
    stream_wait = ws.project_stream_state(p["id"], owner)
    assert proj_wait["messages"][-1]["activity"]["label"] == "Waiting for model capacity"
    assert proj_wait["messages"][-1]["activity"]["detail"] == "Retrying in 4s"
    assert stream_wait["activity"]["label"] == "Waiting for model capacity"
    assert stream_wait["activity"]["detail"] == "Retrying in 4s"
    assert stream_wait["revision"] != stream_queued["revision"]
    _assert_no_raw_keys_in_ui(stream_wait["activity"], stream_wait["events"])

    store.event(job_id, "tool_started", {"tool": "read_file", "detail": "notes/setup.py"})
    proj_tool = ws.project(p["id"], owner)
    stream_tool = ws.project_stream_state(p["id"], owner)
    assert proj_tool["messages"][-1]["activity"]["label"] == "Reading file"
    assert proj_tool["messages"][-1]["activity"]["detail"] == "notes/setup.py"
    assert stream_tool["activity"]["label"] == "Reading file"
    assert stream_tool["activity"]["detail"] == "notes/setup.py"
    assert stream_tool["events"][-1]["type"] == "tool"
    assert stream_tool["events"][-1]["label"] == "Reading file"
    assert stream_tool["events"][-1]["detail"] == "notes/setup.py"
    _assert_no_raw_keys_in_ui(stream_tool["activity"], stream_tool["events"])

    store.event(job_id, "tool_finished", {"tool": "read_file", "ok": True})
    store.event(job_id, "tool_started", {"tool": "run_command", "detail": "python check.py"})
    store.event(job_id, "tool_finished", {"tool": "run_command", "ok": False})
    store.event(
        job_id,
        "experiment_started",
        {"experiment": "exp_01", "name": "PIC sweep", "execution_kind": "simulation"},
    )
    store.event(
        job_id,
        "experiment_finished",
        {
            "experiment": "exp_01",
            "name": "PIC sweep",
            "status": "succeeded",
            "execution_kind": "simulation",
        },
    )
    store.event(
        job_id,
        "knowledge_read",
        {
            "document": "doc-1",
            "revision": "rev-1",
            "chunk": 0,
            "title": "Prior instability notes",
            "url": "/workspace/knowledge/doc-1",
            "location": "section 1",
        },
    )
    store.event(job_id, "internal_debug_metric", {"secret_internal": "never-show"})

    # 3. Emit high-frequency preview events; only latest text in preview, zero spam in events
    for idx in range(1, 16):
        store.event(job_id, "preview", {"text": f"Streaming answer chunk {idx}"})

    proj_stream = ws.project(p["id"], owner)
    stream_live = ws.project_stream_state(p["id"], owner)
    msg_live = proj_stream["messages"][-1]
    assert msg_live["content"] == ""
    assert msg_live["preview"] == "Streaming answer chunk 15"
    assert stream_live["preview"] == "Streaming answer chunk 15"
    assert msg_live["activity"]["label"] == "Writing a response"
    assert stream_live["activity"]["label"] == "Writing a response"

    # Compact timeline: provider_wait + 4 tool events + 2 experiment events + knowledge_read = 8
    assert len(msg_live["events"]) == 8
    assert msg_live["events"] == stream_live["events"]
    assert all("Streaming answer chunk" not in json.dumps(ev) for ev in stream_live["events"])
    assert all(
        item["label"] != "Writing a response" for item in stream_live["activity"]["recent_actions"]
    )
    read_done = next(ev for ev in stream_live["events"] if ev["label"] == "Read file")
    assert read_done["status"] == "completed"
    assert read_done["detail"] == "notes/setup.py"
    cmd_failed = next(ev for ev in stream_live["events"] if ev["label"] == "Command failed")
    assert cmd_failed["status"] == "failed"
    _assert_no_raw_keys_in_ui(msg_live["activity"], msg_live["events"])
    _assert_no_raw_keys_in_ui(stream_live["activity"], stream_live["events"])

    # 4. Subsequent tool call after preview updates activity while retaining latest preview
    store.event(job_id, "tool_started", {"tool": "write_file", "detail": "summary.md"})
    after_tool = ws.project_stream_state(p["id"], owner)
    assert after_tool["preview"] == "Streaming answer chunk 15"
    assert after_tool["activity"]["label"] == "Editing file"
    assert after_tool["activity"]["detail"] == "summary.md"
    assert after_tool["revision"] != stream_live["revision"]


def test_high_frequency_preview_stream_exceeding_200_events(app):
    client = session(app)
    owner = _visitor_id(app, client)
    store = app.state.store
    ws = app.state.workspace
    p = create_project(client)

    job_id = client.post(
        "/api/workspace/message", json={"project": p["id"], "message": "Long stream"}
    ).json()["id"]
    store.claim()
    store.event(job_id, "tool_started", {"tool": "inspect_project", "detail": "checking runs"})
    store.event(job_id, "tool_finished", {"tool": "inspect_project", "ok": True})
    for idx in range(1, 251):
        store.event(job_id, "preview", {"text": f"Long response token {idx}"})

    state_250 = ws.project_stream_state(p["id"], owner)
    proj_250 = ws.project(p["id"], owner)
    assert state_250["preview"] == "Long response token 250"
    assert proj_250["messages"][-1]["preview"] == "Long response token 250"
    assert len(state_250["events"]) == 2
    assert len(proj_250["messages"][-1]["events"]) == 2

    store.event(job_id, "preview", {"text": "Long response token 251"})
    state_251 = ws.project_stream_state(p["id"], owner)
    assert state_251["preview"] == "Long response token 251"
    assert state_251["revision"] != state_250["revision"]


def test_project_stream_state_ownership_revisions_and_terminal_transition(app):
    first = session(app)
    second = session(app)
    owner_one = _visitor_id(app, first)
    owner_two = _visitor_id(app, second)
    store = app.state.store
    ws = app.state.workspace
    p = create_project(first)

    # Empty project before any job
    idle = ws.project_stream_state(p["id"], owner_one)
    assert idle["project_id"] == p["id"]
    assert idle["running"] is False
    assert idle["job_id"] is None
    assert idle["status"] is None
    assert idle["preview"] == ""
    assert idle["activity"] is None
    assert idle["events"] == []
    assert idle["revision"] == ws.project_stream_state(p["id"], owner_one)["revision"]

    # Tenant ownership isolation: other guest, missing id, empty id -> LookupError (HTTP 404)
    with pytest.raises(LookupError):
        ws.project_stream_state(p["id"], owner_two)
    with pytest.raises(LookupError):
        ws.project_stream_state("nonexistent-project-id", owner_one)
    with pytest.raises(LookupError):
        ws.project_stream_state("", owner_one)

    # Multi-device member access shares ownership; different GitHub account is rejected
    _, member_one = store.authorize_identity(owner_one, 1001, "alice", "Alice")
    device_two = session(app)
    _, member_device_two = store.authorize_identity(
        _visitor_id(app, device_two), 1001, "alice", "Alice"
    )
    other_member = session(app)
    _, member_other = store.authorize_identity(
        _visitor_id(app, other_member), 2002, "bob", "Bob"
    )
    assert ws.project_stream_state(p["id"], member_device_two["id"])["project_id"] == p["id"]
    with pytest.raises(LookupError):
        ws.project_stream_state(p["id"], member_other["id"])

    # Revision flips on preview, tool events, and terminal completion
    job = store.enqueue(member_one["id"], "interactive", "Check convergence", project=p["id"])
    rev_queued = ws.project_stream_state(p["id"], member_one["id"])["revision"]
    assert rev_queued != idle["revision"]

    store.claim()
    state_running = ws.project_stream_state(p["id"], member_one["id"])
    assert state_running["running"] is True
    assert state_running["status"] == "running"
    assert state_running["revision"] != rev_queued

    store.event(job["id"], "preview", {"text": "First draft"})
    state_p1 = ws.project_stream_state(p["id"], member_one["id"])
    assert state_p1["revision"] != state_running["revision"]
    assert state_p1["revision"] == ws.project_stream_state(p["id"], member_one["id"])["revision"]

    store.event(job["id"], "tool_started", {"tool": "custom_analyzer", "detail": "grid=64"})
    state_t1 = ws.project_stream_state(p["id"], member_one["id"])
    assert state_t1["revision"] != state_p1["revision"]
    assert state_t1["activity"]["label"] == "Using custom_analyzer"

    store.update(job["id"], status="completed", finished=time.time(), summary="All done.")
    store.finish_project_job(job, "All done.")
    state_done = ws.project_stream_state(p["id"], member_one["id"])
    assert state_done["running"] is False
    assert state_done["job_id"] == job["id"]
    assert state_done["status"] == "completed"
    assert state_done["preview"] == ""
    assert state_done["activity"] is None
    assert state_done["revision"] != state_t1["revision"]
    assert len(state_done["events"]) == 1

    # Deleting project is treated as 404
    with store.connect(write=True) as db:
        db.execute("UPDATE projects SET deleting=1 WHERE id=?", (p["id"],))
    with pytest.raises(LookupError):
        ws.project_stream_state(p["id"], member_one["id"])


def test_project_stream_state_executes_lightweight_o1_queries_only(app, monkeypatch):
    client = session(app)
    owner = _visitor_id(app, client)
    store = app.state.store
    ws = app.state.workspace
    p = create_project(client)

    # Seed project files, a completed study with experiment artifacts, and a running job
    files_dir = store.root / "projects" / p["id"] / "files"
    files_dir.mkdir(parents=True, exist_ok=True)
    (files_dir / "mesh.dat").write_text("0 1 2 3\n")

    j1 = store.enqueue(owner, "interactive", "First turn", project=p["id"])
    store.claim()
    service = ResearchService.create(store.root / "jobs" / j1["id"] / "study", "Prior study")
    exp_work = service.root / "experiments" / "exp_prev" / "workspace"
    exp_work.mkdir(parents=True, exist_ok=True)
    put(exp_work / "result.json", {"tool": "flash-2d", "name": "Prior run"})
    put(
        service.root / "experiments" / "exp_prev.json",
        {
            "id": "exp_prev",
            "status": "succeeded",
            "artifacts": {"result.json": {"sha256": sha(exp_work / "result.json")}},
        },
    )
    store.update(j1["id"], status="completed", finished=time.time(), summary="Prior reply")
    store.finish_project_job(j1, "Prior reply")

    j2 = store.enqueue(owner, "interactive", "Second turn", project=p["id"])
    store.claim()
    store.event(j2["id"], "tool_started", {"tool": "read_file", "detail": "mesh.dat"})
    store.event(j2["id"], "preview", {"text": "Reading mesh complete; computing modes..."})

    # Forbid any heavy filesystem/simulation/service/full-project work during SSE polling
    def _forbid(name: str):
        def _boom(*args: Any, **kwargs: Any):
            raise AssertionError(f"project_stream_state must not call {name}")

        return _boom

    monkeypatch.setattr(Path, "rglob", _forbid("Path.rglob"))
    monkeypatch.setattr(ws, "simulations", _forbid("workspace.simulations"))
    monkeypatch.setattr(ws, "service", _forbid("workspace.service"))
    monkeypatch.setattr(ws, "project_files", _forbid("workspace.project_files"))
    monkeypatch.setattr(ws, "project", _forbid("workspace.project"))
    monkeypatch.setattr(store, "project", _forbid("store.project"))
    monkeypatch.setattr(ResearchService, "__init__", _forbid("ResearchService"))

    write_calls = 0
    read_calls = 0
    sql_statements: list[str] = []
    orig_connect = store.connect

    class _TracingConn:
        def __init__(self, inner: Any) -> None:
            self._inner = inner

        def execute(self, sql: str, *args: Any, **kwargs: Any) -> Any:
            sql_statements.append(sql)
            return self._inner.execute(sql, *args, **kwargs)

    @contextmanager
    def _tracked_connect(*, write: bool = False):
        nonlocal write_calls, read_calls
        if write:
            write_calls += 1
        else:
            read_calls += 1
        with orig_connect(write=write) as db:
            yield _TracingConn(db)

    monkeypatch.setattr(store, "connect", _tracked_connect)

    state = ws.project_stream_state(p["id"], owner)
    assert state["running"] is True
    assert state["job_id"] == j2["id"]
    assert state["status"] == "running"
    assert state["preview"] == "Reading mesh complete; computing modes..."
    assert state["activity"]["label"] == "Writing a response"
    assert len(state["events"]) == 1
    assert state["events"][0]["label"] == "Reading file"
    assert write_calls == 0
    assert read_calls == 1
    # 1 project ownership query + 1 latest job query + 2 event queries (preview is latest!)
    assert len(sql_statements) <= 4
    assert all("FROM messages" not in sql for sql in sql_statements)
    assert all("FROM requests" not in sql for sql in sql_statements)
