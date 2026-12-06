"""Static asset and HTML shell routes for the hosted public gateway."""

from __future__ import annotations

from typing import Any

from ..web.assets import render_i18n_messages


def register_static_routes(app: Any, *, headers: dict[str, str]) -> None:
    from fastapi import HTTPException
    from fastapi.responses import FileResponse, HTMLResponse, Response

    from . import server as public_server

    async def introduction() -> Any:
        return FileResponse(public_server.STATIC / "index.html", headers=headers)

    async def public_asset(name: str) -> Any:
        if name not in {"app.js", "styles.css", "logo.svg"}:
            raise HTTPException(404, "Not found")
        return FileResponse(public_server.STATIC / name, headers=headers)

    async def workspace_index() -> Any:
        html = (public_server.WORKSPACE_STATIC / "workspace.html").read_text()
        html = html.replace('<html lang="en">', '<html lang="en" data-hosted>')
        html = html.replace(
            "<head>",
            '<head><meta name="simjecture-hosted" content="true" />'
            '<script src="/assets/hosted-session.js" defer></script>',
        )
        return HTMLResponse(html, headers=headers)

    async def monitor_index() -> Any:
        html = (
            (public_server.WORKSPACE_STATIC / "index.html")
            .read_text()
            .replace(
                "<head>",
                '<head><meta name="simjecture-hosted" content="true" />'
                '<script src="/assets/hosted-session.js" defer></script>',
            )
        )
        return HTMLResponse(html, headers=headers)

    async def asset(name: str) -> Any:
        if name == "hosted.css":
            return FileResponse(public_server.STATIC / name, headers=headers)
        static_root = public_server.WORKSPACE_STATIC
        path = static_root / name
        try:
            path.resolve().relative_to(static_root.resolve())
        except ValueError:
            raise HTTPException(404, "Not found") from None
        if (
            not path.is_file()
            or path.is_symlink()
            or (
                path.suffix not in {".js", ".css", ".svg", ".woff", ".woff2", ".png", ".ico"}
                and not (path.parent == static_root / "language" and path.suffix == ".json")
            )
        ):
            raise HTTPException(404, "Not found")
        if name == "i18n-messages.js":
            return Response(
                render_i18n_messages(static_root),
                media_type="text/javascript",
                headers=headers,
            )
        return FileResponse(path, headers=headers)

    async def favicon() -> Any:
        return FileResponse(public_server.WORKSPACE_STATIC / "brand/favicon.svg", headers=headers)

    async def favicon_ico() -> Any:
        return FileResponse(public_server.WORKSPACE_STATIC / "brand/favicon.ico", headers=headers)

    app.add_api_route("/", workspace_index, methods=["GET"])
    app.add_api_route("/about", introduction, methods=["GET"])
    app.add_api_route("/workspace", workspace_index, methods=["GET"])
    app.add_api_route("/monitor", monitor_index, methods=["GET"])
    app.add_api_route("/public-assets/{name}", public_asset, methods=["GET"])
    app.add_api_route("/assets/{name:path}", asset, methods=["GET"])
    app.add_api_route("/favicon.svg", favicon, methods=["GET"])
    app.add_api_route("/favicon.ico", favicon_ico, methods=["GET"])
