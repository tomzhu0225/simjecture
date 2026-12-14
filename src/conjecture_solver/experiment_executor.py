"""Shared, bounded numerical execution for local and SSH workers."""

import math
import os
import signal
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from .mvp_agent import BubblewrapSandbox, MVPAgentConfig, MVPArtifactInput
from .mvp_skills import MVPCapabilityRegistry


def _monitor_heartbeat_seconds() -> float:
    raw = os.environ.get("SIMJECTURE_MONITOR_HEARTBEAT_SECONDS")
    if raw is None or not raw.strip():
        return 5.0
    try:
        value = float(raw)
    except ValueError:
        return 5.0
    if not math.isfinite(value) or value <= 0:
        return 5.0
    return max(0.05, value)


@contextmanager
def _retain_partial_on_term(cancel_check=None):
    interrupted = [False]
    previous = None
    if threading.current_thread() is threading.main_thread():

        def retain(signum, frame):
            interrupted[0] = True
            if callable(previous):
                previous(signum, frame)

        previous = signal.signal(signal.SIGTERM, retain)
    try:
        yield lambda: interrupted[0] or bool(cancel_check and cancel_check())
    finally:
        if previous is not None:
            signal.signal(signal.SIGTERM, previous)


def execute_frozen(workspace, binding, outputs, *, cancel_check=None, **kwargs):
    with _retain_partial_on_term(cancel_check) as check:
        return _execute_frozen(workspace, binding, outputs, cancel_check=check, **kwargs)


def _execute_frozen(
    workspace,
    binding,
    outputs,
    *,
    timeout,
    execution_backend,
    capabilities=None,
    max_workspace_bytes=4 * 1024**3,
    max_memory_bytes=4 * 1024**3,
    gpu_ids=None,
    cpus=None,
    cancel_check=None,
    progress_callback=None,
    monitor=None,
    auto_outputs: bool = False,
):
    from .research_audit import output_findings
    from .research_service import sha

    workspace = Path(workspace)
    capability = binding.get("worker_capability", binding["capability"])
    registry = (
        MVPCapabilityRegistry.discover(capabilities, names=(capability,))
        if capability and capabilities else MVPCapabilityRegistry()
    )
    if capability and registry.get(capability).contract_hash != binding["runtime_sha256"]:
        raise ValueError("Runtime changed before execution")
    sandbox = BubblewrapSandbox(
        workspace,
        MVPAgentConfig(
            execution_backend=execution_backend,
            max_command_seconds=timeout,
            max_workspace_bytes=max_workspace_bytes,
            max_file_bytes=max_workspace_bytes,
            max_memory_bytes=max_memory_bytes,
            command_heartbeat_seconds=_monitor_heartbeat_seconds() if monitor else 30,
        ),
        registry,
    )
    sandbox_runtime: Any = sandbox
    sandbox_runtime.assigned_gpu_ids = gpu_ids
    sandbox_runtime.assigned_cpus = cpus
    sandbox_runtime.cancel_check = cancel_check

    def progress(event):
        from .research_control import read_monitor

        update = {"execution_heartbeat": dict(**event, observed_at=time.time())}
        if monitor:
            view = getattr(sandbox, "live_workspace", workspace)
            update["telemetry"] = read_monitor(
                view if Path(view).exists() else workspace,
                monitor,
                event["elapsed_wall_seconds"],
            )
        if progress_callback:
            progress_callback(update)

    command = tuple([binding["source"], *binding["args"]])
    input_artifacts = tuple(
        MVPArtifactInput(path=p, sha256=h)
        for p, h in binding["inputs"].items()
        if p != binding["source"]
    )
    progress({"elapsed_wall_seconds": 0.0})
    if capability:
        result = sandbox.run_capability(
            capability,
            command,
            input_artifacts=input_artifacts,
            program_path=binding["source"],
            program_sha256=binding["inputs"][binding["source"]],
            timeout_seconds=timeout,
            progress_callback=progress,
        )
    else:
        result = sandbox.run_python(
            command,
            input_artifacts=input_artifacts,
            program_path=binding["source"],
            program_sha256=binding["inputs"][binding["source"]],
            timeout_seconds=timeout,
            progress_callback=progress,
        )
    progress({"elapsed_wall_seconds": result.wall_seconds})
    artifacts = {
        str(p.relative_to(workspace)): {"sha256": sha(p), "bytes": p.stat().st_size}
        for p in sorted(workspace.rglob("*"))
        if p.is_file() and not p.is_symlink()
    }
    if auto_outputs:
        effective_outputs = [
            p
            for p in sorted(artifacts)
            if p not in binding["inputs"]
            and not p.startswith("__pycache__/")
            and not p.endswith(".pyc")
        ]
        absent: list[str] = []
    else:
        effective_outputs = list(outputs)
        absent = [p for p in effective_outputs if p not in artifacts]
    mutated = [
        p
        for p, checksum in binding["inputs"].items()
        if artifacts.get(p, {}).get("sha256") != checksum
    ]
    success = (
        not mutated
        and result.returncode == 0
        and not result.timed_out
        and not result.cancelled
        and not result.workspace_exceeded
        and not absent
    )
    return {
        "execution": result.model_dump(mode="json")
        | {"executor_sha256": sha(Path(__file__)),
           "resource_limits": {"max_file_bytes": max_workspace_bytes,
                              "max_workspace_bytes": max_workspace_bytes,
                              "max_memory_bytes": max_memory_bytes}},
        **({"outputs": effective_outputs} if auto_outputs else {}),
        "artifacts": artifacts,
        "missing_outputs": absent,
        "input_mutations": mutated,
        "output_findings": output_findings(workspace, effective_outputs),
        "scientific_status": "unreviewed",
        "status": "cancelled" if result.cancelled else "succeeded" if success else "failed",
    }
