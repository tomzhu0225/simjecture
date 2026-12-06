"""Local/SSH machine registry and durable experiment transport facade."""

from __future__ import annotations

import argparse
import fcntl
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from .execution_bootstrap import BOOTSTRAP, HOST_SETUP
from .execution_dispatch import (
    _specification,
    cancel_remote,
    dispatch,
    import_result,
    job_identifier,
    save_progress,
)
from .execution_registry import MachineRegistry
from .execution_scheduler import reserve_worker, select_worker
from .execution_transfer import (
    _FETCH_STREAM,
    _partial_path,
    _stage_input,
    _stream_fetch,
    download,
)
from .execution_transport import (
    CollectionCancelled,
    Transport,
    WorkerTimeout,
    WorkerUnavailable,
    profile_identity,
    ssh_endpoint,
)

# Security boundary constants retained on the pool facade for auditability.
SSH_PASSWORD_ENV = "SIMJECTURE_SSH_PASSWORD"
PARTIAL_OPEN_FLAGS = os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)

__all__ = [
    "BOOTSTRAP",
    "HOST_SETUP",
    "PARTIAL_OPEN_FLAGS",
    "SSH_PASSWORD_ENV",
    "CollectionCancelled",
    "MachineRegistry",
    "Transport",
    "WorkerTimeout",
    "WorkerUnavailable",
    "_FETCH_STREAM",
    "_partial_path",
    "_specification",
    "_stage_input",
    "_stream_fetch",
    "cancel_remote",
    "cli",
    "configure_parser",
    "dispatch",
    "download",
    "fcntl",
    "import_result",
    "job_identifier",
    "profile_identity",
    "reserve_worker",
    "save_progress",
    "select_worker",
    "ssh_endpoint",
    "subprocess",
    "time",
]


def configure_parser(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--registry", type=Path, required=True)
    commands = parser.add_subparsers(dest="machine_action", required=True)
    commands.add_parser("list")
    add = commands.add_parser("add")
    add.add_argument("--file", type=Path, required=True)
    for action in ("prepare", "check", "status", "prepare-job"):
        commands.add_parser(action).add_argument("id")
    parser.set_defaults(handler=cli)


def cli(args: argparse.Namespace) -> int:
    registry = MachineRegistry(args.registry)
    try:
        action: str = args.machine_action
        result: Any
        if action == "list":
            result = registry.catalogue()
        elif action == "add":
            payload = json.loads(args.file.read_text(encoding="utf-8"))
            if not isinstance(payload, dict):
                raise ValueError("Machine profile file must contain a JSON object")
            result = registry.save(payload)
        elif action == "status":
            result = registry.worker_status(args.id)
        elif action == "prepare-job":
            result = registry.prepare_job(args.id)
        elif action == "prepare":
            result = registry.prepare(args.id)
        elif action == "check":
            result = registry.check(args.id)
        else:
            raise ValueError(f"Unsupported machine action: {action}")
        print(json.dumps(result, indent=2))
        return 0
    except (ValueError, OSError, WorkerUnavailable) as error:
        print(str(error), file=sys.stderr)
        return 2


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    configure_parser(parser)
    raise SystemExit(cli(parser.parse_args()))
