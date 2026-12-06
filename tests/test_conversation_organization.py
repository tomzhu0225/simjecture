"""Names are metadata; renaming preserves storage and workspace ownership."""

import json
import threading

import httpx
import pytest

from conjecture_solver.web.application import SimjectureWebApplication
from conjecture_solver.web.server import create_server
from conjecture_solver.workspace_projects import WorkspaceDirectory


@pytest.mark.parametrize(
    "name", [None, 7, [], "", "  ", "x" * 201, "a\nb", "a\x00b", "a\x7fb", "a\u2028b"]
)
def test_rename_rejects_invalid_names_without_writing(tmp_path, name):
    workspace = WorkspaceDirectory(tmp_path).open()
    conversation = workspace.create({"name": "Original"})
    record = workspace.directory(conversation["id"]) / "project.json"
    before = record.read_bytes()
    with pytest.raises(ValueError, match="Conversation name"):
        workspace.rename_conversation(conversation["id"], name)
    assert record.read_bytes() == before


def test_rename_preserves_identity_files_and_other_metadata(tmp_path):
    spaces = WorkspaceDirectory(tmp_path)
    workspace = spaces.open()
    group = workspace.save_collection({"name": "Project"})
    conversation = workspace.create({"name": "Original", "collection": group["id"]})
    identifier = conversation["id"]
    directory = workspace.directory(identifier)
    evidence = directory / "files" / "evidence.txt"
    evidence.write_text("Keep this file")
    before = json.loads((directory / "project.json").read_text())
    name = "汉字 <literal> " + "𠮷" * 180
    renamed = workspace.rename_conversation(identifier, "  " + name + "  ")
    assert renamed["name"] == name
    assert renamed["id"] == identifier
    assert workspace.directory(identifier) == directory
    assert evidence.read_text() == "Keep this file"
    after = json.loads((directory / "project.json").read_text())
    assert {k: v for k, v in before.items() if k not in {"name", "updated_at"}} == {
        k: v for k, v in after.items() if k not in {"name", "updated_at"}
    }
    assert WorkspaceDirectory(tmp_path).open().project(identifier)["name"] == name


def test_rename_http_requires_token_workspace_and_write_access(tmp_path):
    app = SimjectureWebApplication(runs_root=tmp_path, scan_roots=(tmp_path,))
    lab = app.workspaces.create({"name": "Lab", "id": "lab"})
    workspace = app.workspaces.open(lab["id"])
    conversation = workspace.create({"name": "Original"})
    values = {"project": conversation["id"], "name": "Renamed"}
    server = create_server(app, port=0, background_maintenance=False)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with httpx.Client(base_url=f"http://127.0.0.1:{server.server_port}", trust_env=False) as c:
            route = "/api/workspace/rename-conversation?workspace=lab"
            assert c.post(route, json=values).status_code == 403
            token = c.get("/api/workspace/bootstrap").json()["control_token"]
            headers = {"X-Simjecture-Token": token}
            assert c.post(route, json=values, headers=headers).status_code == 200
            assert (
                c.post(
                    "/api/workspace/rename-conversation", json=values, headers=headers
                ).status_code
                == 400
            )
            assert (
                c.post(route, json={"project": 123, "name": "Bad id"}, headers=headers).status_code
                == 400
            )
            assert workspace.project(conversation["id"])["name"] == "Renamed"
            app.allow_mutations = False
            assert (
                c.post(route, json=values | {"name": "Blocked"}, headers=headers).status_code == 403
            )
            assert workspace.project(conversation["id"])["name"] == "Renamed"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_delete_collection_keeps_conversations_files_and_archives_shared_inputs(tmp_path):
    workspace = WorkspaceDirectory(tmp_path).open()
    group = workspace.save_collection({"name": "Project", "instructions": "Keep context"})
    first = workspace.create({"name": "Member", "collection": group["id"]})
    other = workspace.create({"name": "Unrelated"})
    shared = workspace.collection_path(group["id"]) / "files" / "shared.txt"
    shared.write_text("Shared input")
    own = workspace.directory(first["id"]) / "files" / "own.txt"
    own.write_text("Own file")
    with pytest.raises(ValueError, match="Confirm"):
        workspace.delete_collection(group["id"], "wrong")
    result = workspace.delete_collection(group["id"], group["id"])
    assert workspace.collections() == []
    assert workspace.project(first["id"])["collection"] is None
    assert workspace.project(other["id"])["name"] == "Unrelated"
    assert own.read_text() == "Own file"
    from pathlib import Path

    archive = Path(result["archived_path"])
    assert (archive / "files/shared.txt").read_text() == "Shared input"
    assert json.loads((archive / "collection.json").read_text())["instructions"] == "Keep context"


def test_delete_collection_rejects_busy_members_without_partial_changes(tmp_path, monkeypatch):
    workspace = WorkspaceDirectory(tmp_path).open()
    group = workspace.save_collection({"name": "Project"})
    conversation = workspace.create({"name": "Busy", "collection": group["id"]})
    monkeypatch.setattr(workspace, "project", lambda _: {"running": True})
    with pytest.raises(ValueError, match="active"):
        workspace.delete_collection(group["id"], group["id"])
    assert workspace.collection(group["id"])["conversations"] == [conversation["id"]]
