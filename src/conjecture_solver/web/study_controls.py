"""Operator study mutations, launches, and lifecycle control actions."""

from __future__ import annotations

import sys
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ..mvp_launch import (
    REMOVED_WORKFLOW_MESSAGE,
    ResumeError,
    load_supervisor_record,
    materialize_operator_input,
    prepare_resume,
    process_identity_matches,
    request_graceful_cancel,
    request_verified_pause,
    start_managed_campaign,
    validate_campaign_id,
)
from .errors import (
    WebApplicationError,
    bounded_float,
    bounded_int,
    optional_text,
    required_text,
)
from .projections import is_live


def _application_symbol(name: str, fallback: Any) -> Any:
    facade = sys.modules.get("conjecture_solver.web.application")
    if facade is not None:
        candidate = getattr(facade, name, None)
        if candidate is not None:
            return candidate
    return fallback


def default_campaign_id() -> str:
    timestamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
    return f"campaign-{timestamp}-{uuid.uuid4().hex[:6]}"


def update_study_limits(root: Path, payload: dict[str, Any]) -> dict[str, Any]:
    from ..research_budget import budget_status
    from ..research_limits import configure_limits, effective_swarm_limits

    result = configure_limits(
        root,
        payload.get("limits"),
        reason=payload.get("reason") or "Operator changed study settings",
    )
    swarm_limits = effective_swarm_limits(root)
    return result | dict(
        budget=budget_status(root)
        | dict(
            swarm_enabled=swarm_limits["enabled"],
            swarm_policy_cap=swarm_limits["policy_cap"],
        )
    )


def extend_study_budget(root: Path, payload: dict[str, Any]) -> dict[str, Any]:
    from ..research_budget import budget_status, extend_budget

    if not (root / "research.json").exists():
        raise ValueError("Live budget extension requires an active autonomous study.")
    event = extend_budget(
        root,
        hours=payload.get("hours"),
        reason=payload.get("reason", ""),
        key=payload.get("request_key"),
        request_id=payload.get("request_id"),
        expected_deadline=payload.get("expected_deadline"),
    )
    return dict(extension=event, budget=budget_status(root))


def control_study_swarm(root: Path, payload: dict[str, Any]) -> dict[str, Any]:
    from ..research_service import ResearchService
    from ..research_swarm import read_swarm_status

    if not (root / "research.json").is_file():
        raise WebApplicationError("Swarm controls require an autonomous study.", status=409)
    action = payload.get("action")
    if not isinstance(action, str) or action not in {
        "stop_swarm",
        "stop_worker",
        "post_board",
    }:
        raise WebApplicationError("Unknown study swarm control action", status=400)
    raw_swarm_id = payload.get("swarm_id") if "swarm_id" in payload else payload.get("swarm")
    swarm_id = optional_text({"swarm_id": raw_swarm_id}, "swarm_id", maximum=160)
    service = ResearchService(root)
    try:
        if action == "stop_swarm":
            reason = (
                optional_text(payload, "reason", maximum=2400)
                or "Operator stopped swarm from web interface"
            )
            result = service.swarm_stop(
                swarm_id=swarm_id,
                reason=reason,
                actor="operator",
            )
        elif action == "stop_worker":
            worker_id = required_text(payload, "worker_id", maximum=160)
            reason = (
                optional_text(payload, "reason", maximum=2400)
                or "Operator stopped swarm worker from web interface"
            )
            result = service.swarm_stop(
                swarm_id=swarm_id,
                worker_id=worker_id,
                reason=reason,
                actor="operator",
            )
        else:
            if not swarm_id:
                raise WebApplicationError("swarm_id is required", status=400)
            message = required_text(payload, "message", maximum=8000)
            recipient = optional_text(payload, "recipient", maximum=120) or "all"
            result = service.swarm_post(
                swarm_id,
                message,
                recipient=recipient,
                kind="steering",
                steer_live=bool(payload.get("steer_live", True)),
                sender="operator",
                sender_role="operator",
            )
    except WebApplicationError:
        raise
    except (ValueError, KeyError, OSError) as error:
        raise WebApplicationError(str(error), status=400) from error
    return dict(action=action, result=result, swarm=read_swarm_status(root))


def launch_new_campaign(runs_root: Path, payload: dict[str, Any]) -> tuple[str, Any, Any]:
    hypothesis = required_text(payload, "hypothesis", maximum=20_000)
    instruction = optional_text(payload, "instruction", maximum=20_000)
    supplied_id = optional_text(payload, "campaign_id", maximum=128)
    try:
        campaign_id = validate_campaign_id(supplied_id or default_campaign_id())
        from ..study_launch import NativeStudyRequest

        mode = payload.get("mode", "minimal")
        backend = payload.get("backend") or "codex-glm"
        if (
            mode != "minimal"
            or backend in ["dsh", "api"]
            or payload.get("engine", "native") != "native"
        ):
            raise ValueError(REMOVED_WORKFLOW_MESSAGE)
        max_swarm_workers = payload.get("max_swarm_workers")
        if max_swarm_workers == "":
            max_swarm_workers = None
        request_data: dict[str, Any] = dict(
            mode=mode,
            execution_backend=payload.get("execution_backend", "bubblewrap"),
            backend=backend,
            model=payload.get("model") or None,
            agent_executable=payload.get("agent_executable") or None,
            provider_config=payload.get("provider_config") or None,
            reasoning_effort=payload.get("reasoning_effort") or None,
            judge_model=payload.get("judge_model") or None,
            judge_backend=payload.get("judge_backend") or None,
            judge_executable=payload.get("judge_executable") or None,
            judge_provider_config=payload.get("judge_provider_config") or None,
            judge_reasoning_effort=payload.get("judge_reasoning_effort") or None,
            director_model=payload.get("director_model") or None,
            director_reasoning_effort=payload.get("director_reasoning_effort") or None,
            director_enabled=True
            if payload.get("director_enabled") is None
            else payload.get("director_enabled"),
            swarm_enabled=True
            if payload.get("swarm_enabled") is None
            else payload.get("swarm_enabled"),
            max_swarm_workers=max_swarm_workers,
            allow_solver_development=payload.get("allow_solver_development", True),
            max_experiment_bytes=payload.get("max_experiment_bytes"),
            max_total_bytes=payload.get("max_total_bytes"),
            report_reserve_seconds=payload.get("report_reserve_seconds"),
            hypothesis=hypothesis,
            instruction=instruction,
            capability_directory=optional_text(payload, "capability_directory", maximum=4096)
            or "auto",
            campaign_id=campaign_id,
            output_directory=str(runs_root / campaign_id),
            max_wall_seconds=bounded_float(payload, "max_wall_seconds", 21_600, 1, 604_800),
            max_command_seconds=bounded_float(payload, "max_command_seconds", 600, 1, 86_400),
            max_workspace_mb=bounded_int(payload, "max_workspace_mb", 512, 1, 1_048_576),
            max_memory_mb=bounded_int(payload, "max_memory_mb", 4096, 1, 1_048_576),
            engine="native",
        )
        request = NativeStudyRequest.model_validate(request_data)
    except ValueError as error:
        raise WebApplicationError(str(error), status=400) from error
    materialize_fn = _application_symbol("materialize_operator_input", materialize_operator_input)
    start_fn = _application_symbol("start_managed_campaign", start_managed_campaign)
    try:
        plan = materialize_fn(request)
        campaign = start_fn(plan)
    except Exception as error:
        raise WebApplicationError(str(error), status=409) from error
    campaign.close()
    return campaign_id, plan, campaign


def execute_campaign_control(root: Path, action: str) -> dict[str, Any]:
    if action == "assess-report":
        from ..research_service import ResearchService

        is_live_fn = _application_symbol("_is_live", is_live)
        if not (root / "research.json").is_file() or not is_live_fn(root):
            raise WebApplicationError("Report assessment requires a running study.", status=409)
        try:
            request = ResearchService(root).assess_report(
                reason="Operator requested report assessment in the monitor"
            )
        except (OSError, ValueError) as error:
            raise WebApplicationError(str(error), status=409) from error
        return {
            "message": "Independent report assessment " + request["status"],
            "request": request,
        }
    if action == "pause":
        message = request_verified_pause(root, source="web")
        if not message.startswith("pause requested"):
            raise WebApplicationError(message, status=409)
        return {"message": message}
    if action == "resume":
        start_fn = _application_symbol("start_managed_campaign", start_managed_campaign)
        try:
            plan = prepare_resume(root)
            campaign = start_fn(plan)
        except ResumeError as error:
            raise WebApplicationError(str(error), status=409) from error
        except Exception as error:
            raise WebApplicationError(str(error), status=500) from error
        campaign.close()
        return {
            "message": "Study resumed.",
            "pid": campaign.identity.pid,
        }
    if action == "cancel":
        identity = load_supervisor_record(root)
        if identity is None or not process_identity_matches(identity):
            raise WebApplicationError(
                "No running campaign process to cancel.",
                status=409,
            )
        message = request_graceful_cancel(identity)
        return {"message": message}
    raise WebApplicationError("unknown control action", status=404)


__all__ = [
    "control_study_swarm",
    "default_campaign_id",
    "execute_campaign_control",
    "extend_study_budget",
    "launch_new_campaign",
    "update_study_limits",
]
