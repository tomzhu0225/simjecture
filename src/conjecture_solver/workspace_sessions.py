"""Per-conversation transport continuity, separated by model and connection."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any


def route_key(config: Mapping[str, Any]) -> str:
    fields = {k: config.get(k) for k in ("backend", "model", "base_url", "api_key")}
    return hashlib.sha256(json.dumps(fields, sort_keys=True).encode()).hexdigest()


def context_hash(value: str) -> str:
    """Return the SHA-256 hex digest of UTF-8 text for prompt-cache deduplication."""
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def load_session(directory: str | Path, config: Mapping[str, Any]) -> dict[str, Any]:
    path = Path(directory) / "agent-session.json"
    try:
        session = json.loads(path.read_text())
    except (OSError, ValueError):
        return {}
    if not isinstance(session, dict):
        return {}
    return session if session.get("route") == route_key(config) else {}


def save_session(directory: str | Path, config: Mapping[str, Any], **state: Any) -> None:
    from .web.workspace import private_json

    payload: dict[str, Any] = {"route": route_key(config), **state}
    if "context_hashes" not in state:
        existing = load_session(directory, config)
        existing_hashes = existing.get("context_hashes")
        if isinstance(existing_hashes, dict) and existing_hashes:
            payload["context_hashes"] = existing_hashes
    private_json(Path(directory) / "agent-session.json", payload)


def update_session(
    directory: str | Path, config: Mapping[str, Any], **updates: Any
) -> dict[str, Any]:
    """Merge updates into the matching-route session while preserving existing fields."""
    existing = load_session(directory, config)
    merged: dict[str, Any] = {k: v for k, v in existing.items() if k != "route"}
    for key, value in updates.items():
        if key == "route":
            continue
        if key == "context_hashes" and isinstance(value, Mapping):
            prior_hashes = merged.get("context_hashes")
            combined: dict[str, Any] = (
                dict(prior_hashes) if isinstance(prior_hashes, dict) else {}
            )
            combined.update(value)
            merged["context_hashes"] = combined
        else:
            merged[key] = value
    save_session(directory, config, **merged)
    return {"route": route_key(config), **merged}
