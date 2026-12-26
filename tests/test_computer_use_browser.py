"""Unit and integration tests for Tier 1 Browser Control and Computer Use permissions."""

from __future__ import annotations

import base64
import hashlib
import json
import socket
import struct
import threading
from contextlib import suppress
from pathlib import Path
from typing import Any

import pytest

from conjecture_solver.computer_use.browser_launch import validate_navigation_url
from conjecture_solver.computer_use.browser_session import BrowserSession
from conjecture_solver.computer_use.builtin_tools import computer_use_builtin_tools
from conjecture_solver.computer_use.cdp_client import _WS_MAGIC, CDPError
from conjecture_solver.computer_use.mcp_server import ComputerUseDispatcher
from conjecture_solver.computer_use.permissions import (
    AUDIT_LOG_FILENAME,
    ComputerUsePermissionError,
    append_audit_entry,
    load_global_policy,
    load_pending_request,
    require_permission,
    resolve_permission,
    revoke_all_permissions,
    save_global_policy,
    set_conversation_permission,
    validate_loopback_cdp_url,
)
from conjecture_solver.session_pool.codex_transport import CodexAppServerTransport
from conjecture_solver.session_pool.types import MCPServerSpec
from conjecture_solver.web.workspace import Workspace


def _make_workspace(tmp_path: Path) -> tuple[Workspace, str, str]:
    ws_root = tmp_path / "workspaces" / "personal" / "workspace"
    ws_root.mkdir(parents=True)
    w = Workspace(ws_root, runs_root=tmp_path)
    p1 = w.create({"name": "Browser Chat 1"})
    p2 = w.create({"name": "Browser Chat 2"})
    return w, str(p1["id"]), str(p2["id"])


class _FakeCDPServer:
    """Minimal loopback HTTP + RFC 6455 WebSocket server emulating Chromium CDP."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._sock.bind(("127.0.0.1", 0))
        self.port = int(self._sock.getsockname()[1])
        self._sock.listen(8)
        self._stop = threading.Event()
        self._url = "https://example.org/"
        self._title = "Example Research Portal"
        self.loader_id = "document-1"
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()

    @property
    def http_url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def close(self) -> None:
        self._stop.set()
        with suppress(OSError):
            self._sock.close()
        self._thread.join(timeout=2)

    def _serve(self) -> None:
        self._sock.settimeout(0.2)
        while not self._stop.is_set():
            try:
                conn, _ = self._sock.accept()
            except TimeoutError:
                continue
            except OSError:
                break
            threading.Thread(target=self._handle_conn, args=(conn,), daemon=True).start()


    def _recv_exact(self, conn: socket.socket, n: int) -> bytes:
        buf = bytearray()
        while len(buf) < n:
            chunk = conn.recv(n - len(buf))
            if not chunk:
                raise EOFError
            buf.extend(chunk)
        return bytes(buf)

    def _send_ws_text(self, conn: socket.socket, payload: dict[str, Any]) -> None:
        raw = json.dumps(payload).encode("utf-8")
        hdr = bytearray([0x81])
        if len(raw) < 126:
            hdr.append(len(raw))
        elif len(raw) < 65536:
            hdr.append(126)
            hdr.extend(struct.pack("!H", len(raw)))
        else:
            hdr.append(127)
            hdr.extend(struct.pack("!Q", len(raw)))
        conn.sendall(bytes(hdr) + raw)

    def _handle_conn(self, conn: socket.socket) -> None:
        try:
            conn.settimeout(5.0)
            req = bytearray()
            while b"\r\n\r\n" not in req:
                chunk = conn.recv(4096)
                if not chunk:
                    return
                req.extend(chunk)
            lines = req.decode("latin-1").split("\r\n")
            path = lines[0].split(" ")[1] if len(lines[0].split(" ")) > 1 else "/"
            headers: dict[str, str] = {}
            for line in lines[1:]:
                if ":" in line:
                    k, v = line.split(":", 1)
                    headers[k.strip().lower()] = v.strip()
            if path == "/json/version":
                body = json.dumps(
                    {
                        "Browser": "Chrome/145.0.0.0",
                        "webSocketDebuggerUrl": f"ws://127.0.0.1:{self.port}/devtools/browser/fake",
                    }
                ).encode("utf-8")
                conn.sendall(
                    b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
                    + f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode("ascii")
                    + body
                )
                return
            if headers.get("upgrade", "").lower() == "websocket":
                key = headers["sec-websocket-key"]
                accept = base64.b64encode(
                    hashlib.sha1((key + _WS_MAGIC).encode("ascii")).digest()
                ).decode("ascii")
                conn.sendall(
                    (
                        "HTTP/1.1 101 Switching Protocols\r\n"
                        "Upgrade: websocket\r\n"
                        "Connection: Upgrade\r\n"
                        f"Sec-WebSocket-Accept: {accept}\r\n\r\n"
                    ).encode("ascii")
                )
                self._ws_loop(conn)
        except OSError:
            pass
        finally:
            conn.close()

    def _ws_loop(self, conn: socket.socket) -> None:
        while not self._stop.is_set():
            try:
                b1, b2 = self._recv_exact(conn, 2)
            except (EOFError, OSError):
                break
            opcode = b1 & 0x0F
            masked = bool(b2 & 0x80)
            length = b2 & 0x7F
            if length == 126:
                length = struct.unpack("!H", self._recv_exact(conn, 2))[0]
            elif length == 127:
                length = struct.unpack("!Q", self._recv_exact(conn, 8))[0]
            mask = self._recv_exact(conn, 4) if masked else b""
            data = self._recv_exact(conn, length) if length else b""
            if masked:
                data = bytes(b ^ mask[i & 3] for i, b in enumerate(data))
            if opcode == 0x8:
                break
            if opcode != 0x1:
                continue
            msg = json.loads(data.decode("utf-8"))
            self._reply(conn, msg)

    def _reply(self, conn: socket.socket, msg: dict[str, Any]) -> None:
        method = str(msg.get("method") or "")
        params = msg.get("params") or {}
        self.calls.append((method, params))
        result: dict[str, Any] = {}
        if method == "Target.getTargets":
            result = {
                "targetInfos": [
                    {"targetId": "tab-1", "type": "page", "url": self._url, "title": self._title}
                ]
            }
        elif method == "Target.attachToTarget":
            result = {"sessionId": "sid-1"}
        elif method == "Target.createTarget":
            self._url = str(params.get("url") or "about:blank")
            result = {"targetId": "tab-2"}
        elif method == "Page.navigate":
            self._url = str(params.get("url") or self._url)
            result = {"frameId": "f1"}
        elif method == "Page.getFrameTree":
            result = {"frameTree": {"frame": {"id": "f1", "loaderId": self.loader_id}}}
        elif method == "Accessibility.getFullAXTree":
            result = {
                "nodes": [
                    {
                        "role": {"value": "heading"},
                        "name": {"value": "Research Dashboard"},
                        "properties": [{"name": "level", "value": {"value": 1}}],
                    },
                    {
                        "role": {"value": "button"},
                        "name": {"value": "Run Analysis"},
                        "backendDOMNodeId": 101,
                        "properties": [],
                    },
                    {
                        "role": {"value": "textbox"},
                        "name": {"value": "Password"},
                        "value": {"value": "supersecret"},
                        "backendDOMNodeId": 102,
                        "properties": [{"name": "protected", "value": {"value": True}}],
                    },
                ]
            }
        elif method == "DOM.resolveNode":
            result = {"object": {"objectId": f"obj-{params.get('backendNodeId')}"}}
        elif method == "Runtime.callFunctionOn":
            fn = str(params.get("functionDeclaration") or "")
            if not params.get("returnByValue", True) and "isPassword" in fn:
                result = {"result": {"objectId": "input-action"}}
            elif "this.info" in fn:
                result = {"result": {"value": {"isPassword": True}}}
            elif "this.verify" in fn:
                text = params["arguments"][0]["value"]
                verified = {"matched": True, "ready": True, "typed": len(text)}
                result = {"result": {"value": verified}}
            elif "this.finish" in fn:
                result = {"result": {"value": {"submitted": True}}}
            elif "getBoundingClientRect" in fn:
                result = {"result": {"value": {"x": 120, "y": 80, "w": 60, "h": 24}}}
            elif "isPassword" in fn:
                result = {"result": {"value": {"isPassword": True}}}
            elif "SELECT" in fn:
                result = {"result": {"value": {"value": "opt1", "label": "Option 1"}}}
            else:
                result = {"result": {"value": True}}
        elif method == "Runtime.evaluate":
            expr = str(params.get("expression") or "")
            if "readyState" in expr and "location.href" in expr:
                result = {
                    "result": {
                        "value": {"url": self._url, "title": self._title, "readyState": "complete"}
                    }
                }
            elif "readyState" in expr:
                result = {"result": {"value": "complete"}}
            elif "scrollBy" in expr:
                result = {"result": {"value": {"scrollY": 600, "scrollX": 0, "height": 2000}}}
            elif "innerText" in expr:
                result = {"result": {"value": "Welcome to Example Research Portal"}}
            else:
                result = {"result": {"value": True}}
        elif method == "Page.getNavigationHistory":
            result = {"currentIndex": 1, "entries": [{"id": 10}, {"id": 11}]}
        elif method == "Page.captureScreenshot":
            # Valid 1x1 PNG
            png = (
                b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
                b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc`\x00\x00"
                b"\x00\x02\x00\x01H\xaf\xa4q\x00\x00\x00\x00IEND\xaeB`\x82"
            )
            result = {"data": base64.b64encode(png).decode("ascii")}
        self._send_ws_text(conn, {"id": msg["id"], "result": result})


def test_permission_lifecycle_session_always_and_revoke(tmp_path: Path) -> None:
    w, p1, p2 = _make_workspace(tmp_path)

    # Default is fail-closed 'ask'.
    d1 = resolve_permission(w.root, p1, "browser")
    assert d1.allowed is False
    assert d1.scope == "ask"
    assert load_global_policy(w.root)["browser_policy"] == "ask"

    # Attempting an action records a pending request for the UI banner.
    with pytest.raises(ComputerUsePermissionError) as exc_info:
        require_permission(
            w.root, p1, tier="browser", action="browser_navigate", reason="Check docs"
        )
    assert exc_info.value.code == "permission_required"
    pending = load_pending_request(w.root, p1)
    assert pending is not None and pending["status"] == "pending"

    # Granting allow_session allows p1 only; p2 stays blocked.
    set_conversation_permission(w.root, p1, "browser", "allow_session")
    assert resolve_permission(w.root, p1, "browser").allowed is True
    assert resolve_permission(w.root, p1, "browser").scope == "session"
    assert resolve_permission(w.root, p2, "browser").allowed is False
    assert load_pending_request(w.root, p1) is None

    # Granting allow_always allows both, unless a chat explicitly denies.
    set_conversation_permission(w.root, p1, "browser", "allow_always")
    assert resolve_permission(w.root, p2, "browser").allowed is True
    assert resolve_permission(w.root, p2, "browser").scope == "always"
    set_conversation_permission(w.root, p2, "browser", "deny")
    assert resolve_permission(w.root, p2, "browser").allowed is False

    # Revoking from Settings immediately clears allow_always and every allow_session.
    set_conversation_permission(w.root, p1, "browser", "allow_session")
    summary = revoke_all_permissions(w.root, target_policy="ask")
    assert summary["policy"]["browser_policy"] == "ask"
    assert summary["revoked_sessions"] >= 1
    assert resolve_permission(w.root, p1, "browser").allowed is False

    # Hosted mode is unconditionally denied even under allow_always.
    save_global_policy(w.root, {"browser_policy": "allow_always"})
    assert resolve_permission(w.root, p1, "browser", hosted=True).allowed is False


def test_url_and_cdp_ssrf_and_audit_redaction(tmp_path: Path) -> None:
    w, p1, _ = _make_workspace(tmp_path)
    assert validate_loopback_cdp_url("") == ""
    assert validate_loopback_cdp_url("http://127.0.0.1:9222/") == "http://127.0.0.1:9222"
    assert validate_loopback_cdp_url("http://localhost:9333") == "http://localhost:9333"
    for bad in (
        "http://192.168.1.10:9222",
        "http://example.com:9222",
        "http://user:pass@127.0.0.1:9222",
        "http://127.0.0.1:9222?x=1",
        "file:///etc/passwd",
    ):
        with pytest.raises(ValueError):
            validate_loopback_cdp_url(bad)

    assert validate_navigation_url("https://example.org/path") == "https://example.org/path"
    assert validate_navigation_url("about:blank") == "about:blank"
    for bad_nav in (
        "file:///etc/passwd",
        "javascript:alert(1)",
        "chrome://settings",
        "edge://flags",
        "data:text/html,<h1>x</h1>",
    ):
        with pytest.raises(ValueError):
            validate_navigation_url(bad_nav)

    append_audit_entry(
        w.root,
        p1,
        tier="browser",
        action="browser_type",
        details={"url": "https://example.org", "password": "topsecret", "api_token": "abc"},
    )
    audit_path = w.directory(p1) / "computer_use_audit.jsonl"
    raw = audit_path.read_text(encoding="utf-8")
    assert "topsecret" not in raw
    assert "abc" not in raw
    assert "[redacted]" in raw


def test_dom_aria_browser_session_without_screenshots(tmp_path: Path) -> None:
    server = _FakeCDPServer()
    session = BrowserSession(tmp_path / "state", cdp_url=server.http_url)
    try:
        snap = session.navigate("https://example.org/docs")
        assert snap["url"] == "https://example.org/docs"
        assert snap["interactive_count"] == 2
        assert '[e1] button "Run Analysis"' in snap["tree"]
        assert "supersecret" not in snap["tree"]
        assert "[redacted]" in snap["tree"]
        assert "Welcome to Example Research Portal" in snap["page_text"]

        clicked = session.click(ref="e1")
        assert clicked["ok"] is True
        typed = session.type_text("secret-value", ref="e2", submit=True)
        assert typed["ok"] is True
        assert typed["password_masked"] is True
        assert typed["submitted"] is True

        pressed = session.press_key("Control+a")
        assert pressed["ok"] is True
        scrolled = session.scroll(direction="down", amount=400)
        assert scrolled["position"]["scrollY"] == 600
        tabs = session.tabs("list")
        assert len(tabs["tabs"]) == 1
        assert session.back()["ok"] is True
        text_res = session.extract_text()
        assert "Welcome" in text_res["text"]

        # Optional screenshot stays contained and rejects traversal/dotfile names.
        shot = session.screenshot(tmp_path / "shots", filename="check.png")
        assert Path(shot["path"]).is_file()
        with pytest.raises(ValueError):
            session.screenshot(tmp_path / "shots", filename=".hidden.png")
    finally:
        session.close()
        server.close()

    # Non-loopback WebSocket URL must be refused by CDPClient.
    from conjecture_solver.computer_use.cdp_client import CDPClient

    with pytest.raises(CDPError):
        CDPClient("ws://192.0.2.1:9222/devtools/browser/1")


def test_dispatcher_live_revocation_and_backend_wiring(tmp_path: Path) -> None:
    w, p1, _ = _make_workspace(tmp_path)
    server = _FakeCDPServer()
    try:
        save_global_policy(w.root, {"cdp_url": server.http_url, "browser_policy": "ask"})
        disp = ComputerUseDispatcher(workspace_root=w.root, project_id=p1)
        # Blocked initially when policy is 'ask'.
        with pytest.raises(ComputerUsePermissionError) as exc_info:
            disp.call("browser_navigate", {"url": "https://example.org"})
        assert exc_info.value.code == "permission_required"

        # Session key has NO computer MCP when permission is still 'ask' (preserves KV cache).
        proj = json.loads((w.directory(p1) / "project.json").read_text(encoding="utf-8"))
        for backend in ("agy", "grok", "codex", "codex-glm"):
            key, _, _ = w._session_key_for(p1, proj, {"backend": backend, "model": "m"})
            assert all(s.name != "simjecture-computer" for s in key.mcp_servers)

        # Grant session permission -> live dispatcher succeeds & all CLI backends get MCP spec.
        w.set_computer_use_permission(p1, {"tier": "browser", "decision": "allow_session"})
        nav = disp.call("browser_navigate", {"url": "https://example.org"})
        assert nav["interactive_count"] == 2

        for backend in ("agy", "grok", "codex", "codex-glm"):
            key, _, _ = w._session_key_for(p1, proj, {"backend": backend, "model": "m"})
            names = [s.name for s in key.mcp_servers]
            assert "simjecture-computer" in names

        # CodexAppServerTransport forwards mcp_servers as -c flags.
        spec = MCPServerSpec(
            name="simjecture-computer",
            command="/usr/bin/python3",
            args=("-m", "conjecture_solver.cli", "computer", "mcp"),
            env=(("PYTHONPATH", "/tmp/src"),),
        )
        tr = CodexAppServerTransport("codex", cwd=tmp_path, mcp_servers=(spec,))
        assert tr._mcp_servers == (spec,)

        # Builtin API tools exist while not denied and enforce permissions live.
        tools = computer_use_builtin_tools(p1, w)
        assert any(t.name == "browser_navigate" for t in tools)
        assert any(t.name == "browser_request_permission" for t in tools)

        # Revoke mid-session -> very next dispatcher call fails immediately!
        w.revoke_computer_use({"policy": "ask"})
        with pytest.raises(ComputerUsePermissionError):
            disp.call("browser_snapshot", {})
        disp.close()
    finally:
        server.close()


def test_hosted_disabled_and_cli_commands(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from conjecture_solver.cli import main as cli_main

    w, p1, _ = _make_workspace(tmp_path)
    w.hosted = True  # type: ignore[attr-defined]
    assert w.settings()["computer_use"]["hosted_disabled"] is True
    assert w.project(p1)["computer_use"]["hosted_disabled"] is True
    assert computer_use_builtin_tools(p1, w) == []
    with pytest.raises(ValueError):
        w.save_computer_use_settings({"browser_policy": "allow_always"})
    with pytest.raises(ValueError):
        w.set_computer_use_permission(p1, {"tier": "browser", "decision": "allow_session"})
    with pytest.raises(ValueError):
        w.revoke_computer_use({"policy": "ask"})

    # CLI permission workflow
    assert (
        cli_main(
            [
                "computer",
                "request-permission",
                "--workspace",
                str(w.root),
                "--project",
                p1,
                "--tier",
                "browser",
                "--reason",
                "Open arXiv",
            ]
        )
        == 0
    )
    req_out = json.loads(capsys.readouterr().out)
    assert req_out["code"] == "permission_required"

    assert (
        cli_main(
            [
                "computer",
                "grant",
                "--workspace",
                str(w.root),
                "--project",
                p1,
                "--tier",
                "browser",
                "--decision",
                "allow_session",
            ]
        )
        == 0
    )
    grant_out = json.loads(capsys.readouterr().out)
    assert grant_out["permission"]["allowed"] is True

    assert cli_main(["computer", "revoke", "--workspace", str(w.root)]) == 0
    rev_out = json.loads(capsys.readouterr().out)
    assert rev_out["policy"]["browser_policy"] == "ask"


def test_create_computer_use_mcp_server_builds_with_installed_sdk(tmp_path: Path) -> None:
    from conjecture_solver.computer_use.mcp_server import create_computer_use_server

    w, p1, _ = _make_workspace(tmp_path)
    disp = ComputerUseDispatcher(workspace_root=w.root, project_id=p1)
    server = create_computer_use_server(disp, tiers=("browser",))
    assert server is not None


def test_require_permission_live_blocking_approve_and_deny(tmp_path: Path) -> None:
    w, p1, p2 = _make_workspace(tmp_path)
    waiter = threading.Event()

    def _approve_later() -> None:
        while load_pending_request(w.root, p1) is None:
            waiter.wait(0.05)
        w.set_computer_use_permission(p1, {"tier": "browser", "decision": "allow_session"})

    t1 = threading.Thread(target=_approve_later, daemon=True)
    t1.start()
    decision = require_permission(
        w.root,
        p1,
        tier="browser",
        action="browser_navigate",
        reason="Open https://example.org",
        wait_seconds=3.0,
    )
    t1.join(timeout=2.0)
    assert decision.allowed is True
    assert decision.scope == "session"
    assert load_pending_request(w.root, p1) is None

    # Toggling global setting off ("ask") revokes session grants immediately.
    w.save_computer_use_settings({"browser_policy": "ask"})
    assert resolve_permission(w.root, p1, "browser").allowed is False

    def _deny_later() -> None:
        while load_pending_request(w.root, p2) is None:
            waiter.wait(0.05)
        w.set_computer_use_permission(p2, {"tier": "browser", "decision": "deny"})

    t2 = threading.Thread(target=_deny_later, daemon=True)
    t2.start()
    with pytest.raises(ComputerUsePermissionError) as exc_info:
        require_permission(
            w.root,
            p2,
            tier="browser",
            action="browser_navigate",
            reason="Open https://example.org",
            wait_seconds=3.0,
        )
    t2.join(timeout=2.0)
    assert exc_info.value.code == "permission_denied"



def test_active_client_and_default_browser_selection_and_live_dap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from conjecture_solver.computer_use import browser_launch

    state_dir = tmp_path / "cu-state"
    detected = [
        {
            "id": "chrome",
            "name": "Google Chrome (Windows)",
            "path": "/c/chrome.exe",
            "via_wsl": True,
        },
        {
            "id": "edge",
            "name": "Microsoft Edge (Windows)",
            "path": "/c/msedge.exe",
            "via_wsl": True,
        },
    ]
    # Active Simjecture browser (Edge User-Agent) overrides Chrome-first scan order.
    edge_ua = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/159.0 Edg/159.0"
    assert browser_launch.parse_browser_from_user_agent(edge_ua) == "edge"
    browser_launch.record_client_browser(state_dir, edge_ua, "127.0.0.1:8765")
    chosen = browser_launch.select_browser("auto", detected, state_dir=state_dir)
    assert chosen is not None and chosen["id"] == "edge"

    # Without client record, OS default browser wins over static order.
    monkeypatch.setattr(browser_launch, "detect_default_browser", lambda: "edge")
    chosen2 = browser_launch.select_browser("auto", detected, state_dir=tmp_path / "empty")
    assert chosen2 is not None and chosen2["id"] == "edge"

    # Live DevToolsActivePort auto-connect works even when /json/version returns 404.
    server = _FakeCDPServer()
    try:
        dap_file = tmp_path / "DevToolsActivePort"
        dap_file.write_text(f"{server.port}\n/devtools/browser/live-1\n", encoding="utf-8")
        monkeypatch.setattr(browser_launch, "_user_data_dirs_for_browsers", lambda *args: [])
        monkeypatch.setattr(
            browser_launch,
            "_live_profile_dap_candidates",
            lambda pref="auto", sd=None: [
                ("edge", "Microsoft Edge (live profile)", dap_file, False)
            ],
        )
        live = browser_launch.discover_live_profile_cdp(state_dir)
        assert live is not None
        assert live["mode"] == "live_profile"
        assert live["browser_id"] == "edge"

        # Browser CLI subcommands do not crash with eager-dict AttributeError.
        from conjecture_solver.cli import main as cli_main

        w, p1, _ = _make_workspace(tmp_path)
        w.set_computer_use_permission(p1, {"tier": "browser", "decision": "allow_session"})
        assert (
            cli_main(
                [
                    "computer",
                    "browser",
                    "--workspace",
                    str(w.root),
                    "--project",
                    p1,
                    "--no-wait",
                    "tabs",
                    "list",
                ]
            )
            == 0
        )
        assert (
            cli_main(
                [
                    "computer",
                    "browser",
                    "--workspace",
                    str(w.root),
                    "--project",
                    p1,
                    "--no-wait",
                    "navigate",
                    "https://example.org",
                ]
            )
            == 0
        )
    finally:
        server.close()



def test_playwright_extension_detection_and_mcp_wiring(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from conjecture_solver.computer_use import browser_launch

    w, p1, _ = _make_workspace(tmp_path)
    edge_ud = tmp_path / "EdgeUserData"
    ext_dir = edge_ud / "Default" / "Extensions" / browser_launch.PLAYWRIGHT_EXTENSION_ID
    ext_dir.mkdir(parents=True)
    detected_browsers = [
        {
            "id": "edge",
            "name": "Microsoft Edge (Windows)",
            "path": "/mnt/c/Program Files (x86)/Microsoft/Edge/Application/msedge.exe",
            "via_wsl": True,
        }
    ]
    monkeypatch.setattr(
        browser_launch,
        "_user_data_dirs_for_browsers",
        lambda pref="auto", sd=None: [("edge", "Microsoft Edge (Windows)", edge_ud, True)],
    )
    monkeypatch.setattr(browser_launch, "detect_browsers", lambda: detected_browsers)
    monkeypatch.setattr(
        browser_launch.shutil, "which", lambda name: "/usr/bin/npx" if name == "npx" else None
    )

    ext = browser_launch.detect_playwright_extension(w.root / "computer-use")
    assert ext["installed"] is True
    assert ext["ready"] is True
    assert ext["channel"] == "msedge"
    assert ext["cdp_endpoint"].startswith("extension://msedge/Default?executablePath=")

    proj = json.loads((w.directory(p1) / "project.json").read_text(encoding="utf-8"))
    keys = {}
    for backend in ("agy", "grok", "codex", "codex-glm", "builtin"):
        key, _, _ = w._session_key_for(p1, proj, {"backend": backend, "model": "m"})
        keys[backend] = key
        pw = [s for s in key.mcp_servers if s.name == "playwright"]
        assert len(pw) == 1
        assert pw[0].args[:2] == ("-m", "conjecture_solver.computer_use.playwright_mcp")
        assert "--background" in pw[0].args
        assert any(a.startswith("extension://msedge/Default") for a in pw[0].args)
        assert not any(s.name == "simjecture-computer" for s in key.mcp_servers)
    assert load_pending_request(w.root, p1) is None
    previous = _FakeCDPServer()
    try:
        ws = f"ws://127.0.0.1:{previous.port}/devtools/browser/fake"
        browser_launch._write_managed_state(
            w.root / "computer-use",
            {"port": previous.port, "endpoint_id": hashlib.sha256(ws.encode()).hexdigest()},
        )
        status = w.computer_use_status()["runtime"]
        assert status["provider"] == "playwright" and status["ready"]
        assert status["active"] is None and status["selected_browser"]["id"] == "edge"
    finally:
        previous.close()
        (w.root / "computer-use" / "managed_browser.json").unlink(missing_ok=True)
    w.set_computer_use_permission(p1, {"tier": "browser", "decision": "allow_session"})
    for backend, initial in keys.items():
        key, _, _ = w._session_key_for(p1, proj, {"backend": backend, "model": "m"})
        assert key == initial  # Approval must not discard the user's chosen tab.

    # A CLI fallback must never silently move the task to a signed-out profile.
    cli = ComputerUseDispatcher(workspace_root=w.root, project_id=p1, one_shot=True)
    with pytest.raises(ValueError, match="playwright MCP"):
        cli.call("browser_tabs", {"action": "list"})
    monkeypatch.setattr(browser_launch, "_resolve_playwright_mcp_command", lambda: None)
    with pytest.raises(ValueError, match="Node.js"):
        cli.call("browser_navigate", {"url": "https://example.org"})
    assert not w._computer_use_mcp_servers(p1, {"backend": "codex"})
    assert not w.computer_use_status()["runtime"]["ready"]
    assert not (w.root / "computer-use" / "managed_browser.json").exists()
    save_global_policy(w.root, {"cdp_url": "http://127.0.0.1:9222"})
    (server,) = w._computer_use_mcp_servers(p1, {"backend": "codex"})
    assert server.name == "simjecture-computer" and server.args[-1] == "browser"


@pytest.fixture
def offline_playwright(tmp_path, monkeypatch):
    import sys

    from conjecture_solver.computer_use import browser_launch
    from tests.conftest import make_web_app

    app = make_web_app(tmp_path / "user")
    project = app.workspace.create({"name": "Connect an existing tab"})["id"]
    # Stand in for the Node process with a real stdio server and offline CDP fixture.
    # Both servers have independent policies. Only the upstream fixture starts approved.
    upstream, upstream_id, _ = _make_workspace(tmp_path / "offline")
    cdp = _FakeCDPServer()
    save_global_policy(upstream.root, {"browser_policy": "allow_always", "cdp_url": cdp.http_url})
    profile = tmp_path / "Edge"
    extensions = profile / "Default" / "Extensions"
    (extensions / browser_launch.PLAYWRIGHT_EXTENSION_ID).mkdir(parents=True)
    monkeypatch.setattr(
        browser_launch,
        "_user_data_dirs_for_browsers",
        lambda *a: [("edge", "Microsoft Edge", profile, False)],
    )
    monkeypatch.setattr(browser_launch, "detect_browsers", lambda: [])
    script = (
        "import sys; from pathlib import Path; "
        "from conjecture_solver.computer_use.mcp_server import run_mcp_stdio; "
        "assert sys.argv[sys.argv.index('--cdp-endpoint')+1]=='extension://msedge/Default'; "
        f"run_mcp_stdio(workspace_root=Path({str(upstream.root)!r}),project_id={upstream_id!r})"
    )
    monkeypatch.setattr(
        browser_launch, "_resolve_playwright_mcp_command", lambda: (sys.executable, ("-c", script))
    )
    try:
        yield app, project, cdp
    finally:
        cdp.close()
        app.close()


def test_playwright_waits_for_first_approval_and_rechecks_access(
    tmp_path, offline_playwright, page_expect
):
    import asyncio
    from concurrent.futures import ThreadPoolExecutor

    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    from conjecture_solver.computer_use.permissions import AUDIT_LOG_FILENAME
    from tests.conftest import serve_http

    app, project, cdp = offline_playwright
    workspace = app.workspace
    config = {"backend": "codex"}
    (spec,) = workspace._computer_use_mcp_servers(project, config)
    params = StdioServerParameters(
        command=spec.command, args=list(spec.args), cwd=tmp_path, env=dict(spec.env)
    )

    async def exchange():
        async with stdio_client(params) as streams, ClientSession(*streams) as client:
            await client.initialize()
            assert "browser_tabs" in {t.name for t in (await client.list_tools()).tools}
            assert load_pending_request(workspace.root, project) is None
            unknown = await client.call_tool("desktop_snapshot", {})
            assert unknown.is_error
            assert load_pending_request(workspace.root, project) is None
            result = await client.call_tool("browser_tabs", {"action": "list"})
            assert not result.is_error and "Example Research Portal" in result.content[0].text
            assert load_pending_request(workspace.root, project) is None
            assert (spec,) == workspace._computer_use_mcp_servers(project, config)
            result = await client.call_tool("browser_snapshot", {})
            assert "Run Analysis" in result.content[0].text
            audit = workspace.directory(project) / AUDIT_LOG_FILENAME
            assert json.loads(audit.read_text().splitlines()[-1])["details"] == {
                "provider": "playwright"
            }
            calls = len(cdp.calls)
            workspace.set_computer_use_permission(project, {"tier": "browser", "decision": "deny"})
            assert not workspace._computer_use_mcp_servers(project, config)
            denied = await client.call_tool("browser_tabs", {"action": "list"})
            assert denied.is_error and "permission_denied" in denied.content[0].text
            assert len(cdp.calls) == calls and load_pending_request(workspace.root, project) is None

    page, expect = page_expect
    page.add_init_script("globalThis.__SIMJECTURE_TEST_POLL_MS__ = 100;")
    with serve_http(app) as origin, ThreadPoolExecutor(max_workers=1) as pool:
        page.goto(f"{origin}/workspace#project={project}&view=interactive")
        future = pool.submit(asyncio.run, asyncio.wait_for(exchange(), timeout=14))
        banner = page.locator("#computer-use-banner")
        try:
            expect(banner).to_contain_text("Microsoft Edge", timeout=8000)
            request = load_pending_request(workspace.root, project)
            assert request and request["waiting"] and request["action"] == "browser_tabs"
            assert not cdp.calls and not future.done()
            with page.expect_response("**/api/workspace/computer-use-permission") as saved:
                banner.get_by_role("button", name="Allow for this chat").click()
            assert saved.value.ok
            assert saved.value.request.post_data_json["request_id"] == request["id"]
            future.result(timeout=6)
        finally:
            if not future.done():
                workspace.revoke_computer_use({"policy": "deny"})


def test_builtin_playwright_uses_native_tools_and_keeps_the_tab(offline_playwright):
    app, project, cdp = offline_playwright
    workspace = app.workspace

    def browser_tools():
        return {t.name: t for t in computer_use_builtin_tools(project, workspace)}

    tools = browser_tools()
    session = workspace._playwright_session
    try:
        assert "target" in tools["browser_click"].inputs and "index" in tools["browser_tabs"].inputs
        assert not cdp.calls and load_pending_request(workspace.root, project) is None
        workspace.set_computer_use_permission(project, {"tier": "browser", "decision": "deny"})
        assert "permission_denied" in tools["browser_tabs"](action="list")
        assert not cdp.calls
        workspace.set_computer_use_permission(
            project, {"tier": "browser", "decision": "allow_session"}
        )
        assert "Example Research Portal" in tools["browser_tabs"](action="list")
        next_turn = browser_tools()
        assert workspace._playwright_session is session
        assert "Run Analysis" in next_turn["browser_snapshot"]()
        calls = len(cdp.calls)
        assert "file://" in next_turn["browser_navigate"](url="file:///private")
        assert len(cdp.calls) == calls
        workspace.revoke_computer_use({"policy": "deny"})
        assert "permission_denied" in next_turn["browser_snapshot"]()
        assert not any(n.startswith("browser_") for n in browser_tools())
        assert len(cdp.calls) == calls
    finally:
        session.close()


def test_missing_playwright_reports_failure_without_switching_profiles(tmp_path):
    from conjecture_solver.computer_use.playwright_mcp import PlaywrightSession

    workspace, project, _ = _make_workspace(tmp_path)
    command = (
        str(tmp_path / "missing-npx"),
        "-y",
        "@playwright/mcp@latest",
        "--cdp-endpoint",
        "extension://msedge/Default",
        "--output-dir",
        str(workspace.directory(project) / "files" / "computer-use"),
    )
    session = PlaywrightSession(workspace.root, project, command)
    try:
        assert "browser_tabs" in {t["name"] for t in session.tools()}
        assert session._client is None
        assert load_pending_request(workspace.root, project) is None
        workspace.set_computer_use_permission(
            project, {"tier": "browser", "decision": "allow_session"}
        )
        result = session.call("browser_tabs", {"action": "list"})
        assert result.is_error and "Playwright could not connect" in result.content[0].text
        assert not (workspace.root / "computer-use" / "managed_browser.json").exists()
    finally:
        session.close()


def test_one_shot_cli_refs_are_scoped_to_conversation_and_document(tmp_path, capsys):
    from conjecture_solver.cli import main as cli_main

    workspace, first, second = _make_workspace(tmp_path)
    server = _FakeCDPServer()

    def run(project: str, *args: str, code: int = 0) -> dict[str, Any]:
        command = [
            "computer", "browser", "--workspace", str(workspace.root),
            "--project", project, "--no-wait", *args,
        ]
        assert cli_main(command) == code
        return json.loads(capsys.readouterr().out)

    try:
        save_global_policy(
            workspace.root, {"cdp_url": server.http_url, "browser_policy": "allow_always"}
        )
        result = run(first, "navigate", "https://example.org/")
        ref = result["elements"][0]["ref"]
        assert run(first, "click", "--ref", ref)["clicked"] == ref
        state = next((workspace.root / "computer-use").glob("browser-cli-*.json"))
        assert "supersecret" not in state.read_text()
        assert "Run Analysis" not in state.read_text()
        assert run(second, "click", "--ref", ref, code=1)["ok"] is False
        server.loader_id = "document-2"
        assert "stale" in run(first, "click", "--ref", ref, code=1)["error"]
        assert sum(name == "DOM.resolveNode" for name, _ in server.calls) == 1
        assert run(first, "click", "--text", "Run Analysis")["clicked"] == ref
        assert run(first, "forward", code=1)["ok"] is False
        audit = workspace.directory(first) / AUDIT_LOG_FILENAME
        assert json.loads(audit.read_text().splitlines()[-1])["ok"] is False
        run(first, "close")
        assert not state.exists()
        assert run(first, "click", "--ref", ref, code=1)["ok"] is False
    finally:
        server.close()


def test_screenshot_and_audit_destinations_are_private(tmp_path):
    from conjecture_solver.computer_use.captures import screenshot_path

    workspace, project, _ = _make_workspace(tmp_path)
    directory = workspace.directory(project)
    outside = tmp_path / "original.png"
    outside.write_bytes(b"unchanged")
    shots = directory / "files" / "computer-use"
    shots.mkdir()
    for name in ("../outside.png", "dir/name.png", ".hidden.png", "aux.png", "image.png:ads"):
        with pytest.raises(ValueError):
            screenshot_path(shots, name)
    linked = shots / "linked.png"
    linked.hardlink_to(outside)
    with pytest.raises(ValueError):
        screenshot_path(shots, linked.name)
    linked.unlink()
    linked.symlink_to(outside)
    with pytest.raises(ValueError):
        screenshot_path(shots, linked.name)
    linked.unlink()
    shots.rmdir()
    shots.symlink_to(tmp_path, target_is_directory=True)
    dispatcher = ComputerUseDispatcher(workspace_root=workspace.root, project_id=project)
    with pytest.raises(ValueError):
        dispatcher._effective_screenshot_dir()

    audit = directory / "computer_use_audit.jsonl"
    audit.hardlink_to(outside)
    append_audit_entry(workspace.root, project, tier="browser", action="ignored")
    audit.unlink()
    audit.symlink_to(outside)
    append_audit_entry(workspace.root, project, tier="browser", action="ignored")
    assert outside.read_bytes() == b"unchanged"
    audit.unlink()
    append_audit_entry(
        workspace.root, project, tier="desktop", action="desktop_call",
        details={"arguments": {"text": "sensitive input"}, "url": "https://example.org/?k=foo"},
    )
    text = audit.read_text()
    assert "sensitive input" not in text and "foo" not in text
    assert json.loads(text)["details"]["url"] == "https://example.org"


def test_browser_only_stdio_server_enforces_listed_tools(tmp_path):
    import asyncio
    import sys
    from concurrent.futures import ThreadPoolExecutor

    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    workspace, project, _ = _make_workspace(tmp_path)
    server = _FakeCDPServer()
    save_global_policy(
        workspace.root, {"browser_policy": "allow_always", "cdp_url": server.http_url}
    )
    params = StdioServerParameters(
        command=sys.executable,
        args=[
            "-m", "conjecture_solver.cli", "computer", "mcp", "--tiers", "browser",
            "--workspace", str(workspace.root), "--project", project,
        ],
        env={"PYTHONPATH": str(Path(__file__).parents[1] / "src")},
        cwd=tmp_path,
    )

    async def exchange():
        async with (
            stdio_client(params) as (reader, writer),
            ClientSession(reader, writer) as client,
        ):
            await client.initialize()
            names = {tool.name for tool in (await client.list_tools()).tools}
            assert "browser_snapshot" in names
            assert not any(name.startswith("desktop_") for name in names)
            response = await client.call_tool("browser_snapshot", {})
            assert "Run Analysis" in response.content[0].text
            failed = await client.call_tool("browser_forward", {})
            assert getattr(failed, "isError", getattr(failed, "is_error", False))
            assert json.loads(failed.content[0].text)["ok"] is False
            audit = workspace.directory(project) / AUDIT_LOG_FILENAME
            assert json.loads(audit.read_text().splitlines()[-1])["ok"] is False
            disabled = await client.call_tool("desktop_request_permission", {"reason": "Review"})
            assert getattr(disabled, "isError", getattr(disabled, "is_error", False))
            assert load_pending_request(workspace.root, project) is None
            workspace.revoke_computer_use({"policy": "deny"})
            denied = await client.call_tool("browser_snapshot", {})
            assert json.loads(denied.content[0].text)["code"] == "permission_denied"

    try:
        # Sync Playwright can already own this thread's event loop on browser shards.
        with ThreadPoolExecutor(max_workers=1) as pool:
            pool.submit(asyncio.run, asyncio.wait_for(exchange(), timeout=10)).result()
    finally:
        server.close()


def test_stop_only_closes_the_same_managed_browser(tmp_path: Path):
    from conjecture_solver.computer_use.browser_launch import (
        _write_managed_state,
        stop_managed_browser,
    )

    server = _FakeCDPServer()
    try:
        state = {"mode": "managed", "port": server.port, "endpoint_id": "stale"}
        _write_managed_state(tmp_path, state)
        assert not stop_managed_browser(tmp_path)
        assert not server.calls
        ws = f"ws://127.0.0.1:{server.port}/devtools/browser/fake"
        state["endpoint_id"] = hashlib.sha256(ws.encode()).hexdigest()
        _write_managed_state(tmp_path, state)
        assert stop_managed_browser(tmp_path)
        assert server.calls == [("Browser.close", {})]
    finally:
        server.close()


def test_explicit_windows_cdp_and_relay_environment(tmp_path, monkeypatch):
    from conjecture_solver.computer_use import browser_launch, cdp_client

    monkeypatch.setattr(browser_launch, "is_wsl", lambda: True)
    server = _FakeCDPServer()
    try:
        for endpoint in (server.http_url, f"ws://127.0.0.1:{server.port}/devtools/browser/fake"):
            info = browser_launch.ensure_browser_cdp(tmp_path, cdp_url=endpoint)
            assert info["use_wsl_relay"] is True
    finally:
        server.close()

    def check_environment(cmd, *, env, **kwargs):
        assert cmd[0] == "powershell.exe"
        assert env["SIMJECTURE_RELAY_HOST"] == "127.0.0.1"
        assert env["SIMJECTURE_RELAY_PORT"] == str(server.port)
        assert {"EXISTING/u", "SIMJECTURE_RELAY_HOST/w", "SIMJECTURE_RELAY_PORT/w"} <= set(
            env["WSLENV"].split(":")
        )
        raise FileNotFoundError("no PowerShell needed for the environment check")

    monkeypatch.setenv("WSLENV", "EXISTING/u")
    monkeypatch.setattr(cdp_client.subprocess, "Popen", check_environment)
    with pytest.raises(FileNotFoundError, match="no PowerShell needed"):
        cdp_client._WindowsLoopbackRelay("localhost", server.port)
