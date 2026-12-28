"""Swarm member launch, controller spawn, and lifecycle control operations."""

from __future__ import annotations

import contextlib
import fcntl
import os
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from ..process_identity import read_process_identity
from ..research_storage import put
from ..swarm_core import (
    MAX_BOARD_MESSAGE_CHARS,
    append_board,
    slugify,
    swarm_lock,
    validate_added_member,
    validate_swarm_spec,
)
from ._swarm_state import (
    _bound,
    _collect_upstream_artifacts,
    _is_alive,
    _swarm_root,
    swarm_snapshot,
)
from .jobs import TERMINAL, cancel, read, selected_inputs, snapshot
from .subagents import SubagentTaskSpec, launch_subagent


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


def _member_connection(
    workspace: Any, project_dir: Path, member: dict[str, Any], swarm_id: str
) -> Path:
    read_fn = _bound("read", read)
    project = read_fn(project_dir / "project.json")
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
    workspace: Any,
    project_dir: Path,
    swarm_dir: Path,
    swarm: dict[str, Any],
    member: dict[str, Any],
    *,
    upstream_artifacts: list[tuple[Path, Path]] | None = None,
    upstream_summary: str = "",
) -> dict[str, Any]:
    spec = _member_task_spec(member, swarm, upstream_summary=upstream_summary)
    selected = _bound("selected_inputs", selected_inputs)(project_dir, spec.input_files)
    conn_path = _member_connection(workspace, project_dir, member, swarm["id"])
    launch_fn = _bound("launch_subagent", launch_subagent)
    try:
        job = launch_fn(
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


def _start_controller(project_dir: Path, swarm_dir: Path) -> None:
    env = os.environ.copy()
    env.pop("SIMJECTURE_DUAL_COORDINATOR", None)
    env["PYTHONPATH"] = str(Path(__file__).resolve().parents[2])
    env["PATH"] = str(Path(sys.executable).parent) + os.pathsep + env.get("PATH", "")
    cmd = [sys.executable, "-m", "conjecture_solver.web.swarm", "--run", str(swarm_dir)]
    popen_cls = _bound("subprocess", subprocess).Popen
    read_identity = _bound("read_process_identity", read_process_identity)
    put_fn = _bound("put", put)
    with (swarm_dir / "controller.log").open("ab") as log:
        process = popen_cls(
            cmd,
            env=env,
            cwd=project_dir,
            stdout=log,
            stderr=log,
            stdin=subprocess.DEVNULL,
            start_new_session=True,
        )
    identity = read_identity(process.pid, cmd, run_directory=swarm_dir)
    if identity:
        put_fn(swarm_dir / "process.json", identity.model_dump(mode="json"))
    threading.Thread(target=process.wait, daemon=True).start()


def _build_launch_brief(spec: Any, members: list[dict[str, Any]]) -> str:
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
    return "\n".join(brief_lines)[:MAX_BOARD_MESSAGE_CHARS]


def _wait_for_swarm(
    project_dir: Path, swarm_id: str, spec: Any, members: list[dict[str, Any]]
) -> None:
    time_mod = _bound("time", time)
    snapshot_fn = _bound("swarm_snapshot", swarm_snapshot)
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
    deadline = time_mod.monotonic() + wait_budget
    poll_delays = (0.02, 0.04, 0.08, 0.15, 0.2)
    poll_step = 0
    terminal_swarm = {"completed", "partial", "failed", "cancelled"}
    while time_mod.monotonic() < deadline:
        snap = snapshot_fn(project_dir, swarm_id, include_board=False, include_files=False)
        if snap["status"] in terminal_swarm and not snap["live"]:
            break
        delay = poll_delays[min(poll_step, len(poll_delays) - 1)]
        poll_step += 1
        time_mod.sleep(min(delay, max(0.0, deadline - time_mod.monotonic())))


def _dual_coordinator(project_dir: Path, project: dict[str, Any]) -> dict[str, str]:
    """Resolve the calling stage's public model settings, never its credentials."""
    turn = str(project.get("active_turn") or "")
    context = os.environ.get("SIMJECTURE_DUAL_COORDINATOR", "")
    if not context or not turn.isdecimal():
        return {}
    directory = project_dir / "turns" / turn
    read_fn = _bound("read", read)
    if context == f"{project_dir.name}/{turn}/2":
        agent = read_fn(directory / "dual-agent-config.json")["dual_agent"]["agent2"]
    elif context == f"{project_dir.name}/{turn}/1":
        agent = read_fn(directory / "request.json")["agent"]
    else:
        return {}
    return {key: agent.get(key) or "" for key in ("backend", "model", "reasoning_effort")}


def _inherit_coordinator(member: Any, coordinator: dict[str, str]) -> None:
    if not coordinator or (member.backend and member.backend != coordinator["backend"]):
        return
    member.backend = coordinator["backend"]
    member.model = member.model or coordinator["model"]
    if member.backend == "agy":
        member.reasoning_effort = ""
    elif member.reasoning_effort is None:
        member.reasoning_effort = coordinator["reasoning_effort"]


def launch_swarm(workspace: Any, project_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    """Validate, persist, and launch a coordinated multi-agent swarm with DAG controller."""
    validate_fn = _bound("_validate_swarm_spec", validate_swarm_spec)
    read_fn = _bound("read", read)
    inputs_fn = _bound("selected_inputs", selected_inputs)
    put_fn = _bound("put", put)
    append_fn = _bound("append_board", append_board)
    start_fn = _bound("_start_controller", _start_controller)
    snapshot_fn = _bound("swarm_snapshot", swarm_snapshot)

    spec, stages = validate_fn(payload)
    project_dir = workspace.directory(project_id).resolve()
    project = read_fn(project_dir / "project.json")
    coordinator = _dual_coordinator(project_dir, project)
    for member in spec.members:
        _inherit_coordinator(member, coordinator)
        inputs_fn(project_dir, member.input_files)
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
    slug = slugify(spec.title, "swarm")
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
                "slug": slugify(m.name, f"member-{idx + 1}"),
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
        now = _bound("time", time).time()
        swarm_record = {
            "id": swarm_id,
            "project_id": project_id,
            "workspace_root": str(workspace.root),
            "title": spec.title,
            "objective": spec.objective,
            "strategy": spec.strategy,
            "max_concurrent": spec.max_concurrent,
            "status": "running",
            "created_at": now,
            "updated_at": now,
            "finished_at": None,
            "source_turn": project.get("active_turn"),
            **({"coordinator_agent": coordinator} if coordinator else {}),
            "scientific_status": "exploration",
            "members": members,
        }
        put_fn(swarm_dir / "swarm.json", swarm_record)
    append_fn(
        swarm_dir,
        sender="Coordinator",
        sender_role="coordinator",
        recipient="all",
        kind="brief",
        content=_build_launch_brief(spec, members),
    )
    start_fn(project_dir, swarm_dir)
    if spec.wait:
        _wait_for_swarm(project_dir, swarm_id, spec, members)
    return snapshot_fn(project_dir, swarm_id, include_board=True, include_files=True)


def _control_retry_worker(
    workspace: Any,
    project_dir: Path,
    swarm_dir: Path,
    swarm_id: str,
    worker_id: str | None,
) -> dict[str, Any]:
    if not worker_id:
        raise ValueError("Choose a swarm worker to retry")
    lock_fn = _bound("_swarm_lock", swarm_lock)
    read_fn = _bound("read", read)
    job_snap_fn = _bound("snapshot", snapshot)
    launch_member_fn = _bound("_launch_member_job", _launch_member_job)
    put_fn = _bound("put", put)
    start_fn = _bound("_start_controller", _start_controller)
    append_fn = _bound("append_board", append_board)
    with lock_fn(swarm_dir):
        record = read_fn(swarm_dir / "swarm.json")
        member = next(
            (m for m in record.get("members", []) if worker_id in {m.get("job_id"), m["name"]}),
            None,
        )
        if not member:
            raise ValueError("Swarm worker not found")
        if member.get("job_id"):
            current = job_snap_fn(project_dir, member["job_id"], summary=True)
            if current.get("live") and current.get("status") not in TERMINAL:
                raise ValueError("Stop the running worker before retrying it")
            member.setdefault("history", []).append(member["job_id"])
        member_map = {m["name"]: m for m in record.get("members", [])}
        upstream = _collect_upstream_artifacts(project_dir, member_map, member["depends_on"])
        job = launch_member_fn(
            workspace, project_dir, swarm_dir, record, member, upstream_artifacts=upstream
        )
        member["job_id"] = job["id"]
        member["status"] = job["status"]
        record["status"] = "running"
        record["finished_at"] = None
        record["updated_at"] = _bound("time", time).time()
        put_fn(swarm_dir / "swarm.json", record)
        if not _is_alive(read_fn(swarm_dir / "process.json")):
            (swarm_dir / "control.json").unlink(missing_ok=True)
            start_fn(project_dir, swarm_dir)
    append_fn(
        swarm_dir,
        sender="Operator",
        sender_role="coordinator",
        recipient=member["name"],
        kind="brief",
        content=f"Retried @{member['name']} as {job['id']}.",
    )
    return _bound("swarm_snapshot", swarm_snapshot)(project_dir, swarm_id)


def _control_add_worker(
    project_dir: Path,
    swarm_dir: Path,
    swarm_id: str,
    worker_spec: dict[str, Any] | None,
) -> dict[str, Any]:
    if not isinstance(worker_spec, dict):
        raise ValueError("Provide a worker specification")
    lock_fn = _bound("swarm_lock", swarm_lock)
    read_fn = _bound("read", read)
    inputs_fn = _bound("selected_inputs", selected_inputs)
    put_fn = _bound("put", put)
    start_fn = _bound("_start_controller", _start_controller)
    append_fn = _bound("append_board", append_board)
    with lock_fn(swarm_dir):
        record = read_fn(swarm_dir / "swarm.json")
        members = record.get("members", [])
        member_spec, stage = validate_added_member(members, worker_spec)
        _inherit_coordinator(member_spec, record.get("coordinator_agent") or {})
        inputs_fn(project_dir, member_spec.input_files)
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
        record["updated_at"] = _bound("time", time).time()
        put_fn(swarm_dir / "swarm.json", record)
        if not _is_alive(read_fn(swarm_dir / "process.json")):
            (swarm_dir / "control.json").unlink(missing_ok=True)
            start_fn(project_dir, swarm_dir)
    append_fn(
        swarm_dir,
        sender="Coordinator",
        sender_role="coordinator",
        recipient=member_spec.name,
        kind="brief",
        content=f"Added @{member_spec.name} ({member_spec.role}): {member_spec.task[:200]}",
    )
    return _bound("swarm_snapshot", swarm_snapshot)(project_dir, swarm_id)


def control_swarm(
    workspace: Any,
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
    read_fn = _bound("read", read)
    put_fn = _bound("put", put)
    cancel_fn = _bound("cancel", cancel)
    append_fn = _bound("append_board", append_board)
    snapshot_fn = _bound("swarm_snapshot", swarm_snapshot)

    if action == "stop_swarm":
        put_fn(swarm_dir / "control.json", {"command": "cancel", "at": _bound("time", time).time()})
        record = read_fn(swarm_dir / "swarm.json")
        for member in record.get("members", []):
            if member.get("job_id"):
                with contextlib.suppress(ValueError, OSError):
                    cancel_fn(project_dir, member["job_id"])
        append_fn(
            swarm_dir,
            sender="Operator",
            sender_role="coordinator",
            recipient="all",
            kind="alert",
            content="Swarm stop requested; cancelling active workers.",
        )
        return snapshot_fn(project_dir, swarm_id)

    if action == "stop_worker":
        if not worker_id:
            raise ValueError("Choose a swarm worker to stop")
        record = read_fn(swarm_dir / "swarm.json")
        member = next(
            (m for m in record.get("members", []) if worker_id in {m.get("job_id"), m["name"]}),
            None,
        )
        if not member or not member.get("job_id"):
            raise ValueError("Swarm worker is not currently running")
        cancel_fn(project_dir, member["job_id"])
        append_fn(
            swarm_dir,
            sender="Operator",
            sender_role="coordinator",
            recipient=member["name"],
            kind="alert",
            content=f"Stop requested for @{member['name']}.",
        )
        return snapshot_fn(project_dir, swarm_id)

    if action == "retry_worker":
        return _control_retry_worker(workspace, project_dir, swarm_dir, swarm_id, worker_id)

    if action == "add_worker":
        return _control_add_worker(project_dir, swarm_dir, swarm_id, worker_spec)

    if action == "set_max_concurrent":
        if max_concurrent is not None and (
            isinstance(max_concurrent, bool)
            or not isinstance(max_concurrent, int)
            or max_concurrent < 1
        ):
            raise ValueError("max_concurrent must be null (uncapped) or an integer >= 1")
        with _bound("swarm_lock", swarm_lock)(swarm_dir):
            record = read_fn(swarm_dir / "swarm.json")
            record["max_concurrent"] = max_concurrent
            record["updated_at"] = _bound("time", time).time()
            put_fn(swarm_dir / "swarm.json", record)
        cap_label = "uncapped" if max_concurrent is None else str(max_concurrent)
        append_fn(
            swarm_dir,
            sender="Operator",
            sender_role="coordinator",
            recipient="all",
            kind="brief",
            content=f"Updated max concurrent workers to {cap_label}.",
        )
        return snapshot_fn(project_dir, swarm_id)

    raise ValueError("Unsupported swarm control action")
