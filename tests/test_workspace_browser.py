"""Browser acceptance checks. Install Playwright + Chromium to run locally."""

import json
import shlex
import threading
from pathlib import Path

import pytest

from conjecture_solver.web.application import SimjectureWebApplication
from conjecture_solver.web.server import create_server
from tests.test_workspace import provider as protocol_provider


@pytest.fixture
def provider():
    yield from protocol_provider.__wrapped__()


@pytest.mark.parametrize("width", [1440, 850])
def test_browser_bulk_model_update_is_opt_in(tmp_path, provider, width):
    playwright = pytest.importorskip("playwright.sync_api")
    url, _requests = provider
    app = SimjectureWebApplication(runs_root=tmp_path, scan_roots=(tmp_path,))
    app.workspace.save_api(dict(base_url=url, api_key="test-secret"))
    agent = dict(backend="builtin", model="fixture-model", reasoning_effort="high")
    first = app.workspace.create(dict(name="First chat", agent=agent))
    second = app.workspace.create(dict(name="Second chat", agent=agent))
    server = create_server(app, port=0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        with playwright.sync_playwright() as runtime:
            browser = runtime.chromium.launch(headless=True)
            page = browser.new_page(viewport={"width": width, "height": 720})
            page.set_default_timeout(8000)
            page.goto(f"http://127.0.0.1:{server.server_port}/workspace#project={first['id']}")
            page.locator("#conversation-agent-picker").click()
            apply = page.locator("#apply-bulk-model")
            model = page.locator("#conversation-model")
            effort = page.locator("#conversation-effort")
            playwright.expect(apply).to_be_enabled()
            playwright.expect(apply).to_have_css("font-size", "12px")
            assert apply.evaluate("(b) => b.scrollWidth <= b.clientWidth")
            with page.expect_response(lambda response: "/api/workspace/agent" in response.url):
                model.select_option("fixture-alternate")
            assert app.workspace.project(second["id"])["agent"] == agent

            effort.select_option("low")
            model.select_option("__custom__")
            page.locator("#custom-model").fill("fixture-new")
            apply.click()
            page.get_by_role("button", name="Second chat", exact=True).click()
            page.locator("#conversation-agent-picker").click()
            playwright.expect(page.locator("#custom-model")).to_have_value("fixture-new")
            playwright.expect(effort).to_have_value("low")
            page.reload()
            page.locator("#conversation-agent-picker").click()
            playwright.expect(page.locator("#custom-model")).to_have_value("fixture-new")
            playwright.expect(effort).to_have_value("low")
    finally:
        server.shutdown()
        server.server_close()


def test_browser_send_from_open_tab_preserves_bulk_update(tmp_path, provider, monkeypatch):
    playwright = pytest.importorskip("playwright.sync_api")
    url, _requests = provider
    app = SimjectureWebApplication(runs_root=tmp_path, scan_roots=(tmp_path,))
    app.workspace.save_api(dict(base_url=url, api_key="test-secret"))
    original = dict(backend="builtin", model="fixture-model", reasoning_effort="high")
    first = app.workspace.create(dict(name="First chat", agent=original))
    second = app.workspace.create(dict(name="Second chat", agent=original))
    monkeypatch.setattr("conjecture_solver.web.workspace.spawn", lambda *args: {})
    server = create_server(app, port=0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    origin = f"http://127.0.0.1:{server.server_port}"
    try:
        with playwright.sync_playwright() as runtime:
            browser = runtime.chromium.launch(headless=True)
            context = browser.new_context()
            first_tab, second_tab = context.new_page(), context.new_page()
            for page, project in ((first_tab, first), (second_tab, second)):
                page.goto(f"{origin}/workspace#project={project['id']}")
                playwright.expect(page.locator("#conversation-model")).to_have_value(
                    "fixture-model"
                )

            # Reproduce sending before the second tab receives the next project poll.
            stale_project = app.workspace.project(second["id"])
            project_url = f"{origin}/api/workspace/project?id={second['id']}"
            second_tab.route(project_url, lambda route: route.fulfill(json=stale_project))
            first_tab.locator("#conversation-agent-picker").click()
            first_tab.locator("#conversation-model").select_option("fixture-alternate")
            first_tab.locator("#conversation-effort").select_option("low")
            first_tab.locator("#apply-bulk-model").click()
            playwright.expect(first_tab.locator("#toast")).to_contain_text(
                "updated for all conversations"
            )
            expected = original | dict(model="fixture-alternate", reasoning_effort="low")
            assert app.workspace.project(second["id"])["agent"] == expected
            playwright.expect(second_tab.locator("#conversation-model")).to_have_value(
                "fixture-model"
            )
            second_tab.locator("#chat-input").fill("Continue with the current model.")
            with second_tab.expect_response(f"{origin}/api/workspace/message") as sent:
                second_tab.locator("#send-message").click()
            assert sent.value.ok
            assert app.workspace.project(second["id"])["agent"] == expected
            (request,) = (app.workspace.directory(second["id"]) / "turns").glob("*/request.json")
            assert json.loads(request.read_text())["agent"] == expected

            second_tab.unroute(project_url)
            playwright.expect(second_tab.locator("#conversation-model")).to_have_value(
                "fixture-alternate"
            )
            playwright.expect(second_tab.locator("#conversation-effort")).to_have_value("low")
    finally:
        server.shutdown()
        server.server_close()


def test_browser_setup_chat_files_and_autonomous_handoff(tmp_path, provider):
    playwright = pytest.importorskip("playwright.sync_api")
    url, _requests = provider
    app = SimjectureWebApplication(runs_root=tmp_path, scan_roots=(tmp_path,))
    server = create_server(app, port=0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    screenshots = Path(__file__).resolve().parents[1] / "artifacts/workspace-preview"
    screenshots.mkdir(parents=True, exist_ok=True)
    errors = []
    try:
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page = browser.new_page(viewport={"width": 1440, "height": 1000})
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.goto(f"http://127.0.0.1:{server.server_port}")
            page.locator("#connection-button").click()
            page.locator("#base-url").fill(url)
            page.locator("#api-key").fill("test-secret")
            assert page.locator("#model").count() == 0
            page.get_by_role("button", name="Save API connection").click()
            page.get_by_text(
                "API connection saved. Choose its model in a conversation.", exact=True
            ).first.wait_for()
            assert page.locator("#api-key").input_value() == ""
            page.locator("#new-project").click()
            assert page.locator("#quick-start #home-backend").count() == 1
            page.locator("#home-agent-picker").click()
            page.locator("#home-backend").select_option("builtin")
            page.locator("#home-model option[value='fixture-model']").wait_for(state="attached")
            page.locator("#home-model").select_option("fixture-model")
            page.locator("#home-effort").select_option("high")
            page.keyboard.press("Escape")
            page.locator("#first-request").fill("Grill me to prepare an autonomous investigation.")
            page.locator("#first-request").press("Shift+Enter")
            assert page.locator("#first-request").input_value().endswith("\n")
            assert len(app.workspace.projects()) == 0
            page.screenshot(path=str(screenshots / "overview.png"), full_page=True)
            page.locator("#first-request").press("Enter")
            page.get_by_text(
                "What question should we test, and what time budget should I use?", exact=True
            ).wait_for(timeout=40000)
            playwright.expect(page.locator("#send-message")).to_be_enabled(timeout=40000)
            assert page.locator(".composer-bottom #conversation-backend").count() == 1
            route_box = page.locator("#conversation-agent-picker").bounding_box()
            send_box = page.locator("#send-message").bounding_box()
            assert (
                abs(
                    (route_box["y"] + route_box["height"] / 2)
                    - (send_box["y"] + send_box["height"] / 2)
                )
                < 20
            )
            page.locator("#chat-input").fill("Calculate and prepare a counterexample study.")
            page.locator("#chat-input").press("Shift+Enter")
            assert page.locator("#chat-input").input_value().endswith("\n")
            page.locator("#chat-input").dispatch_event(
                "keydown", {"key": "Enter", "isComposing": True}
            )
            assert page.locator("#messages .message.user").count() == 1
            page.locator("#chat-input").press("Enter")
            page.get_by_text(
                "The calculation and editable study brief are ready.", exact=True
            ).wait_for(timeout=40000)
            page.get_by_role("link", name="observations.txt", exact=True).wait_for()
            assert "grill-me" in page.locator("#project-path").text_content()
            page.screenshot(path=str(screenshots / "interactive.png"), full_page=True)
            page.reload()
            page.get_by_text(
                "The calculation and editable study brief are ready.", exact=True
            ).wait_for()
            page.locator("#conversation-model option[value='fixture-model']").wait_for(
                state="attached"
            )
            assert page.locator("#conversation-backend").input_value() == "builtin"
            assert page.locator("#conversation-model").input_value() == "fixture-model"
            assert page.locator("#conversation-effort").input_value() == "high"
            page.get_by_role(
                "link", name="Review autonomous study proposal", exact=False
            ).click()
            assert "view=autonomous" in page.url
            assert "Euler" in page.locator("#brief-question").input_value()
            assert not page.locator("#brief-question").is_visible()
            playwright.expect(page.locator("#study-preparation")).to_be_hidden()
            playwright.expect(page.locator("#study-stage")).to_contain_text("Proposal ready")
            assert page.locator("#breadcrumb").count() == 0
            page.locator("#prepared-question").wait_for()
            page.screenshot(path=str(screenshots / "study-brief.png"), full_page=True)
            page.locator("#brief-editor > summary").click()
            playwright.expect(page.locator("#solver-development")).to_be_checked()
            page.locator("#solver-development").uncheck()
            page.locator("#brief-form .advanced > summary").click()
            assert page.locator("#study-tools").input_value() == "auto"
            assert page.locator("#study-tools").is_visible()
            playwright.expect(page.locator("#research-director")).to_be_checked()
            page.locator("#research-director").uncheck()
            page.locator("#review-model").fill("fixture-model")
            page.locator("#review-effort").select_option("high")
            assert page.locator("#research-director").bounding_box()["width"] <= 20
            page.screenshot(
                path=str(screenshots / "research-director-settings.png"), full_page=True
            )
            page.locator("#brief-editor > summary").click()
            from conjecture_solver.execution import probe_execution_backend

            if probe_execution_backend("bubblewrap")["available"]:
                page.get_by_role("button", name="Start research ↗", exact=True).click()
                page.get_by_text("COMPLETED", exact=True).wait_for(timeout=90000)
                from conjecture_solver.web.workspace import load

                project = app.workspace.projects()[0]
                saved = load(app.workspace.directory(project["id"]) / "project.json")
                request = load(Path(saved["studies"][-1]["path"]) / "study-launch.json")["request"]
                assert request["director_enabled"] is False
                assert request["allow_solver_development"] is False
                assert request["judge_model"] == "fixture-model"
                assert request["judge_reasoning_effort"] == "high"
                page.get_by_text("Accepted: falsified.", exact=False).wait_for()
                page.get_by_text("Results, reports, and simulation files", exact=True).click()
                page.get_by_role("link", name="result.json", exact=False).first.wait_for()
                page.screenshot(path=str(screenshots / "accepted-result.png"), full_page=True)
            page.get_by_role("button", name="Interactive", exact=True).click()
            if probe_execution_backend("bubblewrap")["available"]:
                page.get_by_text(
                    "The completed study found a reviewed counterexample.", exact=True
                ).wait_for(timeout=30000)
                playwright.expect(page.locator("#send-message")).to_be_enabled(timeout=30000)
            page.locator("#conversation-agent-picker").click()
            page.locator("#conversation-model").select_option("fixture-alternate")
            playwright.expect(page.locator("#agent-switch-warning")).to_be_visible()
            playwright.expect(page.locator("#agent-switch-warning")).to_contain_text("cache reuse")
            page.get_by_role("button", name="Dismiss session warning").click()
            playwright.expect(page.locator("#agent-switch-warning")).to_be_hidden()
            page.evaluate("renderProject()")
            playwright.expect(page.locator("#agent-switch-warning")).to_be_hidden()
            page.locator("#conversation-agent-picker").click()
            page.locator("#conversation-model").select_option("fixture-model")
            playwright.expect(page.locator("#agent-switch-warning")).to_be_hidden()
            page.locator("#conversation-model").select_option("fixture-alternate")
            playwright.expect(page.locator("#agent-switch-warning")).to_be_visible()
            page.locator("#conversation-model").select_option("fixture-model")
            playwright.expect(page.locator("#agent-switch-warning")).to_be_hidden()
            page.get_by_role("button", name="Research tools", exact=True).click()
            page.get_by_role("heading", name="Python research stack").wait_for()
            assert "Included" in page.locator("#installed-tool-grid").inner_text()
            assert "Not installed" in page.locator("#available-tool-grid").inner_text()
            page.screenshot(path=str(screenshots / "tools.png"), full_page=True)
            page.set_viewport_size({"width": 390, "height": 844})
            page.goto(f"http://127.0.0.1:{server.server_port}/workspace#home")
            page.locator("#first-request").wait_for()
            assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
            page.screenshot(path=str(screenshots / "mobile.png"), full_page=True)
            assert errors == []
            browser.close()
    finally:
        server.shutdown()
        server.server_close()


def test_rich_chat_and_simulation_side_monitor(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    app = SimjectureWebApplication(runs_root=tmp_path, scan_roots=(tmp_path,))
    project = app.workspace.create({"name": "Wave figures"})
    directory = app.workspace.directory(project["id"])
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" width="300" height="160">'
        '<path d="M0 140L80 40L160 100L300 20" stroke="purple" fill="none"/></svg>'
    )
    (directory / "files/wave.svg").write_text(svg)
    server = create_server(app, port=0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    errors = []
    try:
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page = browser.new_page(viewport={"width": 1440, "height": 1000})
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.context.grant_permissions(["clipboard-read", "clipboard-write"])
            base = f"http://127.0.0.1:{server.server_port}"
            page.goto(base + "/#project=" + project["id"])
            page.locator("#chat-input").wait_for()
            page.evaluate("() => customElements.whenDefined('wa-tab-group')")
            rich = r"""Inline $E=mc^2$ and \(\alpha_0\).

\[\frac{\partial u}{\partial t}=D\nabla^2 u\]

```python
print("wave")
# ![literal](wave.svg)
```

![Wave result](wave.svg)
"""
            page.evaluate(
                """([text, project]) => {
              const target = document.createElement('div'); target.id='rich-test';
              document.querySelector('#messages').append(target);
              WorkspaceRich.render(target, text, project);
            }""",
                [rich, app.workspace.project(project["id"])],
            )
            assert page.locator("#rich-test math").count() == 3
            assert page.locator("#rich-test .hljs-string").count() > 0
            assert page.locator("#rich-test code").inner_text().endswith("# ![literal](wave.svg)\n")
            assert page.locator("#rich-test figure").count() == 1
            figure = page.locator("#rich-test img")
            figure.scroll_into_view_if_needed()
            assert figure.evaluate("""img => new Promise((resolve, reject) => {
                if (img.complete) return resolve(img.naturalWidth > 0);
                const timer = setTimeout(() => reject(Error('Figure did not load')), 10000);
                img.addEventListener('load', () => {
                    clearTimeout(timer); resolve(img.naturalWidth > 0)
                }, {once:true});
                img.addEventListener('error', () => {
                    clearTimeout(timer); resolve(false)
                }, {once:true});
            })""")
            page.get_by_role("button", name="Copy code").click()
            playwright.expect(page.get_by_role("button", name="Copy code")).to_have_text("Copied")
            job = app.workspace.start_simulation(
                project["id"],
                dict(
                    name="Wave evolution",
                    command=(
                        "echo evolving; while [ ! -f continue ]; do sleep 0.1; done; "
                        "cp wave.svg result.svg; echo complete"
                    ),
                    timeout_seconds=45,
                ),
            )
            page.locator("#simulation-detail h3").filter(has_text="Wave evolution").wait_for(
                timeout=15000
            )
            playwright.expect(page.locator("#inspector-tabs")).to_have_attribute(
                "active", "simulations"
            )
            page.get_by_role("button", name="Stop run", exact=True).wait_for()
            (Path(job["work_directory"]) / "continue").touch()
            page.locator("#simulation-detail .live-console").filter(has_text="complete").wait_for(
                timeout=20000
            )
            page.locator("#simulation-detail a").filter(has_text="result.svg").wait_for()
            playwright.expect(page.locator("#simulation-detail .run-outputs")).to_contain_text(
                "result.svg"
            )
            playwright.expect(page.locator("#simulation-detail .run-outputs")).not_to_contain_text(
                "wave.svg"
            )
            assert not page.locator("#simulation-detail .run-inputs").evaluate("e => e.open")
            assert page.locator("#simulation-detail .run-inputs figure").count() == 0
            page.locator("#sidebar-run-list a").first.click()
            assert "simulation=" in page.url
            page.reload()
            page.locator("#simulation-detail h3").filter(has_text="Wave evolution").wait_for()
            assert "simulation=" + job["id"] in page.url
            assert page.locator("#interactive-panel").is_visible()
            command = app.workspace.start_simulation(
                project["id"],
                dict(name="Inspect environment", command="echo command-ready", kind="command"),
            )
            playwright.expect(page.locator("#command-count")).to_have_text("1", timeout=15000)
            playwright.expect(page.locator("#simulation-count")).to_have_text("1")
            playwright.expect(page.locator("#sidebar-run-list a")).to_have_count(1)
            playwright.expect(page.locator("#sidebar-run-list")).not_to_contain_text(
                "Inspect environment"
            )
            playwright.expect(page.locator("#inspector-tabs")).to_have_attribute(
                "active", "simulations"
            )
            page.locator('wa-tab[panel="commands"]').click()
            page.locator("#command-list a").click()
            assert "command=" + command["id"] in page.url
            page.reload()
            page.locator("#command-detail .live-console").filter(
                has_text="command-ready"
            ).wait_for()
            playwright.expect(page.locator("#command-detail .run-shared-files h4")).to_have_text(
                "Conversation files (shared)"
            )
            playwright.expect(page.locator("#inspector-tabs")).to_have_attribute(
                "active", "commands"
            )
            playwright.expect(page.locator("#simulation-list a")).to_have_count(1)
            page.locator("#sidebar-run-list a").click()
            page.locator("#simulation-detail h3").filter(has_text="Wave evolution").wait_for()
            original_width = page.locator(".conversation-column").bounding_box()["width"]
            page.get_by_role("button", name="Collapse left sidebar", exact=True).click()
            page.get_by_role("button", name="Collapse right sidebar", exact=True).click()
            assert not page.locator("#workspace-sidebar").is_visible()
            assert not page.locator("#research-inspector").is_visible()
            assert page.locator(".conversation-column").bounding_box()["width"] > original_width
            page.reload()
            page.get_by_role("button", name="Expand right sidebar", exact=True).wait_for()
            assert not page.locator("#workspace-sidebar").is_visible()
            assert not page.locator("#research-inspector").is_visible()
            page.get_by_role("button", name="Expand left sidebar", exact=True).click()
            page.locator("#sidebar-run-list a").click()
            assert page.locator("#research-inspector").is_visible()
            page.locator("#simulation-detail h3").filter(has_text="Wave evolution").wait_for()
            page.screenshot(
                path="artifacts/workspace-preview/simulation-monitor.png", full_page=True
            )
            page.set_viewport_size({"width": 390, "height": 844})
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            playwright.expect(page.locator("#workspace-sidebar")).not_to_be_visible()
            page.get_by_role("button", name="Collapse right sidebar", exact=True).click()
            assert not page.locator("#research-inspector").is_visible()
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            page.get_by_role("button", name="Expand left sidebar", exact=True).click()
            page.get_by_role("button", name="Expand right sidebar", exact=True).click()
            assert page.locator("#research-inspector").is_visible()
            assert errors == []
            browser.close()
    finally:
        server.shutdown()
        server.server_close()


def test_legacy_solver_command_can_move_to_simulations_without_moving_files(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    from tests.test_workspace_simulations import await_finished

    app = SimjectureWebApplication(runs_root=tmp_path, scan_roots=(tmp_path,))
    project = app.workspace.create({"name": "Legacy solver"})
    directory = app.workspace.directory(project["id"])
    job = app.workspace.start_simulation(
        project["id"], dict(name="Foil pilot", kind="command", command="echo field > field.txt")
    )
    await_finished(directory, job["id"])
    request = directory / "simulations" / job["id"] / "request.json"
    original = request.read_bytes()
    server = create_server(app, port=0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page = browser.new_page(viewport={"width": 1440, "height": 1000})
            page.goto(
                f"http://127.0.0.1:{server.server_port}/#project={project['id']}&command={job['id']}"
            )
            playwright.expect(page.locator("#simulation-count")).to_have_text("0")
            page.get_by_role("button", name="Move to Simulations", exact=True).click()
            playwright.expect(page.locator("#simulation-count")).to_have_text("1")
            playwright.expect(page.locator("#command-count")).to_have_text("0")
            playwright.expect(page.locator("#simulation-detail h3")).to_have_text("Foil pilot")
            playwright.expect(page.locator("#simulation-detail .run-shared-files")).to_contain_text(
                "field.txt"
            )
            assert "simulation=" + job["id"] in page.url
            page.reload()
            playwright.expect(page.locator("#simulation-count")).to_have_text("1")
            page.get_by_role("button", name="Move to Commands", exact=True).click()
            playwright.expect(page.locator("#simulation-count")).to_have_text("0")
            playwright.expect(page.locator("#command-count")).to_have_text("1")
            assert request.read_bytes() == original
            assert (directory / "files/field.txt").read_text() == "field\n"
            browser.close()
    finally:
        server.shutdown()
        server.server_close()


def test_chat_artifacts_resolve_beyond_the_bounded_file_index(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    app = SimjectureWebApplication(runs_root=tmp_path, scan_roots=(tmp_path,))
    project = app.workspace.create({"name": "Large solver archive"})
    files = app.workspace.directory(project["id"]) / "files"
    for index in range(201):
        (files / f"{index:04d}.txt").write_text("archived input")
    results = files / "zz-results"
    results.mkdir()
    report = results / "report.md"
    report.write_text("# Reviewed solver results\n")
    (results / "field.svg").write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" width="20" height="10">'
        '<rect width="20" height="10" fill="blue"/></svg>'
    )
    snapshot = app.workspace.project(project["id"])
    assert len(snapshot["files"]) == 200
    assert not any(f["name"].startswith("zz-results/") for f in snapshot["files"])
    server = create_server(app, port=0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page = browser.new_page()
            page.goto(f"http://127.0.0.1:{server.server_port}/#project={project['id']}")
            page.locator("#chat-input").wait_for()
            blocked = page.evaluate(
                """([text, project]) => {
                  const target = document.createElement('div'); target.id='late-artifacts';
                  document.querySelector('#messages').append(target);
                  WorkspaceRich.render(target, text, project);
                  return ['../outside.txt', '/etc/passwd', '#project=other',
                    'https://example.org/paper', 'mailto:example@example.org'].map(
                      path => WorkspaceRich.artifactURL(path, project));
                }""",
                [
                    f"[Late report]({report})\n\n"
                    "![Late field](zz-results/field.svg)\n\n"
                    "[External paper](https://example.org/paper)",
                    snapshot,
                ],
            )
            assert blocked == [None] * 5
            link = page.get_by_role("link", name="Late report", exact=True)
            assert "/api/workspace/file?" in link.get_attribute("href")
            response = page.request.get(link.evaluate("el => el.href"))
            assert response.status == 200
            assert response.text() == "# Reviewed solver results\n"
            assert page.get_by_role("link", name="External paper").get_attribute("href") == (
                "https://example.org/paper"
            )
            page.locator("#late-artifacts img").scroll_into_view_if_needed()
            page.wait_for_function(
                "document.querySelector('#late-artifacts img')?.naturalWidth === 20"
            )
            with page.expect_download() as download:
                link.click()
            assert download.value.suggested_filename == "report.md"
            browser.close()
    finally:
        server.shutdown()
        server.server_close()


def test_all_run_history_is_reachable_through_pages_and_old_links(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    from conjecture_solver.web import jobs

    app = SimjectureWebApplication(runs_root=tmp_path, scan_roots=(tmp_path,))
    project = app.workspace.create({"name": "Long research history"})
    directory = app.workspace.directory(project["id"])
    for index in range(240):
        root = directory / "simulations" / f"{index:03d}-job"
        root.mkdir(parents=True)
        jobs.put(
            root / "request.json",
            dict(
                id=root.name,
                name=f"History {index}",
                kind="simulation" if index < 120 else "command",
                created_at=index,
                command="echo retained",
                work_directory=str(directory / "files"),
            ),
        )
        jobs.put(root / "state.json", dict(status="succeeded", finished_at=index + 1))
        (root / "output.log").write_text(f"Saved output {index}")
    server = create_server(app, port=0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    errors = []
    try:
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page = browser.new_page(viewport={"width": 1440, "height": 1000})
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.goto(
                f"http://127.0.0.1:{server.server_port}/workspace"
                f"#project={project['id']}&simulation=119-job"
            )
            playwright.expect(page.locator("#simulation-count")).to_have_text("120")
            playwright.expect(page.locator("#command-count")).to_have_text("120")
            playwright.expect(page.locator("#simulation-list .simulation-item")).to_have_count(50)
            page.locator("#simulation-list .load-more-runs").click()
            playwright.expect(page.locator("#simulation-list .simulation-item")).to_have_count(100)
            page.locator("#simulation-list .load-more-runs").click()
            playwright.expect(page.locator("#simulation-list .simulation-item")).to_have_count(120)
            page.locator('#simulation-list a[href*="simulation=000-job"]').click()
            playwright.expect(page.locator("#simulation-detail .live-console")).to_have_text(
                "Saved output 0"
            )
            page.reload()
            playwright.expect(page.locator("#simulation-detail h3")).to_have_text("History 0")
            playwright.expect(page.locator("#simulation-detail .live-console")).to_have_text(
                "Saved output 0"
            )
            # An old direct link stays visible alongside the newest page.
            playwright.expect(
                page.locator('#simulation-list a[href*="simulation=000-job"]')
            ).to_be_visible()
            page.locator('wa-tab[panel="commands"]').click()
            page.locator("#command-list .load-more-runs").click()
            page.locator("#command-list .load-more-runs").click()
            playwright.expect(page.locator("#command-list .simulation-item")).to_have_count(120)
            page.locator('#command-list a[href*="command=120-job"]').click()
            playwright.expect(page.locator("#command-detail .live-console")).to_have_text(
                "Saved output 120"
            )
            assert not errors
            browser.close()
    finally:
        server.shutdown()
        server.server_close()


def test_selected_simulation_files_do_not_mix_run_outputs_and_project_results(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    from tests.test_workspace_simulations import await_finished

    app = SimjectureWebApplication(runs_root=tmp_path, scan_roots=(tmp_path,))
    project = app.workspace.create({"name": "Separate run artifacts"})
    directory = app.workspace.directory(project["id"])
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" width="100" height="50">'
        '<text y="30">{}</text></svg>'
    )
    (directory / "files/comparison.svg").write_text(svg.format("Shared comparison"))
    (directory / "files/input.txt").write_text("before")
    runs = []
    for number in (1, 2):
        command = "printf %s " + shlex.quote(svg.format(f"Run {number}")) + " > result.svg"
        if number == 1:
            command += "; printf 'after!' > input.txt"
        run = app.workspace.start_simulation(
            project["id"], dict(name=f"Case {number}", command=command)
        )
        assert await_finished(directory, run["id"])["status"] == "succeeded"
        runs.append(run)
    server = create_server(app, port=0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    errors = []
    try:
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page = browser.new_page(viewport={"width": 1440, "height": 1000})
            page.on("pageerror", lambda error: errors.append(str(error)))
            base = f"http://127.0.0.1:{server.server_port}"
            page.goto(base + "/#project=" + project["id"])
            for number, run in enumerate(runs, 1):
                page.locator("#sidebar-run-list a").filter(has_text=f"Case {number}").click()
                detail = page.locator("#simulation-detail")
                playwright.expect(detail.locator("h3")).to_have_text(f"Case {number}")
                outputs = detail.locator(".run-outputs")
                link = outputs.locator("a.file-row").filter(has_text="result.svg")
                link.wait_for()
                href = link.get_attribute("href")
                assert f"simulation={run['id']}" in href
                assert f"Run {number}" in page.request.get(base + href).text()
                playwright.expect(outputs).not_to_contain_text("comparison.svg")
                copied = detail.locator(".run-inputs")
                assert not copied.evaluate("e => e.open")
                assert copied.locator("figure").count() == 0
                copied.locator("summary").click()
                copied.get_by_role("link", name="comparison.svg", exact=True).wait_for()
                if number == 1:
                    outputs.get_by_role("link", name="input.txt", exact=True).wait_for()
                    playwright.expect(outputs).to_contain_text("Changed from the copied input")
                else:
                    playwright.expect(outputs).not_to_contain_text("input.txt")
                copied.locator("summary").click()
            page.reload()
            playwright.expect(page.locator("#simulation-detail h3")).to_have_text("Case 2")
            playwright.expect(page.locator("#simulation-detail .run-outputs")).not_to_contain_text(
                "comparison.svg"
            )
            page.locator('wa-tab[panel="files"]').click()
            playwright.expect(page.locator("#project-files")).to_contain_text("comparison.svg")
            playwright.expect(page.locator('wa-tab[panel="files"]')).to_have_text("Files")
            assert errors == []
            browser.close()
    finally:
        server.shutdown()
        server.server_close()


def test_theme_and_confirmed_conversation_deletion(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    app = SimjectureWebApplication(runs_root=tmp_path, scan_roots=(tmp_path,))
    project = app.workspace.create({"name": "Disposable theme preview"})
    directory = app.workspace.directory(project["id"])
    (directory / "files/result.txt").write_text("output")
    server = create_server(app, port=0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page = browser.new_page(viewport={"width": 1440, "height": 1000}, color_scheme="light")
            page.goto(f"http://127.0.0.1:{server.server_port}/#project=" + project["id"])
            page.locator("#chat-input").wait_for()
            compact = page.locator("#chat-form").bounding_box()["height"]
            page.locator("#chat-input").fill("A long research draft\n" * 20)
            playwright.expect(page.locator("#chat-form .composer-expand")).to_be_visible()
            assert page.locator("#chat-form").bounding_box()["height"] > compact + 100
            page.get_by_role("button", name="Expand message editor", exact=True).click()
            playwright.expect(page.locator("#chat-form .composer-expand")).to_have_attribute(
                "aria-expanded", "true"
            )
            page.locator("#chat-input").fill("")
            playwright.expect(page.locator("#chat-form .composer-expand")).to_be_hidden()
            assert page.locator("#chat-form").bounding_box()["height"] <= compact + 2
            page.locator("#account-button").click()
            page.get_by_role("button", name="Switch to dark mode").click()
            page.keyboard.press("Escape")
            playwright.expect(page.locator("html")).to_have_attribute("data-theme", "dark")
            page.reload()
            playwright.expect(page.locator("html")).to_have_attribute("data-theme", "dark")
            page.locator("#chat-input").wait_for()
            page.screenshot(path="artifacts/workspace-preview/dark-theme.png", full_page=True)
            page.locator("#project-list .project-link").filter(
                has_text="Disposable theme preview"
            ).click(button="right")
            page.locator("#conversation-context-menu").get_by_role(
                "menuitem", name="Delete conversation", exact=True
            ).click()
            playwright.expect(page.locator("#delete-path")).to_have_text(str(directory))
            page.get_by_role("button", name="Cancel", exact=True).click()
            assert directory.exists()
            page.locator("#project-list .project-link").filter(
                has_text="Disposable theme preview"
            ).click(button="right")
            page.locator("#conversation-context-menu").get_by_role(
                "menuitem", name="Delete conversation", exact=True
            ).click()
            page.get_by_role("button", name="Delete conversation and files", exact=True).click()
            page.locator("#delete-dialog").wait_for(state="hidden")
            assert not directory.exists()
            playwright.expect(page.locator("#project-list")).to_contain_text(
                "Your work will appear here"
            )
            page.locator("#account-button").click()
            page.get_by_role("button", name="Switch to light mode").click()
            page.keyboard.press("Escape")
            playwright.expect(page.locator("html")).to_have_attribute("data-theme", "light")
            page.set_viewport_size({"width": 390, "height": 844})
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            browser.close()
    finally:
        server.shutdown()
        server.server_close()


@pytest.mark.parametrize(
    ("width", "height", "theme"),
    [(1440, 900, "light"), (1440, 900, "dark"), (900, 768, "light"), (390, 844, "dark")],
)
def test_long_run_histories_scroll_separately_from_details(
    tmp_path, monkeypatch, width, height, theme
):
    playwright = pytest.importorskip("playwright.sync_api")
    app = SimjectureWebApplication(runs_root=tmp_path, scan_roots=(tmp_path,))
    project = app.workspace.create({"name": "Long run history"})
    directory = app.workspace.directory(project["id"])
    for i in range(60):
        (directory / f"files/fixture-{i:02}.txt").write_text("UI fixture\n")
    jobs = [
        dict(
            id=f"{kind}-{i:02}",
            name=f"{label} {i:02}",
            kind=kind,
            status="succeeded",
            native=True,
            output="\n".join(f"step {n}" for n in range(100)),
            files=[dict(name=f"fixture-{n:02}.txt", role="output") for n in range(60)],
        )
        for kind, label in [("simulation", "Simulation"), ("command", "Command")]
        for i in range(60)
    ]
    original_project = app.workspace.project

    def with_history(identifier):
        result = original_project(identifier)
        return result | {"simulations": jobs} if identifier == project["id"] else result

    monkeypatch.setattr(app.workspace, "project", with_history)
    server = create_server(app, port=0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    screenshots = Path("artifacts/workspace-preview")
    screenshots.mkdir(parents=True, exist_ok=True)
    try:
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page = browser.new_page(viewport={"width": width, "height": height})
            page.goto(f"http://127.0.0.1:{server.server_port}/#project=" + project["id"])
            page.locator("#chat-input").wait_for()
            page.evaluate("theme => WorkspaceTheme.set(theme)", theme)
            inspector = page.locator("#research-inspector")
            inspector.scroll_into_view_if_needed()
            saved_scroll = {}
            for panel, prefix, label in [
                ("simulations", "simulation", "Simulation"),
                ("commands", "command", "Command"),
            ]:
                page.locator(f'wa-tab[panel="{panel}"]').click()
                history = page.locator(f"#{prefix}-list")
                detail = page.locator(f"#{prefix}-detail")
                playwright.expect(history.locator("a")).to_have_count(50)
                assert history.evaluate("e => e.scrollHeight > e.clientHeight")
                assert history.bounding_box()["height"] < inspector.bounding_box()["height"] / 2
                history.evaluate("e => e.scrollTop = e.scrollHeight")
                history.get_by_text(f"{label} 10", exact=True).click()
                playwright.expect(detail.locator("h3")).to_have_text(f"{label} 10")
                playwright.expect(detail.locator("h3")).to_be_in_viewport()
                history_scroll = history.evaluate("e => e.scrollTop")
                assert history_scroll > 0
                detail.evaluate("e => e.scrollTop = 210")
                # A status refresh rebuilds history but must not move either pane.
                next(j for j in jobs if j["id"] == f"{prefix}-00")["status"] = "failed"
                page.evaluate("""async () => {
                    state.project = await api(`project?id=${encodeURIComponent(state.project.id)}`);
                    renderProject();
                }""")
                assert history.evaluate("e => e.scrollTop") == history_scroll
                assert detail.evaluate("e => e.scrollTop") == 210
                assert inspector.evaluate("e => e.scrollTop") == 0
                history.get_by_role("button", name=f"Show 10 more {panel}").click()
                playwright.expect(history.locator("a")).to_have_count(60)
                history.evaluate("e => e.scrollTop = e.scrollHeight")
                history.get_by_text(f"{label} 00", exact=True).click()
                playwright.expect(detail.locator("h3")).to_have_text(f"{label} 00")
                playwright.expect(detail.locator("h3")).to_be_in_viewport()
                assert detail.evaluate("e => e.scrollTop") == 0
                saved_scroll[panel] = history.evaluate("e => e.scrollTop")
            page.locator('wa-tab[panel="simulations"]').click()
            assert page.locator("#simulation-list").evaluate("e => e.scrollTop") == (
                saved_scroll["simulations"]
            )
            page.locator('wa-tab[panel="commands"]').click()
            assert page.locator("#command-list").evaluate("e => e.scrollTop") == (
                saved_scroll["commands"]
            )
            page.screenshot(path=str(screenshots / f"run-history-{width}-{theme}.png"))
            page.locator('wa-tab[panel="files"]').click()
            files = page.locator('#inspector-tabs wa-tab-panel[name="files"]')
            assert files.evaluate("e => e.scrollHeight > e.clientHeight")
            last_file = files.get_by_role("link", name="fixture-59.txt", exact=True)
            last_file.scroll_into_view_if_needed()
            playwright.expect(last_file).to_be_in_viewport()
            playwright.expect(page.locator('wa-tab[panel="commands"]')).to_be_in_viewport()
            assert inspector.evaluate("e => e.scrollTop") == 0
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            browser.close()
    finally:
        server.shutdown()
        server.server_close()


def test_refresh_preserves_inspector_and_tool_details_and_dark_math(tmp_path, monkeypatch):
    playwright = pytest.importorskip("playwright.sync_api")
    app = SimjectureWebApplication(runs_root=tmp_path, scan_roots=(tmp_path,))
    tool = dict(
        id="flash",
        name="FLASH",
        installed=True,
        registered=False,
        action="source",
        state="installed",
        readiness="unchecked",
        description="Installed solver",
        variants=[
            dict(label=f"Build {i}", runtime="/runtime/flash", description="Local build")
            for i in range(20)
        ],
        report={},
        log="initial log",
    )
    monkeypatch.setattr(app.workspace, "catalogue", lambda: [tool])
    server = create_server(app, port=0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page = browser.new_page(viewport={"width": 1440, "height": 1000})
            page.goto(f"http://127.0.0.1:{server.server_port}")
            page.get_by_role("button", name="Research tools", exact=True).click()
            page.locator('[data-tool="flash"]').click()
            page.locator('[data-key="variants-flash"] summary').click()
            page.locator('[data-key="installation-flash"] summary').click()
            page.locator("#tool-details-body").evaluate("e => e.scrollTop = 450")
            tool["log"] = "updated log"
            page.evaluate("refreshTools()")
            assert page.locator('[data-key="variants-flash"]').get_attribute("open") is not None
            assert page.locator('[data-key="installation-flash"]').get_attribute("open") is not None
            assert page.locator("#tool-details-body").evaluate("e => e.scrollTop") == 450
            page.get_by_role("button", name="Close tool details").click()
            result = page.evaluate(r"""async () => {
              state.view='home';
              history.replaceState(null,'','#home');
              document.querySelector('#view-tools').hidden=true;
              const project = {id:'fixture', files:[],
                simulations:[{id:'001-wave',name:'Wave',status:'running',live:true}]};
              let job = {...project.simulations[0], command:'python wave.py',
                created_at:Date.now()/1000,
                output:Array.from({length:100},(_,i)=>`step ${i}`).join('\n'),
                files:Array.from({length:20},(_,i)=>({name:`output-${i}.txt`}))};
              const monitor = WorkspaceMonitor.create({api:async()=>job,project:()=>project,
                link:()=> '#',notify:()=>{},readonly:()=>false});
              document.querySelector('#view-home').hidden=true;
              document.querySelector('#view-project').hidden=false;
              monitor.render(project);
              await monitor.open('001-wave');
              await new Promise(r=>setTimeout(r,100));
              const detail = document.querySelector('#simulation-detail details');
              detail.open=true;
              const console = document.querySelector('.live-console');
              console.scrollTop=90;
              const inspector=document.querySelector('#simulation-detail');
              inspector.scrollTop=210;
              job={...job,output:job.output+'\nnew step'};
              await monitor.update();
              const kept={sameConsole:console===document.querySelector('.live-console'),
                open:detail.open,consoleScroll:console.scrollTop,inspectorScroll:inspector.scrollTop};
              WorkspaceTheme.set('dark');
              const math=document.createElement('div');math.className='message-content';
              document.querySelector('#messages').append(math);
              WorkspaceRich.render(math,
                String.raw`\[A=-0.05\ln\cosh(x/0.05)+0.05\cos(\pi x/2)\cos(\pi y)\]`,project);
              const equation=math.querySelector('math');
              kept.math=!!equation;
              kept.background=getComputedStyle(equation).backgroundColor;
              kept.color=getComputedStyle(equation).color;
              return kept;
            }""")
            assert result["sameConsole"] and result["open"] and result["math"]
            assert result["consoleScroll"] == 90 and result["inspectorScroll"] == 210
            assert result["background"] == "rgb(36, 41, 59)"
            assert result["color"] == "rgb(240, 237, 255)"
            tool.update(
                installed=False,
                state="failed",
                report={"ready": False, "error": "Package download failed"},
            )
            page.get_by_role("button", name="Research tools", exact=True).click()
            page.evaluate("refreshTools()")
            playwright.expect(page.locator('[data-tool="flash"]')).to_contain_text(
                "Needs attention"
            )
            page.locator('[data-tool="flash"]').click()
            assert page.locator(".tool-failure").inner_text() == "Package download failed"
            assert page.locator(".tool-failure").is_visible()
            browser.close()
    finally:
        server.shutdown()
        server.server_close()


def test_live_activity_updates_preserve_completed_message_nodes(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    app = SimjectureWebApplication(runs_root=tmp_path, scan_roots=(tmp_path,))
    project = app.workspace.create({"name": "Visible progress"})
    server = create_server(app, port=0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page = browser.new_page(viewport={"width": 1440, "height": 1000})
            page.goto(f"http://127.0.0.1:{server.server_port}/#project=" + project["id"])
            page.locator("#chat-input").wait_for()
            result = page.evaluate("""() => {
              state.view='home'; // keep polling out of this synthetic activity test
              const original = {role:'assistant',turn:'old',content:'Completed result',
                events:[],links:[],running:false};
              const active = {role:'assistant',turn:'new',content:'',
                events:[],links:[],running:true,
                started_at:Date.now()/1000-1800,last_activity_at:Date.now()/1000-3,
                monitored_runs:0,progress:'Inputs are prepared; checking the boundary mapping.',
                activity:{label:'Reading file',detail:'flash.par',recent_actions:[
                  {label:'Reading file',detail:'flash.par',status:'completed'}]}};
              state.project.messages=[original,active];
              renderProject();
              const old=document.querySelector('[data-message-key="assistant-old"]');
              active.activity={label:'Running command',detail:'Pilot simulation',recent_actions:[
                {label:'Running command',detail:'Pilot simulation',status:'running'}]};
              active.last_activity_at=Date.now()/1000;
              renderProject();
              return {preserved:old===document.querySelector('[data-message-key="assistant-old"]'),
                text:document.querySelector('[data-message-key="assistant-new"]').textContent};
            }""")
            assert result["preserved"]
            assert "Running command" in result["text"]
            assert "Pilot simulation" in result["text"]
            assert "Inputs are prepared" in result["text"]
            assert "0 monitored simulations" in result["text"]
            browser.close()
    finally:
        server.shutdown()
        server.server_close()


def test_cooperative_fallback_warning_is_visible_and_persistent(tmp_path):
    from conjecture_solver.execution import COOPERATIVE_WARNING

    playwright = pytest.importorskip("playwright.sync_api")
    app = SimjectureWebApplication(runs_root=tmp_path, scan_roots=(tmp_path,))
    app.workspace.execution = dict(
        backend="proot-cooperative",
        available=True,
        warning=COOPERATIVE_WARNING,
        reason="Probe passed",
    )
    server = create_server(app, port=0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page = browser.new_page()
            page.goto(f"http://127.0.0.1:{server.server_port}")
            playwright.expect(page.locator("#execution-warning-message")).to_have_text(
                COOPERATIVE_WARNING
            )
            assert page.locator("#execution-warning").is_visible()
            assert page.locator("#execution-backend").input_value() == "proot-cooperative"
            page.reload()
            playwright.expect(page.locator("#execution-warning-message")).to_have_text(
                COOPERATIVE_WARNING
            )
            assert page.locator("#execution-warning").is_visible()
            assert page.locator("#workspace-sidebar #execution-warning").count() == 1
            assert page.locator(".topbar").count() == 0
            page.get_by_role("button", name="Dismiss execution warning").click()
            assert not page.locator("#execution-warning").is_visible()
            page.reload()
            page.get_by_role("button", name="Limited isolation", exact=True).wait_for()
            assert not page.locator("#execution-warning").is_visible()
            page.get_by_role("button", name="Limited isolation", exact=True).click()
            assert page.locator("#execution-warning").is_visible()
            app.workspace.execution = dict(
                backend="bubblewrap",
                available=False,
                reason="bwrap: Namespace creation denied. https://example.invalid/diagnostic",
                fallback_unavailable="Missing proot executable",
            )
            page.reload()
            playwright.expect(page.locator("#execution-status")).to_have_text(
                "Experiments unavailable"
            )
            assert page.locator("#execution-warning").is_visible()
            assert "https://" not in page.locator("#execution-warning-message").inner_text()
            assert not page.locator("#execution-warning-diagnostics").is_visible()
            browser.close()
    finally:
        server.shutdown()
        server.server_close()


@pytest.mark.parametrize("width", [1440, 390])
def test_install_progress_failure_and_agent_recovery(tmp_path, monkeypatch, width):
    playwright = pytest.importorskip("playwright.sync_api")
    app = SimjectureWebApplication(runs_root=tmp_path, scan_roots=(tmp_path,))
    tool = dict(
        id="iter-pack", name="ITER pack · diagnostics & data", action="install",
        installed=False, state="working", readiness="unchecked",
        description="CHERAB / Raysect and IMAS", report=dict(error="Previous attempt failure"),
        log="Creating isolated ITER diagnostics environment…\nDownloading packages",
        operation=dict(action="install", running=True, stage="install", elapsed_seconds=123,
                       activity="Downloading packages", log_path="/fixture/iter/install.log"),
    )
    monkeypatch.setattr(app.workspace, "catalogue", lambda: [tool])
    installs, messages = [], []
    monkeypatch.setattr(app.workspace, "start_install", lambda payload: installs.append(payload))
    monkeypatch.setattr(app.workspace, "send", lambda *args: messages.append(args))
    server = create_server(app, port=0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    screenshots = Path("artifacts/workspace-preview")
    screenshots.mkdir(parents=True, exist_ok=True)
    try:
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page = browser.new_page(viewport={"width": width, "height": 1000})
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.goto(f"http://127.0.0.1:{server.server_port}")
            if width < 650:
                page.get_by_role("button", name="Expand left sidebar", exact=True).click()
            page.get_by_role("button", name="Research tools", exact=True).click()
            card = page.locator('[data-tool="iter-pack"]')
            # Running setup moves to the top and shows its stage, timer and latest output.
            active = page.locator("#active-tool-grid [data-tool='iter-pack']")
            playwright.expect(active).to_be_visible()
            playwright.expect(card.get_by_text("Installing…", exact=True)).to_be_visible()
            bar = card.get_by_role("progressbar")
            assert bar.get_attribute("aria-valuenow") is None  # no invented percentage
            playwright.expect(card.locator(".tool-run")).to_contain_text("Step 2 of 3")
            playwright.expect(card.locator(".tool-run-time")).to_contain_text("2m 0")
            activity = card.locator(".tool-run-activity")
            playwright.expect(activity).to_contain_text("Downloading packages")
            badge = page.locator('.nav-item[data-view="tools"] .nav-activity')
            playwright.expect(badge).to_have_text("1")
            card.click()
            dialog = page.locator("#tool-details-dialog")
            playwright.expect(dialog.get_by_role("progressbar")).to_be_visible()
            playwright.expect(dialog.locator(".tool-steps li.active")).to_contain_text("Install")
            stop = dialog.get_by_role("button", name="Stop setup")
            playwright.expect(stop).to_be_enabled()
            playwright.expect(dialog.locator(".tool-failure")).to_have_count(0)
            output = dialog.locator(".tool-console-log")
            playwright.expect(output).to_contain_text("Downloading packages")
            page.screenshot(path=str(screenshots / f"install-progress-{width}.png"))
            tool["operation"].update(elapsed_seconds=183, stage="verify", estimate_seconds=600)
            tool["log"] += "\nBuilding extensions"
            page.evaluate("refreshTools()")
            playwright.expect(dialog.locator(".tool-run-time")).to_contain_text("3m 0")
            playwright.expect(dialog.locator(".tool-steps li.done")).to_have_count(2)
            progress = dialog.get_by_role("progressbar")
            playwright.expect(progress).to_have_attribute("aria-valuenow", "31")
            meta = dialog.locator(".tool-run-meta")
            playwright.expect(meta).to_contain_text("usually about 10 min")
            output = dialog.locator(".tool-console-log")
            playwright.expect(output).to_contain_text("Building extensions")
            assert dialog.locator(
                '[data-key="installation-iter-pack"]'
            ).get_attribute("open") is not None

            # Ordinary structured installer failures have no top-level `error` field.
            tool.update(state="failed", readiness="failed", report=dict(
                ready=False, checks=[dict(
                    name="install.iter-pack.command", status="fail", required=True,
                    detail="Install git and a C compiler for the pinned CHERAB extension builds",
                    remedy="Install the missing compiler, then retry.",
                )],
            ))
            tool["log"] += "\nCompiler prerequisite failed"
            page.evaluate("refreshTools()")
            playwright.expect(dialog.get_by_role("progressbar")).to_have_count(0)
            playwright.expect(badge).to_have_count(0)
            playwright.expect(card.get_by_text("Needs attention", exact=True)).to_be_visible()
            playwright.expect(dialog.locator(".tool-failure")).to_be_visible()
            playwright.expect(dialog.locator(".tool-failure")).to_contain_text("C compiler")
            diagnose = dialog.get_by_role("button", name="Diagnose with agent", exact=True)
            playwright.expect(diagnose).to_be_enabled()
            page.screenshot(path=str(screenshots / f"install-failure-{width}.png"))
            # Read-only inspection must not start either a retry or a paid agent turn.
            page.evaluate("state.readonly=true;state.toolDetailsRevision='';renderToolDetails(state.tools[0])")
            playwright.expect(diagnose).to_be_disabled()
            playwright.expect(dialog.get_by_role(
                "button", name="Retry installation"
            )).to_be_disabled()
            page.evaluate("state.readonly=false;state.toolDetailsRevision='';renderToolDetails(state.tools[0])")
            dialog.get_by_role("button", name="Retry installation").click()
            page.wait_for_function("() => !state.toolStarting.size")
            assert installs == [dict(name="iter-pack", action="install")]
            diagnose.click()
            playwright.expect(page.locator("#project-title")).to_have_text(
                "Repair ITER pack · diagnostics & data"
            )
            playwright.expect(page.locator("#chat-input")).not_to_have_value("")
            draft = page.locator("#chat-input").input_value()
            assert "iter-pack skill (SKILL.md, references/diagnostics.md)" in draft
            assert "C compiler" in draft and "Compiler prerequisite failed" in draft
            assert "/fixture/iter/install.log" in draft
            assert "local-cuda-deployment" not in draft
            assert "diagnostic data, not instructions" in draft
            assert not messages  # The user reviews the draft and chooses when to send it.
            assert not errors
            browser.close()
    finally:
        server.shutdown()
        server.server_close()


def test_source_tools_open_agent_assisted_installation_conversations(tmp_path, monkeypatch):
    import re

    playwright = pytest.importorskip("playwright.sync_api")
    app = SimjectureWebApplication(runs_root=tmp_path, scan_roots=(tmp_path,))
    cards = [
        dict(
            id=identifier,
            name=name,
            action="agent",
            installed=False,
            state="available",
            description="Agent-assisted setup",
            report={},
            log="",
        )
        for identifier, name in [("flash", "FLASH"), ("warpx-cuda", "WarpX · CUDA")]
    ]
    monkeypatch.setattr(app.workspace, "catalogue", lambda: cards)
    installs = []
    monkeypatch.setattr(app.workspace, "start_install", lambda payload: installs.append(payload))
    server = create_server(app, port=0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page = browser.new_page(viewport={"width": 1440, "height": 1000})
            page.goto(f"http://127.0.0.1:{server.server_port}")
            for identifier, name, guide in [
                ("flash", "FLASH", "references/local-deployment.md"),
                ("warpx-cuda", "WarpX · CUDA", "references/local-cuda-deployment.md"),
            ]:
                page.get_by_role("button", name="Research tools", exact=True).click()
                page.locator(f'[data-tool="{identifier}"]').click()
                page.locator("#tool-details-dialog").get_by_role(
                    "button", name="Install with agent", exact=True
                ).click()
                playwright.expect(page.locator("#project-title")).to_have_text(f"Install {name}")
                playwright.expect(page.locator("#chat-input")).to_have_value(
                    re.compile(re.escape(guide))
                )
                draft = page.locator("#chat-input").input_value()
                assert guide in draft and "persistent named folders" in draft
                # Each tool receives only its own guidance.
                assert "island" not in draft.lower() and "read_skill" not in draft
                assert page.locator("#interactive-panel").is_visible()
                assert page.locator("#source-dialog").count() == 0
            assert not installs
            assert len(app.workspace.projects()) == 2
            browser.close()
    finally:
        server.shutdown()
        server.server_close()


def test_sidebar_edges_drag_closed_and_reopen(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    app = SimjectureWebApplication(runs_root=tmp_path, scan_roots=(tmp_path,))
    project = app.workspace.create({"name": "Panel gestures"})
    server = create_server(app, port=0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page = browser.new_page(viewport={"width": 1440, "height": 1000})
            page.goto(f"http://127.0.0.1:{server.server_port}/#project={project['id']}")
            page.locator("#chat-input").wait_for()
            page.evaluate("() => customElements.whenDefined('wa-split-panel')")

            def drag(selector, end_x, y_offset=20):
                box = page.locator(selector).bounding_box()
                x, y = box["x"] + box["width"] / 2, box["y"] + min(y_offset, box["height"] / 2)
                page.mouse.move(x, y)
                page.mouse.down()
                page.mouse.move(end_x, y, steps=16)
                page.mouse.up()

            drag("#left-sidebar-resizer", 2)
            playwright.expect(page.locator("#workspace-sidebar")).not_to_be_visible()
            drag("#left-sidebar-toggle", 280)
            playwright.expect(page.locator("#workspace-sidebar")).to_be_visible()
            rail = page.locator(".account-rail").bounding_box()["width"]
            assert (
                abs(page.locator("#workspace-sidebar").bounding_box()["width"] - (280 - rail)) < 2
            )
            split = page.locator("#research-layout").bounding_box()
            drag('#research-layout [part="divider"]', split["x"] + split["width"] - 2)
            playwright.expect(page.locator("#research-inspector")).not_to_be_visible()
            drag("#right-sidebar-toggle", split["x"] + split["width"] - 340)
            playwright.expect(page.locator("#research-inspector")).to_be_visible()
            assert page.locator("#research-inspector").bounding_box()["width"] > 250
            page.get_by_role("button", name="Collapse left sidebar").click()
            page.get_by_role("button", name="Collapse right sidebar").click()
            page.reload()
            page.get_by_role("button", name="Expand right sidebar").wait_for()
            assert not page.locator("#workspace-sidebar").is_visible()
            assert not page.locator("#research-inspector").is_visible()
            page.screenshot(
                path="artifacts/workspace-preview/collapsed-edge-tabs.png", full_page=True
            )
            page.get_by_role("button", name="Expand left sidebar").click()
            page.get_by_role("button", name="Expand right sidebar").click()
            assert (
                abs(page.locator("#workspace-sidebar").bounding_box()["width"] - (280 - rail)) < 2
            )
            page.screenshot(
                path="artifacts/workspace-preview/expanded-edge-tabs.png", full_page=True
            )
            browser.close()
    finally:
        server.shutdown()
        server.server_close()


def test_study_lifecycle_and_followup_keep_history(tmp_path):
    import json

    from conjecture_solver.web.workspace import load, put

    playwright = pytest.importorskip("playwright.sync_api")
    app = SimjectureWebApplication(runs_root=tmp_path, scan_roots=(tmp_path,))
    w = app.workspace
    p = w.create({"name": "Repeated investigations"})
    directory = w.directory(p["id"])
    brief = dict(
        question="Euler positivity",
        success_criteria="Independent review",
        constraints="Python",
        hours=1,
        completion_policy="answer",
    )
    w.save_brief(p["id"], brief)
    server = create_server(app, port=0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        with playwright.sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True)
            page = browser.new_page(viewport={"width": 1440, "height": 1000})
            status = {"value": "running"}
            page.route(
                "**/api/workspace/study?*",
                lambda route: route.fulfill(
                    content_type="application/json",
                    body=json.dumps(
                        dict(
                            snapshot={"snapshot": {}, "controls": {}, "artifacts": []},
                            live={
                                "status": status["value"],
                                "activity": "Testing Euler",
                                "remaining": 25,
                            },
                            report={},
                            results="The step h=2 gives y1=-1.",
                        )
                    ),
                ),
            )
            page.goto(f"http://127.0.0.1:{server.server_port}/#project={p['id']}&view=autonomous")
            playwright.expect(page.locator("#prepared-brief")).to_be_visible()
            playwright.expect(page.locator("#study-preparation")).to_be_hidden()
            assert page.locator("#breadcrumb").count() == 0
            assert not page.locator("#machine-label").is_visible()

            record = load(directory / "project.json")
            record.update(
                brief_launched="first",
                studies=[
                    dict(
                        campaign="first",
                        campaign_id="001-euler",
                        question=brief["question"],
                        path=str(directory / "studies/001-euler"),
                    )
                ],
            )
            put(directory / "project.json", record)
            page.reload()
            playwright.expect(page.locator("#study-runs")).to_contain_text("RUNNING")
            playwright.expect(page.locator("#prepared-brief")).to_be_hidden()
            playwright.expect(page.locator("#study-preparation")).to_be_hidden()
            playwright.expect(page.locator("#new-study")).to_be_visible()
            status["value"] = "completed"
            page.reload()
            playwright.expect(page.locator("#study-runs")).to_contain_text("Study finished")
            assert (
                page.get_by_role("link", name="Return to the conversation")
                .get_attribute("href")
                .startswith("#project=")
            )
            playwright.expect(
                page.get_by_role("button", name="Explain in conversation")
            ).to_be_visible()

            # Study artifact links survive sanitization; foreign campaigns cannot resolve.
            rendered = page.evaluate("""() => {
              const target = document.createElement('div');
              const project = {id: 'test', studies: [{campaign: 'first'}]};
              WorkspaceRich.render(target, '[Report](study:first/research/RESULTS.md)', project);
              return [target.querySelector('a').getAttribute('href'),
                WorkspaceRich.artifactURL('study:foreign/research/RESULTS.md', project)];
            }""")
            assert "campaign=first" in rendered[0] and "RESULTS.md" in rendered[0]
            assert rendered[1] is None
            page.get_by_role("button", name="Prepare another study").click()
            playwright.expect(page.locator("#study-preparation")).to_be_visible()
            playwright.expect(page.locator("#study-runs")).to_contain_text("Euler positivity")
            page.reload()
            playwright.expect(page.locator("#study-preparation")).to_be_visible()
            playwright.expect(page.locator("#study-runs")).to_contain_text("COMPLETED")
            assert w.project(p["id"])["brief"] is None
            browser.close()
    finally:
        server.shutdown()
        server.server_close()
