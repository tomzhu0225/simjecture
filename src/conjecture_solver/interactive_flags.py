"""Feature toggles for independently ablatable interactive harness upgrades."""

from __future__ import annotations

import os

_FALSEY = frozenset({"0", "false", "no", "off"})


def _env_flag(name: str, *, default: bool = True) -> bool:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    return raw.strip().lower() not in _FALSEY


def stable_add_dir_enabled() -> bool:
    """C1: Keep AGY --add-dir stable across Turns 1..N to preserve KV prompt cache."""
    return _env_flag("SIMJECTURE_STABLE_ADD_DIR", default=True)


def acp_knowledge_mcp_enabled() -> bool:
    """C2: Wire native simjecture-knowledge MCP into ACP and use warm ACP for AGY."""
    return _env_flag("SIMJECTURE_ACP_KNOWLEDGE_MCP", default=True)


def lean_interactive_enabled() -> bool:
    """C3: Strip Turn 1 & Turn 2+ interactive prompt bloat and smoke-test ceremony."""
    return _env_flag("SIMJECTURE_LEAN_INTERACTIVE", default=True)


__all__ = [
    "acp_knowledge_mcp_enabled",
    "lean_interactive_enabled",
    "stable_add_dir_enabled",
]
