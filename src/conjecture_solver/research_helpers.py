"""Durable help requests and temporary workers with explicit artifact handoffs.

Helpers are cooperative same-account agents, like the main native worker. Their
private workspaces prevent accidental edit collisions; they are not security
sandboxes. A helper handoff never approves science or edits the parent's files.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import signal
import subprocess
import sys
import time
from collections.abc import Sequence
from contextlib import suppress
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .research_helper_executor import execute_helper, finish_helper
from .research_helper_models import (
    ACTIVE,
    HELP_ID,
    HelperAssignment,
    HelperResult,
    HelpReply,
    output_path,
    relative_path,
)
from .research_helper_runtime import file_sha as sha
from .research_helper_runtime import (
    owned_alive,
    recover_usage,
    regular_file,
    stop_native,
    supervisor_alive,
)
from .research_storage import dispatch_put as put
from .research_storage import fingerprint

if TYPE_CHECKING:
    from .research_protocols import ResearchServiceHost as _HelpServiceBase
else:
    _HelpServiceBase = object

__all__ = [
    "ACTIVE",
    "HELP_ID",
    "HelpReply",
    "HelpService",
    "HelperAssignment",
    "HelperResult",
    "execute_helper",
    "finish_helper",
    "output_path",
    "owned_alive",
    "relative_path",
    "stop_native",
    "supervisor_alive",
]


class HelpService(_HelpServiceBase):
    def request_help(
        self,
        question: Any,
        *,
        success_criteria: Any,
        context: Any = "",
        files: Any = (),
        key: Any = None,
        feedback_requirement: Any = None,
    ) -> dict[str, Any]:
        """Queue a director decision with frozen, worker-selected context."""
        from .research_finalization import execution_deadline

        if not self.manifest.get("director_policy", {}).get("enabled"):
            raise ValueError("Help dispatch requires an enabled research director")
        if not isinstance(question, str) or not 8 <= len(question.strip()) <= 8000:
            raise ValueError("Describe the help needed in 8 to 8000 characters")
        if not isinstance(success_criteria, str) or not 8 <= len(success_criteria.strip()) <= 4000:
            raise ValueError("State what a useful completed help task should deliver")
        if not isinstance(context, str) or len(context) > 48000:
            raise ValueError(
                "Context must be text of at most 48000 characters; attach larger files"
            )
        if not isinstance(files, (list, tuple)) or len(files) > 32:
            raise ValueError("Attach at most 32 research-relative context files")
        if feedback_requirement is not None and (
            not isinstance(feedback_requirement, str)
            or feedback_requirement not in {"required", "advisory"}
        ):
            raise ValueError("feedback_requirement must be required, advisory, or omitted")
        if feedback_requirement is None and self.manifest.get("helper_policy", {}).get(
            "require_feedback_requirement", False
        ):
            raise ValueError("Declare feedback_requirement='required' or 'advisory' before help")
        sources = {name: self._source(name) for name in files}
        if (
            sum(path.stat().st_size for path in sources.values())
            > self.storage_limits()["max_experiment_bytes"]
        ):
            raise ValueError("Help context exceeds the experiment storage allowance")
        body: dict[str, Any] = dict(
            question=question.strip(),
            success_criteria=success_criteria.strip(),
            context=context,
            files={name: sha(path) for name, path in sources.items()},
        )
        # Omission retains legacy request hashes and preserves unknown need.
        # An explicit declaration is frozen before dispatch with the question.
        if feedback_requirement is not None:
            body["feedback_requirement"] = feedback_requirement
        identifier = "help_" + fingerprint(key if key is not None else body)[:24]
        path = self.root / "help_requests" / f"{identifier}.json"
        with self.lock():
            if path.exists():
                previous = self._read("help_requests", identifier)
                if previous["request_sha256"] != fingerprint(body):
                    raise ValueError("Help request key already belongs to different context")
                return previous
            if self.campaign_closeout():
                raise ValueError("Investigation finished; use a continuation to request new help")
            if time.time() >= execution_deadline(self.manifest):
                raise ValueError("No compute time remains for help dispatch")
            directory = self.root / "help_context" / identifier
            directory.mkdir(parents=True, exist_ok=True)
            for name, source in sources.items():
                target = directory / "inputs" / relative_path(name)
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(source, target)
                if sha(target) != body["files"][name]:
                    raise ValueError("Context changed while snapshotting; submit a fresh request")
            put(
                directory / "CONTEXT.json",
                dict(
                    **body,
                    hypothesis=self.manifest["hypothesis"],
                    operator_protocol=self.manifest.get("operator_protocol"),
                    recent_notes=sorted(self._all("notebook"), key=lambda r: r["created_at"])[-12:],
                    evidence_records=[
                        {k: row.get(k) for k in ("id", "status", "purpose")}
                        for row in sorted(self._all("experiments"), key=lambda r: r["created_at"])[
                            -32:
                        ]
                    ],
                    authority="Worker context",
                ),
            )
            record: dict[str, Any] = dict(
                id=identifier,
                status="queued",
                created_at=time.time(),
                request_sha256=fingerprint(body),
                **body,
                tasks=[],
                context_file=str((directory / "CONTEXT.json").relative_to(self.root)),
                context_sha256=sha(directory / "CONTEXT.json"),
            )
            path.parent.mkdir(exist_ok=True)
            put(path, record)
        return record

    def help_status(self, identifier: Any = None) -> dict[str, Any]:
        self.reconcile_helpers()
        if identifier:
            request = self._read("help_requests", identifier)
            return dict(request, helpers=[self._read("helper_tasks", i) for i in request["tasks"]])
        return dict(requests=self._all("help_requests"), tasks=self._all("helper_tasks"))

    def pending_help(self) -> list[dict[str, Any]]:
        return [r for r in self._all("help_requests") if r["status"] == "queued"]

    def validate_help_plan(
        self, tasks: Sequence[HelperAssignment], replies: Sequence[HelpReply]
    ) -> None:
        for task in tasks:
            self._read("help_requests", task.request)
            if len({str(output_path(name)) for name in task.outputs}) != len(task.outputs):
                raise ValueError("Helper outputs must be distinct")
            for output in task.outputs:
                output_path(output)
        for reply in replies:
            self._read("help_requests", reply.request)

    def assign_helpers(
        self,
        tasks: Sequence[HelperAssignment],
        replies: Sequence[HelpReply],
        *,
        director: Any,
        worker_activity: Any = None,
    ) -> list[str]:
        """Persist assignments before dispatching their temporary agents."""
        from .research_finalization import execution_deadline

        self.validate_help_plan(tasks, replies)
        assigned: list[str] = []
        with self.lock():
            for task in tasks:
                request = self._read("help_requests", task.request)
                source = self.root / "help_context" / request["id"]
                if sha(source / "CONTEXT.json") != request["context_sha256"]:
                    raise ValueError("Frozen help context changed")
                for name, expected in request["files"].items():
                    if sha(source / "inputs" / name) != expected:
                        raise ValueError("Frozen help input changed")
            for task in tasks:
                request = self._read("help_requests", task.request)
                spec = task.model_dump(mode="json")
                identifier = (
                    "helper_" + fingerprint(dict(spec=spec, context=request["request_sha256"]))[:24]
                )
                path = self.root / "helper_tasks" / f"{identifier}.json"
                if path.exists():
                    # Repair a crash between task persistence and request linkage.
                    if request["status"] in ACTIVE:
                        request.update(
                            status="running",
                            tasks=list(dict.fromkeys(request["tasks"] + [identifier])),
                        )
                        put(self.root / "help_requests" / f"{request['id']}.json", request)
                    assigned.append(identifier)
                    continue
                if request["status"] not in ACTIVE:
                    raise ValueError("Help request is already resolved; submit a new request")
                if execution_deadline(self.manifest) <= time.time():
                    raise ValueError("No compute time remains for a helper")
                source = self.root / "help_context" / request["id"]
                work = self.root / "helpers" / identifier / "research"
                work.mkdir(parents=True, exist_ok=True)
                frozen = json.loads((source / "CONTEXT.json").read_text())
                frozen["recent_public_worker_activity"] = worker_activity or {}
                put(work / "CONTEXT.json", frozen)
                for name, expected in request["files"].items():
                    original = source / "inputs" / name
                    if sha(original) != expected:
                        raise ValueError("Frozen help input changed")
                    target = work / "inputs" / name
                    target.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(original, target)
                    if sha(target) != expected:
                        raise ValueError("Frozen help input changed during assignment")
                    target.chmod(0o444)
                path.parent.mkdir(exist_ok=True)
                put(
                    path,
                    dict(
                        id=identifier,
                        status="queued",
                        created_at=time.time(),
                        director=director,
                        **spec,
                        input_hashes=request["files"],
                        context_sha256=sha(work / "CONTEXT.json"),
                        workspace=str(work.relative_to(self.root)),
                        scientific_status="unreviewed",
                    ),
                )
                request.update(
                    status="running", tasks=list(dict.fromkeys(request["tasks"] + [identifier]))
                )
                put(self.root / "help_requests" / f"{request['id']}.json", request)
                assigned.append(identifier)
            for reply in replies:
                request = self._read("help_requests", reply.request)
                request.update(advice=reply.advice, director=director)
                if not request["tasks"]:
                    request.update(status="resolved", resolved_at=time.time())
                put(self.root / "help_requests" / f"{request['id']}.json", request)
        return assigned

    def reconcile_helpers(self) -> None:
        if not (self.root / "help_requests").is_dir():
            return
        with self.lock():
            tasks = self._all("helper_tasks")
            for record in tasks:
                if record["status"] not in ACTIVE:
                    continue
                identity = record.get("process_identity")
                lost = (identity and not owned_alive(identity)) or (
                    record["status"] == "running" and not identity
                )
                expired = (
                    not lost
                    and record.get("deadline") is not None
                    and time.time() >= record["deadline"]
                )
                if lost or expired:
                    directory = self.root / "helpers" / record["id"]
                    if expired and identity and owned_alive(identity):
                        # A live controller may be stopped or hung and unable to
                        # run its own watchdog. Stop it before reaping its native
                        # session so it cannot launch more work after expiry.
                        with suppress(ProcessLookupError):
                            os.kill(identity["pid"], signal.SIGKILL)
                    stop_native(directory)
                    record.update(
                        status="cancelled"
                        if record.get("cancel_requested")
                        else "timed_out"
                        if expired
                        else "failed",
                        finished_at=time.time(),
                        error="Helper deadline expired before a validated handoff"
                        if expired
                        else "Helper exited without a validated handoff receipt",
                        usage=recover_usage(directory),
                    )
                    put(self.root / "helper_tasks" / f"{record['id']}.json", record)
            for request in self._all("help_requests"):
                if request["status"] not in ACTIVE:
                    continue
                linked = [r["id"] for r in tasks if r["request"] == request["id"]]
                if linked:
                    request.update(tasks=linked, status="running")
                    if all(
                        self._read("helper_tasks", task)["status"] not in ACTIVE for task in linked
                    ):
                        request.update(status="resolved", resolved_at=time.time())
                    put(self.root / "help_requests" / f"{request['id']}.json", request)

    def dispatch_helpers(self, launch_options: Any, *, maximum: int = 2) -> list[str]:
        from .mvp_launch import read_process_identity
        from .research_finalization import execution_deadline

        self.reconcile_helpers()
        if self.campaign_closeout():
            self.cancel_helpers("Investigation finished")
            return []
        started: list[str] = []
        with self.lock():
            tasks = sorted(self._all("helper_tasks"), key=lambda r: r["created_at"])
            occupied = sum(r["status"] in ACTIVE and bool(r.get("process_identity")) for r in tasks)
            for record in tasks:
                if record["status"] != "queued" or record.get("process_identity"):
                    continue
                if occupied >= maximum:
                    break
                record["deadline"] = min(
                    execution_deadline(self.manifest), time.time() + record["timeout_seconds"]
                )
                if record["deadline"] <= time.time():
                    record.update(status="timed_out", finished_at=time.time())
                else:
                    directory = self.root / "helpers" / record["id"]
                    put(directory / "launch.json", launch_options)
                    # The child waits on this lock until ownership is committed.
                    put(self.root / "helper_tasks" / f"{record['id']}.json", record)
                    command = [
                        sys.executable,
                        "-m",
                        "conjecture_solver.research_helpers",
                        "--root",
                        str(self.root),
                        "--execute",
                        record["id"],
                    ]
                    with (directory / "helper.log").open("a") as log:
                        child = subprocess.Popen(
                            command,
                            stdout=log,
                            stderr=log,
                            stdin=subprocess.DEVNULL,
                            start_new_session=True,
                            env=dict(
                                os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[1])
                            ),
                        )
                    try:
                        identity = read_process_identity(child.pid, argv=command)
                        if identity is None:
                            raise RuntimeError("Cannot track helper process identity")
                        record["process_identity"] = identity.model_dump(mode="json")
                        put(self.root / "helper_tasks" / f"{record['id']}.json", record)
                    except BaseException:
                        child.kill()
                        child.wait(timeout=5)
                        raise
                    occupied += 1
                    started.append(record["id"])
                    continue
                put(self.root / "helper_tasks" / f"{record['id']}.json", record)
        return started

    def cancel_helpers(self, reason: Any) -> None:
        with self.lock():
            for request in self._all("help_requests"):
                if request["status"] == "queued":
                    request.update(
                        status="resolved", resolved_at=time.time(), cancellation_reason=reason
                    )
                    put(self.root / "help_requests" / f"{request['id']}.json", request)
            for record in self._all("helper_tasks"):
                if record["status"] not in ACTIVE:
                    continue
                record.update(cancel_requested=True, cancellation_reason=reason)
                if record.get("process_identity"):
                    identity = record["process_identity"]
                    if owned_alive(identity):
                        with suppress(ProcessLookupError):
                            os.kill(identity["pid"], signal.SIGTERM)
                    else:
                        directory = self.root / "helpers" / record["id"]
                        stop_native(directory)
                        record.update(
                            status="cancelled",
                            finished_at=time.time(),
                            usage=recover_usage(directory),
                        )
                else:
                    record.update(status="cancelled", finished_at=time.time())
                put(self.root / "helper_tasks" / f"{record['id']}.json", record)

    def import_helper_artifact(
        self, task: str, artifact: str, destination: str
    ) -> dict[str, Any]:
        """Explicitly copy a verified handoff artifact; never overwrite worker edits."""
        record = self._read("helper_tasks", task)
        info = record.get("result", {}).get("artifacts", {}).get(artifact)
        if record["status"] not in {"completed", "blocked"} or info is None:
            raise ValueError("No validated helper artifact is available")
        source = self.root / "helper_results" / record["id"] / relative_path(artifact)
        if source.is_symlink() or sha(source) != info["sha256"]:
            raise ValueError("Helper artifact changed after handoff")
        target = self.work / relative_path(destination)
        if not target.resolve().is_relative_to(self.work.resolve()) or target.is_symlink():
            raise ValueError("Destination must remain inside the research workspace")
        target.parent.mkdir(parents=True, exist_ok=True)
        with regular_file(source) as src, target.open("xb") as dst:
            shutil.copyfileobj(src, dst)
        if sha(target) != info["sha256"]:
            target.unlink()
            raise ValueError("Helper artifact changed while importing")
        receipt: dict[str, Any] = dict(
            task=task,
            artifact=artifact,
            destination=destination,
            **info,
            imported_at=time.time(),
            scientific_status="unreviewed",
        )
        folder = self.root / "helper_imports"
        folder.mkdir(exist_ok=True)
        key = fingerprint(
            dict(
                task=task,
                artifact=str(relative_path(artifact)),
                destination=str(relative_path(destination)),
            )
        )
        put(folder / (record["id"] + "-" + key[:24] + ".json"), receipt)
        return receipt


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Execute one queued research helper task.")
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--execute", required=True)
    arguments = parser.parse_args()
    execute_helper(arguments.root, arguments.execute)
