"""Internet-facing trial API. Never proxies the trusted operator workspace."""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import fcntl
import hmac
import json
import os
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


def create_app(root: str | Path, *, dispatch: bool = True, secure_cookies: bool = True) -> Any:
    try:
        from fastapi import FastAPI, HTTPException
        from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
    except ImportError as error:
        raise RuntimeError(
            "Install the public server extra: pip install 'simjecture[public]'"
        ) from error

    store = Store(Path(root))

    def settings() -> dict[str, Any]:
        path = store.root / "settings.json"
        return json.loads(path.read_text()) if path.exists() else {}

    def ready() -> bool:
        path = store.root / "provider.json"
        if not path.is_file() or path.is_symlink():
            return False
        p = json.loads(path.read_text())
        return bool(
            p.get("api_key")
            and p.get("model")
            and p.get("base_url")
            and p.get("public_enabled") is True
        )

    dispatcher = Dispatcher(store, settings())
    login = GitHubLogin(store, settings)
    workspace = HostedWorkspace(store, settings, login)
    lifecycle = GuestLifecycle(store, settings)

    @asynccontextmanager
    async def lifespan(_app: Any):
        lock = (store.root / ".dispatcher.lock").open("a")
        task = None
        try:
            if dispatch:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                login.start_inlet()

                async def poll() -> None:
                    while True:
                        try:
                            await asyncio.to_thread(dispatcher.tick)
                        except Exception:
                            # A failed poll must not kill the durable admission service.
                            import logging

                            logging.getLogger("simjecture.public").exception(
                                "Admission poll failed"
                            )
                        await asyncio.sleep(1)

                task = asyncio.create_task(poll())
            yield
        finally:
            if task:
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task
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

    @app.middleware("http")
    async def guards(request: Any, call_next: Any) -> Any:
        if request.method not in {"GET", "HEAD", "POST"}:
            return JSONResponse({"detail": "Method not allowed"}, status_code=405, headers=HEADERS)
        configured = settings().get("public_origin")
        canonical = urlsplit(configured or "")
        if (
            configured
            and canonical.hostname
            and request.url.hostname == "www." + canonical.hostname
            and request.method in {"GET", "HEAD"}
        ):
            target = configured.rstrip("/") + request.url.path
            if request.url.query:
                target += "?" + request.url.query
            return RedirectResponse(target, status_code=308, headers=HEADERS)
        if request.method == "POST":
            if "application/json" not in request.headers.get("content-type", ""):
                return JSONResponse({"detail": "JSON required"}, status_code=415, headers=HEADERS)
            origin = request.headers.get("origin")
            expected = configured or str(request.base_url).rstrip("/")
            if not origin or not hmac.compare_digest(origin, expected):
                return JSONResponse(
                    {"detail": "Same-origin request required"}, status_code=403, headers=HEADERS
                )
            maximum = 16384
            if request.url.path == "/api/workspace/upload":
                row = store.visitor(request.cookies.get(COOKIE))
                if not row or not store.account(row["id"]):
                    return JSONResponse(
                        {"detail": "Sign in to add files"}, status_code=403, headers=HEADERS
                    )
                if not hmac.compare_digest(request.headers.get("x-csrf-token", ""), row["csrf"]):
                    return JSONResponse(
                        {"detail": "Session expired; reload the page and try again"},
                        status_code=403,
                        headers=HEADERS,
                    )
                maximum = 90 * 1024**2
            try:
                if int(request.headers.get("content-length", "0")) > maximum:
                    raise ValueError()
            except ValueError:
                return JSONResponse(
                    {"detail": "Request too large"}, status_code=413, headers=HEADERS
                )
            # Bound chunked bodies too, before FastAPI/Pydantic parses them.
            body = bytearray()
            async for chunk in request.stream():
                body.extend(chunk)
                if len(body) > maximum:
                    return JSONResponse(
                        {"detail": "Request too large"}, status_code=413, headers=HEADERS
                    )
            request._body = bytes(body)
        try:
            response = await call_next(request)
        except CapacityUnavailable as error:
            response = JSONResponse({"detail": str(error)}, status_code=503)
        except LimitReached as error:
            response = JSONResponse({"detail": str(error)}, status_code=429)
        for name, value in HEADERS.items():
            response.headers.setdefault(name, value)
        return response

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
                timeout_keep_alive=5,
                limit_concurrency=100,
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
            timeout_keep_alive=5,
            limit_concurrency=100,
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
