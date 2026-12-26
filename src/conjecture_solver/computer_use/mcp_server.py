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
from ..path_safety import resolve_contained_path
from .browser_launch import (
    browser_runtime_status,
    stop_managed_browser,
    workspace_playwright_extension,
)
from .browser_session import BrowserSession
from .desktop_session import DesktopSession, detect_windows_mcp, stop_desktop_worker
from .permissions import (
    ComputerUsePermissionError,
    append_audit_entry,
    load_global_policy,
    load_pending_request,
    mark_browser_use,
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
            "(Allow for this chat or Allow always). Call this when browser permission is 'ask'."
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
            "Inspect experimental Tier 2 Windows-MCP support, permission state, and status."
        ),
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "desktop_request_permission",
        "description": (
            "Ask the user in Simjecture UI for experimental desktop control permission."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {"reason": {"type": "string"}},
            "required": ["reason"],
            "additionalProperties": False,
        },
    },
    {
        "name": "desktop_snapshot",
        "description": (
            "Capture Windows desktop state, open windows, and UI Automation element labels "
            "via standard windows-mcp Snapshot."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "use_vision": {"type": "boolean"},
                "use_dom": {"type": "boolean"},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "desktop_screenshot",
        "description": (
            "Capture a desktop screenshot via windows-mcp and save it to conversation files."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "filename": {"type": "string"},
                "use_annotation": {"type": "boolean"},
                "include_image": {"type": "boolean"},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "desktop_click",
        "description": (
            "Click at screen pixel loc=[x, y] or Snapshot element label via windows-mcp Click."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "loc": {"type": "array", "items": {"type": "integer"}},
                "label": {"type": "integer"},
                "button": {"type": "string", "enum": ["left", "right", "middle"]},
                "clicks": {"type": "integer"},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "desktop_move",
        "description": "Move or drag the cursor via windows-mcp Move.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "loc": {"type": "array", "items": {"type": "integer"}},
                "label": {"type": "integer"},
                "drag": {"type": "boolean"},
                "from_loc": {"type": "array", "items": {"type": "integer"}},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "desktop_scroll",
        "description": "Scroll vertically via windows-mcp Scroll.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "loc": {"type": "array", "items": {"type": "integer"}},
                "label": {"type": "integer"},
                "direction": {"type": "string", "enum": ["up", "down"]},
                "wheel_times": {"type": "integer"},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "desktop_type",
        "description": "Type text at loc=[x,y] or a Snapshot label via windows-mcp Type.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "text": {"type": "string"},
                "loc": {"type": "array", "items": {"type": "integer"}},
                "label": {"type": "integer"},
                "clear": {"type": "boolean"},
                "press_enter": {"type": "boolean"},
            },
            "required": ["text"],
            "additionalProperties": False,
        },
    },
    {
        "name": "desktop_hotkey",
        "description": (
            "Send a keyboard shortcut (e.g. 'win', 'ctrl+s', 'alt+tab') via windows-mcp."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {"shortcut": {"type": "string"}},
            "required": ["shortcut"],
            "additionalProperties": False,
        },
    },
    {
        "name": "desktop_app",
        "description": "Launch, switch to, or resize a Windows application via windows-mcp App.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "mode": {"type": "string", "enum": ["launch", "switch", "resize"]},
                "name": {"type": "string"},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "desktop_control_status",
        "description": "Query or release active AI desktop control via windows-mcp ControlStatus.",
        "inputSchema": {
            "type": "object",
            "properties": {"release": {"type": "boolean"}},
            "additionalProperties": False,
        },
    },
    {
        "name": "desktop_call",
        "description": "Call any allowed windows-mcp tool directly by name and JSON arguments.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "tool": {"type": "string"},
                "arguments": {"type": "object"},
            },
            "required": ["tool"],
            "additionalProperties": False,
        },
    },
    {
        "name": "desktop_close",
        "description": "Close the windows-mcp desktop session and release control.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
)


def _describe_browser_request(name: str, args: dict[str, Any]) -> str:
    url = str(args.get("url") or "").strip()
    if name == "browser_navigate" and url:
        return f"Open {url}"
    return f"Use external browser ({name.removeprefix('browser_')})"


def _describe_desktop_request(name: str, args: dict[str, Any]) -> str:
    detail = str(args.get("name") or args.get("tool") or "").strip()
    if detail:
        return f"Control desktop ({detail})"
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
        one_shot: bool = False,
    ) -> None:
        self._workspace_root = (
            Path(workspace_root).resolve() if workspace_root is not None else None
        )
        self._project_id = project_id
        self._hosted = bool(hosted)
        self._allow_local_cli = bool(allow_local_cli)
        self._approval_wait_seconds = max(0.0, float(approval_wait_seconds))
        self._cli_scope = (project_id or "") if one_shot else None
        if state_dir is not None:
            self._state_dir = Path(state_dir).resolve()
        elif self._workspace_root is not None:
            self._state_dir = self._workspace_root / "computer-use"
        else:
            self._state_dir = (Path.home() / ".local/share/simjecture/computer-use").resolve()
        self._screenshot_dir = Path(screenshot_dir) if screenshot_dir else None
        self._browser: BrowserSession | None = None
        self._browser_use: Any = None
        self._desktop: DesktopSession | None = None

    def _effective_screenshot_dir(self) -> Path:
        if self._screenshot_dir is not None:
            return self._screenshot_dir
        if self._workspace_root is not None and self._project_id:
            return resolve_contained_path(
                self._workspace_root.parent / "projects",
                Path(self._project_id) / "files" / "computer-use",
                allow_hidden=False,
            )
        return resolve_contained_path(self._state_dir, "screenshots")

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
        if self._desktop is None:
            self._desktop = DesktopSession(self._state_dir, cli_scope=self._cli_scope)
        return self._desktop

    def _ensure_browser_session(self) -> BrowserSession:
        policy = load_global_policy(self._workspace_root) if self._workspace_root else {}
        if self._workspace_root is not None:
            extension = workspace_playwright_extension(self._state_dir, policy)
            if extension:
                if not extension.get("ready"):
                    raise ValueError(
                        "Playwright Extension detected. Check Node.js and the browser "
                        "installation before connecting to your signed-in profile."
                    )
                raise ValueError(
                    "This workspace uses the Playwright Extension. Use the attached playwright "
                    "MCP browser_tabs(action='list') tool and select the existing tab in the "
                    "extension. If unavailable, report the connection problem and stop. "
                    "No separate browser was opened."
                )
        pref = str(policy.get("preferred_browser") or "auto")
        cdp_url = str(policy.get("cdp_url") or "")
        headless = bool(policy.get("browser_headless", False))
        if self._browser is None:
            self._browser = BrowserSession(
                self._state_dir,
                preferred_browser=pref,
                cdp_url=cdp_url,
                headless=headless,
                cli_scope=self._cli_scope,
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
                load_pending_request(self._workspace_root, self._project_id, tier="browser")
                if self._workspace_root is not None
                else None
            )
            runtime = browser_runtime_status(
                self._state_dir,
                preferred_browser=str(policy.get("preferred_browser") or "auto"),
                cdp_url=str(policy.get("cdp_url") or ""),
                headless=bool(policy.get("browser_headless")),
            )
            return {"permission": perm, "pending_request": pending, "runtime": runtime}

        if name in {"browser_request_permission", "desktop_request_permission"}:
            tier = name.split("_", 1)[0]
            if self._hosted or self._workspace_root is None or not self._project_id:
                return {
                    "ok": False,
                    "code": "permission_denied",
                    "error": "Permission requests require a local conversation.",
                }
            before = resolve_permission(self._workspace_root, self._project_id, tier)
            try:
                permission = require_permission(
                    self._workspace_root,
                    self._project_id,
                    tier=tier,
                    action=name,
                    reason=str(args.get("reason") or f"Agent requested {tier} control"),
                    wait_seconds=self._approval_wait_seconds,
                )
            except ComputerUsePermissionError as exc:
                current = resolve_permission(self._workspace_root, self._project_id, tier)
                return {**exc.to_payload(), "permission": current.to_dict()}
            return {
                "ok": True,
                "already_allowed": before.allowed,
                "permission": permission.to_dict(),
            }

        if name == "desktop_status":
            wmcp = detect_windows_mcp()
            perm = (
                resolve_permission(
                    self._workspace_root, self._project_id, "desktop", hosted=self._hosted
                ).to_dict()
                if self._workspace_root is not None
                else {"tier": "desktop", "allowed": self._allow_local_cli, "scope": "local_cli"}
            )
            pending = (
                load_pending_request(self._workspace_root, self._project_id, tier="desktop")
                if self._workspace_root is not None
                else None
            )
            runtime = (
                self._desktop.status()
                if self._desktop is not None
                else {
                    "provider": "windows-mcp",
                    "supported": bool(wmcp.get("supported")),
                    "installed": bool(wmcp.get("installed")),
                    "host_info": wmcp.get("host_info"),
                    "running": False,
                }
            )
            return {
                "experimental": True,
                "permission": perm,
                "pending_request": pending,
                "runtime": runtime,
            }

        if name.startswith("desktop_"):
            self._check_tier_permission(
                "desktop", name, reason=_describe_desktop_request(name, args)
            )
            desktop = self._ensure_desktop_session()
            try:
                res = self._dispatch_desktop(desktop, name, args)
            except Exception as exc:
                self._audit(name, {"error": type(exc).__name__}, tier="desktop", ok=False)
                raise
            safe_args = {k: v for k, v in args.items() if k != "text"}
            self._audit(name, safe_args, tier="desktop", ok=res.get("ok") is not False)
            return res

        self._check_tier_permission(
            "browser", name, reason=_describe_browser_request(name, args)
        )
        session = self._ensure_browser_session()
        if self._workspace_root and self._project_id and self._browser_use is None:
            self._browser_use = mark_browser_use(self._workspace_root, self._project_id)
            require_permission(self._workspace_root, self._project_id, tier="browser", action=name)
        try:
            res = self._dispatch_browser(session, name, args)
        except Exception as exc:
            self._audit(name, {"error": type(exc).__name__}, tier="browser", ok=False)
            raise
        safe_args = {k: v for k, v in args.items() if k != "text"}
        self._audit(name, safe_args, tier="browser", ok=res.get("ok") is not False)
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
            return session.close(
                stop_browser=bool(args.get("stop_browser", False)), forget_tab=True
            )
        raise ValueError(f"Unknown Computer Use tool: {name}")

    def _dispatch_desktop(
        self, desktop: DesktopSession, name: str, args: dict[str, Any]
    ) -> dict[str, Any]:
        if name == "desktop_snapshot":
            vision = bool(args.get("use_vision", False))
            return desktop.snapshot(
                use_vision=vision,
                use_dom=bool(args.get("use_dom", False)),
                output_dir=self._effective_screenshot_dir() if vision else None,
                include_base64=bool(args.get("include_image")),
            )
        if name == "desktop_screenshot":
            return desktop.screenshot(
                self._effective_screenshot_dir(),
                filename=args.get("filename"),
                use_annotation=bool(args.get("use_annotation", False)),
                include_base64=bool(args.get("include_image", False)),
            )
        if name == "desktop_click":
            return desktop.click(
                loc=args.get("loc"),
                label=args.get("label"),
                button=str(args.get("button") or "left"),
                clicks=int(args.get("clicks", 1)),
            )
        if name == "desktop_move":
            return desktop.move(
                loc=args.get("loc"),
                label=args.get("label"),
                drag=bool(args.get("drag", False)),
                from_loc=args.get("from_loc"),
            )
        if name == "desktop_scroll":
            return desktop.scroll(
                loc=args.get("loc"),
                label=args.get("label"),
                direction=str(args.get("direction") or "down"),
                wheel_times=int(args.get("wheel_times", 3)),
            )
        if name == "desktop_type":
            return desktop.type_text(
                str(args.get("text") or ""),
                loc=args.get("loc"),
                label=args.get("label"),
                clear=bool(args.get("clear", False)),
                press_enter=bool(args.get("press_enter", False)),
            )
        if name == "desktop_hotkey":
            shortcut = str(args.get("shortcut") or args.get("keys") or "")
            return desktop.hotkey(shortcut)
        if name == "desktop_app":
            return desktop.app(
                mode=str(args.get("mode") or "launch"),
                name=args.get("name"),
            )
        if name == "desktop_control_status":
            return desktop.control_status(release=bool(args.get("release", False)))
        if name == "desktop_call":
            raw_tool = str(args.get("tool") or "")
            raw_args = args.get("arguments")
            return desktop.call_tool(
                raw_tool,
                raw_args if isinstance(raw_args, dict) else {},
                output_dir=self._effective_screenshot_dir(),
            )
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
        if self._browser_use is not None:
            self._browser_use.close()
            self._browser_use = None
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
    exposed = {tool["name"] for tool in definitions}

    async def call_handler(*args: Any, **kwargs: Any) -> Any:
        name, arguments = extract_call_tool_args(*args, **kwargs)
        try:
            if name not in exposed:
                raise ValueError(f"Tool is not enabled on this Computer Use server: {name}")
            params = dict(arguments)
            if name == "desktop_snapshot" and params.get("use_vision"):
                params["include_image"] = True
            result = await asyncio.to_thread(dispatcher.call, name, params)
        except ComputerUsePermissionError as exc:
            return sdk_result(mcp_types, exc.to_payload(), error=True)
        except Exception as exc:
            return sdk_result(
                mcp_types, {"ok": False, "error": str(exc)[:2000], "tool": name}, error=True
            )
        if result.get("ok") is False:
            return sdk_result(mcp_types, result, error=True)
        if (
            name in {"browser_screenshot", "desktop_screenshot", "desktop_snapshot"}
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
