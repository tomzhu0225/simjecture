"""Regression tests for v0.9.0 Wave 3A-1 web/workspace P0 & P1 fixes."""

from __future__ import annotations

import io
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlsplit

import httpx
import pytest

from conjecture_solver import writing_engine as we
from conjecture_solver.conversation_refs import (
    freeze_conversation_refs,
    promote_referenced_artifact,
)
from conjecture_solver.mvp_launch import read_process_identity
from conjecture_solver.research_service import put
from conjecture_solver.web.application import SimjectureWebApplication, WebApplicationError
from conjecture_solver.web.file_viewer import read_file_view
from conjecture_solver.web.server import SimjectureRequestHandler, create_server
from conjecture_solver.web.steering import (
    _signal_interrupt,
    clear_sigusr1_ready,
    is_sigusr1_ready,
    list_queued_steering,
    submit_steering,
    submit_worker_steering,
)
from conjecture_solver.web.workspace import Workspace, _write_install_result, load
from conjecture_solver.workspace_projects import WorkspaceDirectory


def test_p0_06_malformed_utf8_and_scalar_json_in_events_jsonl(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = SimjectureWebApplication(runs_root=tmp_path / "runs", scan_roots=(tmp_path,))
    ws = app.workspace
    monkeypatch.setattr(ws, "sync_knowledge", lambda: None)
    project = ws.create({"name": "Corrupt events", "agent": {"backend": "builtin", "model": "m"}})
    pid = project["id"]
    turn_dir = ws.directory(pid) / "turns" / "1000000000"
    turn_dir.mkdir(parents=True)
    put(turn_dir / "request.json", {"message": "hello", "created_at": 1.0})
    (turn_dir / "events.jsonl").write_bytes(
        b"\xff\xfe\x80 invalid utf-8 line\n"
        b"0\n"
        b"null\n"
        b"[]\n"
        b'"just a string"\n'
        b'{"type": "result", "result": "Recovered cleanly"}\n'
    )

    loaded = ws.project(pid)
    assert loaded["messages"][-1]["content"] == "Recovered cleanly"
    assert loaded["messages"][-1]["status"] == "complete"

    server = create_server(app, port=0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with httpx.Client(base_url=f"http://127.0.0.1:{server.server_port}", trust_env=False) as c:
            res = c.get("/api/workspace/project", params={"id": pid})
            assert res.status_code == 200
            assert res.json()["messages"][-1]["content"] == "Recovered cleanly"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_p0_07_dispatch_queued_steering_requeues_on_send_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = Workspace(tmp_path / ".workspace")
    project = ws.create({"name": "Queue safety", "agent": {"backend": "builtin", "model": "m"}})
    pid = project["id"]
    pdir = ws.directory(pid)
    q1 = submit_steering(pdir, "1", "First queued follow-up", mode="queue")
    q2 = submit_steering(pdir, "1", "Second queued follow-up", mode="queue")

    attempts: list[str] = []

    def flaky_send(identifier, payload, *, _excluding_pid=None):
        attempts.append(payload["message"])
        if len(attempts) == 1:
            raise ValueError("Temporary provider failure")
        return {"message": "Agent started", "project": identifier}

    monkeypatch.setattr(ws, "send", flaky_send)
    # First maintenance pass fails in send(); item MUST remain queued in FIFO order.
    ws.dispatch_all_queued_steering()
    remaining = list_queued_steering(pdir)
    assert [item["id"] for item in remaining] == [q1["id"], q2["id"]]

    # Second pass succeeds and dispatches q1 first, leaving q2 queued.
    res = ws.dispatch_queued_steering(pid)
    assert res is not None and res["message"] == "Agent started"
    assert attempts == ["First queued follow-up", "First queued follow-up"]
    assert [item["id"] for item in list_queued_steering(pdir)] == [q2["id"]]


def test_p0_08_deliver_study_reports_tolerates_corrupt_sibling_symlink_and_stray_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = Workspace(tmp_path / ".workspace")
    good = ws.create({"name": "Good study", "agent": {"backend": "builtin", "model": "m"}})
    pid = good["id"]
    pdir = ws.directory(pid)

    # Corrupt sibling project.json must not abort the maintenance loop.
    bad_dir = ws.projects_root / "2026-01-01-corrupt"
    bad_dir.mkdir(parents=True)
    (bad_dir / "project.json").write_text("{not valid json", encoding="utf-8")

    # Stray file inside turns/ must not raise NotADirectoryError.
    (pdir / "turns" / "README.txt").write_text("stray file", encoding="utf-8")

    # Study stored via a symlinked alias inside studies/.
    real_study = pdir / "studies" / "real-study"
    (real_study / "research").mkdir(parents=True)
    (real_study / "research" / "RESULTS.md").write_text("# Findings\n", encoding="utf-8")
    put(real_study / "research_report.json", {"status": "completed", "summary": "Done"})
    put(real_study / "research.json", {"hypothesis": "Check convergence"})
    sym_study = pdir / "studies" / "alias-study"
    sym_study.symlink_to(real_study, target_is_directory=True)

    rec = load(pdir / "project.json")
    rec["studies"] = [
        {
            "campaign": "camp-001",
            "question": "Check convergence",
            "path": str(sym_study),
            "explain_on_finish": True,
        }
    ]
    put(pdir / "project.json", rec)

    sent_payloads: list[dict] = []

    def fake_send(identifier, payload, **_kwargs):
        sent_payloads.append(payload)
        turn = ws.directory(identifier) / "turns" / "2000000000"
        turn.mkdir(parents=True, exist_ok=True)
        put(
            turn / "request.json",
            {"message": payload["message"], "report_campaign": payload.get("report_campaign")},
        )
        return {"message": "Agent started", "project": identifier}

    monkeypatch.setattr(ws, "send", fake_send)
    monkeypatch.setattr(
        "conjecture_solver.study_status.study_status",
        lambda _root: {"status": "completed", "finalization": {}},
    )

    ws.deliver_study_reports()
    assert len(sent_payloads) == 1
    assert "study:camp-001/research/RESULTS.md" in sent_payloads[0]["preparation"]
    updated = load(pdir / "project.json")
    assert updated["studies"][0]["report_turn"] == "2000000000"


def test_p1_delete_project_and_send_failure_scrub_plaintext_credentials(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import conjecture_solver.web.workspace as ws_mod

    ws = Workspace(tmp_path / ".workspace")
    ws.save_settings(
        {"backend": "builtin", "base_url": "https://api.example/v1", "model": "m1", "api_key": "sk"}
    )
    p1 = ws.create({"name": "Alpha", "agent": {"backend": "builtin", "model": "m1"}})
    p2 = ws.create({"name": "Alpha", "agent": {"backend": "builtin", "model": "m1"}})
    assert p2["id"] == f"{p1['id']}-2"

    # Mid-send failure on a normal user turn must scrub plaintext connection file and turn dir.
    monkeypatch.setattr(ws, "inventory_context", lambda: "[]")
    monkeypatch.setattr(ws_mod, "spawn", lambda *_a, **_kw: (_ for _ in ()).throw(OSError("boom")))
    with pytest.raises(OSError, match="boom"):
        ws.send(p1["id"], {"message": "Run analysis"})
    assert list((ws.root / "turn-connections").glob(f"{p1['id']}-*.json")) == []
    assert list((ws.directory(p1["id"]) / "turns").iterdir()) == []

    # delete_project must scrub turn, subagent, swarm, study, and reviewer connection files
    # for p1 while preserving sibling p2 (whose ID starts with p1["id"] + "-").
    tc_dir = ws.root / "turn-connections"
    c_dir = ws.root / "connections"
    tc_dir.mkdir(parents=True, exist_ok=True)
    c_dir.mkdir(parents=True, exist_ok=True)
    owned = [
        tc_dir / f"{p1['id']}-123456.json",
        tc_dir / f"{p1['id']}-subagent-deadbeef01.json",
        tc_dir / f"{p1['id']}-swarm-001-explore-abcdef1234.json",
        c_dir / f"{p1['id']}-001.json",
        c_dir / f"{p1['id']}-001-reviewer.json",
    ]
    sibling_files = [
        tc_dir / f"{p2['id']}-999999.json",
        c_dir / f"{p2['id']}-001-reviewer.json",
    ]
    for path in [*owned, *sibling_files]:
        path.write_text('{"api_key": "sk"}', encoding="utf-8")

    ws.delete_project(p1["id"], {"confirm": p1["id"]})
    for path in owned:
        assert not path.exists(), f"Leaked credential file: {path.name}"
    for path in sibling_files:
        assert path.exists(), f"Deleted sibling credential file: {path.name}"


def test_p1_workspace_guards_non_numeric_turn_path_none_and_stop_install_race(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = Workspace(tmp_path / ".workspace")
    with pytest.raises(ValueError, match="Unknown project"):
        ws.directory(12345)  # type: ignore[arg-type]

    p = ws.create({"name": "Guards", "agent": {"backend": "builtin", "model": "m1"}})
    pid = p["id"]
    # Corrupt sibling project.json must not crash projects()
    bad = ws.projects_root / "2026-01-01-broken"
    bad.mkdir(parents=True)
    (bad / "project.json").write_text("not-json", encoding="utf-8")
    assert [row["id"] for row in ws.projects()] == [pid]

    # Non-numeric turn name without created_at must not raise ValueError in project()
    turn_dir = ws.directory(pid) / "turns" / "manual-turn"
    turn_dir.mkdir(parents=True)
    put(turn_dir / "request.json", {"message": "Hi"})
    proj = ws.project(pid)
    assert proj["messages"][-1]["started_at"] == 0.0

    # Custom tool with descriptor=None must not crash catalogue() with Path(None)
    monkeypatch.setattr("conjecture_solver.deployment.resolve_project_root", lambda *_: tmp_path)
    (ws.root / "custom-tools").mkdir(parents=True, exist_ok=True)
    custom_dir = tmp_path / "custom-cap"
    custom_dir.mkdir()
    put(
        ws.root / "custom-tools" / "custom-0123456789ab.json",
        {"id": "custom-0123456789ab", "name": "C", "path": str(custom_dir)},
    )
    tool_dir = ws.root / "tools" / "custom-0123456789ab"
    tool_dir.mkdir(parents=True, exist_ok=True)
    put(tool_dir / "result.json", {"ready": True, "descriptor": None})
    assert isinstance(ws.catalogue(), list)

    # stop_install() cancellation must not be overwritten by late installer main() write
    install_dir = ws.root / "tools" / "iter-pack"
    install_dir.mkdir(parents=True, exist_ok=True)
    put(install_dir / "job.json", {"action": "install", "cancelled": True})
    put(install_dir / "result.json", {"ready": False, "cancelled": True, "error": "Stopped"})
    written = _write_install_result(install_dir, {"ready": False, "error": "SIGTERM crash"})
    assert written is False
    assert load(install_dir / "result.json")["cancelled"] is True


def test_p0_18_writing_engine_path_traversal_symlinks_and_missing_vs_invalid(
    tmp_path: Path,
) -> None:
    files = tmp_path / "files"
    files.mkdir()
    state = tmp_path / "state"
    compiled_dir = state / "compiled"
    compiled_dir.mkdir(parents=True)
    (compiled_dir / "main.pdf").write_bytes(b"%PDF-1.4\n")

    # Reject traversal, absolute, hidden, NUL (no .lstrip("./") bypass).
    for bad in ("../main.pdf", "/main.pdf", ".hidden.pdf", "a\x00b.pdf"):
        with pytest.raises(ValueError):
            we.get_compiled_pdf_path(files, bad, state_root=state)

    # Reject symlinked leaf inside compiled/ (even pointing to an internal file!).
    (compiled_dir / "alias.pdf").symlink_to(compiled_dir / "main.pdf")
    with pytest.raises(ValueError):
        we.get_compiled_pdf_path(files, "alias.pdf", state_root=state)

    # Reject symlinked .simjecture_writing state dir.
    outside_state = tmp_path / "outside_state"
    outside_state.mkdir()
    (files / we.WRITING_STATE_DIR).symlink_to(outside_state, target_is_directory=True)
    with pytest.raises(ValueError):
        we._state_root(files)

    # Reject symlinked page PNG inside renders/ (even internal symlink!).
    render_key = "abcdef012345"
    rdir = state / "renders" / render_key
    rdir.mkdir(parents=True)
    (rdir / "real.png").write_bytes(b"\x89PNG\r\n\x1a\n")
    (rdir / "page_001.png").symlink_to(rdir / "real.png")
    with pytest.raises(ValueError):
        we.get_render_artifact_path(files, render_key, 1, state_root=state)

    # render_pdf_pages separates FileNotFoundError (missing) from ValueError (invalid/symlink).
    with pytest.raises(FileNotFoundError):
        we.render_pdf_pages(files, "does_not_exist.pdf", state_root=state)

    (files / "main.pdf").symlink_to(compiled_dir / "main.pdf")
    with pytest.raises(ValueError):
        we.render_pdf_pages(files, "main.pdf", state_root=state, prefer_compiled=False)


def test_p0_19_and_p0_20_linked_primary_folder_saves_sessions_in_project_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from smolagents.models import (
        ChatMessage,
        ChatMessageToolCall,
        ChatMessageToolCallFunction,
        MessageRole,
    )
    from smolagents.monitoring import TokenUsage

    from conjecture_solver.workspace_agent import run_agent, run_external
    from conjecture_solver.workspace_sessions import load_session

    ws = Workspace(tmp_path / "runs/.workspace")
    project = ws.create({"name": "Linked session", "agent": {"backend": "builtin", "model": "m1"}})
    pid = project["id"]
    pdir = ws.directory(pid)
    external_parent = tmp_path / "external_parent"
    linked_root = external_parent / "repo"
    linked_root.mkdir(parents=True)

    # P0-19: run_agent with linked_root != pdir/files saves session under pdir.
    class FakeModel:
        def generate(self, _messages, **_kwargs):
            return ChatMessage(
                role=MessageRole.ASSISTANT,
                content="Done.",
                tool_calls=[
                    ChatMessageToolCall(
                        id="c1",
                        type="function",
                        function=ChatMessageToolCallFunction(
                            name="final_answer", arguments={"answer": "OK"}
                        ),
                    )
                ],
                token_usage=TokenUsage(input_tokens=1, output_tokens=1),
            )

    monkeypatch.setattr(
        "conjecture_solver.workspace_agent.model_for", lambda *_a, **_kw: FakeModel()
    )
    cfg_builtin = {
        "backend": "builtin",
        "model": "m1",
        "base_url": "https://x.test/v1",
        "api_key": "k",
    }
    assert run_agent("Say ok", linked_root, cfg_builtin, project=pid, workspace=ws) == "OK"
    assert (pdir / "agent-session.json").is_file()
    assert not (external_parent / "agent-session.json").exists()
    assert load_session(pdir, cfg_builtin)["history"]

    # P0-20: run_external finally: must persist cursor under pdir, not linked_root.parent
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    codex_bin = bin_dir / "codex"
    codex_bin.write_text(
        f"#!{sys.executable}\nimport json\n"
        'print(json.dumps({"type":"thread.started","thread_id":"cur-linked-1"}))\n'
        'print(json.dumps({"type":"item.completed","item":{"type":"agent_message","text":"ok"}}))\n'
        'print(json.dumps({"type":"turn.completed","usage":{"input_tokens":1,"output_tokens":1}}))\n',
        encoding="utf-8",
    )
    codex_bin.chmod(0o755)
    monkeypatch.setenv("PATH", str(bin_dir) + os.pathsep + os.environ["PATH"])
    turn = pdir / "turns" / "10"
    turn.mkdir(parents=True)
    cfg_codex = {"backend": "codex", "model": "m1"}
    assert run_external("Go", linked_root, cfg_codex, turn, ws, project=pid) == "ok"
    assert load_session(pdir, cfg_codex)["cursor"] == "cur-linked-1"
    assert not (external_parent / "agent-session.json").exists()


def test_p0_24_application_rejects_tampered_symlink_and_malformed_studies(tmp_path: Path) -> None:
    runs = tmp_path / "runs"
    ws = Workspace(runs / ".workspace")
    p1 = ws.create({"name": "Tampered", "agent": {"backend": "builtin", "model": "m"}})
    p2 = ws.create({"name": "Null studies", "agent": {"backend": "builtin", "model": "m"}})
    p1_dir = ws.directory(p1["id"])
    p2_dir = ws.directory(p2["id"])

    outside = tmp_path / "outside_secret"
    outside.mkdir()
    (outside / "secret.txt").write_text("top-secret", encoding="utf-8")
    sym_study = p1_dir / "studies" / "evil-link"
    sym_study.parent.mkdir(parents=True, exist_ok=True)
    sym_study.symlink_to(outside, target_is_directory=True)

    rec1 = load(p1_dir / "project.json")
    rec1["studies"] = [
        {"campaign": "tok-etc", "question": "etc", "path": "/etc"},
        {"campaign": "tok-sym", "question": "sym", "path": str(sym_study)},
    ]
    put(p1_dir / "project.json", rec1)

    rec2 = load(p2_dir / "project.json")
    rec2["studies"] = None
    put(p2_dir / "project.json", rec2)

    app = SimjectureWebApplication(runs_root=runs, scan_roots=(runs,))
    registered_paths = {p.resolve() for _, p in app.registry.items()}
    assert Path("/etc").resolve() not in registered_paths
    assert outside.resolve() not in registered_paths
    assert app.campaigns() == []
    with pytest.raises(WebApplicationError):
        app.resolve_campaign(app.registry.token_for(Path("/etc")))
    with pytest.raises(WebApplicationError):
        app.resolve_campaign(app.registry.token_for(outside))


def test_p0_28_simulation_pdf_caches_under_project_files_and_serves_200(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = SimjectureWebApplication(runs_root=tmp_path / "runs", scan_roots=(tmp_path,))
    ws = app.workspace
    proj = ws.create({"name": "Sim PDF", "agent": {"backend": "builtin", "model": "m"}})
    pid = proj["id"]
    pdir = ws.directory(pid)

    sim_id = "001-sim-pdf"
    job_dir = pdir / "simulations" / sim_id
    sim_work = job_dir / "workspace"
    sim_work.mkdir(parents=True)
    put(job_dir / "request.json", {"id": sim_id, "name": "Run 1", "kind": "simulation"})
    (sim_work / "report.pdf").write_bytes(b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\n%%EOF\n")

    fake_png = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR"

    def fake_render(_pdf_path: Path, out_dir: Path, **_kwargs):
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "page_001.png").write_bytes(fake_png)
        return 1, [{"page": 1, "width": 100, "height": 100, "bytes": len(fake_png)}]

    monkeypatch.setattr(
        we,
        "detect_writing_toolchain",
        lambda **_kw: {"pdf_renderer": {"available": True, "backend": "fake"}},
    )
    monkeypatch.setattr(we, "_render_pdf_into_dir", fake_render)

    view = read_file_view(pdir, pid, "report.pdf", source="simulation", simulation=sim_id)
    assert view["kind"] == "pdf"
    assert view["page_count"] == 1
    assert not (sim_work / we.WRITING_STATE_DIR).exists()
    cached_png = pdir / "files" / we.WRITING_STATE_DIR / "renders" / view["sha256"] / "page_001.png"
    assert cached_png.is_file()

    server = create_server(app, port=0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with httpx.Client(base_url=f"http://127.0.0.1:{server.server_port}", trust_env=False) as c:
            res = c.get(view["pages"][0]["url"])
            assert res.status_code == 200
            assert res.content == fake_png
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_p0_29_server_disconnect_and_mid_stream_error_never_emit_second_400(
    tmp_path: Path,
) -> None:
    app = SimjectureWebApplication(runs_root=tmp_path / "runs", scan_roots=(tmp_path,))
    proj = app.workspace.create(
        {"name": "Stream test", "agent": {"backend": "builtin", "model": "m"}}
    )
    pid = proj["id"]
    (app.workspace.directory(pid) / "files" / "data.bin").write_bytes(b"A" * 128)

    class BrokenWFile:
        def __init__(self, fail_exc: Exception) -> None:
            self.writes: list[bytes] = []
            self._fail_exc = fail_exc
            self._headers_written = False

        def write(self, data: bytes) -> int:
            raw = bytes(data)
            self.writes.append(raw)
            if not self._headers_written and b"\r\n\r\n" in raw:
                self._headers_written = True
                return len(raw)
            if self._headers_written:
                raise self._fail_exc
            return len(raw)

        def flush(self) -> None:
            pass

    def _make_handler(path: str, exc: Exception) -> tuple[SimjectureRequestHandler, BrokenWFile]:
        handler = object.__new__(SimjectureRequestHandler)
        handler.server = SimpleNamespace(application=app, control_token="tok", verbose=False)  # type: ignore[assignment]
        handler.request_version = "HTTP/1.1"
        handler.protocol_version = "HTTP/1.1"
        handler.command = "GET"
        handler.path = path
        handler.requestline = f"GET {path} HTTP/1.1"
        handler.close_connection = False
        handler._headers_buffer = []
        wfile = BrokenWFile(exc)
        handler.wfile = wfile  # type: ignore[assignment]
        handler.rfile = io.BytesIO(b"")  # type: ignore[assignment]
        handler.headers = {}  # type: ignore[assignment]
        return handler, wfile

    # 1. BrokenPipeError during GET file stream must not write a second HTTP 400.
    h1, w1 = _make_handler(f"/api/workspace/file?id={pid}&path=data.bin", BrokenPipeError("pipe"))
    h1.do_GET()
    assert h1.close_connection is True
    combined1 = b"".join(w1.writes)
    assert combined1.count(b"HTTP/1.1 ") == 1
    assert b"HTTP/1.1 400" not in combined1

    # 2. Generic OSError after headers sent in GET must abort cleanly without HTTP 400.
    h2, w2 = _make_handler(f"/api/workspace/file?id={pid}&path=data.bin", OSError("mid-stream EIO"))
    h2.do_GET()
    assert h2.close_connection is True
    combined2 = b"".join(w2.writes)
    assert combined2.count(b"HTTP/1.1 ") == 1
    assert b"HTTP/1.1 400" not in combined2

    # 3. BrokenPipeError during POST _json response must not raise WebApplicationError 400.
    h3, w3 = _make_handler("/api/workspace/projects", ConnectionResetError("reset"))
    h3._headers_sent = False
    with pytest.raises(ConnectionResetError):
        h3._workspace_post(urlsplit("/api/workspace/projects"), {"name": "After reset"})
    combined3 = b"".join(w3.writes)
    assert combined3.count(b"HTTP/1.1 ") == 1
    assert b"HTTP/1.1 400" not in combined3


def test_p0_30_subagent_reaps_stdout_holding_grandchild_and_checks_console_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from conjecture_solver.research_helper_runtime import file_sha
    from conjecture_solver.web import subagents

    root = tmp_path / "sim"
    work = root / "workspace"
    work.mkdir(parents=True)
    conn = tmp_path / "conn.json"
    conn.write_text("{}", encoding="utf-8")
    put(
        work / "CONTEXT.json",
        {
            "name": "Grandchild test",
            "task": "Spawn sleep grandchild and exit 0.",
            "completion_criteria": "Write out.txt",
            "outputs": ["out.txt"],
            "inputs": {},
        },
    )
    put(
        root / "request.json",
        {
            "id": "001-subagent-gc",
            "name": "Grandchild test",
            "command": "subagent: gc",
            "kind": "simulation",
            "subagent": True,
            "task": "Spawn sleep grandchild and exit 0.",
            "completion_criteria": "Write out.txt",
            "expected_outputs": ["out.txt"],
            "timeout_seconds": 30.0,
            "work_directory": str(work),
            "inputs": [],
            "input_manifest": {},
            "context_sha256": file_sha(work / "CONTEXT.json"),
            "connection_file": str(conn),
            "created_at": time.time(),
        },
    )
    child_script = tmp_path / "gc_child.py"
    child_script.write_text(
        """
import json, subprocess, sys
from pathlib import Path

gc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
Path("grandchild.pid").write_text(str(gc.pid), encoding="utf-8")
Path("out.txt").write_text("done\\n", encoding="utf-8")
Path("HELPER_RESULT.json").write_text(
    json.dumps({
        "status": "completed",
        "summary": "Finished while grandchild held stdout.",
        "artifacts": ["out.txt"],
        "checks": ["ok"],
        "unresolved": [],
    }),
    encoding="utf-8",
)
""",
        encoding="utf-8",
    )
    real_popen = subprocess.Popen
    monkeypatch.setattr(
        subagents.subprocess,
        "Popen",
        lambda _cmd, **kw: real_popen([sys.executable, str(child_script)], **kw),
    )

    started = time.monotonic()
    rc = subagents.run_subagent(root)
    elapsed = time.monotonic() - started
    assert rc == 0
    assert elapsed < 10.0
    gc_pid = int((work / "grandchild.pid").read_text(encoding="utf-8"))
    # Grandchild must have been reaped by unconditional SIGKILL on child's process group.
    with pytest.raises(ProcessLookupError):
        os.kill(gc_pid, 0)


def test_p0_31_interrupt_steer_gated_on_sigusr1_readiness_never_kills_minus_10(
    tmp_path: Path,
) -> None:
    turn_dir = tmp_path / "turns" / "0001"
    turn_dir.mkdir(parents=True)
    # Spawn a process WITHOUT a SIGUSR1 handler; sending SIGUSR1 would kill it with rc=-10!
    script = tmp_path / "no_sigusr1_child.py"
    script.write_text(
        """
import json, time
from pathlib import Path

Path("started").touch()
time.sleep(0.35)
data = json.loads(Path("steering.json").read_text(encoding="utf-8"))
assert data["items"][0]["mode"] == "interrupt"
Path("survived").write_text("ok", encoding="utf-8")
""",
        encoding="utf-8",
    )
    proc = subprocess.Popen([sys.executable, str(script)], cwd=turn_dir)
    try:
        identity = read_process_identity(
            proc.pid, [sys.executable, str(script)], run_directory=turn_dir
        )
        assert identity is not None
        put(turn_dir / "process.json", identity.model_dump(mode="json"))
        # Wait until process starts
        deadline = time.monotonic() + 5.0
        while not (turn_dir / "started").exists() and time.monotonic() < deadline:
            time.sleep(0.01)

        assert is_sigusr1_ready(turn_dir, proc.pid) is False
        # Submit interrupt steer BEFORE SIGUSR1 readiness: must NOT send SIGUSR1 (-10)!
        submit_steering(tmp_path, "0001", "Pivot immediately", mode="interrupt")
        assert _signal_interrupt(turn_dir) is False
        submit_worker_steering(turn_dir, "Worker interrupt", mode="interrupt")
        rc = proc.wait(timeout=5)
        assert rc == 0
        assert (turn_dir / "survived").read_text(encoding="utf-8") == "ok"
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()

    # After mark_sigusr1_ready(), _signal_interrupt delivers SIGUSR1 to a ready process.
    ready_dir = tmp_path / "ready_turn"
    ready_dir.mkdir()
    ready_script = tmp_path / "ready_child.py"
    ready_script.write_text(
        """
import os, signal, time
from pathlib import Path
from conjecture_solver.web.steering import mark_sigusr1_ready

got = False
def handler(*_):
    global got
    got = True
signal.signal(signal.SIGUSR1, handler)
mark_sigusr1_ready(Path.cwd(), os.getpid())
deadline = time.monotonic() + 5.0
while not got and time.monotonic() < deadline:
    time.sleep(0.01)
raise SystemExit(0 if got else 2)
""",
        encoding="utf-8",
    )
    env = os.environ | {"PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src")}
    rproc = subprocess.Popen([sys.executable, str(ready_script)], cwd=ready_dir, env=env)
    try:
        ident = read_process_identity(
            rproc.pid, [sys.executable, str(ready_script)], run_directory=ready_dir
        )
        assert ident is not None
        put(ready_dir / "process.json", ident.model_dump(mode="json"))
        deadline = time.monotonic() + 5.0
        while not is_sigusr1_ready(ready_dir, rproc.pid) and time.monotonic() < deadline:
            time.sleep(0.01)
        assert _signal_interrupt(ready_dir) is True
        assert rproc.wait(timeout=5) == 0
        clear_sigusr1_ready(ready_dir, rproc.pid)
        assert is_sigusr1_ready(ready_dir, rproc.pid) is False
    finally:
        if rproc.poll() is None:
            rproc.kill()
            rproc.wait()


def test_p0_36_study_internal_files_blocked_from_promotion_and_refs(tmp_path: Path) -> None:
    ws = Workspace(tmp_path / ".workspace")
    src = ws.create({"name": "Source study", "agent": {"backend": "builtin", "model": "m"}})
    dst = ws.create({"name": "Target conv", "agent": {"backend": "builtin", "model": "m"}})
    src_id, dst_id = src["id"], dst["id"]
    src_dir = ws.directory(src_id)
    study_dir = src_dir / "studies" / "study-001"
    (study_dir / "research").mkdir(parents=True)
    (study_dir / "supervisor").mkdir(parents=True)
    (study_dir / "research" / "RESULTS.md").write_text("# Public Result\n", encoding="utf-8")
    (study_dir / "research.json").write_text('{"hypothesis": "Security check"}\n', encoding="utf-8")
    (study_dir / "supervisor" / "state.json").write_text('{"secret": 1}\n', encoding="utf-8")
    (study_dir / "study-launch.json").write_text('{"env": "internal"}\n', encoding="utf-8")
    rec = load(src_dir / "project.json")
    rec["studies"] = [
        {"campaign": "camp-sec-01", "question": "Security check", "path": str(study_dir)}
    ]
    put(src_dir / "project.json", rec)

    # Internal study files MUST be rejected by promote and freeze_conversation_refs.
    for internal_path in ("supervisor/state.json", "study-launch.json"):
        with pytest.raises(ValueError, match="not accessible"):
            promote_referenced_artifact(
                ws,
                {
                    "project_id": dst_id,
                    "source_project_id": src_id,
                    "source_root": "study:camp-sec-01",
                    "source_path": internal_path,
                },
            )
        turn_dir = ws.directory(dst_id) / "turns" / f"ref-{internal_path.replace('/', '_')}"
        turn_dir.mkdir(parents=True, exist_ok=True)
        with pytest.raises(ValueError, match="not accessible"):
            freeze_conversation_refs(
                ws,
                dst_id,
                turn_dir,
                [
                    {
                        "kind": "artifact",
                        "source_project_id": src_id,
                        "root": "study:camp-sec-01",
                        "path": internal_path,
                    }
                ],
            )

    # Visible study files remain promotable.
    promoted = promote_referenced_artifact(
        ws,
        {
            "project_id": dst_id,
            "source_project_id": src_id,
            "source_root": "study:camp-sec-01",
            "source_path": "research/RESULTS.md",
            "target_path": "notes/study_results.md",
        },
    )
    assert promoted["promoted"] is True
    assert (ws.directory(dst_id) / "files" / "notes" / "study_results.md").is_file()


def test_p0_40_non_personal_space_cannot_link_personal_workspace_or_sibling(tmp_path: Path) -> None:
    runs_root = tmp_path / "runs"
    wd = WorkspaceDirectory(runs_root)
    personal = wd.open("personal")
    personal.save_settings(
        {"backend": "builtin", "base_url": "https://api.example/v1", "model": "m", "api_key": "top"}
    )
    space_a = wd.create({"id": "lab-a", "name": "Lab A"})
    space_b = wd.create({"id": "lab-b", "name": "Lab B"})
    ws_a = wd.open(space_a["id"])
    wd.open(space_b["id"])  # Ensure sibling space exists
    col_a = ws_a.save_collection({"name": "Project A"})
    conv_a = ws_a.create({"name": "Conv A", "agent": {"backend": "builtin", "model": "m"}})

    forbidden_paths = [
        runs_root / ".workspace",
        runs_root,
        runs_root / "workspaces" / "lab-b",
    ]
    for bad in forbidden_paths:
        with pytest.raises(ValueError, match="workspace data directory"):
            ws_a.add_folder({"collection_id": col_a["id"], "path": str(bad)})
        with pytest.raises(ValueError, match="workspace data directory"):
            ws_a.set_conversation_folders(
                {"project_id": conv_a["id"], "attachments": [{"path": str(bad)}]}
            )

    # External folder outside runs_root is allowed.
    ext = tmp_path / "external_data"
    ext.mkdir()
    added = ws_a.add_folder({"collection_id": col_a["id"], "path": str(ext)})
    assert Path(added["path"]) == ext.resolve()


def test_p0_30_subagent_rechecks_console_error_after_join(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from conjecture_solver.research_helper_runtime import file_sha
    from conjecture_solver.web import subagents

    root = tmp_path / "sim_err"
    work = root / "workspace"
    work.mkdir(parents=True)
    conn = tmp_path / "conn.json"
    conn.write_text("{}", encoding="utf-8")
    put(
        work / "CONTEXT.json",
        {
            "name": "Console err test",
            "task": "Exit 0 immediately.",
            "completion_criteria": "Write out.txt",
            "outputs": ["out.txt"],
            "inputs": {},
        },
    )
    put(
        root / "request.json",
        {
            "id": "001-subagent-cerr",
            "name": "Console err test",
            "command": "subagent: cerr",
            "kind": "simulation",
            "subagent": True,
            "task": "Exit 0 immediately.",
            "completion_criteria": "Write out.txt",
            "expected_outputs": ["out.txt"],
            "timeout_seconds": 30.0,
            "work_directory": str(work),
            "inputs": [],
            "input_manifest": {},
            "context_sha256": file_sha(work / "CONTEXT.json"),
            "connection_file": str(conn),
            "created_at": time.time(),
        },
    )

    class FakeConsoleLog:
        def __init__(self, _src, _dst, _root) -> None:
            self.error: Exception | None = None

        def join(self) -> None:
            self.error = OSError("disk full during final drain")

    real_popen = subprocess.Popen
    monkeypatch.setattr(
        subagents.subprocess,
        "Popen",
        lambda _cmd, **kw: real_popen([sys.executable, "-c", "pass"], **kw),
    )
    monkeypatch.setattr("conjecture_solver.console_log.ConsoleLog", FakeConsoleLog)

    rc = subagents.run_subagent(root)
    assert rc == 1
    state = load(root / "state.json")
    assert state["status"] == "failed"
    assert "disk full during final drain" in state.get("error", "")
