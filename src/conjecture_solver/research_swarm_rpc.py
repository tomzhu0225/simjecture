"""Restricted IPC dispatch surface for isolated swarm workers."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Protocol

from .autonomous_flags import lean_autonomous_safe_enabled

SWARM_CALL_OPS = (
    "status",
    "machines",
    "brief",
    "notes",
    "note",
    "compare",
    "read_instrument",
    "fetch_remote",
    "run",
    "analyze",
    "swarm_read_board",
    "swarm_post",
)

if TYPE_CHECKING:
    from .research_protocols import ResearchServiceHost

    class _SwarmRpcHost(ResearchServiceHost, Protocol):
        def note(
            self, statement: Any, *, kind: str = "observation", author: Any = None, **kwargs: Any
        ) -> Any: ...
        def analyze(self, source: Any, args: Any = (), **kwargs: Any) -> dict[str, Any]: ...
        def swarm_read_board(
            self, swarm_id: str, *, since_seq: int = 0, limit: int = 40
        ) -> Any: ...
else:
    _SwarmRpcHost = object


class SwarmRpcService(_SwarmRpcHost):
    def dispatch_swarm_call(
        self,
        operation: str,
        *,
        swarm_id: Any,
        member_id: Any,
        arguments: Any,
    ) -> Any:
        """Restricted IPC surface for isolated swarm workers (depth=0, exploration-only)."""
        if operation not in SWARM_CALL_OPS:
            raise PermissionError(f"Operation {operation!r} is not permitted for swarm workers")
        if not isinstance(arguments, dict) or any(
            not isinstance(k, str) or k.startswith("_") for k in arguments
        ):
            raise ValueError(
                "Swarm call arguments must be a JSON object with public parameter names"
            )
        if not isinstance(swarm_id, str) or not isinstance(member_id, str):
            raise ValueError("--swarm-call requires --swarm-id and --member")
        worker = self._read("swarm_workers", member_id)
        if worker.get("swarm_id") != swarm_id:
            raise PermissionError("Swarm worker identity mismatch")
        member_name = worker.get("name") or member_id
        member_role = worker.get("role") or "worker"
        worker_workspace = (
            self.root / "swarms" / swarm_id / "workers" / member_id / "workspace"
        ).resolve()
        swarms_root = (self.root / "swarms").resolve()
        if not worker_workspace.is_relative_to(swarms_root):
            raise PermissionError("Invalid swarm worker workspace path")
        args = dict(arguments)
        if operation == "status":
            args["compact"] = True
            return self.status(**args)
        if operation == "note":
            args["author"] = f"swarm:{swarm_id}:{member_name}"
            return self.note(**args)
        if operation == "run":
            if not worker_workspace.is_dir():
                raise ValueError("Swarm worker workspace does not exist")
            if args.get("commitment") is not None:
                raise PermissionError("Swarm workers cannot submit committed claim experiments")
            if args.get("method") is not None:
                raise PermissionError("Swarm workers cannot run approved-method claim experiments")
            args["stage"] = "exploration"
            if (
                lean_autonomous_safe_enabled(self.manifest)
                and "wait" not in args
                and not args.get("machine")
                and not args.get("resources")
                and not args.get("remote_inputs")
            ):
                timeout = args.get("timeout", 120)
                if (
                    isinstance(timeout, (int, float))
                    and not isinstance(timeout, bool)
                    and 0 < timeout <= 120
                ):
                    args["wait"] = True
            return self.run(
                **args,
                _source_root=worker_workspace,
                _swarm_id=swarm_id,
                _swarm_member=member_id,
            )
        if operation == "analyze":
            if not worker_workspace.is_dir():
                raise ValueError("Swarm worker workspace does not exist")
            if args.get("method") is not None:
                raise PermissionError("Swarm workers cannot run approved-method claim experiments")
            return self.analyze(
                **args,
                _source_root=worker_workspace,
                _swarm_id=swarm_id,
                _swarm_member=member_id,
            )
        if operation == "swarm_read_board":
            requested = args.get("swarm_id")
            if requested is not None and requested != swarm_id:
                raise PermissionError("Swarm workers can only read their own swarm board")
            args["swarm_id"] = swarm_id
            return self.swarm_read_board(**args)
        if operation == "swarm_post":
            requested = args.get("swarm_id")
            if requested is not None and requested != swarm_id:
                raise PermissionError("Swarm workers can only post to their own swarm board")
            args["swarm_id"] = swarm_id
            args["sender"] = member_name
            args["sender_role"] = member_role
            args.setdefault("kind", "message")
            return self.swarm_post(**args)
        return getattr(self, operation)(**args)
