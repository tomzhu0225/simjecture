"""Workspace HTTP GET and POST route handlers for the local Simjecture server."""

from __future__ import annotations

import copy
import mimetypes
import re
import shlex
import sys
import threading
import time
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, Protocol, cast
from urllib.parse import SplitResult, parse_qs, quote

from .errors import MAX_ARTIFACT_BYTES, WebApplicationError
from .projections import call_with_optional_status

if TYPE_CHECKING:
    from .server import SimjectureHTTPServer

CLIENT_DISCONNECT_ERRORS = (BrokenPipeError, ConnectionResetError, ConnectionAbortedError)
_PREVIEW_IMAGE_SUFFIXES = frozenset({".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg"})
_MACHINE_PROBE_TTL_SECONDS = 60.0
_MACHINE_PROBE_LOCK = threading.Lock()
_MACHINE_PROBE_CACHE: dict[str, tuple[int, Any, float, dict[str, Any]]] = {}


def _cached_probe_execution_backend(probe_fn: Any, backend: str = "bubblewrap") -> Any:
    now = time.monotonic()
    fn_id = id(probe_fn)
    with _MACHINE_PROBE_LOCK:
        cached = _MACHINE_PROBE_CACHE.get(backend)
        if (
            cached is not None
            and cached[0] == fn_id
            and cached[1] is probe_fn
            and (now - cached[2]) < _MACHINE_PROBE_TTL_SECONDS
        ):
            return copy.deepcopy(cached[3])
    result = probe_fn(backend)
    if isinstance(result, dict):
        with _MACHINE_PROBE_LOCK:
            _MACHINE_PROBE_CACHE[backend] = (
                fn_id,
                probe_fn,
                time.monotonic(),
                copy.deepcopy(result),
            )
    return result
_STUDY_LIVE_KEYS: tuple[str, ...] = (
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


class WorkspaceRouteHandler(Protocol):
    close_connection: bool
    wfile: Any

    def _http_server(self) -> SimjectureHTTPServer: ...
    def _json(self, payload: Any, *, status: int = ...) -> None: ...
    def _one_value(self, query: dict[str, list[str]], name: str) -> str: ...
    def _handle_study_writing_get(
        self, workspace: Any, endpoint: str, query: dict[str, list[str]]
    ) -> bool: ...
    def send_response(self, code: int, message: str | None = None) -> None: ...
    def send_header(self, keyword: str, value: str) -> None: ...
    def end_headers(self) -> None: ...


def _handle_study_get(
    handler: WorkspaceRouteHandler, query: dict[str, list[str]]
) -> None:
    from ..research_continuation import steering
    from ..research_finalization import working_report
    from ..study_status import study_status
    from . import application as app_mod
    from .workspace import load

    app = handler._http_server().application
    token = handler._one_value(query, "id")
    since = query.get("since", [None])[0]
    root = app.resolve_campaign(token)
    live_flag = bool(app_mod._is_live(root))
    revision = app._revision(None, root=root, live=live_flag)
    if since and since == revision:
        handler._json({"unchanged": True, "revision": revision})
        return
    status = cast(dict[str, Any], study_status(root))
    snapshot = call_with_optional_status(app.campaign_snapshot, token, status=status)
    result = working_report(root, status.get("finalization"))
    manifest = status.get("manifest")
    continuation = manifest.get("continuation") if isinstance(manifest, dict) else None
    handler._json(
        dict(
            revision=revision,
            snapshot=snapshot,
            live={k: status.get(k) for k in _STUDY_LIVE_KEYS},
            steering=steering(root),
            continuation=continuation,
            report=load(root / "research_report.json") | {"status": status["status"]},
            results=result.read_text(encoding="utf-8", errors="replace")[:100000] if result else "",
            results_path=result.relative_to(root).as_posix() if result else None,
        )
    )


def _handle_workspace_download(
    handler: WorkspaceRouteHandler,
    workspace: Any,
    endpoint: str,
    query: dict[str, list[str]],
    artifact_security_headers: Mapping[str, str],
) -> None:
    from ..linked_folders import STUDY_ROOT_PREFIX, resolve_conversation_root
    from ..workspace_agent import contained
    from ..writing_engine import get_compiled_pdf_path
    from .file_viewer import (
        _normalize_study_rel_path,
        is_visible_study_file,
        resolve_safe_file,
    )

    target_id = handler._one_value(query, "id")
    project = (
        workspace.collection_path(target_id)
        if endpoint == "collection-download"
        else workspace.directory(target_id)
    )
    requested_path = handler._one_value(query, "path")
    if len(query.get("root", [])) > 1:
        raise ValueError("Duplicate query parameter: root")
    root_param = query.get("root", [None])[0] or None
    want_compiled = query.get("compiled", [""])[0] in {"1", "true"}
    if endpoint == "simulation-file":
        from .jobs import read, resolve

        job = resolve(project, handler._one_value(query, "simulation"))
        root = (
            project / "files"
            if read(job / "request.json").get("kind") == "command"
            else job / "workspace"
        )
        if requested_path.startswith("__console__/"):
            name = requested_path.removeprefix("__console__/")
            if name != "output.log" and not re.fullmatch(r"output\.[0-9]{6}\.log\.gz", name):
                raise ValueError("Unknown console archive")
            if job.is_symlink() or not job.resolve().is_relative_to(project.resolve()):
                raise ValueError("Invalid artifact directory")
            candidate = job / name
            if candidate.is_symlink():
                raise ValueError("Symlinked workspace files cannot be served")
            path = contained(job, name)
        else:
            if root.is_symlink() or not root.resolve().is_relative_to(project.resolve()):
                raise ValueError("Invalid artifact directory")
            path, _ = resolve_safe_file(root, requested_path)
    elif endpoint == "collection-download":
        root = project / "files"
        if root.is_symlink() or not root.resolve().is_relative_to(project.resolve()):
            raise ValueError("Invalid artifact directory")
        path, _ = resolve_safe_file(root, requested_path)
    else:
        resolved_root = resolve_conversation_root(workspace, target_id, root_param)
        if resolved_root.root_id.startswith(STUDY_ROOT_PREFIX):
            if not is_visible_study_file(_normalize_study_rel_path(requested_path)):
                raise ValueError("File is not accessible in study files")
            path, clean_path = resolve_safe_file(resolved_root.base_dir, requested_path)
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
    _stream_workspace_file(handler, path, endpoint, query, artifact_security_headers)


def _stream_workspace_file(
    handler: WorkspaceRouteHandler,
    path: Any,
    endpoint: str,
    query: dict[str, list[str]],
    artifact_security_headers: Mapping[str, str],
) -> None:
    if not path.is_file():
        raise ValueError("File is missing")
    size = path.stat().st_size
    preview = endpoint == "preview" or query.get("preview") == ["1"]
    if preview and size > MAX_ARTIFACT_BYTES:
        raise ValueError("Figure preview exceeds 64 MiB; download the full file")
    if preview and path.suffix.lower() not in _PREVIEW_IMAGE_SUFFIXES:
        raise ValueError("Only saved figures can be previewed inline")
    handler.send_response(200)
    handler.send_header(
        "Content-Type",
        (mimetypes.guess_type(path.name)[0] or "application/octet-stream")
        if preview
        else "application/octet-stream",
    )
    handler.send_header(
        "Content-Disposition",
        ("inline" if preview else "attachment") + "; filename*=UTF-8''" + quote(path.name),
    )
    handler.send_header("Content-Length", str(size))
    for key, value in artifact_security_headers.items():
        handler.send_header(key, value)
    handler.end_headers()
    if getattr(handler, "command", "GET") == "HEAD":
        return
    with path.open("rb") as stream:
        while chunk := stream.read(64 * 1024):
            handler.wfile.write(chunk)


def _handle_knowledge_get(
    handler: WorkspaceRouteHandler,
    workspace: Any,
    space: str,
    endpoint: str,
    query: dict[str, list[str]],
    artifact_security_headers: Mapping[str, str],
) -> bool:
    if endpoint == "knowledge-status":
        handler._json(workspace.knowledge.status())
        return True
    if endpoint == "knowledge-access":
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
        handler._json(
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
        return True
    if endpoint == "knowledge-search":
        handler._json(
            workspace.knowledge.search(
                query.get("q", [""])[0],
                kind=query.get("kind", ["all"])[0],
                sources=query.get("source"),
                conversation=query.get("conversation", [None])[0],
            )
        )
        return True
    if endpoint == "knowledge-read":
        handler._json(
            workspace.knowledge.read(
                handler._one_value(query, "id"),
                revision=query.get("revision", [None])[0],
                chunk=query.get("chunk", [0])[0],
                conversation=query.get("conversation", [None])[0],
            )
        )
        return True
    if endpoint == "knowledge-original":
        name, body = workspace.knowledge.original(
            handler._one_value(query, "id"), handler._one_value(query, "revision")
        )
        handler.send_response(200)
        handler.send_header("Content-Type", "application/octet-stream")
        handler.send_header(
            "Content-Disposition", "attachment; filename*=UTF-8''" + quote(name)
        )
        handler.send_header("Content-Length", str(len(body)))
        for key, value in artifact_security_headers.items():
            handler.send_header(key, value)
        handler.end_headers()
        if getattr(handler, "command", "GET") != "HEAD":
            handler.wfile.write(body)
        return True
    return False


def _project_id_param(handler: WorkspaceRouteHandler, query: dict[str, list[str]]) -> str:
    return (
        handler._one_value(query, "project_id")
        if "project_id" in query
        else handler._one_value(query, "id")
    )


def _dispatch_workspace_get_item(
    handler: WorkspaceRouteHandler,
    workspace: Any,
    space: str,
    endpoint: str,
    query: dict[str, list[str]],
    artifact_security_headers: Mapping[str, str],
) -> bool:
    if endpoint == "folders":
        handler._json(workspace.folders(handler._one_value(query, "collection_id")))
    elif endpoint == "conversation-folders":
        handler._json(workspace.conversation_folders(_project_id_param(handler, query)))
    elif endpoint == "refs/candidates":
        q = query.get("q", [""])[0]
        handler._json(workspace.ref_candidates(_project_id_param(handler, query), query=q))
    elif endpoint == "btw/list":
        include_archived = query.get("include_archived", [""])[0] in {"1", "true", "yes"}
        handler._json(
            workspace.btw_list(
                _project_id_param(handler, query), include_archived=include_archived
            )
        )
    elif endpoint == "collections":
        handler._json(workspace.collections())
    elif endpoint == "collection":
        handler._json(workspace.collection(handler._one_value(query, "id")))
    elif endpoint == "project":
        handler._json(workspace.project(handler._one_value(query, "id")))
    elif endpoint == "simulation":
        handler._json(
            workspace.simulation(
                handler._one_value(query, "id"), handler._one_value(query, "simulation")
            )
        )
    elif endpoint == "file-content":
        handler._json(
            workspace.file_view(
                handler._one_value(query, "id"),
                handler._one_value(query, "path"),
                source=query.get("source", ["files"])[0],
                simulation=query.get("simulation", [None])[0],
                workspace_space=space,
                against=query.get("against", [None])[0] or None,
                root=query.get("root", [None])[0] or None,
                compiled=query.get("compiled", [""])[0] in {"1", "true"},
            )
        )
    elif endpoint == "swarms":
        handler._json({"swarms": workspace.swarms(handler._one_value(query, "id"))})
    elif endpoint == "swarm":
        handler._json(
            workspace.swarm_detail(
                handler._one_value(query, "id"),
                handler._one_value(query, "swarm"),
            )
        )
    elif endpoint in {"file", "preview", "simulation-file", "collection-download"}:
        _handle_workspace_download(handler, workspace, endpoint, query, artifact_security_headers)
    else:
        return False
    return True


def handle_workspace_get(
    handler: WorkspaceRouteHandler,
    parsed: SplitResult,
    *,
    artifact_security_headers: Mapping[str, str],
) -> None:
    query = parse_qs(parsed.query)
    endpoint = parsed.path.removeprefix("/api/workspace/")
    srv = handler._http_server()
    try:
        space = handler._one_value(query, "workspace") if "workspace" in query else "personal"
        workspace = srv.application.workspaces.open(space)
        if endpoint.startswith("writing/"):
            from .writing_api import handle_writing_get

            if not handler._handle_study_writing_get(workspace, endpoint, query):
                handle_writing_get(handler, workspace, space, endpoint, query)
        elif endpoint == "bootstrap":
            from .. import __version__
            from ..computer_use.browser_launch import record_client_browser

            if srv.application.allow_mutations and not getattr(workspace, "hosted", False):
                headers = getattr(handler, "headers", None)
                ua = headers.get("User-Agent", "") if headers is not None else ""
                host_hdr = headers.get("Host", "") if headers is not None else ""
                record_client_browser(workspace.root / "computer-use", ua, host_hdr)
            if srv.application.allow_mutations and space == "personal":
                srv.application.sync_cli_studies(workspace)
            handler._json(
                dict(
                    version=__version__,
                    settings=workspace.settings(),
                    projects=workspace.projects(),
                    collections=workspace.collections(),
                    workspaces=srv.application.workspaces.list(),
                    workspace_id=space,
                    control_token=srv.control_token,
                    allow_mutations=srv.application.allow_mutations,
                    knowledge_available=True,
                )
            )
        elif endpoint == "update-check":
            from ..update_check import check_for_update

            if getattr(workspace, "hosted", False):
                raise WebApplicationError("Update check is disabled in hosted mode", status=403)
            force_raw = (query.get("force", ["0"])[0] or "").strip().lower()
            force = force_raw in {"1", "true", "yes"}
            preview = query.get("include_preview", []) == ["1"]
            handler._json(check_for_update(force=force, include_preview=preview))
        elif endpoint == "update-status":
            from ..update_check import get_update_job_status

            if getattr(workspace, "hosted", False):
                raise WebApplicationError("Updates are disabled in hosted mode", status=403)
            handler._json(get_update_job_status())
        elif _handle_knowledge_get(
            handler, workspace, space, endpoint, query, artifact_security_headers
        ) or _dispatch_workspace_get_item(
            handler, workspace, space, endpoint, query, artifact_security_headers
        ):
            pass
        elif endpoint == "tools":
            handler._json(workspace.catalogue())
        elif endpoint == "tool-progress":
            handler._json(workspace.tool_progress(handler._one_value(query, "name")))
        elif endpoint == "benchmarks":
            handler._json(workspace.benchmark_catalogue())
        elif endpoint == "machines":
            handler._json(workspace.machines())
        elif endpoint == "machine-jobs":
            handler._json(workspace.machine_jobs(handler._one_value(query, "id")))
        elif endpoint == "machine":
            from ..execution import probe_execution_backend

            handler._json(_cached_probe_execution_backend(probe_execution_backend, "bubblewrap"))
        elif endpoint == "computer-use-status":
            handler._json(workspace.computer_use_status())
        elif endpoint == "continuation-preview":
            from ..research_continuation import preview

            root = srv.application.resolve_campaign(handler._one_value(query, "id"))
            handler._json(preview(root))
        elif endpoint == "study":
            _handle_study_get(handler, query)
        elif endpoint == "study-experiment":
            token = handler._one_value(query, "id")
            exp_id = handler._one_value(query, "experiment")
            try:
                handler._json(srv.application.study_experiment(token, exp_id))
            except (FileNotFoundError, LookupError) as error:
                raise WebApplicationError(str(error), status=404) from error
        else:
            raise WebApplicationError("Workspace endpoint not found", status=404)
    except CLIENT_DISCONNECT_ERRORS:
        handler.close_connection = True
        raise
    except (ValueError, OSError) as error:
        if getattr(handler, "_headers_sent", False):
            handler.close_connection = True
            return
        raise WebApplicationError(str(error), status=400) from error


_UNHANDLED = object()


def _dispatch_workspace_post_org(
    handler: WorkspaceRouteHandler,
    workspace: Any,
    space: str,
    endpoint: str,
    payload: dict[str, Any],
) -> Any:
    srv = handler._http_server()
    if endpoint.startswith("writing/"):
        from ..linked_folders import STUDY_ROOT_PREFIX, resolve_conversation_root
        from .writing_api import handle_writing_post

        raw_root = str(payload.get("root") or "").strip() if isinstance(payload, dict) else ""
        if raw_root.startswith(STUDY_ROOT_PREFIX):
            pid = str(payload.get("project_id") or payload.get("id") or "").strip()
            resolved_root = resolve_conversation_root(workspace, pid, raw_root)
            raise WebApplicationError(
                f"Folder '{resolved_root.label}' is attached read-only", status=403
            )
        return handle_writing_post(workspace, space, endpoint, payload)
    if endpoint == "workspaces":
        return srv.application.workspaces.create(payload)
    if endpoint == "knowledge-source":
        return workspace.knowledge.add(payload)
    if endpoint == "knowledge-configure":
        return workspace.knowledge.configure(payload)
    if endpoint == "knowledge-refresh":
        return workspace.knowledge.refresh()
    if endpoint == "knowledge-selection":
        return workspace.knowledge.set_selection(payload.get("project"), payload.get("sources"))
    if endpoint == "folders":
        return workspace.add_folder(payload)
    if endpoint == "folders/update":
        return workspace.update_folder(payload)
    if endpoint == "folders/remove":
        return workspace.remove_folder(payload)
    if endpoint == "folders/defaults":
        return workspace.set_folder_defaults(payload)
    if endpoint == "conversation-folders":
        return workspace.set_conversation_folders(payload)
    if endpoint == "collections":
        return workspace.save_collection(payload)
    if endpoint == "delete-collection":
        return workspace.delete_collection(payload.get("id"), payload.get("confirm"))
    if endpoint == "rename-conversation":
        return workspace.rename_conversation(payload.get("project"), payload.get("name"))
    if endpoint == "assign-collection":
        return workspace.assign_collection(payload.get("project"), payload.get("collection"))
    if endpoint == "collection-file":
        return workspace.collection_file(payload)
    if endpoint == "settings":
        return workspace.save_settings(payload)
    if endpoint == "update-apply":
        from ..update_check import is_preview_version, start_background_upgrade

        if getattr(workspace, "hosted", False):
            raise WebApplicationError("Updates are disabled in hosted mode", status=403)
        channel = payload.get("channel", "stable")
        confirmed = payload.get("confirm_version")
        if channel == "preview":
            if not is_preview_version(confirmed):
                raise ValueError("Confirm the exact experimental version to install.")
        elif channel != "stable" or "confirm_version" in payload:
            raise ValueError("Choose a stable update or explicitly confirm a preview.")
        return start_background_upgrade(
            confirmed_preview=confirmed,
            on_success=getattr(srv, "_restart_handler", None),
        )
    if endpoint == "computer-use-settings":
        return workspace.save_computer_use_settings(payload)
    if endpoint == "computer-use-permission":
        return workspace.set_computer_use_permission(payload.get("project"), payload)
    if endpoint == "computer-use-revoke":
        return workspace.revoke_computer_use(payload)
    if endpoint == "test":
        return workspace.test_connection()
    if endpoint == "api-settings":
        return workspace.save_api(payload)
    if endpoint == "models":
        return workspace.models(payload.get("backend"))
    if endpoint == "agent":
        return workspace.select_agent(payload.get("project"), payload)
    return _UNHANDLED


def _dispatch_workspace_post_compute(
    handler: WorkspaceRouteHandler,
    workspace: Any,
    endpoint: str,
    payload: dict[str, Any],
) -> Any:
    srv = handler._http_server()
    if endpoint == "explain-study":
        return workspace.queue_study_report(payload.get("project"), payload.get("campaign"))
    if endpoint == "prepare-continuation":
        return workspace.prepare_continuation(payload, srv.application)
    if endpoint in {"steer-study", "study-guidance"}:
        from ..research_continuation import steering, submit

        root = srv.application.resolve_campaign(payload.get("campaign"))
        submitted = submit(root, payload.get("message"), key=payload.get("request_key"))
        return dict(submitted, steering=steering(root))
    if endpoint == "extend-study":
        return srv.application.extend_study(payload.get("campaign"), payload)
    if endpoint == "study-limits":
        return srv.application.study_limits(payload.get("campaign"), payload)
    if endpoint == "study-swarm-control":
        return srv.application.study_swarm_control(payload.get("campaign"), payload)
    if endpoint == "new-study":
        return workspace.new_study(payload.get("project"))
    if endpoint == "prepare":
        return workspace.prepare(payload.get("project"), payload)
    if endpoint == "simulations":
        return workspace.start_simulation(payload.get("project"), payload)
    if endpoint == "stop-simulation":
        return workspace.stop_simulation(payload.get("project"), payload.get("simulation"))
    if endpoint == "classify-simulation":
        return workspace.classify_simulation(
            payload.get("project"), payload.get("simulation"), payload.get("kind")
        )
    if endpoint == "delete-project":
        return workspace.delete_project(payload.get("project"), payload)
    if endpoint == "projects":
        return workspace.create(payload)
    if endpoint == "prepare-benchmark":
        return workspace.prepare_benchmark(payload)
    if endpoint == "grade-benchmark":
        return workspace.grade_benchmark(payload)
    if endpoint == "import-benchmark-reports":
        return workspace.import_benchmark_reports(payload)
    if endpoint == "start-benchmark-campaign":
        return workspace.start_benchmark_campaign(payload)
    if endpoint == "save-machine":
        result = workspace.save_machine(payload)
        srv._machine_poll_at = 0
        return result
    if endpoint == "prepare-machine":
        result = workspace.prepare_machine(payload.get("id"))
        srv._machine_poll_at = 0
        return result
    if endpoint == "check-machine":
        return workspace.check_machine(payload.get("id"))
    if endpoint == "refresh-machine":
        return workspace.refresh_machine_availability(payload.get("id"))
    if endpoint == "prepare-machine-chat":
        return workspace.prepare_machine_chat(payload)
    if endpoint == "cancel-machine-job":
        return workspace.cancel_machine_job(payload.get("id"), payload.get("job"))
    if endpoint == "fetch-remote-artifact":
        from ..research_service import ResearchService

        root = srv.application.resolve_campaign(payload.get("campaign"))
        experiment = payload.get("experiment")
        rel_path = payload.get("path")
        if not isinstance(experiment, str) or not isinstance(rel_path, str):
            raise ValueError("experiment and path are required")
        return ResearchService(root).fetch_remote(experiment, rel_path)
    return _UNHANDLED


def _dispatch_workspace_post_turns(
    handler: WorkspaceRouteHandler,
    workspace: Any,
    endpoint: str,
    payload: dict[str, Any],
) -> Any:
    srv = handler._http_server()
    if endpoint in {"message", "send"}:
        pid = payload.get("project") or payload.get("project_id")
        return workspace.send(pid, payload)
    if endpoint == "prewarm":
        target = (
            payload.get("id")
            if "id" in payload
            else (payload.get("project") or payload.get("project_id"))
        )
        return workspace.prewarm(target)
    if endpoint == "refs/promote":
        return workspace.promote_ref(payload)
    if endpoint == "btw/create":
        return workspace.btw_create(payload, application=srv.application)
    if endpoint == "btw/close":
        return workspace.btw_close(payload)
    if endpoint == "steering-settings":
        return workspace.save_steering_settings(payload)
    if endpoint == "steer":
        return workspace.steer(payload.get("project"), payload)
    if endpoint == "cancel-steer":
        return workspace.cancel_steer(payload.get("project"), payload)
    if endpoint == "promote-steer":
        return workspace.promote_steer(payload.get("project"), payload)
    if endpoint == "swarm-launch":
        return workspace.launch_swarm(payload.get("project"), payload)
    if endpoint == "swarm-message":
        return workspace.swarm_message(payload.get("project"), payload)
    if endpoint == "swarm-control":
        return workspace.swarm_control(payload.get("project"), payload)
    if endpoint == "swarm-import":
        return workspace.swarm_import(payload.get("project"), payload)
    if endpoint == "stop":
        return workspace.stop(payload.get("project"))
    if endpoint == "brief":
        return workspace.save_brief(payload.get("project"), payload)
    if endpoint == "upload":
        return workspace.upload(payload.get("project"), payload)
    if endpoint == "install":
        return workspace.start_install(payload)
    if endpoint == "stop-install":
        return workspace.stop_install(payload)
    if endpoint == "tool-demo":
        return workspace.run_tool_demo(payload)
    if endpoint == "register-tool":
        return workspace.register_tool(payload)
    if endpoint == "launch":
        return workspace.launch(payload.get("project"), payload, srv.application)
    return _UNHANDLED


def handle_workspace_post(
    handler: WorkspaceRouteHandler,
    parsed: SplitResult,
    payload: dict[str, Any],
) -> None:
    srv = handler._http_server()
    workspace = srv.application.workspace
    endpoint = parsed.path.removeprefix("/api/workspace/")
    try:
        query = parse_qs(parsed.query)
        space = handler._one_value(query, "workspace") if "workspace" in query else "personal"
        workspace = srv.application.workspaces.open(space)
        result = _dispatch_workspace_post_org(handler, workspace, space, endpoint, payload)
        if result is _UNHANDLED:
            result = _dispatch_workspace_post_compute(handler, workspace, endpoint, payload)
        if result is _UNHANDLED:
            result = _dispatch_workspace_post_turns(handler, workspace, endpoint, payload)
        if result is _UNHANDLED:
            raise WebApplicationError("Workspace endpoint not found", status=404)
    except CLIENT_DISCONNECT_ERRORS:
        handler.close_connection = True
        raise
    except (ValueError, OSError, TypeError) as error:
        if getattr(handler, "_headers_sent", False):
            handler.close_connection = True
            return
        from ..workspace_agent import public_error
        from .workspace import load

        raise WebApplicationError(
            public_error(error, load(workspace.settings_path)), status=400
        ) from error
    handler._json(result)


__all__ = [
    "CLIENT_DISCONNECT_ERRORS",
    "WorkspaceRouteHandler",
    "handle_workspace_get",
    "handle_workspace_post",
]
