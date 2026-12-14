"""Request counters and context hashes; never credentials or reasoning text.

Absent provider details stay unknown. Reported totals are not a billing estimate.
"""

from __future__ import annotations

import hashlib
import json
import os
import time
import uuid
from collections import Counter

TOKEN_FIELDS = ("input_tokens", "output_tokens", "cached_input_tokens", "reasoning_output_tokens")


def mapping(value):
    if isinstance(value, dict):
        return value
    if hasattr(value, "model_dump"):
        return value.model_dump(exclude_none=True)
    return vars(value) if hasattr(value, "__dict__") else {}


def number(value):
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def reported_usage(response):
    raw = mapping(getattr(response, "raw", None))
    native = mapping(raw.get("usage"))
    fallback = mapping(getattr(response, "token_usage", None))
    inp = number(native.get("prompt_tokens", native.get("input_tokens")))
    out = number(native.get("completion_tokens", native.get("output_tokens")))
    cached = number(native.get("prompt_cache_hit_tokens"))
    if cached is None:
        cached = number(mapping(native.get("prompt_tokens_details")).get("cached_tokens"))
    reasoning = number(mapping(native.get("completion_tokens_details")).get("reasoning_tokens"))
    return {
        "input_tokens": inp if inp is not None else number(fallback.get("input_tokens")),
        "output_tokens": out if out is not None else number(fallback.get("output_tokens")),
        "cached_input_tokens": cached,
        "uncached_input_tokens": number(native.get("prompt_cache_miss_tokens")),
        "reasoning_output_tokens": reasoning,
        "source": "provider" if native else "adapter" if fallback else "unavailable",
    }


def context_metadata(request):
    """Describe actual prepared messages without logging their contents."""
    messages = []
    for message in request.get("messages", []):
        encoded = json.dumps(message, sort_keys=True, ensure_ascii=False, default=str).encode()
        messages.append(
            dict(
                role=message.get("role"),
                bytes=len(encoded),
                sha256=hashlib.sha256(encoded).hexdigest(),
                reasoning_bytes=len(str(message.get("reasoning_content") or "").encode()),
            )
        )
    tools = json.dumps(request.get("tools", []), sort_keys=True, default=str).encode()
    output_limits = {
        key: number(request[key])
        for key in ("max_tokens", "max_completion_tokens", "max_output_tokens")
        if number(request.get(key)) is not None
    }
    return dict(
        messages=messages,
        tool_schema_bytes=len(tools),
        output_budget=dict(
            source="request" if output_limits else "provider_default", limits=output_limits
        ),
    )


def request_accounting(path):
    """Prefer request receipts over step totals; interrupted requests remain visible."""
    requests, legacy = {}, []
    if not path.exists():
        return None
    with path.open(errors="replace") as stream:
        for line in stream:
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if not isinstance(event, dict):
                continue
            if event.get("type") == "provider_request" and event.get("request_id"):
                key = event["request_id"]
                if event.get("status") != "started" or key not in requests:
                    # Context metadata can dwarf the counters on long research runs.
                    requests[key] = {
                        "status": event.get("status", "unknown"),
                        "usage": event.get("usage"),
                    }
            elif event.get("type") == "usage":
                legacy.append(event)
    if not requests:
        if not legacy:
            return None
        return {key: sum(number(e.get(key)) or 0 for e in legacy) for key in TOKEN_FIELDS} | {
            "accounting": "legacy_steps",
            "cache_usage_complete": all(
                number(e.get("cached_input_tokens")) is not None for e in legacy
            ),
            "reasoning_usage_complete": all(
                number(e.get("reasoning_output_tokens")) is not None for e in legacy
            ),
        }
    totals = Counter({key: 0 for key in TOKEN_FIELDS})
    missing = cached_missing = reasoning_missing = 0
    states = Counter()
    for event in requests.values():
        states[event.get("status", "unknown")] += 1
        usage = event.get("usage") or {}
        missing += any(number(usage.get(k)) is None for k in ("input_tokens", "output_tokens"))
        cached_missing += number(usage.get("cached_input_tokens")) is None
        reasoning_missing += number(usage.get("reasoning_output_tokens")) is None
        for key in TOKEN_FIELDS:
            totals[key] += number(usage.get(key)) or 0
    return dict(totals) | dict(
        accounting="provider_requests",
        requests=len(requests),
        reported_requests=len(requests) - missing,
        requests_without_usage=missing,
        request_states=dict(states),
        cache_usage_complete=cached_missing == 0,
        reasoning_usage_complete=reasoning_missing == 0,
    )


def invocation_accounting(
    state,
    directory,
    *,
    role,
    thread_id,
    usage,
    backend,
    returncode,
    effective_returncode=None,
    interruption_reason=None,
    scope=None,
):
    """Persist counter coverage without treating interrupted native calls as free."""
    missing = state.setdefault("usage_unreported_threads", {})
    if thread_id:
        if usage:
            missing.pop(thread_id, None)  # A later resumed counter covers earlier interruptions.
        else:
            missing[thread_id] = role
    elif not usage:
        state["usage_unidentified_calls"] = state.get("usage_unidentified_calls", 0) + 1
    receipt = dict(
        backend=backend,
        role=role,
        thread_id=thread_id,
        returncode=returncode,
        effective_returncode=(
            effective_returncode if effective_returncode is not None else returncode
        ),
        interruption_reason=interruption_reason,
        reported_at=time.time(),
        usage=usage,
        scope=(
            scope
            if scope is not None
            else "cumulative_thread"
            if backend in {"codex", "codex-glm", "agy"}
            else "provider_requests"
        ),
        missing_usage=not bool(usage),
    )
    path = directory / "usage.json"
    temporary = path.with_name(".usage." + uuid.uuid4().hex)
    temporary.write_text(json.dumps(receipt, allow_nan=False) + "\n")
    os.replace(temporary, path)


def _is_zero_usage(usage):
    return (usage.get("input_tokens") or 0) == 0 and (usage.get("output_tokens") or 0) == 0


def _normalize_agy_usage(raw):
    if not isinstance(raw, dict):
        return None
    raw_in = number(raw.get("input_tokens"))
    if raw_in is None:
        raw_in = number(raw.get("inputTokens"))
    cache_read = number(raw.get("cache_read_tokens"))
    if cache_read is None:
        cache_read = number(raw.get("cachedReadTokens"))
    if cache_read is None:
        cache_read = number(raw.get("cached_read_tokens"))
    out = number(raw.get("output_tokens"))
    if out is None:
        out = number(raw.get("outputTokens"))
    thinking = number(raw.get("thinking_tokens"))
    if thinking is None:
        thinking = number(raw.get("thoughtTokens"))
    if raw_in is None and cache_read is None and out is None:
        return None
    normalized = {
        "input_tokens": (raw_in or 0) + (cache_read or 0),
        "output_tokens": out or 0,
    }
    if cache_read is not None:
        normalized["cached_input_tokens"] = cache_read
        if raw_in is not None:
            normalized["uncached_input_tokens"] = raw_in
    if thinking is not None:
        normalized["reasoning_output_tokens"] = thinking
    return normalized


def _sum_normalized_usages(items):
    if not items:
        return None
    total = {
        "input_tokens": sum(int(item.get("input_tokens") or 0) for item in items),
        "output_tokens": sum(int(item.get("output_tokens") or 0) for item in items),
    }
    for key in ("cached_input_tokens", "uncached_input_tokens", "reasoning_output_tokens"):
        if all(
            isinstance(item.get(key), int) and not isinstance(item.get(key), bool)
            for item in items
        ):
            total[key] = sum(item[key] for item in items)
    return total


def merge_agy_step_usage(prior, step_usage):
    """Combine a prior cumulative AGY conversation counter with new interrupted-turn steps."""
    if not isinstance(prior, dict):
        return dict(step_usage)
    return _sum_normalized_usages([prior, step_usage])


def agy_stream_accounting_ex(path):
    """Stream-parse AGY stream-json or ACP JSON-RPC conversation_id, result/step usage, and mode."""
    if not path.exists():
        return None, None, None, False
    conversation_id = None
    result_usage = None
    indexed_steps = {}
    unindexed_steps = []
    acp_last_turn_usage = None
    is_acp = False
    with path.open(errors="replace") as stream:
        for line in stream:
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if not isinstance(event, dict) or event.get("parent_tool_use_id"):
                continue
            method = event.get("method")
            if event.get("jsonrpc") == "2.0" or method in {
                "session/update",
                "session/prompt_result",
            }:
                is_acp = True
                raw_params = event.get("params")
                params = raw_params if isinstance(raw_params, dict) else {}
                sid = params.get("sessionId")
                if isinstance(sid, str) and sid:
                    conversation_id = sid
                if method == "session/update":
                    raw_upd = params.get("update")
                    upd = raw_upd if isinstance(raw_upd, dict) else {}
                    if upd.get("sessionUpdate") == "usage_update":
                        raw_meta = upd.get("_meta")
                        meta = raw_meta if isinstance(raw_meta, dict) else {}
                        raw_agy_meta = meta.get("antigravity")
                        agy_meta = raw_agy_meta if isinstance(raw_agy_meta, dict) else {}
                        norm = _normalize_agy_usage(agy_meta.get("turnUsage"))
                        if norm is not None:
                            acp_last_turn_usage = norm
                elif method == "session/prompt_result":
                    norm = _normalize_agy_usage(params.get("usage"))
                    if norm is not None and (result_usage is None or not _is_zero_usage(norm)):
                        result_usage = norm
                continue
            evt = event.get("event")
            payload = event.get(evt) if isinstance(evt, str) else None
            if not isinstance(payload, dict) and evt == "step_update":
                payload = event.get("payload")
            cid = event.get("conversation_id")
            if isinstance(payload, dict):
                cid = payload.get("conversation_id") or cid
            if isinstance(cid, str) and cid:
                conversation_id = cid
            if evt == "step_update" and isinstance(payload, dict):
                norm = _normalize_agy_usage(payload.get("usage"))
                if norm is not None:
                    step_index = payload.get("step_index")
                    if step_index is not None:
                        indexed_steps[step_index] = norm
                    else:
                        unindexed_steps.append(norm)
            elif evt == "result" and isinstance(payload, dict):
                norm = _normalize_agy_usage(payload.get("usage"))
                if norm is not None and (result_usage is None or not _is_zero_usage(norm)):
                    result_usage = norm
    step_usage = (
        acp_last_turn_usage
        if is_acp
        else _sum_normalized_usages([*indexed_steps.values(), *unindexed_steps])
    )
    return conversation_id, result_usage, step_usage, is_acp


def agy_stream_accounting(path):
    """Stream-parse AGY conversation_id, result.usage, and deduplicated step usage."""
    cid, result_usage, step_usage, _ = agy_stream_accounting_ex(path)
    return cid, result_usage, step_usage


def _normalize_grok_usage(raw):
    if not isinstance(raw, dict):
        return None
    raw_in = number(raw.get("input_tokens"))
    out = number(raw.get("output_tokens"))
    cached = number(raw.get("cache_read_input_tokens"))
    writes = number(raw.get("cache_creation_input_tokens"))
    if raw_in is None and cached is None and writes is None and out is None:
        return None
    normalized = {
        "input_tokens": (raw_in or 0) + (cached or 0) + (writes or 0),
        "output_tokens": out or 0,
    }
    if cached is not None:
        normalized["cached_input_tokens"] = cached
        if raw_in is not None:
            normalized["uncached_input_tokens"] = raw_in + (writes or 0)
    return normalized


def grok_stream_accounting(path):
    """Stream-parse Grok session_id and deduplicated turn token usage."""
    if not path.exists():
        return None, None
    session_id = None
    messages = {}
    result_usage = None
    with path.open(errors="replace") as stream:
        for index, line in enumerate(stream):
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if not isinstance(event, dict) or event.get("parent_tool_use_id"):
                continue
            sid = event.get("session_id")
            if isinstance(sid, str) and sid:
                session_id = sid
            if event.get("type") == "assistant" and isinstance(event.get("message"), dict):
                message = event["message"]
                norm = _normalize_grok_usage(message.get("usage"))
                if norm is not None:
                    messages[message.get("id", index)] = norm
            elif event.get("type") == "result":
                norm = _normalize_grok_usage(event.get("usage"))
                if norm is not None and (result_usage is None or not _is_zero_usage(norm)):
                    result_usage = norm
    usage = _sum_normalized_usages(list(messages.values())) or result_usage
    return session_id, usage
