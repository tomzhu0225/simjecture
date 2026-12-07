"""Regression tests for PR 1 shared web backend fast paths and socket hygiene."""

from __future__ import annotations

import json
import os
import threading
import time
from contextlib import closing, contextmanager
from http.client import HTTPConnection
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from conjecture_solver.llm_bench import leaderboard as lb_mod
from conjecture_solver.llm_bench import official as official_mod
from conjecture_solver.research_service import ResearchService, put
from conjecture_solver.web import activity as activity_mod
from conjecture_solver.web import routes_workspace
from conjecture_solver.web import workspace_benchmarks as wb_mod
from conjecture_solver.web.application import SimjectureWebApplication
from conjecture_solver.web.server import (
    SimjectureHTTPServer,
    SimjectureRequestHandler,
    create_server,
)
from conjecture_solver.web.workspace import Workspace


@contextmanager
def _serve(app: SimjectureWebApplication):
    server = create_server(app, port=0, background_maintenance=False)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_http_server_socket_hygiene_head_and_keepalive(tmp_path: Path) -> None:
    assert SimjectureHTTPServer.request_queue_size >= 128
    assert SimjectureRequestHandler.disable_nagle_algorithm is True
    assert SimjectureRequestHandler.timeout == 30

    app = SimjectureWebApplication(runs_root=tmp_path / "runs", scan_roots=(tmp_path,))
    with (
        _serve(app) as server,
        closing(HTTPConnection("127.0.0.1", server.server_port, timeout=10)) as conn,
    ):
        # HEAD on static asset & JSON endpoint returns 200 with Content-Length and empty body.
        conn.request("HEAD", "/assets/interface.css")
        head_resp = conn.getresponse()
        assert head_resp.status == 200
        head_len = int(head_resp.getheader("Content-Length") or "0")
        assert head_len > 0
        assert head_resp.getheader("Cache-Control") == "no-cache"
        assert head_resp.read() == b""

        conn.request("GET", "/assets/interface.css")
        get_resp = conn.getresponse()
        assert get_resp.status == 200
        assert len(get_resp.read()) == head_len

        conn.request("HEAD", "/api/workspace/bootstrap")
        api_head = conn.getresponse()
        assert api_head.status == 200
        assert int(api_head.getheader("Content-Length") or "0") > 0
        assert api_head.read() == b""

        # Ordinary 404 and 400 on GET keep the HTTP/1.1 connection alive (no Connection: close).
        sock_before = conn.sock
        conn.request("GET", "/assets/does-not-exist.js")
        resp_404 = conn.getresponse()
        assert resp_404.status == 404
        assert (resp_404.getheader("Connection") or "").lower() != "close"
        assert resp_404.read()

        conn.request("GET", "/api/workspace/study")
        resp_400 = conn.getresponse()
        assert resp_400.status == 400
        assert (resp_400.getheader("Connection") or "").lower() != "close"
        assert resp_400.read()

        # Reused socket still serves a 200 response cleanly.
        conn.request("GET", "/api/workspace/bootstrap")
        resp_ok = conn.getresponse()
        assert resp_ok.status == 200
        boot = json.loads(resp_ok.read())
        assert conn.sock is sock_before

        # Consumed-body POST 404 keeps keep-alive open; unauthorized POST 403 closes connection.
        payload = json.dumps({"x": 1}).encode("utf-8")
        conn.request(
            "POST",
            "/api/workspace/nonexistent-endpoint",
            body=payload,
            headers={
                "Content-Type": "application/json",
                "X-Simjecture-Token": boot["control_token"],
            },
        )
        post_404 = conn.getresponse()
        assert post_404.status == 404
        assert (post_404.getheader("Connection") or "").lower() != "close"
        assert post_404.read()
        assert conn.sock is sock_before

        conn.request(
            "POST",
            "/api/workspace/projects",
            body=payload,
            headers={"Content-Type": "application/json", "X-Simjecture-Token": "wrong"},
        )
        post_403 = conn.getresponse()
        assert post_403.status == 403
        assert (post_403.getheader("Connection") or "").lower() == "close"
        assert post_403.read()


def test_stream_study_pdf_page_does_not_hold_workspace_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import conjecture_solver.writing_engine as writing_engine

    base_dir = tmp_path / "study"
    state_root = tmp_path / "state"
    (base_dir / "research").mkdir(parents=True)
    (base_dir / "research" / "paper.pdf").write_bytes(b"%PDF-1.4\n%%EOF\n")
    rendered_png = state_root / "renders" / "abc123" / "page_001.png"
    rendered_png.parent.mkdir(parents=True)
    rendered_png.write_bytes(b"\x89PNG\r\n\x1a\n")

    lock_entered = False

    class ForbiddenWorkspace:
        @contextmanager
        def lock(self):
            nonlocal lock_entered
            lock_entered = True
            raise AssertionError("workspace.lock() must not be acquired during PDF rasterization")
            yield  # pragma: no cover

    def fake_get_rendered_pdf_page(*_args: Any, **_kwargs: Any) -> Path:
        return rendered_png

    monkeypatch.setattr(writing_engine, "get_rendered_pdf_page", fake_get_rendered_pdf_page)

    written: list[bytes] = []

    class DummyWFile:
        def write(self, data: bytes) -> int:
            written.append(bytes(data))
            return len(data)

    handler = object.__new__(SimjectureRequestHandler)
    handler.server = SimpleNamespace(verbose=False)  # type: ignore[assignment]
    handler.command = "GET"
    handler.requestline = "GET /api/workspace/writing/pdf-page HTTP/1.1"
    handler.request_version = "HTTP/1.1"
    handler.protocol_version = "HTTP/1.1"
    handler._headers_buffer = []
    handler.wfile = DummyWFile()  # type: ignore[assignment]
    handler.close_connection = False

    resolved = SimpleNamespace(base_dir=base_dir, state_root=state_root)
    handler._stream_study_pdf_page(
        ForbiddenWorkspace(), resolved, {"path": ["research/paper.pdf"], "page": ["1"]}
    )
    assert lock_entered is False
    assert b"\x89PNG\r\n\x1a\n" in b"".join(written)


def test_workspace_study_since_short_circuits_without_snapshot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = ResearchService.create(tmp_path / "study-fastpath", "Verify since short-circuit")
    app = SimjectureWebApplication(runs_root=tmp_path / "runs", scan_roots=(tmp_path,))
    token = app.registry.register(service.root)

    with (
        _serve(app) as server,
        httpx.Client(base_url=f"http://127.0.0.1:{server.server_port}", trust_env=False) as client,
    ):
        first = client.get("/api/workspace/study", params={"id": token})
        assert first.status_code == 200
        rev1 = first.json()["revision"]
        assert isinstance(rev1, str) and rev1

        def fail_snapshot(*_args: Any, **_kwargs: Any) -> Any:
            raise AssertionError("campaign_snapshot must not run on unchanged ?since= poll")

        def fail_status(*_args: Any, **_kwargs: Any) -> Any:
            raise AssertionError("study_status must not run on unchanged ?since= poll")

        with monkeypatch.context() as mp:
            mp.setattr(app, "campaign_snapshot", fail_snapshot)
            mp.setattr("conjecture_solver.study_status.study_status", fail_status)
            same = client.get("/api/workspace/study", params={"id": token, "since": rev1})
            assert same.status_code == 200
            assert same.json() == {"unchanged": True, "revision": rev1}

        # Mutating study state invalidates revision and triggers a fresh full snapshot.
        put(
            service.root / "experiments" / "exp_new.json",
            {"id": "exp_new", "status": "completed", "created_at": time.time()},
        )
        changed = client.get("/api/workspace/study", params={"id": token, "since": rev1})
        assert changed.status_code == 200
        body = changed.json()
        assert body.get("unchanged") is not True
        assert body["revision"] != rev1


def test_workspace_machine_probe_ttl_cache_and_monkeypatch_bypass(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import conjecture_solver.execution as execution_mod

    app = SimjectureWebApplication(runs_root=tmp_path / "runs", scan_roots=(tmp_path,))
    calls_a = 0
    calls_b = 0

    def probe_a(backend: str) -> dict[str, Any]:
        nonlocal calls_a
        calls_a += 1
        return {"backend": backend, "available": True, "probe": "a"}

    def probe_b(backend: str) -> dict[str, Any]:
        nonlocal calls_b
        calls_b += 1
        return {"backend": backend, "available": False, "probe": "b"}

    now = [1000.0]
    monkeypatch.setattr(routes_workspace.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(execution_mod, "probe_execution_backend", probe_a)

    with (
        _serve(app) as server,
        httpx.Client(base_url=f"http://127.0.0.1:{server.server_port}", trust_env=False) as client,
    ):
        assert client.get("/api/workspace/machine").json()["probe"] == "a"
        assert client.get("/api/workspace/machine").json()["probe"] == "a"
        assert calls_a == 1

        # Swapping probe function bypasses cache cleanly via function identity.
        monkeypatch.setattr(execution_mod, "probe_execution_backend", probe_b)
        assert client.get("/api/workspace/machine").json()["probe"] == "b"
        assert calls_b == 1

        # Advancing monotonic clock past TTL triggers a fresh probe.
        now[0] += routes_workspace._MACHINE_PROBE_TTL_SECONDS + 1.0
        assert client.get("/api/workspace/machine").json()["probe"] == "b"
        assert calls_b == 2


def test_published_reports_cache_isolates_mutations_and_invalidates_on_stat_change(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sample_path = tmp_path / "owned-sample.json"
    sample_path.write_text(
        json.dumps({"reports": [{"task": "csv-energy", "tag": "v1"}]}), encoding="utf-8"
    )
    monkeypatch.setattr(lb_mod, "PUBLISHED_RESULTS_PATH", sample_path)
    monkeypatch.setattr(lb_mod, "_PUBLISHED_CACHE", None)

    loads_calls = 0
    real_loads = json.loads

    def counting_loads(raw: str, *args: Any, **kwargs: Any) -> Any:
        nonlocal loads_calls
        loads_calls += 1
        return real_loads(raw, *args, **kwargs)

    monkeypatch.setattr(lb_mod.json, "loads", counting_loads)

    first = lb_mod.published_reports()
    assert first == [{"task": "csv-energy", "tag": "v1"}]
    assert loads_calls == 1

    # Caller mutating returned structure must never corrupt cached reports.
    first[0]["tag"] = "mutated-by-caller"
    first.append({"task": "injected"})

    second = lb_mod.published_reports()
    assert second == [{"task": "csv-energy", "tag": "v1"}]
    assert loads_calls == 1

    # Changing size invalidates the stat-keyed cache.
    sample_path.write_text(
        json.dumps({"reports": [{"task": "csv-energy", "tag": "v2-updated"}]}), encoding="utf-8"
    )
    third = lb_mod.published_reports()
    assert third == [{"task": "csv-energy", "tag": "v2-updated"}]
    assert loads_calls == 2

    # Same size with bumped mtime_ns also invalidates the cache.
    same_len_payload = json.dumps({"reports": [{"task": "csv-energy", "tag": "v3-updated"}]})
    sample_path.write_text(same_len_payload, encoding="utf-8")
    st = sample_path.stat()
    os.utime(sample_path, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000))
    fourth = lb_mod.published_reports()
    assert fourth == [{"task": "csv-energy", "tag": "v3-updated"}]
    assert loads_calls == 3


def test_benchmark_catalogue_caches_shipped_reports_and_official_dashboard(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = Workspace(tmp_path / ".workspace")
    ws.root.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(wb_mod, "_OFFICIAL_DASHBOARD_CACHE", None)
    monkeypatch.setattr(wb_mod, "_PUBLISHED_BUNDLE_CACHE", None)

    first = ws.benchmark_catalogue()
    assert first["official"] is not None
    assert first["published_trials"] > 0

    # Mutate returned official dashboard & leaderboard to verify caller isolation.
    first["official"]["edition"] = "tampered"
    first["grade_reports"].clear()

    # On repeated calls, neither official.json nor owned-2026-10-01.json should be re-parsed.
    def fail_json_loads(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("cached benchmarks must not re-parse shipped JSON files")

    with monkeypatch.context() as mp:
        mp.setattr(official_mod.json, "loads", fail_json_loads)
        mp.setattr(lb_mod.json, "loads", fail_json_loads)
        second = ws.benchmark_catalogue()

    assert second["official"]["edition"] == official_mod.EDITION
    assert len(second["grade_reports"]) == second["published_trials"]


def test_activity_bounded_text_tail_and_streaming_avoid_quadratic_churn(tmp_path: Path) -> None:
    tail = activity_mod._BoundedTextTail(16000)
    chunks = [f"[{i:05d}]" for i in range(6000)]
    started = time.perf_counter()
    for chunk in chunks:
        tail.append(chunk)
    rendered = tail.render()
    elapsed = time.perf_counter() - started
    expected = "".join(chunks)[-16000:]
    assert rendered == expected
    assert len(rendered) == 16000
    assert elapsed < 0.5

    # Verify streaming preview (16k cap) and Codex command outputDelta (24k cap) match exact tails.
    events: list[dict[str, Any]] = [
        {
            "method": "item/started",
            "params": {"item": {"id": "cmd-1", "type": "commandExecution", "command": "pytest"}},
        }
    ]
    expected_cmd_parts: list[str] = []
    for i in range(400):
        part = f"line-{i:04d}-" + ("x" * 70) + "\n"
        expected_cmd_parts.append(part)
        events.append(
            {
                "method": "item/commandExecution/outputDelta",
                "params": {"itemId": "cmd-1", "delta": part},
            }
        )
    expected_msg_parts: list[str] = []
    for i in range(400):
        part = f"tok-{i:04d}-" + ("y" * 50)
        expected_msg_parts.append(part)
        events.append({"method": "item/agentMessage/delta", "params": {"delta": part}})

    log = tmp_path / "stream.jsonl"
    log.write_text("\n".join(json.dumps(e) for e in events) + "\n", encoding="utf-8")
    act, cmds = activity_mod.native_activity(log, "turn-1", True)
    assert act is not None
    assert act["preview"] == "".join(expected_msg_parts)[-16000:]
    assert len(cmds) == 1
    assert cmds[0]["output"] == "".join(expected_cmd_parts)[-24000:]


def test_activity_read_events_and_native_activity_stat_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    log = tmp_path / "turn-events.jsonl"
    initial = [
        {"event": "init"},
        {
            "event": "step_update",
            "step_update": {"step_type": "agent_response", "state": "RUNNING", "text_delta": "Hi"},
        },
    ]
    log.write_text("\n".join(json.dumps(e) for e in initial) + "\n", encoding="utf-8")

    # Prime both read_events and native_activity caches.
    ev1 = activity_mod.read_events(log)
    assert len(ev1) == 2
    act1, cmds1 = activity_mod.native_activity(log, "t1", True)
    assert act1 is not None and act1["preview"] == "Hi"
    assert cmds1 == []

    # Mutate returned structures (like workspace_turns.py popping "preview") and ensure isolation.
    ev1[0]["event"] = "mutated"
    act1.pop("preview")

    loads_calls = 0
    real_loads = json.loads

    def counting_loads(raw: str, *args: Any, **kwargs: Any) -> Any:
        nonlocal loads_calls
        loads_calls += 1
        return real_loads(raw, *args, **kwargs)

    monkeypatch.setattr(activity_mod.json, "loads", counting_loads)

    # Unchanged file hits both caches with zero JSONL re-parsing!
    ev2 = activity_mod.read_events(log)
    act2, cmds2 = activity_mod.native_activity(log, "t1", True)
    assert loads_calls == 0
    assert ev2[0]["event"] == "init"
    assert act2 is not None and act2["preview"] == "Hi"
    assert cmds2 == []

    # Appending a new event changes size/mtime_ns and invalidates both caches cleanly.
    with log.open("a", encoding="utf-8") as stream:
        stream.write(
            json.dumps(
                {
                    "event": "step_update",
                    "step_update": {
                        "step_type": "agent_response",
                        "state": "RUNNING",
                        "text_delta": " there!",
                    },
                }
            )
            + "\n"
        )
    act3, _ = activity_mod.native_activity(log, "t1", True)
    assert loads_calls > 0
    assert act3 is not None and act3["preview"] == "Hi there!"
