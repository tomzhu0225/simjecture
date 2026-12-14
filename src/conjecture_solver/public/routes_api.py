"""JSON API, job artifact, workspace, and GitHub OAuth routes for hosted trials."""

from __future__ import annotations

import asyncio
import contextlib
import hmac
import json
import shutil
import time
from collections import OrderedDict
from collections.abc import AsyncIterator, Callable
from typing import Any

from .. import __version__
from .native import OUTPUTS
from .showcase import is_showcase_id, is_showcase_study_id
from .store import LimitReached
from .worker import DEFAULT_HYPOTHESIS

AVATAR_CACHE_MAX_ENTRIES = 256
AVATAR_CACHE_TTL_SECONDS = 3600.0
SSE_POLL_INTERVAL_SECONDS = 0.15
SSE_KEEPALIVE_INTERVAL_SECONDS = 15.0


def _fallback_project_stream_state(store: Any, project_id: str, owner: str) -> dict[str, Any]:
    with store.connect() as db:
        proj = db.execute(
            "SELECT id FROM projects WHERE id=? AND deleting=0 "
            "AND EXISTS (SELECT 1 FROM visitors WHERE id=? AND expired=0 AND retiring=0) "
            "AND " + store.owner_clause(),
            (project_id, owner, owner, owner),
        ).fetchone()
        if not proj:
            raise LookupError("Project not found")
        job = db.execute(
            "SELECT id,status FROM jobs WHERE project=? AND deleted=0 "
            "ORDER BY created DESC, id DESC LIMIT 1",
            (project_id,),
        ).fetchone()
    job_id = job["id"] if job else None
    status = job["status"] if job else None
    running = status in {"queued", "running"}
    raw_events = store.events(job_id) if job_id else []
    preview = ""
    filtered: list[dict[str, Any]] = []
    for ev in raw_events:
        if ev.get("kind") == "preview":
            preview = str(ev.get("text") or "")
        else:
            filtered.append(ev)
    last_id = raw_events[-1]["id"] if raw_events else 0
    return {
        "project_id": project_id,
        "running": running,
        "job_id": job_id,
        "status": status,
        "revision": f"{job_id}:{status}:{last_id}:{len(preview)}",
        "preview": preview,
        "activity": (
            {"label": "Waiting in queue" if status == "queued" else "Thinking", "detail": ""}
            if running
            else None
        ),
        "events": filtered[-20:],
    }


class _BoundedAvatarCache:
    def __init__(
        self,
        *,
        max_entries: int = AVATAR_CACHE_MAX_ENTRIES,
        ttl_seconds: float = AVATAR_CACHE_TTL_SECONDS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.max_entries = max(1, max_entries)
        self.ttl_seconds = ttl_seconds
        self._clock = clock
        self._entries: OrderedDict[str, tuple[float, bytes, str]] = OrderedDict()

    def get(self, key: str) -> tuple[bytes, str] | None:
        entry = self._entries.get(key)
        if entry is None:
            return None
        ts, body, media_type = entry
        if self._clock() - ts > self.ttl_seconds:
            self._entries.pop(key, None)
            return None
        self._entries.move_to_end(key)
        return body, media_type

    def set(self, key: str, body: bytes, media_type: str) -> None:
        now = self._clock()
        self._entries[key] = (now, body, media_type)
        self._entries.move_to_end(key)
        if len(self._entries) >= self.max_entries:
            expired = [k for k, (ts, _, _) in self._entries.items() if now - ts > self.ttl_seconds]
            for k in expired:
                self._entries.pop(k, None)
        while len(self._entries) > self.max_entries:
            self._entries.popitem(last=False)

    def __len__(self) -> int:
        return len(self._entries)

    def __contains__(self, key: object) -> bool:
        return key in self._entries


def register_api_routes(
    app: Any,
    *,
    store: Any,
    settings: Any,
    ready: Any,
    login: Any,
    workspace: Any,
    lifecycle: Any,
    visitor: Any,
    owned: Any,
    public_job: Any,
    artifact_response: Any,
    client_ip: Any,
    set_session_cookie: Any,
    clear_session_cookies: Any,
    set_oauth_cookie: Any,
    map_workspace_error: Any,
    headers: dict[str, str],
    cookie_name: str,
    oauth_cookie_name: str,
) -> None:
    from fastapi import HTTPException, Request
    from fastapi.responses import (
        FileResponse,
        JSONResponse,
        RedirectResponse,
        Response,
        StreamingResponse,
    )
    from pydantic import BaseModel, ConfigDict, Field

    class SessionInput(BaseModel):
        model_config = ConfigDict(extra="forbid")
        invitation: str = Field(default="", max_length=128)

    class JobInput(BaseModel):
        model_config = ConfigDict(extra="forbid")
        mode: str = Field(pattern="^(research|reproduce)$")
        hypothesis: str = Field(default=DEFAULT_HYPOTHESIS, min_length=16, max_length=32000)

    api_headers = {**headers, "Cache-Control": "no-store"}

    def notify_dispatcher() -> None:
        callback = getattr(app.state, "wake_dispatcher", None)
        if callable(callback):
            callback()

    def health() -> dict[str, Any]:
        return {
            "status": "ok",
            "service": "simjecture-public",
            "version": __version__,
            "execution_policy": "trusted-templates",
        }

    def bootstrap(request: Any) -> dict[str, Any]:
        p = settings()
        row = store.visitor(request.cookies.get(cookie_name))
        rows = workspace.campaigns(row["id"]) if row else []
        return {
            "research_ready": ready(),
            "default_hypothesis": DEFAULT_HYPOTHESIS,
            "wall_seconds": p.get("wall_seconds", 600),
            "max_active_jobs": p.get("max_active_jobs", 2),
            "experiments_per_job": p.get("experiments_per_job", 6),
            "daily_jobs": p.get("daily_jobs", 2),
            "invitation_required": bool(p.get("invitation")),
            "execution_policy": "trusted-templates",
            "allow_mutations": False,
            "modes": ["minimal"],
            "selected_campaign": rows[0]["id"] if rows else None,
            "campaigns": rows,
        }

    def new_session(request: Any, payload: Any) -> Any:
        p = settings()
        if p.get("invitation") and not hmac.compare_digest(payload.invitation, p["invitation"]):
            raise HTTPException(403, "A valid preview invitation is required")
        old = store.visitor(request.cookies.get(cookie_name))
        if old:
            return {"csrf_token": old["csrf"]}
        max_per_day = max(1, int(p.get("daily_visitors", 10)))
        try:
            token, row = store.create_visitor(client_ip(request), max_per_day=max_per_day)
        except LimitReached as error:
            return JSONResponse(
                {"detail": str(error), "login_available": login.ready()},
                status_code=429,
            )
        response = JSONResponse({"csrf_token": row["csrf"]})
        set_session_cookie(response, token)
        return response

    def me(request: Any) -> dict[str, Any]:
        row = visitor(request)
        return {
            "csrf_token": row["csrf"],
            "jobs": [public_job(j) for j in store.jobs(row["id"])],
            "hosting": workspace.hosting(row["id"]),
        }

    def enqueue(request: Any, payload: Any) -> dict[str, Any]:
        row = visitor(request, mutation=True)
        if payload.mode == "research" and not ready():
            raise HTTPException(
                503,
                "AI investigations are currently unavailable. Numerical demos are available.",
            )
        p = settings()
        # No job may silently enter the queue after the global disk budget is exhausted.
        if shutil.disk_usage(store.root).free < p.get("minimum_free_bytes", 1024**3):
            raise HTTPException(503, "Hosted storage is temporarily full")
        hypothesis = payload.hypothesis if payload.mode == "research" else DEFAULT_HYPOTHESIS
        job = store.enqueue(
            row["id"],
            payload.mode,
            hypothesis,
            wall_seconds=0
            if workspace.is_owner(row["id"])
            else min(1800, p.get("wall_seconds", 600)),
            daily_jobs=p.get("daily_jobs", 2),
            max_queue=p.get("max_queue", 20),
            limits=workspace.limits(row["id"]),
            privileged=workspace.is_owner(row["id"]),
        )
        notify_dispatcher()
        return public_job(job)

    def detail(request: Any, identifier: str) -> dict[str, Any]:
        job = owned(request, identifier)
        return public_job(job)

    def events(request: Any, identifier: str, after: int = 0) -> dict[str, Any]:
        owned(request, identifier)
        return {"events": store.events(identifier, after=max(0, after))}

    def cancel(request: Any, identifier: str) -> dict[str, Any]:
        row = visitor(request, mutation=True)
        job = store.cancel(identifier, row["id"])
        if not job:
            raise HTTPException(404, "Investigation not found")
        notify_dispatcher()
        return public_job(job)

    def heartbeat(request: Any, payload: dict[str, Any]) -> Any:
        row = visitor(request, mutation=True)
        if set(payload) != {"lease"}:
            raise HTTPException(400, "Invalid page lease")
        try:
            return lifecycle.lease(row["id"], payload["lease"])
        except Exception as error:
            raise map_workspace_error(error) from None

    def leave(request: Any, payload: dict[str, Any]) -> Any:
        row = visitor(request)
        if (
            set(payload) != {"lease", "csrf"}
            or not isinstance(payload["csrf"], str)
            or not hmac.compare_digest(payload["csrf"], row["csrf"])
        ):
            raise HTTPException(403, "Session expired; reload the page and try again")
        try:
            return lifecycle.lease(row["id"], payload["lease"], leaving=True)
        except Exception as error:
            raise map_workspace_error(error) from None

    def artifacts(request: Any, identifier: str) -> dict[str, Any]:
        owned(request, identifier)
        from ..research_service import ResearchService

        directory = store.root / "jobs" / identifier / "study"
        if not (directory / "research.json").exists():
            return {"artifacts": []}
        service = ResearchService(directory)
        files = []
        for experiment in service._all("experiments"):
            for name, meta in experiment.get("artifacts", {}).items():
                if name not in OUTPUTS and not name.startswith("generated/"):
                    continue
                files.append({"experiment": experiment["id"], "name": name, **meta})
        return {"artifacts": files}

    def download(request: Any, identifier: str, experiment: str, name: str) -> Any:
        job = owned(request, identifier)
        if name not in OUTPUTS and not name.startswith("generated/"):
            raise HTTPException(404, "Artifact not found")
        try:
            path = workspace.artifact(
                identifier, f"experiments/{experiment}/workspace/{name}", job["owner"]
            )
        except (ValueError, OSError, LookupError):
            raise HTTPException(404, "Artifact not found") from None
        return FileResponse(
            path,
            filename=path.name,
            media_type="image/png"
            if name.endswith(".png")
            else "application/zip"
            if name.endswith(".zip")
            else "application/json",
            headers=api_headers,
        )

    def workspace_writing_get(request: Any, endpoint: str) -> Any:
        if not workspace.writing_enabled():
            raise HTTPException(404, "Writing plugin is not enabled on this host")
        query = dict(request.query_params)
        target_pid = query.get("project_id") or query.get("id") or ""
        is_showcase_req = is_showcase_id(target_pid)
        row = (
            store.visitor(request.cookies.get(cookie_name))
            if is_showcase_req
            else visitor(request)
        )
        owner_id = row["id"] if row else ""
        try:
            from urllib.parse import quote

            from .organization import Organization
            from .workspace_writing import hosted_writing_get

            organization = (
                Organization(store, owner_id, query.get("workspace", "personal"))
                if owner_id
                else None
            )
            result = hosted_writing_get(
                workspace,
                query.get("workspace", "personal"),
                endpoint,
                query,
                owner_id,
                organization,
            )
            if endpoint == "pdf-page":
                png_path, filename = result
                return FileResponse(
                    png_path,
                    media_type="image/png",
                    headers={
                        "Content-Disposition": f"inline; filename*=UTF-8''{quote(filename)}",
                        "Cache-Control": "public, max-age=300"
                        if is_showcase_req
                        else "private, max-age=60",
                        "X-Content-Type-Options": "nosniff",
                        "Content-Security-Policy": "default-src 'none'; sandbox",
                    },
                )
            if is_showcase_req:
                return JSONResponse(result, headers={"Cache-Control": "public, max-age=120"})
            return result
        except LimitReached:
            raise
        except Exception as error:
            from ..web.application import WebApplicationError

            if isinstance(error, WebApplicationError):
                return JSONResponse(
                    error.payload or {"detail": str(error)}, status_code=error.status
                )
            raise map_workspace_error(error) from None

    def workspace_writing_post(request: Any, endpoint: str, payload: dict[str, Any]) -> Any:
        if not workspace.writing_enabled():
            raise HTTPException(404, "Writing plugin is not enabled on this host")
        target_pid = payload.get("project_id") or payload.get("id") or ""
        is_showcase_diff = endpoint == "diff" and is_showcase_id(target_pid)
        row = (
            store.visitor(request.cookies.get(cookie_name))
            if is_showcase_diff
            else visitor(request, mutation=True)
        )
        owner_id = row["id"] if row else ""
        try:
            from .organization import Organization
            from .workspace_writing import hosted_writing_post

            space = request.query_params.get("workspace", "personal")
            organization = Organization(store, owner_id, space) if owner_id else None
            return hosted_writing_post(workspace, space, endpoint, payload, owner_id, organization)
        except LimitReached:
            raise
        except Exception as error:
            from ..web.application import WebApplicationError

            if isinstance(error, WebApplicationError):
                return JSONResponse(
                    error.payload or {"detail": str(error)}, status_code=error.status
                )
            raise map_workspace_error(error) from None

    def workspace_get(request: Any, name: str) -> Any:
        query = dict(request.query_params)
        target_id = query.get("id", "")
        is_public_showcase = (
            name == "showcases"
            or (
                name
                in {
                    "project",
                    "simulation",
                    "file-content",
                    "swarms",
                    "swarm",
                    "file",
                    "preview",
                    "simulation-file",
                }
                and is_showcase_id(target_id)
            )
            or (name in {"study", "study-experiment"} and is_showcase_study_id(target_id))
        )
        row = (
            store.visitor(request.cookies.get(cookie_name))
            if is_public_showcase
            else visitor(request)
        )
        owner_id = row["id"] if row else ""
        csrf = row["csrf"] if row else ""
        try:
            if is_public_showcase:
                if name in {"file", "preview", "simulation-file"}:
                    if name == "simulation-file":
                        path = workspace.showcase.simulation_file(
                            target_id, query.get("simulation", ""), query.get("path", "")
                        )
                        resp = artifact_response(path, preview=query.get("preview") == "1")
                    else:
                        path = workspace.showcase.project_file(target_id, query.get("path", ""))
                        resp = artifact_response(path, preview=name == "preview")
                    resp.headers["Cache-Control"] = "public, max-age=300"
                    return resp
                result = workspace.get(name, query, owner_id, csrf)
                return JSONResponse(result, headers={"Cache-Control": "public, max-age=120"})

            from .organization import Organization

            organization = Organization(store, owner_id, query.get("workspace", "personal"))
            if name in {"file", "preview", "simulation-file"}:
                organization.conversation(query.get("id"))
                p = workspace.require_project(query.get("id"), owner_id)
                if name == "simulation-file":
                    job_id, _, exp_id = query.get("simulation", "").partition(".")
                    job = workspace.require_job(job_id, owner_id)
                    if job["project"] != p["id"]:
                        raise LookupError("Simulation not found")
                    path = workspace.artifact(
                        job_id, f"experiments/{exp_id}/workspace/{query.get('path', '')}", owner_id
                    )
                    return artifact_response(path, preview=query.get("preview") == "1")
                path = workspace.project_file(p["id"], query.get("path", ""), owner_id)
                return artifact_response(path, preview=name == "preview")
            return workspace.get(name, query, owner_id, csrf)
        except LimitReached:
            raise
        except Exception as error:
            raise map_workspace_error(error) from None

    def workspace_post(request: Any, name: str, payload: dict[str, Any]) -> Any:
        row = visitor(request, mutation=True)
        if name in {"message", "prepare", "launch", "explain-study"} and not ready():
            raise HTTPException(503, "The shared agent connection is unavailable")
        try:
            return workspace.post(
                name, payload, row["id"], request.query_params.get("workspace", "personal")
            )
        except LimitReached:
            raise
        except Exception as error:
            raise map_workspace_error(error) from None

    def _load_stream_state(project_id: str, owner_id: str) -> dict[str, Any]:
        fn: Any = getattr(workspace, "project_stream_state", None)
        if fn is not None:
            return dict(fn(project_id, owner_id))
        return _fallback_project_stream_state(store, project_id, owner_id)

    async def workspace_project_stream(request: Any) -> Any:
        query_pid = request.query_params.get("id", "")
        if is_showcase_id(query_pid):
            payload = {
                "project_id": query_pid,
                "running": False,
                "job_id": None,
                "status": "completed",
                "revision": f"showcase:{query_pid}",
                "preview": "",
                "activity": None,
                "events": [],
            }

            async def showcase_done_stream() -> AsyncIterator[str]:
                yield f"event: done\ndata: {json.dumps(payload, separators=(',', ':'))}\n\n"

            return StreamingResponse(
                showcase_done_stream(),
                media_type="text/event-stream",
                headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
            )

        def _init_stream() -> tuple[str, str, dict[str, Any]]:
            row = visitor(request)
            query = dict(request.query_params)
            project_id = query.get("id", "")
            space = query.get("workspace", "personal")
            from .organization import Organization

            organization = Organization(store, row["id"], space)
            conv = organization.conversation(project_id)
            state = _load_stream_state(conv["id"], row["id"])
            return conv["id"], row["id"], state

        try:
            project_id, owner_id, initial_state = await asyncio.to_thread(_init_stream)
        except (HTTPException, LimitReached):
            raise
        except Exception as error:
            raise map_workspace_error(error) from None

        poll_interval = float(getattr(app.state, "sse_poll_interval", SSE_POLL_INTERVAL_SECONDS))
        keepalive_interval = float(
            getattr(app.state, "sse_keepalive_interval", SSE_KEEPALIVE_INTERVAL_SECONDS)
        )

        async def event_stream() -> AsyncIterator[str]:
            state = initial_state
            last_emit = time.monotonic()
            if not state.get("running"):
                yield f"event: done\ndata: {json.dumps(state, separators=(',', ':'))}\n\n"
                return
            last_revision = str(state.get("revision", ""))
            yield f"event: update\ndata: {json.dumps(state, separators=(',', ':'))}\n\n"
            while True:
                await asyncio.sleep(poll_interval)
                if await request.is_disconnected():
                    return
                try:
                    state = await asyncio.to_thread(_load_stream_state, project_id, owner_id)
                except (LookupError, PermissionError):
                    payload = {"project_id": project_id, "running": False, "job_id": None}
                    yield f"event: done\ndata: {json.dumps(payload, separators=(',', ':'))}\n\n"
                    return
                if not state.get("running"):
                    yield f"event: done\ndata: {json.dumps(state, separators=(',', ':'))}\n\n"
                    return
                revision = str(state.get("revision", ""))
                now = time.monotonic()
                if revision != last_revision:
                    last_revision = revision
                    last_emit = now
                    yield f"event: update\ndata: {json.dumps(state, separators=(',', ':'))}\n\n"
                elif now - last_emit >= keepalive_interval:
                    last_emit = now
                    yield ": keepalive\n\n"

        return StreamingResponse(
            event_stream(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-store",
                "X-Accel-Buffering": "no",
            },
        )

    def campaign_control(request: Any, identifier: str, action: str) -> dict[str, str]:
        row = visitor(request, mutation=True)
        if action != "cancel":
            raise HTTPException(403, "Only stopping a study is supported in hosted workspaces.")
        if not store.cancel(identifier, row["id"]):
            raise HTTPException(404, "Study not found")
        notify_dispatcher()
        return {"message": "Stop requested"}

    def campaigns(request: Any) -> dict[str, Any]:
        row = visitor(request)
        return {"campaigns": workspace.campaigns(row["id"])}

    def snapshot(request: Any, campaign: str) -> Any:
        row = visitor(request)
        try:
            job = workspace.require_job(campaign, row["id"])
            result = workspace.projection(job)
            if not result:
                raise LookupError("Study is queued")
            result["campaign"] = campaign
            return result
        except LookupError as error:
            raise HTTPException(404, str(error)) from None

    def artifact(request: Any, campaign: str, path: str) -> Any:
        row = visitor(request)
        try:
            return artifact_response(
                workspace.artifact(campaign, path, row["id"]),
                preview=request.query_params.get("preview") == "1",
            )
        except (LookupError, ValueError, OSError):
            raise HTTPException(404, "Artifact not found") from None

    def auth_start(request: Any) -> Any:
        row = store.visitor(request.cookies.get(cookie_name))
        owner_id = row["id"] if row else None
        try:
            state, url = login.authorization(owner_id, ip=client_ip(request))
        except LimitReached as error:
            raise HTTPException(429, str(error)) from None
        except ValueError as error:
            raise HTTPException(503, str(error)) from None
        response = RedirectResponse(url, status_code=302)
        set_oauth_cookie(response, state)
        return response

    async def auth_callback(request: Any, state: str = "", code: str = "") -> Any:
        try:
            token, _row = await login.callback(state, request.cookies.get(oauth_cookie_name), code)
        except ValueError as error:
            raise HTTPException(400, str(error)) from None
        except Exception:
            raise HTTPException(503, "GitHub sign-in is temporarily unavailable") from None
        response = RedirectResponse("/workspace", status_code=303)
        set_session_cookie(response, token)
        clear_session_cookies(response, include_session=False)
        return response

    def logout(request: Any) -> Any:
        row = visitor(request, mutation=True)
        store.revoke_visitor(row["id"])
        response = JSONResponse({"message": "Signed out"})
        clear_session_cookies(response, include_session=True)
        return response

    avatar_cache = _BoundedAvatarCache()
    avatar_http: dict[str, Any] = {"client": None, "loop": None, "factory": None}

    async def get_avatar_client() -> Any:
        import httpx

        loop = asyncio.get_running_loop()
        factory = httpx.AsyncClient
        client = avatar_http["client"]
        if (
            client is not None
            and not getattr(client, "is_closed", False)
            and avatar_http["loop"] is loop
            and avatar_http["factory"] is factory
        ):
            return client
        if (
            client is not None
            and not getattr(client, "is_closed", False)
            and avatar_http["loop"] is loop
        ):
            with contextlib.suppress(Exception):
                await client.aclose()
        client = factory(timeout=10, trust_env=False)
        avatar_http["client"] = client
        avatar_http["loop"] = loop
        avatar_http["factory"] = factory
        return client

    async def close_avatar_client() -> None:
        client = avatar_http["client"]
        old_loop = avatar_http["loop"]
        avatar_http["client"] = None
        avatar_http["loop"] = None
        avatar_http["factory"] = None
        if client is not None and not getattr(client, "is_closed", False):
            try:
                running = asyncio.get_running_loop()
            except RuntimeError:
                running = None
            if old_loop is None or old_loop is running:
                with contextlib.suppress(Exception):
                    await client.aclose()

    app.state.avatar_cache = avatar_cache
    app.state.close_avatar_client = close_avatar_client

    async def avatar(request: Any) -> Any:
        import httpx

        def _load_account() -> dict[str, Any] | None:
            row = visitor(request)
            return store.account(row["id"])

        account = await asyncio.to_thread(_load_account)
        if not account:
            raise HTTPException(404, "No account image")
        identifier = str(int(account["github_id"]))
        cached = avatar_cache.get(identifier)
        if cached is None:
            try:
                client = await get_avatar_client()
                response = await client.get(
                    f"https://avatars.githubusercontent.com/u/{identifier}?s=80",
                    headers={"User-Agent": "Simjecture"},
                )
                kind = response.headers.get("content-type", "").split(";", 1)[0]
                if (
                    response.status_code != 200
                    or kind not in {"image/png", "image/jpeg", "image/webp"}
                    or len(response.content) > 256000
                ):
                    raise ValueError()
                cached = (response.content, kind)
                avatar_cache.set(identifier, response.content, kind)
            except (httpx.HTTPError, ValueError):
                raise HTTPException(404, "Account image unavailable") from None
        return Response(cached[0], media_type=cached[1], headers=api_headers)

    # Register after annotating to avoid resolving postponed annotations against missing globals.
    for endpoint in (
        new_session,
        me,
        enqueue,
        detail,
        events,
        cancel,
        artifacts,
        download,
        heartbeat,
        leave,
        bootstrap,
        workspace_writing_get,
        workspace_writing_post,
        workspace_get,
        workspace_post,
        workspace_project_stream,
        campaign_control,
        campaigns,
        snapshot,
        artifact,
        auth_start,
        auth_callback,
        logout,
        avatar,
    ):
        endpoint.__annotations__["request"] = Request
    new_session.__annotations__["payload"] = SessionInput
    enqueue.__annotations__["payload"] = JobInput

    app.add_api_route("/healthz", health, methods=["GET"])
    app.add_api_route("/api/bootstrap", bootstrap, methods=["GET"])
    app.add_api_route("/api/session", new_session, methods=["POST"])
    app.add_api_route("/api/session/heartbeat", heartbeat, methods=["POST"])
    app.add_api_route("/api/session/leave", leave, methods=["POST"])
    app.add_api_route("/api/me", me, methods=["GET"])
    app.add_api_route("/api/jobs", enqueue, methods=["POST"], status_code=202)
    app.add_api_route("/api/jobs/{identifier}", detail, methods=["GET"])
    app.add_api_route("/api/jobs/{identifier}/events", events, methods=["GET"])
    app.add_api_route("/api/jobs/{identifier}/cancel", cancel, methods=["POST"])
    app.add_api_route("/api/jobs/{identifier}/artifacts", artifacts, methods=["GET"])
    app.add_api_route(
        "/api/jobs/{identifier}/artifacts/{experiment}/{name:path}", download, methods=["GET"]
    )
    app.add_api_route("/api/workspace/project/stream", workspace_project_stream, methods=["GET"])
    app.add_api_route("/api/workspace/writing/{endpoint}", workspace_writing_get, methods=["GET"])
    app.add_api_route("/api/workspace/writing/{endpoint}", workspace_writing_post, methods=["POST"])
    app.add_api_route("/api/workspace/{name}", workspace_get, methods=["GET"])
    app.add_api_route("/api/workspace/{name}", workspace_post, methods=["POST"])
    app.add_api_route(
        "/api/campaigns/{identifier}/control/{action}", campaign_control, methods=["POST"]
    )
    app.add_api_route("/api/campaigns", campaigns, methods=["GET"])
    app.add_api_route("/api/snapshot", snapshot, methods=["GET"])
    app.add_api_route("/api/artifact", artifact, methods=["GET"])
    app.add_api_route("/api/auth/github/start", auth_start, methods=["GET"])
    app.add_api_route("/api/auth/github/callback", auth_callback, methods=["GET"])
    app.add_api_route("/api/auth/logout", logout, methods=["POST"])
    app.add_api_route("/api/auth/avatar", avatar, methods=["GET"])
