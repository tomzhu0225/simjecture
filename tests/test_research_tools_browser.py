"""Tool details stay accessible without growing cards or rerunning setup."""

from pathlib import Path

import pytest

from conjecture_solver.web.application import SimjectureWebApplication
from conjecture_solver.web.workspace import CATALOGUE
from tests.conftest import maybe_screenshot, serve_http


def test_tool_panel_isolates_expansion_preserves_logs_and_scopes_missing_runtime(
    tmp_path, monkeypatch, chromium_browser
):
    from playwright.sync_api import expect

    app = SimjectureWebApplication(runs_root=tmp_path / "runs", scan_roots=(tmp_path,))
    missing = "capability runtime is unavailable: /fixture/.runtime/warpx-cpu"
    warp = dict(
        id="warpx-cpu",
        name="WarpX · CPU",
        description="Particle-in-cell solver",
        installed=True,
        registered=False,
        state="installed",
        readiness="failed",
        action="install",
        variants=[
            dict(label=f"Build {i}", runtime=f"/fixture/build-{i}", description="Local build")
            for i in range(24)
        ],
        report={
            "ready": False,
            "checks": [
                {
                    "status": "fail",
                    "required": True,
                    "detail": missing,
                    "remedy": "Run simjecture install warpx-cpu.",
                }
            ],
        },
        log="initial setup log",
    )
    flash = dict(
        id="flash",
        name="FLASH",
        description="MHD solver",
        installed=True,
        registered=True,
        state="installed",
        readiness="unchecked",
        action="source",
        variants=[],
        report={},
        log="",
    )
    eos = dict(
        id="atomec",
        name="atoMEC",
        description="Atomic physics",
        installed=False,
        state="available",
        readiness="unchecked",
        action="install",
        variants=[],
        report={},
        log="",
    )
    monkeypatch.setattr(app.workspace, "catalogue", lambda: [warp, flash, eos])
    installations = []
    registrations = []
    monkeypatch.setattr(
        app.workspace, "start_install", lambda payload: installations.append(payload)
    )
    monkeypatch.setattr(
        app.workspace,
        "register_tool",
        lambda payload: registrations.append(payload) or {"registered": True},
    )
    with serve_http(app) as base:
        context = chromium_browser.new_context(viewport={"width": 1440, "height": 1000})
        try:
            page = context.new_page()
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.goto(f"{base}/workspace#tools")
            card = page.locator('[data-tool="warpx-cpu"]')
            neighbor = page.locator('[data-tool="flash"]')
            expect(card).to_contain_text("Detected")
            expect(page.locator("#installed-tool-grid").locator(card)).to_be_visible()
            expect(page.locator("#installed-tool-grid .tool-category-divider")).to_have_count(0)
            assert missing not in card.inner_text() and card.locator("details").count() == 0
            height = neighbor.bounding_box()["height"]
            grid = page.locator("#installed-tool-grid").bounding_box()["height"]
            page.evaluate("window.originalToolCard=document.querySelector('[data-tool=\"flash\"]')")
            card.click()
            expect(page.locator("#tool-details-dialog")).to_be_visible()
            # Browser coordinates can differ by tiny subpixel rounding after
            # opening a dialog; a real card expansion is still rejected.
            assert neighbor.bounding_box()["height"] == pytest.approx(height, abs=0.05)
            assert page.locator("#installed-tool-grid").bounding_box()["height"] == pytest.approx(
                grid, abs=0.05
            )
            page.get_by_role("button", name="View installations", exact=True).click()
            assert page.locator('[data-key="variants-warpx-cpu"]').get_attribute("open") is not None
            page.locator("#tool-details-body").evaluate("e=>e.scrollTop=300")
            warp["log"] = "updated setup log"
            page.evaluate("refreshTools()")
            assert page.evaluate(
                "originalToolCard===document.querySelector('[data-tool=\"flash\"]')"
            )
            assert page.locator("#tool-details-body").evaluate("e=>e.scrollTop") == 300
            assert page.locator('[data-key="variants-warpx-cpu"]').get_attribute("open") is not None
            page.locator('[data-key="variants-warpx-cpu"] summary').click()
            page.locator('[data-key="diagnostics-warpx-cpu"] summary').click()
            assert missing in page.locator(".tool-failure").inner_text()
            assert (
                "Local builds detected. Connect a tool directory"
                in page.locator("#tool-details-body").inner_text()
            )
            assert installations == []
            page.get_by_role("button", name="Close tool details").click()
            page.get_by_role("button", name="Connect existing tool", exact=False).click()
            expect(page.locator("#custom-tool-dialog")).to_be_visible()
            page.locator("#tool-name").fill("Existing instrument")
            page.locator("#tool-path").fill("/fixture/capabilities")
            page.get_by_role("button", name="Register tool", exact=True).click()
            expect(page.locator("#custom-tool-dialog")).not_to_be_visible()
            assert registrations == [
                {"name": "Existing instrument", "path": "/fixture/capabilities"}
            ]
            assert installations == [] and not errors
        finally:
            context.close()


@pytest.mark.parametrize("read_only", [False, True])
def test_catalog_search_filters_keyboard_and_setup_permissions(
    tmp_path, monkeypatch, read_only, chromium_browser
):
    from playwright.sync_api import expect

    app = SimjectureWebApplication(
        runs_root=tmp_path / "runs", scan_roots=(tmp_path,), allow_mutations=not read_only
    )
    catalog = [
        dict(
            id=identifier, name=name, description=description, action=action,
            installed=identifier in {"flash", "warpx-cpu"}, registered=True,
        )
        for identifier, name, description, action in CATALOGUE
    ]
    catalog.append(dict(
        id="custom-spectrometer", name="Connected spectrometer", installed=True,
        description="Lab instrument", action="custom",
        variants=[dict(label="Laser calibration", description="Spectral response")],
    ))
    monkeypatch.setattr(app.workspace, "catalogue", lambda: catalog)
    installs = []

    def install(payload):
        installs.append(payload)
        tool = next(t for t in catalog if t["id"] == payload["name"])
        tool.update(state="working", log="Preparing installation", operation=dict(
            action=payload["action"], running=True, stage="prepare", elapsed_seconds=0,
        ))
        return {"started": True}

    def progress(name):
        tool = next(t for t in catalog if t["id"] == name)
        return dict(id=name, operation=tool.get("operation", {}), log=tool.get("log", ""))

    monkeypatch.setattr(app.workspace, "start_install", install)
    monkeypatch.setattr(app.workspace, "tool_progress", progress)
    screenshots = Path(__file__).resolve().parents[1] / "artifacts/tool-catalog-preview"
    with serve_http(app) as base:
        context = chromium_browser.new_context(viewport={"width": 1440, "height": 1100})
        try:
            page = context.new_page()
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.goto(f"{base}/workspace#tools")
            visible = page.locator(".research-tool-card:visible")
            expect(visible).to_have_count(len(catalog) + 1)
            available_dividers = page.locator("#available-tool-grid .tool-category-divider:visible")
            divider_categories = available_dividers.evaluate_all(
                "nodes => nodes.map(n => ["
                "n.dataset.toolCategoryHeader, "
                "n.classList.contains('is-first-visible')])"
            )
            assert divider_categories[:4] == [
                ["Plasma & MHD", True],
                ["Fluid dynamics", False],
                ["Materials & radiation", False],
                ["CAD & simulation", False],
            ]
            assert (
                available_dividers.nth(0).locator(".tool-category-count").inner_text() == "4"
            )
            assert (
                available_dividers.nth(1).locator(".tool-category-count").inner_text() == "1"
            )
            search = page.get_by_role("searchbox", name="Search research tools")
            category = page.get_by_role("combobox", name="Filter tools by category")
            search.fill(" WARPX ")
            expect(visible).to_have_count(2)
            search.fill("gpu particle")
            expect(visible).to_have_count(1)
            expect(visible).to_have_attribute("data-tool", "warpx-cuda")
            search.fill("laser calibration")
            expect(visible).to_have_attribute("data-tool", "custom-spectrometer")
            search.fill("")
            category.select_option("CAD & simulation")
            expect(visible).to_have_count(5)
            expect(available_dividers).to_have_count(1)
            expect(available_dividers.first).to_have_attribute(
                "data-tool-category-header", "CAD & simulation"
            )
            assert available_dividers.first.evaluate(
                "n => n.classList.contains('is-first-visible')"
            )
            expect(available_dividers.first.locator(".tool-category-count")).to_have_text("5")
            assert set(visible.evaluate_all("nodes => nodes.map(n => n.dataset.tool)")) == {
                "freecad",
                "gmsh",
                "elmer",
                "mujoco-mbd",
                "cad-fem",
            }
            category.select_option("Materials & radiation")
            expect(visible).to_have_count(10)
            assert set(visible.evaluate_all("nodes => nodes.map(n => n.dataset.tool)")) == {
                "atomec",
                "singularity-eos",
                "m-aneos",
                "feos",
                "material-eos",
                "optab",
                "fac",
                "optics-prt",
                "mitsuba-polarized",
                "quantum-espresso",
            }
            search.fill("fac")
            expect(visible).to_have_count(1)
            expect(visible).to_have_attribute("data-tool", "fac")
            expect(available_dividers).to_have_count(1)
            expect(available_dividers.first.locator(".tool-category-count")).to_have_text("1")
            visible.click()
            expect(page.locator("#tool-details-dialog")).to_contain_text(
                "Relativistic atomic structure and rates"
            )
            page.keyboard.press("Escape")
            search.fill("feos")
            expect(visible).to_have_count(1)
            expect(visible).to_have_attribute("data-tool", "feos")
            visible.click()
            expect(page.locator("#tool-details-dialog")).to_contain_text(
                "QEOS thermodynamics"
            )
            page.keyboard.press("Escape")
            search.fill("material eos builder")
            expect(visible).to_have_count(1)
            expect(visible).to_have_attribute("data-tool", "material-eos")
            visible.click()
            expect(page.locator("#tool-details-dialog")).to_contain_text(
                "FLASH thermodynamic tables"
            )
            page.keyboard.press("Escape")
            search.fill("")
            page.get_by_role("button", name="Installed", exact=True).click()
            expect(page.locator("#tool-search-empty")).to_be_visible()
            expect(page.locator("#tool-results-count")).to_have_text(
                f"0 of {len(catalog) + 1} tools"
            )
            page.get_by_role("button", name="Clear filters").click()
            expect(search).to_be_focused()
            expect(visible).to_have_count(len(catalog) + 1)

            # Connected Windows applications appear under "Connected tools".
            category.select_option("Connected tools")
            expect(visible).to_have_count(4)
            assert set(visible.evaluate_all("nodes => nodes.map(n => n.dataset.tool)")) == {
                "cst",
                "solidworks",
                "zemax",
                "custom-spectrometer",
            }
            search.fill("zemax")
            expect(visible).to_have_count(1)
            expect(visible).to_have_attribute("data-tool", "zemax")
            visible.click()
            expect(page.locator("#tool-details-dialog")).to_contain_text(
                "ZOS-API analysis with physics oracles"
            )
            page.keyboard.press("Escape")
            search.fill("")
            category.select_option("all")
            expect(visible).to_have_count(len(catalog) + 1)

            # Included tools have details too, with no installer offered.
            search.fill("numpy")
            opener = page.get_by_role("button", name="View Python research stack details")
            opener.focus()
            opener.press("Enter")
            dialog = page.locator("#tool-details-dialog")
            expect(dialog).to_contain_text("NumPy, SciPy, pandas")
            expect(page.locator("#tool-detail-action")).to_be_hidden()
            page.keyboard.press("Escape")
            expect(opener).to_be_focused()
            search.fill("nothing-matches-<script>")
            expect(page.locator("#tool-search-empty")).to_be_visible()
            page.get_by_role("button", name="Clear filters").click()

            # Background polling preserves filters; installation updates move a card
            # out of the filtered shelf without closing its progress dialog.
            page.get_by_role("button", name="Available to add", exact=True).click()
            category.select_option("CAD & simulation")
            expect(visible).to_have_count(5)
            assert set(visible.evaluate_all("nodes => nodes.map(n => n.dataset.tool)")) == {
                "freecad",
                "gmsh",
                "elmer",
                "mujoco-mbd",
                "cad-fem",
            }
            category.select_option("Materials & radiation")
            search.fill("atomec")
            page.evaluate("refreshTools()")
            expect(search).to_have_value("atomec")
            expect(category).to_have_value("Materials & radiation")
            expect(visible).to_have_count(1)
            visible.click(position={"x": 15, "y": 15})
            expect(dialog).to_be_visible()
            install_button = dialog.get_by_role("button", name="Install", exact=True)
            if read_only:
                expect(page.locator("#tool-collection-note")).to_contain_text(
                    "Read-only workspace"
                )
                expect(install_button).to_be_disabled()
                expect(
                    dialog.get_by_role("button", name="Check existing install", exact=True)
                ).to_be_disabled()
                assert installs == []
            else:
                install_button.click()
                expect(
                    dialog.get_by_role("button", name="Installing…", exact=True)
                ).to_be_disabled()
                expect(dialog.locator(".tool-console-log")).to_contain_text(
                    "Preparing installation"
                )
                expect(
                    page.locator('#active-tool-grid [data-tool="atomec"]')
                ).to_be_visible()
                page.wait_for_function("() => !state.toolStarting.size && !state.toolPolling")
                assert installs == [{"name": "atomec", "action": "install"}]
                tool = next(t for t in catalog if t["id"] == "atomec")
                tool.update(installed=True, state="installed", readiness="passed")
                tool["operation"]["running"] = False
                page.evaluate("pollToolProgress()")
                expect(dialog).to_be_visible()
                expect(
                    dialog.get_by_role("button", name="Check readiness")
                ).to_be_enabled()
                expect(visible).to_have_count(0)
            page.keyboard.press("Escape")
            search.fill("")
            category.select_option("all")
            page.get_by_role("button", name="All tools", exact=True).click()

            if not read_only:
                maybe_screenshot(page, screenshots / "catalog-desktop.png", full_page=True)
                page.evaluate("WorkspaceTheme.set('dark')")
                maybe_screenshot(page, screenshots / "catalog-dark.png", full_page=True)
                page.evaluate("WorkspaceTheme.set('light')")
            page.set_viewport_size({"width": 390, "height": 844})
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            if not read_only:
                maybe_screenshot(page, screenshots / "catalog-mobile.png", full_page=True)
            page.locator('[data-tool="flash"]').click()
            expect(dialog).to_be_visible()
            box = dialog.bounding_box()
            assert box["x"] >= 0 and box["x"] + box["width"] <= 390
            assert box["y"] >= 0 and box["y"] + box["height"] <= 844
            if not read_only:
                maybe_screenshot(page, screenshots / "details-mobile.png")
            assert not errors
        finally:
            context.close()


def test_attention_card_opens_setup_without_installing_or_creating_a_simulation(
    tmp_path, monkeypatch, chromium_browser
):
    from playwright.sync_api import expect

    from conjecture_solver.attention_cli import catalogue_card

    app = SimjectureWebApplication(runs_root=tmp_path / "runs", scan_roots=(tmp_path,))
    card = catalogue_card() | dict(installed=False, state="available")
    monkeypatch.setattr(app.workspace, "catalogue", lambda: [card])
    installations = []
    monkeypatch.setattr(
        app.workspace, "start_install", lambda payload: installations.append(payload)
    )
    with serve_http(app) as base:
        context = chromium_browser.new_context(viewport={"width": 1440, "height": 1000})
        try:
            page = context.new_page()
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.goto(f"{base}/workspace#tools")
            page.locator('[data-tool="conjecture-1"]').click()
            expect(page.locator("#tool-details-dialog")).to_be_visible()
            expect(page.locator("#tool-details-body")).to_contain_text("Shadow mode")
            assert page.locator("#tool-detail-options button").count() == 0
            page.evaluate(
                "() => { window.opened=[]; window.open=(...args)=>window.opened.push(args); }"
            )
            page.get_by_role("button", name="Setup guide", exact=True).click()
            assert page.evaluate("opened[0][0]") == card["documentation_url"]
            assert installations == [] and not errors
        finally:
            context.close()
