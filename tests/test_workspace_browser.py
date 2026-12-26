"""Browser acceptance checks. Install Playwright + Chromium to run locally."""

from __future__ import annotations

import json
import shlex
from pathlib import Path

from conjecture_solver.web.application import SimjectureWebApplication
from tests._workspace_browser_helpers import (
    SCREENSHOTS,
    _provider_server,
    _reuse_workspace_probes,
    _served_context,
    _write_json,
    maybe_screenshot,
    provider,
)

__all__ = ["_provider_server", "provider"]


def test_browser_bulk_model_update_is_opt_in(tmp_path, provider, make_context):
    url, _requests = provider
    app = SimjectureWebApplication(runs_root=tmp_path, scan_roots=(tmp_path,))
    _reuse_workspace_probes(app)
    app.workspace.save_api(dict(base_url=url, api_key="test-secret"))
    agent = dict(backend="builtin", model="fixture-model", reasoning_effort="high")
    first = app.workspace.create(dict(name="First chat", agent=agent))
    second = app.workspace.create(dict(name="Second chat", agent=agent))
    with _served_context(
        app, make_context, viewport={"width": 1440, "height": 720}
    ) as (base, context, expect, _errors):
        page = context.new_page()
        page.set_default_timeout(8000)
        for index, width in enumerate((1440, 850)):
            if index:
                app.workspace.select_agent(first["id"], agent)
                app.workspace.select_agent(second["id"], agent)
            page.set_viewport_size({"width": width, "height": 720})
            if index == 0:
                page.goto(
                    f"{base}/workspace#project={first['id']}", wait_until="domcontentloaded"
                )
            else:
                page.goto("about:blank")
                page.goto(
                    f"{base}/workspace#project={first['id']}", wait_until="domcontentloaded"
                )
            page.locator("#conversation-agent-picker").click()
            apply = page.locator("#apply-bulk-model")
            model = page.locator("#conversation-model")
            effort = page.locator("#conversation-effort")
            expect(apply).to_be_enabled()
            expect(apply).to_have_css("font-size", "12px")
            assert apply.evaluate("(b) => b.scrollWidth <= b.clientWidth")
            with page.expect_response(lambda response: "/api/workspace/agent" in response.url):
                model.select_option("fixture-alternate")
            assert app.workspace.project(second["id"])["agent"] == agent

            effort.select_option("low")
            model.select_option("__custom__")
            page.locator("#custom-model").fill("fixture-new")
            with page.expect_response(lambda response: "/api/workspace/agent" in response.url):
                apply.click()
            # The confirmation can overlap the picker at smaller viewports.
            expect(page.locator("#toast")).to_have_css("pointer-events", "none")
            page.get_by_role("button", name="Second chat", exact=True).click()
            page.locator("#conversation-agent-picker").click()
            expect(apply).to_be_enabled()
            expect(page.locator("#custom-model")).to_have_value("fixture-new")
            expect(effort).to_have_value("low")
            page.reload()
            page.locator("#conversation-agent-picker").click()
            expect(apply).to_be_enabled()
            expect(page.locator("#custom-model")).to_have_value("fixture-new")
            expect(effort).to_have_value("low")


def test_browser_send_from_open_tab_preserves_bulk_update(
    tmp_path, provider, monkeypatch, make_context
):
    url, _requests = provider
    app = SimjectureWebApplication(runs_root=tmp_path, scan_roots=(tmp_path,))
    _reuse_workspace_probes(app)
    app.workspace.save_api(dict(base_url=url, api_key="test-secret"))
    original = dict(backend="builtin", model="fixture-model", reasoning_effort="high")
    first = app.workspace.create(dict(name="First chat", agent=original))
    second = app.workspace.create(dict(name="Second chat", agent=original))
    monkeypatch.setattr("conjecture_solver.web.workspace.spawn", lambda *args: {})
    with _served_context(app, make_context, poll_ms=100) as (origin, context, expect, _errors):
        first_tab, second_tab = context.new_page(), context.new_page()
        for page, project in ((first_tab, first), (second_tab, second)):
            page.goto(f"{origin}/workspace#project={project['id']}")
            expect(page.locator("#conversation-model")).to_have_value("fixture-model")

        # Reproduce sending before the second tab receives the next project poll.
        stale_project = app.workspace.project(second["id"])
        project_url = f"{origin}/api/workspace/project?id={second['id']}"
        second_tab.route(project_url, lambda route: route.fulfill(json=stale_project))
        first_tab.locator("#conversation-agent-picker").click()
        first_tab.locator("#conversation-model").select_option("fixture-alternate")
        first_tab.locator("#conversation-effort").select_option("low")
        first_tab.locator("#apply-bulk-model").click()
        expect(first_tab.locator("#toast")).to_contain_text("updated for all conversations")
        expected = original | dict(model="fixture-alternate", reasoning_effort="low")
        assert app.workspace.project(second["id"])["agent"] == expected
        expect(second_tab.locator("#conversation-model")).to_have_value("fixture-model")
        second_tab.locator("#chat-input").fill("Continue with the current model.")
        with second_tab.expect_response(f"{origin}/api/workspace/message") as sent:
            second_tab.locator("#send-message").click()
        assert sent.value.ok
        assert app.workspace.project(second["id"])["agent"] == expected
        (request,) = (app.workspace.directory(second["id"]) / "turns").glob("*/request.json")
        assert json.loads(request.read_text())["agent"] == expected

        second_tab.unroute(project_url)
        expect(second_tab.locator("#conversation-model")).to_have_value("fixture-alternate")
        expect(second_tab.locator("#conversation-effort")).to_have_value("low")


def test_browser_setup_chat_files_and_autonomous_handoff(tmp_path, provider, make_context):
    url, _requests = provider
    app = SimjectureWebApplication(runs_root=tmp_path, scan_roots=(tmp_path,))
    with _served_context(
        app,
        make_context,
        background_maintenance=True,
        poll_ms=100,
        capture_errors=True,
        viewport={"width": 1440, "height": 1000},
    ) as (base, context, expect, errors):
        page = context.new_page()
        page.goto(base, wait_until="domcontentloaded")
        page.locator("#connection-button").click()
        page.locator("#base-url").fill(url)
        page.locator("#api-key").fill("test-secret")
        assert page.locator("#model").count() == 0
        page.get_by_role("button", name="Save API connection").click()
        page.get_by_text(
            "API connection saved. Select its model in a conversation.", exact=True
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
        maybe_screenshot(page, SCREENSHOTS / "overview.png", full_page=True)
        page.locator("#first-request").press("Enter")
        page.get_by_text(
            "What question should we test, and what time budget should I use?", exact=True
        ).wait_for(timeout=40000)
        expect(page.locator("#send-message")).to_be_enabled(timeout=40000)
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
        maybe_screenshot(page, SCREENSHOTS / "interactive.png", full_page=True)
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
        expect(page.locator("#study-preparation")).to_be_hidden()
        expect(page.locator("#study-stage")).to_contain_text("Proposal ready")
        assert page.locator("#breadcrumb").count() == 0
        page.locator("#prepared-question").wait_for()
        maybe_screenshot(page, SCREENSHOTS / "study-brief.png", full_page=True)
        page.locator("#brief-editor > summary").click()
        expect(page.locator("#solver-development")).to_be_checked()
        page.locator("#solver-development").uncheck()
        page.locator("#brief-form .advanced > summary").click()
        assert page.locator("#study-tools").input_value() == "auto"
        assert page.locator("#study-tools").is_visible()
        expect(page.locator("#research-director")).to_be_checked()
        page.locator("#research-director").uncheck()
        page.locator("#review-model").fill("fixture-model")
        page.locator("#review-effort").select_option("high")
        assert page.locator("#research-director").bounding_box()["width"] <= 20
        maybe_screenshot(
            page, SCREENSHOTS / "research-director-settings.png", full_page=True
        )
        page.locator("#brief-editor > summary").click()
        from conjecture_solver.execution import probe_execution_backend

        bwrap_available = probe_execution_backend("bubblewrap")["available"]
        if bwrap_available:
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
            maybe_screenshot(page, SCREENSHOTS / "accepted-result.png", full_page=True)
        page.get_by_role("button", name="Interactive", exact=True).click()
        if bwrap_available:
            page.get_by_text(
                "The completed study found a reviewed counterexample.", exact=True
            ).wait_for(timeout=30000)
            expect(page.locator("#send-message")).to_be_enabled(timeout=30000)
        page.locator("#conversation-agent-picker").click()
        page.locator("#conversation-model").select_option("fixture-alternate")
        expect(page.locator("#agent-switch-warning")).to_be_visible()
        expect(page.locator("#agent-switch-warning")).to_contain_text("cache reuse")
        page.get_by_role("button", name="Dismiss session warning").click()
        expect(page.locator("#agent-switch-warning")).to_be_hidden()
        page.evaluate("renderProject()")
        expect(page.locator("#agent-switch-warning")).to_be_hidden()
        page.locator("#conversation-agent-picker").click()
        page.locator("#conversation-model").select_option("fixture-model")
        expect(page.locator("#agent-switch-warning")).to_be_hidden()
        page.locator("#conversation-model").select_option("fixture-alternate")
        expect(page.locator("#agent-switch-warning")).to_be_visible()
        page.locator("#conversation-model").select_option("fixture-model")
        expect(page.locator("#agent-switch-warning")).to_be_hidden()
        page.get_by_role("button", name="Research tools", exact=True).click()
        page.get_by_role("heading", name="Python research stack").wait_for()
        assert "Included" in page.locator("#installed-tool-grid").inner_text()
        assert "Not installed" in page.locator("#available-tool-grid").inner_text()
        maybe_screenshot(page, SCREENSHOTS / "tools.png", full_page=True)
        page.set_viewport_size({"width": 390, "height": 844})
        page.goto(f"{base}/workspace#home")
        page.locator("#first-request").wait_for()
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
        maybe_screenshot(page, SCREENSHOTS / "mobile.png", full_page=True)
        assert errors == []


def test_rich_chat_and_simulation_side_monitor(tmp_path, make_context):
    app = SimjectureWebApplication(runs_root=tmp_path, scan_roots=(tmp_path,))
    _reuse_workspace_probes(app)
    project = app.workspace.create({"name": "Wave figures"})
    directory = app.workspace.directory(project["id"])
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" width="300" height="160">'
        '<path d="M0 140L80 40L160 100L300 20" stroke="purple" fill="none"/></svg>'
    )
    (directory / "files/wave.svg").write_text(svg)
    with _served_context(
        app,
        make_context,
        poll_ms=100,
        capture_errors=True,
        viewport={"width": 1440, "height": 1000},
    ) as (base, context, expect, errors):
        page = context.new_page()
        context.grant_permissions(["clipboard-read", "clipboard-write"])
        page.goto(base + "/#project=" + project["id"], wait_until="domcontentloaded")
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
        expect(page.get_by_role("button", name="Copy code")).to_have_text("Copied")
        job = app.workspace.start_simulation(
            project["id"],
            dict(
                name="Wave evolution",
                command=(
                    "echo evolving; while [ ! -f continue ]; do sleep 0.02; done; "
                    "cp wave.svg result.svg; echo complete"
                ),
                timeout_seconds=45,
            ),
        )
        try:
            page.locator("#simulation-detail h3").filter(has_text="Wave evolution").wait_for(
                timeout=15000
            )
            expect(page.locator("#inspector-tabs")).to_have_attribute("active", "simulations")
            page.get_by_role("button", name="Stop run", exact=True).wait_for()
        finally:
            (Path(job["work_directory"]) / "continue").touch()
        page.locator("#simulation-detail .live-console").filter(has_text="complete").wait_for(
            timeout=20000
        )
        page.locator("#simulation-detail a").filter(has_text="result.svg").wait_for()
        expect(page.locator("#simulation-detail .run-outputs")).to_contain_text("result.svg")
        expect(page.locator("#simulation-detail .run-outputs")).not_to_contain_text("wave.svg")
        assert not page.locator("#simulation-detail .run-inputs").evaluate("e => e.open")
        assert page.locator("#simulation-detail .run-inputs figure").count() == 0
        assert page.locator("#sidebar-simulations").count() == 0
        page.locator("#simulation-list a").first.click()
        assert "simulation=" in page.url
        page.reload()
        page.locator("#simulation-detail h3").filter(has_text="Wave evolution").wait_for()
        assert "simulation=" + job["id"] in page.url
        assert page.locator("#interactive-panel").is_visible()
        command = app.workspace.start_simulation(
            project["id"],
            dict(name="Inspect environment", command="echo command-ready", kind="command"),
        )
        expect(page.locator("#command-count")).to_have_text("1", timeout=15000)
        expect(page.locator("#simulation-count")).to_have_text("1")
        expect(page.locator("#simulation-list a")).to_have_count(1)
        expect(page.locator("#simulation-list")).not_to_contain_text("Inspect environment")
        expect(page.locator("#inspector-tabs")).to_have_attribute("active", "simulations")
        page.locator('wa-tab[panel="commands"]').click()
        page.locator("#command-list a").click()
        assert "command=" + command["id"] in page.url
        page.reload()
        page.locator("#command-detail .live-console").filter(has_text="command-ready").wait_for()
        expect(page.locator("#command-detail .run-shared-files h4")).to_have_text(
            "Conversation files (shared)"
        )
        expect(page.locator("#inspector-tabs")).to_have_attribute("active", "commands")
        expect(page.locator("#simulation-list a")).to_have_count(1)
        page.locator('wa-tab[panel="simulations"]').click()
        page.locator("#simulation-list a").click()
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
        page.get_by_role("button", name="Expand right sidebar", exact=True).click()
        page.locator('wa-tab[panel="simulations"]').click()
        page.locator("#simulation-list a").click()
        assert page.locator("#research-inspector").is_visible()
        page.locator("#simulation-detail h3").filter(has_text="Wave evolution").wait_for()
        maybe_screenshot(page, SCREENSHOTS / "simulation-monitor.png", full_page=True)
        page.set_viewport_size({"width": 390, "height": 844})
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        expect(page.locator("#workspace-sidebar")).not_to_be_visible()
        expect(page.locator("#right-sidebar-toggle")).not_to_be_visible()
        expect(page.locator("#inspector-wide-toggle")).not_to_be_visible()
        expect(page.locator("#mobile-pane-switch")).to_be_visible()
        expect(page.locator("#research-inspector")).not_to_be_visible()
        page.locator("#mobile-pane-inspector").click()
        expect(page.locator("#research-inspector")).to_be_visible()
        expect(page.locator(".conversation-column")).not_to_be_visible()
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        page.locator("#mobile-pane-chat").click()
        expect(page.locator(".conversation-column")).to_be_visible()
        expect(page.locator("#research-inspector")).not_to_be_visible()
        page.get_by_role("button", name="Expand left sidebar", exact=True).click()
        expect(page.locator("#workspace-sidebar")).to_be_visible()
        assert errors == []


def test_legacy_solver_command_can_move_to_simulations_without_moving_files(
    tmp_path, make_context
):
    from tests.test_workspace_simulations import await_finished

    app = SimjectureWebApplication(runs_root=tmp_path, scan_roots=(tmp_path,))
    _reuse_workspace_probes(app)
    project = app.workspace.create({"name": "Legacy solver"})
    directory = app.workspace.directory(project["id"])
    job = app.workspace.start_simulation(
        project["id"], dict(name="Foil pilot", kind="command", command="echo field > field.txt")
    )
    await_finished(directory, job["id"])
    request = directory / "simulations" / job["id"] / "request.json"
    original = request.read_bytes()
    with _served_context(
        app, make_context, poll_ms=100, viewport={"width": 1440, "height": 1000}
    ) as (base, context, expect, _errors):
        page = context.new_page()
        page.goto(
            f"{base}/#project={project['id']}&command={job['id']}",
            wait_until="domcontentloaded",
        )
        expect(page.locator("#simulation-count")).to_have_text("0")
        page.get_by_role("button", name="Move to Simulations", exact=True).click()
        expect(page.locator("#simulation-count")).to_have_text("1")
        expect(page.locator("#command-count")).to_have_text("0")
        expect(page.locator("#simulation-detail h3")).to_have_text("Foil pilot")
        expect(page.locator("#simulation-detail .run-shared-files")).to_contain_text("field.txt")
        assert "simulation=" + job["id"] in page.url
        page.reload()
        expect(page.locator("#simulation-count")).to_have_text("1")
        page.get_by_role("button", name="Move to Commands", exact=True).click()
        expect(page.locator("#simulation-count")).to_have_text("0")
        expect(page.locator("#command-count")).to_have_text("1")
        assert request.read_bytes() == original
        assert (directory / "files/field.txt").read_text() == "field\n"


def test_chat_artifacts_resolve_beyond_the_bounded_file_index(tmp_path, make_context):
    app = SimjectureWebApplication(runs_root=tmp_path, scan_roots=(tmp_path,))
    _reuse_workspace_probes(app)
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
    with _served_context(app, make_context) as (base, context, _expect, _errors):
        page = context.new_page()
        page.goto(f"{base}/#project={project['id']}", wait_until="domcontentloaded")
        page.locator("#chat-input").wait_for()
        page.wait_for_function(
            "(id) => globalThis.state?.project?.id === id"
            " && Boolean(globalThis.WorkspaceRich?.render)",
            arg=project["id"],
        )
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


def test_all_run_history_is_reachable_through_pages_and_old_links(tmp_path, make_context):
    app = SimjectureWebApplication(runs_root=tmp_path, scan_roots=(tmp_path,))
    _reuse_workspace_probes(app)
    project = app.workspace.create({"name": "Long research history"})
    directory = app.workspace.directory(project["id"])
    for index in range(240):
        root = directory / "simulations" / f"{index:03d}-job"
        root.mkdir(parents=True)
        _write_json(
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
        _write_json(root / "state.json", dict(status="succeeded", finished_at=index + 1))
        (root / "output.log").write_text(f"Saved output {index}")
    with _served_context(
        app,
        make_context,
        poll_ms=100,
        capture_errors=True,
        viewport={"width": 1440, "height": 1000},
    ) as (base, context, expect, errors):
        page = context.new_page()
        page.goto(
            f"{base}/workspace#project={project['id']}&simulation=119-job",
            wait_until="domcontentloaded",
        )
        expect(page.locator("#simulation-count")).to_have_text("120")
        expect(page.locator("#command-count")).to_have_text("120")
        expect(page.locator("#simulation-list .simulation-item")).to_have_count(50)
        page.locator("#simulation-list .load-more-runs").click()
        expect(page.locator("#simulation-list .simulation-item")).to_have_count(100)
        page.locator("#simulation-list .load-more-runs").click()
        expect(page.locator("#simulation-list .simulation-item")).to_have_count(120)
        page.locator('#simulation-list a[href*="simulation=000-job"]').click()
        expect(page.locator("#simulation-detail .live-console")).to_have_text("Saved output 0")
        page.reload()
        expect(page.locator("#simulation-detail h3")).to_have_text("History 0")
        expect(page.locator("#simulation-detail .live-console")).to_have_text("Saved output 0")
        # An old direct link stays visible alongside the newest page.
        expect(page.locator('#simulation-list a[href*="simulation=000-job"]')).to_be_visible()
        page.locator('wa-tab[panel="commands"]').click()
        page.locator("#command-list .load-more-runs").click()
        page.locator("#command-list .load-more-runs").click()
        expect(page.locator("#command-list .simulation-item")).to_have_count(120)
        page.locator('#command-list a[href*="command=120-job"]').click()
        expect(page.locator("#command-detail .live-console")).to_have_text("Saved output 120")
        assert not errors


def test_selected_simulation_files_do_not_mix_run_outputs_and_project_results(
    tmp_path, make_context
):
    from tests.test_workspace_simulations import await_finished

    app = SimjectureWebApplication(runs_root=tmp_path, scan_roots=(tmp_path,))
    _reuse_workspace_probes(app)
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
    with _served_context(
        app,
        make_context,
        poll_ms=100,
        capture_errors=True,
        viewport={"width": 1440, "height": 1000},
    ) as (base, context, expect, errors):
        page = context.new_page()
        page.goto(base + "/#project=" + project["id"], wait_until="domcontentloaded")
        page.locator('wa-tab[panel="simulations"]').click()
        for number, run in enumerate(runs, 1):
            page.locator("#simulation-list a").filter(has_text=f"Case {number}").click()
            detail = page.locator("#simulation-detail")
            expect(detail.locator("h3")).to_have_text(f"Case {number}")
            outputs = detail.locator(".run-outputs")
            link = outputs.locator("a.file-row").filter(has_text="result.svg")
            link.wait_for()
            href = link.get_attribute("href")
            assert f"simulation={run['id']}" in href
            assert f"Run {number}" in page.request.get(base + href).text()
            expect(outputs).not_to_contain_text("comparison.svg")
            copied = detail.locator(".run-inputs")
            assert not copied.evaluate("e => e.open")
            assert copied.locator("figure").count() == 0
            copied.locator("summary").click()
            copied.get_by_role("link", name="comparison.svg", exact=True).wait_for()
            if number == 1:
                outputs.get_by_role("link", name="input.txt", exact=True).wait_for()
                expect(outputs).to_contain_text("Changed from the copied input")
            else:
                expect(outputs).not_to_contain_text("input.txt")
            copied.locator("summary").click()
        page.reload()
        expect(page.locator("#simulation-detail h3")).to_have_text("Case 2")
        expect(page.locator("#simulation-detail .run-outputs")).not_to_contain_text(
            "comparison.svg"
        )
        page.locator('wa-tab[panel="files"]').click()
        expect(page.locator("#project-files")).to_contain_text("comparison.svg")
        expect(page.locator('wa-tab[panel="files"]')).to_have_text("Files")
        assert errors == []
