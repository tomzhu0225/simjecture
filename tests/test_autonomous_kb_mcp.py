"""Unit & integration tests for ARCH-9 (autonomous study KB MCP + warm ACP)."""

from __future__ import annotations

import argparse
import json
import os
import stat
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from conjecture_solver._study_status.usage import aggregate_study_usage
from conjecture_solver.autonomous_flags import autonomous_kb_mcp_enabled
from conjecture_solver.consolidated_evaluator import (
    ConsolidatedVerdict,
    build_consolidated_packet,
    consolidated_evaluator_prompt,
)
from conjecture_solver.provider_usage import agy_stream_accounting_ex
from conjecture_solver.research_oversight import trace_summary
from conjecture_solver.research_service import ResearchService
from conjecture_solver.research_supervisor import ResearchSupervisor
from conjecture_solver.study_cli import configure_parser
from conjecture_solver.study_contract import persist_study_launch_record, prepare_study_launch
from conjecture_solver.study_knowledge import (
    build_study_knowledge_mcp_spec,
    prepare_study_knowledge,
    study_knowledge_prompt_note,
)
from conjecture_solver.study_launch import NativeStudyRequest, materialize_native
from conjecture_solver.supervisor_acp import close_supervisor_acp_transport
from conjecture_solver.supervisor_io import is_agy_readonly_judge_tool, parse_judge_stream


def _seed_archive(root: Path) -> tuple[Path, Path]:
    dir_a = root / "archive_alpha"
    dir_b = root / "archive_beta"
    dir_a.mkdir(parents=True)
    dir_b.mkdir(parents=True)
    (dir_a / "memo_kerr.md").write_text(
        "# Kerr-Newman Thermal Drift\n\nObserved critical coupling g_crit = 1.41421 in Run 17.\n",
        encoding="utf-8",
    )
    (dir_a / "params.json").write_text(
        json.dumps({"experiment": "run17", "g_crit": 1.41421, "tau_eq": 82.5}),
        encoding="utf-8",
    )
    (dir_b / "notes.md").write_text(
        "# Follow-up Control\n\nDetailed balance residual was 2.3e-9 after symplectic fix.\n",
        encoding="utf-8",
    )
    return dir_a, dir_b


def _make_fake_agy_cli(tmp_path: Path, script_body: str, name: str = "fake-agy") -> Path:
    exe = tmp_path / name
    exe.write_text(f"#!{sys.executable}\n{script_body}\n", encoding="utf-8")
    exe.chmod(exe.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return exe


def test_prepare_study_knowledge_indexes_raw_and_reuses_preindexed(tmp_path: Path) -> None:
    dir_a, dir_b = _seed_archive(tmp_path)
    campaign = tmp_path / "study_1"
    campaign.mkdir()

    meta = prepare_study_knowledge(campaign, [dir_a, dir_b])
    assert meta["enabled"] is True
    assert meta["mode"] == "indexed"
    assert meta["cold_index_seconds"] >= 0.0
    assert meta["document_count"] == 3
    assert meta["chunk_count"] >= 3
    assert len(meta["sources"]) == 2
    assert {s["name"] for s in meta["sources"]} == {"archive_alpha", "archive_beta"}
    assert (Path(meta["runs_root"]) / ".knowledge" / "index.sqlite").is_file()

    # Reuse the pre-indexed store directly via runs_root and via .knowledge dir
    for pre_path in (Path(meta["runs_root"]), Path(meta["runs_root"]) / ".knowledge"):
        reused = prepare_study_knowledge(tmp_path / "study_2", [pre_path])
        assert reused["mode"] == "preindexed"
        assert reused["cold_index_seconds"] == 0.0
        assert reused["document_count"] == 3
        assert reused["runs_root"] == meta["runs_root"]


def test_study_cli_and_native_request_wire_knowledge_and_cold_index_seconds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dir_a, dir_b = _seed_archive(tmp_path)
    fake_agy = _make_fake_agy_cli(tmp_path, "import sys; sys.exit(0)")
    hyp = tmp_path / "hyp.txt"
    inst = tmp_path / "inst.txt"
    hyp.write_text("Test hypothesis grounded in archive.", encoding="utf-8")
    inst.write_text("Investigate the archive and verify g_crit.", encoding="utf-8")
    campaign = tmp_path / "cli_study"

    parser = argparse.ArgumentParser()
    configure_parser(parser)
    args = parser.parse_args(
        [
            "--campaign",
            str(campaign),
            "--hypothesis-file",
            str(hyp),
            "--instructions-file",
            str(inst),
            "--backend",
            "agy",
            "--model",
            "gemini-4-neon-medium",
            "--executable",
            str(fake_agy),
            "--execution-backend",
            "process-cooperative",
            "--capabilities",
            "none",
            "--profile",
            "frontier",
            "--knowledge",
            str(dir_a),
            "--knowledge",
            str(dir_b),
        ]
    )
    prepared = prepare_study_launch(args)
    manifest = json.loads((campaign / "research.json").read_text())
    assert manifest["knowledge"]["enabled"] is True
    assert manifest["knowledge"]["document_count"] == 3
    assert isinstance(manifest["knowledge"]["cold_index_seconds"], float)

    supervisor = ResearchSupervisor(args)
    record = persist_study_launch_record(args, prepared, supervisor)
    assert record["request"]["knowledge_paths"] == [str(dir_a.resolve()), str(dir_b.resolve())]
    assert record["knowledge"]["cold_index_seconds"] == manifest["knowledge"]["cold_index_seconds"]

    # Slim prompt note <= 300 ch and zero CLI shell-out instructions
    note = study_knowledge_prompt_note(manifest)
    assert 0 < len(note) <= 300
    for tool in (
        "knowledge_search",
        "knowledge_outline",
        "knowledge_find_in_doc",
        "knowledge_read",
        "knowledge_status",
    ):
        assert tool in note
    assert "conjecture_solver.cli" not in note
    assert "simjecture knowledge" not in note
    full_prompt = supervisor._full_prompt()
    assert note in full_prompt

    # Toggle OFF via SIMJECTURE_AUTONOMOUS_KB_MCP=0
    monkeypatch.setenv("SIMJECTURE_AUTONOMOUS_KB_MCP", "0")
    assert autonomous_kb_mcp_enabled(manifest) is False
    assert build_study_knowledge_mcp_spec(manifest) is None
    assert study_knowledge_prompt_note(manifest) == ""
    monkeypatch.delenv("SIMJECTURE_AUTONOMOUS_KB_MCP", raising=False)

    # Resume with different knowledge path rejected
    dir_c = tmp_path / "archive_gamma"
    dir_c.mkdir()
    bad_args = parser.parse_args(
        [
            "--campaign",
            str(campaign),
            "--instructions-file",
            str(inst),
            "--backend",
            "agy",
            "--model",
            "gemini-4-neon-medium",
            "--executable",
            str(fake_agy),
            "--execution-backend",
            "process-cooperative",
            "--capabilities",
            "none",
            "--profile",
            "frontier",
            "--knowledge",
            str(dir_c),
        ]
    )
    with pytest.raises(ValueError, match="Knowledge sources"):
        prepare_study_launch(bad_args)

    # NativeStudyRequest + materialize_native forwards --knowledge and indexes
    native_campaign = tmp_path / "native_study"
    plan = materialize_native(
        NativeStudyRequest(
            hypothesis="Archive hypothesis",
            instruction="Check archive",
            campaign_id="native-kb-test",
            output_directory=str(native_campaign),
            execution_backend="process-cooperative",
            capability_directory="none",
            backend="agy",
            model="gemini-4-neon-medium",
            agent_executable=str(fake_agy),
            knowledge_paths=[str(dir_a)],
        )
    )
    assert "--knowledge" in plan.argv
    native_manifest = json.loads((native_campaign / "research.json").read_text())
    assert native_manifest["knowledge"]["document_count"] == 2


_MOCK_ACP_SERVER = """\
import json, os, sys
if len(sys.argv) >= 2 and sys.argv[1] == "--print":
    out = {
        "event": "result",
        "result": {
            "conversation_id": "oneshot-conv-1",
            "status": "SUCCESS",
            "response": "fallback ok",
            "usage": {"input_tokens": 50, "cache_read_tokens": 10, "output_tokens": 12},
        },
    }
    sys.stdout.write(json.dumps(out) + "\\n")
    sys.stdout.flush()
    sys.exit(0)

if os.environ.get("MOCK_ACP_FAIL") == "1":
    sys.stdout.write("not-json-acp-failure\\n")
    sys.stdout.flush()
    sys.exit(1)

turn = 0
pid = os.getpid()
log_file = os.environ.get("MOCK_ACP_LOG")
mode = os.environ.get("MOCK_ACP_JUDGE_MODE", "worker")

def send(obj):
    sys.stdout.write(json.dumps(obj) + "\\n")
    sys.stdout.flush()

for raw in sys.stdin:
    line = raw.strip()
    if not line:
        continue
    msg = json.loads(line)
    req_id = msg.get("id")
    method = msg.get("method")
    params = msg.get("params") or {}
    if method == "initialize":
        send({"jsonrpc": "2.0", "id": req_id, "result": {"protocolVersion": 1}})
    elif method == "session/new":
        if log_file:
            with open(log_file, "a", encoding="utf-8") as fh:
                rec = {"pid": pid, "mcpServers": params.get("mcpServers", [])}
                fh.write(json.dumps(rec) + "\\n")
        send({"jsonrpc": "2.0", "id": req_id, "result": {"sessionId": f"acp-sid-{pid}"}})
    elif method == "session/set_model":
        send({"jsonrpc": "2.0", "id": req_id, "result": {}})
    elif method == "session/prompt":
        turn += 1
        sid = params.get("sessionId")
        def upd(payload):
            send({
                "jsonrpc": "2.0",
                "method": "session/update",
                "params": {"sessionId": sid, "update": payload},
            })
        usage = {
            "inputTokens": 100 * turn,
            "cachedReadTokens": 400 * turn,
            "outputTokens": 30 * turn,
            "thoughtTokens": 10 * turn,
        }
        if mode == "judge_bad":
            upd({
                "sessionUpdate": "tool_call",
                "name": "run_command",
                "kind": "execute",
                "rawInput": {"command": "ls"},
            })
        elif mode == "judge_ok":
            upd({
                "sessionUpdate": "tool_call",
                "name": "mcp_simjecture-knowledge_knowledge_search",
                "kind": "search",
                "rawInput": {"query": "g_crit"},
            })
            verdict = {
                "decision": "approved",
                "original_disposition": "supported",
                "repair_disposition": "not_applicable",
                "scientific_rigor_ok": True,
                "provenance_ok": True,
                "report_ok": True,
                "rationale": "Archive citations and receipts verified via KB MCP.",
                "blocking_issues": [],
                "priority_fixes": [],
            }
            upd({
                "sessionUpdate": "agent_message_chunk",
                "content": {"type": "text", "text": json.dumps(verdict)},
            })
        else:
            upd({
                "sessionUpdate": "tool_call",
                "name": "knowledge_search",
                "kind": "search",
                "rawInput": {"query": "g_crit"},
            })
            upd({
                "sessionUpdate": "usage_update",
                "_meta": {"antigravity": {"turnUsage": usage}},
            })
            upd({
                "sessionUpdate": "agent_message_chunk",
                "content": {"type": "text", "text": f"turn-{turn}-pid-{pid}"},
            })
        send({
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {"stopReason": "end_turn", "usage": usage},
        })
"""


def _make_kb_supervisor(
    tmp_path: Path, fake_agy: Path, archive_dir: Path
) -> tuple[ResearchSupervisor, Path]:
    campaign = tmp_path / "acp_study"
    service = ResearchService.create(
        campaign,
        "Verify g_crit from archive.",
        wall_seconds=600,
        execution_backend="process-cooperative",
    )
    service.freeze_protocol("Check archive via KB MCP.")
    kb_meta = prepare_study_knowledge(campaign, [archive_dir])
    manifest = json.loads((campaign / "research.json").read_text())
    manifest["knowledge"] = kb_meta
    manifest["harness_profile"] = "frontier"
    (campaign / "research.json").write_text(json.dumps(manifest))
    service.manifest = manifest
    inst = tmp_path / "inst.txt"
    inst.write_text("Check archive via KB MCP.", encoding="utf-8")
    args = argparse.Namespace(
        campaign=campaign,
        state_dir=campaign / "supervisor",
        instructions_file=inst,
        backend="agy",
        model="gemini-4-neon-medium",
        judge_model="gemini-4-neon-medium",
        executable=str(fake_agy),
        wall_seconds=600,
        turn_seconds=60,
        director_enabled=False,
        quiet=True,
    )
    return ResearchSupervisor(args), campaign


def test_warm_acp_worker_reuses_process_attaches_kb_mcp_and_accounts_per_turn(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dir_a, _ = _seed_archive(tmp_path)
    fake_agy = _make_fake_agy_cli(tmp_path, _MOCK_ACP_SERVER)
    acp_log = tmp_path / "acp_sessions.jsonl"
    monkeypatch.setenv("MOCK_ACP_LOG", str(acp_log))
    monkeypatch.setenv("MOCK_ACP_JUDGE_MODE", "worker")
    supervisor, campaign = _make_kb_supervisor(tmp_path, fake_agy, dir_a)
    try:
        t1 = supervisor.directory / "turn-00001"
        t2 = supervisor.directory / "turn-00002"
        t1.mkdir()
        t2.mkdir()
        assert supervisor.launch(t1, "Turn 1 prompt") == 0
        t_obj1 = getattr(supervisor, "_acp_worker_transport", None)
        assert t_obj1 is not None
        pid1 = t_obj1.pid
        assert pid1 is not None
        assert supervisor.launch(t2, "Turn 2 prompt") == 0
        t_obj2 = getattr(supervisor, "_acp_worker_transport", None)
        assert t_obj2 is not None
        pid2 = t_obj2.pid
        assert pid1 == pid2  # Warm ACP process reused across turns!

        sessions = [json.loads(line) for line in acp_log.read_text().splitlines() if line.strip()]
        assert len(sessions) == 1
        mcp_names = [s["name"] for s in sessions[0]["mcpServers"]]
        assert "simjecture-knowledge" in mcp_names

        # Exact per-turn ACP usage accounting (zero overwrite, zero double-count)
        cid1, res1, step1, is_acp1 = agy_stream_accounting_ex(t1 / "response.json")
        assert is_acp1 is True and cid1 == f"acp-sid-{pid1}"
        assert res1 is not None and res1 == step1
        assert res1["input_tokens"] == 500 and res1["cached_input_tokens"] == 400
        usage_totals, details, _ = aggregate_study_usage(
            campaign, supervisor.directory, supervisor.state, mode="minimal", status="running"
        )
        # Turn 1 (500 in / 400 cached / 30 out) + Turn 2 (1000 in / 800 cached / 60 out)
        assert usage_totals["input_tokens"] == 1500
        assert usage_totals["cached_input_tokens"] == 1200
        assert usage_totals["output_tokens"] == 90
        assert details["by_role"]["worker"]["uncached_input_tokens"] == 300

        trace: dict[str, Any] = trace_summary(t1 / "response.json")
        assert trace["kinds"]["tool_use"] == 1
        assert f"turn-1-pid-{pid1}" in str(trace["messages"][0])
    finally:
        transport = getattr(supervisor, "_acp_worker_transport", None)
        close_supervisor_acp_transport(supervisor)
        if transport is not None:
            assert not transport.is_alive()


def test_acp_fallback_and_cold_judge_kb_mcp_readonly_enforcement(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dir_a, _ = _seed_archive(tmp_path)
    fake_agy = _make_fake_agy_cli(tmp_path, _MOCK_ACP_SERVER)
    supervisor, campaign = _make_kb_supervisor(tmp_path, fake_agy, dir_a)

    # 1. ACP failure cleanly falls back to one-shot `agy --print`
    monkeypatch.setenv("MOCK_ACP_FAIL", "1")
    fb_dir = supervisor.directory / "turn-fallback"
    fb_dir.mkdir()
    assert supervisor.launch(fb_dir, "Fallback prompt") == 0
    assert supervisor.state["worker_cursor"] == "oneshot-conv-1"
    monkeypatch.delenv("MOCK_ACP_FAIL", raising=False)

    # 2. Cold evaluator over ACP allows read-only KB MCP tools & parses ConsolidatedVerdict
    monkeypatch.setenv("MOCK_ACP_JUDGE_MODE", "judge_ok")
    j_ok = supervisor.directory / "judge-consolidated-ok"
    j_ok.mkdir()
    packet = build_consolidated_packet(supervisor)
    prompt = consolidated_evaluator_prompt(campaign, packet, backend="agy")
    assert "simjecture-knowledge" in prompt
    assert supervisor.launch(j_ok, prompt, judge=True) == 0
    parsed = parse_judge_stream(j_ok / "response.json", "agy", allow_readonly_tools=True)
    verdict = ConsolidatedVerdict.model_validate(parsed)
    assert verdict.decision == "approved"

    # 3. Cold evaluator calling mutating/shell tool is strictly rejected
    monkeypatch.setenv("MOCK_ACP_JUDGE_MODE", "judge_bad")
    j_bad = supervisor.directory / "judge-consolidated-bad"
    j_bad.mkdir()
    assert supervisor.launch(j_bad, prompt, judge=True) == 0
    with pytest.raises(ValueError, match="Independent judge used a tool"):
        parse_judge_stream(j_bad / "response.json", "agy", allow_readonly_tools=True)

    assert is_agy_readonly_judge_tool("knowledge_search") is True
    assert is_agy_readonly_judge_tool("mcp_simjecture-knowledge_knowledge_read") is True
    assert (
        is_agy_readonly_judge_tool(
            "call_mcp_tool",
            title="MCP Tool knowledge_search",
            kind="execute",
            raw_input={"serverName": "simjecture-knowledge", "toolName": "knowledge_search"},
        )
        is True
    )
    assert (
        is_agy_readonly_judge_tool(
            "call_mcp_tool",
            title="MCP Tool run_shell",
            kind="execute",
            raw_input={"serverName": "other", "toolName": "run_shell"},
        )
        is False
    )
    assert is_agy_readonly_judge_tool("run_command") is False
    assert is_agy_readonly_judge_tool("read_file", kind="edit") is False


def test_live_study_knowledge_mcp_stdio_roundtrip(tmp_path: Path) -> None:
    pytest.importorskip("mcp")
    dir_a, dir_b = _seed_archive(tmp_path)
    campaign = tmp_path / "live_mcp_study"
    campaign.mkdir()
    kb_meta = prepare_study_knowledge(campaign, [dir_a, dir_b])
    spec = build_study_knowledge_mcp_spec({"knowledge": kb_meta})
    assert spec is not None

    env = dict(os.environ)
    for k, v in spec.env:
        env[k] = v
    proc = subprocess.Popen(
        [spec.command, *spec.args],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
        text=True,
    )
    try:
        stdin_stream = proc.stdin
        stdout_stream = proc.stdout
        assert stdin_stream is not None and stdout_stream is not None

        def rpc(obj: dict[str, Any]) -> dict[str, Any]:
            stdin_stream.write(json.dumps(obj) + "\n")
            stdin_stream.flush()
            line = stdout_stream.readline()
            assert line, proc.stderr.read() if proc.stderr else "empty mcp stdout"
            return json.loads(line)

        init_resp = rpc(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {},
                    "clientInfo": {"name": "pytest", "version": "1.0"},
                },
            }
        )
        assert "result" in init_resp
        stdin_stream.write(
            json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}) + "\n"
        )
        stdin_stream.flush()

        tools_resp = rpc({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
        tool_names = {t["name"] for t in tools_resp["result"]["tools"]}
        assert tool_names == {
            "knowledge_search",
            "knowledge_read",
            "knowledge_outline",
            "knowledge_find_in_doc",
            "knowledge_status",
        }

        search_resp = rpc(
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {"name": "knowledge_search", "arguments": {"query": "g_crit 1.41421"}},
            }
        )
        payload = json.loads(search_resp["result"]["content"][0]["text"])
        assert payload["results"]
        doc_id = payload["results"][0]["id"]

        read_resp = rpc(
            {
                "jsonrpc": "2.0",
                "id": 4,
                "method": "tools/call",
                "params": {"name": "knowledge_read", "arguments": {"id": doc_id, "chunk": 0}},
            }
        )
        read_payload = json.loads(read_resp["result"]["content"][0]["text"])
        assert "1.41421" in read_payload["text"]
    finally:
        proc.terminate()
        proc.wait(timeout=5)


def test_parallel_pdf_extraction_pool_isolates_errors_and_uses_multi_worker_on_large_batch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pytest.importorskip("pypdf")
    from conjecture_solver import knowledge_indexer as ki
    from tests.test_knowledge import _minimal_pdf

    assert ki._extract_pool_workers(ki.EXTRACT_POOL_MIN_BATCH - 1) == 1
    expected_workers = min(ki.EXTRACT_POOL_MAX_WORKERS, max(1, (os.cpu_count() or 2) // 2))
    assert ki._extract_pool_workers(ki.EXTRACT_POOL_MIN_BATCH) == expected_workers
    assert 1 <= expected_workers <= ki.EXTRACT_POOL_MAX_WORKERS

    archive = tmp_path / "batch_pdfs"
    archive.mkdir()
    for idx in range(17):
        (archive / f"doc_{idx:02d}.pdf").write_bytes(
            _minimal_pdf(f"Kronos simplex batch benchmark document {idx:02d} token_k{idx:02d}")
        )
    (archive / "corrupt_doc.pdf").write_bytes(b"%PDF-1.4\nnot-a-valid-pdf-stream")

    created_workers: list[Any] = []
    closed_workers: list[Any] = []
    batch_worker_counts: list[int] = []
    orig_worker_cls = ki._DocumentExtractWorker
    orig_pool_fn = ki._run_extract_pool

    class TrackedWorker(orig_worker_cls):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, **kwargs)
            created_workers.append(self)

        def close(self) -> None:
            closed_workers.append(self)
            super().close()

    def tracked_pool(pending: list[dict[str, Any]], worker_count: int, **kwargs: Any) -> Any:
        batch_worker_counts.append(worker_count)
        return orig_pool_fn(pending, worker_count, **kwargs)

    monkeypatch.setattr(ki, "_DocumentExtractWorker", TrackedWorker)
    monkeypatch.setattr(ki, "_run_extract_pool", tracked_pool)
    meta = prepare_study_knowledge(tmp_path / "study_par", [archive])
    assert meta["document_count"] == 17
    assert meta["chunk_count"] >= 17
    assert meta["sources"][0]["issues"] == 1
    assert expected_workers in batch_worker_counts
    assert len(closed_workers) == len(created_workers)

