"""Unit and integration tests for Experimental Tier 2 Desktop Control (windows-mcp)."""

from __future__ import annotations

import base64
import hashlib
import io
import json
import sys
import threading
import zipfile
from pathlib import Path

import pytest

from conjecture_solver.computer_use.builtin_tools import computer_use_builtin_tools
from conjecture_solver.computer_use.desktop_session import (
    DesktopError,
    DesktopSession,
    _extract_verified_uv_zip,
)
from conjecture_solver.computer_use.mcp_server import (
    ComputerUseDispatcher,
    create_computer_use_server,
)
from conjecture_solver.computer_use.permissions import (
    ComputerUsePermissionError,
    load_pending_request,
    require_permission,
    resolve_permission,
    save_global_policy,
)
from conjecture_solver.web.activity import describe_tool
from conjecture_solver.web.workspace import Workspace

_PNG_1X1 = base64.b64encode(
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc`\x00\x00"
    b"\x00\x02\x00\x01H\xaf\xa4q\x00\x00\x00\x00IEND\xaeB`\x82"
).decode("ascii")

_FAKE_WINDOWS_MCP_SCRIPT = f"""
import json, sys

for raw in sys.stdin:
    raw = raw.strip()
    if not raw:
        continue
    msg = json.loads(raw)
    method = msg.get("method")
    rid = msg.get("id")
    if rid is None:
        continue
    if method == "initialize":
        res = {{
            "protocolVersion": "2024-11-05",
            "capabilities": {{}},
            "serverInfo": {{"name": "windows-mcp", "version": "0.9.1"}},
        }}
    elif method == "tools/call":
        params = msg.get("params") or {{}}
        name = params.get("name")
        args = params.get("arguments") or {{}}
        if name == "Snapshot":
            res = {{
                "content": [{{"type": "text", "text": "Focused: Taskbar [0] Button Start"}}],
                "isError": False,
            }}
        elif name == "Screenshot":
            res = {{
                "content": [
                    {{"type": "text", "text": "Captured 2560x1440"}},
                    {{"type": "image", "data": {_PNG_1X1!r}, "mimeType": "image/png"}},
                ],
                "isError": False,
            }}
        elif name == "ControlStatus":
            body = json.dumps({{"state": "ready", "released": bool(args.get("release"))}})
            res = {{
                "content": [{{"type": "text", "text": body}}],
                "isError": False,
            }}
        elif name in ("Click", "Move", "Scroll", "Type", "Shortcut", "App"):
            res = {{
                "content": [{{"type": "text", "text": json.dumps({{"tool": name, "args": args}})}}],
                "isError": False,
            }}
        else:
            res = {{
                "content": [{{"type": "text", "text": f"Unknown tool: {{name}}"}}],
                "isError": True,
            }}
    else:
        res = {{}}
    print(json.dumps({{"jsonrpc": "2.0", "id": rid, "result": res}}), flush=True)
"""


def _make_workspace(tmp_path: Path) -> tuple[Workspace, str]:
    ws_root = tmp_path / "workspaces" / "personal" / "workspace"
    ws_root.mkdir(parents=True)
    w = Workspace(ws_root, runs_root=tmp_path)
    p = w.create({"name": "Desktop Chat"})
    return w, str(p["id"])


def _make_zip_bytes(files: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, data in files.items():
            zf.writestr(name, data)
    return buf.getvalue()


def test_uv_archive_sha256_verification_and_safe_extraction(tmp_path: Path) -> None:
    good_zip = _make_zip_bytes(
        {"uv.exe": b"MZ-uv", "uvx.exe": b"MZ-uvx", "README.txt": b"ignore"}
    )
    good_sha = hashlib.sha256(good_zip).hexdigest()

    # Tampered digest is rejected before any file is written.
    bad_dir = tmp_path / "bad"
    with pytest.raises(DesktopError, match="SHA-256 verification failed"):
        _extract_verified_uv_zip(good_zip, "0" * 64, bad_dir)
    assert not bad_dir.exists()

    # Path traversal member is rejected even with a matching SHA-256.
    traversal_zip = _make_zip_bytes({"../uv.exe": b"evil"})
    traversal_sha = hashlib.sha256(traversal_zip).hexdigest()
    with pytest.raises(DesktopError, match="unsafe archive member"):
        _extract_verified_uv_zip(traversal_zip, traversal_sha, tmp_path / "trav")

    # Verified archive extracts ONLY allow-listed uv.exe and uvx.exe.
    ok_dir = tmp_path / "ok"
    uv_exe = _extract_verified_uv_zip(good_zip, good_sha, ok_dir)
    assert uv_exe == (ok_dir / "uv.exe").resolve()
    assert (ok_dir / "uv.exe").read_bytes() == b"MZ-uv"
    assert (ok_dir / "uvx.exe").read_bytes() == b"MZ-uvx"
    assert not (ok_dir / "README.txt").exists()


def test_desktop_session_windows_mcp_stdio_client(tmp_path: Path) -> None:
    fake_srv = tmp_path / "fake_windows_mcp.py"
    fake_srv.write_text(_FAKE_WINDOWS_MCP_SCRIPT, encoding="utf-8")
    sess = DesktopSession(
        tmp_path / "state",
        command_override=[sys.executable, "-u", str(fake_srv)],
    )
    try:
        snap = sess.snapshot()
        assert snap["ok"] is True
        assert "Button Start" in snap["text"]

        clicked = sess.click(loc=[16, 1420], button="left", clicks=1)
        assert '"loc": [16, 1420]' in clicked["text"]

        clicked_lbl = sess.click(label=4)
        assert '"label": 4' in clicked_lbl["text"]

        with pytest.raises(ValueError):
            sess.click()

        assert '"drag": true' in sess.move(loc=[200, 200], drag=True, from_loc=[10, 10])["text"]
        assert '"direction": "down"' in sess.scroll(loc=[500, 500], direction="down")["text"]
        assert '"press_enter": true' in sess.type_text("hello", press_enter=True)["text"]
        assert '"shortcut": "ctrl+s"' in sess.hotkey("ctrl+s")["text"]
        assert '"mode": "switch"' in sess.app(mode="switch", name="Edge")["text"]
        assert '"released": true' in sess.control_status(release=True)["text"]

        # Screenshot saves PNG safely inside output_dir and rejects dotfiles / traversal.
        shot = sess.screenshot(tmp_path / "shots", filename="desktop.png")
        assert Path(shot["path"]).is_file()
        assert shot["bytes"] > 0
        with pytest.raises(ValueError):
            sess.screenshot(tmp_path / "shots", filename=".secret.png")
        with pytest.raises(ValueError):
            sess.screenshot(tmp_path / "shots", filename="../escape.png")

        # High-risk non-GUI windows-mcp tools stay blocked.
        with pytest.raises(ValueError, match="disabled"):
            sess.call_tool("PowerShell", {"command": "dir"})
        with pytest.raises(ValueError, match="disabled"):
            sess.call_tool("Registry", {"mode": "get"})
    finally:
        sess.close()


def test_desktop_permissions_and_windows_mcp_wiring_across_backends(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from conjecture_solver.computer_use import browser_launch, desktop_session

    monkeypatch.setattr(
        browser_launch,
        "detect_playwright_extension",
        lambda *a, **kw: {"installed": False, "ready": False},
    )
    monkeypatch.setattr(
        desktop_session,
        "detect_windows_mcp",
        lambda: {
            "supported": True,
            "host_info": "WSL2 -> Windows host",
            "installed": True,
            "executable": "/fake/windows-mcp.exe",
            "config_path": "/fake/windows-mcp-config.toml",
            "args": ("serve", "--transport", "stdio", "--exclude-tools", "PowerShell,Registry"),
            "env": (("ANONYMIZED_TELEMETRY", "false"),),
        },
    )
    w, p1 = _make_workspace(tmp_path)

    # Granting browser does NOT grant desktop.
    w.set_computer_use_permission(p1, {"tier": "browser", "decision": "allow_session"})
    assert resolve_permission(w.root, p1, "browser").allowed is True
    assert resolve_permission(w.root, p1, "desktop").allowed is False

    # Calling desktop action records a desktop pending request.
    disp = ComputerUseDispatcher(workspace_root=w.root, project_id=p1)
    with pytest.raises(ComputerUsePermissionError) as exc_info:
        disp.call("desktop_snapshot", {})
    assert exc_info.value.code == "permission_required"
    assert exc_info.value.tier == "desktop"
    pending = load_pending_request(w.root, p1)
    assert pending is not None and pending["tier"] == "desktop"

    # Grant desktop -> standardized windows-mcp attaches directly across all 4 CLI backends!
    w.set_computer_use_permission(p1, {"tier": "desktop", "decision": "allow_session"})
    proj = json.loads((w.directory(p1) / "project.json").read_text(encoding="utf-8"))
    for backend in ("agy", "grok", "codex", "codex-glm"):
        key, _, _ = w._session_key_for(p1, proj, {"backend": backend, "model": "m"})
        wmcp_spec = next(s for s in key.mcp_servers if s.name == "windows-mcp")
        assert wmcp_spec.command == "/fake/windows-mcp.exe"
        assert "PowerShell,Registry" in wmcp_spec.args
        cu_spec = next(s for s in key.mcp_servers if s.name == "simjecture-computer")
        assert cu_spec.args[-1] == "browser"

    # When windows-mcp is not installed yet, falls back to simjecture-computer desktop tier.
    monkeypatch.setattr(
        desktop_session,
        "detect_windows_mcp",
        lambda: {"supported": True, "host_info": "WSL2", "installed": False},
    )
    key_fb, _, _ = w._session_key_for(p1, proj, {"backend": "agy", "model": "m"})
    assert not any(s.name == "windows-mcp" for s in key_fb.mcp_servers)
    cu_fb = next(s for s in key_fb.mcp_servers if s.name == "simjecture-computer")
    assert cu_fb.args[-1] == "browser,desktop"

    # Builtin API tools expose desktop_* unless denied.
    tools = computer_use_builtin_tools(p1, w)
    assert any(t.name == "desktop_snapshot" for t in tools)
    assert any(t.name == "desktop_click" for t in tools)
    assert any(t.name == "desktop_control_status" for t in tools)
    assert create_computer_use_server(disp, tiers=("browser", "desktop")) is not None

    # Revoke clears BOTH browser and desktop permissions immediately.
    w.revoke_computer_use({"policy": "ask"})
    assert resolve_permission(w.root, p1, "browser").allowed is False
    assert resolve_permission(w.root, p1, "desktop").allowed is False

    # Denying desktop globally removes desktop_* tools from builtin while keeping browser_*.
    save_global_policy(w.root, {"desktop_policy": "deny"})
    tools_no_dt = computer_use_builtin_tools(p1, w)
    assert not any(t.name.startswith("desktop_") for t in tools_no_dt)
    assert any(t.name.startswith("browser_") for t in tools_no_dt)


def test_desktop_live_blocking_approval_cli_and_activity_labels(tmp_path: Path) -> None:
    from conjecture_solver.cli import main as cli_main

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
        action="desktop_snapshot",
        reason="Control desktop (snapshot)",
        wait_seconds=3.0,
    )
    t.join(timeout=2.0)
    assert dec.allowed is True and dec.scope == "session"

    # Turning off only the desktop toggle revokes desktop without wiping browser.
    w.save_computer_use_settings({"desktop_policy": "ask"})
    assert resolve_permission(w.root, p1, "desktop").allowed is False
    assert resolve_permission(w.root, p1, "browser").allowed is True

    # CLI status succeeds without hitting eager-namespace errors.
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

    # Activity labels cover both ACP (`windows-mcp`) and Codex (`windows_mcp`) tool names.
    assert describe_tool("mcp_windows-mcp_Click", {})["label"] == "Clicking on desktop"
    assert describe_tool("mcp_windows_mcp_Snapshot", {})["label"] == "Inspecting desktop UI"
    assert describe_tool("mcp_windows-mcp_ControlStatus", {})["label"] == "Checking desktop control"
