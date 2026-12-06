"""JSON API, job artifact, workspace, and GitHub OAuth routes for hosted trials."""

from __future__ import annotations

import hmac
import shutil
import time
from typing import Any

from .. import __version__
from .native import OUTPUTS
from .store import LimitReached
from .worker import DEFAULT_HYPOTHESIS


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
    from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response
    from pydantic import BaseModel, ConfigDict, Field

    class SessionInput(BaseModel):
        model_config = ConfigDict(extra="forbid")
        invitation: str = Field(default="", max_length=128)

    class JobInput(BaseModel):
        model_config = ConfigDict(extra="forbid")
        mode: str = Field(pattern="^(research|reproduce)$")
        hypothesis: str = Field(default=DEFAULT_HYPOTHESIS, min_length=16, max_length=4000)

    async def health() -> dict[str, Any]:
        return {
            "status": "ok",
            "service": "simjecture-public",
            "version": __version__,
            "execution_policy": "trusted-templates",
        }

    async def bootstrap(request: Any) -> dict[str, Any]:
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

    async def new_session(request: Any, payload: Any) -> Any:
        p = settings()
        if p.get("invitation") and not hmac.compare_digest(payload.invitation, p["invitation"]):
            raise HTTPException(403, "A valid preview invitation is required")
        old = store.visitor(request.cookies.get(cookie_name))
        if old:
            return {"csrf_token": old["csrf"]}
        token, row = store.create_visitor(client_ip(request))
        response = JSONResponse({"csrf_token": row["csrf"]})
        set_session_cookie(response, token)
        return response

    async def me(request: Any) -> dict[str, Any]:
        row = visitor(request)
        return {
            "csrf_token": row["csrf"],
            "jobs": [public_job(j) for j in store.jobs(row["id"])],
            "hosting": workspace.hosting(row["id"]),
        }

    async def enqueue(request: Any, payload: Any) -> dict[str, Any]:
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
        return public_job(job)

    async def detail(request: Any, identifier: str) -> dict[str, Any]:
        job = owned(request, identifier)
        return public_job(job)

    async def events(request: Any, identifier: str, after: int = 0) -> dict[str, Any]:
        owned(request, identifier)
        return {"events": store.events(identifier, after=max(0, after))}

    async def cancel(request: Any, identifier: str) -> dict[str, Any]:
        row = visitor(request, mutation=True)
        job = store.cancel(identifier, row["id"])
        if not job:
            raise HTTPException(404, "Investigation not found")
        return public_job(job)

    async def heartbeat(request: Any, payload: dict[str, Any]) -> Any:
        row = visitor(request, mutation=True)
        if set(payload) != {"lease"}:
            raise HTTPException(400, "Invalid page lease")
        return lifecycle.lease(row["id"], payload["lease"])

    async def leave(request: Any, payload: dict[str, Any]) -> Any:
        row = visitor(request)
        if (
            set(payload) != {"lease", "csrf"}
            or not isinstance(payload["csrf"], str)
            or not hmac.compare_digest(payload["csrf"], row["csrf"])
        ):
            raise HTTPException(403, "Session expired; reload the page and try again")
        return lifecycle.lease(row["id"], payload["lease"], leaving=True)

    async def artifacts(request: Any, identifier: str) -> dict[str, Any]:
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

    async def download(request: Any, identifier: str, experiment: str, name: str) -> Any:
        job = owned(request, identifier)
        from ..research_service import ResearchService, sha

        directory = store.root / "jobs" / identifier / "study"
        if name not in OUTPUTS and not name.startswith("generated/"):
            raise HTTPException(404, "Artifact not found")
        try:
            service = ResearchService(directory)
            record = service._read("experiments", experiment)
            path = workspace.artifact(
                identifier, f"experiments/{experiment}/workspace/{name}", job["owner"]
            )
            meta = record.get("artifacts", {}).get(name)
            if not meta or path.is_symlink() or not path.is_file() or sha(path) != meta["sha256"]:
                raise ValueError()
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
            headers=headers,
        )

    async def workspace_get(request: Any, name: str) -> Any:
        row = visitor(request)
        try:
            query = dict(request.query_params)
            from .organization import Organization

            organization = Organization(store, row["id"], query.get("workspace", "personal"))
            if name in {"file", "preview", "simulation-file"}:
                organization.conversation(query.get("id"))
                p = workspace.require_project(query.get("id"), row["id"])
                if name == "simulation-file":
                    job_id, _, exp_id = query.get("simulation", "").partition(".")
                    job = workspace.require_job(job_id, row["id"])
                    if job["project"] != p["id"]:
                        raise LookupError("Simulation not found")
                    path = workspace.artifact(
                        job_id, f"experiments/{exp_id}/workspace/{query.get('path', '')}", row["id"]
                    )
                    return artifact_response(path, preview=query.get("preview") == "1")
                path = workspace.project_file(p["id"], query.get("path", ""), row["id"])
                return artifact_response(path, preview=name == "preview")
            return workspace.get(name, query, row["id"], row["csrf"])
        except LimitReached:
            raise
        except Exception as error:
            raise map_workspace_error(error) from None

    async def workspace_post(request: Any, name: str, payload: dict[str, Any]) -> Any:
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

    async def campaign_control(request: Any, identifier: str, action: str) -> dict[str, str]:
        row = visitor(request, mutation=True)
        if action != "cancel":
            raise HTTPException(403, "Only stopping a study is supported in hosted workspaces.")
        if not store.cancel(identifier, row["id"]):
            raise HTTPException(404, "Study not found")
        return {"message": "Stop requested"}

    async def campaigns(request: Any) -> dict[str, Any]:
        row = visitor(request)
        return {"campaigns": workspace.campaigns(row["id"])}

    async def snapshot(request: Any, campaign: str) -> Any:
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

    async def artifact(request: Any, campaign: str, path: str) -> Any:
        row = visitor(request)
        try:
            return artifact_response(
                workspace.artifact(campaign, path, row["id"]),
                preview=request.query_params.get("preview") == "1",
            )
        except (LookupError, ValueError, OSError):
            raise HTTPException(404, "Artifact not found") from None

    async def auth_start(request: Any) -> Any:
        row = visitor(request)
        try:
            state, url = login.authorization(row["id"])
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

    async def logout(request: Any) -> Any:
        row = visitor(request, mutation=True)
        store.revoke_visitor(row["id"])
        response = JSONResponse({"message": "Signed out"})
        clear_session_cookies(response, include_session=True)
        return response

    avatar_cache: dict[str, tuple[float, bytes, str]] = {}

    async def avatar(request: Any) -> Any:
        import httpx

        row = visitor(request)
        account = store.account(row["id"])
        if not account:
            raise HTTPException(404, "No account image")
        identifier = str(int(account["github_id"]))
        cached = avatar_cache.get(identifier)
        if not cached or time.time() - cached[0] > 3600:
            try:
                async with httpx.AsyncClient(timeout=10, trust_env=False) as client:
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
                cached = (time.time(), response.content, kind)
                avatar_cache[identifier] = cached
            except (httpx.HTTPError, ValueError):
                raise HTTPException(404, "Account image unavailable") from None
        return Response(cached[1], media_type=cached[2], headers=headers)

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
        workspace_get,
        workspace_post,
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
