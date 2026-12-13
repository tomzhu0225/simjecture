"""Adversarial regression tests for capability, bootstrap, setup, audit, and monitor bugfixes."""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest
from pydantic import ValidationError

from conjecture_solver import runtime_bootstrap as bootstrap
from conjecture_solver._deployment.checks import capability_checks, doctor
from conjecture_solver._deployment.models import DeploymentCheckStatus, _check
from conjecture_solver.capability_registry import (
    MVPCapabilityConfig,
    MVPCapabilityInstallation,
)
from conjecture_solver.literature import PublicLiteratureSearchClient
from conjecture_solver.machine_setup import INSTALL_BACKEND, MAINTENANCE, hardware, parse_address
from conjecture_solver.mvp_claims_models import (
    ClaimEvidenceValidationCheck,
    ClaimKind,
    ClaimRelation,
    MVPClaim,
    MVPClaimLedger,
)
from conjecture_solver.mvp_claims_validation import evaluate_validation_checks
from conjecture_solver.mvp_control import (
    RunClock,
    elapsed_from_clock,
    parse_usage_payload,
    read_control,
)
from conjecture_solver.mvp_monitor.actions import _execution_metrics, _iteration_of
from conjecture_solver.mvp_monitor.discovery import discover_recent_runs
from conjecture_solver.mvp_monitor.formatting import format_age, format_duration
from conjecture_solver.mvp_monitor.io import _as_float, _as_int, list_contained_artifacts
from conjecture_solver.mvp_monitor.monitor import MVPRunMonitor
from conjecture_solver.research_audit import study_findings
from conjecture_solver.review_assets import decode_page, freeze_file, read_asset, source_views


def _base_manifest(name: str = "demo-tool") -> dict[str, object]:
    return {
        "schema_version": "0.1.0",
        "name": name,
        "version": "1.0",
        "description": "Fixture capability",
        "skill": "demo-skill",
        "executable_kind": "fixture",
    }


def test_capability_registry_blocks_executable_symlink_escape_and_overbroad_mounts(
    tmp_path: Path,
) -> None:
    outside = tmp_path / "outside-bin"
    outside.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    outside.chmod(0o755)

    runtime = tmp_path / "runtime"
    (runtime / "bin").mkdir(parents=True)
    (runtime / "bin" / "tool").symlink_to(outside)

    cap_dir = tmp_path / "capabilities"
    cap_dir.mkdir()
    cfg = cap_dir / "escape.json"
    cfg.write_text(
        json.dumps(
            {
                "manifest": _base_manifest(),
                "runtime_root": "../runtime",
                "executable": "bin/tool",
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="escapes"):
        MVPCapabilityInstallation.read(cfg)

    # Legitimate Python venv symlinks to the host interpreter stay allowed,
    # while python capabilities pointing to non-Python scripts still fail.
    (runtime / "bin" / "python").symlink_to(Path(sys.executable).resolve())
    py_manifest = dict(_base_manifest("demo-python"), executable_kind="python")
    py_cfg = cap_dir / "demo-python.json"
    py_cfg.write_text(
        json.dumps(
            {
                "manifest": py_manifest,
                "runtime_root": "../runtime",
                "executable": "bin/python",
            }
        ),
        encoding="utf-8",
    )
    py_install = MVPCapabilityInstallation.read(py_cfg)
    assert py_install.manifest.name == "demo-python"
    py_install.assert_runtime_identity()

    (runtime / "bin" / "python-bad").symlink_to(outside)
    bad_py_cfg = cap_dir / "demo-python-bad.json"
    bad_py_cfg.write_text(
        json.dumps(
            {
                "manifest": py_manifest,
                "runtime_root": "../runtime",
                "executable": "bin/python-bad",
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="escapes"):
        MVPCapabilityInstallation.read(bad_py_cfg)

    # Exact /dev and /opt/acs-dependencies mounts must be rejected.
    with pytest.raises(ValidationError):
        MVPCapabilityConfig.model_validate(
            {
                "manifest": _base_manifest(),
                "runtime_root": "../runtime",
                "executable": "bin/tool",
                "device_paths": ["/dev"],
            }
        )
    with pytest.raises(ValidationError):
        MVPCapabilityConfig.model_validate(
            {
                "manifest": _base_manifest(),
                "runtime_root": "../runtime",
                "executable": "bin/tool",
                "read_only_mounts": {"/opt/acs-dependencies": "../deps"},
            }
        )
    # Invalid environment variable names (empty or containing '=') or LD_PRELOAD must be rejected.
    for bad_env in ({"": "1"}, {"FOO=BAR": "1"}, {"LD_PRELOAD": "/tmp/x.so"}):
        with pytest.raises(ValidationError):
            MVPCapabilityConfig.model_validate(
                {
                    "manifest": _base_manifest(),
                    "runtime_root": "../runtime",
                    "executable": "bin/tool",
                    "environment": bad_env,
                }
            )


def test_capability_runtime_identity_rejects_escaping_conda_meta_symlink(tmp_path: Path) -> None:
    secret = tmp_path / "outside.json"
    secret.write_text('{"secret": 1}\n', encoding="utf-8")
    runtime = tmp_path / "runtime"
    (runtime / "bin").mkdir(parents=True)
    tool = runtime / "bin" / "tool"
    tool.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    tool.chmod(0o755)
    (runtime / "conda-meta").mkdir()
    (runtime / "conda-meta" / "escape.json").symlink_to(secret)
    cap_dir = tmp_path / "capabilities"
    cap_dir.mkdir()
    cfg = cap_dir / "meta.json"
    cfg.write_text(
        json.dumps(
            {
                "manifest": _base_manifest(),
                "runtime_root": "../runtime",
                "executable": "bin/tool",
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="escapes"):
        MVPCapabilityInstallation.read(cfg)


def test_runtime_bootstrap_blocks_lock_injection_traversal_nonhex_and_symlink_prefix(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import http.client
    import io

    # 1. Non-hex 64-char hash must be rejected.
    with pytest.raises(ValueError, match="SHA256"):
        bootstrap._rewrite_explicit_lock(
            ["@EXPLICIT", f"{bootstrap.CONDA_FORGE_PREFIX}linux-64/pkg.conda#{'z' * 64}"]
        )

    # 2. Mirror newline injection must be rejected.
    with pytest.raises(ValueError, match="SIMJECTURE_CONDA_FORGE_MIRROR"):
        bootstrap._rewrite_explicit_lock(
            ["@EXPLICIT", f"{bootstrap.CONDA_FORGE_PREFIX}linux-64/pkg.conda#{'a' * 64}"],
            mirror="https://mirror.example/cf\nhttps://evil.example/x.conda#" + "b" * 64,
        )

    # 3. Path traversal in lockfile entry against offline cache must be rejected.
    cache = tmp_path / "cache"
    cache.mkdir()
    (tmp_path / "escape.conda").write_bytes(b"outside")
    with pytest.raises(ValueError, match="Malformed|escape|traversal|unsafe|relative"):
        bootstrap._rewrite_explicit_lock(
            ["@EXPLICIT", f"{bootstrap.CONDA_FORGE_PREFIX}../escape.conda#{'a' * 64}"],
            cache_dir=cache,
        )

    # 4. Symlink prefix must be rejected by prepare_runtime_environment.
    real_dir = tmp_path / "real-dir"
    real_dir.mkdir()
    sym_prefix = tmp_path / "sym-prefix"
    sym_prefix.symlink_to(real_dir)
    with pytest.raises(ValueError, match="symlink"):
        bootstrap.prepare_runtime_environment("optab", sym_prefix, repair=True)

    # 5. IncompleteRead (http.client.HTTPException) must be retried by ensure_micromamba.
    payload = b"micromamba-retry-ok"
    monkeypatch.delenv("SIMJECTURE_MICROMAMBA", raising=False)
    monkeypatch.delenv("SIMJECTURE_MICROMAMBA_URL", raising=False)
    monkeypatch.setattr(bootstrap.shutil, "which", lambda *_: None)
    monkeypatch.setattr(bootstrap.platform, "system", lambda: "Linux")
    monkeypatch.setattr(bootstrap.platform, "machine", lambda: "x86_64")
    monkeypatch.setattr(bootstrap, "_DOWNLOAD_BACKOFF_SECONDS", 0.0)
    monkeypatch.setitem(
        bootstrap.MICROMAMBA_ASSETS, "x86_64", ("linux-64", hashlib.sha256(payload).hexdigest())
    )
    calls = []

    def flaky_http(url, **kwargs):
        calls.append(url)
        if len(calls) == 1:
            raise http.client.IncompleteRead(b"partial")
        return io.BytesIO(payload)

    monkeypatch.setattr(bootstrap.urllib.request, "urlopen", flaky_http)
    resolved = bootstrap.ensure_micromamba(tmp_path / "rt")
    assert Path(resolved).is_file() and len(calls) == 2


def test_machine_setup_maintenance_no_shell_true_and_input_guards(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert "shell=True" not in MAINTENANCE

    # Valid command still works and captures output cleanly.
    ok = subprocess.run(
        [sys.executable, "-c", MAINTENANCE],
        input=json.dumps({"command": "printf hello", "timeout": 5}),
        text=True,
        capture_output=True,
        check=True,
    )
    parsed = json.loads(ok.stdout)
    assert parsed["ok"] is True and parsed["result"]["stdout"] == "hello"

    # Invalid timeout (None / negative / NaN / bool) or list command must fail cleanly.
    for bad_payload in (
        {"command": ["echo", "hi"], "timeout": 5},
        {"command": "echo hi", "timeout": None},
        {"command": "echo hi", "timeout": -1},
        {"command": "echo hi", "timeout": True},
    ):
        bad = subprocess.run(
            [sys.executable, "-c", MAINTENANCE],
            input=json.dumps(bad_payload),
            text=True,
            capture_output=True,
            check=False,
        )
        assert bad.returncode != 0

    # INSTALL_BACKEND must reject unknown backends instead of silently installing bwrap.
    bad_backend = subprocess.run(
        [sys.executable, "-c", INSTALL_BACKEND],
        input=json.dumps({"backend": "not-a-backend"}),
        text=True,
        capture_output=True,
        check=False,
    )
    assert bad_backend.returncode != 0

    # parse_address rejects conflicting -p and URI port / -l and URI user.
    with pytest.raises(ValueError):
        parse_address("ssh -p 22 root@host.example:2222")
    with pytest.raises(ValueError):
        parse_address("ssh -l alice bob@host.example")

    # hardware() must not crash on malformed nvidia-smi line.
    def fake_run(*args, **kwargs):
        return subprocess.CompletedProcess(args[0], 0, stdout="malformed-warning-line\n", stderr="")

    monkeypatch.setattr("conjecture_solver.machine_setup.subprocess.run", fake_run)
    inv = hardware()
    assert inv["gpu_ids"] == []


def test_deployment_checks_catches_tampered_dependency_runtime_error_and_cooperative_failure(
    tmp_path: Path,
) -> None:
    runtime = tmp_path / "runtime"
    (runtime / "bin").mkdir(parents=True)
    tool = runtime / "bin" / "tool"
    tool.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    tool.chmod(0o755)
    dep = tmp_path / "dep"
    dep.mkdir()
    (dep / "data.txt").write_text("tampered", encoding="utf-8")
    (dep / ".simjecture-source-manifest.json").write_text(
        json.dumps({"data.txt": "0" * 64}), encoding="utf-8"
    )
    cap_dir = tmp_path / "capabilities"
    cap_dir.mkdir()
    cfg = cap_dir / "quantum-espresso-7.4.json"
    cfg.write_text(
        json.dumps(
            {
                "manifest": _base_manifest("quantum-espresso-7.4"),
                "runtime_root": "../runtime",
                "executable": "bin/tool",
                "read_only_mounts": {"/opt/acs-dependencies/data": "../dep"},
            }
        ),
        encoding="utf-8",
    )

    class _FakeManager:
        project_root = tmp_path
        capability_root = cap_dir
        runtime_root = tmp_path / ".runtime"

        def _capability_config_path(self, capability: str) -> Path:
            return cfg

        def _capability_checks(self, capability, *, required, probe, sandbox_failed=False):
            seen.append(sandbox_failed)
            return ([], None)

    seen: list[bool] = []
    checks, inst = capability_checks(
        _FakeManager(),  # type: ignore[arg-type]
        "quantum-espresso-7.4",
        required=True,
        probe=False,
    )
    assert inst is None
    assert checks[0].status is DeploymentCheckStatus.FAIL
    assert "changed" in checks[0].detail

    # doctor() must treat failed core.proot-cooperative / core.execution_backend as sandbox_failed.
    doctor(
        _FakeManager(),  # type: ignore[arg-type]
        profile="quantum-espresso",
        probe=True,
        core_checks_override=[
            _check("core.execution_backend", DeploymentCheckStatus.FAIL, "unknown backend")
        ],
    )
    assert seen == [True]


def test_review_assets_decodes_utf16le_zmx_and_handles_binary_source_views(
    tmp_path: Path,
) -> None:
    zmx_text = "VERS 220101\nNAME Doublet Lens\nUNIT MM\n"
    zmx_bytes = zmx_text.encode("utf-16")  # UTF-16LE with BOM on little-endian Linux
    text, consumed = decode_page(zmx_bytes, len(zmx_bytes))
    assert text == zmx_text
    assert consumed == len(zmx_bytes)
    assert "\x00" not in text and "\ufffd" not in text

    # Paginated read_asset on a frozen UTF-16LE file must also decode cleanly across pages.
    ws = tmp_path / "ws"
    ws.mkdir()
    zmx_file = ws / "lens.zmx"
    zmx_file.write_bytes(zmx_bytes)
    ref = freeze_file(tmp_path, zmx_file, source_root=ws)
    pages = []
    offset = 0
    while True:
        page = read_asset(tmp_path, ref["sha256"], offset=offset, max_bytes=13)
        pages.append(page["content"])
        if page["next_offset"] is None:
            break
        offset = page["next_offset"]
    assert "".join(pages) == zmx_text

    # source_views must decode UTF-16LE inline and not crash on pure binary files.
    bin_file = ws / "mesh.bin"
    bin_bytes = b"\x89PNG\r\n\x1a\n\xff\x00\xfe\x80binary"
    bin_file.write_bytes(bin_bytes)
    bindings = {
        "lens.zmx": hashlib.sha256(zmx_bytes).hexdigest(),
        "mesh.bin": hashlib.sha256(bin_bytes).hexdigest(),
    }
    sources, refs = source_views(tmp_path, ws, bindings, ["lens.zmx", "mesh.bin"])
    assert sources["lens.zmx"] == zmx_text
    assert refs["lens.zmx"]["included_inline"] is True
    assert "mesh.bin" not in sources
    assert refs["mesh.bin"]["included_inline"] is False


def test_research_audit_handles_null_execution_and_notebook_compare_blocks_dir_symlink(
    tmp_path: Path,
) -> None:
    snapshot = {
        "experiments": [
            {"id": "exp_1", "status": "succeeded", "execution": None, "binding": {}},
            {
                "id": "exp_2",
                "status": "succeeded",
                "execution": {"wall_seconds": None},
                "binding": {},
            },
        ],
        "commitments": [],
        "remaining_seconds": 100.0,
        "completed": False,
        "reviews": [],
    }
    manifest = {"deadline": 200.0, "created_at": 100.0}
    findings = study_findings(snapshot, manifest)
    assert findings["execution_counts"]["succeeded"] == 2

    # NotebookService.compare must reject an intermediate directory symlink escaping workspace.
    from conjecture_solver.research_notebook import NotebookService

    outside = tmp_path / "outside"
    outside.mkdir()
    secret = outside / "result.json"
    secret.write_text('{"x": 42}\n', encoding="utf-8")
    digest = hashlib.sha256(secret.read_bytes()).hexdigest()

    study_root = tmp_path / "study"
    ws = study_root / "experiments" / "exp_1" / "workspace"
    ws.mkdir(parents=True)
    (ws / "sub").symlink_to(outside)

    class _FakeNotebook(NotebookService):
        def __init__(self, root: Path) -> None:
            self.root = root

        def _read(self, collection: str, identifier: str):
            return {
                "id": identifier,
                "status": "succeeded",
                "outputs": ["sub/result.json"],
                "artifacts": {"sub/result.json": {"sha256": digest}},
                "binding": {"source": "run.py", "inputs": {"run.py": "0" * 64}},
            }

    nb = _FakeNotebook(study_root)
    with pytest.raises(ValueError):
        nb.compare(["exp_1"], {"x": ["sub/result.json", "x"]})
    # Bare string experiments must also be rejected instead of iterating characters.
    with pytest.raises(ValueError):
        nb.compare("exp_1", {"x": ["sub/result.json", "x"]})


def test_literature_blocks_unsafe_schemes_ssrf_redirects_and_handles_org_authors() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "api.openalex.org":
            return httpx.Response(
                200,
                json={
                    "results": [
                        {
                            "id": "https://openalex.org/W1",
                            "title": "Evil scheme paper",
                            "primary_location": {"landing_page_url": "javascript:alert(1)"},
                            "best_oa_location": {"pdf_url": "file:///etc/passwd"},
                            "publication_year": 2024,
                        },
                        {
                            "id": "https://openalex.org/W2",
                            "title": "Valid paper",
                            "primary_location": {"landing_page_url": "https://example.org/p2"},
                            "publication_year": 99999,
                            "cited_by_count": -5,
                        },
                    ]
                },
            )
        if request.url.host == "api.crossref.org":
            return httpx.Response(
                200,
                json={
                    "message": {
                        "items": [
                            {
                                "DOI": "10.1000/ligo",
                                "title": ["Gravitational wave catalog"],
                                "author": [{"name": "LIGO Scientific Collaboration"}],
                                "URL": "javascript:alert(2)",
                            }
                        ]
                    }
                },
            )
        if request.url.host == "html.duckduckgo.com":
            return httpx.Response(
                200,
                text=(
                    '<a class="result__a" href="https://evilduckduckgo.com/?uddg=https%3A%2F%2Fvictim.example">Spoof</a>'
                    f'<div class="result__snippet">{"x" * 1500}</div>'
                ),
            )
        return httpx.Response(404)

    client = PublicLiteratureSearchClient(
        timeout_seconds=1.0, transport=httpx.MockTransport(handler)
    )
    rec = client.search(
        hypothesis="Test literature sanitization and resilience.",
        query="gravitational wave catalog",
        purpose="Verify sanitization and organizational author handling.",
        max_results=5,
    )
    assert rec.provider_status["crossref"] == "ok:1"
    assert rec.provider_status["openalex"].startswith("ok:")
    assert rec.provider_status["duckduckgo_html"] == "ok:1"
    for src in rec.sources:
        assert src.url.startswith(("http://", "https://"))
        if src.full_text_url is not None:
            assert src.full_text_url.startswith(("http://", "https://"))
    crossref_src = next(s for s in rec.sources if s.provider == "crossref")
    assert crossref_src.authors == ("LIGO Scientific Collaboration",)
    assert crossref_src.url == "https://doi.org/10.1000/ligo"
    web_src = next(s for s in rec.sources if s.provider == "duckduckgo_html")
    assert web_src.url.startswith("https://evilduckduckgo.com/")
    assert web_src.snippet is not None and len(web_src.snippet) <= 1000

    # SSRF redirect to loopback/metadata must be blocked.
    def ssrf_handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "api.openalex.org":
            return httpx.Response(302, headers={"Location": "http://169.254.169.254/latest/meta-data/"})
        return httpx.Response(500)

    ssrf_rec = PublicLiteratureSearchClient(
        timeout_seconds=1.0, transport=httpx.MockTransport(ssrf_handler)
    ).search(
        hypothesis="Test SSRF guard.",
        query="test query",
        purpose="Test SSRF guard.",
        max_results=2,
    )
    assert ssrf_rec.provider_status["openalex"].startswith("error:")

    with pytest.raises(ValueError):
        PublicLiteratureSearchClient(timeout_seconds=float("nan"))
    with pytest.raises(ValueError):
        client.search(hypothesis="h", query="abc", purpose="def", max_results=True)  # type: ignore[arg-type]


def test_proposals_claims_control_and_monitor_edge_cases(tmp_path: Path) -> None:
    # 1. mvp_claims: NaN scalar in evidence doc must fail check cleanly instead of crashing.
    checks = (ClaimEvidenceValidationCheck(json_path="metric", expected_value=1.0),)
    passed, results = evaluate_validation_checks(
        checks, evidence_document={"metric": float("nan")}, evidence_document_error=None
    )
    assert passed is False
    assert results[0].passed is False and results[0].error is not None

    # 2. mvp_claims: compact_summary(max_claims=0) must return empty list, not all claims.
    root = MVPClaim(
        id="claim_root",
        statement="Root hypothesis statement here.",
        kind=ClaimKind.SCIENTIFIC,
        relation=ClaimRelation.ROOT,
        rationale="Root rationale statement here.",
        created_iteration=0,
        updated_iteration=0,
    )
    ledger = MVPClaimLedger(root_hypothesis=root.statement, claims=(root,))
    assert ledger.compact_summary(max_claims=0)["claims"] == []

    # 3. mvp_control: NaN tokens, negative fallback, naive/aware clock, symlink control.
    parsed_usage = parse_usage_payload({"prompt_tokens": float("nan"), "completion_tokens": 5})
    assert parsed_usage["prompt_tokens"] == 0 and parsed_usage["completion_tokens"] == 5
    neg_usage = parse_usage_payload({"prompt_tokens": -100, "completion_tokens": 50})
    assert neg_usage["total_tokens"] == 50
    clock = RunClock(
        started_at=datetime(2026, 1, 1, 0, 0, 0, tzinfo=UTC),
        session_started_at=datetime(2026, 1, 1, 0, 0, 0, tzinfo=UTC),
        last_tick_at=datetime(2026, 1, 1, 0, 0, 0, tzinfo=UTC),
    )
    assert elapsed_from_clock(clock, now=datetime(2026, 1, 1, 0, 0, 10)) == pytest.approx(10.0)
    run_dir = tmp_path / "run"
    (run_dir / "operator_input").mkdir(parents=True)
    outside_ctl = tmp_path / "outside_ctl.json"
    outside_ctl.write_text('{"command": "cancel"}', encoding="utf-8")
    (run_dir / "operator_input" / "control.json").symlink_to(outside_ctl)
    assert read_control(run_dir).command.value == "none"

    # 4. mvp_monitor: NaN/bool guards, max_entries=0, symlink discovery, rapid atomic replace cache.
    assert _as_int(float("nan")) is None and _as_float(float("inf")) is None
    assert _iteration_of({"iteration": True}) is None
    assert "returncode" not in _execution_metrics({"result": {"returncode": True}})
    assert format_duration(float("nan")) == "--:--:--"
    assert format_age(float("inf")) == "unknown"
    assert list_contained_artifacts(run_dir, max_entries=0) == ()

    # Symlink directory must not be followed by discover_recent_runs.
    outside_run = tmp_path / "outside_run"
    outside_run.mkdir()
    (outside_run / "mvp_manifest.json").write_text('{"hypothesis": "outside"}', encoding="utf-8")
    scan_root = tmp_path / "scan"
    scan_root.mkdir()
    (scan_root / "linked_run").symlink_to(outside_run)
    assert discover_recent_runs([scan_root]) == ()

    # Rapid atomic-replace with identical mtime_ns must invalidate MVPRunMonitor sidecar cache.
    mon_dir = tmp_path / "mon"
    mon_dir.mkdir()
    manifest_p = mon_dir / "mvp_manifest.json"
    manifest_p.write_text('{"hypothesis": "v1"}', encoding="utf-8")
    st1 = manifest_p.stat()
    mon = MVPRunMonitor(mon_dir)
    assert mon.snapshot().identity.hypothesis == "v1"
    tmp_f = mon_dir / "mvp_manifest.json.new"
    tmp_f.write_text('{"hypothesis": "v2-updated"}', encoding="utf-8")
    import os

    os.utime(tmp_f, ns=(st1.st_atime_ns, st1.st_mtime_ns))
    tmp_f.replace(manifest_p)
    assert mon.snapshot().identity.hypothesis == "v2-updated"


def test_proposals_rejects_bool_as_fixed_int_and_nan_json() -> None:
    from conjecture_solver.adapters.fake import DeterministicKineticAdapter
    from conjecture_solver.benchmarks.kinetic_sufficiency import build_problem
    from conjecture_solver.campaign import planted_experiment
    from conjecture_solver.llm import CompletionResult, ModelRoute
    from conjecture_solver.models import HypothesisNode, HypothesisOrigin
    from conjecture_solver.proposals import (
        ProposalDraft,
        ProposalGenerator,
        ProposalRejected,
        ProposalRequest,
        planted_proposal_request,
        validate_proposal,
    )

    hypothesis, observable = build_problem()
    exp = planted_experiment()
    req = ProposalRequest(
        **{
            **planted_proposal_request().model_dump(),
            "fixed_parameters": {"wavenumber": 1},
            "fixed_numerical_parameters": {"seed": 1},
        }
    )
    hyp_data = hypothesis.model_dump(mode="json")
    hyp_data["origin"] = HypothesisOrigin.AI.value
    hyp_data["domain"]["fixed_parameters"]["wavenumber"] = True
    exp_data = exp.model_dump(mode="json")
    exp_data["physical_parameters"]["wavenumber"] = True
    exp_data["numerical_parameters"]["seed"] = True
    raw_draft = {
        "hypothesis": hyp_data,
        "observable": observable.model_dump(mode="json"),
        "experiment": exp_data,
        "rationale": "Check strict bool vs int equality.",
        "declared_unknowns": ["nonlinear saturation"],
    }
    with pytest.raises(ValidationError, match="not bool"):
        ProposalDraft.model_validate(raw_draft)

    # Even if pre-constructed via model_construct, validate_proposal rejects bool == int.
    hyp_obj = HypothesisNode.model_validate(
        {
            **hyp_data,
            "domain": {**hyp_data["domain"], "fixed_parameters": {"wavenumber": 1}},
        }
    )
    hyp_obj.domain.fixed_parameters["wavenumber"] = True  # type: ignore[assignment]
    exp_obj = type(exp).model_validate(
        {
            **exp_data,
            "physical_parameters": {**exp_data["physical_parameters"], "wavenumber": 1},
            "numerical_parameters": {**exp_data["numerical_parameters"], "seed": 1},
        }
    )
    exp_obj.physical_parameters["wavenumber"] = True  # type: ignore[assignment]
    exp_obj.numerical_parameters["seed"] = True  # type: ignore[assignment]
    draft = ProposalDraft.model_construct(
        hypothesis=hyp_obj,
        observable=observable,
        experiment=exp_obj,
        rationale="Check strict bool vs int equality.",
        declared_unknowns=("nonlinear saturation",),
    )
    caps = DeterministicKineticAdapter().capabilities()
    val = validate_proposal(req, draft, caps)
    assert val.valid is False
    assert any("wavenumber" in err for err in val.errors)
    assert any("seed" in err for err in val.errors)

    class _NanClient:
        def complete(self, messages, **kwargs):
            return CompletionResult(
                request_id="req-1",
                model="mock",
                route=ModelRoute.DEFAULT,
                route_reason="test",
                finish_reason="stop",
                content='{"x": NaN}',
                usage={},
            )

    gen = ProposalGenerator(client=_NanClient(), capabilities=caps, max_attempts=1)
    with pytest.raises(ProposalRejected):
        gen.generate(req)
    with pytest.raises(ValueError):
        ProposalGenerator(client=_NanClient(), capabilities=caps, max_attempts=True)  # type: ignore[arg-type]
