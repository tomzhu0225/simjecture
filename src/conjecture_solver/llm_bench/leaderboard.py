"""Task-scoped comparisons; unknown measurements never become free successes."""

from __future__ import annotations

import copy
import json
import math
import statistics
import threading
from collections import defaultdict
from pathlib import Path
from typing import Any

from .pricing import HISTORICAL_PILOT, PRICES, PRICING_DATE, token_cost
from .schema import (
    COHORT_FIELDS,
    TOKEN_FIELDS,
    fingerprint,
    label,
    measurement,
    normalize,
    public_grade,
)

__all__ = [
    "COHORT_FIELDS",
    "COMMUNITY_RESULTS_ROOT",
    "HISTORICAL_PILOT",
    "PRICES",
    "PRICING_DATE",
    "PUBLISHED_RESULTS_PATH",
    "TOKEN_FIELDS",
    "community_reports",
    "fingerprint",
    "label",
    "measurement",
    "normalize",
    "public_grade",
    "published_reports",
    "summarize",
    "token_cost",
    "wilson",
]

PUBLISHED_RESULTS_PATH = Path(__file__).with_name("results") / "owned-2026-10-01.json"
COMMUNITY_RESULTS_ROOT = Path(__file__).with_name("results") / "community"

_PUBLISHED_CACHE_LOCK = threading.Lock()
_PUBLISHED_CACHE: tuple[tuple[str, int, int, int], list[dict[str, Any]]] | None = None
_COMMUNITY_CACHE_LOCK = threading.Lock()
_COMMUNITY_CACHE: tuple[tuple[tuple[str, int, int, int], ...], list[dict[str, Any]]] | None = None


def _clone_json(value: Any) -> Any:
    value_type = type(value)
    if (
        value is None
        or value_type is str
        or value_type is int
        or value_type is float
        or value_type is bool
    ):
        return value
    if value_type is dict:
        return {k: _clone_json(v) for k, v in value.items()}
    if value_type is list:
        return [_clone_json(item) for item in value]
    if value_type is tuple:
        return tuple(_clone_json(item) for item in value)
    return copy.deepcopy(value)


def _file_cache_key(path: Path) -> tuple[str, int, int, int] | None:
    try:
        resolved = path.resolve(strict=True)
        if not resolved.is_file():
            return None
        st = resolved.stat()
    except OSError:
        return None
    return (str(resolved), st.st_mtime_ns, st.st_size, st.st_ino)


def _published_reports_cached() -> tuple[tuple[str, int, int, int] | None, list[dict[str, Any]]]:
    """Return stat-keyed cached shipped reports; callers must not mutate the result."""
    global _PUBLISHED_CACHE
    path = PUBLISHED_RESULTS_PATH
    key = _file_cache_key(path)
    if key is None:
        return None, []
    with _PUBLISHED_CACHE_LOCK:
        cached = _PUBLISHED_CACHE
        if cached is not None and cached[0] == key:
            return key, cached[1]
    reports = json.loads(path.read_text())["reports"]
    with _PUBLISHED_CACHE_LOCK:
        _PUBLISHED_CACHE = (key, reports)
    return key, reports


def published_reports() -> list[dict[str, Any]]:
    """Curated host grades shipped with Simjecture; no credentials or transcripts."""
    _, reports = _published_reports_cached()
    return _clone_json(reports)


def community_reports() -> list[dict[str, Any]]:
    """Reviewed submission bundles remain community declarations in separate cohorts."""
    global _COMMUNITY_CACHE
    paths = sorted(COMMUNITY_RESULTS_ROOT.glob("*.json"))
    sig_items: list[tuple[str, int, int, int]] = []
    for path in paths:
        if path.is_symlink():
            raise ValueError("Community grade bundles must be regular JSON files under 4 MB")
        st = path.stat()
        if st.st_size > 4_000_000:
            raise ValueError("Community grade bundles must be regular JSON files under 4 MB")
        sig_items.append((str(path.resolve()), st.st_mtime_ns, st.st_size, st.st_ino))
    if not sig_items:
        return []
    sig = tuple(sig_items)
    with _COMMUNITY_CACHE_LOCK:
        cached = _COMMUNITY_CACHE
        if cached is not None and cached[0] == sig:
            return _clone_json(cached[1])
    reports: list[dict[str, Any]] = []
    for path in paths:
        bundle = json.loads(path.read_text())
        for raw in bundle["reports"]:
            report = public_grade(raw)
            comparison = report["trial"]["comparison"]
            if comparison["protocol"] == "controlled":
                comparison["protocol"] = "community-controlled"
            reports.append(report)
    with _COMMUNITY_CACHE_LOCK:
        _COMMUNITY_CACHE = (sig, reports)
    return _clone_json(reports)


def wilson(passes: int, trials: int) -> list[float]:
    if (
        isinstance(passes, bool)
        or isinstance(trials, bool)
        or not isinstance(passes, int)
        or not isinstance(trials, int)
        or trials < 1
        or passes < 0
        or passes > trials
    ):
        raise ValueError("passes must satisfy 0 <= passes <= trials and trials >= 1")
    z = 1.959963984540054
    p = passes / trials
    denominator = 1 + z * z / trials
    centre = (p + z * z / (2 * trials)) / denominator
    radius = z * math.sqrt(p * (1 - p) / trials + z * z / (4 * trials * trials)) / denominator
    return [max(0, centre - radius), min(1, centre + radius)]


def summarize(reports: list[dict[str, Any]], *, minimum_trials: int = 5) -> dict[str, Any]:
    """Separate protocols/tasks/hardware; use all attempts in success costs."""
    if (
        not isinstance(minimum_trials, int)
        or isinstance(minimum_trials, bool)
        or minimum_trials < 2
    ):
        raise ValueError("At least two trials are required for Pareto eligibility")
    return _summarize_normalized(
        [normalize(report) for report in reports], minimum_trials=minimum_trials
    )


def _summarize_normalized(
    normalized: list[dict[str, Any]], *, minimum_trials: int = 5
) -> dict[str, Any]:
    unique: dict[str, dict[str, Any]] = {}
    unidentified: list[dict[str, Any]] = []
    duplicates = 0
    for record in normalized:
        if not record["trial_key"]:
            unidentified.append(record)
            continue
        key = record["trial_key"]
        if key in unique:
            if unique[key] != record:
                raise ValueError("Conflicting grades for one trial; keep its final host grade")
            duplicates += 1
        unique[key] = record
    cohorts: dict[str, list[dict[str, Any]]] = defaultdict(list)
    pending: list[dict[str, Any]] = []
    for record in [*unique.values(), *unidentified]:
        if record["issues"]:
            pending.append(
                {
                    "task": record["task"],
                    "model": record["trial"]["model"],
                    "agent": record["trial"]["agent"],
                    "passed": record["passed"],
                    "availability_only": bool(
                        record["trial"]["invalidated_reason"]
                        and record["trial"]["invalidated_reason"].endswith(
                            "no successful inference"
                        )
                    ),
                    "issues": record["issues"],
                    "report_sha256": record["report_sha256"],
                }
            )
            continue
        scope = {
            key: record[key]
            for key in (
                "task",
                "pack_version",
                "execution_backend",
                "task_contract_sha256",
            )
        } | record["trial"]["comparison"]
        cohorts[json.dumps(scope, sort_keys=True)].append(record)
    result: list[dict[str, Any]] = []
    for encoded, records in sorted(cohorts.items()):
        configurations: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for record in records:
            trial = record["trial"]
            config = {
                key: trial[key]
                for key in (
                    "model",
                    "model_version",
                    "agent",
                    "agent_version",
                    "settings",
                )
            }
            configurations[json.dumps(config, sort_keys=True)].append(record)
        rows: list[dict[str, Any]] = []
        for config, trials in sorted(configurations.items()):
            passes = sum(t["passed"] for t in trials)
            costs = [token_cost(t["trial"]) for t in trials]
            all_costs = [c for c in costs if c is not None]
            reported = [t["trial"]["reported_cost_usd"] for t in trials]
            all_reported = [r for r in reported if r is not None]
            wall = sum(t["trial"]["wall_seconds"] for t in trials)
            times = [t["trial"]["first_verified_completion_seconds"] for t in trials if t["passed"]]
            rows.append(
                json.loads(config)
                | {
                    "trials": len(trials),
                    "passes": passes,
                    "pass_rate": passes / len(trials),
                    "pass_rate_95_interval": wilson(passes, len(trials)),
                    "median_verified_seconds": statistics.median(times) if times else None,
                    "seconds_per_success": wall / passes if passes else None,
                    "mean_trial_seconds": wall / len(trials),
                    "api_tokens_usd_per_success": sum(all_costs) / passes
                    if passes and len(all_costs) == len(costs)
                    else None,
                    "reported_usd_per_success": sum(all_reported) / passes
                    if passes and len(all_reported) == len(reported)
                    else None,
                    "trials_without_price": sum(c is None for c in costs),
                    "provisional": len(trials) < minimum_trials,
                    "deadline_misses": sum(t["deadline_missed"] for t in trials),
                    "pareto": None,
                    "pareto_quality_time": None,
                    "receipts": [
                        {
                            "source_report_sha256": item["report_sha256"],
                            "passed": item["passed"],
                            "numeric_passed": item["numeric_passed"],
                            "findings_present": item["findings_present"],
                            "intact_inputs": item["intact_inputs"],
                            "deadline_missed": item["deadline_missed"],
                            "provider_interruption": item["trial"]["provider_interruption"],
                            "wall_seconds": item["trial"]["wall_seconds"],
                            "first_verified_completion_seconds": item["trial"][
                                "first_verified_completion_seconds"
                            ],
                            "usage": {key: item["trial"][key] for key in TOKEN_FIELDS},
                            "api_token_cost_usd": cost,
                            "reported_cost_usd": item["trial"]["reported_cost_usd"],
                        }
                        for item, cost in zip(trials, costs, strict=True)
                    ],
                }
            )
        eligible = [
            r for r in rows if not r["provisional"] and r["api_tokens_usd_per_success"] is not None
        ]
        for row in eligible:

            def dominates(other: dict[str, Any], target: dict[str, Any] = row) -> bool:
                a = (
                    -other["pass_rate"],
                    other["api_tokens_usd_per_success"],
                    other["seconds_per_success"],
                )
                b = (
                    -target["pass_rate"],
                    target["api_tokens_usd_per_success"],
                    target["seconds_per_success"],
                )
                return all(x <= y for x, y in zip(a, b, strict=True)) and any(
                    x < y for x, y in zip(a, b, strict=True)
                )

            row["pareto"] = not any(dominates(other) for other in eligible)
        timed = [r for r in rows if not r["provisional"] and r["passes"]]
        for row in timed:
            row["pareto_quality_time"] = not any(
                other["pass_rate"] >= row["pass_rate"]
                and other["mean_trial_seconds"] <= row["mean_trial_seconds"]
                and (
                    other["pass_rate"] > row["pass_rate"]
                    or other["mean_trial_seconds"] < row["mean_trial_seconds"]
                )
                for other in timed
            )
        rows.sort(
            key=lambda r: (-r["pass_rate"], r["model"], r["agent"], json.dumps(r["settings"]))
        )
        result.append(
            {"id": fingerprint(json.loads(encoded)), "scope": json.loads(encoded), "rows": rows}
        )
    return {
        "schema_version": "0.1.0",
        "minimum_trials": minimum_trials,
        "pricing": {"checked_date": PRICING_DATE, "currency": "USD", "per_million_tokens": PRICES},
        "cost_note": (
            "Estimated from published standard API token rates (excludes hosted tools, "
            "cache storage, discounts, subscriptions, and hardware). "
            "Unreported usage is shown as unknown."
        ),
        "comparison_note": (
            "Protocols are self-declared by the runner. "
            "Wilson intervals reflect observed pass counts; Pareto flags are descriptive per task."
        ),
        "cohorts": result,
        "unranked": pending,
        "duplicates_ignored": duplicates,
        "historical_pilot": HISTORICAL_PILOT,
    }
