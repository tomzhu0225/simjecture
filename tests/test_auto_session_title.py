"""Tests for fast, zero-extra-roundtrip automatic session/conversation titling."""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path
from typing import Any

import pytest

from conjecture_solver.session_pool import SessionKey, TurnResult, WorkspaceSessionPool
from conjecture_solver.session_title import (
    AUTO_TITLE_PROMPT_INSTRUCTION,
    MAX_AUTO_TITLE_CHARS,
    TITLE_SOURCE_AUTO_AGENT,
    TITLE_SOURCE_AUTO_FALLBACK,
    TITLE_SOURCE_AUTO_PROMPT,
    TITLE_SOURCE_USER,
    extract_and_strip_session_title,
    fallback_title_from_prompt,
    is_auto_title_pending,
    sanitize_session_title,
    should_request_auto_title,
    strip_title_from_stream,
)
from conjecture_solver.web.activity import extract_native_title, native_activity
from conjecture_solver.web.workspace import Workspace, load


def _shebang() -> str:
    if " " not in sys.executable and len(sys.executable) < 110:
        return f"#!{sys.executable} -S\n"
    return f"#!{sys.executable}\n"


def _write_jsonl(path: Path, events: list[dict[str, Any]]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(e) for e in events) + "\n", encoding="utf-8")
    return path


def _ensure_fake_cli(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str = "agy") -> Path:
    bin_dir = tmp_path / "_fake_bin"
    bin_dir.mkdir(exist_ok=True)
    exe = bin_dir / name
    if not exe.exists():
        exe.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        exe.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}")
    return exe


def test_sanitize_session_title_handles_english_cjk_wrappers_and_rejects_garbage() -> None:
    assert sanitize_session_title("WarpX 2D Convergence Study") == "WarpX 2D Convergence Study"
    assert sanitize_session_title("WarpX 二维电子束流收敛性分析") == "WarpX 二维电子束流收敛性分析"
    assert sanitize_session_title('  "**Title: `Lean 4 Poisson Proof`.**"  ') == (
        "Lean 4 Poisson Proof"
    )
    assert sanitize_session_title("标题：《一维泊松方程截断误差》！") == "一维泊松方程截断误差"
    assert sanitize_session_title("「等离子体色散关系推导」。") == "等离子体色散关系推导"
    assert sanitize_session_title("Line 1\nLine 2\tCheck") == "Line 1 Line 2 Check"
    assert sanitize_session_title("## - Resistive MHD Reconnection...") == (
        "Resistive MHD Reconnection"
    )

    # Long valid title is cleanly word-trimmed to <= MAX_AUTO_TITLE_CHARS.
    long_title = (
        "Adaptive Mesh Refinement Convergence Study for Resistive MHD Island Coalescence"
    )
    trimmed = sanitize_session_title(long_title)
    assert trimmed is not None
    assert len(trimmed) <= MAX_AUTO_TITLE_CHARS
    assert trimmed.startswith("Adaptive Mesh Refinement Convergence Study")

    # Empty, control-only, placeholder, punctuation-only, or runaway inputs are rejected.
    for bad in (
        None,
        "",
        "   \n\t ",
        "a",
        "---",
        "...",
        "Short Title",
        "SHORT TITLE",
        "Untitled research",
        "标题",
        "N/A",
        "x" * 170,
    ):
        assert sanitize_session_title(bad) is None


def test_streaming_hides_partial_tags_and_extracts_title_cleanly() -> None:
    full = "<!-- simjecture-title: WarpX 2D 收敛性分析 -->\n\n好的，我们来分析网格收敛性。"
    closing_idx = full.index("-->") + 3
    for i in range(1, len(full) + 1):
        prefix = full[:i]
        title, preview = strip_title_from_stream(prefix)
        assert "<!--" not in preview
        assert "simjecture-title" not in preview
        if i < closing_idx:
            assert title is None
            assert preview == ""
        else:
            assert title == "WarpX 2D 收敛性分析"
    final_title, final_preview = strip_title_from_stream(full)
    assert final_title == "WarpX 2D 收敛性分析"
    assert final_preview == "好的，我们来分析网格收敛性。"

    # Normal text starting with `<` or unrelated HTML comments is NOT swallowed.
    assert strip_title_from_stream("<10% error rate") == (None, "<10% error rate")
    assert strip_title_from_stream("<div>table</div>") == (None, "<div>table</div>")
    assert strip_title_from_stream("<!-- unrelated comment -->\nBody") == (
        None,
        "<!-- unrelated comment -->\nBody",
    )

    # Trailing tag is stripped cleanly when outside fenced code blocks.
    t_title, t_body = extract_and_strip_session_title(
        "Here is the derivation.\n<!-- simjecture-title: Poisson Derivation -->\n"
    )
    assert t_title == "Poisson Derivation"
    assert t_body == "Here is the derivation."

    # Partial trailing tag is also hidden while streaming.
    assert strip_title_from_stream("Here is the derivation.\n<!-- simjecture-ti") == (
        None,
        "Here is the derivation.",
    )

    # Tag inside fenced code blocks is NEVER stripped.
    code_reply = (
        "Example markup:\n```html\n<!-- simjecture-title: Do Not Strip -->\n```\n"
    )
    assert extract_and_strip_session_title(code_reply) == (None, code_reply)

    # Unclosed single-line tag (model forgot `-->` before newline) recovers cleanly.
    u_title, u_body = extract_and_strip_session_title(
        "<!-- simjecture-title: Forgot Close Tag\nActual response starts here."
    )
    assert u_title == "Forgot Close Tag"
    assert u_body == "Actual response starts here."


def test_native_activity_strips_preview_and_extracts_title_across_backends(
    tmp_path: Path,
) -> None:
    # 1. ACP streaming chunks (agy / grok persistent sessions)
    def acp_chunk(text: str) -> dict[str, Any]:
        return {
            "jsonrpc": "2.0",
            "method": "session/update",
            "params": {
                "update": {
                    "sessionUpdate": "agent_message_chunk",
                    "content": {"type": "text", "text": text},
                }
            },
        }

    partial_log = _write_jsonl(
        tmp_path / "acp_partial.jsonl",
        [acp_chunk("<!-- sim"), acp_chunk("jecture-title: Plasma")],
    )
    act_partial, _ = native_activity(partial_log, "t1", True)
    assert act_partial is not None
    assert "preview" not in act_partial
    assert "session_title" not in act_partial

    complete_log = _write_jsonl(
        tmp_path / "acp_done.jsonl",
        [
            acp_chunk("<!-- sim"),
            acp_chunk("jecture-title: Plasma Dispersion -->\n"),
            acp_chunk("The dispersion relation is $\\omega^2 = \\omega_p^2 + 3k^2v_t^2$."),
        ],
    )
    act_live, _ = native_activity(complete_log, "t1", True)
    assert act_live is not None
    assert act_live["session_title"] == "Plasma Dispersion"
    assert (
        act_live["preview"]
        == "The dispersion relation is $\\omega^2 = \\omega_p^2 + 3k^2v_t^2$."
    )
    act_finished, _ = native_activity(complete_log, "t1", False)
    assert act_finished is not None
    assert "preview" not in act_finished
    assert "session_title" not in act_finished

    # 2. Codex RPC multi-block (tag in preamble before tool call, omitted in final block)
    codex_log = _write_jsonl(
        tmp_path / "codex_preamble.jsonl",
        [
            {"method": "item/started", "params": {"item": {"type": "agentMessage", "id": "m1"}}},
            {
                "method": "item/agentMessage/delta",
                "params": {"delta": "<!-- simjecture-title: Codex Grid Check -->\nChecking files."},
            },
            {
                "method": "item/started",
                "params": {
                    "item": {"type": "commandExecution", "id": "c1", "command": "ls"}
                },
            },
            {"method": "item/started", "params": {"item": {"type": "agentMessage", "id": "m2"}}},
            {
                "method": "item/agentMessage/delta",
                "params": {"delta": "Final answer without tag."},
            },
        ],
    )
    codex_act, _ = native_activity(codex_log, "t2", True)
    assert codex_act is not None
    assert codex_act["preview"] == "Final answer without tag."
    assert codex_act["session_title"] == "Codex Grid Check"
    assert extract_native_title(codex_log) == "Codex Grid Check"


def test_long_preview_keeps_its_visible_tail_without_marker_fragments(tmp_path):
    marker = "<!-- simjecture-title: Cold plasma oscillations -->\n"
    for size in (15940, 15980, 15990, 16000, 16005, 16500):
        body = "x" * size
        for kind, events in (
            (
                "delta",
                [
                    {"method": "item/agentMessage/delta", "params": {"delta": part}}
                    for part in (marker[:19], marker[19:] + body)
                ],
            ),
            (
                "complete",
                [
                    {
                        "type": "item.completed",
                        "item": {"type": "agent_message", "text": marker + body},
                    }
                ],
            ),
        ):
            log = _write_jsonl(tmp_path / f"{kind}-{size}.jsonl", events)
            activity, _ = native_activity(log, "t1", True)
            assert activity["session_title"] == "Cold plasma oscillations"
            assert activity["preview"] == body[-16000:]


def test_incomplete_final_title_is_removed_only_outside_example_code():
    broken = "<!-- simjecture-title: Plasma oscillations"
    assert extract_and_strip_session_title(broken) == (None, "")
    assert extract_and_strip_session_title("Result\n" + broken) == (None, "Result")
    for content in ("Example\n```html\n" + broken, "Keep <!-- unrelated", "Example " + broken):
        assert extract_and_strip_session_title(content) == (None, content)


@pytest.mark.parametrize("suffix", [" -->", "", " -->\n  "])
def test_title_only_turn_records_visible_failure(tmp_path, monkeypatch, suffix):
    from tests.test_session_pool_manager import FakeTransport
    from tests.test_workspace import wait_for

    _ensure_fake_cli(tmp_path, monkeypatch, "agy")
    ws = Workspace(tmp_path / ".workspace", runs_root=tmp_path)
    monkeypatch.setattr(ws, "inventory_context", lambda: "Python")
    raw = "<!-- simjecture-title: Plasma oscillations" + suffix

    def factory(key, _config, _cursor):
        return FakeTransport(key, turn_fn=lambda *a, **kw: TurnResult(answer=raw))

    pool = WorkspaceSessionPool(reaper_interval_seconds=0, transport_factory=factory)
    ws.enable_session_pool(pool)
    try:
        pid = ws.create({"agent": {"backend": "agy", "model": "fixture"}})["id"]
        ws.send(pid, {"message": "Calculate the plasma frequency"})
        folder = ws.directory(pid)
        transcript = folder / "CONVERSATION.md"
        wait_for(lambda: transcript.is_file() and "no visible answer" in transcript.read_text(), 4)
        project = ws.project(pid)
        answer = project["messages"][-1]
        assert is_auto_title_pending(project)
        assert answer["status"] == "error" and "no visible answer" in answer["content"]
        assert "simjecture-title" not in transcript.read_text()
        events = next((folder / "turns").glob("*/events.jsonl"))
        assert json.loads(events.read_text().splitlines()[-1])["is_error"] is True
    finally:
        ws.close_session_pool()


def test_workspace_prompt_injection_kv_cache_and_manual_rename_protection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ensure_fake_cli(tmp_path, monkeypatch, "agy")
    from conjecture_solver.web import workspace as ws_mod
    from conjecture_solver.workspace_sessions import update_session

    monkeypatch.setenv("SIMJECTURE_LEAN_INTERACTIVE", "1")
    monkeypatch.setenv("SIMJECTURE_ACP_KNOWLEDGE_MCP", "0")
    ws = Workspace(tmp_path / "runs" / ".workspace")
    monkeypatch.setattr(ws_mod, "spawn", lambda *_a, **_kw: {"pid": 999999, "completed": True})

    # Invalid title_auto raises ValueError.
    with pytest.raises(ValueError, match="title_auto"):
        ws.create({"name": "Bad", "title_auto": "yes"})

    # Explicit name defaults to user-owned (no Turn-1 title prompt injected).
    explicit = ws.create({"name": "My Explicit Study", "agent": {"backend": "agy", "model": "m1"}})
    assert explicit["title_source"] == TITLE_SOURCE_USER
    assert explicit["title_auto"] is False
    assert not is_auto_title_pending(explicit)
    ws.send(explicit["id"], {"message": "First question"})
    t1_exp = sorted((ws.directory(explicit["id"]) / "turns").iterdir())[0]
    assert AUTO_TITLE_PROMPT_INSTRUCTION not in (t1_exp / "prompt.txt").read_text()

    # Quick-start auto-titled conversation gets instruction on Turn 1 ONLY.
    auto = ws.create(
        {
            "name": "Can you help me analyze WarpX 2D electron beam convergence...",
            "title_auto": True,
            "agent": {"backend": "agy", "model": "m1"},
        }
    )
    cid = auto["id"]
    pdir = ws.directory(cid)
    cfg = ws.project_connection(ws.project(cid))
    assert auto["title_source"] == TITLE_SOURCE_AUTO_PROMPT
    assert auto["title_auto"] is True

    ws.send(cid, {"message": "Analyze WarpX 2D electron beam convergence"})
    t1 = sorted((pdir / "turns").iterdir())[0]
    p1 = (t1 / "prompt.txt").read_text()
    assert AUTO_TITLE_PROMPT_INSTRUCTION in p1

    # Simulate live streaming chunk arriving while Turn 1 is still active:
    # project() extracts live title, updates project.json + README.md, strips preview & hides key.
    from conjecture_solver.process_identity import read_process_identity

    live_id = read_process_identity(os.getpid(), run_directory=pdir)
    assert live_id is not None
    (t1 / "process.json").write_text(
        json.dumps(live_id.model_dump(mode="json") | {"persistent": True, "completed": False})
    )
    _write_jsonl(
        t1 / "cli" / "turn" / "response.json",
        [
            {
                "event": "step_update",
                "step_update": {
                    "step_type": "agent_response",
                    "state": "RUNNING",
                    "text_delta": "<!-- simjecture-title: WarpX 2D Beam Convergence -->\nStarting.",
                },
            }
        ],
    )
    snap = ws.project(cid)
    assert snap["name"] == "WarpX 2D Beam Convergence"
    assert snap["title_source"] == TITLE_SOURCE_AUTO_AGENT
    assert snap["title_auto"] is False
    assert snap["messages"][-1]["preview"] == "Starting."
    assert "session_title" not in (snap["messages"][-1].get("activity") or {})
    assert "# WarpX 2D Beam Convergence" in (pdir / "README.md").read_text()
    assert load(pdir / "project.json")["name"] == "WarpX 2D Beam Convergence"

    # Turn 2+ MUST NOT inject title instruction (KV-cache / lean Turn-2 prompt preserved).
    (t1 / "process.json").write_text(json.dumps({"pid": 999999, "completed": True}))
    update_session(pdir, cfg, cursor="cur-1")
    ws.send(cid, {"message": "Second question"})
    t2 = sorted((pdir / "turns").iterdir())[1]
    p2 = (t2 / "prompt.txt").read_text()
    assert AUTO_TITLE_PROMPT_INSTRUCTION not in p2
    assert len(p2) < 220

    # Manual rename protection: renaming mid-turn prevents auto-title overwrite!
    conv_r = ws.create(
        {
            "name": "Initial long prompt",
            "title_auto": True,
            "agent": {"backend": "agy", "model": "m1"},
        }
    )
    rid = conv_r["id"]
    ws.send(rid, {"message": "Derive energy conservation"})
    tr1 = sorted((ws.directory(rid) / "turns").iterdir())[0]
    ws.rename_conversation(rid, "User Chosen Title")
    assert load(ws.directory(rid) / "project.json")["title_source"] == TITLE_SOURCE_USER
    assert ws.apply_auto_title(rid, "Agent Attempted Overwrite") is None
    assert (
        ws.finalize_turn_title(rid, extracted_title="Agent Attempted Overwrite", turn_dir=tr1)
        is None
    )
    assert load(ws.directory(rid) / "project.json")["name"] == "User Chosen Title"


def test_persistent_session_pool_auto_title_fallback_and_turn2_strip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ensure_fake_cli(tmp_path, monkeypatch, "agy")
    from tests.test_session_pool_manager import FakeTransport

    ws = Workspace(tmp_path / "runs" / ".workspace")
    responses = [
        "<!-- simjecture-title: 泊松方程有限差分收敛性 -->\n这里是第一轮完整回答。",
        "<!-- simjecture-title: Should Be Ignored On Turn 2 -->\n这是第二轮回答。",
    ]
    call_idx = 0

    def _factory(key: SessionKey, _cfg: dict[str, Any], _cur: str | None) -> FakeTransport:
        def _turn(_tr: Any, _req: Any, **_kw: Any) -> TurnResult:
            nonlocal call_idx
            reply = responses[call_idx]
            call_idx += 1
            return TurnResult(answer=reply, cursor="acp-sess-1")

        return FakeTransport(key, warm_cursor="acp-sess-1", turn_fn=_turn)

    pool = WorkspaceSessionPool(reaper_interval_seconds=0, transport_factory=_factory)
    ws.enable_session_pool(pool)
    try:
        conv = ws.create(
            {
                "name": "帮我分析一维泊松方程的有限差分截断误差和网格收敛性",
                "title_auto": True,
                "agent": {"backend": "agy", "model": "m1"},
            }
        )
        cid = conv["id"]
        pdir = ws.directory(cid)

        ws.send(cid, {"message": "帮我分析一维泊松方程的有限差分截断误差和网格收敛性"})
        for _ in range(200):
            if not ws._is_project_running(pdir):
                break
            time.sleep(0.01)

        p1 = ws.project(cid)
        assert p1["name"] == "泊松方程有限差分收敛性"
        assert p1["title_source"] == TITLE_SOURCE_AUTO_AGENT
        assert p1["messages"][-1]["content"] == "这里是第一轮完整回答。"
        assert "simjecture-title" not in (pdir / "CONVERSATION.md").read_text()

        # Turn 2: even if model echoes a tag, it is stripped AND never overwrites the Turn-1 title.
        ws.send(cid, {"message": "再检查二阶精度"})
        for _ in range(200):
            if not ws._is_project_running(pdir):
                break
            time.sleep(0.01)

        p2 = ws.project(cid)
        assert p2["name"] == "泊松方程有限差分收敛性"
        assert p2["messages"][-1]["content"] == "这是第二轮回答。"
        assert "simjecture-title" not in (pdir / "CONVERSATION.md").read_text()
    finally:
        ws.close_session_pool()


def test_fallback_when_agent_omits_title_and_error_retry_preserves_pending(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ensure_fake_cli(tmp_path, monkeypatch, "agy")
    from conjecture_solver.web import workspace as ws_mod

    ws = Workspace(tmp_path / "runs" / ".workspace")
    monkeypatch.setattr(ws_mod, "spawn", lambda *_a, **_kw: {"pid": 999999, "completed": True})

    # Unnamed conversation (defaults to auto_prompt) derives fallback title on clean omit.
    conv = ws.create({"agent": {"backend": "agy", "model": "m1"}})
    cid = conv["id"]
    pdir = ws.directory(cid)
    assert conv["name"] == "Untitled research"
    assert conv["title_source"] == TITLE_SOURCE_AUTO_PROMPT

    ws.send(cid, {"message": "Investigate Landau damping dispersion relation in 1D Vlasov"})
    t1 = sorted((pdir / "turns").iterdir())[0]

    # Error turn keeps title_source == auto_prompt so a retry can still generate a title.
    assert ws.finalize_turn_title(cid, extracted_title=None, turn_dir=t1, is_error=True) is None
    assert load(pdir / "project.json")["title_source"] == TITLE_SOURCE_AUTO_PROMPT

    # Clean completion with omitted tag derives fallback and disables Turn-2 prompting.
    applied = ws.finalize_turn_title(cid, extracted_title=None, turn_dir=t1, is_error=False)
    assert applied == fallback_title_from_prompt(
        "Investigate Landau damping dispersion relation in 1D Vlasov"
    )
    assert load(pdir / "project.json")["title_source"] == TITLE_SOURCE_AUTO_FALLBACK
    assert not should_request_auto_title(ws.project(cid), continuing=False)


def test_oneshot_workspace_agent_strips_tag_and_updates_project_title(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake_agy = bin_dir / "agy"
    fake_agy.write_text(
        _shebang()
        + "import json\n"
        + "resp = '<!-- simjecture-title: One-Shot WarpX Setup -->\\nAll checks passed.'\n"
        + "payload = {'event': 'result', 'result': {'conversation_id': 'c1', 'response': resp}}\n"
        + "print(json.dumps(payload))\n",
        encoding="utf-8",
    )
    fake_agy.chmod(0o755)
    monkeypatch.setenv("PATH", str(bin_dir) + os.pathsep + os.environ["PATH"])
    monkeypatch.setenv("SIMJECTURE_PERSISTENT_SESSIONS", "0")

    ws = Workspace(tmp_path / "runs" / ".workspace")
    conv = ws.create(
        {
            "name": "Can you help me verify WarpX installation and run a quick check?",
            "title_auto": True,
            "agent": {"backend": "agy", "model": "gemini-4-neon-medium"},
        }
    )
    cid = conv["id"]
    pdir = ws.directory(cid)
    ws.send(cid, {"message": "Verify WarpX installation and run a quick check."})
    for _ in range(300):
        if not ws._is_project_running(pdir):
            break
        time.sleep(0.02)

    proj = ws.project(cid)
    assert proj["name"] == "One-Shot WarpX Setup"
    assert proj["title_source"] == TITLE_SOURCE_AUTO_AGENT
    assert proj["messages"][-1]["content"] == "All checks passed."
    assert "simjecture-title" not in (pdir / "CONVERSATION.md").read_text()
    events_text = (sorted((pdir / "turns").iterdir())[0] / "events.jsonl").read_text()
    assert "simjecture-title" not in events_text


def test_http_api_auto_title_and_manual_rename_on_loopback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import httpx

    from conjecture_solver.web.application import SimjectureWebApplication
    from conjecture_solver.web.server import create_server

    _ensure_fake_cli(tmp_path, monkeypatch, "agy")
    app = SimjectureWebApplication(runs_root=tmp_path / "runs", allow_mutations=True)
    server = create_server(app, host="127.0.0.1", port=0)
    import threading

    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        base = f"http://127.0.0.1:{server.server_address[1]}"
        with httpx.Client(base_url=base, timeout=10.0) as client:
            boot = client.get("/api/workspace/bootstrap").json()
            headers = {"X-Simjecture-Token": boot["control_token"]}
            created = client.post(
                "/api/workspace/projects",
                headers=headers,
                json={
                    "name": "Long initial user prompt about magnetic reconnection",
                    "title_auto": True,
                    "agent": {"backend": "agy", "model": "m1"},
                },
            )
            assert created.status_code == 200
            cid = created.json()["id"]
            assert created.json()["title_source"] == TITLE_SOURCE_AUTO_PROMPT

            applied = app.workspace.apply_auto_title(cid, "Magnetic Reconnection Analysis")
            assert applied == "Magnetic Reconnection Analysis"
            proj = client.get("/api/workspace/project", params={"id": cid}).json()
            assert proj["name"] == "Magnetic Reconnection Analysis"
            boot2 = client.get("/api/workspace/bootstrap").json()
            assert any(
                row["id"] == cid and row["name"] == "Magnetic Reconnection Analysis"
                for row in boot2["projects"]
            )

            renamed = client.post(
                "/api/workspace/rename-conversation",
                headers=headers,
                json={"project": cid, "name": "Manual Override Title"},
            )
            assert renamed.status_code == 200
            assert renamed.json()["name"] == "Manual Override Title"
            assert renamed.json()["title_source"] == TITLE_SOURCE_USER
    finally:
        server.shutdown()
        thread.join(timeout=5)
        server.server_close()


def test_builtin_stdio_worker_strips_tag_updates_title_and_cleans_history(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace

    from conjecture_solver import workspace_stdio_worker as worker

    ws = Workspace(tmp_path / "runs" / ".workspace")
    conv = ws.create(
        {
            "name": "Help me compute the eigenvalues of a tridiagonal matrix",
            "title_auto": True,
            "agent": {"backend": "builtin", "model": "fixture-model"},
        }
    )
    cid = conv["id"]
    pdir = ws.directory(cid)
    turn_dir = pdir / "turns" / "1001"
    turn_dir.mkdir(parents=True)
    prompt_file = turn_dir / "prompt.txt"
    prompt_file.write_text("Compute eigenvalues", encoding="utf-8")
    events_path = turn_dir / "events.jsonl"

    monkeypatch.setattr(
        worker,
        "_run_warm_agent_turn",
        lambda **_kw: (
            "<!-- simjecture-title: Tridiagonal Matrix Eigenvalues -->\nHere are the eigenvalues.",
            {"input_tokens": 12, "output_tokens": 18},
        ),
    )
    done = worker._execute_turn(
        {
            "turn_id": "t-1",
            "prompt_file": str(prompt_file),
            "turn_dir": str(turn_dir),
            "events_path": str(events_path),
            "dispatch_queued_steering": False,
        },
        state=worker._WorkerRuntimeState(),
        config={"backend": "builtin", "model": "fixture-model"},
        cwd=pdir / "files",
        workspace=ws,
        project=cid,
        project_dir=pdir,
        session_root=pdir,
        llm=SimpleNamespace(),
        native_tools=False,
        session_config={"backend": "builtin", "model": "fixture-model"},
    )
    assert done["ok"] is True
    assert done["answer"] == "Here are the eigenvalues."
    assert "simjecture-title" not in events_path.read_text(encoding="utf-8")
    assert load(pdir / "project.json")["name"] == "Tridiagonal Matrix Eigenvalues"
    assert load(pdir / "project.json")["title_source"] == TITLE_SOURCE_AUTO_AGENT
