"""Verify that produced files leave room for the side-chat conversation."""

import json

from conjecture_solver.btw_chat import create_btw_side_chat
from tests.conftest import make_web_app, maybe_screenshot, serve_http


def test_side_chat_previews_files_in_one_row_and_expands_to_all_files(tmp_path, page_expect):
    page, expect = page_expect
    page.set_viewport_size({"width": 1280, "height": 720})
    page.context.add_init_script("localStorage.setItem('simjecture-language', 'en');")
    app = make_web_app(tmp_path)
    parent = app.workspace.create({"name": "Conversation with produced files"})["id"]
    side = create_btw_side_chat(app.workspace, parent, title="File results", auto_send=False)
    directory = app.workspace.directory(side["project_id"])
    names = ["summary.md", "trace.csv", *(f"trial-{i:02d}-raw-results.txt" for i in range(22))]
    for name in names:
        (directory / "files" / name).write_text("Example result\n", encoding="utf-8")
    turn = directory / "turns/101"
    turn.mkdir()
    (turn / "request.json").write_text(json.dumps({"message": "Compare the trial results."}))
    (turn / "events.jsonl").write_text(
        json.dumps({"type": "result", "result": "I saved the summary, trace, and 22 trial files."})
        + "\n",
        encoding="utf-8",
    )

    with serve_http(app, background_maintenance=False) as base:
        page.goto(f"{base}/workspace#project={parent}", wait_until="domcontentloaded")
        page.locator("#side-chat-tab").click()
        section = page.locator(".btw-artifacts")
        summary = section.locator("summary")
        file_list = section.locator(".btw-artifacts-list")
        preview = summary.locator(".btw-artifact-name")
        messages = page.locator(".btw-messages")

        expect(summary).to_be_visible()
        expect(summary.locator(".btw-artifacts-count")).to_have_text("24")
        expect(preview).to_have_text(names[:2])
        expect(file_list).to_be_hidden()
        assert section.evaluate("el => el.offsetHeight") <= 32
        collapsed_chat_height = messages.evaluate("el => el.clientHeight")
        panel = page.locator("#research-inspector")
        maybe_screenshot(panel, tmp_path / "desktop.png")

        summary.press("Enter")
        expect(file_list).to_be_visible()
        expect(file_list.locator(".msg-ref-chip")).to_have_count(24)
        expect(file_list.locator(".ref-promote-btn")).to_have_count(24)
        assert file_list.evaluate(
            "el => el.scrollHeight > el.clientHeight && el.clientHeight <= 160"
        )
        assert 0 < messages.evaluate("el => el.clientHeight") < collapsed_chat_height

        summary.click()
        expect(file_list).to_be_hidden()
        expect(preview.first).to_be_visible()
        assert messages.evaluate("el => el.clientHeight") == collapsed_chat_height

        page.set_viewport_size({"width": 390, "height": 844})
        page.locator("#mobile-pane-inspector").click()
        expect(summary).to_be_visible()
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        assert section.evaluate("el => el.offsetHeight") <= 32
        maybe_screenshot(panel, tmp_path / "narrow-collapsed.png")

        summary.click()
        expect(file_list).to_be_visible()
        file_list.locator(".msg-ref-chip").last.scroll_into_view_if_needed()
        assert file_list.evaluate("el => el.scrollTop > 0")
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        maybe_screenshot(panel, tmp_path / "narrow-expanded.png")
