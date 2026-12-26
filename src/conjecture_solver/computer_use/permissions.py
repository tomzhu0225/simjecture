"""Fail-closed permission policy, session grants, and audit log for Computer Use."""

from __future__ import annotations

import json
import os
import re
import stat
import tempfile
import time
import uuid
from contextlib import ExitStack, suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from ..fs_atomic import ReentrantFileLock, atomic_write_json, read_json_safe

POLICY_FILENAME = "computer-use-policy.json"
PENDING_REQUEST_FILENAME = "computer_use_request.json"
_PENDING_FILES = {
    "browser": PENDING_REQUEST_FILENAME,
    "desktop": "computer_use_desktop_request.json",
}
AUDIT_LOG_FILENAME = "computer_use_audit.jsonl"

ALLOWED_TIERS = frozenset({"browser", "desktop"})
ALLOWED_GLOBAL_POLICIES = frozenset({"ask", "allow_always", "deny"})
ALLOWED_SESSION_POLICIES = frozenset({"inherit", "allow_session", "deny"})
ALLOWED_PREFERRED_BROWSERS = frozenset({"auto", "edge", "chrome", "chromium"})
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


class ComputerUsePermissionError(PermissionError):
    """Raised when a Computer Use action is blocked by policy or awaiting approval."""

    def __init__(
        self,
        message: str,
        *,
        tier: str,
        code: str = "permission_required",
        global_policy: str = "ask",
        session_policy: str = "inherit",
        pending_request: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.tier = tier
        self.code = code
        self.global_policy = global_policy
        self.session_policy = session_policy
        self.pending_request = pending_request

    def to_payload(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "ok": False,
            "error": str(self),
            "code": self.code,
            "tier": self.tier,
            "global_policy": self.global_policy,
            "session_policy": self.session_policy,
        }
        if self.pending_request is not None:
            payload["pending_request"] = self.pending_request
        return payload


@dataclass(frozen=True)
class PermissionDecision:
    """Resolved server-side permission decision for one Computer Use tier."""

    tier: str
    allowed: bool
    scope: str
    global_policy: str
    session_policy: str
    reason: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "tier": self.tier,
            "allowed": self.allowed,
            "scope": self.scope,
            "global_policy": self.global_policy,
            "session_policy": self.session_policy,
            "reason": self.reason,
        }


def _atomic_private_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    atomic_write_json(path, payload, mode=0o600)


def _read_json_dict(path: Path) -> dict[str, Any]:
    try:
        if path.is_symlink() or path.stat().st_nlink != 1:
            return {}
    except OSError:
        return {}
    loaded = read_json_safe(path, strict_finite=True)
    return loaded if isinstance(loaded, dict) else {}


def validate_loopback_cdp_url(raw: Any) -> str:
    """Validate an optional CDP endpoint URL; empty string means auto-managed."""
    if raw is None:
        return ""
    if not isinstance(raw, str):
        raise ValueError("CDP URL must be a string")
    value = raw.strip().rstrip("/")
    if not value:
        return ""
    if len(value) > 512:
        raise ValueError("CDP URL is too long")
    parsed = urlsplit(value)
    if parsed.scheme not in {"http", "ws"}:
        raise ValueError("CDP URL must use http:// or ws:// on loopback")
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ValueError("CDP URL must not contain credentials, query, or fragment")
    host = (parsed.hostname or "").lower()
    if host not in _LOOPBACK_HOSTS:
        raise ValueError("CDP URL must point to localhost / 127.0.0.1 / ::1")
    port = parsed.port
    if port is None or not (1 <= port <= 65535):
        raise ValueError("CDP URL must specify a valid port (1..65535)")
    return value


def _default_policy() -> dict[str, Any]:
    return {
        "schema_version": 1,
        "browser_policy": "ask",
        "desktop_policy": "ask",
        "preferred_browser": "auto",
        "cdp_url": "",
        "browser_headless": False,
        "updated_at": 0.0,
    }


def load_global_policy(workspace_root: Path | str) -> dict[str, Any]:
    """Load the workspace-level Computer Use policy (defaults safely to 'ask')."""
    root = Path(workspace_root).resolve()
    raw = _read_json_dict(root / POLICY_FILENAME)
    policy = _default_policy()
    bp = str(raw.get("browser_policy") or "ask").strip().lower()
    if bp in ALLOWED_GLOBAL_POLICIES:
        policy["browser_policy"] = bp
    dp = str(raw.get("desktop_policy") or "ask").strip().lower()
    if dp in ALLOWED_GLOBAL_POLICIES:
        policy["desktop_policy"] = dp
    # Older versions serialized true and an empty list on every settings save.
    # A custom restriction must never turn into unconstrained desktop access.
    if (
        raw.get("desktop_requires_review")
        or raw.get("desktop_failsafe_corner") is False
        or str(raw.get("desktop_allowed_windows") or "").strip()
    ):
        policy["desktop_requires_review"] = True
        policy["desktop_policy"] = "deny"
    pref = str(raw.get("preferred_browser") or "auto").strip().lower()
    if pref in ALLOWED_PREFERRED_BROWSERS:
        policy["preferred_browser"] = pref
    with suppress(ValueError):
        policy["cdp_url"] = validate_loopback_cdp_url(raw.get("cdp_url", ""))
    if isinstance(raw.get("browser_headless"), bool):
        policy["browser_headless"] = raw["browser_headless"]
    updated = raw.get("updated_at")
    if isinstance(updated, (int, float)) and not isinstance(updated, bool):
        policy["updated_at"] = float(updated)
    return policy


def save_global_policy(
    workspace_root: Path | str,
    updates: dict[str, Any],
) -> dict[str, Any]:
    """Validate and atomically persist global Computer Use settings."""
    root = Path(workspace_root).resolve()
    current = load_global_policy(root)
    if {"desktop_failsafe_corner", "desktop_allowed_windows"}.intersection(updates):
        raise ValueError(
            "Windows-MCP does not support a corner stop or a window allowlist. "
            "Desktop approval applies to the entire desktop."
        )
    if "browser_policy" in updates and updates["browser_policy"] is not None:
        bp = str(updates["browser_policy"]).strip().lower()
        if bp not in ALLOWED_GLOBAL_POLICIES:
            raise ValueError("Choose ask, allow_always, or deny for browser permission")
        current["browser_policy"] = bp
    if "desktop_policy" in updates and updates["desktop_policy"] is not None:
        dp = str(updates["desktop_policy"]).strip().lower()
        if dp not in ALLOWED_GLOBAL_POLICIES:
            raise ValueError("Choose ask, allow_always, or deny for desktop permission")
        if current.get("desktop_requires_review"):
            if dp == "allow_always":
                raise ValueError("Review unsupported desktop settings before granting access.")
        else:
            current["desktop_policy"] = dp
    if "preferred_browser" in updates and updates["preferred_browser"] is not None:
        pref = str(updates["preferred_browser"]).strip().lower()
        if pref not in ALLOWED_PREFERRED_BROWSERS:
            raise ValueError("Choose auto, edge, chrome, or chromium for browser preference")
        current["preferred_browser"] = pref
    if "cdp_url" in updates:
        current["cdp_url"] = validate_loopback_cdp_url(updates["cdp_url"])
    if "browser_headless" in updates and updates["browser_headless"] is not None:
        if not isinstance(updates["browser_headless"], bool):
            raise ValueError("browser_headless must be a boolean")
        current["browser_headless"] = updates["browser_headless"]
    current["updated_at"] = time.time()
    _atomic_private_json(root / POLICY_FILENAME, current)
    return current


def _project_dir(workspace_root: Path, project_id: str) -> Path | None:
    if not project_id or not re.fullmatch(r"[\w-]{1,100}", project_id):
        return None
    projects_root = workspace_root.resolve().parent / "projects"
    candidate = projects_root / project_id
    if projects_root.is_symlink() or candidate.is_symlink() or not candidate.is_dir():
        return None
    return candidate


def mark_browser_use(root: Path, project_id: str) -> ExitStack:
    """Hold a private marker for the lifetime of a browser client, across processes.

    Tool discovery does not open a tab. Callers recheck permission after
    registering, so revocation either sees the client or prevents its first call.
    """
    directory = _project_dir(root, project_id)
    if directory is None:
        raise ValueError("Unknown conversation")
    with ExitStack() as stack:
        marker = stack.enter_context(
            tempfile.NamedTemporaryFile(dir=directory, prefix=".browser-client-")
        )
        if os.name == "posix":
            import fcntl

            # The kernel releases this lock even on a worker crash. Windows
            # uses the temporary file's native delete-on-close semantics.
            fcntl.flock(marker, fcntl.LOCK_SH)
        return stack.pop_all()


def has_browser_client(root: Path, project_id: str) -> bool:
    directory = _project_dir(root, project_id)
    if directory is None:
        return True
    try:
        with os.scandir(directory) as entries:
            for entry in entries:
                if not entry.name.startswith(".browser-client-"):
                    continue
                if os.name != "posix" or not entry.is_file(follow_symlinks=False):
                    return True
                import fcntl

                # Only an abandoned marker can be locked exclusively. Never
                # unlink it here since another process may still be starting.
                with suppress(FileNotFoundError):
                    fd = os.open(entry.path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
                    with os.fdopen(fd, "rb") as marker:
                        fcntl.flock(marker, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return False
    except OSError:
        # If we cannot establish that the client is idle, evict it.
        return True


def _load_session_policy(workspace_root: Path, project_id: str | None, tier: str) -> str:
    if not project_id:
        return "inherit"
    pdir = _project_dir(workspace_root, project_id)
    if pdir is None:
        return "deny"
    record = _read_json_dict(pdir / "project.json")
    if not record or record.get("id", project_id) != project_id:
        return "deny"
    cu = record.get("computer_use")
    if not isinstance(cu, dict):
        return "inherit"
    val = str(cu.get(tier) or "inherit").strip().lower()
    return val if val in ALLOWED_SESSION_POLICIES else "inherit"


def resolve_permission(
    workspace_root: Path | str,
    project_id: str | None,
    tier: str = "browser",
    *,
    hosted: bool = False,
) -> PermissionDecision:
    """Resolve effective permission from disk (always fail-closed)."""
    if tier not in ALLOWED_TIERS:
        return PermissionDecision(
            tier=tier,
            allowed=False,
            scope="denied",
            global_policy="deny",
            session_policy="deny",
            reason=f"Unsupported Computer Use tier: {tier}",
        )
    if hosted:
        return PermissionDecision(
            tier=tier,
            allowed=False,
            scope="hosted_disabled",
            global_policy="deny",
            session_policy="deny",
            reason="Computer Use is disabled in hosted mode.",
        )
    root = Path(workspace_root).resolve()
    policy = load_global_policy(root)
    global_policy = str(policy.get(f"{tier}_policy") or "ask")
    session_policy = _load_session_policy(root, project_id, tier)
    tier_label = "Desktop control" if tier == "desktop" else "Browser control"
    if session_policy == "deny":
        return PermissionDecision(
            tier=tier,
            allowed=False,
            scope="session_denied",
            global_policy=global_policy,
            session_policy=session_policy,
            reason=f"{tier_label} is blocked for this conversation.",
        )
    if global_policy == "deny":
        return PermissionDecision(
            tier=tier,
            allowed=False,
            scope="global_denied",
            global_policy=global_policy,
            session_policy=session_policy,
            reason=f"{tier_label} is blocked in Settings.",
        )
    if session_policy == "allow_session":
        return PermissionDecision(
            tier=tier,
            allowed=True,
            scope="session",
            global_policy=global_policy,
            session_policy=session_policy,
            reason="Allowed for this conversation session.",
        )
    if global_policy == "allow_always":
        return PermissionDecision(
            tier=tier,
            allowed=True,
            scope="always",
            global_policy=global_policy,
            session_policy=session_policy,
            reason="Allowed always in Settings (revocable anytime).",
        )
    return PermissionDecision(
        tier=tier,
        allowed=False,
        scope="ask",
        global_policy=global_policy,
        session_policy=session_policy,
        reason=(
            f"{tier_label} requires your permission. Choose 'Allow for this chat' "
            "or 'Allow always' in Simjecture."
        ),
    )


def _pending_for(pdir: Path, tier: str | None = None) -> dict[str, Any] | None:
    # The original request file may also contain a pre-upgrade desktop request.
    pending = []
    for filename in _PENDING_FILES.values():
        data = _read_json_dict(pdir / filename)
        if data.get("status") != "pending" or not data.get("id"):
            continue
        if data.get("tier") not in ("browser", "desktop") or (tier and data["tier"] != tier):
            continue
        created = data.get("requested_at")
        if not isinstance(created, (float, int)):
            continue
        expiry = data.get("expires_at", created + 600)
        if isinstance(expiry, (float, int)) and time.time() < expiry:
            data["expires_at"] = expiry
            pending.append(data)
    return min(pending, key=lambda item: item["requested_at"], default=None)


def load_pending_request(
    workspace_root: Path | str, project_id: str | None, *, tier: str | None = None
) -> dict[str, Any] | None:
    """Return the oldest actionable request, keeping browser and desktop independent."""
    pdir = _project_dir(Path(workspace_root), project_id) if project_id else None
    if pdir is None:
        return None
    request = _pending_for(pdir, tier)
    if not request:
        return None
    if resolve_permission(workspace_root, project_id, request["tier"]).scope == "ask":
        return request
    # A Settings change or an approval in another chat can resolve one tier.
    if tier is not None:
        return None
    other = "desktop" if request["tier"] == "browser" else "browser"
    return load_pending_request(workspace_root, project_id, tier=other)


def record_pending_request(
    workspace_root: Path | str,
    project_id: str | None,
    *,
    tier: str = "browser",
    action: str = "",
    reason: str = "",
    wait_seconds: float = 0.0,
) -> dict[str, Any] | None:
    """Persist one live approval per tier, shared by concurrent callers."""
    if not project_id or tier not in ALLOWED_TIERS:
        return None
    pdir = _project_dir(Path(workspace_root), project_id)
    if pdir is None:
        return None
    with ReentrantFileLock(pdir / ".computer-use.lock", wait_seconds=5):
        if resolve_permission(workspace_root, project_id, tier).scope != "ask":
            return None
        existing = _pending_for(pdir, tier)
        if existing:
            return existing
        now = time.time()
        payload = {
            "id": uuid.uuid4().hex[:12],
            "tier": tier,
            "action": str(action or "")[:120],
            "reason": str(reason or "")[:500],
            "requested_at": now,
            "expires_at": now + (min(wait_seconds, 600.0) if wait_seconds > 0 else 600.0),
            "waiting": wait_seconds > 0,
            "status": "pending",
        }
        _atomic_private_json(pdir / _PENDING_FILES[tier], payload)
        return payload


def _clear_pending(pdir: Path, tiers: tuple[str, ...], request_id: str | None = None) -> None:
    for filename in _PENDING_FILES.values():
        path = pdir / filename
        data = _read_json_dict(path)
        if data.get("tier") in tiers and (request_id is None or data.get("id") == request_id):
            path.unlink(missing_ok=True)


def clear_pending_request(workspace_root: Path | str, project_id: str | None) -> None:
    pdir = _project_dir(Path(workspace_root), project_id) if project_id else None
    if pdir and any((pdir / name).is_file() for name in _PENDING_FILES.values()):
        with ReentrantFileLock(pdir / ".computer-use.lock", wait_seconds=5):
            _clear_pending(pdir, ("browser", "desktop"))


def set_conversation_permission(
    workspace_root: Path | str,
    project_id: str,
    tier: str,
    decision: str,
    *,
    request_id: str | None = None,
) -> dict[str, Any]:
    """Apply a user decision. Banner responses must match the current request."""
    if tier not in ALLOWED_TIERS:
        raise ValueError(f"Unsupported Computer Use tier: {tier}")
    clean = str(decision or "").strip().lower()
    if clean not in {"allow_session", "allow_always", "deny", "inherit"}:
        raise ValueError("Choose allow_session, allow_always, deny, or inherit")
    root = Path(workspace_root).resolve()
    pdir = _project_dir(root, project_id)
    if pdir is None:
        raise ValueError(f"Unknown conversation: {project_id}")
    with ReentrantFileLock(pdir / ".computer-use.lock", wait_seconds=5):
        if (
            tier == "desktop"
            and clean in {"allow_session", "allow_always"}
            and load_global_policy(root).get("desktop_requires_review")
        ):
            raise ValueError("Review unsupported desktop settings before granting access.")
        if request_id is not None:
            pending = _pending_for(pdir, tier)
            if (
                not pending
                or pending["id"] != request_id
                or resolve_permission(root, project_id, tier).scope != "ask"
            ):
                raise ValueError("This permission request is no longer active.")
        proj_path = pdir / "project.json"
        record = _read_json_dict(proj_path)
        if not record or record.get("id", project_id) != project_id:
            raise ValueError(f"Missing project metadata for {project_id}")
        raw_cu = record.get("computer_use")
        cu = dict(raw_cu) if isinstance(raw_cu, dict) else {}
        cu[tier] = "inherit" if clean == "allow_always" else clean
        record["computer_use"] = cu
        record["updated_at"] = time.time()
        _atomic_private_json(proj_path, record)
        if clean == "allow_always":
            save_global_policy(root, {f"{tier}_policy": "allow_always"})
        _clear_pending(pdir, (tier,))
        return resolve_permission(root, project_id, tier).to_dict()


def require_permission(
    workspace_root: Path | str,
    project_id: str | None,
    *,
    tier: str = "browser",
    action: str = "",
    reason: str = "",
    hosted: bool = False,
    wait_seconds: float = 0.0,
) -> PermissionDecision:
    """Enforce server-side permission, optionally waiting live for user approval."""
    decision = resolve_permission(workspace_root, project_id, tier, hosted=hosted)
    if decision.allowed:
        return decision
    pending = None
    if decision.scope == "ask" and project_id:
        pending = record_pending_request(
            workspace_root,
            project_id,
            tier=tier,
            action=action,
            reason=reason or f"Agent requested {tier} control ({action or 'action'})",
            wait_seconds=wait_seconds,
        )
        if pending is None:
            decision = resolve_permission(workspace_root, project_id, tier, hosted=hosted)
            if decision.allowed:
                return decision
        elif wait_seconds > 0:
            deadline = time.monotonic() + min(float(wait_seconds), 600.0)
            while True:
                pdir = _project_dir(Path(workspace_root), project_id)
                current = _pending_for(pdir, tier) if pdir else None
                decision = resolve_permission(workspace_root, project_id, tier, hosted=hosted)
                if decision.allowed:
                    # The grant may have come from Settings or another conversation.
                    if pdir:
                        with ReentrantFileLock(pdir / ".computer-use.lock", wait_seconds=5):
                            _clear_pending(pdir, (tier,), pending["id"])
                    return decision
                if decision.scope != "ask":
                    pending = None
                    break
                remaining = deadline - time.monotonic()
                if remaining <= 0 or not current or current["id"] != pending["id"]:
                    expired = remaining <= 0 or time.time() >= pending["expires_at"]
                    raise ComputerUsePermissionError(
                        f"{tier.title()} control approval "
                        + ("timed out. Request access again." if expired else "was canceled."),
                        tier=tier,
                        code="permission_timeout" if expired else "permission_denied",
                        global_policy=decision.global_policy,
                        session_policy=decision.session_policy,
                    )
                time.sleep(min(0.2, remaining))
    code = "permission_required" if decision.scope == "ask" else "permission_denied"
    raise ComputerUsePermissionError(
        decision.reason,
        tier=tier,
        code=code,
        global_policy=decision.global_policy,
        session_policy=decision.session_policy,
        pending_request=pending,
    )


def revoke_all_permissions(
    workspace_root: Path | str,
    *,
    target_policy: str = "ask",
    tiers: tuple[str, ...] = ("browser", "desktop"),
) -> dict[str, Any]:
    """Revoke global 'allow_always' and every conversation's 'allow_session' grant."""
    if target_policy not in {"ask", "deny"}:
        raise ValueError("Revoke target policy must be ask or deny")
    selected = tuple(t for t in tiers if t in ALLOWED_TIERS) or ("browser", "desktop")
    root = Path(workspace_root).resolve()
    policy = save_global_policy(root, {f"{t}_policy": target_policy for t in selected})
    projects_root = root.parent / "projects"
    cleared_conversations = 0
    if projects_root.is_dir() and not projects_root.is_symlink():
        for proj_path in projects_root.glob("*/project.json"):
            if proj_path.is_symlink() or proj_path.parent.is_symlink():
                continue
            record = _read_json_dict(proj_path)
            cu = record.get("computer_use")
            changed = False
            if isinstance(cu, dict):
                next_cu = dict(cu)
                for tier_key in selected:
                    if next_cu.get(tier_key) == "allow_session":
                        next_cu[tier_key] = "inherit"
                        changed = True
                if changed:
                    record["computer_use"] = next_cu
                    record["updated_at"] = time.time()
                    _atomic_private_json(proj_path, record)
                    cleared_conversations += 1
            _clear_pending(proj_path.parent, selected)
    return {
        "policy": policy,
        "revoked_sessions": cleared_conversations,
    }


def reset_desktop_restrictions(root: Path) -> None:
    """After explicit review, discard legacy restrictions and require fresh consent."""
    if not load_global_policy(root).get("desktop_requires_review"):
        raise ValueError("There are no unsupported desktop settings to clear.")
    # Keep new calls blocked until every legacy grant has been removed.
    policy = revoke_all_permissions(root, target_policy="deny", tiers=("desktop",))["policy"]
    policy.pop("desktop_requires_review", None)
    policy["desktop_policy"] = "ask"
    _atomic_private_json(root / POLICY_FILENAME, policy)


def append_audit_entry(
    workspace_root: Path | str,
    project_id: str | None,
    *,
    tier: str,
    action: str,
    details: dict[str, Any] | None = None,
    ok: bool = True,
) -> None:
    """Append one redacted JSONL audit entry for a Computer Use action."""
    root = Path(workspace_root).resolve()
    pdir = _project_dir(root, project_id) if project_id else None
    target = (pdir / AUDIT_LOG_FILENAME) if pdir is not None else (root / AUDIT_LOG_FILENAME)
    safe_details: dict[str, Any] = {}
    if isinstance(details, dict):
        for k, v in details.items():
            key = str(k)
            if (
                key.lower() in {"text", "value", "arguments", "selector"}
                or any(
                    tok in key.lower() for tok in ("password", "secret", "token", "cookie", "key")
                )
                or isinstance(v, (dict, list, tuple))
            ):
                safe_details[key] = "[redacted]"
            elif key.lower() == "url":
                try:
                    url = urlsplit(str(v))
                    safe_details[key] = f"{url.scheme}://{url.hostname}" if url.hostname else ""
                except ValueError:
                    safe_details[key] = "[redacted]"
            elif isinstance(v, (int, float, bool)) or v is None:
                safe_details[key] = v
            else:
                safe_details[key] = str(v)[:300]
    entry = {
        "time": time.time(),
        "tier": tier,
        "action": str(action)[:120],
        "ok": bool(ok),
        "details": safe_details,
    }
    with suppress(OSError):
        target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        if target.is_symlink():
            return
        flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT
        flags |= getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        fd = os.open(target, flags, 0o600)
        try:
            info = os.fstat(fd)
            if stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
                os.write(fd, (json.dumps(entry, separators=(",", ":")) + "\n").encode())
        finally:
            os.close(fd)
