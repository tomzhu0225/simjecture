"""The scientific progress advisory is visible in the existing run monitor."""

import json
import time
from pathlib import Path

import pytest

from conjecture_solver.research_service import ResearchService, fingerprint, put, sha
from conjecture_solver.web.application import SimjectureWebApplication
from tests.conftest import maybe_screenshot, serve_http


def _build_progress_study(study_root: Path, register_target: bool, expired: bool):
    s = ResearchService.create(
        study_root, "A radiation contribution bound", wall_seconds=600
    )
    s.configure_resource_policy(director_can_increase=True, reason="Dedicated test workspace")
    storage_grant = s.increase_storage(
        dict(
            max_experiment_bytes=32 * 1024**3,
            max_total_bytes=256 * 1024**3,
            reason="Retained checkpoint files and a large binary require a larger allowance.",
        ),
        director_decision="director_test",
    )
    registration_grant = s.tune_registration(
        dict(timeout_seconds=120, max_attempts=2,
             reason="The full inventory scan exceeds the earlier registration timeout."),
        director_decision="director_test",
    )
    (s.root / "registration_attempts").mkdir()
    put(s.root / "registration_attempts" / "probe_test.json", dict(
        id="probe_test", created_at=time.time(), capability="candidate", machine="gpu",
        attempt=1, max_attempts=1, timeout_seconds=60, elapsed_seconds=60,
        status="unavailable", error="Worker gpu request timed out after 60 seconds",
    ))
    (s.work / "calc.py").write_text("print(1)\n")
    (s.root / "capability_additions").mkdir()
    candidate = "python-transport-repair"
    put(
        s.root / "capability_additions" / (fingerprint(candidate) + ".json"),
        dict(
            name=candidate,
            runtime_sha256="1" * 64,
            created_at=time.time(),
            development=dict(
                parent_capability=None,
                change_type="numerical",
                rationale="Correct a recorded temperature transport error in a private fork.",
                preserved_assumptions="Preserve the transport equation and benchmark conditions.",
                validation_plan="Compare evolution, conservation and numerical refinement.",
            ),
        ),
    )
    method = s.method(
        source="calc.py",
        model="Finite numerical test",
        geometry="Bounded domain",
        observable="Defined numerical accuracy",
        validation="Recorded evolution controls",
        rationale="Readiness for the declared bounded benchmark",
    )
    method["binding"].update(capability=candidate, runtime_sha256="1" * 64)
    method.update(scope="instrument", status="resolved", verdict=dict(decision="continue"))
    put(s.root / "methods" / (method["id"] + ".json"), method)
    identifier = "exp_" + "b" * 24
    workspace = s.root / "experiments" / identifier / "workspace"
    workspace.mkdir(parents=True)
    p = workspace / "result.json"
    p.write_text(json.dumps({"actual_end_ns": 2}))
    put(
        s.root / "experiments" / (identifier + ".json"),
        dict(
            id=identifier,
            status="succeeded",
            created_at=time.time(),
            stage="exploration",
            binding=s._binding("calc.py", (), (), None),
            outputs=["result.json"],
            execution={"wall_seconds": 13500},
            finished_at=time.time() + 14000,
            artifacts={"result.json": {"sha256": sha(p), "bytes": p.stat().st_size}},
        ),
    )
    live_id = "exp_" + "c" * 24
    put(
        s.root / "experiments" / (live_id + ".json"),
        dict(
            id=live_id,
            status="running",
            created_at=time.time(),
            stage="exploration",
            binding=s._binding("calc.py", (), (), None),
            outputs=["result.json"],
            cancel_requested=True,
            stop_reason="An affordable full trajectory is needed.",
            monitor={"path": "progress.json", "target": 40.0},
            telemetry=dict(
                available=True,
                value=2,
                target=40,
                unit="ns",
                quantity="Live 3D time",
                elapsed_seconds=600,
                estimated_additional_seconds=11400,
                authority="Mutable operational telemetry; not scientific evidence",
            ),
        ),
    )
    (s.root / "director").mkdir()
    (s.root / "supervisor").mkdir()
    put(
        s.root / "supervisor/state.json",
        dict(
            status="running",
            deadline=s.manifest["deadline"],
            diagnostic_errors={
                "brief": {"error": "Compact context recovery is active", "count": 1}
            },
            usage_by_thread={
                "worker-session": {
                    "input_tokens": 1000,
                    "output_tokens": 20,
                    "cached_input_tokens": 800,
                }
            },
            usage_roles_by_thread={"worker-session": "worker"},
        ),
    )
    put(
        s.root / "director" / "director_test.json",
        dict(
            id="director_test",
            created_at=time.time(),
            decision="replan",
            scientific_feasibility="limited",
            budget_feasibility="infeasible",
            rationale="This early-time calculation cannot reach the radiation peak in budget.",
            next_action="Test a complete adaptive trajectory before refining diagnostics.",
            storage_action=dict(status="granted", adjustment=storage_grant),
            registration_action=dict(status="granted", adjustment=registration_grant),
            control_actions=[
                dict(
                    experiment=live_id,
                    status="stop_failed",
                    error="Temporary worker transport failure",
                    cancellation_confirmed=False,
                )
            ],
        ),
    )
    if register_target:
        s.progress(
            experiment=identifier,
            output="result.json",
            path="actual_end_ns",
            quantity="3D physical time",
            unit="ns",
            target=20.5,
            estimate_rate=True,
        )
    s.manifest["director_policy"] = dict(
        enabled=True, interval_seconds=300, unchanged_review_seconds=900
    )
    if expired:
        now = time.time()
        s.manifest.update(created_at=now - 1000, deadline=now - 100)
        state_path = s.root / "supervisor/state.json"
        state = json.loads(state_path.read_text())
        state.update(
            status="paused_external_error",
            updated_at=now - 400,
            deadline=now - 100,
            last_error="execution_costs",
        )
        put(state_path, state)
    put(s.root / "research.json", s.manifest)
    return s.root, identifier, candidate


@pytest.fixture(scope="module")
def progress_site(tmp_path_factory):
    root = tmp_path_factory.mktemp("research-progress")
    app = SimjectureWebApplication(runs_root=root / "runs", scan_roots=(root,))
    cases = {}
    for register_target in (True, False):
        for expired in (True, False):
            study_dir = root / f"study-{int(register_target)}-{int(expired)}"
            study_root, identifier, candidate = _build_progress_study(
                study_dir, register_target, expired
            )
            cases[(register_target, expired)] = (
                app.registry.register(study_root),
                identifier,
                candidate,
            )
    with serve_http(app) as base:
        yield base, cases


@pytest.mark.parametrize("width", [1440, 390])
@pytest.mark.parametrize("register_target", [True, False])
@pytest.mark.parametrize("expired", [True, False])
def test_recorded_progress_and_cost_are_visible(
    progress_site, chromium_browser, width, register_target, expired
):
    from playwright.sync_api import expect

    base, cases = progress_site
    campaign, identifier, candidate = cases[(register_target, expired)]
    context = chromium_browser.new_context(viewport={"width": width, "height": 1050})
    errors: list[str] = []
    context.on("page", lambda p: p.on("pageerror", lambda error: errors.append(str(error))))
    page = context.new_page()
    try:
        page.goto(f"{base}/monitor?campaign={campaign}", wait_until="domcontentloaded")
        panel = page.locator(".scientific-progress")
        expect(panel).to_contain_text("Measured execution:")
        expect(panel).to_contain_text("Live 3D time: 2 ns / target 40 ns")
        expect(panel).to_contain_text("not scientific evidence")
        director = page.locator(".research-director")
        expect(director).to_contain_text("budget infeasible")
        expect(director).to_contain_text("Strategy review interval:")
        development = page.locator(".solver-development")
        expect(development).to_contain_text("development allowed")
        expect(development).to_contain_text("Instrument readiness · Approved")
        expect(development).to_contain_text("verified independently")
        expect(
            development.get_by_role("link", name="View registered build provenance")
        ).to_have_attribute(
            "href",
            f"/api/artifact?campaign={campaign}&path=capability_additions%2F{fingerprint(candidate)}.json",
        )
        expect(director).to_contain_text("Storage increase granted:")
        expect(director).to_contain_text("Registration tuning granted:")
        expect(director).to_contain_text("Director may tune deadlines and retries")
        expect(director).to_contain_text("candidate on gpu")
        expect(director).to_contain_text("timed out after 60 seconds")
        expect(director).to_contain_text("Director may increase allowances")
        expect(director).to_contain_text("applies to new experiments")
        expect(director).to_contain_text("Waiting for agent response to replan")
        expect(director).to_contain_text("awaiting confirmation")
        expect(director).to_contain_text(
            "recorded control error: Temporary worker transport failure"
        )
        expect(page.locator(".research-diagnostics")).to_contain_text(
            "Compact context recovery is active"
        )
        expect(page.locator("#research-trace")).to_contain_text("800 cached / 200 uncached")
        expect(panel).to_contain_text("Submission to result:")
        if expired:
            expect(page.locator("#research-trace")).to_contain_text(
                "Study stopped early: execution_costs"
            )
            expect(page.locator("#research-trace")).to_contain_text("remaining).")
        if register_target:
            expect(panel).to_contain_text("3D physical time: 2 ns / target 20.5 ns")
            expect(panel).to_contain_text("Exceeds remaining time budget")
            link = panel.get_by_role("link", name="View recorded metric")
            path = f"experiments%2F{identifier}%2Fworkspace%2Fresult.json"
        else:
            expect(panel).to_contain_text("calc.py")
            link = panel.get_by_role("link", name="View execution receipt")
            path = f"experiments%2F{identifier}.json"
        expect(link).to_have_attribute("href", f"/api/artifact?campaign={campaign}&path={path}")
        panel.scroll_into_view_if_needed()
        maybe_screenshot(
            page,
            Path("artifacts/workspace-preview")
            / f"scientific-progress-{width}-{register_target}-{expired}.png",
            full_page=True,
        )
        assert not errors
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    finally:
        context.close()
