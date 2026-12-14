"""Persistent per-conversation agent session pool and transport contracts."""

from __future__ import annotations

from .manager import TransportFactory, WorkspaceSessionPool
from .types import (
    BoolCheck,
    EventSink,
    LineSink,
    MCPServerSpec,
    PersistentFallbackError,
    SessionKey,
    SessionTransport,
    SteeringConsumer,
    TurnRequest,
    TurnResult,
)

__all__ = [
    "BoolCheck",
    "EventSink",
    "LineSink",
    "MCPServerSpec",
    "PersistentFallbackError",
    "SessionKey",
    "SessionTransport",
    "SteeringConsumer",
    "TransportFactory",
    "TurnRequest",
    "TurnResult",
    "WorkspaceSessionPool",
]
