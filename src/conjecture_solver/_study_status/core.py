"""Core read-only ``study_status`` assembly and wait/assessment projection."""

from __future__ import annotations

import math
import time
from collections import Counter
from pathlib import Path
from typing import Any

from ..fs_atomic import sha256_file
from ..path_safety import resolve_contained_file, validate_identifier
from .experiments import build_live_experiments, build_live_swarm_imports
from .io import (
    _empty_swarm_status,
    _read_non_symlink_json,
    read,
    supervisor_directory,
)
from .timeline import (
    _read_director_decisions_readonly,
    _read_steering_records,
    build_live_now,
    build_live_timeline,
)
from .usage import aggregate_study_usage


def _project_report_assessments_readonly(root: Path) -> list[dict[str, Any]]:
    """Project report assessment reconciliation in memory without locking or writing."""
    req_dir = Path(root) / "report_requests"
    if not req_dir.is_dir() or req_dir.is_symlink():
        return []
    records: list[dict[str, Any]] = []
    for path in sorted(req_dir.glob("*.json")):
        rec = _read_non_symlink_json(path)
        if rec is not None:
            records.append(dict(rec))
    if not records:
        return records
    final = _read_non_symlink_json(Path(root) / "finalization.json")
    verdict: dict[str, Any] | None = None
    if final and final.get("report_status") in {"reviewed", "needs_revision"}:
        from ..research_finalization import ReportAssessment

        try:
            verdict = ReportAssessment.model_validate(final["assessment"]).model_dump(mode="json")
            for key in ("report", "packet"):
                rel = final.get(key)
                if not isinstance(rel, str):
                    verdict = None
                    break
                target = resolve_contained_file(Path(root), rel)
                if sha256_file(target) != final[key + "_sha256"]:
                    verdict = None
                    break
        except (FileNotFoundError, OSError, KeyError, ValueError):
            verdict = None
    if verdict is None or final is None:
        return records
    projected: list[dict[str, Any]] = []
    for record in records:
        if (
            record.get("status") in {"queued", "running", "failed", "deferred"}
            and record.get("report_sha256") == final.get("report_sha256")
            and record.get("packet_sha256") == final.get("packet_sha256")
            and record.get("report") == final.get("report")
            and record.get("packet") == final.get("packet")
        ):
            item = dict(record)
            if item.get("error"):
                prev = list(item.get("previous_errors") or [])
                prev.append(item.pop("error"))
                item["previous_errors"] = prev
            item.update(
                status="resolved",
                assessment=verdict,
                resolved_at=final.get("finished_at") or final.get("updated_at"),
                reviewed_during_finalization=True,
            )
            projected.append(item)
        else:
            projected.append(record)
    return projected


def _project_worker_wait_readonly(
    root: Path,
    *,
    projected_reports: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Project effective worker wait state in memory without locking or writing."""
    root_path = Path(root)
    try:
        wait_path = resolve_contained_file(root_path, "worker_wait.json")
    except (FileNotFoundError, ValueError, OSError):
        return {"status": "active"}
    value = _read_non_symlink_json(wait_path)
    if value is None:
        return {"status": "active"}
    if value.get("status") != "waiting":
        return dict(value)
    report_map = {
        str(rec["id"]): rec
        for rec in (projected_reports or ())
        if isinstance(rec, dict) and isinstance(rec.get("id"), str)
    }
    changes: list[dict[str, Any]] = []
    subjects = value.get("subjects")
    if isinstance(subjects, dict):
        for kind, identifiers in subjects.items():
            if not isinstance(kind, str) or not isinstance(identifiers, list):
                continue
            try:
                clean_kind = validate_identifier(kind, label="wait subject kind")
            except ValueError:
                continue
            for identifier in identifiers:
                try:
                    clean_id = validate_identifier(identifier, label="wait subject id")
                except ValueError:
                    continue
                record = report_map.get(clean_id) if clean_kind == "report_requests" else None
                if record is None:
                    try:
                        rec_path = resolve_contained_file(
                            root_path, Path(clean_kind) / f"{clean_id}.json"
                        )
                    except (FileNotFoundError, ValueError, OSError):
                        continue
                    record = _read_non_symlink_json(rec_path)
                if isinstance(record, dict) and record.get("status") not in {
                    "queued",
                    "running",
                    "waiting_deps",
                }:
                    changes.append(
                        {"kind": clean_kind, "id": clean_id, "status": record.get("status")}
                    )
    messages_dir = root_path / "operator_steering" / "messages"
    operator_ids: set[str] = set()
    if messages_dir.is_dir() and not messages_dir.is_symlink():
        operator_ids = {p.stem for p in messages_dir.glob("*.json")}
    raw_seen = value.get("operator_ids")
    seen_ids = set(raw_seen) if isinstance(raw_seen, list) else set()
    if operator_ids - seen_ids:
        changes.append({"kind": "operator_steering", "status": "new_guidance"})
    if changes:
        projected = dict(value)
        projected.update(status="woken", wake_events=changes, woken_at=time.time())
        return projected
    return dict(value)


def _open_research_service(root: Path) -> Any:
    from ..research_service import ResearchService

    return ResearchService(root)


def study_status(root: str | Path) -> dict[str, Any]:
    root_path = Path(root)
    manifest = read(root_path / "research.json") or read(root_path / "mvp_manifest.json")
    launch = read(root_path / "study-launch.json")
    directory = supervisor_directory(root_path)
    state = read(directory / "state.json")
    mode = str(
        read(root_path / "study-mode.json").get("mode")
        or state.get("mode")
        or (
            "minimal"
            if (root_path / "research.json").exists()
            else state.get("workflow", "structured")
        )
    )
    raw_experiments = [
        rec
        for p in sorted((root_path / "experiments").glob("*.json"))
        if (rec := _read_non_symlink_json(p)) is not None
    ]
    if mode != "minimal":
        raw_experiments = [
            rec
            for p in sorted((root_path / "jobs/jobs").glob("*/state.json"))
            if (rec := _read_non_symlink_json(p)) is not None
        ]
    reviews = [read(p) for p in sorted((root_path / "reviews").glob("*.json"))]
    raw_experiments.sort(key=lambda e: str(e.get("created_at", "")))
    reviews.sort(key=lambda r: r.get("created_at", 0))
    now = time.time()
    started = manifest.get("created_at") or state.get("started_at", now)
    deadline = (
        manifest["deadline"]
        if manifest.get("budget_extensions")
        else state.get("deadline", manifest.get("deadline", now))
    )
    status = str(state.get("status", "initialized"))
    recorded_status = status
    if deadline <= now and status not in {"completed", "cancelled"}:
        status = "budget_exhausted"
    elif status == "running":
        from ..mvp_launch import load_supervisor_record, process_identity_matches

        identity = load_supervisor_record(root_path)
        if identity and not process_identity_matches(identity):
            status = "interrupted"
    early_stop = (
        recorded_status in {"paused_external_error", "interrupted"}
        and state.get("updated_at", now) < deadline
    )
    elapsed_end = (
        min(now, state.get("updated_at", now))
        if early_stop
        else min(now, deadline)
        if status in {"running", "budget_exhausted"}
        else state.get("updated_at", now)
    )
    counts = Counter(e.get("status", "unknown") for e in raw_experiments)
    activity = str(state.get("activity", "Starting backend"))
    if state.get("waiting_for"):
        activity = "Running numerical experiments"
    report_assessments = _project_report_assessments_readonly(root_path)
    worker_wait: dict[str, Any] = {}
    if mode == "minimal" and (root_path / "worker_wait.json").exists():
        worker_wait = _project_worker_wait_readonly(
            root_path, projected_reports=report_assessments
        )
        if worker_wait.get("status") == "waiting":
            activity = "Waiting for feedback · " + str(worker_wait.get("reason") or "")
    if status != "running":
        activity = status.replace("_", " ")
        if status == "completed" and (root_path / "campaign_closeout.json").exists():
            activity = str(state.get("activity") or "Investigation finished")
        if status == "paused_external_error" and state.get("last_error"):
            activity = str(
                state.get("provider_attention") or (activity + ": " + str(state["last_error"]))
            )
        if status == "budget_exhausted" and early_stop:
            activity += " · stopped early: " + str(state.get("last_error") or recorded_status)
    if state.get("provider_next_retry_at") and status == "running":
        activity = (
            f"Reconnecting provider (attempt {state.get('provider_retry_count', 0)}, "
            f"{max(0, state['provider_next_retry_at'] - now):.0f}s to retry)"
        )
    if (
        status == "running"
        and worker_wait.get("status") != "waiting"
        and state.get("no_progress_streak", 0) >= 2
    ):
        activity += f" · {state['no_progress_streak']} turns without observed progress"
    usage, usage_details, usage_available = aggregate_study_usage(
        root_path, directory, state, mode=mode, status=status
    )
    from ..research_methods import instrument_requirement

    available = set(manifest.get("capability_hashes", {}))
    available.update(
        r["name"]
        for p in (root_path / "capability_additions").glob("*.json")
        if (r := read(p)).get("name")
    )
    service: Any = None
    if mode == "minimal":
        service = _open_research_service(root_path)
    progress: list[dict[str, Any]] = []
    if mode == "minimal" and (root_path / "progress").is_dir() and service is not None:
        progress = service.progress_summary(max(0, deadline - now))
    director_decisions: list[dict[str, Any]] = []
    if (root_path / "director").is_dir():
        if service is not None:
            try:
                director_decisions = service.director_status()
            except (OSError, ValueError, KeyError):
                director_decisions = _read_director_decisions_readonly(root_path)
        elif (root_path / "research.json").is_file():
            try:
                director_decisions = _open_research_service(root_path).director_status()
            except (OSError, ValueError, KeyError):
                director_decisions = _read_director_decisions_readonly(root_path)
        else:
            director_decisions = _read_director_decisions_readonly(root_path)
    resource_limits: dict[str, Any] = {}
    resource_policy: dict[str, Any] = {}
    solver_development: dict[str, Any] = {}
    registration: dict[str, Any] = {}
    if service is not None:
        if all(k in manifest for k in ("max_experiment_bytes", "max_total_bytes")):
            resource_limits = service.storage_limits()
        resource_policy = service.resource_policy()
        solver_development = service.solver_development_status()
        registration = service.registration_status()
    from ..research_budget import budget_status
    from ..research_finalization import report_status
    from ..research_limits import effective_swarm_limits

    if mode == "minimal":
        swarm_limits = effective_swarm_limits(root_path, manifest=manifest)
        swarm_policy: dict[str, Any] = {
            "enabled": swarm_limits["enabled"],
            "max_workers": swarm_limits["policy_cap"] if swarm_limits["enabled"] else 0,
            "effective_max_workers": swarm_limits["max_workers"],
            "override": swarm_limits["override"],
            "default_timeout_seconds": swarm_limits["default_timeout_seconds"],
        }
        try:
            from ..research_swarm import read_swarm_status
        except ImportError:
            read_swarm_status = None
        swarm = (
            read_swarm_status(root_path, manifest=manifest)
            if read_swarm_status is not None
            else _empty_swarm_status(swarm_limits)
        )
        budget_control = budget_status(
            root_path, manifest=manifest, experiments=raw_experiments
        ) | {
            "swarm_enabled": swarm_limits["enabled"],
            "swarm_policy_cap": swarm_limits["policy_cap"],
        }
    else:
        swarm_policy = {
            "enabled": False,
            "max_workers": 0,
            "effective_max_workers": 0,
            "override": None,
        }
        swarm = _empty_swarm_status()
        budget_control = {
            "supported": False,
            "can_extend": False,
            "swarm_enabled": False,
            "swarm_policy_cap": 0,
        }

    live_exp_list = build_live_experiments(
        root_path, raw_experiments=raw_experiments if mode == "minimal" else None
    )
    swarm_imports = build_live_swarm_imports(root_path)
    steering_records = _read_steering_records(root_path)
    timeline = build_live_timeline(
        root_path,
        experiments=live_exp_list,
        director_decisions=director_decisions,
        swarm=swarm,
        swarm_imports=swarm_imports,
        steering_records=steering_records,
        reviews=reviews,
    )
    execution_costs = [
        {
            "id": e["id"],
            "source": e.get("binding", {}).get("source"),
            "args": e.get("binding", {}).get("args", []),
            "machine": e.get("machine", "local"),
            "status": e["status"],
            "stage": e.get("stage"),
            "wall_seconds": e["execution"]["wall_seconds"],
            "end_to_end_seconds": (
                max(0, e["finished_at"] - e["created_at"])
                if all(
                    type(e.get(k)) in {int, float} and math.isfinite(e[k])
                    for k in ("finished_at", "created_at")
                )
                else None
            ),
        }
        for e in reversed(raw_experiments)
        if (e.get("execution") or {}).get("wall_seconds") is not None
    ][:6]
    execution_backend = (
        "worker-pool"
        if manifest.get("execution_pool")
        else launch.get(
            "execution_backend",
            manifest.get(
                "execution_backend",
                manifest.get("config", {}).get("execution_backend", "bubblewrap"),
            ),
        )
    )
    result: dict[str, Any] = {
        "budget_control": budget_control,
        "swarm": swarm,
        "swarm_policy": swarm_policy,
        "finalization": report_status(root_path, manifest),
        "report_assessments": report_assessments,
        "campaign_closeout": read(root_path / "campaign_closeout.json"),
        "worker_wait": worker_wait,
        "director_policy": manifest.get("director_policy", {"enabled": False}),
        "director_route": state.get("director_route", state.get("reviewer_route", {})),
        "background_review": state.get("background_review"),
        "director_decisions": director_decisions,
        "resource_limits": resource_limits,
        "resource_policy": resource_policy,
        "registration": registration,
        "solver_development": solver_development,
        "director_next_review_at": state.get("director_next_review_at"),
        "director_deferred_count": state.get("director_deferred_count", 0),
        "diagnostic_errors": state.get("diagnostic_errors", {}),
        "recorded_error": state.get("last_error") if early_stop else None,
        "stopped_with_remaining_seconds": (
            max(0, deadline - state["updated_at"]) if early_stop else None
        ),
        "live_experiments": [
            {
                k: e.get(k)
                for k in (
                    "id",
                    "status",
                    "monitor",
                    "telemetry",
                    "cancel_requested",
                    "stop_reason",
                )
            }
            for e in raw_experiments
            if e.get("monitor") and e.get("status") in {"queued", "running"}
        ],
        "receipt_progress": progress,
        "execution_costs": execution_costs,
        "execution_backend": execution_backend,
    }
    result.update(
        provider_retry_count=state.get("provider_retry_count", 0),
        provider_error_category=state.get("provider_error_category"),
        provider_attention=(
            state.get("provider_attention") if status == "paused_external_error" else None
        ),
        provider_wait_seconds=state.get("provider_wait_seconds", 0),
        failed_provider_turn_seconds=state.get("failed_provider_turn_seconds", 0),
        oversight_count=state.get("oversight_count", 0),
        oversight_feedback=state.get("oversight_feedback"),
        no_progress_streak=state.get("no_progress_streak", 0),
        session_recoveries=state.get("session_recoveries", 0),
        methods=[read(p) for p in sorted((root_path / "methods").glob("*.json"))],
        usage=usage,
        usage_details=usage_details,
        instrument_requirement=instrument_requirement(manifest, available=sorted(available)),
        usage_available=usage_available,
        usage_incomplete_turns=state.get("usage_incomplete_turns", 0),
        mode=mode,
        backend=launch.get("backend", state.get("backend", "unknown")),
        model=launch.get("model", state.get("model", "unknown")),
        status=status,
        recorded_status=recorded_status,
        budget_expired=deadline <= now,
        activity=activity,
        round=state.get("round", 0),
        elapsed=max(0, elapsed_end - started),
        remaining=max(0, deadline - now),
        budget=max(0, deadline - started),
        heartbeat=state.get("heartbeat_at"),
        last_activity=state.get("last_activity_at"),
        experiments=live_exp_list,
        raw_experiments=raw_experiments,
        swarm_imports=swarm_imports,
        timeline=timeline,
        experiment_counts=dict(counts),
        reviews=reviews,
        state=state,
        hypothesis=manifest.get("hypothesis", ""),
        launch=launch,
        manifest=manifest,
    )
    result["now"] = build_live_now(
        result, experiments=live_exp_list, steering_records=steering_records
    )
    return result
