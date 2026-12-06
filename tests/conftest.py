"""Shared pytest fixtures, fast server teardown, and isolated session Chromium pool."""

from __future__ import annotations

import asyncio
import inspect
import os
import socket
import socketserver
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import Any

import pytest

_BASE_SERVER_MAX_POLL = 0.01
_UVICORN_TICK_SECONDS = 0.01
_SESSION_CACHE_TTL_SECONDS = 3600.0

_ORIG_SERVE_FOREVER: Callable[..., Any] | None = None
_ORIG_SHUTDOWN: Callable[..., Any] | None = None
_UVICORN_PATCHED = False


def _poke_loopback_listener(server: socketserver.BaseServer) -> None:
    """Wake a loopback TCP BaseServer stuck in selector.select() without blocking."""
    sock = getattr(server, "socket", None)
    if sock is None:
        return
    try:
        if sock.fileno() < 0:
            return
        family = getattr(sock, "family", None)
        sock_type = getattr(sock, "type", 0) & socket.SOCK_STREAM
        if family not in {socket.AF_INET, socket.AF_INET6} or sock_type != socket.SOCK_STREAM:
            return
        addr = sock.getsockname()
    except OSError:
        return
    if not addr or len(addr) < 2 or not addr[1]:
        return
    host, port = addr[0], addr[1]
    if host in {"0.0.0.0", ""}:
        host = "127.0.0.1"
    elif host == "::":
        host = "::1"
    if host not in {"127.0.0.1", "::1"}:
        return
    with suppress(OSError), socket.socket(family, socket.SOCK_STREAM) as poke:
        poke.settimeout(0.05)
        poke.connect_ex((host, port))


def _install_fast_base_server() -> None:
    """Clamp BaseServer poll_interval and wake loopback listeners on shutdown()."""
    global _ORIG_SERVE_FOREVER, _ORIG_SHUTDOWN
    if _ORIG_SERVE_FOREVER is not None:
        return
    orig_serve = socketserver.BaseServer.serve_forever
    orig_shutdown = socketserver.BaseServer.shutdown
    _ORIG_SERVE_FOREVER = orig_serve
    _ORIG_SHUTDOWN = orig_shutdown

    def _fast_serve_forever(self: socketserver.BaseServer, poll_interval: float = 0.5) -> None:
        orig_serve(self, poll_interval=min(float(poll_interval), _BASE_SERVER_MAX_POLL))

    def _fast_shutdown(self: socketserver.BaseServer) -> None:
        self._BaseServer__shutdown_request = True  # type: ignore[attr-defined]
        _poke_loopback_listener(self)
        orig_shutdown(self)

    socketserver.BaseServer.serve_forever = _fast_serve_forever  # type: ignore[method-assign]
    socketserver.BaseServer.shutdown = _fast_shutdown  # type: ignore[method-assign]


def _install_fast_uvicorn() -> None:
    """Shorten uvicorn main_loop tick and skip idle 100ms shutdown sleep in tests."""
    global _UVICORN_PATCHED
    if _UVICORN_PATCHED:
        return
    try:
        import uvicorn
    except ImportError:
        return

    async def _fast_main_loop(self: Any) -> None:
        counter = 0
        should_exit = await self.on_tick(counter)
        while not should_exit:
            counter = (counter + 1) % 864000
            await asyncio.sleep(_UVICORN_TICK_SECONDS)
            should_exit = await self.on_tick(counter)

    async def _fast_shutdown(self: Any, sockets: list[socket.socket] | None = None) -> None:
        for server in self.servers:
            server.close()
        for sock in sockets or []:
            sock.close()
        connections = list(self.server_state.connections)
        for connection in connections:
            connection.shutdown()
        if connections:
            await asyncio.sleep(_UVICORN_TICK_SECONDS)
        try:
            await asyncio.wait_for(
                self._wait_tasks_to_complete(),
                timeout=self.config.timeout_graceful_shutdown,
            )
        except TimeoutError:
            for task in self.server_state.tasks:
                task.cancel(msg="Task cancelled, timeout graceful shutdown exceeded")
        if not self.force_exit:
            await self.lifespan.shutdown()

    uvicorn.Server.main_loop = _fast_main_loop  # type: ignore[method-assign]
    uvicorn.Server.shutdown = _fast_shutdown  # type: ignore[method-assign]
    _UVICORN_PATCHED = True


def _has_chromium_binary(runtime: Any) -> bool:
    """Return True if Playwright Chromium or its matching headless-shell binary is installed."""
    executable = Path(runtime.chromium.executable_path)
    if executable.is_file():
        return True
    # `playwright install --only-shell chromium` installs chromium_headless_shell-<rev>
    # alongside the chromium-<rev> directory; chromium.launch(headless=True) uses it directly.
    if len(executable.parents) >= 3:
        rev_dir = executable.parents[1]
        cache_root = executable.parents[2]
        if rev_dir.name.startswith("chromium-"):
            rev = rev_dir.name.removeprefix("chromium-")
            shell_dir = cache_root / f"chromium_headless_shell-{rev}"
            if shell_dir.is_dir():
                for candidate in (
                    shell_dir / "chrome-headless-shell-linux64" / "chrome-headless-shell",
                    shell_dir / "chrome-linux" / "headless_shell",
                ):
                    if candidate.is_file() and os.access(candidate, os.X_OK):
                        return True
                for candidate in shell_dir.rglob("*headless*shell*"):
                    if candidate.is_file() and os.access(candidate, os.X_OK):
                        return True
    return False


class _SessionChromiumPool:
    """Lazy process-scoped Chromium browser with CI fail-closed & crash self-healing."""

    def __init__(self) -> None:
        self._orig_sync_playwright: Callable[[], Any] | None = None
        self._runtime: Any = None
        self._browser: Any = None
        self._owner_thread_id: int | None = None
        self._lock = threading.RLock()

    def install(self) -> None:
        try:
            import playwright.sync_api as pw
        except ImportError:
            return
        with self._lock:
            if self._orig_sync_playwright is not None:
                return
            self._orig_sync_playwright = pw.sync_playwright
            pw.sync_playwright = _PooledRuntime  # type: ignore[assignment]

    def can_use_pool_on_current_thread(self) -> bool:
        return self._owner_thread_id is None or self._owner_thread_id == threading.get_ident()

    def create_raw_runtime(self) -> Any:
        assert self._orig_sync_playwright is not None
        return self._orig_sync_playwright()

    def ensure_runtime(self) -> Any:
        with self._lock:
            if self._runtime is not None:
                return self._runtime
            if self._orig_sync_playwright is None:
                if os.environ.get("CI"):
                    import playwright.sync_api as pw
                else:
                    pw = pytest.importorskip("playwright.sync_api")
                self._orig_sync_playwright = pw.sync_playwright
            self._owner_thread_id = threading.get_ident()
            self._runtime = self._orig_sync_playwright().start()
            return self._runtime

    def ensure_browser(self) -> Any:
        with self._lock:
            if self._browser is not None and self._browser.is_connected():
                return self._browser
            self._browser = None
            runtime = self.ensure_runtime()
            executable = Path(runtime.chromium.executable_path)
            if not _has_chromium_binary(runtime):
                if os.environ.get("CI"):
                    raise RuntimeError(f"Playwright Chromium missing in CI: {executable}")
                pytest.skip(f"Playwright Chromium executable is not installed: {executable}")
            self._browser = runtime.chromium.launch(headless=True)
            return self._browser

    def shutdown(self) -> None:
        with self._lock:
            browser, self._browser = self._browser, None
            runtime, self._runtime = self._runtime, None
            self._owner_thread_id = None
            if browser is not None:
                with suppress(Exception):
                    browser.close()
            if runtime is not None:
                with suppress(Exception):
                    runtime.stop()

    @staticmethod
    def _is_disposed_error(exc: BaseException) -> bool:
        message = str(exc)
        return any(
            marker in message
            for marker in (
                "Response has been disposed",
                "Target page, context or browser has been closed",
                "Browser has been closed",
                "Connection closed",
            )
        )

    def open_context(self, *args: Any, **kwargs: Any) -> Any:
        try:
            return self.ensure_browser().new_context(*args, **kwargs)
        except Exception as exc:
            if not self._is_disposed_error(exc):
                raise
            self.shutdown()
            return self.ensure_browser().new_context(*args, **kwargs)

    def open_page(self, *args: Any, **kwargs: Any) -> Any:
        try:
            return self.ensure_browser().new_page(*args, **kwargs)
        except Exception as exc:
            if not self._is_disposed_error(exc):
                raise
            self.shutdown()
            return self.ensure_browser().new_page(*args, **kwargs)


class _SessionBrowserProxy:
    """Session-scoped Browser handle that self-heals on unexpected disconnects."""

    def __init__(self, pool: _SessionChromiumPool) -> None:
        self._pool = pool

    def _live(self) -> Any:
        return self._pool.ensure_browser()

    def new_context(self, *args: Any, **kwargs: Any) -> Any:
        return self._pool.open_context(*args, **kwargs)

    def new_page(self, *args: Any, **kwargs: Any) -> Any:
        return self._pool.open_page(*args, **kwargs)

    def is_connected(self) -> bool:
        return bool(self._live().is_connected())

    def close(self) -> None:
        return None

    def __getattr__(self, name: str) -> Any:
        return getattr(self._live(), name)


class _PooledBrowser:
    """Per-block proxy closing all contexts opened during a legacy sync_playwright block."""

    def __init__(self, pool: _SessionChromiumPool) -> None:
        self._pool = pool
        self._contexts: list[Any] = []
        self._closed = False

    def _live(self) -> Any:
        return self._pool.ensure_browser()

    def new_context(self, *args: Any, **kwargs: Any) -> Any:
        context = self._pool.open_context(*args, **kwargs)
        self._contexts.append(context)
        return context

    def new_page(self, *args: Any, **kwargs: Any) -> Any:
        context = self.new_context(*args, **kwargs)
        return context.new_page()

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        contexts, self._contexts = self._contexts, []
        for context in reversed(contexts):
            with suppress(Exception):
                context.close()

    def __getattr__(self, name: str) -> Any:
        return getattr(self._live(), name)


class _PooledBrowserType:
    """BrowserType wrapper routing default headless launches to the session pool."""

    def __init__(self, pool: _SessionChromiumPool, owner: _PooledRuntime) -> None:
        self._pool = pool
        self._owner = owner

    def launch(self, *args: Any, **kwargs: Any) -> Any:
        is_default = (
            not args
            and not (set(kwargs) - {"headless"})
            and kwargs.get("headless", True) is True
        )
        if is_default:
            self._pool.ensure_browser()
            proxy = _PooledBrowser(self._pool)
            self._owner._pooled_browsers.append(proxy)
            return proxy
        real_launch = self._pool.ensure_runtime().chromium.launch
        browser = real_launch(*args, **kwargs)
        self._owner._dedicated_browsers.append(browser)
        return browser

    def __getattr__(self, name: str) -> Any:
        return getattr(self._pool.ensure_runtime().chromium, name)


class _PooledRuntime:
    """Compatibility wrapper for legacy tests calling sync_playwright()."""

    def __init__(self) -> None:
        self._pool = _SESSION_POOL
        self._pooled_browsers: list[_PooledBrowser] = []
        self._dedicated_browsers: list[Any] = []
        self._raw_cm: Any = None
        self.chromium = _PooledBrowserType(self._pool, self)

    def __enter__(self) -> Any:
        if not self._pool.can_use_pool_on_current_thread():
            self._raw_cm = self._pool.create_raw_runtime()
            return self._raw_cm.__enter__()
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        if self._raw_cm is not None:
            raw_cm, self._raw_cm = self._raw_cm, None
            raw_cm.__exit__(exc_type, exc, tb)
            return
        pooled, self._pooled_browsers = self._pooled_browsers, []
        for proxy in reversed(pooled):
            with suppress(Exception):
                proxy.close()
        dedicated, self._dedicated_browsers = self._dedicated_browsers, []
        for browser in reversed(dedicated):
            with suppress(Exception):
                browser.close()

    def start(self) -> Any:
        return self.__enter__()

    def stop(self) -> None:
        self.__exit__(None, None, None)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._pool.ensure_runtime(), name)


_SESSION_POOL = _SessionChromiumPool()


class _SessionTTLDict(dict):
    """Extend read-only inventory._SYSTEM_CACHE's 30s TTL to the test session."""

    def __init__(self, ttl_seconds: float = _SESSION_CACHE_TTL_SECONDS, native_ttl: float = 30.0):
        super().__init__()
        self._shift = max(0.0, ttl_seconds - native_ttl)

    def get(self, key: Any, default: Any = None) -> Any:
        value = super().get(key, default)
        if (
            value is not default
            and isinstance(value, tuple)
            and len(value) == 2
            and isinstance(value[0], (int, float))
        ):
            return (value[0] + self._shift, value[1])
        return value


def _extend_readonly_cache_ttls() -> None:
    """Extend read-only toolchain & inventory TTLs without touching execution probing."""
    with suppress(ImportError):
        from conjecture_solver import writing_engine

        writing_engine._TOOLCHAIN_TTL_SECONDS = _SESSION_CACHE_TTL_SECONDS
    with suppress(ImportError):
        from conjecture_solver.web import inventory

        if not isinstance(inventory._SYSTEM_CACHE, _SessionTTLDict):
            cache = _SessionTTLDict(_SESSION_CACHE_TTL_SECONDS)
            cache.update(inventory._SYSTEM_CACHE)
            inventory._SYSTEM_CACHE = cache


def pytest_configure(config: pytest.Config) -> None:
    """Install fast HTTP/ASGI teardown, session Chromium pool, and read-only cache TTLs."""
    del config
    _install_fast_base_server()
    _install_fast_uvicorn()
    _SESSION_POOL.install()
    _extend_readonly_cache_ttls()


def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    """Tear down the session-scoped Chromium process and Playwright driver cleanly."""
    del session, exitstatus
    _SESSION_POOL.shutdown()


@pytest.fixture(scope="session")
def chromium_browser():
    """Lazy session-scoped Chromium Browser (never a shared Context or Page)."""
    if os.environ.get("CI"):
        import playwright.sync_api  # noqa: F401 - fail-closed in CI
    else:
        pytest.importorskip("playwright.sync_api")
    runtime = _SESSION_POOL.ensure_runtime()
    executable = Path(runtime.chromium.executable_path)
    if not _has_chromium_binary(runtime):
        if os.environ.get("CI"):
            raise RuntimeError(f"Playwright Chromium missing in CI: {executable}")
        pytest.skip(f"Playwright Chromium executable is not installed: {executable}")
    _SESSION_POOL.ensure_browser()
    yield _SessionBrowserProxy(_SESSION_POOL)


@pytest.fixture
def browser_context(chromium_browser):
    """Fresh function-scoped BrowserContext with per-test pageerror isolation."""
    context = chromium_browser.new_context(viewport={"width": 1440, "height": 1000})
    errors: list[str] = []
    context.on("page", lambda p: p.on("pageerror", lambda err: errors.append(str(err))))
    try:
        yield context, errors
        assert not errors, f"Uncaught page errors: {errors}"
    finally:
        context.close()


@pytest.fixture
def make_context(chromium_browser):
    """Factory creating isolated per-test BrowserContexts closed unconditionally."""
    contexts: list[Any] = []

    def _create(**kwargs: Any) -> Any:
        context = chromium_browser.new_context(**kwargs)
        contexts.append(context)
        return context

    try:
        yield _create
    finally:
        for context in reversed(contexts):
            with suppress(Exception):
                context.close()


@pytest.fixture
def page_expect(chromium_browser):
    """Fresh 1440x1000 BrowserContext + Page + expect with per-test pageerror capture."""
    if os.environ.get("CI"):
        import playwright.sync_api as pw
    else:
        pw = pytest.importorskip("playwright.sync_api")
    context = chromium_browser.new_context(viewport={"width": 1440, "height": 1000})
    errors: list[str] = []
    context.on("page", lambda p: p.on("pageerror", lambda err: errors.append(str(err))))
    page = context.new_page()
    try:
        yield page, pw.expect
        assert not errors, f"Uncaught page errors: {errors}"
    finally:
        context.close()


@contextmanager
def serve_http(
    app: Any,
    *,
    background_maintenance: bool = False,
    host: str = "127.0.0.1",
    verbose: bool = False,
) -> Iterator[str]:
    """Serve a local SimjectureWebApplication on an ephemeral loopback port."""
    from conjecture_solver.web.server import create_server

    kwargs: dict[str, Any] = {"host": host, "verbose": verbose}
    if "background_maintenance" in inspect.signature(create_server).parameters:
        kwargs["background_maintenance"] = background_maintenance
    server = create_server(app, port=0, **kwargs)
    if not background_maintenance and "background_maintenance" not in kwargs:
        server.service_actions = lambda: None  # type: ignore[method-assign]
    ready = threading.Event()

    def _run() -> None:
        ready.set()
        server.serve_forever(poll_interval=_BASE_SERVER_MAX_POLL)

    thread = threading.Thread(target=_run, daemon=True)
    thread.start()
    ready.wait(timeout=5.0)
    try:
        yield f"http://{host}:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5.0)


@contextmanager
def serve_asgi(
    app: Any,
    *,
    host: str = "127.0.0.1",
    log_level: str = "error",
    before_start: Callable[[str], None] | None = None,
) -> Iterator[str]:
    """Serve an ASGI application via uvicorn on an ephemeral loopback port."""
    if os.environ.get("CI"):
        import uvicorn
    else:
        uvicorn = pytest.importorskip("uvicorn")
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    listener.bind((host, 0))
    origin = f"http://{host}:{listener.getsockname()[1]}"
    if before_start is not None:
        before_start(origin)
    ready = threading.Event()
    startup_error: list[BaseException] = []

    class _ReadyServer(uvicorn.Server):
        async def startup(self, sockets: list[socket.socket] | None = None) -> None:
            try:
                await super().startup(sockets=sockets)
            except BaseException as exc:
                startup_error.append(exc)
                raise
            finally:
                ready.set()

    server = _ReadyServer(uvicorn.Config(app, log_level=log_level))

    def _run() -> None:
        try:
            server.run(sockets=[listener])
        except BaseException as exc:
            if not startup_error:
                startup_error.append(exc)
            ready.set()

    thread = threading.Thread(target=_run, daemon=True)
    thread.start()
    try:
        if not ready.wait(timeout=10.0):
            raise TimeoutError(f"ASGI server failed to start on {origin}")
        if startup_error:
            raise startup_error[0]
        assert server.started, f"ASGI server did not mark started on {origin}"
        yield origin
    finally:
        server.should_exit = True
        thread.join(timeout=10.0)
        listener.close()


def make_web_app(
    tmp_path: str | Path,
    *,
    runs_root: str | Path | None = None,
    scan_roots: tuple[str | Path, ...] | None = None,
    initial_run: str | Path | None = None,
    allow_mutations: bool = True,
    default_engine: str = "native",
) -> Any:
    """Build a SimjectureWebApplication isolated to tmp_path by default."""
    from conjecture_solver.web.application import SimjectureWebApplication

    root = Path(tmp_path)
    effective_runs_root = Path(runs_root) if runs_root is not None else root
    effective_scan_roots = tuple(scan_roots) if scan_roots else (root,)
    return SimjectureWebApplication(
        initial_run=initial_run,
        scan_roots=effective_scan_roots,
        runs_root=effective_runs_root,
        allow_mutations=allow_mutations,
        default_engine=default_engine,
    )


def maybe_screenshot(page: Any, path: str | Path, **kwargs: Any) -> Path | None:
    """Capture a Playwright screenshot only when SIMJECTURE_SAVE_SCREENSHOTS=1."""
    if os.environ.get("SIMJECTURE_SAVE_SCREENSHOTS") != "1":
        return None
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    page.screenshot(path=str(target), **kwargs)
    return target
