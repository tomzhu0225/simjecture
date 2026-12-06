"""Experiment dispatch, result import, and remote cancellation."""

from __future__ import annotations

import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from .execution_registry import MachineRegistry
from .execution_transfer import _stage_input, download
from .execution_transport import (
    CollectionCancelled,
    WorkerTimeout,
    WorkerUnavailable,
    _pool_attr,
)
from .worker_protocol import (
    ACTIVE,
    TERMINAL,
    Experiment,
    RemoteArtifactInput,
    contained,
    fingerprint,
    put,
    validate_artifact_receipt,
)

_STOP_CHECK_INTERVAL_SECONDS = 0.25


def job_identifier(service: Any, record: Mapping[str, Any]) -> str:
    return (
        "job_"
        + fingerprint(
            {
                "study": service.manifest.get("study_id", str(service.root)),
                "experiment": record["id"],
            }
        )[:40]
    )


def _specification(service: Any, record: Mapping[str, Any]) -> dict[str, Any]:
    job_id_fn = _pool_attr("job_identifier", job_identifier)
    pool = service.manifest["execution_pool"]
    machine = record["machine"]
    probe = pool["workers"][machine]["probe"]
    binding = dict(record["binding"])
    resident = binding.get("remote_inputs", {})
    if resident:
        binding["inputs"] = dict(binding["inputs"]) | {
            name: reference["sha256"] for name, reference in resident.items()
        }
    remote_inputs = {
        str(name): RemoteArtifactInput(
            job=reference["job"],
            path=reference["path"],
            sha256=reference["sha256"],
            bytes=reference["bytes"],
        )
        for name, reference in resident.items()
    }
    return Experiment(
        id=job_id_fn(service, record),
        binding=binding,
        remote_inputs=remote_inputs,
        outputs=record["outputs"],
        deadline=record.get("execution_deadline", service.manifest["deadline"]),
        timeout=record["timeout"],
        workspace_bytes=record["workspace_limit_bytes"],
        resources=record["resources"],
        config_sha256=probe["config_sha256"],
        worker_code_sha256=probe["worker_code_sha256"],
        worker_id=probe["worker_id"],
        monitor=record.get("monitor"),
    ).model_dump(mode="json")


def save_progress(service: Any, record: Mapping[str, Any], **values: Any) -> dict[str, Any]:
    if values.get("started_at", "missing") is None:
        values.pop("started_at")
    with service.lock():
        current: dict[str, Any] = service._read("experiments", record["id"])
        if current["status"] in TERMINAL:
            return current
        current.update(values)
        put(service.root / "experiments" / (record["id"] + ".json"), current)
    return current


def import_result(
    service: Any,
    record: Mapping[str, Any],
    transport: Any,
    remote: Mapping[str, Any],
) -> dict[str, Any]:
    validate_artifact_receipt(remote)
    workspace = service.root / "experiments" / record["id"] / "workspace"
    artifacts: dict[str, Any] = remote.get("artifacts", {})
    resident = service.artifact_policy() == "remote"
    selected: set[str] = (
        set() if resident else set(record["outputs"]) | set(record["binding"]["inputs"])
    )
    # Small diagnostic files remain convenient; large undeclared arrays stay worker-local.
    selected |= (
        set()
        if resident
        else {
            name
            for name, meta in artifacts.items()
            if meta["bytes"] <= 262144
            and Path(name).suffix in {".json", ".txt", ".md", ".log", ".csv"}
        }
    )
    transferred: dict[str, Any] = {}
    if (
        sum(artifacts[name]["bytes"] for name in selected if name in artifacts)
        > record["workspace_limit_bytes"]
    ):
        raise ValueError("Imported artifacts exceed the coordinator storage reservation")
    clock = _pool_attr("time", time)
    download_fn = _pool_attr("download", download)
    last_stop_check: float | None = None
    cached_stop = False

    def _should_stop() -> bool:
        nonlocal last_stop_check, cached_stop
        now = clock.monotonic()
        if (
            last_stop_check is not None
            and (now - last_stop_check) < _STOP_CHECK_INTERVAL_SECONDS
        ):
            return cached_stop
        last_stop_check = now
        cached_stop = bool(
            service._read("experiments", record["id"]).get("collection_cancel_requested", False)
        )
        return cached_stop

    for name in sorted(selected):
        if name in artifacts:
            download_fn(
                transport,
                remote["id"],
                name,
                artifacts[name],
                contained(workspace, name),
                deadline=service.manifest["deadline"],
                should_stop=_should_stop,
            )
            transferred[name] = artifacts[name]
    result: dict[str, Any] = {
        key: remote[key]
        for key in (
            "status",
            "execution",
            "missing_outputs",
            "input_mutations",
            "output_findings",
            "scientific_status",
            "error",
            "started_at",
            "finished_at",
            "assigned_gpu_ids",
            "cancellation_confirmed",
            "cancellation_reason",
            "telemetry",
            "execution_heartbeat",
        )
        if key in remote
    }
    result.update(
        remote_artifacts=artifacts,
        remote_job=remote["id"],
        transport_status="connected",
        transport_error=None,
        collection_deferred=False,
        collection_cancel_requested=False,
        artifact_policy=service.artifact_policy(),
    )
    # Publish the execution receipt independently of on-demand output retrieval.
    # Preserve cache entries fetched concurrently after the remote terminal receipt.
    with service.lock():
        current: dict[str, Any] = service._read("experiments", record["id"])
        if current["status"] not in TERMINAL:
            current.update(result)
            current["artifacts"] = current.get("artifacts", {}) | transferred
            put(service.root / "experiments" / (record["id"] + ".json"), current)
        return current


def dispatch(service: Any, record: Mapping[str, Any]) -> None:
    pool = service.manifest["execution_pool"]
    registry_cls = _pool_attr("MachineRegistry", MachineRegistry)
    spec_fn = _pool_attr("_specification", _specification)
    save_fn = _pool_attr("save_progress", save_progress)
    import_fn = _pool_attr("import_result", import_result)
    stage_fn = _pool_attr("_stage_input", _stage_input)
    clock = _pool_attr("time", time)
    spec: dict[str, Any] = spec_fn(service, record)
    spec_sha = fingerprint(spec)
    workspace = service.root / "experiments" / record["id"] / "workspace"
    job: str = spec["id"]
    job_deadline: float = spec.get("deadline", service.manifest["deadline"])
    terminal_seen = False
    poll_delays = (0.05, 0.1, 0.25, 0.5, 1.0)
    poll_step = 0
    while True:
        current = service._read("experiments", record["id"])
        if current["status"] in TERMINAL:
            return
        if current.get("collection_cancel_requested"):
            save_fn(
                service, record, collection_deferred=True, transport_status="collection_cancelled"
            )
            return
        # A restored key/password/control socket can recover an existing job.
        transport = registry_cls(pool["registry"]).transport(
            record["machine"], frozen=pool["workers"][record["machine"]]
        )
        try:
            state = transport.call("status", identifier=job)
            if state["status"] == "not_found":
                if clock.time() >= job_deadline:
                    save_fn(service, record, status="timed_out", finished_at=clock.time())
                    return
                state = transport.call("create", specification=spec)
            if state.get("id") != job:
                raise ValueError("Worker returned a different job identity")
            if state.get("request_sha256") and state["request_sha256"] != spec_sha:
                raise ValueError("Worker job receipt binds a different experiment request")
            if current.get("cancel_requested") and state["status"] in ACTIVE:
                state = transport.call("cancel", identifier=job)
            if state["status"] == "staging":
                for name in spec["binding"]["inputs"]:
                    if name in spec.get("remote_inputs", {}):
                        remaining = min(record["timeout"], spec["deadline"] - clock.time())
                        if remaining <= 0:
                            raise WorkerTimeout("Resident input staging deadline expired")
                        transport.call(
                            "stage_artifact", identifier=job, name=name, timeout=remaining
                        )
                    else:
                        path = contained(workspace, name)
                        stage_fn(transport, job, name, path)
                state = transport.call("submit", identifier=job)
            if clock.time() >= job_deadline and state["status"] in ACTIVE:
                state = transport.call("cancel", identifier=job, reason="deadline")
            if state["status"] in TERMINAL:
                if state.get("id") != job or (
                    state.get("request_sha256") and state["request_sha256"] != spec_sha
                ):
                    raise ValueError("Terminal receipt binds a different experiment request")
                validate_artifact_receipt(state)
                terminal_seen = True
                save_fn(
                    service,
                    record,
                    remote_job=job,
                    remote_terminal_status=state["status"],
                    remote_artifacts=state.get("artifacts", {}),
                )
                import_fn(service, record, transport, state)
                return
            save_fn(
                service,
                record,
                status="queued"
                if state["status"] == "staging"
                else "running"
                if state["status"] == "cancelling"
                else state["status"],
                remote_job=job,
                transport_status="connected",
                transport_error=None,
                started_at=state.get("started_at"),
                assigned_gpu_ids=state.get("assigned_gpu_ids", []),
                telemetry=state.get("telemetry"),
                execution_heartbeat=state.get("execution_heartbeat"),
            )
        except WorkerUnavailable as error:
            if isinstance(error, CollectionCancelled):
                save_fn(
                    service,
                    record,
                    collection_deferred=True,
                    transport_status="collection_cancelled",
                    transport_error=str(error),
                )
                return
            save_fn(
                service, record, transport_status="unreachable", transport_error=str(error)
            )
            if clock.time() >= service.manifest["deadline"]:
                if terminal_seen or current.get("remote_terminal_status"):
                    save_fn(
                        service,
                        record,
                        collection_deferred=True,
                        transport_status="collection_deferred",
                    )
                    return
                # Worker enforces the same absolute deadline; do not claim a confirmed stop.
                save_fn(
                    service,
                    record,
                    status="timed_out",
                    finished_at=clock.time(),
                    cancellation_confirmed=False,
                )
                return
        delay = poll_delays[min(poll_step, len(poll_delays) - 1)]
        poll_step += 1
        clock.sleep(delay)


def cancel_remote(service: Any, record: Mapping[str, Any]) -> dict[str, Any]:
    registry_cls = _pool_attr("MachineRegistry", MachineRegistry)
    job_id_fn = _pool_attr("job_identifier", job_identifier)
    spec_fn = _pool_attr("_specification", _specification)
    save_fn = _pool_attr("save_progress", save_progress)
    import_fn = _pool_attr("import_result", import_result)
    clock = _pool_attr("time", time)
    resident = service.artifact_policy() == "remote"
    # Eager collection may be cancelled independently of completed computation.
    # Remote policy has no collection prerequisite: import the terminal receipt.
    if record.get("remote_terminal_status") and not resident:
        return save_fn(service, record, collection_cancel_requested=True)
    pool = service.manifest["execution_pool"]
    try:
        transport = registry_cls(pool["registry"]).transport(
            record["machine"], frozen=pool["workers"][record["machine"]]
        )
        job: str = job_id_fn(service, record)
        state = transport.call("cancel", identifier=job)
        if state.get("id") != job:
            raise ValueError("Worker returned a different job identity")
        if state["status"] in TERMINAL:
            if state.get("request_sha256") and state["request_sha256"] != fingerprint(
                spec_fn(service, record)
            ):
                raise ValueError("Terminal receipt binds a different experiment request")
            if resident:
                save_fn(
                    service,
                    record,
                    remote_job=job,
                    remote_terminal_status=state["status"],
                    cancel_requested=True,
                    cancellation_confirmed=True,
                )
                return import_fn(
                    service, record, transport, state | {"cancellation_confirmed": True}
                )
            if state["status"] == "succeeded":
                # Completion raced with cancellation; the dispatcher must still import it.
                return save_fn(
                    service,
                    record,
                    remote_job=job,
                    remote_terminal_status="succeeded",
                    remote_artifacts=state.get("artifacts", {}),
                    collection_cancel_requested=True,
                    cancel_requested=True,
                    cancellation_confirmed=True,
                )
            validate_artifact_receipt(state)
            preserved = {
                key: state[key]
                for key in (
                    "execution",
                    "missing_outputs",
                    "input_mutations",
                    "output_findings",
                    "scientific_status",
                    "error",
                    "started_at",
                    "assigned_gpu_ids",
                    "cancellation_reason",
                    "telemetry",
                    "execution_heartbeat",
                )
                if key in state
            }
            finished_at = (
                state["finished_at"] if state.get("finished_at") is not None else clock.time()
            )
            return save_fn(
                service,
                record,
                status=state["status"],
                remote_job=job,
                remote_terminal_status=state["status"],
                remote_artifacts=state.get("artifacts", {}),
                finished_at=finished_at,
                transport_status="connected",
                transport_error=None,
                cancel_requested=True,
                cancellation_confirmed=True,
                **preserved,
            )
        return save_fn(
            service,
            record,
            status="running" if state["status"] == "cancelling" else state["status"],
            cancel_requested=True,
            cancellation_confirmed=False,
        )
    except WorkerUnavailable as error:
        return save_fn(
            service,
            record,
            cancel_requested=True,
            transport_status="unreachable",
            transport_error=str(error),
            cancellation_confirmed=False,
        )
