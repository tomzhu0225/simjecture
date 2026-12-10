"""Static asset and HTML shell routes for the hosted public gateway."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from ..web.assets import (
    CACHE_CONTROL_NO_STORE,
    file_content_digest,
    format_etag,
    format_last_modified,
    is_not_modified,
    render_hosted_html,
    render_i18n_messages_asset,
    resolve_safe_static_file,
    static_cache_control,
)

_PUBLIC_ASSET_NAMES = frozenset({"app.js", "styles.css", "logo.svg"})
_ALLOWED_ASSET_SUFFIXES = frozenset({".js", ".css", ".svg", ".woff", ".woff2", ".png", ".ico"})
_SUPPORTED_DEFAULT_LANGUAGES = frozenset({"en", "zh-CN"})
_ZH_CN_COUNTRIES = frozenset({"CN", "HK", "MO", "TW"})
_TRUSTED_PROXY_HOSTS = frozenset({"", "127.0.0.1", "::1", "unix-connector", "testclient"})


def default_language_for_request(request: Any) -> str:
    """Resolve the default UI locale from Cloudflare's edge IP country header."""
    client = getattr(request, "client", None)
    host = getattr(client, "host", None) if client is not None else "unix-connector"
    if host not in _TRUSTED_PROXY_HOSTS:
        return "en"
    headers = getattr(request, "headers", None)
    raw_country = headers.get("cf-ipcountry", "") if headers is not None else ""
    country = str(raw_country).strip().upper()
    if country in _ZH_CN_COUNTRIES:
        return "zh-CN"
    return "en"


def _transform_workspace_html(html: str, *, default_language: str = "en") -> str:
    lang = default_language if default_language in _SUPPORTED_DEFAULT_LANGUAGES else "en"
    html = html.replace('<html lang="en">', f'<html lang="{lang}" data-hosted>', 1)
    return html.replace(
        "<head>",
        '<head><meta name="simjecture-hosted" content="true" />'
        f'<meta name="simjecture-default-language" content="{lang}" />'
        '<script src="/assets/hosted-session.js" defer></script>',
        1,
    )


def _transform_monitor_html(html: str, *, default_language: str = "en") -> str:
    lang = default_language if default_language in _SUPPORTED_DEFAULT_LANGUAGES else "en"
    html = html.replace('<html lang="en"', f'<html lang="{lang}"', 1)
    return html.replace(
        "<head>",
        '<head><meta name="simjecture-hosted" content="true" />'
        f'<meta name="simjecture-default-language" content="{lang}" />'
        '<script src="/assets/hosted-session.js" defer></script>',
        1,
    )


def register_static_routes(app: Any, *, headers: dict[str, str]) -> None:
    from fastapi import HTTPException, Request
    from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, Response

    from . import server as public_server
    from .showcase import showcase_slug

    base_headers = {k: v for k, v in headers.items() if k.lower() != "cache-control"}
    html_headers = {**base_headers, "Cache-Control": CACHE_CONTROL_NO_STORE}

    def _serve_static_file(
        request: Any,
        path: Path,
        st: os.stat_result,
        *,
        immutable: bool = False,
    ) -> Any:
        digest = file_content_digest(path, stat_result=st)
        etag = format_etag(digest)
        cache_control = static_cache_control(
            version=digest[:8],
            query_version=request.query_params.get("v"),
            immutable=immutable,
        )
        resp_headers = {
            **base_headers,
            "Cache-Control": cache_control,
            "ETag": etag,
            "Last-Modified": format_last_modified(st.st_mtime),
        }
        if is_not_modified(request.headers, etag=etag, last_modified=st.st_mtime):
            return Response(status_code=304, headers=resp_headers)
        return FileResponse(path, headers=resp_headers, stat_result=st)

    def introduction() -> Any:
        html = render_hosted_html(
            public_server.STATIC / "index.html",
            workspace_static=public_server.WORKSPACE_STATIC,
            public_static=public_server.STATIC,
            transform_key="hosted-about",
        )
        return HTMLResponse(html, headers=html_headers)

    def public_asset(request: Any, name: str) -> Any:
        if name not in _PUBLIC_ASSET_NAMES:
            raise HTTPException(404, "Not found")
        resolved = resolve_safe_static_file(public_server.STATIC, name)
        if resolved is None:
            raise HTTPException(404, "Not found")
        return _serve_static_file(request, resolved[0], resolved[2])

    def workspace_index(request: Any) -> Any:
        lang = default_language_for_request(request)
        html = render_hosted_html(
            public_server.WORKSPACE_STATIC / "workspace.html",
            workspace_static=public_server.WORKSPACE_STATIC,
            public_static=public_server.STATIC,
            transform_key=f"hosted-workspace:{lang}",
            transform=lambda source: _transform_workspace_html(source, default_language=lang),
        )
        return HTMLResponse(html, headers={**html_headers, "Vary": "CF-IPCountry"})

    def monitor_index(request: Any) -> Any:
        lang = default_language_for_request(request)
        html = render_hosted_html(
            public_server.WORKSPACE_STATIC / "index.html",
            workspace_static=public_server.WORKSPACE_STATIC,
            public_static=public_server.STATIC,
            transform_key=f"hosted-monitor:{lang}",
            transform=lambda source: _transform_monitor_html(source, default_language=lang),
        )
        return HTMLResponse(html, headers={**html_headers, "Vary": "CF-IPCountry"})

    def asset(request: Any, name: str) -> Any:
        if name == "hosted.css":
            resolved_hosted = resolve_safe_static_file(public_server.STATIC, name)
            if resolved_hosted is None:
                raise HTTPException(404, "Not found")
            return _serve_static_file(request, resolved_hosted[0], resolved_hosted[2])
        static_root = public_server.WORKSPACE_STATIC
        resolved = resolve_safe_static_file(static_root, name)
        if resolved is None:
            raise HTTPException(404, "Not found")
        path, rel, st = resolved
        if path.suffix not in _ALLOWED_ASSET_SUFFIXES and not (
            rel.parent == Path("language") and path.suffix == ".json"
        ):
            raise HTTPException(404, "Not found")
        if rel.as_posix() == "i18n-messages.js":
            body, digest, last_modified_ts = render_i18n_messages_asset(static_root)
            etag = format_etag(digest)
            cache_control = static_cache_control(
                version=digest[:8],
                query_version=request.query_params.get("v"),
                immutable=False,
            )
            resp_headers = {
                **base_headers,
                "Cache-Control": cache_control,
                "ETag": etag,
                "Last-Modified": format_last_modified(last_modified_ts),
            }
            if is_not_modified(request.headers, etag=etag, last_modified=last_modified_ts):
                return Response(status_code=304, headers=resp_headers)
            return Response(body, media_type="text/javascript", headers=resp_headers)
        is_vendor = rel.as_posix().startswith("vendor/")
        return _serve_static_file(request, path, st, immutable=is_vendor)

    def favicon(request: Any) -> Any:
        resolved = resolve_safe_static_file(public_server.WORKSPACE_STATIC, "brand/favicon.svg")
        if resolved is None:
            raise HTTPException(404, "Not found")
        return _serve_static_file(request, resolved[0], resolved[2])

    def favicon_ico(request: Any) -> Any:
        resolved = resolve_safe_static_file(public_server.WORKSPACE_STATIC, "brand/favicon.ico")
        if resolved is None:
            raise HTTPException(404, "Not found")
        return _serve_static_file(request, resolved[0], resolved[2])

    def showcase_redirect(slug: str) -> Any:
        try:
            clean_slug = showcase_slug(slug)
        except ValueError:
            raise HTTPException(404, "Showcase not found") from None
        return RedirectResponse(f"/workspace#project=showcase%3A{clean_slug}", status_code=302)

    # Register after annotating so FastAPI resolves Request with postponed annotations.
    for endpoint in (workspace_index, monitor_index, public_asset, asset, favicon, favicon_ico):
        endpoint.__annotations__["request"] = Request

    app.add_api_route("/", workspace_index, methods=["GET"])
    app.add_api_route("/about", introduction, methods=["GET"])
    app.add_api_route("/workspace", workspace_index, methods=["GET"])
    app.add_api_route("/showcase/{slug}", showcase_redirect, methods=["GET"])
    app.add_api_route("/monitor", monitor_index, methods=["GET"])
    app.add_api_route("/public-assets/{name}", public_asset, methods=["GET"])
    app.add_api_route("/assets/{name:path}", asset, methods=["GET"])
    app.add_api_route("/favicon.svg", favicon, methods=["GET"])
    app.add_api_route("/favicon.ico", favicon_ico, methods=["GET"])
