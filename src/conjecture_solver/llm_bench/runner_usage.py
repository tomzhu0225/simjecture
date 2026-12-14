"""Provider receipt accounting and availability diagnostics for benchmark trials."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from conjecture_solver.provider_usage import request_accounting


def read_events(path: Path) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    if not path.exists():
        return result
    for line in path.read_text(errors="replace").splitlines():
        try:
            value = json.loads(line)
        except ValueError:
            continue
        if isinstance(value, dict):
            result.append(value)
    return result


def native_usage(backend: str, turns: list[Path]) -> tuple[dict[str, int | None], str | None]:
    """Use provider receipts; retain known partial counters without pricing them."""
    fields = (
        "input_tokens",
        "output_tokens",
        "cached_input_tokens",
        "cache_write_input_tokens",
        "reasoning_output_tokens",
    )
    total: dict[str, int | None] = {key: None for key in fields}
    cursor: str | None = None
    maximum: int | None = None
    complete, delegation = True, False
    counts: list[dict[str, Any]] = []
    agy_latest: dict[str, Any] | None = None
    for directory in turns:
        events = read_events(directory / "events.jsonl")
        if backend in {"codex", "codex-glm"}:
            for event in events:
                if event.get("type") == "thread.started":
                    cursor = event.get("thread_id")
                if event.get("type") == "turn.completed" and event.get("usage"):
                    counts.append(event["usage"])
                kind = event.get("item", {}).get("type", "")
                delegation |= "collab" in kind or "agent_tool" in kind
            complete &= any(e.get("type") == "turn.completed" for e in events)
        elif backend == "builtin":
            account = request_accounting(directory / "events.jsonl")
            if account:
                counts.append(dict(account))
                complete &= account.get("requests_without_usage") == 0
                if not account.get("cache_usage_complete"):
                    counts[-1]["cached_input_tokens"] = None
                if not account.get("reasoning_usage_complete"):
                    counts[-1]["reasoning_output_tokens"] = None
            else:
                complete = False
            sizes = [
                e.get("usage", {}).get("input_tokens")
                for e in events
                if e.get("type") == "provider_request" and isinstance(e.get("usage"), dict)
            ]
            int_sizes = [value for value in sizes if isinstance(value, int)]
            if int_sizes:
                maximum = max([maximum or 0, *int_sizes])
        elif backend == "grok":
            messages: dict[Any, dict[str, Any]] = {}
            for index, event in enumerate(events):
                cursor = event.get("session_id") or cursor
                message = event.get("message", {})
                usage = message.get("usage") if isinstance(message, dict) else None
                if event.get("type") == "assistant" and isinstance(usage, dict):
                    messages[message.get("id", index)] = usage
            for usage in messages.values():
                cached, writes = (
                    usage.get("cache_read_input_tokens"),
                    usage.get("cache_creation_input_tokens"),
                )
                inputs = usage.get("input_tokens")
                combined = (
                    inputs + cached + writes
                    if isinstance(inputs, int)
                    and isinstance(cached, int)
                    and isinstance(writes, int)
                    else None
                )
                counts.append(
                    {
                        "input_tokens": combined,
                        "output_tokens": usage.get("output_tokens"),
                        "cached_input_tokens": cached,
                        "cache_write_input_tokens": writes,
                        "reasoning_output_tokens": None,
                    }
                )
                if combined is not None:
                    maximum = max(maximum or 0, combined)
            complete &= any(e.get("type") == "result" for e in events)
            # A resumed transcript can replay messages; do not assert complete accounting.
            complete &= len(turns) == 1
        elif backend == "agy":
            for event in events:
                if event.get("event") == "result":
                    result = event.get("result", {})
                    cursor = result.get("conversation_id") or cursor
                    if isinstance(result.get("usage"), dict):
                        usage = result["usage"]
                        # A quota-error result can reset every counter to zero.
                        # Keep the preceding cumulative receipt, not that reset.
                        if agy_latest is None or any(
                            isinstance(usage.get(k), int) and usage[k] > 0
                            for k in ("input_tokens", "output_tokens", "cache_read_tokens")
                        ):
                            agy_latest = usage
            # AGY uses cumulative conversation totals. Cache semantics are undocumented.
            complete = False
    if (
        backend in {"codex", "codex-glm"}
        and isinstance(cursor, str)
        and re.fullmatch(r"[A-Za-z0-9._-]{1,128}", cursor)
        and ".." not in cursor
    ):
        logs = list((Path.home() / ".codex/sessions").glob("**/*" + cursor + "*.jsonl"))
        rolling: list[dict[str, Any]] = []
        session_sizes: list[int] = []
        for log in logs:
            for event in read_events(log):
                info = event.get("payload", {}).get("info")
                if isinstance(info, dict):
                    if isinstance(info.get("total_token_usage"), dict):
                        rolling.append(info["total_token_usage"])
                    last = info.get("last_token_usage") or {}
                    if isinstance(last.get("input_tokens"), int):
                        session_sizes.append(last["input_tokens"])
        if rolling:
            counts = [rolling[-1]]
        elif len(turns) > 1:
            counts = counts[-1:]  # Native turn totals are cumulative for this thread.
            complete = False
        if session_sizes:
            maximum = max(session_sizes)
    if counts:
        for key in fields:
            if all(isinstance(value.get(key), int) and value[key] >= 0 for value in counts):
                total[key] = sum(int(value[key]) for value in counts)
    if agy_latest:
        total.update(
            output_tokens=agy_latest.get("output_tokens"),
            cached_input_tokens=agy_latest.get("cache_read_tokens"),
            reasoning_output_tokens=agy_latest.get("thinking_tokens"),
        )
    return total | {
        "requests_without_usage": 0 if complete and not delegation else 1,
        "max_request_input_tokens": maximum,
    }, cursor


def availability_error(directory: Path) -> str | None:
    """Inspect provider error channels, never an assistant's research prose."""
    messages: list[str] = []
    for event in read_events(directory / "events.jsonl"):
        if event.get("type") in {"error", "turn.failed", "provider_error"}:
            error = event.get("error", event.get("message", ""))
            messages.append(json.dumps(error, ensure_ascii=False))
    stderr = directory / "stderr.log"
    if stderr.exists():
        for line in stderr.read_text(errors="replace").splitlines():
            if line.startswith("AGY_ERROR:"):
                try:
                    error = json.loads(line.partition(":")[2])
                except ValueError:
                    continue
                if isinstance(error, dict):
                    if (
                        error.get("status") == "RESOURCE_EXHAUSTED"
                        or error.get("error_code") == 429
                    ) and re.search(
                        r"quota.*(?:reached|exhausted|exceeded)|insufficient.balance|usage.limit",
                        json.dumps(error),
                        re.I,
                    ):
                        return "Provider quota exhausted"
                    messages.append(json.dumps(error, ensure_ascii=False))
            elif not line.lstrip().startswith(("{", "[")):
                # Native authentication failures may precede JSON streaming.
                messages.append(line)
    diagnostic = "\n".join(messages)
    if re.search(r"套餐已到期|coding.plan.*expired|subscription.*expired", diagnostic, re.I):
        return "Coding subscription expired"
    if re.search(
        r"not authenticated|invalid.api.key|authentication.required|unauthorized",
        diagnostic,
        re.I,
    ):
        return "Provider authentication unavailable"
    if re.search(r"insufficient.balance|quota.exhausted|usage.limit", diagnostic, re.I):
        return "Provider quota exhausted"
    if re.search(r"not.supported.when|model.*not.available|model.*not.found", diagnostic, re.I):
        return "Provider model unavailable"
    return None


def inference_observed(turns: list[Path], usage: dict[str, Any]) -> bool:
    """Zero-receipt setup failures are separate from interrupted paid work."""
    if any((usage.get(k) or 0) > 0 for k in ("input_tokens", "output_tokens")):
        return True
    for directory in turns:
        for event in read_events(directory / "events.jsonl"):
            item = event.get("item")
            if (
                event.get("type") == "item.completed"
                and isinstance(item, dict)
                and item.get("type")
                in {
                    "agent_message",
                    "reasoning",
                    "command_execution",
                    "web_search",
                }
            ):
                return True
            message = event.get("message")
            if (
                event.get("type") == "assistant"
                and isinstance(message, dict)
                and message.get("content")
            ):
                return True
            result = event.get("result")
            if not isinstance(result, dict):
                continue
            receipt = result.get("usage")
            if isinstance(receipt, dict) and any(
                isinstance(receipt.get(k), int) and receipt[k] > 0
                for k in ("input_tokens", "output_tokens", "thinking_tokens")
            ):
                return True
    return False
