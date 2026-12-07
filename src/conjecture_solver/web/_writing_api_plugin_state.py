"""Persisted Writing plugin toggle, status payload, and catalogue card."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

from .. import writing_engine

PLUGIN_STATE_FILENAME = ".simjecture_writing_plugin.json"


def writing_plugin_state_path(workspace: Any) -> Path:
    """Return ``<runs_root>/.simjecture_writing_plugin.json`` (never a symlink)."""
    runs_root = workspace.root.parent
    if runs_root.is_symlink():
        raise ValueError("Workspace root cannot be a symlink")
    path = runs_root / PLUGIN_STATE_FILENAME
    if path.is_symlink():
        raise ValueError("Linked plugin configuration is not supported")
    return path


def get_writing_plugin_enabled(workspace: Any) -> bool:
    """Read persisted Writing plugin toggle (defaults True so preview works out of the box)."""
    path = writing_plugin_state_path(workspace)
    if not path.is_file():
        return True
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return True
    if isinstance(data, dict) and isinstance(data.get("enabled"), bool):
        return data["enabled"]
    return True


def set_writing_plugin_enabled(workspace: Any, enabled: Any) -> dict[str, Any]:
    if not isinstance(enabled, bool):
        raise ValueError("Specify boolean 'enabled' (true or false)")
    path = writing_plugin_state_path(workspace)
    path.parent.mkdir(parents=True, exist_ok=True)
    record = {
        "schema_version": 1,
        "plugin": "writing",
        "enabled": enabled,
        "updated_at": time.time(),
    }
    tmp = path.with_name(f".writing-plugin.{time.time_ns()}.tmp")
    with workspace.lock():
        try:
            tmp.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
            tmp.replace(path)
        finally:
            tmp.unlink(missing_ok=True)
    return writing_status(workspace) | {"updated_at": record["updated_at"]}


def writing_status(workspace: Any, *, force_refresh: bool = False) -> dict[str, Any]:
    tc = writing_engine.detect_writing_toolchain(force_refresh=force_refresh)
    return tc | {
        "plugin_id": "writing",
        "enabled": get_writing_plugin_enabled(workspace),
    }


def writing_plugin_card(workspace: Any) -> dict[str, Any]:
    """Build the Research tools (#view-tools) card for the Writing (LaTeX & PDF) plugin."""
    tc = writing_engine.detect_writing_toolchain()
    enabled = get_writing_plugin_enabled(workspace)
    installed = bool(tc.get("can_compile"))
    return {
        "id": "writing",
        "name": "Writing (LaTeX & PDF)",
        "kind": "plugin",
        "plugin_id": "writing",
        "category": "Workflow assistance",
        "action": "plugin",
        "enabled": enabled,
        "installed": installed,
        "registered": installed,
        "state": "enabled" if enabled else "disabled",
        "readiness": "passed" if tc.get("ready") else "unchecked",
        "toolchain": tc,
        "description": (
            "Edit and compile LaTeX files, preview rendered PDF pages, compare saved "
            "versions, and track reviewer comments in the Files tab."
        ),
    }
