"""Coordinated multi-agent swarm orchestration with DAG stages and shared message board.

Swarm workers run in isolated ``simulations/<id>/workspace/`` folders with frozen inputs,
validated ``HELPER_RESULT.json`` handoffs, SHA-256 deliverables, live mid-turn steering,
and an append-only shared board (``board.jsonl``). All swarm outputs remain tagged as
``exploration`` until explicitly reviewed through Simjecture's evidence gates.
"""

from __future__ import annotations

import argparse
import contextlib
import fcntl
import os
import re
import signal
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from ..mvp_launch import ProcessIdentity, process_identity_matches, read_process_identity
from ..research_helpers import relative_path
from ..research_service import put
from ..swarm_core import (
    DEFAULT_MAX_CONCURRENT as DEFAULT_MAX_CONCURRENT,
)
from ..swarm_core import (
    MAX_BOARD_MESSAGE_CHARS as MAX_BOARD_MESSAGE_CHARS,
)
from ..swarm_core import (
    SWARM_ACTIVE_STATES,
    SWARM_NON_SUCCESS_TERMINAL,
    aggregate_swarm_status,
    board_head_seq,
    slugify,
    summarize_member_counts,
    swarm_lock,
    validate_added_member,
    validate_swarm_spec,
)
from ..swarm_core import (
    SWARM_ROLES as SWARM_ROLES,
)
from ..swarm_core import (
    SWARM_STRATEGIES as SWARM_STRATEGIES,
)
from ..swarm_core import (
    SwarmMemberSpec as SwarmMemberSpec,
)
from ..swarm_core import (
    SwarmSpec as SwarmSpec,
)
from ..swarm_core import (
    append_board as append_board,
)
from ..swarm_core import (
    read_board as read_board,
)
from .jobs import TERMINAL, cancel, list_jobs, read, resolve, selected_inputs, snapshot
from .steering import submit_worker_steering
from .subagents import SubagentTaskSpec, import_subagent_outputs, launch_subagent, subagent_snapshot

_slug = slugify
_swarm_lock = swarm_lock
_validate_swarm_spec = validate_swarm_spec


def _is_alive(record: dict[str, Any] | None) -> bool:
    try:
        return bool(record) and process_identity_matches(ProcessIdentity.model_validate(record))
    except ValueError:
        return False


def _swarm_root(project_dir: Path, swarm_id: str) -> Path:
    if not re.fullmatch(r"swarm-[a-z0-9-]{1,100}", swarm_id or ""):
        raise ValueError("Unknown swarm")
    root = project_dir / "swarms" / swarm_id
    if root.is_symlink() or not (root / "swarm.json").is_file():
        raise ValueError("Unknown swarm")
    return root


def _collect_upstream_artifacts(
    project_dir: Path, member_map: dict[str, dict[str, Any]], depends_on: list[str]
) -> list[tuple[Path, Path]]:
    """Collect validated upstream deliverables into ``inputs/upstream/<member>/...``."""
    staged: list[tuple[Path, Path]] = []
    for dep_name in depends_on:
        dep = member_map.get(dep_name)
        if not dep or not dep.get("job_id"):
            continue
        dep_root = resolve(project_dir, dep["job_id"])
        req = read(dep_root / "request.json")
        handoff = read(dep_root / "subagent_result.json")
        if not req or not handoff:
            continue
        work = Path(req["work_directory"]).resolve()
        dep_slug = _slug(dep_name, "upstream")
        for rel_name in handoff.get("artifacts", {}):
            source = work / relative_path(rel_name)
            if source.is_symlink() or not source.resolve().is_relative_to(work):
                continue
            if source.is_file():
                staged.append((source, Path("upstream") / dep_slug / relative_path(rel_name)))
    return staged


def _member_task_spec(
    member: dict[str, Any],
    swarm: dict[str, Any],
    *,
    upstream_summary: str = "",
) -> SubagentTaskSpec:
    role = member.get("role", "worker")
    task_text = member["task"]
    header_parts = [f"Swarm: {swarm['title']} (strategy: {swarm['strategy']}, role: {role})."]
    if swarm.get("objective"):
        header_parts.append(f"Shared objective: {swarm['objective']}")
    if upstream_summary:
        header_parts.append(f"Upstream handoffs (files in inputs/upstream/):\n{upstream_summary}")
    full_task = "\n".join(header_parts) + "\n\nAssigned task:\n" + task_text
    return SubagentTaskSpec(
        name=member["name"],
        task=full_task[:8000],
        completion_criteria=member["completion_criteria"],
        outputs=member["outputs"],
        input_files=member.get("input_files"),
        timeout_seconds=member.get("timeout_seconds", 600),
    )


def _member_connection(workspace, project_dir: Path, member: dict[str, Any], swarm_id: str) -> Path:
    project = read(project_dir / "project.json")
    override = dict(project)
    if member.get("backend") or member.get("model") or member.get("reasoning_effort"):
        base = dict(project.get("agent") or workspace.default_agent())
        if member.get("backend"):
            base["backend"] = member["backend"]
        if member.get("model"):
            base["model"] = member["model"]
        if member.get("reasoning_effort") is not None:
            base["reasoning_effort"] = member["reasoning_effort"]
        override["agent"] = base
    config = workspace.project_connection(override)
    conn = (
        workspace.root
        / "turn-connections"
        / f"{project_dir.name}-{swarm_id}-{uuid.uuid4().hex[:10]}.json"
    )
    from .workspace import private_json

    private_json(conn, config)
    return conn


def _launch_member_job(
    workspace,
    project_dir: Path,
    swarm_dir: Path,
    swarm: dict[str, Any],
    member: dict[str, Any],
    *,
    upstream_artifacts: list[tuple[Path, Path]] | None = None,
    upstream_summary: str = "",
) -> dict[str, Any]:
    spec = _member_task_spec(member, swarm, upstream_summary=upstream_summary)
    selected = selected_inputs(project_dir, spec.input_files)
    conn_path = _member_connection(workspace, project_dir, member, swarm["id"])
    try:
        job = launch_subagent(
            project_dir,
            spec,
            conn_path,
            selected=selected,
            extra_metadata={
                "swarm_id": swarm["id"],
                "swarm_dir": str(swarm_dir),
                "swarm_role": member.get("role", "worker"),
                "swarm_member": member["name"],
                "swarm_stage": member.get("stage", 0),
                "depends_on": member.get("depends_on", []),
                "model": member.get("model") or "",
                "backend": member.get("backend") or "",
            },
            upstream_artifacts=upstream_artifacts,
        )
    except Exception:
        conn_path.unlink(missing_ok=True)
        raise
    return job


def launch_swarm(workspace, project_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    """Validate, persist, and launch a coordinated multi-agent swarm with DAG controller."""
    spec, stages = _validate_swarm_spec(payload)
    project_dir = workspace.directory(project_id).resolve()
    project = read(project_dir / "project.json")
    # Pre-validate project & per-member inputs and connections before mutating disk.
    for member in spec.members:
        selected_inputs(project_dir, member.input_files)
        override = dict(project)
        if member.backend or member.model or member.reasoning_effort is not None:
            base = dict(project.get("agent") or workspace.default_agent())
            if member.backend:
                base["backend"] = member.backend
            if member.model:
                base["model"] = member.model
            if member.reasoning_effort is not None:
                base["reasoning_effort"] = member.reasoning_effort
            override["agent"] = base
        workspace.project_connection(override)

    swarms_root = project_dir / "swarms"
    swarms_root.mkdir(exist_ok=True)
    slug = _slug(spec.title, "swarm")
    with (swarms_root / ".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        number = len(list(swarms_root.glob("*/swarm.json"))) + 1
        swarm_id = f"swarm-{number:03d}-{slug}"
        while (swarms_root / swarm_id).exists():
            number += 1
            swarm_id = f"swarm-{number:03d}-{slug}"
        swarm_dir = swarms_root / swarm_id
        swarm_dir.mkdir(parents=True)
        members = [
            {
                "name": m.name,
                "slug": _slug(m.name, f"member-{idx + 1}"),
                "role": m.role,
                "task": m.task,
                "completion_criteria": m.completion_criteria,
                "outputs": m.outputs,
                "input_files": m.input_files,
                "depends_on": m.depends_on,
                "stage": stages[m.name],
                "timeout_seconds": m.timeout_seconds,
                "backend": m.backend,
                "model": m.model,
                "reasoning_effort": m.reasoning_effort,
                "job_id": None,
                "status": "waiting_deps" if m.depends_on else "queued",
                "history": [],
            }
            for idx, m in enumerate(spec.members)
        ]
        swarm_record = {
            "id": swarm_id,
            "project_id": project_id,
            "workspace_root": str(workspace.root),
            "title": spec.title,
            "objective": spec.objective,
            "strategy": spec.strategy,
            "max_concurrent": spec.max_concurrent,
            "status": "running",
            "created_at": time.time(),
            "updated_at": time.time(),
            "finished_at": None,
            "source_turn": project.get("active_turn"),
            "scientific_status": "exploration",
            "members": members,
        }
        put(swarm_dir / "swarm.json", swarm_record)
    brief_lines = [f"Swarm '{spec.title}' launched ({spec.strategy}, {len(members)} agents)."]
    if spec.objective:
        brief_lines.append(f"Objective: {spec.objective[:800]}")
    used_chars = sum(len(line) + 1 for line in brief_lines)
    for idx, m in enumerate(members):
        deps = f" [after {', '.join(m['depends_on'])}]" if m["depends_on"] else ""
        line = f"- @{m['name']} ({m['role']}){deps}: {m['task'].splitlines()[0][:140]}"
        if used_chars + len(line) + 64 > MAX_BOARD_MESSAGE_CHARS:
            remaining = len(members) - idx
            brief_lines.append(f"... and {remaining} more agents.")
            break
        brief_lines.append(line)
        used_chars += len(line) + 1
    append_board(
        swarm_dir,
        sender="Coordinator",
        sender_role="coordinator",
        recipient="all",
        kind="brief",
        content="\n".join(brief_lines)[:MAX_BOARD_MESSAGE_CHARS],
    )
    _start_controller(project_dir, swarm_dir)
    if spec.wait:
        stage_budget = sum(
            max(m["timeout_seconds"] for m in members if m["stage"] == st)
            for st in sorted({m["stage"] for m in members})
        )
        if spec.max_concurrent is None:
            wait_budget = min(stage_budget, 14400.0) + 30.0
        else:
            total_work = sum(m["timeout_seconds"] for m in members)
            parallel_bound = max(stage_budget, total_work / spec.max_concurrent)
            wait_budget = min(parallel_bound, total_work, 14400.0) + 30.0
        deadline = time.monotonic() + wait_budget
        poll_delays = (0.02, 0.04, 0.08, 0.15, 0.2)
        poll_step = 0
        while time.monotonic() < deadline:
            snap = swarm_snapshot(project_dir, swarm_id, include_board=False, include_files=False)
            terminal_swarm = {"completed", "partial", "failed", "cancelled"}
            if snap["status"] in terminal_swarm and not snap["live"]:
                break
            delay = poll_delays[min(poll_step, len(poll_delays) - 1)]
            poll_step += 1
            time.sleep(min(delay, max(0.0, deadline - time.monotonic())))
    return swarm_snapshot(project_dir, swarm_id, include_board=True, include_files=True)


def _start_controller(project_dir: Path, swarm_dir: Path) -> None:
    env = os.environ.copy()
    env["PYTHONPATH"] = str(Path(__file__).resolve().parents[2])
    env["PATH"] = str(Path(sys.executable).parent) + os.pathsep + env.get("PATH", "")
    cmd = [sys.executable, "-m", "conjecture_solver.web.swarm", "--run", str(swarm_dir)]
    with (swarm_dir / "controller.log").open("ab") as log:
        process = subprocess.Popen(
            cmd,
            env=env,
            cwd=project_dir,
            stdout=log,
            stderr=log,
            stdin=subprocess.DEVNULL,
            start_new_session=True,
        )
    identity = read_process_identity(process.pid, cmd, run_directory=swarm_dir)
    if identity:
        put(swarm_dir / "process.json", identity.model_dump(mode="json"))
    threading.Thread(target=process.wait, daemon=True).start()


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
    try:
        job = snapshot(project_dir, job_id, include_files=include_files, summary=not include_files)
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
        handoff = job.get("subagent_result") or {}
        enriched["handoff"] = handoff
        enriched["deliverables"] = [
            {"name": name, "bytes": info.get("bytes", 0), "sha256": info.get("sha256", "")}
            for name, info in (handoff.get("artifacts") or {}).items()
        ]
    else:
        job_root = resolve(project_dir, job_id)
        handoff = read(job_root / "subagent_result.json")
        if handoff:
            enriched["handoff"] = {
                "status": handoff.get("status"),
                "summary": handoff.get("summary", ""),
                "checks": handoff.get("checks", []),
                "unresolved": handoff.get("unresolved", []),
            }
            enriched["deliverables"] = [
                {"name": name, "bytes": info.get("bytes", 0), "sha256": info.get("sha256", "")}
                for name, info in (handoff.get("artifacts") or {}).items()
            ]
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
    swarm_dir = _swarm_root(project_dir, swarm_id)
    record = read(swarm_dir / "swarm.json")
    controller_live = _is_alive(read(swarm_dir / "process.json"))
    members = [
        _refresh_member_state(project_dir, m, include_files=include_files)
        for m in record.get("members", [])
    ]
    statuses = [m.get("status", "queued") for m in members]
    status = _aggregate_status(members, controller_live, record.get("status", "running"))
    counts = summarize_member_counts(statuses)
    now = time.time()
    finished_at = record.get("finished_at")
    result = {
        "id": record["id"],
        "title": record.get("title", "Research swarm"),
        "objective": record.get("objective", ""),
        "strategy": record.get("strategy", "parallel_explore"),
        "max_concurrent": record.get("max_concurrent"),
        "status": status,
        "live": controller_live or any(m.get("live") for m in members),
        "created_at": record.get("created_at", now),
        "finished_at": finished_at,
        "elapsed_seconds": max(
            0, (finished_at or now) - record.get("created_at", now)
        ),
        "source_turn": record.get("source_turn"),
        "scientific_status": "exploration",
        "counts": counts,
        "head_seq": board_head_seq(swarm_dir),
        "members": members,
    }
    if include_board:
        result["board"] = read_board(swarm_dir)
    return result


def list_swarms(project_dir: Path) -> list[dict[str, Any]]:
    """List durable swarms plus standalone legacy subagent batches for the Swarm GUI."""
    swarms: list[dict[str, Any]] = []
    owned_jobs: set[str] = set()
    swarms_root = project_dir / "swarms"
    if swarms_root.is_dir():
        for path in sorted(swarms_root.glob("*/swarm.json")):
            if path.is_symlink() or path.parent.is_symlink():
                continue
            try:
                snap = swarm_snapshot(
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
        for job in list_jobs(project_dir, summary=True)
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
                    "slug": _slug(j["name"], "worker"),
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
    swarm_dir = _swarm_root(project_dir, swarm_id)
    record = read(swarm_dir / "swarm.json")
    entry = append_board(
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
                job = snapshot(project_dir, job_id, summary=True)
            except ValueError:
                continue
            if job.get("live"):
                submit_worker_steering(
                    resolve(project_dir, job_id),
                    f"[{sender} -> @{target}]: {content}",
                    sender=sender,
                    mode=mode,
                )
                steered.append(member["name"])
    return {"message": entry, "steered_workers": steered}


def control_swarm(
    workspace,
    project_id: str,
    swarm_id: str,
    action: str,
    *,
    worker_id: str | None = None,
    worker_spec: dict[str, Any] | None = None,
    max_concurrent: int | None = None,
) -> dict[str, Any]:
    """Perform lifecycle actions on a swarm or individual worker."""
    project_dir = workspace.directory(project_id).resolve()
    swarm_dir = _swarm_root(project_dir, swarm_id)
    if action == "stop_swarm":
        put(swarm_dir / "control.json", {"command": "cancel", "at": time.time()})
        record = read(swarm_dir / "swarm.json")
        for member in record.get("members", []):
            if member.get("job_id"):
                with contextlib.suppress(ValueError, OSError):
                    cancel(project_dir, member["job_id"])
        append_board(
            swarm_dir,
            sender="Operator",
            sender_role="coordinator",
            recipient="all",
            kind="alert",
            content="Swarm stop requested; cancelling active workers.",
        )
        return swarm_snapshot(project_dir, swarm_id)

    if action == "stop_worker":
        if not worker_id:
            raise ValueError("Choose a swarm worker to stop")
        record = read(swarm_dir / "swarm.json")
        member = next(
            (m for m in record.get("members", []) if worker_id in {m.get("job_id"), m["name"]}),
            None,
        )
        if not member or not member.get("job_id"):
            raise ValueError("Swarm worker is not currently running")
        cancel(project_dir, member["job_id"])
        append_board(
            swarm_dir,
            sender="Operator",
            sender_role="coordinator",
            recipient=member["name"],
            kind="alert",
            content=f"Stop requested for @{member['name']}.",
        )
        return swarm_snapshot(project_dir, swarm_id)

    if action == "retry_worker":
        if not worker_id:
            raise ValueError("Choose a swarm worker to retry")
        with _swarm_lock(swarm_dir):
            record = read(swarm_dir / "swarm.json")
            member = next(
                (
                    m
                    for m in record.get("members", [])
                    if worker_id in {m.get("job_id"), m["name"]}
                ),
                None,
            )
            if not member:
                raise ValueError("Swarm worker not found")
            if member.get("job_id"):
                current = snapshot(project_dir, member["job_id"], summary=True)
                if current.get("live") and current.get("status") not in TERMINAL:
                    raise ValueError("Stop the running worker before retrying it")
                member.setdefault("history", []).append(member["job_id"])
            member_map = {m["name"]: m for m in record.get("members", [])}
            upstream = _collect_upstream_artifacts(project_dir, member_map, member["depends_on"])
            job = _launch_member_job(
                workspace, project_dir, swarm_dir, record, member, upstream_artifacts=upstream
            )
            member["job_id"] = job["id"]
            member["status"] = job["status"]
            record["status"] = "running"
            record["finished_at"] = None
            record["updated_at"] = time.time()
            put(swarm_dir / "swarm.json", record)
            if not _is_alive(read(swarm_dir / "process.json")):
                (swarm_dir / "control.json").unlink(missing_ok=True)
                _start_controller(project_dir, swarm_dir)
        append_board(
            swarm_dir,
            sender="Operator",
            sender_role="coordinator",
            recipient=member["name"],
            kind="brief",
            content=f"Retried @{member['name']} as {job['id']}.",
        )
        return swarm_snapshot(project_dir, swarm_id)

    if action == "add_worker":
        if not isinstance(worker_spec, dict):
            raise ValueError("Provide a worker specification")
        with swarm_lock(swarm_dir):
            record = read(swarm_dir / "swarm.json")
            members = record.get("members", [])
            member_spec, stage = validate_added_member(members, worker_spec)
            selected_inputs(project_dir, member_spec.input_files)
            entry = {
                "name": member_spec.name,
                "slug": slugify(member_spec.name, f"member-{len(members) + 1}"),
                "role": member_spec.role,
                "task": member_spec.task,
                "completion_criteria": member_spec.completion_criteria,
                "outputs": member_spec.outputs,
                "input_files": member_spec.input_files,
                "depends_on": member_spec.depends_on,
                "stage": stage,
                "timeout_seconds": member_spec.timeout_seconds,
                "backend": member_spec.backend,
                "model": member_spec.model,
                "reasoning_effort": member_spec.reasoning_effort,
                "job_id": None,
                "status": "waiting_deps" if member_spec.depends_on else "queued",
                "history": [],
            }
            members.append(entry)
            record["status"] = "running"
            record["finished_at"] = None
            record["updated_at"] = time.time()
            put(swarm_dir / "swarm.json", record)
            if not _is_alive(read(swarm_dir / "process.json")):
                (swarm_dir / "control.json").unlink(missing_ok=True)
                _start_controller(project_dir, swarm_dir)
        append_board(
            swarm_dir,
            sender="Coordinator",
            sender_role="coordinator",
            recipient=member_spec.name,
            kind="brief",
            content=f"Added @{member_spec.name} ({member_spec.role}): {member_spec.task[:200]}",
        )
        return swarm_snapshot(project_dir, swarm_id)

    if action == "set_max_concurrent":
        if max_concurrent is not None and (
            isinstance(max_concurrent, bool)
            or not isinstance(max_concurrent, int)
            or max_concurrent < 1
        ):
            raise ValueError("max_concurrent must be null (uncapped) or an integer >= 1")
        with swarm_lock(swarm_dir):
            record = read(swarm_dir / "swarm.json")
            record["max_concurrent"] = max_concurrent
            record["updated_at"] = time.time()
            put(swarm_dir / "swarm.json", record)
        cap_label = "uncapped" if max_concurrent is None else str(max_concurrent)
        append_board(
            swarm_dir,
            sender="Operator",
            sender_role="coordinator",
            recipient="all",
            kind="brief",
            content=f"Updated max concurrent workers to {cap_label}.",
        )
        return swarm_snapshot(project_dir, swarm_id)

    raise ValueError("Unsupported swarm control action")


def import_swarm_deliverables(
    project_dir: Path,
    swarm_id: str,
    worker_id: str,
    files: list[str] | None = None,
    *,
    overwrite: bool = False,
) -> dict[str, Any]:
    """Import validated SHA-256 deliverables from a swarm worker into conversation files."""
    if not swarm_id.startswith("legacy-"):
        swarm_dir = _swarm_root(project_dir, swarm_id)
        record = read(swarm_dir / "swarm.json")
        member = next(
            (m for m in record.get("members", []) if worker_id in {m.get("job_id"), m["name"]}),
            None,
        )
        if not member or not member.get("job_id"):
            raise ValueError("Choose a swarm worker with a completed run")
        job_id = member["job_id"]
        receipts = import_subagent_outputs(project_dir, job_id, files, overwrite=overwrite)
        if receipts:
            names = ", ".join(r["artifact"] for r in receipts)
            append_board(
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
            "worker": subagent_snapshot(project_dir, job_id),
            "swarm": swarm_snapshot(project_dir, swarm_id),
        }
    receipts = import_subagent_outputs(project_dir, worker_id, files, overwrite=overwrite)
    return {"imported": receipts, "worker": subagent_snapshot(project_dir, worker_id)}


def _upstream_handoff_summary(
    project_dir: Path, member_map: dict[str, dict[str, Any]], depends_on: list[str]
) -> str:
    lines: list[str] = []
    for dep_name in depends_on:
        dep = member_map.get(dep_name)
        if not dep or not dep.get("job_id"):
            continue
        handoff = read(resolve(project_dir, dep["job_id"]) / "subagent_result.json")
        summary = handoff.get("summary") or f"Status: {dep.get('status')}"
        artifacts = list((handoff.get("artifacts") or {}).keys())
        lines.append(f"- {dep_name} ({dep.get('role', 'worker')}): {summary} | files={artifacts}")
    return "\n".join(lines)


def run_swarm_controller(swarm_dir: Path) -> int:
    """Durable DAG scheduler for one multi-agent swarm."""
    swarm_dir = Path(swarm_dir).resolve()
    identity = read_process_identity(os.getpid(), run_directory=swarm_dir)
    if identity:
        put(swarm_dir / "process.json", identity.model_dump(mode="json"))
    stopped = False

    def handle_stop(*_):
        nonlocal stopped
        stopped = True

    signal.signal(signal.SIGTERM, handle_stop)
    signal.signal(signal.SIGINT, handle_stop)
    announced_terminal: set[str] = set()
    from .workspace import Workspace

    poll_delays = (0.02, 0.04, 0.08, 0.15, 0.2)
    poll_step = 0
    while True:
        record = read(swarm_dir / "swarm.json")
        if not record:
            return 1
        project_dir = swarm_dir.parent.parent
        workspace = Workspace(record["workspace_root"])
        cancelled = stopped or read(swarm_dir / "control.json").get("command") == "cancel"
        members = record.get("members", [])
        initial_jobs = {m["name"]: m.get("job_id") for m in members}
        member_map = {m["name"]: m for m in members}
        changed = False
        active_live = 0

        for m in members:
            job_id = m.get("job_id")
            if not job_id:
                continue
            try:
                job = snapshot(project_dir, job_id, summary=True)
            except ValueError:
                continue
            if job["status"] != m.get("status"):
                m["status"] = job["status"]
                changed = True
            if job.get("live") and job["status"] not in TERMINAL:
                active_live += 1
                if cancelled:
                    with contextlib.suppress(ValueError, OSError):
                        cancel(project_dir, job_id)
            elif job["status"] in TERMINAL and job_id not in announced_terminal:
                announced_terminal.add(job_id)
                handoff = read(resolve(project_dir, job_id) / "subagent_result.json")
                summary = handoff.get("summary") or f"Finished with status: {job['status']}"
                artifacts = list((handoff.get("artifacts") or {}).keys())
                append_board(
                    swarm_dir,
                    sender=m["name"],
                    sender_role=m.get("role", "worker"),
                    recipient="all",
                    kind="handoff" if job["status"] == "succeeded" else "alert",
                    content=summary,
                    attachments=artifacts,
                )

        if cancelled:
            for m in members:
                if not m.get("job_id") and m.get("status") in {"queued", "waiting_deps"}:
                    m["status"] = "cancelled"
                    changed = True
        else:
            raw_max_conc = record.get("max_concurrent")
            max_conc = None if raw_max_conc is None else max(1, int(raw_max_conc))
            for m in members:
                if m.get("job_id") or m.get("status") not in {"queued", "waiting_deps"}:
                    continue
                deps = [member_map[d] for d in m.get("depends_on", []) if d in member_map]
                if any(d.get("status") in SWARM_NON_SUCCESS_TERMINAL for d in deps):
                    m["status"] = "skipped"
                    changed = True
                    append_board(
                        swarm_dir,
                        sender="Coordinator",
                        sender_role="coordinator",
                        recipient=m["name"],
                        kind="alert",
                        content=(
                            f"Skipped @{m['name']} because an upstream dependency did not succeed."
                        ),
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
                    job = _launch_member_job(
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
                    append_board(
                        swarm_dir,
                        sender="Coordinator",
                        sender_role="coordinator",
                        recipient=m["name"],
                        kind="alert",
                        content=f"Could not launch @{m['name']}: {error}",
                    )

        pending = any(m.get("status") in SWARM_ACTIVE_STATES for m in members)
        if changed:
            with swarm_lock(swarm_dir):
                fresh = read(swarm_dir / "swarm.json")
                by_name = {m["name"]: m for m in members}
                merged = [
                    by_name[fm["name"]]
                    if fm["name"] in by_name
                    and fm.get("job_id") == initial_jobs.get(fm["name"])
                    else fm
                    for fm in fresh.get("members", [])
                ]
                fresh["members"] = merged
                fresh["updated_at"] = time.time()
                put(swarm_dir / "swarm.json", fresh)
                pending = any(m.get("status") in SWARM_ACTIVE_STATES for m in merged)
        if not pending and active_live == 0:
            with swarm_lock(swarm_dir):
                fresh = read(swarm_dir / "swarm.json")
                merged = fresh.get("members", members)
                if any(m.get("status") in SWARM_ACTIVE_STATES for m in merged):
                    continue
                final_status = _aggregate_status(
                    merged, False, "cancelled" if cancelled else "completed"
                )
                fresh["status"] = final_status
                fresh["finished_at"] = time.time()
                fresh["updated_at"] = time.time()
                put(swarm_dir / "swarm.json", fresh)
                proc_path = swarm_dir / "process.json"
                if read(proc_path).get("pid") == os.getpid():
                    proc_path.unlink(missing_ok=True)
            return 0 if final_status == "completed" else 1
        if changed:
            poll_step = 0
        delay = poll_delays[min(poll_step, len(poll_delays) - 1)]
        poll_step += 1
        time.sleep(delay)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--run", type=Path, required=True)
    args = parser.parse_args()
    return run_swarm_controller(args.run)


if __name__ == "__main__":
    raise SystemExit(main())
