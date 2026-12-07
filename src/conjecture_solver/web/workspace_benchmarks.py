"""Benchmark catalogue, campaign runner, and grading mixin for ``web.workspace``."""

from __future__ import annotations

import json
import re
import sys
import threading
import uuid
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ..llm_bench import leaderboard as _leaderboard_mod
from ..llm_bench import official as _official_mod
from .workspace_io import (
    text,
    ws_alive,
    ws_load,
    ws_private_json,
    ws_put,
    ws_shutil,
    ws_spawn,
)

if TYPE_CHECKING:
    from .workspace_io import _WorkspaceHost

    _BenchmarkBase = _WorkspaceHost
else:
    _BenchmarkBase = object

_DEFAULT_PUBLISHED_REPORTS = _leaderboard_mod.published_reports
_DEFAULT_NORMALIZE = _leaderboard_mod.normalize
_DEFAULT_PUBLIC_GRADE = _leaderboard_mod.public_grade
_DEFAULT_SUMMARIZE = _leaderboard_mod.summarize
_DEFAULT_OFFICIAL_DASHBOARD = _official_mod.dashboard

_BENCHMARK_CACHE_LOCK = threading.Lock()
_OFFICIAL_DASHBOARD_CACHE: tuple[tuple[Any, ...], Any] | None = None
_PUBLISHED_BUNDLE_CACHE: tuple[tuple[str, int, int, int] | None, dict[str, Any]] | None = None


def _cached_official_dashboard(dashboard_fn: Any) -> Any:
    global _OFFICIAL_DASHBOARD_CACHE
    if dashboard_fn is not _DEFAULT_OFFICIAL_DASHBOARD:
        return dashboard_fn()
    bundle_key = _leaderboard_mod._file_cache_key(
        _official_mod.RESULTS / f"{_official_mod.EDITION}.json"
    )
    ledger_key = _leaderboard_mod._file_cache_key(
        _official_mod.RESULTS / f"{_official_mod.EDITION}-valuation.json"
    )
    cache_key = (_official_mod.EDITION, bundle_key, ledger_key)
    with _BENCHMARK_CACHE_LOCK:
        cached = _OFFICIAL_DASHBOARD_CACHE
        if cached is not None and cached[0] == cache_key:
            return _leaderboard_mod._clone_json(cached[1])
    result = dashboard_fn()
    with _BENCHMARK_CACHE_LOCK:
        _OFFICIAL_DASHBOARD_CACHE = (cache_key, _leaderboard_mod._clone_json(result))
    return result


def _cached_published_bundle() -> dict[str, Any]:
    global _PUBLISHED_BUNDLE_CACHE
    file_key, published = _leaderboard_mod._published_reports_cached()
    with _BENCHMARK_CACHE_LOCK:
        cached = _PUBLISHED_BUNDLE_CACHE
        if cached is not None and cached[0] == file_key:
            return cached[1]
    by_key: dict[str, tuple[dict[str, Any], dict[str, Any], dict[str, Any]]] = {}
    for report in published:
        value = _DEFAULT_NORMALIZE(report)
        key = value["trial_key"] or value["report_sha256"]
        by_key[key] = (report, value, _DEFAULT_PUBLIC_GRADE(report))
    normalized_values = [entry[1] for entry in by_key.values()]
    bundle = {
        "published_count": len(published),
        "by_key": by_key,
        "owned_keys": frozenset(by_key),
        "leaderboard": _leaderboard_mod._summarize_normalized(normalized_values),
        "empty_leaderboard": _leaderboard_mod._summarize_normalized([]),
        "grade_reports": [entry[2] for entry in by_key.values()],
    }
    with _BENCHMARK_CACHE_LOCK:
        _PUBLISHED_BUNDLE_CACHE = (file_key, bundle)
    return bundle


class BenchmarkWorkspaceMixin(_BenchmarkBase):
    """Simjecture Bench catalogues, timed campaigns, imports, and local grading."""

    def benchmark_catalogue(self) -> dict[str, Any]:
        from ..llm_bench.leaderboard import (
            community_reports,
            normalize,
            public_grade,
            published_reports,
            summarize,
        )
        from ..llm_bench.official import dashboard
        from ..llm_bench.pack import catalogue

        result: dict[str, Any] = catalogue() | {
            "projects": [
                {
                    "id": p["id"],
                    "name": p["name"],
                    "benchmark": p["benchmark"],
                    "grade": {
                        k: v
                        for k, v in ws_load(Path(p["path"]) / "benchmark-grade.json").items()
                        if k != "verified_plot_data"
                    },
                }
                for p in self.projects()
                if p.get("benchmark")
            ]
        }
        imported_paths = list((self.root / "benchmark-reports").glob("*.json"))
        community = community_reports()
        use_fast_published = (
            published_reports is _DEFAULT_PUBLISHED_REPORTS
            and normalize is _DEFAULT_NORMALIZE
            and public_grade is _DEFAULT_PUBLIC_GRADE
            and summarize is _DEFAULT_SUMMARIZE
        )
        has_local_grades = any(bool(project["grade"]) for project in result["projects"])
        if use_fast_published and not imported_paths and not community and not has_local_grades:
            bundle = _cached_published_bundle()
            result["leaderboard"] = _leaderboard_mod._clone_json(bundle["leaderboard"])
            result["local_leaderboard"] = _leaderboard_mod._clone_json(bundle["empty_leaderboard"])
            result["official"] = _cached_official_dashboard(dashboard)
            result["imported_trials"] = 0
            result["campaigns"] = self.benchmark_campaigns()
            result["published_trials"] = bundle["published_count"]
            result["community_trials"] = 0
            result["grade_reports"] = _leaderboard_mod._clone_json(bundle["grade_reports"])
            return result

        reports: dict[str, dict[str, Any]] = {p.stem: ws_load(p) for p in imported_paths}
        normalized_cache: dict[int, dict[str, Any]] = {}
        public_grade_cache: dict[int, dict[str, Any]] = {}

        def _cached_normalize(report: dict[str, Any]) -> dict[str, Any]:
            report_id = id(report)
            cached = normalized_cache.get(report_id)
            if cached is None:
                cached = normalize(report)
                normalized_cache[report_id] = cached
            return cached

        owned_keys: set[str] = set()
        if use_fast_published:
            bundle = _cached_published_bundle()
            published_count = bundle["published_count"]
            for key, (report, value, grade_item) in bundle["by_key"].items():
                owned_keys.add(key)
                reports[key] = report
                normalized_cache[id(report)] = value
                public_grade_cache[id(report)] = grade_item
        else:
            published = published_reports()
            published_count = len(published)
            for report in published:
                value = _cached_normalize(report)
                key = value["trial_key"] or value["report_sha256"]
                owned_keys.add(key)
                # A shipped audit supersedes an earlier local copy of that host grade.
                reports[key] = report
        for report in community:
            value = _cached_normalize(report)
            reports.setdefault(value["trial_key"] or value["report_sha256"], report)
        for project in result["projects"]:
            report = project["grade"]
            if report:
                value = _cached_normalize(report)
                key = value["trial_key"] or value["report_sha256"]
                if key not in owned_keys:
                    reports[key] = report
        report_values = list(reports.values())
        if use_fast_published:
            result["leaderboard"] = _leaderboard_mod._summarize_normalized(
                [_cached_normalize(report) for report in report_values]
            )
        else:
            result["leaderboard"] = summarize(report_values)
        # Public custom-model results contain current-pack local/community trials.
        # Owned grades and earlier qualifications remain in the audit download.
        local_reports: list[dict[str, Any]] = []
        local_normalized: list[dict[str, Any]] = []
        for report in report_values:
            value = _cached_normalize(report)
            identity = value["trial_key"] or value["report_sha256"]
            if identity not in owned_keys and report.get("pack_version") == result["version"]:
                local_reports.append(report)
                local_normalized.append(value)
        result["local_leaderboard"] = (
            _leaderboard_mod._summarize_normalized(local_normalized)
            if use_fast_published
            else summarize(local_reports)
        )
        result["official"] = _cached_official_dashboard(dashboard)
        result["imported_trials"] = len(imported_paths)
        result["campaigns"] = self.benchmark_campaigns()
        result["published_trials"] = published_count
        result["community_trials"] = len(community)
        result["grade_reports"] = [
            _leaderboard_mod._clone_json(public_grade_cache[id(report)])
            if id(report) in public_grade_cache
            else public_grade(report)
            for report in report_values
        ]
        return result

    def benchmark_campaigns(self) -> list[dict[str, Any]]:
        """Read host-created progress manifests without publishing traces or paths."""
        campaigns: list[dict[str, Any]] = []
        for record in sorted((self.root / "benchmark-campaigns").glob("*/campaign.json"))[-30:]:
            info = ws_load(record)
            root = Path(info.get("directory", record.parent))
            plan = ws_load(root / "plan.json")
            states = [ws_load(path) for path in (root / "trials").glob("*/state.json")]
            errors = ws_load(root / "runner-errors.json", [])
            done = sum(
                s.get("status") in {"passed", "failed", "blocked", "cancelled"} for s in states
            )
            campaigns.append(
                {
                    "id": record.parent.name,
                    "name": info.get("name", "Custom model trials"),
                    "total": plan.get("trials", 0),
                    "finished": done,
                    "running": [s.get("model") for s in states if s.get("status") == "running"],
                    "blocked": [s.get("model") for s in states if s.get("status") == "blocked"],
                    "passed": sum(s.get("status") == "passed" for s in states),
                    "runner_errors": len(errors),
                    "stopped_reason": info.get("stopped_reason"),
                    "active": not info.get("stopped_reason")
                    and (
                        ws_alive(info.get("process"))
                        if info.get("process")
                        else done < plan.get("trials", 0)
                    ),
                }
            )
        return campaigns

    def start_benchmark_campaign(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Launch the same timed CLI runner for any operator-selected model ID."""
        from ..llm_bench.pack import TASKS

        backend = text(payload, "backend", 30)
        model = text(payload, "model", 160)
        effort = text(payload, "reasoning_effort", 20)
        if backend not in {"builtin", "codex", "codex-glm", "grok", "agy"} or not model:
            raise ValueError("Choose a coding agent and exact model ID")
        if not re.fullmatch(r"[\w./:@+-]{1,160}", model):
            raise ValueError("Use an exact model identifier without whitespace")
        if effort not in {"", "low", "medium", "high", "xhigh", "max", "ultra"}:
            raise ValueError("Unknown reasoning effort")
        if backend != "builtin" and not ws_shutil().which(backend):
            raise ValueError(f"{backend} is not installed on this machine")
        tasks = payload.get("tasks", list(TASKS))
        if not isinstance(tasks, list) or not tasks or any(t not in TASKS for t in tasks):
            raise ValueError("Choose at least one benchmark task")
        repeats, workers = payload.get("repeats", 5), payload.get("workers", 1)
        if (
            type(repeats) is not int
            or not 1 <= repeats <= 20
            or type(workers) is not int
            or not 1 <= workers <= 8
        ):
            raise ValueError("Choose 1-20 repetitions and 1-8 parallel trials")
        config: dict[str, Any] = {
            "id": "custom",
            "backend": backend,
            "model": model,
            "effort": effort or None,
        }
        if backend == "builtin" and not self.api_config().get("base_url"):
            raise ValueError("Add an API endpoint in Settings before running API trials")
        with self.lock():
            identifier = uuid.uuid4().hex
            directory = self.root / "benchmark-campaigns" / identifier
            directory.mkdir(parents=True, mode=0o700)
            if backend == "builtin":
                provider = directory / "provider.json"
                ws_private_json(
                    provider,
                    self.api_config() | {"reasoning_effort": effort or None},
                )
                config["provider_config"] = str(provider)
            ws_private_json(directory / "models.json", [config])
            process = ws_spawn(
                [
                    sys.executable,
                    "-m",
                    "conjecture_solver",
                    "llm-benchmark",
                    "run",
                    "--config",
                    str(directory / "models.json"),
                    "--output",
                    str(directory),
                    "--workspace",
                    str(self.root),
                    "--repeats",
                    str(repeats),
                    "--workers",
                    str(workers),
                    "--tasks",
                    *tasks,
                ],
                self.root,
                directory / "runner.log",
            )
            ws_private_json(
                directory / "campaign.json",
                {
                    "name": f"{backend} / {model}",
                    "process": process,
                },
            )
        return {"id": identifier, "message": "Timed trials started; grades appear automatically."}

    def import_benchmark_reports(self, payload: dict[str, Any]) -> dict[str, Any]:
        from ..llm_bench.leaderboard import normalize, public_grade

        reports = payload.get("reports")
        if not isinstance(reports, list) or not 0 < len(reports) <= 1000:
            raise ValueError("Import between 1 and 1000 host grade reports")
        validated = [(normalize(report), public_grade(report)) for report in reports]
        with self.lock():
            (self.root / "benchmark-reports").mkdir(exist_ok=True, mode=0o700)
            for value, report in validated:
                key = value["trial_key"] or value["report_sha256"]
                ws_put(self.root / "benchmark-reports" / f"{key}.json", report)
        return {
            "imported": len(validated),
            "note": "Existing grades for the same trial are replaced.",
        }

    def prepare_benchmark(self, payload: dict[str, Any]) -> dict[str, Any]:
        from ..llm_bench.pack import PACK_VERSION, TASKS, prepare, validate_task

        task = payload.get("task")
        validate_task(task)
        task_name = str(task)
        project = self.create({"name": f"Bench: {TASKS[task_name]['title']}"})
        directory = self.directory(project["id"])
        prepare(task_name, directory / "files/benchmark")
        with self.lock():
            record = ws_load(directory / "project.json")
            record["benchmark"] = {"task": task_name, "pack_version": PACK_VERSION}
            ws_put(directory / "project.json", record)
        return self.project(project["id"])


    def grade_benchmark(self, payload: dict[str, Any]) -> dict[str, Any]:
        from ..llm_bench.pack import PACK_VERSION, grade, render_verified_plots

        identifier = payload.get("project")
        directory = self.directory(identifier)
        if self._is_project_running(directory):
            raise ValueError("Wait for the benchmark agent to finish before grading")
        project = ws_load(directory / "project.json")
        specification = project.get("benchmark") or {}
        if specification.get("pack_version") != PACK_VERSION:
            raise ValueError("No compatible benchmark prepared in this conversation")
        from ..provider_usage import TOKEN_FIELDS, request_accounting

        agents: list[dict[str, Any]] = []
        accounts: list[dict[str, Any]] = []
        for turn in sorted((directory / "turns").iterdir()):
            if not turn.is_dir() or turn.is_symlink():
                continue
            request = ws_load(turn / "request.json")
            if request.get("agent"):
                agents.append(
                    {
                        key: request["agent"].get(key)
                        for key in (
                            "backend",
                            "model",
                            "reasoning_effort",
                        )
                    }
                )
            account = request_accounting(turn / "events.jsonl")
            if request.get("agent") or account:
                accounts.append(account or {})
        configurations = {json.dumps(agent, sort_keys=True) for agent in agents}
        used = agents[0] if len(configurations) == 1 else {}
        metadata: dict[str, Any] = {
            "model": "mixed-models" if len(configurations) > 1 else used.get("model"),
            "agent": "mixed-agents" if len(configurations) > 1 else used.get("backend"),
            "settings": {"reasoning_effort": used.get("reasoning_effort")},
            "comparison": {"protocol": "exploratory"},
        }
        for key in (*TOKEN_FIELDS, "requests_without_usage"):
            complete = bool(accounts) and all(account.get(key) is not None for account in accounts)
            if key == "cached_input_tokens":
                complete &= all(account.get("cache_usage_complete") for account in accounts)
            if key == "reasoning_output_tokens":
                complete &= all(account.get("reasoning_usage_complete") for account in accounts)
            metadata[key] = sum(account[key] for account in accounts) if complete else None
        report = grade(
            specification["task"],
            directory / "files/benchmark",
            backend=self.execution["backend"],
            metadata=metadata,
        )
        ws_put(directory / "benchmark-grade.json", report)
        render_verified_plots(
            specification["task"],
            directory / "files/benchmark",
            report,
            directory / "files/benchmark/verified-plots",
        )
        return {k: v for k, v in report.items() if k != "verified_plot_data"}
