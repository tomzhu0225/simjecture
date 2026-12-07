"""Unit tests for WorkspaceSessionPool lifecycle, LRU, TTL, turns, stop, and fallback."""

from __future__ import annotations

import json
import os
import stat
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

import conjecture_solver.session_pool as session_pool_pkg
from conjecture_solver.session_pool import (
    BoolCheck,
    EventSink,
    LineSink,
    PersistentFallbackError,
    SessionKey,
    SessionTransport,
    SteeringConsumer,
    TurnRequest,
    TurnResult,
    WorkspaceSessionPool,
)


class FakeClock:
    def __init__(self, start: float = 1000.0) -> None:
        self._lock = threading.Lock()
        self._now = start

    def __call__(self) -> float:
        with self._lock:
            return self._now

    def advance(self, seconds: float) -> float:
        with self._lock:
            self._now += seconds
            return self._now


class FakeTransport:
    """Configurable in-memory SessionTransport test double."""

    def __init__(
        self,
        key: SessionKey,
        *,
        pid: int | None = None,
        warm_cursor: str | None = "cursor-1",
        warm_error: Exception | None = None,
        warm_gate: threading.Event | None = None,
        turn_fn: Callable[..., TurnResult] | None = None,
    ) -> None:
        self.key = key
        self.backend = key.backend
        self._pid = pid if pid is not None else os.getpid()
        self._cursor: str | None = None
        self._warm_cursor = warm_cursor
        self._warm_error = warm_error
        self._warm_gate = warm_gate
        self._turn_fn = turn_fn
        self.alive = True
        self.warm_calls = 0
        self.turn_calls = 0
        self.interrupt_calls = 0
        self.close_calls = 0
        self.warm_started = threading.Event()
        self.warm_finished = threading.Event()
        self.closed_event = threading.Event()

    @property
    def pid(self) -> int | None:
        return self._pid

    @property
    def cursor(self) -> str | None:
        return self._cursor

    def is_alive(self) -> bool:
        return self.alive

    def warm(self) -> str | None:
        self.warm_calls += 1
        self.warm_started.set()
        if self._warm_gate is not None:
            self._warm_gate.wait(timeout=5.0)
        try:
            if self._warm_error is not None:
                raise self._warm_error
            self._cursor = self._warm_cursor
            return self._cursor
        finally:
            self.warm_finished.set()

    def run_turn(
        self,
        request: TurnRequest,
        *,
        emit_event_fn: EventSink,
        emit_native_line: LineSink,
        steering_requested: BoolCheck,
        consume_steering: SteeringConsumer,
        stop_requested: BoolCheck,
    ) -> TurnResult:
        self.turn_calls += 1
        if self._turn_fn is not None:
            return self._turn_fn(
                self,
                request,
                emit_event_fn=emit_event_fn,
                emit_native_line=emit_native_line,
                steering_requested=steering_requested,
                consume_steering=consume_steering,
                stop_requested=stop_requested,
            )
        emit_event_fn({"type": "activity", "state": "thinking", "label": "Thinking"})
        emit_native_line(json.dumps({"event": "step_update", "turn": self.turn_calls}))
        return TurnResult(answer=f"reply-{self.turn_calls}", cursor=self._cursor or "cursor-1")

    def interrupt(self) -> None:
        self.interrupt_calls += 1

    def close(self) -> None:
        self.close_calls += 1
        self.alive = False
        self.closed_event.set()


class FakeWorkspace:
    """Minimal Workspace double recording post-turn hooks and brief saves."""

    def __init__(self, root: Path, pool: WorkspaceSessionPool | None = None) -> None:
        self.root = root
        self.projects_root = root.parent / "projects"
        self.pool = pool
        self.written_conversations: list[str] = []
        self.dispatched_steering: list[str] = []
        self.dispatch_observations: list[tuple[bool, bool]] = []
        self.saved_briefs: list[tuple[str, dict[str, Any]]] = []
        self.conv_done = threading.Event()
        self.dispatch_done = threading.Event()

    def ensure_project(self, project_id: str) -> Path:
        project_dir = self.projects_root / project_id
        (project_dir / "files").mkdir(parents=True, exist_ok=True)
        (project_dir / "turns").mkdir(parents=True, exist_ok=True)
        (project_dir / "project.json").write_text(
            json.dumps({"id": project_id, "name": project_id}), encoding="utf-8"
        )
        return project_dir

    def directory(self, project_id: str) -> Path:
        return self.projects_root / project_id

    def save_brief(self, project_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        self.saved_briefs.append((project_id, payload))
        return payload

    def write_conversation(self, project_id: str) -> None:
        self.written_conversations.append(project_id)
        self.conv_done.set()

    def dispatch_queued_steering(self, project_id: str) -> None:
        project_dir = self.directory(project_id)
        turns = sorted((project_dir / "turns").iterdir())
        completed = False
        if turns and (turns[-1] / "process.json").is_file():
            completed = bool(json.loads((turns[-1] / "process.json").read_text()).get("completed"))
        busy = self.pool.is_busy(self.root, project_id) if self.pool is not None else False
        self.dispatch_observations.append((completed, busy))
        self.dispatched_steering.append(project_id)
        self.dispatch_done.set()


def _make_key(
    ws_root: Path,
    project_id: str,
    *,
    backend: str = "agy",
    model: str = "gemini-3-pro",
    route: str = "route-1",
    cwd: Path | None = None,
) -> SessionKey:
    return SessionKey(
        workspace_root=str(ws_root.resolve()),
        project_id=project_id,
        route=route,
        backend=backend,
        model=model,
        reasoning_effort="high",
        cwd=str((cwd or ws_root).resolve()),
    )


def _make_request(
    workspace: FakeWorkspace,
    project_id: str,
    turn_name: str,
    *,
    backend: str = "agy",
    model: str = "gemini-3-pro",
    is_side_chat: bool = False,
    is_resumed: bool = False,
    api_key: str = "",
) -> TurnRequest:
    project_dir = workspace.ensure_project(project_id)
    turn_dir = project_dir / "turns" / turn_name
    turn_dir.mkdir(parents=True, exist_ok=True)
    prompt_file = turn_dir / "prompt.txt"
    prompt_file.write_text("hello", encoding="utf-8")
    config: dict[str, Any] = {"backend": backend, "model": model}
    if api_key:
        config["api_key"] = api_key
    return TurnRequest(
        turn_dir=turn_dir,
        prompt="hello",
        prompt_file=prompt_file,
        events_path=turn_dir / "events.jsonl",
        native_log_path=turn_dir / "cli" / "turn" / "response.json",
        config=config,
        cwd=project_dir / "files",
        extra_dirs=(),
        workspace_root=workspace.root,
        project_id=project_id,
        is_side_chat=is_side_chat,
        is_resumed_session=is_resumed,
    )


def _wait_ready(pool: WorkspaceSessionPool, project_id: str, timeout: float = 5.0) -> None:
    deadline = threading.Event()
    for _ in range(int(timeout / 0.01)):
        sessions = pool.status()["sessions"]
        for item in sessions:
            if item["project_id"] == project_id and item["state"] == "ready":
                return
        deadline.wait(0.01)
    raise AssertionError(f"Session {project_id!r} did not reach ready state: {pool.status()}")


def test_session_pool_package_exports(tmp_path: Path) -> None:
    expected = {
        "BoolCheck",
        "EventSink",
        "LineSink",
        "PersistentFallbackError",
        "SessionKey",
        "SessionTransport",
        "SteeringConsumer",
        "TurnRequest",
        "TurnResult",
        "WorkspaceSessionPool",
    }
    assert expected.issubset(set(session_pool_pkg.__all__))
    transport: SessionTransport = FakeTransport(_make_key(tmp_path / "ws", "p"))
    assert transport.backend == "agy"


def test_prewarm_skips_side_chat_deduplicates_concurrent_and_handles_closed(
    tmp_path: Path,
) -> None:
    ws_root = tmp_path / "ws"
    gate = threading.Event()
    created: list[FakeTransport] = []

    def factory(key: SessionKey, _cfg: dict[str, Any], _cur: str | None) -> SessionTransport:
        tr = FakeTransport(key, warm_gate=gate)
        created.append(tr)
        return tr

    pool = WorkspaceSessionPool(reaper_interval_seconds=0, transport_factory=factory)
    try:
        key = _make_key(ws_root, "proj-1")
        assert pool.prewarm(ws_root, "proj-1", key=key, config={}, is_side_chat=True) == {
            "status": "skipped",
            "reason": "side_chat",
        }
        assert len(created) == 0

        r1 = pool.prewarm(ws_root, "proj-1", key=key, config={"backend": "agy"})
        assert created[0].warm_started.wait(timeout=3.0)
        r2 = pool.prewarm(ws_root, "proj-1", key=key, config={"backend": "agy"})
        assert r1 == {"status": "warming", "backend": "agy"}
        assert r2 == {"status": "warming", "backend": "agy"}
        assert len(created) == 1

        gate.set()
        _wait_ready(pool, "proj-1")
        r3 = pool.prewarm(ws_root, "proj-1", key=key, config={"backend": "agy"})
        assert r3 == {"status": "ready", "backend": "agy"}
        assert created[0].warm_calls == 1
    finally:
        pool.shutdown()

    assert pool.prewarm(ws_root, "proj-1", key=_make_key(ws_root, "proj-1"), config={}) == {
        "status": "skipped",
        "reason": "closed",
    }


def test_prewarm_failure_and_key_change_invalidation(tmp_path: Path) -> None:
    ws_root = tmp_path / "ws"
    workspace = FakeWorkspace(ws_root)
    created: list[FakeTransport] = []
    block_turn = threading.Event()
    turn_entered = threading.Event()

    def slow_turn(tr: FakeTransport, _req: TurnRequest, **_kw: Any) -> TurnResult:
        turn_entered.set()
        block_turn.wait(timeout=5.0)
        return TurnResult(answer="done", cursor="c-new")

    def factory(key: SessionKey, _cfg: dict[str, Any], _cur: str | None) -> SessionTransport:
        if key.model == "bad-model":
            tr = FakeTransport(key, warm_error=PersistentFallbackError("unsupported"))
        elif key.model == "busy-model":
            tr = FakeTransport(key, turn_fn=slow_turn)
        else:
            tr = FakeTransport(key)
        created.append(tr)
        return tr

    pool = WorkspaceSessionPool(reaper_interval_seconds=0, transport_factory=factory)
    try:
        # Warm failure removes entry cleanly and closes transport.
        bad_key = _make_key(ws_root, "proj-1", model="bad-model")
        assert pool.prewarm(ws_root, "proj-1", key=bad_key, config={})["status"] == "warming"
        assert created[0].closed_event.wait(timeout=3.0)
        assert pool.status()["count"] == 0

        # Key change replaces idle entry and closes previous transport.
        key_a = _make_key(ws_root, "proj-1", model="model-a")
        pool.prewarm(ws_root, "proj-1", key=key_a, config={})
        _wait_ready(pool, "proj-1")
        tr_a = created[-1]

        key_b = _make_key(ws_root, "proj-1", model="busy-model")
        pool.prewarm(ws_root, "proj-1", key=key_b, config={})
        assert tr_a.closed_event.wait(timeout=3.0)
        _wait_ready(pool, "proj-1")
        tr_b = created[-1]

        # Key change while busy returns busy and never closes the active transport.
        req = _make_request(workspace, "proj-1", "100", model="busy-model")
        pool.start_turn(workspace, "proj-1", key=key_b, request=req, on_fallback=lambda: {})
        assert turn_entered.wait(timeout=3.0)
        key_c = _make_key(ws_root, "proj-1", model="model-c")
        assert pool.prewarm(ws_root, "proj-1", key=key_c, config={}) == {"status": "busy"}
        assert tr_b.close_calls == 0

        block_turn.set()
        assert workspace.conv_done.wait(timeout=3.0)
    finally:
        block_turn.set()
        pool.shutdown()


def test_lru_eviction_respects_limit_and_never_evicts_busy(tmp_path: Path) -> None:
    ws_root = tmp_path / "ws"
    workspace = FakeWorkspace(ws_root)
    by_project: dict[str, FakeTransport] = {}
    busy_gates: dict[str, threading.Event] = {}
    busy_entered: dict[str, threading.Event] = {}

    def make_turn_fn(pid: str) -> Callable[..., TurnResult]:
        gate = threading.Event()
        entered = threading.Event()
        busy_gates[pid] = gate
        busy_entered[pid] = entered

        def _run(_tr: FakeTransport, _req: TurnRequest, **_kw: Any) -> TurnResult:
            entered.set()
            gate.wait(timeout=5.0)
            return TurnResult(answer=f"ok-{pid}")

        return _run

    def factory(key: SessionKey, _cfg: dict[str, Any], _cur: str | None) -> SessionTransport:
        tr = FakeTransport(key, turn_fn=make_turn_fn(key.project_id))
        by_project[key.project_id] = tr
        return tr

    pool = WorkspaceSessionPool(
        max_warm_sessions=3, reaper_interval_seconds=0, transport_factory=factory
    )
    try:
        for pid in ("p1", "p2", "p3"):
            pool.prewarm(ws_root, pid, key=_make_key(ws_root, pid), config={})
            _wait_ready(pool, pid)
        # Touch p1 so LRU order becomes [p2, p3, p1].
        touched = pool.prewarm(ws_root, "p1", key=_make_key(ws_root, "p1"), config={})
        assert touched["status"] == "ready"
        # Adding p4 must evict p2 (least recently used).
        pool.prewarm(ws_root, "p4", key=_make_key(ws_root, "p4"), config={})
        _wait_ready(pool, "p4")
        assert by_project["p2"].close_calls == 1
        assert by_project["p1"].close_calls == 0
        assert by_project["p3"].close_calls == 0

        # Make oldest remaining session (p3) busy; adding p5 must skip p3 and evict p1!
        req3 = _make_request(workspace, "p3", "100")
        pool.start_turn(
            workspace, "p3", key=_make_key(ws_root, "p3"), request=req3, on_fallback=lambda: {}
        )
        assert busy_entered["p3"].wait(timeout=3.0)
        pool.prewarm(ws_root, "p5", key=_make_key(ws_root, "p5"), config={})
        _wait_ready(pool, "p5")
        assert by_project["p3"].close_calls == 0
        assert by_project["p1"].close_calls == 1
        assert pool.is_busy(ws_root, "p3") is True
    finally:
        for gate in busy_gates.values():
            gate.set()
        pool.shutdown()


def test_idle_ttl_expiry_main_vs_side_chat_and_dead_transport(tmp_path: Path) -> None:
    ws_root = tmp_path / "ws"
    clock = FakeClock(1000.0)
    by_project: dict[str, FakeTransport] = {}

    def factory(key: SessionKey, _cfg: dict[str, Any], _cur: str | None) -> SessionTransport:
        tr = FakeTransport(key)
        by_project[key.project_id] = tr
        return tr

    pool = WorkspaceSessionPool(
        max_warm_sessions=4,
        idle_ttl_seconds=1200.0,
        side_chat_idle_ttl_seconds=600.0,
        reaper_interval_seconds=0.02,
        transport_factory=factory,
        clock=clock,
    )
    workspace = FakeWorkspace(ws_root, pool)
    try:
        # Warm main session and dead-transport session.
        pool.prewarm(ws_root, "main-1", key=_make_key(ws_root, "main-1"), config={})
        pool.prewarm(ws_root, "dead-1", key=_make_key(ws_root, "dead-1"), config={})
        _wait_ready(pool, "main-1")
        _wait_ready(pool, "dead-1")

        # Run a quick side-chat turn so it becomes a ready side_chat entry.
        side_req = _make_request(workspace, "side-1", "100", is_side_chat=True)
        pool.start_turn(
            workspace,
            "side-1",
            key=_make_key(ws_root, "side-1"),
            request=side_req,
            on_fallback=lambda: {},
        )
        assert workspace.dispatch_done.wait(timeout=3.0)
        _wait_ready(pool, "side-1")

        # Dead transport is reaped by background reaper even at zero idle time.
        by_project["dead-1"].alive = False
        assert by_project["dead-1"].closed_event.wait(timeout=3.0)
        assert by_project["main-1"].close_calls == 0
        assert by_project["side-1"].close_calls == 0

        # Advancing 650s expires side_chat (600s TTL) while keeping main (1200s TTL) alive.
        clock.advance(650.0)
        assert by_project["side-1"].closed_event.wait(timeout=3.0)
        assert by_project["main-1"].close_calls == 0

        # Advancing another 600s (total 1250s) expires main session.
        clock.advance(600.0)
        assert by_project["main-1"].closed_event.wait(timeout=3.0)
        assert pool.status()["count"] == 0
    finally:
        pool.shutdown()


def test_start_turn_full_lifecycle_events_brief_cursor_and_reuse(tmp_path: Path) -> None:
    ws_root = tmp_path / "ws"
    warm_gate = threading.Event()
    created: list[FakeTransport] = []

    def turn_fn(
        tr: FakeTransport,
        request: TurnRequest,
        *,
        emit_event_fn: EventSink,
        emit_native_line: LineSink,
        **_kw: Any,
    ) -> TurnResult:
        emit_event_fn({"type": "tool", "name": "write_file", "arguments": {"path": "a.py"}})
        emit_native_line(json.dumps({"event": "step_update", "turn": tr.turn_calls}))
        if tr.turn_calls == 1:
            brief_file = request.cwd / "STUDY_BRIEF.json"
            brief_file.write_text(
                json.dumps({"question": "Is energy conserved?", "hours": 1}),
                encoding="utf-8",
            )
        return TurnResult(answer=f"answer-{tr.turn_calls}", cursor="sess-cursor-42")

    def factory(key: SessionKey, _cfg: dict[str, Any], _cur: str | None) -> SessionTransport:
        tr = FakeTransport(key, warm_cursor="sess-cursor-42", warm_gate=warm_gate, turn_fn=turn_fn)
        created.append(tr)
        return tr

    pool = WorkspaceSessionPool(reaper_interval_seconds=0, transport_factory=factory)
    workspace = FakeWorkspace(ws_root, pool)
    try:
        key = _make_key(ws_root, "proj-1", cwd=workspace.ensure_project("proj-1") / "files")
        req1 = _make_request(workspace, "proj-1", "100")
        resp = pool.start_turn(workspace, "proj-1", key=key, request=req1, on_fallback=lambda: {})
        assert resp == {"message": "Agent started", "project": "proj-1", "persistent": True}
        assert created[0].warm_started.wait(timeout=3.0)
        assert pool.is_busy(ws_root, "proj-1") is True

        # Initial process.json marks persistent and not completed while warming.
        initial_proc = json.loads((req1.turn_dir / "process.json").read_text(encoding="utf-8"))
        assert initial_proc["persistent"] is True
        assert initial_proc["completed"] is False

        # Concurrent start_turn while busy must fail immediately.
        with pytest.raises(ValueError, match="already working"):
            pool.start_turn(workspace, "proj-1", key=key, request=req1, on_fallback=lambda: {})

        warm_gate.set()
        assert workspace.dispatch_done.wait(timeout=3.0)
        assert workspace.conv_done.wait(timeout=3.0)
        _wait_ready(pool, "proj-1")

        final_proc = json.loads((req1.turn_dir / "process.json").read_text(encoding="utf-8"))
        assert final_proc["persistent"] is True
        assert final_proc["completed"] is True
        assert "warming" not in final_proc
        assert workspace.dispatch_observations == [(True, False)]
        assert workspace.saved_briefs == [
            ("proj-1", {"question": "Is energy conserved?", "hours": 1})
        ]

        events1 = [
            json.loads(line)
            for line in req1.events_path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        assert any(e.get("type") == "activity" and e.get("state") == "connecting" for e in events1)
        assert any(e.get("type") == "session" and e.get("persistent") is True for e in events1)
        assert events1[-1]["type"] == "result"
        assert events1[-1]["subtype"] == "success"
        assert events1[-1]["is_error"] is False
        assert events1[-1]["result"] == "answer-1"
        assert json.loads(req1.native_log_path.read_text(encoding="utf-8").strip())["turn"] == 1

        session_file = workspace.directory("proj-1") / "agent-session.json"
        assert json.loads(session_file.read_text(encoding="utf-8"))["cursor"] == "sess-cursor-42"
        assert stat.S_IMODE(session_file.stat().st_mode) == 0o600

        # Turn 2 reuses the warm transport with zero re-warm and no connecting event.
        workspace.dispatch_done.clear()
        req2 = _make_request(workspace, "proj-1", "200", is_resumed=True)
        pool.start_turn(
            workspace,
            "proj-1",
            key=key,
            request=req2,
            initial_cursor="sess-cursor-42",
            on_fallback=lambda: {},
        )
        assert workspace.dispatch_done.wait(timeout=3.0)
        assert len(created) == 1
        assert created[0].warm_calls == 1
        assert created[0].turn_calls == 2
        events2 = [
            json.loads(line)
            for line in req2.events_path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        assert not any(e.get("state") == "connecting" for e in events2)
        assert any(e.get("type") == "session" and e.get("resumed") is True for e in events2)
        assert events2[-1]["result"] == "answer-2"
    finally:
        warm_gate.set()
        pool.shutdown()


def test_builtin_backend_skips_duplicate_result_event(tmp_path: Path) -> None:
    ws_root = tmp_path / "ws"

    def builtin_turn(_tr: FakeTransport, request: TurnRequest, **_kw: Any) -> TurnResult:
        with request.events_path.open("a", encoding="utf-8") as stream:
            stream.write(
                json.dumps(
                    {
                        "type": "result",
                        "subtype": "success",
                        "is_error": False,
                        "result": "worker-emitted",
                    }
                )
                + "\n"
            )
        return TurnResult(answer="worker-emitted")

    pool = WorkspaceSessionPool(
        reaper_interval_seconds=0,
        transport_factory=lambda key, _c, _cur: FakeTransport(key, turn_fn=builtin_turn),
    )
    workspace = FakeWorkspace(ws_root, pool)
    try:
        key = _make_key(ws_root, "proj-b", backend="builtin", model="gpt-5")
        req = _make_request(workspace, "proj-b", "100", backend="builtin", model="gpt-5")
        pool.start_turn(workspace, "proj-b", key=key, request=req, on_fallback=lambda: {})
        assert workspace.dispatch_done.wait(timeout=3.0)
        events = [
            json.loads(line)
            for line in req.events_path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        result_events = [e for e in events if e.get("type") == "result"]
        assert len(result_events) == 1
        assert result_events[0]["result"] == "worker-emitted"
    finally:
        pool.shutdown()


def test_stop_calls_interrupt_and_skips_queued_dispatch(tmp_path: Path) -> None:
    ws_root = tmp_path / "ws"
    entered = threading.Event()
    stopped_flag = threading.Event()
    created: list[FakeTransport] = []

    def interruptible_turn(
        _tr: FakeTransport,
        _req: TurnRequest,
        *,
        stop_requested: BoolCheck,
        **_kw: Any,
    ) -> TurnResult:
        entered.set()
        stopped_flag.wait(timeout=5.0)
        assert stop_requested() is True
        return TurnResult(answer="", interrupted=True, cursor="cursor-stop")

    class InterruptTrackingTransport(FakeTransport):
        def interrupt(self) -> None:
            super().interrupt()
            stopped_flag.set()

    def factory(key: SessionKey, _cfg: dict[str, Any], _cur: str | None) -> SessionTransport:
        tr = InterruptTrackingTransport(key, turn_fn=interruptible_turn)
        created.append(tr)
        return tr

    pool = WorkspaceSessionPool(reaper_interval_seconds=0, transport_factory=factory)
    workspace = FakeWorkspace(ws_root, pool)
    try:
        assert pool.stop(ws_root, "proj-stop") is False
        key = _make_key(ws_root, "proj-stop")
        req = _make_request(workspace, "proj-stop", "100")
        pool.start_turn(workspace, "proj-stop", key=key, request=req, on_fallback=lambda: {})
        assert entered.wait(timeout=3.0)

        assert pool.stop(ws_root, "proj-stop") is True
        assert created[0].interrupt_calls == 1
        assert workspace.conv_done.wait(timeout=3.0)
        _wait_ready(pool, "proj-stop")

        assert workspace.dispatched_steering == []
        proc = json.loads((req.turn_dir / "process.json").read_text(encoding="utf-8"))
        assert proc["completed"] is True
        events = [
            json.loads(line)
            for line in req.events_path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        assert events[-1]["type"] == "result"
        assert events[-1]["is_error"] is True
        assert "stopped" in events[-1]["result"].lower()
    finally:
        stopped_flag.set()
        pool.shutdown()


def test_persistent_fallback_error_invokes_on_fallback_transparently(tmp_path: Path) -> None:
    ws_root = tmp_path / "ws"
    fallback_called = threading.Event()
    fallback_payloads: list[dict[str, Any]] = []
    created: list[FakeTransport] = []

    def factory(key: SessionKey, _cfg: dict[str, Any], _cur: str | None) -> SessionTransport:
        tr = FakeTransport(key, warm_error=PersistentFallbackError("acp unsupported"))
        created.append(tr)
        return tr

    pool = WorkspaceSessionPool(reaper_interval_seconds=0, transport_factory=factory)
    workspace = FakeWorkspace(ws_root, pool)
    try:
        key = _make_key(ws_root, "proj-fb")
        req = _make_request(workspace, "proj-fb", "100")

        def on_fallback() -> dict[str, Any]:
            # Keep persistent warming process.json intact until fallback replaces it
            # so workspace running state never flickers False during handoff.
            assert (req.turn_dir / "process.json").exists()
            (req.turn_dir / "process.json").write_text(
                json.dumps({"pid": 999999, "oneshot": True}),
                encoding="utf-8",
            )
            payload = {"message": "Agent started", "project": "proj-fb", "fallback": True}
            fallback_payloads.append(payload)
            fallback_called.set()
            return payload

        pool.start_turn(workspace, "proj-fb", key=key, request=req, on_fallback=on_fallback)
        assert fallback_called.wait(timeout=3.0)
        assert created[0].closed_event.wait(timeout=3.0)
        assert len(fallback_payloads) == 1
        assert pool.status()["count"] == 0
        # Fallback's process.json must NOT be overwritten with completed=True.
        proc = json.loads((req.turn_dir / "process.json").read_text(encoding="utf-8"))
        assert proc == {"pid": 999999, "oneshot": True}
    finally:
        pool.shutdown()

    # In-flight prewarm failing with PersistentFallbackError while start_turn waits on it.
    warm_gate = threading.Event()
    prewarm_fb = threading.Event()
    pool2 = WorkspaceSessionPool(
        reaper_interval_seconds=0,
        transport_factory=lambda key, _c, _cur: FakeTransport(
            key, warm_gate=warm_gate, warm_error=PersistentFallbackError("no acp")
        ),
    )
    try:
        key2 = _make_key(ws_root, "proj-fb2")
        req2 = _make_request(workspace, "proj-fb2", "200")
        assert pool2.prewarm(ws_root, "proj-fb2", key=key2, config={})["status"] == "warming"
        pool2.start_turn(
            workspace,
            "proj-fb2",
            key=key2,
            request=req2,
            on_fallback=lambda: (prewarm_fb.set(), {"fallback": True})[1],
        )
        warm_gate.set()
        assert prewarm_fb.wait(timeout=3.0)
        assert pool2.status()["count"] == 0
    finally:
        warm_gate.set()
        pool2.shutdown()

    # Unsupported backend without factory falls back synchronously.
    pool3 = WorkspaceSessionPool(reaper_interval_seconds=0)
    try:
        key3 = _make_key(ws_root, "proj-claude", backend="claude")
        req3 = _make_request(workspace, "proj-claude", "300", backend="claude")
        result = pool3.start_turn(
            workspace,
            "proj-claude",
            key=key3,
            request=req3,
            on_fallback=lambda: {"message": "Agent started", "oneshot": True},
        )
        assert result == {"message": "Agent started", "oneshot": True}
    finally:
        pool3.shutdown()


def test_run_turn_error_redacts_api_key_and_discards_transport(tmp_path: Path) -> None:
    ws_root = tmp_path / "ws"
    secret = "sk-super-secret-token-987654"
    created: list[FakeTransport] = []

    def failing_turn(_tr: FakeTransport, _req: TurnRequest, **_kw: Any) -> TurnResult:
        raise RuntimeError(f"upstream rejected key {secret}")

    def factory(key: SessionKey, _cfg: dict[str, Any], _cur: str | None) -> SessionTransport:
        tr = FakeTransport(key, turn_fn=failing_turn)
        created.append(tr)
        return tr

    pool = WorkspaceSessionPool(reaper_interval_seconds=0, transport_factory=factory)
    workspace = FakeWorkspace(ws_root, pool)
    try:
        key = _make_key(ws_root, "proj-err")
        req = _make_request(workspace, "proj-err", "100", api_key=secret)
        pool.start_turn(workspace, "proj-err", key=key, request=req, on_fallback=lambda: {})
        assert workspace.conv_done.wait(timeout=3.0)
        assert created[0].closed_event.wait(timeout=3.0)
        assert pool.status()["count"] == 0
        assert workspace.dispatched_steering == []

        raw_events = req.events_path.read_text(encoding="utf-8")
        assert secret not in raw_events
        assert "[redacted]" in raw_events
        proc = json.loads((req.turn_dir / "process.json").read_text(encoding="utf-8"))
        assert proc["completed"] is True
    finally:
        pool.shutdown()


def test_start_turn_joins_inflight_prewarm_and_shutdown_closes_all(tmp_path: Path) -> None:
    ws_root = tmp_path / "ws"
    gate = threading.Event()
    created: list[FakeTransport] = []

    def factory(key: SessionKey, _cfg: dict[str, Any], _cur: str | None) -> SessionTransport:
        tr = FakeTransport(key, warm_gate=gate if key.project_id == "p-join" else None)
        created.append(tr)
        return tr

    pool = WorkspaceSessionPool(
        max_warm_sessions=3, reaper_interval_seconds=0.05, transport_factory=factory
    )
    workspace = FakeWorkspace(ws_root, pool)
    try:
        key_join = _make_key(ws_root, "p-join")
        assert pool.prewarm(ws_root, "p-join", key=key_join, config={})["status"] == "warming"
        assert created[0].warm_started.wait(timeout=3.0)

        # start_turn claims the in-flight warming entry without spawning a second transport!
        req = _make_request(workspace, "p-join", "100")
        pool.start_turn(workspace, "p-join", key=key_join, request=req, on_fallback=lambda: {})
        assert len(created) == 1
        gate.set()
        assert workspace.dispatch_done.wait(timeout=3.0)
        _wait_ready(pool, "p-join")
        assert created[0].warm_calls == 1
        assert created[0].turn_calls == 1

        # Add two more warm sessions, evict one explicitly, then shutdown closes remaining.
        pool.prewarm(ws_root, "p-a", key=_make_key(ws_root, "p-a"), config={})
        pool.prewarm(ws_root, "p-b", key=_make_key(ws_root, "p-b"), config={})
        _wait_ready(pool, "p-a")
        _wait_ready(pool, "p-b")
        assert pool.status()["count"] == 3

        pool.evict(ws_root, "p-a")
        assert created[1].close_calls == 1
        assert pool.status()["count"] == 2

        pool.shutdown()
        pool.shutdown()  # idempotent
        assert created[0].close_calls == 1
        assert created[2].close_calls == 1
        status = pool.status()
        assert status["closed"] is True
        assert status["count"] == 0
    finally:
        gate.set()
        pool.shutdown()


def test_all_busy_never_evicted_and_start_turn_key_change_and_stop_warming(
    tmp_path: Path,
) -> None:
    ws_root = tmp_path / "ws"
    workspace = FakeWorkspace(ws_root)
    gates: dict[str, threading.Event] = {}
    entered: dict[str, threading.Event] = {}
    transports: list[FakeTransport] = []

    def factory(key: SessionKey, _cfg: dict[str, Any], _cur: str | None) -> SessionTransport:
        gate = threading.Event()
        ent = threading.Event()
        gates[f"{key.project_id}:{key.model}"] = gate
        entered[f"{key.project_id}:{key.model}"] = ent

        def _run(_tr: FakeTransport, _req: TurnRequest, **_kw: Any) -> TurnResult:
            ent.set()
            gate.wait(timeout=5.0)
            return TurnResult(answer="ok")

        tr = FakeTransport(
            key,
            warm_gate=gate if key.project_id == "p-stop-warm" else None,
            turn_fn=_run,
        )
        transports.append(tr)
        return tr

    pool = WorkspaceSessionPool(
        max_warm_sessions=2, reaper_interval_seconds=0, transport_factory=factory
    )
    try:
        # 2 busy sessions fill max_warm_sessions=2; a 3rd busy turn must NOT evict either!
        for pid in ("b1", "b2", "b3"):
            req = _make_request(workspace, pid, "100")
            pool.start_turn(
                workspace, pid, key=_make_key(ws_root, pid), request=req, on_fallback=lambda: {}
            )
            assert entered[f"{pid}:gemini-3-pro"].wait(timeout=3.0)
        assert all(tr.close_calls == 0 for tr in transports)
        assert pool.status()["busy_count"] == 3

        # Release all 3; once idle, pool shrinks back to max_warm_sessions=2.
        for g in gates.values():
            g.set()
        waiter = threading.Event()
        for _ in range(300):
            if pool.status()["busy_count"] == 0:
                break
            waiter.wait(0.01)
        assert pool.status()["busy_count"] == 0
        assert pool.status()["count"] <= 2

        # start_turn with a different key replaces the idle session and closes the old transport.
        survivor = next(item["project_id"] for item in pool.status()["sessions"])
        old_tr = next(tr for tr in transports if tr.key.project_id == survivor)
        new_key = _make_key(ws_root, survivor, model="gemini-3-flash")
        req_swap = _make_request(workspace, survivor, "200", model="gemini-3-flash")
        pool.start_turn(workspace, survivor, key=new_key, request=req_swap, on_fallback=lambda: {})
        assert old_tr.closed_event.wait(timeout=3.0)
        gates[f"{survivor}:gemini-3-flash"].set()
        _wait_ready(pool, survivor)

        # Stop during warming cancels cleanly and closes the transport once warm releases.
        req_sw = _make_request(workspace, "p-stop-warm", "100")
        pool.start_turn(
            workspace,
            "p-stop-warm",
            key=_make_key(ws_root, "p-stop-warm"),
            request=req_sw,
            on_fallback=lambda: {},
        )
        tr_sw = transports[-1]
        assert tr_sw.warm_started.wait(timeout=3.0)
        assert pool.stop(ws_root, "p-stop-warm") is True
        gates["p-stop-warm:gemini-3-pro"].set()
        assert tr_sw.closed_event.wait(timeout=3.0)
        proc_sw = json.loads((req_sw.turn_dir / "process.json").read_text(encoding="utf-8"))
        assert proc_sw["completed"] is True
    finally:
        for g in gates.values():
            g.set()
        pool.shutdown()


def test_build_transport_lazy_imports_and_prewarm_persists_cursor(tmp_path: Path) -> None:
    ws_root = tmp_path / "ws"
    workspace = FakeWorkspace(ws_root)
    project_dir = workspace.ensure_project("proj-cur")

    # Verify default lazy transport factory constructs all 5 supported backends cleanly.
    real_pool = WorkspaceSessionPool(reaper_interval_seconds=0)
    try:
        for backend, expected_cls_name in (
            ("agy", "ACPPersistentTransport"),
            ("grok", "ACPPersistentTransport"),
            ("codex", "CodexAppServerTransport"),
            ("codex-glm", "CodexAppServerTransport"),
            ("builtin", "BuiltinPersistentTransport"),
        ):
            key = _make_key(ws_root, "proj-cur", backend=backend, cwd=project_dir / "files")
            tr = real_pool._build_transport(key, {"backend": backend, "model": "m"}, "cur-0")
            assert type(tr).__name__ == expected_cls_name
        with pytest.raises(PersistentFallbackError):
            real_pool._build_transport(
                _make_key(ws_root, "proj-cur", backend="claude"), {"backend": "claude"}, None
            )
    finally:
        real_pool.shutdown()

    # Verify prewarm persists warm() cursor when project dir exists.
    pool = WorkspaceSessionPool(
        reaper_interval_seconds=0,
        transport_factory=lambda key, _c, _cur: FakeTransport(key, warm_cursor="prewarm-cur-9"),
    )
    try:
        key = _make_key(ws_root, "proj-cur", cwd=project_dir / "files")
        cfg = {"backend": "agy", "model": "gemini-3-pro"}
        pool.prewarm(ws_root, "proj-cur", key=key, config=cfg)
        _wait_ready(pool, "proj-cur")
        session_path = project_dir / "agent-session.json"
        waiter = threading.Event()
        for _ in range(300):
            if session_path.is_file():
                break
            waiter.wait(0.01)
        saved = json.loads(session_path.read_text(encoding="utf-8"))
        assert saved["cursor"] == "prewarm-cur-9"
    finally:
        pool.shutdown()
