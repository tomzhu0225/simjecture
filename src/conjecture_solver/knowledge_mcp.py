"""Read-only MCP view of one explicitly selected local knowledge workspace."""

from __future__ import annotations

import asyncio
from typing import Any

from .mcp_sdk import (
    build_lowlevel_server,
    extract_call_tool_args,
    import_mcp_sdk,
    run_stdio,
    sdk_result,
)

DEFINITIONS: tuple[dict[str, Any], ...] = (
    {
        "name": "knowledge_search",
        "description": (
            "Search connected research files, completed conversations and study reports. "
            "Results are context, not accepted evidence. Read matching sources before citing them."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "kind": {"type": "string", "default": "all"},
            },
            "required": ["query"],
            "additionalProperties": False,
        },
    },
    {
        "name": "knowledge_read",
        "description": "Read an exact indexed source section with its revision and citation URL.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "id": {"type": "string"},
                "revision": {"type": "string"},
                "chunk": {"type": "integer", "minimum": 0, "default": 0},
            },
            "required": ["id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "knowledge_status",
        "description": "List connected sources and their indexing freshness.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
)


def create_server(knowledge: Any, conversation: str | None = None) -> Any:
    mcp_types, server_cls = import_mcp_sdk()

    async def call(*args: Any, **kwargs: Any) -> Any:
        name, arguments = extract_call_tool_args(*args, **kwargs)
        try:
            if name == "knowledge_search":
                result = await asyncio.to_thread(
                    knowledge.search,
                    arguments["query"],
                    kind=arguments.get("kind", "all"),
                    conversation=conversation,
                )
            elif name == "knowledge_read":
                result = await asyncio.to_thread(
                    knowledge.read,
                    arguments["id"],
                    revision=arguments.get("revision"),
                    chunk=arguments.get("chunk", 0),
                    conversation=conversation,
                )
                if conversation:
                    knowledge.receipt(conversation, result)
            elif name == "knowledge_status":
                result = knowledge.status()
                allowed = knowledge.allowed(conversation=conversation)
                result["sources"] = [s for s in result["sources"] if s["id"] in allowed]
            else:
                raise ValueError("Unknown knowledge tool")
            return sdk_result(mcp_types, result)
        except (ValueError, OSError, KeyError, TypeError) as error:
            return sdk_result(mcp_types, {"error": str(error)}, error=True)

    return build_lowlevel_server(
        "simjecture-knowledge",
        version="1.0.0",
        definitions=DEFINITIONS,
        call_handler=call,
        mcp_types=mcp_types,
        server_cls=server_cls,
    )


def run(knowledge: Any, conversation: str | None = None) -> int:
    asyncio.run(run_stdio(server=create_server(knowledge, conversation)))
    return 0
