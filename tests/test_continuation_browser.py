"""Exercise visible continuation and steering entry points with a real browser."""

import time
from pathlib import Path
from types import SimpleNamespace

from conjecture_solver.research_continuation import steering
from conjecture_solver.research_service import ResearchService, put
from conjecture_solver.web.application import SimjectureWebApplication
from tests.conftest import maybe_screenshot, serve_http
from tests.test_workspace import _provider_server as _provider_server
from tests.test_workspace import connect
from tests.test_workspace import provider as provider


def test_monitor_to_continuation_draft_and_steering(
    tmp_path, provider, monkeypatch, chromium_browser
):
    parent = ResearchService.create(
        tmp_path / "old-study", "Does magnetic work explain the radiation?"
    )
    parent.freeze_protocol("Independent flux accounting is required.")
    (parent.work / "calculation.py").write_text("print(1)\n")
    (parent.root / "supervisor").mkdir()
    put(parent.root / "supervisor/state.json", {"status": "paused", "deadline": time.time() + 3600})
    app = SimjectureWebApplication(
        initial_run=parent.root, scan_roots=(tmp_path,), runs_root=tmp_path / "runs"
    )
    connect(app.workspace, provider[0])
    token = app.registry.register(parent.root)
    monkeypatch.setattr(
        "conjecture_solver.mvp_launch.start_managed_campaign",
        lambda plan: SimpleNamespace(close=lambda: None),
    )
    errors: list[str] = []
    with serve_http(app) as base:
        context = chromium_browser.new_context(viewport={"width": 1440, "height": 1050})
        context.add_init_script("globalThis.__SIMJECTURE_TEST_POLL_MS__ = 50;")
        context.on("page", lambda p: p.on("pageerror", lambda error: errors.append(str(error))))
        page = context.new_page()
        try:
            page.goto(base + f"/monitor?campaign={token}", wait_until="domcontentloaded")
            page.get_by_role("link", name="Send guidance", exact=True).click()
            page.get_by_label("Guidance for the agent").fill("Measure boundary flux independently.")
            page.get_by_role("button", name="Send guidance", exact=True).click()
            page.get_by_text("Guidance queued for the next agent checkpoint.").wait_for()
            assert steering(parent.root)[0]["message"] == "Measure boundary flux independently."
            # Expired parents remain continuable, without altering their deadline.
            expired = parent.manifest | {"deadline": time.time() - 2}
            put(parent.root / "research.json", expired)
            put(
                parent.root / "supervisor/state.json",
                {"status": "paused_external_error", "deadline": expired["deadline"]},
            )
            original = (parent.root / "research.json").read_bytes()
            page.goto(base + f"/monitor?campaign={token}", wait_until="domcontentloaded")
            page.get_by_role("link", name="Continue investigation", exact=True).click()
            page.get_by_label("What should the next phase investigate?").fill(
                "Resolve axial modes and compare energy pathways."
            )
            page.get_by_label("New wall-time budget (hours)").fill("2")
            page.get_by_role("button", name="Prepare directly", exact=True).click()
            page.locator("#prepared-brief").wait_for(state="visible")
            assert page.locator("#brief-hours").input_value() == "2"
            assert (
                page.locator("#brief-constraints").input_value()
                == "Resolve axial modes and compare energy pathways."
            )
            page.get_by_role("link", name="Continuation phase", exact=False).wait_for()
            project = app.workspace.projects()[0]
            assert project["continuation_draft"]["files"] == ["calculation.py"]
            assert (parent.root / "research.json").read_bytes() == original
            assert len(project["studies"]) == 0  # Review first; preparing is not launching.
            shots = Path("artifacts/workspace-preview")
            maybe_screenshot(page, shots / "continuation-proposal.png", full_page=True)
            page.locator("#start-prepared-study").click()
            page.get_by_text(
                "Autonomous study started. You can close this page and return later."
            ).wait_for()
            saved = app.workspace.project(project["id"])
            assert len(saved["studies"]) == 1
            child = ResearchService(saved["studies"][0]["path"])
            assert child.manifest["continuation"]["parent"] == str(parent.root)
            assert (child.work / "inherited/calculation.py").read_text() == "print(1)\n"
            assert child.manifest["deadline"] > time.time() + 7100
            composer = page.locator(".study-live-composer")
            composer.locator(".study-live-composer-input").fill(
                "Preserve the uniform baseline as a control."
            )
            # Clear the already-asserted transient toast so it does not stall pointer hit-testing.
            page.evaluate("document.getElementById('toast').hidden = true")
            composer.locator(".study-live-composer-send").click()
            page.locator(
                '.study-msg-pack[data-pack-kind="guidance"]',
                has_text="Preserve the uniform baseline as a control.",
            ).wait_for(state="visible")
            page.evaluate("window.WorkspacePanels?.set?.('right', false)")
            page.locator('#inspector-tabs wa-tab[panel="study"]').click()
            study_panel = page.locator("#study-tab-slot .study-panel")
            study_panel.get_by_text("Operator guidance (1 queued)", exact=True).click()
            study_panel.get_by_text(
                "Preserve the uniform baseline as a control.", exact=True
            ).wait_for()
            assert steering(child.root)[0]["delivered_at"] is None
            maybe_screenshot(page, shots / "study-guidance.png", full_page=True)
            assert not errors
        finally:
            context.close()


def test_prepare_with_agent_opens_chat_and_generates_linked_brief(
    tmp_path, provider, chromium_browser
):
    parent = ResearchService.create(tmp_path / "parent", "Q: distinguish physical energy pathways")
    (parent.work / "reader.py").write_text('print("reader")\n')
    app = SimjectureWebApplication(
        initial_run=parent.root, scan_roots=(tmp_path,), runs_root=tmp_path / "runs"
    )
    connect(app.workspace, provider[0])
    token = app.registry.register(parent.root)
    errors: list[str] = []
    try:
        with serve_http(app) as base:
            context = chromium_browser.new_context(viewport={"width": 1440, "height": 1050})
            context.add_init_script("globalThis.__SIMJECTURE_TEST_POLL_MS__ = 50;")
            context.on("page", lambda p: p.on("pageerror", lambda e: errors.append(str(e))))
            page = context.new_page()
            try:
                page.goto(f"{base}/monitor?campaign={token}", wait_until="domcontentloaded")
                page.get_by_role("link", name="Continue investigation", exact=True).click()
                dialog = page.locator("dialog.research-action-dialog")
                dialog.wait_for(state="visible")
                assert dialog.get_by_role("button", name="Cancel", exact=True).is_visible()
                assert dialog.get_by_role(
                    "button", name="Prepare directly", exact=True
                ).is_visible()
                page.get_by_label("New wall-time budget (hours)").fill("3")
                dialog.get_by_role("button", name="Prepare with agent", exact=True).click()
                page.locator("#interactive-panel").wait_for(state="visible")
                page.get_by_text(
                    "The calculation and editable study brief are ready.", exact=True
                ).wait_for(timeout=40000)
                page.locator("#continuation-parent-link").wait_for(state="visible")
                page.get_by_role("button", name="Autonomous study", exact=True).click()
                page.locator("#prepared-brief").wait_for(state="visible")
                assert page.locator("#prepared-heading").inner_text() == "CONTINUATION PROPOSAL"
                project = app.workspace.projects()[0]
                assert project["continuation_draft"]["parent"] == str(parent.root)
                assert not project["studies"]
                assert (
                    Path(project["path"]) / "files" / project["continuation_draft"]["context_file"]
                ).exists()
                maybe_screenshot(
                    page,
                    Path("artifacts/workspace-preview/agent-continuation-brief.png"),
                    full_page=True,
                )
                assert not errors
            finally:
                context.close()
    finally:
        for project in app.workspace.projects():
            app.workspace.stop(project["id"])
