"""Hosted project files, simulation records, citations, and verified artifacts."""

from __future__ import annotations

import json
import threading
from collections import OrderedDict
from collections.abc import Iterable
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ..research_service import sha
from .native import OUTPUTS
from .store import TERMINAL
from .workspace_policy import _UNSET

_SHA_CACHE_LOCK = threading.Lock()
_MAX_SHA_CACHE = 1024
_SHA_CACHE: OrderedDict[tuple[str, int, int, int], str] = OrderedDict()
_MAX_SIMULATIONS_CACHE = 256


def _cached_sha(path: Path) -> str:
    try:
        st = path.stat()
        key = (str(path), st.st_ino, st.st_mtime_ns, st.st_size)
    except OSError:
        return sha(path)
    with _SHA_CACHE_LOCK:
        cached = _SHA_CACHE.get(key)
        if cached is not None:
            _SHA_CACHE.move_to_end(key)
            return cached
    value = sha(path)
    with _SHA_CACHE_LOCK:
        _SHA_CACHE[key] = value
        _SHA_CACHE.move_to_end(key)
        while len(_SHA_CACHE) > _MAX_SHA_CACHE:
            _SHA_CACHE.popitem(last=False)
    return value


def _copy_sim_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        row | {"files": [dict(f) for f in row["files"]], "inputs": list(row["inputs"])}
        for row in rows
    ]


if TYPE_CHECKING:
    from .workspace_policy import HostedWorkspaceHost

    class _FilesBase(HostedWorkspaceHost):
        pass
else:

    class _FilesBase:
        pass


class WorkspaceFilesMixin(_FilesBase):
    def _file_sha256(self, path: Path) -> str:
        return _cached_sha(path)

    def _simulations_cache_key(self, job: dict[str, Any]) -> tuple[str, int | None] | None:
        if job.get("status") not in TERMINAL:
            return None
        exp_dir = self.store.root / "jobs" / job["id"] / "study" / "experiments"
        try:
            exp_mtime_ns: int | None = exp_dir.stat().st_mtime_ns
        except OSError:
            exp_mtime_ns = None
        return (job["id"], exp_mtime_ns)

    def _simulation_row(
        self, job: dict[str, Any], service: Any, record: dict[str, Any]
    ) -> dict[str, Any]:
        workspace = service.root / "experiments" / record["id"] / "workspace"
        files = []
        for name in record.get("artifacts", {}):
            candidate = workspace / name
            if (name in OUTPUTS or name.startswith("generated/")) and candidate.is_file():
                files.append({"name": name, "size": candidate.stat().st_size, "role": "output"})
        result: dict[str, Any] = {}
        request: dict[str, Any] = {}
        general_command = (workspace / "lab-request.json").is_file()
        for filename in ("lab-request.json", "native-case.json"):
            if (workspace / filename).is_file():
                request = json.loads((workspace / filename).read_text())
                break
        meta = record.get("artifacts", {}).get("result.json")
        result_path = workspace / "result.json"
        if meta and result_path.is_file() and _cached_sha(result_path) == meta["sha256"]:
            value = json.loads(result_path.read_text())
            result = (
                value
                if "tool" in value
                else {
                    "moments_match": value["moments_match"],
                    "cases": [
                        {
                            k: value[name][k]
                            for k in (
                                "distribution",
                                "effective_growth_rate",
                                "classification",
                                "relative_energy_drift",
                            )
                        }
                        for name in ("maxwellian", "two_stream")
                    ],
                }
            )
        return {
            "id": job["id"] + "." + record["id"],
            "kind": request.get("kind")
            if request.get("kind") in ("command", "simulation")
            else "command"
            if general_command or result.get("tool") == "project-command"
            else "simulation",
            "name": result.get("name", request.get("name", "Numerical experiment")),
            "status": record["status"],
            "live": record["status"] in {"queued", "running"},
            "created_at": record.get("created_at"),
            "elapsed_seconds": record.get("execution", {}).get("wall_seconds", 0),
            "output": json.dumps(result, indent=2)
            if result
            else record.get("execution", {}).get("stderr", ""),
            "files": files,
            "command": request.get("command", result.get("tool", "Installed numerical tool")),
            "work_directory": "Hosted experiment",
            "file_provenance": "verified",
            "inputs": [],
            "native": False,
        }

    def simulations(self, job: dict[str, Any]) -> list[dict[str, Any]]:
        cache_key = self._simulations_cache_key(job)
        if cache_key is not None:
            with self._cache_lock:
                cached = self._simulations_cache.get(cache_key)
                if cached is not None:
                    self._simulations_cache.move_to_end(cache_key)
                    return _copy_sim_rows(cached)
        service = self.service(job)
        rows = (
            [self._simulation_row(job, service, record) for record in service._all("experiments")]
            if service
            else []
        )
        if cache_key is not None:
            stored = _copy_sim_rows(rows)
            with self._cache_lock:
                self._simulations_cache[cache_key] = stored
                self._simulations_cache.move_to_end(cache_key)
                while len(self._simulations_cache) > _MAX_SIMULATIONS_CACHE:
                    self._simulations_cache.popitem(last=False)
        return rows

    def simulation(self, project_id: str, sim_id: Any, owner: str) -> dict[str, Any]:
        if not isinstance(sim_id, str) or "." not in sim_id:
            raise LookupError("Simulation not found")
        job_id, exp_id = sim_id.split(".", 1)
        if not job_id or not exp_id:
            raise LookupError("Simulation not found")
        job = self.store.job(job_id, owner=owner)
        if not job or job.get("project") != project_id:
            raise LookupError("Simulation not found")
        cache_key = self._simulations_cache_key(job)
        if cache_key is not None:
            with self._cache_lock:
                cached = self._simulations_cache.get(cache_key)
                if cached is not None:
                    self._simulations_cache.move_to_end(cache_key)
                    for item in cached:
                        if item["id"] == sim_id:
                            return item | {
                                "files": [dict(f) for f in item["files"]],
                                "inputs": list(item["inputs"]),
                            }
                    raise LookupError("Simulation not found")
        service = self.service(job)
        if not service:
            raise LookupError("Simulation not found")
        try:
            record = service._read("experiments", exp_id)
        except (FileNotFoundError, ValueError, OSError, KeyError):
            raise LookupError("Simulation not found") from None
        if not isinstance(record, dict) or record.get("id") != exp_id:
            raise LookupError("Simulation not found")
        return self._simulation_row(job, service, record)

    def project(
        self,
        identifier: str,
        owner: str,
        *,
        project: dict[str, Any] | None = None,
        account: Any = _UNSET,
    ) -> dict[str, Any]:
        if project is not None and "messages" in project and "jobs" in project:
            p = project
        else:
            p = self.require_project(identifier, owner)
        agent = self.agent()
        resolved_account = self.store.account(owner) if account is _UNSET else account
        jobs_by_id = {j["id"]: j for j in p["jobs"]}
        assistant_turn_by_job: dict[str, Any] = {}
        for m in p["messages"]:
            if m["role"] == "assistant" and m["job"] and m["job"] not in assistant_turn_by_job:
                assistant_turn_by_job[m["job"]] = m["id"]
        studies = [
            {
                "campaign": j["id"],
                "campaign_id": j["id"][:12],
                "question": j["hypothesis"],
                "path": "Hosted study",
                "explain_on_finish": False,
                "report_turn": assistant_turn_by_job.get(j["id"]),
            }
            for j in p["jobs"]
            if j["mode"] == "research"
        ]
        running = next((j for j in p["jobs"] if j["status"] in {"queued", "running"}), None)
        running_events = self.store.events(running["id"]) if running else []
        cited_job_ids = list(
            {m["job"] for m in p["messages"] if m.get("job") and m["job"] in jobs_by_id}
        )
        events_by_job: dict[str, list[dict[str, Any]]]
        if not cited_job_ids:
            events_by_job = {}
        elif hasattr(self.store, "events_for_jobs"):
            events_by_job = self.store.events_for_jobs(cited_job_ids, kind="knowledge_read")
        else:
            events_by_job = {
                jid: [
                    e
                    for e in (
                        running_events
                        if running and jid == running["id"]
                        else self.store.events(jid)
                    )
                    if e["kind"] == "knowledge_read"
                ]
                for jid in cited_job_ids
            }
        citations_by_job = {
            jid: self._citations_for_job(jobs_by_id[jid], events_by_job.get(jid, ()))
            for jid in cited_job_ids
        }
        simulations_by_job = {j["id"]: self.simulations(j) for j in p["jobs"]}
        messages: list[dict[str, Any]] = [
            {
                "role": m["role"],
                "turn": m["id"],
                "text": m["content"],
                "content": m["content"],
                "agent": dict(agent),
                "steps": [],
                "files": [],
                "knowledge_citations": [dict(item) for item in citations_by_job.get(m["job"], ())],
            }
            for m in p["messages"]
        ]
        if running:
            events = running_events
            labels = {
                "thinking": "Thinking",
                "experiment_started": "Simulation running",
                "experiment_finished": "Simulation completed",
                "review": "Independent review",
                "usage": "Response received",
                "brief_prepared": "Study brief prepared",
                "provider_error": "Reconnecting to the model",
            }
            recent = [
                {
                    "label": (
                        "Command running"
                        if e["kind"] == "experiment_started"
                        else "Command completed"
                    )
                    if e.get("execution_kind") == "command"
                    and e["kind"] in ("experiment_started", "experiment_finished")
                    else labels[e["kind"]],
                    "status": "recorded",
                    "detail": e.get("message", ""),
                }
                for e in events
                if e["kind"] in labels
            ]
            messages.append(
                {
                    "role": "assistant",
                    "turn": "job-" + running["id"],
                    "content": "",
                    "agent": dict(agent),
                    "running": True,
                    "started_at": running["started"] or running["created"],
                    "last_activity_at": events[-1]["created"] if events else running["created"],
                    "monitored_runs": len(simulations_by_job[running["id"]]),
                    "activity": {
                        "label": recent[-1]["label"] if recent else "Waiting in queue",
                        "detail": "Your task continues if you close this page."
                        if resolved_account
                        else "Sign in to keep this investigation after leaving the site.",
                        "recent_actions": recent[-5:],
                    },
                }
            )
        return {
            "id": p["id"],
            "name": p["name"],
            "created_at": p["created"],
            "workspace": p["workspace"],
            "collection": p["collection"],
            "knowledge_sources": (
                json.loads(p["knowledge_sources"]) if p["knowledge_sources"] else None
            ),
            "agent": dict(agent),
            "messages": messages,
            "studies": studies,
            "brief": p["brief"],
            "brief_launched": bool(p["brief_launched"]),
            "running": bool(running),
            "activity": running["status"] if running else "",
            "files": self.project_files(p["id"]),
            "files_directory": "Hosted project files",
            "simulations": [r for j in p["jobs"] for r in simulations_by_job[j["id"]]],
            "hosting": self.hosting(owner, account=resolved_account),
        }

    def _citations_for_job(
        self, job: dict[str, Any], events: Iterable[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        references = list((job.get("reference_context") or {}).get("knowledge", []))
        references.extend(event for event in events if event.get("kind") == "knowledge_read")
        found: dict[tuple[Any, Any, Any], dict[str, Any]] = {}
        for reference in references:
            key = (
                reference.get("document", reference.get("id")),
                reference["revision"],
                reference["chunk"],
            )
            found[key] = {k: reference[k] for k in ("title", "url", "location")}
        return list(found.values())

    def citations(self, identifier: Any, jobs: list[dict[str, Any]]) -> list[dict[str, Any]]:
        job = next((item for item in jobs if item["id"] == identifier), None)
        if not job:
            return []
        return self._citations_for_job(job, self.store.events(identifier))

    def files_root(self, identifier: str) -> Path:
        root = self.store.root / "projects" / identifier / "files"
        root.mkdir(parents=True, exist_ok=True, mode=0o700)
        return root

    def project_files(self, identifier: str) -> list[dict[str, Any]]:
        root = self.store.root / "projects" / identifier / "files"
        return [
            {"name": str(p.relative_to(root)), "size": p.stat().st_size}
            for p in sorted(root.rglob("*"))
            if p.is_file() and not p.is_symlink()
        ]

    def _resolve_project_file(self, identifier: str, name: str) -> Path:
        from .lab_broker import safe_name

        root = self.store.root / "projects" / identifier / "files"
        path = root / safe_name(name)
        if (
            not path.resolve().is_relative_to(root.resolve())
            or path.is_symlink()
            or not path.is_file()
        ):
            raise LookupError("Project file not found")
        return path

    def project_file(self, identifier: str, name: str, owner: str) -> Path:
        self.require_project(identifier, owner)
        return self._resolve_project_file(identifier, name)

    def artifact(self, identifier: str, relative: str, owner: str) -> Path:
        j = self.require_job(identifier, owner)
        service = self.service(j)
        if not service:
            raise LookupError("Artifact not found")
        parts = Path(relative).parts
        if (
            len(parts) >= 4
            and parts[0] == "experiments"
            and parts[2] == "workspace"
            and (parts[3] in OUTPUTS and len(parts) == 4 or parts[3] == "generated")
        ):
            record = service._read("experiments", parts[1])
            if ".." in parts or Path(relative).is_absolute():
                raise LookupError("Artifact not found")
            meta = record.get("artifacts", {}).get("/".join(parts[3:]))
            path = service.root / relative
            if (
                meta
                and path.is_file()
                and not path.is_symlink()
                and _cached_sha(path) == meta["sha256"]
            ):
                return path
        if relative in {
            "STUDY_LEDGER.md",
            "RESULTS_INDEX.md",
            "research_report.json",
            "TRANSCRIPT.md",
        }:
            path = service.root / relative
            if path.is_file() and not path.is_symlink():
                return path
        raise LookupError("Artifact not found")
