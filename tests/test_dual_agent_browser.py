"""Verify that local collaboration follows the conversation selected at send time."""

from tests._workspace_browser_helpers import _provider_server, provider, workspace_site

__all__ = ["_provider_server", "provider", "workspace_site"]


def test_dual_agent_picker_is_opt_in(workspace_site, page_expect):
    ws, base = workspace_site
    page, expect = page_expect
    first, second = [ws.create({"name": title}) for title in ("First chat", "Second chat")]
    requests = []

    def capture(route):
        requests.append(route.request.post_data_json)
        route.fulfill(json={"ok": True})

    page.route("**/api/workspace/message*", capture)
    page.goto(f"{base}/workspace#project={first['id']}")
    get = page.locator
    toggle = get("#conversation-dual-agent")
    first_text = get("#dual-preference-1")
    second_text = get("#dual-preference-2")

    def open_picker():
        expect(get("#conversation-model")).to_be_enabled()
        get("#conversation-agent-picker").click()
        expect(toggle).to_be_visible()

    def switch(chat):
        page.keyboard.press("Escape")
        page.get_by_role("button", name=chat["name"], exact=True).click()
        expect(get("#view-project")).to_have_attribute("aria-busy", "false")
        expect(get("#project-title")).to_have_text(chat["name"])
        open_picker()

    open_picker()
    expect(toggle).not_to_be_checked()
    toggle.check()
    get("#conversation-backend-2").select_option("builtin")
    get("#conversation-model-2").select_option("fixture-alternate")
    get("[data-dual-mode=pipeline]").press("Enter")
    expect(get("#dual-help-pipeline")).to_be_visible()
    page.set_viewport_size({"width": 320, "height": 760})
    expect(get(".dual-mode-card")).to_have_count(3)
    assert get(".dual-mode-card").evaluate_all(
        "cards => cards.every(c => c.clientWidth >= c.parentElement.clientWidth - 2"
        " && c.scrollWidth <= c.clientWidth)"
    )
    page.set_viewport_size({"width": 1440, "height": 1000})
    first_text.fill("List assumptions")
    second_text.fill("Compare\nalternatives")
    switch(second)
    expect(toggle).not_to_be_checked()
    switch(first)
    expect(second_text).to_have_value("Compare\nalternatives")
    get("#apply-bulk-model").click()
    expect(get("#toast")).to_contain_text("updated for all conversations")
    switch(second)
    expect(toggle).to_be_checked()
    expect(first_text).to_have_value("List assumptions")
    first_text.fill("")
    page.keyboard.press("Escape")
    get("#chat-input").fill("Check the estimates")
    with page.expect_response("**/api/workspace/message*"):
        get("#chat-input").press("Enter")
    assert requests[-1]["project"] == second["id"]
    dual = requests[-1]["dual_agent"]
    assert dual["mode"] == "pipeline"
    assert dual["agent2"]["model"] == "fixture-alternate"
    assert dual["preferences"] == {"2": "Compare\nalternatives"}
