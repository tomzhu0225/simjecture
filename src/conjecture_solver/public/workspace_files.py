"""Hosted project files, simulation records, citations, and verified artifacts."""

from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ..research_service import sha
from .native import OUTPUTS

if TYPE_CHECKING:
    from .workspace_policy import HostedWorkspaceHost

    class _FilesBase(HostedWorkspaceHost):
        pass
else:

    class _FilesBase:
        pass


class WorkspaceFilesMixin(_FilesBase):
    def simulations(self, job: dict[str, Any]) -> list[dict[str, Any]]:
        service = self.service(job)
        if not service:
            return []
        rows: list[dict[str, Any]] = []
        for record in service._all("experiments"):
            workspace = service.root / "experiments" / record["id"] / "workspace"
            files = []
            for name in record.get("artifacts", {}):
                if (name in OUTPUTS or name.startswith("generated/")) and (
                    workspace / name
                ).is_file():
                    files.append(
                        {"name": name, "size": (workspace / name).stat().st_size, "role": "output"}
                    )
            result: dict[str, Any] = {}
            request: dict[str, Any] = {}
            general_command = (workspace / "lab-request.json").is_file()
            for filename in ("lab-request.json", "native-case.json"):
                if (workspace / filename).is_file():
                    request = json.loads((workspace / filename).read_text())
                    break
            meta = record.get("artifacts", {}).get("result.json")
            if meta and sha(workspace / "result.json") == meta["sha256"]:
                value = json.loads((workspace / "result.json").read_text())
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
            rows.append(
                {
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
                    "command": request.get(
                        "command", result.get("tool", "Installed numerical tool")
                    ),
                    "work_directory": "Hosted experiment",
                    "file_provenance": "verified",
                    "inputs": [],
                    "native": False,
                }
            )
        return rows

    def project(self, identifier: str, owner: str) -> dict[str, Any]:
        p = self.require_project(identifier, owner)
        studies = [
            {
                "campaign": j["id"],
                "campaign_id": j["id"][:12],
                "question": j["hypothesis"],
                "path": "Hosted study",
                "explain_on_finish": False,
                "report_turn": next(
                    (
                        m["id"]
                        for m in p["messages"]
                        if m["job"] == j["id"] and m["role"] == "assistant"
                    ),
                    None,
                ),
            }
            for j in p["jobs"]
            if j["mode"] == "research"
        ]
        messages: list[dict[str, Any]] = [
            {
                "role": m["role"],
                "turn": m["id"],
                "text": m["content"],
                "content": m["content"],
                "agent": self.agent(),
                "steps": [],
                "files": [],
                "knowledge_citations": self.citations(m["job"], p["jobs"]),
            }
            for m in p["messages"]
        ]
        running = next((j for j in p["jobs"] if j["status"] in {"queued", "running"}), None)
        if running:
            events = self.store.events(running["id"])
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
                    "agent": self.agent(),
                    "running": True,
                    "started_at": running["started"] or running["created"],
                    "last_activity_at": events[-1]["created"] if events else running["created"],
                    "monitored_runs": len(self.simulations(running)),
                    "activity": {
                        "label": recent[-1]["label"] if recent else "Waiting in queue",
                        "detail": "Your task continues if you close this page."
                        if self.store.account(owner)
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
            "agent": self.agent(),
            "messages": messages,
            "studies": studies,
            "brief": p["brief"],
            "brief_launched": bool(p["brief_launched"]),
            "running": bool(running),
            "activity": running["status"] if running else "",
            "files": self.project_files(p["id"]),
            "files_directory": "Hosted project files",
            "simulations": [r for j in p["jobs"] for r in self.simulations(j)],
            "hosting": self.hosting(owner),
        }

    def citations(self, identifier: Any, jobs: list[dict[str, Any]]) -> list[dict[str, Any]]:
        job = next((item for item in jobs if item["id"] == identifier), None)
        if not job:
            return []
        references = (job.get("reference_context") or {}).get("knowledge", [])
        references = references + [
            event for event in self.store.events(identifier) if event["kind"] == "knowledge_read"
        ]
        found: dict[tuple[Any, Any, Any], dict[str, Any]] = {}
        for reference in references:
            key = (
                reference.get("document", reference.get("id")),
                reference["revision"],
                reference["chunk"],
            )
            found[key] = {k: reference[k] for k in ("title", "url", "location")}
        return list(found.values())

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

    def project_file(self, identifier: str, name: str, owner: str) -> Path:
        from .lab_broker import safe_name

        self.require_project(identifier, owner)
        root = self.store.root / "projects" / identifier / "files"
        path = root / safe_name(name)
        if (
            not path.resolve().is_relative_to(root.resolve())
            or path.is_symlink()
            or not path.is_file()
        ):
            raise LookupError("Project file not found")
        return path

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
            if meta and path.is_file() and not path.is_symlink() and sha(path) == meta["sha256"]:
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
