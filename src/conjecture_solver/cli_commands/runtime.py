"""Runtime, deployment, monitoring, steering, and web server CLI handlers."""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any, Protocol, cast


class _SubParsers(Protocol):
    def add_parser(self, name: str, **kwargs: Any) -> argparse.ArgumentParser: ...


def _cli_attr(name: str) -> Any | None:
    cli_mod = sys.modules.get("conjecture_solver.cli")
    return getattr(cli_mod, name, None) if cli_mod is not None else None


def _resolve_handler(
    name: str,
    default: Callable[[argparse.Namespace], int],
) -> Callable[[argparse.Namespace], int]:
    candidate = _cli_attr(name)
    if callable(candidate):
        return cast("Callable[[argparse.Namespace], int]", candidate)
    return default


def _deployment_manager_cls() -> Any:
    override = _cli_attr("DeploymentManager")
    if override is not None:
        return override
    from ..deployment import DeploymentManager

    return DeploymentManager


def _install(args: argparse.Namespace) -> int:
    from ..deployment import DeploymentProfile, print_deployment_report, resolve_project_root

    manager = _deployment_manager_cls()(resolve_project_root(args.project_root))
    report = manager.install(
        DeploymentProfile(args.profile),
        dry_run=args.dry_run,
        repair=args.repair,
        environment_manager=args.environment_manager,
        source=args.source,
        jobs=args.jobs,
        arch=args.arch,
        capture_output=args.json,
        repository=args.repository,
        git_ref=args.git_ref,
    )
    print_deployment_report(report, as_json=args.json)
    return int(not (report.ready or report.planned))


def _doctor(args: argparse.Namespace) -> int:
    if getattr(args, "execution_backend", None):
        from ..execution import probe_execution_backend

        report = probe_execution_backend(args.execution_backend)
        print(json.dumps(report, indent=2))
        return 0 if report["available"] else 1
    from ..deployment import print_deployment_report, resolve_project_root

    manager = _deployment_manager_cls()(resolve_project_root(args.project_root))
    report = manager.doctor(args.profile, probe=not args.skip_probes)
    print_deployment_report(report, as_json=args.json)
    return int(not report.ready)


def _status(args: argparse.Namespace) -> int:
    from ..mvp_monitor import format_human_status, load_run_snapshot

    snapshot = load_run_snapshot(args.run_directory)
    if args.json:
        print(snapshot.model_dump_json(indent=2))
    else:
        print(format_human_status(snapshot), end="")
    return 0


def _corrective_audit(args: argparse.Namespace) -> int:
    from ..corrective_audit import append_corrective_audit

    record = append_corrective_audit(
        args.run_directory,
        reviewer=args.reviewer,
        finding=args.finding,
        corrected_interpretation=args.corrected_interpretation,
        artifacts=tuple(args.artifact),
    )
    if args.json:
        print(record.model_dump_json(indent=2))
    else:
        print(f"recorded {record.record_id} ({record.record_sha256})")
    return 0


def _watch(args: argparse.Namespace) -> int:
    from ..mvp_monitor import watch_run

    return watch_run(
        args.run_directory,
        jsonl=args.jsonl,
        poll_seconds=args.poll_seconds,
    )


def _pause(args: argparse.Namespace) -> int:
    from ..mvp_launch import request_verified_pause

    message = request_verified_pause(args.run_directory, source="cli")
    print(message)
    return 0 if message.startswith("pause requested") else 1


def _resume(args: argparse.Namespace) -> int:
    from ..mvp_launch import ResumeError, prepare_resume, start_managed_campaign

    try:
        plan = prepare_resume(args.run_directory)
    except ResumeError as error:
        print(error, file=sys.stderr)
        return 2
    if args.detach:
        campaign = start_managed_campaign(plan)
        try:
            print(f"resumed pid={campaign.identity.pid}")
            print(f"output={plan.output_directory}")
            print(f"controller_log={plan.controller_log}")
        finally:
            campaign.close()
        return 0
    subprocess_mod = _cli_attr("subprocess") or subprocess
    completed = subprocess_mod.run(list(plan.argv), check=False)
    return int(completed.returncode)


def _steer(args: argparse.Namespace) -> int:
    from ..research_continuation import submit

    print(json.dumps(submit(args.campaign, args.message, key=args.request_key), indent=2))
    return 0


def _web(args: argparse.Namespace) -> int:
    import_web = _cli_attr("_import_web")
    if callable(import_web):
        run_web = cast("Callable[..., int]", import_web())
    else:
        from ..web import run_web
    scan_roots = tuple(args.scan_root or ())
    return int(
        run_web(
            run_directory=args.run_directory,
            scan_roots=scan_roots,
            runs_root=args.runs_root,
            host=args.host,
            port=args.port,
            open_browser=not args.no_open,
            read_only=args.read_only,
            verbose=args.verbose,
            engine=args.engine,
        )
    )


def _public_server(args: argparse.Namespace) -> int:
    from ..public.server import serve

    return int(serve(args))


def _configure_deployment_parsers(subcommands: _SubParsers) -> None:
    from ..deployment import DeploymentProfile

    profile_choices = tuple(profile.value for profile in DeploymentProfile)
    install = subcommands.add_parser(
        "install",
        help="Install or verify a runtime profile",
    )
    install.add_argument("profile", choices=profile_choices)
    install.add_argument(
        "--project-root",
        help="Source checkout containing capabilities, environments, and skills",
    )
    install.add_argument(
        "--environment-manager",
        help="Explicit micromamba or mamba executable for the WarpX CPU profile",
    )
    install.add_argument(
        "--source",
        help=(
            "Local source checkout (required for WarpX CUDA; optional "
            "for EOS, opacity, and FLASH)"
        ),
    )
    install.add_argument(
        "--repository",
        help="Your Git remote URL for cloning FLASH",
    )
    install.add_argument(
        "--git-ref",
        help="Git tag, branch, or commit for --repository",
    )
    install.add_argument(
        "--jobs",
        type=int,
        default=8,
        help="Build jobs for WarpX CUDA and EOS/opacity bootstraps",
    )
    install.add_argument(
        "--arch",
        help="CUDA compute capability digits, such as 89; omitted means auto-detect",
    )
    install.add_argument(
        "--repair",
        action="store_true",
        help=(
            "Update a Conda-managed WarpX CPU prefix, or replace an "
            "installer-managed EOS or opacity runtime"
        ),
    )
    install.add_argument(
        "--dry-run",
        action="store_true",
        help="Validate prerequisites and print the provisioning command without running it",
    )
    install.add_argument("--json", action="store_true")
    install.set_defaults(handler=_resolve_handler("_install", _install))

    doctor = subcommands.add_parser(
        "doctor",
        help="Check runtime readiness and installed capabilities",
    )
    doctor.add_argument(
        "--profile",
        choices=("all", *profile_choices),
        default="all",
    )
    doctor.add_argument(
        "--project-root",
        help="Source checkout containing capabilities, environments, and skills",
    )
    doctor.add_argument(
        "--skip-probes",
        action="store_true",
        help="Inspect runtime manifests and files without executing capability smokes",
    )
    doctor.add_argument(
        "--execution-backend",
        choices=("bubblewrap", "proot-cooperative", "process-cooperative"),
    )
    doctor.add_argument("--json", action="store_true")
    doctor.set_defaults(handler=_resolve_handler("_doctor", _doctor))


def _configure_monitoring_parsers(subcommands: _SubParsers) -> None:
    status = subcommands.add_parser(
        "status",
        help="Show a status snapshot of a run directory",
    )
    status.add_argument("run_directory")
    status.add_argument(
        "--json",
        action="store_true",
        help="Print the typed snapshot as JSON and exit",
    )
    status.set_defaults(handler=_resolve_handler("_status", _status))

    corrective_audit = subcommands.add_parser(
        "corrective-audit",
        help="Append a hash-chained post-run review record",
    )
    corrective_audit.add_argument("run_directory")
    corrective_audit.add_argument("--reviewer", required=True)
    corrective_audit.add_argument("--finding", required=True)
    corrective_audit.add_argument("--corrected-interpretation", required=True)
    corrective_audit.add_argument(
        "--artifact",
        action="append",
        required=True,
        help="Campaign-relative immutable artifact to hash; repeat as needed",
    )
    corrective_audit.add_argument("--json", action="store_true")
    corrective_audit.set_defaults(handler=_resolve_handler("_corrective_audit", _corrective_audit))

    watch = subcommands.add_parser(
        "watch",
        help="Follow study progress until a final report appears",
    )
    watch.add_argument("run_directory")
    watch.add_argument(
        "--jsonl",
        action="store_true",
        help="Emit one JSON snapshot per refresh instead of human text",
    )
    watch.add_argument(
        "--poll-seconds",
        type=float,
        default=0.5,
        help="Refresh interval in seconds",
    )
    watch.set_defaults(handler=_resolve_handler("_watch", _watch))


def _configure_server_parsers(subcommands: _SubParsers) -> None:
    web = subcommands.add_parser(
        "web",
        help="Open the local research workspace",
    )
    web.add_argument(
        "run_directory",
        nargs="?",
        help="Optional existing run directory to open initially",
    )
    web.add_argument(
        "--scan-root",
        action="append",
        help="Directory to scan for campaigns; repeat to add more roots",
    )
    web.add_argument(
        "--runs-root",
        default="artifacts",
        help="Parent directory for campaigns launched from the browser",
    )
    web.add_argument("--host", default="127.0.0.1", help="Loopback address to bind")
    web.add_argument(
        "--port",
        type=int,
        default=8765,
        help="Local HTTP port; use 0 for any free port",
    )
    open_group = web.add_mutually_exclusive_group()
    open_group.add_argument(
        "--open",
        dest="no_open",
        action="store_false",
        help="Open the local interface in a browser (the default)",
    )
    open_group.add_argument(
        "--no-open",
        dest="no_open",
        action="store_true",
        help="Print the URL without opening a browser",
    )
    web.set_defaults(no_open=False)
    web.add_argument(
        "--engine",
        choices=("native",),
        default="native",
        help=argparse.SUPPRESS,
    )
    web.add_argument(
        "--read-only",
        action="store_true",
        help="Disable launch, pause, resume, and stop controls",
    )
    web.add_argument(
        "--verbose",
        action="store_true",
        help="Log local HTTP requests",
    )
    web.set_defaults(handler=_resolve_handler("_web", _web))

    serve = subcommands.add_parser(
        "serve", help="Serve quota-limited public trials behind an HTTPS reverse proxy"
    )
    serve.add_argument(
        "--root", required=True, type=Path, help="State directory for the public trial server"
    )
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", default=8788, type=int)
    serve.add_argument(
        "--unix-socket", type=Path, help="Private Unix HTTP socket for managed execution"
    )
    serve.add_argument("--development-http", action="store_true", help="Local testing only")
    serve.set_defaults(handler=_resolve_handler("_public_server", _public_server))


def configure_runtime_parsers(
    subcommands: _SubParsers,
    *,
    _command: str | None = None,
) -> None:
    steer = subcommands.add_parser("steer", help="Send steering guidance to a running study")
    steer.add_argument("--campaign", type=Path, required=True)
    steer.add_argument("--message", required=True)
    steer.add_argument("--request-key")
    steer.set_defaults(handler=_resolve_handler("_steer", _steer))

    if _command is None or _command in {"install", "doctor"}:
        _configure_deployment_parsers(subcommands)

    _configure_monitoring_parsers(subcommands)
    _configure_server_parsers(subcommands)

    pause = subcommands.add_parser(
        "pause",
        help="Request a pause at the next action boundary",
    )
    pause.add_argument("run_directory")
    pause.set_defaults(handler=_resolve_handler("_pause", _pause))

    resume = subcommands.add_parser(
        "resume",
        help="Resume a study from its saved launch config",
    )
    resume.add_argument("run_directory")
    resume.add_argument(
        "--detach",
        action="store_true",
        help="Start the runner in the background and write a supervisor record",
    )
    resume.set_defaults(handler=_resolve_handler("_resume", _resume))


__all__ = [
    "_corrective_audit",
    "_doctor",
    "_install",
    "_pause",
    "_public_server",
    "_resume",
    "_status",
    "_steer",
    "_watch",
    "_web",
    "configure_runtime_parsers",
]
