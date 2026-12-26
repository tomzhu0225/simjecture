"""HTTP GET/POST endpoint dispatch for hosted workspace operations."""

from __future__ import annotations

import base64
import hashlib
import os
import tempfile
import threading
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .native import registry
from .showcase import is_showcase_id, is_showcase_study_id

_BENCHMARKS_LOCK = threading.Lock()
_BENCHMARKS_CACHE: dict[str, Any] | None = None


def _hosted_benchmarks() -> dict[str, Any]:
    global _BENCHMARKS_CACHE
    with _BENCHMARKS_LOCK:
        cached = _BENCHMARKS_CACHE
    if cached is None:
        from ..llm_bench.leaderboard import public_grade, published_reports, summarize
        from ..llm_bench.official import dashboard
        from ..llm_bench.pack import catalogue

        pack = catalogue()
        reports = [r for r in published_reports() if r.get("pack_version") == pack["version"]]
        built = pack | {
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
        with _BENCHMARKS_LOCK:
            if _BENCHMARKS_CACHE is None:
                _BENCHMARKS_CACHE = built
            cached = _BENCHMARKS_CACHE
    return dict(cached) | {"projects": [], "campaigns": []}


if TYPE_CHECKING:
    from .workspace_policy import HostedWorkspaceHost

    class _DispatchBase(HostedWorkspaceHost):
        pass
else:

    class _DispatchBase:
        pass


class WorkspaceDispatchMixin(_DispatchBase):
    _wake_dispatcher: Callable[[], None] | None = None

    def _notify_dispatcher(self) -> None:
        callback = getattr(self, "_wake_dispatcher", None)
        if callable(callback):
            callback()

    def _upload_lock(self, project_id: str) -> threading.Lock:
        with self._cache_lock:
            lock = self._upload_locks.get(project_id)
            if lock is None:
                if len(self._upload_locks) >= 256:
                    idle = [
                        k for k, existing in self._upload_locks.items() if not existing.locked()
                    ]
                    for k in idle[: len(idle) // 2 + 1]:
                        self._upload_locks.pop(k, None)
                lock = threading.Lock()
                self._upload_locks[project_id] = lock
            return lock

    def get(self, name: str, query: dict[str, Any], owner: str, csrf: str) -> Any:
        if name == "tools":
            return self.tools()
        if name == "benchmarks":
            return _hosted_benchmarks()
        if name == "showcases":
            return {"showcases": self.showcase.list_showcases()}
        if name == "machines":
            return {"machines": [], "local_defaults": {}, "enabled": False}
        identifier = query.get("id", "")
        space = query.get("workspace", "personal")
        if name == "swarms":
            if is_showcase_id(identifier):
                return {"swarms": self.showcase.swarms(identifier)}
            return {"swarms": []}
        if name == "swarm" and is_showcase_id(identifier):
            return self.showcase.swarm_detail(identifier, query.get("swarm", ""))
        if name == "project" and is_showcase_id(identifier):
            return self.showcase.project(identifier, space=space)
        if name == "simulation" and is_showcase_id(identifier):
            return self.showcase.simulation(identifier, query.get("simulation", ""))
        if name == "file-content" and is_showcase_id(identifier):
            return self.showcase.file_content(
                identifier,
                query.get("path", ""),
                source=query.get("source", "files"),
                simulation=query.get("simulation"),
                space=space,
                writing_enabled=self.writing_enabled(),
            )
        if name == "study" and is_showcase_study_id(identifier):
            return self.showcase.study(identifier, since=query.get("since"))
        if name == "study-experiment" and is_showcase_study_id(identifier):
            return self.showcase.study_experiment(identifier, query.get("experiment", ""))

        from .organization import Organization

        organization = Organization(self.store, owner, space)
        if name == "bootstrap":
            return self.bootstrap(owner, csrf, space, organization=organization)
        if name.startswith("knowledge-"):
            from .knowledge import HostedKnowledge

            library = HostedKnowledge(self.store, owner, space, organization=organization)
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
            conv = organization.conversation(identifier)
            return self.project(identifier, owner, project=conv, account=organization.account)
        if name == "simulation":
            conv = organization.conversation(identifier)
            return self.simulation(conv["id"], query.get("simulation"), owner)
        if name == "file-content":
            from ..web.file_viewer import read_file_view

            p = organization.conversation(identifier)
            source = query.get("source", "files")
            rel_path = query.get("path", "")
            if source == "simulation":
                sim_id = query.get("simulation", "")
                job_id, _, exp_id = sim_id.partition(".")
                job = self.require_job(job_id, owner)
                if job["project"] != p["id"]:
                    raise LookupError("Simulation not found")
                path = self.artifact(job_id, f"experiments/{exp_id}/workspace/{rel_path}", owner)
                study_dir = self.store.root / "jobs" / job_id / "study"
                root = (study_dir / "experiments" / exp_id / "workspace").resolve()
                rel = path.resolve().relative_to(root).as_posix()
                from urllib.parse import urlencode

                from ..web.file_viewer import (
                    IMAGE_SUFFIXES,
                    MARKDOWN_SUFFIXES,
                    MAX_INLINE_BYTES,
                    TABLE_SUFFIXES,
                    _is_binary_bytes,
                    _parse_table,
                    _trim_incomplete_utf8_tail,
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
                if suffix == ".pdf":
                    return self._hosted_pdf_view(
                        p["id"],
                        path,
                        space,
                        base=base,
                        source="simulation",
                        simulation=sim_id,
                    )
                with path.open("rb") as fh:
                    raw = fh.read(MAX_INLINE_BYTES + 1)
                truncated = len(raw) > MAX_INLINE_BYTES
                payload_bytes = (
                    _trim_incomplete_utf8_tail(raw[:MAX_INLINE_BYTES])
                    if truncated
                    else raw[:MAX_INLINE_BYTES]
                )
                if _is_binary_bytes(payload_bytes):
                    return base | {"kind": "binary", "truncated": truncated}
                text_content = payload_bytes.decode("utf-8", errors="replace")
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
            path = self._resolve_project_file(p["id"], rel_path)
            if path.suffix.lower() == ".pdf":
                return self._hosted_pdf_metadata(p["id"], path, space)
            return read_file_view(
                self.store.root / "projects" / p["id"],
                p["id"],
                rel_path,
                source="files",
                workspace_space=space,
            )
        if name == "study":
            return self.study(identifier, owner, since=query.get("since"))
        if name == "study-experiment":
            return self.study_experiment(identifier, query.get("experiment", ""), owner)
        raise self._forbid("This action is not available in hosted workspaces.")

    def _hosted_pdf_view(
        self,
        project_id: str,
        path: Path,
        space: str,
        *,
        base: dict[str, Any],
        source: str = "files",
        simulation: str | None = None,
    ) -> dict[str, Any]:
        fallback = base | {"kind": "binary", "truncated": False}
        if not self.writing_enabled():
            return fallback
        from urllib.parse import urlencode

        from ..writing.pdf_render import _render_pdf_file_cached
        from ..writing.types import DEFAULT_RENDER_DPI

        files_root = self.files_root(project_id)
        try:
            with self._upload_lock(project_id):
                rendered = _render_pdf_file_cached(files_root, path, dpi=DEFAULT_RENDER_DPI)
        except Exception:
            return fallback
        if not rendered.get("ok") or not rendered.get("pages"):
            return fallback
        sha = str(rendered.get("sha256") or "")
        pages: list[dict[str, Any]] = []
        for entry in rendered["pages"]:
            q: dict[str, str] = {
                "project_id": project_id,
                "page": str(entry["page"]),
                "render_key": str(entry.get("render_key") or sha),
            }
            if space and space != "personal":
                q["workspace"] = space
            if source == "simulation" and simulation:
                q["source"] = "simulation"
                q["simulation"] = simulation
            pages.append(
                {
                    "page": entry["page"],
                    "width": entry.get("width"),
                    "height": entry.get("height"),
                    "bytes": entry.get("bytes"),
                    "render_key": str(entry.get("render_key") or sha),
                    "url": f"/api/workspace/writing/pdf-page?{urlencode(q)}",
                }
            )
        return base | {
            "kind": "pdf",
            "pages": pages,
            "total_pages": int(rendered.get("page_count") or len(pages)),
            "sha256": sha or base.get("sha256"),
            "truncated": False,
        }

    def _hosted_pdf_metadata(self, project_id: str, path: Path, space: str) -> dict[str, Any]:
        from urllib.parse import urlencode

        from ..web.file_viewer import file_category, file_language

        files_root = self.store.root / "projects" / project_id / "files"
        clean_path = path.relative_to(files_root).as_posix()
        stat = path.stat()
        params: dict[str, str] = {"id": project_id, "path": clean_path}
        if space and space != "personal":
            params["workspace"] = space
        base = {
            "path": clean_path,
            "name": path.name,
            "root": "conversation",
            "root_label": "Conversation files",
            "mode": "rw",
            "is_git": False,
            "is_linked": False,
            "also_editing": [],
            "source": "files",
            "source_label": "Conversation files",
            "simulation": None,
            "bytes": stat.st_size,
            "mtime": stat.st_mtime,
            "mime_type": "application/pdf",
            "language": file_language(clean_path),
            "category": file_category(".pdf"),
            "editable": False,
            "can_open_in_writer": False,
            "download_url": f"/api/workspace/file?{urlencode(params)}",
            "change": "unchanged",
            "diff": {"has_diff": False, "added_lines": 0, "removed_lines": 0, "lines": []},
            "sha256": self._file_sha256(path) if stat.st_size <= 32 * 1024 * 1024 else None,
        }
        return self._hosted_pdf_view(project_id, path, space, base=base, source="files")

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
            return self.project(values["project"], owner, account=organization.account)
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
            return self.project(project["id"], owner, account=organization.account)
        if name.startswith("knowledge-"):
            from .knowledge import HostedKnowledge

            library = HostedKnowledge(self.store, owner, space, organization=organization)
            if name == "knowledge-refresh" and not values:
                library.sync()
                return library.status()
            if name == "knowledge-configure":
                return library.configure(values)
            if name == "knowledge-selection" and set(values) == {"project", "sources"}:
                return library.select(values["project"], values["sources"])
            raise self._forbid("Hosted knowledge uses saved conversations only")
        if name == "showcase-clone":
            target_id = values.get("id") or values.get("slug") or ""
            if not isinstance(target_id, str) or not target_id.strip():
                raise ValueError("Specify a showcase to copy")
            return self.showcase.clone_to_workspace(self, target_id.strip(), owner, space=space)
        conv: dict[str, Any] | None = None
        if values.get("project"):
            if is_showcase_id(values.get("project")):
                raise self._forbid(
                    "This showcase project is read-only. Copy it to your workspace to make changes."
                )
            conv = organization.conversation(values["project"])
        if name == "delete-project":
            from .deletion import ProjectDeletion

            if set(values) != {"project", "confirm"} or values["confirm"] != values["project"]:
                raise ValueError("Confirm the conversation before deleting it")
            if conv is None:
                self.require_project(values["project"], owner)
            result = ProjectDeletion(self.store).request(values["project"], owner)
            if result.get("pending"):
                self._notify_dispatcher()
            return result
        if name == "upload":
            if not organization.account:
                raise self._forbid("Sign in to add files")
            if set(values) != {"project", "name", "data"}:
                raise ValueError("Invalid upload fields")
            p = conv if conv is not None else self.require_project(values["project"], owner)
            from .lab_broker import safe_name

            raw_name = values["name"]
            if (
                not isinstance(raw_name, str)
                or "\\" in raw_name
                or "/" in raw_name
                or raw_name.startswith(".")
            ):
                raise ValueError("Upload a simple non-hidden filename")
            safe_target = safe_name(raw_name)
            if len(safe_target.parts) != 1 or safe_target.parts[0].startswith("."):
                raise ValueError("Upload a filename, not a directory path")
            if not isinstance(values["data"], str) or len(values["data"]) > 90 * 1024**2:
                raise ValueError("File exceeds 64 MiB")
            content = base64.b64decode(values["data"], validate=True)
            if len(content) > 64 * 1024**2:
                raise ValueError("File exceeds 64 MiB")
            digest_hex = hashlib.sha256(content).hexdigest()
            with self._upload_lock(p["id"]):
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
                    with self.store.connect() as db:
                        if not db.execute(
                            "SELECT id FROM projects WHERE id=? AND deleting=0 AND "
                            + self.store.owner_clause(),
                            (p["id"], owner, owner),
                        ).fetchone():
                            raise LookupError("Conversation not found")
                    os.replace(temporary, path)
                finally:
                    Path(temporary).unlink(missing_ok=True)
            return {"name": str(safe_target), "size": len(content), "sha256": digest_hex}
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
                organization=organization,
                project_row=p,
            )
            self._notify_dispatcher()
            return {"project": p["id"], "job": job["id"]}
        if name == "models":
            if values.get("backend", "builtin") != "builtin":
                raise self._forbid("Agent and model settings are fixed in hosted workspaces.")
            catalog = self.model_catalog()
            return {
                "models": [
                    {
                        "id": m["id"],
                        "name": m["name"],
                        "reasoning_efforts": m["reasoning_efforts"],
                        "default_reasoning_effort": m["default_reasoning_effort"],
                        "role": m["role"],
                    }
                    for m in catalog["models"]
                ],
                "default": catalog["default_model"],
                "note": "Hosted by Simjecture",
            }
        if name == "agent":
            from .provider_config import validate_hosted_selection

            if values.get("update_all_models") or values.get("swarm_mode") not in (
                None,
                "",
                "off",
            ):
                raise self._forbid("Agent and model settings are fixed in hosted workspaces.")
            selected = validate_hosted_selection(
                self.provider(),
                backend=values.get("backend"),
                model=values.get("model"),
                reasoning_effort=values.get("reasoning_effort"),
            )
            if conv is not None:
                self.store.save_project_agent(
                    conv["id"],
                    owner,
                    model=selected["model"],
                    reasoning_effort=selected["reasoning_effort"],
                )
            return selected
        if name == "projects":
            if set(values) - {"name", "agent", "collection", "knowledge_sources", "swarm_mode"}:
                raise ValueError("Unsupported project field")
            if values.get("swarm_mode") not in (None, "", "off"):
                raise self._forbid(
                    "Autonomous swarm workers are not available in hosted workspaces."
                )
            project_name = values.get("name", "New investigation")
            if not isinstance(project_name, str) or not 1 <= len(project_name) <= 100:
                raise ValueError("Choose a short project name")
            selection = values.get("knowledge_sources")
            if selection is not None:
                from .knowledge import HostedKnowledge

                HostedKnowledge(self.store, owner, space, organization=organization).allowed(
                    selection=selection
                )
            agent_model: str | None = None
            reasoning_effort: str | None = None
            raw_agent = values.get("agent")
            if isinstance(raw_agent, dict):
                from .provider_config import validate_hosted_selection

                validated = validate_hosted_selection(
                    self.provider(),
                    backend=raw_agent.get("backend"),
                    model=raw_agent.get("model"),
                    reasoning_effort=raw_agent.get("reasoning_effort"),
                )
                agent_model = validated["model"]
                reasoning_effort = validated["reasoning_effort"]
            p = self.store.create_project(
                owner,
                project_name,
                workspace=space,
                collection=values.get("collection"),
                knowledge_sources=selection,
                agent_model=agent_model,
                reasoning_effort=reasoning_effort,
            )
            return self.project(p["id"], owner, project=p, account=organization.account)
        if name in {"brief", "launch"}:
            # Reload the reviewed brief inside the same transaction as the
            # update or quota reservation. Wake the worker only after commit.
            with self.store.connect(write=True):
                result = self._post_project_action(name, values, owner, organization=organization)
            if name == "launch":
                self._notify_dispatcher()
            return result
        return self._post_project_action(
            name, values, owner, organization=organization, project_row=conv
        )

    def _post_project_action(
        self,
        name: str,
        values: dict[str, Any],
        owner: str,
        *,
        organization: Any = None,
        project_row: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        allowed = {
            "message": {"project", "message", "knowledge_refs"},
            "stop": {"project"},
            "prepare": {"project", "approach"},
            "brief": {
                "project",
                "expected_brief",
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
                "expected_brief",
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
        if project_row is not None and "jobs" in project_row and "brief" in project_row:
            p = project_row
        else:
            p = self.require_project(values.get("project"), owner)
        if name == "message":
            message = values.get("message", "")
            if not isinstance(message, str) or not 1 <= len(message) <= 32000:
                raise ValueError("Message must be 1–32,000 characters")
            references = values.get("knowledge_refs", [])
            if not isinstance(references, list):
                raise ValueError("Knowledge references must be a list")
            j = self.enqueue(
                owner,
                "interactive",
                message,
                p["id"],
                references=references,
                organization=organization,
                project_row=p,
            )
            self._notify_dispatcher()
            return {"id": j["id"], "message": "Your agent is queued"}
        if name == "brief":
            if "expected_brief" in values and values["expected_brief"] != p["brief"]:
                raise ValueError("Study brief changed. Reopen it to review the latest settings.")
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
            j = self.enqueue(
                owner,
                "interactive",
                message,
                p["id"],
                action=approach,
                organization=organization,
                project_row=p,
            )
            self._notify_dispatcher()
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
            if "expected_brief" in values and values["expected_brief"] != p["brief"]:
                raise ValueError("Study brief changed. Reopen it to review the latest settings.")
            # Idempotent launch: repeat clicks return this already launched draft.
            if p["brief_launched"]:
                prior = [j for j in p["jobs"] if j["mode"] == "research"]
                if prior:
                    return {"campaign": prior[-1]["id"]}
            j = self.enqueue(
                owner,
                "research",
                p["brief"]["question"],
                p["id"],
                organization=organization,
                project_row=p,
            )
            with self.store.connect(write=True) as db:
                db.execute("UPDATE projects SET brief_launched=1 WHERE id=?", (p["id"],))
            return {"campaign": j["id"]}
        if name == "explain-study":
            j = self.require_job(values.get("campaign"), owner)
            if j["project"] != p["id"]:
                raise LookupError("Study not found in this project")
            self.enqueue(
                owner,
                "interactive",
                "Explain the completed study and its limitations.",
                p["id"],
                organization=organization,
                project_row=p,
            )
            self._notify_dispatcher()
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
            cancelled = False
            for j in p["jobs"]:
                if j["status"] in {"queued", "running"}:
                    self.store.cancel(j["id"], owner)
                    cancelled = True
            if cancelled:
                self._notify_dispatcher()
            return {"message": "Stop requested; recorded evidence remains available"}
        raise self._forbid("Operation unavailable")
