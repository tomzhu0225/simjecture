"""Hosted interactive and minimal research workers with operator-owned budgets.

Installed demonstrations work without general execution. When commissioned,
agent-authored scientific code runs through the separately confined lab service.
"""

from __future__ import annotations

import argparse
import json
import signal
import sys
import threading
import time
from pathlib import Path
from typing import Any

from ..research_journal import sync_journal
from ..research_service import ResearchService, put
from .store import LimitReached, Store
from .worker_agents import interactive, research
from .worker_model import budget_model
from .worker_native import native_agent_tools, native_instructions, run_native_case
from .worker_pic import (
    DEFAULT_HYPOTHESIS,
    NUMERICAL_INPUTS,
    PROGRAM,
    PICCase,
    check_running,
    compact_review_packet,
    compact_status,
    configure_case,
    run_case,
)

__all__ = [
    "DEFAULT_HYPOTHESIS",
    "NUMERICAL_INPUTS",
    "PROGRAM",
    "PICCase",
    "budget_model",
    "check_running",
    "compact_review_packet",
    "compact_status",
    "configure_case",
    "execute",
    "interactive",
    "main",
    "native_agent_tools",
    "native_instructions",
    "research",
    "run_case",
    "run_native_case",
]


def execute(root: str | Path, identifier: str) -> None:
    store = Store(Path(root))
    job = store.job(identifier)
    if not job or job["status"] != "running":
        raise ValueError("Job has not been admitted")
    directory = store.root / "jobs" / identifier / "study"
    service = ResearchService.create(
        directory,
        job["hypothesis"],
        wall_seconds=max(1, job["deadline"] - time.time()) if job["deadline"] else 86400,
        execution_backend="process-cooperative",
        completion_policy="answer",
        allow_solver_development=False if not (directory / "research.json").exists() else None,
        swarm_enabled=False,
    )
    service.manifest.update(max_experiment_bytes=128 * 1024**2, max_total_bytes=512 * 1024**2)
    put(service.root / "research.json", service.manifest)
    lease_stop = threading.Event()
    if job["deadline"] is None:
        # A renewable finite lease keeps core evidence compatibility. The hosted
        # job has no wall deadline; renewal continues for the worker's lifetime.
        service.manifest["hosted_runtime_policy"] = {"unbounded": True, "lease_seconds": 86400}
        put(service.root / "research.json", service.manifest)

        def renew_lease() -> None:
            while not lease_stop.wait(60):
                with service.lock():
                    manifest = json.loads((service.root / "research.json").read_text())
                    manifest["deadline"] = time.time() + 86400
                    put(service.root / "research.json", manifest)
                    service.manifest = manifest

        threading.Thread(target=renew_lease, daemon=True).start()
    # Public execution is safe by admission of fixed code, not by this cooperative backend.
    settings_path = store.root / "settings.json"
    settings_data = json.loads(settings_path.read_text()) if settings_path.exists() else {}
    protocol_intro = (
        "Hosted workspace study. Report model scope, units, diagnostic definitions, "
        "and convergence; leave unsupported claims unresolved."
        if settings_data.get("executor_qualified")
        else "Hosted preset study using installed numerical examples. Report model scope, "
        "units, diagnostic definitions, and convergence; leave unsupported claims unresolved."
    )
    service.freeze_protocol(
        protocol_intro
        + (
            "\nFrozen study brief:\n" + json.dumps(job["study_brief"])
            if job.get("study_brief")
            else ""
        )
        + (
            "\nProject guidance and reference context (not new evidence):\n"
            + json.dumps(job["reference_context"])
            if job.get("reference_context")
            else ""
        )
    )
    (service.work / "public_pic.py").write_text(PROGRAM)
    source_root = Path(__file__).resolve().parents[1]
    for name in NUMERICAL_INPUTS:
        target = service.work / name
        target.parent.mkdir(parents=True, exist_ok=True)
        relative = Path(name).relative_to("trial_numeric")
        # Preserve exact original source; only the outer package name changes.
        target.write_bytes(
            b"" if relative.name == "__init__.py" else (source_root / relative).read_bytes()
        )

    def interrupted(signum: int, frame: Any) -> None:
        del signum, frame
        raise LimitReached("Investigation stopped")

    previous_handler = signal.signal(signal.SIGTERM, interrupted)
    status = "completed"
    try:
        if job["mode"] == "reproduce":
            native_demo = (job.get("action") or "").startswith("native:")
            result = (
                run_native_case(store, identifier, service, job["action"][7:], {})
                if native_demo
                else run_case(store, identifier, service, {})
            )
            if result["status"] != "succeeded":
                raise RuntimeError("Recorded simulation did not succeed")
            summary = (
                f"{result.get('name', 'Simulation')} finished.\n\n"
                f"![{result.get('name', 'Simulation')}]({result['figure']})\n\n"
                + result["scope"]
                if native_demo
                else "PIC benchmark finished. "
                f"Initial moments matched: {'yes' if result['moments_match'] else 'no'}. "
                "Counterexample found: "
                f"{'yes' if result['hypothesis_falsified_in_registered_benchmark'] else 'no'}."
            )
        else:
            config = json.loads((store.root / "provider.json").read_text())
            if config.get("public_enabled") is not True:
                raise ValueError("The shared public model connection is not enabled")
            if job["mode"] == "interactive":
                summary = interactive(store, job, service, config)
            else:
                summary, accepted = research(store, identifier, service, config)
                if not accepted:
                    status = "unresolved"
        (directory.parent / "result.txt").write_text(summary + "\n")
    except LimitReached as error:
        current = store.job(identifier)
        status = "cancelled" if (current and current["cancel_requested"]) else "budget_exhausted"
        summary = str(error)
    except Exception as error:
        import traceback

        traceback.print_exc(file=sys.stderr)
        cause: BaseException = error
        while cause.__cause__ is not None:
            cause = cause.__cause__
        if isinstance(cause, LimitReached):
            current = store.job(identifier)
            status = (
                "cancelled" if (current and current["cancel_requested"]) else "budget_exhausted"
            )
            summary = str(cause)
        else:
            status, summary = (
                "failed",
                "Run failed. Completed experiments and files are still saved.",
            )
        store.event(identifier, "error", {"message": summary, "error_type": type(error).__name__})
    finally:
        lease_stop.set()
        service.cancel_active()
        sync_journal(service)
        signal.signal(signal.SIGTERM, previous_handler)
    store.update(identifier, status=status, finished=time.time(), summary=summary)
    store.finish_project_job(job, summary)
    store.event(identifier, status, {"message": summary})


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", required=True)
    parser.add_argument("--job", required=True)
    args = parser.parse_args()
    execute(args.root, args.job)


if __name__ == "__main__":
    main()
