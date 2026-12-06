"""Domain plugin CLI handlers and subcommand registration."""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Callable
from typing import TYPE_CHECKING, Any, Protocol, cast

if TYPE_CHECKING:
    from ..domains.base import DomainPluginRegistry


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


def _domain_plugins() -> DomainPluginRegistry:
    override = _cli_attr("installed_domain_plugins")
    if callable(override):
        return cast("DomainPluginRegistry", override())
    from ..domains import installed_domain_plugins

    return installed_domain_plugins()


def _solve_domain(args: argparse.Namespace) -> int:
    plugin = _domain_plugins().get(args.domain_plugin)
    summary = plugin.solve(args)
    print(f"domain={summary.domain}")
    print(f"campaign={summary.campaign_id}")
    print(f"disposition={summary.disposition}")
    for name, value in summary.metrics.items():
        print(f"{name}={value}")
    print(f"package_hash={summary.package_hash}")
    print(f"package={summary.package_path}")
    return summary.exit_code


def _template_domain(args: argparse.Namespace) -> int:
    plugin = _domain_plugins().get(args.domain_plugin)
    summary = plugin.write_template(args)
    print(f"domain={summary.domain}")
    print(f"template={summary.template_path}")
    for name, value in summary.metrics.items():
        print(f"{name}={value}")
    return 0


def _evolve_domain(args: argparse.Namespace) -> int:
    registry = _domain_plugins()
    registry.get(args.domain_plugin)
    plugin = next(
        (item for item in registry.evolution_plugins if item.metadata.name == args.domain_plugin),
        None,
    )
    if plugin is None:
        raise ValueError(f"domain plugin {args.domain_plugin!r} does not support evolution")
    summary = plugin.evolve(args)
    print(f"domain={summary.domain}")
    print(f"campaign={summary.campaign_id}")
    print(f"disposition={summary.disposition}")
    for name, value in summary.metrics.items():
        print(f"{name}={value}")
    print(f"package_hash={summary.package_hash}")
    print(f"package={summary.package_path}")
    return summary.exit_code


def _diagnose_domain(args: argparse.Namespace) -> int:
    registry = _domain_plugins()
    registry.get(args.domain_plugin)
    plugin = next(
        (item for item in registry.diagnosis_plugins if item.metadata.name == args.domain_plugin),
        None,
    )
    if plugin is None:
        raise ValueError(f"domain plugin {args.domain_plugin!r} does not support diagnosis")
    summary = plugin.diagnose(args)
    print(f"domain={summary.domain}")
    print(f"status={summary.status}")
    for name, value in summary.metrics.items():
        print(f"{name}={value}")
    print(f"source_package_hash={summary.source_package_hash}")
    print(f"diagnosis_hash={summary.diagnosis_hash}")
    print(f"diagnosis={summary.diagnosis_path}")
    return 0


def _domains(args: argparse.Namespace) -> int:
    metadata = [plugin.metadata.model_dump(mode="json") for plugin in _domain_plugins().plugins]
    if args.json:
        print(json.dumps(metadata, indent=2))
        return 0
    for item in metadata:
        print(
            f"domain={item['name']} version={item['version']} "
            f"hypothesis_schema={item['hypothesis_schema']} "
            f"package_schema={item['package_schema']} "
            f"operations={','.join(item['operations'])}"
        )
    return 0


def configure_domain_parsers(
    subcommands: _SubParsers,
    *,
    _command: str | None = None,
) -> None:
    domains = subcommands.add_parser("domains")
    domains.add_argument("--json", action="store_true")
    domains.set_defaults(handler=_resolve_handler("_domains", _domains))

    if _command is not None and _command not in {"solve", "template", "evolve", "diagnose"}:
        return

    registry = _domain_plugins()
    solve = subcommands.add_parser("solve")
    solve_domains = solve.add_subparsers(dest="domain", required=True)
    for plugin in registry.plugins:
        domain_solve = solve_domains.add_parser(
            plugin.metadata.name,
            help=plugin.metadata.description,
        )
        plugin.configure_solve_parser(domain_solve)
        domain_solve.set_defaults(
            handler=_resolve_handler("_solve_domain", _solve_domain),
            domain_plugin=plugin.metadata.name,
        )

    template = subcommands.add_parser("template")
    template_domains = template.add_subparsers(dest="domain", required=True)
    for plugin in registry.plugins:
        domain_template = template_domains.add_parser(
            plugin.metadata.name,
            help=plugin.metadata.description,
        )
        plugin.configure_template_parser(domain_template)
        domain_template.set_defaults(
            handler=_resolve_handler("_template_domain", _template_domain),
            domain_plugin=plugin.metadata.name,
        )

    if registry.evolution_plugins:
        evolve = subcommands.add_parser("evolve")
        evolve_domains = evolve.add_subparsers(dest="domain", required=True)
        for plugin in registry.evolution_plugins:
            domain_evolve = evolve_domains.add_parser(
                plugin.metadata.name,
                help=f"Evolve hypotheses in {plugin.metadata.description}",
            )
            plugin.configure_evolve_parser(domain_evolve)
            domain_evolve.set_defaults(
                handler=_resolve_handler("_evolve_domain", _evolve_domain),
                domain_plugin=plugin.metadata.name,
            )

    if registry.diagnosis_plugins:
        diagnose = subcommands.add_parser("diagnose")
        diagnose_domains = diagnose.add_subparsers(dest="domain", required=True)
        for plugin in registry.diagnosis_plugins:
            domain_diagnose = diagnose_domains.add_parser(
                plugin.metadata.name,
                help=f"Diagnose a verified package in {plugin.metadata.description}",
            )
            plugin.configure_diagnose_parser(domain_diagnose)
            domain_diagnose.set_defaults(
                handler=_resolve_handler("_diagnose_domain", _diagnose_domain),
                domain_plugin=plugin.metadata.name,
            )


__all__ = [
    "_diagnose_domain",
    "_domains",
    "_evolve_domain",
    "_solve_domain",
    "_template_domain",
    "configure_domain_parsers",
]
