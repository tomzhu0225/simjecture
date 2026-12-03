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
            target = page.locator("#collection-list .collection-link")
            target.click(button="right")
            menu = page.locator("#collection-context-menu")
            playwright.expect(menu.get_by_role("menuitem")).to_have_count(2)
            menu.get_by_role("menuitem", name="Rename project", exact=True).click()
            page.locator("#rename-conversation-name").fill("Renamed")
            page.locator("#rename-conversation-dialog button[type=submit]").click()
            playwright.expect(target).to_have_text("▱Renamed")
            assert workspace.collection(group["id"])["instructions"] == "Keep guidance"
            page.reload(wait_until="networkidle")
            playwright.expect(target).to_have_text("▱Renamed")
            target.click()
            target.click(button="right")
            page.once("dialog", lambda d: d.dismiss())
            menu.get_by_role("menuitem", name="Delete project", exact=True).click()
            assert len(workspace.collections()) == 1
            target.focus()
            target.press("Shift+F10")
            page.once("dialog", lambda d: d.accept())
            menu.get_by_role("menuitem", name="Delete project", exact=True).click()
            playwright.expect(target).to_have_count(0)
            playwright.expect(page.locator("#project-list .project-link")).to_have_text("Keep me")
            assert workspace.project(conversation["id"])["collection"] is None
            assert not errors
            browser.close()
    finally:
        server.shutdown()
        server.server_close()
