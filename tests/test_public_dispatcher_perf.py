"""Tests for instant dispatch wakeup, split slots, standby workers, and SSE streaming."""

from __future__ import annotations

import asyncio
import io
import json
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

import httpx
import pytest

pytest.importorskip("fastapi")
from fastapi.testclient import TestClient

from conjecture_solver.mvp_launch import read_process_identity
from conjecture_solver.public.dispatcher import Dispatcher
from conjecture_solver.public.server import create_app
from conjecture_solver.public.store import LimitReached, Store


def _session(client: TestClient) -> dict[str, str]:
    response = client.post("/api/session", json={}, headers={"Origin": "http://testserver"})
    assert response.status_code == 200
    headers = {"Origin": "http://testserver", "X-CSRF-Token": response.json()["csrf_token"]}
    client.headers.update(headers)
    return headers


def _enable_provider(root: Path) -> None:
    (root / "provider.json").write_text(
        json.dumps(
            {
                "base_url": "https://provider.example/v1",
                "api_key": "test-key",
                "model": "test-model",
                "public_enabled": True,
            }
        )
    )


class _DummyChild:
    """Minimal fake Popen process for deterministic dispatcher unit tests."""

    def __init__(self, pid: int, *, stdout: Any = None, stdin: Any = None) -> None:
        self.pid = pid
        self.stdout = stdout
        self.stdin = stdin
        self.stderr = io.BytesIO(b"")
        self._returncode: int | None = None
        self.killed = False
        self.terminated = False

    def poll(self) -> int | None:
        return self._returncode

    def wait(self, timeout: float | None = None) -> int:
        del timeout
        if self._returncode is None:
            self._returncode = 0
        return self._returncode

    def terminate(self) -> None:
        self.terminated = True
        self._returncode = -15

    def kill(self) -> None:
        self.killed = True
        self._returncode = -9


def test_instant_dispatch_wakeup_for_workspace_message_and_jobs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _enable_provider(tmp_path)
    (tmp_path / "settings.json").write_text(json.dumps({"standby_workers": 0}))
    app = create_app(tmp_path, dispatch=True, secure_cookies=False)
    app.state.store.create_visitor("127.0.0.1")

    initial_tick_done = threading.Event()
    spawned: list[str] = []
    spawn_events: dict[str, threading.Event] = {}
    orig_tick = app.state.dispatcher.tick

    def wrapped_tick() -> None:
        orig_tick()
        initial_tick_done.set()

    def fake_spawn(job: dict[str, Any]) -> Any:
        child = _DummyChild(500000 + len(spawned))
        spawned.append(job["id"])
        ev = spawn_events.setdefault(job["id"], threading.Event())
        ev.set()
        return child

    monkeypatch.setattr(app.state.dispatcher, "tick", wrapped_tick)
    monkeypatch.setattr(app.state.dispatcher, "spawn", fake_spawn)

    with TestClient(app) as client:
        assert initial_tick_done.wait(timeout=2.0)
        # Ensure the poll loop is parked inside wake_event.wait(timeout=1.0).
        time.sleep(0.05)

        _session(client)
        proj = client.post("/api/workspace/projects", json={"name": "Wake Test"}).json()

        t0 = time.monotonic()
        msg_resp = client.post(
            "/api/workspace/message",
            json={"project": proj["id"], "message": "Check instant wakeup latency"},
        )
        assert msg_resp.status_code == 200
        job_id_1 = msg_resp.json()["id"]
        ev1 = spawn_events.setdefault(job_id_1, threading.Event())
        if job_id_1 in spawned:
            ev1.set()
        assert ev1.wait(timeout=0.5)
        latency_msg = time.monotonic() - t0
        assert latency_msg < 0.15, f"workspace/message dispatch took {latency_msg:.3f}s"

        # Finish first job so same visitor can submit /api/jobs, then test /api/jobs wakeup.
        app.state.store.update(job_id_1, status="completed", finished=time.time())
        time.sleep(0.05)

        t1 = time.monotonic()
        job_resp = client.post("/api/jobs", json={"mode": "reproduce"})
        assert job_resp.status_code == 202
        job_id_2 = job_resp.json()["id"]
        ev2 = spawn_events.setdefault(job_id_2, threading.Event())
        if job_id_2 in spawned:
            ev2.set()
        assert ev2.wait(timeout=0.5)
        latency_job = time.monotonic() - t1
        assert latency_job < 0.15, f"/api/jobs dispatch took {latency_job:.3f}s"


def test_single_tick_fills_all_slots_and_interactive_not_starved_by_research(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = Store(tmp_path)
    (tmp_path / "settings.json").write_text(
        json.dumps(
            {
                "max_active_jobs": 2,
                "max_active_research": 2,
                "max_active_interactive": 2,
                "standby_workers": 0,
            }
        )
    )
    spawned: list[dict[str, Any]] = []

    def fake_spawn(self: Dispatcher, job: dict[str, Any]) -> Any:
        spawned.append(job)
        return _DummyChild(600000 + len(spawned))

    monkeypatch.setattr(Dispatcher, "spawn", fake_spawn)
    dispatcher = Dispatcher(store, {})
    try:
        research_ids: list[str] = []
        interactive_ids: list[str] = []
        for idx in range(3):
            _, v = store.create_visitor(f"10.1.0.{idx}")
            j = store.enqueue(v["id"], "research", f"Long autonomous study {idx} hypothesis")
            research_ids.append(j["id"])
        for idx in range(3):
            _, v = store.create_visitor(f"10.2.0.{idx}")
            j = store.enqueue(v["id"], "interactive", f"Interactive chat turn {idx}")
            interactive_ids.append(j["id"])

        # One single tick must claim & launch all 4 open slots (2 interactive + 2 research).
        dispatcher.tick()
        assert len(spawned) == 4
        claimed_modes = [j["mode"] for j in spawned]
        assert claimed_modes.count("interactive") == 2
        assert claimed_modes.count("research") == 2
        # 3rd research & 3rd interactive remain queued.
        assert store.job(research_ids[2])["status"] == "queued"
        assert store.job(interactive_ids[2])["status"] == "queued"

        # Complete 1 interactive turn while BOTH research studies are still running:
        # the 3rd interactive chat turn must be admitted immediately (zero starvation!),
        # while the 3rd research study stays queued behind the 2 running studies.
        store.update(interactive_ids[0], status="completed", finished=time.time())
        dispatcher.tick()
        assert store.job(interactive_ids[2])["status"] == "running"
        assert store.job(research_ids[2])["status"] == "queued"

        # Live settings.json reload (mtime-cached): raising research cap admits 3rd study.
        reads = 0
        orig_read_text = Path.read_text
        settings_path = tmp_path / "settings.json"

        def counting_read_text(self: Path, *args: Any, **kwargs: Any) -> str:
            nonlocal reads
            if self == settings_path:
                reads += 1
            return orig_read_text(self, *args, **kwargs)

        monkeypatch.setattr(Path, "read_text", counting_read_text)
        dispatcher.tick()
        dispatcher.tick()
        assert reads == 0  # Unchanged settings.json must not be re-read.

        settings_path.write_text(
            json.dumps(
                {
                    "max_active_jobs": 2,
                    "max_active_research": 3,
                    "max_active_interactive": 2,
                    "standby_workers": 0,
                }
            )
        )
        dispatcher.tick()
        assert 1 <= reads <= 2
        assert store.job(research_ids[2])["status"] == "running"
    finally:
        dispatcher.close()
        store.close()


class _PipeBuffer:
    """Thread-safe byte stream for simulating standby worker stdin/stdout pipes."""

    def __init__(self) -> None:
        self.written = bytearray()
        self.closed = False

    def write(self, data: bytes) -> int:
        if self.closed:
            raise ValueError("I/O operation on closed file.")
        self.written.extend(data)
        return len(data)

    def flush(self) -> None:
        return None

    def close(self) -> None:
        self.closed = True


def test_standby_worker_handoff_replenishment_fallback_and_shutdown(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = Store(tmp_path)
    standby_procs: list[tuple[list[str], _DummyChild, _PipeBuffer]] = []
    cold_cmds: list[list[str]] = []
    emit_ready = [True]

    def fake_popen(cmd: list[str], **kwargs: Any) -> Any:
        del kwargs
        if "--standby" in cmd:
            stdin = _PipeBuffer()
            if emit_ready[0]:
                stdout: Any = io.BytesIO(b'{"ready": true}\n')
            else:
                # Never emits ready -> simulates unready/warming standby worker.
                blocker = threading.Event()

                class _BlockingOut:
                    def readline(self) -> bytes:
                        blocker.wait(timeout=0.5)
                        return b""

                    def read(self, n: int = -1) -> bytes:
                        del n
                        return b""

                    def close(self) -> None:
                        blocker.set()

                stdout = _BlockingOut()
            child = _DummyChild(700000 + len(standby_procs), stdout=stdout, stdin=stdin)
            standby_procs.append((list(cmd), child, stdin))
            return child
        cold_cmds.append(list(cmd))
        return _DummyChild(710000 + len(cold_cmds))

    monkeypatch.setattr(subprocess, "Popen", fake_popen)
    dispatcher = Dispatcher(store, {"standby_workers": 1})
    try:
        # Idle tick pre-warms 1 standby worker.
        dispatcher.tick()
        assert len(standby_procs) == 1
        assert "--standby" in standby_procs[0][0]
        assert str(store.root) in standby_procs[0][0]
        assert dispatcher._standby[0].ready.wait(timeout=2.0)

        # Enqueue job -> hands off to the warm standby worker & immediately replenishes.
        _, v1 = store.create_visitor("10.3.0.1")
        j1 = store.enqueue(v1["id"], "interactive", "Warm handoff question")
        dispatcher.tick()
        assert cold_cmds == []
        handoff_payload = json.loads(standby_procs[0][2].written.decode("utf-8"))
        assert handoff_payload == {"job_id": j1["id"]}
        assert standby_procs[0][2].closed is True
        assert len(standby_procs) == 2  # Replenished immediately!
        assert store.job(j1["id"])["pid"] == standby_procs[0][1].pid

        # Clean shutdown closes idle standby stdin and clears pool.
        dispatcher.close()
        assert standby_procs[1][2].closed is True
        assert dispatcher._standby == []
    finally:
        dispatcher.close()

    # Unready standby pool must fall back seamlessly to cold --job Popen.
    emit_ready[0] = False
    cold_cmds.clear()
    standby_procs.clear()
    dispatcher2 = Dispatcher(store, {"standby_workers": 1})
    try:
        dispatcher2.tick()
        assert len(standby_procs) == 1
        _, v2 = store.create_visitor("10.3.0.2")
        j2 = store.enqueue(v2["id"], "interactive", "Fallback when standby unready")
        dispatcher2.tick()
        assert len(cold_cmds) == 1
        assert "--job" in cold_cmds[0] and j2["id"] in cold_cmds[0]
    finally:
        dispatcher2.close()
        store.close()


def test_dispatcher_stopping_cleanup_and_kills_child_when_store_update_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = Store(tmp_path)
    app_no_dispatch = create_app(tmp_path, dispatch=False, secure_cookies=False)
    assert app_no_dispatch.state.dispatcher._standby_target({}) == 0

    # 1. stopping[pid] cleanup when a running child exits AND for adopted stale PIDs.
    _, v1 = store.create_visitor("10.4.0.1")
    j1 = store.enqueue(v1["id"], "interactive", "Stop cleanup test")
    store.claim()
    proc = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(30)"],
        start_new_session=True,
    )
    dispatcher = Dispatcher(store, {"standby_workers": 0})
    try:
        identity = read_process_identity(proc.pid)
        assert identity is not None
        store.update(j1["id"], pid=proc.pid, process_identity=identity.model_dump_json())
        dispatcher.children[proc.pid] = proc
        dispatcher.stopping[99999999] = time.time() - 100.0  # Stale adopted PID.
        store.cancel(j1["id"], v1["id"])
        dispatcher.tick()
        assert proc.pid in dispatcher.stopping
        assert 99999999 not in dispatcher.stopping

        proc.wait(timeout=5.0)
        dispatcher.tick()
        assert proc.pid not in dispatcher.children
        assert proc.pid not in dispatcher.stopping
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5.0)
        dispatcher.close()

    # 2. If store.update() raises after Popen(), the spawned child must be killed immediately.
    _, v2 = store.create_visitor("10.4.0.2")
    j2 = store.enqueue(v2["id"], "interactive", "Update failure kills child")
    spawned_real: list[subprocess.Popen[Any]] = []
    real_popen = subprocess.Popen

    def spawn_sleeper(job: dict[str, Any]) -> subprocess.Popen[Any]:
        del job
        p = real_popen(
            [sys.executable, "-c", "import time; time.sleep(30)"],
            start_new_session=True,
        )
        spawned_real.append(p)
        return p

    orig_update = store.update

    def failing_update(identifier: str, **fields: Any) -> bool:
        if "pid" in fields:
            raise RuntimeError("simulated sqlite failure after Popen")
        return orig_update(identifier, **fields)

    dispatcher2 = Dispatcher(store, {"standby_workers": 0})
    monkeypatch.setattr(dispatcher2, "spawn", spawn_sleeper)
    monkeypatch.setattr(store, "update", failing_update)
    try:
        dispatcher2.tick()
        assert len(spawned_real) == 1
        assert spawned_real[0].poll() is not None
        assert spawned_real[0].pid not in dispatcher2.children
        assert store.job(j2["id"])["status"] == "failed"
    finally:
        for p in spawned_real:
            if p.poll() is None:
                p.kill()
                p.wait(timeout=5.0)
        dispatcher2.close()
        store.close()


def test_failed_requests_excluded_from_per_job_quota(tmp_path: Path) -> None:
    store = Store(tmp_path)
    try:
        _, visitor = store.create_visitor("10.5.0.1")
        job = store.enqueue(visitor["id"], "research", "Transient failure quota check")
        store.claim()

        # 3 failed upstream provider attempts must NOT burn per_job=2 budget.
        for _ in range(3):
            req = store.reserve_request(job["id"], "researcher", per_job=2, daily=20, rpm=20)
            store.finish_request(req, status="failed", http_status=503)

        # Two real successful requests still fit inside per_job=2.
        for _ in range(2):
            req = store.reserve_request(job["id"], "researcher", per_job=2, daily=20, rpm=20)
            store.finish_request(req, status="succeeded", input_tokens=10, output_tokens=5)

        # Third real request now exceeds per_job=2.
        with pytest.raises(LimitReached, match="Model budget reached"):
            store.reserve_request(job["id"], "researcher", per_job=2, daily=20, rpm=20)
    finally:
        store.close()


def test_sse_project_stream_updates_keepalive_done_ownership_and_no_gzip(tmp_path: Path) -> None:
    _enable_provider(tmp_path)
    app = create_app(tmp_path, dispatch=False, secure_cookies=False)
    app.state.sse_poll_interval = 0.03
    app.state.sse_keepalive_interval = 0.08

    async def exercise() -> None:
        transport = httpx.ASGITransport(app=app)
        async with (
            httpx.AsyncClient(transport=transport, base_url="http://testserver") as c1,
            httpx.AsyncClient(transport=transport, base_url="http://testserver") as c2,
        ):
            # Unauthenticated -> 401.
            unauth = await c1.get("/api/workspace/project/stream?id=missing")
            assert unauth.status_code == 401

            # Create two distinct visitors.
            s1 = await c1.post("/api/session", json={}, headers={"Origin": "http://testserver"})
            h1 = {"Origin": "http://testserver", "X-CSRF-Token": s1.json()["csrf_token"]}
            s2 = await c2.post("/api/session", json={}, headers={"Origin": "http://testserver"})
            assert s1.status_code == 200 and s2.status_code == 200

            proj = (
                await c1.post("/api/workspace/projects", json={"name": "SSE Live"}, headers=h1)
            ).json()

            # Ownership check: other visitor gets 404.
            forbidden = await c2.get(f"/api/workspace/project/stream?id={proj['id']}")
            assert forbidden.status_code == 404

            # Start a running job in the project.
            msg = await c1.post(
                "/api/workspace/message",
                json={"project": proj["id"], "message": "Stream live preview"},
                headers=h1,
            )
            assert msg.status_code == 200
            job_id = msg.json()["id"]
            app.state.store.claim()

            # Stream with Accept-Encoding: gzip and >600 byte preview payload to prove NO gzip wrap!
            big_preview = "Streaming physics token " * 40
            assert len(big_preview) > 600
            events: list[tuple[str, dict[str, Any] | None]] = []
            keepalives = 0

            async def drive_updates() -> None:
                await asyncio.sleep(0.06)
                app.state.store.event(job_id, "preview", {"text": big_preview})
                # Stay quiet longer than sse_keepalive_interval so a keepalive comment is emitted.
                await asyncio.sleep(0.16)
                app.state.store.update(
                    job_id, status="completed", finished=time.time(), summary="Final answer"
                )

            driver = asyncio.create_task(drive_updates())
            try:
                async with c1.stream(
                    "GET",
                    f"/api/workspace/project/stream?id={proj['id']}",
                    headers={"Accept-Encoding": "gzip"},
                ) as resp:
                    assert resp.status_code == 200
                    assert resp.headers["content-type"].startswith("text/event-stream")
                    assert resp.headers["cache-control"] == "no-store"
                    assert resp.headers["x-accel-buffering"] == "no"
                    assert resp.headers.get("content-encoding") is None
                    assert resp.headers["x-content-type-options"] == "nosniff"

                    current_event = "message"
                    async for line in resp.aiter_lines():
                        if line.startswith(": keepalive"):
                            keepalives += 1
                        elif line.startswith("event:"):
                            current_event = line.split(":", 1)[1].strip()
                        elif line.startswith("data:"):
                            payload = json.loads(line.split(":", 1)[1].strip())
                            events.append((current_event, payload))
                            current_event = "message"
            finally:
                await driver

            update_events = [p for name, p in events if name == "update" and p is not None]
            done_events = [p for name, p in events if name == "done" and p is not None]
            assert len(update_events) >= 2
            assert update_events[0]["running"] is True
            assert any(p.get("preview") == big_preview for p in update_events)
            assert keepalives >= 1
            assert len(done_events) == 1
            assert done_events[0]["running"] is False
            assert done_events[0]["project_id"] == proj["id"]

            # Connecting after job already finished emits immediate event: done.
            done_only = await c1.get(
                f"/api/workspace/project/stream?id={proj['id']}",
                headers={"Accept-Encoding": "gzip"},
            )
            assert done_only.status_code == 200
            assert done_only.headers.get("content-encoding") is None
            assert "event: done\n" in done_only.text

    asyncio.run(exercise())


def test_monkeypatched_popen_without_standby_setting_uses_cold_spawn_directly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = Store(tmp_path)
    cmds: list[list[str]] = []

    def fake_popen(cmd: list[str], **kwargs: Any) -> Any:
        del kwargs
        cmds.append(list(cmd))
        return _DummyChild(720000 + len(cmds))

    monkeypatch.setattr(subprocess, "Popen", fake_popen)
    # Even with standby_enabled=True (as in create_app(dispatch=True)), monkeypatched Popen
    # without explicit standby_workers must fall back directly to cold --job spawn.
    dispatcher = Dispatcher(store, {}, standby_enabled=True)
    try:
        _, visitor = store.create_visitor("10.6.0.1")
        job = store.enqueue(visitor["id"], "interactive", "Direct cold fallback")
        dispatcher.tick()
        assert len(cmds) == 1
        assert "--standby" not in cmds[0]
        assert "--job" in cmds[0] and job["id"] in cmds[0]
    finally:
        dispatcher.close()
        store.close()


def test_real_standby_worker_boots_signals_ready_and_exits_cleanly_on_close(tmp_path: Path) -> None:
    store = Store(tmp_path)
    dispatcher = Dispatcher(store, {"standby_workers": 1})
    try:
        dispatcher.tick()
        assert len(dispatcher._standby) == 1
        entry = dispatcher._standby[0]
        assert entry.ready.wait(timeout=10.0), "real worker --standby did not signal ready"
        proc = entry.proc
        assert proc.poll() is None

        dispatcher.close()
        assert dispatcher._standby == []
        assert proc.wait(timeout=5.0) == 0
    finally:
        dispatcher.close()
        store.close()
