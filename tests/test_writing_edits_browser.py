"""Cross-project navigation, file versioning, and preview integrity."""

import pytest

from tests._workspace_browser_helpers import (
    _provider_server,
    provider,
    workspace_site,
)

__all__ = ["_provider_server", "provider", "workspace_site"]


@pytest.fixture
def papers(workspace_site, page_expect):
    ws, base = workspace_site
    page, expect = page_expect
    ids = [ws.create({"name": name})["id"] for name in ("Study A", "Study B")]
    files = [ws.directory(pid) / "files" for pid in ids]
    for folder in files:
        (folder / "shared.bib").write_text("Shared template")
    (files[0] / "large.tex").write_text("x\n" * 270000 + "Final section")
    page.add_init_script("globalThis.__SIMJECTURE_TEST_POLL_MS__ = 60000")
    page.goto(f"{base}/workspace#project={ids[0]}")
    expect(page.locator("#project-title")).to_have_text("Study A")
    return files


def _switch(page, expect, name):
    page.get_by_role("button", name=name, exact=True).click()
    expect(page.locator("#project-title")).to_have_text(name)
    expect(page.locator("#view-project")).to_have_attribute("aria-busy", "false")


def test_large_tex_preview_is_read_only_in_both_modes(papers, page_expect):
    page, expect = page_expect
    page.locator('#project-files [data-view-file="large.tex"]').click()
    expect(page.locator(".file-viewer-meta")).to_contain_text("truncated")
    expect(page.locator(".file-viewer-ro-badge")).to_be_visible()
    expect(page.locator(".writing-editor-textarea")).to_have_count(0)
    page.locator('[data-viewer-mode="split"]').click()
    expect(page.locator(".writing-split-grid")).to_be_visible()
    expect(page.locator(".writing-editor-textarea")).to_have_count(0)
    assert (papers[0] / "large.tex").read_text().endswith("Final section")


def test_queued_save_targets_original_document(papers, page_expect):
    page, expect = page_expect
    page.locator('#project-files [data-view-file="shared.bib"]').click()
    editor = page.locator(".writing-editor-textarea")
    pending = []
    page.route("**/writing/file", lambda route: pending.append(route), times=1)
    editor.fill("Revision 1")
    with page.expect_request("**/writing/file", timeout=4000):
        editor.press("Control+s")
    editor.fill("Revision 2")
    editor.press("Control+s")
    _switch(page, expect, "Study B")
    with page.expect_response(
        lambda r: r.url.endswith("/writing/file")
        and r.request.post_data_json["content"] == "Revision 2",
        timeout=5000,
    ) as second:
        pending[0].continue_()
    assert second.value.ok
    assert (papers[0] / "shared.bib").read_text() == "Revision 2"
    assert (papers[1] / "shared.bib").read_text() == "Shared template"
    expect(page.locator("#project-title")).to_have_text("Study B")


def test_unsaved_edit_survives_switch_and_conflicts_with_disk_change(papers, page_expect):
    page, expect = page_expect
    opener = page.locator('#project-files [data-view-file="shared.bib"]')
    editor = page.locator(".writing-editor-textarea")
    opener.click()
    editor.fill("Unsaved revision")
    _switch(page, expect, "Study B")
    opener.click()
    expect(editor).to_have_value("Shared template")
    (papers[0] / "shared.bib").write_text("Other author's change")
    _switch(page, expect, "Study A")
    opener.click()
    expect(editor).to_have_value("Unsaved revision")
    expect(page.locator(".file-viewer-dirty-dot")).to_be_visible()
    editor.press("Control+s")
    expect(page.locator("#writing-conflict-dialog")).to_be_visible()
    assert (papers[0] / "shared.bib").read_text() == "Other author's change"


def test_wrap_keeps_saved_content_and_checksum_together(papers, page_expect):
    page, expect = page_expect
    page.locator('#project-files [data-view-file="shared.bib"]').click()
    editor = page.locator(".writing-editor-textarea")
    editor.fill("Latest draft")
    with page.expect_response("**/api/workspace/project?id=*", timeout=5000):
        editor.press("Control+s")
    page.locator(".file-viewer-overflow-btn").click()
    page.get_by_role("menuitem").filter(has_text="wrap").first.click()
    expect(editor).to_have_value("Latest draft")
    with page.expect_response("**/writing/file", timeout=4000) as response:
        editor.press("Control+s")
    assert response.value.ok
    assert (papers[0] / "shared.bib").read_text() == "Latest draft"
