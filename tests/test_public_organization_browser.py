"""Hosted member navigation, project creation and cited conversation retrieval."""

import json
import time
from pathlib import Path

import pytest

from conjecture_solver.public.server import COOKIE, create_app
from tests.conftest import maybe_screenshot, serve_asgi

_AVATAR_PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x06\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\rIDATx\x9cc`\x00\x01"
    b"\x00\x00\x05\x00\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82"
)


@pytest.mark.parametrize("width", [1440, 390])
def test_member_workspaces_projects_and_knowledge_in_browser(tmp_path, width, chromium_browser):
    from playwright.sync_api import expect

    (tmp_path / "provider.json").write_text(
        json.dumps(
            {
                "public_enabled": True,
                "api_key": "fixture",
                "model": "fixture-model",
                "base_url": "https://fixture.invalid",
            }
        )
    )
    app = create_app(tmp_path, dispatch=False, secure_cookies=False)
    store = app.state.store
    _, visitor = store.create_visitor("member-browser")
    token, owner = store.authorize_identity(visitor["id"], 123, "researcher", "Researcher")
    conversation = store.create_project(owner["id"], "Earlier diffusion discussion")
    job = store.enqueue(
        owner["id"],
        "interactive",
        "What baseline should we use?",
        project=conversation["id"],
    )
    store.claim()
    store.update(job["id"], status="completed", finished=time.time())
    store.finish_project_job(job, "Amber resonance is the saved baseline from this discussion.")
    errors = []
    with serve_asgi(
        app,
        before_start=lambda origin: (tmp_path / "settings.json").write_text(
            json.dumps({"public_origin": origin})
        ),
    ) as origin:
        context = chromium_browser.new_context(
            viewport={"width": width, "height": 1000 if width > 400 else 844},
        )
        try:
            context.add_cookies([{"name": COOKIE, "value": token, "url": origin}])
            page = context.new_page()
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.route(
                "**/api/auth/avatar*",
                lambda route: route.fulfill(
                    status=200, content_type="image/png", body=_AVATAR_PNG
                ),
            )
            page.goto(origin + "/workspace?tour")
            expect(page.locator("#account-button")).to_be_enabled()
            tour = page.get_by_role("dialog", name="Ask your agent anything")
            expect(tour).to_be_visible()
            expect(tour).to_contain_text("provided for this workspace")
            page.keyboard.press("ArrowRight")
            expect(page.locator("#tour-title")).to_have_text("Reuse earlier conversations")
            expect(page.locator("#tour-body")).to_contain_text("Search completed replies")
            while page.locator(".tour-next").inner_text() != "Done":
                page.keyboard.press("ArrowRight")
            if width > 400:
                expect(page.locator("#tour-title")).to_have_text(
                    "Explore the available research tools"
                )
                expect(page.locator("#tour-body")).to_contain_text(
                    "Your administrator manages installation"
                )
            page.locator(".tour-next").click()
            expect(page.locator(".tour-card")).to_have_count(0)
            if not page.locator("#workspace-switcher").is_visible():
                page.locator("#left-sidebar-toggle").click()
            page.locator("#knowledge-nav").click()
            expect(page.locator("#view-knowledge")).to_be_visible()
            expect(page.locator("#knowledge-connect")).to_be_hidden()
            expect(page.locator('[data-knowledge-tab="access"]')).to_be_hidden()
            page.locator("#knowledge-query").fill("Amber")
            page.locator("#knowledge-search-form").evaluate("(form) => form.requestSubmit()")
            page.locator(".knowledge-result").first.click()
            expect(page.locator(".knowledge-preview-body")).to_contain_text("Amber resonance")
            screenshots = Path("artifacts/release-0.6.3")
            maybe_screenshot(page, screenshots / f"hosted-knowledge-{width}.png", full_page=True)
            # Attach the exact indexed passage to a fresh conversation without running a model.
            page.locator("#knowledge-preview").get_by_role(
                "button", name="Discuss this"
            ).click()
            expect(page.locator("#home-knowledge-refs")).to_contain_text("Earlier diffusion")
            assert store.jobs(owner["id"])[0]["status"] != "queued"
            if not page.locator("#workspace-switcher").is_visible():
                page.locator("#left-sidebar-toggle").click()
            page.locator("#workspace-switcher").click()
            page.locator("#new-space-name").fill("Plasma lab")
            page.locator("#create-space-form").evaluate("(form) => form.requestSubmit()")
            page.wait_for_url("**/workspace?workspace=space-*")
            expect(page.locator("#account-button")).to_be_enabled()
            if not page.locator("#new-collection").is_visible():
                page.locator("#left-sidebar-toggle").click()
            page.locator("#new-collection").click()
            page.locator("#collection-name").fill("Diffusion project")
            page.locator("#collection-summary").fill("Related discussions and recorded studies")
            page.locator("#collection-guidance").fill("Account for boundary flux.")
            page.locator("#collection-form").evaluate("(form) => form.requestSubmit()")
            expect(page.locator("#collection-title")).to_have_text("Diffusion project")
            expect(page.locator("#collection-instructions")).to_have_text(
                "Account for boundary flux."
            )
            maybe_screenshot(page, screenshots / f"hosted-project-{width}.png", full_page=True)
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            assert not errors
        finally:
            context.close()


def test_hosted_visitor_limit_still_exposes_github_signin_link(tmp_path, chromium_browser):
    from playwright.sync_api import expect

    app = create_app(tmp_path, dispatch=False, secure_cookies=False)
    app.state.login.credentials = {
        "client_id": "public-client",
        "client_secret": "ephemeral-client-secret",
    }
    # Pre-exhaust the single daily guest visitor slot for loopback.
    app.state.store.create_visitor("127.0.0.1", max_per_day=1)
    page_errors = []
    with serve_asgi(
        app,
        before_start=lambda origin: (tmp_path / "settings.json").write_text(
            json.dumps({"public_origin": origin, "daily_visitors": 1})
        ),
    ) as origin:
        context = chromium_browser.new_context(viewport={"width": 1280, "height": 800})
        try:
            page = context.new_page()
            page.on("pageerror", lambda err: page_errors.append(str(err)))
            page.goto(origin + "/", wait_until="domcontentloaded")
            # Account popover opens automatically with a clickable Sign in with GitHub link.
            account_login = page.locator('#hosting-account a[href="/api/auth/github/start"]')
            expect(account_login).to_be_visible(timeout=10000)
            # Composer helper also explains the limit and offers direct GitHub sign-in.
            help_login = page.locator('#first-request-help a[href="/api/auth/github/start"]')
            expect(help_login).to_be_visible()
            expect(page.locator("#first-request-help")).to_contain_text(
                "Daily visitor limit reached"
            )
            expect(page.locator("#execution-status")).not_to_contain_text("Checking execution")
            assert not page_errors
        finally:
            context.close()
