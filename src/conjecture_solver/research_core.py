"""Core ResearchService host class: study lifecycle, manifest, locking, and bindings."""

from __future__ import annotations

import fcntl
import hashlib
import json
import math
import os
import sys
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from .mvp_skills import MVPCapabilityRegistry
from .research_artifacts import ArtifactService
from .research_budget import BudgetRequests
from .research_control import ControlService
from .research_development import DevelopmentService
from .research_experiments import ExperimentService, _positive_finite_seconds, _service_time
from .research_guidance import GuidedResearch
from .research_helpers import HelpService
from .research_methods import MethodService
from .research_notebook import NotebookService
from .research_progress import ProgressService
from .research_reports import ReportService
from .research_resources import ResourceService
from .research_reviews import ReviewService
from .research_snapshot import SnapshotService
from .research_storage import dispatch_put as put
from .research_storage import sha
from .research_swarm import SwarmService
from .research_swarm_rpc import SwarmRpcService
from .research_waiting import WaitingService


def _non_negative_finite_seconds(value: Any) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
        and value >= 0
    )


class ResearchService(
    ArtifactService,
    BudgetRequests,
    GuidedResearch,
    MethodService,
    NotebookService,
    ProgressService,
    ControlService,
    ResourceService,
    DevelopmentService,
    ReportService,
    WaitingService,
    HelpService,
    SwarmService,
    ExperimentService,
    ReviewService,
    SnapshotService,
    SwarmRpcService,
):
    def __init__(self, root: str | Path) -> None:
        self.root = Path(root).resolve(strict=True)
        self._manifest_stamp: tuple[int, int, int] | None = None
        self._manifest: dict[str, Any] = self.manifest
        self.work = self.root / "research"
        self.verify_guidance()
        if self.manifest.get("continuation"):
            from .research_continuation import verify

            verify(self)

    @property
    def manifest(self) -> dict[str, Any]:
        # Atomic operator updates must reach long-lived supervisors and Lab clients.
        stat = (self.root / "research.json").stat()
        stamp = (stat.st_ino, stat.st_mtime_ns, stat.st_size)
        if stamp != self._manifest_stamp:
            with (self.root / "research.json").open() as source:
                self._manifest = json.load(source)
                # Atomic replacement can occur between stat() and open(). Bind
                # the cache to the file actually read, not the earlier path stat.
                stat = os.fstat(source.fileno())
                self._manifest_stamp = (stat.st_ino, stat.st_mtime_ns, stat.st_size)
        return self._manifest

    @manifest.setter
    def manifest(self, value: dict[str, Any]) -> None:
        self._manifest = value
        stat = (self.root / "research.json").stat()
        self._manifest_stamp = (stat.st_ino, stat.st_mtime_ns, stat.st_size)

    @classmethod
    def create(
        cls,
        root: str | Path,
        hypothesis: str,
        *,
        wall_seconds: float = 3600,
        capabilities: str | Path | None = None,
        execution_backend: str | None = None,
        completion_policy: str | None = None,
        execution_pool: dict[str, Any] | None = None,
        report_reserve_seconds: float | None = None,
        max_experiment_bytes: int | None = None,
        max_total_bytes: int | None = None,
        allow_solver_development: bool | None = None,
        method_review_scope: str | None = None,
        artifact_policy: str | None = None,
        swarm_enabled: bool | None = None,
        max_swarm_workers: int | None = None,
    ) -> ResearchService:
        root = Path(root).resolve()
        for value in (max_experiment_bytes, max_total_bytes):
            if value is not None and (type(value) is not int or not 0 < value <= sys.maxsize):
                raise ValueError(
                    "Storage allowances must be positive integers within system limits"
                )
        if report_reserve_seconds is not None and not _non_negative_finite_seconds(
            report_reserve_seconds
        ):
            raise ValueError("Report reserve must be non-negative and finite")
        if method_review_scope not in {None, "study", "used_instruments"}:
            raise ValueError("Unknown method review scope")
        if artifact_policy not in {None, "remote", "eager"}:
            raise ValueError("artifact_policy must be remote or eager")
        if allow_solver_development is not None and type(allow_solver_development) is not bool:
            raise ValueError("Solver development permission must be a boolean")
        if swarm_enabled is not None and type(swarm_enabled) is not bool:
            raise ValueError("Swarm permission must be a boolean")
        if max_swarm_workers is not None and (
            type(max_swarm_workers) is not int or max_swarm_workers < 1
        ):
            raise ValueError("max_swarm_workers must be a positive integer")
        if max_swarm_workers is not None and swarm_enabled is False:
            raise ValueError("Cannot set max_swarm_workers when swarm_enabled is False")
        root.mkdir(parents=True, exist_ok=True)
        if (root / "research.json").exists():
            existing = cls(root)
            if artifact_policy is not None and artifact_policy != existing.artifact_policy():
                raise ValueError("Artifact collection policy is immutable within a study")
            if method_review_scope is not None and method_review_scope != existing.manifest.get(
                "method_review_scope", "study"
            ):
                raise ValueError("Method review scope is immutable within a study")
            if allow_solver_development is not None and (
                existing.solver_development_policy()["allowed"] != allow_solver_development
            ):
                raise ValueError("Solver development permission is immutable within a study")
            for name, value in (
                ("max_experiment_bytes", max_experiment_bytes),
                ("max_total_bytes", max_total_bytes),
            ):
                if value is not None and (
                    type(value) is not int or value != existing.manifest[name]
                ):
                    raise ValueError(f"Initial {name} is immutable within a study")
            if existing.manifest["hypothesis"] != hypothesis:
                raise ValueError("Original hypothesis is immutable")
            if (
                completion_policy
                and existing.manifest.get("completion_policy", "repair") != completion_policy
            ):
                raise ValueError("Completion policy is immutable within a study")
            if (
                execution_backend
                and existing.manifest.get("execution_backend", "bubblewrap") != execution_backend
            ):
                raise ValueError("Execution backend is immutable within a study")
            if execution_pool is not None and execution_pool != existing.manifest.get(
                "execution_pool"
            ):
                raise ValueError("Execution pool is immutable within a study")
            existing_reserve = existing.manifest.get("finalization_policy", {}).get(
                "reserve_seconds"
            )
            effective_existing = 0.0 if existing_reserve is None else float(existing_reserve)
            if (
                report_reserve_seconds is not None
                and float(report_reserve_seconds) != effective_existing
            ):
                raise ValueError("Report reserve is immutable within a study")
            existing_swarm = existing.manifest.get("swarm_policy")
            existing_swarm_enabled = (
                bool(existing_swarm.get("enabled", False))
                if isinstance(existing_swarm, dict)
                else False
            )
            existing_swarm_cap = (
                existing_swarm.get("max_workers") if isinstance(existing_swarm, dict) else None
            )
            if swarm_enabled is not None and swarm_enabled != existing_swarm_enabled:
                raise ValueError("Swarm policy is immutable within a study")
            if max_swarm_workers is not None and max_swarm_workers != existing_swarm_cap:
                raise ValueError("Swarm worker cap is immutable within a study")
            return existing
        execution_backend = execution_backend or "bubblewrap"
        completion_policy = completion_policy or "repair"
        if completion_policy not in {"answer", "repair"}:
            raise ValueError("Unknown completion policy")
        if execution_backend not in {"bubblewrap", "proot-cooperative", "process-cooperative"}:
            raise ValueError("Unknown execution backend")
        if any(root.iterdir()):
            raise ValueError("A new study requires an empty directory; choose an unused path.")
        if not hypothesis.strip() or not _positive_finite_seconds(wall_seconds):
            raise ValueError(
                "Provide a non-empty hypothesis and a positive finite wall-time budget."
            )
        if report_reserve_seconds is not None and (
            not _non_negative_finite_seconds(report_reserve_seconds)
            or report_reserve_seconds >= wall_seconds
        ):
            raise ValueError("Report reserve must be non-negative and smaller than the wall budget")
        initial_experiment = (
            max_experiment_bytes if max_experiment_bytes is not None else 4 * 1024**3
        )
        initial_total = (
            max_total_bytes
            if max_total_bytes is not None
            else max(
                8,
                sum(
                    w["profile"]["config"]["max_jobs"]
                    for w in (execution_pool or {}).get("workers", {}).values()
                )
                * 4,
            )
            * 1024**3
        )
        if initial_total < initial_experiment:
            raise ValueError("Total storage allowance must cover one experiment")
        for name in ["research", "experiments", "commitments", "reviews"]:
            (root / name).mkdir(exist_ok=True)
        registry = (
            MVPCapabilityRegistry.discover(capabilities)
            if capabilities
            else MVPCapabilityRegistry()
        )
        now = _service_time().time()
        remote_capabilities = {
            name: entry["runtime_sha256"]
            for name, entry in (execution_pool or {}).get("capabilities", {}).items()
        }
        if set(registry.hashes) & set(remote_capabilities):
            raise ValueError("Local and worker capability names collide")
        put(
            root / "research.json",
            dict(
                schema_version=3,
                study_id=uuid.uuid4().hex,
                methods_required=bool(registry.hashes or remote_capabilities),
                method_review_scope=method_review_scope or "study",
                workflow="minimal",
                registration_policy=dict(director_can_tune=True),
                completion_policy=completion_policy,
                execution_backend=execution_backend,
                artifact_policy=artifact_policy or "remote",
                solver_development_policy=dict(
                    allowed=True if allow_solver_development is None else allow_solver_development,
                    source="operator_launch_setting",
                    preserve_reference=True,
                    qualification="source_bound_methods_review",
                ),
                swarm_policy=dict(
                    enabled=True if swarm_enabled is None else bool(swarm_enabled),
                    max_workers=max_swarm_workers,
                ),
                hypothesis=hypothesis,
                created_at=now,
                deadline=now + wall_seconds,
                **(
                    {
                        "finalization_policy": {
                            "reserve_seconds": report_reserve_seconds,
                            "compute_deadline": now + wall_seconds - report_reserve_seconds,
                        }
                    }
                    if report_reserve_seconds is not None and report_reserve_seconds > 0
                    else {}
                ),
                capabilities=str(Path(capabilities).resolve()) if capabilities else None,
                capability_hashes=registry.hashes | remote_capabilities,
                max_experiment_bytes=initial_experiment,
                max_total_bytes=initial_total,
                **({"execution_pool": execution_pool} if execution_pool else {}),
            ),
        )
        return cls(root)

    @contextmanager
    def lock(self) -> Iterator[None]:
        with (self.root / ".service.lock").open("a") as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            yield

    def _read(self, kind: str, identifier: str) -> dict[str, Any]:
        if not identifier or any(
            c not in "abcdefghijklmnopqrstuvwxyz0123456789_-" for c in identifier
        ):
            raise ValueError("Invalid receipt ID")
        return json.loads((self.root / kind / (identifier + ".json")).read_text())

    def _all(self, kind: str) -> list[dict[str, Any]]:
        return [json.loads(p.read_text()) for p in sorted((self.root / kind).glob("*.json"))]

    def freeze_protocol(self, protocol: Any) -> None:
        """Bind operator requirements before research begins, including reviewer context."""
        if not isinstance(protocol, str):
            raise ValueError("Operator protocol must be text")
        with self.lock():
            manifest = json.loads((self.root / "research.json").read_text())
            if manifest.get("operator_protocol") is not None:
                if manifest["operator_protocol"] != protocol:
                    raise ValueError("Operator protocol is immutable within a study")
            else:
                if self._all("experiments") or self._all("commitments"):
                    raise ValueError("Cannot add an operator protocol retrospectively")
                manifest["operator_protocol"] = protocol
                manifest["protocol_sha256"] = hashlib.sha256(protocol.encode()).hexdigest()
                put(self.root / "research.json", manifest)
            self.manifest = manifest

    def _source(self, path: Any, *, source_root: Any = None) -> Path:
        base = Path(source_root).resolve() if source_root is not None else self.work.resolve()
        p = base / path
        if ".." in Path(path).parts:
            raise ValueError("Source paths cannot contain parent traversal")
        if Path(path).is_absolute() or not p.resolve().is_relative_to(base):
            if source_root is not None:
                raise ValueError(
                    "Use a relative source path; paths must stay inside the worker workspace"
                )
            raise ValueError("Use a source path inside the research directory")
        if not p.is_file() or p.is_symlink():
            raise ValueError("Source/input must be a regular local file")
        return p

    def _binding(
        self,
        source: Any,
        args: Any,
        inputs: Any,
        capability: Any,
        remote_inputs: Any = None,
        *,
        source_root: Any = None,
    ) -> dict[str, Any]:
        from .worker_protocol import distinct_files

        paths = list(dict.fromkeys([source, *inputs]))
        hashes = {p: sha(self._source(p, source_root=source_root)) for p in paths}
        resident = self.resolve_remote_inputs(remote_inputs)
        if {Path(p).as_posix() for p in hashes} & set(resident):
            raise ValueError("Remote input destinations cannot replace local source or inputs")
        distinct_files([*hashes, *resident])
        runtime = None
        remote = (self.execution_pool() or {}).get("capabilities", {}).get(capability)
        if capability:
            if remote:
                runtime = remote["runtime_sha256"]
            else:
                registry = MVPCapabilityRegistry.discover(
                    self.manifest["capabilities"],
                    names=(capability,),
                )
                runtime = registry.get(capability).contract_hash
            if runtime != self.capability_hashes().get(capability):
                raise ValueError("Capability identity changed since study creation")
        if (
            resident
            and capability
            and (not remote or remote["machine"] != next(iter(resident.values()))["machine"])
        ):
            raise ValueError("Choose a capability on the resident inputs' worker")
        return dict(
            source=source,
            args=list(args),
            inputs=hashes,
            capability=capability,
            runtime_sha256=runtime,
            **({"worker_capability": remote["worker_capability"]} if remote else {}),
            **({"remote_inputs": resident} if resident else {}),
        )
