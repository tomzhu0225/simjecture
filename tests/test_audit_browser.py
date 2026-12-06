"""Visible recovery and usage details from the stagnation-audit fixes."""

import time
from pathlib import Path

from conjecture_solver.research_service import ResearchService, put
from tests.conftest import make_web_app, maybe_screenshot, serve_http


def test_monitor_shows_credit_recovery_usage_and_alternative_instruments(
    tmp_path, chromium_browser
):
    from playwright.sync_api import expect

    study = ResearchService.create(tmp_path / "study", "An audit UI fixture", wall_seconds=3600)
    study.freeze_requirements({"required_capability_prefixes": ["flash-", "warpx-"]})
    manifest = study.manifest | {"capability_hashes": {"flash-fixture": "abc"}}
    put(study.root / "research.json", manifest)
    (study.root / "supervisor").mkdir()
    put(
        study.root / "supervisor/state.json",
        dict(
            status="paused_external_error",
            backend="builtin",
            model="fixture",
            mode="minimal",
            updated_at=time.time(),
            deadline=manifest["deadline"],
            last_error="Provider quota failure",
            provider_error_category="quota",
            provider_attention="Provider quota exhausted. Restore credit, then resume this study.",
            provider_wait_seconds=120,
            usage_by_thread={
                "turn-00001": dict(
                    input_tokens=1000,
                    output_tokens=20,
                    cached_input_tokens=0,
                    reasoning_output_tokens=0,
                    requests=2,
                    requests_without_usage=1,
                    cache_usage_complete=False,
                    reasoning_usage_complete=False,
                )
            },
        ),
    )
    app = make_web_app(tmp_path, initial_run=study.root, runs_root=tmp_path / "runs")
    token = app.registry.register(study.root)
    errors = []
    with serve_http(app) as base:
        context = chromium_browser.new_context(viewport={"width": 1440, "height": 1100})
        try:
            page = context.new_page()
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.goto(f"{base}/monitor?campaign={token}")
            expect(page.locator("#research-trace")).to_contain_text("Restore credit")
            expect(page.locator("#research-trace")).to_contain_text("2 tracked requests")
            expect(page.locator("#research-trace")).to_contain_text("any of flash- or warpx-")
            expect(page.locator("#token-breakdown")).to_contain_text("Not fully reported")
            shots = Path("artifacts/release-0.5.3rc1")
            page.locator("#trace-title").scroll_into_view_if_needed()
            maybe_screenshot(page, shots / "usage-and-recovery.png")
            assert not errors
        finally:
            context.close()
