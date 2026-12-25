"""Builtin native tool history, with explicit opt-in hooks for protocol evaluation.

No text is parsed into executable tool calls. Completion probes are supplied by
trusted host code, never by a model response or provider configuration.
Research workers use saved-work checkpoints instead of a tool-free generated summary;
interactive conversations retain their existing completion policy.
"""

import copy
import json
from typing import Any


class ProviderRequestFailure(BaseException):
    """Leave the agent loop so the supervisor, not the model, retries transport."""

    def __init__(self, cause):
        super().__init__("Provider request failed")
        self.cause = cause


ACTION_INSTRUCTION = (
    "When work remains, make the next structured tool call in this same response. "
    "A progress sentence may accompany that call; do not send a standalone promise "
    "to act. When the requested turn is finished, call final_answer directly, without "
    "first writing a separate final answer in prose."
)


def native_messages(messages):
    """Preserve native call IDs and tool results instead of flattening them to prose."""
    from smolagents.models import get_clean_message_list

    result = []
    for message in messages:
        if not isinstance(message, dict):
            message = json.loads(message.model_dump_json())
        message = copy.deepcopy(message)
        role = {"tool-call": "assistant", "tool-response": "user"}.get(
            message["role"], message["role"]
        )
        content = message.get("content")
        # Reuse the library's image encoder, but do not let its message cleaner
        # discard tool_calls/tool_call_id or merge different tool results.
        if isinstance(content, list):
            content = get_clean_message_list(
                [{"role": "user", "content": content}], convert_images_to_image_urls=True
            )[0]["content"]
            if role == "assistant":
                content = "\n".join(p.get("text", "") for p in content)
        row = {"role": role, "content": content}
        if message.get("tool_calls"):
            row["tool_calls"] = message["tool_calls"]
            for call in row["tool_calls"]:
                arguments = call["function"]["arguments"]
                if not isinstance(arguments, str):
                    call["function"]["arguments"] = json.dumps(arguments)
        if "tool_call_id" in message:
            row["tool_call_id"] = message["tool_call_id"]
        result.append(row)
    return result


def step_messages(step):
    """Read receipts captured from executed structured calls, never model prose."""
    if hasattr(step, "native_receipts"):
        messages = copy.deepcopy(step.native_receipts)
        if getattr(step, "error", None):
            for message in messages:
                if message["role"] == "tool" and str(message["content"]).startswith(
                    "Tool call or batch interrupted"
                ):
                    message["content"] += "\nRecorded error: " + str(step.error)[:24000]
        return messages
    return [json.loads(m.model_dump_json()) for m in step.to_messages()]


def agent_type(*, native_tools=False, checkpoint=False, steering_dir=None):
    """Construct only after the optional builtin-agent dependency is installed."""
    from smolagents import ToolCallingAgent
    from smolagents.agents import ActionOutput, ToolOutput
    from smolagents.memory import TaskStep
    from smolagents.models import ChatMessage, MessageRole

    if not native_tools and not checkpoint and steering_dir is None:
        return ToolCallingAgent

    class ProtocolAgent(ToolCallingAgent):
        def _inject_steering(self):
            if steering_dir is None:
                return False
            from .web.steering import consume_pending_steering, format_steering_injection
            from .workspace_agent import emit

            pending = consume_pending_steering(steering_dir)
            if not pending:
                return False
            detail = pending[-1].get("message", "")[:240]
            emit("activity", state="steering", label="Applying steering", detail=detail)
            self.memory.steps.append(TaskStep(task=format_steering_injection(pending)))
            return True

        def write_memory_to_messages(self, summary_mode=False):
            self._inject_steering()
            if not native_tools:
                return super().write_memory_to_messages(summary_mode=summary_mode)
            messages = self.memory.system_prompt.to_messages(summary_mode=summary_mode)
            for step in self.memory.steps:
                messages.extend(step_messages(step))
            return messages

        def _step_stream(self, memory_step):
            for event in super()._step_stream(memory_step):
                if (
                    isinstance(event, ActionOutput)
                    and event.is_final_answer
                    and self._inject_steering()
                ):
                    memory_step.is_final_answer = False
                    yield ActionOutput(output=None, is_final_answer=False)
                    continue
                yield event

        def process_tool_calls(self, chat_message, memory_step):
            if not native_tools:
                yield from super().process_tool_calls(chat_message, memory_step)
                return
            calls = json.loads(chat_message.model_dump_json()).get("tool_calls") or []
            outputs = {}
            try:
                for event in super().process_tool_calls(chat_message, memory_step):
                    if isinstance(event, ToolOutput):
                        outputs[event.id] = event.observation
                    yield event
            finally:
                if calls:
                    step_any: Any = memory_step
                    receipts: list[dict[str, Any]] = [
                        {
                            "role": "assistant",
                            "content": chat_message.content,
                            "tool_calls": calls,
                        },
                        *[
                            {
                                "role": "tool",
                                "tool_call_id": call["id"],
                                "content": outputs.get(
                                    call["id"],
                                    "Tool call or batch interrupted before its result "
                                    "was recorded. "
                                    "Inspect current state before retrying; success is unverified.",
                                ),
                            }
                            for call in calls
                        ],
                    ]
                    obs_images = getattr(memory_step, "observations_images", None)
                    if obs_images:
                        receipts.append(
                            {
                                "role": "user",
                                "content": [{"type": "image", "image": img} for img in obs_images],
                            }
                        )
                    step_any.native_receipts = receipts

        def provide_final_answer(self, task):
            if not checkpoint:
                return super().provide_final_answer(task)
            from .workspace_agent import emit

            # The upstream max-step handler still records max_steps_error. This
            # is a saved-work checkpoint, never a successful or accepted result.
            emit("checkpoint", reason="action_limit", generated_summary=False)
            return ChatMessage(
                role=MessageRole.ASSISTANT,
                content=(
                    "Action limit reached; this turn is incomplete. Saved files and tool results "
                    "are preserved—send a follow-up to continue."
                ),
            )

    return ProtocolAgent
