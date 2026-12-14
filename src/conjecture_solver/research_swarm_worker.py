"""Swarm worker execution loop, steering turns, and deliverable validation."""

from __future__ import annotations

import argparse
import os
import shutil
import signal
from contextlib import suppress
from pathlib import Path
from typing import Any

from .autonomous_flags import unhobble_core_safe_enabled
from .provider_retry import (
    ProviderFailure,
    jittered_retry_delay,
    provider_cooldown_remaining,
    record_provider_cooldown,
)
from .research_helper_models import HelperResult, output_path, relative_path
from .research_helper_runtime import file_sha as sha
from .research_helper_runtime import regular_file, supervisor_alive
from .research_storage import dispatch_put as put
from .research_swarm_common import (
    MAX_STEERING_ROUNDS,
    RESERVED_WORKER_OUTPUTS,
    _make_writable,
    _merge_usage,
    _owned_alive,
    _read_json_safe,
    _stop_native,
    _swarm_facade,
    _swarm_time,
)
from .research_swarm_staging import _build_worker_prompt
from .swarm_core import append_board, read_board


def finish_swarm_worker(
    service: Any,
    member_id: str,
    returncode: int,
    *,
    timed_out: bool = False,
    usage: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Validate explicit completion, freeze deliverables (0o444), and publish terminal state."""
    clock = _swarm_time()
    with service.lock():
        record = service._read("swarm_workers", member_id)
        work = service.root / record["workspace"]
        swarm_id = record["swarm_id"]
        now = float(clock.time())
        record.update(
            returncode=returncode,
            finished_at=now,
            updated_at=now,
            usage=_merge_usage(record.get("usage"), usage or {}),
        )
        try:
            if record.get("cancel_requested"):
                record["status"] = "cancelled"
                record["error"] = record.get("cancellation_reason") or "Swarm worker cancelled"
            elif timed_out:
                record["status"] = "timed_out"
                record["error"] = "Swarm worker deadline expired before a validated handoff"
            elif returncode:
                raise ValueError(f"Swarm worker process failed with exit code {returncode}")
            else:
                handoff = work / "HELPER_RESULT.json"
                with regular_file(handoff, maximum=65536) as stream:
                    result = HelperResult.model_validate_json(stream.read(65537))
                if (
                    record.get("context_sha256")
                    and sha(work / "CONTEXT.json") != record["context_sha256"]
                ):
                    raise ValueError("Swarm worker changed its frozen CONTEXT.json")
                for name, expected in record.get("input_hashes", {}).items():
                    if sha(work / "inputs" / relative_path(name)) != expected:
                        raise ValueError(f"Swarm worker changed frozen study input: {name}")
                for name, expected in record.get("upstream_input_hashes", {}).items():
                    if sha(work / "inputs" / relative_path(name)) != expected:
                        raise ValueError(f"Swarm worker changed frozen upstream input: {name}")
                cleaned_artifacts: list[str] = []
                saw_handoff_file = False
                for name in result.artifacts:
                    rel_path = relative_path(name)
                    if rel_path.as_posix() == "HELPER_RESULT.json":
                        saw_handoff_file = True
                        continue
                    cleaned_artifacts.append(output_path(name).as_posix())
                cleaned_artifacts = list(dict.fromkeys(cleaned_artifacts))
                if saw_handoff_file and not cleaned_artifacts:
                    raise ValueError(
                        "HELPER_RESULT.json is the handoff file, not a deliverable; "
                        "list real deliverable files in artifacts."
                    )
                declared_outputs = [relative_path(o).as_posix() for o in record["outputs"]]
                real_declared_outputs = [o for o in declared_outputs if o != "HELPER_RESULT.json"]
                required_outputs = (
                    real_declared_outputs if real_declared_outputs else declared_outputs
                )
                if result.status == "completed" and (
                    not cleaned_artifacts or not set(required_outputs) <= set(cleaned_artifacts)
                ):
                    raise ValueError("Completed swarm worker omitted required deliverables")
                if result.status == "blocked" and not result.unresolved:
                    raise ValueError("Blocked swarm handoff must explain what remains unresolved")
                artifacts: dict[str, dict[str, Any]] = {}
                for rel in cleaned_artifacts:
                    if rel in RESERVED_WORKER_OUTPUTS:
                        raise ValueError(f"Reserved worker file cannot be a deliverable: {rel}")
                    source = work / relative_path(rel)
                    if source.is_symlink() or not source.resolve().is_relative_to(work.resolve()):
                        raise ValueError(f"Swarm deliverable escapes its private workspace: {rel}")
                    if not source.is_file():
                        raise ValueError(
                            f"Swarm deliverable is missing or not a regular file: {rel}"
                        )
                    artifacts[rel] = {"bytes": source.stat().st_size}
                if (
                    sum(a["bytes"] for a in artifacts.values())
                    > service.storage_limits()["max_experiment_bytes"]
                ):
                    raise ValueError("Swarm deliverables exceed the experiment storage allowance")
                deliverables: list[dict[str, Any]] = []
                for rel, info in artifacts.items():
                    source = work / relative_path(rel)
                    digest = sha(source)
                    target = (
                        service.root / "swarm_results" / swarm_id / member_id / relative_path(rel)
                    )
                    target.parent.mkdir(parents=True, exist_ok=True)
                    if target.exists():
                        _make_writable(target)
                    with regular_file(source) as reader, target.open("wb") as writer:
                        shutil.copyfileobj(reader, writer)
                        writer.flush()
                        os.fsync(writer.fileno())
                    if sha(target) != digest:
                        raise ValueError(f"Swarm deliverable changed during handoff: {rel}")
                    target.chmod(0o444)
                    rel_result_path = f"swarm_results/{swarm_id}/{member_id}/{rel}"
                    info["sha256"] = digest
                    info["path"] = rel_result_path
                    deliverables.append(
                        {
                            "name": rel,
                            "path": rel_result_path,
                            "bytes": info["bytes"],
                            "sha256": digest,
                        }
                    )
                record.update(
                    status="succeeded" if result.status == "completed" else "blocked",
                    summary=result.summary,
                    result=dict(result.model_dump(), artifacts=artifacts),
                    deliverables=deliverables,
                    error=None,
                )
        except (OSError, ValueError) as error:
            record.update(status="failed", error=str(error))
        put(service.root / "swarm_workers" / f"{member_id}.json", record)
        final_status = record["status"]
        summary_text = record.get("summary") or record.get("error") or final_status
        attachments = [d["path"] for d in record.get("deliverables", [])]
        worker_name = record["name"]
        worker_role = record.get("role", "worker")
    with suppress(OSError, ValueError):
        append_board(
            service._swarm_dir(swarm_id),
            sender=worker_name,
            sender_role=worker_role,
            recipient="all",
            kind="handoff" if final_status == "succeeded" else "alert",
            content=(
                f"Worker @{worker_name} finished with status={final_status}: "
                f"{str(summary_text)[:1200]}"
            ),
            attachments=attachments,
        )
    service.reconcile_swarms()
    return service._read("swarm_workers", member_id)


def _sleep_bounded(until: float, boundary_fn: Any) -> None:
    clock = _swarm_time()
    while float(clock.time()) < until and not boundary_fn():
        clock.sleep(min(0.2, max(0.0, until - float(clock.time()))))


def _make_swarm_runner(
    *,
    service: Any,
    member_id: str,
    record: dict[str, Any],
    swarm_dir: Path,
    worker_dir: Path,
    supervisor_dir: Path,
    options: dict[str, Any],
) -> Any:
    from .agent_supervisor import AgentSupervisor
    from .web.steering import has_pending_steering

    opts = dict(options)
    parent_control = opts.pop("parent_control", None)
    supervisor_record = opts.pop(
        "supervisor_record", str(service.root / "operator_input" / "supervisor.json")
    )
    supervisor_identity = opts.pop("supervisor_identity", None)
    opts.pop("supervisor_boot_id", None)
    opts.pop("supervisor_run_id", None)
    opts.pop("supervisor_process_identity", None)
    sup_record_path = Path(supervisor_record) if supervisor_record else None
    worker_receipt_path = service.root / "swarm_workers" / f"{member_id}.json"

    args = argparse.Namespace(
        **opts,
        campaign=service.root,
        state_dir=supervisor_dir,
        stable_add_dir=str(supervisor_dir.resolve()),
        workflow="frontier",
        interactive_activity=True,
        wall_seconds=record["timeout_seconds"],
        turn_seconds=record["timeout_seconds"],
    )

    class SwarmWorkerRunner(AgentSupervisor):
        record_review_identity: bool

        def boundary(self) -> str | None:
            if parent_control and Path(parent_control).is_file():
                control = _read_json_safe(Path(parent_control))
                if control.get("command") in {"pause", "cancel"}:
                    self.cancelled = True
            if (
                isinstance(supervisor_identity, dict)
                and supervisor_identity.get("pid")
                and supervisor_identity.get("starttime") not in {None, "unavailable"}
            ):
                if not _owned_alive(supervisor_identity):
                    self.cancelled = True
            elif not supervisor_alive(sup_record_path):
                self.cancelled = True
            swarm_control = _read_json_safe(swarm_dir / "control.json")
            if swarm_control.get("command") == "cancel":
                self.cancelled = True
            current = _read_json_safe(worker_receipt_path)
            if current.get("cancel_requested"):
                self.cancelled = True
            return super().boundary()

        def steering_requested(self) -> bool:
            return has_pending_steering(worker_dir)

    runner = SwarmWorkerRunner(args)
    runner.state["deadline"] = record["deadline"]
    runner.record_review_identity = True
    return runner


def execute_swarm_worker(root: Path, member_id: str) -> None:
    """Execute one queued autonomous swarm worker with multi-turn steering and retry."""
    from .research_service import ResearchService
    from .web.steering import consume_pending_steering, format_steering_injection

    clock = _swarm_time()
    service = ResearchService(root)
    with service.lock():
        record = service._read("swarm_workers", member_id)
        if record["status"] != "queued" or record.get("cancel_requested"):
            return
        identity = record.get("process_identity")
        if not identity or identity["pid"] != os.getpid() or not _owned_alive(identity):
            return
        now = float(clock.time())
        record.update(status="running", started_at=now, updated_at=now)
        put(service.root / "swarm_workers" / f"{member_id}.json", record)

    swarm_dir = service.root / "swarms" / record["swarm_id"]
    swarm = _read_json_safe(swarm_dir / "swarm.json")
    worker_dir = service.root / record["worker_dir"]
    workspace = service.root / record["workspace"]
    supervisor_dir = worker_dir / "supervisor"
    supervisor_dir.mkdir(parents=True, exist_ok=True)
    research_link = supervisor_dir / "research"
    if not research_link.exists() and not research_link.is_symlink():
        research_link.symlink_to(workspace.resolve(), target_is_directory=True)

    options = _read_json_safe(worker_dir / "launch.json")
    runner = _make_swarm_runner(
        service=service,
        member_id=member_id,
        record=record,
        swarm_dir=swarm_dir,
        worker_dir=worker_dir,
        supervisor_dir=supervisor_dir,
        options=options,
    )
    signal.signal(signal.SIGTERM, lambda *_: setattr(runner, "cancelled", True))

    initial_board = read_board(swarm_dir, limit=20)
    last_board_seq = max((int(m.get("seq", 0)) for m in initial_board), default=0)
    current_prompt = _build_worker_prompt(
        swarm, record, workspace, initial_board, manifest=service.manifest
    )

    turn_index = 0
    steering_rounds = 0
    provider_attempts = 0
    returncode = 1
    timed_out = False
    deadline = float(record["deadline"])

    try:
        while True:
            cooldown = provider_cooldown_remaining(service.root)
            if cooldown["fatal"]:
                returncode = 1
                break
            if cooldown["remaining_seconds"] > 0:
                _sleep_bounded(min(deadline, cooldown["retry_after"]), runner.boundary)
            reason = runner.boundary()
            if reason:
                if reason == "budget_exhausted":
                    timed_out = True
                    returncode = 124
                break
            turn_index += 1
            turn_dir = supervisor_dir / f"turn-{turn_index:05d}"
            turn_dir.mkdir(parents=True, exist_ok=True)
            try:
                returncode = runner.launch(turn_dir, current_prompt)
                provider_attempts = 0
            except ProviderFailure as error:
                provider_attempts += 1
                returncode = error.returncode if error.returncode is not None else 1
                if not error.retryable:
                    record_provider_cooldown(
                        service.root,
                        delay_seconds=0.0,
                        category=error.category,
                        source=f"swarm:{member_id}",
                    )
                    break
                delay = jittered_retry_delay(provider_attempts, retry_after=error.retry_after)
                if error.rate_limited or error.category == "rate_limit":
                    record_provider_cooldown(
                        service.root,
                        delay_seconds=delay,
                        category="rate_limit",
                        source=f"swarm:{member_id}",
                    )
                if provider_attempts >= 3 or runner.boundary() or float(clock.time()) >= deadline:
                    break
                shared = provider_cooldown_remaining(service.root)
                wait_until = min(deadline, max(float(clock.time()) + delay, shared["retry_after"]))
                _sleep_bounded(wait_until, runner.boundary)
                continue

            reason = runner.boundary()
            if reason:
                if reason == "budget_exhausted":
                    timed_out = True
                break
            steers = consume_pending_steering(worker_dir)
            if steers and steering_rounds < MAX_STEERING_ROUNDS and float(clock.time()) < deadline:
                steering_rounds += 1
                newer = read_board(swarm_dir, since_seq=last_board_seq, limit=16)
                if newer:
                    last_board_seq = max(last_board_seq, max(int(m.get("seq", 0)) for m in newer))
                board_tail = ""
                if newer:
                    lines = [
                        f"#{m.get('seq', '?')} "
                        f"[{m.get('sender', '?')} -> @{m.get('recipient', 'all')}]: "
                        f"{str(m.get('content', ''))[:400]}"
                        for m in newer
                    ]
                    board_tail = "\n\nNew swarm board messages:\n" + "\n".join(lines)
                time_clause = (
                    ""
                    if unhobble_core_safe_enabled(service.manifest)
                    else f" Time remaining: {max(0.0, deadline - float(clock.time())):.0f} seconds."
                )
                current_prompt = (
                    format_steering_injection(steers)
                    + board_tail
                    + "\n\nContinue working in your workspace, update deliverables as needed, "
                    "and write valid HELPER_RESULT.json before exiting."
                    + time_clause
                )
                continue
            break
    finally:
        _stop_native(worker_dir)
        if runner.cancelled:
            with service.lock():
                current = service._read("swarm_workers", member_id)
                current["cancel_requested"] = True
                put(service.root / "swarm_workers" / f"{member_id}.json", current)
        mod = _swarm_facade()
        finish_fn = (
            getattr(mod, "finish_swarm_worker", finish_swarm_worker)
            if mod is not None
            else finish_swarm_worker
        )
        finish_fn(
            service,
            member_id,
            returncode,
            timed_out=timed_out or returncode == 124 or float(clock.time()) >= deadline,
            usage={k: v for k, v in runner.state.items() if k.startswith("usage_")},
        )


def main() -> None:
    parser = argparse.ArgumentParser(description="Execute one queued autonomous swarm worker.")
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--execute", required=True)
    arguments = parser.parse_args()
    execute_swarm_worker(arguments.root, arguments.execute)
