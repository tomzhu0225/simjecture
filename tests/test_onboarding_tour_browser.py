"""First-visit guided tour and the one-time Autonomous study explainer."""

import pytest

from conjecture_solver.web.application import SimjectureWebApplication
from tests.conftest import serve_http
from tests.test_workspace_startup_browser import startup_workspace as startup_workspace


@pytest.mark.parametrize("delayed_path", ["/assets/workspace-tour.js", "/api/workspace/bootstrap"])
def test_first_visit_tour_waits_for_delayed_loading(
    startup_workspace, delayed_path, chromium_browser
):
    from playwright.sync_api import expect

    origin, _ = startup_workspace
    context = chromium_browser.new_context(viewport={"width": 1366, "height": 768})
    pending, errors = [], []
    context.on("page", lambda p: p.on("pageerror", lambda error: errors.append(str(error))))
    page = context.new_page()
    try:
        # Exercise automatic first-visit behavior, without the ?tour override.
        page.add_init_script("Object.defineProperty(navigator, 'webdriver', {get: () => false})")
        route_pattern = "**" + delayed_path + "*"
        page.route(route_pattern, lambda route: pending.append(route))
        with page.expect_request(lambda req: delayed_path in req.url):
            page.goto(origin + "/workspace", wait_until="commit")
        expect(page.locator("#quick-start")).to_be_visible()
        # Let other startup requests finish while this response is held back.
        if delayed_path == "/assets/workspace-tour.js":
            page.wait_for_function(
                """() => document.readyState !== 'loading'
                && performance.getEntriesByType('resource').some(
                    r => new URL(r.name).pathname === '/assets/workspace.js' && r.responseEnd > 0
                )"""
            )
        else:
            page.wait_for_function(
                "() => typeof window.WorkspaceTour === 'object'"
                " && document.readyState === 'complete'"
            )
        page.evaluate(
            "() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))"
        )
        assert len(pending) == 1
        expect(page.locator(".tour-card")).to_have_count(0)
        pending.pop().continue_()
        page.unroute(route_pattern)
        expect(page.get_by_role("dialog", name="Ask your agent anything")).to_be_visible()
        page.locator(".tour-skip").click()
        page.reload(wait_until="domcontentloaded")
        expect(page.locator("#account-button")).to_be_enabled()
        expect(page.locator(".tour-card")).to_have_count(0)
        assert not errors
    finally:
        while pending:
            pending.pop().abort()
        context.close()


def test_tour_replays_from_menu_and_explainer_shows_once(tmp_path, chromium_browser):
    from playwright.sync_api import expect

    app = SimjectureWebApplication(runs_root=tmp_path, scan_roots=(tmp_path,))
    conversation = app.workspace.create({"name": "Tour conversation"})
    with serve_http(app) as base:
        context = chromium_browser.new_context(viewport={"width": 1366, "height": 768})
        errors: list[str] = []
        context.on("page", lambda p: p.on("pageerror", lambda error: errors.append(str(error))))
        page = context.new_page()
        try:
            # Automated browsers are not interrupted unless the tour is requested.
            with page.expect_response(lambda r: "/api/workspace/machines" in r.url and r.ok):
                page.goto(base + "/workspace", wait_until="domcontentloaded")
            expect(page.locator("#quick-start")).to_be_visible()
            expect(page.locator("#account-button")).to_be_enabled()
            expect(page.locator(".tour-card")).to_have_count(0)

            page.goto(base + "/workspace?tour", wait_until="domcontentloaded")
            card = page.get_by_role("dialog", name="Ask your agent anything")
            expect(card).to_be_visible()
            expect(card).to_be_focused()
            expect(card).to_contain_text("Choose which agent and model")
            resources = page.locator(".workspace-resources")
            assert resources.evaluate("e => e.open") is False  # 768 px starts collapsed
            titles = []
            while True:
                titles.append(page.locator("#tour-title").inner_text())
                if titles[-1] == "Bring your own references":
                    expect(page.locator(".tour-card")).to_contain_text("Connect folders")
                box = page.locator(".tour-card").bounding_box()
                assert box["x"] >= 0 and box["y"] >= 0
                assert box["x"] + box["width"] <= 1366 and box["y"] + box["height"] <= 768
                if page.locator(".tour-next").inner_text() == "Done":
                    expect(page.locator(".tour-card")).to_contain_text("Install solvers")
                    expect(
                        page.get_by_role("button", name="Research tools", exact=True)
                    ).to_be_visible()
                    break
                page.keyboard.press("ArrowRight")
            assert titles[2] == "Two ways to work" and len(titles) == 5
            page.locator(".tour-next").click()
            expect(page.locator(".tour-card")).to_have_count(0)
            # The tour restores the reader's collapsed Resources group and remembers it ran.
            assert resources.evaluate("e => e.open") is False
            assert page.evaluate("localStorage.getItem('simjecture-tour-seen')") == "true"

            # Replay from the workspace menu; Escape also works outside the card.
            page.goto(base + "/workspace", wait_until="domcontentloaded")
            page.locator("#account-button").click()
            page.get_by_role("button", name="Take the tour", exact=True).click()
            expect(page.locator(".tour-card")).to_be_visible()
            page.locator("#first-request").focus()
            page.keyboard.press("ArrowRight")
            expect(page.locator("#tour-title")).to_have_text("Ask your agent anything")
            page.keyboard.press("Escape")
            expect(page.locator(".tour-card")).to_have_count(0)
            expect(page.locator("#first-request")).to_be_focused()

            # Navigating through the highlighted tools link ends the tour and
            # restores Resources instead of leaving a card over the next page.
            page.locator("#account-button").click()
            page.get_by_role("button", name="Take the tour", exact=True).click()
            while page.locator(".tour-next").inner_text() != "Done":
                page.keyboard.press("ArrowRight")
            page.get_by_role("button", name="Research tools", exact=True).click()
            expect(page.locator("#view-tools")).to_be_visible()
            expect(page.locator(".tour-card")).to_have_count(0)
            expect(page.locator(".tour-ring")).to_have_count(0)
            assert resources.evaluate("e => e.open") is False

            # The Autonomous study explainer appears once, until dismissed.
            page.get_by_role("button", name="Tour conversation", exact=True).click()
            page.get_by_role("button", name="Autonomous study", exact=True).click()
            explainer = page.locator("#study-explainer")
            expect(explainer).to_be_visible()
            expect(explainer).to_contain_text("Review the brief")
            page.get_by_role("button", name="Got it", exact=True).click()
            expect(explainer).to_be_hidden()
            page.reload(wait_until="domcontentloaded")
            page.get_by_role("button", name="Tour conversation", exact=True).click()
            page.get_by_role("button", name="Autonomous study", exact=True).click()
            expect(page.locator("#autonomous-panel")).to_be_visible()
            expect(explainer).to_be_hidden()
            assert conversation["id"]
            assert not errors
        finally:
            context.close()
