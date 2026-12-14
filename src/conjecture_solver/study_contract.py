"""Study launch contract resolution, preflight checks, and record persistence."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from .agent_routes import review_route
from .autonomous_flags import (
    lean_autonomous_safe_enabled,
    unhobble_core_enabled,
    unhobble_core_safe_enabled,
)
from .research_service import ResearchService, put

StudyMode = Literal["minimal"]
MODES: tuple[StudyMode, ...] = ("minimal",)


@dataclass(frozen=True)
class PreparedStudyLaunch:
    mode: StudyMode
    service: ResearchService
    protocol_hash: str
    execution_probe: dict[str, Any]
    hypothesis: str | None
    reserve: float | None
    machine_ids: list[str]
    machine_registry: str | Path | None


def selected_mode(
    root: Path, requested: str | None = None, state_dir: Path | None = None
) -> StudyMode:
    recorded: str | None = None
    if (root / "study-mode.json").exists():
        recorded = json.loads((root / "study-mode.json").read_text())["mode"]
    elif (root / "study-launch.json").exists():
        launch = json.loads((root / "study-launch.json").read_text())
        recorded = launch.get("mode", launch.get("request", {}).get("mode"))
    elif (root / "research.json").exists():
        recorded = "minimal"
    elif (state := (state_dir or root / "supervisor") / "state.json").exists():
        recorded = json.loads(state.read_text()).get("workflow", "structured")
    elif (root / "mvp_manifest.json").exists():
        recorded = "structured"
    if recorded not in (None, *MODES) or requested not in (None, *MODES):
        from .mvp_launch import REMOVED_WORKFLOW_MESSAGE

        raise ValueError(REMOVED_WORKFLOW_MESSAGE)
    if recorded and requested and recorded != requested:
        raise ValueError("Study mode is immutable on resume; choose a new campaign directory")
    resolved = recorded or requested or "minimal"
    if resolved != "minimal":
        from .mvp_launch import REMOVED_WORKFLOW_MESSAGE

        raise ValueError(REMOVED_WORKFLOW_MESSAGE)
    return "minimal"


def _resolve_core_contract(
    args: argparse.Namespace, previous: dict[str, Any]
) -> StudyMode:
    args.backend = args.backend or previous.get("backend") or "codex-glm"
    args.model = args.model or previous.get("model")
    if previous.get("backend") and (
        args.backend != previous["backend"] or args.model != previous.get("model")
    ):
        raise ValueError(
            "Backend/model are part of the launch contract; use a new study to change them"
        )
    saved_state = Path(previous["state_dir"]) if previous.get("state_dir") else None
    saved_effort = previous.get("request", {}).get("reasoning_effort")
    effort = getattr(args, "reasoning_effort", None)
    if previous and effort is not None and effort != saved_effort:
        raise ValueError("Reasoning effort is part of the saved launch contract")
    args.reasoning_effort = effort if effort is not None else saved_effort
    saved_judge_effort = previous.get("request", {}).get("judge_reasoning_effort")
    judge_effort = getattr(args, "judge_reasoning_effort", None)
    if previous and judge_effort is not None and judge_effort != saved_judge_effort:
        raise ValueError("Judge reasoning effort is part of the saved launch contract")
    args.judge_reasoning_effort = judge_effort if judge_effort is not None else saved_judge_effort
    for field in ("director_model", "director_reasoning_effort"):
        saved = previous.get("request", {}).get(field)
        chosen = getattr(args, field, None)
        if previous and chosen is not None and chosen != saved:
            raise ValueError(
                f"{field.replace('_', ' ').capitalize()} is part of the saved launch contract"
            )
        setattr(args, field, chosen if chosen is not None else saved)
    saved_director = previous.get("request", {}).get("director_enabled", False)
    chosen_director = getattr(args, "director_enabled", None)
    if previous and chosen_director is not None and chosen_director != saved_director:
        raise ValueError("Research director policy is part of the saved launch contract")
    saved_profile = (
        previous.get("harness_profile")
        or previous.get("request", {}).get("harness_profile")
        or (
            json.loads((args.campaign / "research.json").read_text()).get("harness_profile")
            if (args.campaign / "research.json").is_file()
            else None
        )
    )
    chosen_profile = getattr(args, "profile", None)
    if previous and chosen_profile is not None and chosen_profile != saved_profile:
        raise ValueError("Harness profile is part of the saved launch contract")
    args.profile = chosen_profile if chosen_profile is not None else saved_profile
    profile_manifest = {"harness_profile": args.profile} if args.profile else None
    default_director = not unhobble_core_safe_enabled(profile_manifest)
    args.director_enabled = (
        chosen_director
        if chosen_director is not None
        else saved_director
        if previous
        else default_director
    )
    saved_attention = previous.get("request", {}).get("attention_config")
    attention = getattr(args, "attention_config", None)
    if attention is not None:
        attention = str(attention.expanduser().resolve())
    if previous and attention is not None and attention != saved_attention:
        raise ValueError("Attention configuration is part of the saved launch contract")
    args.attention_config = attention if attention is not None else saved_attention
    args.state_dir = (args.state_dir or saved_state or args.campaign / "supervisor").resolve()
    if saved_state and args.state_dir != saved_state.resolve():
        raise ValueError("State directory is part of the saved launch contract")
    return selected_mode(args.campaign, args.mode, args.state_dir)


def _resolve_development_and_swarm(
    args: argparse.Namespace,
    previous: dict[str, Any],
    existing_research: dict[str, Any],
    mode: StudyMode,
) -> tuple[Any, Any, Any]:
    requested_development = getattr(args, "allow_solver_development", None)
    if mode != "minimal" and requested_development is not None:
        raise ValueError("Solver development permission is supported in minimal mode only")
    if existing_research:
        saved_development = existing_research.get("solver_development_policy", {}).get("allowed")
        if requested_development is not None and requested_development != saved_development:
            raise ValueError("Solver development permission is immutable within a study")
        args.allow_solver_development = saved_development
    else:
        args.allow_solver_development = (
            (requested_development if requested_development is not None else True)
            if mode == "minimal"
            else None
        )
    chosen_swarm = getattr(args, "swarm_enabled", None)
    chosen_max_swarm = getattr(args, "max_swarm_workers", None)
    if chosen_max_swarm is not None and (
        type(chosen_max_swarm) is not int or chosen_max_swarm < 1
    ):
        raise ValueError("--max-swarm-workers must be a positive integer (>= 1)")
    return requested_development, chosen_swarm, chosen_max_swarm


def _apply_swarm_contract(
    args: argparse.Namespace,
    previous: dict[str, Any],
    existing_research: dict[str, Any],
    chosen_swarm: Any,
    chosen_max_swarm: Any,
) -> None:
    if previous:
        saved_swarm = previous.get("request", {}).get("swarm_enabled", False)
        saved_max_swarm = previous.get("request", {}).get("max_swarm_workers")
        if chosen_swarm is not None and chosen_swarm != saved_swarm:
            raise ValueError("Autonomous swarm policy is part of the saved launch contract")
        if chosen_max_swarm is not None and chosen_max_swarm != saved_max_swarm:
            raise ValueError("Maximum swarm worker limit is part of the saved launch contract")
        args.swarm_enabled = saved_swarm
        args.max_swarm_workers = saved_max_swarm
    elif existing_research:
        saved_policy = existing_research.get("swarm_policy")
        saved_swarm = bool(saved_policy.get("enabled")) if isinstance(saved_policy, dict) else False
        saved_max_swarm = (
            saved_policy.get("max_workers") if isinstance(saved_policy, dict) else None
        )
        if chosen_swarm is not None and chosen_swarm != saved_swarm:
            raise ValueError("Autonomous swarm policy is immutable within a study")
        if chosen_max_swarm is not None and chosen_max_swarm != saved_max_swarm:
            raise ValueError("Maximum swarm worker limit is immutable within a study")
        args.swarm_enabled = saved_swarm
        args.max_swarm_workers = saved_max_swarm
    else:
        profile = getattr(args, "profile", None)
        profile_manifest = {"harness_profile": profile} if profile else None
        default_swarm = not lean_autonomous_safe_enabled(profile_manifest)
        args.swarm_enabled = default_swarm if chosen_swarm is None else chosen_swarm
        args.max_swarm_workers = chosen_max_swarm


def _resolve_execution_and_capabilities(
    args: argparse.Namespace,
    previous: dict[str, Any],
    existing_research: dict[str, Any],
    mode: StudyMode,
) -> bool:
    from .study_status import read

    saved_execution = previous.get("execution_backend")
    if not saved_execution and (args.campaign / "research.json").exists():
        saved_execution = read(args.campaign / "research.json").get(
            "execution_backend", "bubblewrap"
        )
    if not saved_execution and (args.campaign / "mvp_manifest.json").exists():
        saved_execution = (
            read(args.campaign / "mvp_manifest.json")
            .get("config", {})
            .get("execution_backend", "bubblewrap")
        )
    requested_execution = getattr(args, "execution_backend", None)
    if saved_execution and requested_execution and saved_execution != requested_execution:
        raise ValueError("Execution backend is immutable on resume")
    args.execution_backend = requested_execution or saved_execution or "bubblewrap"
    python_only = str(args.capabilities) == "none"
    if str(args.capabilities) == "auto":
        if existing_research:
            args.capabilities = existing_research.get("capabilities")
        elif getattr(args, "machine_ids", None):
            args.capabilities = None
        elif mode == "minimal":
            from .web.inventory import automatic_tool_paths, freeze_available_tools

            paths = automatic_tool_paths()
            continue_from: Path | None = getattr(args, "continue_from", None)
            parent_capabilities = (
                read(continue_from / "research.json").get("capabilities")
                if continue_from is not None
                else None
            )
            if parent_capabilities:
                paths.insert(0, parent_capabilities)
            args.capabilities = freeze_available_tools(
                paths,
                args.campaign.parent / ".simjecture-tools" / uuid.uuid4().hex,
            )
        else:
            args.capabilities = None
    elif python_only:
        args.capabilities = None
    return python_only


def _validate_routes_and_executables(
    args: argparse.Namespace,
    previous: dict[str, Any],
    mode: StudyMode,
) -> None:
    if not args.model:
        if args.backend != "codex-glm":
            raise ValueError("Select the intended backend model explicitly with --model")
        args.model = "glm-5.3"
    args.judge_model = args.judge_model or previous.get("judge_model") or args.model
    if previous.get("judge_model") and args.judge_model != previous["judge_model"]:
        raise ValueError("Judge model is part of the saved launch contract")
    args.executable = (
        args.executable or previous.get("request", {}).get("agent_executable") or args.backend
    )
    args.provider_config = getattr(args, "provider_config", None) or previous.get(
        "request", {}
    ).get("provider_config")
    saved_review = previous.get("reviewer_route", {})
    saved_request = previous.get("request", {})
    for field in ("judge_backend", "judge_executable", "judge_provider_config"):
        saved = saved_request.get(field) or saved_review.get(field)
        chosen = getattr(args, field, None)
        setattr(args, field, chosen or saved)
    review = review_route(
        args.backend,
        args.executable,
        args.provider_config,
        judge_backend=args.judge_backend,
        judge_executable=args.judge_executable,
        judge_provider_config=args.judge_provider_config,
    )
    if previous:
        original_review = review_route(
            previous["backend"],
            saved_request.get("agent_executable") or previous["backend"],
            saved_request.get("provider_config"),
            **{
                field: saved_request.get(field) or saved_review.get(field)
                for field in ("judge_backend", "judge_executable", "judge_provider_config")
            },
        )
        if review != original_review:
            raise ValueError("Reviewer backend is part of the saved launch contract")
    review_executable = review["executable"]
    if review["backend"] == "builtin":
        from .workspace_agent import read_provider, require_runtime

        require_runtime()
        read_provider(review["provider_config"], api_only=True)
    elif not review_executable or shutil.which(review_executable) is None:
        raise ValueError(f"Reviewer executable {review_executable!r} not found")
    if args.backend == "builtin":
        from .workspace_agent import read_provider, require_runtime

        require_runtime()
        read_provider(args.provider_config)
        if mode != "minimal":
            raise ValueError("Built-in research uses minimal mode")
    elif shutil.which(args.executable) is None:
        raise ValueError(
            f"Backend executable {args.executable!r} not found; install and log in "
            "to that CLI, or choose another backend"
        )


def _resolve_execution_pool(
    args: argparse.Namespace,
    previous: dict[str, Any],
    mode: StudyMode,
) -> tuple[dict[str, Any] | None, dict[str, Any], list[str], str | Path | None]:
    from .execution import require_execution_backend
    from .study_status import read

    machine_ids: list[str] = list(
        getattr(args, "machine_ids", None) or previous.get("request", {}).get("machine_ids", [])
    )
    machine_registry: str | Path | None = getattr(args, "machine_registry", None) or previous.get(
        "request", {}
    ).get("machine_registry")
    pool: dict[str, Any] | None = None
    if machine_ids:
        from .execution_pool import MachineRegistry

        if mode != "minimal" or not machine_registry:
            raise ValueError("Execution pools require minimal mode and --machine-registry")
        prior_pool = read(args.campaign / "research.json").get("execution_pool")
        if prior_pool:
            if (
                list(prior_pool["workers"]) != machine_ids
                or Path(prior_pool["registry"]).resolve() != Path(machine_registry).resolve()
            ):
                raise ValueError("Execution pool is immutable within a study")
            pool = prior_pool
        else:
            pool = MachineRegistry(machine_registry).freeze(machine_ids)
        execution_probe: dict[str, Any] = {
            "backend": "worker-pool",
            "available": True,
            "machines": machine_ids,
        }
        if args.capabilities:
            require_execution_backend(args.execution_backend)
    else:
        execution_probe = require_execution_backend(args.execution_backend)
    return pool, execution_probe, machine_ids, machine_registry


def prepare_study_launch(args: argparse.Namespace) -> PreparedStudyLaunch:
    from .study_status import read

    args.campaign = args.campaign.expanduser().resolve()
    previous = read(args.campaign / "study-launch.json")
    mode = _resolve_core_contract(args, previous)
    existing_research = read(args.campaign / "research.json")
    requested_development, chosen_swarm, chosen_max_swarm = _resolve_development_and_swarm(
        args, previous, existing_research, mode
    )
    _apply_swarm_contract(args, previous, existing_research, chosen_swarm, chosen_max_swarm)
    python_only = _resolve_execution_and_capabilities(args, previous, existing_research, mode)
    if not 0 < args.turn_seconds <= args.wall_seconds:
        raise ValueError("Require 0 < turn-seconds <= wall-seconds")
    # Validate inputs before materializing any study state.
    protocol = args.instructions_file.read_text()
    protocol_hash = hashlib.sha256(protocol.encode()).hexdigest()
    if previous.get("protocol_sha256") and protocol_hash != previous["protocol_sha256"]:
        raise ValueError("Operator instructions are immutable within a study")
    _validate_routes_and_executables(args, previous, mode)
    pool, execution_probe, machine_ids, machine_registry = _resolve_execution_pool(
        args, previous, mode
    )
    from .study_knowledge import normalize_knowledge_paths, prepare_study_knowledge

    raw_kb_paths = getattr(args, "knowledge_paths", None) or []
    saved_kb_paths = list(
        previous.get("request", {}).get("knowledge_paths")
        or existing_research.get("knowledge", {}).get("input_paths")
        or []
    )
    resolved_kb_paths = normalize_knowledge_paths(raw_kb_paths)
    saved_kb_norm = normalize_knowledge_paths(saved_kb_paths) if saved_kb_paths else []
    if (previous or existing_research) and resolved_kb_paths and resolved_kb_paths != saved_kb_norm:
        raise ValueError("Knowledge sources are part of the saved launch contract")
    args.knowledge_paths = resolved_kb_paths or saved_kb_norm
    hypothesis: str | None = args.hypothesis_file.read_text() if args.hypothesis_file else None
    parent = getattr(args, "continue_from", None)
    if parent:
        if mode != "minimal" or (args.campaign / "research.json").exists():
            raise ValueError("Continuation requires a new minimal study")
        prior = ResearchService(parent)
        if requested_development is None:
            inherited_development = prior.solver_development_policy()["allowed"]
            if inherited_development is not None:
                args.allow_solver_development = inherited_development
        prior_swarm = prior.manifest.get("swarm_policy")
        if isinstance(prior_swarm, dict):
            if chosen_swarm is None and "enabled" in prior_swarm:
                args.swarm_enabled = bool(prior_swarm["enabled"])
            if chosen_max_swarm is None and args.swarm_enabled:
                args.max_swarm_workers = prior_swarm.get("max_workers")
        hypothesis = hypothesis or prior.manifest["hypothesis"]
        if not python_only:
            args.capabilities = args.capabilities or prior.manifest.get("capabilities")
    if not (args.campaign / "research.json").exists() and hypothesis is None:
        raise ValueError("New study requires --hypothesis-file")
    from .research_finalization import default_report_reserve

    reserve: float | None = getattr(args, "report_reserve_seconds", None)
    profile = getattr(args, "profile", None)
    profile_manifest = {"harness_profile": profile} if profile else None
    frontier_core = unhobble_core_enabled(profile_manifest)
    if reserve is None and not existing_research:
        default_reserve = default_report_reserve(args.wall_seconds, soft=frontier_core)
        reserve = default_reserve if default_reserve > 0 else None
    max_exp_bytes = getattr(args, "max_experiment_bytes", None)
    max_total_bytes = getattr(args, "max_total_bytes", None)
    if not existing_research and frontier_core and max_total_bytes is None and pool is None:
        exp_unit = max_exp_bytes if max_exp_bytes is not None else 4 * 1024**3
        max_total_bytes = max(24 * 1024**3, 6 * exp_unit)
    if args.max_swarm_workers is not None and not args.swarm_enabled:
        raise ValueError("--max-swarm-workers cannot be set when --no-swarm is active")
    allow_dev = args.allow_solver_development
    if allow_dev is not None and type(allow_dev) is not bool:
        raise ValueError("Solver development permission must be a boolean")
    service = ResearchService.create(
        args.campaign,
        hypothesis if hypothesis is not None else existing_research["hypothesis"],
        wall_seconds=args.wall_seconds,
        capabilities=args.capabilities,
        execution_backend=args.execution_backend,
        completion_policy=getattr(args, "completion_policy", None),
        execution_pool=pool,
        report_reserve_seconds=reserve,
        max_experiment_bytes=max_exp_bytes,
        max_total_bytes=max_total_bytes,
        allow_solver_development=allow_dev,
        artifact_policy=getattr(args, "artifact_policy", None),
        swarm_enabled=args.swarm_enabled,
        max_swarm_workers=args.max_swarm_workers,
        method_review_scope=existing_research.get("method_review_scope", "study")
        if existing_research
        else "used_instruments",
    )
    service.freeze_protocol(protocol)
    chosen_profile = getattr(args, "profile", None)
    if chosen_profile in {"frontier", "legacy"}:
        with service.lock():
            manifest = json.loads((service.root / "research.json").read_text())
            if "harness_profile" not in manifest:
                manifest["harness_profile"] = chosen_profile
                put(service.root / "research.json", manifest)
                service.manifest = manifest
    if args.knowledge_paths and not existing_research.get("knowledge"):
        kb_meta = prepare_study_knowledge(args.campaign, args.knowledge_paths)
        with service.lock():
            manifest = json.loads((service.root / "research.json").read_text())
            if "knowledge" not in manifest:
                manifest["knowledge"] = kb_meta
                put(service.root / "research.json", manifest)
                service.manifest = manifest
    if getattr(args, "requirements_file", None):
        service.freeze_requirements(json.loads(args.requirements_file.read_text()))
    if getattr(args, "guided_commission", None):
        service.install_guidance(args.guided_commission)
    if parent:
        from .research_continuation import attach

        attach(service, parent, getattr(args, "inherit_file", []))
    return PreparedStudyLaunch(
        mode=mode,
        service=service,
        protocol_hash=protocol_hash,
        execution_probe=execution_probe,
        hypothesis=hypothesis,
        reserve=reserve,
        machine_ids=machine_ids,
        machine_registry=machine_registry,
    )


def persist_study_launch_record(
    args: argparse.Namespace,
    prepared: PreparedStudyLaunch,
    supervisor: Any,
) -> dict[str, Any]:
    from .study_status import read

    put(args.campaign / "study-mode.json", dict(mode=prepared.mode, schema_version=1))
    record: dict[str, Any] = read(args.campaign / "study-launch.json")
    record.update(
        mode=prepared.mode,
        backend=args.backend,
        model=args.model,
        state_dir=str(args.state_dir),
        execution_backend=args.execution_backend,
    )
    if "request" not in record:
        from .study_launch import NativeStudyRequest

        resolved_hypothesis: str = prepared.hypothesis or supervisor.service.manifest["hypothesis"]
        allow_dev: bool | None = args.allow_solver_development
        record["request"] = NativeStudyRequest(
            hypothesis=resolved_hypothesis,
            instruction=args.instructions_file.read_text(),
            campaign_id=("study-" + re.sub(r"[^A-Za-z0-9_.-]", "-", args.campaign.name))[:128],
            output_directory=str(args.campaign),
            max_wall_seconds=args.wall_seconds,
            max_command_seconds=args.turn_seconds,
            max_experiment_bytes=getattr(args, "max_experiment_bytes", None),
            max_total_bytes=getattr(args, "max_total_bytes", None),
            report_reserve_seconds=prepared.reserve,
            artifact_policy=getattr(args, "artifact_policy", None),
            mode=prepared.mode,
            execution_backend=args.execution_backend,
            backend=args.backend,
            model=args.model,
            judge_model=args.judge_model,
            judge_backend=args.judge_backend,
            judge_executable=args.judge_executable,
            judge_provider_config=args.judge_provider_config,
            reasoning_effort=args.reasoning_effort,
            judge_reasoning_effort=args.judge_reasoning_effort,
            director_model=args.director_model,
            director_reasoning_effort=args.director_reasoning_effort,
            director_enabled=args.director_enabled,
            swarm_enabled=args.swarm_enabled,
            max_swarm_workers=args.max_swarm_workers,
            attention_config=args.attention_config,
            allow_solver_development=allow_dev,
            capability_directory=str(args.capabilities) if args.capabilities else None,
            method_review_scope=supervisor.service.manifest.get("method_review_scope", "study"),
            agent_executable=args.executable,
            provider_config=getattr(args, "provider_config", None),
            machine_registry=str(prepared.machine_registry) if prepared.machine_registry else None,
            machine_ids=prepared.machine_ids,
            knowledge_paths=list(getattr(args, "knowledge_paths", None) or []),
            completion_policy=supervisor.service.manifest.get("completion_policy", "repair"),
        ).model_dump(mode="json")
        operator = args.campaign / "operator_input"
        operator.mkdir(exist_ok=True)
        # The request schema normalizes whitespace. Preserve the exact frozen
        # hypothesis for resumes, which compare it with the service manifest.
        (operator / "hypothesis.txt").write_text(resolved_hypothesis)
        (operator / "instruction.txt").write_text(args.instructions_file.read_text())
    record.update(
        judge_model=args.judge_model,
        reviewer_route={
            "judge_backend": args.judge_backend,
            "judge_executable": args.judge_executable,
            "judge_provider_config": args.judge_provider_config,
        },
        protocol_sha256=prepared.protocol_hash,
        execution_preflight=prepared.execution_probe,
    )
    if getattr(args, "profile", None) in {"frontier", "legacy"}:
        record["harness_profile"] = args.profile
    if supervisor.service.manifest.get("knowledge"):
        record["knowledge"] = supervisor.service.manifest["knowledge"]
    put(args.campaign / "study-launch.json", record)
    return record
