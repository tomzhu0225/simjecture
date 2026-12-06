"""MVPRunSnapshot projections for minimal and native studies (cycle-free leaf)."""

from __future__ import annotations

import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ..fs_atomic import read_json_safe
from ..path_safety import resolve_contained_file, validate_identifier
from .io import _timestamp_seconds, read

if TYPE_CHECKING:
    from ..mvp_monitor.models import MVPRunSnapshot


def _study_status_dynamic(root: str | Path) -> dict[str, Any]:
    facade = sys.modules.get("conjecture_solver.study_status")
    reader = getattr(facade, "study_status", None) if facade is not None else None
    if callable(reader):
        result = reader(root)
        if isinstance(result, dict):
            return result
    from .core import study_status

    return study_status(root)


def minimal_snapshot(
    root: str | Path,
    *,
    status: dict[str, Any] | None = None,
) -> MVPRunSnapshot:
    from ..mvp_agent import MVPLoopStage, MVPLoopState, MVPResearchRole
    from ..mvp_monitor.models import (
        ArtifactPaths,
        ClaimSummary,
        ComputeExecutionSummary,
        CurrentAction,
        HeartbeatObservation,
        HumanizedEvent,
        MVPRunSnapshot,
        RunIdentity,
        RunPhase,
        TerminalReportSummary,
        TokenUsageSummary,
    )

    root_path = Path(root)
    resolved = status if status is not None else _study_status_dynamic(root_path)
    state, manifest = resolved["state"], resolved["manifest"]
    phases = {
        "running": RunPhase.INCOMPLETE,
        "initialized": RunPhase.INITIALIZED,
        "paused": RunPhase.PAUSED,
        "paused_external_error": RunPhase.PROVIDER_FAILED,
    }
    try:
        phase = RunPhase(resolved["status"])
    except ValueError:
        phase = phases.get(str(resolved["status"]), RunPhase.INCOMPLETE)
    nodes: list[dict[str, Any]] = [
        {"id": "root", "statement": resolved["hypothesis"], "parent": None}
    ]
    nodes += [read(p) for p in sorted((root_path / "commitments").glob("*.json"))]
    claims: list[ClaimSummary] = []
    for node in nodes:
        reviews = [r for r in resolved["reviews"] if r.get("claim") == node["id"]]
        accepted = [r for r in reviews if r.get("verdict", {}).get("decision") == "approved"]
        verdict = accepted[-1].get("verdict", {}) if accepted else {}
        claims.append(
            ClaimSummary(
                id=node["id"],
                status=verdict.get("disposition", "open"),
                kind="scientific",
                relation="root" if node["id"] == "root" else "repairs",
                parent_id=node.get("parent"),
                statement=node["statement"],
                evidence_count=sum(len(r.get("experiments", [])) for r in reviews),
                sufficient_evidence_count=sum(len(r.get("experiments", [])) for r in accepted),
                closed_reason=verdict.get("rationale"),
            )
        )
    executions = tuple(
        ComputeExecutionSummary(
            id=e["id"],
            iteration=i,
            action_name="run_python",
            description=e.get("binding", {}).get("source", e["id"]),
            status=e["status"],
            returncode=e.get("execution", {}).get("returncode"),
            console_excerpt=(
                e.get("execution", {}).get("stdout", "")
                + "\n"
                + e.get("execution", {}).get("stderr", "")
            )[-12000:].strip()
            or None,
            capability=e.get("binding", {}).get("capability"),
            machine=e.get("machine", "local"),
            remote_job=e.get("remote_job"),
            transport_status=e.get("transport_status"),
            assigned_gpu_ids=e.get("assigned_gpu_ids") or [],
            active_claim_id=e.get("commitment") or "root",
            elapsed_wall_seconds=max(
                0,
                (_timestamp_seconds(e.get("finished_at")) or time.time())
                - (
                    _timestamp_seconds(e.get("started_at"))
                    or _timestamp_seconds(e.get("created_at"))
                    or time.time()
                ),
            ),
        )
        for i, e in enumerate(resolved.get("raw_experiments", []), 1)
    )
    events: list[HumanizedEvent] = []
    for r in resolved["reviews"][-40:]:
        verdict = r.get("verdict", {})
        events.append(
            HumanizedEvent(
                sequence=len(events),
                kind="review",
                summary=f"{r.get('claim')}: {verdict.get('disposition', r.get('status'))}",
                research_note=verdict.get("rationale"),
                outcome=verdict.get("decision"),
            )
        )
    current = CurrentAction(
        iteration=max(1, resolved["round"]),
        description=resolved["activity"],
        pending=resolved["status"] == "running",
        model=resolved["model"],
        route=resolved["backend"],
    )
    now = datetime.now(UTC)
    report = None
    if (root_path / "research_report.json").exists():
        accepted = [c for c in claims if c.status in {"supported", "falsified"}]
        conclusion = "\n\n".join(
            f"**{c.status.title()}**: {c.statement}\n\n{c.closed_reason or ''}" for c in accepted
        )
        if resolved["status"] != "completed":
            conclusion = (
                "No completed scientific conclusion. Study status: "
                + resolved["activity"]
                + ".\n\n"
                + conclusion
            )
        finishing = resolved.get("finalization", {})
        if finishing:
            report_state = finishing.get("report_status", "not_started").replace("_", " ")
            conclusion = f"Report status: {report_state}.\n\n" + conclusion
        report = TerminalReportSummary(
            status=resolved["status"],
            final_answer=conclusion or "No accepted scientific conclusion.",
            iterations=resolved["round"],
            elapsed_wall_seconds=resolved["elapsed"],
        )
    return MVPRunSnapshot(
        phase=phase,
        phase_label=resolved["status"].replace("_", " ").title(),
        identity=RunIdentity(
            run_directory=str(root_path),
            campaign_id=root_path.name,
            hypothesis=resolved["hypothesis"],
            campaign_instruction=manifest.get("operator_protocol"),
            config={
                "mode": "minimal",
                "backend": resolved["backend"],
                "model": resolved["model"],
                "execution_backend": resolved["execution_backend"],
                "provider_retry_count": resolved["provider_retry_count"],
                "provider_wait_seconds": resolved["provider_wait_seconds"],
            },
            capability_hashes=manifest.get("capability_hashes", {}),
        ),
        configured_wall_seconds=resolved["budget"],
        elapsed_wall_seconds=resolved["elapsed"],
        iterations=resolved["round"],
        claims=tuple(claims),
        current_action=current,
        executions=executions,
        execution_total=len(executions),
        recent_events=tuple(events),
        loop_state=MVPLoopState(
            stage=MVPLoopStage.FALSIFICATION,
            role=MVPResearchRole.FALSIFIER,
            detail=resolved["activity"],
            updated_at=now,
        ),
        latest_heartbeat=HeartbeatObservation(
            iteration=max(1, resolved["round"]),
            age_seconds=max(
                0.0,
                time.time() - state.get("heartbeat_at", state.get("updated_at", time.time())),
            ),
        ),
        artifacts=ArtifactPaths(
            run_directory=str(root_path),
            manifest=str(root_path / "research.json"),
            workspace=str(root_path / "research"),
            report=str(root_path / "research_report.json"),
        ),
        token_usage=TokenUsageSummary(
            prompt_tokens=resolved["usage"]["input_tokens"],
            completion_tokens=resolved["usage"]["output_tokens"],
            total_tokens=(
                resolved["usage"]["input_tokens"] + resolved["usage"]["output_tokens"]
            ),
            cached_tokens=resolved["usage"]["cached_input_tokens"],
            reasoning_tokens=resolved["usage"]["reasoning_output_tokens"],
            label=(
                f"Reported: {resolved['usage']['input_tokens']:,} in / "
                f"{resolved['usage']['output_tokens']:,} out"
            )
            if resolved["usage_available"]
            else "Usage pending",
        ),
        last_model=resolved["model"],
        report=report,
        workspace_bytes=sum(
            meta.get("bytes", 0)
            for e in resolved.get("raw_experiments", [])
            if isinstance(e.get("artifacts"), dict)
            for meta in e["artifacts"].values()
            if isinstance(meta, dict)
        ),
        warnings=() if resolved["usage_available"] else ("No model usage reported yet.",),
    )


def native_snapshot_overlay(
    root: str | Path,
    snapshot: MVPRunSnapshot,
    *,
    status: dict[str, Any] | None = None,
) -> MVPRunSnapshot:
    """Keep the legacy scientific ledger, overlay the actual native supervisor activity."""
    from ..mvp_monitor.models import (
        ComputeExecutionSummary,
        CurrentAction,
        HeartbeatObservation,
        RunPhase,
        TokenUsageSummary,
    )

    root_path = Path(root)
    resolved = status if status is not None else _study_status_dynamic(root_path)
    phase = snapshot.phase
    if resolved["status"] == "paused":
        phase = RunPhase.PAUSED
    elif resolved["status"] == "paused_external_error":
        phase = RunPhase.PROVIDER_FAILED
    elif resolved["status"] in {"cancelled", "budget_exhausted"}:
        phase = RunPhase(resolved["status"])
    usage = resolved["usage"]
    jobs: list[ComputeExecutionSummary] = []
    jobs_dir = root_path / "jobs" / "jobs"
    for number, job in enumerate(resolved.get("raw_experiments", []), 1):
        identifier = job.get("job_id")
        if not identifier:
            continue
        try:
            safe_id = validate_identifier(identifier, label="job_id")
        except ValueError:
            continue
        request: dict[str, Any] = {}
        try:
            request_path = resolve_contained_file(jobs_dir, Path(safe_id) / "request.json")
        except (FileNotFoundError, ValueError, OSError):
            request_path = None
        if request_path is not None:
            loaded_req = read_json_safe(request_path, default=None, reject_symlink=True)
            if isinstance(loaded_req, dict):
                request = loaded_req
        raw_meta = request.get("metadata")
        meta = raw_meta if isinstance(raw_meta, dict) else {}
        jobs.append(
            ComputeExecutionSummary(
                id=safe_id,
                iteration=number,
                status=job["status"],
                action_name=meta.get("action", "run_python"),
                description=meta.get("research_note") or "Recorded numerical job",
                capability=meta.get("capability"),
                active_claim_id=meta.get("active_claim_id"),
                argv=tuple(meta.get("argv", [])),
                stage=meta.get("stage"),
            )
        )
    return snapshot.model_copy(
        update={
            "identity": snapshot.identity.model_copy(
                update={
                    "config": snapshot.identity.config
                    | {
                        "mode": resolved["mode"],
                        "backend": resolved["backend"],
                        "model": resolved["model"],
                        "execution_backend": resolved["execution_backend"],
                        "provider_retry_count": resolved["provider_retry_count"],
                        "provider_wait_seconds": resolved["provider_wait_seconds"],
                    }
                }
            ),
            "phase": phase,
            "phase_label": resolved["status"].replace("_", " ").title(),
            "elapsed_wall_seconds": resolved["elapsed"],
            "configured_wall_seconds": resolved["budget"],
            "iterations": resolved["round"],
            "last_model": resolved["model"],
            "current_action": CurrentAction(
                iteration=max(1, resolved["round"]),
                description=resolved["activity"],
                pending=resolved["status"] == "running",
                model=resolved["model"],
                route=resolved["backend"],
            ),
            "latest_heartbeat": HeartbeatObservation(
                iteration=max(1, resolved["round"]),
                age_seconds=max(
                    0.0, time.time() - resolved["state"].get("heartbeat_at", time.time())
                ),
            ),
            "executions": tuple(jobs) or snapshot.executions,
            "execution_total": len(jobs) or snapshot.execution_total,
            "token_usage": TokenUsageSummary(
                prompt_tokens=usage["input_tokens"],
                completion_tokens=usage["output_tokens"],
                total_tokens=usage["input_tokens"] + usage["output_tokens"],
                cached_tokens=usage["cached_input_tokens"],
                reasoning_tokens=usage["reasoning_output_tokens"],
                label=(
                    f"Reported: {usage['input_tokens']:,} in / "
                    f"{usage['output_tokens']:,} out"
                    if resolved["usage_available"]
                    else "Usage pending"
                ),
            ),
        }
    )
