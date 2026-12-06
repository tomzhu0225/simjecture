"""Agent-prepared continuations retain lineage across actual tool-calling chat turns."""

import importlib.util
import json
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import Mock

import pytest

from conjecture_solver.research_continuation import MAX_FILE, InvalidInheritedFiles
from conjecture_solver.research_service import ResearchService, put
from conjecture_solver.web.application import SimjectureWebApplication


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


def _connect(workspace, url):
    workspace.save_settings(
        dict(backend="builtin", base_url=url, model="fixture-model", api_key="test-secret")
    )


@pytest.fixture(scope="module")
def _provider_server():
    """Continuation-specific deterministic OpenAI peer (draft_study -> final_answer)."""
    if importlib.util.find_spec("smolagents") is None:
        pytest.skip("smolagents is not installed")
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_GET(self):  # noqa: N802
            self.respond({"data": [{"id": "fixture-model"}]})

        def do_POST(self):  # noqa: N802
            request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            requests.append(request)
            tools = {t["function"]["name"] for t in request.get("tools", [])}
            messages = request["messages"]
            task_indices = [
                i
                for i, m in enumerate(messages)
                if "CURRENT USER REQUEST:" in json.dumps(m.get("content", ""))
            ]
            current = messages[task_indices[-1] :] if task_indices else messages
            calls = [
                m
                for m in current
                if m.get("role") == "assistant"
                and (m.get("tool_calls") or "Calling tools:" in json.dumps(m))
            ]
            if "connection_check" in tools:
                name, args = "connection_check", {"value": "connected"}
            elif "draft_study" in tools and len(calls) == 0:
                name, args = (
                    "draft_study",
                    dict(
                        question="Euler preserves positivity for every positive time step.",
                        success_criteria="A recorded step with h=2 gives y1=-1 from y0=1.",
                        constraints="Ordinary Python. A negative result is valid.",
                        hours=0.05,
                        completion_policy="answer",
                    ),
                )
            else:
                name, args = (
                    "final_answer",
                    {"answer": "The editable continuation study brief is ready."},
                )
            body = dict(
                id="tool",
                object="chat.completion",
                model="fixture-model",
                choices=[
                    dict(
                        index=0,
                        finish_reason="tool_calls",
                        message=dict(
                            role="assistant",
                            content=None,
                            tool_calls=[
                                dict(
                                    id=f"call-{len(calls)}",
                                    type="function",
                                    function=dict(name=name, arguments=json.dumps(args)),
                                )
                            ],
                        ),
                    )
                ],
                usage=dict(prompt_tokens=10, completion_tokens=10, total_tokens=20),
            )
            self.respond(body)

        def respond(self, value, status=200):
            body = json.dumps(value).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/v1", requests
    finally:
        server.shutdown()
        thread.join(timeout=5)
        server.server_close()


@pytest.fixture
def provider(_provider_server):
    url, requests = _provider_server
    requests.clear()
    try:
        yield url, requests
    finally:
        requests.clear()


def test_agent_prepares_continuation_without_launch_and_preserves_parent(tmp_path, provider):
    app = SimjectureWebApplication(runs_root=tmp_path / "runs", scan_roots=(tmp_path,))
    _connect(app.workspace, provider[0])
    parent = ResearchService.create(tmp_path / "parent", "Investigate energy conversion")
    parent.freeze_protocol("Measure boundary flux independently.")
    (parent.work / "calculation.py").write_text("print(1)\n")
    (parent.work / "reader.py").write_text("print(2)\n")
    parent.manifest["capabilities"] = str(tmp_path / "installed-instruments")
    put(parent.root / "research.json", parent.manifest)
    before = (parent.root / "research.json").read_bytes()
    token = app.registry.register(parent.root)
    result = app.workspace.prepare_continuation(
        {
            "campaign": token,
            "approach": "agent",
            "guidance": "",
            "hours": 3,
            "files": ["calculation.py"],
        },
        app,
    )
    assert result["view"] == "interactive"
    identifier = result["project"]
    try:
        project = _wait_for(
            lambda: (
                (p if not p["running"] else None)
                if (p := app.workspace.project(identifier))
                else None
            )
        )
    finally:
        app.workspace.stop(identifier)
    assert project["brief"]  # Generated by the real draft_study tool, not prepare_continuation.
    assert project["brief"]["capability_directory"] == parent.manifest["capabilities"]
    assert not project["studies"]
    assert project["continuation_draft"]["parent"] == str(parent.root)
    context = json.loads(
        (
            Path(project["files_directory"]) / project["continuation_draft"]["context_file"]
        ).read_text()
    )
    assert context["original_question"] == parent.manifest["hypothesis"]
    assert context["proposed_hours"] == 3
    assert context["selected_files"] == ["calculation.py"]
    assert "Worker notes are unreviewed" in context["authority"]
    # Further conversation preserves the parent context through resumed sessions.
    app.workspace.send(identifier, {"message": "Refine the plan using axial structure."})
    try:
        project = _wait_for(
            lambda: (
                (p if not p["running"] else None)
                if (p := app.workspace.project(identifier))
                else None
            )
        )
    finally:
        app.workspace.stop(identifier)
    assert project["continuation_draft"]["parent"] == str(parent.root)
    prompts = [
        p.read_text() for p in app.workspace.directory(identifier).glob("turns/*/prompt.txt")
    ]
    assert len(prompts) == 2
    assert all("CONTINUATION PREPARATION" in p and str(parent.root) in p for p in prompts)
    # Agent-selected files are constrained to the original parent's research workspace.
    brief = project["brief"] | {"inherited_files": ["calculation.py", "reader.py"]}
    app.workspace.save_brief(identifier, brief)
    assert app.workspace.project(identifier)["continuation_draft"]["files"] == [
        "calculation.py",
        "reader.py",
    ]
    with pytest.raises(ValueError):
        app.workspace.save_brief(identifier, brief | {"inherited_files": ["../private.json"]})
    assert (parent.root / "research.json").read_bytes() == before


def test_direct_draft_can_be_discussed_with_agent(tmp_path, provider):
    app = SimjectureWebApplication(runs_root=tmp_path / "runs", scan_roots=(tmp_path,))
    _connect(app.workspace, provider[0])
    parent = ResearchService.create(tmp_path / "parent", "Q")
    token = app.registry.register(parent.root)
    result = app.workspace.prepare_continuation(
        {"campaign": token, "guidance": "Resolve 3D effects", "hours": 2}, app
    )
    identifier = result["project"]
    app.workspace.prepare(identifier, {"approach": "continuation"})
    try:
        project = _wait_for(
            lambda: (
                (p if not p["running"] else None)
                if (p := app.workspace.project(identifier))
                else None
            )
        )
    finally:
        app.workspace.stop(identifier)
    assert project["brief"] and not project["studies"]
    assert project["continuation_draft"]["guidance"] == "Resolve 3D effects"


def test_native_continuation_keeps_revised_brief_when_an_inherited_file_is_too_large(
    tmp_path, monkeypatch
):
    app = SimjectureWebApplication(runs_root=tmp_path / "runs", scan_roots=(tmp_path,))
    parent = ResearchService.create(tmp_path / "parent", "Investigate the flow")
    (parent.work / "setup.py").write_text("print('baseline')\n")
    (parent.work / "paper.pdf").write_bytes(b"0" * (MAX_FILE + 1))
    campaign = app.registry.register(parent.root)
    prepared = app.workspace.prepare_continuation(
        {"campaign": campaign, "guidance": "Continue the flow study", "files": ["setup.py"]},
        app,
    )
    project_id = prepared["project"]
    new_brief = {
        "question": "Can sustained inflow past two obstacles reproduce the reference?",
        "success_criteria": ["Verify two obstacles and sustained inflow in the executed inputs."],
        "constraints": ["Preserve the reference geometry and boundary conditions."],
        "hours": 1,
        "inherited_files": ["setup.py", "paper.pdf"],
    }
    binary = tmp_path / "codex"
    binary.write_text(
        "#!/bin/sh\n"
        f"cat <<'EOF' > STUDY_BRIEF.json\n{json.dumps(new_brief)}\nEOF\n"
        'printf \'{"type": "item.completed", "item": '
        '{"type": "agent_message", "text": "I drafted the two-obstacle study."}}\\n\'\n'
        'printf \'{"type": "turn.completed", "usage": '
        '{"input_tokens": 1, "output_tokens": 1}}\\n\'\n'
    )
    binary.chmod(0o700)
    monkeypatch.setenv("PATH", str(tmp_path) + os.pathsep + os.environ["PATH"])
    app.workspace.select_agent(project_id, {"backend": "codex", "model": "fixture"})
    app.workspace.send(project_id, {"message": "Revise this brief for two obstacles."})
    try:
        _wait_for(lambda: not app.workspace.project(project_id)["running"])
    finally:
        app.workspace.stop(project_id)
    project = app.workspace.project(project_id)
    assert project["brief"]["question"] == new_brief["question"]
    assert project["brief"]["success_criteria"] == new_brief["success_criteria"][0]
    assert project["continuation_draft"]["files"] == ["setup.py"]
    answer = project["messages"][-1]["content"]
    assert "paper.pdf" in answer and "kept the previous inherited files" in answer
    assert project["messages"][-1]["status"] == "complete"

    monkeypatch.setattr("conjecture_solver.mvp_launch.start_managed_campaign", Mock())
    study = app.workspace.launch(
        project_id, {"request_key": "continuation", "execution_backend": "process-cooperative"}, app
    )
    manifest = json.loads((Path(study["path"]) / "research.json").read_text())
    assert manifest["hypothesis"] == new_brief["question"]
    assert new_brief["success_criteria"][0] in manifest["operator_protocol"]
    assert new_brief["constraints"][0] in manifest["operator_protocol"]
    assert list(manifest["continuation"]["files"]) == ["setup.py"]


def test_native_non_continuation_saves_brief_without_inherited_files(tmp_path, monkeypatch):
    app = SimjectureWebApplication(runs_root=tmp_path / "runs", scan_roots=(tmp_path,))
    project_id = app.workspace.create({"name": "Standalone native brief"})["id"]
    new_brief = {
        "question": "Does inflow amplitude shift vortex shedding frequency?",
        "success_criteria": ["Compare Strouhal numbers at two inflow speeds."],
        "constraints": ["Keep domain geometry fixed."],
        "hours": 1,
        "inherited_files": ["setup.py"],
    }
    binary = tmp_path / "codex"
    binary.write_text(
        "#!/bin/sh\n"
        f"cat <<'EOF' > STUDY_BRIEF.json\n{json.dumps(new_brief)}\nEOF\n"
        'printf \'{"type": "item.completed", "item": '
        '{"type": "agent_message", "text": "Prepared the brief."}}\\n\'\n'
        'printf \'{"type": "turn.completed", "usage": '
        '{"input_tokens": 1, "output_tokens": 1}}\\n\'\n'
    )
    binary.chmod(0o700)
    monkeypatch.setenv("PATH", str(tmp_path) + os.pathsep + os.environ["PATH"])
    app.workspace.select_agent(project_id, {"backend": "codex", "model": "fixture"})
    app.workspace.send(project_id, {"message": "Prepare a study brief."})
    try:
        _wait_for(lambda: not app.workspace.project(project_id)["running"])
    finally:
        app.workspace.stop(project_id)
    project = app.workspace.project(project_id)
    assert project["brief"]["question"] == new_brief["question"]
    answer = project["messages"][-1]["content"]
    assert (
        "without inherited files because this conversation is not continuing a prior study"
        in answer
    )
    assert project["messages"][-1]["status"] == "complete"


def test_draft_study_keeps_revised_brief_when_inherited_files_fail_and_checks_total(
    tmp_path, monkeypatch
):
    import time

    from conjecture_solver.workspace_agent import agent_tools

    app = SimjectureWebApplication(runs_root=tmp_path / "runs", scan_roots=(tmp_path,))
    parent = ResearchService.create(tmp_path / "parent", "Investigate the flow")
    (parent.work / "setup.py").write_text("print('baseline')\n")
    (parent.work / "a.dat").write_bytes(b"a" * 600)
    (parent.work / "b.dat").write_bytes(b"b" * 600)
    (parent.work / "paper.pdf").write_bytes(b"0" * (MAX_FILE + 1))
    campaign = app.registry.register(parent.root)
    prepared = app.workspace.prepare_continuation(
        {"campaign": campaign, "guidance": "Continue the flow study", "files": ["setup.py"]},
        app,
    )
    project_id = prepared["project"]
    monkeypatch.setattr("conjecture_solver.research_continuation.MAX_TOTAL", 1024)
    with pytest.raises(InvalidInheritedFiles, match="16 MiB"):
        app.workspace.save_brief(
            project_id,
            {
                "question": "Total limit check",
                "success_criteria": "Compare total size.",
                "constraints": "Keep baseline.",
                "hours": 1,
                "inherited_files": ["a.dat", "b.dat"],
            },
        )
    assert app.workspace.project(project_id)["continuation_draft"]["files"] == ["setup.py"]

    tools = {
        t.name: t
        for t in agent_tools(
            Path(app.workspace.project(project_id)["files_directory"]),
            time.time() + 60,
            project=project_id,
            workspace=app.workspace,
        )
    }
    output = tools["draft_study"](
        question="Does sustained inflow past two obstacles reproduce the reference?",
        success_criteria="Verify two obstacles in executed inputs.",
        constraints="Preserve reference geometry.",
        inherited_files=["setup.py", "paper.pdf"],
    )
    assert "paper.pdf" in output and "kept the previous inherited files" in output
    project = app.workspace.project(project_id)
    assert project["brief"]["question"].startswith("Does sustained inflow")
    assert project["continuation_draft"]["files"] == ["setup.py"]


def test_missing_model_keeps_recoverable_chat_preparation(tmp_path, monkeypatch):
    app = SimjectureWebApplication(runs_root=tmp_path / "runs", scan_roots=(tmp_path,))
    monkeypatch.setattr(
        app.workspace,
        "project_connection",
        lambda _: (_ for _ in ()).throw(ValueError("Choose a model")),
    )
    parent = ResearchService.create(tmp_path / "parent", "Q")
    result = app.workspace.prepare_continuation(
        {"campaign": app.registry.register(parent.root), "approach": "agent"}, app
    )
    assert result["view"] == "interactive"
    assert result["preparation_error"]
    project = app.workspace.project(result["project"])
    assert project["continuation_draft"] and not project["brief"] and not project["running"]
