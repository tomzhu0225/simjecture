"""Legacy benchmark, schema, campaign, search, orchestration, and research CLI handlers."""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any, NoReturn, Protocol, cast

if TYPE_CHECKING:
    from ..domains.base import DomainPluginRegistry
    from ..search_models import BlindedSearchRequest, SearchStrategy


class _SubParsers(Protocol):
    def add_parser(self, name: str, **kwargs: Any) -> argparse.ArgumentParser: ...


class _ChainLedger(Protocol):
    def verify_chain(self, campaign_id: str) -> bool: ...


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


def _verify_ledger_chain(ledger: _ChainLedger, campaign_id: str, label: str) -> None:
    helper = _cli_attr("_verify_ledger_chain")
    if callable(helper):
        helper(ledger, campaign_id, label)
        return
    if not ledger.verify_chain(campaign_id):
        raise RuntimeError(f"{label} ledger hash chain failed verification")


class _ReplayOnlyCompletionClient:
    def complete(self, *_args: object, **_kwargs: object) -> NoReturn:
        from ..llm import MissingCredential

        raise MissingCredential(
            "campaign needs a new model decision; set DEEPSEEK_API_KEY "
            "(official) or CP_API_KEY (legacy proxy) to continue"
        )


def _load_blinded_strategy(
    args: argparse.Namespace,
    request: BlindedSearchRequest,
) -> SearchStrategy:
    from ..search import SearchStrategy, offline_ai_fixture_strategy

    if args.ai_strategy:
        return SearchStrategy.model_validate_json(
            Path(args.ai_strategy).read_text(encoding="utf-8")
        )
    if args.offline_ai_fixture:
        return offline_ai_fixture_strategy(request)
    raise ValueError("provide --ai-strategy or --offline-ai-fixture")


def _benchmark(args: argparse.Namespace) -> int:
    if args.name == "electrostatic-pic":
        from ..benchmarks.electrostatic_pic import run_pic_sufficiency_benchmark

        result = run_pic_sufficiency_benchmark()
        if args.json:
            print(result.model_dump_json(indent=2))
        else:
            print("benchmark=electrostatic-pic")
            print(f"moments_match={result.moments_match}")
            print(
                "maxwellian="
                f"{result.maxwellian.classification} "
                f"gamma_effective={result.maxwellian.effective_growth_rate:.12f} "
                f"energy_drift={result.maxwellian.relative_energy_drift:.3e}"
            )
            print(
                "two_stream="
                f"{result.two_stream.classification} "
                f"gamma_effective={result.two_stream.effective_growth_rate:.12f} "
                f"energy_drift={result.two_stream.relative_energy_drift:.3e}"
            )
            print(f"hypothesis_falsified={result.hypothesis_falsified}")
        return int(args.assert_falsified and not result.hypothesis_falsified)
    if args.name != "kinetic-sufficiency":
        raise ValueError(f"unknown benchmark {args.name}")
    from ..benchmarks.kinetic_sufficiency import run_kinetic_sufficiency_benchmark

    result = run_kinetic_sufficiency_benchmark()
    if args.json:
        print(result.model_dump_json(indent=2))
    else:
        print("benchmark=kinetic-sufficiency")
        print(f"moments_match={result.moments_match}")
        print(
            "maxwellian="
            f"{result.maxwellian.classification} "
            f"gamma={result.maxwellian.mode.growth_rate:.12f}"
        )
        print(
            "two_stream="
            f"{result.two_stream.classification} "
            f"gamma={result.two_stream.mode.growth_rate:.12f}"
        )
        print(f"hypothesis_falsified={result.witness.falsifies}")
        print(f"outcome_separation={result.witness.outcome_separation:.12f}")
    if args.assert_falsified and not result.witness.falsifies:
        return 1
    return 0


def _schemas(args: argparse.Namespace) -> int:
    from ..schema_export import export_schemas

    mismatches = export_schemas(Path(args.output), check=args.check)
    if mismatches:
        print("schema mismatch:")
        for mismatch in mismatches:
            print(f"  {mismatch}")
        return 1
    verb = "verified" if args.check else "wrote"
    print(f"{verb} public schemas in {args.output}")
    return 0


def _campaign(args: argparse.Namespace) -> int:
    from ..campaign import CampaignRunner
    from ..ledger import SQLiteEventLedger

    if args.name == "pic":
        from ..adapters.pic import ElectrostaticPICAdapter
        from ..benchmarks.electrostatic_pic import build_pic_experiment, build_pic_problem

        hypothesis, _ = build_pic_problem()
        experiment = build_pic_experiment()
        adapter = ElectrostaticPICAdapter()
        default_campaign_id = "campaign_electrostatic_pic_v1"
    elif args.name == "planted":
        from ..adapters.fake import DeterministicKineticAdapter
        from ..campaign import planted_campaign_problem

        hypothesis, experiment = planted_campaign_problem()
        adapter = DeterministicKineticAdapter()
        default_campaign_id = "campaign_planted_kinetic_v1"
    else:
        raise ValueError(f"unknown campaign {args.name}")
    campaign_id = args.campaign_id or default_campaign_id
    with SQLiteEventLedger(args.ledger) as ledger:
        package = CampaignRunner(
            campaign_id=campaign_id,
            ledger=ledger,
            adapter=adapter,
            hypothesis=hypothesis,
            experiment=experiment,
        ).run()
        path = package.write(args.output)
        _verify_ledger_chain(ledger, campaign_id, "campaign")
    print(f"campaign={campaign_id}")
    print(f"claim_disposition={package.claim.disposition.value}")
    print(f"package_hash={package.package_hash}")
    print(f"package={path}")
    return 0


def _verify_package(args: argparse.Namespace) -> int:
    payload = json.loads(Path(args.path).read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError("package must contain a JSON object")
    if payload.get("package_kind") == "universal_research_campaign":
        from ..autonomous_research import ResearchCampaignReport

        package = ResearchCampaignReport.read_verified(args.path)
        domain = "universal-research"
    else:
        plugins_override = _cli_attr("installed_domain_plugins")
        if callable(plugins_override):
            registry = cast("DomainPluginRegistry", plugins_override())
        else:
            from ..domains import installed_domain_plugins

            registry = installed_domain_plugins()

        plugin = registry.recognize_package(payload)
        if plugin is not None:
            package = plugin.read_verified_package(args.path)
            domain = plugin.metadata.name
        elif "instrument" in payload and "campaign_report" in payload:
            from ..warpx_campaign import QualifiedWarpXCampaignPackage

            package = QualifiedWarpXCampaignPackage.read_verified(args.path)
            domain = "legacy-qualified-warpx"
        else:
            from ..discovery import DiscoveryPackage

            package = DiscoveryPackage.read_verified(args.path)
            domain = "legacy-discovery"
    print(f"domain={domain}")
    print(f"verified_package_hash={package.package_hash}")
    print(f"campaign={package.campaign_id}")
    return 0


def _search(args: argparse.Namespace) -> int:
    from ..confirmation import PICConfirmationRunner, confirmation_design_from_search
    from ..ledger import SQLiteEventLedger
    from ..search import BlindedSearchRequest, BlindedSearchRunner, baseline_strategies

    request = BlindedSearchRequest()
    ai_strategy = _load_blinded_strategy(args, request)
    output = Path(args.output)
    output.mkdir(parents=True, exist_ok=True)
    with SQLiteEventLedger(args.ledger) as ledger:
        report = BlindedSearchRunner(
            campaign_id=args.campaign_id,
            ledger=ledger,
            request=request,
            strategies=(ai_strategy, *baseline_strategies(request)),
        ).run()
        (output / "blinded_search_report.json").write_text(
            report.model_dump_json(indent=2) + "\n",
            encoding="utf-8",
        )
        confirmation = None
        if not args.skip_confirmation:
            confirmation = PICConfirmationRunner(
                campaign_id=args.campaign_id,
                ledger=ledger,
                design=confirmation_design_from_search(report),
            ).run()
            (output / "pic_confirmation_report.json").write_text(
                confirmation.model_dump_json(indent=2) + "\n",
                encoding="utf-8",
            )
        _verify_ledger_chain(ledger, args.campaign_id, "search")
    print(f"campaign={args.campaign_id}")
    print(f"equal_evaluation_budget={report.equal_evaluation_budget}")
    for result in report.method_results:
        print(
            f"method={result.method.value} "
            f"first_witness={result.first_falsifying_ordinal} "
            f"best_separation={result.best_outcome_separation}"
        )
    print(f"confirmation_candidate={report.confirmation_candidate_id}")
    if confirmation is not None:
        print(f"confirmation={confirmation.disposition.value}")
    print(f"output={output}")
    return 0


def _orchestrate(args: argparse.Namespace) -> int:
    from ..action_handlers import blinded_campaign_handlers, build_blinded_multi_action_graph
    from ..ledger import SQLiteEventLedger
    from ..orchestration import MultiActionCampaignRunner
    from ..search import BlindedSearchRequest

    request = BlindedSearchRequest()
    ai_strategy = _load_blinded_strategy(args, request)
    graph = build_blinded_multi_action_graph(request, ai_strategy)
    output = Path(args.output)
    output.mkdir(parents=True, exist_ok=True)
    with SQLiteEventLedger(args.ledger) as ledger:
        report = MultiActionCampaignRunner(
            campaign_id=args.campaign_id,
            ledger=ledger,
            graph=graph,
            handlers=blinded_campaign_handlers(),
        ).run()
        (output / "multi_action_campaign_report.json").write_text(
            report.model_dump_json(indent=2) + "\n",
            encoding="utf-8",
        )
        _verify_ledger_chain(ledger, args.campaign_id, "multi-action")
    print(f"campaign={args.campaign_id}")
    print(f"disposition={report.disposition.value}")
    print(f"budget_spent={report.spent_units}")
    print(f"budget_remaining={report.remaining_units}")
    for state in report.action_states:
        print(f"action={state.action.id} status={state.status.value}")
    print(f"output={output}")
    return 0


def _research(args: argparse.Namespace) -> int:
    if args.use_glm and not args.reason:
        raise ValueError("--use-glm requires --reason")
    from ..autonomous_research import (
        ResearchProblemContract,
        ResearchToolRegistry,
        UniversalResearchRunner,
    )
    from ..control import CampaignControl
    from ..ledger import SQLiteEventLedger
    from ..llm import MissingCredential, ModelRoute
    from ..outbox import JournaledCompletionClient
    from ..research_tools import SubprocessResearchTool, SubprocessResearchToolConfig

    client_cls = _cli_attr("OpenAICompatibleClient")
    if client_cls is None:
        from ..llm import OpenAICompatibleClient as client_cls
    replay_cls = _cli_attr("_ReplayOnlyCompletionClient") or _ReplayOnlyCompletionClient

    contract = ResearchProblemContract.model_validate_json(
        Path(args.contract).read_text(encoding="utf-8")
    )
    configs = [SubprocessResearchToolConfig.read(path) for path in args.tool_config]
    tools = ResearchToolRegistry(tuple(SubprocessResearchTool(config) for config in configs))
    route = ModelRoute.ESCALATION if args.use_glm else ModelRoute.DEFAULT
    with SQLiteEventLedger(args.ledger) as ledger:
        try:
            raw_provider = client_cls.from_environment()
        except MissingCredential:
            raw_provider = replay_cls()
        provider = JournaledCompletionClient(
            campaign_id=args.campaign_id,
            ledger=ledger,
            client=raw_provider,
        )
        report = UniversalResearchRunner(
            campaign_id=args.campaign_id,
            ledger=ledger,
            contract=contract,
            completion_client=provider,
            tools=tools,
            control=CampaignControl(campaign_id=args.campaign_id, ledger=ledger),
            route=route,
            escalation_reason=args.reason,
        ).run()
        path = report.write(args.output)
        _verify_ledger_chain(ledger, args.campaign_id, "universal research")
    print("domain=universal-research")
    print(f"campaign={args.campaign_id}")
    print(f"disposition={report.conclusion.disposition.value}")
    print(f"iterations={len(report.decisions)}")
    print(f"tool_calls={report.consumed_tool_calls}")
    print(f"compute_units={report.consumed_compute_units}")
    print(f"budget_overrun={report.budget_overrun}")
    print(f"package_hash={report.package_hash}")
    print(f"package={path}")
    return 0


def configure_legacy_parsers(subcommands: _SubParsers) -> None:
    benchmark = subcommands.add_parser("benchmark")
    benchmark.add_argument(
        "name",
        choices=("kinetic-sufficiency", "electrostatic-pic"),
    )
    benchmark.add_argument("--json", action="store_true")
    benchmark.add_argument("--assert-falsified", action="store_true")
    benchmark.set_defaults(handler=_resolve_handler("_benchmark", _benchmark))

    schemas = subcommands.add_parser("schemas")
    schemas.add_argument("--output", default="schemas")
    schemas.add_argument("--check", action="store_true")
    schemas.set_defaults(handler=_resolve_handler("_schemas", _schemas))

    campaign = subcommands.add_parser("campaign")
    campaign.add_argument("name", choices=("planted", "pic"))
    campaign.add_argument("--campaign-id")
    campaign.add_argument("--ledger", default="campaign.sqlite3")
    campaign.add_argument("--output", default="artifacts/planted")
    campaign.set_defaults(handler=_resolve_handler("_campaign", _campaign))

    package = subcommands.add_parser("package")
    package_actions = package.add_subparsers(dest="package_action", required=True)
    verify_package = package_actions.add_parser("verify")
    verify_package.add_argument("path")
    verify_package.set_defaults(handler=_resolve_handler("_verify_package", _verify_package))

    search = subcommands.add_parser("search")
    search.add_argument("name", choices=("blinded",))
    strategy_source = search.add_mutually_exclusive_group(required=True)
    strategy_source.add_argument("--ai-strategy")
    strategy_source.add_argument("--offline-ai-fixture", action="store_true")
    search.add_argument("--campaign-id", default="campaign_blinded_search_v1")
    search.add_argument("--ledger", default="blinded_search.sqlite3")
    search.add_argument("--output", default="artifacts/blinded_search")
    search.add_argument("--skip-confirmation", action="store_true")
    search.set_defaults(handler=_resolve_handler("_search", _search))

    orchestrate = subcommands.add_parser("orchestrate")
    orchestrate.add_argument("name", choices=("blinded",))
    orchestration_source = orchestrate.add_mutually_exclusive_group(required=True)
    orchestration_source.add_argument("--ai-strategy")
    orchestration_source.add_argument("--offline-ai-fixture", action="store_true")
    orchestrate.add_argument("--campaign-id", default="campaign_multi_action_blinded_v1")
    orchestrate.add_argument("--ledger", default="multi_action.sqlite3")
    orchestrate.add_argument("--output", default="artifacts/multi_action")
    orchestrate.set_defaults(handler=_resolve_handler("_orchestrate", _orchestrate))

    research = subcommands.add_parser(
        "research",
        help="Run a contract-driven research campaign",
    )
    research.add_argument("contract")
    research.add_argument("--tool-config", action="append", required=True)
    research.add_argument("--campaign-id", default="campaign_universal_research_v1")
    research.add_argument("--ledger", default="universal_research.sqlite3")
    research.add_argument("--output", default="artifacts/universal-research")
    research.add_argument("--use-glm", action="store_true")
    research.add_argument("--reason")
    research.set_defaults(handler=_resolve_handler("_research", _research))


__all__ = [
    "_ReplayOnlyCompletionClient",
    "_benchmark",
    "_campaign",
    "_orchestrate",
    "_research",
    "_schemas",
    "_search",
    "_verify_package",
    "configure_legacy_parsers",
]
