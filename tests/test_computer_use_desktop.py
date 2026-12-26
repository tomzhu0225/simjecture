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
    _windows_mcp_args,
)
from conjecture_solver.computer_use.mcp_server import (
    ComputerUseDispatcher,
    create_computer_use_server,
)
from conjecture_solver.computer_use.permissions import (
    POLICY_FILENAME,
    ComputerUsePermissionError,
    load_global_policy,
    load_pending_request,
    require_permission,
    resolve_permission,
    save_global_policy,
    set_conversation_permission,
)
from conjecture_solver.web.activity import describe_tool
from conjecture_solver.web.workspace import Workspace

_PNG_1X1 = (
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGNgYGAAAAAEAAH2FzhVAAAAAElFTkSuQmCC"
)

_SNAPSHOT_TEXT = (
    'Focused: Taskbar [0] Button Start\nUI Tree:\nwindow "Report"\n'
    '└── [#0] (50,30) edit "Search reports"'
)
_FAKE_WINDOWS_MCP_SCRIPT = f"""
import json, sys

has_snapshot = False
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
            has_snapshot = True
            res = {{
                "content": [{{"type": "text", "text": {_SNAPSHOT_TEXT!r}}}],
                "isError": False,
            }}
            if args.get("use_vision"):
                res["content"].append(
                    {{"type": "image", "data": {_PNG_1X1!r}, "mimeType": "image/png"}}
                )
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
        elif args.get("label") is not None and not has_snapshot:
            res = {{"isError": True, "content": [{{"type": "text", "text": "No UI tree"}}]}}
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
        assert sess.snapshot(use_vision=True)["data"] == _PNG_1X1
        visual = sess.snapshot(use_vision=True, output_dir=tmp_path / "shots")
        assert Path(visual["path"]).read_bytes() == base64.b64decode(_PNG_1X1)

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
        jpeg = sess.screenshot(tmp_path / "shots", filename="result.JPG", include_base64=True)
        image = Path(jpeg["path"]).read_bytes()
        assert jpeg["mime_type"] == "image/jpeg"
        assert image.startswith(b"\xff\xd8") and image == base64.b64decode(jpeg["data"])
        assert jpeg["bytes"] == len(image)
        with pytest.raises(ValueError):
            sess.screenshot(tmp_path / "shots", filename=".secret.png")
        with pytest.raises(ValueError):
            sess.screenshot(tmp_path / "shots", filename="../escape.png")

        # High-risk non-GUI windows-mcp tools stay blocked.
        with pytest.raises(ValueError, match="disabled"):
            sess.call_tool("PowerShell", {"command": "dir"})
        with pytest.raises(ValueError, match="disabled"):
            sess.call_tool("Registry", {"mode": "get"})
        args = _windows_mcp_args(None)
        enabled = set(args[args.index("--tools") + 1].split(","))
        assert {"Snapshot", "ControlStatus", "Click", "Type", "WaitFor"} <= enabled
        for tool in ("PowerShell", "Registry", "FileSystem", "Process", "Scrape", "Unknown"):
            assert tool not in enabled
            with pytest.raises(ValueError, match="disabled"):
                sess.call_tool(tool, {})
        with pytest.raises(ValueError, match="desktop_screenshot"):
            sess.call_tool("Screenshot", {"save_path": "other.png"})
    finally:
        sess.close()


@pytest.mark.parametrize("data", [None, "not-base64", "YmFk"])
def test_desktop_capture_failure_never_saves_partial_files(tmp_path, data, monkeypatch):
    session = DesktopSession(tmp_path / "state")
    content = [{"type": "text", "text": "Error capturing screenshot: No display"}]
    if data:
        content.append({"type": "image", "data": data, "mimeType": "image/png"})
    monkeypatch.setattr(session, "_ensure_started", lambda: None)
    monkeypatch.setattr(
        session, "_rpc_unlocked", lambda *_: {"content": content, "isError": False}
    )
    with pytest.raises(DesktopError, match="screenshot"):
        session.screenshot(tmp_path / "shots", filename="failed.png")
    with pytest.raises(DesktopError, match="screenshot"):
        session.snapshot(use_vision=True, output_dir=tmp_path / "shots")
    assert not (tmp_path / "shots").exists()


def test_unsupported_desktop_limits_cannot_grant_or_persist(tmp_path):
    ws, pid = _make_workspace(tmp_path)
    path = ws.root / POLICY_FILENAME
    legacy = {
        "browser_policy": "deny",
        "desktop_policy": "ask",
        "desktop_failsafe_corner": True,
        "desktop_allowed_windows": "",
    }
    path.write_text(json.dumps(legacy))
    policy = load_global_policy(ws.root)
    assert policy["desktop_policy"] == "ask" and not policy.get("desktop_requires_review")
    assert "desktop_allowed_windows" not in policy and "desktop_failsafe_corner" not in policy
    for settings in (
        {"desktop_failsafe_corner": False},
        {"desktop_failsafe_corner": True},
        {"desktop_allowed_windows": "Report"},
    ):
        with pytest.raises(ValueError, match="does not support"):
            ws.save_computer_use_settings(dict(settings, desktop_policy="allow_always"))
        assert json.loads(path.read_text()) == legacy
    path.write_text(json.dumps(legacy | {"desktop_failsafe_corner": False}))
    assert not resolve_permission(ws.root, pid, "desktop").allowed
    with pytest.raises(ValueError, match="Review"):
        set_conversation_permission(ws.root, pid, "desktop", "allow_session")
    with pytest.raises(ValueError, match="Review"):
        save_global_policy(ws.root, {"desktop_policy": "allow_always"})
    assert ws._computer_use_mcp_servers(pid, {"backend": "codex"}) == ()


def test_desktop_permissions_and_windows_mcp_wiring_across_backends(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from conjecture_solver.computer_use import browser_launch, desktop_session

    monkeypatch.setattr(desktop_session, "desktop_host_supported", lambda: (True, "Windows"))
    monkeypatch.setattr(
        browser_launch,
        "detect_playwright_extension",
        lambda *a, **kw: {"installed": False, "ready": False},
    )
    monkeypatch.setattr(
        desktop_session,
        "detect_windows_mcp",
        lambda **kw: {
            "supported": True,
            "host_info": "WSL2 -> Windows host",
            "installed": True,
            "executable": "/fake/windows-mcp.exe",
            "config_path": "/fake/windows-mcp-config.toml",
            "args": _windows_mcp_args(None),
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
        assert wmcp_spec.args == _windows_mcp_args(None)
        selected = wmcp_spec.args[wmcp_spec.args.index("--tools") + 1].split(",")
        assert "PowerShell" not in selected and "Registry" not in selected
        cu_spec = next(s for s in key.mcp_servers if s.name == "simjecture-computer")
        assert cu_spec.args[-1] == "browser"

    # When windows-mcp is not installed yet, falls back to simjecture-computer desktop tier.
    monkeypatch.setattr(
        desktop_session,
        "detect_windows_mcp",
        lambda **kw: {"supported": True, "host_info": "WSL2", "installed": False},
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


def test_concurrent_approvals_stale_banners_and_denial(tmp_path: Path) -> None:
    from conjecture_solver.computer_use.permissions import record_pending_request

    workspace, project = _make_workspace(tmp_path)
    browser = record_pending_request(workspace.root, project, tier="browser", reason="Read docs")
    desktop = record_pending_request(workspace.root, project, tier="desktop", reason="See app")
    assert browser and desktop
    assert load_pending_request(workspace.root, project) == browser
    stale = {"tier": "desktop", "request_id": browser["id"], "decision": "allow_always"}
    with pytest.raises(ValueError, match="request"):
        workspace.set_computer_use_permission(project, stale)
    assert not resolve_permission(workspace.root, project, "desktop").allowed
    workspace.set_computer_use_permission(
        project, {"tier": "browser", "request_id": browser["id"], "decision": "deny"}
    )
    assert load_pending_request(workspace.root, project) == desktop
    with pytest.raises(ValueError, match="request"):
        workspace.set_computer_use_permission(project, {**stale, "tier": "browser"})
    dispatcher = ComputerUseDispatcher(workspace_root=workspace.root, project_id=project)
    denied = dispatcher.call("browser_request_permission", {"reason": "Try again"})
    assert denied["code"] == "permission_denied"
    assert load_pending_request(workspace.root, project) == desktop
    workspace.set_computer_use_permission(
        project, {"tier": "desktop", "request_id": desktop["id"], "decision": "allow_session"}
    )
    assert load_pending_request(workspace.root, project) is None
    assert resolve_permission(workspace.root, project, "desktop").allowed
    assert not resolve_permission(workspace.root, project, "browser").allowed


def test_timed_out_request_does_not_leave_an_approval_button(tmp_path: Path) -> None:
    workspace, project = _make_workspace(tmp_path)
    with pytest.raises(ComputerUsePermissionError) as error:
        require_permission(workspace.root, project, tier="desktop", wait_seconds=0.04)
    assert error.value.code == "permission_timeout"
    assert load_pending_request(workspace.root, project) is None
    assert not resolve_permission(workspace.root, project, "desktop").allowed


def test_failed_desktop_handshake_is_reaped_instead_of_hanging(tmp_path: Path) -> None:
    # An initialization failure used to acquire the same non-reentrant lock twice.
    script = tmp_path / "broken_server.py"
    script.write_text("import sys\nsys.stdin.readline()\nsys.exit(1)\n")
    session = DesktopSession(tmp_path, command_override=[sys.executable, str(script)])
    errors = []

    def run() -> None:
        try:
            session.snapshot()
        except DesktopError as exc:
            errors.append(str(exc))

    worker = threading.Thread(target=run, daemon=True)
    try:
        worker.start()
        worker.join(timeout=3)
        assert not worker.is_alive()
        assert len(errors) == 1 and "exited" in errors[0]
        assert session._proc is None
    finally:
        if session._proc is not None:
            session._proc.kill()
            session._proc.wait(timeout=2)


def test_windows_helper_silent_during_initialization(tmp_path, monkeypatch):
    from conjecture_solver.computer_use import desktop_session

    monkeypatch.setattr(desktop_session, "_RPC_TIMEOUT_SECONDS", 0.2)
    session = DesktopSession(
        tmp_path, command_override=[sys.executable, "-c", "import sys; sys.stdin.read()"]
    )
    try:
        with pytest.raises(DesktopError, match="timed out during initialize"):
            session.snapshot()
        assert session._proc is None
    finally:
        session.close()


def test_windows_discovery_never_creates_config_until_preparation(tmp_path, monkeypatch):
    from conjecture_solver.computer_use import desktop_session

    root = tmp_path / "Simjecture"
    exe = root / "windows-mcp-venv" / "Scripts" / "windows-mcp.exe"
    exe.parent.mkdir(parents=True)
    exe.touch()
    monkeypatch.setattr(desktop_session, "desktop_host_supported", lambda: (True, "Windows"))
    monkeypatch.setattr(desktop_session, "_simjecture_windows_root", lambda: root)
    monkeypatch.setattr(desktop_session, "is_wsl", lambda: False)
    assert desktop_session.detect_windows_mcp()["installed"]
    config = root / "windows-mcp-config.toml"
    assert not config.exists()
    assert desktop_session.windows_mcp_server_spec() is not None
    assert "enabled = true" in config.read_text()
    config.write_text("# existing settings")
    assert desktop_session.detect_windows_mcp()["installed"]
    assert config.read_text() == "# existing settings"


def test_revoking_browser_keeps_unrelated_sessions_alive(tmp_path):
    from dataclasses import replace

    from conjecture_solver.session_pool import WorkspaceSessionPool
    from conjecture_solver.session_pool.types import MCPServerSpec
    from tests.test_session_pool_manager import FakeTransport, _make_key, _wait_ready

    workspace, first = _make_workspace(tmp_path)
    pool = WorkspaceSessionPool(
        max_warm_sessions=4,
        reaper_interval_seconds=0,
        transport_factory=lambda key, cfg, cursor: FakeTransport(key),
    )
    workspace.enable_session_pool(pool)
    try:
        second = workspace.create({"name": "Only desktop"})["id"]
        third = workspace.create({"name": "Only knowledge"})["id"]
        fourth = workspace.create({"name": "Built in browser"})["id"]
        for project, name, args in (
            (first, "playwright", ()),
            (second, "windows-mcp", ()),
            (third, "simjecture-knowledge", ()),
            (fourth, "simjecture-computer", ("--tiers", "browser")),
        ):
            spec = MCPServerSpec(name=name, command="offline", args=args)
            key = replace(_make_key(workspace.root, project), mcp_servers=(spec,))
            pool.prewarm(workspace.root, project, key=key, config={"backend": "agy"})
            _wait_ready(pool, project)
        workspace.save_computer_use_settings({"browser_policy": "ask"})
        assert {s["project_id"] for s in pool.status()["sessions"]} == {second, third}
        workspace.save_computer_use_settings({"desktop_policy": "deny"})
        assert {s["project_id"] for s in pool.status()["sessions"]} == {third}
    finally:
        pool.shutdown()


def test_one_shot_desktop_cli_verifies_label_before_acting(tmp_path, monkeypatch, capsys):
    from conjecture_solver.cli import main as cli_main
    from conjecture_solver.computer_use import desktop_session

    workspace, project = _make_workspace(tmp_path)
    save_global_policy(workspace.root, {"desktop_policy": "allow_always"})
    helper = tmp_path / "windows_mcp_fixture.py"
    script = _FAKE_WINDOWS_MCP_SCRIPT
    helper.write_text(script)
    monkeypatch.setattr(
        desktop_session,
        "ensure_windows_mcp_installed",
        lambda *args: {"executable": sys.executable, "args": ("-u", str(helper))},
    )

    def run(*args, code=0):
        result = cli_main([
            "computer", "desktop", "--workspace", str(workspace.root), "--project", project,
            "--no-wait", *args,
        ])
        assert result == code
        return json.loads(capsys.readouterr().out)

    assert "Unknown desktop label" in run("click", "--label", "0", code=1)["error"]
    assert "Search reports" in run("snapshot")["text"]
    assert '"label": 0' in run("click", "--label", "0")["text"]
    assert '"loc": [2, 3]' in run("type", "example", "--x", "2", "--y", "3")["text"]
    state = next((workspace.root / "computer-use").glob("desktop-cli-*.json"))
    assert "Search reports" not in state.read_text()
    helper.write_text(script.replace("Search reports", "Different control"))
    assert "target changed" in run("type", "abc", "--label", "0", code=1)["error"]
