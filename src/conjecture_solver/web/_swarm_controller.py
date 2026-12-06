"""Durable DAG scheduler controller loop and CLI entry point for web swarms."""

from __future__ import annotations

import argparse
import contextlib
import os
import signal
import time
from pathlib import Path
from typing import Any

from ..process_identity import read_process_identity
from ..research_storage import put
from ..swarm_core import (
    SWARM_ACTIVE_STATES,
    SWARM_NON_SUCCESS_TERMINAL,
    append_board,
    swarm_lock,
)
from ._swarm_launch import _launch_member_job
from ._swarm_state import (
    _aggregate_status,
    _bound,
    _collect_upstream_artifacts,
    _upstream_handoff_summary,
)
from .jobs import TERMINAL, cancel, read, resolve, snapshot


def _poll_active_members(
    project_dir: Path,
    swarm_dir: Path,
    members: list[dict[str, Any]],
    *,
    cancelled: bool,
    announced_terminal: set[str],
) -> tuple[int, bool]:
    read_fn = _bound("read", read)
    resolve_fn = _bound("resolve", resolve)
    snapshot_fn = _bound("snapshot", snapshot)
    cancel_fn = _bound("cancel", cancel)
    append_fn = _bound("append_board", append_board)

    active_live = 0
    changed = False
    for m in members:
        job_id = m.get("job_id")
        if not job_id:
            continue
        try:
            job = snapshot_fn(project_dir, job_id, summary=True)
        except ValueError:
            continue
        if job["status"] != m.get("status"):
            m["status"] = job["status"]
            changed = True
        if job.get("live") and job["status"] not in TERMINAL:
            active_live += 1
            if cancelled:
                with contextlib.suppress(ValueError, OSError):
                    cancel_fn(project_dir, job_id)
        elif job["status"] in TERMINAL and job_id not in announced_terminal:
            announced_terminal.add(job_id)
            handoff = read_fn(resolve_fn(project_dir, job_id) / "subagent_result.json")
            summary = handoff.get("summary") or f"Finished with status: {job['status']}"
            artifacts = list((handoff.get("artifacts") or {}).keys())
            append_fn(
                swarm_dir,
                sender=m["name"],
                sender_role=m.get("role", "worker"),
                recipient="all",
                kind="handoff" if job["status"] == "succeeded" else "alert",
                content=summary,
                attachments=artifacts,
            )
    return active_live, changed


def _dispatch_ready_members(
    workspace: Any,
    project_dir: Path,
    swarm_dir: Path,
    record: dict[str, Any],
    members: list[dict[str, Any]],
    member_map: dict[str, dict[str, Any]],
    *,
    active_live: int,
) -> tuple[int, bool]:
    append_fn = _bound("append_board", append_board)
    launch_member_fn = _bound("_launch_member_job", _launch_member_job)
    raw_max_conc = record.get("max_concurrent")
    max_conc = None if raw_max_conc is None else max(1, int(raw_max_conc))
    changed = False
    for m in members:
        if m.get("job_id") or m.get("status") not in {"queued", "waiting_deps"}:
            continue
        deps = [member_map[d] for d in m.get("depends_on", []) if d in member_map]
        if any(d.get("status") in SWARM_NON_SUCCESS_TERMINAL for d in deps):
            m["status"] = "skipped"
            changed = True
            append_fn(
                swarm_dir,
                sender="Coordinator",
                sender_role="coordinator",
                recipient=m["name"],
                kind="alert",
                content=f"Skipped @{m['name']} because an upstream dependency did not succeed.",
            )
            continue
        deps_ready = all(d.get("status") == "succeeded" and d.get("job_id") for d in deps)
        if not deps_ready:
            continue
        if max_conc is not None and active_live >= max_conc:
            continue
        upstream = _collect_upstream_artifacts(project_dir, member_map, m["depends_on"])
        up_summary = _upstream_handoff_summary(project_dir, member_map, m["depends_on"])
        try:
            job = launch_member_fn(
                workspace,
                project_dir,
                swarm_dir,
                record,
                m,
                upstream_artifacts=upstream,
                upstream_summary=up_summary,
            )
            m["job_id"] = job["id"]
            m["status"] = job["status"]
            active_live += 1
            changed = True
        except Exception as error:
            m["status"] = "failed"
            m["error"] = str(error)
            changed = True
            append_fn(
                swarm_dir,
                sender="Coordinator",
                sender_role="coordinator",
                recipient=m["name"],
                kind="alert",
                content=f"Could not launch @{m['name']}: {error}",
            )
    return active_live, changed


def _persist_member_updates(
    swarm_dir: Path,
    members: list[dict[str, Any]],
    initial_jobs: dict[str, Any],
) -> bool:
    read_fn = _bound("read", read)
    put_fn = _bound("put", put)
    lock_fn = _bound("swarm_lock", swarm_lock)
    time_mod = _bound("time", time)
    with lock_fn(swarm_dir):
        fresh = read_fn(swarm_dir / "swarm.json")
        by_name = {m["name"]: m for m in members}
        merged = [
            by_name[fm["name"]]
            if fm["name"] in by_name and fm.get("job_id") == initial_jobs.get(fm["name"])
            else fm
            for fm in fresh.get("members", [])
        ]
        fresh["members"] = merged
        fresh["updated_at"] = time_mod.time()
        put_fn(swarm_dir / "swarm.json", fresh)
        return any(m.get("status") in SWARM_ACTIVE_STATES for m in merged)


def _finalize_swarm(
    swarm_dir: Path,
    members: list[dict[str, Any]],
    *,
    cancelled: bool,
) -> int | None:
    read_fn = _bound("read", read)
    put_fn = _bound("put", put)
    lock_fn = _bound("swarm_lock", swarm_lock)
    time_mod = _bound("time", time)
    with lock_fn(swarm_dir):
        fresh = read_fn(swarm_dir / "swarm.json")
        merged = fresh.get("members", members)
        if any(m.get("status") in SWARM_ACTIVE_STATES for m in merged):
            return None
        final_status = _aggregate_status(merged, False, "cancelled" if cancelled else "completed")
        now = time_mod.time()
        fresh["status"] = final_status
        fresh["finished_at"] = now
        fresh["updated_at"] = now
        put_fn(swarm_dir / "swarm.json", fresh)
        proc_path = swarm_dir / "process.json"
        if read_fn(proc_path).get("pid") == os.getpid():
            proc_path.unlink(missing_ok=True)
    return 0 if final_status == "completed" else 1


def run_swarm_controller(swarm_dir: Path) -> int:
    """Durable DAG scheduler for one multi-agent swarm."""
    swarm_dir = Path(swarm_dir).resolve()
    read_identity = _bound("read_process_identity", read_process_identity)
    put_fn = _bound("put", put)
    read_fn = _bound("read", read)
    time_mod = _bound("time", time)
    identity = read_identity(os.getpid(), run_directory=swarm_dir)
    if identity:
        put_fn(swarm_dir / "process.json", identity.model_dump(mode="json"))
    stopped = False

    def handle_stop(*_: Any) -> None:
        nonlocal stopped
        stopped = True

    signal.signal(signal.SIGTERM, handle_stop)
    signal.signal(signal.SIGINT, handle_stop)
    announced_terminal: set[str] = set()
    from .workspace import Workspace

    poll_delays = (0.02, 0.04, 0.08, 0.15, 0.2)
    poll_step = 0
    while True:
        record = read_fn(swarm_dir / "swarm.json")
        if not record:
            return 1
        project_dir = swarm_dir.parent.parent
        workspace = Workspace(record["workspace_root"])
        cancelled = stopped or read_fn(swarm_dir / "control.json").get("command") == "cancel"
        members = record.get("members", [])
        initial_jobs = {m["name"]: m.get("job_id") for m in members}
        member_map = {m["name"]: m for m in members}

        active_live, changed = _poll_active_members(
            project_dir,
            swarm_dir,
            members,
            cancelled=cancelled,
            announced_terminal=announced_terminal,
        )
        if cancelled:
            for m in members:
                if not m.get("job_id") and m.get("status") in {"queued", "waiting_deps"}:
                    m["status"] = "cancelled"
                    changed = True
        else:
            active_live, dispatched = _dispatch_ready_members(
                workspace,
                project_dir,
                swarm_dir,
                record,
                members,
                member_map,
                active_live=active_live,
            )
            changed = changed or dispatched

        pending = any(m.get("status") in SWARM_ACTIVE_STATES for m in members)
        if changed:
            pending = _persist_member_updates(swarm_dir, members, initial_jobs)
        if not pending and active_live == 0:
            exit_code = _finalize_swarm(swarm_dir, members, cancelled=cancelled)
            if exit_code is not None:
                return exit_code
            continue
        if changed:
            poll_step = 0
        delay = poll_delays[min(poll_step, len(poll_delays) - 1)]
        poll_step += 1
        time_mod.sleep(delay)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--run", type=Path, required=True)
    args = parser.parse_args()
    return _bound("run_swarm_controller", run_swarm_controller)(args.run)
