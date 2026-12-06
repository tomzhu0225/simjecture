"""Swarm DAG reconciliation, batched worker dispatch, and non-blocking child reaping."""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import threading
from contextlib import suppress
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

from .provider_retry import provider_cooldown_remaining
from .research_helper_runtime import recover_usage
from .research_storage import dispatch_put as put
from .research_swarm_common import (
    SWARM_WORKER_ACTIVE,
    _effective_swarm_limits,
    _merge_usage,
    _owned_alive,
    _read_json_safe,
    _stop_native,
    _swarm_subprocess,
    _swarm_time,
)
from .research_swarm_staging import load_context_snapshots, prepare_worker_workspace
from .swarm_core import (
    SWARM_NON_SUCCESS_TERMINAL,
    SWARM_SUCCESS_STATES,
    aggregate_swarm_status,
)

if TYPE_CHECKING:
    from .research_protocols import ResearchServiceHost

    class _SwarmSchedulerHost(ResearchServiceHost, Protocol):
        def _cancel_worker_locked(
            self, worker: dict[str, Any], *, reason: str, actor: str
        ) -> bool: ...
else:
    _SwarmSchedulerHost = object

_ACTIVE_CHILDREN: list[subprocess.Popen[Any]] = []
_ACTIVE_CHILDREN_LOCK = threading.Lock()


def _reap_children() -> None:
    """Reap finished swarm worker Popen handles without spawning reaper threads."""
    with _ACTIVE_CHILDREN_LOCK:
        still_running: list[subprocess.Popen[Any]] = []
        for child in _ACTIVE_CHILDREN:
            with suppress(OSError):
                if child.poll() is None:
                    still_running.append(child)
        _ACTIVE_CHILDREN[:] = still_running


def _track_child(child: subprocess.Popen[Any]) -> None:
    with _ACTIVE_CHILDREN_LOCK:
        still_running: list[subprocess.Popen[Any]] = []
        for existing in _ACTIVE_CHILDREN:
            with suppress(OSError):
                if existing.poll() is None:
                    still_running.append(existing)
        still_running.append(child)
        _ACTIVE_CHILDREN[:] = still_running


class SwarmSchedulerMixin(_SwarmSchedulerHost):
    """Scheduling and reconciliation operations mixed into ResearchService via SwarmService."""

    def _prepare_worker_workspace(
        self,
        swarm_record: dict[str, Any],
        worker_record: dict[str, Any],
        member_by_name: dict[str, dict[str, Any]],
        *,
        recent_notes: list[dict[str, Any]] | None = None,
        evidence_records: list[dict[str, Any]] | None = None,
    ) -> None:
        prepare_worker_workspace(
            self,
            swarm_record,
            worker_record,
            member_by_name,
            recent_notes=recent_notes,
            evidence_records=evidence_records,
        )

    def reconcile_swarms(self) -> dict[str, Any]:
        """Reap dead/expired swarm workers, advance DAG stages, and update swarm statuses."""
        _reap_children()
        swarms_root = self.root / "swarms"
        workers_root = self.root / "swarm_workers"
        if not swarms_root.is_dir() and not workers_root.is_dir():
            return {"reconciled": 0, "skipped": 0, "unblocked": 0}
        reconciled = skipped = unblocked = 0
        with self.lock():
            if not swarms_root.is_dir():
                return {"reconciled": 0, "skipped": 0, "unblocked": 0}
            for swarm_json in sorted(swarms_root.glob("*/swarm.json")):
                if swarm_json.is_symlink() or swarm_json.parent.is_symlink():
                    continue
                swarm_dir = swarm_json.parent
                swarm = _read_json_safe(swarm_json)
                if not swarm or not swarm.get("id"):
                    continue
                workers = [
                    self._read("swarm_workers", mid)
                    for mid in swarm.get("member_ids", [])
                    if (workers_root / f"{mid}.json").is_file()
                ]
                now = float(_swarm_time().time())
                for w in workers:
                    if w["status"] not in {"queued", "running"}:
                        continue
                    identity = w.get("process_identity")
                    lost = (bool(identity) and not _owned_alive(identity)) or (
                        w["status"] == "running" and not identity
                    )
                    expired = (
                        not lost
                        and w.get("deadline") is not None
                        and now >= float(w["deadline"])
                        and (w["status"] == "running" or bool(identity))
                    )
                    if not (lost or expired):
                        continue
                    worker_dir = self.root / w["worker_dir"]
                    if expired and identity and _owned_alive(identity):
                        with suppress(ProcessLookupError):
                            os.kill(identity["pid"], signal.SIGKILL)
                    _stop_native(worker_dir)
                    w.update(
                        status="cancelled"
                        if w.get("cancel_requested")
                        else "timed_out"
                        if expired
                        else "failed",
                        finished_at=now,
                        updated_at=now,
                        error=w.get("cancellation_reason") or "Swarm worker cancelled"
                        if w.get("cancel_requested")
                        else "Swarm worker deadline expired before a validated handoff"
                        if expired
                        else "Swarm worker exited without a validated handoff receipt",
                        usage=_merge_usage(
                            w.get("usage"), recover_usage(worker_dir, role="swarm_worker")
                        ),
                    )
                    put(workers_root / f"{w['id']}.json", w)
                    reconciled += 1
                by_name = {w["name"]: w for w in workers}
                swarm_cancelled = (swarm_dir / "control.json").is_file()
                if swarm_cancelled:
                    control = _read_json_safe(swarm_dir / "control.json")
                    cancel_reason = (
                        str(control.get("reason") or "").strip()
                        or "Swarm cancelled before worker launch"
                    )
                    cancel_actor = str(control.get("actor") or "").strip() or "supervisor"
                    for w in workers:
                        if (w["status"] == "queued" and not w.get("process_identity")) or (
                            w["status"] in {"queued", "running"}
                            and w.get("process_identity")
                            and not w.get("cancel_requested")
                        ):
                            self._cancel_worker_locked(
                                w, reason=cancel_reason, actor=cancel_actor
                            )
                            reconciled += 1
                progressed = True
                while progressed:
                    progressed = False
                    for w in workers:
                        if w["status"] != "waiting_deps":
                            continue
                        if swarm_cancelled:
                            w.update(
                                status="cancelled",
                                cancel_requested=True,
                                finished_at=now,
                                updated_at=now,
                                error="Swarm cancelled before dependencies completed",
                            )
                            put(workers_root / f"{w['id']}.json", w)
                            progressed = True
                            continue
                        deps = [by_name.get(d) for d in w.get("depends_on", [])]
                        failed_dep = next(
                            (d for d in deps if d and d["status"] in SWARM_NON_SUCCESS_TERMINAL),
                            None,
                        )
                        if failed_dep is not None:
                            w.update(
                                status="skipped",
                                finished_at=now,
                                updated_at=now,
                                error=(
                                    f"Skipped because upstream dependency {failed_dep['name']!r} "
                                    f"ended as {failed_dep['status']}"
                                ),
                            )
                            put(workers_root / f"{w['id']}.json", w)
                            skipped += 1
                            progressed = True
                        elif all(d and d["status"] in SWARM_SUCCESS_STATES for d in deps):
                            w.update(status="queued", updated_at=now)
                            put(workers_root / f"{w['id']}.json", w)
                            unblocked += 1
                            progressed = True
                statuses = [w["status"] for w in workers]
                saved = "cancelled" if swarm_cancelled else str(swarm.get("status", "running"))
                new_status = aggregate_swarm_status(statuses, saved_status=saved)
                if new_status != swarm.get("status") or (
                    new_status != "running" and swarm.get("finished_at") is None
                ):
                    swarm["status"] = new_status
                    swarm["updated_at"] = now
                    if new_status != "running" and swarm.get("finished_at") is None:
                        swarm["finished_at"] = now
                    put(swarm_json, swarm)
        return {"reconciled": reconciled, "skipped": skipped, "unblocked": unblocked}

    def dispatch_swarms(
        self, options: dict[str, Any], *, maximum: int | None = None
    ) -> list[dict[str, Any]]:
        """Launch ready queued swarm workers up to effective cap (None = uncapped, 0 = paused)."""
        from .mvp_launch import read_process_identity
        from .research_finalization import execution_deadline

        self.reconcile_swarms()
        if self.campaign_closeout():
            self.cancel_swarms("Investigation finished", actor="supervisor")
            return []
        limits = _effective_swarm_limits(self.root, manifest=self.manifest)
        if not limits["enabled"]:
            return []
        policy_cap = limits["max_workers"]
        if policy_cap is None:
            global_cap = maximum
        elif maximum is None:
            global_cap = policy_cap
        else:
            global_cap = min(policy_cap, maximum)
        if global_cap is not None and global_cap <= 0:
            return []
        cooldown = provider_cooldown_remaining(self.root)
        if cooldown["fatal"] or cooldown["remaining_seconds"] > 0:
            return []
        swarms_root = self.root / "swarms"
        workers_root = self.root / "swarm_workers"
        if not swarms_root.is_dir() or not workers_root.is_dir():
            return []
        started: list[dict[str, Any]] = []
        sup_record_path = Path(
            options.get("supervisor_record") or (self.root / "operator_input" / "supervisor.json")
        )
        sup_identity_snapshot = _read_json_safe(sup_record_path) or None
        subproc = _swarm_subprocess()
        clock = _swarm_time()
        with self.lock():
            all_workers = self._all("swarm_workers")
            by_id = {w["id"]: w for w in all_workers}
            occupied_global = sum(
                1
                for w in all_workers
                if w["status"] in {"queued", "running"} and bool(w.get("process_identity"))
            )
            swarms = sorted(
                (
                    (p.parent, _read_json_safe(p))
                    for p in swarms_root.glob("*/swarm.json")
                    if not p.is_symlink() and not p.parent.is_symlink()
                ),
                key=lambda item: float(item[1].get("created_at") or 0.0),
            )
            cached_snapshots: tuple[list[dict[str, Any]], list[dict[str, Any]]] | None = None
            for swarm_dir, swarm_record in swarms:
                if not swarm_record or not swarm_record.get("id"):
                    continue
                if (swarm_dir / "control.json").is_file():
                    continue
                swarm_cap = swarm_record.get("max_concurrent")
                s_workers = [
                    by_id[mid] for mid in swarm_record.get("member_ids", []) if mid in by_id
                ]
                by_name = {w["name"]: w for w in s_workers}
                occupied_swarm = sum(
                    1
                    for w in s_workers
                    if w["status"] in {"queued", "running"} and bool(w.get("process_identity"))
                )
                ready = sorted(
                    (
                        w
                        for w in s_workers
                        if w["status"] == "queued"
                        and not w.get("process_identity")
                        and not w.get("cancel_requested")
                    ),
                    key=lambda w: (
                        int(w.get("stage", 0)),
                        float(w.get("created_at") or 0.0),
                        w["id"],
                    ),
                )
                for w in ready:
                    if global_cap is not None and occupied_global >= global_cap:
                        return started
                    if swarm_cap is not None and occupied_swarm >= swarm_cap:
                        break
                    now = float(clock.time())
                    cutoff = execution_deadline(self.manifest)
                    effective_cutoff = (
                        cutoff - 10.0
                        if (self.manifest.get("finalization_policy") and cutoff - now > 10.0)
                        else cutoff
                    )
                    worker_deadline = min(effective_cutoff, now + float(w["timeout_seconds"]))
                    if worker_deadline <= now:
                        w.update(
                            status="timed_out",
                            finished_at=now,
                            updated_at=now,
                            error="Compute deadline reached before launch",
                        )
                        put(workers_root / f"{w['id']}.json", w)
                        continue
                    if cached_snapshots is None:
                        cached_snapshots = load_context_snapshots(self)
                    recent_notes, evidence_records = cached_snapshots
                    try:
                        self._prepare_worker_workspace(
                            swarm_record,
                            w,
                            by_name,
                            recent_notes=recent_notes,
                            evidence_records=evidence_records,
                        )
                    except (OSError, ValueError) as error:
                        w.update(status="failed", finished_at=now, updated_at=now, error=str(error))
                        put(workers_root / f"{w['id']}.json", w)
                        continue
                    worker_dir = self.root / w["worker_dir"]
                    launch_opts = dict(options)
                    for override_key in ("backend", "model", "reasoning_effort"):
                        if w.get(override_key) is not None:
                            launch_opts[override_key] = w[override_key]
                    launch_opts.setdefault("supervisor_record", str(sup_record_path))
                    if sup_identity_snapshot and "supervisor_identity" not in launch_opts:
                        launch_opts["supervisor_identity"] = sup_identity_snapshot
                    put(worker_dir / "launch.json", launch_opts)
                    w["deadline"] = worker_deadline
                    w["updated_at"] = now
                    put(workers_root / f"{w['id']}.json", w)
                    command = [
                        sys.executable,
                        "-m",
                        "conjecture_solver.research_swarm",
                        "--root",
                        str(self.root),
                        "--execute",
                        w["id"],
                    ]
                    with (worker_dir / "worker.log").open("a", encoding="utf-8") as log:
                        child = subproc.Popen(
                            command,
                            stdout=log,
                            stderr=log,
                            stdin=subproc.DEVNULL,
                            start_new_session=True,
                            env=dict(
                                os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[1])
                            ),
                        )
                    try:
                        identity = read_process_identity(child.pid, argv=command)
                        if identity is None:
                            raise RuntimeError("Cannot track swarm worker process identity")
                        w["process_identity"] = identity.model_dump(mode="json")
                        put(workers_root / f"{w['id']}.json", w)
                    except BaseException:
                        child.kill()
                        child.wait(timeout=5)
                        raise
                    _track_child(child)
                    occupied_global += 1
                    occupied_swarm += 1
                    started.append(
                        {
                            "id": w["id"],
                            "swarm_id": swarm_record["id"],
                            "name": w["name"],
                            "role": w["role"],
                            "stage": w["stage"],
                        }
                    )
        return started

    def pending_swarm_work(self) -> bool:
        """Return True when any swarm worker is running or ready to dispatch/reconcile."""
        workers_root = self.root / "swarm_workers"
        if not workers_root.is_dir():
            return False
        workers = self._all("swarm_workers")
        if any(w.get("status") == "running" for w in workers):
            return True
        limits = _effective_swarm_limits(self.root, manifest=self.manifest)
        can_dispatch = bool(limits["enabled"]) and (
            limits["max_workers"] is None or int(limits["max_workers"]) > 0
        )
        if can_dispatch and any(w.get("status") == "queued" for w in workers):
            return True
        by_swarm: dict[str, dict[str, dict[str, Any]]] = {}
        for w in workers:
            by_swarm.setdefault(str(w.get("swarm_id") or ""), {})[w["name"]] = w
        for w in workers:
            if w.get("status") != "waiting_deps":
                continue
            swarm_map = by_swarm.get(str(w.get("swarm_id") or ""), {})
            deps = [swarm_map.get(dep) for dep in w.get("depends_on", [])]
            if deps and all(d and d.get("status") not in SWARM_WORKER_ACTIVE for d in deps):
                return True
        return False
