"""Fair denominators, pricing uncertainty, trial identity and visible controls."""

import copy
import json
import shutil
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from conjecture_solver.llm_bench import pack as bench_pack
from conjecture_solver.llm_bench.leaderboard import normalize, public_grade, summarize
from conjecture_solver.web.application import SimjectureWebApplication
from tests.conftest import serve_http


@pytest.fixture(scope="module")
def unpacked_csv_energy(tmp_path_factory):
    root = tmp_path_factory.mktemp("csv-energy-raw")
    bench_pack.unpack(root, "csv-energy")
    return root


@pytest.fixture(autouse=True)
def isolate_shipped_results(monkeypatch):
    # Published model runs evolve independently of these synthetic UI fixtures.
    monkeypatch.setattr("conjecture_solver.llm_bench.leaderboard.published_reports", lambda: [])
    monkeypatch.setattr("conjecture_solver.llm_bench.official.dashboard", lambda: None)


def trial(identifier, *, model="deepseek-flash", passed=True, wall=50, budget=180, effort="high"):
    return {
        "schema_version": "0.1.0",
        "pack_version": "0.1.0",
        "task": "csv-energy",
        "task_contract_sha256": "a" * 64,
        "execution_backend": "bubblewrap",
        "passed": passed,
        "checks": [{"passed": passed}],
        "intact_inputs": True,
        "findings_present": True,
        "scientific_claim_approved": False,
        "trial": {
            "trial_id": identifier,
            "model": model,
            "agent": "native",
            "agent_version": "1.0",
            "settings": {"reasoning_effort": effort},
            "wall_seconds": wall,
            "first_verified_completion_seconds": wall if passed else None,
            "input_tokens": 1_000_000,
            "cached_input_tokens": 500_000,
            "cache_write_input_tokens": 0,
            "output_tokens": 10_000,
            "requests_without_usage": 0,
            "max_request_input_tokens": 100_000,
            "comparison": {
                "protocol": "controlled",
                "budget_seconds": budget,
                "hardware": "fixed-cpu",
                "harness_version": "0.5.3rc2",
                "runner_version": "1.0",
                "prompt_sha256": "b" * 64,
                "continuation_policy": "original-deadline-generic",
            },
        },
    }


def row(reports):
    return summarize(reports)["cohorts"][0]["rows"][0]


def test_failures_count_toward_success_cost_and_time():
    success = trial("1")
    failed = trial("2", passed=False, wall=180)
    value = row([success, failed])
    assert value["trials"] == 2 and value["passes"] == 1
    assert value["api_tokens_usd_per_success"] == pytest.approx(2 * 0.165)
    assert value["seconds_per_success"] == 230
    assert value["median_verified_seconds"] == 50
    assert sum(r["wall_seconds"] for r in value["receipts"]) == value["seconds_per_success"]
    assert sum(r["api_token_cost_usd"] for r in value["receipts"]) == pytest.approx(
        value["api_tokens_usd_per_success"]
    )
    assert value["pass_rate_95_interval"][0] < 0.5 < value["pass_rate_95_interval"][1]
    assert value["pareto"] is None and value["provisional"]


def test_late_numerical_pass_counts_as_failure_not_excluded():
    late = trial("late", wall=190)
    value = row([trial("on-time"), late])
    assert value["trials"] == 2 and value["passes"] == 1
    assert value["deadline_misses"] == 1
    assert value["seconds_per_success"] == 240
    assert normalize(late)["numeric_passed"] is True


@pytest.mark.parametrize(
    "field,value",
    [
        ("cached_input_tokens", None),
        ("requests_without_usage", None),
        ("requests_without_usage", 1),
        ("output_tokens", None),
    ],
)
def test_partial_usage_is_unknown_even_when_other_trials_are_complete(field, value):
    unknown = trial("unknown")
    unknown["trial"][field] = value
    result = row([trial("known"), unknown])
    assert result["api_tokens_usd_per_success"] is None
    assert result["trials_without_price"] == 1
    assert result["seconds_per_success"] == 50


def test_openai_cache_writes_and_context_tiers_are_required():
    report = trial("sol", model="gpt-6.1-sol")
    report["trial"]["cache_write_input_tokens"] = 100_000
    assert row([report])["api_tokens_usd_per_success"] == pytest.approx(1.2)
    for field, value in [
        ("cache_write_input_tokens", None),
        ("max_request_input_tokens", None),
        ("max_request_input_tokens", 272001),
    ]:
        missing = copy.deepcopy(report)
        missing["trial"][field] = value
        assert row([missing])["api_tokens_usd_per_success"] is None


def test_reasoning_tokens_are_not_billed_twice_and_subscription_spend_stays_separate():
    report = trial("subscription", model="gemini-3.8-flash")
    before = row([report])["api_tokens_usd_per_success"]
    report["trial"]["reasoning_output_tokens"] = 9000
    report["trial"]["reported_cost_usd"] = 0
    result = row([report])
    assert result["api_tokens_usd_per_success"] == before
    assert result["reported_usd_per_success"] == 0
    assert before > 0


def test_task_budget_hardware_prompt_and_effort_are_kept_separate():
    reports = [trial(str(i)) for i in range(6)]
    reports[1]["trial"]["comparison"]["budget_seconds"] = 900
    reports[2]["trial"]["comparison"]["hardware"] = "other-cpu"
    reports[3]["trial"]["comparison"]["prompt_sha256"] = "c" * 64
    reports[4]["task"] = "rz-diagnostics"
    reports[5]["trial"]["settings"]["reasoning_effort"] = "max"
    cohorts = summarize(reports)["cohorts"]
    assert len(cohorts) == 5
    same = next(c for c in cohorts if len(c["rows"]) == 2)
    assert {r["settings"]["reasoning_effort"] for r in same["rows"]} == {"max", "high"}


def test_pareto_requires_repeats_and_preserves_tied_and_unknown_configurations():
    reports = []
    for model in ["deepseek-flash", "grok-4.7", "gpt-6-astra", "unpriced-model"]:
        reports.extend(trial(f"{model}-{i}", model=model) for i in range(5))
    rows = {r["model"]: r for r in summarize(reports)["cohorts"][0]["rows"]}
    assert rows["deepseek-flash"]["pareto"] is True
    assert rows["grok-4.7"]["pareto"] is False
    assert rows["gpt-6-astra"]["pareto"] is False
    assert rows["unpriced-model"]["pareto"] is None
    assert rows["unpriced-model"]["pareto_quality_time"] is True
    tied = [trial(f"same-{i}", effort="max") for i in range(5)]
    assert all(r["pareto"] for r in summarize(reports[:5] + tied)["cohorts"][0]["rows"])


def test_same_trial_is_not_counted_twice_and_conflicting_receipts_are_rejected():
    report = trial("same")
    result = summarize([report, report])
    assert result["duplicates_ignored"] == 1
    assert result["cohorts"][0]["rows"][0]["trials"] == 1
    altered = copy.deepcopy(report)
    altered["trial"]["model"] = "grok-4.7"
    with pytest.raises(ValueError, match="Conflicting"):
        summarize([report, altered])


def test_private_fields_are_excluded_and_exploratory_runs_remain_unranked():
    report = trial("safe")
    report["trial"]["settings"]["api_key"] = "private-key-value"
    report["verified_plot_data"] = {"secret": "private-key-value"}
    report["error"] = "/private/user/workspace"
    cleaned = public_grade(report)
    assert "private" not in json.dumps(cleaned)
    assert normalize(cleaned) == normalize(report)
    assert "private" not in json.dumps(summarize([report]))
    report["trial"]["comparison"]["protocol"] = "exploratory"
    result = summarize([report])
    assert not result["cohorts"] and result["unranked"][0]["passed"]


def test_invalidated_qualification_is_preserved_but_never_ranked():
    report = trial("invalidated")
    report["trial"]["invalidated_reason"] = "Ambiguous legacy radius definition"
    exported = public_grade(report)
    data = summarize([exported])
    assert not data["cohorts"]
    assert "Ambiguous legacy radius definition" in data["unranked"][0]["issues"][0]


def test_cli_downloaded_bundle_round_trip(tmp_path, capsys):
    from conjecture_solver.llm_bench.pack import cli

    path = tmp_path / "grades.json"
    output = tmp_path / "summary.json"
    reports = [public_grade(trial("one")), public_grade(trial("two", passed=False))]
    path.write_text(json.dumps({"reports": reports}))
    args = SimpleNamespace(
        bench_command="leaderboard", reports=[path], minimum_trials=5, output=output
    )
    assert cli(args) == 0
    assert json.loads(output.read_text()) == summarize(reports)
    assert json.loads(capsys.readouterr().out)["cohorts"][0]["rows"][0]["trials"] == 2


def test_shipped_audit_supersedes_older_import_of_same_grade(tmp_path, monkeypatch):
    from conjecture_solver.web.workspace import Workspace

    original = trial("qualification", passed=False)
    revised = copy.deepcopy(original)
    revised["trial"]["invalidated_reason"] = "Verifier qualification defect"
    monkeypatch.setattr(
        "conjecture_solver.llm_bench.leaderboard.published_reports", lambda: [public_grade(revised)]
    )
    workspace = Workspace(tmp_path)
    workspace.import_benchmark_reports({"reports": [original]})
    result = workspace.benchmark_catalogue()["leaderboard"]
    assert not result["cohorts"]
    assert "Verifier qualification defect" in result["unranked"][0]["issues"][0]


def test_community_bundles_are_sanitized_and_separate_from_owned_trials(tmp_path, monkeypatch):
    from conjecture_solver.llm_bench.leaderboard import community_reports

    monkeypatch.setattr("conjecture_solver.llm_bench.leaderboard.COMMUNITY_RESULTS_ROOT", tmp_path)
    record = trial("community")
    record["trial"]["settings"]["api_key"] = "never-publish-this"
    (tmp_path / "submission.json").write_text(json.dumps({"reports": [record]}))
    imported = community_reports()
    assert "never-publish-this" not in json.dumps(imported)
    summary = summarize([trial("owned"), *imported])
    assert len(summary["cohorts"]) == 2
    assert {c["scope"]["protocol"] for c in summary["cohorts"]} == {
        "controlled",
        "community-controlled",
    }


def test_custom_model_launch_freezes_private_config_and_exports_only_progress(
    tmp_path, monkeypatch
):
    from conjecture_solver.web.workspace import Workspace, load

    workspace = Workspace(tmp_path / ".workspace")
    workspace.root.mkdir()
    workspace.save_api({"base_url": "https://provider.example/v1", "api_key": "private-key"})
    launched = []
    monkeypatch.setattr(
        "conjecture_solver.web.workspace.spawn",
        lambda command, directory, log: launched.append(command) or {},
    )
    result = workspace.start_benchmark_campaign(
        {
            "backend": "builtin",
            "model": "my/custom-model",
            "repeats": 2,
            "tasks": ["csv-energy"],
        }
    )
    directory = workspace.root / "benchmark-campaigns" / result["id"]
    assert load(directory / "provider.json")["api_key"] == "private-key"
    assert "private-key" not in json.dumps(load(directory / "models.json"))
    assert (directory / "provider.json").stat().st_mode & 0o777 == 0o600
    assert "--repeats" in launched[0]
    assert "private-key" not in json.dumps(workspace.benchmark_campaigns())


@pytest.mark.parametrize("value", [-1, float("nan"), float("inf"), True, 10**400])
def test_invalid_measurements_are_rejected(value):
    report = trial("invalid")
    report["trial"]["wall_seconds"] = value
    with pytest.raises(ValueError, match="measurements"):
        summarize([report])


def test_forged_pass_and_historical_task_are_rejected():
    report = trial("forged")
    report["checks"][0]["passed"] = False
    with pytest.raises(ValueError, match="Inconsistent"):
        summarize([report])
    report["task"] = "previous-live-flash-pilot"
    with pytest.raises(ValueError, match="historical pilot"):
        summarize([report])


def test_published_historical_observations_do_not_populate_ranked_cohorts():
    data = summarize([])
    assert len(data["historical_pilot"]["observations"]) == 6
    assert not data["cohorts"] and not data["unranked"]


def test_import_http_replays_do_not_inflate_trials_and_export_has_no_private_settings(tmp_path):
    app = SimjectureWebApplication(scan_roots=(tmp_path,), runs_root=tmp_path / "runs")
    with serve_http(app) as base, httpx.Client(base_url=base) as client:
        token = client.get("/api/workspace/bootstrap").json()["control_token"]
        headers = {"X-Simjecture-Token": token}
        report = trial("imported")
        report["trial"]["settings"]["api_key"] = "do-not-export"
        for _ in range(2):
            response = client.post(
                "/api/workspace/import-benchmark-reports",
                headers=headers,
                json={"reports": [report]},
            )
            assert response.status_code == 200, response.text
        result = client.get("/api/workspace/benchmarks").json()
        assert result["imported_trials"] == 1
        assert result["leaderboard"]["cohorts"][0]["rows"][0]["trials"] == 1
        assert "do-not-export" not in json.dumps(result)
        # A full campaign bundle exceeds the normal 64 KiB control-request limit.
        bundle = [trial(f"bulk-{i}") for i in range(101)]
        assert len(json.dumps({"reports": bundle}).encode()) > 64 * 1024
        response = client.post(
            "/api/workspace/import-benchmark-reports",
            headers=headers,
            json={"reports": bundle},
        )
        assert response.status_code == 200, response.text
        assert client.get("/api/workspace/benchmarks").json()["imported_trials"] == 102


def test_gui_grade_uses_actual_turn_identity_and_marks_unaccounted_turns_unknown(
    tmp_path, monkeypatch, unpacked_csv_energy
):
    from conjecture_solver.web.workspace import load, put

    real_unpack = bench_pack.unpack

    def fast_unpack(root, task):
        if task != "csv-energy":
            return real_unpack(root, task)
        target = Path(root)
        shutil.copytree(unpacked_csv_energy, target, dirs_exist_ok=True)
        return {name: target / name for name in ("n64", "n128")}

    monkeypatch.setattr(bench_pack, "unpack", fast_unpack)
    app = SimjectureWebApplication(scan_roots=(tmp_path,), runs_root=tmp_path / "runs")
    workspace = app.workspace
    project = workspace.prepare_benchmark({"task": "csv-energy"})
    directory = workspace.directory(project["id"])
    selected = load(directory / "project.json")
    selected["agent"] = {"backend": "codex", "model": "gpt-6.1-sol"}
    put(directory / "project.json", selected)
    turn = directory / "turns/1000000000"
    turn.mkdir()
    put(
        turn / "request.json",
        {
            "message": "test fixture",
            "created_at": 1,
            "agent": {"backend": "builtin", "model": "deepseek-flash", "reasoning_effort": "high"},
        },
    )
    event = {
        "type": "provider_request",
        "request_id": "fixture",
        "status": "finished",
        "usage": {"input_tokens": 1000, "output_tokens": 10, "cached_input_tokens": 900},
    }
    (turn / "events.jsonl").write_text(json.dumps(event) + "\n")
    report = workspace.grade_benchmark({"project": project["id"]})
    assert report["trial"]["model"] == "deepseek-flash"
    assert report["trial"]["input_tokens"] == 1000
    assert report["trial"]["cached_input_tokens"] == 900
    assert report["trial"]["reasoning_output_tokens"] is None
    missing = directory / "turns/2000000000"
    missing.mkdir()
    put(missing / "request.json", load(turn / "request.json"))
    report = workspace.grade_benchmark({"project": project["id"]})
    assert report["trial"]["input_tokens"] is None
    assert report["trial"]["requests_without_usage"] is None
    other = load(missing / "request.json")
    other["agent"]["model"] = "gpt-6-astra"
    put(missing / "request.json", other)
    assert workspace.grade_benchmark({"project": project["id"]})["trial"]["model"] == "mixed-models"


def test_browser_leaderboard_import_chart_filter_and_export(
    tmp_path, monkeypatch, chromium_browser
):
    from playwright.sync_api import expect

    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex"))
    app = SimjectureWebApplication(scan_roots=(tmp_path,), runs_root=tmp_path / "runs")
    errors = []
    with serve_http(app) as base:
        context = chromium_browser.new_context(viewport={"width": 1440, "height": 1100})
        try:
            page = context.new_page()
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.goto(f"{base}/workspace#benchmarks")
            page.locator("#benchmark-run").click()
            expect(page.locator(".benchmark-run-dialog")).to_be_visible()
            page.get_by_label("Model ID · suggestions or your own").fill("custom-provider-model")
            page.get_by_role("button", name="Cancel", exact=True).click()
            expect(page.locator("#benchmark-leaderboard")).to_contain_text(
                "Start your first comparison"
            )
            page.locator("#benchmark-pricing summary").click()
            expect(page.locator("#benchmark-price-table")).to_contain_text("gpt-6.1-sol")
            assert (
                page.locator("#benchmark-history, #benchmark-unranked, #benchmark-chart").count()
                == 0
            )
            records = [trial(f"deepseek-{i}") for i in range(5)]
            records += [trial(f"grok-{i}", model="grok-4.7") for i in range(5)]
            records += [trial("other", budget=900)]
            for record in records:
                record["pack_version"] = "0.3.0"
            records += [trial("older-qualification")]
            page.locator("#benchmark-import-files").set_input_files(
                [
                    {
                        "name": f"{i}.json",
                        "mimeType": "application/json",
                        "buffer": json.dumps(r).encode(),
                    }
                    for i, r in enumerate(records)
                ]
            )
            expect(page.locator("#benchmark-overview")).to_contain_text("11")
            picker = page.locator("#benchmark-cohort")
            group = next(o for o in picker.locator("option").all() if "180s" in o.inner_text())
            picker.select_option(group.get_attribute("value"))
            expect(page.locator("#benchmark-leaderboard")).to_contain_text("Pareto frontier")
            assert page.locator("#benchmark-tradeoff svg circle").count() == 2
            page.locator("#benchmark-tradeoff svg circle").first.click()
            assert page.locator(".benchmark-highlight").count() == 1
            with page.expect_download() as info:
                page.locator("#benchmark-export").click()
            exported = json.loads(Path(info.value.path()).read_text())
            assert len(exported["cohorts"]) == 2
            for theme, width in [("dark", 1440), ("light", 390)]:
                page.evaluate("theme=>document.documentElement.dataset.theme=theme", theme)
                page.set_viewport_size({"width": width, "height": 1100})
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
            assert not errors
        finally:
            context.close()


def test_public_custom_results_exclude_owned_and_older_grades(tmp_path, monkeypatch):
    from conjecture_solver.web.workspace import Workspace

    owned = trial("owned")
    owned["pack_version"] = "0.3.0"
    monkeypatch.setattr(
        "conjecture_solver.llm_bench.leaderboard.published_reports", lambda: [owned]
    )
    custom = trial("custom")
    custom["pack_version"] = "0.3.0"
    older = trial("old-qualification")
    workspace = Workspace(tmp_path / "workspace")
    workspace.import_benchmark_reports({"reports": [owned, custom, older]})
    result = workspace.benchmark_catalogue()
    rows = [r for c in result["local_leaderboard"]["cohorts"] for r in c["rows"]]
    assert sum(r["trials"] for r in rows) == 1
    assert len(result["grade_reports"]) == 3
    assert {r["trial"]["trial_id"] for r in result["grade_reports"]} == {
        "owned",
        "custom",
        "old-qualification",
    }
