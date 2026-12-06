"""Model message compaction, cached prompt assembly, transcript recovery, and retry loop."""

from __future__ import annotations

import hashlib
import json
import sys
import time
from collections.abc import Callable
from contextlib import suppress
from typing import TYPE_CHECKING, Any

import httpx

from .llm import CompletionResult, IncompleteCompletion, ModelRoute
from .mvp_schemas import (
    ModelCompletionRetriesExhausted,
    MVPAgentAction,
    MVPReadSkillAction,
    parse_mvp_action,
)

if TYPE_CHECKING:
    from .mvp_schemas import MVPRunnerProtocol


def _mvp_time() -> Any:
    facade = sys.modules.get("conjecture_solver.mvp_agent")
    return getattr(facade, "time", time) if facade is not None else time


def compact_tool_payload(content: str) -> str:
    """Reduce an old tool user-message while preserving outcome and claims."""
    try:
        payload = json.loads(content)
    except json.JSONDecodeError:
        return json.dumps(
            {
                "tool_result": {
                    "ok": False,
                    "compacted": True,
                    "error": "unparseable historical tool payload",
                }
            },
            sort_keys=True,
        )
    tool = payload.get("tool_result")
    if not isinstance(tool, dict):
        return json.dumps(
            {"tool_result": {"ok": False, "compacted": True, "error": "missing tool_result"}},
            sort_keys=True,
        )
    result = tool.get("result")
    compacted_result: Any
    if isinstance(result, dict):
        compacted_result = _compact_tool_result_dict(result)
    else:
        compacted_result = {"compacted": True, "note": "non-object result omitted"}
    compacted: dict[str, Any] = {
        "tool_result": {
            "ok": tool.get("ok"),
            "compacted": True,
        }
    }
    if "error" in tool:
        compacted["tool_result"]["error"] = tool["error"]
    if tool.get("ok"):
        compacted["tool_result"]["result"] = compacted_result
    return json.dumps(compacted, sort_keys=True)


def _compact_tool_result_dict(result: dict[str, Any]) -> dict[str, Any]:
    claim_ledger = result.get("claim_ledger")
    summary: dict[str, Any] = {"compacted": True}
    for key in (
        "returncode",
        "timed_out",
        "workspace_exceeded",
        "stdout_truncated",
        "stderr_truncated",
        "heartbeat_count",
        "wall_seconds",
        "workspace_bytes",
        "path",
        "bytes",
        "registered",
        "registered_evidence_contract",
        "updated",
        "closed",
        "artifact_exists",
        "artifact_provenance",
        "artifact_changes",
        "adaptive_contract_warning",
        "input_artifacts_declared",
        "input_artifact_count",
        "input_lineage_eligible",
        "input_lineage_issues",
    ):
        if key in result:
            summary[key] = result[key]
    if "stdout" in result and isinstance(result["stdout"], str):
        summary["stdout_chars"] = len(result["stdout"])
        summary["stdout_head"] = result["stdout"][:500]
    if "stderr" in result and isinstance(result["stderr"], str):
        summary["stderr_chars"] = len(result["stderr"])
        summary["stderr_head"] = result["stderr"][:300]
    if "write_result" in result:
        summary["write_result"] = result["write_result"]
    if "execution_result" in result and isinstance(result["execution_result"], dict):
        execution = result["execution_result"]
        summary["execution_result"] = {
            key: execution[key]
            for key in ("returncode", "timed_out", "wall_seconds", "workspace_bytes")
            if key in execution
        }
        if isinstance(execution.get("stdout"), str):
            summary["execution_result"]["stdout_chars"] = len(execution["stdout"])
            summary["execution_result"]["stdout_head"] = execution["stdout"][:500]
    if claim_ledger is None and "claim_ledger" in result:
        claim_ledger = result["claim_ledger"]
    if claim_ledger is not None:
        summary["claim_ledger"] = claim_ledger
    return summary


def compact_assistant_payload(content: str) -> str:
    """Summarize an old typed action without replaying authored source code."""

    try:
        action = parse_mvp_action(content).model_dump(mode="json")
    except ValueError:
        return json.dumps(
            {
                "compacted": True,
                "unparseable_assistant_action": True,
                "content_sha256": hashlib.sha256(content.encode()).hexdigest(),
                "content_chars": len(content),
            },
            sort_keys=True,
        )
    compacted: dict[str, Any] = {"action": action.get("action"), "compacted": True}
    for key in (
        "claim_id",
        "parent_id",
        "kind",
        "relation",
        "status",
        "path",
        "skill",
        "capability",
        "argv",
        "stage",
        "active_claim_id",
        "contract_version",
        "observation_sufficient",
        "commissioning_claim_id",
        "query",
        "max_results",
    ):
        if key in action and action[key] is not None:
            compacted[key] = action[key]
    for key in ("statement", "rationale", "reason", "purpose", "observation_note"):
        value = action.get(key)
        if isinstance(value, str):
            compacted[key] = value[:600]
    note = action.get("research_note")
    if isinstance(note, str):
        compacted["research_note"] = note[:400]
    authored = action.get("content")
    if isinstance(authored, str):
        compacted["authored_content_sha256"] = hashlib.sha256(authored.encode()).hexdigest()
        compacted["authored_content_chars"] = len(authored)
    checks = action.get("validation_checks")
    if isinstance(checks, list):
        compacted["validation_check_count"] = len(checks)
    if action.get("execution_binding") is not None:
        compacted["has_execution_binding"] = True
    additional = action.get("additional_execution_bindings")
    if isinstance(additional, list):
        compacted["additional_execution_binding_count"] = len(additional)
    return json.dumps(compacted, sort_keys=True)


def _scan_pinned_skill_range(
    messages: list[dict[str, str]],
    start_index: int,
    pending: MVPReadSkillAction | None,
    resources: dict[tuple[str, str], dict[str, Any]],
    parse_action: Callable[[str], MVPAgentAction],
) -> MVPReadSkillAction | None:
    for message in messages[start_index:]:
        role = message.get("role")
        if role == "assistant":
            pending = None
            try:
                action = parse_action(message.get("content", ""))
            except ValueError:
                continue
            if isinstance(action, MVPReadSkillAction):
                pending = action
            continue
        if role != "user" or pending is None:
            continue
        try:
            tool = json.loads(message.get("content", ""))["tool_result"]
        except (json.JSONDecodeError, KeyError, TypeError):
            pending = None
            continue
        requested = pending
        pending = None
        if not isinstance(tool, dict):
            continue
        if tool.get("ok") is not True or not isinstance(tool.get("result"), dict):
            continue
        result = tool["result"]
        content = result.get("content")
        skill = result.get("skill")
        path = result.get("path")
        if not all(isinstance(value, str) for value in (content, skill, path)):
            continue
        if skill.casefold() != requested.skill.casefold():
            continue
        resource = {
            key: result[key]
            for key in (
                "skill",
                "path",
                "version",
                "skill_sha256",
                "content_sha256",
                "content",
                "truncated",
                "exact_reuse",
            )
            if key in result
        }
        resources[(skill.casefold(), path)] = resource
    return pending


def pinned_skill_resources(
    messages: list[dict[str, str]],
    *,
    parse_action: Callable[[str], MVPAgentAction] = parse_mvp_action,
) -> list[dict[str, Any]]:
    """Recover successful skill reads from full history for sticky context."""
    resources: dict[tuple[str, str], dict[str, Any]] = {}
    _scan_pinned_skill_range(messages, 2, None, resources, parse_action)
    return list(resources.values())


def _cached_pinned_skill_resources(
    runner: MVPRunnerProtocol,
    messages: list[dict[str, str]],
) -> list[dict[str, Any]]:
    cache = runner._pinned_skill_cache
    list_id = id(messages)
    msg_len = len(messages)
    if (
        cache.get("list_id") == list_id
        and isinstance(cache.get("scanned_len"), int)
        and cache["scanned_len"] <= msg_len
        and (
            cache["scanned_len"] <= 2
            or (
                cache.get("last_role") == messages[cache["scanned_len"] - 1].get("role")
                and cache.get("last_content") == messages[cache["scanned_len"] - 1].get("content")
            )
        )
    ):
        scanned = cache["scanned_len"]
        resources: dict[tuple[str, str], dict[str, Any]] = cache["resources"]
        pending: MVPReadSkillAction | None = cache["pending"]
    else:
        scanned = 2
        resources = {}
        pending = None
    if scanned < msg_len:
        pending = _scan_pinned_skill_range(
            messages, max(2, scanned), pending, resources, runner._parse_action
        )
    cache["list_id"] = list_id
    cache["scanned_len"] = msg_len
    cache["pending"] = pending
    cache["resources"] = resources
    if msg_len > 2:
        cache["last_role"] = messages[-1].get("role")
        cache["last_content"] = messages[-1].get("content")
    return list(resources.values())


def messages_for_model(
    runner: MVPRunnerProtocol,
    messages: list[dict[str, str]],
) -> list[dict[str, str]]:
    """Build a prompt with full recent turns and cached compacted older turns."""
    if len(messages) <= 2:
        return list(messages)
    prefix = messages[:2]
    history = messages[2:]
    assistant_indexes = [
        index for index, message in enumerate(history) if message.get("role") == "assistant"
    ]
    keep_from = 0
    if len(assistant_indexes) > runner.config.recent_full_turns:
        keep_from = assistant_indexes[-runner.config.recent_full_turns]
    cache = runner._compacted_message_cache
    list_id = id(messages)
    compacted_history: list[dict[str, str]] = []
    for index, message in enumerate(history):
        if index >= keep_from:
            compacted_history.append(message)
            continue
        role = message.get("role", "")
        content = message.get("content", "")
        if role == "assistant":
            key = (list_id, index, role, content)
            cached = cache.get(key)
            if cached is None:
                cached = {
                    "role": "assistant",
                    "content": runner._compact_assistant_payload(content),
                }
                cache[key] = cached
            compacted_history.append(cached)
        elif role == "user" and '"tool_result"' in content:
            key = (list_id, index, role, content)
            cached = cache.get(key)
            if cached is None:
                cached = {
                    "role": "user",
                    "content": runner._compact_tool_payload(content),
                }
                cache[key] = cached
            compacted_history.append(cached)
        else:
            compacted_history.append(message)
    sticky_payload: dict[str, Any] = {
        "claim_ledger": runner.claim_store.ledger.compact_summary(),
        "context_note": (
            "Older ordinary tool payloads may be compacted. Successfully read "
            "skill resources remain authoritative in pinned_skill_resources. "
            "The durable transcript and hypothesis_ledger.json remain complete. "
            "Use list_claims or read_file when other full detail is needed."
        ),
    }
    loop_state = runner._read_loop_state()
    if loop_state is not None:
        sticky_payload["loop_state"] = loop_state.model_dump(mode="json")
    if runner.guided_commissioning is not None:
        sticky_payload["guided_commissioning"] = runner.guided_commissioning_descriptor
    pinned_resources = _cached_pinned_skill_resources(runner, messages)
    if pinned_resources:
        sticky_payload["pinned_skill_resources"] = pinned_resources
    sticky = {
        "role": "user",
        "content": json.dumps(sticky_payload, sort_keys=True),
    }
    return prefix + compacted_history + [sticky]


def resume_messages(runner: MVPRunnerProtocol) -> tuple[list[dict[str, str]], int]:
    messages = runner._initial_messages()
    iterations = 0
    if not runner.transcript.exists():
        return messages, iterations
    for line in runner.transcript.read_text().splitlines():
        record = json.loads(line)
        if record["kind"] == "assistant":
            messages.append({"role": "assistant", "content": str(record["content"])})
            iterations += 1
        elif record["kind"] == "tool":
            messages.append({"role": "user", "content": str(record["content"])})
    return messages, iterations


def recover_interrupted_action(runner: MVPRunnerProtocol) -> None:
    """Close a durable assistant turn whose tool outcome was never recorded."""
    if runner.report_path.exists() or not runner.transcript.exists():
        return
    pending: dict[int, dict[str, Any]] = {}
    for line in runner.transcript.read_text().splitlines():
        record = json.loads(line)
        iteration = record.get("iteration")
        if not isinstance(iteration, int):
            continue
        if record.get("kind") == "assistant":
            pending[iteration] = record
        elif record.get("kind") == "tool":
            pending.pop(iteration, None)
    if not pending:
        return
    iteration = max(pending)
    assistant = pending[iteration]
    action_name = "unknown"
    with suppress(Exception):
        action_name = runner._parse_action(str(assistant.get("content", ""))).action.value
    runner._append(
        {
            "kind": "control",
            "iteration": iteration,
            "event": "interrupted_action_recovered",
            "action": action_name,
        }
    )
    tool_content = json.dumps(
        {
            "tool_result": {
                "ok": False,
                "error": (
                    "campaign process ended before this action's tool outcome "
                    "was durably recorded; its outcome is unknown. Any partial, "
                    "untracked artifacts are non-evidentiary. Inspect durable "
                    "state before retrying, and use the campaign's declared "
                    "retry policy for an interrupted capability execution."
                ),
                "interrupted_action": True,
                "action": action_name,
            }
        },
        sort_keys=True,
    )
    runner._append({"kind": "tool", "iteration": iteration, "content": tool_content})


def retryable_model_error(error: Exception) -> bool:
    if isinstance(error, IncompleteCompletion):
        return True
    if isinstance(error, httpx.TransportError):
        return True
    if isinstance(error, httpx.HTTPStatusError):
        status = error.response.status_code
        return status in {408, 409, 425, 429} or status >= 500
    return False


def complete_with_retry(
    runner: MVPRunnerProtocol,
    messages: list[dict[str, str]],
    *,
    iterations: int,
    elapsed_seconds: Callable[[], float],
) -> CompletionResult | None:
    """Retry transient provider failures without consuming a model turn."""
    prompt_messages = runner._messages_for_model(messages)
    retry_attempt = 0
    current_route = runner.route
    current_reason = runner.escalation_reason
    while True:
        try:
            result = runner.completion_client.complete(
                prompt_messages,
                route=current_route,
                escalation_reason=current_reason,
                max_tokens=None,
                temperature=0.2,
            )
            if not result.content.strip():
                raise IncompleteCompletion("provider returned no usable completion content")
            return result
        except Exception as error:
            if not runner._retryable_model_error(error):
                raise
            retry_attempt += 1
            remaining = runner.config.max_wall_seconds - elapsed_seconds()
            detail = str(error)
            if len(detail) > 500:
                detail = detail[:497] + "..."
            if retry_attempt > runner.config.max_model_retries:
                runner._append(
                    {
                        "kind": "control",
                        "iteration": iterations + 1,
                        "event": "model_completion_failed",
                        "failure_count": retry_attempt,
                        "error_type": type(error).__name__,
                        "error": detail,
                        "route": current_route.value,
                    }
                )
                raise ModelCompletionRetriesExhausted(
                    "model completion failed after "
                    f"{retry_attempt} consecutive attempts: "
                    f"{type(error).__name__}: {detail}"
                ) from error
            next_route = current_route
            next_reason = current_reason
            if retry_attempt >= runner.config.model_failover_after:
                next_route = (
                    ModelRoute.ESCALATION
                    if runner.route is ModelRoute.DEFAULT
                    else ModelRoute.DEFAULT
                )
                next_reason = (
                    "automatic recovery after "
                    f"{retry_attempt} consecutive completion failures on "
                    f"the {runner.route.value} route"
                    if next_route is ModelRoute.ESCALATION
                    else None
                )
            retry_delay = min(float(2 ** min(retry_attempt - 1, 5)), 30.0)
            retry_delay = max(0.0, min(retry_delay, remaining))
            runner._append(
                {
                    "kind": "control",
                    "iteration": iterations + 1,
                    "event": "model_completion_retry",
                    "attempt": retry_attempt,
                    "error_type": type(error).__name__,
                    "error": detail,
                    "retry_delay_seconds": retry_delay,
                    "route": current_route.value,
                    "next_route": next_route.value,
                    "failover": next_route is not current_route,
                }
            )
            if remaining <= 0:
                return None
            _mvp_time().sleep(retry_delay)
            current_route = next_route
            current_reason = next_reason
