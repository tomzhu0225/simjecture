"""Campaign report generation, claim summary markdown, and action-boundary controls."""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING, Any, Literal

from .fs_atomic import atomic_write_text
from .models import utc_now
from .mvp_claims import ClaimDisposition
from .mvp_control import (
    CampaignPaused,
    ControlCommand,
    finalize_clock,
    pause_at_boundary,
    poll_control,
)
from .mvp_schemas import MVPAgentReport, MVPLoopStage, MVPResearchRole

if TYPE_CHECKING:
    from .mvp_schemas import MVPRunnerProtocol


def finish_claim_notes(
    *,
    snapshot: dict[str, Any],
    open_ids: tuple[str, ...],
    closed_ids: tuple[str, ...],
    status: Literal["completed", "budget_exhausted", "provider_failed", "cancelled"],
) -> tuple[str, ...]:
    """Soft audit notes about claim disposition at finish time."""
    notes: list[str] = []
    claims = list(snapshot.get("claims") or [])
    non_root_open = [claim_id for claim_id in open_ids if claim_id != "claim_root"]
    if non_root_open:
        notes.append("open non-root claims remain at finish: " + ", ".join(non_root_open))
    elif "claim_root" in open_ids:
        notes.append("claim_root is still open; see child claims for narrowed results.")
    else:
        notes.append("all registered claims are closed")
    closed_without_evidence = [
        str(claim.get("id"))
        for claim in claims
        if claim.get("status") != ClaimDisposition.OPEN.value and not (claim.get("evidence") or [])
    ]
    if closed_without_evidence:
        notes.append(
            "closed claims without evidence links: " + ", ".join(closed_without_evidence)
        )
    supported_without_evidence = [
        str(claim.get("id"))
        for claim in claims
        if claim.get("status") == ClaimDisposition.SUPPORTED.value
        and not (claim.get("evidence") or [])
    ]
    if supported_without_evidence:
        notes.append(
            "Supported claims missing linked evidence: " + ", ".join(supported_without_evidence)
        )
    if status == "completed" and non_root_open:
        notes.append("Completed with open claims remaining.")
    if closed_ids:
        notes.append(f"Closed claims: {len(closed_ids)}")
    notes.append(f"Open claims: {len(open_ids)}")
    return tuple(notes)


def write_report(
    runner: MVPRunnerProtocol,
    *,
    status: Literal["completed", "budget_exhausted", "provider_failed", "cancelled"],
    final_answer: str,
    iterations: int,
    started_at: datetime,
    elapsed: float,
) -> MVPAgentReport:
    finished_clock = finalize_clock(runner.output)
    if finished_clock is not None:
        started_at = finished_clock.started_at
        elapsed = finished_clock.accumulated_active_seconds
    snapshot = runner.claim_store.snapshot()
    open_ids = tuple(
        claim["id"]
        for claim in snapshot.get("claims", [])
        if claim.get("status") == ClaimDisposition.OPEN.value
    )
    closed_ids = tuple(
        claim["id"]
        for claim in snapshot.get("claims", [])
        if claim.get("status") != ClaimDisposition.OPEN.value
    )
    finish_notes = runner._finish_claim_notes(
        snapshot=snapshot,
        open_ids=open_ids,
        closed_ids=closed_ids,
        status=status,
    )
    report = MVPAgentReport(
        hypothesis=runner.hypothesis,
        campaign_instruction=runner.campaign_instruction,
        status=status,
        final_answer=final_answer,
        iterations=iterations,
        elapsed_wall_seconds=elapsed,
        workspace_artifacts=runner.sandbox.artifact_hashes(),
        skill_hashes=runner.skills.hashes,
        capability_hashes=runner.capabilities.hashes,
        capability_preflights=runner._capability_preflights,
        guided_commissioning=runner.guided_commissioning_descriptor,
        literature_searches=tuple(runner._literature_searches),
        claim_ledger=snapshot,
        open_claim_ids=open_ids,
        closed_claim_ids=closed_ids,
        finish_claim_notes=finish_notes,
        transcript_path=runner.transcript.name,
        started_at=started_at,
        finished_at=utc_now(),
    )
    atomic_write_text(runner.report_path, report.model_dump_json(indent=2) + "\n", fsync=False)
    runner._write_claim_summary(report)
    prior_loop = runner._read_loop_state()
    active_claim_id = prior_loop.active_claim_id if prior_loop is not None else None
    if status == "completed":
        runner._set_loop_state(
            stage=MVPLoopStage.COMPLETE,
            role=(prior_loop.role if prior_loop is not None else MVPResearchRole.JUDGE),
            active_claim_id=active_claim_id,
            detail="Campaign completed.",
            iteration=iterations,
            status="completed",
        )
    else:
        runner._set_loop_state(
            stage=MVPLoopStage.STOPPED,
            role=(prior_loop.role if prior_loop is not None else MVPResearchRole.FALSIFIER),
            active_claim_id=active_claim_id,
            detail=f"Campaign stopped with status {status.replace('_', ' ')}.",
            iteration=iterations,
            status="stopped",
        )
    return report


def _claim_detail_lines(claim: dict[str, Any]) -> list[str]:
    lines: list[str] = []
    claim_id = str(claim.get("id", ""))
    evidence = claim.get("evidence") or []
    contracts = claim.get("evidence_contracts") or []
    closed = claim.get("closed_reason")
    lines.append(f"### `{claim_id}`")
    lines.append("")
    if contracts:
        latest = contracts[-1]
        observable = str(latest.get("observable") or "").replace("\n", " ")
        if len(observable) > 160:
            observable = observable[:157] + "..."
        decision = str(latest.get("decision_rule") or "").replace("\n", " ")
        if len(decision) > 160:
            decision = decision[:157] + "..."
        lines.append(f"Evidence contracts: {len(contracts)} (latest v{latest.get('version', '?')})")
        lines.append(f"- observable: {observable}")
        lines.append(f"- decision_rule: {decision}")
        checks = latest.get("validation_checks") or []
        if checks:
            lines.append(f"- machine_validation_checks: {len(checks)}")
            aspects = sorted({str(check.get("aspect")) for check in checks if check.get("aspect")})
            if aspects:
                lines.append("- commissioning_aspects: " + ", ".join(aspects))
    else:
        lines.append("Evidence contracts: (none)")
    lines.append("")
    if evidence:
        lines.append("Evidence:")
        for link in evidence:
            path = str(link.get("path") or "").replace("\n", " ")
            note = str(link.get("note") or "").replace("\n", " ")
            if len(note) > 160:
                note = note[:157] + "..."
            bits: list[str] = []
            if link.get("iteration") is not None:
                bits.append(f"iter {link.get('iteration')}")
            if link.get("contract_version") is not None:
                bits.append(f"contract v{link.get('contract_version')}")
            if link.get("observation_sufficient") is not None:
                bits.append("sufficient" if link.get("observation_sufficient") else "insufficient")
            if link.get("validation_passed") is not None:
                bits.append(
                    "validation passed" if link.get("validation_passed") else "validation failed"
                )
            if link.get("commissioning_claim_id"):
                bits.append(f"commissioned by {link.get('commissioning_claim_id')}")
            provenance = link.get("provenance") or {}
            if isinstance(provenance, dict) and provenance.get("tracked"):
                bits.append(str(provenance.get("action") or "tracked"))
            meta = f" ({', '.join(bits)})" if bits else ""
            lines.append(f"- `{path}`{meta}: {note}")
    else:
        lines.append("Evidence: (none)")
    lines.append("")
    if closed:
        reason = str(closed).replace("\n", " ")
        if len(reason) > 300:
            reason = reason[:297] + "..."
        lines.append(f"Closed reason: {reason}")
        lines.append("")
    elif claim.get("status") == ClaimDisposition.OPEN.value:
        lines.append("Closed reason: (open)")
        lines.append("")
    return lines


def write_claim_summary(runner: MVPRunnerProtocol, report: MVPAgentReport) -> None:
    """Human-readable claim table beside the durable JSON ledger."""
    lines = [
        "# Claim summary",
        "",
        f"- status: `{report.status}`",
        f"- iterations: {report.iterations}",
        f"- open: {', '.join(report.open_claim_ids) or '(none)'}",
        f"- closed: {', '.join(report.closed_claim_ids) or '(none)'}",
        "",
    ]
    if report.finish_claim_notes:
        lines.append("## Finish notes")
        lines.append("")
        for note in report.finish_claim_notes:
            lines.append(f"- {note}")
        lines.append("")
    lines.extend(
        [
            "## Claims",
            "",
            "| id | kind | relation | status | contracts | evidence | statement |",
            "| --- | --- | --- | --- | ---: | ---: | --- |",
        ]
    )
    claims = list(report.claim_ledger.get("claims", []))
    for claim in claims:
        statement = str(claim.get("statement") or "").replace("|", "\\|").replace("\n", " ")
        if len(statement) > 120:
            statement = statement[:117] + "..."
        evidence = claim.get("evidence") or []
        contracts = claim.get("evidence_contracts") or []
        lines.append(
            "| "
            + " | ".join(
                [
                    str(claim.get("id", "")),
                    str(claim.get("kind", "")),
                    str(claim.get("relation", "")),
                    str(claim.get("status", "")),
                    str(len(contracts)),
                    str(len(evidence)),
                    statement,
                ]
            )
            + " |"
        )
    lines.append("")
    if claims:
        lines.append("## Details")
        lines.append("")
        for claim in claims:
            lines.extend(_claim_detail_lines(claim))
    atomic_write_text(runner.output / "claim_summary.md", "\n".join(lines) + "\n", fsync=False)


def honor_boundary_control(runner: MVPRunnerProtocol, *, iterations: int) -> None:
    """Apply an operator command only between completed actions."""

    command = poll_control(runner.output)
    if command is ControlCommand.PAUSE:
        pause_at_boundary(runner.output, iterations=iterations)
        runner._append(
            {
                "kind": "control",
                "iteration": iterations,
                "event": "campaign_paused",
                "reason": "action_boundary",
            }
        )
        raise CampaignPaused(runner.output, iterations=iterations)
    if command is ControlCommand.CANCEL:
        runner._append(
            {
                "kind": "control",
                "iteration": iterations,
                "event": "campaign_cancelled",
                "reason": "action_boundary",
            }
        )
        raise KeyboardInterrupt
