"""Persistent native multi-turn history and budget fitting for hosted interactive agents."""

from __future__ import annotations

import contextlib
import json
import os
import tempfile
from pathlib import Path
from typing import Any

from ..workspace_protocol import native_messages, step_messages

SESSION_FILENAME = "interactive-session.json"
SESSION_SCHEMA = 1
_OMISSION_NOTICE = (
    "[Earlier turns were omitted to stay within the request context limit. "
    "All saved files remain in the project workspace.]"
)
_SKIP_FILE_DIRS = frozenset({".simjecture_writing"})


def build_text_history(
    messages: list[dict[str, Any]],
    current_job_id: str,
    *,
    max_messages: int | None = None,
    max_chars: int | None = None,
) -> list[dict[str, Any]]:
    """Format prior SQLite messages into native message dicts without silent truncation."""
    prior: list[tuple[str, str]] = []
    for entry in messages:
        if entry.get("job") == current_job_id:
            continue
        role = entry.get("role")
        content = entry.get("content")
        if role not in {"user", "assistant"} or not isinstance(content, str) or not content:
            continue
        if max_chars is not None and len(content) > max_chars:
            omitted = len(content) - max_chars
            text = f"{content[:max_chars]}\n[... truncated {omitted} chars ...]"
        else:
            text = content
        prior.append((role, text))
    if max_messages is not None and len(prior) > max_messages:
        prior = prior[-max_messages:]
        while prior and prior[0][0] != "user":
            prior.pop(0)
    structured: list[dict[str, Any]] = []
    for role, text in prior:
        if role == "user":
            structured.append(
                {"role": "user", "content": [{"type": "text", "text": "New task:\n" + text}]}
            )
        else:
            structured.append({"role": "assistant", "content": text})
    return structured


def _encoded_size(messages: list[dict[str, Any]]) -> int:
    return len(json.dumps(messages, ensure_ascii=False).encode("utf-8"))


def _split_turns(messages: list[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    turns: list[list[dict[str, Any]]] = []
    current: list[dict[str, Any]] = []
    for msg in messages:
        if msg.get("role") == "user" and current:
            turns.append(current)
            current = [msg]
        else:
            current.append(msg)
    if current:
        turns.append(current)
    return turns


def _compact_tool_messages(turn: list[dict[str, Any]], max_bytes: int) -> list[dict[str, Any]]:
    compacted = [dict(m) for m in turn]
    if _encoded_size(compacted) <= max_bytes:
        return compacted
    tool_indices = [
        i
        for i, m in enumerate(compacted)
        if m.get("role") == "tool" and isinstance(m.get("content"), str)
    ]
    if not tool_indices:
        return compacted
    for limit in (16_000, 4_000, 1_000):
        for i in tool_indices:
            text = compacted[i]["content"]
            if len(text) > limit:
                half = limit // 2
                omitted = len(text) - limit
                compacted[i]["content"] = (
                    f"{text[:half]}\n"
                    f"[... omitted {omitted} chars of tool output ...]\n"
                    f"{text[-half:]}"
                )
        if _encoded_size(compacted) <= max_bytes:
            return compacted
    return compacted


def _truncate_text_middle(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    if limit <= 64:
        return text[: max(0, limit)]
    half = limit // 2
    omitted = len(text) - limit
    return f"{text[:half]}\n[... omitted {omitted} chars ...]\n{text[-half:]}"


def _shrink_message_content(msg: dict[str, Any], limit: int) -> dict[str, Any]:
    updated = dict(msg)
    content = updated.get("content")
    if isinstance(content, str) and len(content) > limit:
        updated["content"] = _truncate_text_middle(content, limit)
    elif isinstance(content, list):
        new_parts = []
        for part in content:
            if (
                isinstance(part, dict)
                and part.get("type") == "text"
                and isinstance(part.get("text"), str)
                and len(part["text"]) > limit
            ):
                new_parts.append({**part, "text": _truncate_text_middle(part["text"], limit)})
            else:
                new_parts.append(part)
        updated["content"] = new_parts
    return updated


def fit_history_to_budget(
    messages: list[dict[str, Any]], max_bytes: int | None
) -> list[dict[str, Any]]:
    """Preserve exact prefix under budget; drop oldest whole turns only when over budget."""
    if not messages or max_bytes is None or max_bytes <= 0:
        return list(messages)
    if _encoded_size(messages) <= max_bytes:
        return list(messages)
    turns = _split_turns(messages)
    notice = {"role": "user", "content": [{"type": "text", "text": _OMISSION_NOTICE}]}
    while len(turns) > 1:
        turns.pop(0)
        candidate = [notice, *(m for turn in turns for m in turn)]
        if _encoded_size(candidate) <= max_bytes:
            return candidate
    dropped_earlier = len(messages) > len(turns[0])
    remaining = _compact_tool_messages(turns[0], max_bytes)
    candidate = [notice, *remaining] if dropped_earlier else remaining
    if _encoded_size(candidate) <= max_bytes:
        return candidate
    # Progressively shrink large message bodies in the sole remaining turn so the
    # request never exceeds max_bytes and permanently bricks the conversation.
    for char_limit in (16_000, 4_000, 1_000, 256, 64):
        shrunk = [_shrink_message_content(m, char_limit) for m in remaining]
        candidate = [notice, *shrunk] if dropped_earlier else shrunk
        if _encoded_size(candidate) <= max_bytes:
            return candidate
    return [notice] if _encoded_size([notice]) <= max_bytes else []


def _collapse_synthetic_terminal(receipts: list[dict[str, Any]]) -> list[dict[str, Any]] | None:
    if len(receipts) != 2:
        return None
    call_msg, tool_msg = receipts
    calls = call_msg.get("tool_calls")
    if (
        call_msg.get("role") != "assistant"
        or tool_msg.get("role") != "tool"
        or not isinstance(calls, list)
        or len(calls) != 1
    ):
        return None
    call = calls[0]
    call_id = str(call.get("id") or "")
    fn_name = str((call.get("function") or {}).get("name") or "")
    if not call_id.startswith("host-terminal-answer") or fn_name != "final_answer":
        return None
    content = tool_msg.get("content")
    if not isinstance(content, str):
        return None
    return [{"role": "assistant", "content": content}]


def extract_turn_messages(steps: list[Any]) -> list[dict[str, Any]]:
    """Serialize executed smolagents steps into provider-agnostic OpenAI native messages."""
    from smolagents.memory import FinalAnswerStep

    raw: list[dict[str, Any]] = []
    for step in steps:
        if isinstance(step, FinalAnswerStep):
            text = str(step.output)
            if not (raw and raw[-1].get("role") == "assistant" and raw[-1].get("content") == text):
                raw.append({"role": "assistant", "content": text})
            continue
        receipts = step_messages(step)
        collapsed = _collapse_synthetic_terminal(receipts)
        raw.extend(collapsed if collapsed is not None else receipts)
    return native_messages(raw)


def load_interactive_history(
    project_dir: Path,
    db_messages: list[dict[str, Any]],
    current_job_id: str,
    *,
    max_bytes: int | None = None,
) -> list[dict[str, Any]]:
    """Load persisted native interactive history, falling back to full SQLite text history."""
    session_path = project_dir / SESSION_FILENAME
    history: list[dict[str, Any]] | None = None
    last_job: str | None = None
    try:
        if session_path.is_file() and not session_path.is_symlink():
            payload = json.loads(session_path.read_text(encoding="utf-8"))
            if (
                isinstance(payload, dict)
                and payload.get("schema") == SESSION_SCHEMA
                and isinstance(payload.get("messages"), list)
                and all(isinstance(m, dict) and "role" in m for m in payload["messages"])
            ):
                history = list(payload["messages"])
                raw_last = payload.get("last_job")
                last_job = raw_last if isinstance(raw_last, str) and raw_last else None
    except (OSError, ValueError):
        history = None
    if history is None:
        history = build_text_history(db_messages, current_job_id)
    elif last_job and db_messages:
        # Merge any SQLite turns (e.g. autonomous study/reproduce summaries or
        # interrupted turns) recorded strictly after the saved interactive session.
        last_idx = -1
        for idx, entry in enumerate(db_messages):
            if entry.get("job") == last_job:
                last_idx = idx
        if last_idx >= 0 and last_idx + 1 < len(db_messages):
            tail_entries = db_messages[last_idx + 1 :]
            tail_history = build_text_history(tail_entries, current_job_id)
            if tail_history:
                history.extend(tail_history)
    return fit_history_to_budget(history, max_bytes)


def save_interactive_history(
    project_dir: Path,
    prior_history: list[dict[str, Any]],
    steps: list[Any],
    *,
    job_id: str,
    succeeded: bool,
) -> None:
    """Persist native turn history atomically with 0o600 permissions outside files/."""
    has_tool_receipts = any(
        getattr(step, "tool_calls", None) and getattr(step, "observations", None) for step in steps
    )
    if not succeeded and not has_tool_receipts:
        return
    turn_messages = extract_turn_messages(steps)
    if not turn_messages:
        return
    combined = [*prior_history, *turn_messages]
    project_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    target = project_dir / SESSION_FILENAME
    fd, tmp_name = tempfile.mkstemp(prefix=".interactive-session-", dir=project_dir)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(
                {"schema": SESSION_SCHEMA, "last_job": job_id, "messages": combined},
                handle,
                ensure_ascii=False,
            )
        os.replace(tmp_name, target)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp_name)
        raise


def visible_project_files(project_dir: Path, *, limit: int = 100) -> list[str]:
    """Return sorted relative paths of user-visible files in files/ (excluding internal caches)."""
    files_root = project_dir / "files"
    if not files_root.is_dir():
        return []
    found: list[str] = []
    for path in sorted(files_root.rglob("*")):
        if path.is_symlink() or not path.is_file():
            continue
        rel = path.relative_to(files_root)
        if any(part in _SKIP_FILE_DIRS for part in rel.parts):
            continue
        found.append(rel.as_posix())
    if len(found) > limit:
        extra = len(found) - limit
        return [*found[:limit], f"... (+{extra} more)"]
    return found
