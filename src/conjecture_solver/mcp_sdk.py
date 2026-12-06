"""Lazy MCP Python SDK adapters shared by campaign and knowledge stdio servers.

This module intentionally avoids importing ``mcp`` at module import time so
lightweight callers and tests can run without the optional ``mcp`` extra.
"""

from __future__ import annotations

import importlib
from collections.abc import Awaitable, Callable, Mapping, Sequence
from typing import Any

from .mcp_bridge import CampaignMCPBridge
from .mcp_schemas import tool_definitions
from .mcp_types import MCPBridgeError, MCPInputError, _compact_json


def _model(cls: Any, **values: Any) -> Any:
    """Instantiate SDK models across legacy camelCase and v2 aliases."""

    try:
        return cls(**values)
    except (TypeError, ValueError):
        translated = dict(values)
        translations = {
            "inputSchema": "input_schema",
            "structuredContent": "structured_content",
            "isError": "is_error",
        }
        for old, new in translations.items():
            if old in translated:
                translated[new] = translated.pop(old)
        return cls(**translated)


def _sdk_tool(types_module: Any, definition: Mapping[str, Any]) -> Any:
    return _model(
        types_module.Tool,
        name=definition["name"],
        description=definition["description"],
        inputSchema=definition["inputSchema"],
    )


def _sdk_text(types_module: Any, text: str) -> Any:
    return _model(types_module.TextContent, type="text", text=text)


def _sdk_result(
    types_module: Any, result: Any, *, error: bool = False, image: bool = False
) -> Any:
    if image and not error:
        metadata = {key: value for key, value in result.items() if key != "data"}
        return _model(
            types_module.CallToolResult,
            content=[
                _sdk_text(types_module, _compact_json(metadata)),
                _model(
                    types_module.ImageContent,
                    type="image",
                    data=result["data"],
                    mimeType=result["mime_type"],
                ),
            ],
            structuredContent=metadata,
            isError=False,
        )
    text = _compact_json(result)
    # The MCP structured-content field is an object in both the legacy and v2
    # SDK models.  Preserve the complete JSON value in text content while
    # wrapping scalar/list results for clients that validate that field.
    structured = result if isinstance(result, Mapping) else {"value": result}
    return _model(
        types_module.CallToolResult,
        content=[_sdk_text(types_module, text)],
        structuredContent=structured,
        isError=error,
    )


sdk_model = _model
sdk_tool = _sdk_tool
sdk_result = _sdk_result


def _mcp_error_payload(error: Exception, *, tool: str) -> dict[str, Any]:
    """Return a bounded stable error envelope for retry-aware MCP clients."""

    from .campaign_jobs import CampaignLockBusyError

    if isinstance(error, CampaignLockBusyError):
        code = "campaign_writer_busy"
    elif isinstance(error, MCPInputError):
        code = "invalid_tool_arguments"
    elif isinstance(error, MCPBridgeError):
        code = "mcp_bridge_error"
    else:
        code = "scientific_tool_failed"
    return {
        "error": {
            "code": code,
            "message": str(error)[:2_000],
        },
        "tool": tool,
    }


def import_mcp_sdk() -> tuple[Any, Any]:
    """Import ``(mcp.types, Server)`` lazily across MCP SDK revisions."""

    try:
        mcp_types = importlib.import_module("mcp.types")
        try:
            # MCP SDK v2 keeps the low-level server in this explicit module;
            # older initialize-era releases re-export the same class from
            # ``mcp.server``.
            server_module = importlib.import_module("mcp.server.lowlevel")
        except ImportError:
            server_module = importlib.import_module("mcp.server")
        server_cls = server_module.Server
    except (ImportError, AttributeError) as error:  # pragma: no cover - optional extra
        raise MCPBridgeError(
            "the MCP SDK is optional; install simjecture[mcp] to run simjecture-mcp"
        ) from error
    return mcp_types, server_cls


def extract_call_tool_args(*args: Any, **kwargs: Any) -> tuple[str, Mapping[str, Any]]:
    """Extract ``(name, arguments)`` across MCP SDK v2 and legacy callbacks."""

    # v2 calls receive (ctx, CallToolRequestParams); legacy decorator calls
    # receive (name, arguments).  Supporting both here also makes a real
    # initialize/list/call handshake test useful across SDK revisions.
    request = next(
        (
            item
            for item in (*args, *kwargs.values())
            if hasattr(item, "name") and hasattr(item, "arguments")
        ),
        None,
    )
    if request is not None:
        return str(request.name), request.arguments or {}
    if len(args) >= 1:
        tool_name = str(args[0])
        arguments = args[1] if len(args) > 1 and args[1] is not None else {}
        return tool_name, arguments
    return str(kwargs.get("name")), kwargs.get("arguments") or {}


def build_lowlevel_server(
    name: str,
    *,
    definitions: Sequence[Mapping[str, Any]],
    call_handler: Callable[..., Awaitable[Any]],
    version: str | None = None,
    instructions: str | None = None,
    mcp_types: Any | None = None,
    server_cls: Any | None = None,
) -> Any:
    """Build an MCP low-level server supporting both v2 and legacy SDKs."""

    if mcp_types is None or server_cls is None:
        loaded_types, loaded_server = import_mcp_sdk()
        active_types: Any = loaded_types if mcp_types is None else mcp_types
        active_server_cls: Any = loaded_server if server_cls is None else server_cls
    else:
        active_types = mcp_types
        active_server_cls = server_cls

    tool_defs = tuple(definitions)

    async def list_handler(*_args: Any, **_kwargs: Any) -> Any:
        tools = [_sdk_tool(active_types, definition) for definition in tool_defs]
        result_type = getattr(active_types, "ListToolsResult", None)
        if result_type is None:
            return tools
        return _model(result_type, tools=tools)

    init_kwargs: dict[str, Any] = {
        "on_list_tools": list_handler,
        "on_call_tool": call_handler,
    }
    if version is not None:
        init_kwargs["version"] = version
    if instructions is not None:
        init_kwargs["instructions"] = instructions

    # v2's low-level Server accepts constructor callbacks.  Legacy SDKs expose
    # the same callbacks as decorators, so fall back without importing private
    # SDK internals.
    try:
        return active_server_cls(name, **init_kwargs)
    except TypeError:
        server: Any = active_server_cls(name)

        async def _legacy_list_tools() -> list[Any]:
            return [_sdk_tool(active_types, definition) for definition in tool_defs]

        async def _legacy_call_tool(tool_name: str, arguments: dict[str, Any]) -> Any:
            return await call_handler(tool_name, arguments)

        server.list_tools()(_legacy_list_tools)
        server.call_tool()(_legacy_call_tool)
        return server


def create_mcp_server(bridge: CampaignMCPBridge | None = None) -> Any:
    """Construct an official Python MCP SDK server lazily.

    The low-level server is used instead of generated FastMCP signatures so the
    exact DSH-compatible input schemas survive discovery unchanged.
    """

    mcp_types, server_cls = import_mcp_sdk()
    active_bridge = bridge or CampaignMCPBridge.from_environment()
    definitions = tuple(tool_definitions())

    async def call_handler(*args: Any, **kwargs: Any) -> Any:
        name, arguments = extract_call_tool_args(*args, **kwargs)
        try:
            result = await active_bridge.call_tool(name, arguments)
            return _sdk_result(mcp_types, result, image=name == "read_workspace_image")
        except Exception as error:
            return _sdk_result(
                mcp_types,
                _mcp_error_payload(error, tool=name),
                error=True,
            )

    return build_lowlevel_server(
        "simjecture-mcp",
        version="0.2.0",
        instructions=(
            "Simjecture scientific campaign tools. Use these tools to inspect "
            "state, run experiments, and record claims and evidence."
        ),
        definitions=definitions,
        call_handler=call_handler,
        mcp_types=mcp_types,
        server_cls=server_cls,
    )


# Natural factory alias used by small host integrations.
create_server = create_mcp_server


async def run_stdio(
    bridge: CampaignMCPBridge | None = None,
    *,
    server: Any | None = None,
) -> None:
    """Run one bridge over the official SDK's stdio transport."""

    active_bridge = bridge
    if active_bridge is None and server is None:
        active_bridge = CampaignMCPBridge.from_environment()
    try:
        if active_bridge is not None:
            # Fail before opening stdin/stdout or advertising MCP capabilities.
            # A DSH profile can then use failOnStartupError as its hard campaign
            # readiness gate.
            await active_bridge.startup()
        active_server: Any = server if server is not None else create_mcp_server(active_bridge)
        try:
            from mcp.server.stdio import stdio_server
        except ImportError as error:  # pragma: no cover - optional dependency
            raise MCPBridgeError("the installed MCP SDK does not provide stdio_server") from error
        async with stdio_server() as (read_stream, write_stream):
            options = active_server.create_initialization_options()
            await active_server.run(read_stream, write_stream, options)
    finally:
        if active_bridge is not None:
            active_bridge.shutdown()
