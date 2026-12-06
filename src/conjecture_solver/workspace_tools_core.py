"""Core filesystem, shell, web, and skill tools for the built-in workspace agent."""

from __future__ import annotations

import contextlib
import json
import os
import signal
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import Any

from .workspace_paths import (
    ACTIVE_COMMANDS,
    STEER_INTERRUPT,
    FolderScopeCache,
    _resolve_agent_read_path,
    _resolve_agent_write_path,
    contained,
    emit_event,
    facade_attr,
)


def core_tools(
    root: Path,
    deadline: float,
    project: str | None = None,
    workspace: Any = None,
    *,
    turn_dir: Path | None = None,
) -> list[Any]:
    from smolagents import tool

    from .agent_skills import research_skills

    skills = research_skills()
    scope_cache = FolderScopeCache(root, project, workspace)

    @tool
    def read_skill(name: str, path: str = "SKILL.md", offset: int = 0) -> str:
        """Read an installed research skill or its reference/example file.

        Args:
            name: Skill name from AVAILABLE SIMJECTURE RESEARCH SKILLS.
            path: Relative resource inside that skill; defaults to SKILL.md.
            offset: Character offset; follow next_offset to read the complete resource.
        """
        resource = skills.read(name, path, max_chars=32000, offset=offset)
        emit_event("activity", state="working", label="Reading skill", detail=f"{name}/{path}")
        return json.dumps(resource)

    @tool
    def read_file(path: str, offset: int = 0, max_bytes: int = 64000) -> str:
        """Read a UTF-8 project file or list a directory.

        Args:
            path: Relative path in the working directory; use . to list files.
            offset: Byte offset for a file or entry offset for a directory.
            max_bytes: File page size, 1..256000; follow next_offset for more.
        """
        p = _resolve_agent_read_path(root, path, project, workspace, scope=scope_cache.get())
        if type(offset) is not int or offset < 0 or not 1 <= max_bytes <= 256000:
            raise ValueError("Choose a nonnegative offset and a bounded page size")
        if p.is_dir():
            entries = sorted(p.iterdir())
            selected = entries[offset : offset + 200]
            return json.dumps(
                dict(
                    entries=[x.name + ("/" if x.is_dir() else "") for x in selected],
                    next_offset=offset + len(selected)
                    if offset + len(selected) < len(entries)
                    else None,
                )
            )
        with p.open("rb") as stream:
            stream.seek(offset)
            block = stream.read(max_bytes + 3)
        from .review_assets import decode_page

        content, consumed = decode_page(block, max_bytes)
        if offset == 0 and consumed == p.stat().st_size:
            return content
        end = offset + consumed
        return json.dumps(
            dict(
                content=content,
                offset=offset,
                next_offset=end if end < p.stat().st_size else None,
                total_bytes=p.stat().st_size,
            )
        )

    @tool
    def write_file(path: str, content: str) -> str:
        """Write a UTF-8 project file, for example a simulation or analysis script.

        Args:
            path: Relative path in the working directory.
            content: Complete text to write.
        """
        p = _resolve_agent_write_path(root, path, project, workspace, scope=scope_cache.get())
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content)
        resolved_root = root.resolve()
        display_path = (
            p.relative_to(resolved_root).as_posix() if p.is_relative_to(resolved_root) else str(p)
        )
        emit_event(
            "file_edit",
            path=display_path,
            bytes=len(content.encode()),
        )
        return f"Saved {path} ({len(content)} characters)"

    @tool
    def terminal(command: str, timeout_seconds: int = 120) -> str:
        """Run a shell command on the execution machine in the project directory.
        Use it for analysis, environment setup, and invoking the lab client.

        Args:
            command: Shell command to execute.
            timeout_seconds: Maximum execution time, between 1 and 600 seconds.
        """
        remaining = deadline - time.time()
        if remaining <= 0:
            raise TimeoutError("The turn deadline has expired")
        timeout = min(max(1, timeout_seconds), 600, remaining)
        emit_event(
            "activity",
            state="running_command",
            label="Running a command",
            detail=command.splitlines()[0][:300],
        )
        if workspace is not None and project is not None:
            job = workspace.start_simulation(
                project,
                dict(
                    name=command.splitlines()[0][:70],
                    command=command,
                    timeout_seconds=timeout,
                    kind="command",
                    cwd=str(root.resolve()),
                ),
            )
            emit_event("command", id=job["id"], name=job["name"])
            steer_interrupt = facade_attr("STEER_INTERRUPT", STEER_INTERRUPT)
            try:
                from .web import jobs as web_jobs
                from .web.steering import has_pending_steering

                project_dir = (
                    workspace.directory(project) if hasattr(workspace, "directory") else None
                )
                while True:
                    if steer_interrupt.is_set() or has_pending_steering(
                        turn_dir, interrupt_only=True
                    ):
                        steer_interrupt.clear()
                        with contextlib.suppress(ValueError, OSError):
                            workspace.stop_simulation(project, job["id"])
                        return (
                            "Command interrupted by urgent direct user steering. "
                            "Apply the steering directive immediately."
                        )
                    if project_dir is not None:
                        poll_state = web_jobs.snapshot(project_dir, job["id"], summary=True)
                    else:
                        poll_state = workspace.simulation(project, job["id"])
                    if poll_state["status"] in web_jobs.TERMINAL:
                        result = (
                            web_jobs.snapshot(
                                project_dir, job["id"], include_files=False, summary=False
                            )
                            if project_dir is not None
                            else poll_state
                        )
                        return (
                            f"{result['status']} · exit code {result.get('returncode')}\n"
                            f"{result['output']}"
                        )
                    time.sleep(0.15)
            finally:
                with contextlib.suppress(ValueError, OSError):
                    workspace.stop_simulation(project, job["id"])
        environment = os.environ.copy()
        environment["PATH"] = (
            str(Path(sys.executable).parent) + os.pathsep + environment.get("PATH", "")
        )
        from .console_log import ConsoleLog
        from .web.jobs import tail

        logs = contained(root, f"tool_logs/{uuid.uuid4().hex}")
        logs.mkdir(parents=True)
        timed_out = False
        active_commands = facade_attr("ACTIVE_COMMANDS", ACTIVE_COMMANDS)
        with (
            (logs / "output.log").open("w+b", buffering=0) as output,
            subprocess.Popen(
                ["/bin/bash", "-c", command],
                cwd=root,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                env=environment,
                start_new_session=True,
            ) as child,
        ):
            console = ConsoleLog(child.stdout, output, logs)
            active_commands.add(child.pid)
            try:
                child.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                timed_out = True
            finally:
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(child.pid, signal.SIGKILL)
                child.wait()
                console.join()
                active_commands.discard(child.pid)
            if console.error:
                raise OSError(f"Could not retain tool output: {console.error}")
        label = "Command timed out." if timed_out else f"Exit code: {child.returncode}"
        return (
            label
            + "\n"
            + tail(logs / "output.log")
            + f"\nFull console and rotated archives: {logs.relative_to(root)}/"
        )

    @tool
    def fetch_page(url: str, offset: int = 0) -> str:
        """Fetch a public web page or textual resource for research, preserving its URL.

        Args:
            url: HTTP or HTTPS URL to retrieve.
            offset: Byte offset; follow next_offset to retrieve further pages.
        """
        import httpx

        from .review_assets import decode_page

        if not url.startswith(("https://", "http://")):
            raise ValueError("Use an HTTP or HTTPS URL")
        if type(offset) is not int or offset < 0:
            raise ValueError("Choose a nonnegative byte offset")
        with httpx.stream(
            "GET",
            url,
            headers={"Range": f"bytes={offset}-{offset + 100003}"},
            follow_redirects=True,
            timeout=30,
        ) as response:
            response.raise_for_status()
            body = b""
            skip = 0 if response.status_code == 206 else offset
            for chunk in response.iter_bytes(chunk_size=65536):
                removed = min(skip, len(chunk))
                skip -= removed
                body += chunk[removed:]
                if len(body) >= 100004:
                    break
        content, consumed = decode_page(body, 100000)
        return json.dumps(
            dict(
                url=url,
                content=content,
                offset=offset,
                next_offset=offset + consumed if len(body) > consumed else None,
            )
        )

    return [read_file, write_file, terminal, fetch_page, read_skill]
