"""Token and request usage aggregation across study threads and roles."""

from __future__ import annotations

from collections import Counter
from pathlib import Path
from typing import Any

from .io import USAGE_COST_NOTE, _as_dict


def _thread_role(name: str, explicit_roles: dict[str, Any]) -> str:
    explicit = explicit_roles.get(name)
    if isinstance(explicit, str) and explicit:
        return explicit
    if name.startswith("sw_"):
        return "swarm_worker"
    if name.startswith("journal-summary-"):
        return "memory"
    if name.startswith(("oversight-", "judge-", "review-")):
        return "reviewer"
    if name.startswith("director-"):
        return "director"
    if name.startswith("turn-"):
        return "worker"
    return "other"


def aggregate_study_usage(
    root: Path,
    directory: Path,
    state: dict[str, Any],
    *,
    mode: str,
    status: str,
    cost_note: str = USAGE_COST_NOTE,
) -> tuple[dict[str, int], dict[str, Any], bool]:
    by_thread: dict[str, dict[str, Any]] = dict(_as_dict(state.get("usage_by_thread")))
    active_usage_dir = state.get("active_usage_directory")
    if isinstance(active_usage_dir, str) and active_usage_dir and status == "running":
        from ..provider_usage import request_accounting

        active = Path(active_usage_dir)
        if active.resolve().is_relative_to(directory.resolve()):
            current = request_accounting(active / "response.json")
            if current is not None:
                by_thread[active.resolve().relative_to(directory.resolve()).as_posix()] = current
    if mode == "minimal":
        try:
            from ..research_swarm import active_swarm_usage_overlay
        except ImportError:
            active_swarm_usage_overlay = None
        if active_swarm_usage_overlay is not None:
            collected_swarm = set(state.get("swarm_usage_collected", []))
            for thread_key, counter in active_swarm_usage_overlay(root, collected_swarm).items():
                by_thread[thread_key] = counter
    counters = [c for c in by_thread.values() if isinstance(c, dict)]
    usage: dict[str, int] = {
        key: sum(int(u.get(key, 0) or 0) for u in counters)
        for key in (
            "input_tokens",
            "output_tokens",
            "cached_input_tokens",
            "reasoning_output_tokens",
        )
    }
    explicit_roles = _as_dict(state.get("usage_roles_by_thread"))
    by_role: dict[str, dict[str, Any]] = {}
    cache_complete: dict[str, bool] = {}
    for name, counter in by_thread.items():
        if not isinstance(counter, dict):
            continue
        role = _thread_role(name, explicit_roles)
        row = by_role.setdefault(
            role,
            {"input_tokens": 0, "output_tokens": 0, "requests": 0, "cached_input_tokens": 0},
        )
        for key in ("input_tokens", "output_tokens", "requests", "cached_input_tokens"):
            row[key] += int(counter.get(key, 0) or 0)
        cache_complete[role] = cache_complete.get(role, True) and bool(
            counter.get("cache_usage_complete", "cached_input_tokens" in counter)
        )
    for role, row in by_role.items():
        complete = cache_complete[role]
        row["cache_usage_complete"] = complete
        row["uncached_input_tokens"] = (
            row["input_tokens"] - row["cached_input_tokens"]
            if complete and row["input_tokens"] >= row["cached_input_tokens"]
            else None
        )
    unreported = _as_dict(state.get("usage_unreported_threads"))
    usage_details: dict[str, Any] = {
        "by_role": by_role,
        "requests": sum(int(u.get("requests", 0) or 0) for u in counters),
        "request_count_complete": bool(counters) and all("requests" in u for u in counters),
        "requests_without_usage": sum(
            int(u.get("requests_without_usage", 0) or 0) for u in counters
        ),
        "cache_usage_complete": bool(counters)
        and all(u.get("cache_usage_complete", "cached_input_tokens" in u) for u in counters),
        "reasoning_usage_complete": bool(counters)
        and all(
            u.get("reasoning_usage_complete", "reasoning_output_tokens" in u) for u in counters
        ),
        "cost_status": "unavailable",
        "cost_note": cost_note,
        "unreported_native_threads": (
            len(unreported) if "usage_unreported_threads" in state else None
        ),
        "unreported_native_by_role": dict(Counter(unreported.values())),
        "unidentified_calls": state.get("usage_unidentified_calls", 0),
        "legacy_unmeasured_calls": (
            state.get("usage_legacy_unmeasured_calls", 0)
            if "usage_unreported_threads" in state
            else state.get("usage_incomplete_turns", 0)
        ),
        "coverage_since": state.get("usage_coverage_since"),
    }
    usage_available = any(
        u.get("accounting") != "provider_requests" or u.get("reported_requests", 0)
        for u in counters
    )
    return usage, usage_details, usage_available
