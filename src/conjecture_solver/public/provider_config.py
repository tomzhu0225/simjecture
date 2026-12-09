"""Hosted provider configuration: primary/backup models and thinking-effort translation."""

from __future__ import annotations

from typing import Any

ALLOWED_EFFORT_VALUES = ("low", "medium", "high", "xhigh", "max", "ultra")
_ALLOWED_EFFORT_SET = frozenset(ALLOWED_EFFORT_VALUES)
_LOW_EFFORTS = frozenset({"low", "minimal", "none", "off"})


def _normalize_efforts(raw: Any) -> list[str]:
    if not isinstance(raw, list):
        return []
    out: list[str] = []
    for item in raw:
        if isinstance(item, str):
            val = item.strip().lower()
            if val in _ALLOWED_EFFORT_SET and val not in out:
                out.append(val)
    return out


def _infer_effort_mode(entry: dict[str, Any], base_url: str, model_id: str) -> str:
    explicit = entry.get("effort_mode")
    if isinstance(explicit, str) and explicit.strip():
        return explicit.strip().lower()
    url_lower = base_url.lower()
    model_lower = model_id.lower()
    if "api.deepseek.com" in url_lower or model_lower.startswith("deepseek-"):
        return "deepseek_thinking"
    return "reasoning_effort"


def _normalize_model_entries(raw: dict[str, Any]) -> list[dict[str, Any]]:
    """Return normalized configured model entries preserving primary-first order."""
    if not isinstance(raw, dict):
        return []
    default_efforts = _normalize_efforts(raw.get("reasoning_efforts"))
    default_effort_val = str(raw.get("default_reasoning_effort") or "").strip().lower()
    if default_effort_val not in _ALLOWED_EFFORT_SET:
        default_effort_val = ""
    raw_models = raw.get("models")
    entries: list[dict[str, Any]] = []
    seen: set[str] = set()
    if isinstance(raw_models, list) and raw_models:
        for idx, item in enumerate(raw_models):
            if not isinstance(item, dict):
                continue
            model_id = str(item.get("id") or item.get("model") or "").strip()
            base_url = str(item.get("base_url") or raw.get("base_url") or "").strip()
            api_key = str(item.get("api_key") or raw.get("api_key") or "").strip()
            if not model_id or not base_url or not api_key or model_id in seen:
                continue
            seen.add(model_id)
            efforts = (
                _normalize_efforts(item.get("reasoning_efforts"))
                if "reasoning_efforts" in item
                else list(default_efforts)
            )
            item_default_effort = str(
                item.get("default_reasoning_effort", default_effort_val) or ""
            ).strip().lower()
            if item_default_effort and item_default_effort not in efforts:
                item_default_effort = ""
            is_backup = bool(item.get("backup"))
            is_primary = bool(item.get("primary")) or (idx == 0 and not is_backup)
            role = "backup" if is_backup and not item.get("primary") else (
                "primary" if is_primary else "backup"
            )
            entries.append(
                {
                    "id": model_id,
                    "model": str(item.get("model") or model_id).strip(),
                    "name": str(item.get("name") or model_id).strip(),
                    "base_url": base_url,
                    "api_key": api_key,
                    "reasoning_efforts": efforts,
                    "default_reasoning_effort": item_default_effort,
                    "effort_mode": _infer_effort_mode(item, base_url, model_id),
                    "effort_parameters": item.get("effort_parameters")
                    if isinstance(item.get("effort_parameters"), dict)
                    else {},
                    "request_parameters": item.get("request_parameters")
                    if isinstance(item.get("request_parameters"), dict)
                    else None,
                    "role": role,
                }
            )
    if entries:
        return entries
    model_id = str(raw.get("model") or "").strip()
    base_url = str(raw.get("base_url") or "").strip()
    api_key = str(raw.get("api_key") or "").strip()
    if not (model_id and base_url and api_key):
        return []
    if default_effort_val and default_effort_val not in default_efforts:
        default_effort_val = ""
    return [
        {
            "id": model_id,
            "model": model_id,
            "name": str(raw.get("model_name") or model_id).strip(),
            "base_url": base_url,
            "api_key": api_key,
            "reasoning_efforts": default_efforts,
            "default_reasoning_effort": default_effort_val,
            "effort_mode": _infer_effort_mode(raw, base_url, model_id),
            "effort_parameters": raw.get("effort_parameters")
            if isinstance(raw.get("effort_parameters"), dict)
            else {},
            "request_parameters": None,
            "role": "primary",
        }
    ]


def provider_ready(raw: dict[str, Any]) -> bool:
    return bool(raw.get("public_enabled") is True and _normalize_model_entries(raw))


def _default_entry(raw: dict[str, Any]) -> dict[str, Any] | None:
    entries = _normalize_model_entries(raw)
    if not entries:
        return None
    preferred = str(raw.get("default_model") or raw.get("model") or "").strip()
    if preferred:
        for entry in entries:
            if entry["id"] == preferred:
                return entry
    for entry in entries:
        if entry["role"] == "primary":
            return entry
    return entries[0]


def public_model_catalog(raw: dict[str, Any]) -> dict[str, Any]:
    """Return sanitized model choices safe to expose to browsers (never keys or URLs)."""
    entries = _normalize_model_entries(raw)
    default_item = _default_entry(raw)
    models = [
        {
            "id": e["id"],
            "name": e["name"],
            "reasoning_efforts": list(e["reasoning_efforts"]),
            "default_reasoning_effort": e["default_reasoning_effort"],
            "role": e["role"],
        }
        for e in entries
    ]
    return {
        "models": models,
        "default_model": default_item["id"] if default_item else str(raw.get("model") or ""),
        "default_reasoning_effort": default_item["default_reasoning_effort"]
        if default_item
        else "",
        "can_change_model": len(models) > 1,
        "can_change_effort": any(bool(m["reasoning_efforts"]) for m in models),
    }


def default_hosted_agent(raw: dict[str, Any]) -> dict[str, str]:
    catalog = public_model_catalog(raw)
    return {
        "backend": "builtin",
        "model": catalog["default_model"],
        "reasoning_effort": catalog["default_reasoning_effort"],
    }


def validate_hosted_selection(
    raw: dict[str, Any],
    *,
    backend: Any = None,
    model: Any = None,
    reasoning_effort: Any = None,
) -> dict[str, str]:
    """Validate a visitor's requested hosted model & thinking effort against host policy."""
    if backend not in (None, "", "builtin"):
        raise PermissionError("Agent and model settings are fixed in hosted workspaces.")
    entries = _normalize_model_entries(raw)
    default_item = _default_entry(raw)
    if not entries or default_item is None:
        base_model = str(raw.get("model") or "")
        if model not in (None, "", base_model) or reasoning_effort not in (None, ""):
            raise PermissionError("Agent and model settings are fixed in hosted workspaces.")
        return {"backend": "builtin", "model": base_model, "reasoning_effort": ""}
    by_id = {e["id"]: e for e in entries}
    chosen_id = default_item["id"] if model in (None, "") else str(model).strip()
    if chosen_id not in by_id:
        raise PermissionError("Agent and model settings are fixed in hosted workspaces.")
    entry = by_id[chosen_id]
    if reasoning_effort is None:
        chosen_effort = entry["default_reasoning_effort"]
    else:
        chosen_effort = str(reasoning_effort).strip().lower()
    allowed_efforts = {"", *entry["reasoning_efforts"]}
    if chosen_effort not in allowed_efforts:
        raise PermissionError("Agent and model settings are fixed in hosted workspaces.")
    return {"backend": "builtin", "model": entry["id"], "reasoning_effort": chosen_effort}


def resolve_project_agent(
    raw: dict[str, Any], project_row: dict[str, Any] | None
) -> dict[str, str]:
    """Resolve a project's stored hosted model & thinking effort safely against current policy."""
    fallback = default_hosted_agent(raw)
    if not project_row:
        return fallback
    stored_model = project_row.get("agent_model")
    stored_effort = project_row.get("reasoning_effort")
    if not stored_model and not stored_effort:
        return fallback
    try:
        return validate_hosted_selection(
            raw,
            backend="builtin",
            model=stored_model or fallback["model"],
            reasoning_effort=stored_effort if stored_effort is not None else "",
        )
    except PermissionError:
        return fallback


def _effort_request_params(entry: dict[str, Any], effort: str) -> dict[str, Any]:
    if not effort:
        return {}
    custom = entry.get("effort_parameters") or {}
    if effort in custom and isinstance(custom[effort], dict):
        return dict(custom[effort])
    mode = entry.get("effort_mode", "reasoning_effort")
    if mode == "none":
        return {}
    if mode == "deepseek_thinking":
        return {"thinking": {"type": "disabled" if effort in _LOW_EFFORTS else "enabled"}}
    return {"reasoning_effort": effort}


def resolve_worker_model_configs(
    raw: dict[str, Any],
    *,
    selected_model: str | None = None,
    reasoning_effort: str | None = None,
    role: str = "researcher",
) -> list[dict[str, Any]]:
    """Build ordered [primary, *backup] worker configs with vendor-appropriate effort params."""
    entries = _normalize_model_entries(raw)
    if not entries:
        return [dict(raw)]
    by_id = {e["id"]: e for e in entries}
    default_item = _default_entry(raw) or entries[0]
    if role == "reviewer" and raw.get("reviewer_model"):
        target_id = str(raw["reviewer_model"]).strip()
        primary = by_id.get(target_id)
        if primary is None:
            return [dict(raw) | {"model": target_id}]
    else:
        target_id = (selected_model or "").strip() or default_item["id"]
        primary = by_id.get(target_id, default_item)

    def _materialize(entry: dict[str, Any], effort_val: str) -> dict[str, Any]:
        eff = effort_val if effort_val in entry["reasoning_efforts"] else (
            entry["default_reasoning_effort"] if not effort_val else ""
        )
        base_params = dict(raw.get(role + "_request_parameters", raw.get("request_parameters", {})))
        if isinstance(entry.get("request_parameters"), dict):
            base_params.update(entry["request_parameters"])
        base_params.update(_effort_request_params(entry, eff))
        cfg = dict(raw)
        cfg["model"] = entry["model"]
        cfg["display_model"] = entry["id"]
        cfg["base_url"] = entry["base_url"]
        cfg["api_key"] = entry["api_key"]
        if base_params:
            cfg[role + "_request_parameters"] = base_params
        return cfg

    chosen_effort = (
        str(reasoning_effort).strip().lower()
        if reasoning_effort is not None
        else primary["default_reasoning_effort"]
    )
    ordered = [_materialize(primary, chosen_effort)]
    auto_fallback = raw.get("auto_fallback")
    if auto_fallback is None:
        auto_fallback = len(entries) > 1
    if auto_fallback and len(entries) > 1:
        backups = [e for e in entries if e["id"] != primary["id"] and e["role"] == "backup"]
        if not backups:
            backups = [e for e in entries if e["id"] != primary["id"]]
        for backup in backups:
            ordered.append(_materialize(backup, chosen_effort))
    return ordered
