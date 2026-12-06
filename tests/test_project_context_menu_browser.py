"""Project menus change metadata and preserve the conversations they group."""

from tests.conftest import make_web_app, serve_http


def test_project_rename_and_confirmed_delete(tmp_path, chromium_browser):
    from playwright.sync_api import expect

    app = make_web_app(tmp_path)
    workspace = app.workspace
    group = workspace.save_collection({"name": "Original", "instructions": "Keep guidance"})
    other = workspace.save_collection({"name": "Secondary"})
    conversation = workspace.create({"name": "Keep me", "collection": group["id"]})
    errors = []
    with serve_http(app) as base:
        context = chromium_browser.new_context(viewport={"width": 1440, "height": 900})
        try:
            page = context.new_page()
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.goto(f"{base}/workspace")
            target = page.locator("#collection-list .collection-link").filter(has_text="Original")
            secondary = page.locator("#collection-list .collection-link").filter(
                has_text="Secondary"
            )
            expect(target).to_be_visible()
            target.click(button="right")
            menu = page.locator("#collection-context-menu")
            expect(menu.get_by_role("menuitem")).to_have_count(2)
            menu.get_by_role("menuitem", name="Rename project", exact=True).click()
            page.locator("#rename-conversation-name").fill("Renamed")
            page.locator("#rename-conversation-dialog button[type=submit]").click()
            renamed = page.locator("#collection-list .collection-link").filter(has_text="Renamed")
            expect(renamed).to_have_text("Renamed")
            assert workspace.collection(group["id"])["instructions"] == "Keep guidance"
            page.reload()
            expect(renamed).to_have_text("Renamed")
            renamed.click()
            # Deleting a different project must keep the active project overview open.
            secondary.click(button="right")
            menu.get_by_role("menuitem", name="Delete project", exact=True).click()
            expect(page.locator("#organization-confirm-dialog")).to_be_visible()
            expect(page.locator("#organization-confirm-cancel")).to_be_focused()
            page.locator("#organization-confirm-accept").click()
            expect(secondary).to_have_count(0)
            expect(page.locator("#view-collection")).to_be_visible()
            expect(page.locator("#collection-title")).to_have_text("Renamed")
            assert [c["id"] for c in workspace.collections()] == [group["id"]]
            assert other["id"] not in {c["id"] for c in workspace.collections()}
            renamed.click(button="right")
            menu.get_by_role("menuitem", name="Delete project", exact=True).click()
            expect(page.locator("#organization-confirm-dialog")).to_be_visible()
            page.locator("#organization-confirm-cancel").click()
            assert len(workspace.collections()) == 1
            renamed.focus()
            renamed.press("Shift+F10")
            menu.get_by_role("menuitem", name="Delete project", exact=True).click()
            expect(page.locator("#organization-confirm-dialog")).to_be_visible()
            page.locator("#organization-confirm-accept").click()
            expect(page.locator("#collection-list .collection-link")).to_have_count(0)
            expect(page.locator("#view-home")).to_be_visible()
            expect(page.locator("#project-list .project-link")).to_have_text("Keep me")
            assert workspace.project(conversation["id"])["collection"] is None
            assert not errors
        finally:
            context.close()
