"""Visible machine preparation and study pool selection, without a model call."""

import json
import re
import time
from pathlib import Path

import httpx
import pytest

from conjecture_solver.execution import probe_execution_backend
from conjecture_solver.web.application import SimjectureWebApplication
from tests.conftest import maybe_screenshot, serve_http


def test_machine_page_prepares_worker_and_preserves_study_selection(tmp_path, chromium_browser):
    from playwright.sync_api import expect

    if not probe_execution_backend("bubblewrap")["available"]:
        pytest.skip("Numerical launcher needs Bubblewrap namespaces")
    app = SimjectureWebApplication(scan_roots=(tmp_path,), runs_root=tmp_path / "runs")
    errors: list[str] = []
    with serve_http(app) as base:
        context = chromium_browser.new_context(viewport={"width": 1440, "height": 1100})
        context.add_init_script("globalThis.__SIMJECTURE_TEST_POLL_MS__ = 50;")
        context.on("page", lambda p: p.on("pageerror", lambda error: errors.append(str(error))))
        page = context.new_page()
        try:
            page.goto(f"{base}/workspace#machines", wait_until="domcontentloaded")
            page.locator("#register-local-worker").click()
            card = page.locator('[data-machine="local"]')
            expect(card).to_contain_text("Online", timeout=30000)
            project = app.workspace.create({"name": "Pool proposal"})
            app.workspace.save_brief(
                project["id"],
                {
                    "question": "A finite pool fixture",
                    "success_criteria": "Verified numerical data",
                    "constraints": "Local worker only",
                    "machine_ids": ["local"],
                },
            )
            page.goto(
                f"{base}/workspace#project={project['id']}&view=autonomous",
                wait_until="domcontentloaded",
            )
            expect(page.locator("#prepared-details")).to_contain_text("local")
            expect(page.locator("#study-machines")).to_have_values(["local"])
            from conjecture_solver.research_service import ResearchService

            parent = ResearchService.create(
                tmp_path / "parent",
                "Worker-pool continuation",
                execution_pool=app.workspace.machine_registry.freeze(["local"]),
            )
            continuation = app.workspace.prepare_continuation(
                {
                    "campaign": app.registry.register(parent.root),
                    "guidance": "Test a new regime",
                    "hours": 1,
                    "files": [],
                },
                app,
            )
            followup = app.workspace.project(continuation["project"])
            assert followup["brief"]["machine_ids"] == ["local"]
            # Agent-prepared drafts inherit the same pool unless explicitly changed.
            app.workspace.save_brief(
                continuation["project"],
                {
                    "question": "A refined question",
                    "success_criteria": "Verified controls",
                    "constraints": "Original pool",
                    "hours": 1,
                },
            )
            assert app.workspace.project(continuation["project"])["brief"]["machine_ids"] == [
                "local"
            ]
            page.locator('[data-view="machines"]').click()
            expect(page.locator("#machine-grid")).to_contain_text("Online")
            maybe_screenshot(page, Path("artifacts/ssh-feature/machines-page.png"), full_page=True)
            assert not list(app.workspace.projects_root.glob("*/turns/*"))
            assert not errors
        finally:
            context.close()


def test_readonly_machine_api_has_no_provisioning_side_effects(tmp_path):
    app = SimjectureWebApplication(
        scan_roots=(tmp_path,), runs_root=tmp_path / "runs", allow_mutations=False
    )
    with serve_http(app) as url:
        boot = httpx.get(url + "/api/workspace/bootstrap").json()
        assert httpx.get(url + "/api/workspace/machines").json()["machines"] == []
        response = httpx.post(
            url + "/api/workspace/save-machine",
            json={"id": "test", "host": "example.invalid", "root": "/tmp/test"},
            headers={"X-Simjecture-Token": boot["control_token"]},
        )
        assert response.status_code == 403
        assert not app.workspace.machine_registry.root.exists()


def test_two_field_dialog_and_advanced_settings_persist_without_model_calls(
    tmp_path, monkeypatch, chromium_browser
):
    from playwright.sync_api import expect

    from conjecture_solver.execution_pool import MachineRegistry
    from conjecture_solver.worker_protocol import load, private_put

    prepared = []

    def prepare(registry, identifier):
        prepared.append(identifier)
        private_put(
            registry.root / "preparation" / identifier / "state.json", {"status": "working"}
        )
        return {"message": "Fixture preparation started"}

    monkeypatch.setattr(MachineRegistry, "start_prepare", prepare)
    app = SimjectureWebApplication(scan_roots=(tmp_path,), runs_root=tmp_path / "runs")
    # Only this fixture's SSH endpoint is synthetic.
    app.workspace.poll_machine_availability = lambda: None
    errors: list[str] = []
    with serve_http(app) as base:
        context = chromium_browser.new_context(viewport={"width": 1440, "height": 1000})
        context.add_init_script("globalThis.__SIMJECTURE_TEST_POLL_MS__ = 50;")
        context.on("page", lambda p: p.on("pageerror", lambda e: errors.append(str(e))))
        page = context.new_page()
        try:
            page.goto(f"{base}/workspace#machines", wait_until="domcontentloaded")
            page.get_by_role("button", name="Add machine", exact=True).click()
            assert page.locator("#machine-form input:visible").count() == 2
            page.locator("#machine-address").fill("ssh -p 23 root@fixture.example")
            page.locator("#machine-password").fill("fixture-only-secret")
            page.locator("#save-machine").click()
            expect(page.locator("#machine-dialog")).not_to_be_visible()
            card = page.locator("[data-machine]").first
            expect(card).to_contain_text("Preparing")
            records = app.workspace.machine_registry.catalogue()
            assert len(records) == 1
            record = records[0]
            identifier = record["machine"]["id"]
            assert record["machine"]["automatic_setup"]["execution_backend"] == "auto"
            assert record["has_password"] and "fixture-only-secret" not in json.dumps(records)
            assert prepared == [identifier]
            card.get_by_role("button", name="Settings", exact=True).click()
            assert page.locator("#machine-form input:visible").count() == 2
            page.locator("#machine-advanced > summary").click()
            page.locator("#machine-label-input").fill("My P40")
            page.locator("#machine-memory").fill("6144")
            page.locator("#machine-gpus").fill("none")
            page.locator("#save-machine").click()
            expect(card).to_contain_text("My P40")
            saved = app.workspace.machine_registry.machine(identifier)
            assert saved.automatic_setup.memory_mb == 6144 and saved.automatic_setup.gpu_ids == []
            private_put(
                app.workspace.machine_registry.root / "preparation" / identifier / "state.json",
                {"status": "ready"},
            )
            profile = load(app.workspace.machine_registry.path(identifier))
            profile["availability"] = {
                "online": True,
                "status": "ready",
                "checked_at": time.time(),
            }
            private_put(app.workspace.machine_registry.path(identifier), profile)
            expect(card).to_contain_text("Online")
            card.get_by_role("button", name="Prepare with agent", exact=True).click()
            expect(page.locator("#chat-input")).to_have_value(
                re.compile(".*execution_machines.*", re.DOTALL)
            )
            assert not list(app.workspace.projects_root.glob("*/turns/*"))
            assert not errors
        finally:
            context.close()
