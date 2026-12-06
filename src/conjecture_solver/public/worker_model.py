"""Budget-enforced OpenAI-compatible model wrapper for hosted public workers."""

from __future__ import annotations

import json
import time
from typing import Any

from .store import LimitReached, RateLimited


def budget_model(store: Any, job: str, config: dict[str, Any], role: str) -> Any:
    from openai import APIConnectionError, APIStatusError
    from smolagents import OpenAIServerModel
    from smolagents.models import (
        ChatMessage,
        ChatMessageToolCall,
        ChatMessageToolCallFunction,
        TokenUsage,
    )

    from ..provider_retry import retry_delay
    from ..workspace_protocol import native_messages
    from . import worker as worker_facade

    class BudgetModel(OpenAIServerModel):
        def _prepare_completion_kwargs(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
            original = kwargs.get("messages")
            kwargs["messages"] = [{"role": "user", "content": ""}]
            request = super()._prepare_completion_kwargs(*args, **kwargs)
            request["messages"] = native_messages(original)
            request.pop("stop", None)
            extra = config.get(role + "_request_parameters", config.get("request_parameters", {}))
            if extra:
                request["extra_body"] = dict(request.get("extra_body", {})) | extra
            limit = 4000000 if store.job(job).get("privileged") else 240000
            if len(json.dumps(request).encode()) > limit:
                raise LimitReached("Request context limit reached.")
            return request

        def generate(self, messages: Any, *args: Any, **kwargs: Any) -> Any:
            worker_facade.check_running(store, job)
            parameters = self._prepare_completion_kwargs(
                messages=messages,
                model=self.model_id,
                custom_role_conversions=self.custom_role_conversions,
                convert_images_to_image_urls=True,
                **kwargs,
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
                        per_job=config.get("requests_per_job", 24),
                        token_limit=config.get("tokens_per_job", 200000),
                        context_bytes=len(json.dumps(parameters).encode()),
                    )
                except RateLimited as error:
                    store.event(
                        job, "provider_wait", {"message": "Waiting for shared model capacity"}
                    )
                    wake = time.time() + error.delay
                    while time.time() < wake:
                        worker_facade.check_running(store, job)
                        time.sleep(min(0.25, max(0, wake - time.time())))
                    continue
                store.event(job, "thinking", {"role": role, "model": self.model_id})
                try:
                    remaining = (store.job(job)["deadline"] or (time.time() + 60)) - time.time()
                    raw = self.client.with_options(
                        timeout=max(0.1, min(60, remaining))
                    ).chat.completions.create(**parameters)
                    break
                except BaseException as error:
                    store.finish_request(
                        request, status="failed", http_status=getattr(error, "status_code", None)
                    )
                    code = getattr(error, "status_code", None)
                    body = getattr(error, "body", None)
                    category = body.get("error", body) if isinstance(body, dict) else {}
                    exhausted = isinstance(category, dict) and category.get("code") in {
                        "insufficient_quota",
                        "quota_exceeded",
                        "insufficient_balance",
                    }
                    retryable = isinstance(error, APIConnectionError) or (
                        isinstance(error, APIStatusError)
                        and isinstance(code, int)
                        and (code in (408, 409, 429) or code >= 500)
                        and not exhausted
                    )
                    retryable = retryable and config.get("retry_transient", True)
                    # Error strings can contain credentials; expose only host-authored metadata.
                    store.event(
                        job,
                        "provider_error",
                        {
                            "message": "Model request failed; reconnecting"
                            if retryable
                            else "Model request failed",
                            "http_status": code,
                            "retryable": bool(retryable),
                        },
                    )
                    if not retryable:
                        raise
                    attempt += 1
                    wake = time.time() + retry_delay(attempt)
                    while time.time() < wake:
                        worker_facade.check_running(store, job)
                        time.sleep(min(0.25, max(0, wake - time.time())))
            reported = getattr(raw, "usage", None)
            usage = (
                TokenUsage(
                    input_tokens=reported.prompt_tokens, output_tokens=reported.completion_tokens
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
                        id="host-terminal-answer",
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

    output_limit = config.get(role + "_max_tokens", config.get("max_tokens"))
    if output_limit is not None and (type(output_limit) is not int or output_limit < 1):
        raise ValueError("max_tokens must be a positive integer or omitted for provider defaults")
    output_options: dict[str, Any] = (
        {"max_tokens": output_limit} if output_limit is not None else {}
    )
    return BudgetModel(
        model_id=config["model"],
        api_base=config["base_url"],
        api_key=config["api_key"],
        client_kwargs={"max_retries": 0, "timeout": config.get("request_timeout_seconds", 600)},
        retry=False,
        **output_options,
    )
