"""Follow-ups crossing a turn boundary use the selected item and its references."""

import json

import pytest

from conjecture_solver.research_service import put
from conjecture_solver.web import workspace as module
from conjecture_solver.web.steering import list_queued_steering
from tests._workspace_browser_helpers import _provider_server, provider, workspace_site

__all__ = ["_provider_server", "provider", "workspace_site"]


@pytest.fixture
def active(workspace_site, page_expect, monkeypatch):
    ws, _ = workspace_site
    page, _ = page_expect
    pid = ws.create({"name": "Target study"})["id"]
    ws.save_steering_settings({"steering_mode": "queue"})
    starts = []

    def spawn(_command, _cwd, log):
        starts.append(log.parent)
        if len(starts) > 1:
            log.write_text(json.dumps({"type": "result", "result": "Done"}) + "\n")
        return {"busy": len(starts) == 1}

    monkeypatch.setattr(module, "spawn", spawn)
    monkeypatch.setattr(module, "alive", lambda record: bool(record and record.get("busy")))
    # The test controls exactly when the queue drains.
    monkeypatch.setattr(ws, "dispatch_all_queued_steering", lambda: None)
    monkeypatch.setattr(ws, "inventory_context", lambda: "Python")
    ws.send(pid, {"message": "Run first analysis"})
    page.add_init_script("globalThis.__SIMJECTURE_TEST_POLL_MS__ = 60000")
    return pid, starts


def test_selected_followup_wins_if_turn_ends_during_promotion(workspace_site, page_expect, active):
    ws, base = workspace_site
    page, expect = page_expect
    pid, starts = active
    for message in ("First task", "Second task"):
        ws.steer(pid, {"message": message, "mode": "queue"})
    page.goto(f"{base}/workspace#project={pid}")
    chips = page.locator("#steering-queue .steering-chip")
    expect(chips).to_have_count(2)

    def finish_before_promote(route):
        put(starts[0] / "process.json", {"completed": True})
        route.continue_()

    page.route("**/api/workspace/promote-steer", finish_before_promote)
    with page.expect_response("**/api/workspace/promote-steer", timeout=5000) as response:
        chips.filter(has_text="Second task").get_by_role("button", name="Steer now").click()
    assert response.value.ok and len(starts) == 2
    assert json.loads((starts[1] / "request.json").read_text())["message"] == "Second task"
    with pytest.raises(ValueError, match="not found"):
        ws.promote_steer(pid, {"id": response.value.request.post_data_json["id"]})
    assert [q["message"] for q in list_queued_steering(ws.directory(pid))] == ["First task"]


def test_queued_reference_stays_until_accepted_then_reaches_prompt(
    workspace_site, page_expect, active
):
    ws, base = workspace_site
    page, expect = page_expect
    pid, starts = active
    source = ws.create({"name": "Calibration reference"})["id"]
    (ws.directory(source) / "files/measurement.csv").write_text("time,height\n0,1.0\n")
    page.goto(f"{base}/workspace#project={pid}")
    send = page.locator("#steer-message")
    expect(send).to_be_visible()
    page.locator("#chat-input").fill("Compare with @Calib")
    page.locator(".refs-ac-item").filter(has_text="Calibration reference").first.click()
    chips = page.locator("#conversation-refs-chips .ref-chip")
    expect(chips).to_have_count(1)
    page.route("**/api/workspace/steer", lambda route: route.abort(), times=1)
    send.click()
    expect(page.locator("#toast.error")).to_be_visible()
    expect(chips).to_have_count(1)
    with page.expect_response("**/api/workspace/steer", timeout=5000) as accepted:
        send.click()
    assert accepted.value.ok
    expect(page.locator(".steering-chip")).to_have_count(1)
    expect(chips).to_have_count(0)
    put(starts[0] / "process.json", {"completed": True})
    ws.dispatch_queued_steering(pid)
    request = json.loads((starts[1] / "request.json").read_text())
    assert request["conversation_refs"][0]["source_project_id"] == source
    assert "measurement.csv" in (starts[1] / "prompt.txt").read_text()
    assert ws.project(source)["referenced_by"][0]["turn_id"] == starts[1].name
