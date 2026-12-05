"""Project menus change metadata and preserve the conversations they group."""

import threading

import pytest

from conjecture_solver.web.application import SimjectureWebApplication
from conjecture_solver.web.server import create_server


def test_project_rename_and_confirmed_delete(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    app = SimjectureWebApplication(runs_root=tmp_path)
    workspace = app.workspace
    group = workspace.save_collection({"name": "Original", "instructions": "Keep guidance"})
    other = workspace.save_collection({"name": "Secondary"})
    conversation = workspace.create({"name": "Keep me", "collection": group["id"]})
    server = create_server(app, port=0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    errors = []
    try:
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page = browser.new_page(viewport={"width": 1440, "height": 900})
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.goto(f"http://127.0.0.1:{server.server_port}/workspace", wait_until="networkidle")
            target = page.locator("#collection-list .collection-link").filter(has_text="Original")
            secondary = page.locator("#collection-list .collection-link").filter(
                has_text="Secondary"
            )
            target.click(button="right")
            menu = page.locator("#collection-context-menu")
            playwright.expect(menu.get_by_role("menuitem")).to_have_count(2)
            menu.get_by_role("menuitem", name="Rename project", exact=True).click()
            page.locator("#rename-conversation-name").fill("Renamed")
            page.locator("#rename-conversation-dialog button[type=submit]").click()
            renamed = page.locator("#collection-list .collection-link").filter(has_text="Renamed")
            playwright.expect(renamed).to_have_text("▱Renamed")
            assert workspace.collection(group["id"])["instructions"] == "Keep guidance"
            page.reload(wait_until="networkidle")
            playwright.expect(renamed).to_have_text("▱Renamed")
            renamed.click()
            # Deleting a different project must keep the active project overview open.
            secondary.click(button="right")
            menu.get_by_role("menuitem", name="Delete project", exact=True).click()
            playwright.expect(page.locator("#organization-confirm-dialog")).to_be_visible()
            playwright.expect(page.locator("#organization-confirm-cancel")).to_be_focused()
            page.locator("#organization-confirm-accept").click()
            playwright.expect(secondary).to_have_count(0)
            playwright.expect(page.locator("#view-collection")).to_be_visible()
            playwright.expect(page.locator("#collection-title")).to_have_text("Renamed")
            assert [c["id"] for c in workspace.collections()] == [group["id"]]
            assert other["id"] not in {c["id"] for c in workspace.collections()}
            renamed.click(button="right")
            menu.get_by_role("menuitem", name="Delete project", exact=True).click()
            playwright.expect(page.locator("#organization-confirm-dialog")).to_be_visible()
            page.locator("#organization-confirm-cancel").click()
            assert len(workspace.collections()) == 1
            renamed.focus()
            renamed.press("Shift+F10")
            menu.get_by_role("menuitem", name="Delete project", exact=True).click()
            playwright.expect(page.locator("#organization-confirm-dialog")).to_be_visible()
            page.locator("#organization-confirm-accept").click()
            playwright.expect(page.locator("#collection-list .collection-link")).to_have_count(0)
            playwright.expect(page.locator("#view-home")).to_be_visible()
            playwright.expect(page.locator("#project-list .project-link")).to_have_text("Keep me")
            assert workspace.project(conversation["id"])["collection"] is None
            assert not errors
            browser.close()
    finally:
        server.shutdown()
        server.server_close()
