"""Study status snapshot assembly and compact projection."""

from __future__ import annotations

import sys
import time as _stdlib_time
from typing import TYPE_CHECKING, Any, Protocol

if TYPE_CHECKING:
    from .research_protocols import ResearchServiceHost

    class _SnapshotHost(ResearchServiceHost, Protocol):
        def reconcile_workers(self) -> None: ...
        def reconcile_report_assessments(self) -> Any: ...
        def review_blockers(self, request: dict[str, Any]) -> list[str]: ...
        def artifact_storage(self) -> dict[str, Any]: ...
        def resource_policy(self) -> dict[str, Any]: ...
        def registration_status(self) -> dict[str, Any]: ...
        def solver_development_status(self, *, compact: bool = False) -> dict[str, Any]: ...
        def consolidated_approval(self) -> dict[str, Any]: ...
else:
    _SnapshotHost = object


def _service_time() -> Any:
    mod = sys.modules.get("conjecture_solver.research_service")
    return getattr(mod, "time", _stdlib_time) if mod is not None else _stdlib_time


class SnapshotService(_SnapshotHost):
    def status(self, *, compact: bool = False) -> dict[str, Any]:
        from .research_audit import study_findings
        from .research_budget import budget_status
        from .research_finalization import report_status

        clock = _service_time()
        self.reconcile_workers()
        self.reconcile_helpers()
        self.reconcile_swarms()
        self.reconcile_report_assessments()
        reviews = self._all("reviews")
        for request in reviews:
            if request["status"] == "queued":
                request["blocked_by_claims"] = self.review_blockers(request)
        accepted = [r for r in reviews if r.get("verdict", {}).get("decision") == "approved"]
        original_supported = any(
            r["claim"] == "root" and r["verdict"]["disposition"] == "supported" for r in accepted
        )
        original_falsified = any(
            r["claim"] == "root" and r["verdict"]["disposition"] == "falsified" for r in accepted
        )
        repair_supported = any(
            r["claim"] != "root" and r["verdict"]["disposition"] == "supported" for r in accepted
        )
        scientific_completed = original_supported or (
            original_falsified
            and (repair_supported or self.manifest.get("completion_policy") == "answer")
        )
        consolidated = (
            self.consolidated_approval() if hasattr(self, "consolidated_approval") else {}
        )
        if consolidated and (consolidated.get("verdict") or {}).get("decision") == "approved":
            c_verdict = consolidated["verdict"]
            if c_verdict.get("original_disposition") == "supported":
                original_supported = True
            elif c_verdict.get("original_disposition") == "falsified":
                original_falsified = True
                if c_verdict.get("repair_disposition") == "supported":
                    repair_supported = True
            scientific_completed = True
        closeout = self.campaign_closeout()
        now = clock.time()
        experiments = self._all("experiments")
        methods = self._all("methods")
        commitments = self._all("commitments")
        swarm_workers = self._all("swarm_workers")
        snapshot: dict[str, Any] = dict(
            finalization=report_status(self.root, self.manifest),
            report_assessments=self._all("report_requests"),
            worker_wait=self.waiting_status(),
            help_requests=self._all("help_requests"),
            helper_tasks=self._all("helper_tasks"),
            swarm_workers=swarm_workers,
            swarm_policy=self.manifest.get("swarm_policy"),
            workflow="minimal",
            hypothesis=self.manifest["hypothesis"],
            remaining_seconds=max(0, self.manifest["deadline"] - now),
            deadline=self.manifest["deadline"],
            resource_limits=self.storage_limits(),
            artifact_policy=self.artifact_policy(),
            artifact_storage=self.artifact_storage(),
            resource_policy=self.resource_policy(),
            registration=self.registration_status(),
            storage_adjustments=self._all("storage_adjustments"),
            solver_development=self.solver_development_status(compact=compact),
            completion_policy=self.manifest.get("completion_policy", "repair"),
            original_disposition="supported"
            if original_supported
            else "falsified"
            if original_falsified
            else "unresolved",
            completed=scientific_completed or bool(closeout),
            scientific_completed=scientific_completed,
            consolidated_approval=consolidated or None,
            campaign_closeout=closeout,
            experiments=experiments,
            commitments=commitments,
            reviews=reviews,
            methods=methods,
            capability_additions=self._all("capability_additions"),
            progress=self.progress_summary(max(0, self.manifest["deadline"] - now)),
        )
        snapshot["budget"] = budget_status(
            self.root, manifest=self.manifest, experiments=experiments
        )
        for experiment in experiments:
            linked = [r for r in reviews if experiment["id"] in r.get("experiments", [])]
            experiment["review_ids"] = [r["id"] for r in linked]
            experiment["scientific_status"] = (
                "reviewed"
                if any(r["status"] == "resolved" for r in linked)
                else "review_pending"
                if linked
                else "unreviewed"
            )
        snapshot["audit"] = study_findings(snapshot, self.manifest)

        if compact:
            snapshot["methods"] = [
                {k: m.get(k) for k in ["id", "created_at", "status", "scope", "binding", "verdict"]}
                for m in methods
            ]
            snapshot["experiments"] = [
                dict(
                    id=e["id"],
                    binding=e["binding"],
                    key=e.get("key"),
                    source=e["binding"].get("source"),
                    finished_at=e.get("finished_at"),
                    execution={
                        k: (e.get("execution") or {}).get(k)
                        for k in ("wall_seconds", "returncode", "timed_out")
                    },
                    error=e.get("error"),
                    created_at=e["created_at"],
                    status=e["status"],
                    parent_experiment=e.get("parent_experiment"),
                    started_at=e.get("started_at"),
                    timeout=e.get("timeout"),
                    monitor=e.get("monitor"),
                    telemetry=e.get("telemetry"),
                    cancel_requested=e.get("cancel_requested", False),
                    stop_reason=e.get("stop_reason"),
                    purpose=e.get("purpose"),
                    plan=e.get("plan"),
                    machine=e.get("machine", "local"),
                    resources=e.get("resources"),
                    remote_job=e.get("remote_job"),
                    remote_terminal_status=e.get("remote_terminal_status"),
                    artifact_policy=e.get("artifact_policy", self.artifact_policy()),
                    artifact_locations={
                        name: "coordinator" if name in e.get("artifacts", {}) else "worker"
                        for name in e["outputs"]
                        if name in e.get("artifacts", {}) or name in e.get("remote_artifacts", {})
                    },
                    collection_deferred=e.get("collection_deferred", False),
                    collection_cancel_requested=e.get("collection_cancel_requested", False),
                    transport_status=e.get("transport_status"),
                    assigned_gpu_ids=e.get("assigned_gpu_ids"),
                    commitment=e.get("commitment"),
                    outputs=e["outputs"],
                    stage=e.get("stage", "evidence"),
                    method=e.get("method"),
                    scientific_status=e.get("scientific_status", "unreviewed"),
                    review_ids=e.get("review_ids", []),
                    output_findings=e.get("output_findings", []),
                    workspace=str(self.root / "experiments" / e["id"] / "workspace"),
                    receipt=str(self.root / "experiments" / (e["id"] + ".json")),
                    **(
                        {"swarm_id": e["swarm_id"], "swarm_member": e.get("swarm_member")}
                        if e.get("swarm_id")
                        else {}
                    ),
                )
                for e in experiments
            ]
            snapshot["commitments"] = [
                {
                    k: c.get(k)
                    for k in [
                        "id",
                        "parent",
                        "statement",
                        "rationale",
                        "acceptance",
                        "numerical_bounds",
                    ]
                }
                for c in commitments
            ]
            snapshot["reviews"] = [
                {
                    k: r.get(k)
                    for k in ["id", "created_at", "claim", "status", "verdict", "blocked_by_claims"]
                }
                for r in reviews
            ]
            snapshot["swarm_workers"] = [
                {
                    k: w.get(k)
                    for k in (
                        "id",
                        "swarm_id",
                        "name",
                        "slug",
                        "role",
                        "stage",
                        "status",
                        "created_at",
                        "finished_at",
                        "summary",
                        "error",
                        "deliverables",
                    )
                    if k in w
                }
                for w in swarm_workers
            ]
        return snapshot
