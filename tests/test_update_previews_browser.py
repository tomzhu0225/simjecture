"""Optional experimental updates in the local workspace."""

import pytest

from tests._workspace_browser_helpers import _provider_server, provider, workspace_site
from tests.conftest import make_web_app, maybe_screenshot, serve_http

__all__ = ["_provider_server", "provider", "workspace_site"]


RELEASES = "https://github.com/tomzhu0225/simjecture/releases/tag/v"


@pytest.fixture
def releases(page_expect):
    """Serve release metadata and record install requests without running an installer."""
    page, _ = page_expect
    stable = dict(
        current_version="0.9.5",
        latest_version="0.9.5",
        update_available=False,
        status="up_to_date",
        release_url=RELEASES + "0.9.5",
    )
    offer = dict(status="update_available", version="0.9.6rc1", release_url=RELEASES + "0.9.6rc1")
    checks, installs = [], []

    def check(route):
        checks.append(route.request.url)
        include = "include_preview=1" in checks[-1]
        route.fulfill(json=dict(stable, preview=offer) if include else stable)

    def apply(route):
        payload = route.request.post_data_json
        installs.append(payload)
        version = payload.get("confirm_version", stable["latest_version"])
        route.fulfill(json={"state": "succeeded", "target_version": version})

    page.route("**/api/workspace/update-check*", check)
    page.route("**/api/workspace/update-apply", apply)
    return stable, offer, checks, installs


def test_experimental_updates_require_a_separate_confirmation(
    workspace_site, page_expect, releases, tmp_path
):
    _, base = workspace_site
    page, expect = page_expect
    _, offer, checks, installs = releases
    page.goto(base + "/workspace#settings")
    switch = page.get_by_role("switch", name="Show experimental releases")
    expect(page.locator("#update-result")).to_contain_text("Up to date")
    expect(switch).not_to_be_checked()
    expect(page.locator("#update-notice")).to_be_hidden()
    assert all("include_preview" not in url for url in checks)
    switch.check()
    expect(page.locator("#preview-offer")).to_contain_text("Experimental")
    expect(page.locator("#preview-release-link")).to_have_attribute("href", offer["release_url"])
    expect(page.locator("#settings-apply-update")).to_be_hidden()
    expect(page.locator("#update-notice-title")).to_contain_text("Experimental v0.9.6rc1")
    expect(page.locator("#apply-update")).to_have_text("Review")
    page.locator("#settings-environment").scroll_into_view_if_needed()
    # Restrict guide captures to the controls, excluding the machine and agent details.
    top = page.locator("#settings-version-row").bounding_box()
    bottom = page.locator("#preview-offer").bounding_box()
    maybe_screenshot(
        page,
        tmp_path / "preview-settings.png",
        animations="disabled",
        clip={
            "x": top["x"] - 12,
            "y": top["y"],
            "width": top["width"] + 24,
            "height": bottom["y"] + bottom["height"] - top["y"] + 12,
        },
    )
    page.locator("#apply-update").click()
    dialog = page.get_by_role("dialog", name="Install experimental v0.9.6rc1?")
    expect(dialog).to_be_visible()
    expect(dialog).to_contain_text("v0.9.5")
    expect(dialog).to_contain_text("back up")
    expect(page.locator("#cancel-preview-update")).to_be_focused()
    maybe_screenshot(page, tmp_path / "preview-confirm.png")
    page.keyboard.press("Enter")
    expect(dialog).to_be_hidden()
    assert installs == []
    page.reload()
    expect(switch).to_be_checked()
    page.locator("#review-preview").click()
    expect(dialog).to_be_visible()
    page.keyboard.press("Escape")
    expect(dialog).to_be_hidden()
    assert installs == []
    page.locator("#review-preview").click()
    dialog.get_by_role("button", name="Install v0.9.6rc1").click()
    expect(page.locator("#update-result")).to_contain_text("Updated to v0.9.6rc1")
    expect(page.locator("#review-preview")).to_be_hidden()
    assert installs == [{"channel": "preview", "confirm_version": "0.9.6rc1"}]


def test_stable_update_has_priority_and_uses_its_own_action(
    workspace_site, page_expect, releases, tmp_path
):
    _, base = workspace_site
    page, expect = page_expect
    stable, offer, _, installs = releases
    stable.update(current_version="0.9.4", update_available=True, status="update_available")
    offer["release_url"] = RELEASES + "0.9.6rc2"
    page.goto(base + "/workspace#settings")
    page.locator("#show-preview-updates").check()
    expect(page.locator("#review-preview")).to_be_visible()
    expect(page.locator("#preview-release-link")).to_be_hidden()
    expect(page.locator("#settings-apply-update")).to_contain_text("stable v0.9.5")
    expect(page.locator("#update-notice-title")).to_contain_text("v0.9.5 available")
    expect(page.locator("#update-release-link")).to_have_attribute("href", stable["release_url"])
    page.locator("#settings-environment").scroll_into_view_if_needed()
    maybe_screenshot(page, tmp_path / "both-offers.png")
    page.locator("#settings-apply-update").click()
    expect(page.locator("#update-result")).to_contain_text("Updated to v0.9.5")
    assert installs == [{}]


def test_preview_opt_out_and_stable_successor(workspace_site, page_expect, releases):
    _, base = workspace_site
    page, expect = page_expect
    stable, offer, checks, installs = releases
    page.goto(base + "/workspace#settings")
    switch = page.locator("#show-preview-updates")
    switch.check()
    expect(page.locator("#preview-offer")).to_be_visible()
    switch.uncheck()
    expect(page.locator("#preview-offer")).to_be_hidden()
    expect(page.locator("#update-notice")).to_be_hidden()
    stable.update(current_version=offer["version"])
    page.reload()
    expect(switch).not_to_be_checked()
    expect(page.locator("#version-card")).to_contain_text("Experimental")
    expect(page.locator("#update-result")).to_contain_text("latest stable release is v0.9.5")
    expect(page.locator("#settings-apply-update")).to_be_hidden()
    assert "include_preview" not in checks[-1]
    stable.update(
        latest_version="0.9.6",
        update_available=True,
        status="update_available",
        release_url=RELEASES + "0.9.6",
    )
    page.locator("#check-update").click()
    expect(page.locator("#update-notice-title")).to_contain_text("v0.9.6 available")
    expect(page.locator("#settings-apply-update")).to_be_enabled()
    assert not installs


def test_preview_unavailable_and_mobile_localization(
    workspace_site, page_expect, releases, tmp_path
):
    _, base = workspace_site
    page, expect = page_expect
    _, offer, _, installs = releases
    offer.update(status="preparing")
    page.goto(base + "/workspace#settings")
    page.locator("#show-preview-updates").check()
    expect(page.locator("#preview-result")).to_contain_text("being prepared")
    expect(page.locator("#review-preview")).to_be_hidden()
    offer.update(status="unavailable")
    page.locator("#check-update").click()
    expect(page.locator("#preview-result")).to_contain_text("Could not check")
    expect(page.locator("#update-result")).to_contain_text("Up to date")
    offer.update(status="no_preview")
    page.locator("#check-update").click()
    expect(page.locator("#preview-result")).to_contain_text("No newer release")
    offer.update(status="update_available")
    page.locator("#check-update").click()
    expect(page.locator("#review-preview")).to_be_visible()
    page.locator("#language-select").select_option("zh-CN")
    expect(page.get_by_role("switch", name="显示实验版更新")).to_be_checked()
    page.set_viewport_size({"width": 375, "height": 720})
    page.emulate_media(color_scheme="dark")
    page.locator("#preview-offer").scroll_into_view_if_needed()
    maybe_screenshot(page, tmp_path / "preview-narrow.png")
    page.locator("#review-preview").click()
    dialog = page.get_by_role("dialog", name="安装实验版 v0.9.6rc1？")
    expect(dialog).to_be_visible()
    expect(dialog).to_contain_text("备份重要项目")
    expect(page.locator("#confirm-preview-update")).to_be_in_viewport()
    assert dialog.evaluate("el => el.scrollWidth <= el.clientWidth")
    maybe_screenshot(page, tmp_path / "preview-zh.png", animations="disabled")
    page.locator("#cancel-preview-update").click()
    assert not installs


def test_read_only_cannot_install_even_with_saved_preference(page_expect, releases, tmp_path):
    app = make_web_app(tmp_path, allow_mutations=False)
    page, expect = page_expect
    _, _, _, installs = releases
    page.add_init_script("localStorage.setItem('simjecture-show-preview-updates', '1')")
    try:
        with serve_http(app) as base:
            page.goto(base + "/workspace#settings")
            expect(page.locator("#preview-offer")).to_be_visible()
            expect(page.locator("#show-preview-updates")).to_be_disabled()
            expect(page.locator("#apply-update")).to_be_hidden()
            expect(page.locator("#review-preview")).to_be_hidden()
            assert not installs
    finally:
        app.close()


def test_other_tab_opt_out_closes_open_confirmation(workspace_site, page_expect, releases):
    _, base = workspace_site
    page, expect = page_expect
    _, _, _, installs = releases
    page.goto(base + "/workspace#settings")
    switch = page.locator("#show-preview-updates")
    switch.check()
    page.locator("#review-preview").click()
    dialog = page.locator("#preview-update-dialog")
    expect(dialog).to_be_visible()
    other = page.context.new_page()
    try:
        other.goto(base + "/workspace#settings")
        other_toggle = other.locator("#show-preview-updates")
        expect(other_toggle).to_be_checked()
        other_toggle.uncheck()
        expect(dialog).to_be_hidden()
        expect(switch).not_to_be_checked()
        expect(page.locator("#preview-offer")).to_be_hidden()
        expect(page.locator("#update-notice")).to_be_hidden()
        assert not installs
    finally:
        other.close()


def test_opt_out_ignores_late_preview_response(workspace_site, page_expect, releases):
    _, base = workspace_site
    page, expect = page_expect
    stable, offer, _, installs = releases
    page.goto(base + "/workspace#settings")
    expect(page.locator("#update-result")).to_contain_text("Up to date")
    delayed = []
    page.route("**/api/workspace/update-check*include_preview=1*", lambda r: delayed.append(r))
    switch = page.locator("#show-preview-updates")
    with page.expect_request("**/api/workspace/update-check*include_preview=1*"):
        switch.check()
    expect(page.locator("#update-result")).to_contain_text("Checking")
    stable.update(latest_version="0.9.6", update_available=True, status="update_available")
    switch.uncheck()
    expect(page.locator("#update-notice-title")).to_contain_text("v0.9.6 available")
    with page.expect_response("**/api/workspace/update-check*include_preview=1*") as response:
        delayed[0].fulfill(
            json=dict(stable, preview=offer, latest_version="0.9.5", update_available=False)
        )
    response.value.finished()
    expect(page.locator("#preview-offer")).to_be_hidden()
    expect(page.locator("#update-notice-title")).to_contain_text("v0.9.6 available")
    assert not installs


def test_failed_preview_requires_fresh_confirmation(workspace_site, page_expect, releases):
    _, base = workspace_site
    page, expect = page_expect
    _, offer, _, installs = releases
    page.goto(base + "/workspace#settings")
    page.locator("#show-preview-updates").check()
    page.locator("#review-preview").click()
    failed = dict(state="failed", target_version="0.9.6rc1", error="Release changed. Check again.")
    page.route("**/api/workspace/update-apply", lambda r: r.fulfill(json=failed), times=1)
    page.locator("#confirm-preview-update").click()
    expect(page.locator("#update-result")).to_contain_text("Release changed")
    expect(page.locator("#settings-apply-update")).to_be_hidden()
    offer.update(version="0.9.6rc2", release_url=RELEASES + "0.9.6rc2")
    page.locator("#check-update").click()
    expect(page.locator("#preview-version")).to_have_text("v0.9.6rc2")
    page.locator("#apply-update").click()
    expect(page.locator("#preview-update-title")).to_contain_text("0.9.6rc2")
    assert not installs
    page.locator("#confirm-preview-update").click()
    expect(page.locator("#update-result")).to_contain_text("Updated to v0.9.6rc2")
    assert installs == [{"channel": "preview", "confirm_version": "0.9.6rc2"}]
