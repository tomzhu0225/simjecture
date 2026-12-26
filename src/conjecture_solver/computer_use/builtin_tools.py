"""Permission-gated smolagents @tool wrappers for the built-in API backend."""

from __future__ import annotations

import json
from typing import Any

from ..path_safety import resolve_contained_path
from .browser_launch import workspace_playwright_extension
from .mcp_server import ComputerUseDispatcher
from .permissions import ComputerUsePermissionError, load_global_policy, resolve_permission


def _playwright_tools(project: str, workspace: Any, extension: dict[str, Any]) -> list[Any]:
    from smolagents import Tool

    from .playwright_mcp import PlaywrightSession, playwright_command

    output_dir = resolve_contained_path(workspace.directory(project), "files/computer-use")
    command = playwright_command(extension, output_dir)
    # The API worker rebuilds its tools on every turn. Keep the extension
    # connection on the per-conversation worker, never in a global registry.
    session = getattr(workspace, "_playwright_session", None)
    if session is not None and (session.project != project or session.command != command):
        session.close()
        session = None
    if session is None:
        session = PlaywrightSession(workspace.root, project, command)
        workspace._playwright_session = session

    class PlaywrightTool(Tool):
        """Expose Playwright's native argument names to synchronous API agents."""

        skip_forward_signature_validation = True
        output_type = "string"

        def __init__(self, definition: dict[str, Any]) -> None:
            super().__init__()
            self.name = definition["name"]
            self.description = definition["description"]
            schema = definition["inputSchema"]
            self.inputs = {
                key: {
                    **prop,
                    "description": key,
                    "nullable": key not in schema["required"],
                }
                for key, prop in schema["properties"].items()
            }

        def forward(self, **kwargs: Any) -> str:
            params = {k: v for k, v in kwargs.items() if v is not None}
            result = session.call(self.name, params)
            return "\n".join(item.text for item in result.content if item.type == "text")

    return [PlaywrightTool(definition) for definition in session.tools(basic=True)]


def computer_use_builtin_tools(project: str, workspace: Any) -> list[Any]:
    """Return Computer Use tools for the built-in API agent (omitted in hosted/deny mode)."""
    if getattr(workspace, "hosted", False):
        return []
    from .desktop_session import desktop_host_supported

    policy = load_global_policy(workspace.root)
    browser_permission = resolve_permission(workspace.root, project, "browser")
    browser_enabled = browser_permission.allowed or browser_permission.scope == "ask"
    desktop_enabled = policy.get("desktop_policy") != "deny" and desktop_host_supported()[0]
    if not browser_enabled and not desktop_enabled:
        return []

    from smolagents import tool

    dispatcher = ComputerUseDispatcher(
        workspace_root=workspace.root,
        project_id=project,
        hosted=False,
        approval_wait_seconds=180.0,
    )

    def _run(name: str, args: dict[str, Any]) -> str:
        try:
            res = dispatcher.call(name, {k: v for k, v in args.items() if v is not None})
        except ComputerUsePermissionError as exc:
            return json.dumps(exc.to_payload(), ensure_ascii=False)
        return json.dumps(res, ensure_ascii=False)

    @tool
    def browser_status() -> str:
        """Inspect detected browsers, permission state, and active browser session."""
        return _run("browser_status", {})

    @tool
    def browser_request_permission(reason: str) -> str:
        """Request user approval in Simjecture UI for external browser control.

        Args:
            reason: Concise explanation of why browser control is needed.
        """
        return _run("browser_request_permission", {"reason": reason})

    @tool
    def browser_navigate(url: str, wait_seconds: float = 10.0) -> str:
        """Open an http(s):// URL and return a DOM/ARIA snapshot (no screenshots needed).

        Args:
            url: http:// or https:// URL to open.
            wait_seconds: Maximum load wait timeout (0.5 to 30 seconds).
        """
        return _run("browser_navigate", {"url": url, "wait_seconds": wait_seconds})

    @tool
    def browser_snapshot(max_elements: int = 150, include_text: bool = True) -> str:
        """Capture compact DOM/ARIA accessibility tree with interactive element refs (e1, e2...).

        Args:
            max_elements: Max interactive refs to include (10 to 400).
            include_text: Whether to include a visible page text excerpt.
        """
        return _run(
            "browser_snapshot", {"max_elements": max_elements, "include_text": include_text}
        )

    @tool
    def browser_click(ref: str = "", selector: str = "", text: str = "") -> str:
        """Click an interactive element by ref (from browser_snapshot), CSS selector, or text.

        Args:
            ref: Element ref such as e1.
            selector: Optional CSS selector fallback.
            text: Optional visible element text match.
        """
        return _run(
            "browser_click",
            {"ref": ref or None, "selector": selector or None, "text": text or None},
        )

    @tool
    def browser_type(
        text: str,
        ref: str = "",
        selector: str = "",
        clear: bool = True,
        submit: bool = False,
    ) -> str:
        """Type text into an input/textbox identified by ref or CSS selector.

        Args:
            text: Text to type into the field.
            ref: Element ref from browser_snapshot.
            selector: Optional CSS selector fallback.
            clear: Clear existing field contents before typing.
            submit: Press Enter after typing.
        """
        return _run(
            "browser_type",
            {
                "text": text,
                "ref": ref or None,
                "selector": selector or None,
                "clear": clear,
                "submit": submit,
            },
        )


    @tool
    def browser_press(key: str) -> str:
        """Press a keyboard key or shortcut in the active browser tab (e.g. Enter, Tab, Escape).

        Args:
            key: Key name or chord such as Enter, Tab, Escape, or Control+a.
        """
        return _run("browser_press", {"key": key})

    @tool
    def browser_select(value: str, ref: str = "", selector: str = "") -> str:
        """Select an option in a <select> dropdown by value or visible label.

        Args:
            value: Option value or visible label text.
            ref: Element ref from browser_snapshot.
            selector: Optional CSS selector fallback.
        """
        return _run(
            "browser_select",
            {"value": value, "ref": ref or None, "selector": selector or None},
        )

    @tool
    def browser_scroll(direction: str = "down", amount: int = 600, ref: str = "") -> str:
        """Scroll the page or a scrollable container.

        Args:
            direction: up, down, left, or right.
            amount: Scroll distance in pixels (50 to 5000).
            ref: Optional scrollable container element ref.
        """
        return _run(
            "browser_scroll",
            {"direction": direction, "amount": amount, "ref": ref or None},
        )

    @tool
    def browser_wait(seconds: float = 1.0, text: str = "", selector: str = "") -> str:
        """Wait up to 15 seconds for a duration, visible text, or CSS selector.

        Args:
            seconds: Maximum wait time in seconds (0.1 to 15).
            text: Optional visible text substring to wait for.
            selector: Optional CSS selector to wait for.
        """
        return _run(
            "browser_wait",
            {"seconds": seconds, "text": text or None, "selector": selector or None},
        )

    @tool
    def browser_tabs(
        action: str = "list", tab_id: str = "", url: str = "", query: str = ""
    ) -> str:
        """List, open, switch, or close browser tabs.

        Args:
            action: list, new, switch, or close.
            tab_id: Target tab ID for switch or close.
            url: Optional http(s):// URL when opening a new tab.
            query: URL or title substring to switch to when tab_id is omitted.
        """
        return _run(
            "browser_tabs",
            {
                "action": action,
                "tab_id": tab_id or None,
                "url": url or None,
                "query": query or None,
            },
        )

    @tool
    def browser_back() -> str:
        """Go back one entry in browser tab history."""
        return _run("browser_back", {})

    @tool
    def browser_forward() -> str:
        """Go forward one entry in browser tab history."""
        return _run("browser_forward", {})

    @tool
    def browser_extract_text(selector: str = "", max_chars: int = 24000) -> str:
        """Extract visible text from the active browser page or a CSS selector.

        Args:
            selector: Optional CSS selector; omit for the full page body.
            max_chars: Maximum characters to return (200 to 64000).
        """
        return _run(
            "browser_extract_text",
            {"selector": selector or None, "max_chars": max_chars},
        )

    @tool
    def browser_screenshot(filename: str = "", full_page: bool = False) -> str:
        """Optional visual capture saved to files/computer-use/. Prefer browser_snapshot.

        Args:
            filename: Optional PNG filename.
            full_page: Capture full scrollable page instead of viewport.
        """
        return _run(
            "browser_screenshot",
            {"filename": filename or None, "full_page": full_page, "include_image": False},
        )

    @tool
    def browser_close(stop_browser: bool = False) -> str:
        """Disconnect from the browser and optionally close Simjecture's managed browser window.

        Args:
            stop_browser: Set true to also close the managed browser process.
        """
        return _run("browser_close", {"stop_browser": stop_browser})

    @tool
    def desktop_status() -> str:
        """Inspect experimental Tier 2 Windows-MCP support, permission state, and status."""
        return _run("desktop_status", {})

    @tool
    def desktop_request_permission(reason: str) -> str:
        """Request user approval in Simjecture UI for experimental desktop control.

        Args:
            reason: Concise explanation of why desktop control is needed.
        """
        return _run("desktop_request_permission", {"reason": reason})

    @tool
    def desktop_snapshot(use_vision: bool = False, use_dom: bool = False) -> str:
        """Inspect Windows desktop windows and UI Automation elements via windows-mcp.

        Args:
            use_vision: Include annotated screenshot in snapshot.
            use_dom: Include browser DOM text when a browser window is focused.
        """
        return _run("desktop_snapshot", {"use_vision": use_vision, "use_dom": use_dom})

    @tool
    def desktop_screenshot(filename: str = "", use_annotation: bool = False) -> str:
        """Capture a desktop screenshot via windows-mcp saved to files/computer-use/.

        Args:
            filename: Optional PNG or JPEG filename.
            use_annotation: Draw numbered UI element annotations on the screenshot.
        """
        return _run(
            "desktop_screenshot",
            {
                "filename": filename or None,
                "use_annotation": use_annotation,
                "include_image": False,
            },
        )

    @tool
    def desktop_click(
        x: int | None = None,
        y: int | None = None,
        label: int | None = None,
        button: str = "left",
        clicks: int = 1,
    ) -> str:
        """Click a desktop coordinate [x, y] or Snapshot element label via windows-mcp.

        Args:
            x: Screen pixel x coordinate (provide with y, or pass label instead).
            y: Screen pixel y coordinate.
            label: UI element label ID returned by desktop_snapshot.
            button: left, right, or middle.
            clicks: Number of clicks (1 to 3).
        """
        loc = [x, y] if x is not None and y is not None else None
        return _run(
            "desktop_click",
            {"loc": loc, "label": label, "button": button, "clicks": clicks},
        )

    @tool
    def desktop_type(
        text: str,
        label: int | None = None,
        press_enter: bool = False,
        x: int | None = None,
        y: int | None = None,
    ) -> str:
        """Type text at screen coordinates or a label from desktop_snapshot.

        Args:
            text: Text to type (max 4000 characters).
            label: Optional Snapshot element label to focus before typing.
            press_enter: Press Enter after typing.
            x: Screen pixel x coordinate (provide with y if omitting label).
            y: Screen pixel y coordinate (provide with x if omitting label).
        """
        loc = [x, y] if x is not None and y is not None else None
        return _run(
            "desktop_type",
            {"text": text, "loc": loc, "label": label, "press_enter": press_enter},
        )

    @tool
    def desktop_hotkey(shortcut: str) -> str:
        """Send a desktop keyboard shortcut via windows-mcp (e.g. win, ctrl+s, alt+tab).

        Args:
            shortcut: Shortcut string such as 'win' or 'ctrl+s'.
        """
        return _run("desktop_hotkey", {"shortcut": shortcut})

    @tool
    def desktop_app(mode: str = "launch", name: str = "") -> str:
        """Launch or switch to a Windows application via windows-mcp App.

        Args:
            mode: launch, switch, or resize.
            name: Application or window name.
        """
        return _run("desktop_app", {"mode": mode, "name": name or None})

    @tool
    def desktop_control_status(release: bool = False) -> str:
        """Check or release active AI desktop control via windows-mcp ControlStatus.

        Args:
            release: Set true to release AI control and hide the active border overlay.
        """
        return _run("desktop_control_status", {"release": release})

    @tool
    def desktop_close() -> str:
        """Close the windows-mcp desktop session and release control."""
        return _run("desktop_close", {})

    tools: list[Any] = []
    extension = (
        workspace_playwright_extension(workspace.root / "computer-use", policy)
        if browser_enabled
        else {}
    )
    if extension.get("ready"):
        tools.extend([browser_status, browser_request_permission])
        tools.extend(_playwright_tools(project, workspace, extension))
    elif browser_enabled:
        tools.extend(
            [
                browser_status,
                browser_request_permission,
                browser_navigate,
                browser_snapshot,
                browser_click,
                browser_type,
                browser_press,
                browser_select,
                browser_scroll,
                browser_wait,
                browser_tabs,
                browser_back,
                browser_forward,
                browser_extract_text,
                browser_screenshot,
                browser_close,
            ]
        )
    if desktop_enabled:
        tools.extend(
            [
                desktop_status,
                desktop_request_permission,
                desktop_snapshot,
                desktop_screenshot,
                desktop_click,
                desktop_type,
                desktop_hotkey,
                desktop_app,
                desktop_control_status,
                desktop_close,
            ]
        )
    return tools
