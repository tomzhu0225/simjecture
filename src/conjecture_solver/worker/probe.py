"""Worker readiness probes, heartbeats, configuration discovery, and instrument reads."""

from __future__ import annotations

import importlib.metadata
import os
import socket
import sys
from typing import Any

from ..worker_protocol import ACTIVE, PROTOCOL, checksum, contained, fingerprint
from .store import (
    WorkerHost,
    find_capability,
    worker_code_sha256,
    worker_load,
    worker_lock,
    worker_subprocess,
    worker_time,
)


def probe(worker: WorkerHost) -> dict[str, Any]:
    from ..execution import probe_execution_backend

    cfg = worker.config
    cap_registry = worker.registry()
    execution = probe_execution_backend(cfg.execution_backend)
    devices: list[dict[str, str]] = []
    if cfg.gpu_ids:
        inventory = worker_subprocess().run(
            ["nvidia-smi", "--query-gpu=index,uuid,name", "--format=csv,noheader,nounits"],
            capture_output=True,
            text=True,
            timeout=10,
            check=True,
        )
        devices = [
            dict(zip(("index", "uuid", "name"), line.split(", ", 2), strict=True))
            for line in inventory.stdout.splitlines()
            if line.strip()
        ]
        selected = [
            next((d["uuid"] for d in devices if identifier in (d["index"], d["uuid"])), None)
            for identifier in cfg.gpu_ids
        ]
        if None in selected or len(set(selected)) != len(selected):
            raise ValueError("Configured GPU IDs are unavailable or refer to the same device")
    readiness: dict[str, Any] | None = None
    if execution["available"]:
        from ..experiment_executor import execute_frozen

        health = worker.root / "health"
        health.mkdir(parents=True, exist_ok=True)
        with worker_lock(health):
            (health / "worker_probe.json").unlink(missing_ok=True)
            source = health / "worker_probe.py"
            source.write_text(
                "from pathlib import Path\n"
                "Path('worker_probe.json').write_text('{\"ready\":true}')\n"
            )
            binding = {
                "source": source.name,
                "args": [],
                "inputs": {source.name: checksum(source)},
                "capability": None,
                "runtime_sha256": None,
            }
            readiness = execute_frozen(
                health,
                binding,
                ["worker_probe.json"],
                timeout=15,
                execution_backend=cfg.execution_backend,
                max_memory_bytes=min(cfg.memory_mb, 1024) * 1024**2,
            )
        if readiness["status"] != "succeeded":
            execution.update(
                available=False, reason="Exact numerical launcher readiness failed"
            )
    dumped_config = cfg.model_dump(mode="json")
    return {
        "protocol": PROTOCOL,
        "features": {"experiment_monitor": True, "artifact_inputs": True},
        "worker_id": worker_load(worker.root / "identity.json")["worker_id"],
        "host": socket.gethostname(),
        "uid": os.geteuid(),
        "python": sys.version.split()[0],
        "simjecture": importlib.metadata.version("simjecture"),
        "worker_code_sha256": worker_code_sha256(),
        "config_sha256": fingerprint(dumped_config),
        "execution": execution,
        "launcher_readiness": readiness,
        "clock": worker_time().time(),
        "capacity": dumped_config,
        "gpu_inventory": devices,
        "capabilities": {
            name: cap_registry.get(name).descriptor()
            | {
                "readable_roots": [
                    "runtime",
                    *[
                        destination
                        for _path, destination in cap_registry.get(name).read_only_mounts
                    ],
                ]
            }
            for name in cap_registry.hashes
        },
    }


def heartbeat(worker: WorkerHost) -> dict[str, Any]:
    """Cheap availability check; no numerical launch or instrument rehashing."""
    state = worker.status()
    return {
        "protocol": PROTOCOL,
        "worker_id": worker_load(worker.root / "identity.json")["worker_id"],
        "clock": worker_time().time(),
        "capacity": state["capacity"],
        "jobs": [r for r in state["jobs"] if r["status"] in ACTIVE],
    }


def suggest_configuration() -> dict[str, Any]:
    from ..execution import probe_execution_backend
    from ..machine_setup import hardware

    result: dict[str, Any] = hardware()
    backend = probe_execution_backend("bubblewrap")
    if not backend["available"]:
        backend = probe_execution_backend("proot-cooperative")
    result["execution_backend"] = backend["backend"] if backend["available"] else None
    return result


def read_instrument(
    worker: WorkerHost,
    capability: str,
    root: str = "runtime",
    path: str = ".",
    max_bytes: int = 16000,
    offset: int = 0,
) -> dict[str, Any]:
    if type(max_bytes) is not int or not 0 < max_bytes <= 65536:
        raise ValueError("Excerpt exceeds maximum byte limit")
    if type(offset) is not int or offset < 0:
        raise ValueError("Use a nonnegative byte or directory-entry offset")
    _cap_root, installed = find_capability(worker, capability)
    installed.assert_runtime_identity()
    roots = {"runtime": installed.runtime_root} | {
        destination: source for source, destination in installed.read_only_mounts
    }
    if root not in roots:
        raise ValueError("Read only registered instrument roots")
    target = roots[root] if path == "." else contained(roots[root], path)
    if target.is_dir():
        entries = [p for p in sorted(target.iterdir()) if not p.is_symlink()]
        selected = entries[offset : offset + 100]
        return {
            "entries": [{"name": p.name, "directory": p.is_dir()} for p in selected],
            "next_offset": offset + len(selected)
            if offset + len(selected) < len(entries)
            else None,
        }
    if not target.is_file():
        raise ValueError("Instrument file not found")
    with target.open("rb") as stream:
        total_size = os.fstat(stream.fileno()).st_size
        stream.seek(offset)
        block = stream.read(max_bytes + 3)
    from ..review_assets import decode_page

    content, consumed = decode_page(block, max_bytes)
    end = offset + consumed
    return {
        "content": content,
        "offset": offset,
        "next_offset": end if end < total_size else None,
        "truncated": end < total_size,
    }
