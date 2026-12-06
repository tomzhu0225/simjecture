"""Hosted workspace bootstrap, tool catalogue, study briefs, and live snapshots."""

from __future__ import annotations

import math
from typing import TYPE_CHECKING, Any

from .native import registry
from .store import TERMINAL

if TYPE_CHECKING:
    from .workspace_policy import HostedWorkspaceHost

    class _StudiesBase(HostedWorkspaceHost):
        pass
else:

    class _StudiesBase:
        pass


class WorkspaceStudiesMixin(_StudiesBase):
    def bootstrap(self, owner: str, csrf: str, space: str = "personal") -> dict[str, Any]:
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
                "connect_folders": False,
                "external_access": False,
                "kinds": ["all", "conversations"],
            },
            **(
                {
                    "workspaces": organization.spaces(),
                    "workspace": space,
                    "collections": organization.collections(),
                }
                if organization.account
                else {}
            ),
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

    def tools(self) -> list[dict[str, Any]]:
        tools: list[dict[str, Any]] = []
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

    def enqueue(
        self,
        owner: str,
        mode: str,
        text: str,
        project: str,
        action: Any = None,
        references: Any = None,
    ) -> dict[str, Any]:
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

    def brief(self, p: dict[str, Any], values: dict[str, Any]) -> dict[str, Any]:
        if values.get("allow_solver_development") not in (None, False):
            raise self._forbid("Solver editing is not available in hosted workspaces.")
        if (
            values.get("swarm_enabled") not in (None, False)
            or values.get("max_swarm_workers") is not None
        ):
            raise self._forbid("Autonomous swarm workers are not available in hosted workspaces.")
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
            raise self._forbid("Compute and tool settings are fixed in hosted workspaces.")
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

    def projection(self, job: dict[str, Any]) -> dict[str, Any] | None:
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
        campaign_id = app.initial_campaign
        if campaign_id is None:
            return None
        snapshot = app.campaign_snapshot(campaign_id)
        if job.get("project"):
            project = self.store.project(job["project"])
            snapshot["workspace_context"] = {
                "project_id": project["id"],
                "project_name": project["name"],
            }
        return snapshot

    def campaigns(self, owner: str) -> list[dict[str, Any]]:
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

    def study(self, identifier: str, owner: str) -> dict[str, Any]:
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
        live: dict[str, Any] = {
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

    def study_experiment(self, identifier: str, experiment_id: str, owner: str) -> dict[str, Any]:
        from ..study_status import read_study_experiment

        j = self.require_job(identifier, owner)
        service = self.service(j)
        if not service:
            raise LookupError("Experiment not found")
        try:
            return read_study_experiment(service.root, experiment_id)
        except FileNotFoundError as error:
            raise LookupError("Experiment not found") from error
