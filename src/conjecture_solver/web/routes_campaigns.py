"""Campaign and static HTTP route handlers for the local Simjecture server."""

from __future__ import annotations

from http import HTTPStatus
from typing import TYPE_CHECKING, Any, Protocol
from urllib.parse import SplitResult, parse_qs

from .errors import API_SCHEMA_VERSION, WebApplicationError

if TYPE_CHECKING:
    from .server import SimjectureHTTPServer


class CampaignRouteHandler(Protocol):
    def _http_server(self) -> SimjectureHTTPServer: ...
    def _json(self, payload: Any, *, status: int = HTTPStatus.OK) -> None: ...
    def _one_query_value(self, query: str, name: str) -> str: ...
    def _one_value(self, query: dict[str, list[str]], name: str) -> str: ...
    def _artifact(self, token: str, relative: str) -> None: ...
    def _static(self, request_path: str) -> None: ...


def handle_campaign_get(handler: CampaignRouteHandler, parsed: SplitResult) -> None:
    srv = handler._http_server()
    if parsed.path == "/api/bootstrap":
        payload = srv.application.bootstrap()
        payload["control_token"] = srv.control_token
        handler._json(payload)
        return
    if parsed.path == "/api/campaigns":
        handler._json(
            {
                "schema_version": API_SCHEMA_VERSION,
                "campaigns": srv.application.campaigns(),
            }
        )
        return
    if parsed.path == "/api/snapshot":
        token = handler._one_query_value(parsed.query, "campaign")
        handler._json(srv.application.campaign_snapshot(token))
        return
    if parsed.path == "/api/execution":
        query = parse_qs(parsed.query, keep_blank_values=True)
        token = handler._one_value(query, "campaign")
        raw_iteration = handler._one_value(query, "iteration")
        try:
            iteration = int(raw_iteration)
        except ValueError as error:
            raise WebApplicationError(
                "execution iteration must be an integer",
                status=400,
            ) from error
        handler._json(srv.application.execution(token, iteration))
        return
    if parsed.path == "/api/artifact":
        query = parse_qs(parsed.query, keep_blank_values=True)
        token = handler._one_value(query, "campaign")
        relative = handler._one_value(query, "path")
        handler._artifact(token, relative)
        return
    if parsed.path.startswith("/api/"):
        raise WebApplicationError("API endpoint not found", status=404)
    handler._static(parsed.path)


def handle_campaign_post(
    handler: CampaignRouteHandler,
    parsed: SplitResult,
    payload: dict[str, Any],
) -> None:
    srv = handler._http_server()
    if parsed.path == "/api/campaigns":
        result = srv.application.create_campaign(payload)
        handler._json(result, status=HTTPStatus.CREATED)
        return
    parts = [part for part in parsed.path.split("/") if part]
    if len(parts) == 5 and parts[:2] == ["api", "campaigns"] and parts[3] == "control":
        result = srv.application.control(parts[2], parts[4])
        handler._json(result)
        return
    raise WebApplicationError("API endpoint not found", status=404)


__all__ = ["CampaignRouteHandler", "handle_campaign_get", "handle_campaign_post"]
