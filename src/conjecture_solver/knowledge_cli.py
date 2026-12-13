"""JSON knowledge tools usable by any local agent, independently of the browser."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from .workspace_projects import WorkspaceDirectory


def configure(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--runs-root", type=Path, default=Path("artifacts"))
    parser.add_argument("--workspace", default="personal")
    parser.add_argument("--conversation", help="Apply this conversation's source selection")
    actions = parser.add_subparsers(dest="action", required=True)
    actions.add_parser("status")
    actions.add_parser("sync")
    add = actions.add_parser("add")
    add.add_argument("path")
    add.add_argument("--name")
    remove = actions.add_parser("remove")
    remove.add_argument("id")
    search = actions.add_parser("search")
    search.add_argument("query")
    search.add_argument("--kind", default="all")
    search.add_argument("--source", action="append")
    search.add_argument("--path-glob")
    search.add_argument("--limit", type=int, default=30)
    read = actions.add_parser("read")
    read.add_argument("id")
    read.add_argument("--revision")
    read.add_argument("--chunk", type=int, default=0)
    read.add_argument("--chunk-end", type=int)
    outline = actions.add_parser("outline")
    outline.add_argument("id")
    outline.add_argument("--revision")
    find_doc = actions.add_parser("find", aliases=["find-in-doc"])
    find_doc.add_argument("id")
    find_doc.add_argument("pattern")
    find_doc.add_argument("--revision")
    find_doc.add_argument("--limit", type=int, default=20)
    find_doc.add_argument("--literal", action="store_true")
    find_doc.add_argument("--case-sensitive", action="store_true")
    prune = actions.add_parser("prune")
    prune.add_argument("--keep-latest", type=int, default=3)
    prune.add_argument("--prune-inactive", action="store_true")
    prune.add_argument("--vacuum", action="store_true")
    actions.add_parser("audit-verify")
    actions.add_parser("mcp", help="Serve read-only knowledge tools over MCP stdio")
    parser.set_defaults(handler=run)


def run(args: argparse.Namespace) -> int:
    try:
        knowledge = WorkspaceDirectory(args.runs_root).open(args.workspace).knowledge
        if args.action == "mcp":
            from .knowledge_mcp import run as run_mcp

            return run_mcp(knowledge, args.conversation)
        result: Any
        if args.action == "status":
            result = knowledge.status()
        elif args.action == "add":
            result = knowledge.add({"path": args.path, "name": args.name})
            # CLI processes must finish their requested ingestion before exiting.
            knowledge.sync(force=True)
            if knowledge._thread:
                knowledge._thread.join()
        elif args.action == "remove":
            result = knowledge.configure({"id": args.id, "remove": True})
        elif args.action == "sync":
            knowledge.sync(force=True)
            result = knowledge.status()
        elif args.action == "search":
            result = knowledge.search(
                args.query,
                kind=args.kind,
                sources=args.source,
                path_glob=args.path_glob,
                limit=args.limit,
                conversation=args.conversation,
            )
        elif args.action == "outline":
            result = knowledge.outline(
                args.id, revision=args.revision, conversation=args.conversation
            )
        elif args.action in {"find", "find-in-doc"}:
            result = knowledge.find_in_doc(
                args.id,
                args.pattern,
                revision=args.revision,
                limit=args.limit,
                regex=False if args.literal else None,
                case_sensitive=args.case_sensitive,
                conversation=args.conversation,
            )
        elif args.action == "prune":
            result = knowledge.prune_versions(
                keep_latest=args.keep_latest,
                prune_inactive=args.prune_inactive,
                vacuum=args.vacuum,
            )
        elif args.action == "audit-verify":
            result = knowledge.verify_audit_log()
        else:
            result = knowledge.read(
                args.id,
                revision=args.revision,
                chunk=args.chunk,
                chunk_end=args.chunk_end,
                conversation=args.conversation,
            )
            if args.conversation:
                knowledge.receipt(args.conversation, result)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except (ValueError, OSError, TypeError, KeyError) as error:
        print(json.dumps({"error": str(error)}))
        return 2
