"""Built-in agent transport using Hugging Face smolagents, shared by chat and studies.

This is a cooperative local agent, like the supported external CLIs. Numerical
evidence still goes through ResearchService. API reviewers can read only recorded review assets.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import signal
from pathlib import Path

from .session_title import EMPTY_AGENT_REPLY, extract_and_strip_session_title
from .workspace_external import run_external
from .workspace_model import model_for as model_for
from .workspace_model import read_provider
from .workspace_model import require_runtime as require_runtime
from .workspace_paths import (
    ACTIVE_COMMANDS,
    STEER_INTERRUPT,
    _save_brief_with_inherited_fallback,
    emit,
    public_error,
)
from .workspace_paths import _agent_folder_scope as _agent_folder_scope
from .workspace_paths import _check_no_symlink_escape as _check_no_symlink_escape
from .workspace_paths import _resolve_agent_read_path as _resolve_agent_read_path
from .workspace_paths import _resolve_agent_write_path as _resolve_agent_write_path
from .workspace_paths import contained as contained
from .workspace_paths import readable_study_path as readable_study_path
from .workspace_runner import agent_tools as agent_tools
from .workspace_runner import run_agent

__all__ = [
    "ACTIVE_COMMANDS",
    "STEER_INTERRUPT",
    "agent_tools",
    "contained",
    "emit",
    "interrupted_turn_summary",
    "main",
    "model_for",
    "public_error",
    "read_provider",
    "readable_study_path",
    "require_runtime",
    "run_agent",
    "run_external",
    "signal",
]


def interrupted_turn_summary(
    directory: Path, turn: Path, seconds: float | None, *, timed_out: bool
) -> str:
    """Summarize saved conversation files and active simulations after an interruption."""
    from .web.jobs import list_jobs

    reason = (
        f"The agent reached its {(seconds or 0) / 60:g}-minute turn limit."
        if timed_out
        else "The agent turn was stopped."
    )
    jobs = [j for j in list_jobs(directory, summary=True) if j.get("source_turn") == turn.name]
    files = [p for p in (directory / "files").rglob("*") if p.is_file() and not p.is_symlink()]
    file_label = "1 file" if len(files) == 1 else f"{len(files)} files"
    if jobs:
        bullets = "\n".join(f"- {j['name']}: {j['status']}" for j in jobs)
        return (
            f"{reason} Running simulations continue on their own schedules:\n\n"
            f"{bullets}\n\n"
            f"Saved {file_label} in conversation files. Send a message to continue."
        )
    return (
        f"{reason} Your saved conversation files are intact ({file_label}). "
        "Send a message to continue."
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--provider-config", required=True)
    parser.add_argument("--prompt-file", type=Path, required=False, default=None)
    parser.add_argument("--cwd", type=Path, required=True)
    parser.add_argument("--model")
    parser.add_argument("--wall-seconds", type=float, default=None)
    parser.add_argument("--judge", action="store_true")
    parser.add_argument("--workspace", type=Path)
    parser.add_argument("--project")
    parser.add_argument("--session-dir", type=Path)
    parser.add_argument("--action-limit", type=int)
    parser.add_argument("--review-root", type=Path)
    parser.add_argument("--turn-dir", type=Path)
    parser.add_argument("--swarm-dir", type=Path)
    parser.add_argument("--swarm-member")
    parser.add_argument("--swarm-role")
    parser.add_argument("--serve-stdio", action="store_true")
    args = parser.parse_args(argv)
    if args.serve_stdio:
        from .workspace_stdio_worker import serve_stdio

        return serve_stdio(
            provider_config=args.provider_config,
            cwd=args.cwd.resolve(),
            workspace_root=args.workspace,
            project=args.project,
            model=args.model,
        )
    if args.prompt_file is None:
        parser.error("the following arguments are required: --prompt-file")
    config = read_provider(args.provider_config, api_only=args.judge)
    workspace = None
    if args.workspace:
        from .web.workspace import Workspace

        workspace = Workspace(args.workspace)
    project_dir = (
        workspace.directory(args.project)
        if (workspace and args.project)
        else args.cwd.resolve().parent
    )
    scratch_dir = (
        (project_dir / "files").resolve()
        if (workspace and args.project)
        else args.cwd.resolve()
    )
    turn_dir = args.turn_dir or (args.prompt_file.parent if workspace and args.project else None)
    clean_completion = False
    try:

        def expired(signum: int, *_: object) -> None:
            summary = (
                interrupted_turn_summary(
                    project_dir,
                    args.prompt_file.parent,
                    args.wall_seconds,
                    timed_out=signum == signal.SIGALRM,
                )
                if workspace and args.project
                else ("Agent time budget reached" if signum == signal.SIGALRM else "Agent stopped")
            )
            raise KeyboardInterrupt(summary)

        def on_steer_interrupt(*_: object) -> None:
            STEER_INTERRUPT.set()

        signal.signal(signal.SIGALRM, expired)
        signal.signal(signal.SIGTERM, expired)
        signal.signal(signal.SIGINT, expired)
        if hasattr(signal, "SIGUSR1"):
            signal.signal(signal.SIGUSR1, on_steer_interrupt)
            if turn_dir is not None:
                from .web.steering import mark_sigusr1_ready

                mark_sigusr1_ready(turn_dir)
        if args.wall_seconds is not None:
            signal.alarm(max(1, int(args.wall_seconds)))
        if config.get("backend", "builtin") != "builtin":
            brief = scratch_dir / "STUDY_BRIEF.json"
            before_brief = (
                brief.read_bytes() if brief.is_file() and not brief.is_symlink() else None
            )
            answer = run_external(
                args.prompt_file.read_text(),
                args.cwd.resolve(),
                config,
                turn_dir or args.prompt_file.parent,
                workspace,
                wall_seconds=args.wall_seconds,
                project=args.project,
                session_dir=args.session_dir,
            )
            extracted_title, answer = extract_and_strip_session_title(answer)
            after_brief = (
                brief.read_bytes() if brief.is_file() and not brief.is_symlink() else None
            )
            if workspace and after_brief is not None and after_brief != before_brief:
                _, note = _save_brief_with_inherited_fallback(
                    workspace, args.project, json.loads(after_brief.decode())
                )
                if note:
                    answer += f"\n\n{note}"
        else:
            answer = run_agent(
                args.prompt_file.read_text(),
                args.cwd.resolve(),
                config,
                model=args.model,
                wall_seconds=args.wall_seconds,
                judge=args.judge,
                project=args.project,
                workspace=workspace,
                session_dir=args.session_dir,
                action_limit=args.action_limit,
                review_root=args.review_root,
                turn_dir=turn_dir,
                swarm_dir=args.swarm_dir,
                swarm_member=args.swarm_member,
                swarm_role=args.swarm_role,
            )
            extracted_title, answer = extract_and_strip_session_title(answer)
        if not answer.strip():
            raise ValueError(EMPTY_AGENT_REPLY)
        if workspace and args.project:
            with contextlib.suppress(OSError, ValueError):
                workspace.finalize_turn_title(
                    args.project,
                    extracted_title=extracted_title,
                    turn_dir=turn_dir,
                    is_error=False,
                )
        clean_completion = True
        emit("result", subtype="success", result=answer)
        return 0
    except Exception as error:
        emit("result", subtype="error", is_error=True, result=public_error(error, config))
        return 1
    except KeyboardInterrupt as error:
        emit("result", subtype="error", is_error=True, result=str(error))
        return 124
    finally:
        if turn_dir is not None:
            from .web.steering import clear_sigusr1_ready

            clear_sigusr1_ready(turn_dir)
        signal.alarm(0)
        for pid in ACTIVE_COMMANDS.copy():
            with contextlib.suppress(ProcessLookupError):
                os.killpg(pid, signal.SIGKILL)
        if workspace and args.project:
            with contextlib.suppress(OSError, ValueError):
                workspace.write_conversation(args.project)
            if clean_completion:
                with contextlib.suppress(OSError, ValueError):
                    workspace.dispatch_queued_steering(args.project, excluding_pid=os.getpid())


if __name__ == "__main__":
    raise SystemExit(main())
