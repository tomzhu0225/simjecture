"""Permission-gated smolagents @tool wrappers for the built-in API backend."""

from __future__ import annotations

import json
from typing import Any

from .mcp_server import ComputerUseDispatcher
from .permissions import ComputerUsePermissionError, load_global_policy


def computer_use_builtin_tools(project: str, workspace: Any) -> list[Any]:
    """Return Computer Use tools for the built-in API agent (omitted in hosted/deny mode)."""
    if getattr(workspace, "hosted", False):
        return []
    policy = load_global_policy(workspace.root)
    if policy.get("browser_policy") == "deny":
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
    def browser_tabs(action: str = "list", tab_id: str = "", url: str = "") -> str:
        """List, open, switch, or close browser tabs.

        Args:
            action: list, new, switch, or close.
            tab_id: Target tab ID for switch or close.
            url: Optional http(s):// URL when opening a new tab.
        """
        return _run(
            "browser_tabs",
            {"action": action, "tab_id": tab_id or None, "url": url or None},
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

    return [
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
