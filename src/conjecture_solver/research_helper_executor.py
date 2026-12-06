"""Helper task execution and validated handoff completion."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import signal
import sys
import time as _stdlib_time
from contextlib import suppress
from pathlib import Path
from typing import Any

from .research_helper_models import HelperResult, output_path
from .research_helper_runtime import file_sha as sha
from .research_helper_runtime import (
    owned_alive as _default_owned_alive,
)
from .research_helper_runtime import (
    regular_file,
    supervisor_alive,
)
from .research_helper_runtime import (
    stop_native as _default_stop_native,
)
from .research_storage import dispatch_put as put


def _helpers_facade() -> Any:
    return sys.modules.get("conjecture_solver.research_helpers")


def _clock() -> Any:
    mod = _helpers_facade()
    return getattr(mod, "time", _stdlib_time) if mod is not None else _stdlib_time


def _owned_alive(identity: Any) -> bool:
    mod = _helpers_facade()
    fn = (
        getattr(mod, "owned_alive", _default_owned_alive)
        if mod is not None
        else _default_owned_alive
    )
    return bool(fn(identity))


def _stop_native(directory: Path) -> None:
    mod = _helpers_facade()
    fn = (
        getattr(mod, "stop_native", _default_stop_native)
        if mod is not None
        else _default_stop_native
    )
    fn(directory)


def finish_helper(
    service: Any,
    identifier: str,
    returncode: int,
    *,
    usage: dict[str, Any] | None = None,
    timed_out: bool = False,
) -> dict[str, Any]:
    """Validate explicit completion, freeze artifacts, then publish the terminal state."""
    clock = _clock()
    with service.lock():
        record = service._read("helper_tasks", identifier)
        work = service.root / record["workspace"]
        record.update(returncode=returncode, finished_at=clock.time(), usage=usage or {})
        try:
            if record.get("cancel_requested"):
                record["status"] = "cancelled"
            elif timed_out and returncode != 0:
                record["status"] = "timed_out"
            elif returncode:
                raise ValueError(f"Helper process failed with exit code {returncode}")
            else:
                handoff = work / "HELPER_RESULT.json"
                with regular_file(handoff, maximum=65536) as stream:
                    result = HelperResult.model_validate_json(stream.read(65537))
                if sha(work / "CONTEXT.json") != record["context_sha256"]:
                    raise ValueError("Helper changed its frozen context")
                if result.status == "completed" and not set(record["outputs"]) <= set(
                    result.artifacts
                ):
                    raise ValueError("Completed helper omitted required deliverables")
                if result.status == "blocked" and not result.unresolved:
                    raise ValueError("Blocked handoff must explain what remains unresolved")
                for name, expected in record["input_hashes"].items():
                    if sha(work / "inputs" / name) != expected:
                        raise ValueError("Helper changed its frozen context inputs")
                artifacts: dict[str, dict[str, Any]] = {}
                for name in result.artifacts:
                    source = work / output_path(name)
                    if source.is_symlink() or not source.resolve().is_relative_to(work.resolve()):
                        raise ValueError("Helper artifact escapes its private workspace")
                    if not source.is_file():
                        raise ValueError("Helper artifact is missing or not a regular file")
                    artifacts[name] = dict(bytes=source.stat().st_size)
                if (
                    sum(a["bytes"] for a in artifacts.values())
                    > service.storage_limits()["max_experiment_bytes"]
                ):
                    raise ValueError("Helper result exceeds the experiment storage allowance")
                for name, info in artifacts.items():
                    info["sha256"] = sha(work / name)
                    target = service.root / "helper_results" / identifier / name
                    target.parent.mkdir(parents=True, exist_ok=True)
                    with regular_file(work / name) as src, target.open("wb") as dst:
                        shutil.copyfileobj(src, dst)
                    if sha(target) != info["sha256"]:
                        raise ValueError("Helper output changed during handoff")
                    target.chmod(0o444)
                record.update(
                    status=result.status, result=dict(result.model_dump(), artifacts=artifacts)
                )
        except (OSError, ValueError) as error:
            record.update(status="failed", error=str(error))
        put(service.root / "helper_tasks" / f"{identifier}.json", record)
    service.reconcile_helpers()
    return record


def execute_helper(root: str | Path, identifier: str) -> None:
    from .agent_skills import skill_context
    from .agent_supervisor import AgentSupervisor
    from .provider_retry import (
        ProviderFailure,
        jittered_retry_delay,
        provider_cooldown_remaining,
        record_provider_cooldown,
    )
    from .research_service import ResearchService

    clock = _clock()
    service = ResearchService(root)
    with service.lock():
        record = service._read("helper_tasks", identifier)
        if record["status"] != "queued" or record.get("cancel_requested"):
            return
        identity = record.get("process_identity")
        if not identity or identity["pid"] != os.getpid() or not _owned_alive(identity):
            return  # Dispatcher died before committing ownership; queued work can retry.
        record.update(status="running", started_at=clock.time())
        put(service.root / "helper_tasks" / f"{identifier}.json", record)
    directory = service.root / "helpers" / identifier
    options = json.loads((directory / "launch.json").read_text())
    parent_control = options.pop("parent_control", None)
    options.pop("supervisor_boot_id", None)
    options.pop("supervisor_run_id", None)
    options.pop("supervisor_process_identity", None)
    supervisor_record = options.pop(
        "supervisor_record", str(service.root / "operator_input" / "supervisor.json")
    )
    supervisor_record_path = Path(supervisor_record) if supervisor_record else None
    args = argparse.Namespace(
        **options,
        campaign=service.root,
        state_dir=directory,
        workflow="frontier",
        wall_seconds=record["timeout_seconds"],
        turn_seconds=record["timeout_seconds"],
    )

    class HelperRunner(AgentSupervisor):
        record_review_identity: bool

        def boundary(self) -> str | None:
            if parent_control and Path(parent_control).is_file():
                with suppress(OSError, ValueError):
                    control = json.loads(Path(parent_control).read_text())
                    if control.get("command") in {"pause", "cancel"}:
                        self.cancelled = True
            if not supervisor_alive(supervisor_record_path):
                self.cancelled = True
            return super().boundary()

    runner = HelperRunner(args)
    runner.state["deadline"] = record["deadline"]
    runner.record_review_identity = True
    signal.signal(signal.SIGTERM, lambda *_: setattr(runner, "cancelled", True))
    prompt = f"""You are a temporary research helper assigned by the director.
Read CONTEXT.json and the files under inputs/ before working. They carry the
requesting worker's question, context, scientific requirements and evidence.
Your assignment: {record["task"]}
Completion criteria: {record["completion_criteria"]}
Required deliverables: {json.dumps(record["outputs"])}
Work only in {directory / "research"}. Preserve inputs/. Write separate output
files; never edit the parent worker's workspace or campaign records. You may
write code and run bounded local checks. Production simulations and scientific
acceptance remain with the parent worker's recorded workflow. Do not launch
additional agents or daemonize/detach subprocesses. Return source/analysis
artifacts for the parent to inspect.
{skill_context()}
Before exiting, write HELPER_RESULT.json matching this schema:
{json.dumps(HelperResult.model_json_schema())}
Use completed only when the specified deliverables and criteria are met; list
the checks actually performed and remaining limitations. Otherwise use blocked
and explain the obstacle. Process exit or saying 'done' is not a handoff.
Time remaining: {max(0, record["deadline"] - _clock().time()):.0f} seconds.
"""
    returncode = 1
    try:
        for attempt in range(1, 4):
            cooldown = provider_cooldown_remaining(service.root)
            if cooldown["fatal"]:
                break
            if cooldown["remaining_seconds"] > 0:
                wait_until = min(record["deadline"], cooldown["retry_after"])
                while _clock().time() < wait_until and not runner.boundary():
                    _clock().sleep(min(0.2, max(0.0, wait_until - _clock().time())))
            if runner.boundary() or _clock().time() >= record["deadline"]:
                expired = _clock().time() >= record["deadline"] and not runner.cancelled
                returncode = 124 if expired else 1
                break
            turn = directory / f"turn-{attempt:05d}"
            turn.mkdir(exist_ok=True)
            try:
                returncode = runner.launch(turn, prompt)
                break
            except ProviderFailure as error:
                returncode = error.returncode if error.returncode is not None else 1
                if not error.retryable:
                    record_provider_cooldown(
                        service.root,
                        delay_seconds=0.0,
                        category=error.category,
                        source=f"helper:{identifier}",
                    )
                    break
                delay = jittered_retry_delay(attempt, retry_after=error.retry_after)
                if error.rate_limited or error.category == "rate_limit":
                    record_provider_cooldown(
                        service.root,
                        delay_seconds=delay,
                        category="rate_limit",
                        source=f"helper:{identifier}",
                    )
                if attempt >= 3 or runner.boundary() or _clock().time() >= record["deadline"]:
                    break
                shared = provider_cooldown_remaining(service.root)
                wait_until = min(
                    record["deadline"],
                    max(_clock().time() + delay, shared["retry_after"]),
                )
                while _clock().time() < wait_until and not runner.boundary():
                    _clock().sleep(min(0.2, max(0.0, wait_until - _clock().time())))
    finally:
        _stop_native(directory)
        if runner.cancelled:
            with service.lock():
                current = service._read("helper_tasks", identifier)
                current["cancel_requested"] = True
                put(service.root / "helper_tasks" / f"{identifier}.json", current)
        mod = _helpers_facade()
        finish_fn = (
            getattr(mod, "finish_helper", finish_helper) if mod is not None else finish_helper
        )
        finish_fn(
            service,
            identifier,
            returncode,
            timed_out=(
                returncode == 124 or (returncode != 0 and _clock().time() >= record["deadline"])
            ),
            usage={k: v for k, v in runner.state.items() if k.startswith("usage_")},
        )
