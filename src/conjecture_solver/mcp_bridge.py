"""Stateful MCP bridge connecting scientific tool calls to CampaignKernel."""

from __future__ import annotations

import hashlib
import importlib
import json
from collections.abc import Awaitable, Callable, Mapping
from pathlib import Path
from typing import Any

from .mcp_projections import _project_claims, _project_snapshot
from .mcp_schemas import TOOL_SCHEMAS, tool_definitions, validate_tool_arguments
from .mcp_types import (
    _UNSET,
    BridgeConfig,
    CampaignKernelProtocol,
    MCPBridgeError,
    MCPInputError,
    _await_result,
    _bound_result,
    _filtered_kwargs,
    _read_hypothesis_file,
    _signature_parameters,
)

_ToolHandler = Callable[["CampaignMCPBridge", dict[str, Any]], Awaitable[Any]]
_UNBOUNDED_TOOLS = frozenset({"read_workspace_image"})


class CampaignMCPBridge:
    """Expose one campaign kernel through explicit scientific MCP tools."""

    def __init__(
        self,
        kernel: CampaignKernelProtocol | Any | None = None,
        *,
        config: BridgeConfig | None = None,
        kernel_factory: Callable[..., Any] | None = None,
    ) -> None:
        self.config = config or BridgeConfig.from_environment()
        self._kernel = kernel
        self._kernel_factory = kernel_factory
        self._opening: Awaitable[Any] | None = None
        self._startup_snapshot: Any = _UNSET
        self._lifetime_lock: Any | None = None

    @property
    def kernel_loaded(self) -> bool:
        return self._kernel is not None

    @classmethod
    def from_environment(
        cls,
        *,
        kernel: CampaignKernelProtocol | Any | None = None,
        kernel_factory: Callable[..., Any] | None = None,
    ) -> CampaignMCPBridge:
        return cls(
            kernel,
            config=BridgeConfig.from_environment(),
            kernel_factory=kernel_factory,
        )

    async def _ensure_kernel(self) -> Any:
        if self._kernel is not None:
            return self._kernel
        if self._opening is not None:
            self._kernel = await self._opening
            self._opening = None
            return self._kernel
        self._opening = self._open_kernel()
        try:
            self._kernel = await self._opening
            return self._kernel
        finally:
            self._opening = None

    async def startup(self) -> Any:
        """Open the campaign and validate its first snapshot before MCP I/O.

        DSH treats a successful MCP handshake as permission to start a
        scientific session.  Opening a kernel lazily from the first tool call
        would therefore let a broken campaign appear healthy until after the
        model had already started planning.  The stdio entry point calls this
        method before creating the transport; direct embedders can call it as
        an explicit readiness check as well.
        """

        if self._startup_snapshot is not _UNSET:
            return self._startup_snapshot
        try:
            self._acquire_lifetime_lock()
            await self._ensure_kernel()
            snapshot = await self._kernel_method("snapshot")
            bounded = _bound_result(snapshot, self.config.max_output_chars)
        except MCPBridgeError:
            self.shutdown()
            raise
        except Exception as error:
            self.shutdown()
            raise MCPBridgeError(f"CampaignKernel startup/open/snapshot failed: {error}") from error
        self._startup_snapshot = bounded
        return bounded

    def _acquire_lifetime_lock(self) -> None:
        """Own the campaign for the complete root MCP process lifetime.

        The short campaign writer flock serializes durable commits, but it
        cannot make two long-lived hosts' in-memory ledgers coherent.  The
        existing runner lock is therefore also the supervisor lease shared by
        the legacy CLI runner and a root MCP bridge.  Detached kernel workers
        do not construct this bridge and remain deliberately exempt.
        """

        if self._lifetime_lock is not None:
            return
        from .mvp_launch import MVPOutputLock, RunAlreadyActiveError

        target = self._campaign_candidates()[0]
        lock = MVPOutputLock(target)
        try:
            lock.__enter__()
        except RunAlreadyActiveError as error:
            raise MCPBridgeError(
                f"cannot attach MCP bridge to an active campaign: {target}: {error}"
            ) from error
        self._lifetime_lock = lock

    def shutdown(self) -> None:
        """Release the root campaign ownership lease, if held."""

        lock, self._lifetime_lock = self._lifetime_lock, None
        if lock is not None:
            lock.__exit__(None, None, None)

    def _campaign_candidates(self) -> tuple[Path, ...]:
        candidates: list[Path] = []
        if self.config.campaign:
            campaign = Path(self.config.campaign).expanduser()
            if campaign.is_absolute():
                target = campaign.resolve()
            else:
                direct = self.config.workspace / campaign
                grouped = self.config.workspace / "campaigns" / campaign
                target = (direct if direct.exists() or not grouped.exists() else grouped).resolve()
            candidates.append(target)
        else:
            candidates.append(self.config.workspace)
        unique: list[Path] = []
        for candidate in candidates:
            resolved = candidate.expanduser().resolve()
            if resolved not in unique:
                unique.append(resolved)
        return tuple(unique)

    @staticmethod
    def _launch_hypothesis(candidate: Path) -> str | None:
        """Read and verify the operator launch contract when one exists."""

        launch_path = candidate / "operator_input" / "launch.json"
        if not launch_path.is_file():
            return None
        try:
            payload = json.loads(launch_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as error:
            raise MCPBridgeError(
                f"cannot validate operator launch record {launch_path}: {error}"
            ) from error
        if not isinstance(payload, Mapping):
            raise MCPBridgeError(f"operator launch record is not an object: {launch_path}")
        hypothesis_name = payload.get("hypothesis_file", "hypothesis.txt")
        if hypothesis_name != "hypothesis.txt":
            raise MCPBridgeError("operator launch record must use operator_input/hypothesis.txt")
        hypothesis_path = candidate / "operator_input" / "hypothesis.txt"
        try:
            hypothesis = hypothesis_path.read_text(encoding="utf-8")
        except OSError as error:
            raise MCPBridgeError(
                f"cannot read operator hypothesis {hypothesis_path}: {error}"
            ) from error
        expected_hash = payload.get("hypothesis_sha256")
        actual_hash = hashlib.sha256(hypothesis.encode()).hexdigest()
        if expected_hash != actual_hash:
            raise MCPBridgeError(
                "operator launch record hypothesis identity does not match "
                "operator_input/hypothesis.txt"
            )
        canonical = hypothesis.strip()
        if not canonical:
            raise MCPBridgeError(f"operator hypothesis is empty: {hypothesis_path}")
        return canonical

    def _host_hypothesis(self) -> str | None:
        """Read a host-owned hypothesis and protect an existing root identity."""

        requested = (
            _read_hypothesis_file(self.config.hypothesis_file)
            if self.config.hypothesis_file is not None
            else None
        )
        existing: str | None = None
        for candidate in self._campaign_candidates():
            launch_hypothesis = self._launch_hypothesis(candidate)
            if launch_hypothesis is not None:
                if existing is not None and launch_hypothesis != existing:
                    raise MCPBridgeError(
                        "operator launch and MVP manifest contain different root hypotheses"
                    )
                existing = launch_hypothesis
            manifest_path = candidate / "mvp_manifest.json"
            if not manifest_path.is_file():
                continue
            try:
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as error:
                raise MCPBridgeError(
                    f"cannot validate existing campaign manifest {manifest_path}: {error}"
                ) from error
            value = manifest.get("hypothesis")
            if not isinstance(value, str) or not value.strip():
                raise MCPBridgeError(
                    f"existing campaign manifest has no valid hypothesis: {manifest_path}"
                )
            if existing is not None and value != existing:
                raise MCPBridgeError(
                    "operator launch and MVP manifest contain different root hypotheses"
                )
            existing = value
        if existing is not None and requested is not None and requested != existing:
            raise MCPBridgeError(
                "SIMJECTURE_HYPOTHESIS_FILE does not exactly match the existing "
                "campaign root hypothesis"
            )
        return existing or requested

    async def _open_kernel(self) -> Any:
        hypothesis = self._host_hypothesis()
        if self._kernel_factory is not None:
            factory = self._kernel_factory
            candidates = {
                "config": self.config,
                "workspace": self.config.workspace,
                "root": self.config.workspace,
                "campaign": self.config.campaign,
                "campaign_id": self.config.campaign,
                "hypothesis": hypothesis,
            }
            kwargs = _filtered_kwargs(factory, candidates)
            parameters, has_kwargs = _signature_parameters(factory)
            if parameters or has_kwargs:
                result = factory(**kwargs)
            else:
                result = factory(self.config.workspace)
            return await _await_result(result)

        try:
            module = importlib.import_module("conjecture_solver.campaign_kernel")
            kernel_type = module.CampaignKernel
        except (ImportError, AttributeError) as error:
            raise MCPBridgeError(
                "CampaignKernel is unavailable; install the campaign runtime."
            ) from error
        opener = getattr(kernel_type, "open", None)
        if opener is None:
            raise MCPBridgeError(
                "CampaignKernel.open(...) is required by the MCP bridge; "
                "the installed kernel is an older host adapter"
            )
        candidates = {
            "config": self.config,
            "workspace": self.config.workspace,
            "root": self.config.workspace,
            "project_root": self.config.workspace,
            "campaign": self.config.campaign,
            "campaign_id": self.config.campaign,
            "hypothesis": hypothesis,
            "output": self.config.campaign,
            "output_dir": self.config.campaign,
            "capabilities": self.config.capabilities,
            "capabilities_root": self.config.capabilities,
            "skills": self.config.skills,
            "skills_root": self.config.skills,
        }
        kwargs = _filtered_kwargs(opener, candidates)
        try:
            result = opener(**kwargs)
        except TypeError as error:
            # A small compatibility fallback handles early fakes whose open
            # method accepted only a positional workspace path.  Do not retry
            # when the signature clearly accepted named arguments: in that case
            # a TypeError is an actual kernel setup error.
            parameters, has_kwargs = _signature_parameters(opener)
            if parameters and not has_kwargs and kwargs:
                raise error
            result = opener(self.config.workspace)
        return await _await_result(result)

    async def _kernel_method(self, name: str, *args: Any, **kwargs: Any) -> Any:
        kernel = await self._ensure_kernel()
        method = getattr(kernel, name, None)
        if method is None or not callable(method):
            raise MCPBridgeError(f"CampaignKernel does not implement {name}(...)")
        return await _await_result(method(*args, **kwargs))

    async def _execute_action(
        self,
        action_name: str,
        payload: Mapping[str, Any],
    ) -> Any:
        action = dict(payload)
        # Iteration is host-controlled. It is never accepted from MCP input.
        action["action"] = action_name
        action.setdefault("research_note", f"Simjecture MCP tool: {action_name}")
        kernel = await self._ensure_kernel()
        method = getattr(kernel, "execute", None) or getattr(kernel, "perform", None)
        if method is None or not callable(method):
            raise MCPBridgeError("CampaignKernel does not implement execute(...)")
        parameters, has_kwargs = _signature_parameters(method)
        kwargs: dict[str, Any] = {}
        if has_kwargs or "iteration" in parameters:
            kwargs["iteration"] = 0
        if has_kwargs or "timeout_seconds" in parameters:
            # The action endpoint is synchronous in early kernels; this bound
            # keeps direct file/claim actions from accidentally running forever.
            kwargs["timeout_seconds"] = self.config.default_timeout_seconds
        # Never retry an action after entering the kernel.  A TypeError or
        # ValueError can be raised after a mutating action has already begun;
        # treating it as an old-signature signal would execute the mutation a
        # second time.  CampaignKernel v0.2 owns mapping-to-action validation,
        # so one MCP call always crosses this boundary exactly once.
        return await _await_result(method(action, **kwargs))

    async def _execute_mutation(
        self,
        operation_id: str,
        action_name: str,
        payload: Mapping[str, Any],
    ) -> Any:
        """Dispatch a durable mutation through the kernel's idempotent seam."""

        action = dict(payload)
        action.pop("operation_id", None)
        action.setdefault("research_note", f"Simjecture MCP tool: {action_name}")
        kernel = await self._ensure_kernel()
        execute_operation = getattr(kernel, "execute_operation", None)
        if not callable(execute_operation):
            raise MCPBridgeError(
                "CampaignKernel does not implement the required "
                "execute_operation(...) idempotency boundary"
            )
        return await _await_result(
            execute_operation(
                operation_id,
                {**action, "action": action_name},
                timeout_seconds=self.config.default_timeout_seconds,
            )
        )

    async def _execute_operation_method(
        self,
        method_name: str,
        payload: Mapping[str, Any],
    ) -> Any:
        args = dict(payload)
        operation_id = args.pop("operation_id")
        kernel = await self._ensure_kernel()
        method = getattr(kernel, method_name, None)
        if not callable(method):
            raise MCPBridgeError(f"CampaignKernel does not implement {method_name}(...)")
        return await _await_result(method(operation_id, **args))

    async def _job(self, request: Mapping[str, Any]) -> Any:
        kernel = await self._ensure_kernel()
        method = getattr(kernel, "start_job", None)
        if method is None or not callable(method):
            raise MCPBridgeError("CampaignKernel does not implement start_job(...)")
        return await _await_result(method(dict(request)))

    async def _start_job_tool(
        self,
        *,
        kind: str,
        stage: str | None,
        validated: Mapping[str, Any],
    ) -> Any:
        payload = dict(validated)
        research_note = payload.pop("research_note", None)
        timeout = payload.pop("timeout_seconds", self.config.default_timeout_seconds)
        operation_id = payload.pop("operation_id")
        if kind == "python":
            request: dict[str, Any] = {
                "operation_id": operation_id,
                "kind": "python",
                "argv": list(payload["argv"]),
                "active_claim_id": payload.get("active_claim_id"),
                "input_artifacts": list(payload["input_artifacts"]),
                "timeout_seconds": timeout,
            }
        else:
            request = {
                "operation_id": operation_id,
                "kind": "capability",
                "capability": payload["capability"],
                "argv": list(payload["argv"]),
                "stage": stage,
                "active_claim_id": payload.get("active_claim_id"),
                "input_artifacts": list(payload["input_artifacts"]),
                "timeout_seconds": timeout,
            }
        if research_note is not None:
            request["research_note"] = research_note
        return await self._job(request)

    async def call_tool(self, name: str, arguments: Mapping[str, Any] | None = None) -> Any:
        """Validate, dispatch, and bound one scientific MCP tool call."""

        if name not in TOOL_SCHEMAS:
            raise MCPInputError(f"unknown scientific MCP tool {name!r}")
        try:
            validated = validate_tool_arguments(
                name,
                {} if arguments is None else arguments,
            )
        except ValueError as error:
            raise MCPInputError(str(error)) from error

        handler = _TOOL_HANDLERS.get(name)
        if handler is None:  # pragma: no cover - guarded by TOOL_SCHEMAS above
            raise MCPInputError(f"unhandled scientific MCP tool {name!r}")
        result = await handler(self, validated)
        if name in _UNBOUNDED_TOOLS:
            return result
        preconverted = name == "claims" and validated.get("view") == "role"
        return _bound_result(result, self.config.max_output_chars, preconverted=preconverted)

    async def list_tools(self) -> tuple[dict[str, Any], ...]:
        return tool_definitions()


async def _tool_snapshot(bridge: CampaignMCPBridge, validated: dict[str, Any]) -> Any:
    snapshot = await bridge._kernel_method("snapshot")
    return _project_snapshot(snapshot, validated)


async def _tool_claims(bridge: CampaignMCPBridge, validated: dict[str, Any]) -> Any:
    # Projection arguments belong to this wire adapter, not to the
    # model-independent CampaignKernel action.  Retrieve once, then
    # select before the generic output bound can collapse the ledger
    # into an unusable digest/preview record.
    ledger = await bridge._execute_action("list_claims", {})
    return _project_claims(
        ledger,
        validated,
        maximum_output_chars=bridge.config.max_output_chars,
    )


async def _tool_read_workspace_image(bridge: CampaignMCPBridge, validated: dict[str, Any]) -> Any:
    # Images have an independent byte/pixel limit; the generic JSON
    # text truncation would corrupt their base64 payload.
    return await bridge._kernel_method("read_workspace_image", validated["path"])


async def _tool_list_workspace_files(bridge: CampaignMCPBridge, validated: dict[str, Any]) -> Any:
    payload = dict(validated)
    payload.setdefault("path", ".")
    return await bridge._execute_action("list_files", payload)


async def _tool_job_status(bridge: CampaignMCPBridge, validated: dict[str, Any]) -> Any:
    kernel = await bridge._ensure_kernel()
    reporter = getattr(kernel, "job_report", None)
    if validated.get("report", True) and callable(reporter):
        return await _await_result(reporter(validated["job_id"]))
    return await bridge._kernel_method("job_status", validated["job_id"])


def _action_handler(action_name: str) -> _ToolHandler:
    async def _dispatch(bridge: CampaignMCPBridge, validated: dict[str, Any]) -> Any:
        return await bridge._execute_action(action_name, validated)

    return _dispatch


def _mutation_handler(action_name: str) -> _ToolHandler:
    async def _dispatch(bridge: CampaignMCPBridge, validated: dict[str, Any]) -> Any:
        return await bridge._execute_mutation(validated["operation_id"], action_name, validated)

    return _dispatch


def _job_handler(kind: str, stage: str | None = None) -> _ToolHandler:
    async def _dispatch(bridge: CampaignMCPBridge, validated: dict[str, Any]) -> Any:
        return await bridge._start_job_tool(kind=kind, stage=stage, validated=validated)

    return _dispatch


def _operation_handler(method_name: str) -> _ToolHandler:
    async def _dispatch(bridge: CampaignMCPBridge, validated: dict[str, Any]) -> Any:
        return await bridge._execute_operation_method(method_name, validated)

    return _dispatch


_TOOL_HANDLERS: dict[str, _ToolHandler] = {
    "snapshot": _tool_snapshot,
    "claims": _tool_claims,
    "register_claim": _mutation_handler("register_claim"),
    "register_evidence_contract": _mutation_handler("register_evidence_contract"),
    "link_claim_evidence": _mutation_handler("link_claim_evidence"),
    "close_claim": _mutation_handler("close_claim"),
    "list_skills": _action_handler("list_skills"),
    "read_skill": _action_handler("read_skill"),
    "materialize_skill": _mutation_handler("materialize_skill_resource"),
    "search_literature": _mutation_handler("search_literature"),
    "read_workspace_image": _tool_read_workspace_image,
    "read_workspace_file": _action_handler("read_file"),
    "write_workspace_file": _mutation_handler("write_file"),
    "list_workspace_files": _tool_list_workspace_files,
    "run_python": _job_handler("python"),
    "run_workbench_capability": _job_handler("capability", "workbench"),
    "run_evidence_capability": _job_handler("capability", "evidence"),
    "job_status": _tool_job_status,
    "record_terminal_observation": _operation_handler("record_terminal_observation"),
    "cancel_job": _mutation_handler("cancel_job"),
    "prepare_adjudication": _operation_handler("prepare_adjudication"),
    "record_adjudication": _operation_handler("record_adjudication"),
    "finalize_campaign": _operation_handler("finalize_campaign"),
}


# Short aliases make the integration straightforward for callers without
# committing them to the longer class name.
MCPBridge = CampaignMCPBridge
MCPServerBridge = CampaignMCPBridge
