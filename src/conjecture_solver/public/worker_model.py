"""Budget-enforced OpenAI-compatible model wrapper for hosted public workers."""

from __future__ import annotations

import contextlib
import json
import math
import random
import re
import time
from collections.abc import Callable
from typing import Any

from .store import LimitReached, RateLimited

_FINAL_ANSWER_KEY_RE = re.compile(r'"answer"\s*:\s*"')
_SIMPLE_ESCAPES = {
    '"': '"',
    "\\": "\\",
    "/": "/",
    "b": "\b",
    "f": "\f",
    "n": "\n",
    "r": "\r",
    "t": "\t",
}


def _resolve_request_timeout(config: dict[str, Any]) -> float:
    raw = config.get("request_timeout_seconds", 600)
    if (
        isinstance(raw, (int, float))
        and not isinstance(raw, bool)
        and math.isfinite(raw)
        and raw > 0
    ):
        return float(raw)
    return 600.0


def _resolve_max_attempts(config: dict[str, Any]) -> int:
    raw = config.get("max_attempts", 5)
    if isinstance(raw, int) and not isinstance(raw, bool) and raw >= 1:
        return raw
    return 5


def _retry_backoff_seconds(attempt: int) -> float:
    from .. import provider_retry

    if provider_retry.retry_delay(attempt + 1) <= 0:
        return 0.0
    scale = provider_retry._retry_backoff_scale()
    return (min(8.0, 0.5 * (2**attempt)) + random.uniform(0.0, 0.25)) * scale


def _extract_final_answer_preview(raw_arguments: str) -> str:
    """Decode partial JSON string text for final_answer(answer=...) while streaming."""
    match = _FINAL_ANSWER_KEY_RE.search(raw_arguments)
    if not match:
        return ""
    out: list[str] = []
    idx = match.end()
    length = len(raw_arguments)
    while idx < length:
        ch = raw_arguments[idx]
        if ch == '"':
            break
        if ch != "\\":
            out.append(ch)
            idx += 1
            continue
        if idx + 1 >= length:
            break
        nxt = raw_arguments[idx + 1]
        if nxt in _SIMPLE_ESCAPES:
            out.append(_SIMPLE_ESCAPES[nxt])
            idx += 2
        elif nxt == "u":
            if idx + 6 > length:
                break
            hex_part = raw_arguments[idx + 2 : idx + 6]
            try:
                out.append(chr(int(hex_part, 16)))
            except ValueError:
                break
            idx += 6
        else:
            out.append(nxt)
            idx += 2
    return "".join(out)


def _error_mentions_stream_options(error: BaseException) -> bool:
    text = str(error).lower()
    body = getattr(error, "body", None)
    if body is not None:
        with contextlib.suppress(TypeError, ValueError):
            text += " " + json.dumps(body).lower()
    return "stream_options" in text or "include_usage" in text


def _assemble_stream_completion(
    stream: Any,
    *,
    model_id: str,
    check_running: Callable[[], None],
    on_text: Callable[[str, bool], None],
) -> Any:
    """Consume an OpenAI SSE stream (or pass through a non-streaming response)."""
    from openai.types.chat import ChatCompletion, ChatCompletionMessage
    from openai.types.chat.chat_completion import Choice
    from openai.types.chat.chat_completion_message_tool_call import (
        ChatCompletionMessageToolCall,
        Function,
    )

    if hasattr(stream, "choices"):
        return stream
    response = getattr(stream, "response", None)
    if response is not None:
        content_type = (response.headers.get("content-type") or "").lower()
        if "text/event-stream" not in content_type:
            try:
                body = response.read()
            finally:
                close = getattr(stream, "close", None)
                if callable(close):
                    with contextlib.suppress(Exception):
                        close()
            try:
                from openai._models import construct_type

                return construct_type(type_=ChatCompletion, value=json.loads(body))
            except ImportError:
                return ChatCompletion.model_validate_json(body)

    completion_id = ""
    completion_model = model_id
    created = int(time.time())
    role = "assistant"
    content_parts: list[str] = []
    reasoning_parts: list[str] = []
    finish_reason: str | None = None
    usage: Any = None
    tool_calls_acc: dict[int, dict[str, Any]] = {}
    last_check = time.monotonic()

    try:
        for chunk in stream:
            now = time.monotonic()
            if now - last_check >= 0.25:
                check_running()
                last_check = now
            if getattr(chunk, "id", None):
                completion_id = chunk.id
            if getattr(chunk, "model", None):
                completion_model = chunk.model
            if getattr(chunk, "created", None):
                created = chunk.created
            if getattr(chunk, "usage", None) is not None:
                usage = chunk.usage
            choices = getattr(chunk, "choices", None)
            if not choices:
                continue
            choice = choices[0]
            if getattr(choice, "finish_reason", None) is not None:
                finish_reason = choice.finish_reason
            delta = getattr(choice, "delta", None)
            if delta is None:
                continue
            if getattr(delta, "role", None):
                role = delta.role
            delta_content = getattr(delta, "content", None)
            if delta_content:
                content_parts.append(delta_content)
                on_text("".join(content_parts), False)
            delta_reasoning = getattr(delta, "reasoning_content", None)
            if delta_reasoning:
                reasoning_parts.append(delta_reasoning)
            delta_tool_calls = getattr(delta, "tool_calls", None)
            if delta_tool_calls:
                for tc in delta_tool_calls:
                    idx = getattr(tc, "index", 0) or 0
                    entry = tool_calls_acc.setdefault(
                        idx, {"id": "", "type": "function", "name": "", "arguments": []}
                    )
                    if getattr(tc, "id", None):
                        entry["id"] = tc.id
                    if getattr(tc, "type", None):
                        entry["type"] = tc.type
                    fn = getattr(tc, "function", None)
                    if fn is not None:
                        if getattr(fn, "name", None):
                            entry["name"] += fn.name
                        if getattr(fn, "arguments", None):
                            entry["arguments"].append(fn.arguments)
                if not content_parts and len(tool_calls_acc) == 1:
                    only_tc = next(iter(tool_calls_acc.values()))
                    if only_tc["name"] == "final_answer" and only_tc["arguments"]:
                        preview = _extract_final_answer_preview("".join(only_tc["arguments"]))
                        if preview:
                            on_text(preview, False)
    finally:
        close = getattr(stream, "close", None)
        if callable(close):
            with contextlib.suppress(Exception):
                close()

    if content_parts:
        on_text("".join(content_parts), True)
    elif len(tool_calls_acc) == 1:
        only_tc = next(iter(tool_calls_acc.values()))
        if only_tc["name"] == "final_answer" and only_tc["arguments"]:
            preview = _extract_final_answer_preview("".join(only_tc["arguments"]))
            if preview:
                on_text(preview, True)

    assembled_calls = [
        ChatCompletionMessageToolCall(
            id=entry["id"] or f"call_{idx}",
            type=entry["type"] or "function",
            function=Function(name=entry["name"], arguments="".join(entry["arguments"])),
        )
        for idx, entry in sorted(tool_calls_acc.items())
    ] or None
    content: str | None = (
        "".join(content_parts) if content_parts else (None if assembled_calls else "")
    )
    msg_fields: dict[str, Any] = {
        "role": role,
        "content": content,
        "tool_calls": assembled_calls,
    }
    if reasoning_parts:
        msg_fields["reasoning_content"] = "".join(reasoning_parts)
    message = ChatCompletionMessage.model_construct(**msg_fields)
    choice_obj = Choice.model_construct(index=0, finish_reason=finish_reason, message=message)
    return ChatCompletion.model_construct(
        id=completion_id,
        object="chat.completion",
        created=created,
        model=completion_model,
        choices=[choice_obj],
        usage=usage,
    )


def budget_model(
    store: Any,
    job: str,
    config: dict[str, Any],
    role: str,
    *,
    on_preview: Callable[[str], None] | None = None,
) -> Any:
    import httpx
    from openai import APIConnectionError, APIStatusError
    from smolagents import OpenAIServerModel
    from smolagents.models import (
        ChatMessage,
        ChatMessageToolCall,
        ChatMessageToolCallFunction,
        TokenUsage,
    )

    from ..workspace_protocol import native_messages
    from . import worker as worker_facade
    from .provider_config import resolve_worker_model_configs

    job_row = store.job(job) or {}
    resolved_configs = resolve_worker_model_configs(
        config,
        selected_model=job_row.get("agent_model"),
        reasoning_effort=job_row.get("reasoning_effort"),
        role=role,
    )
    active_cfg = resolved_configs[0]
    fallback_queue = list(resolved_configs[1:])

    req_timeout = _resolve_request_timeout(active_cfg)
    max_attempts = _resolve_max_attempts(active_cfg)
    raw_preview_interval = active_cfg.get("preview_interval_seconds", 0.2)
    preview_interval = (
        float(raw_preview_interval)
        if isinstance(raw_preview_interval, (int, float))
        and not isinstance(raw_preview_interval, bool)
        and raw_preview_interval >= 0
        else 0.2
    )
    emit_store_preview = role != "reviewer"

    class BudgetModel(OpenAIServerModel):
        on_preview: Callable[[str], None] | None
        _streaming_supported: bool
        _stream_options_supported: bool
        _last_context_bytes: int | None
        _active_config: dict[str, Any]
        _fallback_configs: list[dict[str, Any]]

        def __init__(
            self,
            *args: Any,
            preview_callback: Callable[[str], None] | None = None,
            **kwargs: Any,
        ) -> None:
            super().__init__(*args, **kwargs)
            self.on_preview = preview_callback
            self._active_config = dict(active_cfg)
            self._fallback_configs = list(fallback_queue)
            self._streaming_supported = bool(self._active_config.get("stream", True))
            self._stream_options_supported = True
            self._last_context_bytes = None

        def _switch_to_fallback(self) -> bool:
            if not self._fallback_configs:
                return False
            from openai import OpenAI

            previous_model = self._active_config.get("display_model") or self.model_id
            old_client = getattr(self, "client", None)
            next_cfg = self._fallback_configs.pop(0)
            self._active_config = dict(next_cfg)
            self.model_id = next_cfg["model"]
            self.client = OpenAI(
                api_key=next_cfg["api_key"],
                base_url=next_cfg["base_url"],
                max_retries=0,
                timeout=req_timeout,
            )
            close_old = getattr(old_client, "close", None)
            if callable(close_old):
                with contextlib.suppress(Exception):
                    close_old()
            self._streaming_supported = bool(next_cfg.get("stream", True))
            self._stream_options_supported = True
            store.event(
                job,
                "provider_fallback",
                {
                    "role": role,
                    "from_model": previous_model,
                    "to_model": next_cfg.get("display_model") or next_cfg["model"],
                    "message": "Primary model unavailable; switched to backup model",
                },
            )
            return True

        def _prepare_completion_kwargs(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
            original = kwargs.get("messages")
            kwargs["messages"] = [{"role": "user", "content": ""}]
            request = super()._prepare_completion_kwargs(*args, **kwargs)
            request["messages"] = native_messages(original)
            request.pop("stop", None)
            extra = self._active_config.get(
                role + "_request_parameters", self._active_config.get("request_parameters", {})
            )
            if extra:
                request["extra_body"] = dict(request.get("extra_body", {})) | extra
            encoded_bytes = len(json.dumps(request).encode())
            default_limit = (
                int(config.get("privileged_max_context_bytes", 4_000_000))
                if store.job(job).get("privileged")
                else int(config.get("max_context_bytes", 2_000_000))
            )
            if encoded_bytes > default_limit:
                raise LimitReached("Request context limit reached.")
            self._last_context_bytes = encoded_bytes
            return request

        def _invoke_provider(
            self,
            client: Any,
            parameters: dict[str, Any],
            on_text: Callable[[str, bool], None],
        ) -> Any:
            def check_active() -> None:
                worker_facade.check_running(store, job)

            if not self._streaming_supported:
                return client.chat.completions.create(**parameters)
            stream_params = dict(parameters, stream=True)
            if self._stream_options_supported:
                stream_params["stream_options"] = {"include_usage": True}
            try:
                stream = client.chat.completions.create(**stream_params)
            except (APIStatusError, TypeError) as err:
                if isinstance(err, APIStatusError) and err.status_code not in (400, 422):
                    raise
                if self._stream_options_supported and _error_mentions_stream_options(err):
                    self._stream_options_supported = False
                    stream_params.pop("stream_options", None)
                    try:
                        stream = client.chat.completions.create(**stream_params)
                    except (APIStatusError, TypeError) as err2:
                        if isinstance(err2, APIStatusError) and err2.status_code not in (400, 422):
                            raise
                        raw = client.chat.completions.create(**parameters)
                        self._streaming_supported = False
                        return raw
                else:
                    raw = client.chat.completions.create(**parameters)
                    self._streaming_supported = False
                    return raw
            return _assemble_stream_completion(
                stream,
                model_id=self.model_id or "",
                check_running=check_active,
                on_text=on_text,
            )

        def generate(self, messages: Any, *args: Any, **kwargs: Any) -> Any:
            worker_facade.check_running(store, job)
            self._last_context_bytes = None
            parameters = self._prepare_completion_kwargs(
                messages=messages,
                model=self.model_id,
                custom_role_conversions=self.custom_role_conversions,
                convert_images_to_image_urls=True,
                **kwargs,
            )
            context_bytes = (
                self._last_context_bytes
                if self._last_context_bytes is not None
                else len(json.dumps(parameters).encode())
            )
            # Validate before reserving: rejected local contexts never reach the provider.
            attempt = 0
            while True:
                worker_facade.check_running(store, job)
                try:
                    request = store.reserve_request(
                        job,
                        role,
                        daily=config.get("daily_requests", 50),
                        rpm=config.get("requests_per_minute", 20),
                        per_job=config.get("requests_per_job", 64),
                        token_limit=config.get("tokens_per_job", 2_000_000),
                        context_bytes=context_bytes,
                    )
                except RateLimited as error:
                    store.event(
                        job,
                        "provider_wait",
                        {
                            "message": "Waiting for shared model capacity",
                            "seconds": round(float(error.delay), 2),
                        },
                    )
                    wake = time.time() + error.delay
                    while time.time() < wake:
                        worker_facade.check_running(store, job)
                        time.sleep(min(0.25, max(0, wake - time.time())))
                    continue
                store.event(job, "thinking", {"role": role, "model": self.model_id})
                last_preview_at = 0.0
                last_preview_text = ""

                def flush_preview(text: str, force: bool) -> None:
                    nonlocal last_preview_at, last_preview_text
                    if not text or text == last_preview_text:
                        return
                    now = time.monotonic()
                    if (
                        not force
                        and last_preview_at > 0.0
                        and (now - last_preview_at) < preview_interval
                    ):
                        return
                    last_preview_at = now
                    last_preview_text = text
                    if emit_store_preview:
                        store.event(job, "preview", {"text": text})
                    if self.on_preview is not None:
                        self.on_preview(text)

                try:
                    job_state = store.job(job)
                    deadline = job_state["deadline"] if job_state else None
                    remaining = (deadline - time.time()) if deadline is not None else req_timeout
                    request_timeout = max(0.1, min(req_timeout, remaining))
                    with_options = getattr(self.client, "with_options", None)
                    client = (
                        with_options(timeout=request_timeout)
                        if callable(with_options)
                        else self.client
                    )
                    raw = self._invoke_provider(client, parameters, flush_preview)
                    choices = getattr(raw, "choices", None)
                    if not choices or getattr(choices[0], "message", None) is None:
                        raise ValueError("Model returned an empty completion")
                    break
                except BaseException as error:
                    store.finish_request(
                        request, status="failed", http_status=getattr(error, "status_code", None)
                    )
                    if isinstance(error, LimitReached) or not isinstance(error, Exception):
                        raise
                    if last_preview_text and emit_store_preview:
                        store.event(job, "preview", {"text": ""})
                    code = getattr(error, "status_code", None)
                    body = getattr(error, "body", None)
                    category = body.get("error", body) if isinstance(body, dict) else {}
                    exhausted = isinstance(category, dict) and category.get("code") in {
                        "insufficient_quota",
                        "quota_exceeded",
                        "insufficient_balance",
                    }
                    retryable = isinstance(
                        error,
                        (
                            APIConnectionError,
                            httpx.TimeoutException,
                            httpx.TransportError,
                            TimeoutError,
                        ),
                    ) or (
                        isinstance(error, APIStatusError)
                        and isinstance(code, int)
                        and (code in (408, 409, 429) or code >= 500)
                        and not exhausted
                    )
                    can_retry = bool(
                        retryable
                        and config.get("retry_transient", True)
                        and attempt + 1 < max_attempts
                    )
                    # Error strings can contain credentials; expose only host-authored metadata.
                    store.event(
                        job,
                        "provider_error",
                        {
                            "message": "Model request failed; reconnecting"
                            if can_retry
                            else "Model request failed",
                            "http_status": code,
                            "retryable": can_retry,
                        },
                    )
                    if not can_retry:
                        if self._switch_to_fallback():
                            parameters = self._prepare_completion_kwargs(
                                messages=messages,
                                model=self.model_id,
                                custom_role_conversions=self.custom_role_conversions,
                                convert_images_to_image_urls=True,
                                **kwargs,
                            )
                            context_bytes = (
                                self._last_context_bytes
                                if self._last_context_bytes is not None
                                else len(json.dumps(parameters).encode())
                            )
                            attempt = 0
                            continue
                        raise
                    delay = _retry_backoff_seconds(attempt)
                    attempt += 1
                    wake = time.time() + delay
                    while time.time() < wake:
                        worker_facade.check_running(store, job)
                        time.sleep(min(0.25, max(0, wake - time.time())))
            reported = getattr(raw, "usage", None)
            usage = (
                TokenUsage(
                    input_tokens=int(getattr(reported, "prompt_tokens", None) or 0),
                    output_tokens=int(getattr(reported, "completion_tokens", None) or 0),
                )
                if reported
                else None
            )
            message = raw.choices[0].message
            result = ChatMessage(
                role=message.role,
                content=message.content,
                tool_calls=message.tool_calls,
                raw=raw,
                token_usage=usage,
            )
            if (
                store.job(job)["mode"] == "interactive"
                and role == "researcher"
                and raw.choices[0].finish_reason == "stop"
                and not result.tool_calls
                and isinstance(result.content, str)
                and result.content.strip()
            ):
                # A provider's completed chat reply is already a terminal
                # interactive answer. Avoid paying to repeat it as a tool call.
                result.tool_calls = [
                    ChatMessageToolCall(
                        id=f"host-terminal-answer-{request}",
                        type="function",
                        function=ChatMessageToolCallFunction(
                            name="final_answer", arguments={"answer": result.content}
                        ),
                    )
                ]
                result.content = None
            store.finish_request(
                request,
                status="succeeded",
                input_tokens=usage.input_tokens if usage else 0,
                output_tokens=usage.output_tokens if usage else 0,
                model=getattr(raw, "model", self.model_id),
                provider_request_id=getattr(raw, "id", None),
                finish_reason=raw.choices[0].finish_reason,
                cached_input_tokens=getattr(
                    getattr(reported, "prompt_tokens_details", None), "cached_tokens", 0
                )
                or 0,
                reasoning_tokens=getattr(
                    getattr(reported, "completion_tokens_details", None), "reasoning_tokens", 0
                )
                or 0,
            )
            store.event(
                job,
                "usage",
                {
                    "role": role,
                    "input_tokens": usage.input_tokens if usage else 0,
                    "output_tokens": usage.output_tokens if usage else 0,
                    "finish_reason": raw.choices[0].finish_reason,
                },
            )
            return result

    output_limit = active_cfg.get(role + "_max_tokens", active_cfg.get("max_tokens"))
    if output_limit is not None and (type(output_limit) is not int or output_limit < 1):
        raise ValueError("max_tokens must be a positive integer or omitted for provider defaults")
    output_options: dict[str, Any] = (
        {"max_tokens": output_limit} if output_limit is not None else {}
    )
    return BudgetModel(
        model_id=active_cfg["model"],
        api_base=active_cfg["base_url"],
        api_key=active_cfg["api_key"],
        client_kwargs={"max_retries": 0, "timeout": req_timeout},
        retry=False,
        preview_callback=on_preview,
        **output_options,
    )
