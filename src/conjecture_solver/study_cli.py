"""CLI parser and lifecycle orchestration for agent-owned studies."""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
import signal
import threading
import uuid
from collections.abc import Sequence
from pathlib import Path

from .research_service import ResearchService
from .study_contract import MODES, persist_study_launch_record, prepare_study_launch


def configure_parser(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "operation", nargs="?", choices=("extend", "budget", "limits", "swarm-stop")
    )
    parser.add_argument("--limits-file", type=Path, help="JSON operating settings for study limits")
    parser.add_argument("--swarm-id", help="Autonomous swarm ID for study swarm-stop")
    parser.add_argument("--worker-id", help="Autonomous swarm worker ID for study swarm-stop")
    parser.add_argument("--campaign", type=Path, required=True)
    parser.add_argument("--hypothesis-file", type=Path)
    parser.add_argument("--instructions-file", type=Path)
    parser.add_argument("--hours", type=float, help="Additional wall hours for study extend")
    parser.add_argument("--reason", default="", help="Reason for the budget extension")
    parser.add_argument("--request-key", help="Idempotency key for a budget extension")
    parser.add_argument("--request-id", help="Agent time request being granted")
    parser.add_argument(
        "--mode",
        "--workflow",
        dest="mode",
        choices=MODES,
        help="Study workflow (minimal)",
    )
    parser.add_argument(
        "--execution-backend",
        choices=("bubblewrap", "proot-cooperative", "process-cooperative"),
        help="Experiment execution; default bubblewrap, immutable on resume",
    )
    parser.add_argument(
        "--requirements-file",
        type=Path,
        help="Optional immutable JSON instrument/method requirements",
    )
    parser.add_argument(
        "--guided-commission",
        type=Path,
        help="Starting commissioning package directory (imported as context)",
    )
    parser.add_argument(
        "--continue-from",
        type=Path,
        help="Parent study for a new phase with a fresh budget",
    )
    parser.add_argument(
        "--inherit-file",
        action="append",
        default=[],
        help="Parent research-relative file to copy as context",
    )
    parser.add_argument(
        "--knowledge",
        dest="knowledge_paths",
        action="append",
        default=[],
        type=Path,
        help="Attach a local document archive directory or pre-indexed KB store (repeatable)",
    )
    parser.add_argument("--state-dir", type=Path)
    parser.add_argument(
        "--capabilities",
        type=Path,
        default=Path("auto"),
        help="auto (default): all available tools; directory: restrict; none: Python only",
    )
    parser.add_argument("--machine-registry", type=Path, help="Local/SSH worker registry directory")
    parser.add_argument(
        "--artifact-policy",
        choices=("remote", "eager"),
        help="Retain worker artifacts remotely (new-study default), or eagerly import outputs",
    )
    _add_execution_and_policy_arguments(parser)
    parser.set_defaults(handler=run)


def _add_execution_and_policy_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--machine",
        dest="machine_ids",
        action="append",
        default=[],
        help="Execution worker ID; repeat to select a pool",
    )
    parser.add_argument("--wall-seconds", type=float, default=3600)
    parser.add_argument("--turn-seconds", type=float, default=600)
    parser.add_argument(
        "--max-experiment-bytes", type=int, help="Initial per-experiment allowance in bytes"
    )
    parser.add_argument(
        "--max-total-bytes", type=int, help="Initial shared study allowance in bytes"
    )
    parser.add_argument(
        "--report-reserve-seconds",
        type=float,
        help="Time reserved for final reporting (0 disables protected report reserve)",
    )
    parser.add_argument(
        "--backend", choices=["codex-glm", "codex", "grok", "agy", "builtin"], default="codex-glm"
    )
    parser.add_argument("--provider-config")
    parser.add_argument("--completion-policy", choices=["answer", "repair"])
    parser.add_argument("--model")
    parser.add_argument("--judge-model")
    parser.add_argument("--director-model")
    parser.add_argument(
        "--director-reasoning-effort", choices=["low", "medium", "high", "xhigh", "max", "ultra"]
    )
    parser.add_argument(
        "--judge-backend",
        choices=["codex-glm", "codex", "grok", "agy", "builtin"],
        help="Director and reviewer backend; defaults to the worker backend",
    )
    parser.add_argument("--judge-executable")
    parser.add_argument("--judge-provider-config")
    parser.add_argument(
        "--reasoning-effort", choices=["low", "medium", "high", "xhigh", "max", "ultra"]
    )
    parser.add_argument(
        "--judge-reasoning-effort", choices=["low", "medium", "high", "xhigh", "max", "ultra"]
    )
    parser.add_argument("--executable")
    parser.add_argument(
        "--attention-config",
        type=Path,
        help="Optional attention service JSON; shadow by default, mode=alerts permits requests",
    )
    parser.add_argument(
        "--profile",
        choices=("frontier", "legacy"),
        default=None,
        help="Harness profile: 'frontier' enables D1+D2+D3 unhobbling; 'legacy' disables all",
    )
    parser.add_argument(
        "--director",
        dest="director_enabled",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Research director can stop experiments and request replans (default: off)",
    )
    parser.add_argument(
        "--periodic-oversight",
        dest="periodic_oversight_enabled",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Enable periodic mid-run host oversight calls (default: off)",
    )
    parser.add_argument(
        "--journal-synthesis",
        dest="journal_synthesis_enabled",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Enable periodic cold LLM journal synthesis (default: off)",
    )
    parser.add_argument(
        "--swarm",
        dest="swarm_enabled",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Allow the leader worker to spawn isolated parallel swarm workers (default: off)",
    )
    parser.add_argument(
        "--max-swarm-workers",
        type=int,
        default=None,
        help="Optional cap on concurrent autonomous swarm workers (omit for uncapped)",
    )
    parser.add_argument("--quiet", action="store_true", help="Suppress live terminal progress")
    parser.add_argument(
        "--allow-solver-development",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Allow private experimental solver forks (default: allowed)",
    )
    parser.add_argument(
        "--director-storage-increases",
        action="store_true",
        default=None,
        help="Delegate recorded storage allowance increases to the director",
    )
    parser.add_argument(
        "--director-registration-tuning",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Delegate probe deadlines/retries to the director (default: enabled)",
    )


def _run_operation(args: argparse.Namespace) -> int:
    if args.operation == "swarm-stop":
        root = args.campaign.expanduser().resolve()
        if not (root / "research.json").is_file():
            raise ValueError("Stopping a swarm requires an existing study")
        result = ResearchService(root).swarm_stop(
            swarm_id=getattr(args, "swarm_id", None),
            worker_id=getattr(args, "worker_id", None),
            reason=args.reason or "Operator stopped autonomous swarm via CLI",
            actor="operator",
        )
        print(json.dumps(result, indent=2))
        return 0
    if args.operation == "limits":
        from .research_limits import configure_limits, operating_limits

        root = args.campaign.expanduser().resolve()
        if not (root / "research.json").is_file():
            raise ValueError("Operating settings require an existing study")
        result = (
            configure_limits(
                root,
                json.loads(args.limits_file.read_text()),
                reason=args.reason or "Operator changed study operating settings",
            )
            if args.limits_file
            else dict(limits=operating_limits(root))
        )
        print(json.dumps(result))
        return 0
    from .research_budget import budget_status, extend_budget

    root = args.campaign.expanduser().resolve()
    result = (
        extend_budget(
            root,
            hours=args.hours,
            reason=args.reason,
            key=args.request_key or uuid.uuid4().hex,
            request_id=args.request_id,
        )
        if args.operation == "extend"
        else budget_status(root)
    )
    print(json.dumps(result, indent=2))
    return 0


def run(args: argparse.Namespace) -> int:
    if getattr(args, "operation", None):
        return _run_operation(args)
    if not args.instructions_file:
        raise ValueError("Provide --instructions-file when launching or resuming a study")
    root = args.campaign.expanduser().resolve()
    root.parent.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256(str(root).encode()).hexdigest()[:20]
    with (root.parent / f".simjecture-{digest}.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise ValueError("A native supervisor already owns this study") from error
        return _run(args)


def _run(args: argparse.Namespace) -> int:
    from .mvp_launch import read_process_identity, write_supervisor_record
    from .research_supervisor import ResearchSupervisor
    from .study_status import TerminalProgress

    prepared = prepare_study_launch(args)
    supervisor = ResearchSupervisor(args)
    persist_study_launch_record(args, prepared, supervisor)
    identity = read_process_identity(os.getpid())
    if identity:
        write_supervisor_record(args.campaign, identity)
    if supervisor.state.get("status") not in {"completed", "cancelled", "budget_exhausted"}:
        (args.state_dir / "control.json").unlink(missing_ok=True)
        supervisor.state["status"] = "running"
        supervisor.save()
    in_main_thread = threading.current_thread() is threading.main_thread()
    previous_sigterm = previous_sigint = None
    if in_main_thread:
        previous_sigterm = signal.signal(
            signal.SIGTERM, lambda *_: setattr(supervisor, "cancelled", True)
        )
        previous_sigint = signal.signal(
            signal.SIGINT, lambda *_: setattr(supervisor, "cancelled", True)
        )
    try:
        with TerminalProgress(args.campaign, quiet=getattr(args, "quiet", False)):
            try:
                return int(supervisor.run())
            finally:
                if prepared.mode == "minimal":
                    from .research_audit import write_report

                    write_report(supervisor.service, supervisor.state)
    finally:
        if in_main_thread:
            if previous_sigterm is not None:
                signal.signal(signal.SIGTERM, previous_sigterm)
            if previous_sigint is not None:
                signal.signal(signal.SIGINT, previous_sigint)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Launch an agent-owned study; minimal is the default for new studies."
    )
    configure_parser(parser)
    args = parser.parse_args(argv)
    try:
        return run(args)
    except ValueError as error:
        parser.error(str(error))
