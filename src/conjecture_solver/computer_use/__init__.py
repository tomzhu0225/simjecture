"""Built-in, permission-gated Computer Use capability for Simjecture.

Tier 1 provides zero-setup DOM/ARIA browser control (no screenshot dependency)
across WSL2 -> Windows, native Windows, Linux, and macOS, shared by all
Simjecture backends (builtin API, agy, grok, codex, codex-glm).
"""

from __future__ import annotations

from .permissions import (
    ALLOWED_GLOBAL_POLICIES,
    ALLOWED_PREFERRED_BROWSERS,
    ALLOWED_SESSION_POLICIES,
    ALLOWED_TIERS,
    ComputerUsePermissionError,
    PermissionDecision,
    append_audit_entry,
    clear_pending_request,
    load_global_policy,
    load_pending_request,
    record_pending_request,
    require_permission,
    resolve_permission,
    revoke_all_permissions,
    save_global_policy,
    set_conversation_permission,
    validate_loopback_cdp_url,
)

__all__ = [
    "ALLOWED_GLOBAL_POLICIES",
    "ALLOWED_PREFERRED_BROWSERS",
    "ALLOWED_SESSION_POLICIES",
    "ALLOWED_TIERS",
    "ComputerUsePermissionError",
    "PermissionDecision",
    "append_audit_entry",
    "clear_pending_request",
    "load_global_policy",
    "load_pending_request",
    "record_pending_request",
    "require_permission",
    "resolve_permission",
    "revoke_all_permissions",
    "save_global_policy",
    "set_conversation_permission",
    "validate_loopback_cdp_url",
]
