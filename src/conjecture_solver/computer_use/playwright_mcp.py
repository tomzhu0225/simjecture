"""Permission gate for the user's Playwright Extension connection.

Agents discover their MCP tools once, when starting a conversation. Keep the same
server through approval and check permission on every call, including tab lists.
"""

from __future__ import annotations

import asyncio
import os
import shutil
import sys
import threading
import weakref
from contextlib import ExitStack, asynccontextmanager, suppress
from pathlib import Path
from typing import Any

from .. import __version__
from ..mcp_sdk import (
    build_lowlevel_server,
    extract_call_tool_args,
    import_mcp_sdk,
    run_stdio,
    sdk_result,
)
from .browser_launch import _resolve_playwright_mcp_command, validate_navigation_url
from .permissions import (
    ComputerUsePermissionError,
    append_audit_entry,
    mark_browser_use,
    require_permission,
)

_NPX_ARGS = ("-y", "@playwright/mcp@latest")


def _cached_launcher(args: tuple[str, ...]) -> bool:
    return len(args) == 1 and Path(args[0]).parts[-4:] == (
        "node_modules", "@playwright", "mcp", "cli.js"
    )


def playwright_command(extension: dict[str, Any], output: Path) -> tuple[str, ...]:
    # Keep the same session identity as npm populates its cache. The profile,
    # endpoint and output path remain part of the key on every turn.
    executable = str(extension["mcp_command"])
    args = tuple(extension["mcp_base_args"])
    if extension.get("npx_path") and _cached_launcher(args):
        executable, args = str(extension["npx_path"]), _NPX_ARGS
    return (
        executable,
        *args,
        "--cdp-endpoint",
        str(extension["cdp_endpoint"]),
        "--background",
        "--session-name",
        "Simjecture",
        "--session-color",
        "blue",
        "--cdp-timeout",
        "60000",
        "--output-dir",
        str(output),
    )


def _launch_command(command: tuple[str, ...]) -> tuple[str, ...]:
    """Use the local Node entry point when a newly opened session can do so."""
    if command[1:3] == _NPX_ARGS and command[0] == shutil.which("npx"):
        cached = _resolve_playwright_mcp_command()
        if cached and _cached_launcher(cached[1]):
            return (cached[0], *cached[1], *command[3:])
    return command


def _basic_tools() -> list[dict[str, Any]]:
    """Native Playwright tools available without running npm during discovery."""

    def tool(name: str, description: str, **properties: str) -> dict[str, Any]:
        fields: dict[str, Any] = {}
        required = []
        for key, value in properties.items():
            if not value.endswith("?"):
                required.append(key)
            kind = value.removesuffix("?")
            fields[key] = (
                {"type": "array", "items": {"type": "string"}}
                if kind == "strings"
                else {"type": kind}
            )
        return {
            "name": f"browser_{name}",
            "description": description,
            "inputSchema": {
                "type": "object",
                "properties": fields,
                "required": required,
                "additionalProperties": False,
            },
        }

    return [
        tool(
            "tabs",
            "List connected tabs first. Use action list, select (index), new (url) or "
            "close (index).",
            action="string",
            index="integer?",
            url="string?",
        ),
        tool("navigate", "Open a URL in the selected tab.", url="string"),
        tool("navigate_back", "Go back in the selected tab."),
        tool("snapshot", "Read the current page and element references."),
        tool("click", "Click a target from the current snapshot.", target="string"),
        tool(
            "type",
            "Fill a target from the snapshot. Set submit to press Enter.",
            target="string",
            text="string",
            submit="boolean?",
        ),
        tool("press_key", "Press a key or shortcut.", key="string"),
        tool("select_option", "Select options in a dropdown.", target="string", values="strings"),
        tool("hover", "Hover over an element in the snapshot.", target="string"),
        tool(
            "wait_for", "Wait for text to appear or disappear.", text="string?", textGone="string?"
        ),
        tool(
            "take_screenshot",
            "Save a screenshot. Use scale css or device.",
            scale="string",
            fullPage="boolean?",
        ),
        tool("close", "Disconnect from Playwright when finished."),
    ]


@asynccontextmanager
async def _playwright(command: tuple[str, ...]):
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client
    from mcp.types import Implementation

    # The SDK inherits a small environment. Preserve access to the user's
    # graphical session and keep any extension token out of command lines.
    keys = (
        "DISPLAY",
        "WAYLAND_DISPLAY",
        "XAUTHORITY",
        "XDG_RUNTIME_DIR",
        "DBUS_SESSION_BUS_ADDRESS",
        "WSL_INTEROP",
        "WSL_DISTRO_NAME",
        "PLAYWRIGHT_MCP_EXTENSION_TOKEN",
    )
    output = Path(command[command.index("--output-dir") + 1])
    params = StdioServerParameters(
        command=command[0],
        args=list(command[1:]),
        cwd=output.parent,
        env={k: os.environ[k] for k in keys if k in os.environ},
    )
    info = Implementation(name="Simjecture", version=__version__)
    async with (
        stdio_client(params) as streams,
        ClientSession(*streams, client_info=info, read_timeout_seconds=130.0) as client,
    ):
        async with asyncio.timeout(45):
            await client.initialize()
        yield client


class PlaywrightSession:
    """One stdio connection shared by all browser calls in the agent session."""

    def __init__(self, root: Path, project: str, command: tuple[str, ...]) -> None:
        self.root = root
        self.project = project
        self.command = command
        self._launch = _launch_command(command)
        self._stack = ExitStack()
        weakref.finalize(self, self._stack.close)
        self._lock = threading.Lock()
        self._client: Any = None
        self._using_browser = False
        self._portal: Any = None
        self._tools: list[dict[str, Any]] = []

    def _connect(self) -> None:
        if self._client is not None:
            return
        from anyio.from_thread import start_blocking_portal

        # The SDK's stdio context must enter and exit on the same async task.
        # A blocking portal also lets the synchronous API tools reuse that connection.
        with ExitStack() as stack:
            portal = stack.enter_context(start_blocking_portal())
            client = stack.enter_context(
                portal.wrap_async_context_manager(_playwright(self._launch))
            )
            self._stack.enter_context(stack.pop_all())
            self._portal, self._client = portal, client

    def tools(self, *, basic: bool = False) -> list[dict[str, Any]]:
        if self._tools:
            return self._tools
        if basic or self._launch[1:2] == ("-y",):
            # A cold npx invocation can download software. Defer it until approval.
            self._tools = _basic_tools()
        else:
            # Installed Playwright opens the connection page only on tools/call.
            # Read the installed version's real schemas for native MCP clients.
            try:
                self._connect()
                self._tools = [
                    t.model_dump(by_alias=True, exclude_none=True)
                    for t in self._portal.call(self._client.list_tools).tools
                    if t.name.startswith("browser_")
                ]
            except Exception:
                # Keep a broken installation from silently removing the tools
                # from the turn. An attempted action can report the problem.
                self.close()
                self._tools = _basic_tools()
        return self._tools

    def call(self, name: str, arguments: dict[str, Any]) -> Any:
        types, _ = import_mcp_sdk()
        definition = next((t for t in self._tools if t["name"] == name), None)
        if definition is None:
            return sdk_result(types, {"error": "Unknown Playwright tool."}, error=True)
        if arguments.keys() - definition["inputSchema"].get("properties", {}).keys():
            return sdk_result(types, {"error": "Unexpected Playwright argument."}, error=True)
        if name == "browser_navigate" or (name == "browser_tabs" and "url" in arguments):
            try:
                validate_navigation_url(arguments.get("url", ""))
            except ValueError as exc:
                return sdk_result(types, {"error": str(exc)}, error=True)
        with self._lock:
            try:
                require_permission(
                    self.root,
                    self.project,
                    tier="browser",
                    action=name,
                    reason="Connect to your signed-in browser with Playwright",
                    wait_seconds=180.0,
                )
            except ComputerUsePermissionError as exc:
                return sdk_result(types, exc.to_payload(), error=True)
            ok = False
            try:
                if self._client is None:
                    self._connect()
                if not self._using_browser:
                    self._stack.enter_context(mark_browser_use(self.root, self.project))
                    self._using_browser = True
                    # Permission may have changed during installation or discovery.
                    require_permission(self.root, self.project, tier="browser", action=name)
                result = self._portal.call(self._client.call_tool, name, arguments)
                ok = not result.is_error
                return result
            except ComputerUsePermissionError as exc:
                self.close()
                return sdk_result(types, exc.to_payload(), error=True)
            except Exception:
                self.close()
                return sdk_result(
                    types,
                    {
                        "error": "Playwright could not connect. Check the extension, "
                        "select your tab and approve the connection in your browser. "
                        "Check whether the action completed before retrying."
                    },
                    error=True,
                )
            finally:
                append_audit_entry(
                    self.root,
                    self.project,
                    tier="browser",
                    action=name,
                    details={"provider": "playwright"},
                    ok=ok,
                )

    def close(self) -> None:
        self._using_browser = False
        self._client = self._portal = None
        with suppress(Exception):
            self._stack.close()


async def serve(session: PlaywrightSession) -> None:
    async def call_handler(*args: Any, **kwargs: Any) -> Any:
        name, arguments = extract_call_tool_args(*args, **kwargs)
        return await asyncio.to_thread(session.call, name, dict(arguments))

    try:
        server = build_lowlevel_server(
            "playwright",
            definitions=session.tools(),
            call_handler=call_handler,
            instructions="Use browser_tabs(action='list') first. The user selects which "
            "signed-in tabs to work with in the Playwright Extension.",
        )
        await run_stdio(server=server)
    finally:
        session.close()


if __name__ == "__main__":
    asyncio.run(serve(PlaywrightSession(Path(sys.argv[1]), sys.argv[2], tuple(sys.argv[3:]))))
