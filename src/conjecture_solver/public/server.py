"""Internet-facing trial API. Never proxies the trusted operator workspace."""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import fcntl
import hmac
import json
import os
import stat
import threading
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from .dispatcher import Dispatcher
from .lifecycle import GuestLifecycle
from .oauth import OAUTH_COOKIE, GitHubLogin
from .routes_api import register_api_routes
from .routes_static import register_static_routes
from .store import CapacityUnavailable, LimitReached, Store
from .workspace import HostedWorkspace

STATIC = Path(__file__).with_name("static")
WORKSPACE_STATIC = Path(__file__).resolve().parents[1] / "web/static"
COOKIE = "simjecture_visitor"
UVICORN_TIMEOUT_KEEP_ALIVE = 65
UVICORN_LIMIT_CONCURRENCY = 256
HEADERS = {
    "Content-Security-Policy": "default-src 'self'; script-src 'self'; "
    "style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data:; connect-src 'self' data:; object-src 'none'; base-uri 'none'; "
    "frame-ancestors 'none'; form-action 'self'",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "X-Frame-Options": "DENY",
    "Cache-Control": "no-store",
}

__all__ = [
    "COOKIE",
    "HEADERS",
    "STATIC",
    "WORKSPACE_STATIC",
    "Dispatcher",
    "create_app",
    "main",
    "serve",
]


class _PublicGuardsMiddleware:
    """Pure ASGI security/origin/body-limit/header guard without BaseHTTPMiddleware overhead."""

    def __init__(
        self,
        app: Any,
        *,
        store: Store,
        settings: Any,
        headers: dict[str, str],
        cookie_name: str,
    ) -> None:
        from fastapi.responses import JSONResponse, RedirectResponse
        from starlette.datastructures import URL, Headers
        from starlette.requests import HTTPConnection, cookie_parser

        self.app = app
        self.store = store
        self.settings = settings
        self.headers = headers
        self.cookie_name = cookie_name
        self._json_response = JSONResponse
        self._redirect_response = RedirectResponse
        self._headers_cls = Headers
        self._url_cls = URL
        self._http_connection_cls = HTTPConnection
        self._cookie_parser = cookie_parser
        self._default_headers = tuple(
            (name.lower().encode("latin-1"), value.encode("latin-1"))
            for name, value in headers.items()
        )

    def _error(self, detail: str, status_code: int) -> Any:
        return self._json_response(
            {"detail": detail}, status_code=status_code, headers=self.headers
        )

    async def _prepare_post(
        self, scope: Any, receive: Any, configured: str | None
    ) -> tuple[Any, Any]:
        req_headers = self._headers_cls(scope=scope)
        media_type = req_headers.get("content-type", "").split(";", 1)[0].strip().lower()
        if media_type != "application/json":
            return self._error("JSON required", 415), receive
        origin = req_headers.get("origin")
        expected = configured or str(self._http_connection_cls(scope).base_url).rstrip("/")
        if not origin or not hmac.compare_digest(origin, expected):
            return self._error("Same-origin request required", 403), receive
        maximum = 256 * 1024
        full_path = f"{scope.get('root_path', '')}{scope.get('path', '')}"
        if full_path == "/api/workspace/upload":
            cookie_val = self._cookie_parser(req_headers.get("cookie", "")).get(self.cookie_name)

            def _upload_auth() -> tuple[dict[str, Any] | None, Any]:
                row = self.store.visitor(cookie_val)
                account = self.store.account(row["id"]) if row else None
                return row, account

            row, account = await asyncio.to_thread(_upload_auth)
            if not row or not account:
                return self._error("Sign in to add files", 403), receive
            if not hmac.compare_digest(req_headers.get("x-csrf-token", ""), row["csrf"]):
                return self._error("Session expired; reload the page and try again", 403), receive
            maximum = 90 * 1024**2
        try:
            content_length = int(req_headers.get("content-length", "0"))
            if content_length < 0 or content_length > maximum:
                raise ValueError()
        except ValueError:
            return self._error("Request too large", 413), receive
        # Bound chunked bodies too, before FastAPI/Pydantic parses them.
        body = bytearray()
        disconnected = False
        while True:
            message = await receive()
            msg_type = message.get("type")
            if msg_type == "http.disconnect":
                disconnected = True
                break
            if msg_type == "http.request":
                chunk = message.get("body", b"")
                if chunk:
                    body.extend(chunk)
                    if len(body) > maximum:
                        return self._error("Request too large", 413), receive
                if not message.get("more_body", False):
                    break
        raw_body = bytes(body)
        body_sent = False

        async def replay_receive() -> dict[str, Any]:
            nonlocal body_sent
            if not body_sent:
                body_sent = True
                if disconnected:
                    return {"type": "http.disconnect"}
                return {"type": "http.request", "body": raw_body, "more_body": False}
            return await receive()

        return None, replay_receive

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        method = scope["method"]
        if method not in {"GET", "HEAD", "POST"}:
            await self._error("Method not allowed", 405)(scope, receive, send)
            return
        configured = self.settings().get("public_origin")
        if configured and method in {"GET", "HEAD"}:
            canonical = urlsplit(configured)
            url = self._url_cls(scope=scope)
            if canonical.hostname and url.hostname == "www." + canonical.hostname:
                target = configured.rstrip("/") + url.path
                if url.query:
                    target += "?" + url.query
                response = self._redirect_response(target, status_code=308, headers=self.headers)
                await response(scope, receive, send)
                return
        next_receive = receive
        if method == "POST":
            error_response, next_receive = await self._prepare_post(scope, receive, configured)
            if error_response is not None:
                await error_response(scope, receive, send)
                return

        response_started = False

        async def send_with_headers(message: dict[str, Any]) -> None:
            nonlocal response_started
            if message.get("type") == "http.response.start":
                response_started = True
                raw_headers: list[tuple[bytes, bytes]] = list(message.get("headers") or ())
                present = {name.lower() for name, _ in raw_headers}
                for name_bytes, value_bytes in self._default_headers:
                    if name_bytes not in present:
                        raw_headers.append((name_bytes, value_bytes))
                message = {**message, "headers": raw_headers}
            await send(message)

        try:
            await self.app(scope, next_receive, send_with_headers)
        except CapacityUnavailable as error:
            if response_started:
                raise
            await self._error(str(error), 503)(scope, next_receive, send)
        except LimitReached as error:
            if response_started:
                raise
            await self._error(str(error), 429)(scope, next_receive, send)


class _SelectiveGZipMiddleware:
    """Pure ASGI GZip wrapper that bypasses compression/buffering for SSE streams."""

    def __init__(
        self,
        app: Any,
        *,
        minimum_size: int = 500,
        excluded_paths: frozenset[str] = frozenset({"/api/workspace/project/stream"}),
    ) -> None:
        from starlette.middleware.gzip import GZipMiddleware

        self.app = app
        self._gzip = GZipMiddleware(app, minimum_size=minimum_size)
        self._excluded_paths = excluded_paths

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope.get("type") == "http":
            path = scope.get("path", "")
            full_path = f"{scope.get('root_path', '')}{path}"
            if path in self._excluded_paths or full_path in self._excluded_paths:
                await self.app(scope, receive, send)
                return
        await self._gzip(scope, receive, send)


def create_app(root: str | Path, *, dispatch: bool = True, secure_cookies: bool = True) -> Any:
    try:
        from fastapi import FastAPI, HTTPException
        from fastapi.responses import FileResponse
    except ImportError as error:
        raise RuntimeError(
            "Install the public server extra: pip install 'simjecture[public]'"
        ) from error

    store = Store(Path(root))
    cache_lock = threading.Lock()
    settings_cache: dict[str, Any] = {"key": None, "data": {}}
    ready_cache: dict[str, Any] = {"key": None, "value": False}

    def settings() -> dict[str, Any]:
        path = store.root / "settings.json"
        try:
            st = path.stat()
        except OSError:
            with cache_lock:
                settings_cache["key"] = None
                settings_cache["data"] = {}
            return {}
        key = (st.st_ino, st.st_mtime_ns, st.st_size)
        with cache_lock:
            if settings_cache["key"] == key:
                return dict(settings_cache["data"])
        loaded = json.loads(path.read_text())
        with cache_lock:
            settings_cache["key"] = key
            settings_cache["data"] = loaded
        return dict(loaded)

    def ready() -> bool:
        path = store.root / "provider.json"
        try:
            st = os.lstat(path)
        except OSError:
            with cache_lock:
                ready_cache["key"] = None
                ready_cache["value"] = False
            return False
        if not stat.S_ISREG(st.st_mode):
            return False
        key = (st.st_ino, st.st_mtime_ns, st.st_size)
        with cache_lock:
            if ready_cache["key"] == key:
                return bool(ready_cache["value"])
        p = json.loads(path.read_text())
        from .provider_config import provider_ready

        value = provider_ready(p)
        with cache_lock:
            ready_cache["key"] = key
            ready_cache["value"] = value
        return value

    dispatcher = Dispatcher(store, settings, standby_enabled=dispatch)
    login = GitHubLogin(store, settings)
    workspace = HostedWorkspace(store, settings, login)
    lifecycle = GuestLifecycle(store, settings)
    wake_lock = threading.Lock()
    wake_state: dict[str, Any] = {"loop": None, "event": None}

    def wake_dispatcher() -> None:
        with wake_lock:
            loop = wake_state["loop"]
            event = wake_state["event"]
        if loop is None or event is None or loop.is_closed():
            return
        with contextlib.suppress(RuntimeError):
            loop.call_soon_threadsafe(event.set)

    @asynccontextmanager
    async def lifespan(_app: Any):
        lock = (store.root / ".dispatcher.lock").open("a")
        task: asyncio.Task[None] | None = None
        stop = asyncio.Event()
        wake_event = asyncio.Event()
        try:
            if dispatch:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                login.start_inlet()
                with wake_lock:
                    wake_state["loop"] = asyncio.get_running_loop()
                    wake_state["event"] = wake_event
                app.state.wake_event = wake_event

                async def poll() -> None:
                    while not stop.is_set():
                        wake_event.clear()
                        tick_fut = asyncio.ensure_future(asyncio.to_thread(dispatcher.tick))
                        try:
                            await asyncio.shield(tick_fut)
                        except asyncio.CancelledError:
                            with contextlib.suppress(Exception):
                                await tick_fut
                            raise
                        except Exception:
                            # A failed poll must not kill the durable admission service.
                            import logging

                            logging.getLogger("simjecture.public").exception(
                                "Admission poll failed"
                            )
                        if stop.is_set():
                            break
                        if wake_event.is_set():
                            continue
                        with contextlib.suppress(TimeoutError):
                            await asyncio.wait_for(wake_event.wait(), timeout=1.0)

                task = asyncio.create_task(poll())
            yield
        finally:
            stop.set()
            wake_event.set()
            with wake_lock:
                wake_state["loop"] = None
                wake_state["event"] = None
            app.state.wake_event = None
            if task is not None:
                with contextlib.suppress(asyncio.CancelledError):
                    await task
            await asyncio.to_thread(dispatcher.close)
            close_avatar = getattr(app.state, "close_avatar_client", None)
            if close_avatar is not None:
                await close_avatar()
            await login.aclose()
            lock.close()
            login.close()

    app = FastAPI(
        title="Simjecture public trials",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=lifespan,
    )
    app.state.store = store
    app.state.dispatcher = dispatcher
    app.state.login = login
    app.state.workspace = workspace
    app.state.wake_dispatcher = wake_dispatcher
    app.state.wake_event = None
    workspace._wake_dispatcher = lambda: app.state.wake_dispatcher()

    app.add_middleware(_SelectiveGZipMiddleware, minimum_size=500)
    app.add_middleware(
        _PublicGuardsMiddleware,
        store=store,
        settings=settings,
        headers=HEADERS,
        cookie_name=COOKIE,
    )

    def visitor(request: Any, *, mutation: bool = False) -> dict[str, Any]:
        row = store.visitor(request.cookies.get(COOKIE))
        if not row:
            raise HTTPException(401, "Start a session first")
        if mutation and not hmac.compare_digest(
            request.headers.get("x-csrf-token", ""), row["csrf"]
        ):
            raise HTTPException(403, "Session expired; reload the page and try again")
        return row

    def public_job(job: dict[str, Any]) -> dict[str, Any]:
        return {
            k: v
            for k, v in job.items()
            if k not in {"owner", "pid", "process_identity", "quota_key"}
        }

    def owned(request: Any, identifier: str) -> dict[str, Any]:
        row = store.job(identifier, owner=visitor(request)["id"])
        if not row:
            raise HTTPException(404, "Investigation not found")
        return row

    def client_ip(request: Any) -> str:
        # Forwarded client addresses are accepted only from the local tunnel connector.
        ip = request.client.host if request.client else "unix-connector"
        if ip in {"127.0.0.1", "::1", "unix-connector"}:
            return request.headers.get("cf-connecting-ip", ip)
        return ip

    def set_session_cookie(response: Any, token: str) -> None:
        response.set_cookie(
            COOKIE,
            token,
            max_age=30 * 86400,
            httponly=True,
            secure=secure_cookies,
            samesite="strict",
        )

    def set_oauth_cookie(response: Any, state: str) -> None:
        response.set_cookie(
            OAUTH_COOKIE,
            state,
            max_age=600,
            httponly=True,
            secure=secure_cookies,
            samesite="lax",
            path="/api/auth/github",
        )

    def clear_session_cookies(response: Any, *, include_session: bool) -> None:
        if include_session:
            response.delete_cookie(
                COOKIE,
                httponly=True,
                secure=secure_cookies,
                samesite="strict",
            )
        response.delete_cookie(
            OAUTH_COOKIE,
            path="/api/auth/github",
            httponly=True,
            secure=secure_cookies,
            samesite="lax",
        )

    def artifact_response(path: Path, *, preview: bool = False) -> Any:
        inline = preview and path.suffix.lower() in {".png", ".jpg", ".jpeg", ".gif", ".webp"}
        return FileResponse(
            path,
            filename=path.name,
            content_disposition_type="inline" if inline else "attachment",
            headers={**HEADERS, "Content-Security-Policy": "default-src 'none'; sandbox"},
        )

    def map_workspace_error(error: Exception) -> Exception:
        if isinstance(error, PermissionError):
            return HTTPException(403, str(error))
        if isinstance(error, LookupError):
            return HTTPException(404, str(error))
        if isinstance(error, ValueError):
            return HTTPException(400, str(error))
        return error

    register_api_routes(
        app,
        store=store,
        settings=settings,
        ready=ready,
        login=login,
        workspace=workspace,
        lifecycle=lifecycle,
        visitor=visitor,
        owned=owned,
        public_job=public_job,
        artifact_response=artifact_response,
        client_ip=client_ip,
        set_session_cookie=set_session_cookie,
        clear_session_cookies=clear_session_cookies,
        set_oauth_cookie=set_oauth_cookie,
        map_workspace_error=map_workspace_error,
        headers=HEADERS,
        cookie_name=COOKIE,
        oauth_cookie_name=OAUTH_COOKIE,
    )
    register_static_routes(app, headers=HEADERS)
    return app


def serve(args: Any) -> int:
    import ipaddress

    import uvicorn

    if not ipaddress.ip_address(args.host).is_loopback:
        raise ValueError("Bind the public gateway to loopback behind a TLS reverse proxy")
    app = create_app(args.root, secure_cookies=not args.development_http)
    unix_socket = getattr(args, "unix_socket", None)
    if app.state.workspace.settings().get("executor_qualified") and not unix_socket:
        raise ValueError("Managed general execution requires a private Unix HTTP socket")
    unix_socket_path: Path | None = None
    if unix_socket:
        unix_socket_path = Path(unix_socket)
        unix_socket_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.umask(0o077)
    if unix_socket_path is not None:
        target_socket = unix_socket_path

        class PrivateSocketServer(uvicorn.Server):
            async def startup(self, sockets: Any = None) -> None:
                await super().startup(sockets)
                if target_socket.exists():
                    target_socket.chmod(0o600)

        PrivateSocketServer(
            uvicorn.Config(
                app,
                host=args.host,
                port=args.port,
                uds=str(target_socket),
                proxy_headers=False,
                access_log=False,
                timeout_keep_alive=UVICORN_TIMEOUT_KEEP_ALIVE,
                limit_concurrency=UVICORN_LIMIT_CONCURRENCY,
            )
        ).run()
    else:
        uvicorn.run(
            app,
            host=args.host,
            port=args.port,
            uds=None,
            proxy_headers=False,
            access_log=False,
            timeout_keep_alive=UVICORN_TIMEOUT_KEEP_ALIVE,
            limit_concurrency=UVICORN_LIMIT_CONCURRENCY,
        )
    return 0


def main() -> None:
    parser = argparse.ArgumentParser(description="Serve public Simjecture trials behind HTTPS")
    parser.add_argument("--root", required=True, type=Path)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", default=8788, type=int)
    parser.add_argument("--development-http", action="store_true")
    parser.add_argument(
        "--unix-socket", type=Path, help="Private Unix HTTP socket for managed execution"
    )
    serve(parser.parse_args())


if __name__ == "__main__":
    main()
