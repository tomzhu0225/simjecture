"""Exercise the shipped Computer use UI and real Chromium form behavior offline."""

import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from conjecture_solver.computer_use import browser_launch, desktop_session
from conjecture_solver.computer_use.browser_session import BrowserSession
from conjecture_solver.computer_use.permissions import (
    POLICY_FILENAME,
    load_global_policy,
    record_pending_request,
    require_permission,
    resolve_permission,
    save_global_policy,
    set_conversation_permission,
)
from tests.conftest import make_web_app, maybe_screenshot, serve_http


@pytest.fixture
def computer_site(tmp_path, monkeypatch):
    # Never inspect the test runner's personal browser profile or start a desktop worker.
    monkeypatch.setattr(browser_launch, "_user_data_dirs_for_browsers", lambda *args: [])
    monkeypatch.setattr(desktop_session, "desktop_host_supported", lambda: (True, "Windows"))
    app = make_web_app(tmp_path)
    try:
        with serve_http(app) as origin:
            yield app.workspace, origin
    finally:
        app.close()


def test_legacy_window_list_requires_review_and_new_consent(computer_site, page_expect):
    workspace, origin = computer_site
    page, expect = page_expect
    pid = workspace.create({"name": "Restricted desktop"})["id"]
    set_conversation_permission(workspace.root, pid, "desktop", "allow_session")
    old = {
        "desktop_policy": "allow_always",
        "browser_policy": "allow_always",
        "desktop_allowed_windows": "Report",
    }
    (workspace.root / POLICY_FILENAME).write_text(json.dumps(old))
    page.goto(origin + "/workspace#settings")
    info = page.locator("#setting-cu-desktop-info")
    expect(info).to_contain_text("Desktop control is blocked")
    desktop = page.locator("#setting-cu-desktop-toggle")
    expect(desktop).to_be_disabled()
    assert not resolve_permission(workspace.root, pid, "desktop").allowed
    clear = page.locator("#setting-cu-desktop-reset")
    with page.expect_response("**/api/workspace/computer-use-settings", timeout=4000) as reset:
        clear.click()
    assert reset.value.ok
    expect(clear).to_be_hidden()
    expect(info).to_contain_text("entire desktop")
    expect(desktop).to_be_enabled()
    expect(desktop).not_to_be_checked()
    assert resolve_permission(workspace.root, pid, "desktop").scope == "ask"
    assert resolve_permission(workspace.root, pid, "browser").allowed


def test_settings_switches_persist_independently(computer_site, page_expect, tmp_path):
    workspace, origin = computer_site
    page, expect = page_expect
    page.goto(origin + "/workspace")
    page.locator("#rail-settings").click()
    browser = page.locator("#setting-cu-browser-toggle")
    desktop = page.locator("#setting-cu-desktop-toggle")
    expect(browser).not_to_be_checked()
    expect(desktop).not_to_be_checked()
    expect(page.locator("#setting-cu-install-extension")).to_be_visible()
    expect(page.locator("#setting-cu-browser-info")).to_contain_text("separate browser profile")
    expect(browser).to_have_css("appearance", "none")
    maybe_screenshot(
        page,
        tmp_path / "settings.png",
        clip=page.locator("#settings-computer-use").bounding_box(),
    )
    for switch in (browser, desktop):
        with page.expect_response("**/api/workspace/computer-use-settings", timeout=3000) as saved:
            switch.check()
        assert saved.value.ok
        expect(switch).to_be_enabled()
    page.reload()
    page.locator("#rail-settings").click()
    expect(browser).to_be_checked()
    expect(desktop).to_be_checked()
    expect(page.locator("#setting-cu-install-extension")).to_be_visible()
    with page.expect_response("**/api/workspace/computer-use-settings") as saved:
        browser.uncheck()
    assert saved.value.ok
    expect(page.locator("#setting-cu-install-extension")).to_be_visible()
    expect(desktop).to_be_checked()
    policy = load_global_policy(workspace.root)
    assert policy["browser_policy"] == "ask" and policy["desktop_policy"] == "allow_always"


def test_failed_revocation_restores_saved_value_and_explains_unavailable_desktop(
    computer_site, page_expect, monkeypatch
):
    workspace, origin = computer_site
    monkeypatch.setattr(desktop_session, "desktop_host_supported", lambda: (False, "Linux"))
    save_global_policy(workspace.root, {"browser_policy": "allow_always"})
    page, expect = page_expect
    page.route("**/api/workspace/computer-use-settings", lambda route: route.abort())
    page.goto(origin + "/workspace#settings")
    browser = page.locator("#setting-cu-browser-toggle")
    expect(browser).to_be_checked()
    browser.click()
    expect(page.locator("#toast.error")).to_be_visible()
    expect(browser).to_be_checked()
    expect(browser).to_be_enabled()
    expect(page.locator("#setting-cu-desktop-toggle")).to_be_disabled()
    expect(page.locator("#setting-cu-desktop-info")).to_contain_text("WSL2")
    page.locator("#language-select").select_option("zh-CN")
    expect(page.locator("#setting-cu-desktop-info")).to_contain_text("互操作")
    expect(page.get_by_role("switch", name="始终允许控制浏览器")).to_be_checked()


def test_signed_in_tab_instructions_in_settings_and_approval(
    computer_site, page_expect, monkeypatch, tmp_path
):
    workspace, origin = computer_site
    extension = {
        "installed": True, "ready": True, "browser_name": "Microsoft Edge",
        "profile_directory": "Profile 2",
    }
    monkeypatch.setattr(browser_launch, "detect_playwright_extension", lambda *a, **kw: extension)
    project = workspace.create({"name": "Signed-in tab"})["id"]
    record_pending_request(
        workspace.root, project, tier="browser", action="browser_tabs", reason="List tabs"
    )
    page, expect = page_expect
    page.goto(origin + "/workspace#settings")
    info = page.locator("#setting-cu-browser-info")
    expect(info).to_contain_text("Microsoft Edge")
    expect(info).to_contain_text("Profile 2")
    expect(info).to_contain_text("Playwright")
    expect(page.locator("#setting-cu-install-extension")).to_be_hidden()
    page.locator("#language-select").select_option("zh-CN")
    expect(info).to_contain_text("先选择已有标签页")
    page.locator("#language-select").select_option("en")
    page.goto(f"{origin}/workspace#project={project}&view=interactive")
    banner = page.locator("#computer-use-banner")
    expect(banner).to_contain_text("Select an existing tab")
    expect(banner).to_contain_text("signed-in accounts")
    maybe_screenshot(page, tmp_path / "playwright-approval.png", clip=banner.bounding_box())
    extension["ready"] = False
    page.reload()
    expect(banner).to_contain_text("Node.js")
    extension["disabled"] = True
    page.reload()
    expect(banner).to_contain_text("Playwright Extension is disabled")
    save_global_policy(workspace.root, {"cdp_url": "http://127.0.0.1:9222"})
    page.reload()
    expect(banner).to_contain_text("signed-in tabs")
    expect(banner).not_to_contain_text("Playwright")


def test_live_approval_resumes_only_the_waiter_and_can_be_revoked(
    computer_site, page_expect, tmp_path
):
    workspace, origin = computer_site
    project = workspace.create({"name": "Browser review"})["id"]
    page, expect = page_expect
    messages = []
    page.route(
        "**/api/workspace/message",
        lambda route: (messages.append(route.request.post_data), route.abort()),
    )
    page.add_init_script("globalThis.__SIMJECTURE_TEST_POLL_MS__ = 80;")
    with ThreadPoolExecutor(max_workers=1) as pool:
        approval = pool.submit(
            require_permission,
            workspace.root,
            project,
            action="browser_snapshot",
            reason="Read a local report",
            wait_seconds=8,
        )
        page.goto(f"{origin}/workspace#project={project}&view=interactive")
        banner = page.locator("#computer-use-banner")
        expect(banner).to_contain_text("Read a local report")
        expect(banner).to_contain_text("signed-in tabs")
        maybe_screenshot(page, tmp_path / "browser-approval.png", clip=banner.bounding_box())
        request_id = banner.get_attribute("data-request-id")
        with page.expect_response("**/api/workspace/computer-use-permission") as saved:
            banner.get_by_role("button", name="Allow for this chat").click()
        assert saved.value.ok
        assert saved.value.request.post_data_json["request_id"] == request_id
        assert approval.result(timeout=3).allowed
    expect(banner).to_be_hidden()
    revoke = page.get_by_role("button", name="Revoke browser access")
    expect(revoke).to_be_visible()
    revoke.click()
    expect(revoke).to_be_hidden()
    assert resolve_permission(workspace.root, project, "browser").scope == "ask"
    assert not messages


@pytest.mark.parametrize(
    "reason",
    ["Check the axis labels in the open results window.", "Inspect " + "x" * 460],
    ids=["standard", "long"],
)
def test_desktop_permission_banner_on_mobile(computer_site, page_expect, tmp_path, reason):
    workspace, origin = computer_site
    project = workspace.create({"name": "Desktop review"})["id"]
    record_pending_request(
        workspace.root,
        project,
        tier="desktop",
        action="desktop_snapshot",
        reason=reason,
    )
    page, expect = page_expect
    page.set_viewport_size({"width": 390, "height": 780})
    page.goto(f"{origin}/workspace#project={project}&view=interactive")
    banner = page.locator("#computer-use-banner")
    expect(banner).to_be_visible()
    expect(banner).to_contain_text("Desktop control")
    expect(banner).to_contain_text("windows-mcp")
    expect(banner.get_by_role("button", name="Deny")).to_be_in_viewport()
    maybe_screenshot(page, tmp_path / "desktop-approval.png", clip=banner.bounding_box())
    assert banner.evaluate("e => e.scrollWidth <= e.clientWidth")
    banner.get_by_role("button", name="Deny").click()
    expect(banner).to_be_hidden()
    expect(page.locator("#toast")).to_contain_text("Desktop control")
    assert resolve_permission(workspace.root, project, "desktop").scope == "session_denied"
    assert resolve_permission(workspace.root, project, "browser").scope == "ask"
    reset = page.get_by_role("button", name="Desktop access denied · Ask again")
    reset.click()
    expect(reset).to_be_hidden()
    assert resolve_permission(workspace.root, project, "desktop").scope == "ask"


def test_browser_type_submits_once_and_respects_prevent_default(
    page_expect, tmp_path: Path, monkeypatch
):
    page, expect = page_expect
    page.set_content("""
        <form><label>Query<input></label><button>Send</button></form>
        <output>0</output>
        <script>
        let submits = 0;
        document.querySelector('form').onsubmit = event => {
          event.preventDefault();
          document.querySelector('output').textContent = ++submits;
        };
        </script>
    """)
    # Use the shared browser's real page CDP session, without a remote debugging port.
    cdp = page.context.new_cdp_session(page)
    session = BrowserSession(tmp_path)
    monkeypatch.setattr(
        session, "_page_call", lambda method, params=None, **kw: cdp.send(method, params or {})
    )
    try:
        elements = session.snapshot()["elements"]
        field = next(e["ref"] for e in elements if e["role"] == "textbox")
        session.type_text("a single submit", ref=field, submit=True)
        expect(page.locator("input")).to_have_value("a single submit")
        assert page.locator("output").text_content() == "1"
        session.type_text("", ref=field)
        expect(page.locator("input")).to_have_value("")
        session.type_text("one", ref=field)
        session.type_text(" more", ref=field, clear=False)
        expect(page.locator("input")).to_have_value("one more")
        page.locator("input").evaluate("e => { e.onkeydown = event => event.preventDefault(); }")
        session.type_text("canceled", ref=field, submit=True)
        assert page.locator("output").text_content() == "1"
    finally:
        cdp.detach()


def test_browser_input_ignores_blocked_targets(page_expect, tmp_path, monkeypatch):
    from conjecture_solver.computer_use.cdp_client import CDPError

    page, expect = page_expect
    page.set_content("""
        <input id="other" value="unchanged"><input id="disabled" disabled>
        <button id="under">Under</button>
        <button id="over" style="position:absolute; inset:0">Over</button>
        <script>
        document.querySelector("#other").focus();
        document.querySelector("#over").onclick = () => document.title = 'wrong button';
        </script>
    """)
    cdp = page.context.new_cdp_session(page)
    session = BrowserSession(tmp_path)
    monkeypatch.setattr(
        session, "_page_call", lambda method, params=None, **kw: cdp.send(method, params or {})
    )
    try:
        with pytest.raises(CDPError, match="editable"):
            session.type_text("must not reach the other input", selector="#disabled")
        expect(page.locator("#other")).to_have_value("unchanged")
        with pytest.raises(CDPError, match="covered"):
            session.click(selector="#under")
        assert page.title() == ""
    finally:
        cdp.detach()


def test_read_only_controls_never_write_browser_state(tmp_path, page_expect, monkeypatch):
    monkeypatch.setattr(browser_launch, "_user_data_dirs_for_browsers", lambda *args: [])
    app = make_web_app(tmp_path, allow_mutations=False)
    page, expect = page_expect
    with serve_http(app) as origin:
        with page.expect_response("**/api/workspace/bootstrap") as bootstrap:
            page.goto(origin + "/workspace#settings")
        expect(page.locator("#setting-cu-browser-toggle")).to_be_disabled()
        expect(page.locator("#setting-cu-desktop-toggle")).to_be_disabled()
        assert not (app.workspace.root / "computer-use").exists()
        headers = {"X-Simjecture-Token": bootstrap.value.json()["control_token"]}
        for endpoint in ("computer-use-settings", "computer-use-permission", "computer-use-revoke"):
            result = page.request.post(
                f"{origin}/api/workspace/{endpoint}",
                headers=headers,
                data={"browser_policy": "allow_always"},
            )
            assert result.status == 403
    assert not (app.workspace.root / "computer-use-policy.json").exists()
