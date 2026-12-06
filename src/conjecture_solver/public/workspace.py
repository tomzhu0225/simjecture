"""A tenant-scoped adapter for the normal workspace's presentation contract."""

import base64
import json
import math
import os
import tempfile
from pathlib import Path

from ..research_service import ResearchService, sha
from .native import OUTPUTS, registry
from .store import TERMINAL


class HostedWorkspace:
    def __init__(self, store, settings, login):
        self.store, self.settings, self.login = store, settings, login

    def provider(self):
        p = self.store.root / "provider.json"
        return json.loads(p.read_text()) if p.exists() else {}

    def agent(self):
        return {
            "backend": "builtin",
            "model": self.provider().get("model", ""),
            "reasoning_effort": "",
        }

    def limits(self, owner):
        p = self.settings()
        if self.is_owner(owner):
            return {"interactive": None, "research": None}
        member = bool(self.store.account(owner))
        return {
            "interactive": p.get(
                "member_interactive" if member else "guest_interactive", 20 if member else 5
            ),
            "research": p.get(
                "member_research" if member else "guest_research", 2 if member else 1
            ),
        }

    def is_owner(self, owner):
        account = self.store.account(owner)
        return bool(
            account
            and str(account["github_id"])
            in {str(value) for value in self.settings().get("owner_github_ids", [])}
        )

    def hosting(self, owner):
        quota = self.store.quota(owner, self.limits(owner))
        quota.pop("key")
        if self.is_owner(owner):
            quota["tier"] = "owner"
        return {
            "account": self.store.account(owner),
            "quota": quota,
            "login_available": self.login.ready(),
            "wall_seconds": None
            if self.is_owner(owner)
            else self.settings().get("wall_seconds", 600),
            "permissions": {
                "change_model": False,
                "install_tools": False,
                "manage_machines": False,
                "upload_files": bool(self.store.account(owner)),
                "general_execution": bool(self.settings().get("executor_qualified")),
                "native_commands": False,
                "solver_development": False,
                "autonomous_swarm": False,
                "organize_projects": bool(self.store.account(owner)),
                "knowledge": bool(self.store.account(owner)),
                "project_files": False,
            },
        }

    def require_project(self, identifier, owner):
        project = self.store.project(identifier, owner)
        if not project:
            raise LookupError("Project not found")
        return project

    def require_job(self, identifier, owner):
        job = self.store.job(identifier, owner=owner)
        if not job:
            raise LookupError("Study not found")
        return job

    def service(self, job):
        root = self.store.root / "jobs" / job["id"] / "study"
        return ResearchService(root) if (root / "research.json").exists() else None

    def simulations(self, job):
        service = self.service(job)
        if not service:
            return []
        rows = []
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
            result = {}
            request = {}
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

    def project(self, identifier, owner):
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
        messages = [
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

    def citations(self, identifier, jobs):
        job = next((item for item in jobs if item["id"] == identifier), None)
        if not job:
            return []
        references = (job.get("reference_context") or {}).get("knowledge", [])
        references = references + [
            event for event in self.store.events(identifier) if event["kind"] == "knowledge_read"
        ]
        found = {}
        for reference in references:
            key = (
                reference.get("document", reference.get("id")),
                reference["revision"], reference["chunk"],
            )
            found[key] = {k: reference[k] for k in ("title", "url", "location")}
        return list(found.values())

    def files_root(self, identifier):
        root = self.store.root / "projects" / identifier / "files"
        root.mkdir(parents=True, exist_ok=True, mode=0o700)
        return root

    def project_files(self, identifier):
        root = self.store.root / "projects" / identifier / "files"
        return [
            {"name": str(p.relative_to(root)), "size": p.stat().st_size}
            for p in sorted(root.rglob("*"))
            if p.is_file() and not p.is_symlink()
        ]

    def project_file(self, identifier, name, owner):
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

    def bootstrap(self, owner, csrf, space="personal"):
        from .organization import Organization

        organization = Organization(self.store, owner, space)
        projects = [p for p in self.store.projects(owner) if p["workspace"] == space]
        if not projects and space == "personal":
            legacy = [j for j in self.store.jobs(owner) if not j.get("project")]
            if legacy:
                p = self.store.create_project(owner, "Earlier investigations")
                with self.store.connect(write=True) as db:
                    for j in legacy:
                        db.execute("UPDATE jobs SET project=? WHERE id=?", (p["id"], j["id"]))
                for j in legacy:
                    j["project"] = p["id"]
                    if j["status"] in TERMINAL:
                        self.store.finish_project_job(j, j["summary"])
                projects = [p for p in self.store.projects(owner) if p["workspace"] == space]
        return {
            "control_token": csrf,
            "allow_mutations": True,
            "hosting": self.hosting(owner),
            "knowledge_available": bool(organization.account),
            "knowledge_capabilities": {
                "connect_folders": False, "external_access": False,
                "kinds": ["all", "conversations"],
            },
            **({
                "workspaces": organization.spaces(), "workspace": space,
                "collections": organization.collections(),
            } if organization.account else {}),
            "settings": {
                "default_agent": self.agent(),
                "api_configured": True,
                "has_key": True,
                "runtime_installed": True,
                "machine": "Simjecture hosted compute",
                "platform": "Managed",
                "clis": [],
                "execution": {"backend": "trusted-template", "available": True},
            },
            "projects": [
                {
                    "id": p["id"],
                    "name": p["name"],
                    "running": any(j["status"] in {"queued", "running"} for j in p["jobs"]),
                    "agent": self.agent(),
                    "collection": p["collection"],
                    "created_at": p["created"],
                    "studies": [
                        {"campaign": j["id"]} for j in p["jobs"] if j["mode"] == "research"
                    ],
                }
                for p in projects
            ],
        }

    def tools(self):
        tools = []
        entries = registry(self.store.root)
        general = bool(self.settings().get("executor_qualified"))
        descriptions = {
            "lbm": (
                "2D GPU fluid dynamics (cylinder wakes, drag, and lift) with NVIDIA Warp MRT-LBM. "
                "Contributed by Zifei Meng."
            ),
            "flash": (
                "Hydrodynamics and MHD with custom inputs and custom applications in FLASH 4.8."
            ),
            "warpx": "GPU particle-in-cell plasma simulations with Python diagnostics.",
            "iter": "Fusion data and synthetic diagnostics with IMAS, Raysect, and CHERAB.",
            "freecad": "Parametric CAD, solid checks, and STEP/STL export with FreeCAD.",
            "gmsh": "Geometry preparation and finite-element meshing with Gmsh.",
            "elmer": "Finite-element models and mesh conversion with Elmer and ElmerGrid.",
            "feos": "Electron and ion QEOS thermodynamics with Frankfurt FEOS.",
            "material-eos": (
                "Build material EOS profiles and export thermodynamic tables for FLASH."
            ),
        }
        for family, identifier, name in (
            ("lbm", "warp-lbm", "Cylinder flow · Warp-LBM"),
            ("flash", "flash", "FLASH 4.8"),
            ("warpx", "warpx-cuda", "WarpX · CUDA"),
            ("iter", "iter-pack", "ITER pack"),
            ("freecad", "freecad", "FreeCAD"),
            ("gmsh", "gmsh", "Gmsh"),
            ("elmer", "elmer", "Elmer FEM"),
            ("feos", "feos", "Frankfurt FEOS"),
            ("material-eos", "material-eos", "Material EOS builder"),
        ):
            rows = [entry for entry in entries if entry["family"] == family]
            if not rows:
                continue
            description = descriptions[family]
            if family == "warpx" and any(
                r.get("features", {}).get("collisional_photons_qualified") for r in rows
            ):
                description = (
                    "GPU particle-in-cell with bremsstrahlung photon emission and absorption."
                )
            tools.append(
                {
                    "id": identifier,
                    "name": name,
                    "installed": True,
                    "registered": True,
                    "readiness": "passed",
                    "action": "hosted",
                    "general_execution": general,
                    "path": "hosted-tools",
                    "description": description
                    if general
                    else " · ".join(row["name"] for row in rows),
                    "variants": [
                        {
                            "label": row["name"],
                            "path": "hosted-tools",
                            "description": row["scope"],
                            "tool_id": row["id"],
                        }
                        for row in rows
                        if not row.get("runtime_only")
                    ],
                    "report": {
                        "checks": [
                            {"status": "pass", "detail": row["qualification"]} for row in rows
                        ]
                    },
                }
            )
            if family == "lbm":
                from ..cylinder_lbm_benchmark import task

                tools[-1].update(
                    author="Zifei Meng",
                    author_url="https://github.com/ZifeiMengSPH",
                    benchmark=task(),
                )
        return tools

    def enqueue(self, owner, mode, text, project, action=None, references=None):
        p = self.require_project(project, owner)
        from .organization import Organization

        organization = Organization(self.store, owner, p["workspace"])
        context = {"project": organization.context(p), "knowledge": []}
        if references:
            from .knowledge import HostedKnowledge

            context["knowledge"] = HostedKnowledge(
                self.store, owner, p["workspace"]
            ).references(project, references)
        if any(j["status"] in {"queued", "running"} for j in p["jobs"]):
            raise ValueError("Wait for your current task or stop it first")
        settings = self.settings()
        owner_tier = self.is_owner(owner)
        requested = (
            math.ceil(
                (p.get("brief") or {}).get(
                    "hours", 0 if owner_tier else settings.get("wall_seconds", 600) / 3600
                )
                * 3600
            )
            if mode == "research"
            else 0
            if owner_tier
            else 180
        )
        return self.store.enqueue(
            owner,
            mode,
            text,
            project=project,
            action=action,
            limits=self.limits(owner),
            max_queue=settings.get("max_queue", 20),
            wall_seconds=requested
            if owner_tier
            else min(settings.get("wall_seconds", 600), requested),
            privileged=owner_tier,
            study_brief=p.get("brief") if mode == "research" else None,
            reference_context=context if context["project"] or context["knowledge"] else None,
        )

    def brief(self, p, values):
        if values.get("allow_solver_development") not in (None, False):
            raise PermissionError("Solver editing is not available in hosted workspaces.")
        if (
            values.get("swarm_enabled") not in (None, False)
            or values.get("max_swarm_workers") is not None
        ):
            raise PermissionError(
                "Autonomous swarm workers are not available in hosted workspaces."
            )
        question = str(
            values.get("question")
            or ("Formulate and test a scientific hypothesis using recorded numerical evidence.")
        ).strip()
        if not 16 <= len(question) <= 4000:
            raise ValueError("Question must be 16–4000 characters")
        owner = self.is_owner(p["owner"])
        hours = values.get("hours", 0 if owner else self.settings().get("wall_seconds", 600) / 3600)
        if (
            isinstance(hours, bool)
            or not isinstance(hours, (int, float))
            or not math.isfinite(hours)
            or not math.isfinite(hours * 3600)
            or hours * 3600 >= 2**63
            or hours < 0
            or (hours == 0 and not owner)
        ):
            raise ValueError("Choose a positive time budget")
        max_seconds = self.settings().get("wall_seconds", 600)
        if not owner and hours * 3600 > max_seconds + 0.001:
            max_minutes = max(1, round(max_seconds / 60))
            raise ValueError(f"Hosted studies are limited to {max_minutes} minutes")
        for key in ("success_criteria", "constraints"):
            if not isinstance(values.get(key, ""), str) or len(values.get(key, "")) > 4000:
                raise ValueError("Brief text is too long")
        if values.get("capability_directory") not in (
            None,
            "",
            "hosted-pic",
            "hosted-tools",
        ) or values.get("machine_ids"):
            raise PermissionError("Compute and tool settings are fixed in hosted workspaces.")
        brief = {
            "question": question,
            "success_criteria": values.get(
                "success_criteria",
                "Recorded evidence, numerical validity checks and independent review.",
            ),
            "constraints": values.get("constraints", ""),
            "hours": hours,
            "completion_policy": "answer",
            "capability_directory": "hosted-tools",
            "machine_ids": [],
            "allow_solver_development": False,
            "swarm_enabled": False,
        }
        self.store.save_brief(p["id"], brief)
        return brief

    def get(self, name, query, owner, csrf):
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
                    query.get("q", ""), kind=query.get("kind", "all"), source=query.get("source"),
                    conversation=query.get("project"),
                )
            if name == "knowledge-read":
                return library.read(
                    identifier, revision=query.get("revision"), chunk=query.get("chunk", 0),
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
                base = {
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
        raise PermissionError("This action is not available in hosted workspaces.")

    def post(self, name, values, owner, space="personal"):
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
            raise PermissionError("Hosted knowledge uses saved conversations only")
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
                raise PermissionError("Sign in to add files")
            if set(values) != {"project", "name", "data"}:
                raise ValueError("Invalid upload fields")
            p = self.require_project(values["project"], owner)
            from .lab_broker import safe_name

            name = safe_name(values["name"])
            if len(name.parts) != 1:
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
                path = root / name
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
            return {"name": str(name), "size": len(content), "sha256": sha(path)}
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
                raise PermissionError("Agent and model settings are fixed in hosted workspaces.")
            return {
                "models": [{"id": self.agent()["model"], "name": self.agent()["model"]}],
                "default": self.agent()["model"],
                "note": "Hosted by Simjecture · model settings fixed",
            }
        if name == "agent":
            if any(values.get(k, v) != v for k, v in self.agent().items()):
                raise PermissionError("Agent and model settings are fixed in hosted workspaces.")
            return self.agent()
        if name == "projects":
            if set(values) - {"name", "agent", "collection", "knowledge_sources"}:
                raise ValueError("Unsupported project field")
            name = values.get("name", "New investigation")
            if not isinstance(name, str) or not 1 <= len(name) <= 100:
                raise ValueError("Choose a short project name")
            selection = values.get("knowledge_sources")
            if selection is not None:
                from .knowledge import HostedKnowledge

                HostedKnowledge(self.store, owner, space).allowed(selection=selection)
            p = self.store.create_project(
                owner, name, workspace=space, collection=values.get("collection"),
                knowledge_sources=selection,
            )
            return self.project(p["id"], owner)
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
            raise PermissionError("This action is not available in hosted workspaces.")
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
                raise PermissionError("Solver editing is not available in hosted workspaces.")
            if (
                values.get("swarm_enabled") not in (None, False)
                or values.get("max_swarm_workers") is not None
            ):
                raise PermissionError(
                    "Autonomous swarm workers are not available in hosted workspaces."
                )
            if values.get("capability_directory") not in (
                None,
                "",
                "hosted-pic",
                "hosted-tools",
            ) or values.get("execution_backend") not in (None, "", "trusted-template"):
                raise PermissionError("Compute and tool settings are fixed in hosted workspaces.")
            if values.get("judge_backend") not in (None, "") or values.get("judge_model") not in (
                None,
                "",
                self.provider().get("reviewer_model"),
            ) or values.get("judge_reasoning_effort"):
                raise PermissionError("Reviewer settings are fixed in hosted workspaces.")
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
        raise PermissionError("Operation unavailable")

    def projection(self, job):
        from ..web.application import SimjectureWebApplication

        service = self.service(job)
        if not service:
            return None
        app = SimjectureWebApplication(
            initial_run=service.root,
            scan_roots=(service.root / ".no-discovery",),
            runs_root=service.root / ".public-view",
            allow_mutations=False,
        )
        snapshot = app.campaign_snapshot(app.initial_campaign)
        if job.get("project"):
            project = self.store.project(job["project"])
            snapshot["workspace_context"] = {
                "project_id": project["id"],
                "project_name": project["name"],
            }
        return snapshot

    def campaigns(self, owner):
        return [
            {
                "id": j["id"],
                "display_name": j["hypothesis"][:120],
                "hypothesis": j["hypothesis"],
                "execution_status": j["status"],
                "campaign_id": j["id"][:12],
                "path": "Hosted study",
            }
            for j in self.store.jobs(owner)
            if j["mode"] == "research"
        ]

    def study(self, identifier, owner):
        import time

        from ..study_status import (
            build_live_experiments,
            build_live_now,
            build_live_timeline,
        )

        j = self.require_job(identifier, owner)
        service = self.service(j)
        snapshot = self.projection(j) or {"snapshot": {}, "executions": [], "artifacts": []}
        snapshot["controls"] = {
            "can_pause": False,
            "can_resume": False,
            "can_cancel": j["status"] not in TERMINAL,
        }
        if service:
            live_experiments = build_live_experiments(service.root)
            live_timeline = build_live_timeline(
                service.root,
                experiments=live_experiments,
                swarm=None,
                swarm_imports=[],
                steering_records=[],
            )
        else:
            live_experiments = []
            live_timeline = []
        usage_details = (
            (snapshot.get("engine") or {}).get("usage_details")
            if isinstance(snapshot.get("engine"), dict)
            else None
        ) or {
            "by_role": {},
            "requests": 0,
            "cost_status": "unavailable",
            "cost_note": "Token counts only; check your provider for billing.",
        }
        live = {
            "status": j["status"],
            "mode": "hosted",
            "usage": j["usage"],
            "usage_details": usage_details,
            "remaining": max(0, j["deadline"] - time.time()) if j["deadline"] else None,
            "activity": j["summary"][:300],
            "swarm": None,
            "swarm_policy": {"enabled": False, "max_workers": None},
            "experiments": live_experiments,
            "timeline": live_timeline,
        }
        live["now"] = build_live_now(live, experiments=live_experiments, steering_records=[])
        return {
            "snapshot": snapshot,
            "report": {
                "status": j["status"],
                "experiments": service._all("experiments") if service else [],
                "reviews": service._all("reviews") if service else [],
            },
            "live": live,
            "steering": {"messages": [], "queued_count": 0},
            "results": j["summary"],
        }

    def study_experiment(self, identifier, experiment_id, owner):
        from ..study_status import read_study_experiment

        j = self.require_job(identifier, owner)
        service = self.service(j)
        if not service:
            raise LookupError("Experiment not found")
        try:
            return read_study_experiment(service.root, experiment_id)
        except FileNotFoundError as error:
            raise LookupError("Experiment not found") from error

    def artifact(self, identifier, relative, owner):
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
