"""Human-readable formatting helpers for ``mvp_monitor`` snapshots."""

from __future__ import annotations

import math
from pathlib import Path

from .models import MVPRunSnapshot, RunPhase


def format_duration(seconds: float | None) -> str:
    if seconds is None or not math.isfinite(seconds):
        return "--:--:--"
    total = max(0, int(seconds))
    hours, remainder = divmod(total, 3600)
    minutes, secs = divmod(remainder, 60)
    return f"{hours:02d}:{minutes:02d}:{secs:02d}"


def format_bytes(size: int | None) -> str:
    if size is None:
        return "unknown"
    value = float(max(0, size))
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1024.0 or unit == "TB":
            if unit == "B":
                return f"{int(value)} B"
            return f"{value:.1f} {unit}"
        value /= 1024.0
    return f"{size} B"


def format_age(seconds: float | None) -> str:
    if seconds is None or not math.isfinite(seconds):
        return "unknown"
    if seconds < 1:
        return "just now"
    if seconds < 60:
        return f"{int(seconds)} s ago"
    if seconds < 3600:
        return f"{int(seconds // 60)} min ago"
    return f"{int(seconds // 3600)} h ago"


def claim_status_marker(status: str) -> str:
    markers = {
        "open": "●",
        "supported": "✓",
        "weakened": "~",
        "falsified": "×",
        "superseded": "▸",
        "unresolved": "?",
        "instrument_limited": "!",
    }
    return markers.get(status, "·")


def phase_label(phase: RunPhase) -> str:
    if phase is RunPhase.INCOMPLETE:
        return "incomplete"
    if phase is RunPhase.INITIALIZED:
        return "initialized"
    if phase is RunPhase.PAUSED:
        return "paused"
    return phase.value


def format_human_status(snapshot: MVPRunSnapshot) -> str:
    identity = snapshot.identity
    campaign = identity.campaign_id or Path(identity.run_directory).name
    lines = [
        f"Campaign: {campaign}       {snapshot.phase_label}",
        f"directory: {identity.run_directory}",
    ]
    elapsed = format_duration(snapshot.elapsed_wall_seconds)
    budget = format_duration(snapshot.configured_wall_seconds)
    estimate = " ~" if snapshot.elapsed_is_estimate else " "
    heartbeat = "heartbeat --"
    if snapshot.latest_heartbeat is not None:
        heartbeat = f"heartbeat {format_age(snapshot.latest_heartbeat.age_seconds)}"
    lines.append(f"elapsed{estimate}{elapsed} / {budget}     {heartbeat}")
    model = snapshot.last_model
    if snapshot.current_action is not None and snapshot.current_action.model:
        model = snapshot.current_action.model
    capability = snapshot.last_capability
    if snapshot.current_action and snapshot.current_action.capability:
        capability = snapshot.current_action.capability
    lines.append(f"model: {model or '-'}                 capability: {capability or '-'}")
    lines.append(f"iterations: {snapshot.iterations}")
    lines.append(snapshot.token_usage.label)
    loop = snapshot.loop_state
    lines.append(
        "loop: "
        f"cycle {loop.cycle} · {loop.stage.value} · role {loop.role.value}"
        + (f" · {loop.active_claim_id}" if loop.active_claim_id else "")
    )
    if snapshot.pending_control:
        lines.append(f"pending control: {snapshot.pending_control} after current step")
    lines.append("")
    lines.append("Root hypothesis")
    hypothesis = (identity.hypothesis or "(not yet recorded)").strip()
    for raw in hypothesis.splitlines() or ["(not yet recorded)"]:
        lines.append(f"  {raw}")
    if identity.campaign_instruction:
        lines.append("")
        lines.append("Operational instruction")
        for raw in identity.campaign_instruction.strip().splitlines():
            lines.append(f"  {raw}")
    lines.append("")
    lines.append("Claims")
    if not snapshot.claims:
        lines.append("  (no claims recorded)")
    for claim in snapshot.claims:
        marker = claim_status_marker(claim.status)
        active = "   current" if claim.active else ""
        lines.append(
            f"  {marker} {claim.id:<28} {claim.status:<18} "
            f"evidence {claim.evidence_count} (sufficient {claim.sufficient_evidence_count})"
            f"{active}"
        )
    lines.append("")
    lines.append("Current action")
    if snapshot.current_action is None:
        if snapshot.phase in {
            RunPhase.COMPLETED,
            RunPhase.CANCELLED,
            RunPhase.PROVIDER_FAILED,
            RunPhase.BUDGET_EXHAUSTED,
        }:
            if snapshot.report is not None:
                lines.append("  (campaign has a terminal report)")
            else:
                lines.append("  (stopped before a final report was written)")
        elif snapshot.phase is RunPhase.PAUSED:
            lines.append("  (paused; resume to continue)")
        else:
            lines.append("  (no pending action)")
    else:
        action = snapshot.current_action
        lines.append(f"  {action.description}")
        details: list[str] = [f"iteration={action.iteration}"]
        if action.stage:
            details.append(f"stage={action.stage}")
        if action.capability:
            details.append(f"capability={action.capability}")
        if action.active_claim_id:
            details.append(f"claim={action.active_claim_id}")
        if action.durable_job_id:
            details.append(f"job={action.durable_job_id}")
        if action.wait_elapsed_seconds is not None:
            details.append(f"job wait={int(action.wait_elapsed_seconds)} s")
        elif (
            snapshot.latest_heartbeat
            and snapshot.latest_heartbeat.elapsed_wall_seconds is not None
        ):
            details.append(f"elapsed={int(snapshot.latest_heartbeat.elapsed_wall_seconds)} s")
        details.append(f"workspace={format_bytes(snapshot.workspace_bytes)}")
        lines.append("  " + ", ".join(details))
        if action.research_note:
            lines.append(f"  {action.research_note}")
    lines.append("")
    lines.append("Recent activity")
    events = snapshot.recent_events[-8:]
    if not events:
        lines.append("  (no transcript events yet)")
    for event in events:
        lines.append(f"  {event.summary}")
    if snapshot.report is not None:
        lines.append("")
        lines.append(f"Terminal report: {snapshot.report.status}")
        answer = snapshot.report.final_answer.strip()
        if answer:
            lines.append("Final answer")
            preview = answer if len(answer) <= 1200 else answer[:1197] + "..."
            for raw in preview.splitlines():
                lines.append(f"  {raw}")
        if snapshot.report.finish_claim_notes:
            lines.append("Finish notes")
            for note in snapshot.report.finish_claim_notes:
                lines.append(f"  {note}")
    if snapshot.warnings:
        lines.append("")
        lines.append("Warnings")
        for warning in snapshot.warnings:
            lines.append(f"  {warning}")
    return "\n".join(lines) + "\n"
