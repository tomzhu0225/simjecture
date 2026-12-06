"""Self-testing CI governance gate, LPT sharder, JUnit strict audit, and AST lint tests."""

from __future__ import annotations

import copy
import importlib.util
import json
from pathlib import Path
from typing import Any

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]


def _load_script(name: str, rel_path: str) -> Any:
    spec = importlib.util.spec_from_file_location(name, REPO_ROOT / rel_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


CI_SHARD = _load_script("_test_ci_shard_mod", "scripts/ci_shard.py")
CI_RULES = _load_script("_test_ci_rules_mod", "scripts/check_ci_rules.py")


def _clone_workflows(tmp_path: Path) -> Path:
    wf_dir = tmp_path / ".github/workflows"
    wf_dir.mkdir(parents=True, exist_ok=True)
    for name in ("ci.yml", "docs.yml", "release.yml"):
        (wf_dir / name).write_text(
            (REPO_ROOT / ".github/workflows" / name).read_text(encoding="utf-8"),
            encoding="utf-8",
        )
    return tmp_path


def _write_yaml(path: Path, data: dict[str, Any]) -> None:
    path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")


def _load_wf(path: Path) -> dict[str, Any]:
    loaded = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert isinstance(loaded, dict)
    return loaded


def test_live_repo_passes_governance_gate_and_lpt_partition(capsys):
    assert CI_RULES.main(["--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True, payload["errors"]
    assert payload["errors"] == []

    sharder = CI_RULES._load_ci_shard(REPO_ROOT)
    verified = sharder.verify_partitions(
        REPO_ROOT,
        core_shards=4,
        browser_shards=3,
        timings_path=REPO_ROOT / "ci/test_timings.json",
    )
    assert verified["ok"] is True, verified["errors"]
    assert verified["discovered_count"] == verified["assigned_count"] >= 208
    plan = verified["plan"]
    assert plan["projected_ci_wall_seconds"] <= 270.0
    assert plan["max_skew_ratio"] <= 1.20


def test_lpt_sharder_determinism_coverage_and_nonstandard_rejection(tmp_path: Path):
    (tmp_path / "pyproject.toml").write_text(
        '[tool.pytest.ini_options]\ntestpaths = ["tests", "packages/pkg/tests"]\n',
        encoding="utf-8",
    )
    (tmp_path / "tests").mkdir()
    (tmp_path / "packages/pkg/tests").mkdir(parents=True)

    (tmp_path / "tests/test_alpha.py").write_text("def test_a(): assert True\n", encoding="utf-8")
    (tmp_path / "tests/test_beta.py").write_text("def test_b(): assert True\n", encoding="utf-8")
    (tmp_path / "tests/test_gamma.py").write_text("def test_c(): assert True\n", encoding="utf-8")
    (tmp_path / "packages/pkg/tests/test_pkg.py").write_text(
        "def test_p(): assert True\n", encoding="utf-8"
    )
    (tmp_path / "tests/test_ui_browser.py").write_text(
        "def test_ui(): assert True\n", encoding="utf-8"
    )
    (tmp_path / "tests/test_pw_helper.py").write_text(
        "import playwright.sync_api\ndef test_pw(): assert True\n", encoding="utf-8"
    )

    timings_path = tmp_path / "ci/test_timings.json"
    timings_path.parent.mkdir()
    timings_path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "defaults": {"unit_seconds": 5.0, "browser_seconds": 15.0},
                "budgets": dict(CI_SHARD.DEFAULT_BUDGETS),
                "budget_overrides": {},
                "files": {
                    "tests/test_alpha.py": 10.0,
                    "tests/test_beta.py": 10.0,
                    "tests/test_ui_browser.py": 20.0,
                },
            }
        ),
        encoding="utf-8",
    )

    files = CI_SHARD.discover_test_files(tmp_path)
    weights = {f: 10.0 for f in files}
    pack_a = CI_SHARD.pack_lpt(files, weights, 2)
    pack_b = CI_SHARD.pack_lpt(list(reversed(files)), weights, 2)
    assert pack_a == pack_b

    ver = CI_SHARD.verify_partitions(
        tmp_path, core_shards=2, browser_shards=2, timings_path=timings_path
    )
    assert ver["ok"] is True, ver["errors"]
    assert ver["discovered_count"] == 6
    assert ver["plan"]["pools"]["browser"]["file_count"] == 2
    assert ver["plan"]["pools"]["core"]["file_count"] == 4
    # Unrecorded new files are still scheduled with conservative defaults
    assert set(ver["plan"]["unrecorded_files"]) == {
        "packages/pkg/tests/test_pkg.py",
        "tests/test_gamma.py",
        "tests/test_pw_helper.py",
    }

    # Disallowed *_test.py and stray test_*.py outside testpaths fail verification
    (tmp_path / "tests/bad_test.py").write_text("def test_x(): pass\n", encoding="utf-8")
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts/test_stray.py").write_text("def test_s(): pass\n", encoding="utf-8")
    ver_bad = CI_SHARD.verify_partitions(
        tmp_path, core_shards=2, browser_shards=2, timings_path=timings_path
    )
    assert ver_bad["ok"] is False
    assert ver_bad["suffix_tests"] == ["tests/bad_test.py"]
    assert ver_bad["stray_tests"] == ["scripts/test_stray.py"]


@pytest.mark.parametrize(
    ("skip_reason", "should_fail"),
    [
        ("bubblewrap is unavailable on this host", True),
        ("bwrap namespace check failed", True),
        ("Playwright Chromium executable is not installed", True),
        ("Chromium browser missing", True),
        ("Headless EGL library unavailable", True),
        ("Node.js is not installed", True),
        ("installed Lean 4 toolchain required", False),
        ("No local TeX engine available", False),
        ("LaTeX compiler not installed", False),
        ("Windows-only process boundary test", False),
    ],
)
def test_check_junit_ci_strict_skip_policy(
    tmp_path: Path, skip_reason: str, should_fail: bool
):
    xml = tmp_path / "junit.xml"
    xml.write_text(
        '<?xml version="1.0" encoding="utf-8"?>'
        '<testsuite tests="1" time="0.5">'
        '<testcase classname="tests.test_sample" name="test_one" time="0.5">'
        f'<skipped message="{skip_reason}"/>'
        "</testcase></testsuite>",
        encoding="utf-8",
    )
    report = CI_SHARD.check_junit_files([xml], ci_strict=True)
    codes = {err["code"] for err in report["errors"]}
    if should_fail:
        assert report["ok"] is False
        assert "JUNIT-FORBIDDEN-SKIP" in codes
    else:
        assert report["ok"] is True, report["errors"]


def test_check_junit_enforces_test_file_and_shard_budgets(tmp_path: Path):
    xml_over = tmp_path / "over.xml"
    xml_over.write_text(
        '<?xml version="1.0" encoding="utf-8"?>'
        '<testsuite tests="3" time="220.0">'
        '<testcase classname="tests.test_unit" name="test_slow_unit" time="16.5"/>'
        '<testcase classname="tests.test_unit" name="test_more_unit" time="30.0"/>'
        '<testcase classname="tests.test_ui_browser" name="test_slow_ui" time="26.0"/>'
        "</testsuite>",
        encoding="utf-8",
    )
    report = CI_SHARD.check_junit_files([xml_over], ci_strict=True)
    assert report["ok"] is False
    codes = {err["code"] for err in report["errors"]}
    assert {"JUNIT-TEST-BUDGET", "JUNIT-FILE-BUDGET", "JUNIT-SHARD-BUDGET"} <= codes

    # Audited override allows a temporary budget up to cap
    timings = tmp_path / "timings.json"
    timings.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "budgets": dict(CI_SHARD.DEFAULT_BUDGETS),
                "budget_overrides": {
                    "tests/test_unit.py": {"max_seconds": 50.0, "reason": "temp"}
                },
                "files": {},
            }
        ),
        encoding="utf-8",
    )
    xml_ok = tmp_path / "ok.xml"
    xml_ok.write_text(
        '<?xml version="1.0" encoding="utf-8"?>'
        '<testsuite tests="2" time="48.0">'
        '<testcase classname="tests.test_unit" name="test_a" time="24.0"/>'
        '<testcase classname="tests.test_unit" name="test_b" time="24.0"/>'
        "</testsuite>",
        encoding="utf-8",
    )
    ok_report = CI_SHARD.check_junit_files([xml_ok], timings_path=timings, ci_strict=True)
    assert ok_report["ok"] is True, ok_report["errors"]


def _workflow_rule_ids(root: Path) -> set[str]:
    viols = [
        *CI_RULES.check_workflow_security_rules(root),
        *CI_RULES.check_sandbox_and_windows_rules(root),
        *CI_RULES.check_scientific_integrity_rules(root),
        *CI_RULES.check_perf_rules(root),
    ]
    return {v.rule_id for v in viols if v.severity == "error"}


def test_mutated_workflow_catches_security_and_perf_regressions(tmp_path: Path):
    base = _clone_workflows(tmp_path)
    base_ci = _load_wf(base / ".github/workflows/ci.yml")
    base_rel = _load_wf(base / ".github/workflows/release.yml")

    # (a) Unpinned action tag (@v7) & unallowlisted action
    root = _clone_workflows(tmp_path / "case_a")
    ci = copy.deepcopy(base_ci)
    ci["jobs"]["documentation"]["steps"][0]["uses"] = "actions/checkout@v7"
    _write_yaml(root / ".github/workflows/ci.yml", ci)
    assert "CI-SEC-WF-003" in _workflow_rule_ids(root)

    # (b) `${{` inside a run: block
    root = _clone_workflows(tmp_path / "case_b")
    ci = copy.deepcopy(base_ci)
    ci["jobs"]["documentation"]["steps"].append(
        {"name": "Bad", "run": "echo ${{ github.event.pull_request.title }}"}
    )
    _write_yaml(root / ".github/workflows/ci.yml", ci)
    assert "CI-SEC-WF-008" in _workflow_rule_ids(root)

    # (c1) Removed bwrap smoke probe
    root = _clone_workflows(tmp_path / "case_c1")
    ci = copy.deepcopy(base_ci)
    for step in ci["jobs"]["deterministic-core-tests"]["steps"]:
        if isinstance(step, dict) and "bwrap --unshare-all" in str(step.get("run", "")):
            step["run"] = step["run"].replace("bwrap --unshare-all", "echo skipped")
    _write_yaml(root / ".github/workflows/ci.yml", ci)
    assert "CI-SEC-SBX-001" in _workflow_rule_ids(root)

    # (c2) Removed windows-application-boundary
    root = _clone_workflows(tmp_path / "case_c2")
    ci = copy.deepcopy(base_ci)
    del ci["jobs"]["windows-application-boundary"]
    _write_yaml(root / ".github/workflows/ci.yml", ci)
    assert "CI-SEC-SBX-002" in _workflow_rule_ids(root)

    # (d1) Added --skip-confirmation
    root = _clone_workflows(tmp_path / "case_d1")
    ci = copy.deepcopy(base_ci)
    for step in ci["jobs"]["deterministic-core-integration"]["steps"]:
        if isinstance(step, dict) and "search blinded" in str(step.get("run", "")):
            step["run"] = step["run"].replace(
                "search blinded --offline-ai-fixture",
                "search blinded --offline-ai-fixture --skip-confirmation",
            )
    _write_yaml(root / ".github/workflows/ci.yml", ci)
    assert "CI-SEC-SI-001" in _workflow_rule_ids(root)

    # (d2) Removed schemas --check
    root = _clone_workflows(tmp_path / "case_d2")
    ci = copy.deepcopy(base_ci)
    for step in ci["jobs"]["deterministic-core-integration"]["steps"]:
        if isinstance(step, dict) and "schemas --output schemas --check" in str(
            step.get("run", "")
        ):
            step["run"] = step["run"].replace("simjecture schemas --output schemas --check", "true")
    _write_yaml(root / ".github/workflows/ci.yml", ci)
    assert "CI-SEC-SI-001" in _workflow_rule_ids(root)

    # (e) Removed check_ci_rules.py self-invocation
    root = _clone_workflows(tmp_path / "case_e")
    ci = copy.deepcopy(base_ci)
    for step in ci["jobs"]["deterministic-core-integration"]["steps"]:
        if isinstance(step, dict) and "scripts/check_ci_rules.py" in str(step.get("run", "")):
            step["run"] = step["run"].replace(
                "uv run --no-sync python scripts/check_ci_rules.py --verify-pytest-collect",
                "echo removed",
            )
    _write_yaml(root / ".github/workflows/ci.yml", ci)
    assert "CI-SEC-WF-007" in _workflow_rule_ids(root)

    # (f) Bumped timeout-minutes above ceiling
    root = _clone_workflows(tmp_path / "case_f")
    ci = copy.deepcopy(base_ci)
    ci["jobs"]["deterministic-core-tests"]["timeout-minutes"] = 20
    _write_yaml(root / ".github/workflows/ci.yml", ci)
    assert "CI-PERF-001" in _workflow_rule_ids(root)

    # (g) Missing if: always() on deterministic-core gate
    root = _clone_workflows(tmp_path / "case_g")
    ci = copy.deepcopy(base_ci)
    del ci["jobs"]["deterministic-core"]["if"]
    _write_yaml(root / ".github/workflows/ci.yml", ci)
    assert "CI-SEC-WF-007" in _workflow_rule_ids(root)

    # (h) Extra supply-chain checks: write-all, pull_request_target, uvx, release cache
    root = _clone_workflows(tmp_path / "case_h")
    ci = copy.deepcopy(base_ci)
    ci["permissions"] = "write-all"
    ci["on"] = {"pull_request_target": None, "push": {"branches": ["main"]}}
    ci["jobs"]["documentation"]["steps"].append({"name": "uvx", "run": "uvx ruff check ."})
    ci["jobs"]["documentation"]["continue-on-error"] = True
    _write_yaml(root / ".github/workflows/ci.yml", ci)
    rel_wf = copy.deepcopy(base_rel)
    rel_wf["jobs"]["release-lint-and-tag"]["steps"][2]["with"]["enable-cache"] = True
    _write_yaml(root / ".github/workflows/release.yml", rel_wf)
    ids = _workflow_rule_ids(root)
    assert {
        "CI-SEC-WF-001",
        "CI-SEC-WF-002",
        "CI-SEC-WF-004",
        "CI-SEC-WF-005",
        "CI-SEC-WF-008",
    } <= ids


def test_ast_lint_rules_catch_violations_and_ignore_string_literals(tmp_path: Path):
    (tmp_path / "pyproject.toml").write_text(
        '[tool.pytest.ini_options]\ntestpaths = ["tests"]\n', encoding="utf-8"
    )
    tdir = tmp_path / "tests"
    tdir.mkdir()

    # Violating browser test (CI-LINT-001, 002, 003)
    (tdir / "test_bad_browser.py").write_text(
        "\n".join(
            [
                "import time",
                "def test_ui(page):",
                "    time.sleep(0.05)",
                "    page.wait_for_timeout(300)  # ci-rule: allow-wait-for-timeout reason=over",
                "    page.wait_for_timeout(150)",
                "    pw = sync_playwright()",
                "    pw.chromium.launch()",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    # Violating core test (CI-LINT-004, 005)
    (tdir / "test_bad_core.py").write_text(
        "\n".join(
            [
                "import os, time",
                "from pathlib import Path",
                "def test_core():",
                "    time.sleep(0.5)",
                '    os.chdir("/tmp")',
                '    Path("/tmp/bad.txt").write_text("x")',
                '    open("/tmp/bad2.txt", "w").close()',
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    # Clean core & browser tests with embedded fake-worker strings & valid opt-outs
    (tdir / "test_clean_core.py").write_text(
        "\n".join(
            [
                "import time",
                "from pathlib import Path",
                'WORKER_SCRIPT = "import time\\ntime.sleep(60)\\nos.chdir(\'/tmp\')\\n"',
                "def test_ok():",
                "    time.sleep(0.05)",
                '    assert str(Path("/tmp")) == "/tmp"',
                "    time.sleep(0.6)  # ci-rule: allow-sleep reason=real-deadline",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    (tdir / "test_clean_browser.py").write_text(
        "\n".join(
            [
                "def test_ok_ui(page):",
                "    page.wait_for_timeout(150)  # ci-rule: allow-wait-for-timeout reason=settle",
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    viols = CI_RULES.check_test_lint_rules(tmp_path)
    by_file: dict[str, set[str]] = {}
    for v in viols:
        by_file.setdefault(v.path, set()).add(v.rule_id)

    assert {"CI-LINT-001", "CI-LINT-002", "CI-LINT-003"} <= by_file["tests/test_bad_browser.py"]
    assert {"CI-LINT-004", "CI-LINT-005"} <= by_file["tests/test_bad_core.py"]
    assert "tests/test_clean_core.py" not in by_file
    assert "tests/test_clean_browser.py" not in by_file


def test_budget_auto_ratchet_and_web_xss_browser_isolation_guards(tmp_path: Path):
    (tmp_path / "pyproject.toml").write_text(
        '[tool.pytest.ini_options]\ntestpaths = ["tests"]\n', encoding="utf-8"
    )
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests/test_fast.py").write_text("def test_x(): assert True\n", encoding="utf-8")
    (tmp_path / "ci").mkdir()
    (tmp_path / "ci/test_timings.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "budgets": dict(CI_SHARD.DEFAULT_BUDGETS),
                "budget_overrides": {
                    "tests/test_fast.py": {"max_seconds": 80.0, "reason": "stale override"}
                },
                "files": {"tests/test_deleted.py": 1.0, "tests/test_fast.py": 2.0},
            }
        ),
        encoding="utf-8",
    )
    perf_ids = {v.rule_id for v in CI_RULES.check_perf_rules(tmp_path)}
    assert {"CI-PERF-004", "CI-PERF-005"} <= perf_ids

    # Static HTML inline script, dynamic innerHTML, and session-scoped shared context
    static_dir = tmp_path / "src/conjecture_solver/web/static"
    static_dir.mkdir(parents=True)
    (static_dir / "bad.html").write_text("<script>alert(1)</script>", encoding="utf-8")
    (static_dir / "bad.js").write_text("el.innerHTML = userInput;\n", encoding="utf-8")
    (tmp_path / "tests/conftest.py").write_text(
        "import pytest\n"
        "@pytest.fixture(scope='session')\n"
        "def chromium_browser(pw):\n"
        "    return pw.chromium.launch().new_context()\n",
        encoding="utf-8",
    )
    web_ids = {v.rule_id for v in CI_RULES.check_web_and_browser_rules(tmp_path)}
    assert {"CI-SEC-WEB-003", "CI-SEC-WEB-004"} <= web_ids
