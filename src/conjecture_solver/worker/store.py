"""Worker state store, job reconciliation, resource reservation, and code digest."""

from __future__ import annotations

import hashlib
import os
import re
import subprocess as _subprocess
import sys
import time as _time
import uuid
from collections.abc import Mapping
from contextlib import AbstractContextManager, suppress
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

from .. import worker_protocol as _protocol
from ..worker_protocol import (
    ACTIVE,
    CHUNK_BYTES,
    PROTOCOL,
    TERMINAL,
    Experiment,
    WorkerConfig,
    checksum,
    contained,
    fingerprint,
)

if TYPE_CHECKING:
    from ..mvp_skills import MVPCapabilityInstallation, MVPCapabilityRegistry

_FACADE_MODULE = "conjecture_solver.execution_worker"
_JOB_ID_RE = re.compile(r"job_[a-f0-9]{40}")


class WorkerHost(Protocol):
    """Structural interface implemented by the ``execution_worker.Worker`` facade."""

    root: Path

    @property
    def config(self) -> WorkerConfig: ...

    def configure(self, config: Mapping[str, Any] | WorkerConfig) -> dict[str, Any]: ...
    def registry(self) -> MVPCapabilityRegistry: ...
    def probe(self) -> dict[str, Any]: ...
    def directory(self, identifier: object) -> Path: ...
    def jobs(self) -> list[dict[str, Any]]: ...
    def create(self, specification: Mapping[str, Any] | Experiment) -> dict[str, Any]: ...
    def stage(
        self,
        identifier: str,
        name: str,
        offset: int,
        data: str,
        final: bool = False,
    ) -> dict[str, Any]: ...
    def stage_artifact(self, identifier: str, name: str) -> dict[str, Any]: ...
    def submit(self, identifier: str) -> dict[str, Any]: ...
    def _reconcile_locked(
        self, records: list[dict[str, Any]] | None = None
    ) -> list[dict[str, Any]]: ...
    def status(self, identifier: str | None = None) -> dict[str, Any]: ...
    def heartbeat(self) -> dict[str, Any]: ...
    def suggest_configuration(self) -> dict[str, Any]: ...
    def _reserve(self, identifier: str) -> tuple[dict[str, Any], bool]: ...
    def execute(self, identifier: str) -> None: ...
    def _execution_progress(self, identifier: str, event: Mapping[str, Any]) -> None: ...
    def cancel(self, identifier: str, reason: str = "operator") -> dict[str, Any]: ...
    def fetch(
        self,
        identifier: str,
        name: str,
        offset: int = 0,
        length: int = CHUNK_BYTES,
    ) -> dict[str, Any]: ...
    def read_instrument(
        self,
        capability: str,
        root: str = "runtime",
        path: str = ".",
        max_bytes: int = 16000,
        offset: int = 0,
    ) -> dict[str, Any]: ...


def _facade_attr(name: str, default: Any) -> Any:
    """Resolve a module binding on ``execution_worker`` so test patches propagate."""
    module = sys.modules.get(_FACADE_MODULE)
    if module is None:
        main_module = sys.modules.get("__main__")
        spec = getattr(main_module, "__spec__", None)
        if main_module is not None and getattr(spec, "name", None) == _FACADE_MODULE:
            module = main_module
    return getattr(module, name, default) if module is not None else default


def worker_time() -> Any:
    return _facade_attr("time", _time)


def worker_subprocess() -> Any:
    return _facade_attr("subprocess", _subprocess)


def worker_load(path: str | Path, default: Any = None) -> Any:
    loader = _facade_attr("load", _protocol.load)
    return loader(path) if default is None else loader(path, default)


def worker_put(path: str | Path, value: Any) -> None:
    writer = _facade_attr("put", _protocol.put)
    writer(path, value)


def worker_private_put(path: str | Path, value: Any) -> None:
    writer = _facade_attr("private_put", _protocol.private_put)
    writer(path, value)


def worker_lock(root: str | Path) -> AbstractContextManager[None]:
    locker = _facade_attr("lock", _protocol.lock)
    return locker(root)


def worker_code_sha256() -> str:
    """Compute a deterministic SHA-256 across execution_worker.py and worker/*.py."""
    worker_dir = Path(__file__).resolve().parent
    package_dir = worker_dir.parent
    facade = package_dir / "execution_worker.py"
    if not facade.is_file():
        raise ValueError("Worker facade source file is unavailable")
    candidates: list[Path] = [facade]
    for path in sorted(worker_dir.rglob("*.py")):
        relative = path.relative_to(package_dir)
        if "__pycache__" in relative.parts or not path.is_file():
            continue
        candidates.append(path)
    candidates.sort(key=lambda path: path.relative_to(package_dir).as_posix())
    digest = hashlib.sha256()
    for path in candidates:
        relative_posix = path.relative_to(package_dir).as_posix()
        digest.update(relative_posix.encode("utf-8") + b"\0")
        digest.update(bytes.fromhex(checksum(path)))
    return digest.hexdigest()


def configure(
    worker: WorkerHost,
    config_data: Mapping[str, Any] | WorkerConfig,
) -> dict[str, Any]:
    validated = WorkerConfig.model_validate(config_data).model_dump(mode="json")
    with worker_lock(worker.root):
        old = worker_load(worker.root / "config.json")
        if old and old != validated and any(r["status"] in ACTIVE for r in worker.jobs()):
            raise ValueError("Drain active worker jobs before changing its configuration")
        (worker.root / "jobs").mkdir(exist_ok=True)
        worker_private_put(worker.root / "config.json", validated)
        if not (worker.root / "identity.json").exists():
            worker_private_put(worker.root / "identity.json", {"worker_id": uuid.uuid4().hex})
    return worker.probe()


def config(worker: WorkerHost) -> WorkerConfig:
    saved = worker_load(worker.root / "config.json")
    if not saved:
        raise ValueError("Worker is not configured; prepare it first")
    return WorkerConfig.model_validate(saved)


def registry(worker: WorkerHost) -> MVPCapabilityRegistry:
    from ..mvp_skills import MVPCapabilityRegistry

    installed = []
    for cap_dir in worker.config.capabilities:
        if not Path(cap_dir).is_dir():
            raise ValueError("Worker capability directory is unavailable")
        discovered = MVPCapabilityRegistry.discover(cap_dir)
        installed.extend(discovered.get(name) for name in discovered.hashes)
    return MVPCapabilityRegistry(tuple(installed))


def find_capability(
    worker: WorkerHost,
    capability: str,
) -> tuple[str, MVPCapabilityInstallation]:
    from ..mvp_skills import MVPCapabilityRegistry

    matches: list[tuple[str, MVPCapabilityInstallation]] = []
    for cap_dir in worker.config.capabilities:
        if not Path(cap_dir).is_dir():
            raise ValueError("Worker capability directory is unavailable")
        discovered = MVPCapabilityRegistry.discover(cap_dir, names=(capability,))
        if capability in discovered:
            matches.append((cap_dir, discovered.get(capability)))
    if not matches:
        raise ValueError(f"unknown or unavailable capability {capability!r}")
    if len(matches) > 1:
        raise ValueError("capability names must be unique")
    return matches[0]


def directory(worker: WorkerHost, identifier: object) -> Path:
    if not isinstance(identifier, str) or not _JOB_ID_RE.fullmatch(identifier):
        raise ValueError("Invalid worker job ID")
    return contained(worker.root, "jobs/" + identifier)


def jobs(worker: WorkerHost) -> list[dict[str, Any]]:
    return [worker_load(p) for p in sorted((worker.root / "jobs").glob("*/state.json"))]


def create(
    worker: WorkerHost,
    specification: Mapping[str, Any] | Experiment,
) -> dict[str, Any]:
    spec = Experiment.model_validate(specification)
    cfg = worker.config
    if spec.config_sha256 != fingerprint(cfg.model_dump(mode="json")):
        raise ValueError("Worker configuration differs from the frozen study")
    if spec.worker_code_sha256 and worker_code_sha256() != spec.worker_code_sha256:
        raise ValueError("Worker code changed since study preparation")
    if spec.worker_id and spec.worker_id != worker_load(worker.root / "identity.json").get(
        "worker_id"
    ):
        raise ValueError("Worker identity differs from the frozen study")
    if (
        spec.resources.cpus > cfg.cpus
        or spec.resources.memory_mb > cfg.memory_mb
        or spec.resources.gpus > len(cfg.gpu_ids)
    ):
        raise ValueError("Experiment exceeds this worker's capacity")
    path = worker.directory(spec.id)
    body = spec.model_dump(mode="json")
    clock = worker_time()
    with worker_lock(worker.root):
        if worker.config != cfg:
            raise ValueError("Worker configuration changed during submission")
        current = worker_load(path / "state.json")
        if current:
            if current["status"] in TERMINAL and not current.get("request_sha256"):
                return current
            if current["request_sha256"] != fingerprint(body):
                raise ValueError("Job ID already binds a different request")
            return current
        if spec.deadline <= clock.time():
            raise ValueError("Experiment deadline expired")
        # Admission must reclaim stale slots itself; targeted status polls
        # intentionally do not scan unrelated jobs.
        if sum(r["status"] in ACTIVE for r in worker._reconcile_locked()) >= 256:
            raise ValueError("Worker queue is full")
        (path / "workspace").mkdir(parents=True, exist_ok=True)
        worker_put(path / "request.json", body)
        record: dict[str, Any] = {
            "id": spec.id,
            "status": "staging",
            "created_at": clock.time(),
            "request_sha256": fingerprint(body),
            "resources": spec.resources.model_dump(),
            "deadline": spec.deadline,
        }
        worker_put(path / "state.json", record)
    return record


def reconcile_locked(
    worker: WorkerHost,
    records: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    from .. import mvp_launch

    clock = worker_time()
    items = worker.jobs() if records is None else records
    for record in items:
        if record["status"] not in ACTIVE:
            continue
        if record["status"] == "cancelling":
            live = [
                p
                for p in record.get("cancellation_processes", [])
                if mvp_launch.process_identity_matches(
                    mvp_launch.ProcessIdentity.model_validate(p)
                )
            ]
            if live:
                if clock.time() >= record.get("cancellation_grace_until", float("inf")):
                    import signal

                    for p in live:
                        with suppress(ProcessLookupError, PermissionError):
                            os.kill(p["pid"], signal.SIGKILL)
                continue
            record.update(
                status="timed_out"
                if record["cancellation_reason"] == "deadline"
                else "cancelled",
                finished_at=worker_time().time(),
                cancellation_confirmed=True,
            )
        elif (
            record["status"] == "staging"
            or (record["status"] == "queued" and not record.get("process"))
        ) and worker_time().time() >= record["deadline"]:
            record.update(status="timed_out", finished_at=worker_time().time())
        elif record.get("process") and not mvp_launch.process_identity_matches(
            mvp_launch.ProcessIdentity.model_validate(record["process"])
        ):
            record.update(
                status="interrupted",
                finished_at=worker_time().time(),
                error="Worker process disappeared before its terminal receipt",
            )
        else:
            continue
        worker_put(worker.directory(record["id"]) / "state.json", record)
    return items


def status(worker: WorkerHost, identifier: str | None = None) -> dict[str, Any]:
    with worker_lock(worker.root):
        if identifier:
            record = worker_load(worker.directory(identifier) / "state.json")
            if not record:
                return {"id": identifier, "status": "not_found"}
            # Individual polls and artifact chunks must not scan job history.
            worker._reconcile_locked([record])
            return record
        all_jobs = worker._reconcile_locked()
    visible = [r for r in all_jobs if r["status"] in ACTIVE] + [
        r for r in all_jobs if r["status"] not in ACTIVE
    ][-100:]
    return {
        "protocol": PROTOCOL,
        "total_jobs": len(all_jobs),
        "jobs": [
            {
                key: r.get(key)
                for key in (
                    "id",
                    "status",
                    "resources",
                    "assigned_gpu_ids",
                    "created_at",
                    "started_at",
                    "finished_at",
                    "deadline",
                )
            }
            for r in visible
        ],
        "capacity": worker.config.model_dump(mode="json"),
    }


def reserve(worker: WorkerHost, identifier: str) -> tuple[dict[str, Any], bool]:
    with worker_lock(worker.root):
        cfg = worker.config
        all_jobs = worker._reconcile_locked()
        path = worker.directory(identifier)
        current = worker_load(path / "state.json")
        if current["status"] != "queued":
            return current, False
        if worker_time().time() >= current["deadline"]:
            current.update(status="timed_out", finished_at=worker_time().time())
            worker_put(path / "state.json", current)
            return current, False
        running = [r for r in all_jobs if r["status"] in {"running", "cancelling"}]
        used_gpus = {gpu for r in running for gpu in r.get("assigned_gpu_ids", [])}
        free_gpus = [gpu for gpu in cfg.gpu_ids if gpu not in used_gpus]
        resources = current["resources"]
        fits = (
            len(running) < cfg.max_jobs
            and sum(r["resources"]["cpus"] for r in running) + resources["cpus"] <= cfg.cpus
            and sum(r["resources"]["memory_mb"] for r in running) + resources["memory_mb"]
            <= cfg.memory_mb
            and len(free_gpus) >= resources["gpus"]
        )
        if not fits:
            return current, False
        current.update(
            status="running",
            started_at=worker_time().time(),
            assigned_gpu_ids=free_gpus[: resources["gpus"]],
        )
        worker_put(path / "state.json", current)
        return current, True
