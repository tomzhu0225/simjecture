"""Feature toggles for independently ablatable autonomous study harness upgrades."""

from __future__ import annotations

import os
from collections.abc import Mapping
from typing import Any

_FALSEY = frozenset({"0", "false", "no", "off"})
_TRUTHY = frozenset({"1", "true", "yes", "on"})


def _env_tristate(name: str) -> bool | None:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return None
    low = raw.strip().lower()
    if low in _FALSEY:
        return False
    if low in _TRUTHY:
        return True
    return True


def _resolved_profile(manifest: Mapping[str, Any] | None = None) -> str | None:
    env_prof = (os.environ.get("SIMJECTURE_STUDY_PROFILE") or "").strip().lower()
    if env_prof in {"frontier", "legacy"}:
        return env_prof
    if manifest is not None:
        saved = manifest.get("harness_profile")
        if isinstance(saved, str) and saved in {"frontier", "legacy"}:
            return saved
    return None


def unhobble_core_safe_enabled(manifest: Mapping[str, Any] | None = None) -> bool:
    """Safe D1 defaults (always ON unless SIMJECTURE_UNHOBBLE_CORE=0 or --profile legacy)."""
    explicit = _env_tristate("SIMJECTURE_UNHOBBLE_CORE")
    if explicit is not None:
        return explicit
    return _resolved_profile(manifest) != "legacy"


def unhobble_core_enabled(manifest: Mapping[str, Any] | None = None) -> bool:
    """Full D1 contract changes (soft reserve, journal gate, no cursor wipe, audit warning)."""
    explicit = _env_tristate("SIMJECTURE_UNHOBBLE_CORE")
    if explicit is not None:
        return explicit
    return _resolved_profile(manifest) == "frontier"


def consolidated_eval_enabled(manifest: Mapping[str, Any] | None = None) -> bool:
    """D2: Single skeptical end-of-run cold evaluator + deterministic provenance pre-check."""
    explicit = _env_tristate("SIMJECTURE_CONSOLIDATED_EVAL")
    if explicit is not None:
        return explicit
    return _resolved_profile(manifest) == "frontier"


def lean_autonomous_safe_enabled(manifest: Mapping[str, Any] | None = None) -> bool:
    """Safe D3 defaults (swarm=False on CLI, dev-guidance fix, zero-ceremony lab.run/submit)."""
    explicit = _env_tristate("SIMJECTURE_LEAN_AUTONOMOUS")
    if explicit is not None:
        return explicit
    return _resolved_profile(manifest) != "legacy"


def lean_autonomous_enabled(manifest: Mapping[str, Any] | None = None) -> bool:
    """Full D3 contract changes (>80% Turn 1 prompt stripping; full guide kept on disk)."""
    explicit = _env_tristate("SIMJECTURE_LEAN_AUTONOMOUS")
    if explicit is not None:
        return explicit
    return _resolved_profile(manifest) == "frontier"


def autonomous_kb_mcp_enabled(manifest: Mapping[str, Any] | None = None) -> bool:
    """D4: Warm ACP transport + native simjecture-knowledge MCP when --knowledge is attached."""
    explicit = _env_tristate("SIMJECTURE_AUTONOMOUS_KB_MCP")
    if explicit is not None:
        return explicit
    if manifest is not None:
        kb = manifest.get("knowledge")
        return isinstance(kb, Mapping) and bool(kb.get("enabled"))
    return True


__all__ = [
    "autonomous_kb_mcp_enabled",
    "consolidated_eval_enabled",
    "lean_autonomous_enabled",
    "lean_autonomous_safe_enabled",
    "unhobble_core_enabled",
    "unhobble_core_safe_enabled",
]
