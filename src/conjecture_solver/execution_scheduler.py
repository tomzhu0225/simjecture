"""Worker selection, allocation pruning, and unlocked SSH status probing."""

from __future__ import annotations

import math
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from .execution_registry import MachineRegistry, _safe_load_receipt
from .execution_transport import WorkerUnavailable, _pool_attr, ssh_endpoint
from .worker_protocol import ACTIVE, Resources, load, lock, private_put


def _resolve_candidates(
    pool: Mapping[str, Any],
    capability: str | None,
    requested: str | None,
) -> list[str]:
    if capability in pool["capabilities"]:
        chosen = pool["capabilities"][capability]["machine"]
        if requested and requested != chosen:
            raise ValueError("Capability is qualified on a different worker")
        return [chosen]
    if capability:
        raise ValueError("Use the advertised, machine-scoped capability alias")
    return [requested] if requested else list(pool["workers"])


def _entry_expired(entry: Mapping[str, Any], now: float) -> bool:
    entry_deadline = entry.get("deadline")
    if isinstance(entry_deadline, bool) or not isinstance(entry_deadline, (int, float)):
        return False
    return float(entry_deadline) <= now


def _entry_active(entry: Mapping[str, Any], now: float) -> bool:
    if _entry_expired(entry, now):
        return False
    receipt_path = entry.get("receipt")
    state = _safe_load_receipt(receipt_path) if receipt_path else {}
    status = state.get("status")
    if status in {"queued", "running"}:
        return True
    if not state:
        created = entry.get("created_at", 0)
        return isinstance(created, (int, float)) and not isinstance(created, bool) and (
            now - float(created) < 60
        )
    return False


def _prune_allocations(book: Mapping[str, Any], now: float) -> dict[str, Any]:
    return {
        job: entry
        for job, entry in book.items()
        if isinstance(entry, Mapping) and _entry_active(entry, now)
    }


def _lookup_endpoint(
    registry: MachineRegistry,
    machine_id: str,
    cache: dict[str, tuple[str, int] | None],
) -> tuple[str, int] | None:
    if machine_id not in cache:
        try:
            other = registry.machine(machine_id).model_dump(mode="json")
        except ValueError:
            cache[machine_id] = None
        else:
            cache[machine_id] = ssh_endpoint(other)
    return cache[machine_id]


def _has_busy_alternative(
    registry: MachineRegistry,
    identifier: str,
    endpoint: tuple[str, int] | None,
    book: Mapping[str, Any],
    now: float,
    endpoint_cache: dict[str, tuple[str, int] | None],
) -> bool:
    if endpoint is None:
        return False
    for entry in book.values():
        if not isinstance(entry, Mapping):
            continue
        other_machine = entry.get("machine")
        if not isinstance(other_machine, str) or other_machine == identifier:
            continue
        if _lookup_endpoint(registry, other_machine, endpoint_cache) != endpoint:
            continue
        if _entry_active(entry, now):
            return True
    return False


def select_worker(
    pool: Mapping[str, Any],
    capability: str | None,
    requested: str | None,
    resources: Resources | Mapping[str, Any] | None,
    *,
    reservation: str | None = None,
    receipt: str | Path | None = None,
    deadline: float | None = None,
    require_monitor: bool = False,
    _preprobed: Mapping[str, list[dict[str, Any]] | None] | None = None,
) -> tuple[str, dict[str, Any]]:
    validated_resources = Resources.model_validate(resources or {})
    if reservation and deadline is not None and (
        isinstance(deadline, bool)
        or not isinstance(deadline, (int, float))
        or not math.isfinite(deadline)
    ):
        raise ValueError("Reservation deadline must be finite")
    candidates = _resolve_candidates(pool, capability, requested)
    eligible: list[tuple[int, str]] = []
    registry_cls = _pool_attr("MachineRegistry", MachineRegistry)
    clock = _pool_attr("time", time)
    registry: MachineRegistry = registry_cls(pool["registry"])
    raw_book = load(registry.root / "allocations.json")
    book: dict[str, Any] = dict(raw_book) if isinstance(raw_book, Mapping) else {}
    now = clock.time()
    endpoint_cache: dict[str, tuple[str, int] | None] = {}
    alternate_active = False
    monitor_unavailable = False
    for identifier in candidates:
        if identifier not in pool["workers"]:
            raise ValueError("Machine is outside this study's frozen pool")
        worker_entry = pool["workers"][identifier]
        if require_monitor and not worker_entry["probe"].get("features", {}).get(
            "experiment_monitor"
        ):
            monitor_unavailable = True
            continue
        config = worker_entry["profile"]["config"]
        endpoint = ssh_endpoint(worker_entry["profile"])
        if _has_busy_alternative(registry, identifier, endpoint, book, now, endpoint_cache):
            alternate_active = True
            continue
        if (
            validated_resources.cpus > config["cpus"]
            or validated_resources.memory_mb > config["memory_mb"]
            or validated_resources.gpus > len(config["gpu_ids"])
        ):
            continue
        jobs: list[dict[str, Any]] | None
        if _preprobed is not None and identifier in _preprobed:
            jobs = _preprobed[identifier]
        else:
            try:
                jobs = registry.transport(identifier, frozen=worker_entry).call(
                    "status", timeout=5
                )["jobs"]
            except WorkerUnavailable:
                jobs = None
        if jobs is None:
            pressure = 1_000_000
        else:
            pressure = sum(r["status"] in ACTIVE for r in jobs)
            remote_ids = {r["id"] for r in jobs if r["status"] in ACTIVE}
            for job, entry in book.items():
                if (
                    not isinstance(entry, Mapping)
                    or entry.get("machine") != identifier
                    or job in remote_ids
                ):
                    continue
                if _entry_active(entry, now):
                    pressure += 1
        eligible.append((pressure, identifier))
    if not eligible:
        if monitor_unavailable:
            raise ValueError(
                "Selected frozen workers do not support live monitoring. Use monitor=None, "
                "or prepare an upgraded worker for a new study."
            )
        if alternate_active:
            raise ValueError(
                "Another execution profile for this SSH endpoint has active experiments. "
                "Use that profile or wait; alternative profiles share the same machine."
            )
        raise ValueError("No selected worker can satisfy the requested resources")
    selected = min(eligible)[1]
    if reservation:
        pruned = _prune_allocations(book, now)
        pruned[reservation] = {
            "machine": selected,
            "receipt": str(receipt) if receipt is not None else None,
            "deadline": deadline,
            "created_at": clock.time(),
        }
        private_put(registry.root / "allocations.json", pruned)
    return selected, validated_resources.model_dump(mode="json")


def _probe_candidates_unlocked(
    pool: Mapping[str, Any],
    capability: str | None,
    requested: str | None,
    resources: Resources | Mapping[str, Any] | None,
    *,
    require_monitor: bool = False,
) -> dict[str, list[dict[str, Any]] | None]:
    """Probe SSH/local worker status before acquiring the global registry lock."""
    validated_resources = Resources.model_validate(resources or {})
    candidates = _resolve_candidates(pool, capability, requested)
    registry_cls = _pool_attr("MachineRegistry", MachineRegistry)
    clock = _pool_attr("time", time)
    registry: MachineRegistry = registry_cls(pool["registry"])
    raw_book = load(registry.root / "allocations.json")
    book: dict[str, Any] = dict(raw_book) if isinstance(raw_book, Mapping) else {}
    now = clock.time()
    endpoint_cache: dict[str, tuple[str, int] | None] = {}
    preprobed: dict[str, list[dict[str, Any]] | None] = {}
    for identifier in candidates:
        if identifier not in pool["workers"]:
            continue
        worker_entry = pool["workers"][identifier]
        if require_monitor and not worker_entry["probe"].get("features", {}).get(
            "experiment_monitor"
        ):
            continue
        config = worker_entry["profile"]["config"]
        if (
            validated_resources.cpus > config["cpus"]
            or validated_resources.memory_mb > config["memory_mb"]
            or validated_resources.gpus > len(config["gpu_ids"])
        ):
            continue
        endpoint = ssh_endpoint(worker_entry["profile"])
        if _has_busy_alternative(registry, identifier, endpoint, book, now, endpoint_cache):
            continue
        try:
            preprobed[identifier] = registry.transport(identifier, frozen=worker_entry).call(
                "status", timeout=5
            )["jobs"]
        except WorkerUnavailable:
            preprobed[identifier] = None
    return preprobed


def reserve_worker(
    pool: Mapping[str, Any],
    capability: str | None,
    requested: str | None,
    resources: Resources | Mapping[str, Any] | None,
    *,
    reservation: str,
    receipt: str | Path,
    deadline: float,
    require_monitor: bool = False,
) -> tuple[str, dict[str, Any]]:
    preprobed = _probe_candidates_unlocked(
        pool,
        capability,
        requested,
        resources,
        require_monitor=require_monitor,
    )
    with lock(pool["registry"]):
        return select_worker(
            pool,
            capability,
            requested,
            resources,
            reservation=reservation,
            receipt=receipt,
            deadline=deadline,
            require_monitor=require_monitor,
            _preprobed=preprobed,
        )
