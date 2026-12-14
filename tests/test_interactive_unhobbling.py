"""Single-variable ablation tests for interactive harness unhobbling (C1, C2, C3)."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any

import pytest

from conjecture_solver.agent_supervisor import AgentSupervisor
from conjecture_solver.interactive_flags import (
    acp_knowledge_mcp_enabled,
    lean_interactive_enabled,
    stable_add_dir_enabled,
)
from conjecture_solver.session_pool import (
    MCPServerSpec,
    PersistentFallbackError,
    SessionKey,
    TurnResult,
    WorkspaceSessionPool,
)
from conjecture_solver.session_pool.acp_transport import ACPPersistentTransport
from conjecture_solver.supervisor_launch import _build_launch_command
from conjecture_solver.web.activity import describe_tool
from conjecture_solver.web.workspace import Workspace
from conjecture_solver.workspace_external import build_external_bridge, run_external
from conjecture_solver.workspace_sessions import update_session


def _shebang() -> str:
    if " " not in sys.executable and len(sys.executable) < 110:
        return f"#!{sys.executable} -S\n"
    return f"#!{sys.executable}\n"


def test_interactive_feature_flags_default_on_and_toggle_cleanly(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for var in (
        "SIMJECTURE_STABLE_ADD_DIR",
        "SIMJECTURE_ACP_KNOWLEDGE_MCP",
        "SIMJECTURE_LEAN_INTERACTIVE",
    ):
        monkeypatch.delenv(var, raising=False)
    assert stable_add_dir_enabled() is True
    assert acp_knowledge_mcp_enabled() is True
    assert lean_interactive_enabled() is True

    monkeypatch.setenv("SIMJECTURE_STABLE_ADD_DIR", "0")
    assert stable_add_dir_enabled() is False
    assert acp_knowledge_mcp_enabled() is True
    assert lean_interactive_enabled() is True

    monkeypatch.setenv("SIMJECTURE_ACP_KNOWLEDGE_MCP", "false")
    assert acp_knowledge_mcp_enabled() is False
    assert lean_interactive_enabled() is True

    monkeypatch.setenv("SIMJECTURE_LEAN_INTERACTIVE", "off")
    assert lean_interactive_enabled() is False


def test_c1_stable_add_dir_preserves_identical_agy_argv_across_turns(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake_agy = bin_dir / "agy"
    fake_agy.write_text(
        _shebang()
        + "import json, os, sys\n"
        + "from pathlib import Path\n"
        + "log = Path(os.environ['AGY_ARGV_LOG'])\n"
        + "with log.open('a', encoding='utf-8') as f:\n"
        + "    f.write(json.dumps({'cwd': os.getcwd(), 'argv': sys.argv[1:]}) + '\\n')\n"
        + "res = {'conversation_id': 'conv-42', 'response': 'ok'}\n"
        + "print(json.dumps({'event': 'result', 'result': res}))\n",
        encoding="utf-8",
    )
    fake_agy.chmod(0o755)
    monkeypatch.setenv("PATH", str(bin_dir) + os.pathsep + os.environ["PATH"])

    def _run_three_turns(label: str, stable: str) -> list[dict[str, Any]]:
        monkeypatch.setenv("SIMJECTURE_STABLE_ADD_DIR", stable)
        argv_log = tmp_path / f"argv_{label}.jsonl"
        monkeypatch.setenv("AGY_ARGV_LOG", str(argv_log))
        ws = Workspace(tmp_path / f"runs_{label}" / ".workspace")
        proj = ws.create({"name": f"Cache {label}"})
        root = Path(proj["files_directory"])
        cfg = {"backend": "agy", "model": "gemini-4-neon-medium"}
        for idx in range(1, 4):
            turn = root.parent / "turns" / f"100000{idx}"
            turn.mkdir()
            assert run_external(f"Turn {idx}", root, cfg, turn, ws, project=proj["id"]) == "ok"
        return [json.loads(line) for line in argv_log.read_text().splitlines() if line.strip()]

    stable_runs = _run_three_turns("stable", "1")
    assert len(stable_runs) == 3
    stable_add_dirs = [
        [r["argv"][i + 1] for i, tok in enumerate(r["argv"]) if tok == "--add-dir"]
        for r in stable_runs
    ]
    assert len(set(tuple(d) for d in stable_add_dirs)) == 1
    assert stable_add_dirs[0][0].endswith("/turns")
    assert len({r["cwd"] for r in stable_runs}) == 1
    assert "--conversation" not in stable_runs[0]["argv"]
    assert "--conversation" in stable_runs[1]["argv"]
    assert "--conversation" in stable_runs[2]["argv"]

    legacy_runs = _run_three_turns("legacy", "0")
    legacy_add_dirs = [
        [r["argv"][i + 1] for i, tok in enumerate(r["argv"]) if tok == "--add-dir"]
        for r in legacy_runs
    ]
    assert len({tuple(d) for d in legacy_add_dirs}) == 3
    assert all(d[0].endswith("/cli/turn") for d in legacy_add_dirs)


def test_c1_frontier_supervisor_uses_stable_supervisor_dir_when_enabled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    campaign = tmp_path / "campaign"
    campaign.mkdir()
    sup = AgentSupervisor(
        argparse.Namespace(
            campaign=campaign,
            state_dir=campaign / "supervisor",
            backend="agy",
            model="gemini-4-neon-medium",
            judge_model="gemini-4-neon-medium",
            wall_seconds=300,
            turn_seconds=60,
            workflow="frontier",
        )
    )
    t1 = sup.directory / "worker-turn-0001"
    t2 = sup.directory / "worker-turn-0002"
    t1.mkdir(parents=True)
    t2.mkdir(parents=True)
    work = sup.directory / "research"
    work.mkdir(exist_ok=True)

    monkeypatch.setenv("SIMJECTURE_STABLE_ADD_DIR", "1")
    cmd1, _ = _build_launch_command(
        sup, t1, work, "p1", backend="agy", executable="agy", provider_config=None,
        model="m", effort=None, remaining=60.0, judge=False,
    )
    cmd2, _ = _build_launch_command(
        sup, t2, work, "p2", backend="agy", executable="agy", provider_config=None,
        model="m", effort=None, remaining=60.0, judge=False,
    )
    add1 = [cmd1[i + 1] for i, tok in enumerate(cmd1) if tok == "--add-dir"]
    add2 = [cmd2[i + 1] for i, tok in enumerate(cmd2) if tok == "--add-dir"]
    assert add1 == add2 == [str(sup.directory.resolve())]

    monkeypatch.setenv("SIMJECTURE_STABLE_ADD_DIR", "0")
    cmd1_leg, _ = _build_launch_command(
        sup, t1, work, "p1", backend="agy", executable="agy", provider_config=None,
        model="m", effort=None, remaining=60.0, judge=False,
    )
    add1_leg = [cmd1_leg[i + 1] for i, tok in enumerate(cmd1_leg) if tok == "--add-dir"]
    assert add1_leg == [str(t1)]


def test_c2_acp_transport_forwards_mcp_servers_on_new_and_resume(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.test_session_acp_transport import _make_mock_acp, _make_turn_request, _read_trace

    script, trace_file = _make_mock_acp(tmp_path)
    monkeypatch.setenv("MOCK_ACP_TRACE", str(trace_file))
    spec = MCPServerSpec(
        name="simjecture-knowledge",
        command=sys.executable,
        args=("-m", "conjecture_solver.cli", "knowledge", "mcp"),
        env=(("PYTHONPATH", "/tmp/src"),),
    )
    tr_new = ACPPersistentTransport(
        "agy", cwd=tmp_path, executable=str(script), mcp_servers=(spec,)
    )
    try:
        sid = tr_new.warm()
        assert sid == "sess-new-1"
        native: list[str] = []
        res = tr_new.run_turn(
            _make_turn_request(tmp_path, "ping"),
            emit_event_fn=lambda _: None,
            emit_native_line=native.append,
            steering_requested=lambda: False,
            consume_steering=lambda: [],
            stop_requested=lambda: False,
        )
        assert res.cursor == "sess-new-1"
        assert any("session/prompt_result" in line for line in native)
    finally:
        tr_new.close()

    tr_resume = ACPPersistentTransport(
        "agy",
        cwd=tmp_path,
        executable=str(script),
        initial_cursor="sess-existing-9",
        mcp_servers=(spec,),
    )
    try:
        assert tr_resume.warm() == "sess-existing-9"
    finally:
        tr_resume.close()

    records = _read_trace(trace_file)
    new_call = next(r["rx"] for r in records if r.get("rx", {}).get("method") == "session/new")
    resume_call = next(
        r["rx"] for r in records if r.get("rx", {}).get("method") == "session/resume"
    )
    expected_mcp = [spec.to_acp_dict()]
    assert new_call["params"]["mcpServers"] == expected_mcp
    assert resume_call["params"]["mcpServers"] == expected_mcp


def _ensure_fake_agy_on_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake_bin = tmp_path / "_fake_bin"
    fake_bin.mkdir(exist_ok=True)
    fake_agy = fake_bin / "agy"
    if not fake_agy.exists():
        fake_agy.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        fake_agy.chmod(0o755)
    monkeypatch.setenv("PATH", f"{fake_bin}{os.pathsep}{os.environ.get('PATH', '')}")


def test_c2_workspace_wires_knowledge_mcp_and_strips_cli_prefix(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pytest.importorskip("mcp")
    _ensure_fake_agy_on_path(tmp_path, monkeypatch)
    from conjecture_solver.web import workspace as ws_mod
    from tests.test_session_pool_manager import FakeTransport

    ws = Workspace(tmp_path / "runs" / ".workspace")
    conv = ws.create({"name": "KB MCP test", "agent": {"backend": "agy", "model": "m1"}})
    cid = conv["id"]
    pdir = ws.directory(cid)
    docs = pdir / "files" / "docs"
    docs.mkdir(parents=True)
    (docs / "spec.md").write_text("# Spec\nBeta = 1.25\n", encoding="utf-8")
    ws.knowledge.add({"path": str(docs), "name": "docs"})
    if ws.knowledge._thread:
        ws.knowledge._thread.join()
    ws.knowledge.sync(force=True)

    # Toggle ON: SessionKey carries simjecture-knowledge MCP and native_mcp strips CLI fallback.
    monkeypatch.setenv("SIMJECTURE_ACP_KNOWLEDGE_MCP", "1")
    cfg = ws.project_connection(ws.project(cid))
    key, _, _ = ws._session_key_for(cid, ws.project(cid), cfg)
    assert len(key.mcp_servers) == 1
    assert key.mcp_servers[0].name == "simjecture-knowledge"
    assert key.mcp_servers[0].args[-1] == "mcp"
    assert cid in key.mcp_servers[0].args

    ctx_mcp = ws.knowledge.agent_context(cid, native_mcp=True)
    ctx_cli = ws.knowledge.agent_context(cid, native_mcp=False)
    assert "simjecture-knowledge" in ctx_mcp
    assert "CLI prefix:" not in ctx_mcp
    assert "CLI prefix:" in ctx_cli

    # Empty knowledge_sources detaches MCP cleanly.
    conv_empty = ws.create(
        {"name": "No KB", "agent": {"backend": "agy", "model": "m1"}, "knowledge_sources": []}
    )
    key_empty, _, _ = ws._session_key_for(
        conv_empty["id"], ws.project(conv_empty["id"]), cfg
    )
    assert key_empty.mcp_servers == ()

    # Toggle OFF: SessionKey omits MCP servers and direct Workspace.send stays one-shot.
    monkeypatch.setenv("SIMJECTURE_ACP_KNOWLEDGE_MCP", "0")
    key_off, _, _ = ws._session_key_for(cid, ws.project(cid), cfg)
    assert key_off.mcp_servers == ()

    # Verify Workspace.send() on warm ACP uses native_mcp=True and restores CLI on fallback.
    monkeypatch.setenv("SIMJECTURE_ACP_KNOWLEDGE_MCP", "1")
    seen_keys: list[SessionKey] = []
    seen_prompts: list[str] = []

    def _ok_factory(k: SessionKey, _cfg: dict[str, Any], _cur: str | None) -> FakeTransport:
        seen_keys.append(k)
        return FakeTransport(
            k,
            warm_cursor="acp-cur-1",
            turn_fn=lambda _tr, req, **_kw: (
                seen_prompts.append(req.prompt) or TurnResult(answer="done", cursor="acp-cur-1")
            ),
        )

    pool = WorkspaceSessionPool(reaper_interval_seconds=0, transport_factory=_ok_factory)
    ws.enable_session_pool(pool)
    try:
        res = ws.send(cid, {"message": "Find Beta"})
        assert res["persistent"] is True
        for _ in range(200):
            if not ws._is_project_running(pdir):
                break
            import time

            time.sleep(0.01)
        assert seen_keys and seen_keys[0].mcp_servers[0].name == "simjecture-knowledge"
        assert seen_prompts and "CLI prefix:" not in seen_prompts[0]
        assert "simjecture-knowledge" in seen_prompts[0]
    finally:
        ws.close_session_pool()

    # Fallback restores CLI prefix in prompt.txt when ACP raises PersistentFallbackError.
    spawned_prompts: list[str] = []
    ws2 = Workspace(tmp_path / "runs2" / ".workspace")
    conv2 = ws2.create({"name": "Fallback", "agent": {"backend": "agy", "model": "m1"}})
    cid2 = conv2["id"]
    fail_pool = WorkspaceSessionPool(
        reaper_interval_seconds=0,
        transport_factory=lambda *_a: (_ for _ in ()).throw(PersistentFallbackError("no acp")),
    )
    ws2.enable_session_pool(fail_pool)
    orig_spawn = ws_mod.spawn
    monkeypatch.setattr(ws_mod, "ws_spawn_is_default", lambda: True, raising=False)
    monkeypatch.setattr(
        "conjecture_solver.web.workspace_turns.ws_spawn_is_default", lambda: True
    )
    monkeypatch.setattr(
        "conjecture_solver.web.workspace_turns.ws_spawn",
        lambda cmd, _dir, _ev: (
            spawned_prompts.append(Path(cmd[cmd.index("--prompt-file") + 1]).read_text())
            or {"pid": 999999, "completed": True}
        ),
    )
    try:
        ws2.send(cid2, {"message": "Fallback query"})
        assert spawned_prompts and "CLI prefix:" in spawned_prompts[0]
    finally:
        ws_mod.spawn = orig_spawn
        ws2.close_session_pool()

    assert describe_tool(
        "call_mcp_tool",
        {
            "ServerName": "simjecture-knowledge",
            "ToolName": "knowledge_search",
            "Arguments": {"query": "Q0"},
        },
    ) == {"label": "Searching knowledge", "detail": "Q0"}


def test_c3_lean_interactive_strips_turn1_and_turn2_scaffolding_and_toggles_off(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ensure_fake_agy_on_path(tmp_path, monkeypatch)
    from conjecture_solver.web import workspace as ws_mod

    fake_cards = [
        {
            "id": "quantum-espresso",
            "name": "Quantum ESPRESSO",
            "installed": True,
            "registered": True,
            "readiness": "passed",
            "path": "/caps/quantum-espresso-7.4.json",
            "variants": [{"label": "qe-7.4", "runtime": "/rt/qe"}],
        },
        {
            "id": "flash",
            "name": "FLASH",
            "installed": False,
            "registered": False,
            "readiness": "unchecked",
            "path": None,
            "variants": [],
        },
        {
            "id": "cst",
            "name": "CST Studio",
            "installed": False,
            "registered": False,
            "readiness": "unchecked",
            "path": None,
            "variants": [],
        },
    ]

    def _capture(label: str, lean: str) -> tuple[str, str, str, str]:
        monkeypatch.setenv("SIMJECTURE_LEAN_INTERACTIVE", lean)
        monkeypatch.setenv("SIMJECTURE_ACP_KNOWLEDGE_MCP", "0")
        ws = Workspace(tmp_path / f"ws_{label}" / ".workspace")
        monkeypatch.setattr(ws, "catalogue", lambda include_logs=False: list(fake_cards))
        monkeypatch.setattr(ws_mod, "spawn", lambda *_a, **_kw: {"pid": 999999, "completed": True})
        conv = ws.create({"name": f"Lean {label}", "agent": {"backend": "agy", "model": "m1"}})
        cid = conv["id"]
        pdir = ws.directory(cid)
        cfg = ws.project_connection(ws.project(cid))

        ws.send(cid, {"message": "Question one"})
        t1 = sorted((pdir / "turns").iterdir())[0]
        p1 = (t1 / "prompt.txt").read_text()
        b1, b1_h = build_external_bridge(ws, cid, (pdir / "files").resolve(), session={})

        update_session(pdir, cfg, cursor="cur-1", context_hashes={"bridge": b1_h})
        ws.send(cid, {"message": "Question two"})
        t2 = sorted((pdir / "turns").iterdir())[1]
        p2 = (t2 / "prompt.txt").read_text()
        return p1, p2, b1, ws.inventory_context()

    lean_p1, lean_p2, lean_b1, lean_inv = _capture("lean", "1")
    leg_p1, leg_p2, leg_b1, leg_inv = _capture("legacy", "0")

    # Installed-only inventory cuts uninstalled tools and keeps installed QE.
    lean_cards = json.loads(lean_inv)
    leg_cards = json.loads(leg_inv)
    assert [c["id"] for c in lean_cards] == ["quantum-espresso"]
    assert len(leg_cards) == 3

    # Turn 1 scopes skills to installed + general (QE & python-experiment, not flash/cst).
    assert "quantum-espresso/SKILL.md" in lean_p1
    assert "python-experiment/SKILL.md" in lean_p1
    assert "flash-mhd/SKILL.md" not in lean_p1
    assert "cst/SKILL.md" not in lean_p1
    assert "flash-mhd/SKILL.md" in leg_p1
    assert "w.catalogue()" in lean_p1

    # Turn 1 bridge is crisp (~1 KB), drops smoke-test mandate, writes WORKSPACE_TOOLS.md.
    assert len(lean_b1) < 1300
    assert len(leg_b1) > 5000
    assert "including smoke tests" not in lean_b1
    assert "including smoke tests" in leg_b1
    assert "WORKSPACE_TOOLS.md" in lean_b1

    # Turn 2+ drops repeated brainstorm/replication boilerplate and smoke-test rule.
    assert len(lean_p2) < 220
    assert len(leg_p2) > 1200
    assert "When the user wants to brainstorm" not in lean_p2
    assert "When the user wants to brainstorm" in leg_p2
    assert "Numerical attempts belong in managed simulation folders" not in lean_p2
    assert "Numerical attempts belong in managed simulation folders" in leg_p2
