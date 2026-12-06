"""Durable worker waits; the campaign clock and host supervision keep running."""

from __future__ import annotations

import json
import time
from typing import TYPE_CHECKING

from .research_storage import dispatch_put as put

if TYPE_CHECKING:
    from .research_protocols import ResearchServiceHost as _WaitingServiceBase
else:
    _WaitingServiceBase = object


class WaitingService(_WaitingServiceBase):
    def _operator_ids(self):
        return sorted(p.stem for p in (self.root / "operator_steering/messages").glob("*.json"))

    def _resolve_swarm_wait_ids(self, values):
        resolved = []
        valid_chars = frozenset("abcdefghijklmnopqrstuvwxyz0123456789_-")
        for item in values:
            if not item or any(c not in valid_chars for c in item):
                raise ValueError(f"Unknown swarm worker or swarm ID: {item}")
            if item.startswith("swarm_"):
                swarm_dir = self.root / "swarms" / item
                swarm_file = swarm_dir / "swarm.json"
                if (
                    swarm_dir.is_symlink()
                    or swarm_file.is_symlink()
                    or not swarm_file.is_file()
                ):
                    raise ValueError(f"Unknown swarm worker or swarm ID: {item}")
                try:
                    record = json.loads(swarm_file.read_text(encoding="utf-8"))
                except (OSError, ValueError) as exc:
                    raise ValueError(f"Unknown swarm worker or swarm ID: {item}") from exc
                member_ids = record.get("member_ids") if isinstance(record, dict) else None
                if not isinstance(member_ids, list) or not member_ids:
                    raise ValueError(f"Swarm has no member workers: {item}")
                for member_id in member_ids:
                    if not isinstance(member_id, str):
                        raise ValueError(f"Unknown swarm worker or swarm ID: {member_id}")
                    try:
                        self._read("swarm_workers", member_id)
                    except (FileNotFoundError, ValueError) as exc:
                        raise ValueError(
                            f"Unknown swarm worker or swarm ID: {member_id}"
                        ) from exc
                    resolved.append(member_id)
            else:
                try:
                    self._read("swarm_workers", item)
                except FileNotFoundError:
                    raise ValueError(f"Unknown swarm worker or swarm ID: {item}") from None
                resolved.append(item)
        return list(dict.fromkeys(resolved))

    def wait(
        self,
        reason,
        *,
        experiments=(),
        reviews=(),
        methods=(),
        reports=(),
        help_requests=(),
        helpers=(),
        swarm_workers=(),
        for_operator=False,
    ):
        if not isinstance(reason, str) or not 8 <= len(reason.strip()) <= 2400:
            raise ValueError("Waiting requires a concrete reason of 8 to 2400 characters")
        if type(for_operator) is not bool:
            raise ValueError("for_operator must be a boolean")
        subjects = {}
        for kind, values, max_items in (
            ("experiments", experiments, 64),
            ("reviews", reviews, 64),
            ("methods", methods, 64),
            ("report_requests", reports, 64),
            ("help_requests", help_requests, 64),
            ("helper_tasks", helpers, 64),
            ("swarm_workers", swarm_workers, None),
        ):
            if not isinstance(values, (list, tuple)) or (
                max_items is not None and len(values) > max_items
            ):
                raise ValueError(
                    "Wait subjects must be lists of at most 64 receipt IDs"
                    if max_items is not None
                    else "Wait subjects must be lists of receipt IDs"
                )
            if any(not isinstance(identifier, str) for identifier in values):
                raise ValueError("Wait subjects must contain receipt IDs, not objects or numbers")
            if kind == "swarm_workers":
                identifiers = self._resolve_swarm_wait_ids(values)
            else:
                identifiers = list(dict.fromkeys(values))
                for identifier in identifiers:
                    self._read(kind, identifier)
            if identifiers:
                subjects[kind] = identifiers
        if not subjects and not for_operator:
            raise ValueError(
                "Choose a pending receipt or for_operator=True; do not poll unchanged status"
            )
        if self.manifest["deadline"] <= time.time():
            raise ValueError("Campaign deadline reached")
        with self.lock():
            delivery = self.root / "operator_steering/delivery.json"
            delivered = json.loads(delivery.read_text()) if delivery.exists() else {}
            put(
                self.root / "worker_wait.json",
                dict(
                    status="waiting",
                    reason=reason.strip(),
                    subjects=subjects,
                    for_operator=for_operator,
                    operator_ids=sorted(delivered),
                    created_at=time.time(),
                    deadline=self.manifest["deadline"],
                    authority="Worker wait",
                ),
            )
        return self.waiting_status()

    def waiting_status(self):
        path = self.root / "worker_wait.json"
        if not path.exists():
            return dict(status="active")
        with self.lock():
            if not path.exists():
                return dict(status="active")
            value = json.loads(path.read_text())
            if value["status"] != "waiting":
                return value
            changes = []
            for kind, identifiers in value["subjects"].items():
                for identifier in identifiers:
                    record = self._read(kind, identifier)
                    if record["status"] not in {"queued", "running", "waiting_deps"}:
                        changes.append(dict(kind=kind, id=identifier, status=record["status"]))
            # New steering always wakes a parked worker, irrespective of wait subjects.
            if set(self._operator_ids()) - set(value["operator_ids"]):
                changes.append(dict(kind="operator_steering", status="new_guidance"))
            if changes:
                value.update(status="woken", wake_events=changes, woken_at=time.time())
                put(path, value)
            return value

    def wake_worker(self, reason):
        path = self.root / "worker_wait.json"
        with self.lock():
            if path.exists():
                value = json.loads(path.read_text())
                value.update(status="woken", wake_reason=reason, woken_at=time.time())
                put(path, value)
