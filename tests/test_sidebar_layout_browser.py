"""The navigation sidebar keeps conversations visible on laptop-height screens."""

import pytest

from conjecture_solver.web.application import SimjectureWebApplication
from tests.conftest import serve_http


def nav_geometry(page):
    return page.evaluate(
        """() => [...document.querySelectorAll('.sidebar .nav-item')]
          .filter(item => item.getClientRects().length)
          .map(item => { const box = item.getBoundingClientRect();
            return {left: Math.round(box.left), width: Math.round(box.width)}; })"""
    )


@pytest.fixture(scope="module")
def sidebar_site(tmp_path_factory):
    root = tmp_path_factory.mktemp("sidebar-layout")
    app = SimjectureWebApplication(runs_root=root, scan_roots=(root,))
    for index in range(12):
        app.workspace.create({"name": f"Laptop conversation {index + 1}"})
    with serve_http(app) as base:
        yield base


@pytest.mark.parametrize(("width", "height"), [(1280, 720), (1366, 768), (1440, 1000)])
def test_sidebar_rows_align_and_conversations_stay_visible(
    sidebar_site, chromium_browser, width, height
):
    context = chromium_browser.new_context(viewport={"width": width, "height": height})
    errors: list[str] = []
    context.on("page", lambda p: p.on("pageerror", lambda error: errors.append(str(error))))
    page = context.new_page()
    try:
        page.goto(f"{sidebar_site}/workspace", wait_until="domcontentloaded")
        page.locator("#project-list .project-link").first.wait_for()
        resources = page.locator(".workspace-resources")
        # Short screens start with Resources collapsed; tall screens keep it open.
        assert resources.evaluate("e => e.open") is (height >= 860)
        if height < 860:
            page.locator(".workspace-resources summary").click()
            page.get_by_role("button", name="Research tools", exact=True).wait_for()
        # Every row, inside or outside the Resources group, has the same highlight box.
        rows = nav_geometry(page)
        assert len(rows) >= 5
        assert len({(row["left"], row["width"]) for row in rows}) == 1
        # Even with Resources expanded, several conversations remain visible.
        visible = page.evaluate(
            """() => {
              const list = document.querySelector('#project-list').getBoundingClientRect();
              return [...document.querySelectorAll('#project-list .project-link')]
                .filter(link => { const box = link.getBoundingClientRect();
                  return box.top >= list.top - 1 && box.bottom <= list.bottom + 1; })
                .length; }"""
        )
        assert visible >= 3
        # The reader's choice survives a reload.
        page.locator(".workspace-resources summary").click()
        page.reload(wait_until="domcontentloaded")
        page.locator("#project-list .project-link").first.wait_for()
        assert resources.evaluate("e => e.open") is False
        assert not errors
    finally:
        context.close()
