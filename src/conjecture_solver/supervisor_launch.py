"""Process launch, stream monitoring, and usage accounting for AgentSupervisor."""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
from contextlib import suppress
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .autonomous_flags import unhobble_core_safe_enabled
from .interactive_flags import stable_add_dir_enabled
from .provider_retry import provider_failure
from .supervisor_io import (
    GROK_JUDGE_DISABLED_TOOLS,
    atomic_json,
    record_launch_usage,
    resolve_agent_supervisor_attr,
)

if TYPE_CHECKING:
    from .supervisor_io import AgentSupervisorHost


def _build_launch_command(
    supervisor: AgentSupervisorHost,
    directory: Path,
    work_directory: Path,
    prompt: str,
    *,
    backend: str,
    executable: str | None,
    provider_config: Any,
    model: str,
    effort: str | None,
    remaining: float,
    judge: bool,
) -> tuple[list[str], bool]:
    if backend == "builtin":
        command = [
            sys.executable,
            "-m",
            "conjecture_solver.workspace_agent",
            "--provider-config",
            str(provider_config),
            "--prompt-file",
            str(directory / "task.txt"),
            "--cwd",
            str(work_directory),
            "--model",
            model,
            "--wall-seconds",
            str(max(1, remaining)),
        ]
        if judge:
            command += ["--judge", "--review-root", str(supervisor.root)]
        elif supervisor.workflow == "frontier":
            command += ["--session-dir", str(supervisor.directory / "worker-session")]
            from .research_limits import operating_limits

            actions = operating_limits(supervisor.root)["worker_action_limit"]
            if actions is not None:
                command += ["--action-limit", str(actions)]
    elif backend in {"codex", "codex-glm"}:
        cursor = (
            supervisor.state.get("worker_cursor") if supervisor.workflow == "frontier" else None
        )
        command = [executable or backend, "exec"]
        if cursor and not judge:
            command += ["resume", str(cursor)]
        command += [
            "--model",
            model,
            "--json",
            "--skip-git-repo-check",
        ]
        if judge:
            command += ["--sandbox", "read-only", "--ephemeral"]
        else:
            command += ["--dangerously-bypass-approvals-and-sandbox"]
        command += [prompt]
        if effort:
            command[-1:-1] = ["-c", f'model_reasoning_effort="{effort}"']
    elif backend == "grok":
        command = [
            executable or backend,
            "--prompt-file",
            str(directory / "task.txt"),
            "--cwd",
            str(work_directory),
            "--model",
            model,
            "--output-format",
            "streaming-messages-json",
        ]
        can_resume = supervisor.workflow == "frontier" or getattr(
            supervisor.args, "interactive_activity", False
        )
        if not judge and supervisor.state.get("worker_cursor") and can_resume:
            command += ["--resume", str(supervisor.state["worker_cursor"])]
        if effort:
            command += ["--reasoning-effort", effort]
        if judge:
            command += [
                "--tools",
                "",
                "--disable-web-search",
                "--no-subagents",
                "--permission-mode",
                "dontAsk",
                "--deny",
                "*",
                "--disallowed-tools",
                GROK_JUDGE_DISABLED_TOOLS,
                "--max-turns",
                "1",
            ]
        else:
            command += ["--always-approve"]
            if getattr(supervisor.args, "interactive_activity", False):
                command += ["--include-partial-messages"]
    else:
        effective_prompt = prompt
        if len(prompt.encode("utf-8")) > 64000:
            task_path = directory / "task.txt"
            effective_prompt = (
                f"Read the complete prompt saved verbatim at {task_path} "
                "(using read_file across chunks/ByteOffset if needed) and follow every "
                "instruction, verification requirement, and JSON output schema in it exactly."
            )
        command = [
            executable or backend,
            "--print",
            effective_prompt,
            "--model",
            model,
            "--print-timeout",
            "0",
            "--output-format",
            "stream-json",
        ]
        if not judge:
            if stable_add_dir_enabled():
                add_dir = str(directory)
                try:
                    resolved_dir = directory.resolve()
                except OSError:
                    resolved_dir = directory
                configured = getattr(supervisor.args, "stable_add_dir", None)
                if configured:
                    try:
                        candidate = Path(str(configured)).resolve()
                        if resolved_dir.is_relative_to(candidate):
                            add_dir = str(candidate)
                    except OSError:
                        pass
                elif supervisor.workflow == "frontier":
                    try:
                        sup_dir = supervisor.directory.resolve()
                        if resolved_dir.is_relative_to(sup_dir):
                            add_dir = str(sup_dir)
                    except OSError:
                        pass
                try:
                    cwd_resolved = str(work_directory.resolve())
                except OSError:
                    cwd_resolved = str(work_directory)
                command += ["--dangerously-skip-permissions"]
                seen_add_dirs: set[str] = {cwd_resolved}
                if add_dir and add_dir not in seen_add_dirs:
                    command += ["--add-dir", add_dir]
                    seen_add_dirs.add(add_dir)
                for extra in getattr(supervisor.args, "extra_dirs", None) or ():
                    if not extra:
                        continue
                    extra_str = str(extra)
                    if extra_str not in seen_add_dirs:
                        command += ["--add-dir", extra_str]
                        seen_add_dirs.add(extra_str)
            else:
                command += ["--dangerously-skip-permissions", "--add-dir", str(directory)]
                for extra in getattr(supervisor.args, "extra_dirs", None) or ():
                    if extra and str(extra) != str(directory):
                        command += ["--add-dir", str(extra)]
            can_resume = supervisor.workflow == "frontier" or getattr(
                supervisor.args, "interactive_activity", False
            )
            if supervisor.state.get("worker_cursor") and can_resume:
                command += ["--conversation", str(supervisor.state["worker_cursor"])]
        else:
            command += ["--disable-slash-commands"]
            if supervisor.workflow == "frontier":
                command += ["--add-dir", str(supervisor.root)]
            if effective_prompt is not prompt:
                dir_in_root = False
                try:
                    dir_in_root = directory.resolve().is_relative_to(supervisor.root.resolve())
                except OSError:
                    dir_in_root = False
                if supervisor.workflow != "frontier" or not dir_in_root:
                    command += ["--add-dir", str(directory)]
    # Scientific cases can exceed the OS per-argument limit. Codex accepts
    # the same prompt via stdin; this changes transport, not its contents.
    prompt_on_stdin = backend in {"codex", "codex-glm"} and len(prompt.encode()) > 48000
    if prompt_on_stdin:
        command[-1] = "-"
    return command, prompt_on_stdin


def _consume_stream_activity(
    supervisor: AgentSupervisorHost,
    directory: Path,
    *,
    judge: bool,
    observed_bytes: int,
    stream_offset: int,
    pending_line: str,
) -> tuple[int, int, str]:
    size = (directory / "response.json").stat().st_size
    if size == observed_bytes:
        return observed_bytes, stream_offset, pending_line
    observed_bytes = size
    supervisor.state["last_activity_at"] = time.time()
    supervisor.state["output_bytes"] = size
    with (directory / "response.json").open() as stream:
        stream.seek(stream_offset)
        pending_line += stream.read(262144)
        stream_offset = stream.tell()
    lines = pending_line.split("\n")
    pending_line = lines.pop()
    for line in lines:
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if not isinstance(event, dict):
            continue
        item = event.get("item")
        if not isinstance(item, dict):
            continue
        kind = item.get("type")
        if not judge and kind in {"command_execution", "file_change", "web_search"}:
            label = {
                "command_execution": "Running a command",
                "file_change": "Editing experiment code",
                "web_search": "Searching the web",
            }[kind]
            supervisor.state["activity"] = (
                label if event.get("type") == "item.started" else "Agent working"
            )
    return observed_bytes, stream_offset, pending_line


def launch_process(
    supervisor: AgentSupervisorHost,
    directory: Path,
    prompt: str,
    *,
    judge: bool = False,
    director: bool = False,
) -> int:
    if director and not judge:
        raise ValueError("Director must use the read-only reviewer permissions")
    model = (getattr(supervisor.args, "director_model", None) if director else None) or (
        supervisor.args.judge_model if judge else supervisor.args.model
    )
    effort = (
        (getattr(supervisor.args, "director_reasoning_effort", None) if director else None)
        or (getattr(supervisor.args, "judge_reasoning_effort", None) if judge else None)
        or getattr(supervisor.args, "reasoning_effort", None)
    )
    unbounded = getattr(supervisor.args, "unbounded_interactive", False) and not judge
    state_deadline = supervisor.state.get("deadline")
    remaining = float("inf") if state_deadline is None else float(state_deadline) - time.time()
    launch_deadline: float | None = getattr(supervisor, "launch_deadline", None)
    if launch_deadline is not None:
        remaining = min(remaining, launch_deadline - time.time())
    duration = float("inf") if unbounded else min(float(supervisor.args.turn_seconds), remaining)
    if duration <= 0:
        return 124
    worker_backend = getattr(supervisor.args, "backend", "agy")
    backend = supervisor.review_backend() if judge else worker_backend
    if judge and (supervisor.root / "review_objects").is_dir():
        if unhobble_core_safe_enabled() and backend != "builtin":
            prompt += (
                f"\nRead-only review object store: {supervisor.root / 'review_objects'}. "
                "Source/packet references contain complete hashed files. Use native read-only "
                "file tools on paths under this store. Omitted content remains uninspected "
                "until retrieved; it is not absent evidence."
            )
        else:
            prompt += (
                f"\nRead-only review object store: {supervisor.root / 'review_objects'}. "
                "Source/packet references contain complete hashed files. Use native read-only "
                "file tools or read_review_asset with the reference SHA256 and byte offsets. "
                "Omitted content remains uninspected until retrieved; it is not absent evidence."
            )
    if (
        judge
        and backend == "agy"
        and (supervisor.workflow == "frontier" or len(prompt.encode("utf-8")) > 64000)
    ):
        from .study_knowledge import build_study_knowledge_mcp_spec

        has_kb_mcp = (
            supervisor.workflow == "frontier"
            and build_study_knowledge_mcp_spec(
                getattr(getattr(supervisor, "service", None), "manifest", None)
            )
            is not None
        )
        kb_clause = (
            " and read-only knowledge MCP tools (knowledge_search, knowledge_outline, "
            "knowledge_find_in_doc, knowledge_read, knowledge_status)"
            if has_kb_mcp
            else ""
        )
        prompt += (
            "\nFor AGY review, use only read-only inspection tools "
            f"(read_file, view_file, list_dir, find_by_name, grep_search){kb_clause}; "
            "do not call run_command or any file-editing tools."
        )
    (directory / "task.txt").write_text(prompt)
    executable = getattr(supervisor.args, "executable", worker_backend)
    provider_config = getattr(supervisor.args, "provider_config", None)
    if judge:
        from .agent_routes import review_route

        route = review_route(
            worker_backend,
            executable,
            provider_config,
            judge_backend=getattr(supervisor.args, "judge_backend", None),
            judge_executable=getattr(supervisor.args, "judge_executable", None),
            judge_provider_config=getattr(supervisor.args, "judge_provider_config", None),
        )
        executable, provider_config = route["executable"], route["provider_config"]
    work_directory = directory
    if not judge and supervisor.workflow == "frontier":
        work_directory = supervisor.directory / "research"
        work_directory.mkdir(exist_ok=True)
        if stable_add_dir_enabled():
            with suppress(OSError):
                work_directory = work_directory.resolve()
    from .supervisor_acp import try_launch_acp_turn

    acp_rc = try_launch_acp_turn(
        supervisor,
        directory,
        work_directory,
        prompt,
        backend=backend,
        executable=executable,
        model=model,
        effort=effort,
        judge=judge,
        unbounded=unbounded,
        duration=duration,
    )
    if acp_rc is not None:
        return acp_rc
    command, prompt_on_stdin = _build_launch_command(
        supervisor,
        directory,
        work_directory,
        prompt,
        backend=backend,
        executable=executable,
        provider_config=provider_config,
        model=model,
        effort=effort,
        remaining=remaining,
        judge=judge,
    )
    return _run_launched_child(
        supervisor,
        directory,
        work_directory,
        command,
        backend=backend,
        prompt_on_stdin=prompt_on_stdin,
        judge=judge,
        unbounded=unbounded,
        duration=duration,
    )


def _run_launched_child(
    supervisor: AgentSupervisorHost,
    directory: Path,
    work_directory: Path,
    command: list[str],
    *,
    backend: str,
    prompt_on_stdin: bool,
    judge: bool,
    unbounded: bool,
    duration: float,
) -> int:
    write_json = resolve_agent_supervisor_attr("atomic_json", atomic_json)
    with (
        (directory / "task.txt").open("r") as prompt_stream,
        (directory / "response.json").open("w") as out,
        (directory / "stderr.log").open("w") as err,
    ):
        provider_started = time.monotonic()
        child = subprocess.Popen(
            command,
            cwd=work_directory,
            stdout=out,
            stderr=err,
            start_new_session=True,
            stdin=prompt_stream if prompt_on_stdin else subprocess.DEVNULL,
        )
        supervisor.state["child_pid"] = child.pid
        if getattr(supervisor, "record_review_identity", False):
            from .mvp_launch import read_process_identity

            identity = read_process_identity(child.pid, command, run_directory=directory)
            if identity:
                write_json(directory / "child_identity.json", identity.model_dump(mode="json"))
        if backend == "builtin":
            supervisor.state["active_usage_directory"] = str(directory)
        supervisor.state["activity"] = (
            "Summarizing research journal"
            if judge and directory.name.startswith("journal-summary-")
            else "Reviewing evidence"
            if judge
            else "Agent working"
        )
        supervisor.state["last_activity_at"] = time.time()
        supervisor.save()
        supervisor.event(
            "judge_started" if judge else "worker_started",
            pid=child.pid,
            directory=str(directory),
        )
        worker_slice: float | None = getattr(supervisor, "worker_slice_seconds", None)
        slice_limit = (
            time.monotonic() + worker_slice if not judge and worker_slice else float("inf")
        )
        limit = time.monotonic() + duration
        turn_timed_out = False
        interruption_reason: str | None = None
        activity: tuple[tuple[int, int], ...] | None = None
        observed_bytes = 0
        stream_offset = 0
        pending_line = ""
        handoff_since: float | None = None
        try:
            while child.poll() is None:
                if not judge:
                    getattr(supervisor, "supervise_worker", lambda directory: None)(directory)
                observed_bytes, stream_offset, pending_line = _consume_stream_activity(
                    supervisor,
                    directory,
                    judge=judge,
                    observed_bytes=observed_bytes,
                    stream_offset=stream_offset,
                    pending_line=pending_line,
                )
                if not judge and supervisor.workflow == "frontier" and not unbounded:
                    paths = [directory / "response.json", supervisor.root / "action_journal.json"]
                    observed = tuple(
                        (p.stat().st_size, p.stat().st_mtime_ns) if p.exists() else (0, 0)
                        for p in paths
                    )
                    service = getattr(supervisor, "service", None)
                    active_work = bool(
                        getattr(service, "pending_swarm_work", lambda: False)()
                        or getattr(service, "has_active_experiments", lambda: False)()
                    )
                    if observed != activity or active_work:
                        activity = observed
                        limit = time.monotonic() + float(supervisor.args.turn_seconds)
                boundary = supervisor.boundary()
                steering_due = (
                    not judge and getattr(supervisor, "steering_requested", lambda: False)()
                )
                handoff = (
                    not judge
                    and getattr(supervisor, "worker_checkpoint_requested", lambda: False)()
                )
                handoff_grace = float(supervisor.handoff_grace_seconds)
                handoff_since = (handoff_since or time.monotonic()) if handoff else None
                handoff = (
                    handoff_since is not None
                    and time.monotonic() - handoff_since >= handoff_grace
                )
                current_launch_deadline: float | None = getattr(
                    supervisor, "launch_deadline", None
                )
                call_expired = (
                    current_launch_deadline is not None and time.time() >= current_launch_deadline
                )
                if (
                    boundary
                    or steering_due
                    or handoff
                    or call_expired
                    or time.monotonic() >= min(limit, slice_limit)
                ):
                    turn_timed_out = boundary is None and not steering_due
                    interruption_reason = (
                        "boundary"
                        if boundary
                        else "direct_steering"
                        if steering_due
                        else "review_handoff"
                        if handoff
                        else "absolute_call_boundary"
                        if call_expired
                        else "host_checkpoint"
                        if time.monotonic() >= slice_limit
                        else "inactivity"
                        if supervisor.workflow == "frontier"
                        else "turn_allowance"
                    )
                    os.killpg(child.pid, signal.SIGTERM)
                    try:
                        child.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        os.killpg(child.pid, signal.SIGKILL)
                    break
                poll_interval = (
                    min(0.2, float(supervisor.launch_poll_seconds))
                    if getattr(supervisor.args, "interactive_activity", False)
                    else float(supervisor.launch_poll_seconds)
                )
                wait_for = max(0.0, poll_interval)
                now_mono = time.monotonic()
                next_mono = min(limit, slice_limit)
                if handoff_since is not None:
                    next_mono = min(next_mono, handoff_since + handoff_grace)
                if next_mono < float("inf"):
                    wait_for = min(wait_for, max(0.0, next_mono - now_mono))
                if current_launch_deadline is not None:
                    wait_for = min(wait_for, max(0.0, current_launch_deadline - time.time()))
                deadline = supervisor.state.get("deadline")
                if deadline is not None:
                    wait_for = min(wait_for, max(0.0, float(deadline) - time.time()))
                try:
                    child.wait(timeout=wait_for)
                    break
                except subprocess.TimeoutExpired:
                    pass
            returncode = child.wait()
            if interruption_reason == "direct_steering":
                supervisor.event(
                    "worker_steered", duration_seconds=time.monotonic() - provider_started
                )
                return 0
            if turn_timed_out:
                supervisor.event(
                    "worker_turn_timeout",
                    duration_seconds=time.monotonic() - provider_started,
                    allowance_seconds=duration,
                    reason=interruption_reason,
                )
                return 124
            failure = provider_failure(directory, returncode)
            if failure and not supervisor.boundary():
                supervisor.state["failed_provider_turn_seconds"] = (
                    float(supervisor.state.get("failed_provider_turn_seconds", 0) or 0)
                    + time.monotonic()
                    - provider_started
                )
                raise failure
            return returncode
        finally:
            if child.poll() is None:
                os.killpg(child.pid, signal.SIGKILL)
                child.wait()
            record_launch_usage(
                supervisor,
                directory,
                backend,
                judge=judge,
                child_returncode=child.returncode,
                turn_timed_out=turn_timed_out,
                interruption_reason=interruption_reason,
            )
            supervisor.state.pop("child_pid", None)
            supervisor.state.pop("active_usage_directory", None)
            supervisor.save()
