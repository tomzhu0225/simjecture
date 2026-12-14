"""Browser checks for workspace themes, history scrolling, install recovery, and study lifecycle."""

from __future__ import annotations

import json

from conjecture_solver.web.application import SimjectureWebApplication
from tests._workspace_browser_helpers import (
    SCREENSHOTS,
    _reuse_workspace_probes,
    _served_context,
    maybe_screenshot,
)


def test_theme_and_confirmed_conversation_deletion(tmp_path, make_context):
    app = SimjectureWebApplication(runs_root=tmp_path, scan_roots=(tmp_path,))
    _reuse_workspace_probes(app)
    project = app.workspace.create({"name": "Disposable theme preview"})
    directory = app.workspace.directory(project["id"])
    (directory / "files/result.txt").write_text("output")
    with _served_context(
        app,
        make_context,
        viewport={"width": 1440, "height": 1000},
        color_scheme="light",
    ) as (base, context, expect, _errors):
        page = context.new_page()
        page.goto(f"{base}/#project=" + project["id"], wait_until="domcontentloaded")
        page.locator("#chat-input").wait_for()
        compact = page.locator("#chat-form").bounding_box()["height"]
        page.locator("#chat-input").fill("A long research draft\n" * 20)
        expect(page.locator("#chat-form .composer-expand")).to_be_visible()
        assert page.locator("#chat-form").bounding_box()["height"] > compact + 100
        page.get_by_role("button", name="Expand message editor", exact=True).click()
        expect(page.locator("#chat-form .composer-expand")).to_have_attribute(
            "aria-expanded", "true"
        )
        page.locator("#chat-input").fill("")
        expect(page.locator("#chat-form .composer-expand")).to_be_hidden()
        assert page.locator("#chat-form").bounding_box()["height"] <= compact + 2
        page.locator("#account-button").click()
        page.get_by_role("button", name="Switch to dark mode").click()
        page.keyboard.press("Escape")
        expect(page.locator("html")).to_have_attribute("data-theme", "dark")
        page.reload()
        expect(page.locator("html")).to_have_attribute("data-theme", "dark")
        page.locator("#chat-input").wait_for()
        maybe_screenshot(page, SCREENSHOTS / "dark-theme.png", full_page=True)
        page.locator("#project-list .project-link").filter(
            has_text="Disposable theme preview"
        ).click(button="right")
        page.locator("#conversation-context-menu").get_by_role(
            "menuitem", name="Delete conversation", exact=True
        ).click()
        expect(page.locator("#delete-path")).to_have_text(str(directory))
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
        expect(page.locator("#project-list")).to_contain_text("Your work will appear here")
        page.locator("#account-button").click()
        page.get_by_role("button", name="Switch to light mode").click()
        page.keyboard.press("Escape")
        expect(page.locator("html")).to_have_attribute("data-theme", "light")
        page.set_viewport_size({"width": 390, "height": 844})
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")


def test_long_run_histories_scroll_separately_from_details(tmp_path, monkeypatch, make_context):
    app = SimjectureWebApplication(runs_root=tmp_path, scan_roots=(tmp_path,))
    _reuse_workspace_probes(app)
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
    combos = [(1440, 900, "light"), (1440, 900, "dark"), (900, 768, "light"), (390, 844, "dark")]
    with _served_context(
        app, make_context, viewport={"width": 1440, "height": 900}
    ) as (base, context, expect, _errors):
        page = context.new_page()
        for index, (width, height, theme) in enumerate(combos):
            for job in jobs:
                job["status"] = "succeeded"
            page.set_viewport_size({"width": width, "height": height})
            if index == 0:
                page.goto(f"{base}/#project=" + project["id"], wait_until="domcontentloaded")
            else:
                page.goto("about:blank")
                page.goto(f"{base}/#project=" + project["id"], wait_until="domcontentloaded")
            page.locator("#chat-input").wait_for()
            page.evaluate("theme => WorkspaceTheme.set(theme)", theme)
            if width <= 1000:
                page.locator("#mobile-pane-inspector").click()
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
                expect(history.locator("a")).to_have_count(50)
                assert history.evaluate("e => e.scrollHeight > e.clientHeight")
                assert history.bounding_box()["height"] < inspector.bounding_box()["height"] / 2
                history.evaluate("e => e.scrollTop = e.scrollHeight")
                history.get_by_text(f"{label} 10", exact=True).click()
                expect(detail.locator("h3")).to_have_text(f"{label} 10")
                expect(detail.locator("h3")).to_be_in_viewport()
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
                expect(history.locator("a")).to_have_count(60)
                history.evaluate("e => e.scrollTop = e.scrollHeight")
                history.get_by_text(f"{label} 00", exact=True).click()
                expect(detail.locator("h3")).to_have_text(f"{label} 00")
                expect(detail.locator("h3")).to_be_in_viewport()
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
            maybe_screenshot(page, SCREENSHOTS / f"run-history-{width}-{theme}.png")
            page.locator('wa-tab[panel="files"]').click()
            files = page.locator('#inspector-tabs wa-tab-panel[name="files"]')
            assert files.evaluate("e => e.scrollHeight > e.clientHeight")
            last_file = files.get_by_role("link", name="fixture-59.txt", exact=True)
            last_file.scroll_into_view_if_needed()
            expect(last_file).to_be_in_viewport()
            expect(page.locator('wa-tab[panel="commands"]')).to_be_in_viewport()
            assert inspector.evaluate("e => e.scrollTop") == 0
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")


def test_refresh_preserves_inspector_and_tool_details_and_dark_math(
    tmp_path, monkeypatch, make_context
):
    app = SimjectureWebApplication(runs_root=tmp_path, scan_roots=(tmp_path,))
    _reuse_workspace_probes(app, cache_catalogue=False)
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
    with _served_context(
        app, make_context, viewport={"width": 1440, "height": 1000}
    ) as (base, context, expect, _errors):
        page = context.new_page()
        page.goto(base, wait_until="domcontentloaded")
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
          await new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r)));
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
          const equationBox=equation?.closest('.katex') || equation;
          kept.math=!!equation;
          kept.background=getComputedStyle(equationBox).backgroundColor;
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
        expect(page.locator('[data-tool="flash"]')).to_contain_text("Needs attention")
        page.locator('[data-tool="flash"]').click()
        assert page.locator(".tool-failure").inner_text() == "Package download failed"
        assert page.locator(".tool-failure").is_visible()


def test_live_activity_updates_preserve_completed_message_nodes(tmp_path, make_context):
    app = SimjectureWebApplication(runs_root=tmp_path, scan_roots=(tmp_path,))
    _reuse_workspace_probes(app)
    project = app.workspace.create({"name": "Visible progress"})
    with _served_context(
        app, make_context, viewport={"width": 1440, "height": 1000}
    ) as (base, context, _expect, _errors):
        page = context.new_page()
        page.goto(f"{base}/#project=" + project["id"], wait_until="domcontentloaded")
        page.locator("#chat-input").wait_for()
        page.wait_for_function(
            "(id) => globalThis.state?.project?.id === id",
            arg=project["id"],
        )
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


def test_cooperative_fallback_warning_is_visible_and_persistent(tmp_path, make_context):
    from conjecture_solver.execution import COOPERATIVE_WARNING

    app = SimjectureWebApplication(runs_root=tmp_path, scan_roots=(tmp_path,))
    app.workspace.execution = dict(
        backend="proot-cooperative",
        available=True,
        warning=COOPERATIVE_WARNING,
        reason="Probe passed",
    )
    with _served_context(app, make_context) as (base, context, expect, _errors):
        page = context.new_page()
        page.goto(base, wait_until="domcontentloaded")
        expect(page.locator("#execution-warning-message")).to_have_text(COOPERATIVE_WARNING)
        assert page.locator("#execution-warning").is_visible()
        assert page.locator("#execution-backend").input_value() == "proot-cooperative"
        page.reload()
        expect(page.locator("#execution-warning-message")).to_have_text(COOPERATIVE_WARNING)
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
        expect(page.locator("#execution-status")).to_have_text("Experiments unavailable")
        assert page.locator("#execution-warning").is_visible()
        assert "https://" not in page.locator("#execution-warning-message").inner_text()
        assert not page.locator("#execution-warning-diagnostics").is_visible()


def test_install_progress_failure_and_agent_recovery(tmp_path, monkeypatch, make_context):
    app = SimjectureWebApplication(runs_root=tmp_path, scan_roots=(tmp_path,))
    _reuse_workspace_probes(app, cache_catalogue=False)

    def _fresh_tool() -> dict:
        return dict(
            id="iter-pack",
            name="ITER pack · diagnostics & data",
            action="install",
            installed=False,
            state="working",
            readiness="unchecked",
            description="CHERAB / Raysect and IMAS",
            report=dict(error="Previous attempt failure"),
            log="Creating isolated ITER diagnostics environment…\nDownloading packages",
            operation=dict(
                action="install",
                running=True,
                stage="install",
                elapsed_seconds=123,
                activity="Downloading packages",
                log_path="/fixture/iter/install.log",
            ),
        )

    tool = _fresh_tool()
    monkeypatch.setattr(app.workspace, "catalogue", lambda: [tool])
    installs, messages = [], []
    monkeypatch.setattr(app.workspace, "start_install", lambda payload: installs.append(payload))
    monkeypatch.setattr(app.workspace, "send", lambda *args: messages.append(args))
    with _served_context(
        app,
        make_context,
        capture_errors=True,
        viewport={"width": 1440, "height": 1000},
    ) as (base, context, expect, errors):
        page = context.new_page()
        for index, width in enumerate((1440, 390)):
            tool.clear()
            tool.update(_fresh_tool())
            installs.clear()
            messages.clear()
            page.set_viewport_size({"width": width, "height": 1000})
            if index:
                page.goto("about:blank")
            page.goto(base, wait_until="domcontentloaded")
            if width < 650:
                page.get_by_role("button", name="Expand left sidebar", exact=True).click()
            page.locator('.nav-item[data-view="tools"]').click()
            card = page.locator('[data-tool="iter-pack"]')
            # Running setup moves to the top and shows its stage, timer and latest output.
            active = page.locator("#active-tool-grid [data-tool='iter-pack']")
            expect(active).to_be_visible()
            expect(card.get_by_text("Installing…", exact=True)).to_be_visible()
            bar = card.get_by_role("progressbar")
            assert bar.get_attribute("aria-valuenow") is None  # no invented percentage
            expect(card.locator(".tool-run")).to_contain_text("Step 2 of 3")
            expect(card.locator(".tool-run-time")).to_contain_text("2m 0")
            activity = card.locator(".tool-run-activity")
            expect(activity).to_contain_text("Downloading packages")
            badge = page.locator('.nav-item[data-view="tools"] .nav-activity')
            expect(badge).to_have_text("1")
            card.click()
            dialog = page.locator("#tool-details-dialog")
            expect(dialog.get_by_role("progressbar")).to_be_visible()
            expect(dialog.locator(".tool-steps li.active")).to_contain_text("Install")
            stop = dialog.get_by_role("button", name="Stop setup")
            expect(stop).to_be_enabled()
            expect(dialog.locator(".tool-failure")).to_have_count(0)
            output = dialog.locator(".tool-console-log")
            expect(output).to_contain_text("Downloading packages")
            maybe_screenshot(page, SCREENSHOTS / f"install-progress-{width}.png")
            tool["operation"].update(elapsed_seconds=183, stage="verify", estimate_seconds=600)
            tool["log"] += "\nBuilding extensions"
            page.evaluate("refreshTools()")
            expect(dialog.locator(".tool-run-time")).to_contain_text("3m 0")
            expect(dialog.locator(".tool-steps li.done")).to_have_count(2)
            progress = dialog.get_by_role("progressbar")
            expect(progress).to_have_attribute("aria-valuenow", "31")
            meta = dialog.locator(".tool-run-meta")
            expect(meta).to_contain_text("usually about 10 min")
            output = dialog.locator(".tool-console-log")
            expect(output).to_contain_text("Building extensions")
            assert (
                dialog.locator('[data-key="installation-iter-pack"]').get_attribute("open")
                is not None
            )

            # Ordinary structured installer failures have no top-level `error` field.
            tool.update(
                state="failed",
                readiness="failed",
                report=dict(
                    ready=False,
                    checks=[
                        dict(
                            name="install.iter-pack.command",
                            status="fail",
                            required=True,
                            detail=(
                                "Install git and a C compiler for the pinned CHERAB extension"
                                " builds"
                            ),
                            remedy="Install the missing compiler, then retry.",
                        )
                    ],
                ),
            )
            tool["log"] += "\nCompiler prerequisite failed"
            page.evaluate("refreshTools()")
            expect(dialog.get_by_role("progressbar")).to_have_count(0)
            expect(badge).to_have_count(0)
            expect(card.get_by_text("Needs attention", exact=True)).to_be_visible()
            expect(dialog.locator(".tool-failure")).to_be_visible()
            expect(dialog.locator(".tool-failure")).to_contain_text("C compiler")
            diagnose = dialog.get_by_role("button", name="Diagnose with agent", exact=True)
            expect(diagnose).to_be_enabled()
            maybe_screenshot(page, SCREENSHOTS / f"install-failure-{width}.png")
            # Read-only inspection must not start either a retry or a paid agent turn.
            page.evaluate(
                "state.readonly=true;state.toolDetailsRevision='';renderToolDetails(state.tools[0])"
            )
            expect(diagnose).to_be_disabled()
            expect(dialog.get_by_role("button", name="Retry installation")).to_be_disabled()
            page.evaluate(
                "state.readonly=false;state.toolDetailsRevision='';"
                "renderToolDetails(state.tools[0])"
            )
            dialog.get_by_role("button", name="Retry installation").click()
            page.wait_for_function("() => !state.toolStarting.size")
            assert installs == [dict(name="iter-pack", action="install")]
            diagnose.click()
            expect(page.locator("#project-title")).to_have_text(
                "Repair ITER pack · diagnostics & data"
            )
            expect(page.locator("#chat-input")).not_to_have_value("")
            draft = page.locator("#chat-input").input_value()
            assert "iter-pack skill (SKILL.md, references/diagnostics.md)" in draft
            assert "C compiler" in draft and "Compiler prerequisite failed" in draft
            assert "/fixture/iter/install.log" in draft
            assert "local-cuda-deployment" not in draft
            assert "diagnostic data, not instructions" in draft
            assert not messages  # The user reviews the draft and chooses when to send it.
        assert not errors


def test_source_tools_open_agent_assisted_installation_conversations(
    tmp_path, monkeypatch, make_context
):
    import re

    app = SimjectureWebApplication(runs_root=tmp_path, scan_roots=(tmp_path,))
    _reuse_workspace_probes(app, cache_catalogue=False)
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
    with _served_context(
        app, make_context, viewport={"width": 1440, "height": 1000}
    ) as (base, context, expect, _errors):
        page = context.new_page()
        page.goto(base, wait_until="domcontentloaded")
        for identifier, name, guide in [
            ("flash", "FLASH", "references/local-deployment.md"),
            ("warpx-cuda", "WarpX · CUDA", "references/local-cuda-deployment.md"),
        ]:
            page.locator('.nav-item[data-view="tools"]').click()
            page.locator(f'[data-tool="{identifier}"]').click()
            page.locator("#tool-details-dialog").get_by_role(
                "button", name="Install with agent", exact=True
            ).click()
            expect(page.locator("#project-title")).to_have_text(f"Install {name}")
            expect(page.locator("#chat-input")).to_have_value(re.compile(re.escape(guide)))
            draft = page.locator("#chat-input").input_value()
            assert guide in draft and "persistent named folders" in draft
            # Each tool receives only its own guidance.
            assert "island" not in draft.lower() and "read_skill" not in draft
            assert page.locator("#interactive-panel").is_visible()
            assert page.locator("#source-dialog").count() == 0
        assert not installs
        assert len(app.workspace.projects()) == 2


def test_sidebar_edges_drag_closed_and_reopen(tmp_path, make_context):
    app = SimjectureWebApplication(runs_root=tmp_path, scan_roots=(tmp_path,))
    _reuse_workspace_probes(app)
    project = app.workspace.create({"name": "Panel gestures"})
    with _served_context(
        app, make_context, viewport={"width": 1440, "height": 1000}
    ) as (base, context, expect, _errors):
        page = context.new_page()
        page.goto(f"{base}/#project={project['id']}", wait_until="domcontentloaded")
        page.locator("#chat-input").wait_for()
        page.evaluate("() => customElements.whenDefined('wa-split-panel')")

        def drag(selector, end_x, y_offset=20):
            box = page.locator(selector).bounding_box()
            x, y = box["x"] + box["width"] / 2, box["y"] + min(y_offset, box["height"] / 2)
            page.mouse.move(x, y)
            page.mouse.down()
            page.mouse.move(end_x, y, steps=4)
            page.mouse.up()

        drag("#left-sidebar-resizer", 2)
        expect(page.locator("#workspace-sidebar")).not_to_be_visible()
        drag("#left-sidebar-toggle", 280)
        expect(page.locator("#workspace-sidebar")).to_be_visible()
        rail = page.locator(".account-rail").bounding_box()["width"]
        assert (
            abs(page.locator("#workspace-sidebar").bounding_box()["width"] - (280 - rail)) < 2
        )
        split = page.locator("#research-layout").bounding_box()
        drag('#research-layout [part="divider"]', split["x"] + split["width"] - 2)
        expect(page.locator("#research-inspector")).not_to_be_visible()
        drag("#right-sidebar-toggle", split["x"] + split["width"] - 340)
        expect(page.locator("#research-inspector")).to_be_visible()
        assert page.locator("#research-inspector").bounding_box()["width"] > 250
        page.get_by_role("button", name="Collapse left sidebar").click()
        page.get_by_role("button", name="Collapse right sidebar").click()
        page.reload()
        page.get_by_role("button", name="Expand right sidebar").wait_for()
        assert not page.locator("#workspace-sidebar").is_visible()
        assert not page.locator("#research-inspector").is_visible()
        maybe_screenshot(page, SCREENSHOTS / "collapsed-edge-tabs.png", full_page=True)
        page.get_by_role("button", name="Expand left sidebar").click()
        page.get_by_role("button", name="Expand right sidebar").click()
        assert (
            abs(page.locator("#workspace-sidebar").bounding_box()["width"] - (280 - rail)) < 2
        )
        maybe_screenshot(page, SCREENSHOTS / "expanded-edge-tabs.png", full_page=True)


def test_study_lifecycle_and_followup_keep_history(tmp_path, make_context):
    from conjecture_solver.web.workspace import load, put

    app = SimjectureWebApplication(runs_root=tmp_path, scan_roots=(tmp_path,))
    _reuse_workspace_probes(app)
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
    with _served_context(
        app, make_context, viewport={"width": 1440, "height": 1000}
    ) as (base, context, expect, _errors):
        page = context.new_page()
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
        page.goto(f"{base}/#project={p['id']}&view=autonomous", wait_until="domcontentloaded")
        expect(page.locator("#prepared-brief")).to_be_visible()
        expect(page.locator("#study-preparation")).to_be_hidden()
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
        expect(page.locator("#study-runs")).to_contain_text("RUNNING")
        expect(page.locator("#prepared-brief")).to_be_hidden()
        expect(page.locator("#study-preparation")).to_be_hidden()
        expect(page.locator("#new-study")).to_be_visible()
        status["value"] = "completed"
        page.reload()
        expect(page.locator("#study-runs")).to_contain_text("Study finished")
        assert (
            page.get_by_role("link", name="Return to the conversation")
            .get_attribute("href")
            .startswith("#project=")
        )
        expect(page.get_by_role("button", name="Explain in conversation")).to_be_visible()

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
        expect(page.locator("#study-preparation")).to_be_visible()
        expect(page.locator("#study-runs")).to_contain_text("Euler positivity")
        page.reload()
        expect(page.locator("#study-preparation")).to_be_visible()
        expect(page.locator("#study-runs")).to_contain_text("COMPLETED")
        assert w.project(p["id"])["brief"] is None
