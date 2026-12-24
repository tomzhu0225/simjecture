"""Shared permission-enforcing tool dispatcher and stdio MCP server for Computer Use."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from ..mcp_sdk import (
    _sdk_text,
    build_lowlevel_server,
    extract_call_tool_args,
    import_mcp_sdk,
    run_stdio,
    sdk_model,
    sdk_result,
)
from ..mcp_types import _compact_json
from .browser_launch import browser_runtime_status, stop_managed_browser
from .browser_session import BrowserSession
from .desktop_session import DesktopSession, desktop_host_supported, stop_desktop_worker
from .permissions import (
    ComputerUsePermissionError,
    append_audit_entry,
    load_global_policy,
    load_pending_request,
    record_pending_request,
    require_permission,
    resolve_permission,
)

BROWSER_TOOL_DEFINITIONS: tuple[dict[str, Any], ...] = (
    {
        "name": "browser_status",
        "description": (
            "Inspect detected browsers (Windows Edge/Chrome via WSL2 or local Chromium), "
            "permission state, and any active browser session. Does not mutate state."
        ),
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "browser_request_permission",
        "description": (
            "Ask the user in Simjecture's UI for permission to control the external browser "
            "(Allow this session or Allow always). Call this when browser permission is 'ask'."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "reason": {
                    "type": "string",
                    "description": "Concise explanation of why browser control is needed.",
                }
            },
            "required": ["reason"],
            "additionalProperties": False,
        },
    },
    {
        "name": "browser_navigate",
        "description": (
            "Open an http(s):// URL in the external browser and return a compact DOM/ARIA "
            "accessibility snapshot with interactive element refs (e1, e2, ...). "
            "Does not require screenshots."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "url": {"type": "string", "description": "http:// or https:// URL to open."},
                "wait_seconds": {"type": "number", "description": "Load wait timeout (0.5..30s)."},
            },
            "required": ["url"],
            "additionalProperties": False,
        },
    },
    {
        "name": "browser_snapshot",
        "description": (
            "Return the current page's compact DOM/ARIA accessibility tree with interactive "
            "element refs (e1, e2, ...) and visible text summary. Preferred over screenshots."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "max_elements": {
                    "type": "integer",
                    "description": "Max interactive refs (10..400).",
                },
                "include_text": {
                    "type": "boolean",
                    "description": "Include visible page text excerpt.",
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "browser_click",
        "description": (
            "Click an interactive element by ref (from browser_snapshot), selector, or text."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "ref": {"type": "string", "description": "Element ref such as 'e1'."},
                "selector": {"type": "string", "description": "Optional CSS selector fallback."},
                "text": {"type": "string", "description": "Optional visible label substring."},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "browser_type",
        "description": "Type text into a textbox/searchbox identified by ref or CSS selector.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "text": {"type": "string", "description": "Text to type."},
                "ref": {"type": "string", "description": "Element ref from browser_snapshot."},
                "selector": {"type": "string", "description": "Optional CSS selector fallback."},
                "clear": {
                    "type": "boolean",
                    "description": "Clear existing text first (default true).",
                },
                "submit": {
                    "type": "boolean",
                    "description": "Press Enter after typing (default false).",
                },
            },
            "required": ["text"],
            "additionalProperties": False,
        },
    },
)


BROWSER_TOOL_DEFINITIONS = BROWSER_TOOL_DEFINITIONS + (
    {
        "name": "browser_press",
        "description": (
            "Press a keyboard key or shortcut in the active browser tab "
            "(e.g. Enter, Tab, Escape, Control+a)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {"key": {"type": "string"}},
            "required": ["key"],
            "additionalProperties": False,
        },
    },
    {
        "name": "browser_select",
        "description": "Select an option in a <select> element by value or visible label.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "value": {"type": "string"},
                "ref": {"type": "string"},
                "selector": {"type": "string"},
            },
            "required": ["value"],
            "additionalProperties": False,
        },
    },
    {
        "name": "browser_scroll",
        "description": "Scroll the viewport or a scrollable element (up, down, left, right).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "direction": {"type": "string", "enum": ["up", "down", "left", "right"]},
                "amount": {"type": "integer"},
                "ref": {"type": "string"},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "browser_wait",
        "description": "Wait up to 15s for a duration, text substring, or CSS selector to appear.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "seconds": {"type": "number"},
                "text": {"type": "string"},
                "selector": {"type": "string"},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "browser_tabs",
        "description": (
            "List, open, switch, or close browser tabs. Use action='list' to inspect "
            "already-open tabs, and action='switch' with tab_id or query (URL/title substring) "
            "to jump to an existing tab."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["list", "new", "switch", "close"]},
                "tab_id": {"type": "string"},
                "url": {"type": "string"},
                "query": {"type": "string"},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "browser_back",
        "description": "Navigate back one step in browser tab history.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "browser_forward",
        "description": "Navigate forward one step in browser tab history.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "browser_extract_text",
        "description": "Extract clean visible text from the active page or a CSS selector.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "selector": {"type": "string"},
                "max_chars": {"type": "integer"},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "browser_screenshot",
        "description": (
            "Optional visual inspection capture (saves a PNG under conversation files). "
            "Use browser_snapshot first; only use screenshots for canvas/visual layouts."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "filename": {"type": "string"},
                "full_page": {"type": "boolean"},
                "include_image": {"type": "boolean"},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "browser_close",
        "description": (
            "Disconnect from the browser (optionally closing Simjecture's managed window)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {"stop_browser": {"type": "boolean"}},
            "additionalProperties": False,
        },
    },
)

DESKTOP_TOOL_DEFINITIONS: tuple[dict[str, Any], ...] = (
    {
        "name": "desktop_status",
        "description": (
            "Inspect experimental Tier 2 desktop host support, permission state, "
            "screen geometry, and active worker status."
        ),
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "desktop_request_permission",
        "description": (
            "Ask the user in Simjecture UI for experimental desktop control permission "
            "(Allow this session or Allow always)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {"reason": {"type": "string"}},
            "required": ["reason"],
            "additionalProperties": False,
        },
    },
    {
        "name": "desktop_windows",
        "description": "List visible Windows desktop windows (title, process, hwnd, active state).",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "desktop_focus_window",
        "description": "Bring a visible desktop window to the foreground by title or hwnd.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "title_substring": {"type": "string"},
                "hwnd": {"type": "integer"},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "desktop_ui_tree",
        "description": (
            "Inspect the Windows UI Automation accessibility tree of the foreground or named "
            "window and assign semantic refs (u1, u2...) with normalized [0..1000] coords."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "title_substring": {"type": "string"},
                "hwnd": {"type": "integer"},
                "max_elements": {"type": "integer"},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "desktop_invoke",
        "description": (
            "Click a Windows UI Automation element returned by desktop_ui_tree (e.g. 'u1')."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "ref": {"type": "string"},
                "button": {"type": "string", "enum": ["left", "right", "middle"]},
                "clicks": {"type": "integer"},
            },
            "required": ["ref"],
            "additionalProperties": False,
        },
    },
    {
        "name": "desktop_screenshot",
        "description": (
            "Capture a DPI-aware desktop or active-window screenshot saved to conversation files. "
            "Use normalized [0..1000] coordinates for follow-up clicks."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "filename": {"type": "string"},
                "window_only": {"type": "boolean"},
                "include_image": {"type": "boolean"},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "desktop_click",
        "description": (
            "Click at normalized [0..1000] desktop coordinates "
            "(top-left=(0,0), bottom-right=(1000,1000))."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "x": {"type": "number"},
                "y": {"type": "number"},
                "button": {"type": "string", "enum": ["left", "right", "middle"]},
                "clicks": {"type": "integer"},
            },
            "required": ["x", "y"],
            "additionalProperties": False,
        },
    },
    {
        "name": "desktop_drag",
        "description": "Drag the mouse between two normalized [0..1000] desktop coordinates.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "x1": {"type": "number"},
                "y1": {"type": "number"},
                "x2": {"type": "number"},
                "y2": {"type": "number"},
            },
            "required": ["x1", "y1", "x2", "y2"],
            "additionalProperties": False,
        },
    },
    {
        "name": "desktop_scroll",
        "description": (
            "Scroll mouse wheel at normalized [0..1000] coordinates "
            "(negative delta scrolls down)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "x": {"type": "number"},
                "y": {"type": "number"},
                "delta": {"type": "integer"},
            },
            "required": ["x", "y"],
            "additionalProperties": False,
        },
    },
    {
        "name": "desktop_type",
        "description": "Type Unicode text into the active desktop window via Win32 SendInput.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "text": {"type": "string"},
                "submit": {"type": "boolean"},
            },
            "required": ["text"],
            "additionalProperties": False,
        },
    },
    {
        "name": "desktop_hotkey",
        "description": (
            "Send a keyboard shortcut to the active desktop window "
            "(e.g. Ctrl+s, Alt+Tab, Enter)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {"keys": {"type": "string"}},
            "required": ["keys"],
            "additionalProperties": False,
        },
    },
    {
        "name": "desktop_close",
        "description": "Shut down Simjecture's persistent Windows desktop helper process.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
)


def _describe_browser_request(name: str, args: dict[str, Any]) -> str:
    url = str(args.get("url") or "").strip()
    if name == "browser_navigate" and url:
        return f"Open {url}"
    return f"Use external browser ({name.removeprefix('browser_')})"


def _describe_desktop_request(name: str, args: dict[str, Any]) -> str:
    title = str(args.get("title_substring") or "").strip()
    if title:
        return f"Control desktop window ({title})"
    return f"Control desktop ({name.removeprefix('desktop_')})"


class ComputerUseDispatcher:
    """Permission-enforcing stateful dispatcher shared by MCP, CLI, and builtin tools."""

    def __init__(
        self,
        *,
        workspace_root: Path | None,
        project_id: str | None = None,
        hosted: bool = False,
        allow_local_cli: bool = False,
        state_dir: Path | None = None,
        screenshot_dir: Path | None = None,
        approval_wait_seconds: float = 0.0,
    ) -> None:
        self._workspace_root = (
            Path(workspace_root).resolve() if workspace_root is not None else None
        )
        self._project_id = project_id
        self._hosted = bool(hosted)
        self._allow_local_cli = bool(allow_local_cli)
        self._approval_wait_seconds = max(0.0, float(approval_wait_seconds))
        if state_dir is not None:
            self._state_dir = Path(state_dir).resolve()
        elif self._workspace_root is not None:
            self._state_dir = self._workspace_root / "computer-use"
        else:
            self._state_dir = (Path.home() / ".local/share/simjecture/computer-use").resolve()
        self._screenshot_dir = Path(screenshot_dir).resolve() if screenshot_dir else None
        self._browser: BrowserSession | None = None
        self._desktop: DesktopSession | None = None

    def _effective_screenshot_dir(self) -> Path:
        if self._screenshot_dir is not None:
            return self._screenshot_dir
        if self._workspace_root is not None and self._project_id:
            return (
                self._workspace_root.parent
                / "projects"
                / self._project_id
                / "files"
                / "computer-use"
            ).resolve()
        return (self._state_dir / "screenshots").resolve()

    def _check_tier_permission(self, tier: str, action: str, reason: str = "") -> None:
        if self._hosted:
            raise ComputerUsePermissionError(
                "Computer Use is disabled in hosted mode.",
                tier=tier,
                code="permission_denied",
                global_policy="deny",
                session_policy="deny",
            )
        if self._allow_local_cli and self._workspace_root is None:
            return
        if self._workspace_root is None:
            raise ComputerUsePermissionError(
                "Workspace root is required to verify Computer Use permissions.",
                tier=tier,
                code="permission_denied",
            )
        require_permission(
            self._workspace_root,
            self._project_id,
            tier=tier,
            action=action,
            reason=reason,
            hosted=self._hosted,
            wait_seconds=self._approval_wait_seconds,
        )

    def _ensure_desktop_session(self) -> DesktopSession:
        policy = load_global_policy(self._workspace_root) if self._workspace_root else {}
        if self._desktop is None:
            self._desktop = DesktopSession(
                self._state_dir,
                failsafe_corner=bool(policy.get("desktop_failsafe_corner", True)),
                allowed_windows=str(policy.get("desktop_allowed_windows") or ""),
            )
        return self._desktop

    def _ensure_browser_session(self) -> BrowserSession:
        policy = load_global_policy(self._workspace_root) if self._workspace_root else {}
        pref = str(policy.get("preferred_browser") or "auto")
        cdp_url = str(policy.get("cdp_url") or "")
        headless = bool(policy.get("browser_headless", False))
        if self._browser is None:
            self._browser = BrowserSession(
                self._state_dir,
                preferred_browser=pref,
                cdp_url=cdp_url,
                headless=headless,
            )
        return self._browser

    def _audit(
        self, action: str, details: dict[str, Any], *, tier: str = "browser", ok: bool = True
    ) -> None:
        if self._workspace_root is not None:
            append_audit_entry(
                self._workspace_root,
                self._project_id,
                tier=tier,
                action=action,
                details=details,
                ok=ok,
            )

    def call(self, name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        args = dict(arguments or {})
        if name == "browser_status":
            policy = load_global_policy(self._workspace_root) if self._workspace_root else {}
            perm = (
                resolve_permission(
                    self._workspace_root, self._project_id, "browser", hosted=self._hosted
                ).to_dict()
                if self._workspace_root is not None
                else {"tier": "browser", "allowed": self._allow_local_cli, "scope": "local_cli"}
            )
            pending = (
                load_pending_request(self._workspace_root, self._project_id)
                if self._workspace_root is not None
                else None
            )
            runtime = browser_runtime_status(
                self._state_dir,
                preferred_browser=str(policy.get("preferred_browser") or "auto"),
                cdp_url=str(policy.get("cdp_url") or ""),
            )
            return {"permission": perm, "pending_request": pending, "runtime": runtime}

        if name == "browser_request_permission":
            if self._hosted or self._workspace_root is None:
                return {
                    "ok": False,
                    "code": "permission_denied",
                    "error": "Unavailable in this mode.",
                }
            perm = resolve_permission(self._workspace_root, self._project_id, "browser")
            if perm.allowed:
                return {"ok": True, "already_allowed": True, "permission": perm.to_dict()}
            pending = record_pending_request(
                self._workspace_root,
                self._project_id,
                tier="browser",
                action="browser_request_permission",
                reason=str(args.get("reason") or "Agent requested external browser control"),
            )
            return {
                "ok": False,
                "code": "permission_required",
                "permission": perm.to_dict(),
                "pending_request": pending,
                "message": "Permission request sent to the user in Simjecture.",
            }

        if name == "desktop_status":
            supported, host_info = desktop_host_supported()
            perm = (
                resolve_permission(
                    self._workspace_root, self._project_id, "desktop", hosted=self._hosted
                ).to_dict()
                if self._workspace_root is not None
                else {"tier": "desktop", "allowed": self._allow_local_cli, "scope": "local_cli"}
            )
            pending = (
                load_pending_request(self._workspace_root, self._project_id)
                if self._workspace_root is not None
                else None
            )
            runtime = (
                self._desktop.status()
                if self._desktop is not None
                else {"supported": supported, "host_info": host_info, "running": False}
            )
            return {
                "experimental": True,
                "permission": perm,
                "pending_request": pending,
                "runtime": runtime,
            }

        if name == "desktop_request_permission":
            if self._hosted or self._workspace_root is None:
                return {
                    "ok": False,
                    "code": "permission_denied",
                    "error": "Unavailable in this mode.",
                }
            perm = resolve_permission(self._workspace_root, self._project_id, "desktop")
            if perm.allowed:
                return {"ok": True, "already_allowed": True, "permission": perm.to_dict()}
            pending = record_pending_request(
                self._workspace_root,
                self._project_id,
                tier="desktop",
                action="desktop_request_permission",
                reason=str(args.get("reason") or "Agent requested experimental desktop control"),
            )
            return {
                "ok": False,
                "code": "permission_required",
                "permission": perm.to_dict(),
                "pending_request": pending,
                "message": "Desktop permission request sent to the user in Simjecture.",
            }

        if name.startswith("desktop_"):
            self._check_tier_permission(
                "desktop", name, reason=_describe_desktop_request(name, args)
            )
            desktop = self._ensure_desktop_session()
            try:
                res = self._dispatch_desktop(desktop, name, args)
            except Exception as exc:
                self._audit(name, {"error": str(exc)[:200]}, tier="desktop", ok=False)
                raise
            safe_args = {k: v for k, v in args.items() if k != "text"}
            self._audit(name, safe_args, tier="desktop", ok=True)
            return res

        self._check_tier_permission(
            "browser", name, reason=_describe_browser_request(name, args)
        )
        session = self._ensure_browser_session()
        try:
            res = self._dispatch_browser(session, name, args)
        except Exception as exc:
            self._audit(name, {"error": str(exc)[:200]}, tier="browser", ok=False)
            raise
        self._audit(name, {k: v for k, v in args.items() if k != "text"}, tier="browser", ok=True)
        return res


    def _dispatch_browser(
        self, session: BrowserSession, name: str, args: dict[str, Any]
    ) -> dict[str, Any]:
        if name == "browser_navigate":
            return session.navigate(
                str(args.get("url") or ""),
                wait_seconds=float(args.get("wait_seconds", 10.0)),
            )
        if name == "browser_snapshot":
            return session.snapshot(
                max_elements=int(args.get("max_elements", 150)),
                include_text=bool(args.get("include_text", True)),
            )
        if name == "browser_click":
            return session.click(
                ref=args.get("ref"),
                selector=args.get("selector"),
                text=args.get("text"),
            )
        if name == "browser_type":
            return session.type_text(
                str(args.get("text") or ""),
                ref=args.get("ref"),
                selector=args.get("selector"),
                clear=bool(args.get("clear", True)),
                submit=bool(args.get("submit", False)),
            )
        if name == "browser_press":
            return session.press_key(str(args.get("key") or ""))
        if name == "browser_select":
            return session.select_option(
                str(args.get("value") or ""),
                ref=args.get("ref"),
                selector=args.get("selector"),
            )
        if name == "browser_scroll":
            return session.scroll(
                direction=str(args.get("direction") or "down"),
                amount=int(args.get("amount", 600)),
                ref=args.get("ref"),
            )
        if name == "browser_wait":
            return session.wait(
                seconds=float(args.get("seconds", 1.0)),
                text=args.get("text"),
                selector=args.get("selector"),
            )
        if name == "browser_tabs":
            return session.tabs(
                action=str(args.get("action") or "list"),
                tab_id=args.get("tab_id"),
                url=args.get("url"),
                query=args.get("query"),
            )
        if name == "browser_back":
            return session.back()
        if name == "browser_forward":
            return session.forward()
        if name == "browser_extract_text":
            return session.extract_text(
                selector=args.get("selector"),
                max_chars=int(args.get("max_chars", 24000)),
            )
        if name == "browser_screenshot":
            return session.screenshot(
                self._effective_screenshot_dir(),
                filename=args.get("filename"),
                full_page=bool(args.get("full_page", False)),
                include_base64=bool(args.get("include_image", False)),
            )
        if name == "browser_close":
            return session.close(stop_browser=bool(args.get("stop_browser", False)))
        raise ValueError(f"Unknown Computer Use tool: {name}")

    def _dispatch_desktop(
        self, desktop: DesktopSession, name: str, args: dict[str, Any]
    ) -> dict[str, Any]:
        if name == "desktop_windows":
            return desktop.windows()
        if name == "desktop_focus_window":
            return desktop.focus_window(
                title_substring=args.get("title_substring"),
                hwnd=args.get("hwnd"),
            )
        if name == "desktop_ui_tree":
            return desktop.ui_tree(
                title_substring=args.get("title_substring"),
                hwnd=args.get("hwnd"),
                max_elements=int(args.get("max_elements", 120)),
            )
        if name == "desktop_invoke":
            return desktop.invoke(
                str(args.get("ref") or ""),
                button=str(args.get("button") or "left"),
                clicks=int(args.get("clicks", 1)),
            )
        if name == "desktop_screenshot":
            return desktop.screenshot(
                self._effective_screenshot_dir(),
                filename=args.get("filename"),
                window_only=bool(args.get("window_only", False)),
                include_base64=bool(args.get("include_image", False)),
            )
        if name == "desktop_click":
            return desktop.click(
                float(args["x"]),
                float(args["y"]),
                button=str(args.get("button") or "left"),
                clicks=int(args.get("clicks", 1)),
            )
        if name == "desktop_drag":
            return desktop.drag(
                float(args["x1"]),
                float(args["y1"]),
                float(args["x2"]),
                float(args["y2"]),
            )
        if name == "desktop_scroll":
            return desktop.scroll(
                float(args["x"]),
                float(args["y"]),
                delta=int(args.get("delta", -360)),
            )
        if name == "desktop_type":
            return desktop.type_text(
                str(args.get("text") or ""),
                submit=bool(args.get("submit", False)),
            )
        if name == "desktop_hotkey":
            return desktop.hotkey(str(args.get("keys") or ""))
        if name == "desktop_close":
            res = desktop.close()
            self._desktop = None
            return res
        raise ValueError(f"Unknown Desktop tool: {name}")

    def close(self, *, stop_browser: bool = False) -> None:
        if self._browser is not None:
            self._browser.close(stop_browser=stop_browser)
            self._browser = None
        elif stop_browser:
            stop_managed_browser(self._state_dir)
        if self._desktop is not None:
            self._desktop.close()
            self._desktop = None
        elif stop_browser:
            stop_desktop_worker(self._state_dir)


def create_computer_use_server(
    dispatcher: ComputerUseDispatcher,
    *,
    tiers: tuple[str, ...] = ("browser",),
) -> Any:
    """Create an MCP stdio server exposing permission-gated Computer Use tools."""
    mcp_types, server_cls = import_mcp_sdk()
    definitions: list[dict[str, Any]] = []
    if "browser" in tiers:
        definitions.extend(BROWSER_TOOL_DEFINITIONS)
    if "desktop" in tiers:
        definitions.extend(DESKTOP_TOOL_DEFINITIONS)

    async def call_handler(*args: Any, **kwargs: Any) -> Any:
        name, arguments = extract_call_tool_args(*args, **kwargs)
        try:
            result = await asyncio.to_thread(dispatcher.call, name, dict(arguments))
        except ComputerUsePermissionError as exc:
            return sdk_result(mcp_types, exc.to_payload(), error=True)
        except Exception as exc:
            return sdk_result(
                mcp_types, {"ok": False, "error": str(exc)[:2000], "tool": name}, error=True
            )
        if (
            name in {"browser_screenshot", "desktop_screenshot"}
            and isinstance(result, dict)
            and result.get("data")
        ):
            meta = {k: v for k, v in result.items() if k != "data"}
            # Omit structuredContent when returning ImageContent for Codex CLI compatibility.
            return sdk_model(
                mcp_types.CallToolResult,
                content=[
                    _sdk_text(mcp_types, _compact_json(meta)),
                    sdk_model(
                        mcp_types.ImageContent,
                        type="image",
                        data=result["data"],
                        mimeType=str(result.get("mime_type") or "image/png"),
                    ),
                ],
                isError=False,
            )
        return sdk_result(mcp_types, result, error=False)

    return build_lowlevel_server(
        "simjecture-computer",
        version="0.1.0",
        instructions=(
            "Simjecture permission-gated external browser control. Prefer DOM/ARIA "
            "snapshots (browser_navigate, browser_snapshot, browser_click, browser_type) "
            "over screenshots."
        ),
        definitions=definitions,
        call_handler=call_handler,
        mcp_types=mcp_types,
        server_cls=server_cls,
    )


def run_mcp_stdio(
    *,
    workspace_root: Path | None,
    project_id: str | None = None,
    tiers: tuple[str, ...] = ("browser",),
    allow_local_cli: bool = False,
) -> int:
    """Run the Computer Use stdio MCP server until EOF."""
    dispatcher = ComputerUseDispatcher(
        workspace_root=workspace_root,
        project_id=project_id,
        allow_local_cli=allow_local_cli,
        approval_wait_seconds=180.0,
    )
    server = create_computer_use_server(dispatcher, tiers=tiers)
    try:
        asyncio.run(run_stdio(server=server))
    finally:
        dispatcher.close(stop_browser=False)
    return 0
