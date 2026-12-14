"""Supervisor integration for asynchronous temporary workers."""

from __future__ import annotations

import os
import signal
import time
import uuid
from contextlib import suppress
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

from .process_identity import is_self_or_own_session
from .research_helper_runtime import owned_alive, process_stat, stop_native
from .research_helpers import ACTIVE
from .research_limits import operating_limits
from .research_storage import dispatch_put
from .research_swarm import (
    SWARM_WORKER_ACTIVE,
    _effective_swarm_limits,
    _read_json_safe,
)
from .swarm_core import read_board

if TYPE_CHECKING:
    from .research_protocols import ResearchSupervisorHost

    class _HelperSupervisionHost(ResearchSupervisorHost, Protocol):
        _next_helper_poll: float
        _supervisor_boot_id: str

    class _SwarmSupervisionHost(ResearchSupervisorHost, Protocol):
        _next_swarm_poll: float
        _supervisor_boot_id: str

    _HelperBase = _HelperSupervisionHost
    _SwarmBase = _SwarmSupervisionHost
else:
    _HelperBase = object
    _SwarmBase = object


def _supervisor_boot_id(supervisor: Any) -> str:
    boot_id = getattr(supervisor, "_supervisor_boot_id", None)
    if not isinstance(boot_id, str) or not boot_id:
        boot_id = f"boot_{uuid.uuid4().hex}"
        supervisor._supervisor_boot_id = boot_id
    return boot_id


def _supervisor_launch_stamp(supervisor: Any) -> dict[str, Any]:
    stamp: dict[str, Any] = {
        "supervisor_boot_id": _supervisor_boot_id(supervisor),
        "supervisor_run_id": supervisor.state.get("run_id"),
    }
    self_stat = process_stat(os.getpid())
    if self_stat is not None:
        stamp["supervisor_process_identity"] = {
            "pid": self_stat["pid"],
            "starttime": self_stat["starttime"],
        }
    return stamp


def _is_prior_supervisor_launch(launch: Any, supervisor: Any) -> bool:
    if not isinstance(launch, dict):
        return False
    current_boot_id = _supervisor_boot_id(supervisor)
    prior_boot_id = launch.get("supervisor_boot_id")
    if isinstance(prior_boot_id, str) and prior_boot_id:
        return prior_boot_id != current_boot_id
    prior_sup_ident = launch.get("supervisor_process_identity")
    if isinstance(prior_sup_ident, dict):
        if not owned_alive(prior_sup_ident):
            return True
        self_stat = process_stat(os.getpid())
        if self_stat is not None and (
            prior_sup_ident.get("pid") != self_stat["pid"]
            or str(prior_sup_ident.get("starttime")) != str(self_stat["starttime"])
        ):
            return True
    current_run_id = supervisor.state.get("run_id")
    prior_run_id = launch.get("supervisor_run_id")
    return bool(prior_run_id and current_run_id and prior_run_id != current_run_id)


def _wait_for_reaped(identities: list[dict[str, Any]], timeout: float = 2.0) -> None:
    if not identities:
        return
    until = time.monotonic() + max(0.0, timeout)
    while time.monotonic() < until and any(owned_alive(identity) for identity in identities):
        time.sleep(0.05)


class HelperSupervision(_HelperBase):
    def process_helpers(self, *, dispatch: bool = True) -> None:
        if not (self.root / "help_requests").is_dir():
            return
        now = time.time()
        if dispatch and now < getattr(self, "_next_helper_poll", 0):
            return
        self._next_helper_poll = now + 2
        options = {
            "backend": getattr(self.args, "backend", "codex"),
            "model": self.args.model,
            "parent_control": str(self.directory / "control.json"),
            "supervisor_record": str(self.root / "operator_input" / "supervisor.json"),
            **_supervisor_launch_stamp(self),
        }
        for name in ("executable", "provider_config", "reasoning_effort"):
            value = getattr(self.args, name, None)
            if value is not None:
                options[name] = str(value) if isinstance(value, Path) else value
        if dispatch:
            helper_override = operating_limits(self.root).get("helper_workers")
            helper_cap = 2 if helper_override is None else helper_override
            self.service.dispatch_helpers(options, maximum=helper_cap)
        snapshot = self.service.help_status()
        collected = set(self.state.get("helper_usage_collected", []))
        changed = False
        for task in snapshot["tasks"]:
            if task["status"] in ACTIVE or task["id"] in collected:
                continue
            usage = task.get("usage", {})
            for thread, counts in usage.get("usage_by_thread", {}).items():
                key = task["id"] + ":" + thread
                self.state.setdefault("usage_by_thread", {})[key] = counts
                self.state.setdefault("usage_roles_by_thread", {})[key] = "helper"
            for thread in usage.get("usage_unreported_threads", {}):
                self.state.setdefault("usage_unreported_threads", {})[task["id"] + ":" + thread] = (
                    "helper"
                )
            self.state["usage_unidentified_calls"] = self.state.get(
                "usage_unidentified_calls", 0
            ) + usage.get("usage_unidentified_calls", 0)
            self.state["usage_incomplete_turns"] = self.state.get(
                "usage_incomplete_turns", 0
            ) + usage.get("usage_incomplete_turns", 0)
            collected.add(task["id"])
            changed = True
            self.event("helper_finished", task=task["id"], status=task["status"])
        notified = set(self.state.get("helper_feedback_notified", []))
        for request in snapshot["requests"]:
            if request["status"] == "resolved" and request["id"] not in notified:
                self.state.pop("waiting_for", None)
                self.service.wake_worker("Help response ready: " + request["id"])
                pending = self.state.setdefault("helper_feedback_pending", [])
                if request["id"] not in pending:
                    pending.append(request["id"])
                notified.add(request["id"])
                changed = True
        if changed:
            self.state.update(
                helper_usage_collected=sorted(collected),
                helper_feedback_notified=sorted(notified),
                usage_updated_at=time.time(),
            )
            self.save()

    def helper_feedback(self) -> list[dict[str, Any]]:
        requests = sorted(self.service._all("help_requests"), key=lambda r: r["created_at"])
        pending = set(self.state.get("helper_feedback_pending", []))
        resolved = [r for r in requests if r["status"] not in ACTIVE]
        recent = {r["id"] for r in resolved[-4:]}
        selected = [r for r in requests if r["status"] in ACTIVE or r["id"] in pending | recent]
        return [self.service.help_status(r["id"]) for r in selected]

    def recover_helpers(self) -> None:
        """Reap orphaned helper workers from prior runs and salvage usage on startup/resume."""
        if not (self.root / "help_requests").is_dir() and not (self.root / "helper_tasks").is_dir():
            return
        reaped: list[dict[str, Any]] = []
        for task in self.service._all("helper_tasks"):
            if task.get("status") not in ACTIVE:
                continue
            helper_dir = self.root / "helpers" / task["id"]
            launch = _read_json_safe(helper_dir / "launch.json")
            identity = task.get("process_identity")
            if _is_prior_supervisor_launch(launch, self):
                if owned_alive(identity) and not is_self_or_own_session(identity["pid"]):
                    with suppress(ProcessLookupError, PermissionError):
                        os.kill(identity["pid"], signal.SIGKILL)
                    reaped.append(identity)
                stop_native(helper_dir)
        _wait_for_reaped(reaped, timeout=2.0)
        self.service.reconcile_helpers()
        self.process_helpers(dispatch=False)

    def stop_helpers(self) -> None:
        """Finish bounded cleanup and usage collection before the final parent save."""
        self.service.cancel_helpers("Research supervisor stopped")
        until = time.monotonic() + 8
        while time.monotonic() < until:
            snapshot = self.service.help_status()
            if not any(task["status"] in ACTIVE for task in snapshot["tasks"]):
                break
            time.sleep(0.05)
        for task in self.service._all("helper_tasks"):
            if task["status"] not in ACTIVE:
                continue
            identity = task.get("process_identity")
            if owned_alive(identity) and not is_self_or_own_session(identity["pid"]):
                with suppress(ProcessLookupError, PermissionError):
                    os.kill(identity["pid"], signal.SIGKILL)
            stop_native(self.root / "helpers" / task["id"])
        until = time.monotonic() + 2
        while time.monotonic() < until:
            self.service.reconcile_helpers()
            if not any(task["status"] in ACTIVE for task in self.service._all("helper_tasks")):
                break
            time.sleep(0.05)
        self.process_helpers(dispatch=False)


def _drain_notice_seconds() -> float:
    from . import research_limits

    return float(getattr(research_limits, "SWARM_DRAIN_NOTICE_SECONDS", 120.0))


class SwarmSupervision(_SwarmBase):
    """Supervisor integration for autonomous multi-agent swarm workers."""

    def _swarm_launch_options(self) -> dict[str, Any]:
        options: dict[str, Any] = {
            "backend": getattr(self.args, "backend", "codex"),
            "model": self.args.model,
            "parent_control": str(self.directory / "control.json"),
            "supervisor_record": str(self.root / "operator_input" / "supervisor.json"),
            **_supervisor_launch_stamp(self),
        }
        for name in ("executable", "provider_config", "reasoning_effort"):
            value = getattr(self.args, name, None)
            if value is not None:
                options[name] = str(value) if isinstance(value, Path) else value
        return options

    def _fold_swarm_usage(self, prefix: str, usage: dict[str, Any]) -> None:
        if not isinstance(usage, dict):
            return
        for thread, counts in (usage.get("usage_by_thread") or {}).items():
            key = f"{prefix}:{thread}"
            self.state.setdefault("usage_by_thread", {})[key] = counts
            self.state.setdefault("usage_roles_by_thread", {})[key] = "swarm_worker"
        for thread in usage.get("usage_unreported_threads") or {}:
            self.state.setdefault("usage_unreported_threads", {})[f"{prefix}:{thread}"] = (
                "swarm_worker"
            )
        self.state["usage_unidentified_calls"] = self.state.get(
            "usage_unidentified_calls", 0
        ) + int(usage.get("usage_unidentified_calls") or 0)
        self.state["usage_incomplete_turns"] = self.state.get(
            "usage_incomplete_turns", 0
        ) + int(usage.get("usage_incomplete_turns") or 0)

    def recover_swarms(self) -> None:
        """Reap orphaned swarm workers from prior runs and salvage usage on startup/resume."""
        recover_helpers = getattr(self, "recover_helpers", None)
        if callable(recover_helpers):
            recover_helpers()
        if not (self.root / "swarms").is_dir() and not (self.root / "swarm_workers").is_dir():
            return
        reaped: list[dict[str, Any]] = []
        for worker in self.service._all("swarm_workers"):
            if worker.get("status") not in SWARM_WORKER_ACTIVE:
                continue
            worker_dir = self.root / worker["worker_dir"]
            launch = _read_json_safe(worker_dir / "launch.json")
            identity = worker.get("process_identity")
            if _is_prior_supervisor_launch(launch, self):
                if owned_alive(identity) and not is_self_or_own_session(identity["pid"]):
                    with suppress(ProcessLookupError, PermissionError):
                        os.kill(identity["pid"], signal.SIGKILL)
                    reaped.append(identity)
                stop_native(worker_dir)
        _wait_for_reaped(reaped, timeout=2.0)
        self.service.reconcile_swarms()
        self.process_swarms(dispatch=False)

    def _maybe_send_swarm_drain_notice(self, now: float) -> None:
        from .autonomous_flags import unhobble_core_enabled

        if unhobble_core_enabled(self.service.manifest):
            return
        policy = self.service.manifest.get("finalization_policy")
        if not isinstance(policy, dict) or "compute_deadline" not in policy:
            return
        remaining = float(policy["compute_deadline"]) - now
        if not (0.0 < remaining <= _drain_notice_seconds()):
            return
        notified_swarms: set[str] = set()
        for worker in self.service._all("swarm_workers"):
            if worker.get("status") != "running" or worker.get("drain_notified"):
                continue
            with self.service.lock():
                current = self.service._read("swarm_workers", worker["id"])
                if current.get("status") != "running" or current.get("drain_notified"):
                    continue
                current["drain_notified"] = True
                current["updated_at"] = now
                dispatch_put(self.root / "swarm_workers" / f"{current['id']}.json", current)
            notified_swarms.add(worker["swarm_id"])
        for swarm_id in sorted(notified_swarms):
            with suppress(OSError, ValueError):
                self.service.swarm_post(
                    swarm_id,
                    f"Protected report time begins in {remaining:.0f}s. Wrap up current work, "
                    "save deliverables, and write HELPER_RESULT.json now.",
                    recipient="all",
                    kind="alert",
                    steer_live=True,
                    sender="supervisor",
                    sender_role="coordinator",
                )

    def process_swarms(self, *, dispatch: bool = True) -> None:
        """Poll swarms (1s throttle), send drain warnings, dispatch workers, roll up usage."""
        if not (self.root / "swarms").is_dir() and not (self.root / "swarm_workers").is_dir():
            return
        now = time.time()
        if dispatch and now < getattr(self, "_next_swarm_poll", 0.0):
            return
        self._next_swarm_poll = now + 1.0
        started: list[dict[str, Any]] = []
        if dispatch:
            self._maybe_send_swarm_drain_notice(now)
            limits = _effective_swarm_limits(self.root, manifest=self.service.manifest)
            started = self.service.dispatch_swarms(
                self._swarm_launch_options(), maximum=limits["max_workers"]
            )
            for item in started:
                self.event(
                    "swarm_worker_started",
                    swarm=item["swarm_id"],
                    worker=item["id"],
                    name=item["name"],
                    role=item["role"],
                )
        else:
            self.service.reconcile_swarms()
        snapshot = self.service.swarm_status(None, include_board=False, compact=True)
        workers = self.service._all("swarm_workers")
        collected = set(self.state.get("swarm_usage_collected", []))
        notified_workers = set(self.state.get("swarm_feedback_notified", []))
        notified_swarms = set(self.state.get("swarm_completed_notified", []))
        changed = False
        for item in started:
            if item["swarm_id"] in notified_swarms:
                notified_swarms.discard(item["swarm_id"])
                changed = True
        for worker in workers:
            for idx, attempt_usage in enumerate(worker.get("usage_attempts") or []):
                marker = f"{worker['id']}:attempt:{idx}"
                if marker not in collected:
                    self._fold_swarm_usage(f"{worker['id']}:a{idx}", attempt_usage)
                    collected.add(marker)
                    changed = True
            if worker["status"] in SWARM_WORKER_ACTIVE:
                continue
            attempt_idx = int(worker.get("retry_count") or 0)
            attempt_marker = f"{worker['id']}:attempt:{attempt_idx}"
            if attempt_marker not in collected:
                self._fold_swarm_usage(
                    f"{worker['id']}:a{attempt_idx}", worker.get("usage") or {}
                )
                collected.add(attempt_marker)
                changed = True
                self.event(
                    "swarm_worker_finished",
                    swarm=worker["swarm_id"],
                    worker=worker["id"],
                    name=worker["name"],
                    status=worker["status"],
                    attempt=attempt_idx,
                )
            if attempt_marker not in notified_workers:
                pending = self.state.setdefault("swarm_feedback_pending", [])
                if attempt_marker not in pending:
                    pending.append(attempt_marker)
                notified_workers.add(attempt_marker)
                changed = True
        for swarm in snapshot.get("swarms", []):
            sid = swarm["id"]
            if swarm.get("status") == "running":
                if sid in notified_swarms:
                    notified_swarms.discard(sid)
                    changed = True
            elif sid not in notified_swarms:
                self.state.pop("waiting_for", None)
                self.service.wake_worker("Swarm completed: " + sid)
                notified_swarms.add(sid)
                changed = True
        if changed:
            self.state.update(
                swarm_usage_collected=sorted(collected),
                swarm_feedback_notified=sorted(notified_workers),
                swarm_completed_notified=sorted(notified_swarms),
                usage_updated_at=time.time(),
            )
            self.save()

    def swarm_feedback(self) -> dict[str, Any]:
        """Compact swarm summary and unread board updates for the Leader worker prompt."""
        if not (self.root / "swarms").is_dir() and not (self.root / "swarm_workers").is_dir():
            return {}
        snapshot = self.service.swarm_status(None, include_board=False, compact=True)
        if not snapshot.get("swarms"):
            return {}
        cursors = self.state.get("swarm_board_cursor", {})
        unread: list[dict[str, Any]] = []
        for swarm in snapshot["swarms"]:
            sid = swarm["id"]
            swarm_dir = self.root / "swarms" / sid
            since = int(cursors.get(sid, 0))
            entries = read_board(swarm_dir, since_seq=since, limit=12)
            for entry in entries:
                unread.append({**entry, "swarm_id": sid})
        unread.sort(key=lambda e: (float(e.get("timestamp") or 0.0), int(e.get("seq") or 0)))
        return {
            "enabled": snapshot["enabled"],
            "effective_max_workers": snapshot["effective_max_workers"],
            "counts": snapshot["counts"],
            "active_workers": snapshot["active_workers"],
            "recent_completed": snapshot["recent_completed"],
            "unread_board": unread[-12:],
            "swarms": [
                {
                    "id": s["id"],
                    "title": s["title"],
                    "status": s["status"],
                    "counts": s["counts"],
                    "head_seq": s["head_seq"],
                }
                for s in snapshot["swarms"][:8]
            ],
        }

    def stop_swarms(
        self,
        reason: str = "Research supervisor stopped",
        *,
        wait_seconds: float = 8.0,
    ) -> None:
        """Synchronously stop active swarm workers, reap native trees, and collect all usage."""
        if not (self.root / "swarms").is_dir() and not (self.root / "swarm_workers").is_dir():
            return
        self.service.cancel_swarms(reason, actor="supervisor")
        until = time.monotonic() + max(0.0, float(wait_seconds))
        while time.monotonic() < until:
            self.service.reconcile_swarms()
            if not any(
                w["status"] in SWARM_WORKER_ACTIVE for w in self.service._all("swarm_workers")
            ):
                break
            time.sleep(0.05)
        for worker in self.service._all("swarm_workers"):
            if worker["status"] not in SWARM_WORKER_ACTIVE:
                continue
            identity = worker.get("process_identity")
            if owned_alive(identity) and not is_self_or_own_session(identity["pid"]):
                with suppress(ProcessLookupError, PermissionError):
                    os.kill(identity["pid"], signal.SIGKILL)
            stop_native(self.root / worker["worker_dir"])
        until = time.monotonic() + 2.0
        while time.monotonic() < until:
            self.service.reconcile_swarms()
            if not any(
                w["status"] in SWARM_WORKER_ACTIVE for w in self.service._all("swarm_workers")
            ):
                break
            time.sleep(0.05)
        self.process_swarms(dispatch=False)
