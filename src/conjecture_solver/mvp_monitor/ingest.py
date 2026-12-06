"""Incremental transcript and DSH activity ingestion for ``mvp_monitor``."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ..mvp_agent import MVPAgentAction, MVPResearchRole
from ..mvp_control import parse_usage_payload
from .actions import (
    _action_from_assistant,
    _console_excerpt,
    _execution_metrics,
    _execution_outcome,
    _iteration_of,
    _tool_payload,
    action_details,
    humanize_action,
)
from .formatting import format_bytes, format_duration
from .io import _as_float, _as_int, _parse_datetime, read_new_transcript_records
from .models import (
    _EXECUTION_ACTION_NAMES,
    _MAX_RETAINED_EVENTS,
    OPERATOR_INPUT_DIR,
    ComputeExecutionSummary,
    HeartbeatObservation,
    HumanizedEvent,
    TranscriptCursor,
    _TranscriptState,
    _UsageState,
)


def build_execution_summary(
    iteration: int,
    record: dict[str, Any],
    action: MVPAgentAction,
    *,
    tool: dict[str, Any] | None,
    details: dict[str, Any] | None = None,
    metrics: dict[str, Any] | None = None,
    console_excerpt: str | None = None,
    status_override: str | None = None,
    heartbeat: HeartbeatObservation | None = None,
) -> ComputeExecutionSummary:
    action_info = details if details is not None else action_details(action)
    metric_values = dict(metrics) if metrics is not None else _execution_metrics(tool)
    status = status_override or _execution_outcome(tool, metric_values)
    if heartbeat is not None and heartbeat.iteration == iteration and status == "running":
        if heartbeat.elapsed_wall_seconds is not None:
            metric_values["elapsed_wall_seconds"] = heartbeat.elapsed_wall_seconds
        if heartbeat.stdout_bytes is not None:
            metric_values["stdout_bytes"] = heartbeat.stdout_bytes
        if heartbeat.stderr_bytes is not None:
            metric_values["stderr_bytes"] = heartbeat.stderr_bytes
        if heartbeat.workspace_bytes is not None:
            metric_values["workspace_bytes"] = heartbeat.workspace_bytes
    raw_model = record.get("model")
    raw_route = record.get("route")
    return ComputeExecutionSummary(
        id=f"iteration-{iteration}",
        iteration=iteration,
        action_name=action.action.value,
        description=humanize_action(action),
        status=status,
        capability=action_info.get("capability"),
        stage=action_info.get("stage"),
        active_claim_id=action_info.get("active_claim_id"),
        argv=tuple(str(item) for item in action_info.get("argv") or ()),
        model=raw_model if isinstance(raw_model, str) else None,
        route=raw_route if isinstance(raw_route, str) else None,
        research_note=action.research_note,
        console_excerpt=(
            console_excerpt if console_excerpt is not None else _console_excerpt(tool)
        ),
        **metric_values,
    )


def push_event(state: _TranscriptState, event: HumanizedEvent) -> None:
    state.next_event_sequence += 1
    state.events.append(event.model_copy(update={"sequence": state.next_event_sequence}))
    if len(state.events) > _MAX_RETAINED_EVENTS:
        state.events = state.events[-_MAX_RETAINED_EVENTS:]


def accumulate_usage(
    state_usage: _UsageState,
    record: dict[str, Any],
    *,
    fallback_model: str | None = None,
    count_turn: bool = True,
) -> None:
    usage = parse_usage_payload(record.get("usage"))
    has_usage = any(usage[key] for key in ("prompt_tokens", "completion_tokens", "total_tokens"))
    if not has_usage:
        state_usage.missing_usage_turns += 1
        return
    if count_turn:
        state_usage.usage_turns += 1
    state_usage.prompt_tokens += usage["prompt_tokens"]
    state_usage.completion_tokens += usage["completion_tokens"]
    state_usage.total_tokens += usage["total_tokens"]
    state_usage.cached_tokens += usage["cached_tokens"]
    state_usage.reasoning_tokens += usage["reasoning_tokens"]
    raw_model = record.get("model")
    model: str = raw_model if isinstance(raw_model, str) else (fallback_model or "unknown")
    bucket = state_usage.model_usage.setdefault(
        model,
        {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0, "turns": 0},
    )
    bucket["prompt_tokens"] += usage["prompt_tokens"]
    bucket["completion_tokens"] += usage["completion_tokens"]
    bucket["total_tokens"] += usage["total_tokens"]
    if count_turn:
        bucket["turns"] += 1


def ingest_dsh_job(active_jobs: dict[str, dict[str, Any]], record: dict[str, Any]) -> None:
    if record.get("kind") != "job":
        return
    job_id = record.get("job_id")
    status = record.get("status")
    if not isinstance(job_id, str) or not isinstance(status, str):
        return
    if status in {"waiting", "queued", "running", "cancel_requested"}:
        active_jobs[job_id] = dict(record)
    else:
        active_jobs.pop(job_id, None)


def ingest_dsh_activity(
    root: Path,
    cursor: TranscriptCursor,
    dsh_usage: _UsageState,
    dsh_model: str | None,
    active_jobs: dict[str, dict[str, Any]],
) -> tuple[TranscriptCursor, str | None, list[str]]:
    """Incrementally add provider usage from DSH's bounded event projection."""

    activity = root / OPERATOR_INPUT_DIR / "dsh_activity.jsonl"
    if activity.is_symlink():
        return cursor, dsh_model, ["DSH activity: ignored symbolic-link activity file"]
    previous = cursor
    records, new_cursor, warnings = read_new_transcript_records(activity, previous, root=root)
    if previous.inode is not None and (
        new_cursor.inode != previous.inode or new_cursor.offset < previous.offset
    ):
        dsh_usage.reset()
        dsh_model = None
        active_jobs.clear()
    for record in records:
        if record.get("kind") == "route" and isinstance(record.get("model"), str):
            dsh_model = record["model"]
        if isinstance(record.get("usage"), dict):
            accumulate_usage(
                dsh_usage,
                record,
                fallback_model=dsh_model,
                count_turn=(record.get("kind") == "model" and record.get("status") == "responded"),
            )
        ingest_dsh_job(active_jobs, record)
    return new_cursor, dsh_model, [f"DSH activity: {warning}" for warning in warnings]


def ingest_transcript(
    root: Path,
    cursor: TranscriptCursor,
    state: _TranscriptState,
    *,
    observed_at: datetime,
) -> tuple[TranscriptCursor, list[str]]:
    transcript = root / "transcript.jsonl"
    previous = cursor
    records, new_cursor, warnings = read_new_transcript_records(transcript, previous, root=root)
    if previous.inode is not None and (
        new_cursor.inode != previous.inode or new_cursor.offset < previous.offset
    ):
        state.reset()
    recorded_fallback = observed_at
    if new_cursor.mtime_ns is not None:
        recorded_fallback = datetime.fromtimestamp(new_cursor.mtime_ns / 1_000_000_000, UTC)
    for record in records:
        ingest_record(state, record, observed_at=recorded_fallback)
    return new_cursor, list(warnings)


def _ingest_assistant(
    state: _TranscriptState,
    record: dict[str, Any],
    iteration: int,
) -> None:
    state.assistant[iteration] = record
    if isinstance(record.get("model"), str):
        state.last_model = record["model"]
    if isinstance(record.get("route"), str):
        state.last_route = record["route"]
    action = _action_from_assistant(record)
    state.parsed_actions[iteration] = action
    state.finalized_executions.pop(iteration, None)
    action_name = action.action.value if action is not None else None
    accumulate_usage(state.usage, record)
    details: dict[str, Any] = {}
    if action is not None:
        state.action_counts[action.action.value] += 1
        details = action_details(action)
        if details.get("capability"):
            state.last_capability = str(details["capability"])
        summary = humanize_action(action)
        if iteration in state.tools and action.action.value in _EXECUTION_ACTION_NAMES:
            tool = state.parsed_tools.get(iteration)
            state.finalized_executions[iteration] = build_execution_summary(
                iteration,
                record,
                action,
                tool=tool,
                details=details,
            )
    else:
        summary = "Model response recorded (no action parsed)"
        state.parse_warnings.append(f"assistant iteration {iteration} has no typed action")
    push_event(
        state,
        HumanizedEvent(
            kind="assistant",
            iteration=iteration,
            summary=summary,
            action_name=action_name,
            research_note=action.research_note if action is not None else None,
            model=record.get("model") if isinstance(record.get("model"), str) else None,
            route=record.get("route") if isinstance(record.get("route"), str) else None,
            research_role=(
                record.get("research_role")
                if isinstance(record.get("research_role"), str)
                else None
            ),
            outcome="pending",
            capability=details.get("capability"),
            stage=details.get("stage"),
            active_claim_id=details.get("active_claim_id"),
            argv=tuple(str(item) for item in details.get("argv") or ()),
        ),
    )


def _ingest_adjudication(
    state: _TranscriptState,
    record: dict[str, Any],
    iteration: int | None,
) -> None:
    model = record.get("model") if isinstance(record.get("model"), str) else None
    if model is not None:
        state.last_model = model
    accumulate_usage(state.usage, record)
    decision = str(record.get("decision") or "recorded")
    claim_id = str(record.get("claim_id") or "unknown claim")
    raw_disposition = record.get("scientific_disposition")
    if not isinstance(raw_disposition, str):
        raw_disposition = record.get("disposition")
    scientific_disposition = raw_disposition if isinstance(raw_disposition, str) else None
    if scientific_disposition is not None:
        summary = f"Review ({claim_id}): {scientific_disposition} ({decision})"
        outcome = scientific_disposition
    else:
        summary = f"Review ({claim_id}): {decision}"
        if decision == "sufficient":
            summary += " (legacy review)"
        outcome = decision
    push_event(
        state,
        HumanizedEvent(
            kind="adjudication",
            iteration=iteration,
            summary=summary,
            action_name="request_adjudication",
            model=model,
            route=record.get("route") if isinstance(record.get("route"), str) else None,
            research_role=MVPResearchRole.JUDGE.value,
            outcome=outcome,
            active_claim_id=(claim_id if claim_id.startswith("claim_") else None),
        ),
    )


def _ingest_tool(
    state: _TranscriptState,
    record: dict[str, Any],
    iteration: int | None,
) -> None:
    payload = _tool_payload(record)
    if iteration is not None:
        state.tools[iteration] = record
        state.parsed_tools[iteration] = payload
    action = state.parsed_actions.get(iteration) if iteration is not None else None
    if action is None and iteration is not None and iteration in state.assistant:
        action = _action_from_assistant(state.assistant[iteration])
        state.parsed_actions[iteration] = action
    details = action_details(action) if action is not None else {}
    execution_metrics = _execution_metrics(payload)
    excerpt = _console_excerpt(payload)
    if payload is None:
        summary = f"Tool result recorded for iteration {iteration or '?'}"
        outcome = "unknown"
    elif payload.get("ok") is True:
        summary = (
            f"Completed {humanize_action(action)}"
            if action is not None
            else f"Completed action at iteration {iteration}"
        )
        outcome = _execution_outcome(payload, execution_metrics)
    else:
        error = str(payload.get("error") or "unknown error")
        summary = f"Action failed: {error}"
        outcome = "failed"
    if (
        iteration is not None
        and action is not None
        and action.action.value in _EXECUTION_ACTION_NAMES
        and iteration in state.assistant
    ):
        state.finalized_executions[iteration] = build_execution_summary(
            iteration,
            state.assistant[iteration],
            action,
            tool=payload,
            details=details,
            metrics=execution_metrics,
            console_excerpt=excerpt,
        )
    push_event(
        state,
        HumanizedEvent(
            kind="tool",
            iteration=iteration,
            summary=summary,
            action_name=action.action.value if action is not None else None,
            research_role=(
                state.assistant.get(iteration, {}).get("research_role")
                if iteration is not None
                else None
            ),
            outcome=outcome,
            capability=details.get("capability"),
            stage=details.get("stage"),
            active_claim_id=details.get("active_claim_id"),
            argv=tuple(str(item) for item in details.get("argv") or ()),
            console_excerpt=excerpt,
            **execution_metrics,
        ),
    )


def _ingest_heartbeat(
    state: _TranscriptState,
    record: dict[str, Any],
    iteration: int | None,
    *,
    observed_at: datetime,
) -> None:
    state.last_heartbeat = record
    recorded_at = _parse_datetime(record.get("recorded_at"))
    state.last_heartbeat_observed_at = recorded_at or observed_at
    elapsed = _as_float(record.get("elapsed_wall_seconds"))
    workspace = _as_int(record.get("workspace_bytes"))
    parts = ["Command heartbeat"]
    if elapsed is not None:
        parts.append(f"elapsed {format_duration(elapsed)}")
    if workspace is not None:
        parts.append(f"workspace {format_bytes(workspace)}")
    action = state.parsed_actions.get(iteration) if iteration is not None else None
    if action is None and iteration is not None and iteration in state.assistant:
        action = _action_from_assistant(state.assistant[iteration])
        state.parsed_actions[iteration] = action
    details = action_details(action) if action is not None else {}
    push_event(
        state,
        HumanizedEvent(
            kind="tool_heartbeat",
            iteration=iteration,
            summary=", ".join(parts),
            action_name=action.action.value if action is not None else None,
            outcome="running",
            capability=details.get("capability"),
            stage=details.get("stage"),
            active_claim_id=details.get("active_claim_id"),
            argv=tuple(str(item) for item in details.get("argv") or ()),
        ),
    )


def _ingest_control(
    state: _TranscriptState,
    record: dict[str, Any],
    iteration: int | None,
) -> None:
    event = str(record.get("event") or "control event")
    action_name = record.get("action") if isinstance(record.get("action"), str) else None
    if event == "campaign_cancelled":
        summary = "Campaign cancelled"
    elif event == "campaign_paused":
        summary = "Paused after current step"
    elif event == "interrupted_action_recovered":
        summary = (
            f"Recovered interrupted {action_name}"
            if action_name
            else "Recovered interrupted action"
        )
    elif event == "model_completion_retry":
        attempt = record.get("attempt")
        summary = f"Retrying model completion (attempt {attempt})"
    else:
        summary = event.replace("_", " ")
    push_event(
        state,
        HumanizedEvent(
            kind="control",
            iteration=iteration,
            summary=summary,
            action_name=action_name,
        ),
    )


def ingest_record(
    state: _TranscriptState,
    record: dict[str, Any],
    *,
    observed_at: datetime,
) -> None:
    kind = str(record.get("kind") or "unknown")
    iteration = _iteration_of(record)
    if kind == "assistant":
        if iteration is not None:
            _ingest_assistant(state, record, iteration)
        return
    if kind == "adjudication":
        _ingest_adjudication(state, record, iteration)
        return
    if kind == "tool":
        _ingest_tool(state, record, iteration)
        return
    if kind == "tool_heartbeat":
        _ingest_heartbeat(state, record, iteration, observed_at=observed_at)
        return
    if kind == "control":
        _ingest_control(state, record, iteration)
