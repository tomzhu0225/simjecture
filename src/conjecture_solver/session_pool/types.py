"""Shared contract types for persistent per-conversation agent sessions."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

EventSink = Callable[[dict[str, Any]], None]
LineSink = Callable[[str], None]
BoolCheck = Callable[[], bool]
SteeringConsumer = Callable[[], list[dict[str, Any]]]


class PersistentFallbackError(RuntimeError):
    """Signal that a persistent transport is unsupported and one-shot launch should run."""


@dataclass(frozen=True)
class MCPServerSpec:
    """Hashable stdio MCP server descriptor passed into ACP sessions."""

    name: str
    command: str
    args: tuple[str, ...] = ()
    env: tuple[tuple[str, str], ...] = ()

    def to_acp_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "command": self.command,
            "args": list(self.args),
            "env": [{"name": key, "value": value} for key, value in self.env],
        }


@dataclass(frozen=True)
class SessionKey:
    """Identity key determining when a warm agent session can be reused."""

    workspace_root: str
    project_id: str
    route: str
    backend: str
    model: str
    reasoning_effort: str
    cwd: str
    extra_dirs: tuple[str, ...] = ()
    mcp_servers: tuple[MCPServerSpec, ...] = ()


@dataclass
class TurnRequest:
    """Inputs for executing one interactive turn on a persistent agent session."""

    turn_dir: Path
    prompt: str
    prompt_file: Path
    events_path: Path
    native_log_path: Path
    config: dict[str, Any]
    cwd: Path
    extra_dirs: tuple[str, ...]
    workspace_root: Path
    project_id: str
    wall_seconds: float | None = None
    model: str | None = None
    reasoning_effort: str | None = None
    is_side_chat: bool = False
    is_resumed_session: bool = False


@dataclass
class TurnResult:
    """Outcome of a completed or interrupted turn on a persistent transport."""

    answer: str
    is_error: bool = False
    cursor: str | None = None
    usage: dict[str, Any] = field(default_factory=dict)
    interrupted: bool = False


class SessionTransport(Protocol):
    """Protocol implemented by every persistent backend transport."""

    backend: str

    @property
    def pid(self) -> int | None: ...

    @property
    def cursor(self) -> str | None: ...

    def is_alive(self) -> bool: ...

    def warm(self) -> str | None: ...

    def run_turn(
        self,
        request: TurnRequest,
        *,
        emit_event_fn: EventSink,
        emit_native_line: LineSink,
        steering_requested: BoolCheck,
        consume_steering: SteeringConsumer,
        stop_requested: BoolCheck,
    ) -> TurnResult: ...

    def interrupt(self) -> None: ...

    def close(self) -> None: ...


__all__ = [
    "BoolCheck",
    "EventSink",
    "LineSink",
    "MCPServerSpec",
    "PersistentFallbackError",
    "SessionKey",
    "SessionTransport",
    "SteeringConsumer",
    "TurnRequest",
    "TurnResult",
]
