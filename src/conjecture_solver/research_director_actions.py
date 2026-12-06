"""Director verdict validation, action execution, swarm notices, and crash recovery."""

from __future__ import annotations

import json
import os
import signal
import time
from contextlib import suppress
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

from .agent_supervisor import parse_judge_stream
from .research_director_models import DirectorVerdict
from .research_limits import (
    _validate_swarm_policy_limits,
    configure_limits,
    operating_limits,
)
from .research_storage import dispatch_put, fingerprint

if TYPE_CHECKING:
    from .research_director_models import DirectorHostProtocol
    from .research_protocols import ResearchServiceHost


def collect_director_usage_state(host: DirectorHostProtocol, pending: dict[str, Any]) -> None:
    if pending.get("usage_collected"):
        return
    pending["usage_collected"] = True
    state = pending["runner"].state
    for name in ("usage_by_thread", "usage_roles_by_thread", "usage_unreported_threads"):
        entries = state.get(name, {})
        host.state.setdefault(name, {}).update(
            {pending["directory"].name if k == "." else k: v for k, v in entries.items()}
        )
    for name in (
        "usage_incomplete_turns",
        "usage_unidentified_calls",
        "failed_provider_turn_seconds",
    ):
        host.state[name] = host.state.get(name, 0) + state.get(name, 0)
    host.state["usage_updated_at"] = time.time()
    host.save()


def recover_background_director_run(host: DirectorHostProtocol) -> None:
    """Called only after acquiring the campaign lock; never signal an unverified PID."""
    from .mvp_launch import ProcessIdentity, process_identity_matches
    from .provider_usage import request_accounting

    previous = host.state.pop("background_review", None)
    if not previous:
        return
    directory = Path(previous["directory"]).resolve()
    if directory.parent != host.directory or not directory.name.startswith("director-"):
        raise ValueError("Saved background review belongs to a different controller")
    identity_file = directory / "child_identity.json"
    if identity_file.is_file():
        identity = ProcessIdentity.model_validate_json(identity_file.read_text())
        if identity.run_directory != str(directory):
            raise ValueError("Background process identity belongs to a different review")
        with suppress(ProcessLookupError):
            if process_identity_matches(identity) and os.getpgid(identity.pid) == identity.pid:
                os.killpg(identity.pid, signal.SIGTERM)
                until = time.monotonic() + 5
                while process_identity_matches(identity) and time.monotonic() < until:
                    time.sleep(0.05)
                if process_identity_matches(identity):
                    os.killpg(identity.pid, signal.SIGKILL)
    # A dead controller could not run its transport's usage-finalization block.
    recovered: dict[str, Any] = dict(usage_by_thread={}, usage_roles_by_thread={})
    trace = directory / "response.json"
    usage = request_accounting(trace)
    key = directory.name
    if usage is None:
        for line in trace.read_text().splitlines() if trace.exists() else []:
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if event.get("type") == "thread.started":
                key = event.get("thread_id") or key
            if event.get("type") == "turn.completed":
                usage = event.get("usage")
    if usage:
        recovered["usage_by_thread"][key] = usage
        recovered["usage_roles_by_thread"][key] = "director"
    else:
        recovered["usage_unreported_threads"] = {key: "director"}
        recovered["usage_incomplete_turns"] = 1
    host.collect_director_usage(
        dict(runner=SimpleNamespace(state=recovered), directory=directory)
    )
    host.event("director_recovered", directory=str(directory), decision="Reassess fresh state")
    host.save()


def post_director_swarm_notice(
    service: ResearchServiceHost,
    packet: dict[str, Any],
    message: str,
    *,
    worker_ids: list[str] | None = None,
) -> None:
    if not hasattr(service, "swarm_post"):
        return
    swarm_data = packet.get("swarm") or {}
    targets: list[str] = []
    if worker_ids:
        worker_set = set(worker_ids)
        for worker in swarm_data.get("active_workers", []):
            if worker.get("id") in worker_set and worker.get("swarm_id"):
                targets.append(worker["swarm_id"])
        for swarm in swarm_data.get("swarms", []):
            members = swarm.get("members", [])
            if any(m.get("id") in worker_set for m in members) and swarm.get("id"):
                targets.append(swarm["id"])
    else:
        for swarm in swarm_data.get("swarms", []):
            counts = swarm.get("counts") or {}
            if swarm.get("id") and (
                counts.get("active", 0) > 0
                or swarm.get("status") in {"running", "queued", "waiting_deps"}
            ):
                targets.append(swarm["id"])
        if not targets:
            for worker in swarm_data.get("active_workers", []):
                if worker.get("swarm_id"):
                    targets.append(worker["swarm_id"])
    for swarm_id in dict.fromkeys(targets):
        try:
            service.swarm_post(
                swarm_id,
                message,
                recipient="all",
                kind="alert",
                steer_live=False,
                sender="director",
                sender_role="coordinator",
            )
        except (OSError, ValueError, KeyError, AttributeError):
            continue


def _validate_director_verdict(
    host: DirectorHostProtocol,
    d: Path,
    packet: dict[str, Any],
    rc: int,
) -> tuple[DirectorVerdict, dict[str, Any], bool]:
    if rc:
        raise ValueError(f"Director exited with {rc}")
    validated = DirectorVerdict.model_validate(
        parse_judge_stream(
            d / "response.json", host.review_backend(), allow_readonly_tools=True
        )
    )
    verdict = validated.model_dump()
    host.service.validate_help_plan(validated.helper_tasks, validated.help_replies)
    pending_help = {
        r["id"]
        for r in packet.get("help_requests", {}).get("requests", [])
        if r["status"] == "queued"
    }
    addressed = {r.request for r in [*validated.helper_tasks, *validated.help_replies]}
    if pending_help - addressed:
        raise ValueError("Address each queued help request with helper_tasks or help_replies")
    # Compare before applying this decision's own report/cancellation actions.
    # Those host actions must not be mistaken for concurrent worker progress.
    records_changed = (verdict["park_worker"] or verdict["decision"] == "finish") and any(
        {r["id"]: r.get("status") for r in host.service._all(kind)} != index
        for kind, index in packet["record_index"].items()
    )
    if validated.operating_limits is not None:
        limit_updates = validated.operating_limits.model_dump(exclude_unset=True)
        if limit_updates:
            verdict["operating_limits"] = limit_updates
            _validate_swarm_policy_limits(
                host.service.manifest,
                operating_limits(host.root) | limit_updates,
            )
        else:
            verdict["operating_limits"] = None
    known = {r["id"] for r in packet["active_experiments"]}
    if any(i not in known for i in verdict["stop_experiments"]):
        raise ValueError("Director stop list must contain this packet's active experiment IDs")
    known_swarm_workers = {
        w["id"] for w in (packet.get("swarm") or {}).get("active_workers", [])
    }
    if any(i not in known_swarm_workers for i in verdict["stop_swarm_workers"]):
        raise ValueError(
            "Director swarm stop list must contain this packet's active swarm worker IDs"
        )
    if verdict["decision"] == "finish" and (
        records_changed or getattr(host, "_worker_turn_active", False)
    ):
        raise ValueError("Finish at an idle handoff with unchanged worker records")
    return validated, verdict, records_changed


def _apply_precommit_actions(
    host: DirectorHostProtocol,
    identifier: str,
    record_path: Path,
    record: dict[str, Any],
    packet: dict[str, Any],
    validated: DirectorVerdict,
    verdict: dict[str, Any],
) -> None:
    if verdict["decision"] == "finish":
        record["closeout_action"] = host.service.close_campaign(
            verdict["closeout_report"],
            reason=verdict["rationale"],
            director_decision=identifier,
        )
        dispatch_put(record_path, record)
    if verdict["operating_limits"] is not None:
        limits_action = configure_limits(
            host.root,
            verdict["operating_limits"],
            actor=identifier,
            reason=verdict["rationale"][:2400],
        )
        record["operating_limits_action"] = limits_action
        dispatch_put(record_path, record)
        limits_map = limits_action.get("limits")
        if (
            limits_action.get("changed")
            and "swarm_workers" in verdict["operating_limits"]
            and isinstance(limits_map, dict)
        ):
            cap = limits_map["swarm_workers"]
            cap_label = "uncapped" if cap is None else "0 (paused)" if cap == 0 else str(cap)
            host._post_director_swarm_notice(
                packet,
                f"Director {identifier} updated swarm_workers={cap_label}: "
                f"{verdict['rationale'][:300]}",
            )
    if verdict["time_request"]:
        record["time_request_action"] = host.service.request_time(
            **verdict["time_request"],
            requested_by="director",
            key="director-"
            + str(packet["budget"]["revision"])
            + "-"
            + fingerprint(verdict["time_request"])[:40],
        )
        dispatch_put(record_path, record)
    if validated.helper_tasks or validated.help_replies:
        record["helper_assignments"] = host.service.assign_helpers(
            validated.helper_tasks,
            validated.help_replies,
            director=identifier,
            worker_activity=packet.get("worker_activity"),
        )
        dispatch_put(record_path, record)
    if verdict["report_assessment"]:
        try:
            request = host.service.assess_report(
                verdict["report_assessment"], reason=verdict["rationale"][:2400]
            )
            record["report_assessment_action"] = dict(status="queued", request=request)
        except (OSError, ValueError) as error:
            record["report_assessment_action"] = dict(status="rejected", error=str(error)[:500])
            host.state["director_wake_worker"] = True
        dispatch_put(record_path, record)
    if verdict["storage_increase"]:
        try:
            adjustment = host.service.increase_storage(
                verdict["storage_increase"], director_decision=identifier
            )
            record["storage_action"] = dict(status="granted", adjustment=adjustment)
        except (OSError, ValueError) as error:
            record["storage_action"] = dict(status="rejected", error=str(error)[:500])
        dispatch_put(record_path, record)
    if verdict["registration_tuning"]:
        try:
            adjustment = host.service.tune_registration(
                verdict["registration_tuning"], director_decision=identifier
            )
            record["registration_action"] = dict(status="granted", adjustment=adjustment)
        except (OSError, ValueError) as error:
            record["registration_action"] = dict(status="rejected", error=str(error)[:500])
        dispatch_put(record_path, record)


def _apply_control_stops(
    host: DirectorHostProtocol,
    identifier: str,
    record_path: Path,
    record: dict[str, Any],
    packet: dict[str, Any],
    verdict: dict[str, Any],
) -> None:
    for action in record["control_actions"]:
        try:
            stopped = host.service.cancel(
                action["experiment"], reason=f"{identifier}: {verdict['rationale']}"[:2400]
            )
            action.update(
                status=stopped["status"],
                cancellation_confirmed=stopped.get("cancellation_confirmed", False),
            )
        except (OSError, RuntimeError, ValueError, KeyError) as error:
            action.update(status="stop_failed", error=str(error)[:500])
            host.event(
                "director_control_failed",
                decision=identifier,
                experiment=action["experiment"],
                error=action["error"],
            )
        dispatch_put(record_path, record)
    if verdict["stop_swarm"]:
        action = dict(swarm_id="*", status="stop_pending")
        record["swarm_control_actions"].append(action)
        dispatch_put(record_path, record)
        try:
            stopped = host.service.swarm_stop(
                reason=f"{identifier}: {verdict['rationale']}"[:2400],
                actor=identifier,
            )
            action.update(
                status="stopped",
                stopped_workers=stopped.get("stopped_workers", []),
            )
            host._post_director_swarm_notice(
                packet,
                f"Director {identifier} stopped all active swarm work: "
                f"{verdict['rationale'][:300]}",
            )
        except (OSError, RuntimeError, ValueError, KeyError, AttributeError) as error:
            action.update(status="stop_failed", error=str(error)[:500])
            host.event(
                "director_swarm_control_failed",
                decision=identifier,
                swarm_id="*",
                error=action["error"],
            )
        dispatch_put(record_path, record)
    elif verdict["stop_swarm_workers"]:
        stopped_ids: list[str] = []
        for worker_id in verdict["stop_swarm_workers"]:
            action = dict(worker_id=worker_id, status="stop_pending")
            record["swarm_control_actions"].append(action)
            dispatch_put(record_path, record)
            try:
                stopped = host.service.swarm_stop(
                    worker_id=worker_id,
                    reason=f"{identifier}: {verdict['rationale']}"[:2400],
                    actor=identifier,
                )
                action.update(
                    status="stopped",
                    stopped_workers=stopped.get("stopped_workers", []),
                )
                stopped_ids.append(worker_id)
            except (OSError, RuntimeError, ValueError, KeyError, AttributeError) as error:
                action.update(status="stop_failed", error=str(error)[:500])
                host.event(
                    "director_swarm_control_failed",
                    decision=identifier,
                    worker_id=worker_id,
                    error=action["error"],
                )
            dispatch_put(record_path, record)
        if stopped_ids:
            host._post_director_swarm_notice(
                packet,
                f"Director {identifier} stopped swarm workers {', '.join(stopped_ids)}: "
                f"{verdict['rationale'][:300]}",
                worker_ids=stopped_ids,
            )


def _apply_worker_park(
    host: DirectorHostProtocol,
    d: Path,
    record_path: Path,
    record: dict[str, Any],
    packet: dict[str, Any],
    verdict: dict[str, Any],
    *,
    records_changed: bool,
    wake_worker: bool,
) -> None:
    try:
        if records_changed:
            raise ValueError("Worker records changed during review; reassess before parking")
        if host.service.pending_director_replan() or wake_worker:
            raise ValueError("Resolve the pending replan or granted recovery before parking")
        wait_kwargs: dict[str, Any] = dict(
            experiments=[r["id"] for r in packet["active_experiments"]],
            help_requests=[
                r["id"]
                for r in host.service._all("help_requests")
                if r["status"] in {"queued", "running"}
            ],
            reports=[
                r["id"]
                for r in host.service._all("report_requests")
                if r["status"] in {"queued", "running"}
            ],
            reviews=[
                r["id"] for r in host.service._all("reviews") if r["status"] == "queued"
            ],
            methods=[
                r["id"] for r in host.service._all("methods") if r["status"] == "queued"
            ],
            for_operator=True,
        )
        active_swarm_ids = [
            r["id"]
            for r in host.service._all("swarm_workers")
            if r.get("status") in {"queued", "running", "waiting_deps"}
        ]
        if active_swarm_ids:
            wait_kwargs["swarm_workers"] = active_swarm_ids
        wait = host.service.wait(verdict["next_action"], **wait_kwargs)
        record["worker_wait_action"] = dict(status="parked", wait=wait)
        # Parking is this review's action, not new worker evidence.
        # Compare the next packet with the wait we just installed;
        # otherwise every re-park resets the unchanged-review cadence.
        host.state["director_strategy_signature"] = host.director_strategy_signature(
            packet | {"worker_wait": wait}
        )
    except (OSError, ValueError) as error:
        record["worker_wait_action"] = dict(status="rejected", error=str(error)[:500])
    dispatch_put(record_path, record)
    dispatch_put(d / "verdict.json", record)


def apply_director_verdict(
    host: DirectorHostProtocol,
    d: Path,
    packet: dict[str, Any],
    signature: str,
    rc: int,
) -> bool:
    record_path: Path | None = None
    record_existed = False
    committed = False
    try:
        if host.boundary():
            return False
        if packet.get("budget", {}).get("revision", 0) != len(
            host.service.manifest.get("budget_extensions", [])
        ):
            host.event("director_budget_changed", action="Replan using the new operator budget")
            return False
        validated, verdict, records_changed = _validate_director_verdict(host, d, packet, rc)
        identifier = (
            "director_" + fingerprint(dict(packet=fingerprint(packet), verdict=verdict))[:24]
        )
        folder = host.service.root / "director"
        folder.mkdir(exist_ok=True)
        record: dict[str, Any] = dict(
            id=identifier,
            created_at=time.time(),
            packet_sha256=fingerprint(packet),
            control_actions=[
                dict(experiment=experiment, status="stop_pending", cancellation_confirmed=False)
                for experiment in verdict["stop_experiments"]
            ],
            swarm_control_actions=[],
            authority="Execution strategy",
            **verdict,
        )
        target_path = folder / (identifier + ".json")
        record_path = target_path
        record_existed = target_path.exists()
        dispatch_put(target_path, record)
        _apply_precommit_actions(host, identifier, target_path, record, packet, validated, verdict)
        _apply_control_stops(host, identifier, target_path, record, packet, verdict)
        dispatch_put(d / "verdict.json", record)
        committed = True
        host.state.update(
            last_director_at=time.time(),
            director_feedback=record,
            director_retry_after=0,
            last_director_error=None,
            director_strategy_signature=signature,
            director_seen_records=packet["record_index"],
        )
        if (
            packet.get("attention_request") is not None
            and host.state.get("attention_notice") == packet["attention_request"]
        ):
            host.state.pop("attention_notice", None)
        wake_worker = bool(
            verdict["decision"] == "replan"
            or verdict["wake_worker"]
            or record.get("storage_action", {}).get("status") == "granted"
            or record.get("registration_action", {}).get("status") == "granted"
        )
        if wake_worker:
            host.state["director_wake_worker"] = True
        if verdict["park_worker"]:
            _apply_worker_park(
                host,
                d,
                target_path,
                record,
                packet,
                verdict,
                records_changed=records_changed,
                wake_worker=wake_worker,
            )
        committed = True
        host.event("research_director", decision=identifier, verdict=verdict)
        host.save()
        return wake_worker
    except (ValueError, KeyError, OSError) as error:
        if record_path is not None and not committed and not record_existed:
            with suppress(OSError):
                record_path.unlink(missing_ok=True)
        return host.director_error(error)
