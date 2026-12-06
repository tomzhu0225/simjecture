"""Reviewer comment ledger import, status updates, and response-letter scaffolding."""

from __future__ import annotations

from typing import Any

from ..writing_engine import (
    extract_review_file_comments,
    load_ledger,
    parse_review_comments,
    save_ledger,
    scaffold_response_letter,
)
from ._writing_api_target import _require_writable, resolve_writing_target


def _merge_comments(
    existing: list[dict[str, Any]], incoming: list[dict[str, Any]], mode: str
) -> list[dict[str, Any]]:
    if mode == "replace":
        return list(incoming)
    merged = list(existing)
    seen_ids = {str(c.get("id") or "") for c in merged}
    for item in incoming:
        cid = str(item.get("id") or f"R1-{len(merged) + 1}")
        if cid in seen_ids:
            suffix = 2
            while f"{cid}-{suffix}" in seen_ids:
                suffix += 1
            item = dict(item) | {"id": f"{cid}-{suffix}"}
            cid = item["id"]
        seen_ids.add(cid)
        merged.append(item)
    return merged


def handle_writing_comments(workspace: Any, payload: dict[str, Any]) -> dict[str, Any]:
    target = resolve_writing_target(
        workspace,
        project_id=payload.get("project_id") or payload.get("id"),
        collection_id=payload.get("collection_id"),
        scope=payload.get("scope"),
        root=payload.get("root"),
    )
    action = str(payload.get("action") or "").strip().lower()
    ledger = load_ledger(target.files_root, state_root=target.state_root)
    if action == "import_text":
        raw_text = payload.get("text")
        if not isinstance(raw_text, str) or not raw_text.strip():
            raise ValueError("Paste reviewer comment text to import")
        source_name = str(payload.get("source_name") or "pasted")[:120]
        parsed = parse_review_comments(raw_text, source_name=source_name)
        mode = str(payload.get("mode") or "merge").strip().lower()
        if mode not in {"merge", "replace"}:
            raise ValueError("mode must be 'merge' or 'replace'")
        ledger["comments"] = _merge_comments(ledger["comments"], parsed, mode)
        if payload.get("manuscript"):
            ledger["manuscript"] = str(payload["manuscript"])
        if payload.get("baseline_snapshot") is not None:
            ledger["baseline_snapshot"] = payload.get("baseline_snapshot")
        saved = save_ledger(target.files_root, ledger, state_root=target.state_root)
        return {
            "project_id": target.target_id,
            "scope": target.scope,
            "action": action,
            "added_count": len(parsed),
            "ledger": saved,
        }
    if action == "import_file":
        rel_path = str(payload.get("path") or "").strip()
        if not rel_path:
            raise ValueError("Specify path of an uploaded review document")
        parsed = extract_review_file_comments(target.files_root, rel_path)
        mode = str(payload.get("mode") or "merge").strip().lower()
        if mode not in {"merge", "replace"}:
            raise ValueError("mode must be 'merge' or 'replace'")
        ledger["comments"] = _merge_comments(ledger["comments"], parsed, mode)
        saved = save_ledger(target.files_root, ledger, state_root=target.state_root)
        return {
            "project_id": target.target_id,
            "scope": target.scope,
            "action": action,
            "added_count": len(parsed),
            "ledger": saved,
        }
    if action == "update_status":
        cid = str(payload.get("comment_id") or "").strip()
        if not cid:
            raise ValueError("Specify comment_id to update")
        updated = None
        for item in ledger["comments"]:
            if str(item.get("id")) == cid:
                for key in ("status", "category", "notes", "title"):
                    if key in payload and payload[key] is not None:
                        item[key] = str(payload[key])
                if "linked_runs" in payload and isinstance(payload["linked_runs"], list):
                    item["linked_runs"] = [str(r) for r in payload["linked_runs"][:32]]
                updated = item
                break
        if updated is None:
            raise ValueError(f"Comment not found: {cid}")
        saved = save_ledger(target.files_root, ledger, state_root=target.state_root)
        return {
            "project_id": target.target_id,
            "scope": target.scope,
            "action": action,
            "comment": updated,
            "ledger": saved,
        }
    if action == "scaffold_response_letter":
        _require_writable(target)
        filename = str(payload.get("filename") or "response_letter.tex").strip()
        res = scaffold_response_letter(
            target.files_root,
            ledger,
            filename=filename,
            overwrite=bool(payload.get("overwrite", False)),
        )
        return res | {
            "project_id": target.target_id,
            "scope": target.scope,
            "action": action,
            "ledger": ledger,
        }
    if action == "save_ledger":
        incoming_ledger = payload.get("ledger")
        if not isinstance(incoming_ledger, dict):
            raise ValueError("Ledger payload must be a JSON object")
        saved = save_ledger(target.files_root, incoming_ledger, state_root=target.state_root)
        return {
            "project_id": target.target_id,
            "scope": target.scope,
            "action": action,
            "ledger": saved,
        }
    raise ValueError(
        "Unsupported comments action; use import_text, import_file, update_status, "
        "scaffold_response_letter, or save_ledger"
    )
