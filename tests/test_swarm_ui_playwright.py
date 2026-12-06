"""Playwright UI tests for uncapped interactive and autonomous swarm controls."""

from __future__ import annotations

import socket
import threading
import time
from pathlib import Path
from urllib.parse import urlencode

import pytest

from conjecture_solver.research_service import ResearchService
from conjecture_solver.web.application import SimjectureWebApplication
from conjecture_solver.web.server import create_server


def _make_35_worker_swarm(swarm_id: str = "swarm_burst_35") -> dict:
    members = []
    for idx in range(1, 31):
        if idx <= 25:
            status = "succeeded"
        elif idx <= 28:
            status = "running"
        else:
            status = "failed"
        members.append(
            {
                "id": f"sw_s0_{idx}",
                "name": f"analyst-{idx}",
                "slug": f"analyst-{idx}",
                "role": "analyst",
                "stage": 0,
                "status": status,
                "live": status == "running",
                "depends_on": [],
                "elapsed_seconds": 4.2,
                "timeout_seconds": 600.0,
                "summary": f"Completed branch {idx}" if status == "succeeded" else None,
                "handoff": (
                    {"summary": f"Completed branch {idx}"} if status == "succeeded" else None
                ),
                "error": "Numerical divergence" if status == "failed" else None,
                "cancel_requested": False,
                "deliverables": (
                    [
                        {
                            "name": f"branch_{idx}.json",
                            "path": f"swarm_results/{swarm_id}/sw_s0_{idx}/branch_{idx}.json",
                            "bytes": 256,
                            "sha256": "0" * 64,
                        }
                    ]
                    if status == "succeeded"
                    else []
                ),
            }
        )
    for idx in range(1, 6):
        status = "succeeded" if idx <= 2 else ("waiting_deps" if idx <= 4 else "running")
        members.append(
            {
                "id": f"sw_s1_{idx}",
                "name": f"synth-{idx}",
                "slug": f"synth-{idx}",
                "role": "synthesizer",
                "stage": 1,
                "status": status,
                "live": status == "running",
                "depends_on": ["analyst-1"],
                "elapsed_seconds": 1.5,
                "timeout_seconds": 600.0,
                "summary": f"Synthesized batch {idx}" if status == "succeeded" else None,
                "handoff": (
                    {"summary": f"Synthesized batch {idx}"} if status == "succeeded" else None
                ),
                "error": None,
                "cancel_requested": False,
                "deliverables": [],
            }
        )
    counts = {
        "total": 35,
        "active": 6,
        "queued": 0,
        "waiting": 2,
        "running": 4,
        "succeeded": 27,
        "failed": 2,
        "cancelled": 0,
        "skipped": 0,
    }
    board = [
        {
            "seq": 1,
            "id": "msg_1",
            "timestamp": 1700000000.0,
            "sender": "leader",
            "sender_role": "coordinator",
            "recipient": "all",
            "kind": "brief",
            "content": "Launching 35-worker parameter sweep across two stages.",
            "attachments": [],
        },
    ]
    return {
        "id": swarm_id,
        "title": "35-Worker Parameter Sweep",
        "objective": "Sweep 30 regimes in parallel and synthesize 5 summaries.",
        "strategy": "parallel_explore",
        "status": "running",
        "live": True,
        "max_concurrent": None,
        "counts": counts,
        "head_seq": 1,
        "members": members,
        "board": board,
    }


def _make_single_tail_stage_swarm(swarm_id: str = "swarm_single_tail") -> dict:
    base = _make_35_worker_swarm(swarm_id)
    members = base["members"][:9] + [base["members"][30]]
    return {
        "id": swarm_id,
        "title": "10-Worker Single-Synthesizer Swarm",
        "objective": "Run 9 stage-1 analysts and 1 stage-2 synthesizer.",
        "strategy": "parallel_explore",
        "status": "running",
        "live": True,
        "max_concurrent": None,
        "counts": {
            "total": 10,
            "active": 1,
            "queued": 0,
            "waiting": 0,
            "running": 1,
            "succeeded": 9,
            "failed": 0,
            "cancelled": 0,
            "skipped": 0,
        },
        "head_seq": 1,
        "members": members,
        "board": [],
    }


@pytest.fixture
def swarm_site(tmp_path, monkeypatch):
    app = SimjectureWebApplication(runs_root=tmp_path / "runs", scan_roots=(tmp_path,))
    monkeypatch.setattr(
        app.workspace, "default_agent", lambda: {"backend": "builtin", "model": "fixture"}
    )
    project = app.workspace.create({"name": "Swarm UI test conversation"})
    app.workspace.save_brief(
        project["id"],
        {
            "question": "Check convergence order.",
            "success_criteria": "Measure L2 error across 3 grids.",
            "constraints": "",
            "hours": 1,
            "completion_policy": "answer",
        },
    )
    study = ResearchService.create(tmp_path / "study", "Swarm UI test hypothesis")
    campaign = app.registry.register(study.root)
    server = create_server(app, port=0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}", project["id"], campaign
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


@pytest.fixture
def hosted_site(tmp_path):
    uvicorn = pytest.importorskip("uvicorn")
    from conjecture_solver.public import server as public_server

    app = public_server.create_app(tmp_path / "hosted", dispatch=False, secure_cookies=False)
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    origin = f"http://127.0.0.1:{listener.getsockname()[1]}"
    server = uvicorn.Server(uvicorn.Config(app, log_level="error"))
    thread = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
    thread.start()
    try:
        deadline = time.monotonic() + 10
        while not server.started and time.monotonic() < deadline:
            time.sleep(0.02)
        assert server.started
        yield origin
    finally:
        server.should_exit = True
        thread.join(timeout=10)
        listener.close()


@pytest.fixture(scope="module")
def chromium_browser():
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as runtime:
        executable = Path(runtime.chromium.executable_path)
        if not executable.is_file():
            pytest.skip(f"Playwright Chromium executable is not installed: {executable}")
        browser = runtime.chromium.launch(headless=True)
        try:
            yield browser
        finally:
            browser.close()


@pytest.fixture
def page_expect(chromium_browser):
    context = chromium_browser.new_context(viewport={"width": 1440, "height": 1000})
    errors: list[str] = []
    context.on("page", lambda p: p.on("pageerror", lambda err: errors.append(str(err))))
    page = context.new_page()
    try:
        yield page, pytest.importorskip("playwright.sync_api").expect
        assert not errors
    finally:
        context.close()


def test_monitor_study_swarm_35_workers_filters_board_stop_and_i18n(swarm_site, page_expect):
    base, _, campaign = swarm_site
    page, expect = page_expect
    swarm_record = _make_35_worker_swarm()
    single_tail_swarm = _make_single_tail_stage_swarm("swarm_monitor_single_tail")
    control_calls: list[dict] = []

    def intercept_snapshot(route):
        response = route.fetch()
        data = response.json()
        engine = data.setdefault("engine", {})
        engine["director_policy"] = {"enabled": True, "interval_seconds": 300}
        engine["director_decisions"] = [
            {
                "decision": "continue",
                "budget_feasibility": "feasible",
                "scientific_feasibility": "feasible",
                "rationale": "Trimming a failing worker.",
                "next_action": "Focus remaining workers.",
                "swarm_control_actions": [{"worker_id": "sw_s0_29", "status": "stopped"}],
            }
        ]
        engine["swarm"] = {
            "enabled": True,
            "effective_max_workers": None,
            "policy_cap": None,
            "counts": swarm_record["counts"],
            "swarms": [swarm_record, single_tail_swarm],
            "active_workers": [m for m in swarm_record["members"] if m["live"]],
            "recent_completed": [],
            "recent_board": swarm_record["board"],
        }
        route.fulfill(json=data)

    def intercept_control(route):
        control_calls.append(route.request.post_data_json)
        route.fulfill(json={"ok": True})

    page.route("**/api/snapshot?*", intercept_snapshot)
    page.route("**/api/workspace/study-swarm-control", intercept_control)
    page.goto(base + f"/monitor?campaign={campaign}")
    panel = page.locator("#research-trace .study-swarm")
    expect(panel).to_be_visible(timeout=5000)
    expect(panel).to_contain_text("6 active · 35 total")
    expect(panel).to_contain_text("Uncapped")
    expect(page.locator("#research-trace .research-director")).to_contain_text(
        "Swarm stop: sw_s0_29 (stopped)"
    )

    # 35 workers -> filter pills + collapsible stage groups
    expect(panel.locator(".study-swarm-filter")).to_have_count(4)
    expect(panel.locator('[data-study-swarm-filter="all"]')).to_have_text("All (35)")
    expect(panel.locator('[data-study-swarm-filter="active"]')).to_have_text("Active (6)")
    expect(panel.locator('[data-study-swarm-filter="done"]')).to_have_text("Done (27)")
    expect(panel.locator('[data-study-swarm-filter="failed"]')).to_have_text("Issues (2)")
    expect(panel.locator("details.study-swarm-stage")).to_have_count(2)
    expect(panel.locator("summary.study-swarm-stage-summary").first).to_have_text(
        "Stage 1 · 30 agents"
    )
    expect(panel.locator("summary.study-swarm-stage-summary").nth(1)).to_have_text(
        "Stage 2 · 5 agents"
    )
    expect(panel.locator(".study-swarm-worker.is-compact")).to_have_count(35)

    # Filter pills narrow visible workers accurately
    panel.locator('[data-study-swarm-filter="failed"]').click()
    expect(panel.locator(".study-swarm-worker")).to_have_count(2)
    panel.locator('[data-study-swarm-filter="active"]').click()
    expect(panel.locator(".study-swarm-worker")).to_have_count(6)
    panel.locator('[data-study-swarm-filter="all"]').click()
    expect(panel.locator(".study-swarm-worker")).to_have_count(35)

    # Deliverable link points to artifactUrl
    artifact_link = panel.locator(".study-swarm-artifact").first
    expect(artifact_link).to_have_text("branch_1.json")
    assert "swarm_results" in (artifact_link.get_attribute("href") or "")

    # Stop worker & Stop swarm invoke study-swarm-control
    panel.locator(".study-swarm-stop-worker").first.click()
    expect(page.locator("#toast")).to_be_visible()
    assert control_calls[-1]["action"] == "stop_worker"
    assert control_calls[-1]["swarm_id"] == "swarm_burst_35"
    panel.locator(".study-swarm-stop").click()
    assert control_calls[-1] == {
        "campaign": campaign,
        "action": "stop_swarm",
        "swarm_id": "swarm_burst_35",
    }

    # Board tab & live steering composer (including mid-flight poll re-render race)
    panel.locator('[data-study-swarm-view="board"]').click()
    expect(panel.locator(".study-swarm-board-feed")).to_contain_text(
        "Launching 35-worker parameter sweep across two stages."
    )
    held_post = []

    def intercept_board_post(route):
        body = route.request.post_data_json
        control_calls.append(body)
        if body.get("action") == "post_board":
            held_post.append(route)
        else:
            route.fulfill(json={"ok": True})

    page.unroute("**/api/workspace/study-swarm-control")
    page.route("**/api/workspace/study-swarm-control", intercept_board_post)
    panel.locator(".study-swarm-composer input").fill("Prioritize high-Re regime")
    panel.locator('.study-swarm-composer button[type="submit"]').click()
    # Simulate an SSE/poll renderResearchTrace() arriving while POST is still in-flight
    page.wait_for_function(
        "() => document.querySelector('.study-swarm-composer input')?.value === ''"
    )
    page.evaluate("renderResearchTrace()")
    assert held_post
    held_post.pop().fulfill(json={"ok": True})
    expect(panel.locator(".study-swarm-composer input")).to_have_value("")
    expect(panel.locator(".study-swarm-composer input")).to_be_enabled()
    assert control_calls[-1] == {
        "campaign": campaign,
        "action": "post_board",
        "swarm_id": "swarm_burst_35",
        "message": "Prioritize high-Re regime",
        "recipient": "all",
    }

    # Live zh-CN switch
    panel.locator('[data-study-swarm-view="agents"]').click()
    page.evaluate("SimjectureI18n.setLanguage('zh-CN')")
    expect(panel).to_contain_text("6 个运行中 · 共 35 个")
    expect(panel).to_contain_text("无上限")
    expect(panel.locator('[data-study-swarm-filter="all"]')).to_have_text("全部 (35)")
    expect(panel.locator(".study-swarm-stop")).to_have_text("停止蜂群")
    expect(page.locator("#research-trace .research-director")).to_contain_text("停止蜂群：sw_s0_29")
    expect(panel.locator("summary.study-swarm-stage-summary").first).to_have_text(
        "阶段 1 · 30 个代理"
    )
    expect(panel.locator("summary.study-swarm-stage-summary").nth(1)).to_have_text(
        "阶段 2 · 5 个代理"
    )
    assert "集群" not in page.locator("#research-trace").inner_text()

    # Singular stage header (1 agent) in EN and zh-CN
    panel.locator("select.study-swarm-select").select_option("swarm_monitor_single_tail")
    expect(panel.locator("summary.study-swarm-stage-summary").first).to_have_text(
        "阶段 1 · 9 个代理"
    )
    expect(panel.locator("summary.study-swarm-stage-summary").nth(1)).to_have_text(
        "阶段 2 · 1 个代理"
    )
    page.evaluate("SimjectureI18n.setLanguage('en')")
    expect(panel.locator("summary.study-swarm-stage-summary").first).to_have_text(
        "Stage 1 · 9 agents"
    )
    expect(panel.locator("summary.study-swarm-stage-summary").nth(1)).to_have_text(
        "Stage 2 · 1 agent"
    )


def test_run_settings_swarm_workers_cap_values(swarm_site, page_expect):
    base, _, campaign = swarm_site
    page, expect = page_expect
    page.goto(base + f"/monitor?campaign={campaign}")
    expect(page.locator("#root-hypothesis")).to_have_text("Swarm UI test hypothesis")
    page.evaluate(
        """campaign => {
        window.capturedLimits = [];
        const root = document.createElement('section');
        root.id = 'swarm-budget-test';
        document.body.append(root);
        window.renderBudgetFixture = (swarmEnabled, initialSwarmWorkers) => {
            StudyBudget.render(root, {
                campaign,
                readonly: false,
                budget: {
                    supported: true,
                    deadline: 1900000000,
                    remaining_seconds: 3600,
                    can_extend: true,
                    swarm_enabled: swarmEnabled,
                    operating_limits: {
                        worker_action_limit: 8,
                        worker_checkpoint_seconds: 90,
                        review_seconds: 120,
                        swarm_workers: initialSwarmWorkers,
                    },
                },
                submitLimits: async payload => { window.capturedLimits.push(payload); return {}; },
                onLimitsSaved: async () => {},
            });
        };
        window.renderBudgetFixture(true, null);
    }""",
        campaign,
    )
    for entered, expected_value in [("0", 0), ("12", 12), ("", None)]:
        page.locator("#swarm-budget-test").get_by_role("button", name="Run settings").click()
        dialog = page.locator("dialog[open]")
        swarm_input = dialog.locator('input[name="swarm_workers"]')
        expect(swarm_input).to_be_visible()
        assert swarm_input.get_attribute("min") == "0"
        assert swarm_input.get_attribute("max") is None
        swarm_input.fill(entered)
        dialog.locator("textarea").fill(f"Set swarm cap to {entered or 'uncapped'}")
        dialog.locator('button[type="submit"]').click()
        expect(dialog).to_have_count(0)
        last = page.evaluate("window.capturedLimits.at(-1)")
        assert last["limits"]["swarm_workers"] is expected_value if expected_value is None else (
            last["limits"]["swarm_workers"] == expected_value
        )

    # When swarm_enabled is false, the swarm_workers field is omitted
    page.evaluate("window.renderBudgetFixture(false, null)")
    page.locator("#swarm-budget-test").get_by_role("button", name="Run settings").click()
    dialog = page.locator("dialog[open]")
    expect(dialog.locator('input[name="swarm_workers"]')).to_have_count(0)
    dialog.locator('button[type="button"]').click()


def test_workspace_and_monitor_study_launch_swarm_controls(swarm_site, page_expect):
    base, project, campaign = swarm_site
    page, expect = page_expect
    brief_payloads: list[dict] = []
    launch_payloads: list[dict] = []

    def capture_brief(route):
        body = route.request.post_data_json
        brief_payloads.append(body)
        if body.get("max_swarm_workers") == 0:
            route.fulfill(status=400, json={"error": "Max swarm workers must be at least 1"})
            return
        route.fulfill(json=body)

    def capture_launch(route):
        launch_payloads.append(route.request.post_data_json)
        route.fulfill(status=400, json={"error": "Fixture launch stop"})

    page.route("**/api/workspace/brief", capture_brief)
    page.route("**/api/workspace/launch", capture_launch)
    page.goto(base + "/workspace#" + urlencode({"project": project, "view": "autonomous"}))
    page.locator("#brief-editor > summary").click()
    page.locator("#brief-form .advanced > summary").click()
    toggle = page.locator("#study-swarm")
    cap_input = page.locator("#study-max-swarm-workers")
    expect(toggle).to_be_visible()
    expect(toggle).to_be_checked()
    expect(cap_input).to_be_visible()
    expect(cap_input).to_be_enabled()
    assert cap_input.get_attribute("min") == "1"
    assert cap_input.get_attribute("max") is None
    assert cap_input.get_attribute("placeholder") == "Uncapped"

    cap_input.fill("12")
    page.locator("#save-brief").click()
    expect(page.locator("#toast")).to_be_visible()
    assert brief_payloads[-1]["swarm_enabled"] is True
    assert brief_payloads[-1]["max_swarm_workers"] == 12

    # Invalid numeric values (e.g. 0) must be forwarded for backend validation, not coerced to None
    cap_input.fill("0")
    page.locator("#save-brief").click()
    expect(page.locator("#toast")).to_contain_text("Max swarm workers must be at least 1")
    assert brief_payloads[-1]["swarm_enabled"] is True
    assert brief_payloads[-1]["max_swarm_workers"] == 0
    cap_input.fill("12")
    page.locator("#save-brief").click()
    expect(page.locator("#toast")).to_contain_text("Study brief saved")

    page.locator("#launch-study").click()
    expect(page.locator("#toast")).to_contain_text("Fixture launch stop")
    assert launch_payloads[-1]["swarm_enabled"] is True
    assert launch_payloads[-1]["max_swarm_workers"] == 12

    toggle.uncheck()
    expect(cap_input).to_be_disabled()
    page.locator("#save-brief").click()
    assert brief_payloads[-1]["swarm_enabled"] is False
    assert brief_payloads[-1]["max_swarm_workers"] is None

    page.locator("#launch-study").click()
    expect(page.locator("#toast")).to_contain_text("Fixture launch stop")
    assert launch_payloads[-1]["swarm_enabled"] is False
    assert launch_payloads[-1]["max_swarm_workers"] is None

    # Monitor #new-run-dialog swarm launch controls
    campaign_payloads: list[dict] = []

    def capture_campaign(route):
        if route.request.method == "POST":
            campaign_payloads.append(route.request.post_data_json)
            route.fulfill(status=400, json={"error": "Fixture stop"})
        else:
            route.continue_()

    page.route("**/api/campaigns", capture_campaign)
    page.goto(base + f"/monitor?campaign={campaign}")
    page.locator("#new-run-button").click()
    dialog = page.locator("#new-run-dialog")
    dialog.locator("details > summary").click()
    m_toggle = dialog.locator('input[name="swarm_enabled"]')
    m_cap = dialog.locator('input[name="max_swarm_workers"]')
    expect(m_toggle).to_be_checked()
    assert m_cap.get_attribute("min") == "1"
    assert m_cap.get_attribute("max") is None
    dialog.locator('textarea[name="hypothesis"]').fill("Test monitor swarm launch fields.")
    m_cap.fill("15")
    page.locator("#launch-button").click()
    expect(page.locator("#new-run-error")).to_have_text("Fixture stop")
    assert campaign_payloads[-1]["swarm_enabled"] is True
    assert campaign_payloads[-1]["max_swarm_workers"] == 15

    m_toggle.uncheck()
    expect(m_cap).to_be_disabled()
    page.locator("#launch-button").click()
    assert campaign_payloads[-1]["swarm_enabled"] is False
    assert "max_swarm_workers" not in campaign_payloads[-1]

    # Verify zh-CN monitor launch dialog uses unified 蜂群 terminology
    page.evaluate("SimjectureI18n.setLanguage('zh-CN')")
    expect(dialog.locator('[data-i18n="monitor.swarmEnabled"]')).to_have_text(
        "蜂群工作代理（并行研究代理）"
    )
    expect(dialog.locator('[data-i18n="monitor.swarmMaxWorkers"]')).to_have_text(
        "最大并行蜂群代理数"
    )
    assert "集群" not in dialog.inner_text()


def test_workspace_study_card_swarm_badge(swarm_site, page_expect):
    base, project, campaign = swarm_site
    page, expect = page_expect
    swarm_record = _make_35_worker_swarm()

    def intercept_project(route):
        response = route.fetch()
        record = response.json()
        record["studies"] = [
            {
                "campaign": campaign,
                "campaign_id": "study_swarm_card",
                "question": "Check study card swarm badge",
                "path": "/tmp/study_swarm_card",
            }
        ]
        route.fulfill(json=record)

    def intercept_study(route):
        response = route.fetch()
        data = response.json()
        data.setdefault("live", {})["swarm"] = {
            "enabled": True,
            "effective_max_workers": 10,
            "counts": swarm_record["counts"],
            "swarms": [swarm_record],
        }
        route.fulfill(json=data)

    page.route("**/api/workspace/project?*", intercept_project)
    page.route("**/api/workspace/study?*", intercept_study)
    page.goto(base + "/workspace#" + urlencode({"project": project, "view": "autonomous"}))
    expect(page.locator("#study-inspector-pane")).to_have_count(0)
    expect(page.locator("#research-inspector")).to_have_attribute(
        "data-inspector-mode", "study", timeout=5000
    )
    page.evaluate("window.WorkspacePanels?.set?.('right', false)")
    swarm_tab = page.locator('#inspector-tabs wa-tab[panel="swarm"]')
    expect(swarm_tab).to_be_visible(timeout=5000)
    swarm_tab.click()
    swarm_slot = page.locator("#study-swarm-slot")
    expect(swarm_slot).to_be_visible(timeout=5000)
    box = swarm_slot.locator(".study-card-swarm")
    expect(box).to_be_visible(timeout=5000)
    expect(box).to_contain_text("6 active · 35 total")
    expect(box).to_contain_text("Cap: 10")
    box.locator("details.study-card-swarm-list > summary").click()
    expect(box.locator(".study-card-swarm-worker")).to_have_count(35)
    page.evaluate("SimjectureI18n.setLanguage('zh-CN')")
    expect(box.locator("details.study-card-swarm-list > summary")).to_have_text(
        "蜂群工作代理（35）"
    )
    assert "集群" not in box.inner_text()


def test_hosted_workspace_hides_and_omits_study_swarm_controls(hosted_site, page_expect):
    origin = hosted_site
    page, expect = page_expect
    brief_payloads: list[dict] = []
    launch_payloads: list[dict] = []

    page.goto(origin + "/workspace")
    expect(page.locator("#account-button")).to_be_enabled(timeout=8000)
    # Create a hosted conversation with a saved brief via real hosted API
    pid = page.evaluate("""async () => {
        const p = await api('projects', {name: 'Hosted swarm check'});
        await api('brief', {
            project: p.id,
            question: 'Hosted study check',
            success_criteria: 'Hosted evidence criteria',
            constraints: '',
            hours: 0.1,
            completion_policy: 'answer',
            allow_solver_development: false,
            capability_directory: 'hosted-tools',
            machine_ids: [],
        });
        await reloadProjects();
        await openProject(p.id);
        mode('autonomous');
        return p.id;
    }""")
    assert pid

    def capture_brief(route):
        body = route.request.post_data_json
        brief_payloads.append(body)
        if body.get("max_swarm_workers") == 0:
            route.fulfill(status=400, json={"error": "Max swarm workers must be at least 1"})
            return
        route.fulfill(json=body)

    def capture_launch(route):
        launch_payloads.append(route.request.post_data_json)
        route.fulfill(status=400, json={"error": "Fixture hosted stop"})

    page.route("**/api/workspace/brief", capture_brief)
    page.route("**/api/workspace/launch", capture_launch)
    page.locator("#brief-editor > summary").click()
    page.locator("#brief-form .advanced > summary").click()
    toggle = page.locator("#study-swarm")
    cap_input = page.locator("#study-max-swarm-workers")
    expect(toggle).not_to_be_checked()
    expect(toggle).to_be_disabled()
    expect(toggle).to_be_hidden()
    expect(cap_input).to_be_disabled()
    expect(cap_input).to_be_hidden()

    page.locator("#save-brief").click()
    expect(page.locator("#toast")).to_be_visible()
    assert "swarm_enabled" not in brief_payloads[-1]
    assert "max_swarm_workers" not in brief_payloads[-1]

    page.locator("#launch-study").click()
    expect(page.locator("#toast")).to_contain_text("Fixture hosted stop")
    assert "swarm_enabled" not in launch_payloads[-1]
    assert "max_swarm_workers" not in launch_payloads[-1]


def test_interactive_swarm_uncapped_launcher_and_35_worker_dense_view(swarm_site, page_expect):
    base, project, _ = swarm_site
    page, expect = page_expect
    launch_payloads: list[dict] = []

    def capture_launch(route):
        body = route.request.post_data_json
        launch_payloads.append(body)
        route.fulfill(
            json={
                "id": "swarm_mock_13",
                "title": body["title"],
                "strategy": body["strategy"],
                "status": "running",
                "live": True,
                "max_concurrent": body.get("max_concurrent"),
                "counts": {
                    "total": len(body["members"]),
                    "active": len(body["members"]),
                    "succeeded": 0,
                },
                "members": [
                    {
                        "name": m["name"],
                        "role": m["role"],
                        "stage": 0,
                        "status": "queued",
                        "live": True,
                    }
                    for m in body["members"]
                ],
                "board": [],
            }
        )

    page.route("**/api/workspace/swarm-launch", capture_launch)
    page.goto(base + "/workspace#" + urlencode({"project": project, "view": "interactive"}))
    page.locator('wa-tab[panel="swarm"]').click()
    page.locator("#swarm-launch-open").click()
    expect(page.locator("#swarm-launch-dialog")).to_be_visible()

    # Add 10 more agents past the old 8-member cap (3 preset -> 13 members)
    for _ in range(10):
        page.locator("#swarm-add-member").click()
    expect(page.locator(".swarm-member-draft")).to_have_count(13)
    # Fill tasks on added draft cards so HTML required validation succeeds
    for idx in range(3, 13):
        page.locator(".swarm-member-draft textarea").nth(idx).fill(f"Analyze branch {idx + 1}")
    page.locator("#swarm-title-input").fill("Uncapped 13-Agent Swarm")
    assert page.locator("#swarm-max-concurrent-input").get_attribute("min") == "1"
    assert page.locator("#swarm-max-concurrent-input").get_attribute("max") is None
    page.locator("#swarm-launch-submit").click()
    expect(page.locator("#swarm-launch-dialog")).to_be_hidden(timeout=5000)
    assert len(launch_payloads[-1]["members"]) == 13
    assert launch_payloads[-1]["max_concurrent"] is None

    # Re-open and test explicit numeric max_concurrent
    page.locator("#swarm-launch-open").click()
    page.locator("#swarm-title-input").fill("Capped 6-Concurrent Swarm")
    page.locator("#swarm-max-concurrent-input").fill("6")
    page.locator("#swarm-launch-submit").click()
    expect(page.locator("#swarm-launch-dialog")).to_be_hidden(timeout=5000)
    assert launch_payloads[-1]["max_concurrent"] == 6

    # Render a 35-worker interactive swarm in Swarm tab -> filter pills + collapsible stage groups
    swarm_35 = _make_35_worker_swarm("swarm_interactive_35")
    single_tail_swarm = _make_single_tail_stage_swarm("swarm_interactive_single_tail")
    small_swarm = {
        "id": "swarm_small_3",
        "title": "Small 3-Agent Swarm",
        "strategy": "parallel_explore",
        "status": "running",
        "live": True,
        "counts": {"total": 3, "active": 1, "succeeded": 2},
        "members": swarm_35["members"][:2] + [swarm_35["members"][30]],
        "board": [],
    }

    def intercept_project(route):
        response = route.fetch()
        rec = response.json()
        rec["swarms"] = [
            {k: swarm_35[k] for k in ("id", "title", "strategy", "status", "live", "counts")},
            {
                k: single_tail_swarm[k]
                for k in ("id", "title", "strategy", "status", "live", "counts")
            },
            {k: small_swarm[k] for k in ("id", "title", "strategy", "status", "live", "counts")},
        ]
        route.fulfill(json=rec)

    def intercept_swarm_detail(route):
        if "swarm_small_3" in route.request.url:
            route.fulfill(json=small_swarm)
        elif "swarm_interactive_single_tail" in route.request.url:
            route.fulfill(json=single_tail_swarm)
        else:
            route.fulfill(json=swarm_35)

    page.route("**/api/workspace/project?*", intercept_project)
    page.route("**/api/workspace/swarm?*", intercept_swarm_detail)
    page.reload()
    page.locator('wa-tab[panel="swarm"]').click()
    expect(page.locator("#swarm-detail .swarm-filter-pill")).to_have_count(4, timeout=8000)
    expect(page.locator('[data-swarm-filter="all"]')).to_have_text("All (35)")
    expect(page.locator('[data-swarm-filter="failed"]')).to_have_text("Issues (2)")
    expect(page.locator("details.swarm-stage-collapsible")).to_have_count(2)
    expect(page.locator("summary.swarm-stage-summary").first).to_have_text("Stage 1 · 30 agents")
    expect(page.locator("summary.swarm-stage-summary").nth(1)).to_have_text("Stage 2 · 5 agents")
    expect(page.locator(".swarm-worker-card.is-compact")).to_have_count(35)
    page.locator('[data-swarm-filter="failed"]').click()
    expect(page.locator(".swarm-worker-card.is-compact")).to_have_count(2)
    page.locator('[data-swarm-filter="all"]').click()
    expect(page.locator(".swarm-worker-card.is-compact")).to_have_count(35)

    # Dense swarm with 1-worker stage renders singular "1 agent" (EN) and unified 蜂群 (zh-CN)
    page.locator("#swarm-select").select_option("swarm_interactive_single_tail")
    expect(page.locator("summary.swarm-stage-summary").first).to_have_text("Stage 1 · 9 agents")
    expect(page.locator("summary.swarm-stage-summary").nth(1)).to_have_text("Stage 2 · 1 agent")
    page.evaluate("SimjectureI18n.setLanguage('zh-CN')")
    expect(page.locator("summary.swarm-stage-summary").first).to_have_text("阶段 1 · 9 个代理")
    expect(page.locator("summary.swarm-stage-summary").nth(1)).to_have_text("阶段 2 · 1 个代理")
    assert "集群" not in page.locator("#swarm-detail").inner_text()
    page.evaluate("SimjectureI18n.setLanguage('en')")

    # Switch to <= 8 worker swarm: crisp classic layout (no filter bar, .swarm-stage-label kept)
    page.locator("#swarm-select").select_option("swarm_small_3")
    expect(page.locator("#swarm-detail .swarm-filter-bar")).to_have_count(0)
    expect(page.locator("#swarm-detail .swarm-stage-label")).to_have_count(2)
    expect(page.locator("#swarm-detail .swarm-worker-card")).to_have_count(3)
