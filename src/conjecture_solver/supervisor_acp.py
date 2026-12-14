"""Warm ACP transport launcher for autonomous studies with native Knowledge Base MCP."""

from __future__ import annotations

import json
import time
from contextlib import suppress
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .interactive_flags import stable_add_dir_enabled
from .provider_retry import ProviderFailure, provider_failure
from .session_pool.acp_transport import ACPPersistentTransport
from .session_pool.types import MCPServerSpec, PersistentFallbackError, TurnRequest
from .study_knowledge import build_study_knowledge_mcp_spec
from .supervisor_io import (
    is_agy_readonly_judge_tool,
    record_launch_usage,
)

if TYPE_CHECKING:
    from .supervisor_io import AgentSupervisorHost


def close_supervisor_acp_transport(supervisor: Any) -> None:
    """Close any warm worker ACP transport attached to the supervisor."""
    transport = getattr(supervisor, "_acp_worker_transport", None)
    if transport is not None:
        with suppress(Exception):
            transport.close()
        supervisor._acp_worker_transport = None
        supervisor._acp_worker_key = None


def _compute_acp_extra_dirs(
    supervisor: AgentSupervisorHost,
    directory: Path,
    work_directory: Path,
    *,
    judge: bool,
) -> tuple[str, ...]:
    cwd_str = str(work_directory)
    dirs: list[str] = []
    seen = {cwd_str}

    def _add(raw: Any) -> None:
        if not raw:
            return
        val = str(raw)
        if val not in seen:
            seen.add(val)
            dirs.append(val)

    if judge:
        if supervisor.workflow == "frontier":
            _add(supervisor.root)
        return tuple(dirs)

    if stable_add_dir_enabled():
        try:
            resolved_dir = directory.resolve()
        except OSError:
            resolved_dir = directory
        add_dir = str(directory)
        configured = getattr(supervisor.args, "stable_add_dir", None)
        if configured:
            with suppress(OSError):
                candidate = Path(str(configured)).resolve()
                if resolved_dir.is_relative_to(candidate):
                    add_dir = str(candidate)
        elif supervisor.workflow == "frontier":
            with suppress(OSError):
                sup_dir = supervisor.directory.resolve()
                if resolved_dir.is_relative_to(sup_dir):
                    add_dir = str(sup_dir)
        _add(add_dir)
    else:
        _add(directory)

    for extra in getattr(supervisor.args, "extra_dirs", None) or ():
        _add(extra)
    return tuple(dirs)


def _acquire_transport(
    supervisor: AgentSupervisorHost,
    *,
    work_directory: Path,
    model: str,
    effort: str | None,
    executable: str | None,
    extra_dirs: tuple[str, ...],
    kb_spec: MCPServerSpec,
    judge: bool,
) -> ACPPersistentTransport:
    mcp_servers = (kb_spec,)
    if judge:
        return ACPPersistentTransport(
            backend="agy",
            cwd=work_directory,
            model=model,
            reasoning_effort=effort or "",
            executable=executable,
            extra_dirs=extra_dirs,
            initial_cursor=None,
            mcp_servers=mcp_servers,
        )
    key = (
        executable or "agy",
        model,
        effort or "",
        str(work_directory),
        extra_dirs,
        kb_spec,
    )
    existing = getattr(supervisor, "_acp_worker_transport", None)
    if (
        isinstance(existing, ACPPersistentTransport)
        and getattr(supervisor, "_acp_worker_key", None) == key
        and existing.is_alive()
    ):
        return existing
    close_supervisor_acp_transport(supervisor)
    initial_cursor = supervisor.state.get("worker_cursor")
    transport = ACPPersistentTransport(
        backend="agy",
        cwd=work_directory,
        model=model,
        reasoning_effort=effort or "",
        executable=executable,
        extra_dirs=extra_dirs,
        initial_cursor=str(initial_cursor) if initial_cursor else None,
        mcp_servers=mcp_servers,
    )
    supervisor._acp_worker_transport = transport
    supervisor._acp_worker_key = key
    return transport


def _make_acp_stop_checker(
    supervisor: AgentSupervisorHost,
    directory: Path,
    *,
    judge: bool,
    unbounded: bool,
    duration: float,
    state_bag: dict[str, Any],
) -> Any:
    worker_slice: float | None = getattr(supervisor, "worker_slice_seconds", None)
    slice_limit = (
        time.monotonic() + worker_slice if not judge and worker_slice else float("inf")
    )
    limit = time.monotonic() + duration
    poll_seconds = max(0.05, float(getattr(supervisor, "launch_poll_seconds", 0.5) or 0.5))
    last_supervise = 0.0
    journal_path = supervisor.root / "action_journal.json"
    journal_obs: tuple[int, int] = (0, 0)
    handoff_since: float | None = None

    def _stop_requested() -> bool:
        nonlocal limit, last_supervise, journal_obs, handoff_since
        now_mono = time.monotonic()
        if state_bag["judge_violation"]:
            state_bag["interruption_reason"] = "judge_tool_violation"
            state_bag["turn_timed_out"] = False
            return True
        if not judge and now_mono - last_supervise >= poll_seconds:
            last_supervise = now_mono
            getattr(supervisor, "supervise_worker", lambda _d: None)(directory)
        if not judge and supervisor.workflow == "frontier" and not unbounded:
            service = getattr(supervisor, "service", None)
            active_work = bool(
                getattr(service, "pending_swarm_work", lambda: False)()
                or getattr(service, "has_active_experiments", lambda: False)()
            )
            if state_bag["activity_bumped"] or active_work:
                state_bag["activity_bumped"] = False
                limit = now_mono + float(supervisor.args.turn_seconds)
            if journal_path.exists():
                with suppress(OSError):
                    st = journal_path.stat()
                    obs = (st.st_size, st.st_mtime_ns)
                    if obs != journal_obs:
                        journal_obs = obs
                        limit = now_mono + float(supervisor.args.turn_seconds)
        boundary = supervisor.boundary()
        steering_due = (
            not judge and getattr(supervisor, "steering_requested", lambda: False)()
        )
        handoff = (
            not judge
            and getattr(supervisor, "worker_checkpoint_requested", lambda: False)()
        )
        handoff_grace = float(supervisor.handoff_grace_seconds)
        handoff_since = (handoff_since or now_mono) if handoff else None
        handoff_ready = (
            handoff_since is not None and now_mono - handoff_since >= handoff_grace
        )
        current_launch_deadline: float | None = getattr(supervisor, "launch_deadline", None)
        call_expired = (
            current_launch_deadline is not None and time.time() >= current_launch_deadline
        )
        if (
            boundary
            or steering_due
            or handoff_ready
            or call_expired
            or now_mono >= min(limit, slice_limit)
        ):
            state_bag["turn_timed_out"] = boundary is None and not steering_due
            state_bag["interruption_reason"] = (
                "boundary"
                if boundary
                else "direct_steering"
                if steering_due
                else "review_handoff"
                if handoff_ready
                else "absolute_call_boundary"
                if call_expired
                else "host_checkpoint"
                if now_mono >= slice_limit
                else "inactivity"
                if supervisor.workflow == "frontier"
                else "turn_allowance"
            )
            return True
        return False

    return _stop_requested


def _execute_acp_turn(
    supervisor: AgentSupervisorHost,
    transport: ACPPersistentTransport,
    directory: Path,
    work_directory: Path,
    prompt: str,
    *,
    model: str,
    effort: str | None,
    extra_dirs: tuple[str, ...],
    judge: bool,
    unbounded: bool,
    duration: float,
) -> tuple[int, dict[str, Any]]:
    state_bag: dict[str, Any] = {
        "interruption_reason": None,
        "turn_timed_out": False,
        "judge_violation": False,
        "activity_bumped": False,
        "wrote_lines": 0,
        "output_bytes": 0,
    }
    stop_requested = _make_acp_stop_checker(
        supervisor,
        directory,
        judge=judge,
        unbounded=unbounded,
        duration=duration,
        state_bag=state_bag,
    )
    response_path = directory / "response.json"
    stderr_path = directory / "stderr.log"
    stderr_path.write_text("", encoding="utf-8")
    provider_started = time.monotonic()

    with response_path.open("w", encoding="utf-8") as out:

        def _emit_native_line(line: str) -> None:
            encoded = line + "\n"
            out.write(encoded)
            out.flush()
            state_bag["wrote_lines"] += 1
            state_bag["output_bytes"] += len(encoded.encode("utf-8"))
            state_bag["activity_bumped"] = True
            supervisor.state["last_activity_at"] = time.time()
            supervisor.state["output_bytes"] = state_bag["output_bytes"]
            if judge and '"tool_call"' in line:
                with suppress(ValueError):
                    ev = json.loads(line)
                    upd = (
                        ((ev.get("params") or {}).get("update"))
                        if isinstance(ev, dict)
                        else None
                    )
                    if (
                        isinstance(upd, dict)
                        and upd.get("sessionUpdate") == "tool_call"
                        and not is_agy_readonly_judge_tool(
                            upd.get("name"),
                            title=upd.get("title"),
                            kind=upd.get("kind"),
                            raw_input=upd.get("rawInput"),
                        )
                    ):
                        state_bag["judge_violation"] = True
                        transport.interrupt()

        def _emit_event(event: dict[str, Any]) -> None:
            supervisor.state["last_activity_at"] = time.time()
            if event.get("type") == "tool" and not judge:
                name = str(event.get("name") or "")
                supervisor.state["activity"] = (
                    "Searching knowledge base"
                    if "knowledge_" in name or "simjecture-knowledge" in name
                    else "Agent working"
                )

        transport.warm()
        supervisor.state["child_pid"] = transport.pid
        supervisor.state["activity"] = (
            "Summarizing research journal"
            if judge and directory.name.startswith("journal-summary-")
            else "Reviewing evidence"
            if judge
            else "Agent working"
        )
        supervisor.state["last_activity_at"] = time.time()
        supervisor.save()
        supervisor.event(
            "judge_started" if judge else "worker_started",
            pid=transport.pid,
            directory=str(directory),
            transport="acp",
        )
        result = transport.run_turn(
            TurnRequest(
                turn_dir=directory,
                prompt=prompt,
                prompt_file=directory / "task.txt",
                events_path=directory / "events.jsonl",
                native_log_path=response_path,
                config={"backend": "agy", "model": model},
                cwd=work_directory,
                extra_dirs=extra_dirs,
                workspace_root=supervisor.root,
                project_id=supervisor.root.name,
                wall_seconds=None,
                model=model,
                reasoning_effort=effort,
            ),
            emit_event_fn=_emit_event,
            emit_native_line=_emit_native_line,
            steering_requested=lambda: False,
            consume_steering=lambda: [],
            stop_requested=stop_requested,
        )
    state_bag["cursor"] = result.cursor
    state_bag["elapsed"] = time.monotonic() - provider_started
    stderr_tail = transport._stderr_tail(4000)
    if stderr_tail:
        stderr_path.write_text(stderr_tail + "\n", encoding="utf-8")
    return (1 if state_bag["judge_violation"] else 0), state_bag


def try_launch_acp_turn(
    supervisor: AgentSupervisorHost,
    directory: Path,
    work_directory: Path,
    prompt: str,
    *,
    backend: str,
    executable: str | None,
    model: str,
    effort: str | None,
    judge: bool,
    unbounded: bool,
    duration: float,
) -> int | None:
    """Run an autonomous AGY turn over warm ACP + native KB MCP; return None to fall back."""
    if backend != "agy" or supervisor.workflow != "frontier":
        return None
    service = getattr(supervisor, "service", None)
    manifest = getattr(service, "manifest", None)
    kb_spec = build_study_knowledge_mcp_spec(manifest)
    if kb_spec is None:
        return None

    extra_dirs = _compute_acp_extra_dirs(supervisor, directory, work_directory, judge=judge)
    transport = _acquire_transport(
        supervisor,
        work_directory=work_directory,
        model=model,
        effort=effort,
        executable=executable,
        extra_dirs=extra_dirs,
        kb_spec=kb_spec,
        judge=judge,
    )
    provider_started = time.monotonic()
    state_bag: dict[str, Any] = {"interruption_reason": None, "turn_timed_out": False}
    returncode: int = 0
    ran_turn = False
    try:
        try:
            _, state_bag = _execute_acp_turn(
                supervisor,
                transport,
                directory,
                work_directory,
                prompt,
                model=model,
                effort=effort,
                extra_dirs=extra_dirs,
                judge=judge,
                unbounded=unbounded,
                duration=duration,
            )
            ran_turn = True
        except PersistentFallbackError as exc:
            if judge:
                with suppress(Exception):
                    transport.close()
            else:
                close_supervisor_acp_transport(supervisor)
            supervisor.event("acp_fallback", judge=judge, error=str(exc)[:300])
            return None
        except RuntimeError as exc:
            ran_turn = True
            returncode = 1
            if judge:
                with suppress(Exception):
                    transport.close()
            else:
                close_supervisor_acp_transport(supervisor)
            stderr_path = directory / "stderr.log"
            existing_err = (
                stderr_path.read_text(encoding="utf-8", errors="replace")
                if stderr_path.exists()
                else ""
            )
            stderr_path.write_text(
                (existing_err + "\n" + str(exc)).strip() + "\n", encoding="utf-8"
            )
            if not supervisor.boundary():
                supervisor.state["failed_provider_turn_seconds"] = (
                    float(supervisor.state.get("failed_provider_turn_seconds", 0) or 0)
                    + time.monotonic()
                    - provider_started
                )
                raise provider_failure(directory, 1) or ProviderFailure(returncode=1) from exc
            return 1

        if state_bag.get("interruption_reason") == "direct_steering":
            supervisor.event(
                "worker_steered", duration_seconds=float(state_bag.get("elapsed") or 0.0)
            )
            return 0
        if state_bag.get("turn_timed_out"):
            returncode = 124
            supervisor.event(
                "worker_turn_timeout",
                duration_seconds=float(state_bag.get("elapsed") or 0.0),
                allowance_seconds=duration,
                reason=state_bag.get("interruption_reason"),
            )
            return 124
        return 0
    finally:
        if judge:
            with suppress(Exception):
                transport.close()
        if ran_turn:
            cursor = state_bag.get("cursor")
            if isinstance(cursor, str) and cursor and not judge:
                supervisor.state["worker_cursor"] = cursor
            record_launch_usage(
                supervisor,
                directory,
                backend,
                judge=judge,
                child_returncode=returncode,
                turn_timed_out=bool(state_bag.get("turn_timed_out")),
                interruption_reason=state_bag.get("interruption_reason"),
            )
        supervisor.state.pop("child_pid", None)
        supervisor.state.pop("active_usage_directory", None)
        supervisor.save()


__all__ = ["close_supervisor_acp_transport", "try_launch_acp_turn"]
