"""Resource snapshotting and standalone host construction for CampaignKernel."""

from __future__ import annotations

import json
import os
import shutil
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .types import (
    RESOURCE_SNAPSHOT_DIRECTORY,
    RESOURCE_SNAPSHOT_RECORD,
    RUNTIME_SCHEMA_VERSION,
)

if TYPE_CHECKING:
    from .types import KernelHostProtocol

    _ResourcesBase = KernelHostProtocol
else:
    _ResourcesBase = object


class KernelResourcesMixin(_ResourcesBase):
    """Campaign target resolution, resource snapshotting, and standalone host builder."""

    @staticmethod
    def _resolve_target(
        *,
        workspace: str | Path | None,
        root: str | Path | None,
        output: str | Path | None,
        campaign: str | Path | None,
    ) -> Path:
        target: Path | None = None
        if campaign is not None:
            campaign_value = Path(campaign).expanduser()
            if campaign_value.is_absolute() or workspace is None:
                target = campaign_value.resolve()
            else:
                workspace_value = Path(workspace).expanduser().resolve()
                direct = workspace_value / campaign_value
                grouped = workspace_value / "campaigns" / campaign_value
                target = (
                    direct if direct.exists() or not grouped.exists() else grouped
                ).resolve()
        elif output is not None:
            target = Path(output).expanduser().resolve()
        elif root is not None:
            target = Path(root).expanduser().resolve()
        elif workspace is not None:
            target = Path(workspace).expanduser().resolve()
        if target is None:
            raise ValueError("CampaignKernel.open requires workspace or output")
        return target

    @staticmethod
    def _resource_file(root: Path) -> Path:
        return root / "kernel_resources.json"

    @classmethod
    def _load_resource_roots(cls, root: Path) -> dict[str, str | None]:
        path = cls._resource_file(root)
        if not path.exists():
            return {"skills_root": None, "capabilities_root": None}
        if path.is_symlink() or not path.is_file():
            raise ValueError("kernel resource configuration is not a regular file")
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as error:
            raise ValueError("invalid kernel resource configuration") from error
        if payload.get("schema_version") != RUNTIME_SCHEMA_VERSION:
            raise ValueError("unsupported kernel resource configuration schema")
        result: dict[str, str | None] = {}
        for key in ("skills_root", "capabilities_root"):
            value = payload.get(key)
            if value is not None:
                if not isinstance(value, str) or not value.strip():
                    raise ValueError(f"kernel resource {key} must be a path or null")
                resolved = Path(value).expanduser().resolve()
                if not resolved.is_dir():
                    raise ValueError(f"kernel resource {key} is unavailable: {resolved}")
                value = str(resolved)
            result[key] = value
        return result

    @staticmethod
    def _snapshot_default_resources(
        root: Path,
        *,
        skills: Any,
        capabilities: Any,
    ) -> tuple[Any, Any]:
        """Freeze repository resources before an immutable campaign starts."""

        from ..mvp_skills import MVPCapabilityRegistry, MVPSkillCatalog

        source_skills = getattr(skills, "root", None)
        source_capabilities = getattr(capabilities, "root", None)
        if source_skills is None or source_capabilities is None:
            raise ValueError("default kernel resources must have discovery roots")
        source_skills = Path(source_skills).resolve()
        source_capabilities = Path(source_capabilities).resolve()
        destination = root / RESOURCE_SNAPSHOT_DIRECTORY
        if destination.is_symlink():
            raise ValueError("kernel resource snapshot must not be a symlink")

        if not destination.exists():
            temporary = Path(
                tempfile.mkdtemp(
                    prefix=f".{RESOURCE_SNAPSHOT_DIRECTORY}.",
                    dir=root,
                )
            )
            try:
                skill_destination = temporary / "skills"
                skill_destination.mkdir()
                for manifest_path in sorted(source_skills.glob("*/manifest.json")):
                    skill_root = manifest_path.parent
                    shutil.copytree(
                        skill_root,
                        skill_destination / skill_root.name,
                    )
                capability_destination = temporary / "capabilities"
                capability_destination.mkdir()
                available_capabilities = {
                    descriptor["name"] for descriptor in capabilities.descriptors()
                }
                for config_path in sorted(source_capabilities.glob("*.json")):
                    if config_path.is_symlink() or not config_path.is_file():
                        raise ValueError("capability configuration must be a regular file")
                    payload = json.loads(config_path.read_text(encoding="utf-8"))
                    manifest = payload.get("manifest")
                    if not isinstance(manifest, Mapping) or not isinstance(
                        manifest.get("name"), str
                    ):
                        raise ValueError("capability configuration has no manifest name")
                    if manifest["name"] not in available_capabilities:
                        continue
                    shutil.copy2(
                        config_path,
                        capability_destination / config_path.name,
                    )
                    references = [payload.get("runtime_root")]
                    mounts = payload.get("read_only_mounts") or {}
                    if not isinstance(mounts, Mapping):
                        raise ValueError("capability read_only_mounts must be an object")
                    references.extend(mounts.values())
                    for reference in references:
                        if not isinstance(reference, str) or not reference:
                            continue
                        relative = Path(reference)
                        if relative.is_absolute():
                            continue
                        source = (source_capabilities / relative).resolve()
                        if not source.is_dir():
                            raise ValueError(f"capability resource is unavailable: {source}")
                        link = Path(os.path.abspath(capability_destination / relative))
                        if not link.is_relative_to(temporary):
                            raise ValueError("relative capability resource escapes its snapshot")
                        link.parent.mkdir(parents=True, exist_ok=True)
                        if link.exists() or link.is_symlink():
                            if not link.is_symlink() or link.resolve() != source:
                                raise ValueError("capability snapshot references conflict")
                            continue
                        link.symlink_to(source, target_is_directory=True)
                candidate_skills = MVPSkillCatalog.discover(temporary / "skills")
                candidate_capabilities = MVPCapabilityRegistry.discover(
                    temporary / "capabilities",
                    ignore_unavailable=False,
                )
                if candidate_skills.hashes != skills.hashes:
                    raise ValueError("kernel skill snapshot identity does not match its source")
                if candidate_capabilities.hashes != capabilities.hashes:
                    raise ValueError(
                        "kernel capability snapshot identity does not match its source"
                    )
                (temporary / RESOURCE_SNAPSHOT_RECORD).write_text(
                    json.dumps(
                        {
                            "schema_version": RUNTIME_SCHEMA_VERSION,
                            "skill_hashes": candidate_skills.hashes,
                            "capability_hashes": candidate_capabilities.hashes,
                        },
                        indent=2,
                        sort_keys=True,
                    )
                    + "\n",
                    encoding="utf-8",
                )
                os.replace(temporary, destination)
            except BaseException:
                shutil.rmtree(temporary, ignore_errors=True)
                raise
        if not destination.is_dir() or destination.resolve() != destination:
            raise ValueError("kernel resource snapshot is not a regular directory")

        frozen_skills = MVPSkillCatalog.discover(destination / "skills")
        frozen_capabilities = MVPCapabilityRegistry.discover(
            destination / "capabilities",
            ignore_unavailable=False,
        )
        record_path = destination / RESOURCE_SNAPSHOT_RECORD
        if record_path.is_symlink() or not record_path.is_file():
            raise ValueError("kernel resource snapshot has no identity record")
        try:
            record = json.loads(record_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as error:
            raise ValueError("kernel resource snapshot identity is invalid") from error
        if (
            record.get("schema_version") != RUNTIME_SCHEMA_VERSION
            or record.get("skill_hashes") != frozen_skills.hashes
            or record.get("capability_hashes") != frozen_capabilities.hashes
        ):
            raise ValueError("kernel resource snapshot identity changed")
        return frozen_skills, frozen_capabilities

    def _prepare_host_resources(self) -> None:
        """Install a campaign-pinned catalog before manifest validation."""

        root = self._campaign_root
        if root is None:
            return
        from ..mvp_skills import MVPCapabilityRegistry, MVPSkillCatalog

        resource_path = self._resource_file(root)
        if resource_path.exists():
            recorded = self._load_resource_roots(root)
            skills = getattr(self.host, "skills", None)
            capabilities = getattr(self.host, "capabilities", None)
            if recorded["skills_root"] is not None:
                skills = MVPSkillCatalog.discover(recorded["skills_root"])
            if recorded["capabilities_root"] is not None:
                capabilities = MVPCapabilityRegistry.discover(
                    recorded["capabilities_root"],
                    ignore_unavailable=False,
                )
            if skills is not None:
                self.host.skills = skills
            if capabilities is not None:
                self.host.capabilities = capabilities
                sandbox = getattr(self.host, "sandbox", None)
                if sandbox is not None:
                    sandbox.capabilities = capabilities
            self.host._kernel_resource_roots = recorded
            return
        if isinstance(getattr(self.host, "_kernel_resource_roots", None), Mapping):
            return
        skills = getattr(self.host, "skills", None)
        capabilities = getattr(self.host, "capabilities", None)
        if getattr(skills, "root", None) is None or getattr(capabilities, "root", None) is None:
            return
        frozen_skills, frozen_capabilities = self._snapshot_default_resources(
            root,
            skills=skills,
            capabilities=capabilities,
        )
        self.host.skills = frozen_skills
        self.host.capabilities = frozen_capabilities
        sandbox = getattr(self.host, "sandbox", None)
        if sandbox is not None:
            sandbox.capabilities = frozen_capabilities
        self.host._kernel_resource_roots = {
            "skills_root": str(frozen_skills.root),
            "capabilities_root": str(frozen_capabilities.root),
        }

    def _persist_resource_roots(self) -> None:
        root = self._campaign_root
        if root is None:
            return
        raw = getattr(self.host, "_kernel_resource_roots", None)
        if not isinstance(raw, Mapping):
            raw = {
                "skills_root": getattr(getattr(self.host, "skills", None), "root", None),
                "capabilities_root": getattr(
                    getattr(self.host, "capabilities", None), "root", None
                ),
            }
        payload: dict[str, Any] = {"schema_version": RUNTIME_SCHEMA_VERSION}
        for key in ("skills_root", "capabilities_root"):
            value = raw.get(key)
            if value is not None:
                path = Path(value).expanduser().resolve()
                if not path.is_dir():
                    raise ValueError(f"kernel resource {key} is unavailable: {path}")
                value = str(path)
            payload[key] = value
        path = self._resource_file(root)
        if path.exists():
            existing = self._load_resource_roots(root)
            if existing != {key: payload[key] for key in ("skills_root", "capabilities_root")}:
                raise ValueError("kernel resource roots changed after campaign initialization")
            return
        self._atomic_json_write(path, payload)

    @staticmethod
    def _build_standalone_host(
        *,
        workspace: str | Path | None,
        root: str | Path | None,
        output: str | Path | None,
        campaign: str | Path | None,
        hypothesis: str | None,
        config: Any | Mapping[str, Any] | None,
        skills: Any | None,
        capabilities: Any | None,
        literature_search: Any | None,
        guided_commissioning: Any | None = None,
    ) -> Any:
        """Construct the compatibility host used by a model-free kernel."""

        from ..mvp_agent import BubblewrapSandbox, MVPAgentConfig, MVPAgentRunner
        from ..mvp_launch import load_launch_request
        from ..mvp_skills import discover_builtin_mvp_resources

        target = KernelResourcesMixin._resolve_target(
            workspace=workspace,
            root=root,
            output=output,
            campaign=campaign,
        )
        target.mkdir(parents=True, exist_ok=True)
        recorded_resources = KernelResourcesMixin._load_resource_roots(target)
        selected_skills_root = (
            str(Path(skills).expanduser().resolve())
            if isinstance(skills, (str, Path))
            else recorded_resources["skills_root"]
        )
        selected_capabilities_root = (
            str(Path(capabilities).expanduser().resolve())
            if isinstance(capabilities, (str, Path))
            else recorded_resources["capabilities_root"]
        )
        launch = load_launch_request(target)
        manifest: dict[str, Any] = {}
        manifest_path = target / "mvp_manifest.json"
        if manifest_path.is_file():
            manifest = json.loads(manifest_path.read_text())

        launch_config: MVPAgentConfig | None = None
        manifest_config: MVPAgentConfig | None = None
        if launch is not None:
            if hypothesis is not None and hypothesis != launch.hypothesis:
                raise ValueError("supplied hypothesis does not match the immutable operator launch")
            selected_hypothesis = launch.hypothesis
            selected_instruction = launch.instruction
            launch_config = MVPAgentConfig(
                max_iterations=launch.max_iterations,
                max_wall_seconds=launch.max_wall_seconds,
                max_command_seconds=launch.max_command_seconds,
                max_workspace_bytes=launch.max_workspace_mb * 1024 * 1024,
                max_file_bytes=launch.max_file_mb * 1024 * 1024,
                max_memory_bytes=launch.max_memory_mb * 1024 * 1024,
                max_tool_output_chars=launch.max_tool_output_chars,
                command_heartbeat_seconds=launch.command_heartbeat_seconds,
                recent_full_turns=launch.recent_full_turns,
                max_model_retries=launch.max_model_retries,
                model_failover_after=launch.model_failover_after,
            )
            if skills is None and launch.skills_directory:
                from ..mvp_skills import MVPSkillCatalog

                skills = MVPSkillCatalog.discover(launch.skills_directory)
                selected_skills_root = str(Path(launch.skills_directory).expanduser().resolve())
            if capabilities is None and launch.capability_directory:
                from ..mvp_skills import MVPCapabilityRegistry

                capabilities = MVPCapabilityRegistry.discover(
                    launch.capability_directory,
                    ignore_unavailable=False,
                )
                selected_capabilities_root = str(
                    Path(launch.capability_directory).expanduser().resolve()
                )
        else:
            selected_hypothesis = hypothesis or manifest.get("hypothesis")
            selected_instruction = manifest.get("campaign_instruction")
            if manifest.get("config"):
                manifest_config = MVPAgentConfig.model_validate(manifest["config"])
        if not isinstance(selected_hypothesis, str) or not selected_hypothesis.strip():
            raise ValueError(
                "model-free CampaignKernel.open requires a hypothesis in launch.json, "
                "mvp_manifest.json, or the hypothesis argument"
            )
        if isinstance(config, MVPAgentConfig):
            resolved_config = config
        elif isinstance(config, Mapping):
            resolved_config = MVPAgentConfig.model_validate(config)
        else:
            resolved_config = launch_config or manifest_config or MVPAgentConfig()

        builtin_skills, builtin_capabilities = discover_builtin_mvp_resources()
        if (
            not KernelResourcesMixin._resource_file(target).exists()
            and skills is None
            and capabilities is None
            and selected_skills_root is None
            and selected_capabilities_root is None
        ):
            builtin_skills, builtin_capabilities = (
                KernelResourcesMixin._snapshot_default_resources(
                    target,
                    skills=builtin_skills,
                    capabilities=builtin_capabilities,
                )
            )
            selected_skills_root = str(builtin_skills.root)
            selected_capabilities_root = str(builtin_capabilities.root)
        if skills is None and selected_skills_root is not None:
            from ..mvp_skills import MVPSkillCatalog

            skills = MVPSkillCatalog.discover(selected_skills_root)
        if capabilities is None and selected_capabilities_root is not None:
            from ..mvp_skills import MVPCapabilityRegistry

            capabilities = MVPCapabilityRegistry.discover(
                selected_capabilities_root,
                ignore_unavailable=False,
            )
        if isinstance(skills, (str, Path)):
            from ..mvp_skills import MVPSkillCatalog

            skills = MVPSkillCatalog.discover(skills)
        if isinstance(capabilities, (str, Path)):
            from ..mvp_skills import MVPCapabilityRegistry

            capabilities = MVPCapabilityRegistry.discover(capabilities)
        if selected_skills_root is None:
            discovery_root = getattr(skills, "root", None)
            if discovery_root is not None:
                selected_skills_root = str(Path(discovery_root).resolve())
        if selected_capabilities_root is None:
            discovery_root = getattr(capabilities, "root", None)
            if discovery_root is not None:
                selected_capabilities_root = str(Path(discovery_root).resolve())
        skills = skills or builtin_skills
        capabilities = capabilities or builtin_capabilities

        guided = guided_commissioning
        saved_guided = target / "guided_commissioning_input" / "package.json"
        if guided is None and saved_guided.exists():
            from ..mvp_guidance import MVPGuidedCommissioningPackage

            guided = MVPGuidedCommissioningPackage.read(saved_guided)
        if launch is not None and launch.guided_commission:
            from ..mvp_guidance import MVPGuidedCommissioningPackage

            guided = MVPGuidedCommissioningPackage.read(launch.guided_commission)

        if literature_search is None:
            recorded_identity = (manifest.get("literature_search") or {}).get("identity")
            if isinstance(recorded_identity, dict):
                if recorded_identity.get("name") == "public-literature-search":
                    from ..literature import PublicLiteratureSearchClient

                    literature_search = PublicLiteratureSearchClient(
                        timeout_seconds=(
                            launch.literature_search_timeout_seconds
                            if launch is not None
                            else 20.0
                        )
                    )
                else:

                    class _RecordedSearch:
                        identity = recorded_identity

                        def search(self, **_kwargs: Any) -> Any:
                            raise RuntimeError(
                                "the recorded literature provider is unavailable "
                                "to this model-free worker"
                            )

                    literature_search = _RecordedSearch()
            elif not manifest_path.exists():
                from ..literature import PublicLiteratureSearchClient

                literature_search = PublicLiteratureSearchClient(
                    timeout_seconds=(
                        launch.literature_search_timeout_seconds if launch is not None else 20.0
                    )
                )

        class _NoModelCompletion:
            def complete(self, *_args: Any, **_kwargs: Any) -> Any:
                raise RuntimeError(
                    "model-free CampaignKernel has no completion client; use execute"
                )

        sandbox = BubblewrapSandbox(target / "workspace", resolved_config, capabilities)
        runner: Any = MVPAgentRunner(
            hypothesis=selected_hypothesis,
            campaign_instruction=selected_instruction,
            output_directory=target,
            completion_client=_NoModelCompletion(),
            sandbox=sandbox,
            config=resolved_config,
            skills=skills,
            capabilities=capabilities,
            guided_commissioning=guided,
            literature_search=literature_search,
        )
        runner._external_prompt_owner = launch is None
        runner._kernel_resource_roots = {
            "skills_root": selected_skills_root,
            "capabilities_root": selected_capabilities_root,
        }
        return runner
