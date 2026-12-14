"""Experiment submission, local/remote execution, reconciliation, and cancellation."""

from __future__ import annotations

import os
import shutil
import signal
import subprocess as _stdlib_subprocess
import sys
import threading
import time as _stdlib_time
from contextlib import suppress
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

from .mvp_agent import BubblewrapSandbox
from .mvp_skills import MVPCapabilityRegistry
from .research_control import ExperimentMonitor
from .research_storage import dispatch_put as put
from .research_storage import fingerprint, sha

if TYPE_CHECKING:
    from .research_protocols import ResearchServiceHost

    class _ExperimentHost(ResearchServiceHost, Protocol):
        def artifact_storage(self) -> dict[str, Any]: ...
        def check_method(self, binding: Any, method: Any, stage: Any) -> Any: ...
        def validate_experiment_context(
            self, parent_experiment: Any, purpose: Any, plan: Any
        ) -> Any: ...
        def check_director(self, stage: Any, purpose: Any, timeout: Any) -> Any: ...
else:
    _ExperimentHost = object


def _service_facade() -> Any:
    return sys.modules.get("conjecture_solver.research_service")


def _service_time() -> Any:
    mod = _service_facade()
    return getattr(mod, "time", _stdlib_time) if mod is not None else _stdlib_time


def _service_subprocess() -> Any:
    mod = _service_facade()
    return getattr(mod, "subprocess", _stdlib_subprocess) if mod is not None else _stdlib_subprocess


def _positive_finite_seconds(value: Any) -> bool:
    # Compare without converting arbitrary-size integers to float. This rejects
    # NaN/infinity before creating directories or persisting partial records.
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and 0 < value <= sys.float_info.max
    )


class ExperimentService(_ExperimentHost):
    def analyze(self, source: Any, args: Any = (), **kwargs: Any) -> dict[str, Any]:
        """Record frozen exploratory postprocessing without claiming method approval."""
        if "stage" in kwargs or "purpose" in kwargs or kwargs.get("commitment"):
            raise ValueError(
                "lab.analyze records exploration with purpose='diagnostic'. "
                "Use lab.run with an approved method for claim evidence."
            )
        return self.run(source, args, stage="exploration", purpose="diagnostic", **kwargs)

    def run(
        self,
        source: Any,
        args: Any = (),
        *,
        inputs: Any = (),
        outputs: Any = (),
        capability: Any = None,
        commitment: Any = None,
        timeout: Any = 600,
        key: Any = None,
        stage: Any = "evidence",
        method: Any = None,
        review_documents: Any = None,
        parent_experiment: Any = None,
        purpose: Any = None,
        plan: Any = None,
        machine: Any = None,
        resources: Any = None,
        monitor: Any = None,
        remote_inputs: Any = None,
        wait: bool = False,
        wait_timeout: Any = None,
        _source_root: Any = None,
        _swarm_id: Any = None,
        _swarm_member: Any = None,
    ) -> dict[str, Any]:
        """Snapshot inputs, launch a bounded experiment, optionally wait for local completion."""
        if self.campaign_closeout():
            raise ValueError("Investigation finished; use a continuation for new experiments")
        if _source_root is not None:
            resolved_root = Path(_source_root).resolve()
            swarms_root = (self.root / "swarms").resolve()
            if (
                not resolved_root.is_relative_to(swarms_root)
                and resolved_root != self.work.resolve()
            ):
                raise ValueError("Worker source_root must stay inside the study swarms directory")
        if _swarm_id is not None:
            stage = "exploration"
            if commitment is not None:
                raise ValueError("Swarm workers cannot submit committed claim experiments")
            if method is not None:
                raise ValueError("Swarm workers cannot run approved-method claim experiments")
        if not outputs or not _positive_finite_seconds(timeout):
            raise ValueError("Declare result paths and a positive finite timeout")
        if type(wait) is not bool:
            raise ValueError("wait must be a boolean")
        if wait_timeout is not None and not _positive_finite_seconds(wait_timeout):
            raise ValueError("wait_timeout must be positive and finite")
        for p in outputs:
            if Path(p).is_absolute() or ".." in Path(p).parts:
                raise ValueError("Result paths must stay inside the experiment workspace")
        binding = self._binding(
            source, args, inputs, capability, remote_inputs, source_root=_source_root
        )
        resident = binding.get("remote_inputs", {})
        sizes = [
            self._source(p, source_root=_source_root).stat().st_size for p in binding["inputs"]
        ]
        sizes.extend(r["bytes"] for r in resident.values())
        if sum(sizes) > self.storage_limits()["max_experiment_bytes"]:
            raise ValueError("Declared inputs exceed experiment storage limits")
        pool = self.execution_pool()
        if resident:
            input_machine = next(iter(resident.values()))["machine"]
            if machine is not None and machine != input_machine:
                raise ValueError(
                    "Resident input reuse requires the same worker; migrate explicitly"
                )
            machine = input_machine
        selected_machine = None
        if pool and (not capability or capability in pool["capabilities"] or machine):
            from .worker_protocol import Resources

            resources = Resources.model_validate(resources or {}).model_dump(mode="json")
        elif machine or resources:
            raise ValueError("Configure a study execution pool before selecting worker resources")
        if stage not in {"exploration", "evidence"}:
            raise ValueError("stage must be exploration or evidence")
        if review_documents is not None and (
            not review_documents or any(p not in outputs for p in review_documents)
        ):
            raise ValueError("review_documents must be nonempty declared outputs")
        if {Path(p).as_posix() for p in outputs} & (
            {Path(p).as_posix() for p in binding["inputs"]} | set(resident)
        ):
            raise ValueError("Declared outputs cannot also be supplied inputs")
        from .worker_protocol import distinct_files

        distinct_files([*binding["inputs"], *resident, *outputs])
        self.check_method(binding, method, stage)
        self.validate_experiment_context(parent_experiment, purpose, plan)
        if commitment:
            frozen = self._read("commitments", commitment)
            if binding not in frozen["bindings"]:
                raise ValueError("Execution differs from the prospective commitment")
        identity: dict[str, Any] = dict(
            binding=binding, outputs=list(outputs), commitment=commitment, key=key
        )
        if monitor is not None:
            identity["monitor"] = ExperimentMonitor.model_validate(monitor).model_dump(mode="json")
        if resources is not None:
            # Automatic placement is durable allocation, not part of retry identity.
            identity.update(execution_target=machine or "auto", resources=resources)
        # Preserve legacy idempotency identities for calls without the new options.
        if stage != "evidence" or method is not None or review_documents is not None:
            identity.update(stage=stage, method=method, review_documents=review_documents)
        if parent_experiment is not None or purpose is not None or plan is not None:
            identity.update(parent_experiment=parent_experiment, purpose=purpose, plan=plan)
        if _swarm_id is not None or _swarm_member is not None:
            identity.update(swarm_id=_swarm_id, swarm_member=_swarm_member)
        identifier = "exp_" + fingerprint(identity)[:24]
        clock = _service_time()
        record: dict[str, Any] | None = None
        with self.lock():
            path = self.root / "experiments" / (identifier + ".json")
            if path.exists():
                record = self._read("experiments", identifier)
            else:
                if self.campaign_closeout():
                    raise ValueError(
                        "Investigation finished; use a continuation for new experiments"
                    )
                from .research_finalization import execution_deadline

                cutoff = execution_deadline(
                    self.manifest, diagnostic=stage == "exploration" and purpose == "diagnostic"
                )
                if clock.time() >= cutoff:
                    raise ValueError(
                        "Protected report time: experiment admission is closed; finish RESULTS.md"
                    )
                self.check_director(stage, purpose, timeout)
                if clock.time() >= self.manifest["deadline"]:
                    raise ValueError("Study deadline exhausted")
                storage = self.artifact_storage()
                used, reserved = storage["used_bytes"], storage["reserved_bytes"]
                limits = self.storage_limits()
                workspace_limit = min(
                    limits["max_experiment_bytes"],
                    limits["max_total_bytes"] - used - reserved,
                )
                if workspace_limit < sum(sizes) + 1024**2:
                    raise ValueError(
                        "Insufficient study storage reservation; await active experiments"
                    )
                if resources is not None:
                    from .execution_pool import job_identifier, reserve_worker

                    selected_machine, resources = reserve_worker(
                        pool,
                        capability,
                        machine,
                        resources,
                        reservation=job_identifier(self, {"id": identifier}),
                        receipt=path,
                        deadline=cutoff,
                        require_monitor=monitor is not None,
                    )
                exp_dir = self.root / "experiments" / identifier
                workspace = exp_dir / "workspace"
                spawned = False
                try:
                    workspace.mkdir(parents=True)
                    for relative, expected in binding["inputs"].items():
                        target = workspace / relative
                        target.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copyfile(self._source(relative, source_root=_source_root), target)
                        if sha(target) != expected:
                            raise ValueError("Input changed while snapshotting")
                    from .research_continuation import steering

                    record = dict(
                        id=identifier,
                        status="queued",
                        operator_guidance_ids=[r["id"] for r in steering(self.root)],
                        created_at=clock.time(),
                        timeout=min(timeout, cutoff - clock.time()),
                        execution_deadline=cutoff,
                        workspace_limit_bytes=workspace_limit,
                        **identity,
                        **({"machine": selected_machine} if selected_machine else {}),
                    )
                    put(path, record)
                    self._spawn_experiment(record)
                    spawned = True
                    put(path, record)
                except BaseException:
                    if not spawned:
                        path.unlink(missing_ok=True)
                        shutil.rmtree(exp_dir, ignore_errors=True)
                    raise
        assert record is not None
        if wait and not record.get("machine"):
            cap = 120.0 if wait_timeout is None else float(wait_timeout)
            eff_cutoff = float(record.get("execution_deadline") or self.manifest["deadline"])
            wait_limit = min(
                cap, float(record["timeout"]) + 2.0, max(0.0, eff_cutoff - clock.time())
            )
            deadline_wait = clock.time() + wait_limit
            while clock.time() < deadline_wait:
                current = self._read("experiments", record["id"])
                if current["status"] not in {"queued", "running"}:
                    return current
                clock.sleep(0.2)
            return self._read("experiments", record["id"])
        return record

    def _spawn_experiment(self, record: dict[str, Any]) -> None:
        from .mvp_launch import read_process_identity

        subproc = _service_subprocess()
        directory = self.root / "experiments" / record["id"]
        env = dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[1]))
        with (directory / "worker.log").open("a") as log:
            child = subproc.Popen(
                [
                    sys.executable,
                    "-m",
                    "conjecture_solver.research_service",
                    "--root",
                    str(self.root),
                    "--execute",
                    record["id"],
                ],
                env=env,
                stdout=log,
                stderr=log,
                stdin=subproc.DEVNULL,
                start_new_session=True,
            )
        record["pid"] = child.pid
        identity = read_process_identity(child.pid, argv=getattr(child, "args", ()))
        record["worker_identity"] = identity.model_dump(mode="json") if identity else None

    def _local_job_needs_gpu(self, record: dict[str, Any], slots: dict[str, Any]) -> bool:
        if slots["gpu_count"] <= 0:
            return False
        if (record.get("resources") or {}).get("gpus", 0) > 0:
            return True
        capability = (record.get("binding") or {}).get("capability")
        if capability and self.manifest.get("capabilities"):
            with suppress(Exception):
                registry = MVPCapabilityRegistry.discover(
                    self.manifest["capabilities"], names=(capability,)
                )
                if registry.get(capability).device_paths:
                    return True
        return record.get("purpose") != "diagnostic"

    def execute(self, identifier: str) -> None:
        from .mvp_launch import read_process_identity

        clock = _service_time()
        path = self.root / "experiments" / (identifier + ".json")
        with self.lock():
            record = self._read("experiments", identifier)
            if record["status"] != "queued":
                return
            if record.get("cancel_requested") and not record.get("machine"):
                record.update(
                    status="cancelled", finished_at=clock.time(), cancellation_confirmed=True
                )
                put(path, record)
                return
            identity = read_process_identity(os.getpid())
            if identity:
                record["worker_identity"] = identity.model_dump(mode="json")
            record.update(status="running", started_at=clock.time())
            put(path, record)
        if record.get("machine"):
            from .execution_pool import dispatch

            try:
                dispatch(self, record)
            except Exception as error:
                with self.lock():
                    current = self._read("experiments", identifier)
                    if current["status"] not in {"cancelled", "succeeded", "timed_out"}:
                        current.update(
                            status="failed", error=str(error), finished_at=clock.time()
                        )
                        put(path, current)
            return
        workspace = self.root / "experiments" / identifier / "workspace"
        interrupted = [False]
        previous_handler = None
        if threading.current_thread() is threading.main_thread():
            # Retain the executor long enough to harvest the stopped sandbox.
            # Its descendants receive the process-group TERM independently.
            def retain_partial_outputs(signum: int, frame: Any) -> None:
                interrupted[0] = True

            previous_handler = signal.signal(signal.SIGTERM, retain_partial_outputs)

        def is_cancelled() -> bool:
            return bool(
                interrupted[0]
                or self._read("experiments", identifier).get("cancel_requested", False)
            )

        try:
            from .execution import detect_local_compute_slots, local_compute_slot
            from .experiment_executor import execute_frozen

            slot_deadline = min(
                clock.time() + record["timeout"],
                record.get("execution_deadline", self.manifest["deadline"]),
            )
            if slot_deadline <= clock.time():
                raise ValueError("Study deadline exhausted before launch")
            slots = detect_local_compute_slots()
            needs_gpu = self._local_job_needs_gpu(record, slots)
            with local_compute_slot(
                self.root,
                job_id=identifier,
                needs_gpu=needs_gpu,
                deadline=slot_deadline,
                cancel_check=is_cancelled,
            ) as slot:
                timeout = min(
                    record["timeout"],
                    record.get("execution_deadline", self.manifest["deadline"]) - clock.time(),
                )
                if timeout <= 0:
                    raise ValueError("Study deadline exhausted before launch")
                if slot.get("gpu_id") is not None:
                    gpu_ids: list[str] | None = [slot["gpu_id"]]
                elif slots["gpu_count"] > 0:
                    gpu_ids = []
                else:
                    gpu_ids = None
                cpus = slot.get("cpus_per_slot")
                if gpu_ids:
                    record["assigned_gpu_ids"] = gpu_ids
                    self._execution_progress(identifier, {"assigned_gpu_ids": gpu_ids})
                record.update(
                    execute_frozen(
                        workspace,
                        record["binding"],
                        record["outputs"],
                        timeout=timeout,
                        execution_backend=self.manifest.get("execution_backend", "bubblewrap"),
                        capabilities=self.manifest.get("capabilities"),
                        max_workspace_bytes=record.get(
                            "workspace_limit_bytes", self.manifest["max_experiment_bytes"]
                        ),
                        gpu_ids=gpu_ids,
                        cpus=cpus,
                        cancel_check=is_cancelled,
                        progress_callback=lambda event: self._execution_progress(
                            identifier, event
                        ),
                        monitor=record.get("monitor"),
                    )
                )
        except InterruptedError:
            interrupted[0] = True
        except Exception as error:
            record.update(status="failed", error=str(error))
        finally:
            if previous_handler is not None:
                signal.signal(signal.SIGTERM, previous_handler)
        if interrupted[0]:
            record["status"] = "cancelled"
        record["finished_at"] = clock.time()
        with self.lock():
            current = self._read("experiments", identifier)
            if current["status"] == "cancelled" or current.get("cancel_requested"):
                record["status"] = "cancelled"
                record["cancellation_confirmed"] = True
            for k in ["stop_reason", "stop_requested_at", "cancel_requested", "telemetry"]:
                if k in current:
                    record[k] = current[k]
            put(path, record)

    def _execution_progress(self, identifier: str, event: dict[str, Any]) -> None:
        with self.lock():
            current = self._read("experiments", identifier)
            if current["status"] in {"queued", "running"}:
                current.update(event)
                put(self.root / "experiments" / (identifier + ".json"), current)

    def reconcile_workers(self) -> None:
        """A dead experiment process is a recorded failure, never an eternal wait."""
        from .mvp_launch import ProcessIdentity, process_identity_matches

        clock = _service_time()
        with self.lock():
            for record in self._all("experiments"):
                identity = record.get("worker_identity")
                if record["status"] not in {"queued", "running"} or not identity:
                    continue
                if process_identity_matches(ProcessIdentity.model_validate(identity)):
                    continue
                if record.get("machine"):
                    if record.get("collection_cancel_requested") or (
                        record.get("collection_deferred")
                        and clock.time() >= self.manifest["deadline"]
                    ):
                        continue
                    # A coordinator restart does not establish remote experiment failure.
                    record.update(status="queued", recovery_started_at=clock.time())
                    self._spawn_experiment(record)
                    put(self.root / "experiments" / (record["id"] + ".json"), record)
                    continue
                record.update(
                    status="failed",
                    finished_at=clock.time(),
                    error="Experiment worker disappeared before writing a terminal receipt",
                )
                put(self.root / "experiments" / (record["id"] + ".json"), record)

    def cancel_active(self, *, preserve_diagnostics: bool = False) -> None:
        from .execution_pool import cancel_remote

        clock = _service_time()
        self.cancel_helpers("Study numerical execution is stopping")
        self.cancel_swarms("Study numerical execution is stopping", actor="supervisor")

        def cancellable(record: dict[str, Any]) -> bool:
            return record["status"] in {"queued", "running"} and not (
                preserve_diagnostics
                and record.get("purpose") == "diagnostic"
                and record.get("stage") == "exploration"
                and record.get("execution_deadline", 0) > clock.time()
            )

        for record in self._all("experiments"):
            if record.get("machine") and cancellable(record):
                cancel_remote(self, record)
        with self.lock():
            for record in self._all("experiments"):
                if cancellable(record):
                    if record.get("machine"):
                        continue
                    if record.get("worker_identity"):
                        from .mvp_launch import ProcessIdentity, process_identity_matches

                        identity = ProcessIdentity.model_validate(record["worker_identity"])
                        if process_identity_matches(identity):
                            with suppress(ProcessLookupError):
                                os.killpg(identity.pid, signal.SIGTERM)
                    record.update(status="cancelled", finished_at=clock.time())
                    put(self.root / "experiments" / (record["id"] + ".json"), record)

    def machines(self) -> dict[str, Any]:
        """Frozen execution pool and machine-scoped instrument identities."""
        pool = self.execution_pool()
        if not pool:
            return {"local": {"execution_backend": self.manifest.get("execution_backend")}}
        return {
            name: {
                "label": worker["profile"]["label"],
                "capacity": worker["profile"]["config"],
                "features": worker["probe"].get("features", {}),
                "capabilities": {
                    alias: cap
                    for alias, cap in pool["capabilities"].items()
                    if cap["machine"] == name
                },
            }
            for name, worker in pool["workers"].items()
        }

    def fetch_remote(self, experiment: str, path: str) -> dict[str, Any]:
        from .execution_pool import MachineRegistry, _partial_path, download
        from .worker_protocol import TERMINAL, contained

        record = self._read("experiments", experiment)
        pool = self.manifest.get("execution_pool")
        if (
            not pool
            or not record.get("remote_job")
            or (
                record["status"] not in TERMINAL
                and not (
                    record.get("remote_terminal_status") in TERMINAL
                    and (
                        record.get("collection_deferred")
                        or record.get("collection_cancel_requested")
                    )
                )
            )
        ):
            raise ValueError("Select a completed worker experiment")
        metadata = record.get("remote_artifacts", {}).get(path)
        if not metadata:
            raise ValueError("Remote artifact was not recorded")
        workspace = self.root / "experiments" / experiment / "workspace"
        destination = contained(workspace, path)
        used = BubblewrapSandbox._tree_bytes(workspace)
        if destination.is_file() and not destination.is_symlink():
            used -= destination.stat().st_size
        partial = _partial_path(destination, record["remote_job"], path, metadata)
        if partial.is_file() and not partial.is_symlink():
            used -= partial.stat().st_size
        if used + metadata["bytes"] > record["workspace_limit_bytes"]:
            raise ValueError("Artifact exceeds the coordinator storage reservation")

        transport = MachineRegistry(pool["registry"]).transport(
            record["machine"], frozen=pool["workers"][record["machine"]]
        )
        download(transport, record["remote_job"], path, metadata, destination)
        with self.lock():
            current = self._read("experiments", experiment)
            current.setdefault("artifacts", {})[path] = metadata
            put(self.root / "experiments" / (experiment + ".json"), current)
        return {"path": str(workspace / path), **metadata}

    def read_instrument(self, capability: str, **kwargs: Any) -> Any:
        from .execution_pool import MachineRegistry

        pool = self.execution_pool() or {}
        entry = pool.get("capabilities", {}).get(capability)
        if not entry:
            raise ValueError("Choose a machine-scoped instrument alias")
        transport = MachineRegistry(pool["registry"]).transport(
            entry["machine"], frozen=pool["workers"][entry["machine"]]
        )
        return transport.call("read_instrument", capability=entry["worker_capability"], **kwargs)
