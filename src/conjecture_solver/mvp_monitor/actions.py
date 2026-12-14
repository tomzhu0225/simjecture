"""Typed action parsing, humanization, and execution summary projection."""

from __future__ import annotations

import json
from typing import Any

from ..mvp_agent import (
    MVPAgentAction,
    MVPAuthorAndRunCapabilityAction,
    MVPCloseClaimAction,
    MVPFinishAction,
    MVPLinkClaimEvidenceAction,
    MVPListFilesAction,
    MVPListSkillsAction,
    MVPMaterializeSkillResourceAction,
    MVPReadFileAction,
    MVPReadSkillAction,
    MVPRegisterClaimAction,
    MVPRegisterEvidenceContractAction,
    MVPRequestAdjudicationAction,
    MVPRunCapabilityAction,
    MVPRunPythonAction,
    MVPSearchLiteratureAction,
    MVPWriteFileAction,
    parse_mvp_action,
)
from .io import _as_float, _as_int
from .models import _MAX_CONSOLE_EXCERPT_CHARS


def _short_argv(argv: tuple[str, ...] | list[str], *, limit: int = 72) -> str:
    text = " ".join(str(item) for item in argv)
    if len(text) > limit:
        return text[: limit - 3] + "..."
    return text or "(no arguments)"


def humanize_action(action: MVPAgentAction) -> str:
    """Describe a typed action without treating research notes as scientific status."""

    if isinstance(action, MVPSearchLiteratureAction):
        return f"Searching literature for {action.query!r}"
    if isinstance(action, MVPWriteFileAction):
        return f"Writing {action.path}"
    if isinstance(action, MVPReadFileAction):
        return f"Reading {action.path}"
    if isinstance(action, MVPListFilesAction):
        return f"Listing {action.path}"
    if isinstance(action, MVPRunPythonAction):
        command = _short_argv(action.argv)
        if action.active_claim_id:
            return f"Running Python {command} for {action.active_claim_id}"
        return f"Running Python {command}"
    if isinstance(action, MVPListSkillsAction):
        return "Listing installed skills and capabilities"
    if isinstance(action, MVPReadSkillAction):
        if action.path:
            return f"Reading skill {action.skill} ({action.path})"
        return f"Reading skill {action.skill}"
    if isinstance(action, MVPMaterializeSkillResourceAction):
        return f"Materializing {action.skill}:{action.source_path} → {action.destination_path}"
    if isinstance(action, MVPRunCapabilityAction):
        claim = f", claim={action.active_claim_id}" if action.active_claim_id else ""
        return f"Running capability {action.capability} (stage={action.stage.value}{claim})"
    if isinstance(action, MVPAuthorAndRunCapabilityAction):
        claim = f", claim={action.active_claim_id}" if action.active_claim_id else ""
        return (
            f"Authoring and running {action.path} on {action.capability} "
            f"(stage={action.stage.value}{claim})"
        )
    if isinstance(action, MVPRegisterClaimAction):
        return f"Registering {action.claim_id} ({action.kind.value})"
    if isinstance(action, MVPRegisterEvidenceContractAction):
        return f"Registering evidence contract for {action.claim_id}"
    if isinstance(action, MVPLinkClaimEvidenceAction):
        return f"Linking evidence {action.path} to {action.claim_id}"
    if isinstance(action, MVPCloseClaimAction):
        return f"Closing {action.claim_id} as {action.status.value}"
    if isinstance(action, MVPRequestAdjudicationAction):
        return f"Requesting independent adjudication for {action.claim_id}"
    if isinstance(action, MVPFinishAction):
        return "Finishing the campaign"
    if action.action.value == "list_claims":
        return "Listing claims"
    return f"Performing {action.action.value}"


def action_details(action: MVPAgentAction) -> dict[str, Any]:
    details: dict[str, Any] = {"action_name": action.action.value}
    if isinstance(
        action,
        (MVPRunCapabilityAction, MVPAuthorAndRunCapabilityAction),
    ):
        details["capability"] = action.capability
        details["stage"] = action.stage.value
        details["active_claim_id"] = action.active_claim_id
        details["argv"] = action.argv
        if isinstance(action, MVPAuthorAndRunCapabilityAction):
            details["path"] = action.path
    elif isinstance(action, MVPRunPythonAction):
        details["argv"] = action.argv
        details["active_claim_id"] = action.active_claim_id
    elif isinstance(
        action,
        (MVPWriteFileAction, MVPReadFileAction, MVPListFilesAction, MVPReadSkillAction),
    ):
        details["path"] = action.path
    elif isinstance(action, MVPMaterializeSkillResourceAction):
        details["path"] = action.destination_path
    elif isinstance(
        action,
        (
            MVPRegisterClaimAction,
            MVPRegisterEvidenceContractAction,
            MVPLinkClaimEvidenceAction,
            MVPCloseClaimAction,
            MVPRequestAdjudicationAction,
        ),
    ):
        details["active_claim_id"] = action.claim_id
        if isinstance(action, MVPLinkClaimEvidenceAction):
            details["path"] = action.path
    return details


def _iteration_of(record: dict[str, Any]) -> int | None:
    value = record.get("iteration")
    return value if not isinstance(value, bool) and isinstance(value, int) and value >= 1 else None


def _action_from_assistant(record: dict[str, Any]) -> MVPAgentAction | None:
    content = record.get("content")
    if not isinstance(content, str) or not content.strip():
        return None
    try:
        return parse_mvp_action(content)
    except ValueError:
        return None


def _tool_payload(record: dict[str, Any]) -> dict[str, Any] | None:
    content = record.get("content")
    if not isinstance(content, str):
        return None
    try:
        payload = json.loads(content)
    except json.JSONDecodeError:
        return None
    if not isinstance(payload, dict):
        return None
    tool = payload.get("tool_result")
    return tool if isinstance(tool, dict) else None


def _console_excerpt(tool: dict[str, Any] | None) -> str | None:
    """Return a bounded, operator-facing excerpt from a command result."""

    if tool is None:
        return None
    result = tool.get("result")
    if not isinstance(result, dict):
        return None
    execution = result.get("execution_result")
    sources = [execution, result] if isinstance(execution, dict) else [result]
    lines: list[str] = []
    primary = sources[0]
    for key in ("returncode", "timed_out", "wall_seconds", "workspace_bytes"):
        if key in primary:
            lines.append(f"{key}: {primary[key]}")
    for source in sources:
        for stream in ("stdout", "stderr"):
            value = source.get(stream)
            if not isinstance(value, str):
                value = source.get(f"{stream}_head")
            if not isinstance(value, str) or not value:
                continue
            if lines:
                lines.append("")
            lines.append(f"[{stream}]")
            lines.append(value)
    if not lines:
        return None
    excerpt = "\n".join(lines)
    if len(excerpt) <= _MAX_CONSOLE_EXCERPT_CHARS:
        return excerpt
    omitted = len(excerpt) - _MAX_CONSOLE_EXCERPT_CHARS
    return f"{excerpt[:_MAX_CONSOLE_EXCERPT_CHARS]}\n… {omitted} characters omitted"


def _execution_metrics(tool: dict[str, Any] | None) -> dict[str, Any]:
    if tool is None or not isinstance(tool.get("result"), dict):
        return {}
    result = tool["result"]
    nested = result.get("execution_result")
    execution = nested if isinstance(nested, dict) else result
    metrics: dict[str, Any] = {}
    if not isinstance(execution.get("returncode"), bool) and isinstance(
        execution.get("returncode"), int
    ):
        metrics["returncode"] = execution["returncode"]
    if isinstance(execution.get("timed_out"), bool):
        metrics["timed_out"] = execution["timed_out"]
    elapsed = _as_float(execution.get("wall_seconds"))
    if elapsed is not None:
        metrics["elapsed_wall_seconds"] = elapsed
    workspace = _as_int(execution.get("workspace_bytes"))
    if workspace is not None:
        metrics["workspace_bytes"] = workspace
    for stream in ("stdout", "stderr"):
        value = execution.get(stream)
        if isinstance(value, str):
            metrics[f"{stream}_bytes"] = len(value.encode())
    return metrics


def _execution_outcome(tool: dict[str, Any] | None, metrics: dict[str, Any]) -> str:
    if tool is None:
        return "incomplete"
    if tool.get("ok") is not True:
        return "failed"
    if metrics.get("returncode") not in (None, 0) or metrics.get("timed_out") is True:
        return "failed"
    return "succeeded"
