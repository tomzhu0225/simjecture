"""Command-line entry point."""

from __future__ import annotations

import argparse
import subprocess
import sys
from collections.abc import Callable, Sequence
from typing import Protocol

from .cli_commands import (
    _benchmark,
    _campaign,
    _corrective_audit,
    _diagnose_domain,
    _doctor,
    _domains,
    _evolve_domain,
    _install,
    _orchestrate,
    _pause,
    _public_server,
    _ReplayOnlyCompletionClient,
    _research,
    _resume,
    _schemas,
    _search,
    _solve_domain,
    _status,
    _steer,
    _template_domain,
    _verify_package,
    _watch,
    _web,
    configure_domain_parsers,
    configure_legacy_parsers,
    configure_runtime_parsers,
)


class _ChainLedger(Protocol):
    def verify_chain(self, campaign_id: str) -> bool: ...


def _verify_ledger_chain(
    ledger: _ChainLedger,
    campaign_id: str,
    label: str,
) -> None:
    if not ledger.verify_chain(campaign_id):
        raise RuntimeError(f"{label} ledger hash chain failed verification")


def _import_web() -> Callable[..., int]:
    from .web import run_web

    return run_web


_FAST_COMMANDS = frozenset(
    {
        "windows",
        "computer",
        "cst",
        "study",
        "steer",
        "benchmark",
        "llm-benchmark",
        "machines",
        "deployment",
        "knowledge",
        "attention",
        "workspace",
        "project",
        "conversation",
        "schemas",
        "install",
        "doctor",
        "campaign",
        "package",
        "search",
        "orchestrate",
        "domains",
        "research",
        "status",
        "corrective-audit",
        "watch",
        "web",
        "serve",
        "pause",
        "resume",
        "solve",
        "template",
        "update",
    }
)


def build_parser(*, _command: str | None = None) -> argparse.ArgumentParser:
    def _want(name: str) -> bool:
        return _command is None or _command == name

    parser = argparse.ArgumentParser(prog="simjecture")
    subcommands = parser.add_subparsers(dest="command", required=True)

    if _want("windows"):
        from .windows import configure_parser as configure_windows

        configure_windows(
            subcommands.add_parser(
                "windows", help="Run and inspect Windows application adapters"
            )
        )

    if _want("computer"):
        from .computer_use.cli import configure_parser as configure_computer

        configure_computer(
            subcommands.add_parser(
                "computer", help="Permission-gated external browser and computer use"
            )
        )

    if _want("cst"):
        from .cst import configure_parser as configure_cst

        configure_cst(
            subcommands.add_parser("cst", help="Run Windows CST Studio Suite from WSL")
        )

    if _want("study"):
        from .study import configure_parser

        configure_parser(
            subcommands.add_parser("study", help="Launch an autonomous research study")
        )

    if _want("llm-benchmark"):
        from .llm_bench.pack import configure_parser as configure_llm_bench

        configure_llm_bench(
            subcommands.add_parser(
                "llm-benchmark", help="Run the scientific coding benchmark pack"
            )
        )

    if _want("machines"):
        from .execution_pool import configure_parser as configure_machines

        configure_machines(
            subcommands.add_parser(
                "machines", help="Configure, prepare and inspect local/SSH execution workers"
            )
        )

    if _want("deployment"):
        from .campaign_deployment import configure_parser as configure_deployment

        configure_deployment(
            subcommands.add_parser("deployment", help="Plan and validate a campaign deployment")
        )

    if _want("knowledge"):
        from .knowledge_cli import configure as configure_knowledge

        configure_knowledge(
            subcommands.add_parser("knowledge", help="Search and connect local research knowledge")
        )

    if _want("attention"):
        from .attention_cli import configure as configure_attention

        configure_attention(
            subcommands.add_parser("attention", help="Check or configure scientific attention")
        )

    if _want("update"):
        from .update_check import configure_update_parser

        configure_update_parser(
            subcommands.add_parser("update", help="Check for or install a newer Simjecture release")
        )

    if _command is None or _command in {"workspace", "project", "conversation"}:
        from .workspace_cli import configure as configure_workspace

        for kind in ("workspace", "project", "conversation"):
            if _want(kind):
                configure_workspace(
                    subcommands.add_parser(kind, help=f"Manage local {kind}s (JSON output)"), kind
                )

    configure_legacy_parsers(subcommands)
    configure_runtime_parsers(subcommands, _command=_command)
    configure_domain_parsers(subcommands, _command=_command)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    tokens = sys.argv[1:] if argv is None else list(argv)
    first = tokens[0] if tokens else None
    parser = build_parser(_command=first) if first in _FAST_COMMANDS else build_parser()
    args = parser.parse_args(argv)
    if args.command in {"steer", "study", "attention", "deployment", "windows", "computer", "cst"}:
        try:
            return int(args.handler(args))
        except ValueError as error:
            parser.error(str(error))
    return int(args.handler(args))


__all__ = [
    "_ReplayOnlyCompletionClient",
    "_benchmark",
    "_campaign",
    "_corrective_audit",
    "_diagnose_domain",
    "_doctor",
    "_domains",
    "_evolve_domain",
    "_import_web",
    "_install",
    "_orchestrate",
    "_pause",
    "_public_server",
    "_research",
    "_resume",
    "_schemas",
    "_search",
    "_solve_domain",
    "_status",
    "_steer",
    "_template_domain",
    "_verify_ledger_chain",
    "_verify_package",
    "_watch",
    "_web",
    "build_parser",
    "main",
    "subprocess",
]


if __name__ == "__main__":
    raise SystemExit(main())
