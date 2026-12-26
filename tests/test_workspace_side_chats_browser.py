"""Side chats must isolate their approvals, drafts and requests."""

from concurrent.futures import ThreadPoolExecutor

from conjecture_solver.btw_chat import create_btw_side_chat
from conjecture_solver.computer_use.permissions import (
    clear_pending_request,
    record_pending_request,
    require_permission,
    resolve_permission,
)
from tests._workspace_browser_helpers import _provider_server, provider, workspace_site

__all__ = ["_provider_server", "provider", "workspace_site"]


def test_side_chat_approval_resumes_only_the_waiting_child(workspace_site, page_expect):
    ws, base = workspace_site
    page, expect = page_expect
    parent = ws.create({"name": "Main"})["id"]
    child = create_btw_side_chat(ws, parent, title="Discuss chart", auto_send=False)["project_id"]
    pending = record_pending_request(
        ws.root, child, tier="browser", action="browser_tabs", wait_seconds=12
    )
    with ThreadPoolExecutor(max_workers=1) as worker:
        result = worker.submit(
            require_permission,
            ws.root,
            child,
            tier="browser",
            action="browser_tabs",
            wait_seconds=10,
        )
        try:
            page.goto(f"{base}/workspace#project={parent}")
            page.locator("#side-chat-tab").click()
            banner = page.locator("#btw-computer-use-banner")
            expect(banner).to_be_visible()
            expect(page.locator("#computer-use-banner")).to_be_hidden()
            with page.expect_response("**/computer-use-permission", timeout=4000) as response:
                banner.get_by_role("button", name="Allow for this chat").click()
            assert response.value.request.post_data_json["project"] == child
            assert response.value.request.post_data_json["request_id"] == pending["id"]
            assert result.result(timeout=3).allowed
            expect(banner).to_be_hidden()
            expect(page.locator("#btw-computer-use-access button")).to_be_visible()
            assert not resolve_permission(ws.root, parent, "browser").allowed
            assert not ws.project(child)["messages"]
        finally:
            clear_pending_request(ws.root, child)


def test_side_draft_is_scoped_to_its_tab(workspace_site, page_expect):
    ws, base = workspace_site
    page, expect = page_expect
    parent = ws.create({"name": "Main"})["id"]
    for name in ("Alpha", "Beta"):
        create_btw_side_chat(ws, parent, title=name, auto_send=False)
    page.goto(f"{base}/workspace#project={parent}")
    page.locator("#side-chat-tab").click()
    field = page.locator("#btw-input")
    expect(page.locator(".btw-tab-btn[aria-selected=true]")).to_contain_text("Beta")
    field.fill("Beta draft")
    page.locator(".btw-tab-btn").filter(has_text="Alpha").click()
    expect(field).to_have_value("")
    field.fill("Alpha draft")
    page.locator(".btw-tab-btn").filter(has_text="Beta").click()
    expect(field).to_have_value("Beta draft")


def test_btw_failed_request_and_blank_creation(workspace_site, page_expect):
    ws, base = workspace_site
    page, expect = page_expect
    pid = ws.create({"name": "Main"})["id"]
    page.goto(f"{base}/workspace#project={pid}")
    expect(page.locator("#conversation-model")).to_have_value("fixture-model")
    page.route("**/btw/create", lambda r: r.abort(), times=1)
    main = page.locator("#chat-input")
    main.fill("/btw compare these results")
    with page.expect_request("**/btw/create", timeout=4000):
        main.press("Enter")
    expect(page.locator("#toast.error")).to_be_visible()
    expect(main).to_have_value("/btw compare these results")
    main.fill("/btw")
    main.press("Enter")
    expect(main).to_have_value("")
    page.locator("#btw-input").fill("Grill me to prepare this study")
    send = page.locator("#btw-send-btn")
    expect(send).to_be_enabled()
    send.click()
    expect(page.locator(".btw-messages")).to_contain_text(
        "What question should we test", timeout=8500
    )
    assert not ws.project(pid)["messages"]


def test_denied_chat_can_explicitly_restore_global_access(workspace_site, page_expect):
    ws, base = workspace_site
    page, expect = page_expect
    pid = ws.create({"name": "Local policy"})["id"]
    ws.set_computer_use_permission(pid, {"tier": "browser", "decision": "deny"})
    ws.save_computer_use_settings({"browser_policy": "allow_always"})
    page.goto(f"{base}/workspace#project={pid}")
    reset = page.locator("#computer-use-access button")
    expect(reset).to_contain_text("Allow using global settings")
    assert not resolve_permission(ws.root, pid, "browser").allowed
    reset.click()
    expect(reset).to_have_count(0)
    assert resolve_permission(ws.root, pid, "browser").scope == "always"
