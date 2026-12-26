"""Intermittent connectivity and process replacement during local updates."""

import pytest

from tests._workspace_browser_helpers import _provider_server, provider, workspace_site

__all__ = ["_provider_server", "provider", "workspace_site"]


@pytest.fixture
def updating(workspace_site, page_expect):
    _, base = workspace_site
    page, expect = page_expect
    page.clock.install()
    latest = dict(current_version="0.9.5", latest_version="0.9.6", update_available=True)
    page.route("**/api/workspace/update-check*", lambda r: r.fulfill(json=latest))
    running = dict(state="running", target_version="0.9.6")
    page.route("**/api/workspace/update-apply", lambda r: r.fulfill(json=running))
    page.goto(base + "/workspace#settings")
    button = page.locator("#settings-apply-update")
    expect(button).to_be_visible()
    return page, expect, button


def test_update_recovers_status_after_dropped_poll(updating):
    page, expect, button = updating
    failed = {"state": "failed", "error": "Installer exited early"}
    page.route("**/api/workspace/update-status", lambda r: r.fulfill(json=failed))
    page.route("**/api/workspace/update-status", lambda r: r.abort(), times=1)
    button.click()
    expect(page.locator("#update-result")).to_contain_text("installing")
    expect(button).to_be_disabled()
    expect(page.locator("#apply-update")).to_be_disabled()
    with page.expect_event(
        "requestfailed", predicate=lambda r: r.url.endswith("/update-status"), timeout=4000
    ):
        page.clock.fast_forward(1000)
    expect(button).to_be_disabled()
    page.clock.fast_forward(2200)
    expect(page.locator("#update-result")).to_contain_text("Installer exited early")
    expect(button).to_be_enabled()


def test_update_detects_new_server_between_polls(updating):
    page, expect, button = updating
    page.route("**/api/workspace/update-status", lambda r: r.fulfill(json={"state": "idle"}))
    page.route(
        "**/api/workspace/bootstrap", lambda r: r.fulfill(json={"control_token": "new"}), times=1
    )
    button.click()
    expect(page.locator("#update-result")).to_contain_text("installing")
    with page.expect_event("load", timeout=5000):
        page.clock.fast_forward(1100)
    expect(page.locator("#view-settings")).to_be_visible()


def test_restart_timeout_leaves_an_actionable_status(updating):
    page, expect, button = updating
    page.route("**/api/workspace/update-status", lambda r: r.fulfill(json={"state": "restarting"}))
    button.click()
    expect(page.locator("#update-result")).to_contain_text("installing")
    with page.expect_response("**/api/workspace/bootstrap", timeout=4000) as response:
        page.clock.fast_forward(1200)
    response.value.finished()
    expect(page.locator("#update-result")).to_contain_text("Restarting")
    page.clock.fast_forward(60000)
    expect(page.locator("#update-result")).to_contain_text("Reload this page")
    expect(button).to_be_hidden()
