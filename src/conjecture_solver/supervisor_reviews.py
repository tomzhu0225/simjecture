"""Independent judge invocation and durable review queue helpers for AgentSupervisor."""

from __future__ import annotations

import hashlib
import json
import time
import uuid
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .supervisor_io import (
    atomic_json,
    parse_judge_stream,
    resolve_agent_supervisor_attr,
)
from .supervisor_prompts import build_judge_prompt

if TYPE_CHECKING:
    from .supervisor_io import AgentSupervisorHost


def run_judge_case(
    supervisor: AgentSupervisorHost,
    directory: Path,
    packet: Any,
    schema: dict[str, Any],
    purpose: str,
) -> tuple[dict[str, Any], Path]:
    """Retry malformed judge output in a fresh context; never repair semantics locally."""
    backend = supervisor.review_backend()
    parse_stream = resolve_agent_supervisor_attr("parse_judge_stream", parse_judge_stream)
    error: str | None = None
    for attempt in range(2):
        supervisor.state["review_launch_count"] = (
            int(supervisor.state.get("review_launch_count", 0) or 0) + 1
        )
        supervisor.save()
        judge = directory / (
            f"independent-judge-{purpose}-{supervisor.state['round']}-{attempt}-"
            f"{supervisor.state['review_launch_count']}"
        )
        judge.mkdir()
        prompt = build_judge_prompt(packet, schema, purpose, error=error)
        rc = supervisor.launch(judge, prompt, judge=True)
        if rc != 0:
            raise RuntimeError(f"Judge process did not complete (exit {rc})")
        try:
            task_txt = judge / "task.txt"
            allow_ro = bool(
                backend == "agy" and task_txt.is_file() and task_txt.stat().st_size > 64000
            )
            payload = (
                parse_stream(judge / "response.json", backend, allow_readonly_tools=True)
                if allow_ro
                else parse_stream(judge / "response.json", backend)
            )
            if purpose == "adjudication":
                from .mvp_agent import MVPJudgeVerdict

                MVPJudgeVerdict.model_validate(payload).require_explicit()
            else:
                from .scientific_review import ReviewVerdict

                ReviewVerdict.model_validate(payload)
            return payload, judge / "response.json"
        except Exception as exc:
            # Rejection is recorded; no permissive semantic coercion or approval.
            error = str(exc)[:3000]
            supervisor.event("judge_format_rejected", error=error, attempt=attempt)
            if "used a tool" in error:
                raise
    raise ValueError("Judge response remained invalid after retry: " + str(error))


def process_turn_review(
    supervisor: AgentSupervisorHost, directory: Path, record: dict[str, Any]
) -> None:
    from .campaign_kernel import CampaignKernel
    from .mvp_launch import MVPOutputLock
    from .role_assignments import AssignmentStore
    from .scientific_review import ReviewVerdict, ScientificReviews

    write_json = resolve_agent_supervisor_attr("atomic_json", atomic_json)
    for stage in ("contract", "qualification"):
        request_path = directory / f"{stage}-review-request.json"
        if not request_path.exists():
            continue
        request = json.loads(request_path.read_text())
        if set(request) != {"claim_id"}:
            raise ValueError(f"{stage} review request requires exactly claim_id")
        allowed = {record["spec"]["claim_id"], *record.get("children", [])}
        # Child registration occurs during this turn; refresh durable scope.
        fresh = AssignmentStore(supervisor.root).data["assignments"][
            record["spec"]["assignment_id"]
        ]
        allowed.update(fresh.get("children", []))
        if request["claim_id"] not in allowed:
            raise ValueError("Review request outside assignment")
        with MVPOutputLock(supervisor.root):
            kernel = CampaignKernel.open_existing(root=supervisor.root)
            store = ScientificReviews(kernel.host)
            if stage == "qualification":
                store.require(request["claim_id"], "contract")
            packet = store.packet(request["claim_id"], stage)
            cached = store.decision(packet)
        if cached:
            result = cached
        else:
            payload, transcript = supervisor.judge_case(
                directory, packet, ReviewVerdict.model_json_schema(), stage
            )
            verdict = ReviewVerdict.model_validate(payload)
            with MVPOutputLock(supervisor.root):
                kernel = CampaignKernel.open_existing(root=supervisor.root)
                result = ScientificReviews(kernel.host).record(
                    packet,
                    verdict,
                    reviewer=f"{supervisor.review_backend()}:{supervisor.args.judge_model}",
                    transcript_sha256=hashlib.sha256(transcript.read_bytes()).hexdigest(),
                )
        supervisor.state["next_test"] = json.dumps(result)
        supervisor.event(f"{stage}_review", result=result)
        write_json(directory / f"{stage}-review-result.json", result)

    request_path = directory / "review-request.json"
    if not request_path.exists():
        return
    request = json.loads(request_path.read_text())
    if set(request) != {"claim_id", "contract_version", "case_for_sufficiency"}:
        raise ValueError("Malformed review request")
    fresh = AssignmentStore(supervisor.root).data["assignments"][record["spec"]["assignment_id"]]
    if request["claim_id"] not in {record["spec"]["claim_id"], *fresh.get("children", [])}:
        raise ValueError("Review request is outside assignment")
    operation = f"review-{supervisor.state['run_id']}-{supervisor.state['round']}"
    frozen = supervisor.call("prepare_adjudication", dict(operation_id=operation, **request))
    if frozen.get("already_recorded"):
        return
    from .mvp_agent import MVPJudgeVerdict

    payload, _ = supervisor.judge_case(
        directory, frozen["packet"], MVPJudgeVerdict.model_json_schema(), "adjudication"
    )
    verdict = MVPJudgeVerdict.model_validate(payload)
    result = supervisor.call(
        "record_adjudication",
        dict(
            operation_id=operation,
            **request,
            case_sha256=frozen["case_sha256"],
            verdict=verdict.model_dump(mode="json"),
            model=supervisor.args.judge_model,
            route=f"{supervisor.review_backend()}-isolated-tool-free",
            judge_run_id=f"judge-{supervisor.state['round']}",
            usage={},
        ),
    )
    supervisor.state["next_test"] = result.get("next_test")
    supervisor.event("adjudication", result=result)


def enqueue_turn_reviews(
    supervisor: AgentSupervisorHost, research: Path, record: dict[str, Any]
) -> None:
    """Move worker requests into a durable host queue before any pause/timeout."""
    write_json = resolve_agent_supervisor_attr("atomic_json", atomic_json)
    queue = supervisor.directory / "review-queue"
    queue.mkdir(exist_ok=True)
    for name in (
        "contract-review-request.json",
        "qualification-review-request.json",
        "review-request.json",
    ):
        request = research / name
        if not request.exists():
            continue
        entry = queue / uuid.uuid4().hex
        entry.mkdir()
        write_json(
            entry / "request-owner.json",
            {
                "assignment_id": record["spec"]["assignment_id"],
                "name": name,
                "round": supervisor.state["round"],
                "submitted_at": time.time(),
            },
        )
        request.rename(entry / name)
        supervisor.event("review_enqueued", entry=str(entry), request=name)


def drain_pending_reviews(supervisor: AgentSupervisorHost) -> None:
    """A persisted request survives provider failure and supervisor restart."""
    write_json = resolve_agent_supervisor_attr("atomic_json", atomic_json)
    queue = supervisor.directory / "review-queue"
    if not queue.exists():
        return
    for entry in sorted(queue.iterdir()):
        if supervisor.boundary():
            return
        owner_path = entry / "request-owner.json"
        if not owner_path.exists() or (entry / "resolution.json").exists():
            continue
        owner = json.loads(owner_path.read_text())
        if not (entry / owner["name"]).exists():
            continue  # interrupted enqueue before atomic rename; original remains in research
        from .role_assignments import AssignmentStore

        record = AssignmentStore(supervisor.root).data["assignments"][owner["assignment_id"]]
        try:
            supervisor.review(entry, record)
        except Exception as error:
            supervisor.state["next_test"] = f"Review needs attention: {error}"
            supervisor.event("review_rejected", entry=str(entry), error=str(error))
            if supervisor.boundary():
                supervisor.save()
                return  # keep queued request for resume
            write_json(
                entry / "resolution.json", {"status": "needs_revision", "error": str(error)}
            )
        else:
            write_json(entry / "resolution.json", {"status": "reviewed"})
        supervisor.save()
