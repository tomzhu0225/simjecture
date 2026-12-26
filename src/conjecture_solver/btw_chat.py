"""/btw Side Chat lifecycle: forked main-thread history, right-bar listing, and archiving.

A `/btw` side chat is a real Simjecture Workspace conversation marked with
``side_chat: true`` and ``parent_project_id`` so it:
- Inherits the parent's Project (``collection``), linked folders, and agent settings;
- Stays hidden from the left sidebar conversation list (``Workspace.projects()``);
- Runs non-blockingly even while the main conversation has an active turn;
- Injects a frozen snapshot of the main thread's message history (``forked_history.json``)
  into the side-chat prompt so the user never has to re-explain prior context.
"""

from __future__ import annotations

import hashlib
import json
import re
import time
from pathlib import Path
from typing import Any

from .btw_study_snapshot import (
    MAX_STUDY_ENTRY_SUMMARY_CHARS,
    MAX_STUDY_JSON_BYTES,
    MAX_STUDY_NOW_CHARS,
    MAX_STUDY_QUESTION_CHARS,
    MAX_STUDY_RECENT_EXPERIMENTS,
    MAX_STUDY_RECENT_TIMELINE,
    MAX_STUDY_REPORT_CHARS,
    MAX_STUDY_RESULTS_BYTES,
    MAX_STUDY_SWARM_CHARS,
    _format_study_context_block,
    _format_study_preview_entry,
    _snapshot_study_context,
)
from .research_service import put

__all__ = [
    "FORKED_HISTORY_FILE",
    "MAX_BTW_PROMPT_CHARS",
    "MAX_BTW_TITLE_CHARS",
    "MAX_FORK_CHARS",
    "MAX_FORK_MESSAGES",
    "MAX_STUDY_ENTRY_SUMMARY_CHARS",
    "MAX_STUDY_JSON_BYTES",
    "MAX_STUDY_NOW_CHARS",
    "MAX_STUDY_QUESTION_CHARS",
    "MAX_STUDY_RECENT_EXPERIMENTS",
    "MAX_STUDY_RECENT_TIMELINE",
    "MAX_STUDY_REPORT_CHARS",
    "MAX_STUDY_RESULTS_BYTES",
    "MAX_STUDY_SWARM_CHARS",
    "_resolve_root_parent",
    "close_btw_side_chat",
    "create_btw_side_chat",
    "format_forked_history_prompt",
    "list_btw_side_chats",
    "read_forked_history_preview",
    "snapshot_forked_history",
]

FORKED_HISTORY_FILE = "forked_history.json"
MAX_FORK_MESSAGES = 30
MAX_FORK_CHARS = 40000
MAX_BTW_PROMPT_CHARS = 20000
MAX_BTW_TITLE_CHARS = 160

_KEYLESS_ERR_MARKERS = (
    "model",
    "agent",
    "api",
    "endpoint",
    "connection",
    "not installed",
    "cli",
    "configured",
)


def _read_json(path: Path, default: Any = None) -> Any:
    if path.is_symlink() or not path.is_file():
        return {} if default is None else default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {} if default is None else default


def _canonical_sha256(payload: Any) -> str:
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode(
        "utf-8"
    )
    return hashlib.sha256(raw).hexdigest()


def _resolve_root_parent(workspace: Any, project_id: str) -> tuple[str, Path, dict[str, Any]]:
    """Resolve ``project_id`` to a non-side-chat root conversation (prevents nesting)."""
    seen: set[str] = set()
    curr_id = str(project_id or "").strip()
    if not curr_id:
        raise ValueError("Specify parent_project_id")
    while True:
        if curr_id in seen:
            raise ValueError("Cyclic side-chat parent reference")
        seen.add(curr_id)
        conv_dir = workspace.directory(curr_id)
        rec = _read_json(conv_dir / "project.json")
        if rec.get("side_chat") and rec.get("parent_project_id"):
            parent_candidate = str(rec["parent_project_id"]).strip()
            if parent_candidate and parent_candidate not in seen:
                try:
                    workspace.directory(parent_candidate)
                    curr_id = parent_candidate
                    continue
                except ValueError:
                    pass
        return curr_id, conv_dir, rec


def _extract_conversation_messages(conv_dir: Path) -> list[dict[str, Any]]:
    """Read user + assistant turns lock-free (safe while parent has a live turn running)."""
    turns_dir = conv_dir / "turns"
    if not turns_dir.is_dir() or turns_dir.is_symlink():
        return []
    messages: list[dict[str, Any]] = []
    for turn in sorted(turns_dir.iterdir()):
        if not turn.is_dir() or turn.is_symlink():
            continue
        req = _read_json(turn / "request.json")
        if not isinstance(req, dict) or not req:
            continue
        req_text = str(req.get("message") or "").strip()
        req_ts = float(req.get("created_at") or 0.0)
        if req_text:
            role = "system" if req.get("report_campaign") else "user"
            messages.append({"role": role, "text": req_text, "created_at": req_ts})
        events_path = turn / "events.jsonl"
        if events_path.is_file() and not events_path.is_symlink():
            try:
                lines = events_path.read_text(encoding="utf-8", errors="replace").splitlines()
            except OSError:
                lines = []
            reply = ""
            reply_is_error = False
            for line in reversed(lines):
                if not line.strip():
                    continue
                try:
                    ev = json.loads(line)
                except ValueError:
                    continue
                if ev.get("type") == "result":
                    reply = str(ev.get("result") or "").strip()
                    reply_is_error = bool(ev.get("is_error"))
                    break
            if reply and not reply_is_error:
                try:
                    ev_ts = events_path.stat().st_mtime
                except OSError:
                    ev_ts = req_ts
                messages.append({"role": "assistant", "text": reply, "created_at": ev_ts})
    return messages


def snapshot_forked_history(
    parent_id: str,
    parent_dir: Path,
    parent_title: str,
    study_context: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Capture a bounded frozen snapshot of the parent conversation's message history."""
    all_msgs = _extract_conversation_messages(parent_dir)
    total = len(all_msgs)
    kept: list[dict[str, Any]] = []
    used_chars = 0
    for msg in reversed(all_msgs[-MAX_FORK_MESSAGES:]):
        text = str(msg.get("text") or "")
        remaining = MAX_FORK_CHARS - used_chars
        if remaining <= 0:
            break
        if len(text) > remaining:
            text = text[-remaining:]
        kept.append(
            {
                "role": msg["role"],
                "text": text,
                "created_at": float(msg.get("created_at") or 0.0),
            }
        )
        used_chars += len(text)
    kept.reverse()
    truncated_count = max(0, total - len(kept))
    earlier_summary = ""
    if truncated_count > 0:
        first_user = next((m["text"] for m in all_msgs if m.get("role") == "user"), "")
        lead = re.sub(r"\s+", " ", first_user).strip()[:200]
        earlier_summary = (
            f"{truncated_count} earlier message(s) omitted; initial topic: {lead}"
            if lead
            else f"{truncated_count} earlier message(s) omitted."
        )
    doc: dict[str, Any] = {
        "schema_version": 1,
        "parent_project_id": parent_id,
        "parent_title": parent_title,
        "captured_at": time.time(),
        "total_messages": total,
        "truncated_count": truncated_count,
        "earlier_summary": earlier_summary,
        "messages": kept,
    }
    if study_context is not None:
        doc["study_context"] = study_context
    doc["snapshot_sha256"] = _canonical_sha256(doc)
    return doc


def format_forked_history_prompt(conv_dir: Path, *, continuing: bool = False) -> str:
    """Format ``forked_history.json`` as prompt context for a `/btw` side chat."""
    doc = _read_json(conv_dir / FORKED_HISTORY_FILE)
    if not isinstance(doc, dict) or not doc.get("parent_project_id"):
        return ""
    parent_title = str(doc.get("parent_title") or doc["parent_project_id"])
    total = int(doc.get("total_messages") or len(doc.get("messages") or []))
    raw_study = doc.get("study_context")
    study_ctx: dict[str, Any] | None = raw_study if isinstance(raw_study, dict) else None
    if continuing:
        if study_ctx:
            camp = str(study_ctx.get("campaign") or "")
            camp_note = f' (campaign "{camp}")' if camp else ""
            return (
                f'\nMAIN CONVERSATION HISTORY (FORKED CONTEXT): This /btw side chat forked {total} '
                f'message(s) from "{parent_title}" plus an autonomous study snapshot{camp_note}; '
                "both the forked conversation history and autonomous study snapshot from turn 1 "
                "still apply.\n"
            )
        return (
            f'\nMAIN CONVERSATION HISTORY (FORKED CONTEXT): This /btw side chat forked {total} '
            f'message(s) from "{parent_title}"; that prior context from turn 1 still applies.\n'
        )
    lines = [
        f'\nMAIN CONVERSATION HISTORY (FORKED CONTEXT from "{parent_title}", {total} messages):'
    ]
    if doc.get("earlier_summary"):
        lines.append(f"[Earlier context: {doc['earlier_summary']}]")
    messages = doc.get("messages") or []
    if not messages:
        lines.append("(Main conversation had no completed messages yet when forked.)")
    else:
        for msg in messages:
            if not isinstance(msg, dict):
                continue
            role = str(msg.get("role") or "user")
            text = str(msg.get("text") or "").strip()
            if text:
                lines.append(f"- {role}: {text}")
    if study_ctx:
        lines.extend(_format_study_context_block(study_ctx))
    lines.append(
        "This is a focused /btw side chat forked from the main conversation above. "
        "Use this shared context and the project's files to answer concisely without "
        "altering the main thread unless explicitly asked."
    )
    return "\n".join(lines) + "\n"


def read_forked_history_preview(conv_dir: Path, *, limit: int = 16) -> list[dict[str, Any]]:
    """Return a compact preview of forked main-thread messages for UI disclosure."""
    doc = _read_json(conv_dir / FORKED_HISTORY_FILE)
    if not isinstance(doc, dict):
        return []
    max_items = max(0, int(limit))
    if max_items == 0:
        return []
    preview: list[dict[str, Any]] = []
    study_ctx = doc.get("study_context")
    if isinstance(study_ctx, dict) and study_ctx:
        preview.append(_format_study_preview_entry(study_ctx, float(doc.get("captured_at") or 0.0)))
    messages = doc.get("messages")
    msg_slots = max_items - len(preview)
    if isinstance(messages, list) and msg_slots > 0:
        for msg in messages[-msg_slots:]:
            if not isinstance(msg, dict):
                continue
            text = re.sub(r"\s+", " ", str(msg.get("text") or "")).strip()
            preview.append(
                {
                    "role": str(msg.get("role") or "user"),
                    "text": text[:300],
                    "created_at": float(msg.get("created_at") or 0.0),
                }
            )
    return preview


def _summarize_side_chat(conv_dir: Path, rec: dict[str, Any]) -> dict[str, Any]:
    """Build lightweight summary row for right-sidebar listing and switcher."""
    from .web.workspace import alive

    turns_dir = conv_dir / "turns"
    running = False
    message_count = 0
    last_reply_preview = ""
    if turns_dir.is_dir() and not turns_dir.is_symlink():
        for turn in sorted(turns_dir.iterdir()):
            if not turn.is_dir() or turn.is_symlink():
                continue
            req = _read_json(turn / "request.json")
            if not isinstance(req, dict) or not req:
                continue
            message_count += 1
            proc = _read_json(turn / "process.json")
            if proc and alive(proc):
                running = True
            events_path = turn / "events.jsonl"
            if events_path.is_file() and not events_path.is_symlink():
                try:
                    lines = events_path.read_text(encoding="utf-8", errors="replace").splitlines()
                except OSError:
                    lines = []
                for line in reversed(lines):
                    if not line.strip():
                        continue
                    try:
                        ev = json.loads(line)
                    except ValueError:
                        continue
                    if ev.get("type") == "result" and ev.get("result"):
                        message_count += 1
                        if not ev.get("is_error"):
                            clean = re.sub(r"\s+", " ", str(ev["result"])).strip()
                            last_reply_preview = clean[:200]
                        break
    cid = str(rec.get("id") or conv_dir.name)
    forked_count = int(rec.get("forked_message_count") or 0)
    return {
        "project_id": cid,
        "id": cid,
        "title": str(rec.get("name") or "Side chat"),
        "parent_project_id": str(rec.get("parent_project_id") or ""),
        "parent_title": str(rec.get("parent_title") or ""),
        "forked_message_count": forked_count,
        "forked_history_count": forked_count,
        "forked_study_attached": bool(rec.get("forked_study_attached", False)),
        "study_campaign": str(rec.get("study_campaign") or ""),
        "message_count": message_count,
        "running": running,
        "archived": bool(rec.get("archived", False)),
        "created_at": float(rec.get("created_at") or 0.0),
        "updated_at": float(rec.get("updated_at") or 0.0),
        "last_reply_preview": last_reply_preview,
    }


def list_btw_side_chats(
    workspace: Any, parent_project_id: str, *, include_archived: bool = False
) -> list[dict[str, Any]]:
    """List active (non-archived) `/btw` side chats belonging to ``parent_project_id``."""
    root_id, _, parent = _resolve_root_parent(workspace, parent_project_id)
    rows: list[dict[str, Any]] = []
    if workspace.projects_root.is_dir():
        for proj_file in workspace.projects_root.glob("*/project.json"):
            if proj_file.is_symlink() or proj_file.parent.is_symlink():
                continue
            rec = _read_json(proj_file)
            if not isinstance(rec, dict) or not rec.get("side_chat"):
                continue
            if str(rec.get("parent_project_id") or "") != root_id:
                continue
            # Older workspaces could reuse a deleted parent's date-and-title ID.
            child_time, parent_time = rec.get("created_at"), parent.get("created_at")
            if (
                isinstance(child_time, (int, float))
                and isinstance(parent_time, (int, float))
                and child_time < parent_time
            ):
                continue
            if not include_archived and rec.get("archived"):
                continue
            rows.append(_summarize_side_chat(proj_file.parent, rec))
    rows.sort(key=lambda item: float(item.get("created_at") or 0.0), reverse=True)
    return rows


def _default_btw_title(prompt: str) -> str:
    collapsed = re.sub(r"\s+", " ", prompt or "").strip()
    if not collapsed:
        return "Side chat"
    if len(collapsed) <= 48:
        return collapsed
    return collapsed[:47].rstrip() + "…"


def _record_keyless_turn(conv_dir: Path, prompt: str, send_note: str) -> None:
    """Persist user prompt + clean note when preview server has no configured model/API."""
    now = time.time()
    turn_dir = conv_dir / "turns" / f"{time.time_ns()}"
    turn_dir.mkdir(parents=True, exist_ok=True)
    put(
        turn_dir / "request.json",
        {
            "message": prompt,
            "created_at": now,
            "conversation_refs": [],
        },
    )
    fork_block = format_forked_history_prompt(conv_dir, continuing=False)
    (turn_dir / "prompt.txt").write_text(
        f"{fork_block}\nCURRENT USER REQUEST:\n{prompt}\n",
        encoding="utf-8",
    )
    (turn_dir / "events.jsonl").write_text(
        json.dumps({"type": "result", "result": send_note, "is_error": True}) + "\n",
        encoding="utf-8",
    )


def create_btw_side_chat(
    workspace: Any,
    parent_project_id: str,
    prompt: str = "",
    *,
    title: str | None = None,
    auto_send: bool = True,
    campaign: str | None = None,
    application: Any = None,
) -> dict[str, Any]:
    """Create a `/btw` side chat forked from ``parent_project_id``'s history (non-blocking)."""
    root_id, parent_dir, parent_rec = _resolve_root_parent(workspace, parent_project_id)
    parent_title = str(parent_rec.get("name") or root_id)
    clean_prompt = str(prompt or "").strip()
    if len(clean_prompt) > MAX_BTW_PROMPT_CHARS:
        raise ValueError(f"Side chat prompt must be at most {MAX_BTW_PROMPT_CHARS} characters")
    clean_title = str(title or "").strip() or _default_btw_title(clean_prompt)
    if len(clean_title) > MAX_BTW_TITLE_CHARS:
        raise ValueError(f"Side chat title must be at most {MAX_BTW_TITLE_CHARS} characters")
    study_context = _snapshot_study_context(
        workspace, parent_rec, campaign=campaign, application=application
    )
    fork_doc = snapshot_forked_history(
        root_id, parent_dir, parent_title, study_context=study_context
    )
    now = time.time()
    extra_fields: dict[str, Any] = {
        "side_chat": True,
        "kind": "btw",
        "parent_project_id": root_id,
        "parent_title": parent_title,
        "forked_message_count": int(fork_doc["total_messages"]),
        "forked_study_attached": bool(study_context),
        "archived": False,
        "updated_at": now,
    }
    if study_context and study_context.get("campaign"):
        extra_fields["study_campaign"] = str(study_context["campaign"])
    if parent_rec.get("agent"):
        extra_fields["agent"] = dict(parent_rec["agent"])
    if parent_rec.get("folder_attachments"):
        extra_fields["folder_attachments"] = list(parent_rec["folder_attachments"])
    created = workspace.create(
        {"name": clean_title, "collection": parent_rec.get("collection"), "swarm_mode": "off"},
        extra_fields=extra_fields,
    )
    child_id = created["id"]
    with workspace.lock():
        child_dir = workspace.directory(child_id)
        put(child_dir / FORKED_HISTORY_FILE, fork_doc)
    turn_started = False
    send_note: str | None = None
    if auto_send and clean_prompt:
        try:
            workspace.send(child_id, {"message": clean_prompt})
            turn_started = True
        except ValueError as err:
            err_l = str(err).lower()
            if any(marker in err_l for marker in _KEYLESS_ERR_MARKERS):
                send_note = str(err)
                _record_keyless_turn(child_dir, clean_prompt, send_note)
            else:
                raise
    fresh_rec = _read_json(child_dir / "project.json")
    summary = _summarize_side_chat(child_dir, fresh_rec)
    result: dict[str, Any] = {
        "side_chat": summary,
        "project_id": child_id,
        "parent_project_id": root_id,
        "turn_started": turn_started,
    }
    if send_note:
        result["send_note"] = send_note
    return result


def close_btw_side_chat(
    workspace: Any, parent_project_id: str | None, side_chat_id: str
) -> dict[str, Any]:
    """Archive a `/btw` side chat without deleting any files."""
    clean_id = str(side_chat_id or "").strip()
    if not clean_id:
        raise ValueError("Specify side_chat_id")
    child_dir = workspace.directory(clean_id)
    with workspace.lock():
        rec_path = child_dir / "project.json"
        rec = _read_json(rec_path)
        if not rec.get("side_chat"):
            raise ValueError("Target conversation is not a /btw side chat")
        actual_parent = str(rec.get("parent_project_id") or "")
        if parent_project_id:
            root_id, _, _ = _resolve_root_parent(workspace, parent_project_id)
            if actual_parent and actual_parent != root_id:
                raise ValueError("Side chat does not belong to this conversation")
            actual_parent = actual_parent or root_id
        now = time.time()
        rec["archived"] = True
        rec["archived_at"] = now
        rec["updated_at"] = now
        put(rec_path, rec)
    remaining = list_btw_side_chats(workspace, actual_parent) if actual_parent else []
    return {
        "closed": True,
        "side_chat_id": clean_id,
        "parent_project_id": actual_parent,
        "side_chats": remaining,
    }
