"""Dependency-free localhost HTTP server for the Simjecture web interface."""

from __future__ import annotations

import hashlib
import hmac
import ipaddress
import json
import os
import secrets
import sys
import threading
import time
import webbrowser
from contextlib import suppress
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast
from urllib.parse import SplitResult, parse_qs, quote, urlsplit

from .application import (
    SimjectureWebApplication,
    WebApplicationError,
)
from .assets import render_i18n_messages as _render_i18n_messages
from .routes_campaigns import handle_campaign_get, handle_campaign_post
from .routes_workspace import (
    CLIENT_DISCONNECT_ERRORS as _CLIENT_DISCONNECT_ERRORS,
)
from .routes_workspace import (
    handle_workspace_get,
    handle_workspace_post,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    from ..mvp_launch import ReasoningEngine

STATIC_ROOT = Path(__file__).with_name("static")
MAX_REQUEST_BYTES = 64 * 1024
_STATIC_CACHE_LOCK = threading.Lock()
_STATIC_CACHE_MAX_ENTRIES = 512
_STATIC_CACHE: dict[tuple[Any, ...], tuple[bytes, str]] = {}
_PDF_RENDER_LOCKS_GUARD = threading.Lock()
_PDF_RENDER_LOCKS_MAX_ENTRIES = 256
_PDF_RENDER_LOCKS: dict[tuple[str, str, int, str], threading.Lock] = {}
render_i18n_messages = _render_i18n_messages


class _NullWriter:
    """Discard response body writes on HEAD requests after headers are sent."""

    def write(self, data: bytes | bytearray | memoryview) -> int:
        return len(data)

    def flush(self) -> None:
        return None


_NULL_WRITER = _NullWriter()


def _pdf_render_lock(
    base_dir: Path, clean_path: str, dpi: int, state_root: Path | None
) -> threading.Lock:
    key = (str(base_dir), clean_path, dpi, "" if state_root is None else str(state_root))
    with _PDF_RENDER_LOCKS_GUARD:
        lock = _PDF_RENDER_LOCKS.get(key)
        if lock is None:
            if len(_PDF_RENDER_LOCKS) >= _PDF_RENDER_LOCKS_MAX_ENTRIES:
                idle_keys = [
                    k for k, existing in _PDF_RENDER_LOCKS.items() if not existing.locked()
                ]
                for idle_key in idle_keys[: len(idle_keys) // 2 + 1]:
                    _PDF_RENDER_LOCKS.pop(idle_key, None)
            lock = threading.Lock()
            _PDF_RENDER_LOCKS[key] = lock
        return lock


def _etag_matches(if_none_match: str | None, etag: str) -> bool:
    if not if_none_match:
        return False
    target = etag[2:] if etag.startswith("W/") else etag
    for raw_part in if_none_match.split(","):
        candidate = raw_part.strip()
        if not candidate:
            continue
        if candidate == "*":
            return True
        if candidate.startswith("W/"):
            candidate = candidate[2:]
        if candidate == target:
            return True
    return False


def _file_stat_key(stat_result: os.stat_result) -> tuple[int, int, int, int]:
    return (
        stat_result.st_mtime_ns,
        stat_result.st_ctime_ns,
        stat_result.st_size,
        stat_result.st_ino,
    )


def _cached_i18n_messages(static_root: Path, template_stat: os.stat_result) -> tuple[bytes, str]:
    if render_i18n_messages is not _render_i18n_messages:
        body = render_i18n_messages(static_root)
        return body, f'W/"{len(body):x}-{hashlib.sha256(body).hexdigest()[:16]}"'
    en_path = static_root / "language/en.json"
    try:
        en_key: tuple[int, int, int, int] | None = _file_stat_key(en_path.stat())
    except OSError:
        en_key = None
    cache_key = (
        "i18n",
        str(static_root / "i18n-messages.js"),
        _file_stat_key(template_stat),
        en_key,
    )
    with _STATIC_CACHE_LOCK:
        cached = _STATIC_CACHE.get(cache_key)
    if cached is not None:
        return cached
    body = render_i18n_messages(static_root)
    entry = (body, f'W/"{len(body):x}-{hashlib.sha256(body).hexdigest()[:16]}"')
    with _STATIC_CACHE_LOCK:
        if len(_STATIC_CACHE) >= _STATIC_CACHE_MAX_ENTRIES:
            _STATIC_CACHE.clear()
        _STATIC_CACHE[cache_key] = entry
    return entry


def _cached_static_file(path: Path, stat_result: os.stat_result) -> tuple[bytes, str]:
    cache_key = ("file", str(path), _file_stat_key(stat_result))
    with _STATIC_CACHE_LOCK:
        cached = _STATIC_CACHE.get(cache_key)
    if cached is not None:
        return cached
    body = path.read_bytes()
    entry = (body, f'W/"{stat_result.st_size:x}-{stat_result.st_mtime_ns:x}"')
    with _STATIC_CACHE_LOCK:
        if len(_STATIC_CACHE) >= _STATIC_CACHE_MAX_ENTRIES:
            _STATIC_CACHE.clear()
        _STATIC_CACHE[cache_key] = entry
    return entry


SECURITY_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'self'; script-src 'self'; style-src 'self'; "
        "img-src 'self' data: blob:; connect-src 'self' data:; object-src 'none'; "
        "base-uri 'none'; frame-ancestors 'none'; form-action 'self'"
    ),
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
}
ARTIFACT_SECURITY_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'none'; script-src 'none'; style-src 'unsafe-inline'; img-src data:; sandbox"
    ),
    "Cross-Origin-Resource-Policy": "same-origin",
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
}
DANGEROUS_INLINE_SUFFIXES = frozenset({".htm", ".html", ".js", ".mjs", ".xhtml", ".xml"})
STATIC_ASSETS = frozenset(
    {
        "index.html",
        "app.js",
        "i18n-messages.js",
        "i18n.js",
        "markdown.js",
        "styles.css",
        "tokens.css",
        "motion.css",
        "primitives.css",
        "interface.css",
        "account-rail.css",
        "monitor-icon.svg",
        "workspace-composer.css",
        "workspace-composer.js",
        "study-navigation.js",
        "study-budget.js",
        "brand/simjecture-lockup-light.svg",
        "brand/simjecture-lockup-dark.svg",
        "brand/favicon.svg",
        "brand/favicon.ico",
        "workspace.html",
        "workspace.js",
        "workspace-projects.js",
        "workspace-projects.css",
        "workspace-home.css",
        "workspace-tour.css",
        "workspace-tour.js",
        "workspace-knowledge.js",
        "workspace-knowledge.css",
        "workspace-theme.js",
        "workspace-panels.js",
        "workspace.css",
        "workspace-components.js",
        "workspace-rich.js",
        "workspace-monitor.js",
        "workspace-benchmarks.js",
        "workspace-files.js",
        "workspace-files.css",
        "workspace-steering.js",
        "workspace-steering.css",
        "workspace-swarm.js",
        "workspace-swarm.css",
        "workspace-plugins.js",
        "workspace-refs.js",
        "workspace-refs.css",
        "workspace-writing.js",
        "workspace-writing.css",
        "workspace-study-live.js",
        "workspace-study-live.css",
        "workspace-refresh.css",
        "workspace-bundle.css",
        "monitor-bundle.css",
        "vendor/highlight-11.11.1.min.js",
        "vendor/highlight-github-dark.css",
        "vendor/dagre-2.0.0.min.js",
        "vendor/dompurify-3.4.14.min.js",
        "vendor/katex-0.18.4.min.js",
        "vendor/katex-auto-render-0.18.4.min.js",
        "vendor/marked-18.0.10.umd.js",
    }
)
STATIC_ASSETS = STATIC_ASSETS | frozenset(
    p.relative_to(STATIC_ROOT).as_posix()
    for p in (STATIC_ROOT / "vendor/webawesome-3.14.0").rglob("*")
    if p.is_file() and p.suffix in {".js", ".css", ".svg"}
)
STATIC_ASSETS = STATIC_ASSETS | frozenset(
    p.relative_to(STATIC_ROOT).as_posix()
    for p in (STATIC_ROOT / "language").glob("*.json")
    if p.is_file()
)


class SimjectureHTTPServer(ThreadingHTTPServer):
    """HTTP server carrying one application and an unguessable control token."""

    daemon_threads = True
    allow_reuse_address = True
    request_queue_size = 128

    def __init__(
        self,
        address: tuple[str, int],
        application: SimjectureWebApplication,
        *,
        verbose: bool = False,
        background_maintenance: bool = True,
    ) -> None:
        self.application = application
        self.control_token = secrets.token_urlsafe(32)
        self.verbose = verbose
        self.background_maintenance = background_maintenance
        self._restart_handler: Callable[[dict[str, Any]], bool] | None = None
        self._handoff_at: float = 0.0
        self._handoff_thread: threading.Thread | None = None
        self._machine_poll_at: float = 0.0
        self._machine_poll_thread: threading.Thread | None = None
        self._knowledge_at: float = 0.0
        self._knowledge_thread: threading.Thread | None = None
        super().__init__(address, SimjectureRequestHandler)

    def server_close(self) -> None:
        with suppress(Exception):
            self.application.close()
        super().server_close()

    def handle_error(self, request: Any, client_address: Any) -> None:
        if isinstance(sys.exc_info()[1], _CLIENT_DISCONNECT_ERRORS):
            return
        super().handle_error(request, client_address)

    def service_actions(self) -> None:
        if not self.background_maintenance:
            return
        from ..machine_availability import POLL_SECONDS

        if (
            self.application.allow_mutations
            and time.monotonic() >= self._knowledge_at
            and not (self._knowledge_thread and self._knowledge_thread.is_alive())
        ):
            self._knowledge_at = time.monotonic() + 60
            self._knowledge_thread = threading.Thread(
                target=self.application.maintain_workspaces, args=("sync_knowledge",), daemon=True
            )
            self._knowledge_thread.start()
        if time.monotonic() >= self._machine_poll_at and not (
            self._machine_poll_thread and self._machine_poll_thread.is_alive()
        ):
            self._machine_poll_at = time.monotonic() + POLL_SECONDS
            self._machine_poll_thread = threading.Thread(
                target=self.application.maintain_workspaces,
                args=("poll_machine_availability",),
                daemon=True,
            )
            self._machine_poll_thread.start()
        if not self.application.allow_mutations or time.monotonic() < self._handoff_at:
            return
        if self._handoff_thread and self._handoff_thread.is_alive():
            return
        self._handoff_at = time.monotonic() + 5
        self._handoff_thread = threading.Thread(
            target=lambda: (
                self.application.maintain_workspaces("deliver_study_reports"),
                self.application.maintain_workspaces("dispatch_all_queued_steering"),
            ),
            daemon=True,
        )
        self._handoff_thread.start()


class SimjectureRequestHandler(BaseHTTPRequestHandler):
    """Serve the static client and the narrow local campaign API."""

    protocol_version = "HTTP/1.1"
    server_version = "Simjecture/0.2.2"
    disable_nagle_algorithm = True
    timeout = 30

    def _http_server(self) -> SimjectureHTTPServer:
        return cast(SimjectureHTTPServer, self.server)

    def _is_head(self) -> bool:
        return bool(
            getattr(self, "_head_request", False) or getattr(self, "command", "GET") == "HEAD"
        )

    def _request_body_absent(self) -> bool:
        if self.headers.get("Transfer-Encoding"):
            return False
        raw_length = self.headers.get("Content-Length")
        if raw_length is None:
            return True
        return raw_length.strip() in {"", "0"}

    def _handle_get(self, *, head: bool) -> None:
        self._headers_sent = False
        self._head_request = head
        self._orig_wfile: Any = None
        body_absent = self._request_body_absent()
        parsed = urlsplit(self.path)
        try:
            if parsed.path.startswith("/api/workspace/"):
                self._workspace_get(parsed)
                return
            handle_campaign_get(self, parsed)
        except WebApplicationError as error:
            if not body_absent or error.status not in {400, 404}:
                self.close_connection = True
            self._error(error.status, str(error), error.payload)
        except _CLIENT_DISCONNECT_ERRORS:
            self.close_connection = True
            return
        except Exception:
            if not body_absent:
                self.close_connection = True
            self._error(500, "local web interface failed to process the request")
        finally:
            orig_wfile = getattr(self, "_orig_wfile", None)
            if orig_wfile is not None:
                self.wfile = orig_wfile
                self._orig_wfile = None
            self._head_request = False

    def do_GET(self) -> None:  # noqa: N802 - stdlib handler contract
        self._handle_get(head=False)

    def do_HEAD(self) -> None:  # noqa: N802 - stdlib handler contract
        self._handle_get(head=True)

    def do_POST(self) -> None:  # noqa: N802 - stdlib handler contract
        self._headers_sent = False
        self._head_request = False
        self._body_consumed = False
        parsed = urlsplit(self.path)
        try:
            self._authorize_mutation()
            payload = self._read_json_body()
            if parsed.path.startswith("/api/workspace/"):
                self._http_server().application._require_mutations()
                self._workspace_post(parsed, payload)
                return
            handle_campaign_post(self, parsed, payload)
        except WebApplicationError as error:
            if not self._body_consumed or error.status not in {400, 404}:
                self.close_connection = True
            self._error(error.status, str(error), error.payload)
        except _CLIENT_DISCONNECT_ERRORS:
            self.close_connection = True
            return
        except Exception:
            if not self._body_consumed:
                self.close_connection = True
            self._error(500, "local web interface failed to process the request")

    def end_headers(self) -> None:
        self._headers_sent = True
        super().end_headers()
        if getattr(self, "_head_request", False) and getattr(self, "_orig_wfile", None) is None:
            self._orig_wfile = self.wfile
            self.wfile = cast(Any, _NULL_WRITER)

    def log_message(self, format: str, *args: Any) -> None:
        if self._http_server().verbose:
            super().log_message(format, *args)

    def _authorize_mutation(self) -> None:
        supplied = self.headers.get("X-Simjecture-Token", "")
        if not hmac.compare_digest(supplied, self._http_server().control_token):
            raise WebApplicationError("invalid control token", status=403)
        content_type = self.headers.get("Content-Type", "").split(";", 1)[0].strip().lower()
        if content_type != "application/json":
            raise WebApplicationError("mutating requests require application/json", status=415)
        origin = self.headers.get("Origin")
        host = self.headers.get("Host")
        if origin and (not host or origin != f"http://{host}"):
            raise WebApplicationError("cross-origin control request rejected", status=403)

    def _read_json_body(self) -> dict[str, Any]:
        raw_length = self.headers.get("Content-Length")
        try:
            length = int(raw_length or "0")
        except ValueError as error:
            raise WebApplicationError("invalid content length", status=400) from error
        endpoint = urlsplit(self.path).path
        maximum = (
            96 * 1024**2
            if endpoint in {"/api/workspace/upload", "/api/workspace/collection-file"}
            else 4 * 1024**2
            if endpoint
            in {
                "/api/workspace/import-benchmark-reports",
                "/api/workspace/writing/file",
                "/api/workspace/writing/comments",
                "/api/workspace/message",
                "/api/workspace/send",
                "/api/workspace/btw/create",
            }
            else MAX_REQUEST_BYTES
        )
        if length <= 0 or length > maximum:
            raise WebApplicationError("request body is empty or too large", status=413)
        raw = self.rfile.read(length)
        if len(raw) == length and not self.headers.get("Transfer-Encoding"):
            self._body_consumed = True
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            raise WebApplicationError("request body is not valid JSON", status=400) from error
        if not isinstance(payload, dict):
            raise WebApplicationError("request body must be a JSON object", status=400)
        return payload

    def _static(self, request_path: str) -> None:
        if request_path in {"", "/"}:
            relative = (
                "index.html"
                if self._http_server().application.registry.initial_token
                else "workspace.html"
            )
        elif request_path == "/workspace":
            relative = "workspace.html"
        elif request_path in {"/favicon.svg", "/favicon.ico"}:
            relative = "brand/" + request_path.removeprefix("/")
        elif request_path.startswith("/assets/"):
            relative = request_path.removeprefix("/assets/")
        else:
            relative = "index.html"
        if relative not in STATIC_ASSETS:
            raise WebApplicationError("static resource not found", status=404)
        path = STATIC_ROOT / relative
        try:
            stat_result = path.stat()
        except OSError as error:
            raise WebApplicationError("web assets are not installed", status=500) from error
        if not path.is_file():
            raise WebApplicationError("web assets are not installed", status=500)
        content_type = {
            ".css": "text/css; charset=utf-8",
            ".html": "text/html; charset=utf-8",
            ".js": "text/javascript; charset=utf-8",
            ".json": "application/json; charset=utf-8",
            ".svg": "image/svg+xml",
            ".ico": "image/x-icon",
        }.get(path.suffix, "application/octet-stream")
        cache = (
            "public, max-age=31536000, immutable"
            if request_path.startswith("/assets/vendor/") and relative.startswith("vendor/")
            else "no-cache"
        )
        body, etag = (
            _cached_i18n_messages(STATIC_ROOT, stat_result)
            if relative == "i18n-messages.js"
            else _cached_static_file(path, stat_result)
        )
        if _etag_matches(self.headers.get("If-None-Match"), etag):
            self._not_modified(cache=cache, etag=etag)
            return
        self._begin(HTTPStatus.OK, content_type, len(body), cache=cache, etag=etag)
        if not self._is_head():
            self.wfile.write(body)

    def _stream_study_pdf_page(
        self, workspace: Any, resolved_root: Any, query: dict[str, list[str]]
    ) -> None:
        from ..writing_engine import (
            DEFAULT_RENDER_DPI,
            get_render_artifact_path,
            get_rendered_pdf_page,
        )
        from .file_viewer import (
            _normalize_study_rel_path,
            is_visible_study_file,
            resolve_safe_file,
        )

        raw_page = (query.get("page", ["1"])[0] or "1").strip()
        try:
            page = int(raw_page)
        except ValueError as error:
            raise ValueError("page must be a positive integer") from error
        render_key = (query.get("render_key", [""])[0] or "").strip()
        if render_key:
            png_path = get_render_artifact_path(
                resolved_root.base_dir,
                render_key,
                page,
                state_root=resolved_root.state_root,
            )
        else:
            rel_path = (query.get("path", [""])[0] or "").strip()
            if not rel_path:
                raise ValueError("Specify path or render_key for PDF page preview")
            if not is_visible_study_file(_normalize_study_rel_path(rel_path)):
                raise ValueError("File is not accessible in study files")
            _, clean_path = resolve_safe_file(resolved_root.base_dir, rel_path)
            if not is_visible_study_file(clean_path):
                raise ValueError("File is not accessible in study files")
            raw_dpi = (query.get("dpi", [""])[0] or "").strip()
            dpi = max(72, min(300, int(raw_dpi))) if raw_dpi else DEFAULT_RENDER_DPI
            with _pdf_render_lock(
                resolved_root.base_dir,
                clean_path,
                dpi,
                resolved_root.state_root,
            ):
                png_path = get_rendered_pdf_page(
                    resolved_root.base_dir,
                    clean_path,
                    page,
                    dpi=dpi,
                    state_root=resolved_root.state_root,
                    prefer_compiled=False,
                )
        filename = f"page_{page:03d}.png"
        size = png_path.stat().st_size
        self.send_response(200)
        self.send_header("Content-Type", "image/png")
        self.send_header("Content-Disposition", f"inline; filename*=UTF-8''{quote(filename)}")
        self.send_header("Content-Length", str(size))
        self.send_header("Cache-Control", "private, max-age=60")
        for key, value in ARTIFACT_SECURITY_HEADERS.items():
            self.send_header(key, value)
        self.end_headers()
        if self._is_head():
            return
        with png_path.open("rb") as stream:
            while chunk := stream.read(64 * 1024):
                self.wfile.write(chunk)

    def _handle_study_writing_get(
        self, workspace: Any, endpoint: str, query: dict[str, list[str]]
    ) -> bool:
        """Enforce study visibility & out-of-tree PDF state for ``study:`` writing GET requests."""
        if len(query.get("root", [])) > 1:
            raise ValueError("Duplicate query parameter: root")
        root_param = (query.get("root", [""])[0] or "").strip()
        from ..linked_folders import STUDY_ROOT_PREFIX, resolve_conversation_root

        if not root_param.startswith(STUDY_ROOT_PREFIX):
            return False
        from .file_viewer import (
            _normalize_study_rel_path,
            is_visible_study_file,
            resolve_safe_file,
        )

        pid = (query.get("project_id", [""])[0] or query.get("id", [""])[0] or "").strip()
        resolved_root = resolve_conversation_root(workspace, pid, root_param)
        if endpoint == "writing/pdf-page":
            self._stream_study_pdf_page(workspace, resolved_root, query)
            return True
        if endpoint == "writing/snapshots":
            from .writing_api import get_writing_plugin_enabled

            self._json(
                {
                    "project_id": pid,
                    "scope": "conversation",
                    "root": resolved_root.root_id,
                    "mode": "ro",
                    "read_only": True,
                    "enabled": get_writing_plugin_enabled(workspace),
                    "can_latexdiff": False,
                    "snapshots": [],
                }
            )
            return True
        if endpoint == "writing/file":
            rel_path = (query.get("path", [""])[0] or "").strip()
            if not is_visible_study_file(_normalize_study_rel_path(rel_path)):
                raise ValueError("File is not accessible in study files")
            _, clean_path = resolve_safe_file(resolved_root.base_dir, rel_path)
            if not is_visible_study_file(clean_path):
                raise ValueError("File is not accessible in study files")
            return False
        raise ValueError("Study files are read-only")

    def _workspace_get(self, parsed: SplitResult) -> None:
        handle_workspace_get(self, parsed, artifact_security_headers=ARTIFACT_SECURITY_HEADERS)

    def _workspace_post(self, parsed: SplitResult, payload: dict[str, Any]) -> None:
        handle_workspace_post(self, parsed, payload)

    def _artifact(self, token: str, relative: str) -> None:
        resource = self._http_server().application.artifact(token, relative)
        filename = quote(resource.path.name, safe="")
        disposition = (
            "attachment" if resource.path.suffix.lower() in DANGEROUS_INLINE_SUFFIXES else "inline"
        )
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", resource.content_type)
        self.send_header("Content-Length", str(resource.size))
        self.send_header(
            "Content-Disposition",
            f"{disposition}; filename*=UTF-8''{filename}",
        )
        self.send_header("Cache-Control", "no-store")
        for key, value in ARTIFACT_SECURITY_HEADERS.items():
            self.send_header(key, value)
        self.end_headers()
        if self._is_head():
            return
        with resource.path.open("rb") as stream:
            while chunk := stream.read(64 * 1024):
                self.wfile.write(chunk)

    def _json(self, payload: Any, *, status: int = HTTPStatus.OK) -> None:
        body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        self._begin(status, "application/json; charset=utf-8", len(body), cache="no-store")
        if not self._is_head():
            self.wfile.write(body)

    def _error(
        self, status: int, message: str, payload: dict[str, Any] | None = None
    ) -> None:
        if getattr(self, "_headers_sent", False):
            self.close_connection = True
            return
        body: dict[str, Any] = {"error": message, "status": status}
        if payload:
            body.update(payload)
        try:
            self._json(body, status=status)
        except _CLIENT_DISCONNECT_ERRORS:
            self.close_connection = True

    def _begin(
        self,
        status: int,
        content_type: str,
        length: int,
        *,
        cache: str,
        etag: str | None = None,
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(length))
        self.send_header("Cache-Control", cache)
        if etag is not None:
            self.send_header("ETag", etag)
        if self.close_connection:
            self.send_header("Connection", "close")
        for key, value in SECURITY_HEADERS.items():
            self.send_header(key, value)
        self.end_headers()

    def _not_modified(self, *, cache: str, etag: str) -> None:
        self.send_response(HTTPStatus.NOT_MODIFIED)
        self.send_header("Cache-Control", cache)
        self.send_header("ETag", etag)
        if self.close_connection:
            self.send_header("Connection", "close")
        for key, value in SECURITY_HEADERS.items():
            self.send_header(key, value)
        self.end_headers()

    def _one_query_value(self, query: str, name: str) -> str:
        return self._one_value(parse_qs(query, keep_blank_values=True), name)

    @staticmethod
    def _one_value(query: dict[str, list[str]], name: str) -> str:
        values = query.get(name)
        if not values or len(values) != 1 or not values[0]:
            raise WebApplicationError(f"query parameter {name} is required", status=400)
        return values[0]


def create_server(
    application: SimjectureWebApplication,
    *,
    host: str = "127.0.0.1",
    port: int = 8765,
    verbose: bool = False,
    background_maintenance: bool = True,
) -> SimjectureHTTPServer:
    _validate_loopback(host)
    if not 0 <= port <= 65_535:
        raise ValueError("port must be between 0 and 65535")
    return SimjectureHTTPServer(
        (host, port),
        application,
        verbose=verbose,
        background_maintenance=background_maintenance,
    )


def serve_web(
    *,
    run_directory: str | Path | None = None,
    scan_roots: tuple[str | Path, ...] = (),
    runs_root: str | Path = "artifacts",
    host: str = "127.0.0.1",
    port: int = 8765,
    open_browser: bool = True,
    read_only: bool = False,
    verbose: bool = False,
    engine: str = "native",
) -> None:
    application = SimjectureWebApplication(
        initial_run=run_directory,
        scan_roots=scan_roots,
        runs_root=runs_root,
        allow_mutations=not read_only,
        default_engine=cast("ReasoningEngine", engine),
    )
    server = create_server(application, host=host, port=port, verbose=verbose)
    actual_port = server.server_address[1]
    restart_cmd: list[str] | None = None

    def _request_restart(info: dict[str, Any]) -> bool:
        nonlocal restart_cmd
        from ..update_check import build_restart_argv

        argv = build_restart_argv(
            info,
            host=host,
            port=actual_port,
            runs_root=Path(runs_root),
            run_directory=Path(run_directory) if run_directory else None,
            scan_roots=tuple(Path(r) for r in scan_roots),
            engine=engine,
            verbose=verbose,
        )
        if not argv:
            return False
        restart_cmd = argv
        threading.Timer(0.8, server.shutdown).start()
        return True

    if not read_only and actual_port > 0:
        server._restart_handler = _request_restart

    url = f"http://{host}:{actual_port}/"
    print(f"Simjecture web interface: {url}", flush=True)
    print("Press Ctrl-C to stop the local interface; campaigns continue independently.", flush=True)
    from ..update_check import start_background_update_notice

    start_background_update_notice()
    if open_browser:
        threading.Timer(0.15, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever(poll_interval=0.25)
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    if restart_cmd is not None:
        print("Restarting Simjecture to load the updated version…", flush=True)
        os.execv(restart_cmd[0], restart_cmd)


def run_web(**kwargs: Any) -> int:
    serve_web(**kwargs)
    return 0


def _validate_loopback(host: str) -> None:
    if host == "localhost":
        return
    try:
        address = ipaddress.ip_address(host)
    except ValueError as error:
        raise ValueError("Simjecture web sessions bind to localhost only") from error
    if not address.is_loopback:
        raise ValueError("Simjecture web sessions bind to localhost only")


__all__ = [
    "SimjectureHTTPServer",
    "create_server",
    "run_web",
    "serve_web",
]
