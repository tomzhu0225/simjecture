"""Framework-independent application layer for the local Simjecture web UI."""

from __future__ import annotations

import hashlib
import json
import mimetypes
import os
import threading
import uuid
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Any

from ..mvp_launch import (
    ReasoningEngine,
    ResumeError,
    load_supervisor_record,
    materialize_operator_input,
    output_lock_is_held,
    prepare_resume,
    process_identity_matches,
    request_graceful_cancel,
    request_verified_pause,
    start_managed_campaign,
    validate_campaign_id,
)
from ..mvp_monitor import (
    MVPRunMonitor,
    RunPhase,
    TokenUsageSummary,
    contained_path,
    discover_recent_runs,
    format_age,
    format_bytes,
    format_duration,
    list_contained_artifacts,
    load_json_object,
)
from ..presentation import build_hypothesis_tree, build_validation_tree

API_SCHEMA_VERSION = "0.2.0"
MAX_CAMPAIGNS = 100
MAX_ARTIFACT_BYTES = 64 * 1024 * 1024
MAX_ENGINE_ACTIVITY_BYTES = 512 * 1024
MAX_ENGINE_ACTIVITY_EVENTS = 80
VISIBLE_RECORDS = frozenset(
    {
        "artifact_provenance.json",
        "claim_summary.md",
        "controller.log",
        "hypothesis_ledger.json",
        "mvp_manifest.json",
        "mvp_report.json",
        "research.json",
        "research_report.json",
        "finalization.json",
        "worker_wait.json",
        "study-mode.json",
        "RESULTS_INDEX.md",
        "STUDY_LEDGER.md",
        "project-brief.json",
    }
)
IMAGE_SUFFIXES = frozenset({".apng", ".gif", ".jpeg", ".jpg", ".png", ".svg", ".webp"})
TEXT_SUFFIXES = frozenset(
    {".csv", ".json", ".jsonl", ".log", ".md", ".py", ".txt", ".yaml", ".yml"}
)


class WebApplicationError(RuntimeError):
    """A safe operator-facing error returned by the local API."""

    def __init__(
        self, message: str, *, status: int = 400, payload: dict[str, Any] | None = None
    ) -> None:
        self.status = status
        self.payload = payload
        super().__init__(message)


@dataclass(frozen=True)
class ArtifactResource:
    path: Path
    content_type: str
    size: int


class CampaignRegistry:
    """Resolve opaque browser identifiers to explicitly discovered run roots."""

    def __init__(
        self,
        *,
        initial_run: str | Path | None,
        scan_roots: tuple[str | Path, ...],
    ) -> None:
        self._raw_scan_roots = tuple(Path(item).expanduser() for item in scan_roots)
        self.scan_roots = tuple(path.resolve() for path in self._raw_scan_roots)
        self._paths: dict[str, Path] = {}
        self._symlink_tokens: set[str] = set()
        self.initial_token: str | None = None
        if initial_run is not None:
            raw_initial = Path(initial_run).expanduser()
            if not raw_initial.is_dir():
                raise FileNotFoundError(f"run directory does not exist: {raw_initial}")
            self.initial_token = self.register(raw_initial)
        self.refresh()

    @staticmethod
    def token_for(path: Path) -> str:
        return hashlib.sha256(str(path.resolve()).encode()).hexdigest()[:20]

    @property
    def symlink_tokens(self) -> frozenset[str]:
        return frozenset(self._symlink_tokens)

    def _path_uses_symlink(self, raw: Path) -> bool:
        if raw.is_symlink():
            return True
        for base in (*self._raw_scan_roots, *self.scan_roots):
            try:
                rel = raw.relative_to(base)
            except ValueError:
                continue
            current = base
            for part in rel.parts:
                current = current / part
                if current.is_symlink():
                    return True
        return False

    def register(self, path: str | Path) -> str:
        raw = Path(path).expanduser()
        uses_symlink = self._path_uses_symlink(raw)
        resolved = raw.resolve()
        if not resolved.is_dir():
            raise FileNotFoundError(f"run directory does not exist: {resolved}")
        token = self.token_for(resolved)
        previous = self._paths.get(token)
        if previous is not None and previous != resolved:
            raise RuntimeError("campaign identifier collision")
        self._paths[token] = resolved
        if uses_symlink:
            self._symlink_tokens.add(token)
        return token

    def refresh(self) -> None:
        self._paths = {token: path for token, path in self._paths.items() if path.is_dir()}
        self._symlink_tokens &= set(self._paths)
        if self.initial_token not in self._paths:
            self.initial_token = None
        for recent in discover_recent_runs(self.scan_roots, limit=MAX_CAMPAIGNS):
            try:
                self.register(recent.run_directory)
            except OSError:
                continue

    def resolve(self, token: str) -> Path:
        try:
            return self._paths[token]
        except KeyError as error:
            raise WebApplicationError("unknown campaign", status=404) from error

    def items(self) -> tuple[tuple[str, Path], ...]:
        return tuple(self._paths.items())


class SimjectureWebApplication:
    """Project campaigns and execute the small set of reviewed operator controls."""

    def study_limits(self, token, payload):
        from ..research_budget import budget_status
        from ..research_limits import configure_limits, effective_swarm_limits

        self._require_mutations()
        root = self.resolve_campaign(token)
        result = configure_limits(
            root,
            payload.get("limits"),
            reason=payload.get("reason") or "Operator changed study settings",
        )
        swarm_limits = effective_swarm_limits(root)
        return result | dict(
            budget=budget_status(root)
            | dict(
                swarm_enabled=swarm_limits["enabled"],
                swarm_policy_cap=swarm_limits["policy_cap"],
            )
        )

    def study_swarm_control(self, token: str | None, payload: dict[str, Any]) -> dict[str, Any]:
        from ..research_service import ResearchService
        from ..research_swarm import read_swarm_status

        self._require_mutations()
        if not isinstance(token, str) or not token:
            raise WebApplicationError("campaign is required", status=400)
        root = self.resolve_campaign(token)
        if not (root / "research.json").is_file():
            raise WebApplicationError(
                "Swarm controls require an autonomous study.", status=409
            )
        action = payload.get("action")
        if not isinstance(action, str) or action not in {
            "stop_swarm",
            "stop_worker",
            "post_board",
        }:
            raise WebApplicationError("Unknown study swarm control action", status=400)
        raw_swarm_id = payload.get("swarm_id") if "swarm_id" in payload else payload.get("swarm")
        swarm_id = _optional_text({"swarm_id": raw_swarm_id}, "swarm_id", maximum=160)
        service = ResearchService(root)
        try:
            if action == "stop_swarm":
                reason = (
                    _optional_text(payload, "reason", maximum=2400)
                    or "Operator stopped swarm from web interface"
                )
                result = service.swarm_stop(
                    swarm_id=swarm_id,
                    reason=reason,
                    actor="operator",
                )
            elif action == "stop_worker":
                worker_id = _required_text(payload, "worker_id", maximum=160)
                reason = (
                    _optional_text(payload, "reason", maximum=2400)
                    or "Operator stopped swarm worker from web interface"
                )
                result = service.swarm_stop(
                    swarm_id=swarm_id,
                    worker_id=worker_id,
                    reason=reason,
                    actor="operator",
                )
            else:
                if not swarm_id:
                    raise WebApplicationError("swarm_id is required", status=400)
                message = _required_text(payload, "message", maximum=8000)
                recipient = _optional_text(payload, "recipient", maximum=120) or "all"
                result = service.swarm_post(
                    swarm_id,
                    message,
                    recipient=recipient,
                    kind="steering",
                    steer_live=bool(payload.get("steer_live", True)),
                    sender="operator",
                    sender_role="operator",
                )
        except WebApplicationError:
            raise
        except (ValueError, KeyError, OSError) as error:
            raise WebApplicationError(str(error), status=400) from error
        return dict(action=action, result=result, swarm=read_swarm_status(root))

    def extend_study(self, token, payload):
        from ..research_budget import budget_status, extend_budget

        self._require_mutations()
        root = self.resolve_campaign(token)
        if not (root / "research.json").exists():
            raise ValueError("Live budget extension requires an active autonomous study.")
        event = extend_budget(
            root,
            hours=payload.get("hours"),
            reason=payload.get("reason", ""),
            key=payload.get("request_key"),
            request_id=payload.get("request_id"),
            expected_deadline=payload.get("expected_deadline"),
        )
        return dict(extension=event, budget=budget_status(root))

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
            raise ValueError("Unsupported engine; only the native research workflow is supported.")
        self.default_engine = default_engine
        self._monitors: dict[str, MVPRunMonitor] = {}
        self._lock = threading.RLock()
        from ..workspace_projects import WorkspaceDirectory

        self.workspaces = WorkspaceDirectory(self.runs_root)
        self.workspace = self.workspaces.open()
        for project in self.all_conversations():
            for _study, root in self._iter_verified_project_studies(project):
                with suppress(OSError, ValueError):
                    self.registry.register(root)

    def _iter_verified_project_studies(self, project: Any):
        """Yield verified ``(study, resolved_root)`` pairs with containment and symlink checks."""
        if not isinstance(project, dict):
            return
        raw_project_path = project.get("path")
        if not isinstance(raw_project_path, str) or not raw_project_path:
            return
        project_path = Path(raw_project_path)
        if project_path.is_symlink():
            return
        try:
            studies_root = project_path.resolve() / "studies"
        except (OSError, RuntimeError):
            return
        studies = project.get("studies")
        if not isinstance(studies, list):
            return
        allowed_external_roots = tuple(dict.fromkeys((*self.registry.scan_roots, self.runs_root)))
        for study in studies:
            if not isinstance(study, dict):
                continue
            raw_path = study.get("path")
            if not isinstance(raw_path, str) or not raw_path or "\x00" in raw_path:
                continue
            raw_root = Path(raw_path)
            if raw_root.is_symlink():
                continue
            try:
                root = raw_root.resolve()
            except (OSError, RuntimeError):
                continue
            if not root.is_dir():
                continue
            in_studies = False
            if (
                not studies_root.is_symlink()
                and root.is_relative_to(studies_root)
                and root != studies_root
            ):
                rel = None
                for base in (studies_root, project_path / "studies"):
                    try:
                        rel = raw_root.relative_to(base)
                        break
                    except ValueError:
                        continue
                if rel is not None:
                    cur = studies_root
                    has_sym = False
                    for part in rel.parts:
                        cur = cur / part
                        if cur.is_symlink():
                            has_sym = True
                            break
                    in_studies = not has_sym
            verified_external = (
                project.get("cli_attached") is True
                and study.get("external_cli") is True
                and _is_contained_without_symlinks(root, allowed_external_roots)
                and (root / "research.json").is_file()
                and not (root / "research.json").is_symlink()
                and (root / "study-launch.json").is_file()
                and not (root / "study-launch.json").is_symlink()
            )
            if in_studies or verified_external:
                yield study, root

    def all_conversations(self):
        return [p for workspace in self.workspaces.all() for p in workspace.projects()]

    def resolve_campaign(self, token):
        """Include workspace studies launched by an agent in another process."""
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
                if not _is_contained_without_symlinks(resolved, allowed_roots):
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

    def workspace_context(self, token, root):
        for space in self.workspaces.list():
            context = self.workspaces.open(space["id"]).campaign_context(token, root)
            if context:
                return (
                    context if space["id"] == "personal" else context | {"workspace": space["id"]}
                )
        return None

    def maintain_workspaces(self, operation):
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
                stamp = _latest_campaign_mtime(path)
                live = _is_live(path)
                cards.append(
                    {
                        "id": token,
                        "campaign_id": snapshot.identity.campaign_id or path.name,
                        "display_name": _campaign_display_name(snapshot, path),
                        "path": _display_path(path),
                        "phase": snapshot.phase.value,
                        "phase_label": snapshot.phase_label,
                        "execution_status": _execution_status(snapshot.phase, live),
                        "hypothesis": snapshot.identity.hypothesis,
                        "modified_at": stamp.isoformat() if stamp else None,
                    }
                )
            cards.sort(key=lambda item: item["modified_at"] or "", reverse=True)
            return cards

    def campaign_snapshot(self, token: str) -> dict[str, Any]:
        with self._lock:
            root = self.resolve_campaign(token)
            snapshot = self._monitor(token, root).snapshot()
            live = _is_live(root)
            raw_claims = _raw_claims(root)
            claim_details = _claim_details(raw_claims, root=root)
            scientific_rows = build_hypothesis_tree(snapshot.claims)
            scientific_ids = {row.claim.id for row in scientific_rows}
            scientific_nodes = [
                {
                    **row.claim.model_dump(mode="json"),
                    "depth": row.depth,
                    "orphaned": row.orphaned,
                }
                for row in scientific_rows
            ]
            scientific_edges = [
                {
                    "source": row.claim.parent_id,
                    "target": row.claim.id,
                    "relation": row.claim.relation,
                }
                for row in scientific_rows
                if row.claim.parent_id in scientific_ids
            ]
            supporting_rows_by_owner = {
                claim_id: build_validation_tree(snapshot.claims, claim_id)
                for claim_id in scientific_ids
            }
            claim_graph_nodes = [{**node, "owner_id": node["id"]} for node in scientific_nodes]
            claim_graph_edges = list(scientific_edges)
            for owner_id, rows in supporting_rows_by_owner.items():
                supporting_ids = {row.claim.id for row in rows}
                for row in rows:
                    claim_graph_nodes.append(
                        {
                            **row.claim.model_dump(mode="json"),
                            "depth": row.depth,
                            "orphaned": row.orphaned,
                            "owner_id": owner_id,
                        }
                    )
                    source = (
                        row.claim.parent_id if row.claim.parent_id in supporting_ids else owner_id
                    )
                    claim_graph_edges.append(
                        {
                            "source": source,
                            "target": row.claim.id,
                            "relation": row.claim.relation,
                        }
                    )
            commissioning = _commissioning_projection(
                claim_graph_nodes,
                claim_details=claim_details,
                guided=_guided_commissioning_projection(root),
            )
            artifacts = _artifact_index(root, raw_claims=raw_claims)
            controls = _control_capabilities(root, phase=snapshot.phase, live=live)
            if not self.allow_mutations:
                controls = {
                    "can_pause": False,
                    "can_resume": False,
                    "can_cancel": False,
                    "read_only_reason": "this web session is read-only",
                }
            revision = _revision(snapshot, root=root, live=live)
            payload = snapshot.model_dump(mode="json")
            payload["identity"]["run_directory"] = _display_path(root)
            payload["execution_status"] = _execution_status(snapshot.phase, live)
            payload["process_live"] = live
            return {
                "schema_version": API_SCHEMA_VERSION,
                "campaign": token,
                "workspace_context": self.workspace_context(token, root),
                "display_name": _campaign_display_name(snapshot, root),
                "revision": revision,
                "snapshot": payload,
                "claim_graph": {"nodes": claim_graph_nodes, "edges": claim_graph_edges},
                "claim_details": claim_details,
                "commissioning": commissioning,
                "engine": _engine_projection(root, token_usage=snapshot.token_usage),
                "executions": _execution_projection(snapshot),
                "artifacts": artifacts,
                "controls": controls,
                "formatted": {
                    "elapsed": format_duration(snapshot.elapsed_wall_seconds),
                    "workspace": format_bytes(snapshot.workspace_bytes),
                    "heartbeat_age": (
                        format_age(snapshot.latest_heartbeat.age_seconds)
                        if snapshot.latest_heartbeat
                        else None
                    ),
                },
            }

    def create_campaign(self, payload: dict[str, Any]) -> dict[str, Any]:
        self._require_mutations()
        hypothesis = _required_text(payload, "hypothesis", maximum=20_000)
        instruction = _optional_text(payload, "instruction", maximum=20_000)
        supplied_id = _optional_text(payload, "campaign_id", maximum=128)
        try:
            campaign_id = validate_campaign_id(supplied_id or _default_campaign_id())
            from ..study_launch import NativeStudyRequest

            mode = payload.get("mode", "minimal")
            from ..mvp_launch import REMOVED_WORKFLOW_MESSAGE

            backend = payload.get("backend") or "codex-glm"
            if (
                mode != "minimal"
                or backend in ["dsh", "api"]
                or payload.get("engine", "native") != "native"
            ):
                raise ValueError(REMOVED_WORKFLOW_MESSAGE)
            max_swarm_workers = payload.get("max_swarm_workers")
            if max_swarm_workers == "":
                max_swarm_workers = None
            extra = dict(
                mode=mode,
                execution_backend=payload.get("execution_backend", "bubblewrap"),
                backend=backend,
                model=payload.get("model") or None,
                agent_executable=payload.get("agent_executable") or None,
                provider_config=payload.get("provider_config") or None,
                reasoning_effort=payload.get("reasoning_effort") or None,
                judge_model=payload.get("judge_model") or None,
                judge_backend=payload.get("judge_backend") or None,
                judge_executable=payload.get("judge_executable") or None,
                judge_provider_config=payload.get("judge_provider_config") or None,
                judge_reasoning_effort=payload.get("judge_reasoning_effort") or None,
                director_model=payload.get("director_model") or None,
                director_reasoning_effort=payload.get("director_reasoning_effort") or None,
                director_enabled=True
                if payload.get("director_enabled") is None
                else payload.get("director_enabled"),
                swarm_enabled=True
                if payload.get("swarm_enabled") is None
                else payload.get("swarm_enabled"),
                max_swarm_workers=max_swarm_workers,
                allow_solver_development=payload.get("allow_solver_development", True),
                max_experiment_bytes=payload.get("max_experiment_bytes"),
                max_total_bytes=payload.get("max_total_bytes"),
                report_reserve_seconds=payload.get("report_reserve_seconds"),
            )
            request = NativeStudyRequest(
                **extra,
                hypothesis=hypothesis,
                instruction=instruction,
                capability_directory=_optional_text(payload, "capability_directory", maximum=4096)
                or "auto",
                campaign_id=campaign_id,
                output_directory=str(self.runs_root / campaign_id),
                max_wall_seconds=_bounded_float(payload, "max_wall_seconds", 21_600, 1, 604_800),
                max_command_seconds=_bounded_float(payload, "max_command_seconds", 600, 1, 86_400),
                max_workspace_mb=_bounded_int(payload, "max_workspace_mb", 512, 1, 1_048_576),
                max_memory_mb=_bounded_int(payload, "max_memory_mb", 4096, 1, 1_048_576),
                engine="native",
            )
        except ValueError as error:
            raise WebApplicationError(str(error), status=400) from error
        try:
            plan = materialize_operator_input(request)
            campaign = start_managed_campaign(plan)
        except Exception as error:
            raise WebApplicationError(str(error), status=409) from error
        campaign.close()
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
            payload["label"] = _execution_label(
                execution.action_name,
                execution.capability,
            )
            return {
                "schema_version": API_SCHEMA_VERSION,
                "campaign": token,
                "execution": payload,
            }

    def control(self, token: str, action: str) -> dict[str, Any]:
        self._require_mutations()
        root = self.resolve_campaign(token)
        if action == "assess-report":
            from ..research_service import ResearchService

            if not (root / "research.json").is_file() or not _is_live(root):
                raise WebApplicationError(
                    "Report assessment requires a running study.", status=409
                )
            try:
                request = ResearchService(root).assess_report(
                    reason="Operator requested report assessment in the monitor"
                )
            except (OSError, ValueError) as error:
                raise WebApplicationError(str(error), status=409) from error
            return {
                "message": "Independent report assessment " + request["status"],
                "request": request,
            }
        if action == "pause":
            message = request_verified_pause(root, source="web")
            if not message.startswith("pause requested"):
                raise WebApplicationError(message, status=409)
            return {"message": message}
        if action == "resume":
            try:
                plan = prepare_resume(root)
                campaign = start_managed_campaign(plan)
            except ResumeError as error:
                raise WebApplicationError(str(error), status=409) from error
            except Exception as error:
                raise WebApplicationError(str(error), status=500) from error
            campaign.close()
            return {
                "message": "Study resumed.",
                "pid": campaign.identity.pid,
            }
        if action == "cancel":
            identity = load_supervisor_record(root)
            if identity is None or not process_identity_matches(identity):
                raise WebApplicationError(
                    "No running campaign process to cancel.",
                    status=409,
                )
            message = request_graceful_cancel(identity)
            return {"message": message}
        raise WebApplicationError("unknown control action", status=404)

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


def _raw_claims(root: Path) -> list[dict[str, Any]]:
    if (root / "research.json").exists():
        from ..study_status import minimal_snapshot, read, study_status

        status = study_status(root)
        experiments = {
            e["id"]: e for e in status.get("raw_experiments", status["experiments"])
        }
        rows = []
        for claim in minimal_snapshot(root).claims:
            row = claim.model_dump(mode="json")
            if claim.id != "root":
                commitment = read(root / "commitments" / (claim.id + ".json"))
                row["rationale"] = commitment.get("rationale")
            row["evidence"] = []
            for review in status["reviews"]:
                if review.get("claim") != claim.id:
                    continue
                for identifier in review.get("experiments", []):
                    experiment = experiments.get(identifier, {})
                    for output in experiment.get("outputs", []):
                        row["evidence"].append(
                            dict(
                                path=f"experiments/{identifier}/workspace/{output}",
                                note=review.get("conclusion"),
                                observation_sufficient=(
                                    review.get("verdict", {}).get("decision") == "approved"
                                ),
                            )
                        )
            rows.append(row)
        return rows
    ledger = load_json_object(root / "hypothesis_ledger.json")
    if ledger and isinstance(ledger.get("claims"), list):
        return [item for item in ledger["claims"] if isinstance(item, dict)]
    report = load_json_object(root / "mvp_report.json")
    if report and isinstance(report.get("claim_ledger"), dict):
        claims = report["claim_ledger"].get("claims")
        if isinstance(claims, list):
            return [item for item in claims if isinstance(item, dict)]
    return []


def _claim_details(raw_claims: list[dict[str, Any]], *, root: Path) -> dict[str, Any]:
    details: dict[str, Any] = {}
    for raw in raw_claims:
        claim_id = raw.get("id")
        if not isinstance(claim_id, str) or not claim_id:
            continue
        evidence = []
        for entry in raw.get("evidence") or []:
            if not isinstance(entry, dict):
                continue
            enriched = dict(entry)
            path = entry.get("path")
            if isinstance(path, str):
                enriched["artifact_path"] = _resolve_evidence_path(root, path)
            evidence.append(enriched)
        details[claim_id] = {
            "id": claim_id,
            "statement": str(raw.get("statement") or ""),
            "kind": raw.get("kind"),
            "relation": raw.get("relation"),
            "parent_id": raw.get("parent_id"),
            "status": str(raw.get("status") or "open"),
            "rationale": raw.get("rationale"),
            "closed_reason": raw.get("closed_reason"),
            "created_iteration": raw.get("created_iteration"),
            "updated_iteration": raw.get("updated_iteration"),
            "evidence_contracts": [
                item for item in raw.get("evidence_contracts") or [] if isinstance(item, dict)
            ],
            "evidence": evidence,
        }
    return details


def _guided_commissioning_projection(root: Path) -> dict[str, Any]:
    payload = load_json_object(root / "guided_commissioning.json")
    if not payload:
        return {"available": False}
    limitations = payload.get("limitations")
    return {
        "available": bool(payload.get("available", True)),
        "name": payload.get("name"),
        "description": payload.get("description"),
        "policy": payload.get("policy"),
        "capability": payload.get("capability"),
        "program_path": payload.get("program_path"),
        "protocol_path": payload.get("protocol_path"),
        "operator_validation": payload.get("operator_validation"),
        "limitations": (
            [str(item) for item in limitations if isinstance(item, str)]
            if isinstance(limitations, list)
            else []
        ),
        "package_sha256": payload.get("package_sha256"),
    }


def _commissioning_projection(
    claim_nodes: list[dict[str, Any]],
    *,
    claim_details: dict[str, Any],
    guided: dict[str, Any],
) -> dict[str, Any]:
    """Project capability commissioning without inventing a fifth claim kind."""

    scientific = [node for node in claim_nodes if node.get("kind") == "scientific"]
    instrument_by_parent: dict[str, list[dict[str, Any]]] = {}
    for node in claim_nodes:
        if node.get("kind") == "instrument" and node.get("relation") == "instrument_of":
            parent_id = node.get("parent_id")
            if isinstance(parent_id, str):
                instrument_by_parent.setdefault(parent_id, []).append(node)

    candidates: list[tuple[dict[str, Any], list[dict[str, Any]], int]] = []
    for node in scientific:
        details = claim_details.get(str(node.get("id")), {})
        binding_count = _execution_binding_count(details.get("evidence_contracts"))
        instruments = instrument_by_parent.get(str(node.get("id")), [])
        if instruments or binding_count:
            candidates.append((node, instruments, binding_count))

    if guided.get("available") and not candidates and scientific:
        root = next((node for node in scientific if node.get("id") == "claim_root"), scientific[0])
        candidates.append((root, [], 0))

    guided_owner = next(
        (str(node.get("id")) for node, instruments, _count in candidates if instruments),
        str(candidates[0][0].get("id")) if candidates else None,
    )
    stages = []
    for node, instruments, binding_count in candidates:
        scientific_id = str(node.get("id"))
        statuses = [str(item.get("status") or "open") for item in instruments]
        stages.append(
            {
                "id": f"stage_commissioning_{scientific_id}",
                "node_type": "stage",
                "stage": "commissioning",
                "kind": "stage",
                "scientific_claim_id": scientific_id,
                "owner_id": scientific_id,
                "claim_ids": [str(item["id"]) for item in instruments],
                "binding_count": binding_count,
                "guided_available": bool(guided.get("available")) and scientific_id == guided_owner,
                "status": _commissioning_status(statuses, binding_count=binding_count),
            }
        )
    return {"guided": guided, "stages": stages}


def _execution_binding_count(contracts: Any) -> int:
    if not isinstance(contracts, list):
        return 0
    identities: set[tuple[str, str]] = set()
    for contract in contracts:
        if not isinstance(contract, dict):
            continue
        bindings = [contract.get("execution_binding")]
        additional = contract.get("additional_execution_bindings")
        if isinstance(additional, list):
            bindings.extend(additional)
        for binding in bindings:
            if not isinstance(binding, dict):
                continue
            capability = binding.get("capability")
            program = binding.get("program_path")
            if isinstance(capability, str) and isinstance(program, str):
                identities.add((capability, program))
    return len(identities)


def _engine_projection(
    root: Path,
    *,
    token_usage: TokenUsageSummary | None = None,
) -> dict[str, Any]:
    if (root / "study-launch.json").exists() or (root / "research.json").exists():
        from ..study_status import study_status

        status = study_status(root)
        return dict(
            name=status["backend"],
            mode=status["mode"],
            model=status["model"],
            status=status["status"],
            activity=[],
            token_usage=_empty_engine_usage(),
            usage_available=status["usage_available"],
            execution_backend=status["execution_backend"],
            provider_retry_count=status["provider_retry_count"],
            provider_wait_seconds=status["provider_wait_seconds"],
            failed_provider_turn_seconds=status["failed_provider_turn_seconds"],
            provider_error_category=status["provider_error_category"],
            provider_attention=status["provider_attention"],
            usage_details=status["usage_details"],
            instrument_requirement=status["instrument_requirement"],
            receipt_progress=status.get("receipt_progress", []),
            finalization=status.get("finalization", {}),
            budget_control=status.get("budget_control", {}),
            report_assessments=status.get("report_assessments", []),
            worker_wait=status.get("worker_wait", {}),
            swarm=status.get("swarm", {}),
            swarm_policy=status.get("swarm_policy", {}),
            director_policy=status.get("director_policy", {}),
            director_route=status.get("director_route", {}),
            background_review=status.get("background_review"),
            director_decisions=status.get("director_decisions", []),
            resource_limits=status.get("resource_limits", {}),
            resource_policy=status.get("resource_policy", {}),
            registration=status.get("registration", {}),
            solver_development=status.get("solver_development", {}),
            director_next_review_at=status.get("director_next_review_at"),
            director_deferred_count=status.get("director_deferred_count", 0),
            live_experiments=status.get("live_experiments", []),
            execution_costs=status.get("execution_costs", []),
            diagnostic_errors=status.get("diagnostic_errors", {}),
            recorded_error=status.get("recorded_error"),
            recorded_status=status.get("recorded_status"),
            stopped_with_remaining_seconds=status.get("stopped_with_remaining_seconds"),
            remaining_seconds=status["remaining"],
            current_activity=status["activity"],
        )
    launch = _safe_operator_json(root, "launch.json")
    name = str(launch.get("engine") or "native")
    if name != "dsh":
        return {
            "name": "native",
            "status": "running" if _is_live(root) else "idle",
            "session_id": None,
            "activity": [],
            "token_usage": _empty_engine_usage(),
        }
    state = _safe_operator_json(root, "dsh_state.json")
    activity = _read_engine_activity(root)
    return {
        "name": "dsh",
        "status": str(state.get("status") or ("running" if _is_live(root) else "idle")),
        "session_id": launch.get("dsh_session_id"),
        "provider": state.get("provider"),
        "model": state.get("model"),
        "resumed": state.get("resumed") is True,
        "recovered_fresh": state.get("recovered_fresh") is True,
        "turn_reason": state.get("turn_reason"),
        "activity": activity,
        "token_usage": (
            _engine_usage_from_snapshot(token_usage)
            if token_usage is not None
            else _engine_token_usage(activity)
        ),
    }


def _safe_operator_json(root: Path, name: str) -> dict[str, Any]:
    path = root / "operator_input" / name
    if path.is_symlink():
        return {}
    try:
        resolved = path.resolve(strict=True)
    except (OSError, FileNotFoundError):
        return {}
    if not resolved.is_relative_to(root) or not resolved.is_file():
        return {}
    return load_json_object(resolved)


def _read_engine_activity(root: Path) -> list[dict[str, Any]]:
    path = root / "operator_input" / "dsh_activity.jsonl"
    if path.is_symlink():
        return []
    try:
        resolved = path.resolve(strict=True)
        if not resolved.is_relative_to(root) or not resolved.is_file():
            return []
        size = resolved.stat().st_size
        with resolved.open("rb") as handle:
            handle.seek(max(0, size - MAX_ENGINE_ACTIVITY_BYTES))
            raw = handle.read(MAX_ENGINE_ACTIVITY_BYTES)
    except OSError:
        return []
    if size > MAX_ENGINE_ACTIVITY_BYTES:
        _, _, raw = raw.partition(b"\n")
    events: list[dict[str, Any]] = []
    for line in raw.splitlines():
        try:
            payload = json.loads(line)
        except (json.JSONDecodeError, UnicodeDecodeError):
            continue
        if isinstance(payload, dict):
            events.append(payload)
    return events[-MAX_ENGINE_ACTIVITY_EVENTS:]


def _empty_engine_usage() -> dict[str, int]:
    return {
        "input_tokens": 0,
        "output_tokens": 0,
        "reasoning_tokens": 0,
        "cached_tokens": 0,
        "total_tokens": 0,
        "turns": 0,
    }


def _engine_usage_from_snapshot(usage: TokenUsageSummary) -> dict[str, int]:
    return {
        "input_tokens": usage.prompt_tokens,
        "output_tokens": usage.completion_tokens,
        "reasoning_tokens": usage.reasoning_tokens,
        "cached_tokens": usage.cached_tokens,
        "total_tokens": usage.total_tokens,
        "turns": usage.turns,
    }


def _engine_token_usage(activity: list[dict[str, Any]]) -> dict[str, int]:
    result = _empty_engine_usage()
    for event in activity:
        usage = event.get("usage")
        if not isinstance(usage, dict):
            continue
        input_tokens = _nonnegative_int(usage.get("inputTokens"))
        output_tokens = _nonnegative_int(usage.get("outputTokens"))
        cached_tokens = _nonnegative_int(usage.get("cacheReadTokens")) + _nonnegative_int(
            usage.get("cacheWriteTokens")
        )
        reasoning_tokens = _nonnegative_int(usage.get("reasoningTokens"))
        result["input_tokens"] += input_tokens
        result["output_tokens"] += output_tokens
        result["cached_tokens"] += cached_tokens
        result["reasoning_tokens"] += reasoning_tokens
        result["total_tokens"] += input_tokens + output_tokens + cached_tokens
        if event.get("kind") == "model" and event.get("status") == "responded":
            result["turns"] += 1
    return result


def _nonnegative_int(value: Any) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else 0


def _commissioning_status(statuses: list[str], *, binding_count: int) -> str:
    if any(status == "open" for status in statuses):
        return "open"
    if statuses and all(status == "supported" for status in statuses):
        return "supported"
    for status in ("instrument_limited", "unresolved", "weakened", "falsified"):
        if status in statuses:
            return status
    return "open" if binding_count else "available"


def _resolve_evidence_path(root: Path, value: str) -> str | None:
    relative = PurePosixPath(value)
    if relative.is_absolute() or ".." in relative.parts or "\x00" in value:
        return None
    candidates = (relative, PurePosixPath("workspace") / relative)
    for candidate in candidates:
        try:
            path = contained_path(root, candidate)
        except (OSError, ValueError):
            continue
        if path is not None and path.is_file():
            return candidate.as_posix()
    return None


def _artifact_index(root: Path, *, raw_claims: list[dict[str, Any]]) -> list[dict[str, Any]]:
    claimed_by: dict[str, list[str]] = {}
    for claim in raw_claims:
        claim_id = claim.get("id")
        if not isinstance(claim_id, str):
            continue
        for evidence in claim.get("evidence") or []:
            if not isinstance(evidence, dict) or not isinstance(evidence.get("path"), str):
                continue
            path = _resolve_evidence_path(root, evidence["path"])
            if path:
                claimed_by.setdefault(path, []).append(claim_id)
    results: list[dict[str, Any]] = []
    for artifact in list_contained_artifacts(root, max_entries=600):
        relative = artifact.relative_path
        if artifact.kind != "file":
            continue
        if not (
            relative.startswith(
                (
                    "workspace/",
                    "research/",
                    "experiments/",
                    "commitments/",
                    "reviews/",
                    "report_reviews/",
                    "report_requests/",
                    "artifact_indexes/",
                    "swarm_results/",
                )
            )
            or relative in VISIBLE_RECORDS
        ):
            continue
        if "/__pycache__/" in relative or "/." in relative:
            continue
        suffix = Path(relative).suffix.lower()
        if suffix in IMAGE_SUFFIXES:
            preview = "image"
        elif suffix in TEXT_SUFFIXES and artifact.bytes <= 2 * 1024 * 1024:
            preview = "text"
        else:
            preview = "download"
        results.append(
            {
                "path": relative,
                "name": Path(relative).name,
                "bytes": artifact.bytes,
                "size_label": format_bytes(artifact.bytes),
                "preview": preview,
                "category": "workspace" if relative.startswith("workspace/") else "record",
                "claimed_by": sorted(set(claimed_by.get(relative, []))),
            }
        )
    results.sort(
        key=lambda item: (
            0 if item["claimed_by"] else 1,
            0 if item["preview"] == "image" else 1,
            item["path"],
        )
    )
    return results


def _execution_projection(snapshot: Any) -> dict[str, Any]:
    """Project bounded compute history as selectable runs, never fake progress."""

    ordered = []
    for execution in snapshot.executions:
        item = execution.model_dump(mode="json")
        console_excerpt = item.pop("console_excerpt")
        item["console_available"] = bool(console_excerpt)
        item["label"] = _execution_label(
            execution.action_name,
            execution.capability,
        )
        ordered.append(item)
    status_counts: dict[str, int] = {}
    for item in ordered:
        status = str(item["status"])
        status_counts[status] = status_counts.get(status, 0) + 1
    return {
        "items": ordered,
        "total": snapshot.execution_total,
        "visible": len(ordered),
        "truncated": snapshot.execution_total > len(ordered),
        "status_counts": status_counts,
        "active_id": next(
            (item["id"] for item in ordered if item["status"] == "running"),
            ordered[0]["id"] if ordered else None,
        ),
        "progress_semantics": "state_and_heartbeat",
    }


def _execution_label(action_name: str, capability: str | None) -> str:
    if capability:
        return capability
    if action_name == "run_python":
        return "Python calculation"
    if action_name == "author_and_run_capability":
        return "Authored capability run"
    return "Capability run"


def _control_capabilities(root: Path, *, phase: RunPhase, live: bool) -> dict[str, Any]:
    terminal = phase in {RunPhase.COMPLETED, RunPhase.CANCELLED, RunPhase.BUDGET_EXHAUSTED}
    launch = (root / "study-launch.json").is_file() and (root / "research.json").is_file()
    return {
        "can_pause": live and phase is not RunPhase.PAUSED,
        "can_resume": not live and not terminal and launch,
        "can_cancel": live,
        "can_assess_report": live
        and (root / "research.json").is_file()
        and (root / "research/RESULTS.md").is_file(),
        "read_only_reason": None,
    }


def _execution_status(phase: RunPhase, live: bool) -> str:
    if live:
        return "running"
    if phase is RunPhase.PAUSED:
        return "paused"
    if phase in {
        RunPhase.COMPLETED,
        RunPhase.CANCELLED,
        RunPhase.PROVIDER_FAILED,
        RunPhase.BUDGET_EXHAUSTED,
    }:
        return "terminal"
    return "inactive"


def _is_live(root: Path) -> bool:
    identity = load_supervisor_record(root)
    if identity and process_identity_matches(identity):
        return True
    # Direct ``simjecture mvp`` runs do not have a web/TUI supervisor record,
    # but they hold the same verified output lock for their entire lifetime.
    return output_lock_is_held(root)


def _scan_dir_revision(directory: Path, pattern: str = "*.json") -> str:
    if directory.is_symlink() or not directory.is_dir():
        return "-"
    count = 0
    latest = 0
    total_size = 0
    for entry in directory.glob(pattern):
        if entry.is_symlink():
            continue
        with suppress(OSError):
            st = entry.stat()
            count += 1
            total_size += st.st_size
            if st.st_mtime_ns > latest:
                latest = st.st_mtime_ns
    return f"{count}:{latest}:{total_size}"


def _revision(snapshot: Any, *, root: Path | None = None, live: Any = None) -> str:
    pieces: list[str] = []
    if isinstance(snapshot, dict):
        inner = snapshot.get("snapshot") if isinstance(snapshot.get("snapshot"), dict) else {}
        pieces.extend(
            [
                str(snapshot.get("revision") or ""),
                str(inner.get("phase") or ""),
                str(inner.get("execution_status") or ""),
            ]
        )
    elif snapshot is not None:
        pieces.extend(
            [
                str(snapshot.transcript_cursor.inode),
                str(snapshot.transcript_cursor.offset),
                snapshot.phase.value,
            ]
        )
    if isinstance(live, dict):
        pieces.extend(
            [
                str(live.get("status") or ""),
                str(live.get("round") or ""),
                str(live.get("activity") or ""),
                str(len(live.get("experiments") or [])),
                str(len(live.get("timeline") or [])),
            ]
        )
    else:
        pieces.append(str(live))
    if root is None:
        return hashlib.sha256("|".join(pieces).encode()).hexdigest()[:20]
    for name in (
        "hypothesis_ledger.json",
        "mvp_report.json",
        "research_report.json",
        "research.json",
        "budget_requests",
        "supervisor/state.json",
        "worker_wait.json",
        "finalization.json",
        "report_requests",
        "operating_limits.json",
        "swarm_workers",
        "swarms",
        "operator_input/control.json",
        "operator_input/dsh_activity.jsonl",
        "operator_input/dsh_state.json",
        "operator_steering/delivery.json",
    ):
        path = root / name
        if path.is_symlink():
            pieces.append("-")
            continue
        try:
            st = path.stat()
            pieces.append(f"{st.st_mtime_ns}:{st.st_size}")
        except OSError:
            pieces.append("-")
    swarms_dir = root / "swarms"
    if swarms_dir.is_dir() and not swarms_dir.is_symlink():
        for swarm_path in sorted(swarms_dir.iterdir()):
            if not swarm_path.is_dir() or swarm_path.is_symlink():
                continue
            for inner in ("swarm.json", "board.jsonl", "control.json"):
                target = swarm_path / inner
                if target.is_symlink():
                    pieces.append(f"{swarm_path.name}/{inner}:-")
                    continue
                try:
                    st = target.stat()
                    pieces.append(f"{swarm_path.name}/{inner}:{st.st_mtime_ns}:{st.st_size}")
                except OSError:
                    pieces.append(f"{swarm_path.name}/{inner}:-")
    pieces.append("swarm_workers:" + _scan_dir_revision(root / "swarm_workers", "*.json"))
    pieces.append("experiments:" + _scan_dir_revision(root / "experiments", "*.json"))
    exp_dir = root / "experiments"
    if exp_dir.is_dir() and not exp_dir.is_symlink():
        log_count = log_latest = log_size = 0
        for child in exp_dir.iterdir():
            if child.is_symlink() or not child.is_dir():
                continue
            for log_name in ("stdout.log", "stderr.log"):
                log_path = child / log_name
                if log_path.is_symlink():
                    continue
                with suppress(OSError):
                    st = log_path.stat()
                    log_count += 1
                    log_size += st.st_size
                    if st.st_mtime_ns > log_latest:
                        log_latest = st.st_mtime_ns
        pieces.append(f"exp_logs:{log_count}:{log_latest}:{log_size}")
    pieces.append("director:" + _scan_dir_revision(root / "director", "*.json"))
    pieces.append("director_acks:" + _scan_dir_revision(root / "director-acks", "*.json"))
    pieces.append("reviews:" + _scan_dir_revision(root / "reviews", "*.json"))
    pieces.append(
        "steering_msgs:" + _scan_dir_revision(root / "operator_steering" / "messages", "*.json")
    )
    pieces.append("swarm_imports:" + _scan_dir_revision(root / "swarm_imports", "*.json"))
    if (root / "study-launch.json").exists():
        from ..study_status import supervisor_directory

        with suppress(OSError):
            st = (supervisor_directory(root) / "state.json").stat()
            pieces.append(f"{st.st_mtime_ns}:{st.st_size}")
    return hashlib.sha256("|".join(pieces).encode()).hexdigest()[:20]


def _latest_campaign_mtime(root: Path) -> datetime | None:
    newest: int | None = None
    for name in (
        "mvp_report.json",
        "research.json",
        "research_report.json",
        "supervisor/state.json",
        "hypothesis_ledger.json",
        "transcript.jsonl",
        "mvp_manifest.json",
        "operator_input/launch.json",
        "operator_input/dsh_activity.jsonl",
        "operator_input/dsh_state.json",
    ):
        try:
            stamp = (root / name).stat().st_mtime_ns
        except OSError:
            continue
        newest = stamp if newest is None else max(newest, stamp)
    if newest is None:
        return None
    return datetime.fromtimestamp(newest / 1_000_000_000, UTC)


def _campaign_display_name(snapshot: Any, root: Path) -> str:
    campaign_id = snapshot.identity.campaign_id or root.name
    if root.name == "record" and not (root / "operator_input" / "launch.json").is_file():
        return root.parent.name.replace("_", " ")
    return str(campaign_id)


def _display_path(path: Path) -> str:
    try:
        relative = path.resolve().relative_to(Path.cwd().resolve())
    except ValueError:
        return path.name
    return relative.as_posix() or "."


def _is_contained_without_symlinks(target: Path, allowed_roots: tuple[Path, ...]) -> bool:
    for base in allowed_roots:
        try:
            rel = target.relative_to(base)
        except ValueError:
            continue
        if any(part.startswith(".") for part in rel.parts):
            continue
        current = base
        has_symlink = False
        for part in rel.parts:
            current = current / part
            if current.is_symlink():
                has_symlink = True
                break
        if not has_symlink:
            return True
    return False


def _reject_symlink_path(root: Path, requested: Path) -> None:
    current = requested
    while current != root:
        if current.is_symlink():
            raise WebApplicationError("symbolic-link artifacts are not served", status=403)
        if root not in current.parents:
            raise WebApplicationError("invalid artifact path", status=400)
        current = current.parent


def _required_text(payload: dict[str, Any], key: str, *, maximum: int) -> str:
    value = payload.get(key)
    if not isinstance(value, str) or not value.strip():
        raise WebApplicationError(f"{key} is required")
    if len(value) > maximum:
        raise WebApplicationError(f"{key} exceeds {maximum} characters")
    return value.strip()


def _optional_text(payload: dict[str, Any], key: str, *, maximum: int) -> str | None:
    value = payload.get(key)
    if value is None or value == "":
        return None
    if not isinstance(value, str):
        raise WebApplicationError(f"{key} must be text")
    if len(value) > maximum:
        raise WebApplicationError(f"{key} exceeds {maximum} characters")
    stripped = value.strip()
    return stripped or None


def _bounded_float(
    payload: dict[str, Any], key: str, default: float, minimum: float, maximum: float
) -> float:
    value = payload.get(key, default)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise WebApplicationError(f"{key} must be a number")
    converted = float(value)
    if not minimum <= converted <= maximum:
        raise WebApplicationError(f"{key} must be between {minimum:g} and {maximum:g}")
    return converted


def _bounded_int(
    payload: dict[str, Any], key: str, default: int, minimum: int, maximum: int
) -> int:
    value = payload.get(key, default)
    if isinstance(value, bool) or not isinstance(value, int):
        raise WebApplicationError(f"{key} must be an integer")
    if not minimum <= value <= maximum:
        raise WebApplicationError(f"{key} must be between {minimum} and {maximum}")
    return value


def _default_campaign_id() -> str:
    timestamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
    return f"campaign-{timestamp}-{uuid.uuid4().hex[:6]}"


__all__ = [
    "API_SCHEMA_VERSION",
    "ArtifactResource",
    "SimjectureWebApplication",
    "WebApplicationError",
]
