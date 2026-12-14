"""Run a Quantum ESPRESSO case through Simjecture skill discovery and the Bubblewrap sandbox."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import runpy
import shutil
from pathlib import Path

from conjecture_solver.execution import BACKENDS, select_execution_backend
from conjecture_solver.mvp_agent import BubblewrapSandbox, MVPAgentConfig, MVPArtifactInput
from conjecture_solver.mvp_skills import MVPCapabilityRegistry, MVPSkillCatalog


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--case", type=Path, required=True)
    parser.add_argument("--protocol", type=Path)
    parser.add_argument("--pseudo-dir", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--profile")
    parser.add_argument("--plan", type=Path)
    parser.add_argument("--confirmation", type=Path)
    parser.add_argument(
        "--require-confirmation",
        action="store_true",
        default=False,
        help="Require explicit SHA-256 plan and confirmation receipts before executing",
    )
    parser.add_argument("--mode", choices=("full", "scf-only"))
    parser.add_argument("--smoke", action="store_true", default=None)
    parser.add_argument("--convergence", action=argparse.BooleanOptionalAction, default=None)
    parser.add_argument("--wall-seconds", type=int)
    parser.add_argument("--memory-mib", type=int)
    parser.add_argument("--workspace-mib", type=int)
    parser.add_argument("--mpi-ranks", type=int)
    parser.add_argument("--omp-threads", type=int)
    parser.add_argument("--execution-backend", choices=BACKENDS)
    args = parser.parse_args()
    functions = runpy.run_path(
        str(args.project / "skills/quantum-espresso/examples/dft_workflow.py")
    )
    if args.smoke and args.mode not in (None, "scf-only"):
        parser.error("Conflicting workflow modes")
    needs_confirmation = bool(
        args.require_confirmation or args.plan is not None or args.confirmation is not None
    )
    stored = functions["read_plan"](args.plan) if args.plan is not None else None
    mode = "scf-only" if args.smoke else (args.mode or (stored["mode"] if stored else "full"))
    cfg = functions["load_case"](args.case, args.profile, mode)
    for field in ("mpi_ranks", "omp_threads"):
        cli_val = getattr(args, field)
        if stored is not None:
            planned_val = stored["effective_case"].get(field, 1)
            if cli_val is not None and cli_val != planned_val:
                parser.error(f"{field} differs from confirmed plan; preview and reconfirm")
            if stored["parameter_sources"].get(field) == "CLI flag":
                cfg[field] = planned_val
                cfg.setdefault("_parameter_sources", {})[field] = "CLI flag"
        elif cli_val is not None:
            cfg[field] = cli_val
            cfg.setdefault("_parameter_sources", {})[field] = "CLI flag"
    if needs_confirmation:
        approved, consent = functions["require_confirmation"](
            cfg,
            args.protocol,
            args.plan,
            args.confirmation,
            mode,
            args.convergence,
            execution_context="simjecture",
        )
    else:
        proto_text = (
            functions["read_protocol"](args.protocol)
            if args.protocol is not None
            else "Direct execution (no formal plan confirmation requested)"
        )
        approved = functions["build_plan"](
            cfg,
            proto_text,
            mode,
            bool(args.convergence),
            backend="simjecture",
        )
        consent = {
            "schema_version": "qe-confirmation-1",
            "mode": "direct_unconfirmed",
            "plan_sha256": approved["plan_sha256"],
            "confirmed": False,
        }
    effective = approved["effective_case"]
    for field, value in effective["launcher_limits"].items():
        cli_limit = getattr(args, field)
        if needs_confirmation and cli_limit is not None and cli_limit != value:
            parser.error(f"{field} differs from confirmed plan; preview and reconfirm")
        if cli_limit is None:
            setattr(args, field, value)
    for field in ("mpi_ranks", "omp_threads"):
        value = effective.get(field, 1)
        setattr(args, field, value)
    assigned_cpus = args.mpi_ranks * args.omp_threads
    args.smoke = approved["mode"] == "scf-only"
    args.convergence = approved["convergence"]
    output = args.output.resolve()
    if output.exists():
        parser.error("Use a fresh output directory")
    skills = MVPSkillCatalog.discover(args.project / "skills")
    capability = "quantum-espresso-7.4"
    registry = MVPCapabilityRegistry.discover(args.project / "capabilities", names=(capability,))
    skill = skills.read("quantum-espresso", None, max_chars=30000)
    descriptor, source = skills.read_bytes(
        "quantum-espresso", "examples/dft_workflow.py", max_bytes=256 * 1024
    )
    if (
        capability not in registry
        or capability
        not in next(x for x in skills.descriptors() if x["name"] == "quantum-espresso")[
            "capability_names"
        ]
    ):
        raise RuntimeError("Skill/capability binding missing")
    if args.memory_mib < 256 or args.workspace_mib < 64:
        parser.error("Choose at least 256 MiB memory and 64 MiB workspace")
    functions["verify_pseudos"](effective, args.pseudo_dir)
    output.mkdir(parents=True)
    # Durable replay must discover only the selected, installed instrument.
    # Other repository manifests may describe optional runtimes not installed here.
    replay = output / "capabilities"
    replay.mkdir()
    config = json.loads((args.project / "capabilities" / f"{capability}.json").read_text())
    config["runtime_root"] = str(registry.get(capability).runtime_root)
    (replay / f"{capability}.json").write_text(json.dumps(config, indent=2) + "\n")
    workspace = output / "workspace"
    workspace.mkdir()
    (workspace / "workflow.py").write_bytes(source)
    shutil.copy2(args.case, workspace / "case.json")
    if args.protocol is not None:
        shutil.copy2(args.protocol, workspace / "PROTOCOL.md")
    if args.plan is not None:
        shutil.copy2(args.plan, workspace / "plan.json")
    if args.confirmation is not None:
        shutil.copy2(args.confirmation, workspace / "confirmation.json")
    (workspace / "effective_case.json").write_text(json.dumps(effective, indent=2) + "\n")
    (workspace / "pseudo").mkdir()
    for s in effective["species"]:
        shutil.copy2(args.pseudo_dir / s["pseudo"], workspace / "pseudo" / s["pseudo"])
    argv: tuple[str, ...] = (
        "workflow.py",
        "run",
        "--case",
        "case.json",
        "--pseudo-dir",
        "pseudo",
        "--output",
        "result",
    )
    if args.protocol is not None:
        argv += ("--protocol", "PROTOCOL.md")
    if args.plan is not None:
        argv += ("--plan", "plan.json")
    if args.confirmation is not None:
        argv += ("--confirmation", "confirmation.json")
    if args.require_confirmation:
        argv += ("--require-confirmation",)
    if args.profile:
        argv += ("--profile", args.profile)
    if args.smoke:
        argv += ("--smoke",)
    if args.convergence:
        argv += ("--convergence",)
    if approved["parameter_sources"].get("mpi_ranks") == "CLI flag":
        argv += ("--mpi-ranks", str(args.mpi_ranks))
    if approved["parameter_sources"].get("omp_threads") == "CLI flag":
        argv += ("--omp-threads", str(args.omp_threads))
    execution_backend = (
        args.execution_backend
        or select_execution_backend(os.environ.get("SIMJECTURE_DEFAULT_EXECUTION_BACKEND", "auto"))[
            "backend"
        ]
    )
    record = {
        "scope": "model-free exploratory integration qualification",
        "approved_plan_sha256": approved["plan_sha256"],
        "confirmation": consent,
        "scientific_evidence_eligible": False,
        "execution_backend": execution_backend,
        "argv": argv,
        "skill": skill,
        "workflow_resource": descriptor,
        "capabilities": registry.descriptors(),
        "case_sha256": sha(args.case),
        "protocol_sha256": sha(args.protocol) if args.protocol is not None else None,
        "resource_limits": {
            "memory_mib": args.memory_mib,
            "workspace_mib": args.workspace_mib,
            "mpi_ranks": args.mpi_ranks,
            "omp_threads": args.omp_threads,
            "cpus": assigned_cpus,
        },
        "resources": {"cpus": assigned_cpus},
    }
    (output / "discovery.json").write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
    sandbox = BubblewrapSandbox(
        workspace,
        MVPAgentConfig(
            execution_backend=execution_backend,
            max_wall_seconds=args.wall_seconds,
            max_command_seconds=args.wall_seconds,
            max_workspace_bytes=args.workspace_mib * 1024**2,
            max_file_bytes=min(512, args.workspace_mib) * 1024**2,
            max_memory_bytes=args.memory_mib * 1024**2,
        ),
        registry,
    )
    sandbox.assigned_cpus = assigned_cpus
    inputs = tuple(
        MVPArtifactInput(path=p.relative_to(workspace).as_posix(), sha256=sha(p))
        for p in sorted(workspace.rglob("*"))
        if p.is_file() and p.name != "workflow.py"
    )
    result = sandbox.run_capability(
        capability,
        argv,
        input_artifacts=inputs,
        program_path="workflow.py",
        program_sha256=sha(workspace / "workflow.py"),
        timeout_seconds=args.wall_seconds,
    )
    (output / "execution_receipt.json").write_text(result.model_dump_json(indent=2) + "\n")
    print(result.model_dump_json(indent=2))
    if result.returncode != 0:
        return 1
    summary = json.loads((workspace / "result/summary.json").read_text())
    if (
        summary["status"] != "passed"
        or summary.get("approved_plan_sha256") != approved["plan_sha256"]
    ):
        raise RuntimeError("Workflow did not pass declared checks")
    # Produce a guided package only after the exact command really completed.
    package = output / "guided"
    package.mkdir()
    guided_files = [
        name
        for name in (
            "workflow.py",
            "case.json",
            "PROTOCOL.md",
            "plan.json",
            "confirmation.json",
            "effective_case.json",
        )
        if (workspace / name).is_file()
    ]
    for name in guided_files:
        shutil.copy2(workspace / name, package / name)
    shutil.copytree(workspace / "pseudo", package / "pseudo")
    (package / "result").mkdir()
    shutil.copy2(workspace / "result/summary.json", package / "result/summary.json")
    spec = {
        "schema_version": "0.1.0",
        "name": "qe-configured-dft-anchor-v1",
        "description": (
            "SCF-only QE smoke reproduced through Simjecture"
            if args.smoke
            else "QE relaxation and independent DOS/band branches reproduced through Simjecture"
        ),
        "capability": capability,
        "program_path": "workflow.py",
        "validated_argv": argv,
        "validation_summary_path": "result/summary.json",
        "protocol_path": "PROTOCOL.md" if "PROTOCOL.md" in guided_files else None,
        "operator_validation": (
            "Executed through the registered QE capability in the Bubblewrap sandbox "
            "(see discovery and execution receipts)."
        ),
        "limitations": [
            (
                "Material, functional, pseudopotential, and k-point sampling "
                "are specific to the supplied case."
            ),
        ],
        "files": guided_files
        + ["result/summary.json"]
        + [f"pseudo/{s['pseudo']}" for s in effective["species"]],
    }
    (package / "guided_commission.json").write_text(json.dumps(spec, indent=2) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
