"""Pure read-only swarm status projection and live token usage overlay."""

from __future__ import annotations

from contextlib import suppress
from pathlib import Path
from typing import Any

from .research_swarm_common import (
    SWARM_WORKER_ACTIVE,
    _effective_swarm_limits,
    _owned_alive,
    _read_json_safe,
    _swarm_time,
)
from .swarm_core import (
    aggregate_swarm_status,
    read_board_with_head,
    slugify,
    summarize_member_counts,
)


def _project_member_readonly(
    worker: dict[str, Any], *, now: float, compact: bool
) -> dict[str, Any]:
    raw_status = str(worker.get("status", "queued"))
    identity = worker.get("process_identity")
    alive = _owned_alive(identity) if identity else False
    effective_status = raw_status
    if raw_status in {"queued", "running"} and identity and not alive:
        effective_status = "cancelled" if worker.get("cancel_requested") else "failed"
    live = effective_status == "running" and alive
    started = worker.get("started_at")
    finished = worker.get("finished_at")
    if isinstance(started, (int, float)):
        end = float(finished) if isinstance(finished, (int, float)) else now
        elapsed = max(0.0, end - float(started))
    else:
        elapsed = 0.0
    summary = worker.get("summary")
    error = worker.get("error")
    view: dict[str, Any] = {
        "id": worker["id"],
        "swarm_id": worker.get("swarm_id"),
        "name": worker.get("name", worker["id"]),
        "slug": worker.get("slug") or slugify(worker.get("name", worker["id"]), "worker"),
        "role": worker.get("role", "worker"),
        "stage": int(worker.get("stage", 0)),
        "status": effective_status,
        "live": live,
        "depends_on": list(worker.get("depends_on", [])),
        "elapsed_seconds": round(elapsed, 2),
        "timeout_seconds": float(worker.get("timeout_seconds", 600.0)),
        "created_at": worker.get("created_at"),
        "started_at": started,
        "finished_at": finished,
        "summary": (str(summary)[:300] if compact and summary else summary),
        "error": (str(error)[:300] if compact and error else error),
        "cancel_requested": bool(worker.get("cancel_requested", False)),
        "stopped_by": worker.get("stopped_by"),
        "deliverables": list(worker.get("deliverables", [])),
    }
    if not compact:
        view["task"] = worker.get("task", "")
        view["outputs"] = list(worker.get("outputs", []))
        view["retry_count"] = int(worker.get("retry_count", 0))
        view["backend"] = worker.get("backend")
        view["model"] = worker.get("model")
    return view


def _project_single_swarm_readonly(
    root: Path,
    swarm_dir: Path,
    record: dict[str, Any],
    *,
    now: float,
    board_limit: int,
    since_seq: int = 0,
    compact: bool = False,
) -> dict[str, Any]:
    members: list[dict[str, Any]] = []
    for member_id in record.get("member_ids", []):
        worker = _read_json_safe(root / "swarm_workers" / f"{member_id}.json")
        if worker and worker.get("id"):
            members.append(_project_member_readonly(worker, now=now, compact=compact))
    statuses = [m["status"] for m in members]
    saved_status = (
        "cancelled"
        if (swarm_dir / "control.json").is_file()
        else str(record.get("status", "running"))
    )
    agg_status = aggregate_swarm_status(statuses, saved_status=saved_status)
    counts = summarize_member_counts(statuses)
    head_seq, board = read_board_with_head(
        swarm_dir,
        since_seq=since_seq,
        limit=board_limit if board_limit > 0 else 0,
    )
    return {
        "id": record["id"],
        "title": record.get("title", "Research swarm"),
        "objective": record.get("objective", ""),
        "strategy": record.get("strategy", "parallel_explore"),
        "status": agg_status,
        "max_concurrent": record.get("max_concurrent"),
        "created_at": record.get("created_at", 0.0),
        "updated_at": record.get("updated_at", record.get("created_at", 0.0)),
        "finished_at": record.get("finished_at"),
        "counts": counts,
        "head_seq": head_seq,
        "members": members,
        "board": board,
    }


def read_swarm_status(
    root: Path,
    *,
    manifest: dict[str, Any] | None = None,
    board_limit: int = 60,
    compact: bool = False,
) -> dict[str, Any]:
    """Pure read-only swarm status projection for study_status / Web API (no locks/writes)."""
    root_path = Path(root)
    if manifest is None:
        manifest = _read_json_safe(root_path / "research.json")
    limits = _effective_swarm_limits(root_path, manifest=manifest)
    now = float(_swarm_time().time())
    swarms_root = root_path / "swarms"
    swarms: list[dict[str, Any]] = []
    all_statuses: list[str] = []
    active_workers: list[dict[str, Any]] = []
    terminal_workers: list[dict[str, Any]] = []
    board_entries: list[dict[str, Any]] = []
    if swarms_root.is_dir() and not swarms_root.is_symlink():
        for swarm_json in sorted(swarms_root.glob("*/swarm.json")):
            if swarm_json.is_symlink() or swarm_json.parent.is_symlink():
                continue
            record = _read_json_safe(swarm_json)
            if not record or not record.get("id"):
                continue
            proj = _project_single_swarm_readonly(
                root_path,
                swarm_json.parent,
                record,
                now=now,
                board_limit=board_limit,
                compact=compact,
            )
            swarms.append(proj)
            for member in proj["members"]:
                all_statuses.append(member["status"])
                if member["status"] in SWARM_WORKER_ACTIVE:
                    active_workers.append(member)
                else:
                    terminal_workers.append(member)
            for entry in proj["board"]:
                board_entries.append({**entry, "swarm_id": proj["id"]})
    swarms.sort(key=lambda item: float(item.get("created_at") or 0.0), reverse=True)
    terminal_workers.sort(
        key=lambda m: float(m.get("finished_at") or m.get("created_at") or 0.0), reverse=True
    )
    board_entries.sort(key=lambda e: (float(e.get("timestamp") or 0.0), int(e.get("seq") or 0)))
    return {
        "enabled": bool(limits["enabled"]),
        "effective_max_workers": limits["max_workers"],
        "policy_cap": limits["policy_cap"],
        "counts": summarize_member_counts(all_statuses),
        "swarms": swarms,
        "active_workers": active_workers,
        "recent_completed": terminal_workers[:8],
        "recent_board": board_entries[-12:],
    }


def active_swarm_usage_overlay(
    root: Path, collected_keys: set[str]
) -> dict[str, dict[str, Any]]:
    """Pure read-only live token usage overlay for active swarm workers (ZERO locks/writes)."""
    from .provider_usage import request_accounting

    root_path = Path(root)
    workers_root = root_path / "swarm_workers"
    if not workers_root.is_dir() or workers_root.is_symlink():
        return {}
    overlay: dict[str, dict[str, Any]] = {}
    for worker_file in sorted(workers_root.glob("*.json")):
        if worker_file.is_symlink():
            continue
        worker = _read_json_safe(worker_file)
        worker_id = worker.get("id")
        if not isinstance(worker_id, str):
            continue
        attempt_idx = int(worker.get("retry_count") or 0)
        attempt_marker = f"{worker_id}:attempt:{attempt_idx}"
        if attempt_marker in collected_keys or (attempt_idx == 0 and worker_id in collected_keys):
            continue
        if worker.get("status") not in {"queued", "running"}:
            continue
        rel_dir = worker.get("worker_dir")
        if not isinstance(rel_dir, str):
            continue
        sup_dir = root_path / rel_dir / "supervisor"
        if not sup_dir.is_dir() or sup_dir.is_symlink():
            continue
        state = _read_json_safe(sup_dir / "state.json")
        prefix = f"{worker_id}:a{attempt_idx}"
        for thread_key, counts in (state.get("usage_by_thread") or {}).items():
            if not isinstance(thread_key, str) or not isinstance(counts, dict):
                continue
            full_key = f"{prefix}:{thread_key}"
            if full_key not in collected_keys:
                overlay[full_key] = counts
        active_dir_raw = state.get("active_usage_directory")
        if isinstance(active_dir_raw, str) and active_dir_raw:
            active_dir = Path(active_dir_raw)
            with suppress(OSError, ValueError):
                if active_dir.resolve().is_relative_to(sup_dir.resolve()):
                    current = request_accounting(active_dir / "response.json")
                    if current is not None:
                        rel_key = active_dir.resolve().relative_to(sup_dir.resolve()).as_posix()
                        full_key = f"{prefix}:{rel_key}"
                        if full_key not in collected_keys:
                            overlay[full_key] = current
    return overlay
