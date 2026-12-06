"""Task-scoped comparisons; unknown measurements never become free successes."""

from __future__ import annotations

import json
import math
import statistics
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


def published_reports() -> list[dict[str, Any]]:
    """Curated host grades shipped with Simjecture; no credentials or transcripts."""
    path = Path(__file__).with_name("results") / "owned-2026-10-01.json"
    if not path.is_file():
        return []
    return json.loads(path.read_text())["reports"]


COMMUNITY_RESULTS_ROOT = Path(__file__).with_name("results") / "community"


def community_reports() -> list[dict[str, Any]]:
    """Reviewed submission bundles remain community declarations in separate cohorts."""
    reports: list[dict[str, Any]] = []
    for path in sorted(COMMUNITY_RESULTS_ROOT.glob("*.json")):
        if path.is_symlink() or path.stat().st_size > 4_000_000:
            raise ValueError("Community grade bundles must be regular JSON files under 4 MB")
        bundle = json.loads(path.read_text())
        for raw in bundle["reports"]:
            report = public_grade(raw)
            comparison = report["trial"]["comparison"]
            if comparison["protocol"] == "controlled":
                comparison["protocol"] = "community-controlled"
            reports.append(report)
    return reports


def wilson(passes: int, trials: int) -> list[float]:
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
    normalized = [normalize(report) for report in reports]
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
