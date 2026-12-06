"""Headless, durable job runner invoked through SSH JSON RPC or locally."""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

from . import worker as _worker
from .worker import worker_code_sha256
from .worker_protocol import (
    CHUNK_BYTES,
    PROTOCOL,
    Experiment,
    WorkerConfig,
    load,
    lock,
    private_put,
    put,
)

if TYPE_CHECKING:
    from .mvp_skills import MVPCapabilityRegistry

__all__ = [
    "Worker",
    "load",
    "lock",
    "main",
    "private_put",
    "put",
    "subprocess",
    "time",
    "worker_code_sha256",
]

_RPC_METHODS = frozenset(
    {
        "configure",
        "probe",
        "create",
        "stage",
        "stage_artifact",
        "submit",
        "status",
        "heartbeat",
        "suggest_configuration",
        "cancel",
        "fetch",
        "read_instrument",
    }
)


class Worker:
    def __init__(self, root: str | Path) -> None:
        self.root = Path(root).resolve()

    def configure(self, config: Mapping[str, Any] | WorkerConfig) -> dict[str, Any]:
        return _worker.configure(self, config)

    @property
    def config(self) -> WorkerConfig:
        return _worker.config(self)

    def registry(self) -> MVPCapabilityRegistry:
        return _worker.registry(self)

    def probe(self) -> dict[str, Any]:
        return _worker.probe(self)

    def directory(self, identifier: object) -> Path:
        return _worker.directory(self, identifier)

    def jobs(self) -> list[dict[str, Any]]:
        return _worker.jobs(self)

    def create(self, specification: Mapping[str, Any] | Experiment) -> dict[str, Any]:
        return _worker.create(self, specification)

    def stage(
        self,
        identifier: str,
        name: str,
        offset: int,
        data: str,
        final: bool = False,
    ) -> dict[str, Any]:
        return _worker.stage(self, identifier, name, offset, data, final=final)

    def stage_artifact(self, identifier: str, name: str) -> dict[str, Any]:
        """Copy a frozen same-worker artifact through bounded staged input checks."""
        return _worker.stage_artifact(self, identifier, name)

    def submit(self, identifier: str) -> dict[str, Any]:
        return _worker.submit(self, identifier)

    def _reconcile_locked(
        self,
        records: list[dict[str, Any]] | None = None,
    ) -> list[dict[str, Any]]:
        return _worker.reconcile_locked(self, records)

    def status(self, identifier: str | None = None) -> dict[str, Any]:
        return _worker.status(self, identifier)

    def heartbeat(self) -> dict[str, Any]:
        """Cheap availability check; no numerical launch or instrument rehashing."""
        return _worker.heartbeat(self)

    def suggest_configuration(self) -> dict[str, Any]:
        return _worker.suggest_configuration()

    def _reserve(self, identifier: str) -> tuple[dict[str, Any], bool]:
        return _worker.reserve(self, identifier)

    def execute(self, identifier: str) -> None:
        _worker.execute(self, identifier)

    def _execution_progress(self, identifier: str, event: Mapping[str, Any]) -> None:
        _worker.execution_progress(self, identifier, event)

    def cancel(self, identifier: str, reason: str = "operator") -> dict[str, Any]:
        return _worker.cancel(self, identifier, reason=reason)

    def fetch(
        self,
        identifier: str,
        name: str,
        offset: int = 0,
        length: int = CHUNK_BYTES,
    ) -> dict[str, Any]:
        return _worker.fetch(self, identifier, name, offset=offset, length=length)

    def read_instrument(
        self,
        capability: str,
        root: str = "runtime",
        path: str = ".",
        max_bytes: int = 16000,
        offset: int = 0,
    ) -> dict[str, Any]:
        return _worker.read_instrument(
            self,
            capability,
            root=root,
            path=path,
            max_bytes=max_bytes,
            offset=offset,
        )

    def call(self, request: Mapping[str, Any]) -> dict[str, Any]:
        if not isinstance(request, Mapping) or request.get("protocol") != PROTOCOL:
            raise ValueError("Unsupported worker protocol")
        method = request.get("method")
        if not isinstance(method, str) or method not in _RPC_METHODS:
            raise ValueError("Unknown execution worker method")
        arguments = request.get("arguments", {})
        if not isinstance(arguments, Mapping):
            raise ValueError("Worker method arguments must be a mapping")
        return getattr(self, method)(**arguments)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--execute")
    args = parser.parse_args()
    worker = Worker(args.root)
    if args.execute:
        worker.execute(args.execute)
        return
    try:
        raw = sys.stdin.buffer.read(2 * CHUNK_BYTES + 1)
        if len(raw) > 2 * CHUNK_BYTES:
            raise ValueError("Worker RPC exceeds the message limit")
        result = worker.call(json.loads(raw))
        print(json.dumps({"ok": True, "result": result}, allow_nan=False))
    except Exception as error:
        print(json.dumps({"ok": False, "error": str(error)}))
        raise SystemExit(1) from error


if __name__ == "__main__":
    main()
