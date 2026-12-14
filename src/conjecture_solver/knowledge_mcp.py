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
                "path_glob": {"type": "string"},
                "sources": {"type": "array", "items": {"type": "string"}},
                "limit": {"type": "integer", "minimum": 1, "maximum": 50, "default": 30},
            },
            "required": ["query"],
            "additionalProperties": False,
        },
    },
    {
        "name": "knowledge_read",
        "description": (
            "Read an exact indexed source section or bounded chunk range with its revision "
            "and citation URL."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "id": {"type": "string"},
                "revision": {"type": "string"},
                "chunk": {"type": "integer", "minimum": 0, "default": 0},
                "chunk_end": {"type": "integer", "minimum": 0},
            },
            "required": ["id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "knowledge_outline",
        "description": (
            "Return a structured table of contents (headings, LaTeX sections, code definitions, "
            "PDF pages, PPTX slides) mapped to chunk ordinals."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "id": {"type": "string"},
                "revision": {"type": "string"},
            },
            "required": ["id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "knowledge_find_in_doc",
        "description": (
            "Search inside one indexed document by regex or substring and return matching "
            "chunk ordinals and line snippets."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "id": {"type": "string"},
                "pattern": {"type": "string"},
                "revision": {"type": "string"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 100, "default": 20},
                "regex": {"type": "boolean"},
                "case_sensitive": {"type": "boolean", "default": False},
            },
            "required": ["id", "pattern"],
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
                    sources=arguments.get("sources"),
                    path_glob=arguments.get("path_glob"),
                    limit=arguments.get("limit", 30),
                    conversation=conversation,
                )
            elif name == "knowledge_read":
                result = await asyncio.to_thread(
                    knowledge.read,
                    arguments["id"],
                    revision=arguments.get("revision"),
                    chunk=arguments.get("chunk", 0),
                    chunk_end=arguments.get("chunk_end"),
                    conversation=conversation,
                )
                if conversation:
                    knowledge.receipt(conversation, result)
            elif name == "knowledge_outline":
                result = await asyncio.to_thread(
                    knowledge.outline,
                    arguments["id"],
                    revision=arguments.get("revision"),
                    conversation=conversation,
                )
            elif name == "knowledge_find_in_doc":
                result = await asyncio.to_thread(
                    knowledge.find_in_doc,
                    arguments["id"],
                    arguments["pattern"],
                    revision=arguments.get("revision"),
                    limit=arguments.get("limit", 20),
                    regex=arguments.get("regex"),
                    case_sensitive=arguments.get("case_sensitive", False),
                    conversation=conversation,
                )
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
