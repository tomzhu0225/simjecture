"""Performance, event-loop responsiveness, GZip, middleware, and OAuth pooling tests."""

from __future__ import annotations

import asyncio
import fcntl
import inspect
import json
import threading
from pathlib import Path
from typing import Any

import httpx
import pytest

pytest.importorskip("fastapi")
from fastapi.responses import Response
from fastapi.testclient import TestClient
from starlette.middleware.base import BaseHTTPMiddleware

from conjecture_solver.public.routes_api import AVATAR_CACHE_MAX_ENTRIES, _BoundedAvatarCache
from conjecture_solver.public.server import (
    COOKIE,
    UVICORN_LIMIT_CONCURRENCY,
    UVICORN_TIMEOUT_KEEP_ALIVE,
    create_app,
)


def _run_async(coro: Any) -> Any:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    result: dict[str, Any] = {}
    error: list[BaseException] = []

    def _runner() -> None:
        try:
            result["value"] = asyncio.run(coro)
        except BaseException as exc:
            error.append(exc)

    thread = threading.Thread(target=_runner)
    thread.start()
    thread.join()
    if error:
        raise error[0]
    return result.get("value")


def _session(client: TestClient) -> dict[str, str]:
    response = client.post("/api/session", json={}, headers={"Origin": "http://testserver"})
    assert response.status_code == 200
    headers = {"Origin": "http://testserver", "X-CSRF-Token": response.json()["csrf_token"]}
    client.headers.update(headers)
    return headers


def test_sync_api_routes_use_threadpool_and_slow_handler_does_not_block_healthz(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = create_app(tmp_path, dispatch=False, secure_cookies=False)

    route_endpoints = {
        (route.path, tuple(sorted(route.methods))): route.endpoint
        for route in app.routes
        if hasattr(route, "endpoint") and hasattr(route, "methods")
    }
    for path, method in (
        ("/healthz", "GET"),
        ("/api/bootstrap", "GET"),
        ("/api/session", "POST"),
        ("/api/me", "GET"),
        ("/api/jobs", "POST"),
        ("/api/workspace/{name}", "GET"),
        ("/api/workspace/{name}", "POST"),
        ("/api/auth/github/start", "GET"),
        ("/api/auth/logout", "POST"),
    ):
        assert not inspect.iscoroutinefunction(route_endpoints[(path, (method,))])
    assert inspect.iscoroutinefunction(route_endpoints[("/api/auth/github/callback", ("GET",))])
    assert inspect.iscoroutinefunction(route_endpoints[("/api/auth/avatar", ("GET",))])

    entered = threading.Event()
    release = threading.Event()
    original_campaigns = app.state.workspace.campaigns

    def slow_campaigns(owner: str) -> list[dict[str, Any]]:
        entered.set()
        assert release.wait(timeout=3.0)
        return original_campaigns(owner)

    monkeypatch.setattr(app.state.workspace, "campaigns", slow_campaigns)

    async def exercise() -> None:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            sess = await client.post(
                "/api/session", json={}, headers={"Origin": "http://testserver"}
            )
            assert sess.status_code == 200

            slow_task = asyncio.create_task(client.get("/api/bootstrap"))
            for _ in range(200):
                if entered.is_set():
                    break
                await asyncio.sleep(0.005)
            assert entered.is_set()
            assert not slow_task.done()

            health = await asyncio.wait_for(client.get("/healthz"), timeout=1.0)
            assert health.status_code == 200
            assert health.json()["status"] == "ok"
            assert not slow_task.done()

            release.set()
            boot = await asyncio.wait_for(slow_task, timeout=1.0)
            assert boot.status_code == 200

    _run_async(exercise())


def test_gzip_compression_on_large_json_and_preserves_security_headers(tmp_path: Path) -> None:
    app = create_app(tmp_path, dispatch=False, secure_cookies=False)
    payload = {"items": [f"simulation-record-{i:03d}-payload-text" for i in range(40)]}

    def large_json() -> dict[str, Any]:
        return payload

    app.add_api_route("/api/test-large-json", large_json, methods=["GET"])

    with TestClient(app) as client:
        compressed = client.get("/api/test-large-json", headers={"Accept-Encoding": "gzip"})
        assert compressed.status_code == 200
        assert compressed.headers.get("content-encoding") == "gzip"
        assert "accept-encoding" in compressed.headers.get("vary", "").lower()
        assert compressed.headers.get("cache-control") == "no-store"
        assert compressed.headers.get("x-content-type-options") == "nosniff"
        assert compressed.json() == payload

        small = client.get("/healthz", headers={"Accept-Encoding": "gzip"})
        assert small.status_code == 200
        assert small.headers.get("content-encoding") is None


def test_pure_asgi_middleware_preserves_static_cache_control_and_enforces_api_no_store(
    tmp_path: Path,
) -> None:
    app = create_app(tmp_path, dispatch=False, secure_cookies=False)
    assert not any(m.cls is BaseHTTPMiddleware for m in app.user_middleware)

    def immutable_asset() -> Response:
        return Response(
            b"export const ok = true;\n",
            media_type="text/javascript",
            headers={"Cache-Control": "public, max-age=31536000, immutable"},
        )

    def lowercase_cached_asset() -> Response:
        return Response(
            b"body { color: black; }\n",
            media_type="text/css",
            headers={"cache-control": "public, max-age=300, stale-while-revalidate=86400"},
        )

    app.add_api_route("/static-test/immutable.js", immutable_asset, methods=["GET"])
    app.add_api_route("/static-test/short.css", lowercase_cached_asset, methods=["GET"])

    with TestClient(app) as client:
        first = client.get("/static-test/immutable.js")
        assert first.status_code == 200
        assert first.headers["cache-control"] == "public, max-age=31536000, immutable"
        assert first.headers["x-content-type-options"] == "nosniff"
        assert first.headers["x-frame-options"] == "DENY"

        second = client.get("/static-test/short.css")
        assert second.status_code == 200
        assert (
            second.headers["cache-control"] == "public, max-age=300, stale-while-revalidate=86400"
        )

        for api_path, expected_status in (
            ("/healthz", 200),
            ("/api/bootstrap", 200),
            ("/api/me", 401),
        ):
            resp = client.get(api_path)
            assert resp.status_code == expected_status
            assert resp.headers["cache-control"] == "no-store"
            assert resp.headers["x-content-type-options"] == "nosniff"


def test_settings_json_mtime_cache_skips_redundant_reads_and_reloads_on_update(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings_path = tmp_path / "settings.json"
    settings_path.write_text(
        json.dumps({"public_origin": "https://simjecture.example", "daily_jobs": 3})
    )

    reads = 0
    original_read_text = Path.read_text

    def counting_read_text(self: Path, *args: Any, **kwargs: Any) -> str:
        nonlocal reads
        if self == settings_path:
            reads += 1
        return original_read_text(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", counting_read_text)
    app = create_app(tmp_path, dispatch=False, secure_cookies=False)
    assert reads == 1

    with TestClient(app) as client:
        for _ in range(10):
            assert client.get("/healthz").status_code == 200
        assert reads == 1
        assert client.get("/api/bootstrap").json()["daily_jobs"] == 3
        assert reads == 1

        settings_path.write_text(
            json.dumps({"public_origin": "https://simjecture.example", "daily_jobs": 11})
        )
        assert client.get("/api/bootstrap").json()["daily_jobs"] == 11
        assert reads == 2


def test_bounded_avatar_cache_lru_ttl_and_shared_client_lifecycle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = [100.0]
    cache = _BoundedAvatarCache(max_entries=3, ttl_seconds=60.0, clock=lambda: now[0])
    cache.set("1", b"one", "image/png")
    cache.set("2", b"two", "image/png")
    cache.set("3", b"three", "image/png")
    assert cache.get("1") == (b"one", "image/png")  # Touch "1" -> "2" is LRU.
    cache.set("4", b"four", "image/png")
    assert len(cache) == 3
    assert "2" not in cache
    assert set(("1", "3", "4")).issubset({k for k in ("1", "2", "3", "4") if k in cache})

    now[0] += 61.0
    assert cache.get("1") is None
    cache.set("5", b"five", "image/png")
    assert len(cache) == 1 and "5" in cache

    app = create_app(tmp_path, dispatch=False, secure_cookies=False)
    assert app.state.avatar_cache.max_entries == AVATAR_CACHE_MAX_ENTRIES == 256

    created_clients: list[httpx.AsyncClient] = []
    fetches: list[str] = []
    real_async_client = httpx.AsyncClient

    def provider(request: httpx.Request) -> httpx.Response:
        fetches.append(str(request.url))
        return httpx.Response(200, content=b"\x89PNG\r\n", headers={"content-type": "image/png"})

    def make_client(**kw: Any) -> httpx.AsyncClient:
        client = real_async_client(**kw, transport=httpx.MockTransport(provider))
        created_clients.append(client)
        return client

    monkeypatch.setattr(httpx, "AsyncClient", make_client)

    with TestClient(app) as client:
        _session(client)
        visitor_a = app.state.store.visitor(client.cookies.get(COOKIE))
        token_a, _ = app.state.store.authorize_identity(visitor_a["id"], 101, "alice", "Alice")
        client.cookies.set(COOKIE, token_a)

        first = client.get("/api/auth/avatar")
        second = client.get("/api/auth/avatar")
        assert first.status_code == 200 and second.status_code == 200
        assert first.headers["cache-control"] == "no-store"
        assert len(fetches) == 1

        # Second distinct account must reuse the same pooled AsyncClient.
        _, visitor_b = app.state.store.create_visitor("127.0.0.1")
        token_b, _ = app.state.store.authorize_identity(visitor_b["id"], 202, "bob", "Bob")
        client.cookies.set(COOKIE, token_b)
        third = client.get("/api/auth/avatar")
        assert third.status_code == 200
        assert len(fetches) == 2
        assert len(created_clients) == 1
        assert not created_clients[0].is_closed

    assert created_clients[0].is_closed


def test_oauth_callback_fetches_user_and_emails_in_parallel_and_reuses_client(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "settings.json").write_text(json.dumps({"public_origin": "http://testserver"}))
    app = create_app(tmp_path, dispatch=False, secure_cookies=False)
    app.state.login.credentials = {"client_id": "cid", "client_secret": "csec"}

    created_clients: list[httpx.AsyncClient] = []
    real_async_client = httpx.AsyncClient

    async def exercise() -> None:
        user_arrived = asyncio.Event()
        emails_arrived = asyncio.Event()

        async def provider(request: httpx.Request) -> httpx.Response:
            if request.url.host == "github.com":
                return httpx.Response(200, json={"access_token": "gh-token"})
            if request.url.path == "/user":
                user_arrived.set()
                await asyncio.wait_for(emails_arrived.wait(), timeout=1.0)
                return httpx.Response(200, json={"id": 777, "login": "physicist", "name": "Phy"})
            if request.url.path == "/user/emails":
                emails_arrived.set()
                await asyncio.wait_for(user_arrived.wait(), timeout=1.0)
                return httpx.Response(200, json=[{"email": "p@example.org", "verified": True}])
            return httpx.Response(404)

        def make_client(**kw: Any) -> httpx.AsyncClient:
            client = real_async_client(**kw, transport=httpx.MockTransport(provider))
            created_clients.append(client)
            return client

        monkeypatch.setattr(httpx, "AsyncClient", make_client)

        _, v1 = app.state.store.create_visitor("127.0.0.1")
        state1, _ = app.state.login.authorization(v1["id"])
        token1, _ = await app.state.login.callback(state1, state1, "code-1")
        assert token1

        user_arrived.clear()
        emails_arrived.clear()
        _, v2 = app.state.store.create_visitor("127.0.0.1")
        state2, _ = app.state.login.authorization(v2["id"])
        token2, _ = await app.state.login.callback(state2, state2, "code-2")
        assert token2

        assert len(created_clients) == 1
        assert not created_clients[0].is_closed
        await app.state.login.aclose()
        assert created_clients[0].is_closed

    _run_async(exercise())


def test_lifespan_drains_in_flight_dispatcher_tick_before_releasing_lock(tmp_path: Path) -> None:
    app = create_app(tmp_path, dispatch=True, secure_cookies=False)
    tick_started = threading.Event()
    allow_finish = threading.Event()
    lock_held_at_tick_end: list[bool] = []
    lock_path = tmp_path / ".dispatcher.lock"

    def probe_lock_held() -> bool:
        with lock_path.open("a") as fh:
            try:
                fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return True
            fcntl.flock(fh, fcntl.LOCK_UN)
            return False

    def slow_tick() -> None:
        tick_started.set()
        assert allow_finish.wait(timeout=3.0)
        lock_held_at_tick_end.append(probe_lock_held())

    app.state.dispatcher.tick = slow_tick

    shutdown_done = threading.Event()

    def run_lifecycle() -> None:
        with TestClient(app):
            assert tick_started.wait(timeout=3.0)
        shutdown_done.set()

    worker = threading.Thread(target=run_lifecycle)
    worker.start()
    assert tick_started.wait(timeout=3.0)
    assert not shutdown_done.wait(timeout=0.1)
    assert probe_lock_held()
    allow_finish.set()
    worker.join(timeout=3.0)
    assert shutdown_done.is_set()
    assert lock_held_at_tick_end == [True]
    assert not probe_lock_held()
    assert UVICORN_TIMEOUT_KEEP_ALIVE == 65
    assert UVICORN_LIMIT_CONCURRENCY == 256


def test_pure_asgi_middleware_guards_chunked_bodies_methods_and_domain_errors(
    tmp_path: Path,
) -> None:
    from conjecture_solver.public.store import CapacityUnavailable, LimitReached

    app = create_app(tmp_path, dispatch=False, secure_cookies=False)

    def raise_capacity() -> None:
        raise CapacityUnavailable("Busy right now")

    def raise_limit() -> None:
        raise LimitReached("Daily quota reached")

    app.add_api_route("/api/test-capacity", raise_capacity, methods=["GET"])
    app.add_api_route("/api/test-limit", raise_limit, methods=["GET"])

    with TestClient(app) as client:
        _session(client)
        method_resp = client.delete("/api/me")
        assert method_resp.status_code == 405
        assert method_resp.headers["cache-control"] == "no-store"

        def chunked_too_large():
            yield b'{"hypothesis":"'
            yield b"a" * (256 * 1024 + 1)
            yield b'"}'

        chunked = client.post(
            "/api/jobs",
            content=chunked_too_large(),
            headers={"Content-Type": "application/json"},
        )
        assert chunked.status_code == 413
        assert chunked.headers["cache-control"] == "no-store"

        cap = client.get("/api/test-capacity")
        assert cap.status_code == 503
        assert cap.json()["detail"] == "Busy right now"
        assert cap.headers["cache-control"] == "no-store"
        assert cap.headers["x-content-type-options"] == "nosniff"

        lim = client.get("/api/test-limit")
        assert lim.status_code == 429
        assert lim.json()["detail"] == "Daily quota reached"
        assert lim.headers["cache-control"] == "no-store"
