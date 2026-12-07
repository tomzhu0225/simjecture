"""Hosted interactive and minimal research workers with operator-owned budgets.

Installed demonstrations work without general execution. When commissioned,
agent-authored scientific code runs through the separately confined lab service.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import signal
import sqlite3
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
    materialize_pic_inputs,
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
    "materialize_pic_inputs",
    "native_agent_tools",
    "native_instructions",
    "research",
    "run_case",
    "run_native_case",
    "run_standby",
]


class _StandbyExit(BaseException):
    """Raised on SIGTERM while idle in standby so the process exits 0 cleanly."""


def _open_store(root: str | Path) -> Store:
    root_path = Path(root)
    db_path = root_path / "public.sqlite3"
    if db_path.is_file() and db_path.stat().st_size > 0:
        return Store(root_path, initialize=False)
    return Store(root_path, initialize=True)


def execute(root: str | Path, identifier: str) -> None:
    store = _open_store(root)
    try:
        job = store.job(identifier)
    except sqlite3.OperationalError:
        store.close()
        store = Store(Path(root), initialize=True)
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


def _prewarm_imports() -> None:
    """Import heavy runtime modules while idle with zero tenant data loaded."""
    for module_name in (
        "httpx",
        "openai",
        "openai.types.chat",
        "smolagents",
        "smolagents.models",
    ):
        with contextlib.suppress(ImportError):
            __import__(module_name)
    from .. import research_service, workspace_protocol  # noqa: F401
    from . import knowledge, lab, native, worker_agents, worker_model, workspace  # noqa: F401


def _validate_standby_job_id(job_id: Any) -> str:
    if (
        not isinstance(job_id, str)
        or not job_id
        or "/" in job_id
        or "\\" in job_id
        or job_id in (".", "..")
    ):
        raise ValueError("Invalid standby job_id")
    return job_id


def run_standby(root: str | Path, *, redirect_fds: bool = True) -> None:
    """Pre-warm imports, signal readiness, then execute at most one job and exit."""
    with contextlib.redirect_stdout(sys.stderr):
        _prewarm_imports()

    def _on_idle_term(signum: int, frame: Any) -> None:
        del signum, frame
        raise _StandbyExit()

    previous_handler = signal.signal(signal.SIGTERM, _on_idle_term)
    try:
        sys.stdout.write(json.dumps({"ready": True}) + "\n")
        sys.stdout.flush()
        raw_line = sys.stdin.readline()
    except _StandbyExit:
        return
    finally:
        signal.signal(signal.SIGTERM, previous_handler)
    if not raw_line or not raw_line.strip():
        return
    payload = json.loads(raw_line)
    if not isinstance(payload, dict):
        raise ValueError("Expected JSON object on standby stdin")
    job_id = _validate_standby_job_id(payload.get("job_id"))
    job_dir = Path(root).resolve() / "jobs" / job_id
    job_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    for var in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS"):
        os.environ.setdefault(var, "1")
    os.environ["MPLCONFIGDIR"] = str(job_dir / ".mpl")
    log_path = job_dir / "worker.log"
    with log_path.open("a", encoding="utf-8") as log:
        sys.stdout.flush()
        sys.stderr.flush()
        if redirect_fds:
            try:
                if sys.stdout.fileno() == 1 and sys.stderr.fileno() == 2:
                    os.dup2(log.fileno(), 1)
                    os.dup2(log.fileno(), 2)
            except (AttributeError, OSError, ValueError):
                pass
        with contextlib.redirect_stdout(log), contextlib.redirect_stderr(log):
            execute(root, job_id)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", required=True)
    parser.add_argument("--job")
    parser.add_argument("--standby", action="store_true")
    args = parser.parse_args(argv)
    if args.standby:
        if args.job:
            parser.error("--standby cannot be combined with --job")
        run_standby(args.root)
        return
    if not args.job:
        parser.error("either --job or --standby is required")
    execute(args.root, args.job)


if __name__ == "__main__":
    main()
