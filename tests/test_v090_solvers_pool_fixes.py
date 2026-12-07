"""Regression tests for Simjecture v0.9.0 Wave 3A-1 solvers/pool fixes."""

from __future__ import annotations

import gc
import hashlib
import json
import os
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from pydantic import ValidationError

from conjecture_solver import execution_pool, lean_check, workspace_agent
from conjecture_solver.adapters.base import JobReference, RawResult
from conjecture_solver.adapters.warpx import (
    SubprocessWarpXScheduler,
    WarpXAdapter,
    WarpXExecutionProfile,
    WarpXRunnerKind,
    build_warpx_experiment,
)
from conjecture_solver.benchmarks.electrostatic_pic import (
    PICNumericalConfig,
    _deposit_and_field,
    _interpolate_field,
)
from conjecture_solver.llm_bench import exporter, pack, runner
from conjecture_solver.material_eos.backend import NativeFEOS, ThomasFermi
from conjecture_solver.material_eos.builder import paper_components
from conjecture_solver.material_eos.tin import Parameters, TinEOS
from conjecture_solver.research_service import ResearchService
from conjecture_solver.worker_protocol import fingerprint

# ---------------------------------------------------------------------------
# P0-25: execution_pool.cancel_remote eager terminal preservation & sha check
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("terminal", ["cancelled", "failed", "timed_out", "interrupted"])
def test_p0_25_eager_cancel_remote_validates_hash_and_preserves_receipt(
    monkeypatch: pytest.MonkeyPatch, terminal: str
) -> None:
    job = "job_" + "b" * 40
    spec = {"id": job, "outputs": ["partial.log"]}
    expected_sha = fingerprint(spec)
    artifact_sha = "c" * 64
    base_record = {"id": "exp_eager_cancel", "machine": "node-a", "status": "running"}
    service = SimpleNamespace(
        artifact_policy=lambda: "eager",
        manifest={"execution_pool": {"registry": "unused", "workers": {"node-a": {}}}},
    )

    # 1. Mismatched request_sha256 must raise ValueError on every terminal state.
    mismatched_state = {
        "id": job,
        "status": terminal,
        "request_sha256": "0" * 64,
        "artifacts": {"partial.log": {"bytes": 12, "sha256": artifact_sha}},
    }

    class FakeRegistry:
        state: dict[str, object] = mismatched_state

        def __init__(self, *_args: object) -> None:
            pass

        def transport(self, *_args: object, **_kwargs: object) -> object:
            payload = self.state
            return SimpleNamespace(call=lambda method, **_kw: payload)

    monkeypatch.setattr(execution_pool, "MachineRegistry", FakeRegistry)
    monkeypatch.setattr(execution_pool, "job_identifier", lambda *_a: job)
    monkeypatch.setattr(execution_pool, "_specification", lambda *_a: spec)
    saved_mismatch = dict(base_record)
    monkeypatch.setattr(
        execution_pool,
        "save_progress",
        lambda _s, _r, **vals: saved_mismatch.update(vals) or saved_mismatch,
    )
    with pytest.raises(ValueError, match="different experiment request"):
        execution_pool.cancel_remote(service, dict(base_record))
    assert saved_mismatch["status"] == "running"
    assert "remote_artifacts" not in saved_mismatch

    # 2. Matching request_sha256 preserves remote_job, remote_artifacts, and metadata.
    FakeRegistry.state = {
        "id": job,
        "status": terminal,
        "request_sha256": expected_sha,
        "artifacts": {"partial.log": {"bytes": 12, "sha256": artifact_sha}},
        "execution": {"returncode": -15, "cancelled": True, "workspace_bytes": 12},
        "error": "terminated cleanly",
        "telemetry": {"peak_rss_mb": 42},
        "missing_outputs": ["final.dat"],
        "scientific_status": "unreviewed",
        "finished_at": 12345.5,
    }
    saved_ok = dict(base_record)
    monkeypatch.setattr(
        execution_pool,
        "save_progress",
        lambda _s, _r, **vals: saved_ok.update(vals) or saved_ok,
    )
    result = execution_pool.cancel_remote(service, dict(base_record))
    assert result["status"] == terminal
    assert result["remote_job"] == job
    assert result["remote_terminal_status"] == terminal
    assert result["remote_artifacts"] == {"partial.log": {"bytes": 12, "sha256": artifact_sha}}
    assert result["execution"] == {"returncode": -15, "cancelled": True, "workspace_bytes": 12}
    assert result["error"] == "terminated cleanly"
    assert result["telemetry"] == {"peak_rss_mb": 42}
    assert result["missing_outputs"] == ["final.dat"]
    assert result["cancellation_confirmed"] is True
    assert result["cancel_requested"] is True
    assert result["finished_at"] == 12345.5


def test_p0_25_eager_cancel_remote_preserves_fetch_remote_end_to_end(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    registry = execution_pool.MachineRegistry(tmp_path / "registry")
    registry.save(
        {
            "id": "node-a",
            "kind": "local",
            "root": str(tmp_path / "node-a"),
            "python": sys.executable,
            "config": {
                "cpus": 1,
                "memory_mb": 2048,
                "max_jobs": 1,
                "execution_backend": "process-cooperative",
            },
        }
    )
    prepared = registry.prepare("node-a")
    monkeypatch.setattr(registry, "check", lambda _id: prepared)
    service = ResearchService.create(
        tmp_path / "study",
        "Eager cancel artifact preservation check.",
        wall_seconds=120,
        execution_pool=registry.freeze(["node-a"]),
        artifact_policy="eager",
    )
    monkeypatch.setattr(service, "_spawn_experiment", lambda _record: None)
    (service.work / "calc.py").write_text(
        "from pathlib import Path\nPath('out.txt').write_text('x')\n"
    )
    record = service.run("calc.py", outputs=["out.txt"], machine="node-a", stage="exploration")
    job = execution_pool.job_identifier(service, record)
    spec = execution_pool._specification(service, record)
    partial_bytes = b"partial-diagnostic-data"
    partial_sha = hashlib.sha256(partial_bytes).hexdigest()
    worker_ws = Path(registry.machine("node-a").root) / "jobs" / job / "workspace"
    worker_ws.mkdir(parents=True, exist_ok=True)
    (worker_ws / "partial.log").write_bytes(partial_bytes)
    worker_job = Path(registry.machine("node-a").root) / "jobs" / job / "state.json"
    worker_job.write_text(
        json.dumps(
            {
                "id": job,
                "status": "cancelled",
                "request_sha256": fingerprint(spec),
                "artifacts": {"partial.log": {"bytes": len(partial_bytes), "sha256": partial_sha}},
                "execution": {
                    "returncode": -15,
                    "cancelled": True,
                    "workspace_bytes": len(partial_bytes),
                },
                "telemetry": {"rss_mb": 8},
            }
        )
    )
    cancelled = execution_pool.cancel_remote(service, record)
    assert cancelled["status"] == "cancelled"
    assert cancelled["remote_job"] == job
    assert "partial.log" in cancelled["remote_artifacts"]
    fetched = service.fetch_remote(record["id"], "partial.log")
    assert Path(fetched["path"]).read_bytes() == partial_bytes


# ---------------------------------------------------------------------------
# P0-26 & P0-27: adapters/warpx.py job_id containment & qualification gates
# ---------------------------------------------------------------------------


def _warpx_payload_raw(job_id: str, payload: dict[str, object]) -> RawResult:
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return RawResult(
        job_id=job_id,
        payload=payload,
        artifact_hashes=(hashlib.sha256(canonical.encode()).hexdigest(),),
    )


def test_p0_26_warpx_job_dir_rejects_traversal_absolute_and_symlink(tmp_path: Path) -> None:
    profile = WarpXExecutionProfile(
        profile_id="fixture",
        runner_kind=WarpXRunnerKind.CONTRACT_FIXTURE,
        warpx_version="26.07",
    )
    work_root = tmp_path / "jobs"
    work_root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "status.json").write_text('{"state": "completed", "detail": "forged"}')
    (outside / "raw_result.json").write_text("{}")

    scheduler = SubprocessWarpXScheduler(
        work_root=work_root,
        command=(sys.executable, "-c", "pass"),
        profile=profile,
        timeout_seconds=10,
    )
    for bad_id in (
        "../outside",
        "../../etc",
        str(outside),
        "warpx-" + "a" * 19,
        "warpx-" + "A" * 20,
        "other-" + "a" * 20,
    ):
        ref = JobReference(job_id=bad_id, experiment_id="exp_1", idempotency_key="k")
        with pytest.raises(ValueError, match="invalid WarpX job identifier"):
            scheduler.monitor(ref)
        with pytest.raises(ValueError, match="invalid WarpX job identifier"):
            scheduler.retrieve(ref)
        with pytest.raises(ValueError, match="invalid WarpX job identifier"):
            scheduler.cancel(ref)

    with pytest.raises(ValueError, match="invalid WarpX job identifier"):
        scheduler._job_dir("warpx-" + "a" * 20 + "\n")

    linked_id = "warpx-" + "0" * 20
    (work_root / linked_id).symlink_to(outside)
    linked_ref = JobReference(job_id=linked_id, experiment_id="exp_1", idempotency_key="k")
    with pytest.raises(ValueError, match="symlink"):
        scheduler.monitor(linked_ref)
    with pytest.raises(ValueError, match="symlink"):
        scheduler.retrieve(linked_ref)


def test_p0_27_warpx_profile_hash_and_adapter_normalize_gates(tmp_path: Path) -> None:
    from tests.test_warpx import FIXTURE_RUNNER
    from tests.test_warpx_qualification import passing_qualification

    for bad_hash in ("", "not-a-hash", "A" * 64, "a" * 63, "a" * 65, "a" * 32 + "\n" + "a" * 32):
        with pytest.raises(ValidationError):
            WarpXExecutionProfile(
                profile_id="local_bad_hash",
                runner_kind=WarpXRunnerKind.LOCAL_CPU,
                warpx_version="26.07",
                qualification_hash=bad_hash,
                qualified_for_scientific_evidence=True,
            )

    with pytest.raises(ValidationError, match="cannot carry a qualification hash"):
        WarpXExecutionProfile(
            profile_id="unqualified_with_hash",
            runner_kind=WarpXRunnerKind.LOCAL_CPU,
            warpx_version="26.07",
            qualification_hash="a" * 64,
            qualified_for_scientific_evidence=False,
        )
    qualification = passing_qualification()
    from conjecture_solver.adapters.warpx import qualified_warpx_profile

    qualified_profile = qualified_warpx_profile(qualification)
    fixture_profile = WarpXExecutionProfile(
        profile_id="ci_contract_fixture",
        runner_kind=WarpXRunnerKind.CONTRACT_FIXTURE,
        warpx_version="26.07",
    )
    fixture_adapter = WarpXAdapter(
        SubprocessWarpXScheduler(
            work_root=tmp_path / "fixture_jobs",
            command=(sys.executable, str(FIXTURE_RUNNER)),
            profile=fixture_profile,
            timeout_seconds=10,
        )
    )
    run = fixture_adapter.compile_input(build_warpx_experiment())
    job = fixture_adapter.submit(run, idempotency_key="p0-27:fixture")
    raw = fixture_adapter.retrieve(job)

    # Forged execution_profile inside RawResult is rejected on normalize().
    forged_payload = json.loads(json.dumps(raw.payload))
    forged_payload["execution_profile"] = qualified_profile.model_dump(mode="json")
    with pytest.raises(ValueError, match="execution profile does not match"):
        fixture_adapter.normalize(_warpx_payload_raw(raw.job_id, forged_payload))

    # Qualified adapter rejects out-of-scope RawResult as ineligible (and submit rejects too).
    qualified_adapter = WarpXAdapter(
        SubprocessWarpXScheduler(
            work_root=tmp_path / "qualified_jobs",
            command=(sys.executable, str(FIXTURE_RUNNER)),
            profile=qualified_profile,
            timeout_seconds=10,
        ),
        physics_qualification=qualification,
    )
    out_of_scope_payload = json.loads(json.dumps(forged_payload))
    out_of_scope_payload["numerical"]["poisson_relative_tolerance"] = 1.0e-5
    normalized = qualified_adapter.normalize(_warpx_payload_raw(raw.job_id, out_of_scope_payload))
    assert normalized.diagnostics["scientific_evidence_eligible"] is False
    assert normalized.observables["hypothesis_falsified"] is False

    # If physics_qualification is missing, eligible must be False.
    qualified_adapter.physics_qualification = None
    in_scope_without_qual = qualified_adapter.normalize(
        _warpx_payload_raw(raw.job_id, forged_payload)
    )
    assert in_scope_without_qual.diagnostics["scientific_evidence_eligible"] is False
    assert in_scope_without_qual.observables["hypothesis_falsified"] is False


# ---------------------------------------------------------------------------
# P0-45: lean_check.py generator exhaustion, str/bytes, malformed & duplicates
# ---------------------------------------------------------------------------


def _install_fake_lean(root: Path) -> None:
    lean_bin = root / "toolchain/bin/lean"
    lean_bin.parent.mkdir(parents=True, exist_ok=True)
    lean_bin.write_text(
        f"#!{sys.executable}\n"
        "import re, sys\n"
        "from pathlib import Path\n"
        "if '--version' in sys.argv:\n"
        "    print('Lean (fake 4.24.0)')\n"
        "    raise SystemExit(0)\n"
        "target = Path(sys.argv[-1])\n"
        "if target.name == 'Candidate.lean':\n"
        "    Path('Candidate.olean').write_bytes(b'fake')\n"
        "    raise SystemExit(0)\n"
        "text = target.read_text()\n"
        "names = re.findall(r'let n := `([^\\s]+)', text)\n"
        "if 'Missing' in names:\n"
        "    print('error: Not a theorem: Missing')\n"
        "    raise SystemExit(1)\n"
        "for name in names:\n"
        "    print(f'SIMJECTURE_AXIOMS {name}: []')\n"
    )
    lean_bin.chmod(0o755)


def test_p0_45_lean_check_rejects_bad_theorems_and_materializes_generators(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lean_root = tmp_path / "fake-lean"
    _install_fake_lean(lean_root)
    monkeypatch.setenv("SIMJECTURE_LEAN_ROOT", str(lean_root))
    source = tmp_path / "Sample.lean"
    source.write_text("theorem sample : True := True.intro\n")

    for bad in ("sample", b"sample", [], (n for n in []), ["foo."], ["a..b"], [".foo"], ["1bad"]):
        with pytest.raises(ValueError, match="theorem names"):
            lean_check.check(source, bad, output=tmp_path / "should-not-create")

    with pytest.raises(ValueError, match="timeout"):
        lean_check.check(source, ["sample"], output=tmp_path / "bool-timeout", timeout=True)

    # Single-pass generator with missing theorem must NOT exhaust to [] -> false proved.
    gen_missing = lean_check.check(
        source, (n for n in ["Missing"]), output=tmp_path / "gen-missing"
    )
    assert gen_missing["theorems"] == ["Missing"]
    assert gen_missing["checked"] is False
    assert gen_missing["status"] == "undecided"
    assert "`Missing" in (tmp_path / "gen-missing/Audit.lean").read_text()

    # Single-pass generator with valid theorem + duplicates are deduplicated cleanly.
    gen_dups = lean_check.check(
        source, (n for n in ["sample", "sample"]), output=tmp_path / "gen-dups"
    )
    assert gen_dups["theorems"] == ["sample"]
    assert gen_dups["checked"] is True
    assert gen_dups["status"] == "proved"


# ---------------------------------------------------------------------------
# P0-46: benchmarks/electrostatic_pic.py IEEE-754 boundary wrap (x == length)
# ---------------------------------------------------------------------------


def test_p0_46_pic_boundary_wrap_avoids_grid_cells_fraction_spike() -> None:
    cfg = PICNumericalConfig()
    length = 2.0 * np.pi / cfg.wavenumber
    # IEEE-754 modulo wrap: (-1e-17) % length rounds to exact length.
    wrapped = np.array([(-1e-17) % length, 0.25 * length], dtype=float)
    assert wrapped[0] == length
    reference = np.array([0.0, 0.25 * length], dtype=float)

    e_wrapped, modes_wrapped, gauss_wrapped = _deposit_and_field(wrapped, cfg)
    e_ref, modes_ref, gauss_ref = _deposit_and_field(reference, cfg)
    np.testing.assert_allclose(e_wrapped, e_ref, rtol=0.0, atol=1e-14)
    np.testing.assert_allclose(modes_wrapped, modes_ref, rtol=0.0, atol=1e-14)
    assert gauss_wrapped == pytest.approx(gauss_ref, abs=1e-14)

    field = np.linspace(-2.0, 5.0, cfg.grid_cells)
    interp_wrapped = _interpolate_field(field, wrapped, cfg)
    interp_ref = _interpolate_field(field, reference, cfg)
    np.testing.assert_allclose(interp_wrapped, interp_ref, rtol=0.0, atol=1e-14)
    assert interp_wrapped[0] == pytest.approx(field[0], abs=1e-14)


# ---------------------------------------------------------------------------
# P0-51 + bundled P1s: llm_bench/{runner,exporter,pack}.py
# ---------------------------------------------------------------------------


def test_p0_51_runner_freezes_model_and_backend_for_modelless_provider_json(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    provider_path = tmp_path / "provider.json"
    provider_path.write_text(json.dumps({"base_url": "https://api.example/v1", "api_key": "k"}))
    captured: list[dict[str, object]] = []

    def fake_run_trial(_campaign: object, config: dict[str, object], _task: str, _rep: int) -> dict:
        captured.append(dict(config))
        return {}

    monkeypatch.setattr(runner, "run_trial", fake_run_trial)
    out = tmp_path / "campaign"
    runner.run_campaign(
        [
            {
                "id": "webui-builtin",
                "backend": "builtin",
                "model": "gpt-custom-test",
                "provider_config": str(provider_path),
            }
        ],
        out,
        repeats=1,
        workers=1,
        tasks=["csv-energy"],
    )
    assert len(captured) == 1
    frozen = Path(str(captured[0]["provider_config"]))
    loaded = workspace_agent.read_provider(frozen, api_only=True)
    assert loaded["model"] == "gpt-custom-test"
    assert loaded["backend"] == "builtin"
    assert loaded["base_url"] == "https://api.example/v1"


def test_llm_bench_exporter_hardens_driver_against_symlink_exfiltration_and_timeout(
    tmp_path: Path,
) -> None:
    exported = tmp_path / "harbor-export"
    exporter.export("csv-energy", exported)
    driver_src = (exported / "tests/driver.py").read_text(encoding="utf-8")
    compile(driver_src, "driver.py", "exec")
    assert 'work.parent / "candidate-stdout.log"' in driver_src
    assert 'work.parent / "candidate-stderr.log"' in driver_src
    assert '(work / "stderr.log")' not in driver_src
    assert "0o1777" in driver_src
    assert "start_new_session=True" in driver_src
    assert "subprocess.TimeoutExpired" in driver_src
    assert "os.killpg" in driver_src
    assert "uuid.uuid4().hex" in driver_src


def test_llm_bench_pack_fifo_symlink_and_untrusted_benchmark_json_guards(tmp_path: Path) -> None:
    fifo_path = tmp_path / "trap.json"
    os.mkfifo(fifo_path)
    with pytest.raises(ValueError, match="regular JSON"):
        pack._read_json(fifo_path)

    secret = tmp_path / "secret.json"
    secret.write_text('{"secret": 1}')
    link_path = tmp_path / "link.json"
    link_path.symlink_to(secret)
    with pytest.raises(ValueError, match="regular JSON"):
        pack._read_json(link_path)

    submission = tmp_path / "sub"
    pack.prepare("csv-energy", submission)
    (submission / "benchmark.json").write_text(
        '{"trial_id": "bad,id;collision!", "task": "csv-energy"}'
    )
    (submission / "FINDINGS.md").write_bytes(b"\xff\xfe\xfd")
    (submission / "reduce.py").unlink(missing_ok=True)
    os.mkfifo(submission / "reduce.py")

    def fake_exec(_work: Path, _backend: str, _timeout: float) -> object:
        return SimpleNamespace(
            returncode=1, timed_out=False, workspace_exceeded=False, stderr="err"
        )

    report = pack.grade("csv-energy", submission, _candidate_executor=fake_exec)
    assert report["passed"] is False
    assert report["findings_present"] is False
    expected_fallback = hashlib.sha256(str(submission.resolve()).encode()).hexdigest()
    assert report["trial"]["trial_id"] == expected_fallback

    # Trusted metadata trial_id overrides candidate-controlled benchmark.json.
    (submission / "benchmark.json").write_text(
        '{"trial_id": "forged-collision", "task": "csv-energy"}'
    )
    trusted = pack.grade(
        "csv-energy",
        submission,
        metadata={"trial_id": "runner-trusted-123"},
        _candidate_executor=fake_exec,
    )
    assert trusted["trial"]["trial_id"] == "runner-trusted-123"


# ---------------------------------------------------------------------------
# material_eos/{backend,tin,builder}.py P1s
# ---------------------------------------------------------------------------


def test_material_eos_thomas_fermi_close_thread_safety_and_no_ref_cycle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lib_path = tmp_path / "libfeos.so"
    lib_path.write_bytes(b"fake-so")
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    (data_dir / "FEOS_TF-Table_1197.dat").write_text("fake-table\n")

    active_handles: set[int] = set()
    destroyed_count = 0
    uaf_detected = False
    double_free_detected = False
    state_lock = threading.Lock()

    class FakeCDLL:
        def __init__(self, _path: str) -> None:
            def _create(_table: bytes, _aw: float, _z: float) -> int:
                with state_lock:
                    handle = 1001 + len(active_handles)
                    active_handles.add(handle)
                    return handle

            def _evaluate(handle: int, rho: float, temp: float, out: object) -> int:
                nonlocal uaf_detected
                with state_lock:
                    if handle not in active_handles:
                        uaf_detected = True
                        return 1
                time.sleep(0.001)
                for idx, val in enumerate((rho * 1e5, temp * 10.0, temp * 5.0, 2.0, 10.0)):
                    out[idx] = val  # type: ignore[index]
                return 0

            def _destroy(handle: int) -> None:
                nonlocal destroyed_count, double_free_detected
                with state_lock:
                    if handle not in active_handles:
                        double_free_detected = True
                        return
                    active_handles.remove(handle)
                    destroyed_count += 1

            self.material_tf_create = _create
            self.material_tf_evaluate = _evaluate
            self.material_tf_destroy = _destroy

    monkeypatch.setattr("conjecture_solver.material_eos.backend.ctypes.CDLL", FakeCDLL)

    tf = ThomasFermi(118.71, 50, library=lib_path, data=data_dir)
    assert tf.evaluate(7550.0, 300.0)[0] > 0

    errors: list[Exception] = []

    def worker() -> None:
        for i in range(25):
            try:
                tf.evaluate(7550.0 + i, 300.0)
            except ValueError as exc:
                if "closed" not in str(exc):
                    errors.append(exc)

    threads = [threading.Thread(target=worker) for _ in range(4)]
    for t in threads:
        t.start()
    time.sleep(0.005)
    tf.close()
    tf.close()
    for t in threads:
        t.join()

    assert not errors
    assert not uaf_detected
    assert not double_free_detected
    assert destroyed_count == 1
    with pytest.raises(ValueError, match="closed"):
        tf.evaluate(7550.0, 300.0)

    # Weakref-backed cache breaks ref cycle: refcount __del__ frees without cyclic GC.
    gc.disable()
    try:
        before = destroyed_count
        ephemeral = ThomasFermi(118.71, 50, library=lib_path, data=data_dir)
        ephemeral.evaluate(7550.0, 300.0)
        del ephemeral
        assert destroyed_count == before + 1
    finally:
        gc.enable()


def test_material_eos_native_feos_batch_before_describe_and_paper_components_printed(
    tmp_path: Path,
) -> None:
    query = tmp_path / "query"
    query.write_text("#!/bin/sh\nexit 1\n")
    query.chmod(0o755)
    db = tmp_path / "db.dat"
    db.write_text("Material-1234:\n")
    data = tmp_path / "data"
    data.mkdir()
    (data / "FEOS_TF-Table_1197.dat").write_text("fixture\n")
    provider = NativeFEOS(db, 1234, tmp_path, query=query, data=data)
    with pytest.raises(ValueError, match="describe\\(\\) before batch\\(\\)"):
        provider.batch([(1000.0, 2000.0)])
    with pytest.raises(ValueError, match="finite positive"):
        provider.describe(-1.0, 2000.0)
    provider.metadata = {"atomic_number": 5.0}
    assert provider.batch([]) == []

    # Analytic smooth electron fake to verify TinEOS handle cleanup & paper_components(printed).
    class FakeElectrons:
        def __init__(self) -> None:
            self.closed = False

        def evaluate(self, rho: float, temperature: float) -> tuple[float, float, float, float]:
            p = 4.0e3 * rho**2 + 150.0 * rho * temperature
            e = 4.0e3 * rho + 300.0 * temperature
            s = 300.0 * np.log(max(temperature, 1.0))
            return (p, e, e - temperature * s, float(s))

        def ionization(self, _rho: float, _temperature: float) -> float:
            return 10.0

        def bulk_modulus(self, rho: float, temperature: float, h: float = 0.001) -> float:
            return 8.0e3 * rho**2 + 150.0 * rho * temperature

        def close(self) -> None:
            self.closed = True

    fake = FakeElectrons()
    eos_printed = TinEOS(mode="printed", params=Parameters(), electrons=fake)
    rho_low, temp = 5000.0, 1000.0
    comp = paper_components(eos_printed, rho_low, temp)
    deriv = eos_printed.derivatives(rho_low, temp)
    assert comp["bulk_Pa"] == pytest.approx(deriv["bulk_Pa"], rel=1e-5)

    # TinEOS must not close caller-supplied electrons, and must close owned ones on error/exit.
    eos_printed.close()
    assert fake.closed is False


def test_material_eos_tin_eos_closes_owned_electrons_on_calibration_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    created: list[object] = []

    from conjecture_solver.material_eos.tin import Ionic

    params = Parameters()
    i0_p = Ionic(params).evaluate(params.rho0, params.t0)[0].pressure

    class BrokenTF:
        def __init__(self, _aw: float, _z: float) -> None:
            self.closed = False
            created.append(self)

        def evaluate(self, _rho: float, _t: float) -> tuple[float, float, float, float]:
            return (-i0_p, 0.0, 0.0, 0.0)

        def bulk_modulus(self, _rho: float, _t: float) -> float:
            return 0.0

        def close(self) -> None:
            self.closed = True

    monkeypatch.setattr("conjecture_solver.material_eos.tin.ThomasFermi", BrokenTF)
    with pytest.raises(ValueError, match="Degenerate Morse calibration"):
        TinEOS(params=params)
    assert len(created) == 1
    assert created[0].closed is True  # type: ignore[attr-defined]
