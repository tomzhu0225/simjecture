"""Playwright Chromium E2E tests for the Unified Live Study Tab."""

from __future__ import annotations

import hashlib
import json
import time
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlencode

import pytest

from conjecture_solver.research_continuation import deliver, steering, submit
from conjecture_solver.research_service import ResearchService
from conjecture_solver.swarm_core import append_board
from conjecture_solver.web.application import SimjectureWebApplication
from conjecture_solver.web.server import create_server
from conjecture_solver.web.workspace import load
from tests.conftest import serve_asgi, serve_http

_CACHED_WORKSPACE_EXECUTION: dict | None = None
_CACHED_WORKSPACE_CATALOGUE: list[dict] | None = None
_CACHED_WORKSPACE_MACHINES: dict | None = None


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def _reuse_workspace_probes(app: SimjectureWebApplication, monkeypatch) -> None:
    """Reuse one genuine execution probe, catalogue & machine list across study-tab UI tests."""
    global _CACHED_WORKSPACE_EXECUTION, _CACHED_WORKSPACE_CATALOGUE, _CACHED_WORKSPACE_MACHINES
    if _CACHED_WORKSPACE_EXECUTION is None:
        _CACHED_WORKSPACE_EXECUTION = dict(app.workspace.execution)
    else:
        app.workspace.execution = dict(_CACHED_WORKSPACE_EXECUTION)
    if _CACHED_WORKSPACE_CATALOGUE is None:
        _CACHED_WORKSPACE_CATALOGUE = list(app.workspace.catalogue())
    cached_catalogue = _CACHED_WORKSPACE_CATALOGUE
    monkeypatch.setattr(app.workspace, "catalogue", lambda: cached_catalogue)
    if _CACHED_WORKSPACE_MACHINES is None:
        _CACHED_WORKSPACE_MACHINES = dict(app.workspace.machines())
    cached_machines = _CACHED_WORKSPACE_MACHINES
    monkeypatch.setattr(app.workspace, "machines", lambda: cached_machines)


@contextmanager
def _serve_swappable(app: SimjectureWebApplication):
    """Serve a local app whose server.application can be swapped within one test."""
    import threading

    server = create_server(app, port=0, background_maintenance=False)
    ready = threading.Event()

    def _run() -> None:
        ready.set()
        server.serve_forever(poll_interval=0.01)

    thread = threading.Thread(target=_run, daemon=True)
    thread.start()
    ready.wait(timeout=5.0)
    try:
        yield f"http://127.0.0.1:{server.server_port}", server
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5.0)


@contextmanager
def _served_page(
    app: SimjectureWebApplication,
    make_context,
    *,
    poll_ms: int | None = None,
):
    """Serve app first, then open an isolated page so context closes before server shutdown."""
    from playwright.sync_api import expect

    with serve_http(app, background_maintenance=False) as base:
        context = make_context(viewport={"width": 1440, "height": 1000})
        errors: list[str] = []
        context.on("page", lambda p: p.on("pageerror", lambda err: errors.append(str(err))))
        if poll_ms is not None:
            context.add_init_script(f"globalThis.__SIMJECTURE_TEST_POLL_MS__ = {int(poll_ms)};")
        page = context.new_page()
        try:
            yield base, page, expect
            assert not errors, f"Uncaught page errors: {errors}"
        finally:
            context.close()


@pytest.fixture
def hosted_site(tmp_path):
    from conjecture_solver.public import server as public_server

    hosted_root = tmp_path / "hosted"
    hosted_root.mkdir(exist_ok=True)
    (hosted_root / "provider.json").write_text(
        json.dumps(
            {
                "api_key": "hosted-test-key",
                "model": "hosted-model",
                "base_url": "https://provider.example/v1",
                "public_enabled": True,
            }
        )
    )
    app = public_server.create_app(hosted_root, dispatch=False, secure_cookies=False)
    with serve_asgi(app) as origin:
        yield origin, app


def _make_35_worker_swarm_1_plus_34(swarm_id: str = "swarm_study_35") -> dict:
    """35-worker swarm: Stage 1 (stage=0) has 1 planner; Stage 2 (stage=1) has 34 workers."""
    members: list[dict] = [
        {
            "id": "sw_s0_1",
            "swarm_id": swarm_id,
            "name": "planner-1",
            "slug": "planner-1",
            "role": "planner",
            "stage": 0,
            "status": "succeeded",
            "live": False,
            "depends_on": [],
            "elapsed_seconds": 3.4,
            "timeout_seconds": 600.0,
            "summary": "Partitioned 34 parameter regimes.",
            "error": None,
            "cancel_requested": False,
            "deliverables": [
                {
                    "name": "plan.json",
                    "path": f"swarm_results/{swarm_id}/sw_s0_1/plan.json",
                    "bytes": 180,
                    "sha256": "1" * 64,
                }
            ],
        }
    ]
    for idx in range(1, 35):
        if idx <= 26:
            status = "succeeded"
        elif idx <= 31:
            status = "running"
        elif idx == 32:
            status = "waiting_deps"
        else:
            status = "failed"
        members.append(
            {
                "id": f"sw_s1_{idx}",
                "swarm_id": swarm_id,
                "name": f"analyst-{idx}",
                "slug": f"analyst-{idx}",
                "role": "analyst",
                "stage": 1,
                "status": status,
                "live": status == "running",
                "depends_on": ["planner-1"],
                "elapsed_seconds": 5.1,
                "timeout_seconds": 600.0,
                "summary": f"Checked branch {idx}" if status == "succeeded" else None,
                "error": "Diverged residual" if status == "failed" else None,
                "cancel_requested": False,
                "deliverables": (
                    [
                        {
                            "name": f"branch_{idx}.json",
                            "path": f"swarm_results/{swarm_id}/sw_s1_{idx}/branch_{idx}.json",
                            "bytes": 256,
                            "sha256": "2" * 64,
                        }
                    ]
                    if status == "succeeded"
                    else []
                ),
            }
        )
    return {
        "id": swarm_id,
        "title": "35-Worker Grid Convergence Swarm",
        "objective": "Plan 1 partition and run 34 parallel convergence branches.",
        "strategy": "parallel_explore",
        "status": "running",
        "live": True,
        "max_concurrent": 10,
        "counts": {
            "total": 35,
            "active": 6,
            "queued": 0,
            "waiting": 1,
            "running": 5,
            "succeeded": 27,
            "failed": 2,
            "cancelled": 0,
            "skipped": 0,
        },
        "head_seq": 1,
        "members": members,
        "board": [
            {
                "seq": 1,
                "id": "msg_b1",
                "timestamp": time.time() - 30,
                "sender": "planner-1",
                "sender_role": "worker",
                "recipient": "all",
                "kind": "finding",
                "content": "Dispatched 34 branch workers across high-Re grids.",
                "attachments": [],
            }
        ],
    }


def _add_owned_rich_study(
    app: SimjectureWebApplication,
    *,
    name: str = "Live study tab E2E conversation",
) -> tuple[SimjectureWebApplication, str, str, ResearchService]:
    project = app.workspace.create({"name": name})
    directory = app.workspace.directory(project["id"])
    now = time.time()
    base_ts = now - 600.0
    service = ResearchService.create(
        directory / "studies/001-live-console",
        "Verify live study console observability and steering",
        wall_seconds=7200,
    )
    _write_json(
        service.root / "research.json",
        service.manifest
        | {
            "created_at": base_ts,
            "deadline": now + 7200,
            "swarm_policy": {"enabled": True, "max_workers": 10},
            "director_policy": {"enabled": True, "interval_seconds": 300},
        },
    )
    (service.root / "supervisor").mkdir(exist_ok=True)
    _write_json(
        service.root / "supervisor/state.json",
        {
            "status": "running",
            "round": 4,
            "started_at": base_ts,
            "deadline": now + 7200,
            "updated_at": now - 3,
            "heartbeat_at": now - 1,
            "last_activity_at": now - 1,
            "activity": "Running N=256 refinement sweep",
            "backend": "codex",
            "model": "gpt-5",
            "usage_by_thread": {
                "turn-001": {
                    "input_tokens": 24000,
                    "output_tokens": 5200,
                    "cached_input_tokens": 14000,
                    "reasoning_output_tokens": 1600,
                    "requests": 5,
                }
            },
        },
    )
    # Seed completed + running experiments
    exp1_ws = service.root / "experiments/exp_001/workspace"
    exp1_ws.mkdir(parents=True, exist_ok=True)
    res_bytes = json.dumps({"max_error": 0.0014}).encode("utf-8")
    (exp1_ws / "result.json").write_bytes(res_bytes)
    _write_json(
        service.root / "experiments/exp_001.json",
        {
            "id": "exp_001",
            "status": "completed",
            "stage": "falsification",
            "purpose": "Compare solver residuals against uniform baseline",
            "key": "residual-check",
            "created_at": base_ts + 20,
            "started_at": base_ts + 22,
            "finished_at": base_ts + 38.5,
            "machine": "local",
            "binding": {
                "source": "run_check.py",
                "capability": "python",
                "args": ["--grid", "128"],
            },
            "execution": {
                "returncode": 0,
                "wall_seconds": 16.5,
                "stdout": "STDOUT: grid=128 max_error=0.0014\n",
                "stderr": "STDERR: baseline check ok\n",
            },
            "outputs": {"max_error": 0.0014},
            "artifacts": {"result.json": {"bytes": len(res_bytes), "sha256": _sha256(res_bytes)}},
        },
    )
    exp2_dir = service.root / "experiments/exp_002"
    (exp2_dir / "workspace").mkdir(parents=True, exist_ok=True)
    (exp2_dir / "stdout.log").write_text("LIVE STDOUT: step=42 residual=0.0008\n", encoding="utf-8")
    _write_json(
        service.root / "experiments/exp_002.json",
        {
            "id": "exp_002",
            "status": "running",
            "stage": "exploration",
            "purpose": "Grid convergence check at N=256",
            "key": "grid-256",
            "created_at": base_ts + 40,
            "started_at": base_ts + 41,
            "machine": "local",
            "binding": {
                "source": "run_check.py",
                "capability": "python",
                "args": ["--grid", "256"],
            },
        },
    )
    return _attach_director_swarm_and_guidance(app, project["id"], directory, service, base_ts)


def _create_owned_rich_study(
    tmp_path: Path, monkeypatch, *, allow_mutations: bool = True
) -> tuple[SimjectureWebApplication, str, str, ResearchService]:
    app = SimjectureWebApplication(
        runs_root=tmp_path / "runs",
        scan_roots=(tmp_path,),
        allow_mutations=allow_mutations,
    )
    monkeypatch.setattr(
        app.workspace, "default_agent", lambda: {"backend": "builtin", "model": "fixture"}
    )
    _reuse_workspace_probes(app, monkeypatch)
    return _add_owned_rich_study(app)


def _attach_director_swarm_and_guidance(
    app: SimjectureWebApplication,
    project_id: str,
    directory: Path,
    service: ResearchService,
    base_ts: float,
) -> tuple[SimjectureWebApplication, str, str, ResearchService]:
    root = service.root
    swarm_id = "swarm_live_browser"
    swarm_dir = root / "swarms" / swarm_id
    swarm_dir.mkdir(parents=True, exist_ok=True)
    _write_json(
        swarm_dir / "swarm.json",
        {
            "id": swarm_id,
            "title": "Boundary Sweep Swarm",
            "objective": "Verify high-Re boundary stability",
            "strategy": "parallel_explore",
            "status": "running",
            "max_concurrent": 10,
            "created_at": base_ts + 50,
            "updated_at": base_ts + 55,
            "member_ids": ["sw_worker_1"],
        },
    )
    (root / "swarm_workers").mkdir(exist_ok=True)
    _write_json(
        root / "swarm_workers/sw_worker_1.json",
        {
            "id": "sw_worker_1",
            "swarm_id": swarm_id,
            "name": "analyst-1",
            "slug": "analyst-1",
            "role": "analyst",
            "stage": 0,
            "status": "running",
            "created_at": base_ts + 51,
            "started_at": base_ts + 52,
            "depends_on": [],
            "task": "Measure boundary flux stability",
            "outputs": ["branch_1.json"],
            "deliverables": [],
        },
    )
    append_board(
        swarm_dir,
        sender="analyst-1",
        sender_role="worker",
        content="Boundary flux check shows stable decay.",
        recipient="all",
        kind="finding",
    )
    (root / "director").mkdir(exist_ok=True)
    _write_json(
        root / "director/dir_001.json",
        {
            "id": "dir_001",
            "created_at": base_ts + 70,
            "decision": "replan",
            "budget_feasibility": "feasible",
            "scientific_feasibility": "limited",
            "rationale": (
                "Focus compute on N=256 and stop redundant worker. "
                "Retain boundary-flux audit before final sweep."
            ),
            "next_action": "Refine N=256 and stop redundant worker.",
            "control_actions": [],
            "swarm_control_actions": [{"worker_id": "sw_worker_1", "status": "stopped"}],
        },
    )
    (root / "director-acks").mkdir(exist_ok=True)
    _write_json(
        root / "director-acks/dir_001.json",
        {
            "id": "dir_001",
            "response": "plan",
            "reason": "Switched focus to N=256 refinement and halted redundant worker.",
            "created_at": base_ts + 74,
            "authority": "Worker response",
        },
    )
    (root / "swarm_imports").mkdir(exist_ok=True)
    _write_json(
        root / "swarm_imports/imp_001.json",
        {
            "id": "imp_001",
            "swarm_id": swarm_id,
            "worker_id": "sw_worker_1",
            "worker_name": "analyst-1",
            "artifact": "branch_1.json",
            "destination": "imported/branch_1.json",
            "bytes": 256,
            "sha256": "abcdef0123456789" * 4,
            "imported_at": base_ts + 80,
            "overwrite": False,
        },
    )
    (root / "research").mkdir(exist_ok=True)
    (root / "research/RESULTS.md").write_text(
        "# Preliminary Findings\n\nResidual converges at O(h^2) on refined grids.\n",
        encoding="utf-8",
    )
    submit(root, "Keep independent energy audit in every run.", key="browser-applied")
    deliver(ResearchService(root))
    submit(root, "Record boundary flux diagnostics at N=256.", key="browser-queued")

    campaign = app.registry.register(root)
    study_entry = {
        "campaign": campaign,
        "campaign_id": "001-live-console",
        "path": str(root),
        "question": service.manifest["hypothesis"],
    }
    _write_json(
        directory / "project.json",
        load(directory / "project.json") | {"studies": [study_entry], "brief_launched": campaign},
    )
    return app, project_id, campaign, service


def _study_route(project_id: str, campaign: str, view: str = "autonomous") -> str:
    return "/workspace#" + urlencode({"project": project_id, "study": campaign, "view": view})


def test_study_tab_context_aware_right_bar_and_status_header(tmp_path, monkeypatch, make_context):
    app, project_id, campaign, _service = _create_owned_rich_study(tmp_path, monkeypatch)
    # Seed a workspace file and second study so Files browser and Study selector are verified.
    directory = app.workspace.directory(project_id)
    (directory / "files").mkdir(exist_ok=True)
    (directory / "files/workspace_note.py").write_text("x = 1\n", encoding="utf-8")
    second_svc = ResearchService.create(
        directory / "studies/002-follow-up",
        "Second study: inspect axial energy balance",
        wall_seconds=3600,
    )
    second_campaign = app.registry.register(second_svc.root)
    proj_record = load(directory / "project.json")
    proj_record["studies"].append(
        {
            "campaign": second_campaign,
            "campaign_id": "002-follow-up",
            "path": str(second_svc.root),
            "question": second_svc.manifest["hypothesis"],
        }
    )
    _write_json(directory / "project.json", proj_record)

    swarm_35 = _make_35_worker_swarm_1_plus_34()

    def enrich_study_controls(route):
        response = route.fetch()
        body = response.json()
        if not body.get("unchanged") and f"id={campaign}" in route.request.url:
            body.setdefault("snapshot", {})["controls"] = {
                "can_pause": True,
                "can_resume": False,
                "can_cancel": True,
            }
            live_payload = body.setdefault("live", {})
            live_payload["remaining"] = 2399.8
            live_payload["swarm"] = {
                "enabled": True,
                "effective_max_workers": 10,
                "policy_cap": 10,
                "counts": swarm_35["counts"],
                "swarms": [swarm_35],
                "active_workers": [m for m in swarm_35["members"] if m["live"]],
                "recent_completed": [],
                "recent_board": swarm_35["board"],
            }
        route.fulfill(json=body)

    with _served_page(app, make_context) as (base, page, expect):
        page.route("**/api/workspace/study?*", enrich_study_controls)
        # Start in Interactive mode: zero #study-navigation/#study-inspector-pane, Study tab hidden
        page.goto(
            base + _study_route(project_id, campaign, view="interactive"),
            wait_until="domcontentloaded",
        )
        expect(page.locator("#study-navigation")).to_have_count(0)
        expect(page.locator("#study-inspector-pane")).to_have_count(0)
        expect(page.locator("#study-files-slot")).to_have_count(0)
        expect(page.locator("#study-inspector-tab")).to_be_hidden()
        expect(page.locator("#study-inspector-panel")).to_be_hidden()
        expect(page.locator("#interactive-mode")).to_have_attribute("aria-pressed", "true")
        inspector = page.locator("#research-inspector")
        expect(inspector).to_have_attribute("data-inspector-mode", "interactive", timeout=8000)
        expect(page.locator("#inspector-tabs")).to_be_visible()
        expect(page.locator("#inspector-wide-toggle")).to_be_visible()

        # Collapse Right Bar, then enter Autonomous study: Right Bar MUST NOT be force-opened
        page.evaluate("WorkspacePanels.set('right', true)")
        assert page.evaluate("document.documentElement.hasAttribute('data-right-collapsed')")
        page.locator("#autonomous-mode").click()
        expect(page.locator("#study-navigation")).to_have_count(0)
        expect(page.locator("#study-inspector-pane")).to_have_count(0)
        expect(page.locator(".study-live-filters")).to_have_count(0)
        expect(page.locator("#autonomous-mode")).to_have_attribute("aria-pressed", "true")
        expect(inspector).to_have_attribute("data-inspector-mode", "study", timeout=8000)
        expect(page.locator("#autonomous-panel > .section-line .eyebrow")).to_be_hidden()

        card = page.locator(f"#study-{campaign}")
        expect(card).to_have_class("study-card selected-study", timeout=8000)
        center = card.locator(".study-live-center")
        expect(center).to_be_visible()
        assert page.evaluate("document.documentElement.hasAttribute('data-right-collapsed')")

        # Ultra-quiet center .study-slim-bar: ONLY status/time/tokens (zero buttons/links/selects)
        slim = center.locator(".study-slim-bar")
        expect(slim).to_have_count(1)
        expect(slim).to_be_visible()
        expect(page.locator(".study-live-status-pill")).to_have_count(1)
        expect(slim.locator(".study-live-status-pill")).to_have_text("RUNNING")
        expect(slim.locator(".study-live-status-pill")).to_have_attribute("data-status", "running")
        time_chip = slim.locator(".study-live-time")
        expect(time_chip).to_have_text("40m left")
        assert "60s" not in time_chip.inner_text()
        tokens = slim.locator(".study-live-tokens")
        expect(tokens).to_contain_text("tokens")
        token_title = tokens.get_attribute("title") or ""
        for part in ("In", "Out", "Cached", "Reasoning"):
            assert part in token_title
        expect(slim.locator("button, a, select")).to_have_count(0)
        expect(page.locator("a.study-live-classic-link")).to_have_count(0)
        expect(page.locator("a.study-evidence-cta")).to_have_count(0)
        expect(page.locator("a.study-live-evidence-link")).to_have_count(1)

        # Expand Right Bar: Study | Files | Swarm | Simulations | Commands with Study active
        page.evaluate("WorkspacePanels.set('right', false)")
        expect(page.locator("#inspector-wide-toggle")).to_be_visible()
        expect(page.locator("#inspector-tabs")).to_be_visible()
        tabs = page.locator("#inspector-tabs wa-tab:not([hidden])")
        expect(tabs).to_have_count(5)
        expect(page.locator("#side-chat-tab")).to_be_hidden()
        expect(page.locator('#inspector-tabs wa-tab[panel="study"]')).to_be_visible()
        expect(page.locator('#inspector-tabs wa-tab[panel="study"]')).to_have_text("Study")
        expect(page.locator('#inspector-tabs wa-tab[panel="files"]')).to_contain_text("Files")
        expect(page.locator('#inspector-tabs wa-tab[panel="swarm"]')).to_contain_text("Swarm")
        expect(page.locator("#swarm-count")).to_have_text("35")
        expect(page.locator('#inspector-tabs wa-tab[panel="simulations"]')).to_contain_text(
            "Simulations"
        )
        expect(page.locator("#simulation-count")).to_have_text("2")
        expect(page.locator('#inspector-tabs wa-tab[panel="commands"]')).to_contain_text(
            "Commands"
        )
        expect(page.locator("#inspector-tabs")).to_have_attribute("active", "study")

        # Study tab holds controls, single Evidence & review link, imports, and disclosures
        study_panel = page.locator("#study-tab-slot .study-panel")
        expect(study_panel).to_be_visible()
        expect(study_panel.get_by_role("button", name="Pause", exact=True)).to_be_visible()
        expect(study_panel.get_by_role("button", name="Stop", exact=True)).to_be_visible()
        expect(study_panel.get_by_role("button", name="Extend time", exact=True)).to_be_visible()
        expect(study_panel.get_by_role("button", name="Run settings", exact=True)).to_be_visible()
        expect(
            study_panel.get_by_role("button", name="Continue investigation", exact=True)
        ).to_have_count(0)
        expect(study_panel.get_by_role("button", name="Send guidance", exact=True)).to_have_count(
            0
        )
        evidence = study_panel.locator("a.study-live-evidence-link")
        expect(evidence).to_have_count(1)
        expect(evidence).to_have_text("Evidence & review ↗")
        assert f"campaign={campaign}" in (evidence.get_attribute("href") or "")

        # Option A flat hairline inspector: KV rows, expandable token breakdown, clean imports
        kv_list = study_panel.locator(".study-kv-list")
        expect(kv_list).to_be_visible()
        expect(kv_list).to_contain_text("Phase")
        expect(kv_list).to_contain_text("Model")
        kv_tokens = kv_list.locator("details.study-kv-tokens")
        expect(kv_tokens).to_be_visible()
        expect(kv_tokens.locator(".study-kv-tokens-grid")).to_be_hidden()
        kv_tokens.locator("summary.study-kv-tokens-summary").click()
        tokens_grid = kv_tokens.locator(".study-kv-tokens-grid")
        expect(tokens_grid).to_be_visible()
        for tok_label in ("In", "Out", "Cached"):
            expect(tokens_grid).to_contain_text(tok_label)

        import_item = study_panel.locator(".study-import-item").first
        expect(import_item).to_be_visible()
        expect(import_item.locator(".study-import-name")).to_have_text("branch_1.json")
        expect(import_item.locator(".study-live-sha-badge")).to_contain_text("abcdef012345")

        # Option A consistent role bubbles in center stream + Director details disclosure
        director_bubble = center.locator(".study-chat-row.is-director .study-chat-bubble").first
        expect(director_bubble).to_be_visible()
        expect(center.locator(".study-chat-row.is-agent .study-chat-bubble").first).to_be_visible()
        expect(center.locator(".study-chat-row.is-swarm .study-chat-bubble").first).to_be_visible()
        expect(center.locator(".study-chat-row.is-user .study-chat-bubble").first).to_be_visible()
        director_details = director_bubble.locator("details.study-bubble-details")
        expect(director_details).to_be_visible()
        expect(director_details.locator(".study-bubble-details-body")).to_be_hidden()
        director_details.locator("summary.study-bubble-details-summary").click()
        details_body = director_details.locator(".study-bubble-details-body")
        expect(details_body).to_be_visible()
        expect(details_body).to_contain_text(
            "Focus compute on N=256 and stop redundant worker. "
            "Retain boundary-flux audit before final sweep."
        )
        expect(details_body.locator(".study-live-chip-warn")).to_contain_text("Swarm stop")
        expect(study_panel).to_contain_text("Verified swarm imports")
        expect(study_panel).to_contain_text("Operator guidance")
        expect(study_panel).to_contain_text("Scientific results")
        expect(study_panel).to_contain_text("Results, reports, and simulation files")

        # Study selector inside Right Bar Study tab switches between studies cleanly
        selector = study_panel.locator("select.study-panel-select")
        expect(selector).to_be_visible()
        expect(selector).to_have_value(campaign)
        selector.select_option(second_campaign)
        expect(page.locator(f"#study-{second_campaign}")).to_have_class(
            "study-card selected-study", timeout=8000
        )
        expect(page.locator("#study-tab-slot select.study-panel-select")).to_have_value(
            second_campaign
        )
        page.locator("#study-tab-slot select.study-panel-select").select_option(campaign)
        expect(page.locator(f"#study-{campaign}")).to_have_class(
            "study-card selected-study", timeout=8000
        )

        # Files tab remains the untouched real workspace files browser even in Study mode
        page.locator('#inspector-tabs wa-tab[panel="files"]').click()
        expect(page.locator("#files-search")).to_be_visible()
        expect(page.locator("#project-files")).to_be_visible()
        expect(page.locator("#project-files")).to_contain_text("workspace_note.py")
        expect(page.locator('wa-tab-panel[name="files"] .study-panel')).to_have_count(0)
        page.locator('#inspector-tabs wa-tab[panel="study"]').click()

        # Bottom live "Now" indicator in center stream
        now_bar = center.locator(".study-live-now")
        expect(now_bar).to_be_visible()
        expect(now_bar.locator(".study-live-pulse")).to_have_attribute("data-active", "true")
        expect(now_bar.locator(".study-live-now-label")).to_have_text("Now")
        expect(now_bar.locator(".study-live-now-text")).not_to_be_empty()

        # Switching back to Interactive hides Study tab and restores real Files tab active
        page.locator("#interactive-mode").click()
        expect(inspector).to_have_attribute("data-inspector-mode", "interactive")
        expect(page.locator("#inspector-tabs")).to_be_visible()
        expect(page.locator("#inspector-tabs")).to_have_attribute("active", "files")
        expect(page.locator("#study-inspector-tab")).to_be_hidden()
        expect(page.locator("#study-inspector-panel")).to_be_hidden()
        expect(page.locator("#study-swarm-slot")).to_be_hidden()
        expect(page.locator("#study-simulations-slot")).to_be_hidden()
        expect(page.locator("#files-search")).to_be_visible()
        expect(page.locator("#inspector-wide-toggle")).to_be_visible()


def test_study_tab_chronological_packs_cross_pane_console_and_evidence(
    tmp_path, monkeypatch, make_context
):
    app, project_id, campaign, _service = _create_owned_rich_study(tmp_path, monkeypatch)
    console_requests: list[str] = []

    def track_console(route):
        console_requests.append(route.request.url)
        route.continue_()

    with _served_page(app, make_context) as (base, page, expect):
        page.route("**/api/workspace/study-experiment?*", track_console)
        page.goto(base + _study_route(project_id, campaign), wait_until="domcontentloaded")
        center = page.locator(f"#study-{campaign} .study-live-center")
        expect(center).to_be_visible(timeout=8000)
        expect(page.locator("#study-inspector-pane")).to_have_count(0)
        expect(center.locator(".study-live-filters")).to_have_count(0)

        # On-demand console: zero study-experiment fetches before clicking a run in Simulations
        assert console_requests == []
        expect(center.locator(".study-live-console-pre")).to_have_count(0)

        # Opening brief prose + oldest-to-newest calm narrative chat packs (zero duplication)
        opening = center.locator(".study-stream-opening")
        expect(opening.locator(".study-opening-label")).to_have_text("Study brief")
        expect(opening.locator(".study-opening-prose")).to_contain_text(
            "Verify live study console observability and steering"
        )
        pack_kinds = center.locator(".study-msg-pack").evaluate_all(
            "els => els.map(e => e.dataset.packKind)"
        )
        assert (
            pack_kinds.index("runs")
            < pack_kinds.index("director")
            < pack_kinds.index("guidance")
        )

        runs_pack = center.locator('.study-msg-pack[data-pack-kind="runs"]').first
        expect(runs_pack).to_contain_text("2 experiments")
        expect(runs_pack).to_contain_text("Compare solver residuals against uniform baseline")
        expect(runs_pack).to_contain_text("Grid convergence check at N=256")
        expect(runs_pack.locator(".study-live-cmd")).to_have_count(0)
        expect(runs_pack.locator(".study-run-chip")).to_have_count(0)
        open_sims = runs_pack.locator('button.study-pack-link[data-open-right="simulations"]')
        expect(open_sims).to_have_text("Inspect in Simulations →")

        director_pack = center.locator('.study-msg-pack[data-pack-kind="director"]').first
        expect(director_pack).to_contain_text("Stop / replan")
        expect(director_pack).to_contain_text("Leader response:")
        expect(director_pack).to_contain_text("sw_worker_1")
        expect(director_pack).to_contain_text("feasible")
        expect(director_pack).to_contain_text("limited")

        swarm_pack = center.locator(
            '.study-msg-pack[data-pack-kind="swarm"]', has_text="branch_1.json"
        ).first
        expect(swarm_pack).to_contain_text("branch_1.json")
        expect(swarm_pack).to_contain_text("imported/branch_1.json")
        open_swarm = swarm_pack.locator('button.study-pack-link[data-open-right="swarm"]')
        expect(open_swarm).to_have_text("Inspect in Swarm →")
        assert "Boundary flux check shows stable decay." not in center.inner_text()

        guidance_packs = center.locator('.study-msg-pack[data-pack-kind="guidance"]')
        expect(guidance_packs).to_have_count(2)
        guidance_text = " ".join(guidance_packs.all_inner_texts()).lower()
        assert "queued" in guidance_text and "applied" in guidance_text

        # Cross-pane click Inspect in Simulations -> opens Right Bar Simulations tab
        page.evaluate("WorkspacePanels.set('right', true)")
        open_sims.click()
        assert not page.evaluate("document.documentElement.hasAttribute('data-right-collapsed')")
        sims_slot = page.locator("#study-simulations-slot")
        expect(sims_slot).to_be_visible()
        expect(page.locator("#inspector-tabs")).to_have_attribute("active", "simulations")
        assert console_requests == []
        expect(sims_slot.locator(".study-runs-list .study-run-row")).to_have_count(2)

        # Clicking a run fetches /api/workspace/study-experiment on demand for stdout/stderr
        sims_slot.locator('.study-run-row[data-experiment-id="exp_001"]').click()
        detail = sims_slot.locator(".study-run-detail")
        expect(detail.locator(".study-live-console-pre")).to_contain_text(
            "STDOUT: grid=128 max_error=0.0014"
        )
        expect(detail.locator(".study-live-console-pre")).to_contain_text(
            "STDERR: baseline check ok"
        )
        artifact_link = detail.locator("a.study-live-artifact-link", has_text="result.json")
        expect(artifact_link).to_be_visible()
        assert "/api/artifact?" in (artifact_link.get_attribute("href") or "")
        assert any("experiment=exp_001" in url for url in console_requests)

        # Cross-pane click Inspect in Swarm -> opens Right Bar on Swarm tab
        page.evaluate("WorkspacePanels.set('right', true)")
        open_swarm.click()
        assert not page.evaluate("document.documentElement.hasAttribute('data-right-collapsed')")
        expect(page.locator("#inspector-tabs")).to_have_attribute("active", "swarm")
        expect(page.locator("#study-swarm-slot .study-live-swarm")).to_be_visible()

        # Study tab: single deduplicated Evidence & review link, SHA-256 imports, disclosures
        page.locator('#inspector-tabs wa-tab[panel="study"]').click()
        study_panel = page.locator("#study-tab-slot .study-panel")
        expect(study_panel).to_be_visible()
        expect(page.locator("a.study-live-evidence-link")).to_have_count(1)
        expect(page.locator("a.study-evidence-cta")).to_have_count(0)
        expect(page.locator("a.study-live-classic-link")).to_have_count(0)
        expect(study_panel.locator("a.study-live-evidence-link")).to_have_text(
            "Evidence & review ↗"
        )
        assert f"campaign={campaign}" in (
            study_panel.locator("a.study-live-evidence-link").get_attribute("href") or ""
        )
        expect(study_panel).to_contain_text("branch_1.json")
        expect(study_panel.locator(".study-live-sha-badge")).to_contain_text("abcdef012345")
        expect(study_panel).to_contain_text("Operator guidance")
        expect(study_panel).to_contain_text("Scientific results")
        expect(study_panel).to_contain_text("Results, reports, and simulation files")

        # Files tab remains untouched workspace files browser
        page.locator('#inspector-tabs wa-tab[panel="files"]').click()
        expect(page.locator("#files-search")).to_be_visible()
        expect(page.locator("#project-files")).to_be_visible()


def test_study_tab_embedded_35_worker_swarm_panel_and_controls(
    tmp_path, monkeypatch, make_context
):
    app, project_id, campaign, _service = _create_owned_rich_study(tmp_path, monkeypatch)
    swarm_35 = _make_35_worker_swarm_1_plus_34()
    control_calls: list[dict] = []

    def inject_swarm(route):
        response = route.fetch()
        body = response.json()
        if not body.get("unchanged"):
            body.setdefault("live", {})["swarm"] = {
                "enabled": True,
                "effective_max_workers": 10,
                "policy_cap": 10,
                "counts": swarm_35["counts"],
                "swarms": [swarm_35],
                "active_workers": [m for m in swarm_35["members"] if m["live"]],
                "recent_completed": [],
                "recent_board": swarm_35["board"],
            }
        route.fulfill(json=body)

    def capture_control(route):
        control_calls.append(route.request.post_data_json)
        route.fulfill(json={"ok": True, "message": "ok"})

    with _served_page(app, make_context) as (base, page, expect):
        page.route("**/api/workspace/study?*", inject_swarm)
        page.route("**/api/workspace/study-swarm-control", capture_control)
        page.goto(base + _study_route(project_id, campaign), wait_until="domcontentloaded")
        expect(page.locator("#study-inspector-pane")).to_have_count(0)
        expect(page.locator("#research-inspector")).to_have_attribute(
            "data-inspector-mode", "study", timeout=8000
        )

        # Open Right Bar & switch to default Swarm tab (#study-swarm-slot)
        page.evaluate("WorkspacePanels.set('right', false)")
        swarm_tab = page.locator('#inspector-tabs wa-tab[panel="swarm"]')
        expect(swarm_tab).to_contain_text("Swarm")
        expect(page.locator("#swarm-count")).to_have_text("35")
        swarm_tab.click()
        swarm_slot = page.locator("#study-swarm-slot")
        expect(swarm_slot).to_be_visible()

        summary_card = swarm_slot.locator(".study-card-swarm")
        expect(summary_card).to_be_visible()
        expect(summary_card).to_contain_text("6 active · 35 total")
        expect(summary_card).to_contain_text("Cap: 10")

        panel = swarm_slot.locator(".study-live-swarm")
        expect(panel).to_be_visible()

        # Agents | Board sub-tabs
        subtabs = panel.locator(".study-live-swarm-subnav-btn")
        expect(subtabs).to_have_count(2)
        expect(subtabs.nth(0)).to_contain_text("Agents")
        expect(subtabs.nth(1)).to_contain_text("Board")

        # Filter pills: All (35), Active (6), Done (27), Issues (2)
        swarm_filters = panel.locator(".study-live-swarm-filter")
        expect(swarm_filters).to_have_count(4)
        expect(swarm_filters.nth(0)).to_have_text("All (35)")
        expect(swarm_filters.nth(1)).to_have_text("Active (6)")
        expect(swarm_filters.nth(2)).to_have_text("Done (27)")
        expect(swarm_filters.nth(3)).to_have_text("Issues (2)")

        # Collapsible stage groups: singular Stage 1 · 1 agent vs plural Stage 2 · 34 agents
        stages = panel.locator("details.study-live-swarm-stage")
        expect(stages).to_have_count(2)
        summaries = panel.locator("summary.study-live-swarm-stage-summary")
        expect(summaries.nth(0)).to_have_text("Stage 1 · 1 agent")
        expect(summaries.nth(1)).to_have_text("Stage 2 · 34 agents")

        # Ensure Stage 1 is expanded to inspect deliverable link, then filter narrow checks
        if stages.nth(0).get_attribute("open") is None:
            summaries.nth(0).click()
        deliverable = panel.locator("a.study-live-artifact-link", has_text="plan.json")
        expect(deliverable).to_be_visible()
        assert "/api/artifact?" in (deliverable.get_attribute("href") or "")

        swarm_filters.nth(3).click()
        expect(panel.locator(".study-live-worker-row")).to_have_count(2)
        swarm_filters.nth(1).click()
        expect(panel.locator(".study-live-worker-row")).to_have_count(6)

        # Stop worker & Stop swarm invoke study-swarm-control
        panel.locator(".study-live-stop-worker").first.click()
        expect(page.locator("#toast")).to_be_visible()
        assert control_calls[-1]["action"] == "stop_worker"
        assert control_calls[-1]["swarm_id"] == swarm_35["id"]

        panel.locator(".study-live-stop-swarm").click()
        assert control_calls[-1] == {
            "campaign": campaign,
            "action": "stop_swarm",
            "swarm_id": swarm_35["id"],
        }

        # Board sub-tab displays board messages
        subtabs.nth(1).click()
        expect(panel.locator(".study-live-board-feed")).to_contain_text(
            "Dispatched 34 branch workers across high-Re grids."
        )


def test_study_tab_pinned_composer_draft_preservation_lead_and_swarm(
    tmp_path, monkeypatch, make_context
):
    app, project_id, campaign, service = _create_owned_rich_study(tmp_path, monkeypatch)
    control_calls: list[dict] = []
    study_fetches: list[str] = []

    def track_study_response(response):
        if "/api/workspace/study?" in response.url:
            study_fetches.append(response.url)

    def capture_swarm_control(route):
        body = route.request.post_data_json
        control_calls.append(body)
        route.fulfill(json={"ok": True, "message": "Board message posted"})

    with _served_page(app, make_context, poll_ms=100) as (base, page, expect):
        page.on("response", track_study_response)
        page.route("**/api/workspace/study-swarm-control", capture_swarm_control)
        page.goto(base + _study_route(project_id, campaign), wait_until="domcontentloaded")
        center = page.locator(f"#study-{campaign} .study-live-center")
        composer = center.locator(".study-live-slot-composer .study-live-composer")
        expect(composer).to_be_visible(timeout=8000)

        target = composer.locator(".study-live-composer-target")
        mode_tag = composer.locator(".study-steering-mode-tag")
        box = composer.locator(".study-live-composer-input")
        send_btn = composer.locator(".study-live-composer-send")

        # Verify non-clipping "Lead agent" label, warm-amber mode tag, and action button copy
        expect(target).to_have_value("lead")
        expect(target.locator('option[value="lead"]')).to_have_text("Lead agent")
        assert target.evaluate("el => el.scrollWidth <= el.clientWidth + 1")
        expect(mode_tag).to_have_text("Study steering · queues for next checkpoint")
        expect(send_btn).to_have_text("Queue guidance")

        # Verify composer is genuinely flex-pinned at the bottom while stream scrolls independently
        pinned = page.evaluate(
            """campaign => {
              const col = document.querySelector('.conversation-column');
              const panel = document.querySelector('#autonomous-panel');
              const c = document.querySelector(`#study-${campaign} .study-live-center`);
              const stream = c?.querySelector('.study-live-slot-stream');
              const comp = c?.querySelector('.study-live-slot-composer');
              if (!col || !panel || !c || !stream || !comp) return null;
              const cr = comp.getBoundingClientRect();
              return {
                hasClass: panel.classList.contains('has-live-study'),
                inViewport: cr.bottom <= window.innerHeight + 2 && cr.height > 40,
                noOuterScroll: col.scrollHeight <= col.clientHeight + 2,
                streamScrollable: getComputedStyle(stream).overflowY === 'auto',
              };
            }""",
            campaign,
        )
        assert pinned == {
            "hasClass": True,
            "inViewport": True,
            "noOuterScroll": True,
            "streamScrollable": True,
        }

        # Type draft, set caret, then mutate study on disk and wait for live poll re-render
        draft = "Keep draft and caret alive across poll"
        box.click()
        box.fill(draft)
        box.evaluate("el => { el.focus(); el.setSelectionRange(10, 10); }")
        fetches_before = len(study_fetches)
        _write_json(
            service.root / "experiments/exp_poll_tick.json",
            {
                "id": "exp_poll_tick",
                "status": "completed",
                "stage": "exploration",
                "purpose": "Background live refresh tick check",
                "created_at": time.time(),
                "started_at": time.time(),
                "finished_at": time.time(),
                "execution": {
                    "returncode": 0,
                    "wall_seconds": 0.4,
                    "stdout": "tick\n",
                    "stderr": "",
                },
            },
        )
        # Wait until the new experiment renders from a real live poll
        expect(
            center.locator(
                '.study-msg-pack[data-pack-kind="runs"]', has_text="Background live refresh"
            )
        ).to_be_visible(timeout=8000)
        assert len(study_fetches) > fetches_before

        # Draft, focus, and caret position MUST survive the live poll re-render intact
        expect(box).to_have_value(draft)
        focus_and_caret = box.evaluate(
            "el => ({ focused: document.activeElement === el, "
            "start: el.selectionStart, end: el.selectionEnd })"
        )
        assert focus_and_caret == {"focused": True, "start": 10, "end": 10}

        # Submit to default Lead agent -> optimistic clear + feedback + guidance bubble
        lead_msg = "Compare residual norm on finest mesh at next checkpoint."
        box.fill(lead_msg)
        send_btn.click()
        expect(box).to_have_value("")
        expect(composer.locator(".study-live-composer-feedback")).to_contain_text(
            "Queued for next checkpoint"
        )
        expect(
            center.locator('.study-msg-pack[data-pack-kind="guidance"]', has_text=lead_msg)
        ).to_be_visible(timeout=6000)

        # Switch target to Swarm · @all: mode tag & button switch to swarm steering
        target.select_option("swarm:swarm_live_browser:all")
        expect(mode_tag).to_have_text("Swarm board · delivers live")
        expect(send_btn).to_have_text("Steer swarm")
        box.fill("Prioritize high-Re regime across all workers")
        send_btn.click()
        expect(box).to_have_value("")
        assert control_calls[-1]["campaign"] == campaign
        assert control_calls[-1]["action"] == "post_board"
        assert control_calls[-1]["swarm_id"] == "swarm_live_browser"
        assert control_calls[-1]["recipient"] == "all"
        assert control_calls[-1]["message"] == "Prioritize high-Re regime across all workers"

        # Switch target to specific active worker Swarm · @analyst-1
        target.select_option("swarm:swarm_live_browser:analyst-1")
        box.fill("Verify CFL stability margin")
        send_btn.click()
        expect(box).to_have_value("")
        assert control_calls[-1]["action"] == "post_board"
        assert control_calls[-1]["recipient"] == "analyst-1"
        assert control_calls[-1]["message"] == "Verify CFL stability margin"


def test_cli_auto_attached_study_appears_in_sidebar_and_opens_study_tab(
    tmp_path, monkeypatch, make_context
):
    cli_service = ResearchService.create(
        tmp_path / "cli-sidebar-study",
        "CLI autonomous turbulence spectrum study",
        wall_seconds=3600,
    )
    _write_json(
        cli_service.root / "study-launch.json",
        {
            "hours": 1.0,
            "created_at": time.time(),
            "mode": "minimal",
            "backend": "codex",
            "model": "gpt-5",
        },
    )
    (cli_service.root / "supervisor").mkdir(exist_ok=True)
    _write_json(
        cli_service.root / "supervisor/state.json",
        {
            "status": "running",
            "round": 2,
            "deadline": time.time() + 3600,
            "activity": "Running CLI turbulence benchmark",
        },
    )
    _write_json(
        cli_service.root / "experiments/exp_cli_1.json",
        {
            "id": "exp_cli_1",
            "status": "completed",
            "stage": "exploration",
            "purpose": "Compute spectral slope from CLI run",
            "created_at": time.time() - 10,
            "started_at": time.time() - 9,
            "finished_at": time.time() - 2,
            "execution": {"returncode": 0, "wall_seconds": 7.0, "stdout": "slope=-1.67\n"},
        },
    )

    app = SimjectureWebApplication(runs_root=tmp_path / "runs", scan_roots=(tmp_path,))
    monkeypatch.setattr(
        app.workspace, "default_agent", lambda: {"backend": "builtin", "model": "fixture"}
    )
    _reuse_workspace_probes(app, monkeypatch)
    campaign = app.registry.register(cli_service.root)

    with _served_page(app, make_context) as (base, page, expect):
        with (
            page.expect_response(
                lambda r: "/api/workspace/bootstrap" in r.url and r.ok, timeout=8000
            ),
            page.expect_response(
                lambda r: "/api/workspace/machines" in r.url and r.ok, timeout=8000
            ),
        ):
            page.goto(base + "/workspace", wait_until="domcontentloaded")
        expect(page.locator("#view-home")).to_be_visible(timeout=8000)
        sidebar_item = page.locator("#project-list").get_by_text(
            "CLI autonomous turbulence spectrum study", exact=False
        )
        expect(sidebar_item.first).to_be_visible(timeout=8000)
        sidebar_item.first.click()

        # Opens straight to the simplified Study tab with CLI badge and runs pack
        center = page.locator(f"#study-{campaign} .study-live-center")
        expect(center).to_be_visible(timeout=8000)
        expect(page.locator("#study-inspector-pane")).to_have_count(0)
        expect(center.locator(".study-slim-bar .study-live-cli-chip")).to_have_text("CLI")
        expect(
            center.locator(
                '.study-msg-pack[data-pack-kind="runs"]',
                has_text="Compute spectral slope from CLI run",
            )
        ).to_be_visible()


def test_study_tab_zh_cn_dark_theme_and_mobile_layout(tmp_path, monkeypatch, make_context):
    app, project_id, campaign, _service = _create_owned_rich_study(tmp_path, monkeypatch)
    swarm_35 = _make_35_worker_swarm_1_plus_34()

    def inject_swarm(route):
        response = route.fetch()
        body = response.json()
        if not body.get("unchanged"):
            body.setdefault("live", {})["swarm"] = {
                "enabled": True,
                "effective_max_workers": 10,
                "policy_cap": 10,
                "counts": swarm_35["counts"],
                "swarms": [swarm_35],
                "active_workers": [m for m in swarm_35["members"] if m["live"]],
                "recent_completed": [],
                "recent_board": swarm_35["board"],
            }
        route.fulfill(json=body)

    with _served_page(app, make_context) as (base, page, expect):
        page.route("**/api/workspace/study?*", inject_swarm)
        page.goto(base + _study_route(project_id, campaign), wait_until="domcontentloaded")
        center = page.locator(f"#study-{campaign} .study-live-center")
        expect(center).to_be_visible(timeout=8000)
        expect(page.locator("#study-inspector-pane")).to_have_count(0)
        expect(center.locator(".study-live-filters")).to_have_count(0)
        page.evaluate("WorkspacePanels.set('right', false)")

        # Switch to zh-CN: verify 研究 | 文件 | 蜂群 | 仿真 | 命令, 主代理, 研究主管, feasibility
        page.evaluate("SimjectureI18n.setLanguage('zh-CN')")
        expect(center.locator(".study-live-now-label")).to_have_text("当前")
        expect(center.locator(".study-opening-label")).to_have_text("研究问题")
        expect(page.locator('#inspector-tabs wa-tab[panel="study"]')).to_have_text("研究")
        expect(page.locator('#inspector-tabs wa-tab[panel="files"]')).to_have_text("文件")
        expect(page.locator('#inspector-tabs wa-tab[panel="swarm"]')).to_contain_text("蜂群")
        expect(page.locator('#inspector-tabs wa-tab[panel="simulations"]')).to_contain_text("仿真")
        expect(page.locator('#inspector-tabs wa-tab[panel="commands"]')).to_contain_text("命令")
        expect(page.locator("#study-tab-slot a.study-live-evidence-link")).to_have_text(
            "证据与评审 ↗"
        )
        expect(
            center.locator('button.study-pack-link[data-open-right="simulations"]').first
        ).to_have_text("在仿真面板查看 →")
        expect(
            center.locator('button.study-pack-link[data-open-right="swarm"]').first
        ).to_have_text("在蜂群面板查看 →")

        director_pack = center.locator('.study-msg-pack[data-pack-kind="director"]').first
        expect(director_pack).to_contain_text("研究主管")
        expect(director_pack).to_contain_text("可行")
        expect(director_pack).to_contain_text("有限")
        director_text_lower = director_pack.inner_text().lower()
        assert "feasible" not in director_text_lower
        assert "limited" not in director_text_lower

        target = center.locator(".study-live-composer-target")
        expect(target.locator('option[value="lead"]')).to_have_text("主代理")
        expect(center.locator(".study-live-composer-send")).to_have_text("加入指导队列")
        target.select_option(f"swarm:{swarm_35['id']}:all")
        expect(center.locator(".study-live-composer-send")).to_have_text("引导蜂群")
        expect(center.locator(".study-steering-mode-tag")).to_contain_text("蜂群协作板")
        placeholder = (
            center.locator(".study-live-composer-input").get_attribute("placeholder") or ""
        )
        assert "协作板" in placeholder and "蜂群" in placeholder
        assert "集群" not in center.inner_text()
        assert "集群" not in page.locator("#research-inspector").inner_text()

        # Check Right Bar Swarm slot in zh-CN: singular/plural stages & zero 集群
        page.locator('#inspector-tabs wa-tab[panel="swarm"]').click()
        swarm_slot = page.locator("#study-swarm-slot")
        expect(swarm_slot).to_be_visible()
        summaries = swarm_slot.locator("summary.study-live-swarm-stage-summary")
        expect(summaries.nth(0)).to_have_text("阶段 1 · 1 个代理")
        expect(summaries.nth(1)).to_have_text("阶段 2 · 34 个代理")
        expect(swarm_slot.locator(".study-live-stop-swarm")).to_have_text("停止蜂群")
        assert "集群" not in swarm_slot.inner_text()

        # Dark theme + 390px mobile zero horizontal overflow across Chat & Right Bar study tabs
        page.evaluate("WorkspaceTheme.set('dark')")
        assert page.evaluate("document.documentElement.dataset.theme") == "dark"
        page.set_viewport_size({"width": 390, "height": 844})
        page.wait_for_function("() => window.innerWidth === 390")
        page.evaluate(
            "() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))"
        )
        expect(page.locator("#mobile-pane-chat")).to_have_text("对话")
        expect(page.locator("#mobile-pane-inspector")).to_have_text("文件与运行")
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
        page.locator("#mobile-pane-inspector").click()
        expect(page.locator("#research-inspector")).to_be_visible()
        for tab in ("study", "files", "swarm", "simulations"):
            page.locator(f'#inspector-tabs wa-tab[panel="{tab}"]').click()
            expect(page.locator("#inspector-tabs")).to_have_attribute("active", tab)
            page.evaluate(
                "() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))"
            )
            assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")


def test_study_tab_readonly_and_hosted_hide_controls(
    tmp_path, monkeypatch, hosted_site, page_expect
):
    page, expect = page_expect

    # Part 1: Local read-only mode hides steering composer, Pause/Resume/Stop, and Swarm controls
    app, project_id, campaign, _service = _create_owned_rich_study(
        tmp_path / "ro-case", monkeypatch, allow_mutations=False
    )
    with serve_http(app, background_maintenance=False) as base:
        page.goto(base + _study_route(project_id, campaign), wait_until="domcontentloaded")
        center = page.locator(f"#study-{campaign} .study-live-center")
        slim = center.locator(".study-slim-bar")
        expect(center).to_be_visible(timeout=8000)
        expect(page.locator("#study-inspector-pane")).to_have_count(0)
        expect(center.locator(".study-live-slot-stream")).to_be_visible()
        expect(center.locator(".study-live-composer")).to_have_count(0)
        expect(slim.locator("button, a, select")).to_have_count(0)
        page.evaluate("WorkspacePanels.set('right', false)")
        ro_study = page.locator("#study-tab-slot .study-panel")
        expect(ro_study).to_be_visible()
        expect(ro_study.get_by_role("button", name="Pause", exact=True)).to_have_count(0)
        expect(ro_study.get_by_role("button", name="Resume", exact=True)).to_have_count(0)
        expect(ro_study.get_by_role("button", name="Stop", exact=True)).to_have_count(0)
        expect(
            ro_study.get_by_role("button", name="Continue investigation", exact=True)
        ).to_have_count(0)
        expect(ro_study.get_by_role("button", name="Send guidance", exact=True)).to_have_count(0)
        expect(page.locator("a.study-live-evidence-link")).to_have_count(1)
        page.locator('#inspector-tabs wa-tab[panel="swarm"]').click()
        swarm_slot = page.locator("#study-swarm-slot")
        expect(swarm_slot).to_be_visible()
        expect(swarm_slot.locator(".study-live-stop-swarm")).to_have_count(0)
        expect(swarm_slot.locator(".study-live-stop-worker")).to_have_count(0)
        page.goto("about:blank")

    # Part 2: Hosted workspace hides Swarm tab/controls, composer, Pause/Resume, and guidance
    origin, hosted_app = hosted_site
    page.goto(origin + "/workspace", wait_until="domcontentloaded")
    expect(page.locator("#account-button")).to_be_enabled(timeout=8000)
    hosted_ids = page.evaluate(
        """async () => {
        const p = await api('projects', {name: 'Hosted live study check'});
        await api('brief', {
            project: p.id,
            question: 'Verify hosted live study hides local-only controls',
            success_criteria: 'Record hosted experiment output',
            constraints: '',
            hours: 0.1,
            completion_policy: 'answer',
            allow_solver_development: false,
            capability_directory: 'hosted-tools',
            machine_ids: [],
        });
        const launched = await api('launch', {project: p.id});
        return { projectId: p.id, campaign: launched.campaign };
    }"""
    )
    h_pid = hosted_ids["projectId"]
    h_campaign = hosted_ids["campaign"]

    # Materialize hosted study experiment on disk so live stream populates cleanly
    study_root = hosted_app.state.store.root / "jobs" / h_campaign / "study"
    svc = ResearchService.create(study_root, "Verify hosted live study", wall_seconds=600)
    _write_json(
        svc.root / "experiments/exp_hosted_ui.json",
        {
            "id": "exp_hosted_ui",
            "status": "completed",
            "stage": "exploration",
            "purpose": "Hosted UI timeline verification",
            "created_at": time.time() - 5,
            "execution": {"returncode": 0, "wall_seconds": 1.2, "stdout": "hosted-ok\n"},
        },
    )

    page.goto(origin + _study_route(h_pid, h_campaign), wait_until="domcontentloaded")
    h_center = page.locator(f"#study-{h_campaign} .study-live-center")
    h_slim = h_center.locator(".study-slim-bar")
    expect(h_center).to_be_visible(timeout=8000)
    expect(page.locator("#study-inspector-pane")).to_have_count(0)
    expect(
        h_center.locator(
            '.study-msg-pack[data-pack-kind="runs"]', has_text="Hosted UI timeline verification"
        )
    ).to_be_visible()
    expect(h_center.locator(".study-live-composer")).to_have_count(0)
    expect(h_center.locator('[data-open-right="swarm"]')).to_have_count(0)
    expect(h_slim.locator("button, a, select")).to_have_count(0)
    page.evaluate("WorkspacePanels.set('right', false)")
    h_study = page.locator("#study-tab-slot .study-panel")
    expect(h_study).to_be_visible()
    expect(h_study.get_by_role("button", name="Pause", exact=True)).to_have_count(0)
    expect(h_study.get_by_role("button", name="Resume", exact=True)).to_have_count(0)
    expect(
        h_study.get_by_role("button", name="Continue investigation", exact=True)
    ).to_have_count(0)
    expect(h_study.get_by_role("button", name="Send guidance", exact=True)).to_have_count(0)
    expect(h_study.locator(".study-evidence-imports")).to_have_count(0)
    expect(page.locator("a.study-live-evidence-link")).to_have_count(1)
    expect(page.locator("#study-swarm-slot .study-card-swarm")).to_have_count(0)
    expect(page.locator("#study-swarm-slot .study-live-stop-swarm")).to_have_count(0)



def _mark_study_completed(
    service: ResearchService,
    *,
    conclusion: str = "Second-order convergence verified across N=64..256 with CFL=0.4.",
) -> None:
    now = time.time()
    (service.root / "supervisor").mkdir(exist_ok=True)
    _write_json(
        service.root / "supervisor/state.json",
        {
            "status": "completed",
            "round": 6,
            "started_at": now - 600.0,
            "deadline": now + 3600.0,
            "updated_at": now - 5.0,
            "heartbeat_at": now - 5.0,
            "last_activity_at": now - 5.0,
            "activity": "Study completed cleanly.",
            "backend": "codex",
            "model": "gpt-5",
        },
    )
    _write_json(service.root / "report.json", {"status": "completed", "conclusion": conclusion})


def test_study_tab_new_study_button_in_right_bar_not_top_header(
    tmp_path, monkeypatch, make_context
):
    app, project_id, campaign, _service = _create_owned_rich_study(tmp_path, monkeypatch)

    with _served_page(app, make_context) as (base, page, expect):
        # In Interactive mode: #new-study is NOT in the top header and remains hidden.
        page.goto(
            base + _study_route(project_id, campaign, view="interactive"),
            wait_until="domcontentloaded",
        )
        expect(page.locator("#interactive-mode")).to_have_attribute("aria-pressed", "true")
        expect(page.locator(".project-heading-controls #new-study")).to_have_count(0)
        expect(page.locator("#study-inspector-panel #new-study")).to_have_count(1)
        expect(page.locator("#study-inspector-panel #new-study")).to_be_hidden()

        # In Autonomous study mode with the Study right-bar tab open: #new-study is visible there.
        page.locator("#autonomous-mode").click()
        expect(page.locator(f"#study-{campaign} .study-live-center")).to_be_visible(timeout=8000)
        page.evaluate("WorkspacePanels.set('right', false)")
        expect(page.locator("#inspector-tabs")).to_have_attribute("active", "study")
        expect(page.locator(".project-heading-controls #new-study")).to_have_count(0)
        new_study_btn = page.locator("#study-inspector-panel #new-study")
        expect(new_study_btn).to_have_count(1)
        expect(new_study_btn).to_be_visible()
        expect(new_study_btn).to_be_enabled()
        expect(new_study_btn).to_have_text("Prepare another study")

        # Switching right-bar tab away from Study hides the Study tab panel (and #new-study).
        page.locator('#inspector-tabs wa-tab[panel="files"]').click()
        expect(new_study_btn).to_be_hidden()
        page.locator('#inspector-tabs wa-tab[panel="study"]').click()
        expect(new_study_btn).to_be_visible()


def test_study_tab_btw_side_chat_slash_autocomplete_and_fork_context(
    tmp_path, monkeypatch, make_context
):
    import conjecture_solver.web.workspace as ws_mod

    monkeypatch.setattr(ws_mod, "spawn", lambda *args: {})

    # Part 1: Running study — `/` autocomplete + `/btw <question>` launches study-forked side chat.
    app, project_id, campaign, service = _create_owned_rich_study(
        tmp_path / "running-btw", monkeypatch
    )
    monkeypatch.setattr(
        app.workspace,
        "project_connection",
        lambda _: {"backend": "builtin", "model": "fixture", "api_key": "fixture"},
    )
    monkeypatch.setattr(app.workspace, "inventory_context", lambda: "")

    guidance_requests: list[str] = []

    def track_guidance(route):
        guidance_requests.append(route.request.url)
        route.continue_()

    with _served_page(app, make_context) as (base, page, expect):
        page.route("**/api/workspace/study-guidance", track_guidance)
        page.route("**/api/workspace/steer-study", track_guidance)
        page.goto(base + _study_route(project_id, campaign), wait_until="domcontentloaded")
        center = page.locator(f"#study-{campaign} .study-live-center")
        composer = center.locator(".study-live-composer")
        box = composer.locator(".study-live-composer-input")
        expect(box).to_be_visible(timeout=8000)
        expect(box).to_be_enabled()
        steering_before = len(steering(service.root))
        expect(center.locator('.study-msg-pack[data-pack-kind="guidance"]')).to_have_count(2)

        # Typing `/` in the study composer opens the `/btw` slash autocomplete popup.
        box.click()
        box.press_sequentially("/")
        ac_item = page.locator('.refs-autocomplete .refs-ac-item[data-slash-cmd="btw"]')
        expect(ac_item).to_be_visible(timeout=5000)
        expect(ac_item.locator(".refs-ac-cmd")).to_have_text("/btw")

        # Submitting `/btw ...` opens Side Chat without posting steering guidance.
        box.fill("/btw What CFL did N=256 use?")
        composer.locator(".study-live-composer-send").click()
        expect(box).to_have_value("")
        expect(page.locator("#side-chat-tab")).to_be_visible(timeout=8000)
        expect(page.locator("#inspector-tabs")).to_have_attribute("active", "side-chat")
        side_panel = page.locator("#side-chat-panel")
        expect(side_panel).to_be_visible()
        assert guidance_requests == []
        assert len(steering(service.root)) == steering_before
        expect(center.locator('.study-msg-pack[data-pack-kind="guidance"]')).to_have_count(2)

        badge = side_panel.locator(".btw-fork-badge")
        expect(badge).to_be_visible(timeout=8000)
        expect(badge).to_contain_text("study")
        badge.click()
        preview = side_panel.locator(".btw-fork-preview")
        expect(preview).to_be_visible()
        study_row = preview.locator(".btw-fork-item", has_text="Study:")
        expect(study_row).to_have_count(1)
        expect(study_row.locator(".btw-fork-role")).to_have_text("Study:")
        expect(study_row.locator(".btw-fork-text")).to_contain_text(
            "Verify live study console observability and steering"
        )

        # Part 2: Completed study — `/btw` opens study-forked side chat (not continuation).
        _, pid2, camp2, svc2 = _add_owned_rich_study(app, name="Completed study btw conversation")
        _mark_study_completed(svc2)
        continuation_requests: list[str] = []
        page.route(
            "**/api/workspace/prepare-continuation",
            lambda route: (continuation_requests.append(route.request.url), route.continue_()),
        )
        page.goto(base + _study_route(pid2, camp2), wait_until="domcontentloaded")
        center2 = page.locator(f"#study-{camp2} .study-live-center")
        comp2 = center2.locator(".study-live-composer")
        box2 = comp2.locator(".study-live-composer-input")
        expect(comp2).to_have_class("study-live-composer is-followup", timeout=8000)
        expect(box2).to_be_enabled()
        steering_before2 = len(steering(svc2.root))

        box2.click()
        box2.press_sequentially("/")
        expect(
            page.locator('.refs-autocomplete .refs-ac-item[data-slash-cmd="btw"]')
        ).to_be_visible(timeout=5000)
        box2.fill("/btw Summarize the final convergence order")
        comp2.locator(".study-live-composer-send").click()
        expect(box2).to_have_value("")
        expect(page.locator("#side-chat-tab")).to_be_visible(timeout=8000)
        expect(page.locator("#inspector-tabs")).to_have_attribute("active", "side-chat")
        expect(page.locator("#side-chat-panel")).to_be_visible()
        assert continuation_requests == []
        assert len(steering(svc2.root)) == steering_before2
        badge2 = page.locator("#side-chat-panel .btw-fork-badge")
        expect(badge2).to_contain_text("study", timeout=8000)
        badge2.click()
        study_row2 = page.locator("#side-chat-panel .btw-fork-preview .btw-fork-item")
        expect(study_row2.first.locator(".btw-fork-role")).to_have_text("Study:")
        expect(study_row2.first.locator(".btw-fork-text")).to_contain_text("completed")


def test_study_tab_followup_continue_investigation_from_chat_and_readonly_guards(
    tmp_path, monkeypatch, hosted_site, page_expect
):
    page, expect = page_expect

    # Part 1: Editable completed study prepares continuation draft directly from composer.
    app, project_id, campaign, service = _create_owned_rich_study(
        tmp_path / "followup-ok", monkeypatch
    )
    _mark_study_completed(service)
    continuation_payloads: list[dict] = []

    def track_continuation(route):
        continuation_payloads.append(route.request.post_data_json)
        route.continue_()

    with _serve_swappable(app) as (base, server):
        page.route("**/api/workspace/prepare-continuation", track_continuation)
        page.goto(base + _study_route(project_id, campaign), wait_until="domcontentloaded")
        center = page.locator(f"#study-{campaign} .study-live-center")
        composer = center.locator(".study-live-composer")
        box = composer.locator(".study-live-composer-input")
        send_btn = composer.locator(".study-live-composer-send")
        expect(composer).to_have_class("study-live-composer is-followup", timeout=8000)
        expect(composer).to_have_attribute("data-target-mode", "followup")
        expect(box).to_be_visible()
        expect(box).to_be_enabled()
        expect(composer.locator(".study-live-composer-target")).to_be_hidden()
        expect(send_btn).to_have_text("Continue")
        expect(send_btn).to_be_enabled()

        # On a completed study, the contextual full-width Continue investigation CTA is visible
        page.evaluate("WorkspacePanels.set('right', false)")
        study_panel = page.locator("#study-tab-slot .study-panel")
        expect(study_panel).to_be_visible()
        continue_btn = study_panel.get_by_role("button", name="Continue investigation", exact=True)
        expect(continue_btn).to_be_visible()
        expect(continue_btn).to_have_class("study-panel-continue-btn")

        guidance = "Verify convergence at Re=5000 with adaptive dt"
        box.fill(guidance)
        send_btn.click()

        prepared = page.locator("#prepared-brief")
        expect(prepared).to_be_visible(timeout=8000)
        expect(page.locator("#prepared-heading")).to_have_text("CONTINUATION PROPOSAL")
        expect(page.locator("#prepared-details")).to_contain_text(guidance)
        expect(page.locator("#brief-constraints")).to_have_value(guidance)
        assert len(continuation_payloads) == 1
        assert continuation_payloads[0]["campaign"] == campaign
        assert continuation_payloads[0]["approach"] == "direct"
        assert continuation_payloads[0]["guidance"] == guidance

        # Part 2: Local read-only mode never enables composer on active or finished studies.
        ro_app, ro_pid, ro_camp, ro_svc = _create_owned_rich_study(
            tmp_path / "followup-ro", monkeypatch, allow_mutations=False
        )
        page.unroute("**/api/workspace/prepare-continuation", track_continuation)
        server.application = ro_app
        page.goto("about:blank")
        page.goto(base + _study_route(ro_pid, ro_camp), wait_until="domcontentloaded")
        ro_center = page.locator(f"#study-{ro_camp} .study-live-center")
        expect(ro_center).to_be_visible(timeout=8000)
        expect(ro_center.locator(".study-live-composer-input")).to_have_count(0)

        _mark_study_completed(ro_svc)
        page.reload(wait_until="domcontentloaded")
        expect(ro_center.locator(".study-live-status-pill")).to_have_attribute(
            "data-status", "completed", timeout=8000
        )
        expect(ro_center.locator(".study-live-composer")).to_have_count(0)
        expect(ro_center.locator(".study-live-composer-input")).to_have_count(0)
        page.goto("about:blank")

    # Part 3: Hosted mode never enables composer on active or finished studies.
    origin, hosted_app = hosted_site
    page.goto(origin + "/workspace", wait_until="domcontentloaded")
    expect(page.locator("#account-button")).to_be_enabled(timeout=8000)
    hosted_ids = page.evaluate(
        """async () => {
        const p = await api('projects', {name: 'Hosted followup guard'});
        await api('brief', {
            project: p.id,
            question: 'Verify hosted blocks follow-up composer',
            success_criteria: 'Record hosted output',
            constraints: '',
            hours: 0.1,
            completion_policy: 'answer',
            allow_solver_development: false,
            capability_directory: 'hosted-tools',
            machine_ids: [],
        });
        const launched = await api('launch', {project: p.id});
        return { projectId: p.id, campaign: launched.campaign };
    }"""
    )
    h_pid = hosted_ids["projectId"]
    h_camp = hosted_ids["campaign"]
    h_root = hosted_app.state.store.root / "jobs" / h_camp / "study"
    h_svc = ResearchService.create(h_root, "Verify hosted blocks follow-up composer")
    (h_root / "supervisor").mkdir(exist_ok=True)
    _write_json(
        h_root / "supervisor/state.json",
        {"status": "running", "round": 1, "deadline": time.time() + 600},
    )
    hosted_app.state.store.update(h_camp, status="running")
    page.goto(origin + _study_route(h_pid, h_camp), wait_until="domcontentloaded")
    h_center = page.locator(f"#study-{h_camp} .study-live-center")
    expect(h_center.locator(".study-live-status-pill")).to_have_attribute(
        "data-status", "running", timeout=8000
    )
    expect(h_center.locator(".study-live-composer")).to_have_count(0)
    expect(h_center.locator(".study-live-composer-input")).to_have_count(0)

    hosted_app.state.store.update(h_camp, status="completed", finished=time.time())
    _mark_study_completed(h_svc)
    page.reload(wait_until="domcontentloaded")
    expect(h_center.locator(".study-live-status-pill")).to_have_attribute(
        "data-status", "completed", timeout=8000
    )
    expect(h_center.locator(".study-live-composer")).to_have_count(0)
    expect(h_center.locator(".study-live-composer-input")).to_have_count(0)


def test_study_files_appear_in_files_tab_and_open_in_inline_viewer(
    tmp_path, monkeypatch, make_context
):
    app, project_id, campaign, service = _create_owned_rich_study(tmp_path, monkeypatch)
    directory = app.workspace.directory(project_id)
    (directory / "files").mkdir(exist_ok=True)
    (directory / "files/notes.md").write_text("# Conversation Notes\n", encoding="utf-8")

    # Seed study outputs + verified import + internal plumbing (plumbing must stay hidden).
    (service.root / "research/imported").mkdir(parents=True, exist_ok=True)
    synth_payload = json.dumps({"observed_order": 1.98, "r_squared": 0.9994}, indent=2) + "\n"
    synth_bytes = synth_payload.encode("utf-8")
    (service.root / "research/imported/synthesis.json").write_bytes(synth_bytes)
    _write_json(
        service.root / "swarm_imports/imp_002.json",
        {
            "id": "imp_002",
            "swarm_id": "swarm_live_browser",
            "worker_id": "sw_worker_1",
            "worker_name": "synthesizer",
            "artifact": "synthesis.json",
            "destination": "research/imported/synthesis.json",
            "bytes": len(synth_bytes),
            "sha256": _sha256(synth_bytes),
            "imported_at": time.time() - 10,
            "overwrite": False,
        },
    )
    _write_json(service.root / "study-launch.json", {"mode": "minimal", "hours": 2.0})

    with _served_page(app, make_context) as (base, page, expect):
        page.goto(base + _study_route(project_id, campaign), wait_until="domcontentloaded")
        expect(page.locator(f"#study-{campaign} .study-live-center")).to_be_visible(timeout=8000)
        page.evaluate("WorkspacePanels.set('right', false)")

        # Switch Right Bar to Files tab and verify Study files + Conversation files groups.
        page.locator('#inspector-tabs wa-tab[panel="files"]').click()
        study_group = page.locator('#project-files .file-root-group[data-root-group^="study:"]')
        conv_group = page.locator('#project-files .file-root-group[data-root-group="conversation"]')
        expect(study_group).to_have_count(1)
        expect(study_group).to_be_visible()
        expect(study_group).to_have_attribute("data-root-group", f"study:{campaign}")
        expect(study_group.locator(".file-root-label")).to_have_text("Study files")
        expect(conv_group).to_have_count(1)
        expect(conv_group).to_be_visible()
        expect(conv_group.locator(".file-root-label")).to_have_text("Conversation files")
        expect(conv_group).to_contain_text("notes.md")

        # Study outputs appear inside Study files; internal plumbing never appears.
        expect(study_group).to_contain_text("research/RESULTS.md")
        expect(study_group).to_contain_text("research/imported/synthesis.json")
        expect(study_group).to_contain_text("experiments/exp_001/workspace/result.json")
        all_files_text = page.locator("#project-files").inner_text()
        for hidden_path in ("research.json", "supervisor/state.json", "study-launch.json"):
            assert hidden_path not in all_files_text

        # Click research/RESULTS.md in Files tab -> renders Markdown inline in #file-viewer-pane.
        study_group.locator('a[data-view-file="research/RESULTS.md"]').click()
        viewer = page.locator("#file-viewer-pane")
        expect(viewer).to_be_visible(timeout=8000)
        expect(viewer.locator(".file-viewer-root-prefix")).to_contain_text("Study files")
        expect(viewer.locator(".file-viewer-ro-badge")).to_be_visible()
        expect(viewer.locator(".file-viewer-body")).to_contain_text("Preliminary Findings")
        expect(viewer.locator(".file-viewer-body")).to_contain_text(
            "Residual converges at O(h^2) on refined grids."
        )

        # Close viewer, return to Study tab, and open verified import synthesis.json inline.
        viewer.locator("button.file-viewer-back").click()
        expect(viewer).to_be_hidden()
        page.locator('#inspector-tabs wa-tab[panel="study"]').click()
        study_panel = page.locator("#study-tab-slot .study-panel")
        expect(study_panel).to_be_visible()
        study_panel.locator("a.study-import-name", has_text="synthesis.json").click()
        expect(page.locator("#inspector-tabs")).to_have_attribute("active", "files")
        expect(viewer).to_be_visible(timeout=8000)
        expect(viewer.locator(".file-viewer-body")).to_contain_text('"observed_order": 1.98')

        # Close viewer, return to Study tab, and open RESULTS.md from Results/reports disclosure.
        viewer.locator("button.file-viewer-back").click()
        expect(viewer).to_be_hidden()
        page.locator('#inspector-tabs wa-tab[panel="study"]').click()
        files_disclosure = study_panel.locator(
            "details.study-inspector-section",
            has_text="Results, reports, and simulation files",
        )
        files_disclosure.locator("summary.study-inspector-section-summary").click()
        files_disclosure.locator('a[data-view-file="research/RESULTS.md"]').first.click()
        expect(page.locator("#inspector-tabs")).to_have_attribute("active", "files")
        expect(viewer).to_be_visible(timeout=8000)
        expect(viewer.locator(".file-viewer-body")).to_contain_text("Preliminary Findings")

        # Close viewer and verify zh-CN localizes the Study files group heading to 研究文件.
        viewer.locator("button.file-viewer-back").click()
        expect(viewer).to_be_hidden()
        page.evaluate("SimjectureI18n.setLanguage('zh-CN')")
        expect(study_group.locator(".file-root-label")).to_have_text("研究文件")
