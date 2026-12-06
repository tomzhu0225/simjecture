"""Provider configuration loading and smolagents model wrapper for workspace agents."""

from __future__ import annotations

import contextlib
import hashlib
import importlib.util
import json
import math
import time
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from .workspace_paths import emit_event


def require_runtime() -> None:
    if importlib.util.find_spec("smolagents") is None:
        raise ValueError("Install the built-in agent with: uv sync --extra workspace")


def read_provider(path: str | Path | None, *, api_only: bool = False) -> dict[str, Any]:
    if not path or not Path(path).is_file():
        raise ValueError("Choose an agent and model in the conversation before starting")
    config: dict[str, Any] = json.loads(Path(path).read_text())
    if api_only and config.get("backend", "builtin") != "builtin":
        raise ValueError(
            "An API reviewer requires an API profile; choose an API model profile or "
            "switch to a CLI reviewer backend."
        )
    if not config.get("model") or not config.get("base_url"):
        raise ValueError(
            "Choose a model in the conversation and configure its API endpoint if needed"
        )
    return config


def model_for(
    config: dict[str, Any],
    model: str | None = None,
    timeout: int | float = 90,
    max_tokens: int | None = None,
    *,
    native_tools: bool = False,
    completion_check: Callable[[], Any] | None = None,
) -> Any:
    timeout = config.get("request_timeout_seconds", timeout)
    if type(timeout) not in (int, float) or not math.isfinite(timeout) or timeout <= 0:
        raise ValueError("request_timeout_seconds must be positive and finite")
    output_limit = max_tokens if max_tokens is not None else config.get("max_tokens")
    if output_limit is not None and (
        isinstance(output_limit, bool) or not isinstance(output_limit, int) or output_limit <= 0
    ):
        raise ValueError("max_tokens must be a positive integer or omitted for provider defaults")
    require_runtime()
    from smolagents import OpenAIServerModel

    deepseek = "deepseek" in (model or config["model"]).lower() or (
        urlparse(config["base_url"]).hostname == "api.deepseek.com"
    )

    class ActivityModel(OpenAIServerModel):
        # smolagents uses textual action/observation history, not native tool
        # messages. Keep provider-only reasoning alongside that public memory.
        # DeepSeek requires it on assistant messages whenever tools are supplied.
        usage_request_id: str | None = None
        abort_on_request_error: bool = False
        conversation_history: list[dict[str, Any]]
        reasoning_records: list[dict[str, Any]]
        reasoning_messages: dict[str, str]

        def _prepare_completion_kwargs(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
            original_messages = kwargs.get("messages")
            if native_tools and original_messages is not None:
                # Ask the library for parameters, not its lossy history conversion.
                kwargs["messages"] = [{"role": "user", "content": ""}]
            request = super()._prepare_completion_kwargs(*args, **kwargs)
            if native_tools and original_messages is not None:
                from .workspace_protocol import native_messages

                request["messages"] = native_messages(original_messages)
            if deepseek and request.get("tools"):
                request["tool_choice"] = "auto"
                if not hasattr(self, "reasoning_messages"):
                    self.reasoning_messages = {}
                prefix = hashlib.sha256()
                for message in request["messages"]:
                    prefix.update(json.dumps(message, sort_keys=True).encode())
                    if message["role"] != "assistant":
                        continue
                    key = prefix.hexdigest()
                    content = message.get("content") or ""
                    if isinstance(content, list):
                        content = "\n".join(part.get("text", "") for part in content)
                    call_ids = [c["id"] for c in message.get("tool_calls", [])]
                    if key not in self.reasoning_messages:
                        self.reasoning_messages[key] = next(
                            (
                                record["reasoning_content"]
                                for record in reversed(getattr(self, "reasoning_records", []))
                                if any(
                                    marker and (marker in content or marker in call_ids)
                                    for marker in record["markers"]
                                )
                            ),
                            "",
                        )
                    # Freeze each historical message: repeated answer text or
                    # reused provider call IDs must not rewrite the cached prefix.
                    message["reasoning_content"] = self.reasoning_messages[key]
            from .provider_usage import context_metadata

            if getattr(self, "usage_request_id", None):
                emit_event(
                    "provider_context",
                    request_id=self.usage_request_id,
                    **context_metadata(request),
                )
            return request

        def remember_reasoning(self, response: Any) -> None:
            reasoning = getattr(response.raw.choices[0].message, "reasoning_content", None)
            if isinstance(reasoning, str):
                markers = [call.id for call in response.tool_calls or []]
                for call in response.tool_calls or []:
                    if call.function.name == "final_answer":
                        arguments = call.function.arguments
                        if isinstance(arguments, str):
                            with contextlib.suppress(ValueError):
                                arguments = json.loads(arguments)
                        if isinstance(arguments, dict) and isinstance(arguments.get("answer"), str):
                            markers.append(arguments["answer"])
                if isinstance(response.content, str) and response.content.strip():
                    markers.append(response.content.strip())
                if markers:
                    if not hasattr(self, "reasoning_records"):
                        self.reasoning_records = []
                    self.reasoning_records.append(
                        {"markers": markers, "reasoning_content": reasoning}
                    )

        def generate(self, messages: Any, *args: Any, **kwargs: Any) -> Any:
            if native_tools:
                # Text delimiters belong to the legacy transcript format. Native
                # calls are already structured; never trim their accompanying text.
                kwargs.pop("stop_sequences", None)
            prefix = getattr(self, "conversation_history", [])
            if prefix:
                messages = [messages[0], *prefix, *messages[1:]]
            tools = kwargs.get("tools_to_call_from") or []
            explicit_completion = deepseek and any(tool.name == "final_answer" for tool in tools)
            total_input = total_output = 0
            generation_id = uuid.uuid4().hex
            response: Any = None
            for attempt in range(4):
                emit_event("activity", state="thinking", label="Thinking")
                from .provider_usage import mapping, reported_usage

                self.usage_request_id = uuid.uuid4().hex
                receipt: dict[str, Any] = dict(
                    request_id=self.usage_request_id,
                    generation_id=generation_id,
                    attempt=attempt + 1,
                    reason="completion_check" if attempt else "generation",
                    model=self.model_id,
                    sdk_max_retries=1,
                )
                emit_event("provider_request", status="started", **receipt)
                started = time.monotonic()
                try:
                    response = super().generate(messages, *args, **kwargs)
                except Exception as error:
                    emit_event(
                        "provider_request",
                        status="failed",
                        **receipt,
                        seconds=time.monotonic() - started,
                        error_type=type(error).__name__,
                        http_status=getattr(error, "status_code", None),
                    )
                    if getattr(self, "abort_on_request_error", False):
                        from .workspace_protocol import ProviderRequestFailure

                        raise ProviderRequestFailure(error) from error
                    raise
                finally:
                    self.usage_request_id = None
                raw = mapping(getattr(response, "raw", None))
                choice = mapping((raw.get("choices") or [{}])[0])
                native_content = mapping(choice.get("message")).get("content")
                emit_event(
                    "provider_request",
                    status="succeeded",
                    **receipt,
                    seconds=time.monotonic() - started,
                    provider_request_id=raw.get("id"),
                    usage=reported_usage(response),
                    finish_reason=choice.get("finish_reason"),
                    tool_call_count=len(response.tool_calls or []),
                    content_trimmed=isinstance(native_content, str)
                    and native_content != response.content,
                )
                if response.token_usage:
                    total_input += response.token_usage.input_tokens
                    total_output += response.token_usage.output_tokens
                if deepseek:
                    self.remember_reasoning(response)
                if not explicit_completion or response.tool_calls:
                    break
                if completion_check is not None:
                    # A host-owned validator may finish a fully verified task
                    # without another request just to reformat its final answer.
                    # A false result, missing receipt or exception cannot approve.
                    try:
                        verified = completion_check() is True
                    except Exception:
                        verified = False
                    emit_event("completion_probe", verified=verified)
                    if verified:
                        from smolagents.models import (
                            ChatMessageToolCall,
                            ChatMessageToolCallFunction,
                        )

                        response.tool_calls = [
                            ChatMessageToolCall(
                                id="host_verified_" + uuid.uuid4().hex,
                                type="function",
                                function=ChatMessageToolCallFunction(
                                    name="final_answer",
                                    arguments={"answer": "Host checks verified task delivery."},
                                ),
                            )
                        ]
                        break
                # Plain text may be a progress preamble, not a final answer.
                # Require an explicit completion handoff without using the
                # provider's unsupported forced tool_choice setting.
                if response.content and not any(
                    marker in str(response.content)
                    for marker in ("<tool_call>", "<tool_result>", "<result>")
                ):
                    emit_event("progress", text=str(response.content))
                if attempt == 3:
                    raise RuntimeError(
                        "The model did not complete this turn after several retries. "
                        "Your saved files are intact—try sending your message again."
                    )
                messages = [
                    *messages,
                    {
                        "role": "assistant",
                        "content": [{"type": "text", "text": str(response.content or "")}],
                    },
                    {
                        "role": "user",
                        "content": [
                            {
                                "type": "text",
                                "text": (
                                    "COMPLETION CHECK: Your text does not finish this turn. "
                                    "If it announces work, perform the next tool action now. "
                                    "Use structured tool calls, never tool-call XML "
                                    "or invented tool results in text. "
                                    "If answered or blocked, call final_answer with the "
                                    "answer, concrete blocker, or essential question. "
                                    "Never finalize merely to promise work. For greetings "
                                    "and ordinary questions, use final_answer for the reply."
                                ),
                            }
                        ],
                    },
                ]
            assert response is not None
            if response.token_usage:
                response.token_usage.input_tokens = total_input
                response.token_usage.output_tokens = total_output
            from .web.activity import describe_tool

            if response.tool_calls and response.tool_calls[0].function.name != "final_answer":
                call = response.tool_calls[0].function
                arguments = call.arguments
                if isinstance(arguments, str):
                    with contextlib.suppress(ValueError):
                        arguments = json.loads(arguments)
                emit_event("activity", state="working", **describe_tool(call.name, arguments))
            else:
                emit_event("activity", state="responding", label="Writing a response")
            return response

    extra: dict[str, Any] = (
        {"reasoning_effort": config["reasoning_effort"]} if config.get("reasoning_effort") else {}
    )
    if output_limit is not None:
        extra["max_tokens"] = output_limit
    return ActivityModel(
        model_id=model or config["model"],
        api_base=config["base_url"],
        api_key=config.get("api_key") or "local",
        client_kwargs={"timeout": timeout, "max_retries": 1},
        retry=False,  # The SDK and persistent supervisor own transport recovery.
        **extra,
    )
