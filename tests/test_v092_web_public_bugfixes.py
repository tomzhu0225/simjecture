"""Adversarial regression & reproduction tests for v0.9.2 web & public server bug hunt.

Covers security (Content-Type CORS bypass, showcase read-only enforcement, hidden/symlink
exposure, origin validation, SSE logout revocation, OAuth state flooding, multi-tenant IDOR),
UTF-8 multibyte truncation, writing API bugs, steering/concurrency races, failover (#130),
and persistent multi-turn history (#135).
"""

from __future__ import annotations

import base64
import http.client
import json
import os
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlencode

import pytest
from fastapi.testclient import TestClient

from conjecture_solver.public.server import create_app as create_public_app
from conjecture_solver.public.store import LimitReached, Store
from conjecture_solver.web.application import SimjectureWebApplication
from conjecture_solver.web.server import create_server as create_local_server
from conjecture_solver.web.workspace import Workspace


def _origin_headers(csrf: str = "", content_type: str = "application/json") -> dict[str, str]:
    headers = {"Origin": "http://testserver", "Content-Type": content_type}
    if csrf:
        headers["X-CSRF-Token"] = csrf
    return headers


def _start_local_server(tmp_path: Path):
    app = SimjectureWebApplication(runs_root=tmp_path, allow_mutations=True)
    server = create_local_server(
        app, host="127.0.0.1", port=0, background_maintenance=False
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, app, thread


def _local_request(
    server,
    method: str,
    path: str,
    *,
    body: dict | None = None,
    headers: dict[str, str] | None = None,
    include_host: bool = True,
) -> tuple[int, dict[str, str], bytes]:
    host, port = server.server_address
    conn = http.client.HTTPConnection(host, port, timeout=10)
    try:
        req_headers = dict(headers or {})
        raw = b""
        if body is not None:
            raw = json.dumps(body).encode("utf-8")
            req_headers.setdefault("Content-Type", "application/json")
            req_headers.setdefault("Content-Length", str(len(raw)))
        conn.putrequest(method, path, skip_host=not include_host)
        for k, v in req_headers.items():
            conn.putheader(k, v)
        conn.endheaders(raw)
        resp = conn.getresponse()
        return resp.status, {k.lower(): v for k, v in resp.getheaders()}, resp.read()
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# BUG-01: Content-Type CORS-simple bypass & negative Content-Length in public server
# ---------------------------------------------------------------------------
def test_bug01_public_content_type_strict_media_type_and_case(tmp_path: Path) -> None:
    app = create_public_app(tmp_path, dispatch=False, secure_cookies=False)
    with TestClient(app) as client:
        # CORS-simple text/plain smuggling "application/json" in parameter MUST be rejected (415)
        spoofed = client.post(
            "/api/session",
            content=b"{}",
            headers=_origin_headers(content_type="text/plain; x=application/json"),
        )
        assert spoofed.status_code == 415

        # Uppercase valid JSON media type MUST be accepted (200)
        upper = client.post(
            "/api/session",
            content=b"{}",
            headers=_origin_headers(content_type="APPLICATION/JSON; charset=utf-8"),
        )
        assert upper.status_code == 200


# ---------------------------------------------------------------------------
# BUG-02: Read-only showcase disk write via unauthenticated writing/pdf-page?path=&dpi=
# ---------------------------------------------------------------------------
def test_bug02_showcase_pdf_page_cannot_write_to_readonly_showcase_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "settings.json").write_text(json.dumps({"writing_enabled": True}))
    bundle = tmp_path / "showcase" / "demo-ro"
    files = bundle / "files"
    (files / "report").mkdir(parents=True)
    pdf_bytes = b"%PDF-1.4\n%%EOF\n"
    (files / "report" / "paper.pdf").write_bytes(pdf_bytes)
    (bundle / "project.json").write_text(json.dumps({"id": "showcase:demo-ro", "name": "RO"}))
    (tmp_path / "showcase" / "manifest.json").write_text(
        json.dumps({"showcases": [{"slug": "demo-ro"}]})
    )

    write_called = {"count": 0}

    def _forbid_render(*args, **kwargs):
        write_called["count"] += 1
        raise AssertionError("get_rendered_pdf_page must not mutate read-only showcase")

    from conjecture_solver import writing_engine
    from conjecture_solver.web import _writing_api_documents

    monkeypatch.setattr(writing_engine, "get_rendered_pdf_page", _forbid_render)
    monkeypatch.setattr(_writing_api_documents, "get_rendered_pdf_page", _forbid_render)

    app = create_public_app(tmp_path, dispatch=False, secure_cookies=False)
    with TestClient(app) as client:
        resp = client.get(
            "/api/workspace/writing/pdf-page",
            params={"project_id": "showcase:demo-ro", "path": "report/paper.pdf", "dpi": "299"},
        )
        assert resp.status_code in {400, 403, 404}
        assert write_called["count"] == 0


# ---------------------------------------------------------------------------
# BUG-03: Hidden dotfiles, symlinks, backslashes in local & hosted upload/download/lab
# ---------------------------------------------------------------------------
def test_bug03_local_upload_and_download_reject_hidden_and_symlinks(tmp_path: Path) -> None:
    server, app, _ = _start_local_server(tmp_path)
    try:
        ws = app.workspace
        proj = ws.create({"name": "Path safety test"})
        pid = proj["id"]
        pdir = ws.directory(pid)
        col = ws.save_collection({"name": "Col A"})
        cid = col["id"]
        cdir = ws.collection_path(cid)

        # Create hidden writing state inside collection files/ and symlink inside simulation
        (cdir / "files" / ".simjecture_writing").mkdir(parents=True, exist_ok=True)
        (cdir / "files" / ".simjecture_writing" / "ledger.json").write_text('{"secret":1}')
        (cdir / "files" / "visible.txt").write_text("ok")
        (cdir / "files" / "link.txt").symlink_to(cdir / "files" / "visible.txt")

        # Local upload MUST reject dotfiles and backslashes
        b64 = base64.b64encode(b"hello").decode()
        for bad_name in (".env", ".simjecture_writing", r"sub\evil.txt"):
            status, _, _ = _local_request(
                server,
                "POST",
                "/api/workspace/upload",
                body={"project": pid, "name": bad_name, "data": b64},
                headers={"X-Simjecture-Token": server.control_token},
            )
            assert status == 400, f"Expected 400 for local upload {bad_name!r}, got {status}"

        # Local collection-download MUST reject hidden files and symlinks
        for bad_path in (".simjecture_writing/ledger.json", "link.txt"):
            q = urlencode({"id": cid, "path": bad_path})
            status, _, _ = _local_request(server, "GET", f"/api/workspace/collection-download?{q}")
            assert status == 400, f"Expected 400 for collection-download {bad_path!r}, got {status}"

        # Local simulation-file MUST reject hidden files and symlinks inside simulation workspace
        sim_dir = pdir / "simulations" / "001-demo"
        (sim_dir / "workspace" / ".hidden").mkdir(parents=True)
        (sim_dir / "request.json").write_text(json.dumps({"id": "001-demo", "kind": "simulation"}))
        (sim_dir / "workspace" / "ok.txt").write_text("good")
        (sim_dir / "workspace" / ".hidden" / "secret.txt").write_text("nope")
        (sim_dir / "workspace" / "sym.txt").symlink_to(sim_dir / "workspace" / "ok.txt")
        for bad_path in (".hidden/secret.txt", "sym.txt"):
            q = urlencode({"id": pid, "simulation": "001-demo", "path": bad_path})
            status, _, _ = _local_request(server, "GET", f"/api/workspace/simulation-file?{q}")
            assert status == 400, f"Expected 400 for simulation-file {bad_path!r}, got {status}"
    finally:
        server.shutdown()
        server.server_close()


def test_bug03_hosted_hidden_files_upload_download_project_files_and_lab(tmp_path: Path) -> None:
    (tmp_path / "settings.json").write_text(json.dumps({"writing_enabled": True}))
    app = create_public_app(tmp_path, dispatch=False, secure_cookies=False)
    store: Store = app.state.store
    token, vis = store.authorize_identity(None, 9001, "alice", "Alice")
    proj = store.create_project(vis["id"], "Hosted safety")
    files_dir = tmp_path / "projects" / proj["id"] / "files"
    (files_dir / ".simjecture_writing").mkdir(parents=True)
    (files_dir / ".simjecture_writing" / "ledger.json").write_text('{"internal":true}')
    (files_dir / ".executor-upload-tmp123").write_bytes(b"partial")
    (files_dir / "data.txt").write_text("ok")

    # project_files must not expose temporary .executor-upload-* or dotfiles
    listed = app.state.workspace.project_files(proj["id"])
    names = [f["name"] for f in listed]
    assert names == ["data.txt"]

    with TestClient(app) as client:
        client.cookies.set("simjecture_visitor", token)
        # Downloading hidden .simjecture_writing internal files must be rejected
        r = client.get(
            "/api/workspace/file",
            params={"id": proj["id"], "path": ".simjecture_writing/ledger.json"},
        )
        assert r.status_code in {400, 404}

        # Uploading dotfiles or backslash filenames must be rejected
        b64 = base64.b64encode(b"data").decode()
        for bad_name in (".env", ".simjecture_writing", r"foo\bar.txt"):
            up = client.post(
                "/api/workspace/upload",
                json={"project": proj["id"], "name": bad_name, "data": b64},
                headers=_origin_headers(vis["csrf"]),
            )
            assert up.status_code == 400, (
                f"Expected 400 for hosted upload {bad_name!r}, got {up.status_code}"
            )


# ---------------------------------------------------------------------------
# BUG-04: Local origin bypass when Host absent & baseline snapshot traversal
# ---------------------------------------------------------------------------
def test_bug04_local_origin_without_host_and_baseline_snapshot_hex_validation(
    tmp_path: Path,
) -> None:
    from conjecture_solver.web._file_viewer_baselines import _snapshot_text

    # Crafted 64-char traversal digest must NOT read outside file_snapshots
    (tmp_path / "secret.txt").write_text("TOP_SECRET", encoding="utf-8")
    pdir = tmp_path / "proj"
    (pdir / "file_snapshots").mkdir(parents=True)
    (pdir / ("b" * 57 + ".txt")).write_text("LEAK", encoding="utf-8")
    exact_64 = "../" + ("b" * 57) + ".txt"
    assert len(exact_64) == 64
    assert _snapshot_text(pdir, exact_64) is None

    # Local server MUST reject cross-origin POST when Host header is missing (HTTP/1.0)
    server, _, _ = _start_local_server(tmp_path / "srv")
    try:
        status, _, _ = _local_request(
            server,
            "POST",
            "/api/workspace/projects",
            body={"name": "test"},
            headers={
                "X-Simjecture-Token": server.control_token,
                "Origin": "https://evil.example",
            },
            include_host=False,
        )
        assert status == 403
    finally:
        server.shutdown()
        server.server_close()


# ---------------------------------------------------------------------------
# BUG-05 & BUG-06: SSE stream stops after logout; OAuth guest state rate limit
# ---------------------------------------------------------------------------
def test_bug05_and_bug06_sse_logout_revocation_and_oauth_guest_flood_limit(tmp_path: Path) -> None:
    store = Store(tmp_path)
    _, guest = store.create_visitor("203.0.113.10")
    # BUG-06: Guest hitting oauth_start repeatedly must be rate-limited (<= 20 pending)
    for _ in range(20):
        store.oauth_start(guest["id"])
    with pytest.raises(LimitReached):
        store.oauth_start(guest["id"])

    # BUG-05: Revoked visitor must fail _load_stream_state / project_stream_state
    proj = store.create_project(guest["id"], "SSE logout test")
    store.enqueue(guest["id"], "interactive", "Test SSE revocation", project=proj["id"])
    store.claim()
    app = create_public_app(tmp_path, dispatch=False, secure_cookies=False)
    state_before = app.state.workspace.project_stream_state(proj["id"], guest["id"])
    assert state_before["running"] is True
    store.revoke_visitor(guest["id"])
    with pytest.raises((LookupError, PermissionError)):
        app.state.workspace.project_stream_state(proj["id"], guest["id"])


# ---------------------------------------------------------------------------
# BUG-07: UTF-8 multibyte character split at MAX_INLINE_BYTES misclassifies text as binary
# ---------------------------------------------------------------------------
def test_bug07_utf8_multibyte_truncation_not_misclassified_as_binary(tmp_path: Path) -> None:
    from conjecture_solver.web._file_viewer_paths import MAX_INLINE_BYTES
    from conjecture_solver.web._file_viewer_renderers import read_file_view

    # Valid UTF-8 Markdown > 512 KiB where MAX_INLINE_BYTES splits a 3-byte CJK char.
    # '汉' is 3 bytes (e6 b1 89): 1 ASCII + 174762*3 = 524287, next char spans 524287..524289.
    assert MAX_INLINE_BYTES == 524288
    cjk_payload = ("a" + "汉" * 175_000).encode("utf-8")
    assert len(cjk_payload) > MAX_INLINE_BYTES
    # Verify our slice boundary indeed splits a UTF-8 char
    with pytest.raises(UnicodeDecodeError):
        cjk_payload[:MAX_INLINE_BYTES].decode("utf-8")

    pdir = tmp_path / "proj"
    (pdir / "files").mkdir(parents=True)
    (pdir / "files" / "notes.md").write_bytes(cjk_payload)

    view = read_file_view(pdir, "p1", "notes.md")
    assert view["kind"] == "markdown", f"Valid UTF-8 file misclassified as {view['kind']!r}"
    assert view["truncated"] is True
    assert view["content"].startswith("a汉汉")
    assert "\ufffd" not in view["content"]


# ---------------------------------------------------------------------------
# BUG-08: Local writing/snapshots ignores root and state_root for linked folders
# ---------------------------------------------------------------------------
def test_bug08_local_writing_snapshots_respects_linked_folder_root(tmp_path: Path) -> None:
    ws = Workspace(tmp_path / "app_data" / "ws")
    col = ws.save_collection({"name": "Linked Col"})
    linked_dir = tmp_path / "ext_repo"
    linked_dir.mkdir()
    (linked_dir / "paper.tex").write_text(
        "\\documentclass{article}\\begin{document}Hi\\end{document}\n"
    )
    folder = ws.add_folder({"collection_id": col["id"], "path": str(linked_dir), "mode": "rw"})
    proj = ws.create({"name": "Conv", "collection": col["id"]})
    root_id = folder["id"]

    from conjecture_solver.web._writing_api_documents import (
        snapshot_writing_files,
        writing_snapshots,
    )

    snapshot_writing_files(
        ws, {"project_id": proj["id"], "root": root_id, "name": "v1-linked", "description": "test"}
    )
    listed = writing_snapshots(ws, {"project_id": [proj["id"]], "root": [root_id]})
    names = [s["name"] for s in listed["snapshots"]]
    assert "v1-linked" in names, f"Expected linked snapshot v1-linked, got {names}"
    assert listed["root"] == root_id
    # Conversation root itself must NOT contain the linked folder's snapshot
    conv_listed = writing_snapshots(ws, {"project_id": [proj["id"]]})
    assert "v1-linked" not in [s["name"] for s in conv_listed["snapshots"]]


# ---------------------------------------------------------------------------
# BUG-09 & BUG-10: Hosted writing artifact discovery, comments crash, and nested workspace/ path
# ---------------------------------------------------------------------------
def test_bug09_and_bug10_hosted_writing_artifacts_comments_and_nested_workspace_dir(
    tmp_path: Path,
) -> None:
    (tmp_path / "settings.json").write_text(json.dumps({"writing_enabled": True}))
    app = create_public_app(tmp_path, dispatch=False, secure_cookies=False)
    store: Store = app.state.store
    token, vis = store.authorize_identity(None, 9002, "bob", "Bob")
    proj = store.create_project(vis["id"], "Writing bugs")
    job = store.enqueue(vis["id"], "interactive", "Generate figure", project=proj["id"])
    store.claim()
    store.update(job["id"], status="completed", finished=time.time(), summary="done")

    # Seed a recorded simulation experiment with generated/workspace/plot.csv
    from conjecture_solver.research_service import ResearchService, put, sha

    study_root = tmp_path / "jobs" / job["id"] / "study"
    ResearchService.create(study_root, "Generate figure")
    exp_ws = study_root / "experiments" / "exp_1" / "workspace"
    (exp_ws / "generated" / "workspace").mkdir(parents=True)
    csv_path = exp_ws / "generated" / "workspace" / "data.csv"
    csv_path.write_text("x,y\n1,2\n", encoding="utf-8")
    put(
        study_root / "experiments" / "exp_1.json",
        {
            "id": "exp_1",
            "status": "succeeded",
            "created_at": time.time(),
            "artifacts": {
                "generated/workspace/data.csv": {
                    "sha256": sha(csv_path),
                    "bytes": csv_path.stat().st_size,
                }
            },
            "execution": {"wall_seconds": 1.0, "stderr": ""},
        },
    )

    with TestClient(app) as client:
        client.cookies.set("simjecture_visitor", token)
        # BUG-09a: Hosted writing workspace must discover simulation artifacts
        w_ws = client.get("/api/workspace/writing/workspace", params={"project_id": proj["id"]})
        assert w_ws.status_code == 200
        art_paths = [a["path"] for a in w_ws.json()["artifacts"]]
        assert "generated/workspace/data.csv" in art_paths

        # BUG-09b: Hosted writing comments must not 500 when collection_id or root is in payload
        c_res = client.post(
            "/api/workspace/writing/comments",
            json={
                "project_id": proj["id"],
                "collection_id": "anything",
                "action": "import_text",
                "text": "Reviewer 1: Please clarify Eq. 1.",
            },
            headers=_origin_headers(vis["csrf"]),
        )
        assert c_res.status_code == 200
        assert c_res.json()["added_count"] >= 1

        # BUG-10: file-content on generated/workspace/data.csv must compute full relpath
        fc = client.get(
            "/api/workspace/file-content",
            params={
                "id": proj["id"],
                "source": "simulation",
                "simulation": f"{job['id']}.exp_1",
                "path": "generated/workspace/data.csv",
            },
        )
        assert fc.status_code == 200
        assert fc.json()["path"] == "generated/workspace/data.csv"


# ---------------------------------------------------------------------------
# BUG-11: Unhandled ValueError -> 500 on heartbeat/leave & missing visitor quota
# ---------------------------------------------------------------------------
def test_bug11_heartbeat_and_leave_invalid_lease_return_400_not_500(tmp_path: Path) -> None:
    app = create_public_app(tmp_path, dispatch=False, secure_cookies=False)
    with TestClient(app, raise_server_exceptions=False) as client:
        sess = client.post("/api/session", json={}, headers=_origin_headers())
        csrf = sess.json()["csrf_token"]
        hb = client.post(
            "/api/session/heartbeat",
            json={"lease": "short"},
            headers=_origin_headers(csrf),
        )
        assert hb.status_code == 400
        lv = client.post(
            "/api/session/leave",
            json={"lease": "short", "csrf": csrf},
            headers=_origin_headers(),
        )
        assert lv.status_code == 400


# ---------------------------------------------------------------------------
# BUG-12: Steering drops queued follow-up on failed promote & evicts active queued item
# ---------------------------------------------------------------------------
def test_bug12_steering_promote_rollback_and_queue_compaction_and_safe_stop(tmp_path: Path) -> None:
    from conjecture_solver.web.steering import (
        cancel_steering,
        list_queued_steering,
        promote_steering,
        submit_steering,
    )

    pdir = tmp_path / "proj"
    (pdir / "turns").mkdir(parents=True)

    # 1. Queue item A, then queue & cancel 65 newer items: A MUST NOT be evicted!
    item_a = submit_steering(pdir, "", "Keep me in queue", mode="queue")
    for idx in range(65):
        tmp_item = submit_steering(pdir, "", f"ephemeral {idx}", mode="queue")
        cancel_steering(pdir, tmp_item["id"])
    remaining_ids = [item["id"] for item in list_queued_steering(pdir)]
    assert item_a["id"] in remaining_ids

    # 2. Failed promote_steering (turn dir missing) MUST restore item_a to "queued"
    with pytest.raises(ValueError):
        promote_steering(pdir, item_a["id"], "999999999", mode="steer")
    restored_ids = [item["id"] for item in list_queued_steering(pdir)]
    assert item_a["id"] in restored_ids


# ---------------------------------------------------------------------------
# BUG-13: Upload lock eviction of held locks, Store.cancel on deleted/terminal job,
#         corrupt jobs.json resilience, and concurrent ProjectDeletion.erase()
# ---------------------------------------------------------------------------
def test_bug13_upload_lock_preserves_locked_and_store_cancel_and_jobs_read(tmp_path: Path) -> None:
    from conjecture_solver.public.deletion import ProjectDeletion
    from conjecture_solver.web import jobs as web_jobs

    # 1. _upload_lock must NEVER evict a currently locked lock when cache exceeds 256
    app = create_public_app(tmp_path / "pub", dispatch=False, secure_cookies=False)
    ws = app.state.workspace
    held = ws._upload_lock("proj-active")
    assert held.acquire(blocking=False)
    try:
        for i in range(300):
            ws._upload_lock(f"proj-{i}")
        assert ws._upload_lock("proj-active") is held
    finally:
        held.release()

    # 2. Store.cancel on already-completed job must NOT emit spurious cancel_requested event
    store: Store = app.state.store
    _, vis = store.create_visitor("203.0.113.55")
    proj = store.create_project(vis["id"], "Cancel test")
    job = store.enqueue(vis["id"], "interactive", "Hello", project=proj["id"])
    store.claim()
    store.update(job["id"], status="completed", finished=time.time(), summary="ok")
    before_ev = len(store.events(job["id"]))
    store.cancel(job["id"], vis["id"])
    after_ev = len(store.events(job["id"]))
    assert after_ev == before_ev

    # 3. jobs.read & list_jobs must survive corrupt JSON without crashing
    pdir = tmp_path / "local_proj"
    sim_dir = pdir / "simulations" / "001-corrupt"
    sim_dir.mkdir(parents=True)
    (sim_dir / "request.json").write_text("{not valid json")
    assert web_jobs.read(sim_dir / "request.json") == {}
    assert web_jobs.list_jobs(pdir, summary=True) == []

    # 4. ProjectDeletion.erase must survive missing directory race cleanly
    deleter = ProjectDeletion(store)
    p2 = store.create_project(vis["id"], "Race delete")
    with store.connect(write=True) as db:
        db.execute("UPDATE projects SET deleting=1 WHERE id=?", (p2["id"],))
    assert deleter.erase(p2["id"]) is True


# ---------------------------------------------------------------------------
# BUG-14: Hosted failover (#130) edge cases: KeyboardInterrupt, empty choices, null usage
# ---------------------------------------------------------------------------
def test_bug14_hosted_failover_empty_choices_keyboard_interrupt_and_client_close(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import openai

    from conjecture_solver.public.worker_model import budget_model

    store = Store(tmp_path)
    _, vis = store.create_visitor("127.0.0.1")
    proj = store.create_project(vis["id"], "Failover edge")
    job = store.enqueue(vis["id"], "interactive", "Test failover", project=proj["id"])
    store.claim()

    raw = {
        "public_enabled": True,
        "stream": False,
        "retry_transient": False,
        "models": [
            {
                "id": "primary-m",
                "model": "primary-m",
                "base_url": "https://primary.example/v1",
                "api_key": "k1",
                "primary": True,
            },
            {
                "id": "backup-m",
                "model": "backup-m",
                "base_url": "https://backup.example/v1",
                "api_key": "k2",
                "backup": True,
            },
        ],
    }

    closed_clients: list[str] = []

    class FakeClient:
        def __init__(self, *, api_key="", base_url="", mode="empty_then_ok", **_kw):
            self.base_url = str(base_url)
            self.mode = mode
            self.chat = SimpleNamespace(completions=self)

        def with_options(self, **_kw):
            return self

        def close(self):
            closed_clients.append(self.base_url)

        def create(self, **params):
            if self.mode == "kbd":
                raise KeyboardInterrupt("user interrupt")
            if params["model"] == "primary-m":
                # Provider returns empty choices=[] -> must trigger failover, NOT IndexError!
                return SimpleNamespace(id="empty", model="primary-m", choices=[], usage=None)
            msg = SimpleNamespace(
                role="assistant", content="Recovered from backup", tool_calls=None
            )
            choice = SimpleNamespace(finish_reason="stop", message=msg)
            # Null usage token fields must safely coerce to 0
            usage = SimpleNamespace(
                prompt_tokens=None,
                completion_tokens=None,
                prompt_tokens_details=None,
                completion_tokens_details=None,
            )
            return SimpleNamespace(id="ok-2", model="backup-m", choices=[choice], usage=usage)

    monkeypatch.setattr(openai, "OpenAI", FakeClient)
    model = budget_model(store, job["id"], raw, "researcher")
    model.client = FakeClient(base_url="https://primary.example/v1")

    out = model.generate([{"role": "user", "content": "Solve x=1"}])
    assert out.tool_calls[0].function.arguments == {"answer": "Recovered from backup"}
    assert "https://primary.example/v1" in closed_clients

    # KeyboardInterrupt must propagate immediately instead of switching to backup!
    model2 = budget_model(store, job["id"], raw, "researcher")
    model2.client = FakeClient(base_url="https://primary.example/v1", mode="kbd")
    with pytest.raises(KeyboardInterrupt):
        model2.generate([{"role": "user", "content": "Interrupt me"}])


# ---------------------------------------------------------------------------
# BUG-15: Persistent multi-turn history (#135) oversized single turn & post-session SQLite turns
# ---------------------------------------------------------------------------
def test_bug15_hosted_history_strict_budget_and_merges_post_session_study_messages(
    tmp_path: Path,
) -> None:
    from conjecture_solver.public.worker_history import (
        SESSION_FILENAME,
        SESSION_SCHEMA,
        fit_history_to_budget,
        load_interactive_history,
    )

    # 1. Single oversized turn (huge assistant text, no tool messages) MUST still fit <= max_bytes!
    oversized = [
        {"role": "user", "content": [{"type": "text", "text": "New task:\nAnalyze data"}]},
        {"role": "assistant", "content": "Z" * 10_000},
    ]
    fitted = fit_history_to_budget(oversized, max_bytes=1200)
    encoded_len = len(json.dumps(fitted, ensure_ascii=False).encode("utf-8"))
    assert encoded_len <= 1200, f"fit_history_to_budget exceeded budget: {encoded_len} > 1200"

    # 2. Study/reproduce messages appended to SQLite AFTER interactive-session.json's last_job
    #    must be merged into loaded history instead of silently dropped!
    pdir = tmp_path / "proj_hist"
    pdir.mkdir()
    (pdir / SESSION_FILENAME).write_text(
        json.dumps(
            {
                "schema": SESSION_SCHEMA,
                "last_job": "job-1",
                "messages": [
                    {"role": "user", "content": [{"type": "text", "text": "New task:\nTurn 1"}]},
                    {"role": "assistant", "content": "Turn 1 reply"},
                ],
            }
        ),
        encoding="utf-8",
    )
    db_messages = [
        {"job": "job-1", "role": "user", "content": "Turn 1"},
        {"job": "job-1", "role": "assistant", "content": "Turn 1 reply"},
        {"job": "job-study-2", "role": "assistant", "content": "Autonomous study proved claim X."},
        {"job": "job-3", "role": "user", "content": "Explain the study"},
    ]
    loaded = load_interactive_history(pdir, db_messages, "job-3", max_bytes=100_000)
    dumped = json.dumps(loaded)
    assert "Turn 1 reply" in dumped
    assert "Autonomous study proved claim X." in dumped


# ---------------------------------------------------------------------------
# BUG-16: Dispatcher killpg PermissionError, HostedLab hidden-file skip & missing settings.json,
#         local workspace.stop() ProcessLookupError safety, and multi-tenant IDOR matrix
# ---------------------------------------------------------------------------
def test_bug16_dispatcher_killpg_permission_error_and_lab_skips_hidden_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from conjecture_solver.public.dispatcher import Dispatcher
    from conjecture_solver.public.lab import HostedLab
    from conjecture_solver.public.worker_native import native_instructions
    from conjecture_solver.research_service import ResearchService

    # 1. native_instructions & HostedLab must not crash when settings.json is absent
    store = Store(tmp_path / "nosettings")
    assert isinstance(native_instructions(store), str)
    _, vis = store.create_visitor("203.0.113.70")
    proj = store.create_project(vis["id"], "Lab hidden skip")
    job = store.enqueue(vis["id"], "interactive", "Run test", project=proj["id"])
    store.claim()
    svc = ResearchService.create(tmp_path / "nosettings" / "jobs" / job["id"] / "study", "Run test")
    lab = HostedLab(store, job, svc)
    (lab.files / "script.py").write_text("print(1)\n")
    (lab.files / ".simjecture_writing").mkdir()
    (lab.files / ".simjecture_writing" / "cache.png").write_bytes(b"png")
    (lab.files / ".executor-upload-race").write_bytes(b"tmp")

    # Verify default input collection excludes hidden/internal directories & temp files
    captured_inputs: list[list[str]] = []

    def _fake_run(script, **kwargs):
        captured_inputs.append(list(kwargs.get("inputs") or []))
        return {"id": "exp_fake", "status": "failed", "error": "stopped"}

    monkeypatch.setattr(svc, "run", _fake_run)
    (tmp_path / "nosettings" / "settings.json").write_text(
        json.dumps({"executor_socket": "/nonexistent.sock"})
    )
    lab = HostedLab(store, job, svc)
    lab.run("python script.py", outputs=[])
    assert captured_inputs == [["lab-request.json", "payload/script.py"]]

    # 2. dispatcher.tick() must suppress PermissionError on os.killpg without crashing tick
    disp = Dispatcher(store, {"max_active_jobs": 1}, standby_enabled=False)
    fake_id = SimpleNamespace(starttime=12345, model_dump=lambda mode="json": {"starttime": 12345})
    store.update(
        job["id"],
        pid=999999,
        process_identity=json.dumps({"starttime": 12345}),
        cancel_requested=1,
    )
    monkeypatch.setattr(
        "conjecture_solver.public.dispatcher.read_process_identity", lambda pid: fake_id
    )

    def _raise_perm(pgid, sig):
        raise PermissionError("not permitted")

    monkeypatch.setattr(os, "killpg", _raise_perm)
    disp.tick()  # Must not raise PermissionError!


def test_local_workspace_stop_survives_exited_process_and_concurrent_save_conflict(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from conjecture_solver.web._writing_api_documents import save_writing_file
    from conjecture_solver.web.application import WebApplicationError

    ws = Workspace(tmp_path / "ws")
    proj = ws.create({"name": "Stop & save test"})
    pid = proj["id"]
    pdir = ws.directory(pid)
    turn_dir = pdir / "turns" / "123456"
    turn_dir.mkdir(parents=True)
    (turn_dir / "process.json").write_text(json.dumps({"pid": 999998}))

    monkeypatch.setattr("conjecture_solver.web.workspace.alive", lambda rec: True)
    fake_os = SimpleNamespace(
        killpg=lambda pid, sig: (_ for _ in ()).throw(ProcessLookupError("already dead"))
    )
    monkeypatch.setattr("conjecture_solver.web.workspace_io.ws_os", lambda: fake_os)
    res = ws.stop(pid)
    assert res["message"] == "Stop requested"

    # Long filename (~240 bytes) save_writing_file must not fail with ENAMETOOLONG on temp file
    long_name = "a" * 235 + ".tex"
    saved = save_writing_file(ws, {"project_id": pid, "path": long_name, "content": "v1"})
    assert saved["path"] == long_name

    # Stale base_sha256 must raise 409 conflict
    with pytest.raises(WebApplicationError) as exc_info:
        save_writing_file(
            ws,
            {
                "project_id": pid,
                "path": long_name,
                "content": "v2",
                "base_sha256": "0" * 64,
            },
        )
    assert exc_info.value.status == 409


def test_multitenant_idor_isolation_across_all_hosted_endpoints(tmp_path: Path) -> None:
    """Adversarial cross-tenant matrix: User B cannot read/mutate/delete/stream User A data."""
    (tmp_path / "settings.json").write_text(json.dumps({"writing_enabled": True}))
    app = create_public_app(tmp_path, dispatch=False, secure_cookies=False)
    store: Store = app.state.store

    tok_a, vis_a = store.authorize_identity(None, 7001, "alice", "Alice")
    tok_b, vis_b = store.authorize_identity(None, 7002, "bob", "Bob")

    # User A creates project, files, snapshot, comment, and job
    proj_a = store.create_project(vis_a["id"], "Alice Secret Research")
    pid_a = proj_a["id"]
    files_a = tmp_path / "projects" / pid_a / "files"
    files_a.mkdir(parents=True, exist_ok=True)
    (files_a / "secret.tex").write_text(
        "\\documentclass{article}\\begin{document}ALICE\\end{document}"
    )
    job_a = store.enqueue(vis_a["id"], "interactive", "Alice confidential prompt", project=pid_a)
    jid_a = job_a["id"]

    with TestClient(app) as client_b:
        client_b.cookies.set("simjecture_visitor", tok_b)
        hdrs_b = _origin_headers(vis_b["csrf"])

        # Every GET on Alice's project/job/files/writing/SSE MUST fail (403/404)
        for url, params in [
            (f"/api/jobs/{jid_a}", None),
            (f"/api/jobs/{jid_a}/events", None),
            (f"/api/jobs/{jid_a}/artifacts", None),
            ("/api/snapshot", {"campaign": jid_a}),
            ("/api/artifact", {"campaign": jid_a, "path": "STUDY_LEDGER.md"}),
            ("/api/workspace/project", {"id": pid_a}),
            ("/api/workspace/project/stream", {"id": pid_a}),
            ("/api/workspace/file", {"id": pid_a, "path": "secret.tex"}),
            ("/api/workspace/file-content", {"id": pid_a, "path": "secret.tex"}),
            ("/api/workspace/study", {"id": jid_a}),
            ("/api/workspace/writing/workspace", {"project_id": pid_a}),
            ("/api/workspace/writing/file", {"project_id": pid_a, "path": "secret.tex"}),
            ("/api/workspace/writing/snapshots", {"project_id": pid_a}),
        ]:
            resp = client_b.get(url, params=params)
            assert resp.status_code in {403, 404}, f"IDOR GET leak on {url}: {resp.status_code}"
            assert "ALICE" not in resp.text

        # Every POST mutation on Alice's project/job/writing MUST fail (403/404)
        for url, body in [
            (f"/api/jobs/{jid_a}/cancel", {}),
            (f"/api/campaigns/{jid_a}/control/cancel", {}),
            ("/api/workspace/rename-conversation", {"project": pid_a, "name": "Pwned"}),
            ("/api/workspace/delete-project", {"project": pid_a, "confirm": pid_a}),
            ("/api/workspace/stop", {"project": pid_a}),
            ("/api/workspace/new-study", {"project": pid_a}),
            ("/api/workspace/upload", {"project": pid_a, "name": "evil.txt", "data": "aGk="}),
            (
                "/api/workspace/writing/file",
                {"project_id": pid_a, "path": "secret.tex", "content": "PWNED"},
            ),
            (
                "/api/workspace/writing/snapshot",
                {"project_id": pid_a, "name": "stolen"},
            ),
            (
                "/api/workspace/writing/comments",
                {"project_id": pid_a, "action": "import_text", "text": "hack"},
            ),
        ]:
            resp = client_b.post(url, json=body, headers=hdrs_b)
            assert resp.status_code in {403, 404}, f"IDOR POST leak on {url}: {resp.status_code}"

    # Verify Alice's file and project remain intact
    assert "ALICE" in (files_a / "secret.tex").read_text()
    assert store.project(pid_a, vis_a["id"])["name"] == "Alice Secret Research"


def test_security_cookie_flags_xff_spoofing_and_concurrent_sqlite_stress(tmp_path: Path) -> None:
    """Verify Secure/HttpOnly/SameSite cookie flags, XFF immunity, and concurrent SQLite writes."""
    (tmp_path / "settings.json").write_text(
        json.dumps({"public_origin": "https://simjecture.example", "daily_visitors": 2})
    )
    app = create_public_app(tmp_path, dispatch=False, secure_cookies=True)
    origin_hdrs = {
        "Origin": "https://simjecture.example",
        "Content-Type": "application/json",
    }
    with TestClient(app, base_url="https://simjecture.example") as client:
        # 1. Cookie flags must include HttpOnly, Secure, SameSite=strict
        r1 = client.post(
            "/api/session",
            json={},
            headers={**origin_hdrs, "X-Forwarded-For": "1.2.3.4"},
        )
        assert r1.status_code == 200
        set_cookie = r1.headers.get("set-cookie", "").lower()
        assert "httponly" in set_cookie
        assert "secure" in set_cookie
        assert "samesite=strict" in set_cookie

        # 2. Rotating X-Forwarded-For MUST NOT bypass daily_visitors IP rate limit!
        client.cookies.clear()
        r2 = client.post(
            "/api/session",
            json={},
            headers={**origin_hdrs, "X-Forwarded-For": "5.6.7.8"},
        )
        assert r2.status_code == 200
        client.cookies.clear()
        r3 = client.post(
            "/api/session",
            json={},
            headers={**origin_hdrs, "X-Forwarded-For": "9.10.11.12"},
        )
        assert r3.status_code == 429

        # 3. Direct non-loopback CF-IPCountry must NOT override default language
        from conjecture_solver.public.routes_static import default_language_for_request

        untrusted_req = SimpleNamespace(
            client=SimpleNamespace(host="198.51.100.25"),
            headers={"cf-ipcountry": "CN"},
        )
        assert default_language_for_request(untrusted_req) == "en"

    # 4. Concurrent multi-thread SQLite Store stress (zero lock errors / connection leaks)
    store = Store(tmp_path / "stress")
    _, vis = store.create_visitor("203.0.113.88")
    errors: list[Exception] = []

    def _worker(idx: int) -> None:
        try:
            p = store.create_project(vis["id"], f"Concurrent {idx}")
            store.project_header(p["id"], vis["id"])
            assert store.capacity_available() is True
        except Exception as exc:
            errors.append(exc)
        finally:
            store.close()

    threads = [threading.Thread(target=_worker, args=(i,)) for i in range(16)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=15)
    assert errors == []
    assert len(store.project_summaries(vis["id"])) == 16


def test_concurrent_local_writing_save_conflict_and_utf8_hosted_sim_viewer(
    tmp_path: Path,
) -> None:
    """Verify atomic 409 conflict on concurrent saves & UTF-8 split in showcase sim viewer."""
    from conjecture_solver.web._file_viewer_paths import MAX_INLINE_BYTES
    from conjecture_solver.web._writing_api_documents import save_writing_file
    from conjecture_solver.web.application import WebApplicationError

    # 1. Concurrent save_writing_file with same base_sha256: exactly 1 succeeds, 1 gets 409!
    ws = Workspace(tmp_path / "ws_conc")
    proj = ws.create({"name": "Conc Save"})
    pid = proj["id"]
    initial = save_writing_file(ws, {"project_id": pid, "path": "paper.tex", "content": "v0"})
    base_sha = initial["sha256"]
    barrier = threading.Barrier(2, timeout=5)
    outcomes: list[str] = []
    guard = threading.Lock()

    def _saver(label: str) -> None:
        barrier.wait()
        try:
            save_writing_file(
                ws,
                {
                    "project_id": pid,
                    "path": "paper.tex",
                    "content": f"content-{label}",
                    "base_sha256": base_sha,
                },
            )
            with guard:
                outcomes.append("ok")
        except WebApplicationError as err:
            with guard:
                outcomes.append(f"err:{err.status}")

    t1 = threading.Thread(target=_saver, args=("A",))
    t2 = threading.Thread(target=_saver, args=("B",))
    t1.start()
    t2.start()
    t1.join(timeout=10)
    t2.join(timeout=10)
    assert sorted(outcomes) == ["err:409", "ok"]

    # 2. Showcase simulation UTF-8 > 512 KiB multibyte split must render as text, not binary!
    pub_root = tmp_path / "pub_utf8"
    pub_root.mkdir(parents=True)
    (pub_root / "settings.json").write_text(json.dumps({"writing_enabled": True}))
    bundle = pub_root / "showcase" / "utf8-demo"
    (bundle / "files").mkdir(parents=True)
    (bundle / "simulations" / "sim-1").mkdir(parents=True)
    cjk_bytes = ("a" + "汉" * 175_000).encode("utf-8")
    assert len(cjk_bytes) > MAX_INLINE_BYTES
    (bundle / "simulations" / "sim-1" / "log.txt").write_bytes(cjk_bytes)
    (bundle / "project.json").write_text(json.dumps({"id": "showcase:utf8-demo", "name": "UTF8"}))
    (pub_root / "showcase" / "manifest.json").write_text(
        json.dumps({"showcases": [{"slug": "utf8-demo"}]})
    )
    app = create_public_app(pub_root, dispatch=False, secure_cookies=False)
    view = app.state.workspace.showcase.file_content(
        "showcase:utf8-demo", "log.txt", source="simulation", simulation="sim-1"
    )
    assert view["kind"] == "text"
    assert view["truncated"] is True
    assert "\ufffd" not in view["content"]
