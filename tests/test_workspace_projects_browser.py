"""Actual browser navigation across optional projects and independent local spaces."""

from conjecture_solver.web.application import SimjectureWebApplication
from tests.conftest import serve_http


def test_projects_spaces_and_default_chat(tmp_path, chromium_browser):
    from playwright.sync_api import expect

    app = SimjectureWebApplication(runs_root=tmp_path, scan_roots=(tmp_path,))
    original = app.workspace.create({"name": "Existing ungrouped conversation"})
    errors: list[str] = []
    with serve_http(app) as base:
        contexts = []
        try:
            context = chromium_browser.new_context(viewport={"width": 1440, "height": 1000})
            contexts.append(context)
            context.on("page", lambda p: p.on("pageerror", lambda error: errors.append(str(error))))
            page = context.new_page()
            page.goto(f"{base}/workspace", wait_until="domcontentloaded")
            page.locator("#workspace-switcher").wait_for()
            assert not page.locator("dialog[open]").count()
            assert page.locator("#quick-start").is_visible()
            page.locator("#new-collection").click()
            page.locator("#collection-name").fill("Generic device research")
            page.locator("#collection-guidance").fill("Check units and retain reference inputs.")
            page.get_by_role("button", name="Save project", exact=True).click()
            page.get_by_role("heading", name="Generic device research", exact=True).wait_for()
            group = app.workspace.collections()[0]
            page.reload(wait_until="domcontentloaded")
            page.get_by_role("heading", name="Generic device research", exact=True).wait_for()
            page.locator("#collection-upload").set_input_files(
                {
                    "name": "reference.txt",
                    "mimeType": "text/plain",
                    "buffer": b"A generic reference",
                }
            )
            page.locator("#collection-files a").wait_for()
            with page.expect_download() as download:
                page.locator("#collection-files a").click()
            assert download.value.suggested_filename == "reference.txt"
            page.locator("#collection-new-chat").click()
            assert page.locator("#quick-start").is_visible()
            assert "Generic device research" in page.locator("#home-collection").text_content()
            page.reload(wait_until="domcontentloaded")
            expect(page.locator("#home-collection")).to_be_visible()
            assert "Generic device research" in page.locator("#home-collection").text_content()
            page.get_by_role("button", name="Existing ungrouped conversation", exact=True).click()
            page.locator("#conversation-collection").select_option(group["id"])
            expect(page.locator("#conversation-collection")).to_have_value(group["id"])
            page.locator("#workspace-switcher").click()
            page.locator("#new-space-name").fill("Another laboratory")
            page.get_by_role("button", name="Create", exact=True).click()
            expect(page.locator("#workspace-name")).to_have_text("Another laboratory")
            assert page.locator("#project-list .project-link").count() == 0
            assert page.locator("#collection-list button").count() == 0
            # An independent tab still has the original workspace and owned records.
            other_context = chromium_browser.new_context()
            contexts.append(other_context)
            other_context.on(
                "page", lambda p: p.on("pageerror", lambda error: errors.append(str(error)))
            )
            other = other_context.new_page()
            other.goto(f"{base}/workspace#project={original['id']}", wait_until="domcontentloaded")
            expect(other.locator("#workspace-name")).to_have_text("Personal")
            expect(other.locator("#project-title")).to_have_text("Existing ungrouped conversation")
            assert other.locator("#conversation-collection").input_value() == group["id"]
            for width in (1440, 390):
                page.set_viewport_size({"width": width, "height": 900})
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            assert not errors
        finally:
            for ctx in reversed(contexts):
                ctx.close()
