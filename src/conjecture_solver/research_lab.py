"""Worker-facing Lab client and CLI entrypoint for ResearchService."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from .autonomous_flags import lean_autonomous_safe_enabled
from .research_core import ResearchService as _DefaultResearchService


def _research_service_cls() -> type[_DefaultResearchService]:
    mod = sys.modules.get("conjecture_solver.research_service")
    cls = getattr(mod, "ResearchService", None) if mod is not None else None
    return cls if cls is not None else _DefaultResearchService


class Lab:
    """Worker API. Authority to accept reviews stays with the supervisor."""

    def __init__(self, root: str | Path) -> None:
        self._service = _research_service_cls()(root)

    def run(self, source: Any, args: Any = (), **kwargs: Any) -> dict[str, Any]:
        if (
            lean_autonomous_safe_enabled(self._service.manifest)
            and "wait" not in kwargs
            and not kwargs.get("machine")
            and not kwargs.get("resources")
            and not kwargs.get("remote_inputs")
        ):
            timeout = kwargs.get("timeout", 120)
            if (
                isinstance(timeout, (int, float))
                and not isinstance(timeout, bool)
                and 0 < timeout <= 120
            ):
                kwargs = dict(kwargs, wait=True)
        return self._service.run(source, args, **kwargs)

    def analyze(self, source: Any, args: Any = (), **kwargs: Any) -> dict[str, Any]:
        return self._service.analyze(source, args, **kwargs)

    def progress(self, **kwargs: Any) -> Any:
        return self._service.progress(**kwargs)

    def machines(self) -> dict[str, Any]:
        return self._service.machines()

    def fetch_remote(self, **kwargs: Any) -> dict[str, Any]:
        return self._service.fetch_remote(**kwargs)

    def read_instrument(self, capability: str, **kwargs: Any) -> Any:
        return self._service.read_instrument(capability, **kwargs)

    def reproduce_anchor(self, **kwargs: Any) -> Any:
        return self._service.reproduce_anchor(**kwargs)

    def status(self, *, compact: bool = True) -> dict[str, Any]:
        return self._service.status(compact=compact)

    def cancel(self, experiment: Any, *, reason: Any) -> dict[str, Any]:
        return self._service.cancel(experiment, reason=reason)

    def director_status(self) -> list[dict[str, Any]]:
        return self._service.director_status()

    def director_ack(self, decision: Any, **kwargs: Any) -> Any:
        return self._service.director_ack(decision, **kwargs)

    def request_time(self, **kwargs: Any) -> Any:
        return self._service.request_time(**kwargs)

    def request_help(self, question: Any, **kwargs: Any) -> dict[str, Any]:
        return self._service.request_help(question, **kwargs)

    def help_status(self, identifier: Any = None) -> dict[str, Any]:
        return self._service.help_status(identifier)

    def import_helper_artifact(self, task: str, artifact: str, destination: str) -> dict[str, Any]:
        return self._service.import_helper_artifact(task, artifact, destination)

    def swarm_spawn(self, members: Any, **kwargs: Any) -> Any:
        return self._service.swarm_spawn(members, **kwargs)

    def swarm_launch(self, members: Any, **kwargs: Any) -> Any:
        return self._service.swarm_spawn(members, **kwargs)

    def swarm_wait(self, swarm_id: str, **kwargs: Any) -> Any:
        return self._service.swarm_wait(swarm_id, **kwargs)

    def swarm_add(self, swarm_id: str, member: Any = None, **kwargs: Any) -> Any:
        return self._service.swarm_add(swarm_id, member, **kwargs)

    def swarm_status(self, swarm_id: str | None = None, **kwargs: Any) -> Any:
        return self._service.swarm_status(swarm_id, **kwargs)

    def swarm_post(self, swarm_id: str, message: str, **kwargs: Any) -> Any:
        return self._service.swarm_post(swarm_id, message, **kwargs)

    def swarm_read_board(self, swarm_id: str, **kwargs: Any) -> Any:
        return self._service.swarm_read_board(swarm_id, **kwargs)

    def swarm_stop(
        self, *, swarm_id: str | None = None, worker_id: str | None = None, reason: str
    ) -> Any:
        return self._service.swarm_stop(
            swarm_id=swarm_id, worker_id=worker_id, reason=reason, actor="leader"
        )

    def swarm_retry(self, swarm_id: str, worker_id: str, **kwargs: Any) -> Any:
        return self._service.swarm_retry(swarm_id, worker_id, **kwargs)

    def swarm_import(
        self, swarm_id: str, worker_id: str, artifact: str, destination: str, **kwargs: Any
    ) -> Any:
        return self._service.swarm_import(swarm_id, worker_id, artifact, destination, **kwargs)

    def commit(self, statement: str, **kwargs: Any) -> dict[str, Any]:
        return self._service.commit(statement, **kwargs)

    def review(self, experiments: Any, conclusion: str, **kwargs: Any) -> dict[str, Any]:
        return self._service.review(experiments, conclusion, **kwargs)

    def submit(self, summary: str, **kwargs: Any) -> dict[str, Any]:
        return self._service.submit(summary, **kwargs)

    def review_status(self, identifier: str) -> dict[str, Any]:
        return self._service.review_status(identifier)

    def assess_report(self, report: str = "RESULTS.md", **kwargs: Any) -> Any:
        return self._service.assess_report(report, **kwargs)

    def report_assessment_status(self, identifier: Any) -> Any:
        return self._service.report_assessment_status(identifier)

    def wait(self, reason: Any, **kwargs: Any) -> Any:
        return self._service.wait(reason, **kwargs)

    def waiting_status(self) -> Any:
        return self._service.waiting_status()

    def method(self, **kwargs: Any) -> Any:
        return self._service.method(**kwargs)

    def register_capability(self, name: Any, **kwargs: Any) -> Any:
        return self._service.register_capability(name, **kwargs)

    def note(self, statement: Any, **kwargs: Any) -> Any:
        return self._service.note(statement, **kwargs)

    def notes(self, **kwargs: Any) -> Any:
        return self._service.notes(**kwargs)

    def brief(self, **kwargs: Any) -> dict[str, Any]:
        return self._service.brief(**kwargs)

    def compare(self, experiments: Any, metrics: Any) -> Any:
        return self._service.compare(experiments, metrics)


def main() -> None:
    parser = argparse.ArgumentParser(
        description=(
            "Local evidence service for running sandboxed experiments, "
            "recording receipts, and reviews."
        )
    )
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--swarm-id")
    parser.add_argument("--member")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--execute")
    group.add_argument(
        "--call",
        choices=[
            "run",
            "cancel",
            "director_status",
            "director_ack",
            "request_time",
            "request_help",
            "help_status",
            "import_helper_artifact",
            "swarm_spawn",
            "swarm_launch",
            "swarm_wait",
            "swarm_add",
            "swarm_status",
            "swarm_post",
            "swarm_read_board",
            "swarm_stop",
            "swarm_retry",
            "swarm_import",
            "analyze",
            "progress",
            "reproduce_anchor",
            "status",
            "commit",
            "review",
            "submit",
            "review_status",
            "assess_report",
            "report_assessment_status",
            "wait",
            "waiting_status",
            "method",
            "register_capability",
            "note",
            "notes",
            "brief",
            "compare",
            "machines",
            "fetch_remote",
            "read_instrument",
        ],
    )
    group.add_argument("--swarm-call")
    a = parser.parse_args()
    service = _research_service_cls()(a.root)
    if a.execute:
        service.execute(a.execute)
    elif a.swarm_call is not None:
        try:
            arguments = json.load(sys.stdin)
            result = service.dispatch_swarm_call(
                a.swarm_call,
                swarm_id=a.swarm_id,
                member_id=a.member,
                arguments=arguments,
            )
            print(json.dumps(dict(ok=True, result=result)))
        except Exception as error:
            print(json.dumps(dict(ok=False, error=str(error))))
            raise SystemExit(1) from error
    else:
        try:
            arguments = json.load(sys.stdin)
            if not isinstance(arguments, dict) or any(
                not isinstance(k, str) or k.startswith("_") for k in arguments
            ):
                raise ValueError("Call arguments must be a JSON object with public parameter names")
            if a.call == "swarm_stop":
                arguments = dict(arguments, actor="leader")
            result = getattr(service, a.call)(**arguments)
            print(json.dumps(dict(ok=True, result=result)))
        except Exception as error:
            print(json.dumps(dict(ok=False, error=str(error))))
            raise SystemExit(1) from error
