"""Dependency-free localhost HTTP server for the Simjecture web interface."""

from __future__ import annotations

import hashlib
import hmac
import ipaddress
import json
import mimetypes
import os
import re
import secrets
import sys
import threading
import time
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, quote, urlsplit

from .application import (
    API_SCHEMA_VERSION,
    MAX_ARTIFACT_BYTES,
    SimjectureWebApplication,
    WebApplicationError,
)
from .assets import render_i18n_messages as _render_i18n_messages

STATIC_ROOT = Path(__file__).with_name("static")
MAX_REQUEST_BYTES = 64 * 1024
_CLIENT_DISCONNECT_ERRORS = (BrokenPipeError, ConnectionResetError, ConnectionAbortedError)
_VERSIONED_VENDOR_RE = re.compile(r"-\d+\.\d+")
_STATIC_CACHE_LOCK = threading.Lock()
_STATIC_CACHE_MAX_ENTRIES = 512
_STATIC_CACHE: dict[tuple[Any, ...], tuple[bytes, str]] = {}
render_i18n_messages = _render_i18n_messages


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
        self._handoff_at = 0
        self._handoff_thread = None
        self._machine_poll_at = 0
        self._machine_poll_thread = None
        self._knowledge_at = 0
        self._knowledge_thread = None
        super().__init__(address, SimjectureRequestHandler)

    def handle_error(self, request: Any, client_address: Any) -> None:
        if isinstance(sys.exc_info()[1], _CLIENT_DISCONNECT_ERRORS):
            return
        super().handle_error(request, client_address)

    def service_actions(self):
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

    server: SimjectureHTTPServer
    protocol_version = "HTTP/1.1"
    server_version = "Simjecture/0.2.2"

    def do_GET(self) -> None:  # noqa: N802 - stdlib handler contract
        self._headers_sent = False
        parsed = urlsplit(self.path)
        try:
            if parsed.path.startswith("/api/workspace/"):
                self._workspace_get(parsed)
                return
            if parsed.path == "/api/bootstrap":
                payload = self.server.application.bootstrap()
                payload["control_token"] = self.server.control_token
                self._json(payload)
                return
            if parsed.path == "/api/campaigns":
                self._json(
                    {
                        "schema_version": API_SCHEMA_VERSION,
                        "campaigns": self.server.application.campaigns(),
                    }
                )
                return
            if parsed.path == "/api/snapshot":
                token = self._one_query_value(parsed.query, "campaign")
                self._json(self.server.application.campaign_snapshot(token))
                return
            if parsed.path == "/api/execution":
                query = parse_qs(parsed.query, keep_blank_values=True)
                token = self._one_value(query, "campaign")
                raw_iteration = self._one_value(query, "iteration")
                try:
                    iteration = int(raw_iteration)
                except ValueError as error:
                    raise WebApplicationError(
                        "execution iteration must be an integer",
                        status=400,
                    ) from error
                self._json(self.server.application.execution(token, iteration))
                return
            if parsed.path == "/api/artifact":
                query = parse_qs(parsed.query, keep_blank_values=True)
                token = self._one_value(query, "campaign")
                relative = self._one_value(query, "path")
                self._artifact(token, relative)
                return
            if parsed.path.startswith("/api/"):
                raise WebApplicationError("API endpoint not found", status=404)
            self._static(parsed.path)
        except WebApplicationError as error:
            self.close_connection = True
            self._error(error.status, str(error), error.payload)
        except _CLIENT_DISCONNECT_ERRORS:
            self.close_connection = True
            return
        except Exception:
            self._error(500, "local web interface failed to process the request")

    def do_POST(self) -> None:  # noqa: N802 - stdlib handler contract
        self._headers_sent = False
        parsed = urlsplit(self.path)
        try:
            self._authorize_mutation()
            payload = self._read_json_body()
            if parsed.path.startswith("/api/workspace/"):
                self.server.application._require_mutations()
                self._workspace_post(parsed, payload)
                return
            if parsed.path == "/api/campaigns":
                result = self.server.application.create_campaign(payload)
                self._json(result, status=HTTPStatus.CREATED)
                return
            parts = [part for part in parsed.path.split("/") if part]
            if len(parts) == 5 and parts[:2] == ["api", "campaigns"] and parts[3] == "control":
                result = self.server.application.control(parts[2], parts[4])
                self._json(result)
                return
            raise WebApplicationError("API endpoint not found", status=404)
        except WebApplicationError as error:
            self.close_connection = True
            self._error(error.status, str(error), error.payload)
        except _CLIENT_DISCONNECT_ERRORS:
            self.close_connection = True
            return
        except Exception:
            self._error(500, "local web interface failed to process the request")

    def end_headers(self) -> None:
        self._headers_sent = True
        super().end_headers()

    def log_message(self, format: str, *args: Any) -> None:
        if self.server.verbose:
            super().log_message(format, *args)

    def _authorize_mutation(self) -> None:
        supplied = self.headers.get("X-Simjecture-Token", "")
        if not hmac.compare_digest(supplied, self.server.control_token):
            raise WebApplicationError("invalid control token", status=403)
        content_type = self.headers.get("Content-Type", "").split(";", 1)[0].strip().lower()
        if content_type != "application/json":
            raise WebApplicationError("mutating requests require application/json", status=415)
        origin = self.headers.get("Origin")
        host = self.headers.get("Host")
        if origin and host and origin != f"http://{host}":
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
                "index.html" if self.server.application.registry.initial_token else "workspace.html"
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
        self.wfile.write(body)

    def _handle_study_writing_get(self, workspace, endpoint: str, query: dict) -> bool:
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
            from ..writing_engine import (
                DEFAULT_RENDER_DPI,
                get_render_artifact_path,
                get_rendered_pdf_page,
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
                dpi = (
                    max(72, min(300, int(raw_dpi))) if raw_dpi else DEFAULT_RENDER_DPI
                )
                with workspace.lock():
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
            self.send_header(
                "Content-Disposition", f"inline; filename*=UTF-8''{quote(filename)}"
            )
            self.send_header("Content-Length", str(size))
            self.send_header("Cache-Control", "private, max-age=60")
            for key, value in ARTIFACT_SECURITY_HEADERS.items():
                self.send_header(key, value)
            self.end_headers()
            with png_path.open("rb") as stream:
                while chunk := stream.read(64 * 1024):
                    self.wfile.write(chunk)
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

    def _workspace_get(self, parsed):
        query = parse_qs(parsed.query)
        endpoint = parsed.path.removeprefix("/api/workspace/")
        try:
            space = self._one_value(query, "workspace") if "workspace" in query else "personal"
            workspace = self.server.application.workspaces.open(space)
            if endpoint.startswith("writing/"):
                from .writing_api import handle_writing_get

                if not self._handle_study_writing_get(workspace, endpoint, query):
                    handle_writing_get(self, workspace, space, endpoint, query)
            elif endpoint == "bootstrap":
                if self.server.application.allow_mutations and space == "personal":
                    self.server.application.sync_cli_studies(workspace)
                self._json(
                    dict(
                        settings=workspace.settings(),
                        projects=workspace.projects(),
                        collections=workspace.collections(),
                        workspaces=self.server.application.workspaces.list(),
                        workspace_id=space,
                        control_token=self.server.control_token,
                        allow_mutations=self.server.application.allow_mutations,
                        knowledge_available=True,
                    )
                )
            elif endpoint == "folders":
                cid = self._one_value(query, "collection_id")
                self._json(workspace.folders(cid))
            elif endpoint == "conversation-folders":
                pid = (
                    self._one_value(query, "project_id")
                    if "project_id" in query
                    else self._one_value(query, "id")
                )
                self._json(workspace.conversation_folders(pid))
            elif endpoint == "refs/candidates":
                pid = (
                    self._one_value(query, "project_id")
                    if "project_id" in query
                    else self._one_value(query, "id")
                )
                q = query.get("q", [""])[0]
                self._json(workspace.ref_candidates(pid, query=q))
            elif endpoint == "btw/list":
                pid = (
                    self._one_value(query, "project_id")
                    if "project_id" in query
                    else self._one_value(query, "id")
                )
                include_archived = query.get("include_archived", [""])[0] in {"1", "true", "yes"}
                self._json(workspace.btw_list(pid, include_archived=include_archived))
            elif endpoint == "collections":
                self._json(workspace.collections())
            elif endpoint == "knowledge-status":
                self._json(workspace.knowledge.status())
            elif endpoint == "knowledge-access":
                import shlex
                import sys

                prefix = [
                    sys.executable,
                    "-m",
                    "conjecture_solver.cli",
                    "knowledge",
                    "--runs-root",
                    str(workspace.knowledge.runs_root),
                    "--workspace",
                    space,
                ]
                self._json(
                    {
                        "mcp": {
                            "mcpServers": {
                                "simjecture-knowledge": {
                                    "command": prefix[0],
                                    "args": prefix[1:] + ["mcp"],
                                }
                            }
                        },
                        "cli": shlex.join(prefix + ["search", "your research question"]),
                        "sync": shlex.join(prefix + ["sync"]),
                    }
                )
            elif endpoint == "knowledge-search":
                self._json(
                    workspace.knowledge.search(
                        query.get("q", [""])[0],
                        kind=query.get("kind", ["all"])[0],
                        sources=query.get("source"),
                        conversation=query.get("conversation", [None])[0],
                    )
                )
            elif endpoint == "knowledge-read":
                self._json(
                    workspace.knowledge.read(
                        self._one_value(query, "id"),
                        revision=query.get("revision", [None])[0],
                        chunk=query.get("chunk", [0])[0],
                        conversation=query.get("conversation", [None])[0],
                    )
                )
            elif endpoint == "knowledge-original":
                name, body = workspace.knowledge.original(
                    self._one_value(query, "id"), self._one_value(query, "revision")
                )
                self.send_response(200)
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header(
                    "Content-Disposition", "attachment; filename*=UTF-8''" + quote(name)
                )
                self.send_header("Content-Length", str(len(body)))
                for key, value in ARTIFACT_SECURITY_HEADERS.items():
                    self.send_header(key, value)
                self.end_headers()
                self.wfile.write(body)
            elif endpoint == "collection":
                self._json(workspace.collection(self._one_value(query, "id")))
            elif endpoint == "project":
                self._json(workspace.project(self._one_value(query, "id")))
            elif endpoint == "simulation":
                self._json(
                    workspace.simulation(
                        self._one_value(query, "id"), self._one_value(query, "simulation")
                    )
                )
            elif endpoint == "file-content":
                self._json(
                    workspace.file_view(
                        self._one_value(query, "id"),
                        self._one_value(query, "path"),
                        source=query.get("source", ["files"])[0],
                        simulation=query.get("simulation", [None])[0],
                        workspace_space=space,
                        against=query.get("against", [None])[0] or None,
                        root=query.get("root", [None])[0] or None,
                        compiled=query.get("compiled", [""])[0] in {"1", "true"},
                    )
                )
            elif endpoint == "swarms":
                self._json({"swarms": workspace.swarms(self._one_value(query, "id"))})
            elif endpoint == "swarm":
                self._json(
                    workspace.swarm_detail(
                        self._one_value(query, "id"),
                        self._one_value(query, "swarm"),
                    )
                )
            elif endpoint == "tools":
                self._json(workspace.catalogue())
            elif endpoint == "tool-progress":
                self._json(workspace.tool_progress(self._one_value(query, "name")))
            elif endpoint == "benchmarks":
                self._json(workspace.benchmark_catalogue())
            elif endpoint == "machines":
                self._json(workspace.machines())
            elif endpoint == "machine-jobs":
                self._json(workspace.machine_jobs(self._one_value(query, "id")))
            elif endpoint == "machine":
                from ..execution import probe_execution_backend

                self._json(probe_execution_backend("bubblewrap"))
            elif endpoint == "continuation-preview":
                from ..research_continuation import preview

                root = self.server.application.resolve_campaign(self._one_value(query, "id"))
                self._json(preview(root))
            elif endpoint == "study":
                from ..research_continuation import steering
                from ..research_finalization import working_report
                from ..study_status import study_status
                from .workspace import load

                app = self.server.application
                token = self._one_value(query, "id")
                since = query.get("since", [None])[0]
                root = app.resolve_campaign(token)
                snapshot = app.campaign_snapshot(token)
                status = study_status(root)
                revision = app._revision(snapshot, root=root, live=status)
                if since and since == revision:
                    self._json({"unchanged": True, "revision": revision})
                    return
                result = working_report(root, status.get("finalization"))
                self._json(
                    dict(
                        revision=revision,
                        snapshot=snapshot,
                        live={
                            k: status.get(k)
                            for k in (
                                "status",
                                "activity",
                                "remaining",
                                "elapsed",
                                "backend",
                                "model",
                                "mode",
                                "budget_control",
                                "provider_attention",
                                "provider_wait_seconds",
                                "usage",
                                "usage_details",
                                "instrument_requirement",
                                "background_review",
                                "swarm",
                                "swarm_policy",
                                "now",
                                "timeline",
                                "experiments",
                                "swarm_imports",
                                "director_decisions",
                                "director_policy",
                                "director_route",
                                "finalization",
                                "report_assessments",
                                "worker_wait",
                                "live_experiments",
                                "receipt_progress",
                                "execution_costs",
                                "diagnostic_errors",
                                "recorded_error",
                                "stopped_with_remaining_seconds",
                                "heartbeat",
                                "last_activity",
                                "round",
                                "execution_backend",
                            )
                        },
                        steering=steering(root),
                        continuation=status["manifest"].get("continuation"),
                        report=load(root / "research_report.json") | {"status": status["status"]},
                        results=result.read_text()[:100000] if result else "",
                        results_path=result.relative_to(root).as_posix() if result else None,
                    )
                )
            elif endpoint == "study-experiment":
                token = self._one_value(query, "id")
                exp_id = self._one_value(query, "experiment")
                try:
                    self._json(self.server.application.study_experiment(token, exp_id))
                except (FileNotFoundError, LookupError) as error:
                    raise WebApplicationError(str(error), status=404) from error
            elif endpoint in {"file", "preview", "simulation-file", "collection-download"}:
                from ..linked_folders import STUDY_ROOT_PREFIX, resolve_conversation_root
                from ..workspace_agent import contained
                from ..writing_engine import get_compiled_pdf_path
                from .file_viewer import (
                    _normalize_study_rel_path,
                    is_visible_study_file,
                    resolve_safe_file,
                )

                target_id = self._one_value(query, "id")
                project = (
                    workspace.collection_path(target_id)
                    if endpoint == "collection-download"
                    else workspace.directory(target_id)
                )
                requested_path = self._one_value(query, "path")
                if len(query.get("root", [])) > 1:
                    raise ValueError("Duplicate query parameter: root")
                root_param = query.get("root", [None])[0] or None
                want_compiled = query.get("compiled", [""])[0] in {"1", "true"}
                if endpoint == "simulation-file":
                    from .jobs import read, resolve

                    job = resolve(project, self._one_value(query, "simulation"))
                    root = (
                        project / "files"
                        if read(job / "request.json").get("kind") == "command"
                        else job / "workspace"
                    )
                    if requested_path.startswith("__console__/"):
                        name = requested_path.removeprefix("__console__/")
                        if name != "output.log" and not re.fullmatch(
                            r"output\.[0-9]{6}\.log\.gz", name
                        ):
                            raise ValueError("Unknown console archive")
                        root, requested_path = job, name
                    if root.is_symlink() or not root.resolve().is_relative_to(project.resolve()):
                        raise ValueError("Invalid artifact directory")
                    path = contained(root, requested_path)
                elif endpoint == "collection-download":
                    root = project / "files"
                    if root.is_symlink() or not root.resolve().is_relative_to(project.resolve()):
                        raise ValueError("Invalid artifact directory")
                    path = contained(root, requested_path)
                else:
                    resolved_root = resolve_conversation_root(workspace, target_id, root_param)
                    if resolved_root.root_id.startswith(STUDY_ROOT_PREFIX):
                        if not is_visible_study_file(_normalize_study_rel_path(requested_path)):
                            raise ValueError("File is not accessible in study files")
                        path, clean_path = resolve_safe_file(
                            resolved_root.base_dir, requested_path
                        )
                        if not is_visible_study_file(clean_path):
                            raise ValueError("File is not accessible in study files")
                    else:
                        compiled_path = (
                            get_compiled_pdf_path(
                                resolved_root.base_dir,
                                requested_path,
                                state_root=resolved_root.state_root,
                            )
                            if want_compiled and requested_path.lower().endswith(".pdf")
                            else None
                        )
                        if compiled_path is not None:
                            path = compiled_path
                        else:
                            path, _ = resolve_safe_file(resolved_root.base_dir, requested_path)
                if not path.is_file():
                    raise ValueError("File is missing")
                size = path.stat().st_size
                preview = endpoint == "preview" or query.get("preview") == ["1"]
                if preview and size > MAX_ARTIFACT_BYTES:
                    raise ValueError("Figure preview exceeds 64 MiB; download the full file")
                if preview and path.suffix.lower() not in {
                    ".png",
                    ".jpg",
                    ".jpeg",
                    ".gif",
                    ".webp",
                    ".svg",
                }:
                    raise ValueError("Only saved figures can be previewed inline")
                self.send_response(200)
                self.send_header(
                    "Content-Type",
                    (mimetypes.guess_type(path.name)[0] or "application/octet-stream")
                    if preview
                    else "application/octet-stream",
                )
                self.send_header(
                    "Content-Disposition",
                    ("inline" if preview else "attachment")
                    + "; filename*=UTF-8''"
                    + quote(path.name),
                )
                self.send_header("Content-Length", str(size))
                for key, value in ARTIFACT_SECURITY_HEADERS.items():
                    self.send_header(key, value)
                self.end_headers()
                with path.open("rb") as stream:
                    while chunk := stream.read(64 * 1024):
                        self.wfile.write(chunk)
            else:
                raise WebApplicationError("Workspace endpoint not found", status=404)
        except _CLIENT_DISCONNECT_ERRORS:
            self.close_connection = True
            raise
        except (ValueError, OSError) as error:
            if getattr(self, "_headers_sent", False):
                self.close_connection = True
                return
            raise WebApplicationError(str(error), status=400) from error

    def _workspace_post(self, parsed, payload):
        workspace = self.server.application.workspace
        endpoint = parsed.path.removeprefix("/api/workspace/")
        try:
            query = parse_qs(parsed.query)
            space = self._one_value(query, "workspace") if "workspace" in query else "personal"
            workspace = self.server.application.workspaces.open(space)
            if endpoint.startswith("writing/"):
                from ..linked_folders import STUDY_ROOT_PREFIX, resolve_conversation_root
                from .writing_api import handle_writing_post

                raw_root = (
                    str(payload.get("root") or "").strip() if isinstance(payload, dict) else ""
                )
                if raw_root.startswith(STUDY_ROOT_PREFIX):
                    pid = str(payload.get("project_id") or payload.get("id") or "").strip()
                    resolved_root = resolve_conversation_root(workspace, pid, raw_root)
                    raise WebApplicationError(
                        f"Folder '{resolved_root.label}' is attached read-only", status=403
                    )
                result = handle_writing_post(workspace, space, endpoint, payload)
            elif endpoint == "workspaces":
                result = self.server.application.workspaces.create(payload)
            elif endpoint == "knowledge-source":
                result = workspace.knowledge.add(payload)
            elif endpoint == "knowledge-configure":
                result = workspace.knowledge.configure(payload)
            elif endpoint == "knowledge-refresh":
                result = workspace.knowledge.refresh()
            elif endpoint == "knowledge-selection":
                result = workspace.knowledge.set_selection(
                    payload.get("project"), payload.get("sources")
                )
            elif endpoint == "folders":
                result = workspace.add_folder(payload)
            elif endpoint == "folders/update":
                result = workspace.update_folder(payload)
            elif endpoint == "folders/remove":
                result = workspace.remove_folder(payload)
            elif endpoint == "folders/defaults":
                result = workspace.set_folder_defaults(payload)
            elif endpoint == "conversation-folders":
                result = workspace.set_conversation_folders(payload)
            elif endpoint == "collections":
                result = workspace.save_collection(payload)
            elif endpoint == "delete-collection":
                result = workspace.delete_collection(payload.get("id"), payload.get("confirm"))
            elif endpoint == "rename-conversation":
                result = workspace.rename_conversation(payload.get("project"), payload.get("name"))
            elif endpoint == "assign-collection":
                result = workspace.assign_collection(
                    payload.get("project"), payload.get("collection")
                )
            elif endpoint == "collection-file":
                result = workspace.collection_file(payload)
            elif endpoint == "settings":
                result = workspace.save_settings(payload)
            elif endpoint == "test":
                result = workspace.test_connection()
            elif endpoint == "api-settings":
                result = workspace.save_api(payload)
            elif endpoint == "models":
                result = workspace.models(payload.get("backend"))
            elif endpoint == "agent":
                result = workspace.select_agent(payload.get("project"), payload)
            elif endpoint == "explain-study":
                result = workspace.queue_study_report(
                    payload.get("project"), payload.get("campaign")
                )
            elif endpoint == "prepare-continuation":
                result = workspace.prepare_continuation(payload, self.server.application)
            elif endpoint in {"steer-study", "study-guidance"}:
                from ..research_continuation import steering, submit

                root = self.server.application.resolve_campaign(payload.get("campaign"))
                submitted = submit(root, payload.get("message"), key=payload.get("request_key"))
                result = dict(submitted, steering=steering(root))
            elif endpoint == "extend-study":
                result = self.server.application.extend_study(payload.get("campaign"), payload)
            elif endpoint == "study-limits":
                result = self.server.application.study_limits(payload.get("campaign"), payload)
            elif endpoint == "study-swarm-control":
                result = self.server.application.study_swarm_control(
                    payload.get("campaign"), payload
                )
            elif endpoint == "new-study":
                result = workspace.new_study(payload.get("project"))
            elif endpoint == "prepare":
                result = workspace.prepare(payload.get("project"), payload)
            elif endpoint == "simulations":
                result = workspace.start_simulation(payload.get("project"), payload)
            elif endpoint == "stop-simulation":
                result = workspace.stop_simulation(
                    payload.get("project"), payload.get("simulation")
                )
            elif endpoint == "classify-simulation":
                result = workspace.classify_simulation(
                    payload.get("project"), payload.get("simulation"), payload.get("kind")
                )
            elif endpoint == "delete-project":
                result = workspace.delete_project(payload.get("project"), payload)
            elif endpoint == "projects":
                result = workspace.create(payload)
            elif endpoint == "prepare-benchmark":
                result = workspace.prepare_benchmark(payload)
            elif endpoint == "grade-benchmark":
                result = workspace.grade_benchmark(payload)
            elif endpoint == "import-benchmark-reports":
                result = workspace.import_benchmark_reports(payload)
            elif endpoint == "start-benchmark-campaign":
                result = workspace.start_benchmark_campaign(payload)
            elif endpoint == "save-machine":
                result = workspace.save_machine(payload)
                self.server._machine_poll_at = 0
            elif endpoint == "prepare-machine":
                result = workspace.prepare_machine(payload.get("id"))
                self.server._machine_poll_at = 0
            elif endpoint == "check-machine":
                result = workspace.check_machine(payload.get("id"))
            elif endpoint == "refresh-machine":
                result = workspace.refresh_machine_availability(payload.get("id"))
            elif endpoint == "prepare-machine-chat":
                result = workspace.prepare_machine_chat(payload)
            elif endpoint == "cancel-machine-job":
                result = workspace.cancel_machine_job(payload.get("id"), payload.get("job"))
            elif endpoint == "fetch-remote-artifact":
                from ..research_service import ResearchService

                root = self.server.application.resolve_campaign(payload.get("campaign"))
                result = ResearchService(root).fetch_remote(
                    payload.get("experiment"), payload.get("path")
                )
            elif endpoint in {"message", "send"}:
                pid = payload.get("project") or payload.get("project_id")
                result = workspace.send(pid, payload)
            elif endpoint == "refs/promote":
                result = workspace.promote_ref(payload)
            elif endpoint == "btw/create":
                result = workspace.btw_create(payload, application=self.server.application)
            elif endpoint == "btw/close":
                result = workspace.btw_close(payload)
            elif endpoint == "steering-settings":
                result = workspace.save_steering_settings(payload)
            elif endpoint == "steer":
                result = workspace.steer(payload.get("project"), payload)
            elif endpoint == "cancel-steer":
                result = workspace.cancel_steer(payload.get("project"), payload)
            elif endpoint == "promote-steer":
                result = workspace.promote_steer(payload.get("project"), payload)
            elif endpoint == "swarm-launch":
                result = workspace.launch_swarm(payload.get("project"), payload)
            elif endpoint == "swarm-message":
                result = workspace.swarm_message(payload.get("project"), payload)
            elif endpoint == "swarm-control":
                result = workspace.swarm_control(payload.get("project"), payload)
            elif endpoint == "swarm-import":
                result = workspace.swarm_import(payload.get("project"), payload)
            elif endpoint == "stop":
                result = workspace.stop(payload.get("project"))
            elif endpoint == "brief":
                result = workspace.save_brief(payload.get("project"), payload)
            elif endpoint == "upload":
                result = workspace.upload(payload.get("project"), payload)
            elif endpoint == "install":
                result = workspace.start_install(payload)
            elif endpoint == "stop-install":
                result = workspace.stop_install(payload)
            elif endpoint == "tool-demo":
                result = workspace.run_tool_demo(payload)
            elif endpoint == "register-tool":
                result = workspace.register_tool(payload)
            elif endpoint == "launch":
                result = workspace.launch(payload.get("project"), payload, self.server.application)
            else:
                raise WebApplicationError("Workspace endpoint not found", status=404)
        except _CLIENT_DISCONNECT_ERRORS:
            self.close_connection = True
            raise
        except (ValueError, OSError, TypeError) as error:
            if getattr(self, "_headers_sent", False):
                self.close_connection = True
                return
            from ..workspace_agent import public_error
            from .workspace import load

            raise WebApplicationError(
                public_error(error, load(workspace.settings_path)), status=400
            ) from error
        self._json(result)

    def _artifact(self, token: str, relative: str) -> None:
        resource = self.server.application.artifact(token, relative)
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
        with resource.path.open("rb") as stream:
            while chunk := stream.read(64 * 1024):
                self.wfile.write(chunk)

    def _json(self, payload: Any, *, status: int = HTTPStatus.OK) -> None:
        body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        self._begin(status, "application/json; charset=utf-8", len(body), cache="no-store")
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
        default_engine=engine,
    )
    server = create_server(application, host=host, port=port, verbose=verbose)
    actual_port = server.server_address[1]
    url = f"http://{host}:{actual_port}/"
    print(f"Simjecture web interface: {url}", flush=True)
    print("Press Ctrl-C to stop the local interface; campaigns continue independently.", flush=True)
    if open_browser:
        threading.Timer(0.15, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever(poll_interval=0.25)
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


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
