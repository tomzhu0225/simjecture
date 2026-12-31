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


def test_standalone_conversation_and_initial_screen_file_upload(
    tmp_path, monkeypatch, chromium_browser
):
    from playwright.sync_api import expect

    app = SimjectureWebApplication(runs_root=tmp_path, scan_roots=(tmp_path,))
    monkeypatch.setattr(
        app.workspace, "default_agent", lambda: {"backend": "builtin", "model": "fixture"}
    )
    monkeypatch.setattr(
        app.workspace,
        "models",
        lambda _backend: {
            "models": [{"id": "fixture", "name": "Fixture Model"}],
            "default": "fixture",
            "note": "",
        },
    )
    group = app.workspace.save_collection({"name": "Plasma Diagnostics"})
    errors: list[str] = []
    with serve_http(app) as base:
        context = chromium_browser.new_context(viewport={"width": 1440, "height": 1000})
        try:
            context.on("page", lambda p: p.on("pageerror", lambda error: errors.append(str(error))))
            page = context.new_page()
            page.goto(f"{base}/workspace", wait_until="domcontentloaded")
            page.locator("#workspace-switcher").wait_for()
            expect(page.locator("#home-agent-picker")).to_be_enabled()
            expect(page.locator('#quick-start label[for="home-file-input"]')).to_be_visible()

            # Enter the project, start a project-scoped draft, then clear it via the pill × button.
            page.locator("#collection-list .collection-link").filter(
                has_text="Plasma Diagnostics"
            ).click()
            page.locator("#collection-new-chat").click()
            expect(page.locator("#home-collection")).to_be_visible()
            expect(page.locator("#home-collection-clear")).to_be_visible()
            page.locator("#home-collection-clear").click()
            expect(page.locator("#home-collection-bar")).to_be_hidden()
            assert "#collection=" not in page.url

            # Re-select the project, then click the global sidebar + New conversation button:
            # it must clear the selected project so users can always start a standalone chat.
            page.locator("#collection-list .collection-link").filter(
                has_text="Plasma Diagnostics"
            ).click()
            page.locator("#new-project").click()
            expect(page.locator("#home-collection-bar")).to_be_hidden()

            # Attach files directly on the initial screen, remove one, and submit files-only.
            page.locator("#home-file-input").set_input_files(
                [
                    {
                        "name": "spectra.csv",
                        "mimeType": "text/csv",
                        "buffer": b"wl,intensity\n532,1.0\n",
                    },
                    {
                        "name": "discard.txt",
                        "mimeType": "text/plain",
                        "buffer": b"remove me",
                    },
                ]
            )
            expect(page.locator("#home-attachments")).to_be_visible()
            expect(page.locator("#home-attachments .composer-attachment-chip")).to_have_count(2)
            page.locator("#home-attachments .composer-attachment-chip").filter(
                has_text="discard.txt"
            ).locator(".composer-attachment-remove").click()
            expect(page.locator("#home-attachments .composer-attachment-chip")).to_have_count(1)
            page.locator('#quick-start button[type="submit"]').click()

            expect(page.locator("#project-title")).to_have_text("spectra.csv")
            expect(page.locator("#conversation-collection")).to_have_value("")
            projects = app.workspace.projects()
            assert len(projects) == 1
            assert projects[0].get("collection") is None
            assert projects[0].get("collection") != group["id"]
            uploaded = app.workspace.directory(projects[0]["id"]) / "files" / "spectra.csv"
            assert uploaded.read_text(encoding="utf-8") == "wl,intensity\n532,1.0\n"
            discarded = app.workspace.directory(projects[0]["id"]) / "files" / "discard.txt"
            assert not discarded.exists()
            assert not errors
        finally:
            context.close()


def test_project_sidebar_order(tmp_path, browser_context):
    from playwright.sync_api import expect

    app = SimjectureWebApplication(runs_root=tmp_path, scan_roots=(tmp_path,))
    for name in ("Alpha", "Beta", "Gamma"):
        group = app.workspace.save_collection({"name": name})
        app.workspace.create({"name": f"Chat {name}", "collection": group["id"]})

    context, _ = browser_context
    with serve_http(app) as base:
        page = context.new_page()
        page.goto(f"{base}/workspace", wait_until="domcontentloaded")
        names = page.locator("#collection-list .collection-link-name")
        expect(names).to_have_count(3)
        first, second, third = names.all_text_contents()
        links = page.locator("#collection-list .collection-link")
        links.last.drag_to(links.first, target_position={"x": 8, "y": 2})
        expect(names).to_have_text([third, first, second])
        page.reload(wait_until="domcontentloaded")
        expect(names).to_have_text([third, first, second])
        folder = page.locator("#collection-list .collection-folder").last
        folder.locator(".collection-toggle").click()
        folder.locator(".project-link").click(timeout=3000)
        expect(names).to_have_text([second, third, first])
        links.first.drag_to(links.last, target_position={"x": 8, "y": 21})
        expect(names).to_have_text([third, first, second])
        page.reload(wait_until="domcontentloaded")
        expect(names).to_have_text([third, first, second])
