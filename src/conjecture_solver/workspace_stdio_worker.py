"""Persistent warm stdio worker for the built-in smolagents agent backend.

Keeps Python imports, the OpenAI-compatible HTTP/TLS client, and structured
conversation history warm in memory across consecutive turns of a single
conversation while streaming per-turn JSONL events directly to ``events.jsonl``.
"""

from __future__ import annotations

import contextlib
import json
import os
import signal
import sys
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TextIO
from urllib.parse import urlparse

from .session_title import EMPTY_AGENT_REPLY, extract_and_strip_session_title
from .workspace_model import model_for as _default_model_for
from .workspace_model import read_provider
from .workspace_paths import ACTIVE_COMMANDS, STEER_INTERRUPT, facade_attr, public_error
from .workspace_runner import AGENT_INSTRUCTIONS
from .workspace_runner import agent_tools as _default_agent_tools


class _WorkerShutdown(BaseException):
    """Raised on SIGTERM while idle so blocking stdin reads exit cleanly."""


@dataclass
class _WorkerRuntimeState:
    in_turn: bool = False
    shutdown_requested: bool = False
    interrupted_by: int | None = None
    current_turn_dir: Path | None = None
    current_wall_seconds: float | None = None


@contextlib.contextmanager
def _open_control_stream() -> Iterator[TextIO]:
    """Isolate fd 1 for NDJSON control frames so library chatter goes to stderr."""
    stdout = sys.stdout
    stderr = sys.stderr
    try:
        stdout_fd = stdout.fileno()
        stderr_fd = stderr.fileno()
    except (AttributeError, OSError, ValueError):
        yield stdout
        return
    if stdout_fd != 1:
        yield stdout
        return
    stdout.flush()
    saved_stdout_fd = os.dup(1)
    control_fd = os.dup(1)
    control_stream: TextIO | None = None
    try:
        os.dup2(stderr_fd, 1)
        control_stream = os.fdopen(control_fd, "w", encoding="utf-8", buffering=1)
        control_fd = -1
        yield control_stream
    finally:
        if control_stream is not None:
            with contextlib.suppress(OSError, ValueError):
                control_stream.flush()
            with contextlib.suppress(OSError, ValueError):
                control_stream.close()
        elif control_fd >= 0:
            with contextlib.suppress(OSError):
                os.close(control_fd)
        with contextlib.suppress(OSError):
            os.dup2(saved_stdout_fd, 1)
        with contextlib.suppress(OSError):
            os.close(saved_stdout_fd)


def _send_control(control_out: TextIO, payload: dict[str, Any]) -> None:
    control_out.write(json.dumps(payload, default=str) + "\n")
    control_out.flush()


@contextlib.contextmanager
def _bind_turn_emit(events_stream: TextIO) -> Iterator[Any]:
    """Route ``emit`` / ``emit_event`` to ``events_stream`` for one turn."""
    from . import workspace_agent, workspace_paths

    emit_lock = threading.Lock()

    def _turn_emit(kind: str, **fields: Any) -> None:
        line = json.dumps({"type": kind, "time": time.time(), **fields}, default=str)
        with emit_lock:
            events_stream.write(line + "\n")
            events_stream.flush()

    prev_agent_emit = workspace_agent.emit
    prev_paths_emit = workspace_paths.emit
    workspace_agent.emit = _turn_emit
    workspace_paths.emit = _turn_emit
    try:
        yield _turn_emit
    finally:
        workspace_agent.emit = prev_agent_emit
        workspace_paths.emit = prev_paths_emit


def _kill_active_commands() -> None:
    active_commands = facade_attr("ACTIVE_COMMANDS", ACTIVE_COMMANDS)
    for cmd_pid in active_commands.copy():
        with contextlib.suppress(ProcessLookupError, PermissionError, OSError):
            os.killpg(cmd_pid, signal.SIGKILL)
        active_commands.discard(cmd_pid)


def _persist_session(
    session_root: Path,
    session_config: dict[str, Any],
    *,
    history: list[dict[str, Any]],
    reasoning_records: list[dict[str, Any]],
    reasoning_messages: dict[str, str],
) -> None:
    from . import workspace_sessions

    update_fn = getattr(workspace_sessions, "update_session", None)
    if callable(update_fn):
        update_fn(
            session_root,
            session_config,
            history=history,
            reasoning_records=reasoning_records,
            reasoning_messages=reasoning_messages,
        )
        return
    existing = workspace_sessions.load_session(session_root, session_config)
    preserved: dict[str, Any] = {}
    if isinstance(existing, dict):
        for key, value in existing.items():
            if key not in {"route", "history", "reasoning_records", "reasoning_messages"}:
                preserved[key] = value
    workspace_sessions.save_session(
        session_root,
        session_config,
        **preserved,
        history=history,
        reasoning_records=reasoning_records,
        reasoning_messages=reasoning_messages,
    )


def _build_warm_llm(
    config: dict[str, Any],
    effective_model: str,
    session_root: Path | None,
) -> tuple[Any, bool, dict[str, Any]]:
    from .workspace_sessions import load_session

    native_tools = (
        "deepseek" in effective_model.lower()
        or urlparse(config["base_url"]).hostname == "api.deepseek.com"
    )
    model_for_fn = facade_attr("model_for", _default_model_for)
    llm: Any = model_for_fn(
        config,
        effective_model,
        timeout=config.get("request_timeout_seconds") or 600,
        native_tools=native_tools,
    )
    llm.abort_on_request_error = True
    session_config = {**config, "model": effective_model}
    session = load_session(session_root, session_config) if session_root is not None else {}
    llm.conversation_history = list(session.get("history", []))
    llm.reasoning_records = list(session.get("reasoning_records", []))
    llm.reasoning_messages = dict(session.get("reasoning_messages", {}))
    return llm, native_tools, session_config


def _format_interrupt_message(
    error: KeyboardInterrupt,
    *,
    workspace: Any,
    project: str | None,
    project_dir: Path,
    turn_dir: Path | None,
    wall_seconds: float | None,
    interrupted_by: int | None,
) -> str:
    text = str(error).strip()
    if text:
        return text
    timed_out = interrupted_by == getattr(signal, "SIGALRM", None)
    if workspace is not None and project and turn_dir is not None:
        from .workspace_agent import interrupted_turn_summary

        return interrupted_turn_summary(project_dir, turn_dir, wall_seconds, timed_out=timed_out)
    return "Agent time budget reached" if timed_out else "Agent stopped"


def _run_warm_agent_turn(
    *,
    prompt: str,
    cwd: Path,
    config: dict[str, Any],
    llm: Any,
    native_tools: bool,
    session_config: dict[str, Any],
    session_root: Path | None,
    workspace: Any,
    project: str | None,
    turn_dir: Path | None,
    wall_seconds: float | None,
    action_limit: int | None,
    turn_emit: Any,
) -> tuple[str, dict[str, int]]:
    from .workspace_protocol import ProviderRequestFailure, agent_type

    resolved_limit = action_limit if action_limit is not None else config.get("action_limit")
    if resolved_limit is not None and (type(resolved_limit) is not int or resolved_limit < 1):
        raise ValueError("action_limit must be a positive integer or omitted")

    deadline = time.time() + wall_seconds if wall_seconds is not None else float("inf")
    public_error_fn = facade_attr("public_error", public_error)
    usage_totals = {"input_tokens": 0, "output_tokens": 0}

    def step_event(step: Any, **kwargs: Any) -> None:
        del kwargs
        if time.time() >= deadline:
            raise TimeoutError("Turn deadline reached")
        for call in step.tool_calls or []:
            if call.name != "final_answer":
                turn_emit("tool", name=call.name, arguments=call.arguments)
        if step.observations and not step.is_final_answer:
            turn_emit("observation", text=public_error_fn(step.observations, config)[:1500])
        if step.token_usage:
            usage_totals["input_tokens"] += int(step.token_usage.input_tokens or 0)
            usage_totals["output_tokens"] += int(step.token_usage.output_tokens or 0)
            turn_emit(
                "usage",
                input_tokens=step.token_usage.input_tokens,
                output_tokens=step.token_usage.output_tokens,
            )

    tool_calling_agent_cls = agent_type(
        native_tools=native_tools,
        checkpoint=False,
        steering_dir=turn_dir,
    )
    agent_tools_fn = facade_attr("agent_tools", _default_agent_tools)
    agent = tool_calling_agent_cls(
        tools=agent_tools_fn(cwd, deadline, project, workspace, turn_dir=turn_dir),
        model=llm,
        max_steps=resolved_limit or sys.maxsize,
        return_full_result=True,
        verbosity_level=-1,
        step_callbacks=[step_event],
        instructions=AGENT_INSTRUCTIONS,
    )
    history = list(getattr(llm, "conversation_history", []))
    previous_reasoning_records = list(getattr(llm, "reasoning_records", []))
    previous_reasoning_messages = dict(getattr(llm, "reasoning_messages", {}))
    if session_root is not None:
        turn_emit("session", resumed=bool(history), backend="builtin", persistent=True)
    transport_failed = False
    interrupted = False
    with contextlib.redirect_stdout(sys.stderr):
        try:
            result = agent.run(prompt)
        except ProviderRequestFailure as error:
            transport_failed = True
            raise error.cause from None
        except KeyboardInterrupt:
            interrupted = True
            raise
        finally:
            _finalize_turn_history(
                agent=agent,
                llm=llm,
                history=history,
                previous_reasoning_records=previous_reasoning_records,
                previous_reasoning_messages=previous_reasoning_messages,
                transport_failed=transport_failed or interrupted,
                session_root=session_root,
                session_config=session_config,
            )
    if result.state != "success":
        output = str(result.output)
        if not output.startswith("Action limit reached"):
            output = (
                "Action limit reached; this turn is incomplete. Saved files are preserved—"
                f"send a follow-up to continue.\n\n{output}"
            )
        return output, usage_totals
    return str(result.output), usage_totals


def _finalize_turn_history(
    *,
    agent: Any,
    llm: Any,
    history: list[dict[str, Any]],
    previous_reasoning_records: list[dict[str, Any]],
    previous_reasoning_messages: dict[str, str],
    transport_failed: bool,
    session_root: Path | None,
    session_config: dict[str, Any],
) -> None:
    from smolagents.memory import FinalAnswerStep

    from .workspace_protocol import step_messages

    preserve_previous = transport_failed and not any(
        getattr(step, "tool_calls", None) and getattr(step, "observations", None)
        for step in agent.memory.steps
    )
    messages = list(history)
    if not preserve_previous:
        for step in agent.memory.steps:
            if isinstance(step, FinalAnswerStep):
                _, clean_out = extract_and_strip_session_title(str(step.output))
                if clean_out.strip():
                    messages.append({"role": "assistant", "content": clean_out})
                continue
            messages.extend(step_messages(step))
    llm.conversation_history = messages
    if preserve_previous:
        llm.reasoning_records = previous_reasoning_records
        llm.reasoning_messages = previous_reasoning_messages
    if session_root is not None:
        _persist_session(
            session_root,
            session_config,
            history=messages,
            reasoning_records=llm.reasoning_records,
            reasoning_messages=llm.reasoning_messages,
        )


def _execute_turn(
    request: dict[str, Any],
    *,
    state: _WorkerRuntimeState,
    config: dict[str, Any],
    cwd: Path,
    workspace: Any,
    project: str | None,
    project_dir: Path,
    session_root: Path | None,
    llm: Any,
    native_tools: bool,
    session_config: dict[str, Any],
) -> dict[str, Any]:
    from .web.steering import clear_sigusr1_ready, mark_sigusr1_ready

    turn_id = str(request.get("turn_id") or "")
    raw_prompt_file = request.get("prompt_file")
    prompt_file = Path(raw_prompt_file) if raw_prompt_file else None
    raw_turn_dir = request.get("turn_dir")
    turn_dir = (
        Path(raw_turn_dir)
        if raw_turn_dir
        else (prompt_file.parent if prompt_file is not None else None)
    )
    raw_events = request.get("events_path")
    if raw_events:
        events_path = Path(raw_events)
    elif turn_dir is not None:
        events_path = turn_dir / "events.jsonl"
    else:
        raise ValueError("Turn request must specify events_path or turn_dir")
    raw_wall = request.get("wall_seconds")
    wall_seconds = (
        float(raw_wall)
        if isinstance(raw_wall, (int, float)) and not isinstance(raw_wall, bool)
        else None
    )
    raw_limit = request.get("action_limit")
    action_limit = (
        raw_limit if isinstance(raw_limit, int) and not isinstance(raw_limit, bool) else None
    )
    events_path.parent.mkdir(parents=True, exist_ok=True)
    public_error_fn = facade_attr("public_error", public_error)
    clean_completion = False
    usage_totals: dict[str, int] = {}
    turn_done: dict[str, Any] = {
        "event": "turn_done",
        "turn_id": turn_id,
        "ok": False,
        "answer": "",
        "is_error": True,
        "interrupted": False,
        "usage": {},
    }
    with events_path.open("a", encoding="utf-8") as events_stream, _bind_turn_emit(
        events_stream
    ) as turn_emit:
        state.current_turn_dir = turn_dir
        state.current_wall_seconds = wall_seconds
        state.interrupted_by = None
        STEER_INTERRUPT.clear()
        try:
            if turn_dir is not None and hasattr(signal, "SIGUSR1"):
                mark_sigusr1_ready(turn_dir)
            if wall_seconds is not None:
                signal.alarm(max(1, int(wall_seconds)))
            prompt = (
                prompt_file.read_text(encoding="utf-8")
                if prompt_file is not None
                else str(request.get("prompt") or "")
            )
            state.in_turn = True
            answer, usage_totals = _run_warm_agent_turn(
                prompt=prompt,
                cwd=cwd,
                config=config,
                llm=llm,
                native_tools=native_tools,
                session_config=session_config,
                session_root=session_root,
                workspace=workspace,
                project=project,
                turn_dir=turn_dir,
                wall_seconds=wall_seconds,
                action_limit=action_limit,
                turn_emit=turn_emit,
            )
            state.in_turn = False
            extracted_title, answer = extract_and_strip_session_title(answer)
            if not answer.strip():
                raise ValueError(EMPTY_AGENT_REPLY)
            if workspace is not None and project:
                with contextlib.suppress(OSError, ValueError):
                    workspace.finalize_turn_title(
                        project,
                        extracted_title=extracted_title,
                        turn_dir=turn_dir,
                        is_error=False,
                    )
            clean_completion = True
            turn_emit("result", subtype="success", result=answer)
            turn_done = {
                "event": "turn_done",
                "turn_id": turn_id,
                "ok": True,
                "answer": answer,
                "is_error": False,
                "interrupted": False,
                "usage": usage_totals if any(usage_totals.values()) else {},
            }
        except KeyboardInterrupt as error:
            state.in_turn = False
            message = _format_interrupt_message(
                error,
                workspace=workspace,
                project=project,
                project_dir=project_dir,
                turn_dir=turn_dir,
                wall_seconds=wall_seconds,
                interrupted_by=state.interrupted_by,
            )
            turn_emit("result", subtype="error", is_error=True, result=message)
            turn_done = {
                "event": "turn_done",
                "turn_id": turn_id,
                "ok": False,
                "answer": message,
                "is_error": True,
                "interrupted": True,
                "usage": usage_totals if any(usage_totals.values()) else {},
            }
        except Exception as error:
            state.in_turn = False
            message = public_error_fn(error, config)
            turn_emit("result", subtype="error", is_error=True, result=message)
            turn_done = {
                "event": "turn_done",
                "turn_id": turn_id,
                "ok": False,
                "answer": message,
                "is_error": True,
                "interrupted": False,
                "usage": usage_totals if any(usage_totals.values()) else {},
            }
        finally:
            state.in_turn = False
            state.current_turn_dir = None
            state.current_wall_seconds = None
            signal.alarm(0)
            STEER_INTERRUPT.clear()
            if turn_dir is not None:
                clear_sigusr1_ready(turn_dir)
            _kill_active_commands()
            with contextlib.suppress(OSError):
                events_stream.flush()
            if workspace is not None and project:
                with contextlib.suppress(OSError, ValueError):
                    workspace.write_conversation(project)
                if clean_completion and request.get("dispatch_queued_steering", True):
                    with contextlib.suppress(OSError, ValueError):
                        workspace.dispatch_queued_steering(project, excluding_pid=os.getpid())
    return turn_done


@contextlib.contextmanager
def _install_worker_signals(state: _WorkerRuntimeState) -> Iterator[None]:
    """Install SIGUSR1/SIGINT/SIGALRM/SIGTERM handlers and restore on exit."""

    def _on_steer(*_: object) -> None:
        STEER_INTERRUPT.set()

    def _on_interrupt(signum: int, *_: object) -> None:
        if state.in_turn:
            state.in_turn = False
            state.interrupted_by = signum
            raise KeyboardInterrupt

    def _on_terminate(signum: int, *_: object) -> None:
        state.shutdown_requested = True
        if state.in_turn:
            state.in_turn = False
            state.interrupted_by = signum
            raise KeyboardInterrupt
        raise _WorkerShutdown

    managed: list[tuple[int, Any]] = [
        (signal.SIGINT, _on_interrupt),
        (signal.SIGALRM, _on_interrupt),
        (signal.SIGTERM, _on_terminate),
    ]
    if hasattr(signal, "SIGUSR1"):
        managed.append((signal.SIGUSR1, _on_steer))

    previous: list[tuple[int, Any]] = []
    for sig, handler in managed:
        previous.append((sig, signal.getsignal(sig)))
        signal.signal(sig, handler)
    try:
        yield
    finally:
        signal.alarm(0)
        for sig, old_handler in previous:
            with contextlib.suppress(OSError, ValueError):
                signal.signal(sig, old_handler)


def serve_stdio(
    *,
    provider_config: str | Path,
    cwd: Path,
    workspace_root: Path | None,
    project: str | None,
    model: str | None = None,
) -> int:
    """Run a persistent warm smolagents worker driven by NDJSON on stdin/stdout."""
    state = _WorkerRuntimeState()
    config: dict[str, Any] | None = None
    with _open_control_stream() as control_out, _install_worker_signals(state):
        try:
            with contextlib.redirect_stdout(sys.stderr):
                import smolagents  # noqa: F401

                from . import workspace_protocol, workspace_sessions  # noqa: F401

                config = read_provider(provider_config)
                resolved_cwd = Path(cwd).resolve()
                workspace: Any = None
                if workspace_root is not None:
                    from .web.workspace import Workspace

                    workspace = Workspace(Path(workspace_root))
                project_dir = (
                    workspace.directory(project)
                    if (workspace is not None and project)
                    else resolved_cwd.parent
                )
                session_root = (
                    workspace.directory(project) if (workspace is not None and project) else None
                )
                effective_model = model or str(config["model"])
                llm, native_tools, session_config = _build_warm_llm(
                    config, effective_model, session_root
                )
        except _WorkerShutdown:
            return 0
        except Exception as error:
            _send_control(
                control_out,
                {"event": "startup_error", "error": public_error(error, config)},
            )
            return 1

        _send_control(control_out, {"event": "ready", "pid": os.getpid()})
        try:
            while not state.shutdown_requested:
                raw_line = sys.stdin.readline()
                if raw_line == "":
                    break
                text = raw_line.strip()
                if not text:
                    continue
                try:
                    request = json.loads(text)
                except ValueError as error:
                    _send_control(
                        control_out,
                        {"event": "error", "error": f"Invalid JSON request: {error}"},
                    )
                    continue
                if not isinstance(request, dict):
                    _send_control(control_out, {"event": "error", "error": "Expected JSON object"})
                    continue
                cmd = request.get("cmd")
                if cmd == "shutdown":
                    break
                if cmd != "turn":
                    _send_control(control_out, {"event": "error", "error": f"Unknown cmd: {cmd}"})
                    continue
                req_model = request.get("model")
                if isinstance(req_model, str) and req_model and req_model != effective_model:
                    effective_model = req_model
                    llm, native_tools, session_config = _build_warm_llm(
                        config, effective_model, session_root
                    )
                turn_done = _execute_turn(
                    request,
                    state=state,
                    config=config,
                    cwd=resolved_cwd,
                    workspace=workspace,
                    project=project,
                    project_dir=project_dir,
                    session_root=session_root,
                    llm=llm,
                    native_tools=native_tools,
                    session_config=session_config,
                )
                _send_control(control_out, turn_done)
        except _WorkerShutdown:
            return 0
        finally:
            _kill_active_commands()
            browser = getattr(workspace, "_playwright_session", None)
            if browser is not None:
                browser.close()
    return 0


__all__ = ["serve_stdio"]
