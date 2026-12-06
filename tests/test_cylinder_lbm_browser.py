import json
import re

import pytest

from tests.conftest import serve_asgi


@pytest.mark.parametrize("general_execution", [True, False])
def test_hosted_cylinder_card_credit_custom_study_and_benchmark(
    tmp_path, general_execution, chromium_browser
):
    from playwright.sync_api import expect

    from tests.test_public_workspace import app as factory

    app = factory.__wrapped__(tmp_path)
    registry = tmp_path / "tools.json"
    registry.write_text(
        json.dumps(
            {
                "tools": [
                    {
                        "id": "lbm-cylinder",
                        "family": "lbm",
                        "name": "Cylinder wake · Re=100",
                        "scope": "2D isothermal MRT-LBM",
                        "qualification": "Runtime fixture",
                        "qualified": True,
                        "parameters": {},
                    }
                ]
            }
        )
    )
    with serve_asgi(
        app,
        before_start=lambda origin: (tmp_path / "settings.json").write_text(
            json.dumps(
                {
                    "public_origin": origin,
                    "tools_registry": str(registry),
                    "executor_qualified": general_execution,
                }
            )
        ),
    ) as origin:
        context = chromium_browser.new_context(viewport={"width": 1440, "height": 1000})
        try:
            page = context.new_page()
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.goto(origin + "/#tools")
            card = page.locator('[data-tool="warp-lbm"]')
            expect(card).to_be_visible()
            expect(page.locator("#tool-collection-note")).to_contain_text(
                "Your administrator chooses and maintains"
            )
            expect(page.locator("#available-tool-section")).to_be_hidden()
            expect(page.locator("#tool-availability-filters")).to_be_hidden()
            expect(page.locator("#connect-research-tool")).to_be_hidden()
            expect(page.locator("#tools-machines-help")).to_be_hidden()
            search = page.get_by_role("searchbox", name="Search research tools")
            search.fill("Re=100")
            expect(page.locator(".research-tool-card:visible")).to_have_count(1)
            if general_execution:
                expect(card).to_contain_text("Zifei Meng")
            card.click()
            dialog = page.locator("#tool-details-dialog")
            expect(page.locator("#tool-detail-action")).to_be_hidden()
            assert dialog.get_by_role("button", name="Check installed").count() == 0
            choice = dialog.get_by_role("combobox")
            assert choice.input_value() == ("custom-study" if general_execution else "lbm-cylinder")
            assert choice.locator("option[value='custom-study']").count() == int(general_execution)
            choice.select_option("lbm-cylinder")
            expect(dialog.get_by_role("button", name="Run preset")).to_be_visible()
            expect(
                page.get_by_role("link", name="Contributed by Zifei Meng")
            ).to_have_attribute("href", "https://github.com/ZifeiMengSPH")
            page.evaluate("refreshTools()")
            assert choice.input_value() == "lbm-cylinder"
            dialog.get_by_role("button", name="Prepare benchmark").click()
            expect(dialog).not_to_be_visible()
            expect(page.locator("#chat-input")).to_have_value(
                re.compile(r"Prepare an autonomous.*Hold downstream distance at 40D")
            )
            with app.state.store.connect() as db:
                assert db.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 0

            if general_execution:
                page.get_by_role("button", name="Research tools", exact=True).click()
                card.click()
                dialog.get_by_role("combobox").select_option("custom-study")
                dialog.get_by_role("button", name="Prepare in chat").click()
                expect(dialog).not_to_be_visible()
                expect(page.locator("#chat-input")).to_have_value(
                    re.compile("Help me set up a custom Cylinder flow")
                )

            # A permitted preset still queues through the hosted endpoint.
            page.get_by_role("button", name="Research tools", exact=True).click()
            card.click()
            dialog.get_by_role("combobox").select_option("lbm-cylinder")
            dialog.get_by_role("button", name="Run preset").click()
            expect(dialog).not_to_be_visible()
            expect(page.locator("#project-title")).to_have_text("Cylinder wake · Re=100")
            with app.state.store.connect() as db:
                assert db.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 1
            assert errors == []
        finally:
            context.close()
