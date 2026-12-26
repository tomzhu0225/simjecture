"""Built-in smolagents runner, judge loop, and tool assembly for workspace agents."""

from __future__ import annotations

import contextlib
import json
import sys
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from .session_title import extract_and_strip_session_title
from .workspace_model import model_for as _default_model_for
from .workspace_paths import emit_event, facade_attr, public_error
from .workspace_tools_bridge import swarm_board_tools, workspace_bridge_tools
from .workspace_tools_core import core_tools

AGENT_INSTRUCTIONS = (
    "You are Simjecture's research assistant. Work on the user's actual request. "
    "Distinguish observations, hypotheses and independently accepted findings. "
    "Use files and tools to do work, not just suggest commands. Never expose credentials. "
    "If you announce an action, perform it before ending the turn. Use final_answer "
    "to deliver this turn's reply, including tentative ideas and open questions "
    "when exploring. For execution requests, deliver the result or a concrete blocker. "
    "For interactive requests return after doing the requested task. For autonomous "
    "research follow the supplied research service guide and hand off for reviews. "
    "Use draft_study when the user wants a study brief and the proposal is ready. "
    "For interactive simulations, prefer run_simulation so the user can follow live "
    "progress while continuing the conversation. Files belong to this conversation; "
    "never place research results in /tmp. Use Markdown with LaTeX equations and "
    "fenced, language-labeled code. Link figures using relative project paths, e.g. "
    "![Description](figure.png), or simulation:<run-id>/figure.png for run outputs. "
    "For installation requests, read the relevant skill and deployment guide, inspect "
    "the required user source/hardware, then attempt the documented setup/build. "
    "Do not exhaustively scan Simjecture implementation or unrelated solver units "
    "before attempting a build. Inspect implementation only to diagnose a concrete "
    "tool/API error. Use the managed prerequisite installer from the guide. "
    "For installations and builds use run_command, then poll simulation_status until "
    "completion and verify the result. Never detach a process with nohup or & inside "
    "terminal: its child processes are cleaned up when that command ends. "
    "During extended work use progress_update for meaningful milestones, blockers "
    "and next actions. Do not expose private reasoning or invent progress percentages. "
    "Do not invent user inputs, results or tool installation success."
)


def agent_tools(
    root: Path,
    deadline: float,
    project: str | None = None,
    workspace: Any = None,
    *,
    turn_dir: Path | None = None,
    swarm_dir: Path | str | None = None,
    swarm_member: str | None = None,
    swarm_role: str | None = None,
) -> list[Any]:
    tools = core_tools(root, deadline, project, workspace, turn_dir=turn_dir)
    if project is not None and workspace is not None:
        tools += workspace_bridge_tools(project, workspace)
    if swarm_dir is not None:
        tools += swarm_board_tools(
            swarm_dir,
            swarm_member=swarm_member,
            swarm_role=swarm_role,
        )
    return tools


def _run_judge(prompt: str, llm: Any, deadline: float, review_root: Path | None) -> str:
    review_tools: list[Any] = []
    read_review_tool: Any = None
    if review_root is not None:
        from smolagents import tool

        from .review_assets import read_asset

        @tool
        def read_review_asset(
            sha256: str, json_path: str = "", offset: int = 0, max_bytes: int = 16384
        ) -> str:
            """Read a complete recorded review object through verified byte pages.

            Args:
                sha256: SHA256 from the supplied source or packet reference.
                json_path: Optional object.keys or array[0] selection in a JSON object.
                offset: Byte offset into the complete file or selected JSON encoding.
                max_bytes: Page size from 1 to 65536; next_offset reaches further pages.
            """
            return json.dumps(
                read_asset(
                    review_root,
                    sha256,
                    json_path=json_path or None,
                    offset=offset,
                    max_bytes=max_bytes,
                )
            )

        read_review_tool = read_review_asset
        review_tools = [read_review_asset]
    messages: list[dict[str, Any]] = [
        {
            "role": "user",
            "content": prompt
            + "\nReturn the requested verdict JSON concisely; omit any preamble.",
        }
    ]
    attempt = 0
    while attempt < 2:
        if time.time() >= deadline:
            raise ValueError("Independent review deadline exhausted")
        # Reviewers may read more evidence or return a plain JSON verdict.
        options: dict[str, Any] = (
            {"tools_to_call_from": review_tools, "tool_choice": "auto"} if review_tools else {}
        )
        response = llm.generate(messages, **options)
        if response.token_usage:
            emit_event(
                "usage",
                input_tokens=response.token_usage.input_tokens,
                output_tokens=response.token_usage.output_tokens,
            )
        raw = getattr(response, "raw", None)
        choices = raw.get("choices", []) if isinstance(raw, dict) else getattr(raw, "choices", [])
        first = choices[0] if choices else None
        finish = (
            first.get("finish_reason")
            if isinstance(first, dict)
            else getattr(first, "finish_reason", None)
        )
        emit_event(
            "review_response",
            attempt=attempt + 1,
            finish_reason=finish,
            empty=not bool(response.content and response.content.strip()),
        )
        if response.tool_calls:
            if read_review_tool is None:
                raise ValueError("Independent reviewer attempted a tool call")
            calls = json.loads(response.model_dump_json())["tool_calls"]
            messages.append(dict(role="assistant", content=response.content, tool_calls=calls))
            for call in response.tool_calls:
                try:
                    if call.function.name != "read_review_asset":
                        raise ValueError("Reviewer can only read recorded review assets")
                    arguments = call.function.arguments
                    if isinstance(arguments, str):
                        arguments = json.loads(arguments)
                    result = read_review_tool(**arguments)
                    emit_event("review_read", tool="read_review_asset", arguments=arguments)
                except (ValueError, TypeError, KeyError, OSError) as error:
                    result = json.dumps(dict(error=str(error)))
                messages.append(dict(role="tool", tool_call_id=call.id, content=result))
            continue
        if response.content and response.content.strip() and finish != "length":
            return str(response.content)
        attempt += 1
    raise ValueError(
        "Independent reviewer returned empty or truncated output after two attempts"
    )


def run_agent(
    prompt: str,
    root: Path,
    config: dict[str, Any],
    *,
    model: str | None = None,
    wall_seconds: float | None = None,
    judge: bool = False,
    project: str | None = None,
    workspace: Any = None,
    session_dir: Path | str | None = None,
    action_limit: int | None = None,
    review_root: Path | None = None,
    turn_dir: Path | None = None,
    swarm_dir: Path | str | None = None,
    swarm_member: str | None = None,
    swarm_role: str | None = None,
) -> str:
    if judge and session_dir is not None:
        raise ValueError("Independent reviewers cannot resume a worker session")
    deadline = time.time() + wall_seconds if wall_seconds is not None else float("inf")
    native_tools = (judge and review_root is not None) or (
        not judge
        and (
            "deepseek" in (model or config["model"]).lower()
            or urlparse(config["base_url"]).hostname == "api.deepseek.com"
        )
    )
    model_for_fn = facade_attr("model_for", _default_model_for)
    llm: Any = model_for_fn(
        config,
        model,
        timeout=config.get("request_timeout_seconds") or max(1, wall_seconds or 600),
        native_tools=native_tools,
    )
    if judge:
        return _run_judge(prompt, llm, deadline, review_root)
    from .workspace_protocol import ProviderRequestFailure, agent_type, step_messages

    llm.abort_on_request_error = True

    action_limit = action_limit if action_limit is not None else config.get("action_limit")
    if action_limit is not None and (type(action_limit) is not int or action_limit < 1):
        raise ValueError("action_limit must be a positive integer or omitted")

    tool_calling_agent_cls = agent_type(
        native_tools=native_tools,
        checkpoint=session_dir is not None,
        steering_dir=turn_dir,
    )
    public_error_fn = facade_attr("public_error", public_error)

    def step_event(step: Any, **kwargs: Any) -> None:
        if time.time() >= deadline:
            raise TimeoutError("Turn deadline reached")
        for call in step.tool_calls or []:
            # final_answer contains prose rather than an operation.
            if call.name != "final_answer":
                emit_event("tool", name=call.name, arguments=call.arguments)
        if step.observations and not step.is_final_answer:
            emit_event("observation", text=public_error_fn(step.observations, config)[:1500])
        if step.token_usage:
            emit_event(
                "usage",
                input_tokens=step.token_usage.input_tokens,
                output_tokens=step.token_usage.output_tokens,
            )

    agent_tools_fn = facade_attr("agent_tools", agent_tools)
    agent = tool_calling_agent_cls(
        tools=agent_tools_fn(
            root,
            deadline,
            project,
            workspace,
            turn_dir=turn_dir,
            swarm_dir=swarm_dir,
            swarm_member=swarm_member,
            swarm_role=swarm_role,
        ),
        model=llm,
        max_steps=action_limit or sys.maxsize,
        return_full_result=True,
        verbosity_level=-1,
        step_callbacks=[step_event],
        instructions=AGENT_INSTRUCTIONS,
    )
    from .workspace_sessions import load_session, save_session

    session_root = (
        Path(session_dir)
        if session_dir is not None
        else (workspace.directory(project) if (workspace and project) else None)
    )
    session_config = {**config, "model": model or config["model"]}
    session = load_session(session_root, session_config) if session_root is not None else {}
    history = session.get("history", [])
    llm.conversation_history = history
    llm.reasoning_records = session.get("reasoning_records", [])
    llm.reasoning_messages = session.get("reasoning_messages", {})
    previous_reasoning_messages = dict(llm.reasoning_messages)
    previous_reasoning = len(llm.reasoning_records)
    if session_root is not None:
        emit_event("session", resumed=bool(history), backend="builtin")
    transport_failed = False
    with contextlib.redirect_stdout(sys.stderr):
        # Tool/step events use the original stream while library chatter stays out of JSONL.
        try:
            result = agent.run(prompt)
        except ProviderRequestFailure as error:
            transport_failed = True
            raise error.cause from None
        finally:
            if session_root is not None:
                # Research turns already receive a fresh durable evidence brief.
                # Retain the preceding turn's exact calls/results for continuity,
                # without repeatedly appending full briefs for a day-long study.
                # Earlier evidence remains in files, receipts and the research journal.
                # A reconnect that fails before doing any work must not erase
                # the preceding turn's executed receipts or private reasoning.
                preserve_previous = transport_failed and not any(
                    getattr(step, "tool_calls", None) and getattr(step, "observations", None)
                    for step in agent.memory.steps
                )
                messages = list(history) if preserve_previous or session_dir is None else []
                from smolagents.memory import FinalAnswerStep

                for step in [] if preserve_previous else agent.memory.steps:
                    if isinstance(step, FinalAnswerStep):
                        _, clean_out = extract_and_strip_session_title(str(step.output))
                        if clean_out.strip():
                            messages.append({"role": "assistant", "content": clean_out})
                        continue
                    messages.extend(step_messages(step))
                save_session(
                    session_root,
                    session_config,
                    history=messages,
                    reasoning_records=(
                        llm.reasoning_records[previous_reasoning:]
                        if session_dir is not None and not preserve_previous
                        else llm.reasoning_records
                    ),
                    reasoning_messages=(
                        previous_reasoning_messages
                        if preserve_previous
                        else {}
                        if session_dir is not None
                        else llm.reasoning_messages
                    ),
                )
        if result.state != "success":
            output = str(result.output)
            if output.startswith("Action limit reached"):
                return output
            return (
                "Action limit reached; this turn is incomplete. Saved files are preserved—"
                f"send a follow-up to continue.\n\n{output}"
            )
        return str(result.output)
