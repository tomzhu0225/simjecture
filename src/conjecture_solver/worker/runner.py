"""Job submission, bounded execution lifecycle, progress updates, and cancellation."""

from __future__ import annotations

import subprocess
import sys
from collections.abc import Mapping
from contextlib import suppress
from typing import Any

from ..worker_protocol import TERMINAL, Experiment, checksum, contained
from .store import (
    WorkerHost,
    find_capability,
    worker_load,
    worker_lock,
    worker_put,
    worker_subprocess,
    worker_time,
)


def submit(worker: WorkerHost, identifier: str) -> dict[str, Any]:
    from .. import mvp_launch

    job_dir = worker.directory(identifier)
    with worker_lock(worker.root):
        record: dict[str, Any] = worker_load(job_dir / "state.json")
        if record["status"] != "staging":
            return record
        spec = Experiment.model_validate(worker_load(job_dir / "request.json"))
        for name, digest in spec.binding["inputs"].items():
            if checksum(contained(job_dir / "workspace", name)) != digest:
                raise ValueError("Inputs incomplete or changed")
        if spec.deadline <= worker_time().time():
            record.update(status="timed_out", finished_at=worker_time().time())
            worker_put(job_dir / "state.json", record)
            return record
        record.update(status="queued", submitted_at=worker_time().time())
        command = [
            sys.executable,
            "-m",
            "conjecture_solver.execution_worker",
            "--root",
            str(worker.root),
            "--execute",
            identifier,
        ]
        with (job_dir / "worker.log").open("a") as log:
            child = worker_subprocess().Popen(
                command,
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=log,
                start_new_session=True,
            )
        identity = mvp_launch.read_process_identity(child.pid, argv=command)
        record["process"] = identity.model_dump(mode="json") if identity else None
        worker_put(job_dir / "state.json", record)
    return record


def execute(worker: WorkerHost, identifier: str) -> None:
    from ..experiment_executor import execute_frozen

    while True:
        record, reserved = worker._reserve(identifier)
        if record["status"] in TERMINAL or record["status"] == "cancelling":
            return
        if reserved:
            break
        worker_time().sleep(0.2)
    job_dir = worker.directory(identifier)
    spec = Experiment.model_validate(worker_load(job_dir / "request.json"))
    try:
        capability = spec.binding.get("worker_capability") or spec.binding.get("capability")
        cap_root: str | None = None
        if capability:
            cap_root, runtime = find_capability(worker, capability)
            if runtime.contract_hash != spec.binding["runtime_sha256"]:
                raise ValueError("Frozen worker capability changed")
        remaining = min(spec.timeout, spec.deadline - worker_time().time())
        if remaining <= 0:
            record.update(status="timed_out")
        else:
            cfg = worker.config
            record.update(
                execute_frozen(
                    job_dir / "workspace",
                    spec.binding,
                    spec.outputs,
                    timeout=remaining,
                    execution_backend=cfg.execution_backend,
                    capabilities=cap_root,
                    max_workspace_bytes=spec.workspace_bytes,
                    max_memory_bytes=spec.resources.memory_mb * 1024**2,
                    gpu_ids=record["assigned_gpu_ids"],
                    cpus=spec.resources.cpus,
                    monitor=spec.monitor.model_dump(mode="json") if spec.monitor else None,
                    progress_callback=lambda event: worker._execution_progress(identifier, event),
                )
            )
            if record.get("execution", {}).get("timed_out"):
                record["status"] = "timed_out"
    except Exception as error:
        record.update(status="failed", error=str(error))
    record["finished_at"] = worker_time().time()
    with worker_lock(worker.root):
        current = worker_load(job_dir / "state.json")
        for key in ("telemetry", "execution_heartbeat"):
            if key in current:
                record[key] = current[key]
        if current["status"] in {"cancelling", "cancelled", "timed_out"}:
            # The cancelled executor may still have harvested native data.
            for key in (
                "execution",
                "artifacts",
                "missing_outputs",
                "input_mutations",
                "output_findings",
            ):
                if key in record:
                    current[key] = record[key]
            worker_put(job_dir / "state.json", current)
            return
        worker_put(job_dir / "state.json", record)


def execution_progress(
    worker: WorkerHost,
    identifier: str,
    event: Mapping[str, Any],
) -> None:
    with worker_lock(worker.root):
        path = worker.directory(identifier) / "state.json"
        current = worker_load(path)
        if current.get("status") == "running":
            current.update(event)
            worker_put(path, current)


def cancel(worker: WorkerHost, identifier: str, reason: str = "operator") -> dict[str, Any]:
    import psutil

    from .. import mvp_launch

    if reason not in {"operator", "deadline"}:
        raise ValueError("Unknown cancellation reason")
    terminal = "timed_out" if reason == "deadline" else "cancelled"

    with worker_lock(worker.root):
        path = worker.directory(identifier)
        record: dict[str, Any] = worker_load(path / "state.json")
        if not record:
            path.mkdir(parents=True, exist_ok=True)
            record = {"id": identifier, "status": terminal, "finished_at": worker_time().time()}
            worker_put(path / "state.json", record)
            return record
        if record["status"] in TERMINAL:
            return record
        identity = record.get("process")
        processes: list[psutil.Process] = []
        seen_pids: set[int] = set()

        def _track(proc: psutil.Process) -> None:
            if proc.pid not in seen_pids:
                seen_pids.add(proc.pid)
                processes.append(proc)

        owner_pid = identity.get("pid") if identity else None
        for saved in record.get("cancellation_processes", []):
            if mvp_launch.process_identity_matches(
                mvp_launch.ProcessIdentity.model_validate(saved)
            ):
                with suppress(psutil.NoSuchProcess, psutil.AccessDenied):
                    _track(psutil.Process(saved["pid"]))
        if identity and mvp_launch.process_identity_matches(
            mvp_launch.ProcessIdentity.model_validate(identity)
        ):
            with suppress(psutil.NoSuchProcess, psutil.AccessDenied):
                owner = psutil.Process(identity["pid"])
                for child in owner.children(recursive=True):
                    _track(child)
                _track(owner)
        record.update(
            status="cancelling",
            cancellation_reason=reason,
            cancellation_confirmed=False,
            cancellation_grace_until=worker_time().time() + 60,
            cancellation_processes=[
                p.model_dump(mode="json")
                for proc in processes
                if (p := mvp_launch.read_process_identity(proc.pid)) is not None
            ],
        )
        worker_put(path / "state.json", record)
        for process in processes:
            with suppress(psutil.NoSuchProcess, psutil.AccessDenied):
                process.terminate()
        # Stop numerical descendants promptly; let their executor harvest
        # partial data and finish its receipt after this lock is released.
        descendants = [p for p in processes if p.pid != owner_pid]
        _gone, alive = psutil.wait_procs(descendants, timeout=3)
        for process in alive:
            with suppress(psutil.NoSuchProcess, psutil.AccessDenied):
                process.kill()
        psutil.wait_procs(alive, timeout=2)
        if not any(
            mvp_launch.process_identity_matches(mvp_launch.ProcessIdentity.model_validate(p))
            for p in record["cancellation_processes"]
        ):
            record.update(
                status=terminal,
                finished_at=worker_time().time(),
                cancellation_confirmed=True,
            )
        worker_put(path / "state.json", record)
    return record
