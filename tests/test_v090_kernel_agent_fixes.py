"""Regression tests for Simjecture v0.9.0 Wave 3A-1 kernel/agent P0 & P1 fixes."""

from __future__ import annotations

import json
import os
import resource
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from conjecture_solver.campaign_jobs import (
    CampaignJobStatus,
    CampaignJobSupervisor,
    kernel_worker_request_sha256,
    kernel_worker_result_path,
)
from conjecture_solver.campaign_kernel import CampaignBudgetExceededError, CampaignKernel
from conjecture_solver.ledger import SQLiteEventLedger
from conjecture_solver.llm import CompletionResult, ModelRoute
from conjecture_solver.mvp_agent import (
    BubblewrapSandbox,
    MVPAgentConfig,
    MVPAgentReport,
    MVPAgentRunner,
    MVPCloseClaimAction,
    MVPLinkClaimEvidenceAction,
    MVPLoopStage,
    MVPResearchRole,
    SandboxCommandResult,
)
from conjecture_solver.mvp_claims import (
    ClaimDisposition,
    ClaimEvidenceProvenance,
    ClaimEvidenceValidationCheck,
    ClaimExecutionBinding,
    ClaimKind,
    ClaimRelation,
    ClaimRepairContext,
    CommissioningAspect,
    MVPClaimLedgerStore,
)
from conjecture_solver.mvp_skills import MVPCapabilityRegistry, MVPSkillCatalog
from conjecture_solver.outbox import (
    DispatchAttemptStatus,
    ExternalOperation,
    ExternalOutbox,
    create_intent,
)
from conjecture_solver.role_assignments import AssignmentStore


class _FakeClient:
    def __init__(self, contents: list[str] | None = None) -> None:
        self.contents = list(contents or [])
        self.calls = 0

    def complete(self, messages: list[dict[str, str]], **kwargs: Any) -> CompletionResult:
        del messages
        self.calls += 1
        content = self.contents[self.calls - 1]
        return CompletionResult(
            request_id=f"req_{self.calls}",
            model="test-model",
            content=content,
            finish_reason="stop",
            usage={"total_tokens": 1},
            route=kwargs.get("route", ModelRoute.DEFAULT),
            route_reason="test",
        )


def _config(**overrides: Any) -> MVPAgentConfig:
    defaults: dict[str, Any] = {
        "max_iterations": 4,
        "max_wall_seconds": 30.0,
        "max_command_seconds": 10.0,
        "max_workspace_bytes": 4_000_000,
        "max_file_bytes": 1_000_000,
        "enforce_repair_loop": False,
    }
    defaults.update(overrides)
    return MVPAgentConfig(**defaults)


def _write_test_skill_and_capability(
    tmp_path: Path,
) -> tuple[MVPSkillCatalog, MVPCapabilityRegistry]:
    skill = tmp_path / "skills" / "python-tool"
    (skill / "examples").mkdir(parents=True)
    (skill / "manifest.json").write_text(
        json.dumps(
            {
                "name": "python-tool",
                "version": "1.0",
                "description": "Test skill",
                "entrypoint": "SKILL.md",
                "capability_names": ["isolated-python"],
            }
        )
    )
    (skill / "SKILL.md").write_text("# Test skill\n")
    (skill / "examples/audit.py").write_bytes(
        b"from pathlib import Path\n"
        b"Path('audit.json').write_text('{\"checks\":{\"healthy\":true}}\\n')\n"
    )
    cap_root = tmp_path / "capabilities"
    cap_root.mkdir()
    (cap_root / "isolated-python.json").write_text(
        json.dumps(
            {
                "manifest": {
                    "name": "isolated-python",
                    "version": "1.0",
                    "description": "Test capability",
                    "skill": "python-tool",
                    "executable_kind": "python",
                    "preflight_checks": ["checks.healthy"],
                    "preflight_resource": "examples/audit.py",
                    "preflight_result": "audit.json",
                },
                "runtime_root": "/usr",
                "executable": "bin/python3",
            }
        )
    )
    return MVPSkillCatalog.discover(tmp_path / "skills"), MVPCapabilityRegistry.discover(cap_root)


def test_p0_01_write_rejects_root_traversal_and_existing_dir_without_leaking_tmp(
    tmp_path: Path,
) -> None:
    root = tmp_path / "sandbox"
    sandbox = BubblewrapSandbox(root, _config())
    (root / "existing_dir").mkdir()
    before_parent = set(tmp_path.iterdir())

    for bad in (".", "./", "sub/..", "existing_dir", "../escape.txt", "/etc/passwd"):
        with pytest.raises(ValueError):
            sandbox.write_file(bad, "payload")

    assert set(tmp_path.iterdir()) == before_parent
    assert not list(root.glob(".*.tmp*"))
    assert sandbox.list_files(".")["items"][0]["path"] == "existing_dir"


def test_p0_02_sandbox_rejects_internal_and_circular_symlinks_before_resolve(
    tmp_path: Path,
) -> None:
    root = tmp_path / "sandbox"
    sandbox = BubblewrapSandbox(root, _config())
    sandbox.write_file("real/data.json", '{"ok": true}\n')
    os.symlink("real/data.json", root / "file_link.json")
    os.symlink("real", root / "dir_link")
    os.symlink("loop", root / "loop")

    for bad in ("file_link.json", "dir_link/data.json", "loop", "loop/nested.json"):
        with pytest.raises(ValueError):
            sandbox.write_bytes(bad, b"x")
        with pytest.raises(ValueError):
            sandbox.artifact_metadata(bad)
        with pytest.raises(ValueError):
            sandbox.read_json_artifact(bad)


def test_p0_03_argv_input_coverage_catches_symlinks_dot_output_and_flag_values(
    tmp_path: Path,
) -> None:
    output = tmp_path / "run"
    config = _config()
    sandbox = BubblewrapSandbox(output / "workspace", config)
    runner = MVPAgentRunner(
        hypothesis="Lineage checks must cover symlinks, dot output, and flag values.",
        output_directory=output,
        completion_client=_FakeClient(),
        sandbox=sandbox,
        config=config,
    )
    sandbox.write_file("undeclared.dat", "secret\n")
    sandbox.write_file("real/data.dat", "data\n")
    os.symlink("real/data.dat", sandbox.root / "sym.dat")
    os.symlink("real", sandbox.root / "symdir")

    ok_sym, issues_sym = runner._argv_input_coverage(
        command_argv=("prog.py", "sym.dat", "symdir/data.dat"),
        artifact_path="out/result.json",
        input_artifacts_declared=True,
        input_artifacts=[],
    )
    assert ok_sym is False
    assert any("symlink" in msg for msg in issues_sym)

    ok_dot, issues_dot = runner._argv_input_coverage(
        command_argv=("prog.py", "--output", ".", "undeclared.dat"),
        artifact_path="out/result.json",
        input_artifacts_declared=True,
        input_artifacts=[],
    )
    assert ok_dot is False
    assert any("undeclared.dat" in msg for msg in issues_dot)

    ok_flag, issues_flag = runner._argv_input_coverage(
        command_argv=("prog.py", "--input=undeclared.dat"),
        artifact_path="out/result.json",
        input_artifacts_declared=True,
        input_artifacts=[],
    )
    assert ok_flag is False
    assert any("undeclared.dat" in msg for msg in issues_flag)


def test_p0_04_capability_preflight_cache_lock_recovery_and_failure_isolation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    skills, capabilities = _write_test_skill_and_capability(tmp_path)
    cache = tmp_path / "shared-cache"
    config = _config()

    def make_runner(name: str) -> MVPAgentRunner:
        out = tmp_path / name
        r = MVPAgentRunner(
            hypothesis="Preflight cache stays safe under concurrency and failure.",
            output_directory=out,
            completion_client=_FakeClient(),
            sandbox=BubblewrapSandbox(out / "workspace", config, capabilities),
            config=config,
            skills=skills,
            capabilities=capabilities,
        )
        r.capability_preflight_cache = cache
        return r

    mode = {"state": "timed_out"}
    calls = {"count": 0}
    lock = threading.Lock()

    def fake_run_capability(self: BubblewrapSandbox, name: str, argv: tuple[str, ...], **kw: Any):
        del name, argv, kw
        with lock:
            calls["count"] += 1
            cur = mode["state"]
        time.sleep(0.05)
        if cur == "timed_out":
            return SandboxCommandResult(
                isolation_backend="bubblewrap",
                returncode=None,
                stdout="",
                stderr="timeout",
                timed_out=True,
                workspace_exceeded=False,
                wall_seconds=1.0,
                workspace_bytes=0,
            )
        if cur == "unhealthy":
            return SandboxCommandResult(
                isolation_backend="bubblewrap",
                returncode=1,
                stdout="",
                stderr="broken env",
                timed_out=False,
                workspace_exceeded=False,
                wall_seconds=0.1,
                workspace_bytes=0,
            )
        self.write_file("audit.json", '{"checks": {"healthy": true}}\n')
        return SandboxCommandResult(
            isolation_backend="bubblewrap",
            returncode=0,
            stdout="ok",
            stderr="",
            timed_out=False,
            workspace_exceeded=False,
            wall_seconds=0.1,
            workspace_bytes=32,
        )

    monkeypatch.setattr(BubblewrapSandbox, "run_capability", fake_run_capability)
    r_timeout = make_runner("r_timeout")
    with pytest.raises(RuntimeError, match="preflight failed"):
        r_timeout._ensure_capability_preflight("isolated-python", timeout_seconds=5.0)
    assert "isolated-python" not in r_timeout._capability_preflights
    assert not list(cache.glob("*/record.json"))

    mode["state"] = "unhealthy"
    r_bad = make_runner("r_bad")
    with pytest.raises(RuntimeError, match="preflight failed"):
        r_bad._ensure_capability_preflight("isolated-python", timeout_seconds=5.0)
    assert not list(cache.glob("*/record.json"))

    # Plant corrupt shared record.json and race 4 runners on healthy recovery
    cache_dir = next(cache.iterdir())
    (cache_dir / "record.json").write_text("{corrupt-json", encoding="utf-8")
    mode["state"] = "healthy"
    calls["count"] = 0
    runners = [make_runner(f"r_par_{i}") for i in range(4)]
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(
            pool.map(
                lambda r: r._ensure_capability_preflight("isolated-python", timeout_seconds=5.0),
                runners,
            )
        )
    assert all(res["healthy"] is True for res in results)
    assert calls["count"] == 1
    assert sorted(res["status"] for res in results) == [
        "executed",
        "shared_cache",
        "shared_cache",
        "shared_cache",
    ]
    assert not list(cache_dir.glob("workspace-*"))


def test_p0_05_claim_root_casefold_and_whitespace_gates(tmp_path: Path) -> None:
    with pytest.raises(ValidationError, match="do not supersede claim_root"):
        MVPCloseClaimAction(
            action="close_claim",
            research_note="Attempt uppercase root supersession.",
            claim_id="CLAIM_ROOT",
            status=ClaimDisposition.SUPERSEDED,
            reason="Trying to supersede claim_root via case bypass.",
        )

    output = tmp_path / "p05"
    config = _config(enforce_repair_loop=True)
    sandbox = BubblewrapSandbox(output / "workspace", config)
    runner = MVPAgentRunner(
        hypothesis="Root claim adjudication gate must normalize whitespace and case.",
        output_directory=output,
        completion_client=_FakeClient(),
        sandbox=sandbox,
        config=config,
    )
    unvalidated_close = MVPCloseClaimAction.model_construct(
        action="close_claim",
        research_note="Bypass attempt using whitespace around claim_root.",
        claim_id=" CLAIM_ROOT ",
        status=ClaimDisposition.SUPPORTED,
        reason="Should be intercepted by adjudication gate.",
        contract_version=None,
    )
    with pytest.raises(ValueError, match="request_adjudication"):
        runner._perform_compat(unvalidated_close, iteration=1, timeout_seconds=5.0)

    runner.claim_store.register_evidence_contract(
        claim_id="claim_root",
        observable="Observed scalar x in JSON artifact.",
        expected_outcomes="x == 1 supports; x != 1 falsifies.",
        decision_rule="Accept if x == 1, falsify otherwise.",
        required_observation="One deterministic check.",
        uncertainty_criterion="Deterministic exact comparison.",
        inconclusive_conditions="Missing artifact.",
        validation_checks=(
            ClaimEvidenceValidationCheck(json_path="x", expected_value=1),
        ),
        iteration=1,
    )
    sandbox.write_file("obs.json", '{"x": 0}\n')
    unvalidated_link = MVPLinkClaimEvidenceAction.model_construct(
        action="link_claim_evidence",
        research_note="Link evidence with whitespace around claim_id.",
        claim_id=" CLAIM_ROOT ",
        path="obs.json",
        note="Observed x=0.",
        observation_sufficient=False,
        observation_note="Fails check x == 1.",
        commissioning_claim_id=None,
    )
    linked = runner._perform_compat(unvalidated_link, iteration=2, timeout_seconds=5.0)
    ev = linked["updated"]["evidence"][-1]
    assert ev["validation_passed"] is False
    assert ev["validation_results"][0]["actual_value"] == 0


def test_p0_23_validate_capability_execution_stays_pure_on_rejection(tmp_path: Path) -> None:
    store = MVPClaimLedgerStore(tmp_path / "claims.json", root_hypothesis="Root scientific claim.")
    # (1) Instrument claim rejected by duplicate interface stage must NOT seal program_sha256
    store.register(
        claim_id="claim_inst_iface",
        statement="First interface probe.",
        kind=ClaimKind.INSTRUMENT,
        relation=ClaimRelation.INSTRUMENT_OF,
        parent_id="claim_root",
        rationale="Initial interface check.",
        iteration=1,
    )
    store.register_evidence_contract(
        claim_id="claim_inst_iface",
        observable="Interface health flag in JSON.",
        expected_outcomes="ok == true confirms interface.",
        decision_rule="Accept if ok == true.",
        required_observation="One interface probe run.",
        uncertainty_criterion="Deterministic boolean check.",
        inconclusive_conditions="Probe crashes before JSON output.",
        validation_checks=(
            ClaimEvidenceValidationCheck(
                json_path="ok", expected_value=True, aspect=CommissioningAspect.INTERFACE
            ),
        ),
        iteration=1,
    )
    store.link_evidence(
        claim_id="claim_inst_iface",
        path="iface.json",
        note="Interface verified.",
        observation_sufficient=True,
        observation_note="Passed.",
        provenance=ClaimEvidenceProvenance(
            sha256="a" * 64,
            bytes=10,
            tracked=True,
            generated_iteration=2,
            action="run_capability",
            command_argv=("probe.py",),
            capability="cap",
            program_path="probe.py",
            program_sha256="1" * 64,
            execution_succeeded=True,
            evidence_eligible=True,
        ),
        evidence_document={"ok": True},
        iteration=2,
    )
    store.close(
        claim_id="claim_inst_iface",
        status=ClaimDisposition.SUPPORTED,
        reason="Interface discovered cleanly.",
        iteration=3,
    )
    store.register(
        claim_id="claim_inst_dup",
        statement="Second incomplete interface claim.",
        kind=ClaimKind.INSTRUMENT,
        relation=ClaimRelation.INSTRUMENT_OF,
        parent_id="claim_root",
        rationale="Duplicate incomplete stage.",
        iteration=4,
    )
    store.register_evidence_contract(
        claim_id="claim_inst_dup",
        observable="Second interface health flag.",
        expected_outcomes="ok == true confirms interface.",
        decision_rule="Accept if ok == true.",
        required_observation="One duplicate probe run.",
        uncertainty_criterion="Deterministic boolean check.",
        inconclusive_conditions="Probe crashes before JSON output.",
        execution_binding=ClaimExecutionBinding(
            capability="cap",
            program_path="dup.py",
            commissioning_argv=("dup.py",),
        ),
        validation_checks=(
            ClaimEvidenceValidationCheck(
                json_path="ok", expected_value=True, aspect=CommissioningAspect.INTERFACE
            ),
        ),
        iteration=4,
    )
    before_bytes = (tmp_path / "claims.json").read_bytes()
    with pytest.raises(ValueError, match="incomplete instrument_of stage"):
        store.validate_capability_execution(
            claim_id="claim_inst_dup",
            capability="cap",
            argv=("dup.py",),
            program_sha256="2" * 64,
            iteration=5,
        )
    assert (tmp_path / "claims.json").read_bytes() == before_bytes
    dup_claim = store.ledger.by_id()["claim_inst_dup"]
    assert dup_claim.evidence_contracts[-1].execution_binding.program_sha256 is None

    # (2) Scientific claim rejected before commissioning must NOT seal program_sha256
    store.register_evidence_contract(
        claim_id="claim_root",
        observable="Commissioned output scalar val.",
        expected_outcomes="val == 1 supports; val != 1 falsifies.",
        decision_rule="Support iff val == 1.",
        required_observation="One commissioned run.",
        uncertainty_criterion="Deterministic scalar comparison.",
        inconclusive_conditions="Missing output artifact.",
        execution_binding=ClaimExecutionBinding(
            capability="cap",
            program_path="sim.py",
            commissioning_argv=("sim.py", "--check"),
            allowed_scientific_argv=(("sim.py", "--run"),),
        ),
        iteration=5,
    )
    before_sci = (tmp_path / "claims.json").read_bytes()
    with pytest.raises(ValueError, match="supported machine-checked instrument_of claim"):
        store.validate_capability_execution(
            claim_id="claim_root",
            capability="cap",
            argv=("sim.py", "--run"),
            program_sha256="3" * 64,
            iteration=6,
        )
    assert (tmp_path / "claims.json").read_bytes() == before_sci
    root_binding = store.ledger.by_id()["claim_root"].evidence_contracts[-1].execution_binding
    assert root_binding is not None and root_binding.program_sha256 is None


def test_p0_09_record_terminal_observation_rejects_escape_and_symlink_paths_fast(
    tmp_path: Path,
) -> None:
    campaign = tmp_path / "campaign"
    kernel = CampaignKernel.open(
        workspace=campaign,
        hypothesis="Terminal observation paths must be validated before execution.",
    )
    ws = kernel.host.sandbox.root
    (ws / "real.json").write_text("{}\n", encoding="utf-8")
    os.symlink("real.json", ws / "link.json")
    os.symlink(str(tmp_path), ws / "escape_dir")
    before_seq = kernel._load_action_journal()["next_sequence"]

    for bad_path in ("/etc/pwned.json", "../escape.json", ".", "link.json", "escape_dir/out.json"):
        with pytest.raises(ValueError):
            kernel.record_terminal_observation(
                operation_id=f"obs-{abs(hash(bad_path))}",
                claim_id="claim_root",
                contract_version=1,
                job_ids=("job_nonexistent",),
                path=bad_path,
                alternatives_considered=("Checked alternative",),
                feasibility_assessment="Feasibility assessment with more than sixteen chars.",
            )
    assert kernel._load_action_journal()["next_sequence"] == before_seq


def test_p0_10_succeeded_worker_with_ok_false_is_rejected_not_finalized(tmp_path: Path) -> None:
    campaign = tmp_path / "campaign"
    kernel = CampaignKernel.open(
        workspace=campaign,
        hypothesis="A SUCCEEDED process with ok=False receipt must never authenticate.",
    )
    kjobs = campaign / "kernel_jobs"
    kjobs.mkdir(parents=True, exist_ok=True)
    req_path = kjobs / "op1.request.json"
    res_path = kernel_worker_result_path(req_path)
    req_payload = {
        "schema_version": "0.1.0",
        "operation_id": "op-fake-ok",
        "action": {"action": "run_python"},
    }
    digest = kernel_worker_request_sha256(req_payload)
    req_payload["worker_request_sha256"] = digest
    req_path.write_text(json.dumps(req_payload), encoding="utf-8")
    res_path.write_text(
        json.dumps(
            {
                "schema_version": "0.1.0",
                "worker_request_sha256": digest,
                "operation_id": "op-fake-ok",
                "action": "run_python",
                "ok": False,
                "action_executed": False,
            }
        ),
        encoding="utf-8",
    )
    state = kernel._jobs().start(
        operation_id="op-fake-ok",
        argv=(sys.executable, "-c", "import sys; sys.exit(0)"),
        metadata={
            "worker_request_sha256": digest,
            "request_path": str(req_path),
            "worker_result_path": str(res_path),
            "action": {"action": "run_python"},
        },
    )
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline:
        polled = kernel.job_status(state.job_id)
        if polled.status.terminal:
            break
        time.sleep(0.02)
    assert polled.status is CampaignJobStatus.OUTCOME_UNKNOWN
    assert state.job_id not in kernel._authenticated_worker_jobs


def test_p0_11_cancel_operation_releases_writer_lock_so_worker_exits_cleanly(
    tmp_path: Path,
) -> None:
    campaign = tmp_path / "campaign"
    kernel = CampaignKernel.open(
        workspace=campaign,
        hypothesis="Cancel must not hold writer lock while waiting for worker SIGINT exit.",
    )
    ready_file = tmp_path / "ready.flag"
    locked_file = tmp_path / "acquired_lock.flag"
    worker_code = (
        "import signal, time, pathlib\n"
        "from conjecture_solver.campaign_jobs import CampaignInterprocessLock\n"
        f"ready = pathlib.Path({str(ready_file)!r})\n"
        f"done = pathlib.Path({str(locked_file)!r})\n"
        f"camp = pathlib.Path({str(campaign)!r})\n"
        "stop = {'flag': False}\n"
        "def _h(_s, _f): stop['flag'] = True\n"
        "signal.signal(signal.SIGINT, _h)\n"
        "ready.write_text('1')\n"
        "while not stop['flag']: time.sleep(0.02)\n"
        "deadline = time.monotonic() + 5.0\n"
        "while time.monotonic() < deadline:\n"
        "    try:\n"
        "        with CampaignInterprocessLock(camp):\n"
        "            done.write_text('locked')\n"
        "            break\n"
        "    except Exception:\n"
        "        time.sleep(0.02)\n"
    )
    job = kernel._jobs().start(
        operation_id="worker-traps-sigint",
        argv=(sys.executable, "-c", worker_code),
    )
    deadline = time.monotonic() + 5.0
    while not ready_file.exists() and time.monotonic() < deadline:
        time.sleep(0.02)
    assert ready_file.exists()

    t0 = time.monotonic()
    result = kernel.execute_operation(
        "cancel-sigint-worker",
        {"action": "cancel_job", "job_id": job.job_id},
    )
    elapsed = time.monotonic() - t0
    assert result["status"] == CampaignJobStatus.CANCELLED.value
    assert locked_file.exists() and locked_file.read_text() == "locked"
    assert elapsed < 10.0


def test_p0_12_writer_lock_is_thread_safe_and_reentrant(tmp_path: Path) -> None:
    kernel = CampaignKernel.open(
        workspace=tmp_path / "campaign",
        hypothesis="Writer lock must serialize threads and keep nesting depth accurate.",
    )
    active = {"count": 0, "max_concurrent": 0}
    guard = threading.Lock()

    def worker(_i: int) -> None:
        for _ in range(10):
            with kernel._writer_lock(wait_seconds=5.0), kernel._writer_lock(wait_seconds=5.0):
                with guard:
                    active["count"] += 1
                    active["max_concurrent"] = max(
                        active["max_concurrent"], active["count"]
                    )
                time.sleep(0.002)
                with guard:
                    active["count"] -= 1

    with ThreadPoolExecutor(max_workers=6) as pool:
        list(pool.map(worker, range(6)))

    assert active["max_concurrent"] == 1
    assert kernel._writer_lock_depth == 0


def test_p0_37_assignment_store_concurrent_mutations_preserve_all_updates(tmp_path: Path) -> None:
    seed = AssignmentStore(tmp_path)
    seed.issue(
        {
            "assignment_id": "a1",
            "agent_id": "agent-1",
            "role": "researcher",
            "claim_id": "claim_root",
            "max_operations": 50,
        }
    )

    def mutate(i: int) -> None:
        store = AssignmentStore(tmp_path)
        rec = store.bind("a1", "agent-1", f"sess-{i}")
        args = {
            "operation_id": f"a1:op-{i}",
            "claim_id": f"claim_child_{i}",
            "parent_id": "claim_root",
            "kind": "scientific",
            "relation": "refines",
        }
        op = store.reserve(rec, "register_claim", args)
        store.completed(rec, op, "register_claim", args, {"ok": True, "job_id": f"job-{i}"})

    with ThreadPoolExecutor(max_workers=6) as pool:
        list(pool.map(mutate, range(12)))

    final = AssignmentStore(tmp_path).data["assignments"]["a1"]
    assert len(final["sessions"]) == 12
    assert len(final["operations"]) == 12
    assert len(final["children"]) == 12
    assert all(final["operations"][f"a1:op-{i}"]["status"] == "returned" for i in range(12))


def test_p0_38_concurrent_status_during_spawn_never_marks_unknown_or_writes_result(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import conjecture_solver.campaign_jobs as cj

    entered_spawn = threading.Event()
    release_spawn = threading.Event()
    orig_read_id = cj.read_process_identity

    def slow_read_id(pid: int, argv: Any, *, run_directory: Any) -> Any:
        entered_spawn.set()
        release_spawn.wait(timeout=5.0)
        return orig_read_id(pid, argv, run_directory=run_directory)

    monkeypatch.setattr(cj, "read_process_identity", slow_read_id)
    sup_writer = CampaignJobSupervisor(tmp_path)
    sup_reader = CampaignJobSupervisor(tmp_path)
    started_holder: dict[str, Any] = {}

    def do_start() -> None:
        started_holder["state"] = sup_writer.start(
            operation_id="spawn-window",
            argv=(sys.executable, "-c", "import time; time.sleep(0.5)"),
        )

    t = threading.Thread(target=do_start)
    t.start()
    try:
        assert entered_spawn.wait(timeout=5.0)
        job_dirs = list((tmp_path / "jobs").iterdir())
        assert len(job_dirs) == 1
        job_id = job_dirs[0].name
        polled = sup_reader.status(job_id)
        peeked = sup_reader.peek_status(job_id)
        assert polled.status is CampaignJobStatus.QUEUED
        assert peeked.status is CampaignJobStatus.QUEUED
        assert not (job_dirs[0] / "result.json").exists()
    finally:
        release_spawn.set()
        t.join(timeout=5.0)

    state = started_holder["state"]
    assert state.status is CampaignJobStatus.RUNNING
    assert not (tmp_path / "jobs" / state.job_id / "result.json").exists()
    proc = sup_writer._processes[state.job_id]
    proc.terminate()
    proc.wait(timeout=5)


def test_p0_39_load_supervisor_rejects_absolute_traversal_and_symlink_logs(
    tmp_path: Path,
) -> None:
    sup = CampaignJobSupervisor(tmp_path)
    state = sup.start(
        operation_id="sup-check",
        argv=(sys.executable, "-c", "print('ok')"),
    )
    proc = sup._processes[state.job_id]
    proc.wait(timeout=5)
    job_dir = tmp_path / "jobs" / state.job_id
    sup_path = job_dir / "supervisor.json"
    original = json.loads(sup_path.read_text(encoding="utf-8"))

    # (1) Absolute path with lexical traversal under job_dir
    forged_abs = {**original, "stdout_path": f"{job_dir}/../../../../etc/passwd"}
    sup_path.write_text(json.dumps(forged_abs), encoding="utf-8")
    assert sup.supervisor_record(state.job_id) is None

    # (2) Symlinked log file inside job_dir
    secret = tmp_path / "host_secret.txt"
    secret.write_text("TOP_SECRET", encoding="utf-8")
    os.symlink(str(secret), job_dir / "link.log")
    forged_sym = {**original, "stdout_path": "link.log"}
    sup_path.write_text(json.dumps(forged_sym), encoding="utf-8")
    assert sup.supervisor_record(state.job_id) is None


def test_p0_41_outbox_validates_before_ledger_append_preserving_replay(tmp_path: Path) -> None:
    intent = create_intent(
        campaign_id="camp_p41",
        operation=ExternalOperation.MODEL_COMPLETION,
        logical_action_id="act_1",
        idempotency_key="key_1",
        payload={"prompt": "test"},
        external_idempotency_supported=False,
    )
    with SQLiteEventLedger(tmp_path / "ledger.db") as ledger:
        outbox = ExternalOutbox(campaign_id="camp_p41", ledger=ledger)
        outbox.register(intent)
        outbox.begin(intent.id)
        events_before = len(ledger.load("camp_p41"))
        with pytest.raises(ValidationError):
            outbox.fail(intent.id, "")
        with pytest.raises(ValidationError):
            outbox.fail(intent.id, "   ")
        with pytest.raises(ValidationError):
            outbox.interrupt_active(intent.id, "")
        assert len(ledger.load("camp_p41")) == events_before
        state = outbox.state(intent.id)
        assert state.active_attempt is not None
        assert state.active_attempt.status is DispatchAttemptStatus.STARTED
        failed = outbox.fail(intent.id, "provider error")
        assert failed.status is DispatchAttemptStatus.FAILED


def test_p1_mvp_agent_limits_clamp_to_host_hard_limit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sandbox = BubblewrapSandbox(tmp_path / "ws", _config(max_command_seconds=500.0))
    applied: dict[int, tuple[int, int]] = {}
    hard_caps = {
        resource.RLIMIT_CPU: (100, 100),
        resource.RLIMIT_AS: (1024 * 1024, 1024 * 1024),
        resource.RLIMIT_FSIZE: (4096, 4096),
        resource.RLIMIT_CORE: (0, 0),
    }
    monkeypatch.setattr(resource, "getrlimit", lambda kind: hard_caps[kind])
    monkeypatch.setattr(resource, "setrlimit", lambda kind, vals: applied.__setitem__(kind, vals))
    sandbox._limits()
    assert applied[resource.RLIMIT_CPU] == (100, 100)
    assert applied[resource.RLIMIT_AS] == (1024 * 1024, 1024 * 1024)
    assert applied[resource.RLIMIT_FSIZE] == (4096, 4096)


def test_p1_superseded_repairs_child_does_not_satisfy_falsified_root_gate(tmp_path: Path) -> None:
    output = tmp_path / "rep_gate"
    config = _config(enforce_repair_loop=True)
    runner = MVPAgentRunner(
        hypothesis="Falsified root must not pass finish via superseded repairs child.",
        output_directory=output,
        completion_client=_FakeClient(),
        sandbox=BubblewrapSandbox(output / "workspace", config),
        config=config,
    )
    store = runner.claim_store
    store.register_evidence_contract(
        claim_id="claim_root",
        observable="Observed scalar v in JSON.",
        expected_outcomes="v == 1 supports; v != 1 falsifies.",
        decision_rule="Support iff v == 1.",
        required_observation="One deterministic check.",
        uncertainty_criterion="Deterministic exact comparison.",
        inconclusive_conditions="Missing output artifact.",
        iteration=1,
    )
    store.link_evidence(
        claim_id="claim_root",
        path="ce.json",
        note="Counterexample",
        observation_sufficient=True,
        observation_note="v==0",
        provenance=ClaimEvidenceProvenance(
            sha256="b" * 64,
            bytes=10,
            tracked=True,
            generated_iteration=2,
            action="run_python",
            execution_succeeded=True,
            evidence_eligible=True,
        ),
        iteration=2,
    )
    store.close(
        claim_id="claim_root",
        status=ClaimDisposition.FALSIFIED,
        reason="Counterexample falsified claim_root.",
        iteration=3,
    )
    store.register(
        claim_id="claim_repair_1",
        statement="Repaired conjecture accommodating counterexample.",
        kind=ClaimKind.SCIENTIFIC,
        relation=ClaimRelation.REPAIRS,
        parent_id="claim_root",
        rationale="Repair claim for falsified root.",
        repair=ClaimRepairContext(
            counterexample_paths=("ce.json",),
            accommodation="Restricts regime to exclude the counterexample.",
            semantic_change="Adds regime precondition excluding v==0.",
            falsification_condition="Finding v!=1 inside the restricted regime.",
        ),
        iteration=4,
    )
    store.close(
        claim_id="claim_repair_1",
        status=ClaimDisposition.SUPERSEDED,
        reason="Abandoned repair.",
        iteration=5,
    )
    err = runner._finish_gate_error()
    assert err is not None and "falsified" in err and "claim_root" in err


def test_p1_model_authored_files_not_evidence_eligible_and_loop_state_resets(
    tmp_path: Path,
) -> None:
    output = tmp_path / "p1_loop"
    config = _config(enforce_repair_loop=True, max_iterations=2)
    sandbox = BubblewrapSandbox(output / "workspace", config)
    bad_adj = json.dumps(
        {
            "action": "request_adjudication",
            "research_note": "Try adjudication without contract so it fails.",
            "claim_id": "claim_root",
            "case_for_sufficiency": "This should fail validation and restore loop_state.",
        }
    )
    finish_fail = json.dumps(
        {
            "action": "finish",
            "research_note": "Stop loop after budget.",
            "final_answer": "Done.",
        }
    )
    runner = MVPAgentRunner(
        hypothesis="Model-authored files stay ineligible and loop_state recovers on error.",
        output_directory=output,
        completion_client=_FakeClient([bad_adj, finish_fail]),
        sandbox=sandbox,
        config=config,
    )
    run_py = MVPAgentRunner._parse_action(
        json.dumps(
            {
                "action": "run_python",
                "research_note": "Run inline python.",
                "argv": ["-c", "from pathlib import Path; Path('out.txt').write_text('ok')"],
            }
        )
    )
    res = runner._perform_compat(run_py, iteration=1, timeout_seconds=5.0)
    preserved = res["preserved_program"]
    prov = runner._artifact_provenance["artifacts"]
    assert prov[preserved]["evidence_eligible"] is False
    assert prov["out.txt"]["evidence_eligible"] is True

    runner.run()
    loop_state = runner._read_loop_state()
    assert loop_state is not None
    assert loop_state.stage is not MVPLoopStage.ADJUDICATION
    assert loop_state.role is not MVPResearchRole.JUDGE


def test_p1_kernel_cancel_allowed_when_budget_exhausted_and_timeout_checked_before_running(
    tmp_path: Path,
) -> None:
    campaign = tmp_path / "campaign"
    kernel = CampaignKernel.open(
        workspace=campaign,
        hypothesis="Cancellation must still work after action and wall budgets are exhausted.",
        config=_config(max_iterations=1, max_wall_seconds=10.0),
    )
    job = kernel._jobs().start(
        operation_id="long-job",
        argv=(sys.executable, "-c", "import time; time.sleep(30)"),
    )
    # Exhaust BOTH action and wall budgets
    budget = kernel._load_budget()
    budget["action_count"] = 1
    budget["accumulated_active_seconds"] = 20.0
    kernel._persist_budget(budget)

    cancelled = kernel.execute_operation(
        "cancel-after-budget",
        {"action": "cancel_job", "job_id": job.job_id},
    )
    assert cancelled["status"] == CampaignJobStatus.CANCELLED.value

    # Verify queued operation is NOT marked "running" when wall budget rejects _effective_timeout
    action_payload = {
        "action": "write_file",
        "research_note": "Queued action whose wall budget expired.",
        "path": "a.txt",
        "content": "hello",
    }
    action_obj = kernel._normalize_action(action_payload)
    canonical = kernel._canonical_action(action_obj)
    fp = kernel._operation_fingerprint(canonical, None)
    journal = kernel._load_action_journal()
    journal["operations"]["queued-op"] = {
        "operation_id": "queued-op",
        "sequence": journal["next_sequence"],
        "fingerprint": fp,
        "action": canonical,
        "status": "queued",
        "job_id": "job_dummy",
    }
    journal["next_sequence"] += 1
    kernel._persist_action_journal(journal)
    with kernel._writer_lock(), pytest.raises(CampaignBudgetExceededError):
        kernel._execute_operation_locked(
            "queued-op",
            action_obj,
            timeout_seconds=None,
            progress_callback=None,
            job_id="job_dummy",
        )
    assert kernel._load_action_journal()["operations"]["queued-op"]["status"] == "queued"


def test_p1_existing_terminal_report_requires_completed_and_rejects_symlink(
    tmp_path: Path,
) -> None:
    campaign = tmp_path / "campaign"
    kernel = CampaignKernel.open(
        workspace=campaign,
        hypothesis="Terminal report check must ignore non-completed reports and reject symlinks.",
    )
    report_path = Path(kernel.host.report_path)
    non_completed = MVPAgentReport(
        hypothesis=kernel.hypothesis,
        status="budget_exhausted",
        final_answer="Timed out earlier.",
        iterations=1,
        elapsed_wall_seconds=1.0,
        workspace_artifacts={},
        transcript_path=str(campaign / "transcript.jsonl"),
        started_at="2026-01-01T00:00:00Z",
        finished_at="2026-01-01T00:00:01Z",
    )
    report_path.write_text(non_completed.model_dump_json(), encoding="utf-8")
    assert kernel._existing_terminal_report(final_answer="New completed answer.") is None

    other = tmp_path / "other.json"
    other.write_text(non_completed.model_dump_json(), encoding="utf-8")
    report_path.unlink()
    os.symlink(str(other), report_path)
    with pytest.raises(ValueError, match="symlink"):
        kernel._existing_terminal_report(final_answer="New completed answer.")
