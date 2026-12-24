"""Unit and integration tests for Experimental Tier 2 Desktop Control."""

from __future__ import annotations

import base64
import json
import sys
from pathlib import Path

import pytest

from conjecture_solver.computer_use.builtin_tools import computer_use_builtin_tools
from conjecture_solver.computer_use.desktop_session import (
    DesktopError,
    DesktopFailsafeError,
    DesktopSession,
    parse_hotkey_vks,
)
from conjecture_solver.computer_use.mcp_server import (
    ComputerUseDispatcher,
    create_computer_use_server,
)
from conjecture_solver.computer_use.permissions import (
    ComputerUsePermissionError,
    load_pending_request,
    resolve_permission,
    save_global_policy,
)
from conjecture_solver.web.workspace import Workspace

_PNG_1X1 = base64.b64encode(
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc`\x00\x00"
    b"\x00\x02\x00\x01H\xaf\xa4q\x00\x00\x00\x00IEND\xaeB`\x82"
).decode("ascii")

_FAKE_WORKER_SCRIPT = f"""
import json, sys

print(json.dumps({{"ready": True, "screen": [0, 0, 2560, 1440], "pid": 4242}}), flush=True)
active_title = "OriginPro 2026 - Project1"
for raw in sys.stdin:
    raw = raw.strip()
    if not raw:
        continue
    req = json.loads(raw)
    rid = req["id"]
    m = req["method"]
    p = req.get("params") or {{}}
    if m == "shutdown":
        print(json.dumps({{"id": rid, "ok": True, "result": {{"ok": True}}}}), flush=True)
        break
    if m == "ping":
        res = {{"ok": True, "screen": [0, 0, 2560, 1440], "cursor": [500, 500], "pid": 4242}}
    elif m == "windows":
        res = {{
            "screen": [0, 0, 2560, 1440],
            "windows": [
                {{
                    "hwnd": 1001, "title": active_title, "pid": 100, "process": "Origin",
                    "active": True, "left": 0, "top": 0, "width": 1280, "height": 720,
                }},
                {{
                    "hwnd": 1002, "title": "Private Mail", "pid": 101, "process": "Mail",
                    "active": False, "left": 10, "top": 10, "width": 800, "height": 600,
                }},
            ],
        }}
    elif m == "focus_window":
        if p.get("hwnd") == 1002:
            active_title = "Private Mail"
        res = {{"ok": True, "hwnd": p.get("hwnd")}}
    elif m == "ui_tree":
        res = {{
            "screen": [0, 0, 2560, 1440],
            "elements": [
                {{
                    "control_type": "Button", "name": "Plot Curve", "automation_id": "btnPlot",
                    "enabled": True, "x": 500.0, "y": 250.0, "width": 100, "height": 32,
                }},
            ],
        }}
    elif m == "screenshot":
        res = {{"data": {_PNG_1X1!r}, "width": 2560, "height": 1440, "screen": [0, 0, 2560, 1440]}}
    elif m == "click":
        if p.get("px") == 0 and p.get("py") == 0 and p.get("failsafe"):
            err = {{"id": rid, "ok": False, "error": "FAILSAFE_TRIGGERED: top-left"}}
            print(json.dumps(err), flush=True)
            continue
        res = {{"ok": True, "px": p.get("px"), "py": p.get("py")}}
    elif m in ("drag", "scroll", "type", "hotkey"):
        res = {{"ok": True}}
    else:
        print(json.dumps({{"id": rid, "ok": False, "error": "unknown"}}), flush=True)
        continue
    print(json.dumps({{"id": rid, "ok": True, "result": res}}), flush=True)
"""


def _make_workspace(tmp_path: Path) -> tuple[Workspace, str]:
    ws_root = tmp_path / "workspaces" / "personal" / "workspace"
    ws_root.mkdir(parents=True)
    w = Workspace(ws_root, runs_root=tmp_path)
    p = w.create({"name": "Desktop Chat"})
    return w, str(p["id"])


def test_parse_hotkey_vks() -> None:
    assert parse_hotkey_vks("Ctrl+s") == [0x11, ord("S")]
    assert parse_hotkey_vks("Alt+Tab") == [0x12, 0x09]
    assert parse_hotkey_vks("Enter") == [0x0D]
    for bad in ("", "Ctrl+UnknownKey", "a+b+c+d+e+f"):
        with pytest.raises(ValueError):
            parse_hotkey_vks(bad)


def test_desktop_session_dpi_mapping_uia_allowlist_and_failsafe(tmp_path: Path) -> None:
    worker = tmp_path / "fake_worker.py"
    worker.write_text(_FAKE_WORKER_SCRIPT, encoding="utf-8")
    sess = DesktopSession(
        tmp_path / "state",
        failsafe_corner=True,
        allowed_windows="OriginPro",
        worker_cmd_override=[sys.executable, "-u", str(worker)],
    )
    try:
        wins = sess.windows()
        assert wins["screen"] == {"left": 0, "top": 0, "width": 2560, "height": 1440}
        assert len(wins["windows"]) == 2
        assert wins["windows"][0]["allowed"] is True
        assert wins["windows"][1]["allowed"] is False

        # Refuses focusing non-allowlisted window.
        with pytest.raises(DesktopError):
            sess.focus_window(title_substring="Private Mail")

        # UI Automation tree + semantic invoke maps normalized [0..1000] to 2560x1440 pixels!
        tree = sess.ui_tree()
        assert tree["element_count"] == 1
        assert '[u1] Button "Plot Curve"' in tree["tree"]
        invoked = sess.invoke("u1")
        assert invoked["px"] == 1280 and invoked["py"] == 360

        # Failsafe corner (0,0) raises DesktopFailsafeError.
        with pytest.raises(DesktopFailsafeError):
            sess.click(0, 0)

        # Out-of-range coordinates rejected.
        with pytest.raises(ValueError):
            sess.click(1200, 500)

        # Screenshot saves inside output_dir and rejects hidden filenames.
        shot = sess.screenshot(tmp_path / "shots", filename="win.png")
        assert Path(shot["path"]).is_file()
        assert shot["physical_screen"] == {"width": 2560, "height": 1440}
        with pytest.raises(ValueError):
            sess.screenshot(tmp_path / "shots", filename=".secret.png")

        assert sess.type_text("hello", submit=True)["typed_chars"] == 5
        assert sess.drag(100, 100, 200, 200)["ok"] is True
        assert sess.scroll(500, 500, delta=-360)["ok"] is True
        assert sess.hotkey("Ctrl+s")["ok"] is True
    finally:
        sess.close()


def test_desktop_permissions_independent_from_browser_and_wired_across_backends(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from conjecture_solver.computer_use import browser_launch

    monkeypatch.setattr(
        browser_launch,
        "detect_playwright_extension",
        lambda *a, **kw: {"installed": False, "ready": False},
    )
    w, p1 = _make_workspace(tmp_path)

    # Granting browser does NOT grant desktop!
    w.set_computer_use_permission(p1, {"tier": "browser", "decision": "allow_session"})
    assert resolve_permission(w.root, p1, "browser").allowed is True
    assert resolve_permission(w.root, p1, "desktop").allowed is False

    # Calling desktop action records a desktop pending request.
    disp = ComputerUseDispatcher(workspace_root=w.root, project_id=p1)
    with pytest.raises(ComputerUsePermissionError) as exc_info:
        disp.call("desktop_windows", {})
    assert exc_info.value.code == "permission_required"
    assert exc_info.value.tier == "desktop"
    pending = load_pending_request(w.root, p1)
    assert pending is not None and pending["tier"] == "desktop"

    # Session MCP spec initially advertises browser only.
    proj = json.loads((w.directory(p1) / "project.json").read_text(encoding="utf-8"))
    key_b, _, _ = w._session_key_for(p1, proj, {"backend": "agy", "model": "m"})
    cu_spec_b = next(s for s in key_b.mcp_servers if s.name == "simjecture-computer")
    assert cu_spec_b.args[-1] == "browser"

    # Grant desktop too -> MCP spec upgrades to browser,desktop across all CLI backends!
    w.set_computer_use_permission(p1, {"tier": "desktop", "decision": "allow_session"})
    for backend in ("agy", "grok", "codex", "codex-glm"):
        key_both, _, _ = w._session_key_for(p1, proj, {"backend": backend, "model": "m"})
        cu_spec = next(s for s in key_both.mcp_servers if s.name == "simjecture-computer")
        assert cu_spec.args[-1] == "browser,desktop"

    # Builtin API tools expose desktop_* unless denied.
    tools = computer_use_builtin_tools(p1, w)
    assert any(t.name == "desktop_ui_tree" for t in tools)
    assert any(t.name == "desktop_click" for t in tools)

    # MCP server builds cleanly with both tiers.
    server = create_computer_use_server(disp, tiers=("browser", "desktop"))
    assert server is not None

    # Revoke clears BOTH browser and desktop permissions immediately!
    w.revoke_computer_use({"policy": "ask"})
    assert resolve_permission(w.root, p1, "browser").allowed is False
    assert resolve_permission(w.root, p1, "desktop").allowed is False

    # Denying desktop globally removes desktop_* tools from builtin while keeping browser_*.
    save_global_policy(w.root, {"desktop_policy": "deny"})
    tools_no_dt = computer_use_builtin_tools(p1, w)
    assert not any(t.name.startswith("desktop_") for t in tools_no_dt)
    assert any(t.name.startswith("browser_") for t in tools_no_dt)



def test_desktop_live_blocking_approval_and_per_tier_toggle_revoke(tmp_path: Path) -> None:
    import threading

    from conjecture_solver.computer_use.permissions import (
        load_pending_request,
        require_permission,
    )

    w, p1 = _make_workspace(tmp_path)
    w.set_computer_use_permission(p1, {"tier": "browser", "decision": "allow_session"})
    waiter = threading.Event()

    def _approve_desktop() -> None:
        while load_pending_request(w.root, p1) is None:
            waiter.wait(0.05)
        w.set_computer_use_permission(p1, {"tier": "desktop", "decision": "allow_session"})

    t = threading.Thread(target=_approve_desktop, daemon=True)
    t.start()
    dec = require_permission(
        w.root,
        p1,
        tier="desktop",
        action="desktop_windows",
        reason="Control desktop (windows)",
        wait_seconds=3.0,
    )
    t.join(timeout=2.0)
    assert dec.allowed is True
    assert dec.scope == "session"

    # Turning off only the desktop toggle revokes desktop without wiping browser.
    w.save_computer_use_settings({"desktop_policy": "ask"})
    assert resolve_permission(w.root, p1, "desktop").allowed is False
    assert resolve_permission(w.root, p1, "browser").allowed is True



def test_desktop_cli_status_does_not_hit_eager_namespace_error(tmp_path: Path) -> None:
    from conjecture_solver.cli import main as cli_main

    w, p1 = _make_workspace(tmp_path)
    assert (
        cli_main(
            [
                "computer",
                "desktop",
                "--workspace",
                str(w.root),
                "--project",
                p1,
                "--no-wait",
                "status",
            ]
        )
        == 0
    )
