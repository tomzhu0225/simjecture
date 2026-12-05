"""Browser regressions for drag-and-drop and conversation context menus."""

import threading

import pytest

from conjecture_solver.web.application import SimjectureWebApplication
from conjecture_solver.web.server import create_server


def test_conversation_organization(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    sync_playwright, expect = playwright.sync_playwright, playwright.expect
    root = tmp_path
    app = SimjectureWebApplication(runs_root=root)
    w = app.workspace
    conv = w.create({"name": "Drag me"})
    group = w.save_collection({"name": "Destination"})
    id = conv["id"]
    directory = w.directory(id)
    (directory / "files" / "keep.txt").write_text("preserve")
    for bad in ["", "  ", None, "x" * 201, "a\nb"]:
        try:
            w.rename_conversation(id, bad)
        except ValueError:
            pass
        else:
            raise AssertionError(f"accepted invalid name {bad!r}")
    assert w.rename_conversation(id, "  标题 <test>  ")["name"] == "标题 <test>"
    assert w.directory(id) == directory
    w.rename_conversation(id, "Drag me")
    server = create_server(app, port=0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    errors = []
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page = browser.new_page(viewport={"width": 1440, "height": 1000})
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.goto(f"http://127.0.0.1:{server.server_port}/workspace")
            row = page.locator(".conversation-row").filter(has_text="Drag me")
            row.wait_for()
            target = page.locator("#collection-list .collection-link").filter(
                has_text="Destination"
            )
            # Hovering a no-op destination must not highlight; a valid destination highlights,
            # and cancelling the confirmation modal preserves assignment.
            data = page.evaluate_handle("new DataTransfer()")
            row.dispatch_event("dragstart", {"dataTransfer": data})
            page.locator("#conversation-drop-target").dispatch_event(
                "dragover", {"dataTransfer": data}
            )
            expect(page.locator("#conversation-drop-target")).not_to_have_class(
                "sidebar-label conversation-drop-active"
            )
            target.dispatch_event("dragover", {"dataTransfer": data})
            expect(target).to_have_class("collection-link conversation-drop-active")
            target.dispatch_event("drop", {"dataTransfer": data})
            expect(page.locator("#organization-confirm-dialog")).to_be_visible()
            page.locator("#organization-confirm-cancel").click()
            expect(page.locator("#organization-confirm-dialog")).to_have_count(0)
            assert w.project(id).get("collection") is None
            row.dispatch_event("dragend", {"dataTransfer": data})
            row.drag_to(target)
            expect(page.locator("#organization-confirm-dialog")).to_be_visible()
            page.locator("#organization-confirm-accept").click()
            expect(page.locator("#organization-confirm-dialog")).to_have_count(0)
            for _ in range(100):
                if w.project(id).get("collection") == group["id"]:
                    break
                page.wait_for_timeout(50)
            assert w.project(id)["collection"] == group["id"]
            page.reload(wait_until="networkidle")
            target.wait_for()
            target.click()
            card = page.locator("#collection-conversations .collection-conversation").filter(
                has_text="Drag me"
            )
            card.wait_for()
            card.drag_to(page.locator("#conversation-drop-target"))
            expect(page.locator("#organization-confirm-dialog")).to_be_visible()
            page.locator("#organization-confirm-accept").click()
            expect(page.locator("#organization-confirm-dialog")).to_have_count(0)
            expect(
                page.locator("#collection-conversations .collection-conversation")
            ).to_have_count(0)
            assert w.project(id).get("collection") is None
            # Save without a confirmation, and retain literal text and file path after reload.
            assert (
                page.locator(
                    "#project-list .rename-conversation, #project-list .delete-conversation"
                ).count()
                == 0
            )
            page.locator("#project-list .project-link").click(button="right")
            expect(page.locator("#conversation-context-menu [role=menuitem]")).to_have_count(2)
            page.locator("#conversation-context-menu [role=menuitem]").first.click()
            page.locator("#rename-conversation-name").fill("改名 <b>安全</b>")
            page.locator("#rename-conversation-dialog button[type=submit]").click()
            expect(page.locator("#rename-conversation-dialog")).to_have_count(0)
            expect(page.locator("#project-list .project-link")).to_have_text("改名 <b>安全</b>")
            page.reload(wait_until="networkidle")
            expect(page.locator("#project-list .project-link")).to_have_text("改名 <b>安全</b>")
            page.locator("#project-list .project-link").click()
            expect(page.locator("#project-title")).to_have_text("改名 <b>安全</b>")
            assert (directory / "files" / "keep.txt").read_text() == "preserve"
            page.screenshot(path=str(root / "navigation.png"))
            # Keyboard opening, Escape dismissal, and delete confirmation cancellation.
            title = page.locator("#project-list .project-link")
            title.focus()
            title.press("Shift+F10")
            expect(page.locator("#conversation-context-menu")).to_be_visible()
            page.keyboard.press("Escape")
            expect(page.locator("#conversation-context-menu")).to_have_count(0)
            title.click(button="right")
            page.locator("#conversation-context-menu .conversation-menu-delete").click()
            expect(page.locator("#delete-dialog")).to_be_visible()
            expect(page.locator("#delete-name")).to_have_text("改名 <b>安全</b>")
            page.locator("#cancel-delete").click()
            assert (directory / "files" / "keep.txt").read_text() == "preserve"
            title.click(button="right")
            page.locator("#project-title").click()
            expect(page.locator("#conversation-context-menu")).to_have_count(0)
            # The same menu is available inside a project, and remains within the viewport.
            w.assign_collection(id, group["id"])
            page.reload(wait_until="networkidle")
            page.locator("#collection-list .collection-link").click()
            page.locator("#collection-conversations .collection-conversation").click(button="right")
            expect(page.locator("#conversation-context-menu")).to_be_visible()
            assert page.locator("#conversation-context-menu").evaluate(
                """m => { const r=m.getBoundingClientRect();
                return r.left>=0 && r.right<=innerWidth && r.top>=0 && r.bottom<=innerHeight; }"""
            )
            page.keyboard.press("Escape")
            for width, name in [(1440, "desktop"), (390, "narrow")]:
                page.set_viewport_size({"width": width, "height": 900})
                page.locator("#collection-conversations .collection-conversation").click(
                    button="right"
                )
                assert page.locator("#conversation-context-menu").evaluate(
                    """m => { const r=m.getBoundingClientRect();
                    return r.left>=0 && r.right<=innerWidth
                        && r.top>=0 && r.bottom<=innerHeight; }"""
                )
                page.screenshot(path=str(root / f"menu-{name}.png"))
                page.keyboard.press("Escape")
            page.set_viewport_size({"width": 1440, "height": 1000})
            page.locator("#collection-conversations .collection-conversation").click(button="right")
            page.locator("#conversation-context-menu .conversation-menu-delete").click()
            page.locator("#confirm-delete").click()
            expect(page.locator("#project-list .project-link")).to_have_count(0)
            expect(
                page.locator("#collection-conversations .collection-conversation")
            ).to_have_count(0)
            assert not directory.exists()
            assert not errors, errors
            browser.close()
    finally:
        server.shutdown()
        server.server_close()
