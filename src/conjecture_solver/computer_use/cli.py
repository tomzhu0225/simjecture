"""CLI entrypoints for ``simjecture computer`` (status, permissions, MCP, browser)."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from .browser_launch import stop_managed_browser
from .mcp_server import ComputerUseDispatcher, run_mcp_stdio
from .permissions import (
    ComputerUsePermissionError,
    record_pending_request,
    resolve_permission,
    revoke_all_permissions,
    set_conversation_permission,
)


def _emit_json(payload: Any) -> None:
    print(json.dumps(payload, indent=2, ensure_ascii=False))


def _resolve_state_dir(workspace: Path | None) -> Path:
    if workspace is not None:
        return workspace.resolve() / "computer-use"
    return (Path.home() / ".local/share/simjecture/computer-use").resolve()


def _handle_status(args: argparse.Namespace) -> int:
    if args.workspace is not None:
        disp = ComputerUseDispatcher(
            workspace_root=args.workspace,
            project_id=args.project,
            allow_local_cli=False,
        )
        _emit_json(disp.call("browser_status", {}))
    else:
        disp = ComputerUseDispatcher(
            workspace_root=None,
            project_id=None,
            allow_local_cli=True,
            state_dir=_resolve_state_dir(None),
        )
        _emit_json(disp.call("browser_status", {}))
    return 0


def _handle_mcp(args: argparse.Namespace) -> int:
    tiers = tuple(t.strip().lower() for t in str(args.tiers or "browser").split(",") if t.strip())
    return run_mcp_stdio(
        workspace_root=args.workspace,
        project_id=args.project,
        tiers=tiers,
        allow_local_cli=bool(args.allow_local),
    )


def _handle_request_permission(args: argparse.Namespace) -> int:
    if args.workspace is None or not args.project:
        raise ValueError("--workspace and --project are required to request permission")
    decision = resolve_permission(args.workspace, args.project, args.tier)
    if decision.allowed:
        _emit_json({"ok": True, "already_allowed": True, "permission": decision.to_dict()})
        return 0
    pending = record_pending_request(
        args.workspace,
        args.project,
        tier=args.tier,
        action="request_permission",
        reason=args.reason or f"Agent requested {args.tier} control",
    )
    _emit_json(
        {
            "ok": False,
            "code": "permission_required",
            "permission": decision.to_dict(),
            "pending_request": pending,
            "next_step": (
                "Ask the user to approve browser control in Simjecture "
                "(Allow this session or Allow always)."
            ),
        }
    )
    return 0


def _handle_grant(args: argparse.Namespace) -> int:
    if args.workspace is None or not args.project:
        raise ValueError("--workspace and --project are required")
    res = set_conversation_permission(args.workspace, args.project, args.tier, args.decision)
    _emit_json({"ok": True, "permission": res})
    return 0


def _handle_revoke(args: argparse.Namespace) -> int:
    if args.workspace is None:
        raise ValueError("--workspace is required to revoke workspace permissions")
    res = revoke_all_permissions(args.workspace, target_policy=args.policy)
    stopped = stop_managed_browser(args.workspace.resolve() / "computer-use")
    _emit_json({"ok": True, **res, "stopped_managed_browser": stopped})
    return 0


def _handle_browser(args: argparse.Namespace) -> int:
    disp = ComputerUseDispatcher(
        workspace_root=args.workspace,
        project_id=args.project,
        allow_local_cli=bool(args.allow_local and args.workspace is None),
        state_dir=_resolve_state_dir(args.workspace),
        approval_wait_seconds=0.0 if args.no_wait else 180.0,
    )
    sub = args.browser_action
    if sub == "navigate":
        tool_name, tool_args = (
            "browser_navigate",
            {"url": args.url, "wait_seconds": args.wait_seconds},
        )
    elif sub == "snapshot":
        tool_name, tool_args = (
            "browser_snapshot",
            {"max_elements": args.max_elements, "include_text": not args.no_text},
        )
    elif sub == "click":
        tool_name, tool_args = (
            "browser_click",
            {"ref": args.ref, "selector": args.selector, "text": args.text},
        )
    elif sub == "type":
        tool_name, tool_args = (
            "browser_type",
            {
                "text": args.value,
                "ref": args.ref,
                "selector": args.selector,
                "clear": not args.append,
                "submit": bool(args.submit),
            },
        )
    elif sub == "press":
        tool_name, tool_args = ("browser_press", {"key": args.key})
    elif sub == "select":
        tool_name, tool_args = (
            "browser_select",
            {"value": args.value, "ref": args.ref, "selector": args.selector},
        )
    elif sub == "scroll":
        tool_name, tool_args = (
            "browser_scroll",
            {"direction": args.direction, "amount": args.amount, "ref": args.ref},
        )
    elif sub == "wait":
        tool_name, tool_args = (
            "browser_wait",
            {"seconds": args.seconds, "text": args.text, "selector": args.selector},
        )
    elif sub == "tabs":
        tool_name, tool_args = (
            "browser_tabs",
            {
                "action": args.tab_action,
                "tab_id": args.tab_id,
                "url": args.url,
                "query": args.query,
            },
        )
    elif sub == "back":
        tool_name, tool_args = ("browser_back", {})
    elif sub == "forward":
        tool_name, tool_args = ("browser_forward", {})
    elif sub == "extract-text":
        tool_name, tool_args = (
            "browser_extract_text",
            {"selector": args.selector, "max_chars": args.max_chars},
        )
    elif sub == "screenshot":
        tool_name, tool_args = (
            "browser_screenshot",
            {"filename": args.filename, "full_page": bool(args.full_page)},
        )
    elif sub == "close":
        tool_name, tool_args = ("browser_close", {"stop_browser": bool(args.stop_browser)})
    else:
        raise ValueError(f"Unknown browser action: {sub}")
    try:
        result = disp.call(tool_name, {k: v for k, v in tool_args.items() if v is not None})
    except ComputerUsePermissionError as exc:
        _emit_json(exc.to_payload())
        return 3
    _emit_json(result)
    return 0


def configure_parser(parser: argparse.ArgumentParser) -> None:
    sub = parser.add_subparsers(dest="computer_command", required=True)

    p_status = sub.add_parser("status", help="Inspect detected browsers and permission status")
    p_status.add_argument("--workspace", type=Path, default=None)
    p_status.add_argument("--project", default=None)
    p_status.set_defaults(handler=_handle_status)

    p_mcp = sub.add_parser("mcp", help="Run the Computer Use stdio MCP server")
    p_mcp.add_argument("--workspace", type=Path, default=None)
    p_mcp.add_argument("--project", default=None)
    p_mcp.add_argument("--tiers", default="browser")
    p_mcp.add_argument("--allow-local", action="store_true")
    p_mcp.set_defaults(handler=_handle_mcp)

    p_req = sub.add_parser("request-permission", help="Request user approval in Simjecture UI")
    p_req.add_argument("--workspace", type=Path, required=True)
    p_req.add_argument("--project", required=True)
    p_req.add_argument("--tier", default="browser", choices=["browser"])
    p_req.add_argument("--reason", default="")
    p_req.set_defaults(handler=_handle_request_permission)

    p_grant = sub.add_parser("grant", help="Grant or deny Computer Use for a conversation")
    p_grant.add_argument("--workspace", type=Path, required=True)
    p_grant.add_argument("--project", required=True)
    p_grant.add_argument("--tier", default="browser", choices=["browser"])
    p_grant.add_argument(
        "--decision", required=True, choices=["allow_session", "allow_always", "deny", "inherit"]
    )
    p_grant.set_defaults(handler=_handle_grant)

    p_rev = sub.add_parser("revoke", help="Revoke all Computer Use permissions and stop browser")
    p_rev.add_argument("--workspace", type=Path, required=True)
    p_rev.add_argument("--policy", default="ask", choices=["ask", "deny"])
    p_rev.set_defaults(handler=_handle_revoke)

    p_br = sub.add_parser("browser", help="Control an external browser via DOM/ARIA CDP")
    p_br.add_argument("--workspace", type=Path, default=None)
    p_br.add_argument("--project", default=None)
    p_br.add_argument("--allow-local", action="store_true")
    p_br.add_argument("--no-wait", action="store_true")
    bsub = p_br.add_subparsers(dest="browser_action", required=True)

    b_nav = bsub.add_parser("navigate")
    b_nav.add_argument("url")
    b_nav.add_argument("--wait-seconds", type=float, default=10.0)
    b_nav.set_defaults(handler=_handle_browser)

    b_snap = bsub.add_parser("snapshot")
    b_snap.add_argument("--max-elements", type=int, default=150)
    b_snap.add_argument("--no-text", action="store_true")
    b_snap.set_defaults(handler=_handle_browser)

    b_click = bsub.add_parser("click")
    b_click.add_argument("--ref", default=None)
    b_click.add_argument("--selector", default=None)
    b_click.add_argument("--text", default=None)
    b_click.set_defaults(handler=_handle_browser)

    b_type = bsub.add_parser("type")
    b_type.add_argument("value")
    b_type.add_argument("--ref", default=None)
    b_type.add_argument("--selector", default=None)
    b_type.add_argument("--append", action="store_true")
    b_type.add_argument("--submit", action="store_true")
    b_type.set_defaults(handler=_handle_browser)

    b_press = bsub.add_parser("press")
    b_press.add_argument("key")
    b_press.set_defaults(handler=_handle_browser)

    b_sel = bsub.add_parser("select")
    b_sel.add_argument("value")
    b_sel.add_argument("--ref", default=None)
    b_sel.add_argument("--selector", default=None)
    b_sel.set_defaults(handler=_handle_browser)

    b_scr = bsub.add_parser("scroll")
    b_scr.add_argument("--direction", default="down", choices=["up", "down", "left", "right"])
    b_scr.add_argument("--amount", type=int, default=600)
    b_scr.add_argument("--ref", default=None)
    b_scr.set_defaults(handler=_handle_browser)

    b_wait = bsub.add_parser("wait")
    b_wait.add_argument("--seconds", type=float, default=1.0)
    b_wait.add_argument("--text", default=None)
    b_wait.add_argument("--selector", default=None)
    b_wait.set_defaults(handler=_handle_browser)

    b_tabs = bsub.add_parser("tabs")
    b_tabs.add_argument(
        "tab_action", nargs="?", default="list", choices=["list", "new", "switch", "close"]
    )
    b_tabs.add_argument("--tab-id", default=None)
    b_tabs.add_argument("--url", default=None)
    b_tabs.add_argument("--query", default=None)
    b_tabs.set_defaults(handler=_handle_browser)

    bsub.add_parser("back").set_defaults(handler=_handle_browser)
    bsub.add_parser("forward").set_defaults(handler=_handle_browser)

    b_txt = bsub.add_parser("extract-text")
    b_txt.add_argument("--selector", default=None)
    b_txt.add_argument("--max-chars", type=int, default=24000)
    b_txt.set_defaults(handler=_handle_browser)

    b_ss = bsub.add_parser("screenshot")
    b_ss.add_argument("--filename", default=None)
    b_ss.add_argument("--full-page", action="store_true")
    b_ss.set_defaults(handler=_handle_browser)

    b_cl = bsub.add_parser("close")
    b_cl.add_argument("--stop-browser", action="store_true")
    b_cl.set_defaults(handler=_handle_browser)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="simjecture computer")
    configure_parser(parser)
    args = parser.parse_args(argv)
    return int(args.handler(args))


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
