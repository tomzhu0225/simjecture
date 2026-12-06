"""Grade schema normalization, validation, and public-export projection."""

from __future__ import annotations

import hashlib
import json
import math
import re
from typing import Any

TOKEN_FIELDS = (
    "input_tokens",
    "output_tokens",
    "cached_input_tokens",
    "cache_write_input_tokens",
    "reasoning_output_tokens",
    "requests_without_usage",
    "max_request_input_tokens",
)
COHORT_FIELDS = (
    "protocol",
    "budget_seconds",
    "hardware",
    "harness_version",
    "runner_version",
    "prompt_sha256",
    "continuation_policy",
)


def fingerprint(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, allow_nan=False).encode()).hexdigest()


def label(value: Any) -> str | None:
    if value is None or value == "":
        return None
    if not isinstance(value, str) or not re.fullmatch(r"[\w .:/+()@-]{1,160}", value):
        raise ValueError("Benchmark identity fields must be short plain labels")
    return value


def measurement(value: Any, *, integer: bool = False) -> int | float | None:
    if value is None:
        return None
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or value > 1e15
        or not math.isfinite(value)
        or value < 0
        or (integer and not isinstance(value, int))
    ):
        raise ValueError("Benchmark measurements must be finite nonnegative numbers")
    return value


def normalize(report: Any) -> dict[str, Any]:
    """Allowlist public fields, independently check a grade and retain its digest."""
    from .pack import TASKS

    if not isinstance(report, dict) or report.get("task") not in TASKS:
        raise ValueError("Expected a Simjecture Bench grade, not a historical pilot")
    if report.get("schema_version") != "0.1.0" or not label(report.get("pack_version")):
        raise ValueError("Unsupported benchmark grade schema")
    if not isinstance(report.get("passed"), bool):
        raise ValueError("Grade needs a boolean passed result")
    checks = report.get("checks")
    if (
        not isinstance(checks, list)
        or not checks
        or any(not isinstance(c, dict) or not isinstance(c.get("passed"), bool) for c in checks)
    ):
        raise ValueError("Grade needs independent numerical checks")
    if report["passed"] and (
        not all(c["passed"] for c in checks)
        or report.get("intact_inputs") is not True
        or report.get("findings_present") is not True
        or report.get("scientific_claim_approved") is not False
    ):
        raise ValueError("Inconsistent passing benchmark grade")
    raw = report.get("trial") or {}
    if not isinstance(raw, dict):
        raise ValueError("Expected trial metadata object")
    comparison = raw.get("comparison") or {}
    if not isinstance(comparison, dict):
        raise ValueError("Expected comparison metadata object")
    protocol = comparison.get("protocol") or "exploratory"
    if protocol not in {"exploratory", "controlled", "community-controlled"}:
        raise ValueError("Unknown comparison protocol")
    cohort: dict[str, Any] = {
        key: label(comparison.get(key)) for key in COHORT_FIELDS if key != "budget_seconds"
    }
    cohort["protocol"] = protocol
    cohort["budget_seconds"] = measurement(comparison.get("budget_seconds"))
    for key in ("prompt_sha256",):
        digest_value = cohort[key]
        if digest_value is not None and (
            not isinstance(digest_value, str) or not re.fullmatch("[a-f0-9]{64}", digest_value)
        ):
            raise ValueError("Expected a SHA256 comparison fingerprint")
    settings = raw.get("settings") or {}
    if not isinstance(settings, dict):
        raise ValueError("Expected agent settings object")
    # Unknown settings can hold credentials. Never return them to a public export.
    configuration = {
        key: label(settings.get(key))
        for key in ("reasoning_effort", "service_tier", "tool_profile")
    }
    trial: dict[str, Any] = {
        "invalidated_reason": label(raw.get("invalidated_reason")),
        "provider_interruption": label(raw.get("provider_interruption")),
        "model": label(raw.get("model")),
        "agent": label(raw.get("agent")),
        "agent_version": label(raw.get("agent_version")),
        "model_version": label(raw.get("model_version")),
        "settings": configuration,
        "comparison": cohort,
        **{key: measurement(raw.get(key), integer=True) for key in TOKEN_FIELDS},
        **{
            key: measurement(raw.get(key))
            for key in (
                "wall_seconds",
                "first_verified_completion_seconds",
                "reported_cost_usd",
            )
        },
    }
    for key in ("cached_input_tokens", "cache_write_input_tokens"):
        if (
            trial[key] is not None
            and trial["input_tokens"] is not None
            and trial[key] > trial["input_tokens"]
        ):
            raise ValueError("Cache counters exceed total input tokens")
    if (
        all(
            trial[k] is not None
            for k in (
                "input_tokens",
                "cached_input_tokens",
                "cache_write_input_tokens",
            )
        )
        and trial["cached_input_tokens"] + trial["cache_write_input_tokens"] > trial["input_tokens"]
    ):
        raise ValueError("Overlapping cache counters exceed total input tokens")
    contract = report.get("task_contract_sha256")
    if contract is not None and not re.fullmatch("[a-f0-9]{64}", str(contract)):
        raise ValueError("Expected a task contract SHA256")
    identity = label(raw.get("trial_id"))
    source = report.get("source_report_sha256")
    if source is not None and not re.fullmatch("[a-f0-9]{64}", str(source)):
        raise ValueError("Expected a source report SHA256")
    # Old, unidentified reports are inspection only: regrading is not a fresh trial.
    issues: list[str] = []
    if trial["invalidated_reason"]:
        issues.append("Invalidated: " + trial["invalidated_reason"])
    if not identity:
        issues.append("Missing stable trial ID")
    if not trial["model"] or not trial["agent"] or not trial["agent_version"]:
        issues.append("Incomplete model/agent/version identity")
    if not report.get("execution_backend"):
        issues.append("Unknown execution environment")
    if protocol not in {"controlled", "community-controlled"}:
        issues.append("Interactive/exploratory protocol")
    if not contract or any(cohort[key] is None for key in COHORT_FIELDS):
        issues.append("Incomplete comparison cohort")
    wall, verified, budget = (
        trial["wall_seconds"],
        trial["first_verified_completion_seconds"],
        cohort["budget_seconds"],
    )
    if wall is None:
        issues.append("Unknown trial elapsed time")
    if budget is not None and budget <= 0:
        issues.append("Invalid time budget")
    if report["passed"] and (verified is None or budget is None):
        issues.append("No verified completion within the declared deadline")
    if verified is not None and wall is not None and verified > wall:
        issues.append("Verification time exceeds trial elapsed time")
    missed = bool(report["passed"] and verified is not None and budget and verified > budget)
    return {
        "task": report["task"],
        "pack_version": report["pack_version"],
        "execution_backend": label(report.get("execution_backend")),
        "task_contract_sha256": contract,
        "passed": report["passed"] and not missed,
        "numeric_passed": all(check["passed"] for check in checks),
        "findings_present": report.get("findings_present") is True,
        "intact_inputs": report.get("intact_inputs") is True,
        "deadline_missed": missed,
        "trial": trial,
        "trial_key": fingerprint([report["pack_version"], report["task"], identity])
        if identity
        else None,
        "report_sha256": source or fingerprint(report),
        "issues": issues,
    }


def public_grade(report: dict[str, Any]) -> dict[str, Any]:
    """An import can retain its source hash without copying paths or private text."""
    value = normalize(report)
    return {
        key: report[key]
        for key in (
            "schema_version",
            "pack_version",
            "task",
            "passed",
        )
    } | {
        "execution_backend": report.get("execution_backend"),
        "intact_inputs": report.get("intact_inputs"),
        "findings_present": report.get("findings_present"),
        "scientific_claim_approved": report.get("scientific_claim_approved"),
        "checks": [{"passed": check["passed"]} for check in report["checks"]],
        "trial": value["trial"] | {"trial_id": (report.get("trial") or {}).get("trial_id")},
        "task_contract_sha256": value["task_contract_sha256"],
        "source_report_sha256": value["report_sha256"],
    }
