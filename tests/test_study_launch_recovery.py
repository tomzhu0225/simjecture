"""Input validation should leave nothing to clean up. Only explicit retries run twice."""

import json

import pytest

from conjecture_solver.research_service import put
from conjecture_solver.web import workspace as module
from conjecture_solver.web.workspace import Workspace, load


@pytest.fixture
def local_project(tmp_path):
    ws = Workspace(tmp_path / ".workspace", runs_root=tmp_path)
    ws.save_api({"base_url": "http://127.0.0.1:1/v1", "api_key": "test"})
    pid = ws.create(
        {"name": "Study recovery", "agent": {"backend": "builtin", "model": "fixture"}}
    )["id"]
    return ws, pid, ws.directory(pid)


def test_repeated_invalid_inputs_leave_no_launch_files(local_project):
    ws, pid, folder = local_project
    brief = ws.save_brief(
        pid,
        {
            "question": "Evaluate the data",
            "success_criteria": "Measure error",
            "hours": 1,
            "capability_directory": "",
        },
    )
    (folder / "files" / "first.csv").write_text("x,y")
    with (folder / "files" / "large").open("wb") as oversized:
        oversized.truncate(512 * 1024**2)
    before = set(folder.iterdir())
    for _ in range(2):
        with pytest.raises(ValueError, match="exceed 512"):
            ws.launch(pid, {"expected_brief": brief, "request_key": "retry"}, None)
    assert set(folder.iterdir()) == before
    assert not list((ws.root / "connections").glob("*.json"))
    assert not ws.project(pid)["studies"]


def test_failed_explanation_has_one_explicit_retry_across_restart(local_project, monkeypatch):
    ws, pid, folder = local_project
    root = folder / "studies/001-analysis"
    (root / "supervisor").mkdir(parents=True)
    put(root / "supervisor/state.json", {"status": "completed"})
    put(root / "research_report.json", {"completed": True, "result": "falsified"})
    project = load(folder / "project.json")
    project["studies"] = [
        dict(campaign="one", question="Data analysis", path=str(root), explain_on_finish=True)
    ]
    put(folder / "project.json", project)
    starts = []

    def spawn(_command, _cwd, log):
        starts.append(log.parent.name)
        failed = len(starts) == 1
        event = {
            "type": "result",
            "is_error": failed,
            "result": "Provider unavailable" if failed else "Explanation complete",
        }
        log.write_text(json.dumps(event) + "\n")
        return {}

    monkeypatch.setattr(module, "spawn", spawn)
    monkeypatch.setattr(Workspace, "inventory_context", lambda self: "Python")
    ws.deliver_study_reports()
    ws.deliver_study_reports()
    view = ws.project(pid)["studies"][0]
    assert not view.get("report_turn") and view["explain_on_finish"] is False
    assert view["failed_report_turn"] == starts[0] and len(starts) == 1
    ws.queue_study_report(pid, "one")
    ws.queue_study_report(pid, "one")
    restarted = Workspace(ws.root, runs_root=ws.runs_root)
    restarted.deliver_study_reports()
    restarted.queue_study_report(pid, "one")
    restarted.deliver_study_reports()
    assert len(starts) == 2
    result = restarted.project(pid)
    assert result["studies"][0]["report_turn"] == starts[1]
    assert result["messages"][-1]["content"] == "Explanation complete"
