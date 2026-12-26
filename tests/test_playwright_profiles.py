"""Profile and launcher selection using disposable installations and a local cache."""

import json
from urllib.parse import unquote

import pytest

from conjecture_solver.computer_use import browser_launch as browsers
from conjecture_solver.computer_use.builtin_tools import computer_use_builtin_tools
from conjecture_solver.computer_use.mcp_server import ComputerUseDispatcher
from conjecture_solver.computer_use.permissions import save_global_policy
from conjecture_solver.computer_use.playwright_mcp import _launch_command
from conjecture_solver.session_pool import WorkspaceSessionPool
from conjecture_solver.web.workspace import Workspace
from tests.test_session_pool_manager import FakeTransport, _wait_ready


def install(profile):
    (profile / "Extensions" / browsers.PLAYWRIGHT_EXTENSION_ID).mkdir(parents=True)


@pytest.fixture
def windows_layout(tmp_path, monkeypatch):
    local = tmp_path / "AppData/Local"
    edge = tmp_path / "Program Files/Microsoft/Edge/Application/msedge.exe"
    edge.parent.mkdir(parents=True)
    edge.touch()
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(browsers, "is_wsl", lambda: True)
    monkeypatch.setattr(browsers, "_windows_localappdata_wsl", lambda: local)
    monkeypatch.setattr(browsers, "_WINDOWS_EDGE_CANDIDATES", (str(edge),))
    monkeypatch.setattr(browsers, "_WINDOWS_EDGE_BETA_CANDIDATES", ())
    monkeypatch.setattr(browsers, "_WINDOWS_CHROME_CANDIDATES", ())
    monkeypatch.setattr(browsers, "detect_default_browser", lambda: "edge")
    monkeypatch.setattr(
        browsers.shutil, "which", {"npx": "/bin/npx", "google-chrome": "/bin/chrome"}.get
    )
    return local


def test_wsl_chrome_must_match_the_windows_installation(windows_layout):
    install(windows_layout / "Google/Chrome/User Data/Default")
    missing = browsers.detect_playwright_extension(preferred_browser="chrome")
    assert missing["installed"] and not missing["ready"]
    assert not missing["executable_path"]
    chrome = windows_layout / "Google/Chrome/Application/chrome.exe"
    chrome.parent.mkdir(parents=True)
    chrome.touch()
    found = browsers.detect_playwright_extension(preferred_browser="chrome")
    assert found["ready"] and found["via_wsl"]
    assert unquote(found["cdp_endpoint"]) == f"extension://chrome/Default?executablePath={chrome}"


def test_wsl_edge_beta_cannot_use_stable_edge(windows_layout):
    install(windows_layout / "Microsoft/Edge Beta/User Data/Default")
    missing = browsers.detect_playwright_extension()
    assert missing["channel"] == "msedge-beta" and not missing["ready"]
    beta = windows_layout / "Microsoft/Edge Beta/Application/msedge.exe"
    beta.parent.mkdir(parents=True)
    beta.touch()
    found = browsers.detect_playwright_extension()
    assert found["ready"]
    assert (
        unquote(found["cdp_endpoint"]) == f"extension://msedge-beta/Default?executablePath={beta}"
    )


def test_recent_enabled_profile_and_explicitly_disabled_extensions(windows_layout):
    root = windows_layout / "Microsoft/Edge/User Data"
    for name in ("Default", "Profile 2"):
        install(root / name)
    (root / "Local State").write_text(json.dumps({"profile": {"last_used": "Profile 2"}}))
    first = browsers.detect_playwright_extension()
    assert first["ready"] and first["profile_directory"] == "Profile 2"
    assert "Profile%202" in first["cdp_endpoint"]

    def disable(profile, filename, record):
        (root / profile / filename).write_text(
            json.dumps({"extensions": {"settings": {browsers.PLAYWRIGHT_EXTENSION_ID: record}}})
        )

    disable("Profile 2", "Secure Preferences", {"state": 1, "disable_reasons": [1]})
    assert browsers.detect_playwright_extension()["profile_directory"] == "Default"
    disable("Default", "Preferences", {"state": 0})
    disabled = browsers.workspace_playwright_extension(root, {})
    assert disabled["installed"] and disabled["disabled"] and not disabled["ready"]
    assert "disabled" in browsers.playwright_connection_help(disabled)


@pytest.fixture
def local_profile(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    profile = tmp_path / "Profiles"
    install(profile / "Default")
    monkeypatch.setattr(
        browsers, "_user_data_dirs_for_browsers", lambda *_: [("chrome", "Chrome", profile, False)]
    )
    monkeypatch.setattr(browsers, "detect_browsers", lambda: [])
    commands = {"node": "/bin/node", "npx": "/bin/npx", "codex": "/bin/codex"}
    monkeypatch.setattr(browsers.shutil, "which", lambda name, *a, **kw: commands.get(name))
    ws = Workspace(tmp_path / ".workspace", runs_root=tmp_path)
    agent = {"backend": "codex", "model": "fixture"}
    pid = ws.create({"name": "Browser session", "agent": agent})["id"]
    return ws, pid, agent, profile


def test_first_npm_cache_fill_preserves_external_and_builtin_connections(tmp_path, local_profile):
    ws, pid, agent, profile = local_profile
    project = ws.project(pid)
    transports = []

    def factory(key, _cfg, _cursor):
        transports.append(FakeTransport(key))
        return transports[-1]

    pool = WorkspaceSessionPool(reaper_interval_seconds=0, transport_factory=factory)
    original, _, _ = ws._session_key_for(pid, project, agent)
    computer_use_builtin_tools(pid, ws)
    session = ws._playwright_session
    try:
        assert session.command[:3] == ("/bin/npx", "-y", "@playwright/mcp@latest")
        pool.prewarm(ws.root, pid, key=original, config=agent)
        _wait_ready(pool, pid)
        ws.set_computer_use_permission(pid, {"tier": "browser", "decision": "allow_session"})
        cached = tmp_path / ".npm/_npx/installed/node_modules/@playwright/mcp/cli.js"
        cached.parent.mkdir(parents=True)
        cached.touch()
        warmed, _, _ = ws._session_key_for(pid, project, agent)
        assert original == warmed
        assert _launch_command(session.command)[:2] == ("/bin/node", str(cached))
        pool.prewarm(ws.root, pid, key=warmed, config=agent)
        _wait_ready(pool, pid)
        computer_use_builtin_tools(pid, ws)
        assert ws._playwright_session is session and len(transports) == 1
        assert transports[0].close_calls == 0
        install(profile / "Profile 2")
        (profile / "Local State").write_text(json.dumps({"profile": {"last_used": "Profile 2"}}))
        changed, _, _ = ws._session_key_for(pid, project, agent)
        assert changed != warmed
    finally:
        ws._playwright_session.close()
        pool.shutdown()


def test_external_one_shot_reports_how_to_restore_signed_in_access(local_profile, monkeypatch):
    ws, pid, _, _ = local_profile
    monkeypatch.setenv("SIMJECTURE_PERSISTENT_SESSIONS", "0")
    monkeypatch.setattr("conjecture_solver.web.workspace.spawn", lambda *_: {})
    monkeypatch.setattr(ws, "inventory_context", lambda: "Python")
    save_global_policy(ws.root, {"browser_policy": "allow_always"})
    ws.send(pid, {"message": "List the shared tabs"})
    prompt = next((ws.directory(pid) / "turns").glob("*/prompt.txt")).read_text()
    assert "SIMJECTURE_PERSISTENT_SESSIONS=1" in prompt and "browser CLI in" not in prompt
    cli = ComputerUseDispatcher(workspace_root=ws.root, project_id=pid, one_shot=True)
    with pytest.raises(ValueError, match="SIMJECTURE_PERSISTENT_SESSIONS=1"):
        cli.call("browser_tabs", {"action": "list"})
    assert not (ws.root / "computer-use/managed_browser.json").exists()
