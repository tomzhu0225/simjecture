from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from conjecture_solver.research_service import put
from conjecture_solver.web.activity import describe_tool
from conjecture_solver.web.subagents import (
    import_subagent_outputs,
    normalize_tasks,
    validate_subagent_handoff,
)
from conjecture_solver.web.workspace import Workspace


def _wait_for(fn, seconds: float = 30.0):
    deadline = time.monotonic() + seconds
    delay = 0.01
    while time.monotonic() < deadline:
        result = fn()
        if result:
            return result
        time.sleep(min(delay, max(0.0, deadline - time.monotonic())))
        delay = min(delay * 2.0, 0.1)
    raise AssertionError("Operation did not finish within its test deadline")


def _python_s_shebang() -> str:
    if " " not in sys.executable and len(sys.executable) < 110:
        return f"#!{sys.executable} -S\n"
    return f"#!{sys.executable}\n"


@contextmanager
def _api_server():
    if importlib.util.find_spec("smolagents") is None:
        pytest.skip("smolagents is not installed")
    requests, responses = [], []

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *_):
            pass

        def do_POST(self):  # noqa: N802
            request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            requests.append(request)
            payload = responses.pop(0)
            body = {
                "id": "test-response",
                "object": "chat.completion",
                "created": 0,
                "model": "deepseek-flash",
                "choices": [{"index": 0, "message": payload, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 5},
            }
            data = json.dumps(body).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/v1", requests, responses
    finally:
        server.shutdown()
        thread.join(timeout=5)
        server.server_close()


def _response(*calls, text=None):
    return {
        "role": "assistant",
        "content": text,
        "reasoning_content": "private-reasoning",
        "tool_calls": [
            {
                "id": identifier,
                "type": "function",
                "function": {"name": name, "arguments": json.dumps(arguments)},
            }
            for identifier, name, arguments in calls
        ],
    }


def test_normalize_tasks_validates_bounds_and_output_paths():
    specs = normalize_tasks(
        {
            "tasks": [
                {
                    "name": "Mesh convergence",
                    "task": "Run two grid resolutions and record L2 error.",
                    "completion_criteria": "Produce convergence.json with both L2 errors.",
                    "outputs": ["convergence.json", "plots/err.txt"],
                    "input_files": ["setup.py"],
                    "timeout_seconds": 120,
                }
            ]
        }
    )
    assert len(specs) == 1
    assert specs[0].outputs == ["convergence.json", "plots/err.txt"]

    with pytest.raises(ValueError, match="between one and four"):
        normalize_tasks({"tasks": []})

    with pytest.raises(ValueError, match="distinct"):
        normalize_tasks(
            {
                "name": "Duplicate output",
                "task": "Write the same file twice.",
                "completion_criteria": "Write result.json.",
                "outputs": ["result.json", "./result.json"],
            }
        )

    with pytest.raises(ValueError, match="relative file path"):
        normalize_tasks(
            {
                "name": "Traversal output",
                "task": "Attempt parent traversal.",
                "completion_criteria": "Must fail validation.",
                "outputs": ["../escape.txt"],
            }
        )


def test_describe_tool_recognizes_subagent_tools():
    info = describe_tool(
        "run_subagents",
        {"tasks": [{"name": "Proof check"}, {"name": "Parameter sweep"}]},
    )
    assert info["label"] == "Running subagents"
    assert "Proof check, Parameter sweep" in info["detail"]

    status_info = describe_tool("subagent_status", {"identifier": "001-subagent-proof"})
    assert status_info["label"] == "Checking subagent"
    assert status_info["detail"] == "001-subagent-proof"


def test_subagent_handoff_validation_and_import(tmp_path: Path, monkeypatch):
    real_popen = subprocess.Popen
    noop_cmd = [shutil.which("true")] if shutil.which("true") else [sys.executable, "-S", "-c", ""]
    monkeypatch.setattr(subprocess, "Popen", lambda cmd, **kw: real_popen(noop_cmd, **kw))
    workspace = Workspace(tmp_path / ".workspace")
    workspace.save_api({"base_url": "http://127.0.0.1:9999/v1"})
    project = workspace.create({"name": "Subagent test"})
    workspace.select_agent(project["id"], {"backend": "builtin", "model": "test-model"})
    project_dir = workspace.directory(project["id"])
    (project_dir / "files/input.txt").write_text("alpha=0.25\n")

    # Launch without waiting and stub the child runner to simulate completion
    launched = workspace.start_subagents(
        project["id"],
        {
            "wait": False,
            "tasks": [
                {
                    "name": "Compute summary",
                    "task": "Read input.txt and produce summary.json.",
                    "completion_criteria": "summary.json exists with alpha.",
                    "outputs": ["summary.json"],
                    "input_files": ["input.txt"],
                    "timeout_seconds": 30,
                }
            ],
        },
    )
    assert len(launched["tasks"]) == 1
    task_id = launched["tasks"][0]["id"]
    root = project_dir / "simulations" / task_id
    request = json.loads((root / "request.json").read_text())
    work = Path(request["work_directory"])
    assert (work / "input.txt").read_text() == "alpha=0.25\n"
    assert (work / "inputs/input.txt").read_text() == "alpha=0.25\n"

    # Write required deliverable and valid HELPER_RESULT.json
    (work / "summary.json").write_text('{"alpha": 0.25, "verified": true}\n')
    put(
        work / "HELPER_RESULT.json",
        {
            "status": "completed",
            "summary": "Computed alpha summary and verified input consistency.",
            "artifacts": ["summary.json"],
            "checks": ["verified alpha == 0.25"],
            "unresolved": [],
        },
    )
    handoff = validate_subagent_handoff(root, request)
    assert handoff["status"] == "completed"
    assert "summary.json" in handoff["artifacts"]
    put(root / "state.json", {"status": "succeeded", "finished_at": request["created_at"] + 1})

    assert workspace.subagent_status(project["id"], task_id, import_files=[])["imported"] == []
    assert not (project_dir / "files/summary.json").exists()

    # A conflict on a later deliverable must not leave an earlier file or receipt behind.
    (work / "other.json").write_text("new")
    (project_dir / "files/other.json").write_text("existing")
    result_path = work / "HELPER_RESULT.json"
    result = json.loads(result_path.read_text())
    result["artifacts"].append("other.json")
    put(result_path, result)
    validate_subagent_handoff(root, request)
    with pytest.raises(ValueError, match="already exists"):
        workspace.subagent_status(project["id"], task_id, import_files=result["artifacts"])
    assert not (project_dir / "files/summary.json").exists()
    assert not list((project_dir / "subagent_imports").glob("*.json"))
    (work / "other.json").write_text("changed after validation")
    with pytest.raises(ValueError, match="changed after handoff"):
        workspace.subagent_status(
            project["id"], task_id, import_files=result["artifacts"], overwrite=True
        )
    assert (project_dir / "files/other.json").read_text() == "existing"
    assert not (project_dir / "files/summary.json").exists()

    def write_receipt_and_poll(path, value):
        put(path, value)
        assert {entry["name"] for entry in workspace.project(project["id"])["files"]} == {
            "input.txt",
            "other.json",
        }

    # Poll while the verified file and its receipt are staged for publication.
    with monkeypatch.context() as patch:
        patch.setattr("conjecture_solver.web.subagents.put", write_receipt_and_poll)
        status = workspace.subagent_status(project["id"], task_id, import_files=["summary.json"])
    assert status["subagent_result"]["status"] == "completed"
    assert len(status["imported"]) == 1
    assert (project_dir / "files/summary.json").is_file()
    assert json.loads((project_dir / "files/summary.json").read_text())["verified"] is True

    # Re-importing without overwrite=True must fail
    with pytest.raises(ValueError, match="already exists"):
        import_subagent_outputs(project_dir, task_id, ["summary.json"], overwrite=False)

    # Tampering with frozen inputs/ copy must be rejected
    (work / "inputs/input.txt").write_text("tampered\n")
    with pytest.raises(ValueError, match="frozen inputs"):
        validate_subagent_handoff(root, request)


def test_two_cli_subagents_run_concurrently_and_import_separately(tmp_path, monkeypatch):
    from conjecture_solver.research_helper_runtime import process_stat

    sleep_bin = shutil.which("sleep")
    descendant_cmd = (
        [sleep_bin, "12"]
        if sleep_bin
        else [sys.executable, "-S", "-c", "import time; time.sleep(12)"]
    )
    binary = tmp_path / "codex"
    binary.write_text(
        _python_s_shebang()
        + "import json, os, subprocess, sys, time\n"
        + "from pathlib import Path\n"
        + "context = json.loads(Path('CONTEXT.json').read_text())\n"
        + f"worker = subprocess.Popen({descendant_cmd!r})\n"
        + "Path('worker.pid').write_text(str(worker.pid))\n"
        + "Path('started').touch()\n"
        + "while not Path(os.environ['SIMJECTURE_TEST_GATE']).exists():\n"
        + "    time.sleep(0.01)\n"
        + "name = context['outputs'][0]\n"
        + "Path(name).write_text(Path('inputs/input.txt').read_text() + context['name'])\n"
        + "Path('HELPER_RESULT.json').write_text(json.dumps(dict(\n"
        + "    status='completed', summary='Verified the selected input and saved its result.',\n"
        + "    artifacts=[name], checks=['input read'], unresolved=[],\n"
        + ")))\n"
        + "print(json.dumps("
        + "{'type':'item.completed','item':{'type':'agent_message','text':'Done.'}}))\n"
        + "print(json.dumps("
        + "{'type':'turn.completed','usage':{'input_tokens':1,'output_tokens':1}}))\n"
    )
    binary.chmod(0o755)
    gate = tmp_path / "release"
    monkeypatch.setenv("SIMJECTURE_TEST_GATE", str(gate))
    monkeypatch.setenv("PATH", str(tmp_path) + os.pathsep + os.environ["PATH"])
    ws = Workspace(tmp_path / ".workspace")
    project = ws.create({"name": "Parallel checks", "agent": {"backend": "codex", "model": "test"}})
    project_id = project["id"]
    project_dir = ws.directory(project_id)
    files = project_dir / "files"
    (files / "input.txt").write_text("read by ")
    (files / "inputs").mkdir()
    (files / "inputs/input.txt").write_text("a different project input")
    specs = [
        dict(
            name=name,
            task="Read the selected input.",
            completion_criteria="Record the name.",
            outputs=[name + ".txt"],
            input_files=["input.txt", "inputs/input.txt"],
            timeout_seconds=30,
        )
        for name in ("Analyst", "Verifier")
    ]
    with pytest.raises(ValueError):
        ws.start_subagents(
            project_id, {"tasks": [specs[0], specs[1] | {"input_files": ["absent"]}]}
        )
    assert not list(project_dir.glob("simulations/*/request.json"))
    assert not list(ws.root.glob("turn-connections/*"))
    jobs = ws.start_subagents(project_id, {"tasks": specs, "wait": False})["tasks"]
    try:
        _wait_for(lambda: all((Path(j["work_directory"]) / "started").exists() for j in jobs))
        for task in ws.subagent_status(project_id)["tasks"]:
            assert task["live"]
            assert (Path(task["work_directory"]) / "inputs/inputs/input.txt").read_text() == (
                "a different project input"
            )
            assert (
                next(f for f in task["files"] if f["name"] == "inputs/input.txt")["role"] == "input"
            )
    finally:
        gate.touch()
    for j in jobs:
        name = j["name"] + ".txt"
        _wait_for(lambda j=j: ws.subagent_status(project_id, j["id"])["status"] == "succeeded")
        pid = int((Path(j["work_directory"]) / "worker.pid").read_text())
        assert process_stat(pid) is None
        assert not (files / name).exists()
        ws.subagent_status(project_id, j["id"], import_files=[name])
        assert (files / name).read_text() == "read by " + j["name"]
    assert not list(ws.root.glob("turn-connections/*"))


def test_sibling_prompts_share_skill_and_handoff_prefix(tmp_path):
    import time

    from conjecture_solver.web.subagents import build_subagent_prompt

    def prompt(name):
        request = dict(
            task=f"Measure {name}.",
            completion_criteria=f"Save {name}.",
            expected_outputs=[name],
            created_at=time.time(),
            timeout_seconds=30,
        )
        return build_subagent_prompt(request, tmp_path / name)

    common = os.path.commonprefix([prompt("grid"), prompt("mass")])
    assert "AVAILABLE SIMJECTURE RESEARCH SKILLS" in common
    assert "HELPER_RESULT.json" in common
    assert '"properties"' in common


def test_chat_dispatches_worker_and_imports_handoff_via_api_tools(tmp_path):
    with _api_server() as (url, requests, replies):
        ws = Workspace(tmp_path / ".workspace")
        ws.save_api({"base_url": url})
        project = ws.create(
            {
                "name": "Chat handoff",
                "agent": {
                    "backend": "builtin",
                    "model": "deepseek-fixture",
                },
            }
        )
        assignment = dict(
            name="Grid",
            task="Write the grid check.",
            outputs=["grid.txt"],
            completion_criteria="Record the grid count.",
            input_files=[],
        )
        handoff = dict(
            status="completed",
            summary="Recorded the grid count in the output.",
            artifacts=["grid.txt"],
            checks=["grid count recorded"],
            unresolved=[],
        )
        replies.extend(
            [
                _response(("dispatch", "run_subagents", {"tasks": [assignment], "wait": True})),
                _response(("file", "write_file", {"path": "grid.txt", "content": "32"})),
                _response(
                    (
                        "handoff",
                        "write_file",
                        {"path": "HELPER_RESULT.json", "content": json.dumps(handoff)},
                    )
                ),
                _response(("done", "final_answer", {"answer": "The grid count is saved."})),
                _response(
                    (
                        "collect",
                        "subagent_status",
                        {"identifier": "001-subagent-grid", "import_files": ["grid.txt"]},
                    )
                ),
                _response(("finish", "final_answer", {"answer": "The grid count is 32."})),
            ]
        )
        ws.send(
            project["id"], {"message": "Ask a helper for the grid count and import its result."}
        )
        try:
            _wait_for(lambda: not ws.project(project["id"])["running"], seconds=40)
            finished = ws.project(project["id"])
            assert finished["messages"][-1]["content"] == "The grid count is 32."
            assert finished["messages"][-1]["links"][0]["subagent"]
            assert (ws.directory(project["id"]) / "files/grid.txt").read_text() == "32"
            assert len(requests) == 6
        finally:
            ws.stop(project["id"])
