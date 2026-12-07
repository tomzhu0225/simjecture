"""Framework-independent application layer for the local Simjecture web UI."""

from __future__ import annotations

import mimetypes
import os
import threading
from collections.abc import Iterator
from contextlib import suppress
from pathlib import Path, PurePosixPath
from typing import Any

from ..mvp_launch import (
    ReasoningEngine,
    materialize_operator_input,
    start_managed_campaign,
)
from ..mvp_monitor import MVPRunMonitor, contained_path
from .errors import (
    API_SCHEMA_VERSION,
    IMAGE_SUFFIXES,
    MAX_ARTIFACT_BYTES,
    MAX_CAMPAIGNS,
    MAX_ENGINE_ACTIVITY_BYTES,
    MAX_ENGINE_ACTIVITY_EVENTS,
    TEXT_SUFFIXES,
    VISIBLE_RECORDS,
    ArtifactResource,
    WebApplicationError,
)
from .projections import (
    build_campaign_snapshot,
    execution_label,
    execution_status,
)
from .projections import (
    engine_projection as _engine_projection,
)
from .projections import (
    is_live as _is_live,
)
from .registry import (
    CampaignRegistry,
    is_contained_without_symlinks,
    iter_verified_project_studies,
)
from .registry import (
    reject_symlink_path as _reject_symlink_path,
)
from .revisions import (
    campaign_display_name,
    display_path,
    latest_campaign_mtime,
)
from .revisions import (
    compute_revision as _revision,
)
from .study_controls import (
    control_study_swarm,
    execute_campaign_control,
    extend_study_budget,
    launch_new_campaign,
    update_study_limits,
)


class SimjectureWebApplication:
    """Project campaigns and execute the small set of reviewed operator controls."""

    def __init__(
        self,
        *,
        initial_run: str | Path | None = None,
        scan_roots: tuple[str | Path, ...] = (),
        runs_root: str | Path = "artifacts",
        allow_mutations: bool = True,
        default_engine: ReasoningEngine = "native",
    ) -> None:
        roots = scan_roots or (Path.cwd() / "artifacts", Path.cwd() / "demos")
        self.registry = CampaignRegistry(initial_run=initial_run, scan_roots=roots)
        self.runs_root = Path(runs_root).expanduser().resolve()
        self.allow_mutations = allow_mutations
        if default_engine != "native":
            raise ValueError(
                "Unsupported engine; only the native research workflow is supported."
            )
        self.default_engine = default_engine
        self._monitors: dict[str, MVPRunMonitor] = {}
        self._lock = threading.RLock()
        from ..workspace_projects import DEFAULT_SPACE, WorkspaceDirectory

        self.session_pool: Any = None
        if self.allow_mutations and os.environ.get("SIMJECTURE_PERSISTENT_SESSIONS", "1") != "0":
            from ..session_pool import WorkspaceSessionPool

            self.session_pool = WorkspaceSessionPool()

        class _PooledWorkspaceDirectory(WorkspaceDirectory):
            def __init__(self, runs_root: Path, pool: Any) -> None:
                super().__init__(runs_root)
                self._pool = pool

            def open(self, space: str = DEFAULT_SPACE) -> Any:
                ws = super().open(space)
                if (
                    self._pool is not None
                    and not getattr(ws, "hosted", False)
                    and hasattr(ws, "enable_session_pool")
                ):
                    ws.enable_session_pool(self._pool)
                return ws

        self.workspaces: Any = _PooledWorkspaceDirectory(self.runs_root, self.session_pool)
        self.workspace = self.workspaces.open()
        for project in self.all_conversations():
            for _study, root in self._iter_verified_project_studies(project):
                with suppress(OSError, ValueError):
                    self.registry.register(root)

    def close(self) -> None:
        """Shut down shared warm agent sessions cleanly."""
        pool = getattr(self, "session_pool", None)
        if pool is not None:
            with suppress(Exception):
                pool.shutdown()

    def study_limits(self, token: str | None, payload: dict[str, Any]) -> dict[str, Any]:
        self._require_mutations()
        root = self.resolve_campaign(token)
        return update_study_limits(root, payload)

    def study_swarm_control(self, token: str | None, payload: dict[str, Any]) -> dict[str, Any]:
        self._require_mutations()
        if not isinstance(token, str) or not token:
            raise WebApplicationError("campaign is required", status=400)
        root = self.resolve_campaign(token)
        return control_study_swarm(root, payload)

    def extend_study(self, token: str | None, payload: dict[str, Any]) -> dict[str, Any]:
        self._require_mutations()
        root = self.resolve_campaign(token)
        return extend_study_budget(root, payload)

    def _iter_verified_project_studies(
        self, project: Any
    ) -> Iterator[tuple[dict[str, Any], Path]]:
        allowed_external_roots = tuple(dict.fromkeys((*self.registry.scan_roots, self.runs_root)))
        return iter_verified_project_studies(
            project, allowed_external_roots=allowed_external_roots
        )

    def all_conversations(self) -> list[dict[str, Any]]:
        return [p for workspace in self.workspaces.all() for p in workspace.projects()]

    def resolve_campaign(self, token: str | None) -> Path:
        """Include workspace studies launched by an agent in another process."""
        if not isinstance(token, str):
            raise WebApplicationError("unknown campaign", status=404)
        with self._lock:
            try:
                return self.registry.resolve(token)
            except WebApplicationError:
                for project in self.all_conversations():
                    for study, root in self._iter_verified_project_studies(project):
                        if (
                            study.get("campaign") == token
                            and self.registry.token_for(root) == token
                        ):
                            self.registry.register(root)
                            return root
                raise

    def sync_cli_studies(self, workspace: Any = None) -> list[dict[str, Any]]:
        """Auto-attach eligible CLI-launched studies into a personal workspace conversation."""
        if not self.allow_mutations:
            return []
        target_ws = workspace or self.workspace
        attached: list[dict[str, Any]] = []
        with self._lock:
            self.registry.refresh()
            workspaces = list(self.workspaces.all())
            if target_ws not in workspaces:
                workspaces.append(target_ws)
            projects_roots: list[Path] = []
            existing_campaigns: set[str] = set()
            existing_roots: set[Path] = set()
            for ws in workspaces:
                projects_roots.append(ws.projects_root.resolve())
                for proj in ws.projects():
                    studies = proj.get("studies") if isinstance(proj, dict) else None
                    for study in studies if isinstance(studies, list) else []:
                        if not isinstance(study, dict):
                            continue
                        if isinstance(study.get("campaign"), str):
                            existing_campaigns.add(study["campaign"])
                        raw_path = study.get("path")
                        if isinstance(raw_path, str):
                            with suppress(OSError, ValueError):
                                existing_roots.add(Path(raw_path).resolve())
            allowed_roots = tuple(dict.fromkeys((*self.registry.scan_roots, self.runs_root)))
            symlink_tokens = self.registry.symlink_tokens
            for token, root in self.registry.items():
                if token in symlink_tokens or root.is_symlink() or not root.is_dir():
                    continue
                resolved = root.resolve()
                if not is_contained_without_symlinks(resolved, allowed_roots):
                    continue
                research_json = resolved / "research.json"
                launch_json = resolved / "study-launch.json"
                if (
                    research_json.is_symlink()
                    or not research_json.is_file()
                    or launch_json.is_symlink()
                    or not launch_json.is_file()
                ):
                    continue
                if any(
                    resolved.is_relative_to(pr)
                    and len(resolved.relative_to(pr).parts) >= 2
                    and resolved.relative_to(pr).parts[1] == "studies"
                    for pr in projects_roots
                ):
                    continue
                if token in existing_campaigns or resolved in existing_roots:
                    continue
                created = target_ws.attach_cli_study(token, resolved)
                if created is not None:
                    attached.append(created)
                    existing_campaigns.add(token)
                    existing_roots.add(resolved)
        return attached

    def study_experiment(self, campaign: str, experiment_id: str) -> dict[str, Any]:
        """Return bounded stdout/stderr console and metadata for one study experiment."""
        from ..study_status import read_study_experiment

        root = self.resolve_campaign(campaign)
        return read_study_experiment(root, experiment_id)

    def _revision(self, snapshot: Any, *, root: Path | None = None, live: Any = None) -> str:
        return _revision(snapshot, root=root, live=live)

    def workspace_context(self, token: str, root: Path) -> dict[str, Any] | None:
        for space in self.workspaces.list():
            context = self.workspaces.open(space["id"]).campaign_context(token, root)
            if context:
                return (
                    context if space["id"] == "personal" else context | {"workspace": space["id"]}
                )
        return None

    def maintain_workspaces(self, operation: str) -> None:
        for workspace in self.workspaces.all():
            getattr(workspace, operation)()

    @property
    def initial_campaign(self) -> str | None:
        if self.registry.initial_token is not None:
            return self.registry.initial_token
        campaigns = self.campaigns()
        return str(campaigns[0]["id"]) if campaigns else None

    def bootstrap(self) -> dict[str, Any]:
        campaigns = self.campaigns()
        selected = self.registry.initial_token
        if selected is None and campaigns:
            selected = str(campaigns[0]["id"])
        return {
            "schema_version": API_SCHEMA_VERSION,
            "product": "Simjecture",
            "allow_mutations": self.allow_mutations,
            "default_engine": self.default_engine,
            "default_mode": "minimal",
            "default_backend": os.environ.get("SIMJECTURE_DEFAULT_BACKEND", "codex-glm"),
            "default_model": os.environ.get("SIMJECTURE_DEFAULT_MODEL", ""),
            "default_execution_backend": os.environ.get(
                "SIMJECTURE_DEFAULT_EXECUTION_BACKEND", "bubblewrap"
            ),
            "default_capabilities": os.environ.get("SIMJECTURE_DEFAULT_CAPABILITIES", ""),
            "modes": ["minimal"],
            "selected_campaign": selected,
            "campaigns": campaigns,
        }

    def campaigns(self) -> list[dict[str, Any]]:
        with self._lock:
            self.registry.refresh()
            # Native/operator launches can add a study after the server starts.
            # Reconcile the same workspace records used during initialization.
            for project in self.all_conversations():
                for _study, root in self._iter_verified_project_studies(project):
                    with suppress(OSError, ValueError):
                        self.registry.register(root)
            cards: list[dict[str, Any]] = []
            for token, path in self.registry.items():
                try:
                    snapshot = self._monitor(token, path).snapshot()
                except (OSError, ValueError):
                    continue
                stamp = latest_campaign_mtime(path)
                live = _is_live(path)
                cards.append(
                    {
                        "id": token,
                        "campaign_id": snapshot.identity.campaign_id or path.name,
                        "display_name": campaign_display_name(snapshot, path),
                        "path": display_path(path),
                        "phase": snapshot.phase.value,
                        "phase_label": snapshot.phase_label,
                        "execution_status": execution_status(snapshot.phase, live),
                        "hypothesis": snapshot.identity.hypothesis,
                        "modified_at": stamp.isoformat() if stamp else None,
                    }
                )
            cards.sort(key=lambda item: item["modified_at"] or "", reverse=True)
            return cards

    def campaign_snapshot(
        self, token: str, *, status: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        with self._lock:
            root = self.resolve_campaign(token)
            return build_campaign_snapshot(
                token=token,
                root=root,
                monitor=self._monitor(token, root),
                allow_mutations=self.allow_mutations,
                workspace_context=self.workspace_context(token, root),
                status=status,
            )

    def create_campaign(self, payload: dict[str, Any]) -> dict[str, Any]:
        self._require_mutations()
        campaign_id, plan, campaign = launch_new_campaign(self.runs_root, payload)
        with self._lock:
            token = self.registry.register(plan.output_directory)
            self._monitors[token] = MVPRunMonitor(plan.output_directory)
        if self.allow_mutations:
            self.sync_cli_studies()
        return {
            "campaign": token,
            "campaign_id": campaign_id,
            "pid": campaign.identity.pid,
            "message": "campaign launched",
        }

    def execution(self, token: str, iteration: int) -> dict[str, Any]:
        """Return one bounded execution detail without bloating the live snapshot."""
        if iteration < 1:
            raise WebApplicationError("invalid execution iteration", status=400)
        with self._lock:
            root = self.resolve_campaign(token)
            snapshot = self._monitor(token, root).snapshot()
            execution = next(
                (item for item in snapshot.executions if item.iteration == iteration),
                None,
            )
            if execution is None:
                raise WebApplicationError("execution not found", status=404)
            payload = execution.model_dump(mode="json")
            payload["label"] = execution_label(execution.action_name, execution.capability)
            return {
                "schema_version": API_SCHEMA_VERSION,
                "campaign": token,
                "execution": payload,
            }

    def control(self, token: str, action: str) -> dict[str, Any]:
        self._require_mutations()
        root = self.resolve_campaign(token)
        return execute_campaign_control(root, action)

    def artifact(self, token: str, relative_path: str) -> ArtifactResource:
        root = self.resolve_campaign(token)
        normalized = PurePosixPath(relative_path)
        if (
            normalized.is_absolute()
            or ".." in normalized.parts
            or not normalized.parts
            or "\x00" in relative_path
        ):
            raise WebApplicationError("invalid artifact path", status=400)
        requested = root.joinpath(*normalized.parts)
        _reject_symlink_path(root, requested)
        path = contained_path(root, normalized)
        if path is None or not path.is_file():
            raise WebApplicationError("artifact not found", status=404)
        try:
            size = path.stat().st_size
        except OSError as error:
            raise WebApplicationError("artifact could not be read", status=404) from error
        content_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        if path.suffix.lower() in TEXT_SUFFIXES and content_type == "application/octet-stream":
            content_type = "text/plain; charset=utf-8"
        return ArtifactResource(path=path, content_type=content_type, size=size)

    def _monitor(self, token: str, path: Path) -> MVPRunMonitor:
        monitor = self._monitors.get(token)
        if monitor is None:
            monitor = MVPRunMonitor(path)
            self._monitors[token] = monitor
        return monitor

    def _require_mutations(self) -> None:
        if not self.allow_mutations:
            raise WebApplicationError("this web session is read-only", status=403)


__all__ = [
    "API_SCHEMA_VERSION",
    "ArtifactResource",
    "CampaignRegistry",
    "IMAGE_SUFFIXES",
    "MAX_ARTIFACT_BYTES",
    "MAX_CAMPAIGNS",
    "MAX_ENGINE_ACTIVITY_BYTES",
    "MAX_ENGINE_ACTIVITY_EVENTS",
    "SimjectureWebApplication",
    "TEXT_SUFFIXES",
    "VISIBLE_RECORDS",
    "WebApplicationError",
    "_engine_projection",
    "_is_live",
    "materialize_operator_input",
    "start_managed_campaign",
]
