"""Read-only state inspection, snapshots, board messaging, and deliverable import for swarms."""

from __future__ import annotations

import re
import sys
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from ..process_identity import ProcessIdentity, process_identity_matches
from ..research_helpers import relative_path
from ..swarm_core import (
    aggregate_swarm_status,
    append_board,
    board_head_seq,
    read_board,
    read_board_with_head,
    slugify,
    summarize_member_counts,
)
from .jobs import TERMINAL, list_jobs, read, resolve, snapshot
from .steering import submit_worker_steering
from .subagents import import_subagent_outputs, subagent_snapshot


def _facade() -> Any:
    return sys.modules.get("conjecture_solver.web.swarm")


def _bound(name: str, default: Any) -> Any:
    facade = _facade()
    return default if facade is None else getattr(facade, name, default)


def _is_alive(record: Mapping[str, Any] | None) -> bool:
    try:
        identity_cls = _bound("ProcessIdentity", ProcessIdentity)
        matcher = _bound("process_identity_matches", process_identity_matches)
        return bool(record) and bool(matcher(identity_cls.model_validate(record)))
    except ValueError:
        return False


def _swarm_root(project_dir: Path, swarm_id: str) -> Path:
    if not re.fullmatch(r"swarm-[a-z0-9-]{1,100}", swarm_id or ""):
        raise ValueError("Unknown swarm")
    root = project_dir / "swarms" / swarm_id
    if root.is_symlink() or not (root / "swarm.json").is_file():
        raise ValueError("Unknown swarm")
    return root


def _format_deliverables(artifacts: Any) -> list[dict[str, Any]]:
    if not isinstance(artifacts, dict):
        return []
    return [
        {
            "name": name,
            "bytes": info.get("bytes", 0) if isinstance(info, dict) else 0,
            "sha256": info.get("sha256", "") if isinstance(info, dict) else "",
        }
        for name, info in artifacts.items()
    ]


def _collect_upstream_artifacts(
    project_dir: Path, member_map: dict[str, dict[str, Any]], depends_on: list[str]
) -> list[tuple[Path, Path]]:
    """Collect validated upstream deliverables into ``inputs/upstream/<member>/...``."""
    read_fn = _bound("read", read)
    resolve_fn = _bound("resolve", resolve)
    staged: list[tuple[Path, Path]] = []
    for dep_name in depends_on:
        dep = member_map.get(dep_name)
        if not dep or not dep.get("job_id"):
            continue
        dep_root = resolve_fn(project_dir, dep["job_id"])
        req = read_fn(dep_root / "request.json")
        handoff = read_fn(dep_root / "subagent_result.json")
        if not req or not handoff:
            continue
        work = Path(req["work_directory"]).resolve()
        dep_slug = slugify(dep_name, "upstream")
        for rel_name in handoff.get("artifacts", {}):
            source = work / relative_path(rel_name)
            if source.is_symlink() or not source.resolve().is_relative_to(work):
                continue
            if source.is_file():
                staged.append((source, Path("upstream") / dep_slug / relative_path(rel_name)))
    return staged


def _upstream_handoff_summary(
    project_dir: Path, member_map: dict[str, dict[str, Any]], depends_on: list[str]
) -> str:
    read_fn = _bound("read", read)
    resolve_fn = _bound("resolve", resolve)
    lines: list[str] = []
    for dep_name in depends_on:
        dep = member_map.get(dep_name)
        if not dep or not dep.get("job_id"):
            continue
        handoff = read_fn(resolve_fn(project_dir, dep["job_id"]) / "subagent_result.json")
        summary = handoff.get("summary") or f"Status: {dep.get('status')}"
        artifacts = list((handoff.get("artifacts") or {}).keys())
        lines.append(f"- {dep_name} ({dep.get('role', 'worker')}): {summary} | files={artifacts}")
    return "\n".join(lines)


def _refresh_member_state(
    project_dir: Path, member: dict[str, Any], *, include_files: bool = True
) -> dict[str, Any]:
    job_id = member.get("job_id")
    enriched = dict(member)
    if not job_id:
        enriched["live"] = False
        enriched["elapsed_seconds"] = 0
        enriched["deliverables"] = []
        return enriched
    snapshot_fn = _bound("snapshot", snapshot)
    read_fn = _bound("read", read)
    resolve_fn = _bound("resolve", resolve)
    try:
        job = snapshot_fn(
            project_dir, job_id, include_files=include_files, summary=not include_files
        )
    except ValueError:
        enriched["live"] = False
        return enriched
    enriched["status"] = job["status"]
    enriched["live"] = bool(job.get("live")) and job["status"] not in TERMINAL
    enriched["elapsed_seconds"] = job.get("elapsed_seconds", 0)
    enriched["created_at"] = job.get("created_at")
    enriched["error"] = job.get("error")
    if include_files:
        enriched["output"] = job.get("output", "")
        enriched["files"] = job.get("files", [])
        handoff = job.get("subagent_result")
        handoff_dict: dict[str, Any] = handoff if isinstance(handoff, dict) else {}
        enriched["handoff"] = handoff_dict
        enriched["deliverables"] = _format_deliverables(handoff_dict.get("artifacts"))
    else:
        job_root = resolve_fn(project_dir, job_id)
        handoff = read_fn(job_root / "subagent_result.json")
        if isinstance(handoff, dict) and handoff:
            enriched["handoff"] = {
                "status": handoff.get("status"),
                "summary": handoff.get("summary", ""),
                "checks": handoff.get("checks", []),
                "unresolved": handoff.get("unresolved", []),
            }
            enriched["deliverables"] = _format_deliverables(handoff.get("artifacts"))
        else:
            enriched["deliverables"] = []
    return enriched


def _aggregate_status(members: list[dict[str, Any]], controller_live: bool, saved: str) -> str:
    statuses = [m.get("status", "queued") for m in members]
    any_live = controller_live or any(m.get("live") for m in members)
    return aggregate_swarm_status(statuses, saved_status=saved, live_controller=any_live)


def swarm_snapshot(
    project_dir: Path,
    swarm_id: str,
    *,
    include_board: bool = True,
    include_files: bool = True,
) -> dict[str, Any]:
    read_fn = _bound("read", read)
    swarm_dir = _swarm_root(project_dir, swarm_id)
    record = read_fn(swarm_dir / "swarm.json")
    controller_live = _is_alive(read_fn(swarm_dir / "process.json"))
    members = [
        _refresh_member_state(project_dir, m, include_files=include_files)
        for m in record.get("members", [])
    ]
    statuses = [m.get("status", "queued") for m in members]
    status = _aggregate_status(members, controller_live, record.get("status", "running"))
    counts = summarize_member_counts(statuses)
    now = _bound("time", time).time()
    finished_at = record.get("finished_at")
    board_reader = _bound("read_board", read_board)
    head_reader = _bound("board_head_seq", board_head_seq)
    board_entries: list[dict[str, Any]] | None = None
    if include_board and board_reader is read_board and head_reader is board_head_seq:
        head_seq, board_entries = read_board_with_head(swarm_dir)
    else:
        head_seq = head_reader(swarm_dir)
        if include_board:
            board_entries = board_reader(swarm_dir)
    result: dict[str, Any] = {
        "id": record["id"],
        "title": record.get("title", "Research swarm"),
        "objective": record.get("objective", ""),
        "strategy": record.get("strategy", "parallel_explore"),
        "max_concurrent": record.get("max_concurrent"),
        "status": status,
        "live": controller_live or any(m.get("live") for m in members),
        "created_at": record.get("created_at", now),
        "finished_at": finished_at,
        "elapsed_seconds": max(0, (finished_at or now) - record.get("created_at", now)),
        "source_turn": record.get("source_turn"),
        "scientific_status": "exploration",
        "counts": counts,
        "head_seq": head_seq,
        "members": members,
    }
    if board_entries is not None:
        result["board"] = board_entries
    return result


def list_swarms(project_dir: Path) -> list[dict[str, Any]]:
    """List durable swarms plus standalone legacy subagent batches for the Swarm GUI."""
    snapshot_fn = _bound("swarm_snapshot", swarm_snapshot)
    list_jobs_fn = _bound("list_jobs", list_jobs)
    swarms: list[dict[str, Any]] = []
    owned_jobs: set[str] = set()
    swarms_root = project_dir / "swarms"
    if swarms_root.is_dir():
        for path in sorted(swarms_root.glob("*/swarm.json")):
            if path.is_symlink() or path.parent.is_symlink():
                continue
            try:
                snap = snapshot_fn(
                    project_dir, path.parent.name, include_board=False, include_files=False
                )
            except (ValueError, OSError):
                continue
            for member in snap.get("members", []):
                if member.get("job_id"):
                    owned_jobs.add(member["job_id"])
            swarms.append(snap)
    # Surface legacy run_subagents batches gracefully as read-only swarm summaries.
    standalone = [
        job
        for job in list_jobs_fn(project_dir, summary=True)
        if job.get("subagent") and job["id"] not in owned_jobs
    ]
    if standalone:
        by_turn: dict[str, list[dict[str, Any]]] = {}
        for job in standalone:
            by_turn.setdefault(str(job.get("source_turn") or "batch"), []).append(job)
        for turn_key, jobs in by_turn.items():
            members = [
                {
                    "name": j["name"],
                    "slug": slugify(j["name"], "worker"),
                    "role": "worker",
                    "stage": 0,
                    "depends_on": [],
                    "job_id": j["id"],
                    "status": j["status"],
                    "live": bool(j.get("live")),
                    "elapsed_seconds": j.get("elapsed_seconds", 0),
                    "deliverables": [],
                }
                for j in jobs
            ]
            live = any(m["live"] for m in members)
            swarms.append(
                {
                    "id": f"legacy-{turn_key}",
                    "legacy": True,
                    "title": f"Subagents ({len(members)})",
                    "objective": "",
                    "strategy": "parallel_explore",
                    "status": _aggregate_status(members, live, "running" if live else "completed"),
                    "live": live,
                    "created_at": min((j.get("created_at", 0) for j in jobs), default=0),
                    "elapsed_seconds": max((j.get("elapsed_seconds", 0) for j in jobs), default=0),
                    "counts": summarize_member_counts([m["status"] for m in members]),
                    "members": members,
                }
            )
    swarms.sort(key=lambda item: item.get("created_at", 0), reverse=True)
    return swarms


def post_board_message(
    project_dir: Path,
    swarm_id: str,
    *,
    sender: str,
    sender_role: str,
    content: str,
    recipient: str = "all",
    kind: str = "steering",
    mode: str = "steer",
    steer_live: bool = True,
) -> dict[str, Any]:
    """Post a message to the swarm board and steer matching live workers immediately."""
    read_fn = _bound("read", read)
    append_fn = _bound("append_board", append_board)
    snapshot_fn = _bound("snapshot", snapshot)
    resolve_fn = _bound("resolve", resolve)
    steer_fn = _bound("submit_worker_steering", submit_worker_steering)
    swarm_dir = _swarm_root(project_dir, swarm_id)
    record = read_fn(swarm_dir / "swarm.json")
    entry = append_fn(
        swarm_dir,
        sender=sender,
        sender_role=sender_role,
        recipient=recipient,
        kind=kind,
        content=content,
    )
    steered: list[str] = []
    if steer_live and kind in {"steering", "message", "brief"}:
        target = (recipient or "all").strip()
        for member in record.get("members", []):
            job_id = member.get("job_id")
            if not job_id:
                continue
            if target != "all" and target.lower() not in {
                member["name"].lower(),
                member.get("slug", "").lower(),
                job_id.lower(),
            }:
                continue
            try:
                job = snapshot_fn(project_dir, job_id, summary=True)
            except ValueError:
                continue
            if job.get("live"):
                steer_fn(
                    resolve_fn(project_dir, job_id),
                    f"[{sender} -> @{target}]: {content}",
                    sender=sender,
                    mode=mode,
                )
                steered.append(member["name"])
    return {"message": entry, "steered_workers": steered}


def import_swarm_deliverables(
    project_dir: Path,
    swarm_id: str,
    worker_id: str,
    files: list[str] | None = None,
    *,
    overwrite: bool = False,
) -> dict[str, Any]:
    """Import validated SHA-256 deliverables from a swarm worker into conversation files."""
    read_fn = _bound("read", read)
    append_fn = _bound("append_board", append_board)
    import_fn = _bound("import_subagent_outputs", import_subagent_outputs)
    subagent_snap_fn = _bound("subagent_snapshot", subagent_snapshot)
    swarm_snap_fn = _bound("swarm_snapshot", swarm_snapshot)
    if not swarm_id.startswith("legacy-"):
        swarm_dir = _swarm_root(project_dir, swarm_id)
        record = read_fn(swarm_dir / "swarm.json")
        member = next(
            (m for m in record.get("members", []) if worker_id in {m.get("job_id"), m["name"]}),
            None,
        )
        if not member or not member.get("job_id"):
            raise ValueError("Choose a swarm worker with a completed run")
        job_id = member["job_id"]
        receipts = import_fn(project_dir, job_id, files, overwrite=overwrite)
        if receipts:
            names = ", ".join(r["artifact"] for r in receipts)
            append_fn(
                swarm_dir,
                sender="Operator",
                sender_role="coordinator",
                recipient=member["name"],
                kind="handoff",
                content=f"Imported validated deliverables from @{member['name']}: {names}",
                attachments=[r["artifact"] for r in receipts],
            )
        return {
            "imported": receipts,
            "worker": subagent_snap_fn(project_dir, job_id),
            "swarm": swarm_snap_fn(project_dir, swarm_id),
        }
    receipts = import_fn(project_dir, worker_id, files, overwrite=overwrite)
    return {"imported": receipts, "worker": subagent_snap_fn(project_dir, worker_id)}
