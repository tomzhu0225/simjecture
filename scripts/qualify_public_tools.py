"""Qualify native examples through the hosted experiment launcher, as its user."""

from __future__ import annotations

import argparse
import json
import os
import time
from pathlib import Path

from conjecture_solver.public.store import Store
from conjecture_solver.public.worker import run_native_case
from conjecture_solver.research_service import ResearchService

DEFAULT_TOOLS_ROOT = Path("/opt/simjecture-public/tools")
DEFAULT_QUALIFICATION_ROOT = Path("/var/lib/simjecture-public/qualification")


def _env_path(*names: str, default: Path) -> Path:
    for name in names:
        value = os.environ.get(name, "").strip()
        if value:
            return Path(value)
    return default


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--only", help="Recheck one installed example, preserving other receipts")
    parser.add_argument(
        "--tools-root",
        type=Path,
        default=_env_path("SIMJECTURE_TOOLS_ROOT", default=DEFAULT_TOOLS_ROOT),
        help="Deployed tools directory containing registry.json (env: SIMJECTURE_TOOLS_ROOT).",
    )
    parser.add_argument(
        "--qualification-root",
        type=Path,
        default=_env_path("SIMJECTURE_QUALIFICATION_ROOT", default=DEFAULT_QUALIFICATION_ROOT),
        help="Working root for qualification receipts (env: SIMJECTURE_QUALIFICATION_ROOT).",
    )
    return parser


def main(argv: list[str] | None = None) -> None:
    args = build_parser().parse_args(argv)
    tools_root = args.tools_root
    qual_root = args.qualification_root
    qual_root.mkdir(parents=True, exist_ok=True, mode=0o700)
    candidate = json.loads((tools_root / "registry.json").read_text())
    for entry in candidate["tools"]:
        entry["qualified"] = True  # Private commissioning registry, never public admission.
    (qual_root / "candidates.json").write_text(json.dumps(candidate, indent=2))
    (qual_root / "settings.json").write_text(
        json.dumps(
            {
                "tools_registry": str(qual_root / "candidates.json"),
                "experiments_per_job": 10,
            }
        )
    )
    store = Store(qual_root)
    _, visitor = store.create_visitor("operator-native-qualification")
    report_path = qual_root / "qualification.json"
    reports = json.loads(report_path.read_text()) if args.only and report_path.exists() else []
    if args.only:
        reports = [row for row in reports if row["id"] != args.only]
    for entry in candidate["tools"]:
        if args.only and entry["id"] != args.only:
            continue
        job = store.enqueue(
            visitor["id"],
            "reproduce",
            "Numerical qualification: " + entry["name"],
            privileged=True,
            wall_seconds=180,
            limits={"interactive": None, "research": None},
        )
        store.claim(max_active=1)
        service = ResearchService.create(
            qual_root / "jobs" / job["id"] / "study",
            job["hypothesis"],
            wall_seconds=180,
            execution_backend="process-cooperative",
            completion_policy="answer",
        )
        service.freeze_protocol(
            "Operator readiness case executed through the public launcher."
        )
        print("Qualifying", entry["id"], flush=True)
        try:
            result = run_native_case(store, job["id"], service, entry["id"], {})
            if result["status"] != "succeeded":
                raise RuntimeError(result)
            workspace = service.root / "experiments" / result["experiment"] / "workspace"
            log = (workspace / "native.log").read_text()
            gpu = "CUDA initialized" in log if entry["family"] == "warpx" else None
            if entry["family"] == "warpx" and not gpu:
                raise RuntimeError("The native startup did not confirm CUDA initialization")
            reports.append(
                {
                    "id": entry["id"],
                    "passed": True,
                    "job": job["id"],
                    "experiment": result["experiment"],
                    "seconds": result["execution_seconds"],
                    "metrics": result["metrics"],
                    "cuda_initialized": gpu,
                }
            )
            print("PASS", entry["id"], result["execution_seconds"], flush=True)
        except Exception as error:
            reports.append(
                {"id": entry["id"], "passed": False, "job": job["id"], "error": str(error)}
            )
            print("FAIL", entry["id"], str(error), flush=True)
        finally:
            service.cancel_active()
            store.update(job["id"], status="completed", finished=time.time())
        (qual_root / "qualification.json").write_text(json.dumps(reports, indent=2) + "\n")


if __name__ == "__main__":
    main()
