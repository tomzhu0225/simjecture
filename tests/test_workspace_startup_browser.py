"""First-paint layout must not depend on JavaScript or session network latency."""

import pytest

from tests.conftest import make_web_app, serve_asgi, serve_http


@pytest.fixture(scope="module", params=["local", "hosted"])
def startup_workspace(request, tmp_path_factory):
    root = tmp_path_factory.mktemp(f"startup-{request.param}")
    if request.param == "local":
        app = make_web_app(root)
        with serve_http(app) as origin:
            yield origin, False
    else:
        from tests.test_public_workspace import app as public_app

        app = public_app.__wrapped__(root)
        with serve_asgi(
            app,
            before_start=lambda origin: (root / "settings.json").write_text(
                '{"public_origin":"' + origin + '"}'
            ),
        ) as origin:
            yield origin, True


@pytest.mark.parametrize("width", [1440, 390])
def test_first_paint_and_slow_bootstrap_keep_the_same_layout(
    startup_workspace, width, chromium_browser
):
    from playwright.sync_api import expect

    origin, hosted = startup_workspace
    context = chromium_browser.new_context(
        viewport={"width": width, "height": 1000}, reduced_motion="reduce"
    )
    try:
        page = context.new_page()
        errors, scripts, bootstraps = [], [], []
        page.on("pageerror", lambda error: errors.append(str(error)))
        # Hold the application script, then its bootstrap. These are distinct
        # first-paint states: neither may show the former local-only interface.
        page.route("**/assets/workspace.js", lambda route: scripts.append(route))
        page.route("**/api/workspace/bootstrap", lambda route: bootstraps.append(route))
        page.goto(origin + "/workspace", wait_until="commit")
        # Visibility probes can inspect the parsed DOM while render-blocking
        # CSS is still in flight. Test the first renderable layout, with the
        # unrelated entrance animation disabled for geometry comparisons.
        page.wait_for_function(
            """() => ['account-rail.css', 'workspace-composer.css', 'interface.css'].every(
                name => [...document.styleSheets].some(sheet => sheet.href?.endsWith('/' + name))
            )"""
        )
        rail = page.locator(".account-rail")
        composer = page.locator("#quick-start")
        expect(rail).to_be_visible()
        expect(page.locator("#first-request")).to_be_visible()
        expect(page.locator("#home-agent-picker")).to_be_visible()
        expect(page.locator("#account-button")).to_be_disabled()
        assert composer.evaluate("e => getComputedStyle(e).display") == "grid"
        assert composer.bounding_box()["height"] < 70
        assert page.locator("#first-request").bounding_box()["height"] < 30
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        if hosted:
            expect(page.locator("#connection-button")).to_be_hidden()
            expect(page.locator('[data-view="machines"]')).to_be_hidden()
        else:
            expect(page.locator("#connection-button")).to_be_visible()
        initial = composer.bounding_box()
        assert len(scripts) == 1
        with page.expect_request("**/api/workspace/bootstrap"):
            scripts.pop().continue_()
        # This attribute is set when the deferred composer script mounts.
        expect(page.locator("#home-agent-picker")).to_have_attribute(
            "aria-controls", "home-agent-popup"
        )
        assert len(bootstraps) == 1
        assert composer.bounding_box() == pytest.approx(initial, abs=0.1)
        expect(page.locator("#account-button")).to_be_disabled()
        bootstraps.pop().continue_()
        # New guests create a session and repeat bootstrap after the first 401.
        page.unroute("**/api/workspace/bootstrap")
        expect(page.locator("#account-button")).to_be_enabled()
        expect(rail).to_have_count(1)
        expect(page.locator("#home-agent-picker")).to_have_count(1)
        assert composer.bounding_box() == pytest.approx(initial, abs=0.1)
        page.locator("#account-button").click()
        expect(page.locator("#hosting-account")).to_be_visible()
        page.keyboard.press("Escape")
        expect(page.locator("#hosting-account")).to_be_hidden()
        assert errors == []
    finally:
        context.close()
