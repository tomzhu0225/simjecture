"""HTTP GET/POST endpoint dispatch for hosted workspace operations."""

from __future__ import annotations

import base64
import os
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ..research_service import sha
from .native import registry

if TYPE_CHECKING:
    from .workspace_policy import HostedWorkspaceHost

    class _DispatchBase(HostedWorkspaceHost):
        pass
else:

    class _DispatchBase:
        pass


class WorkspaceDispatchMixin(_DispatchBase):
    def get(self, name: str, query: dict[str, Any], owner: str, csrf: str) -> Any:
        from .organization import Organization

        space = query.get("workspace", "personal")
        organization = Organization(self.store, owner, space)
        identifier = query.get("id", "")
        if name == "bootstrap":
            return self.bootstrap(owner, csrf, space)
        if name.startswith("knowledge-"):
            from .knowledge import HostedKnowledge

            library = HostedKnowledge(self.store, owner, space)
            if name == "knowledge-status":
                return library.status()
            if name == "knowledge-search":
                return library.search(
                    query.get("q", ""),
                    kind=query.get("kind", "all"),
                    source=query.get("source"),
                    conversation=query.get("project"),
                )
            if name == "knowledge-read":
                return library.read(
                    identifier,
                    revision=query.get("revision"),
                    chunk=query.get("chunk", 0),
                    conversation=query.get("project"),
                )
            raise PermissionError("Hosted knowledge uses saved conversations only")
        if name == "project":
            organization.conversation(identifier)
            return self.project(identifier, owner)
        if name == "tools":
            return self.tools()
        if name == "benchmarks":
            from ..llm_bench.leaderboard import public_grade, published_reports, summarize
            from ..llm_bench.official import dashboard
            from ..llm_bench.pack import catalogue

            pack = catalogue()
            reports = [r for r in published_reports() if r.get("pack_version") == pack["version"]]
            return pack | {
                "official": dashboard(),
                "leaderboard": summarize(reports),
                "local_leaderboard": summarize([]),
                "grade_reports": [public_grade(r) for r in reports],
                "published_trials": len(reports),
                "community_trials": 0,
                "imported_trials": 0,
                "projects": [],
                "campaigns": [],
            }
        if name == "machines":
            return {"machines": [], "local_defaults": {}, "enabled": False}
        if name == "simulation":
            organization.conversation(identifier)
            p = self.project(identifier, owner)
            row = next((r for r in p["simulations"] if r["id"] == query.get("simulation")), None)
            if not row:
                raise LookupError("Simulation not found")
            return row
        if name == "file-content":
            from ..web.file_viewer import read_file_view

            organization.conversation(identifier)
            p = self.require_project(identifier, owner)
            source = query.get("source", "files")
            rel_path = query.get("path", "")
            if source == "simulation":
                sim_id = query.get("simulation", "")
                job_id, _, exp_id = sim_id.partition(".")
                job = self.require_job(job_id, owner)
                if job["project"] != p["id"]:
                    raise LookupError("Simulation not found")
                path = self.artifact(job_id, f"experiments/{exp_id}/workspace/{rel_path}", owner)
                root = path.parent
                while root != self.store.root and root.name != "workspace":
                    root = root.parent
                rel = path.relative_to(root).as_posix()
                from urllib.parse import urlencode

                from ..web.file_viewer import (
                    IMAGE_SUFFIXES,
                    MARKDOWN_SUFFIXES,
                    MAX_INLINE_BYTES,
                    TABLE_SUFFIXES,
                    _is_binary_bytes,
                    _parse_table,
                    file_category,
                    file_language,
                )

                stat = path.stat()
                suffix = path.suffix.lower()
                q = urlencode({"id": p["id"], "simulation": sim_id, "path": rel})
                base: dict[str, Any] = {
                    "path": rel,
                    "name": path.name,
                    "source": "simulation",
                    "source_label": sim_id,
                    "simulation": sim_id,
                    "bytes": stat.st_size,
                    "mtime": stat.st_mtime,
                    "language": file_language(rel),
                    "category": file_category(suffix),
                    "download_url": f"/api/workspace/simulation-file?{q}",
                    "change": "unchanged",
                    "diff": {"has_diff": False, "added_lines": 0, "removed_lines": 0, "lines": []},
                }
                if suffix in IMAGE_SUFFIXES:
                    return base | {
                        "kind": "image",
                        "preview_url": f"/api/workspace/simulation-file?{q}&preview=1",
                        "truncated": False,
                    }
                raw = path.read_bytes()[: MAX_INLINE_BYTES + 1]
                truncated = len(raw) > MAX_INLINE_BYTES
                if _is_binary_bytes(raw[:MAX_INLINE_BYTES]):
                    return base | {"kind": "binary", "truncated": truncated}
                text_content = raw[:MAX_INLINE_BYTES].decode("utf-8", errors="replace")
                kind = (
                    "markdown"
                    if suffix in MARKDOWN_SUFFIXES
                    else "table"
                    if suffix in TABLE_SUFFIXES
                    else "text"
                )
                out = base | {
                    "kind": kind,
                    "content": text_content,
                    "line_count": len(text_content.splitlines()),
                    "truncated": truncated,
                }
                if kind == "table":
                    out["table"] = _parse_table(text_content, "\t" if suffix == ".tsv" else ",")
                return out
            self.project_file(p["id"], rel_path, owner)
            return read_file_view(
                self.store.root / "projects" / p["id"],
                p["id"],
                rel_path,
                source="files",
                workspace_space=space,
            )
        if name == "swarms":
            return {"swarms": []}
        if name == "study":
            return self.study(identifier, owner)
        if name == "study-experiment":
            return self.study_experiment(identifier, query.get("experiment", ""), owner)
        raise self._forbid("This action is not available in hosted workspaces.")

    def post(
        self, name: str, values: dict[str, Any], owner: str, space: str = "personal"
    ) -> dict[str, Any]:
        from .organization import Organization

        organization = Organization(self.store, owner, space)
        if name == "workspaces":
            return organization.create_workspace(values)
        if name == "collections":
            return organization.save_collection(values)
        if name == "delete-collection":
            if set(values) != {"id", "confirm"}:
                raise ValueError("Choose and confirm a project")
            return organization.delete_collection(values["id"], values["confirm"])
        if name == "assign-collection":
            if set(values) != {"project", "collection"}:
                raise ValueError("Choose a conversation and project")
            organization.assign(values["project"], values["collection"])
            return self.project(values["project"], owner)
        if name == "rename-conversation":
            from ..workspace_projects import conversation_name

            if set(values) != {"project", "name"}:
                raise ValueError("Choose a conversation and name")
            project = organization.conversation(values["project"])
            title = conversation_name(values["name"])
            with self.store.connect(write=True) as db:
                db.execute(
                    "UPDATE projects SET name=? WHERE id=? AND workspace=? AND deleting=0",
                    (title, project["id"], space),
                )
            return self.project(project["id"], owner)
        if name.startswith("knowledge-"):
            from .knowledge import HostedKnowledge

            library = HostedKnowledge(self.store, owner, space)
            if name == "knowledge-refresh" and not values:
                library.sync()
                return library.status()
            if name == "knowledge-configure":
                return library.configure(values)
            if name == "knowledge-selection" and set(values) == {"project", "sources"}:
                return library.select(values["project"], values["sources"])
            raise self._forbid("Hosted knowledge uses saved conversations only")
        if values.get("project"):
            organization.conversation(values["project"])
        if name == "delete-project":
            from .deletion import ProjectDeletion

            if set(values) != {"project", "confirm"} or values["confirm"] != values["project"]:
                raise ValueError("Confirm the conversation before deleting it")
            self.require_project(values["project"], owner)
            return ProjectDeletion(self.store).request(values["project"], owner)
        if name == "upload":
            if not self.store.account(owner):
                raise self._forbid("Sign in to add files")
            if set(values) != {"project", "name", "data"}:
                raise ValueError("Invalid upload fields")
            p = self.require_project(values["project"], owner)
            from .lab_broker import safe_name

            safe_target = safe_name(values["name"])
            if len(safe_target.parts) != 1:
                raise ValueError("Upload a filename, not a directory path")
            if not isinstance(values["data"], str) or len(values["data"]) > 90 * 1024**2:
                raise ValueError("File exceeds 64 MiB")
            content = base64.b64decode(values["data"], validate=True)
            if len(content) > 64 * 1024**2:
                raise ValueError("File exceeds 64 MiB")
            with self.store.connect(write=True) as db:
                if not db.execute(
                    "SELECT id FROM projects WHERE id=? AND deleting=0 AND "
                    + self.store.owner_clause(),
                    (p["id"], owner, owner),
                ).fetchone():
                    raise LookupError("Conversation not found")
                root = self.files_root(p["id"])
                path = root / safe_target
                if path.is_symlink():
                    raise ValueError("Invalid file target")
                existing = path.stat().st_size if path.is_file() else 0
                if (
                    sum(f["size"] for f in self.project_files(p["id"])) - existing + len(content)
                    > 512 * 1024**2
                ):
                    raise ValueError("Project storage limit reached (512 MiB max)")
                fd, temporary = tempfile.mkstemp(prefix=".executor-upload-", dir=root)
                try:
                    with os.fdopen(fd, "wb") as stream:
                        stream.write(content)
                    os.replace(temporary, path)
                finally:
                    Path(temporary).unlink(missing_ok=True)
            return {"name": str(safe_target), "size": len(content), "sha256": sha(path)}
        if name == "tool-demo":
            if set(values) != {"name"}:
                raise ValueError("Choose an installed example")
            entry = next((r for r in registry(self.store.root) if r["id"] == values["name"]), None)
            if not entry or entry.get("runtime_only"):
                raise ValueError("Starter preset not available")
            p = self.store.create_project(owner, entry["name"], workspace=space)
            job = self.enqueue(
                owner,
                "reproduce",
                f"Run the {entry['name']} starter preset.",
                p["id"],
                action="native:" + entry["id"],
            )
            return {"project": p["id"], "job": job["id"]}
        if name == "models":
            if values.get("backend", "builtin") != "builtin":
                raise self._forbid("Agent and model settings are fixed in hosted workspaces.")
            return {
                "models": [{"id": self.agent()["model"], "name": self.agent()["model"]}],
                "default": self.agent()["model"],
                "note": "Hosted by Simjecture · model settings fixed",
            }
        if name == "agent":
            if any(values.get(k, v) != v for k, v in self.agent().items()):
                raise self._forbid("Agent and model settings are fixed in hosted workspaces.")
            return self.agent()
        if name == "projects":
            if set(values) - {"name", "agent", "collection", "knowledge_sources"}:
                raise ValueError("Unsupported project field")
            project_name = values.get("name", "New investigation")
            if not isinstance(project_name, str) or not 1 <= len(project_name) <= 100:
                raise ValueError("Choose a short project name")
            selection = values.get("knowledge_sources")
            if selection is not None:
                from .knowledge import HostedKnowledge

                HostedKnowledge(self.store, owner, space).allowed(selection=selection)
            p = self.store.create_project(
                owner,
                project_name,
                workspace=space,
                collection=values.get("collection"),
                knowledge_sources=selection,
            )
            return self.project(p["id"], owner)
        return self._post_project_action(name, values, owner)

    def _post_project_action(
        self, name: str, values: dict[str, Any], owner: str
    ) -> dict[str, Any]:
        allowed = {
            "message": {"project", "message", "knowledge_refs"},
            "stop": {"project"},
            "prepare": {"project", "approach"},
            "brief": {
                "project",
                "question",
                "success_criteria",
                "constraints",
                "hours",
                "completion_policy",
                "capability_directory",
                "machine_ids",
                "allow_solver_development",
                "swarm_enabled",
                "max_swarm_workers",
            },
            "launch": {
                "project",
                "request_key",
                "capability_directory",
                "execution_backend",
                "director_enabled",
                "allow_solver_development",
                "swarm_enabled",
                "max_swarm_workers",
                "judge_model",
                "judge_backend",
                "judge_reasoning_effort",
            },
            "new-study": {"project"},
            "explain-study": {"project", "campaign"},
            "stop-simulation": {"project", "simulation"},
        }
        if name not in allowed:
            raise self._forbid("This action is not available in hosted workspaces.")
        if set(values) - allowed[name]:
            raise ValueError("Unsupported operation field")
        p = self.require_project(values.get("project"), owner)
        if name == "message":
            message = values.get("message", "")
            if not isinstance(message, str) or not 1 <= len(message) <= 4000:
                raise ValueError("Message must be 1–4000 characters")
            references = values.get("knowledge_refs", [])
            if not isinstance(references, list):
                raise ValueError("Knowledge references must be a list")
            j = self.enqueue(owner, "interactive", message, p["id"], references=references)
            return {"id": j["id"], "message": "Your agent is queued"}
        if name == "brief":
            return self.brief(p, values)
        if name == "prepare":
            approach = values.get("approach")
            if approach not in {"draft", "interview"}:
                raise ValueError("Choose draft or interview")
            message = (
                "Prepare an autonomous study from this conversation."
                if approach == "draft"
                else "Ask me the missing questions needed to prepare an autonomous study."
            )
            j = self.enqueue(owner, "interactive", message, p["id"], action=approach)
            return {"id": j["id"]}
        if name == "new-study":
            self.store.save_brief(p["id"], None)
            return {"message": "Ready to prepare another study"}
        if name == "launch":
            if values.get("allow_solver_development") not in (None, False):
                raise self._forbid("Solver editing is not available in hosted workspaces.")
            if (
                values.get("swarm_enabled") not in (None, False)
                or values.get("max_swarm_workers") is not None
            ):
                raise self._forbid(
                    "Autonomous swarm workers are not available in hosted workspaces."
                )
            if values.get("capability_directory") not in (
                None,
                "",
                "hosted-pic",
                "hosted-tools",
            ) or values.get("execution_backend") not in (None, "", "trusted-template"):
                raise self._forbid("Compute and tool settings are fixed in hosted workspaces.")
            if (
                values.get("judge_backend") not in (None, "")
                or values.get("judge_model")
                not in (
                    None,
                    "",
                    self.provider().get("reviewer_model"),
                )
                or values.get("judge_reasoning_effort")
            ):
                raise self._forbid("Reviewer settings are fixed in hosted workspaces.")
            if not p["brief"]:
                raise ValueError("Prepare a study brief first")
            # Idempotent launch: repeat clicks return this already launched draft.
            if p["brief_launched"]:
                prior = [j for j in p["jobs"] if j["mode"] == "research"]
                if prior:
                    return {"campaign": prior[-1]["id"]}
            j = self.enqueue(owner, "research", p["brief"]["question"], p["id"])
            with self.store.connect(write=True) as db:
                db.execute("UPDATE projects SET brief_launched=1 WHERE id=?", (p["id"],))
            return {"campaign": j["id"]}
        if name == "explain-study":
            j = self.require_job(values.get("campaign"), owner)
            if j["project"] != p["id"]:
                raise LookupError("Study not found in this project")
            self.enqueue(
                owner, "interactive", "Explain the completed study and its limitations.", p["id"]
            )
            return {"message": "Explanation queued"}
        if name == "stop-simulation":
            identifier = values.get("simulation", "")
            if not isinstance(identifier, str) or "." not in identifier:
                raise LookupError("Simulation not found")
            job_id, experiment = identifier.split(".", 1)
            job = self.require_job(job_id, owner)
            if job["project"] != p["id"]:
                raise LookupError("Simulation not found in this project")
            service = self.service(job)
            if not service or experiment not in {r["id"] for r in service._all("experiments")}:
                raise LookupError("Simulation not found")
            service.cancel(experiment, reason="Stopped by the owner of this investigation")
            return {"message": "Experiment stop requested; the agent can continue its task"}
        if name == "stop":
            for j in p["jobs"]:
                if j["status"] in {"queued", "running"}:
                    self.store.cancel(j["id"], owner)
            return {"message": "Stop requested; recorded evidence remains available"}
        raise self._forbid("Operation unavailable")
