"""A study's reviewed settings must match the payload handed to the launcher."""

import json

import pytest

from tests._workspace_browser_helpers import _provider_server, provider, workspace_site

__all__ = ["_provider_server", "provider", "workspace_site"]

BRIEF = {
    "question": "Compare sample A",
    "success_criteria": "Measure error",
    "constraints": "Use supplied data",
    "hours": 1,
    "capability_directory": "",
    "max_swarm_workers": 2,
    "swarm_enabled": True,
}


@pytest.fixture
def review(workspace_site, page_expect, monkeypatch):
    ws, base = workspace_site
    page, expect = page_expect

    def stop_before_start(_plan):
        raise ValueError("Stopped at the offline launch boundary")

    monkeypatch.setattr("conjecture_solver.mvp_launch.start_managed_campaign", stop_before_start)
    page.add_init_script("globalThis.__SIMJECTURE_TEST_POLL_MS__ = 60000")

    def open_brief(**updates):
        pid = ws.create({"name": "Review inputs"})["id"]
        ws.save_brief(pid, BRIEF | updates)
        page.goto(f"{base}/workspace#project={pid}&view=autonomous")
        expect(page.locator("#prepared-question")).to_have_text(BRIEF["question"])
        expect(page.locator("#conversation-model")).to_have_value("fixture-model")
        return pid

    return open_brief


def test_stale_study_review_cannot_launch_or_overwrite_other_edit(
    workspace_site, page_expect, review
):
    ws, _ = workspace_site
    page, expect = page_expect
    pid = review()
    updated = ws.save_brief(pid, BRIEF | {"question": "Study B", "hours": 8})
    with page.expect_response("**/workspace/launch", timeout=5000) as launch:
        page.locator("#start-prepared-study").click()
    assert launch.value.status == 409
    expect(page.locator("#toast.error")).to_contain_text("brief changed")
    assert not (ws.directory(pid) / "studies").exists()
    page.locator("#brief-editor > summary").click()
    page.locator("#brief-constraints").fill("old tab edit")
    with page.expect_response("**/workspace/brief", timeout=5000) as save:
        page.locator("#save-brief").click()
    assert save.value.status == 409 and ws.project(pid)["brief"] == updated


def test_review_and_materialized_plan_agree_after_unsaved_edit(workspace_site, page_expect, review):
    ws, _ = workspace_site
    page, expect = page_expect
    pid = review()
    page.locator("#brief-editor > summary").click()
    page.locator("#brief-question").fill("Compare sample B")
    page.locator("#brief-hours").fill("12")
    page.locator("#brief-editor > summary").click()
    expect(page.locator("#prepared-question")).to_have_text("Compare sample B")
    expect(page.locator("#prepared-details")).to_contain_text("12 hours")
    expect(page.locator("#prepared-details")).to_contain_text("Unsaved changes")
    with page.expect_response("**/workspace/launch", timeout=7000) as launch:
        page.locator("#start-prepared-study").click()
    assert "offline launch boundary" in launch.value.text()
    plan = next((ws.directory(pid) / "studies").glob("*/study-launch.json"))
    request = json.loads(plan.read_text())["request"]
    assert request["max_wall_seconds"] == 43200 and request["hypothesis"] == "Compare sample B"


def test_edit_during_delayed_save_is_preserved(workspace_site, page_expect, review):
    ws, _ = workspace_site
    page, expect = page_expect
    pid = review()
    page.locator("#brief-editor > summary").click()
    field = page.locator("#brief-question")
    field.fill("First edit")
    held = []
    page.route("**/workspace/brief", lambda route: held.append(route), times=1)
    with page.expect_request("**/workspace/brief", timeout=4000):
        page.locator("#save-brief").click()
    field.fill("Second edit")
    held[0].continue_()
    expect(page.locator("#toast")).to_contain_text("newer edits")
    expect(field).to_have_value("Second edit")
    expect(page.locator("#prepared-question")).to_have_text("Second edit")
    assert ws.project(pid)["brief"]["question"] == "First edit"
    with page.expect_response("**/workspace/brief", timeout=4000) as second:
        page.locator("#save-brief").click()
    assert second.value.ok
    assert ws.project(pid)["brief"]["question"] == "Second edit"


def test_unloaded_worker_is_retained_and_can_be_deselected(
    workspace_site, page_expect, review, tmp_path
):
    ws, _ = workspace_site
    page, expect = page_expect
    ws.machine_registry.save(
        {"id": "worker-a", "kind": "local", "root": str(tmp_path / "worker"), "label": "Node A"}
    )
    page.route("**/workspace/machines", lambda route: route.abort())
    pid = review(machine_ids=["worker-a"])
    expect(page.locator("#study-machines option:checked")).to_contain_text("worker-a")
    page.locator("#brief-editor > summary").click()
    page.locator("#brief-constraints").fill("New constraint")
    with page.expect_response("**/workspace/brief", timeout=4500) as saved:
        page.locator("#save-brief").click()
    assert saved.value.ok and ws.project(pid)["brief"]["machine_ids"] == ["worker-a"]
    page.locator("#brief-form .advanced > summary").click()
    page.locator("#study-machines").select_option("")
    with page.expect_response("**/workspace/brief", timeout=4500) as cleared:
        page.locator("#save-brief").click()
    assert cleared.value.ok and ws.project(pid)["brief"]["machine_ids"] == []


def test_study_switch_keeps_missing_tool_and_scopes_director(
    workspace_site, page_expect, review, tmp_path
):
    ws, _ = workspace_site
    page, expect = page_expect
    second = ws.create({"name": "Other study"})["id"]
    missing = str(tmp_path / "removed-tool")
    ws.save_brief(second, BRIEF | {"question": "Other question", "capability_directory": missing})
    first = review()
    page.locator("#brief-editor > summary").click()
    page.locator("#brief-form .advanced > summary").click()
    page.locator("#research-director").uncheck()
    with page.expect_response("**/workspace/brief", timeout=4500) as saved:
        page.locator("#save-brief").click()
    assert saved.value.ok and not ws.project(first)["brief"]["director_enabled"]
    page.get_by_role("button", name="Other study", exact=True).click()
    expect(page.locator("#prepared-question")).to_have_text("Other question")
    expect(page.locator("#research-director")).to_be_checked()
    expect(page.locator("#study-tools")).to_have_value(missing)
    page.get_by_role("button", name="Autonomous study", exact=True).click()
    with page.expect_response("**/workspace/launch", timeout=5500) as response:
        page.locator("#start-prepared-study").click()
    req = response.value.request.post_data_json
    assert req["director_enabled"] and req["capability_directory"] == missing
    assert not response.value.ok
