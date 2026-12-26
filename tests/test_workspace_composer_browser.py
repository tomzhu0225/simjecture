"""Interactions spanning navigation, composer drafts, and multi-file uploads."""

from tests._workspace_browser_helpers import _provider_server, provider, workspace_site

__all__ = ["_provider_server", "provider", "workspace_site"]


def test_delayed_or_failed_switch_never_targets_last_project(workspace_site, page_expect):
    ws, base = workspace_site
    page, expect = page_expect
    first, second = [ws.create({"name": title})["id"] for title in ("First", "Second")]
    opening = []
    initial = f"**/api/workspace/project?id={first}"
    page.route(initial, lambda route: opening.append(route), times=1)
    with page.expect_request(initial, timeout=5000):
        page.goto(f"{base}/workspace#project={first}")
    composer = page.locator("#chat-input")
    expect(composer).to_be_disabled()
    opening[0].continue_()
    composer.fill("Only for First")
    expect(composer).to_have_value("Only for First")
    target = page.get_by_role("button", name="Second", exact=True)
    pending = []
    endpoint = f"**/api/workspace/project?id={second}"
    page.route(endpoint, lambda route: pending.append(route), times=1)
    with page.expect_request(endpoint, timeout=4000):
        target.click()
    view = page.locator("#view-project")
    expect(view).to_have_attribute("inert", "")
    expect(page.locator("#project-title")).to_have_text("Second")
    page.locator("#chat-form").evaluate("(form) => form.requestSubmit()")
    pending[0].abort()
    expect(page.locator("#toast.error")).to_be_visible()
    expect(page.locator("#project-title")).to_have_text("First")
    expect(view).to_have_attribute("aria-busy", "false")
    expect(composer).to_have_value("Only for First")
    assert first in page.url and not ws.project(first)["messages"]

    target.click()
    expect(view).to_have_attribute("aria-busy", "false")
    expect(page.locator("#project-title")).to_have_text("Second")
    expect(composer).to_have_value("")
    composer.fill("Only for Second")
    page.get_by_role("button", name="First", exact=True).click()
    expect(composer).to_have_value("Only for First")
    target.click()
    expect(composer).to_have_value("Only for Second")


def test_failed_attachment_blocks_send_and_retries_only_that_file(workspace_site, page_expect):
    ws, base = workspace_site
    page, expect = page_expect
    page.goto(base + "/workspace")
    expect(page.locator("#home-model")).to_have_value("fixture-model")
    prompt = "Grill me to prepare with both measurements"
    page.locator("#first-request").fill(prompt)
    for value in (b"first", b"second"):
        page.locator("#home-file-input").set_input_files(
            [{"name": "data.csv", "mimeType": "text/csv", "buffer": value}]
        )
    expect(page.locator("#home-attachments .composer-attachment-chip")).to_have_count(2)
    expect(page.locator("#home-attachments")).to_contain_text("data-2.csv")
    page.route("**/api/workspace/upload", lambda route: route.abort(), times=1)
    page.locator("#quick-start button[type=submit]").click()
    failures = page.locator("#chat-upload-errors")
    expect(failures).to_contain_text("data.csv")
    expect(page.locator("#chat-input")).to_have_value(prompt)
    page.locator("#chat-input").press("Enter")
    expect(page.locator("#toast.error")).to_contain_text("Retry or remove")
    pid = ws.projects()[0]["id"]
    assert not ws.project(pid)["messages"]
    files = ws.directory(pid) / "files"
    assert (files / "data-2.csv").read_bytes() == b"second"
    with page.expect_response("**/api/workspace/upload", timeout=4000) as upload:
        failures.get_by_role("button", name="Retry upload").click()
    assert upload.value.ok
    expect(failures).to_be_hidden()
    assert (files / "data.csv").read_bytes() == b"first"
    assert not ws.project(pid)["messages"]
    page.locator("#send-message").click()
    expect(page.locator("#messages")).to_contain_text("What question should we test", timeout=8500)
    assert len(ws.projects()) == 1
