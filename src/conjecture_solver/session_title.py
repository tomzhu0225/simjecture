"""Fast, zero-extra-roundtrip automatic session/conversation titling helpers.

On Turn 1 of an auto-titled conversation, the initial response agent emits a
single hidden HTML comment line (``<!-- simjecture-title: ... -->``) at the
start of its reply. This module provides:

- Lifecycle predicates protecting explicit and manually renamed titles;
- Streaming-safe prefix/partial-tag stripping so raw markup never flashes in UI;
- Strict plain-text sanitization for English, CJK, and mixed-script titles;
- Clean fallback title derivation when a model omits the hidden marker.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from .workspace_projects import conversation_name

TITLE_SOURCE_AUTO_PROMPT = "auto_prompt"
TITLE_SOURCE_AUTO_AGENT = "auto_agent"
TITLE_SOURCE_AUTO_FALLBACK = "auto_fallback"
TITLE_SOURCE_USER = "user"

MAX_AUTO_TITLE_CHARS = 60
MAX_RAW_TAG_CHARS = 240
EMPTY_AGENT_REPLY = "The agent returned no visible answer. Review any saved files before retrying."
_MAX_SANITIZE_INPUT_CHARS = 160
_TAG_PREFIX_TOKEN = "simjecture-title:"

AUTO_TITLE_PROMPT_INSTRUCTION = (
    "SESSION TITLE (first turn only): Start your reply with a single hidden line "
    "`<!-- simjecture-title: SHORT TITLE -->` summarizing the user's topic "
    "(2-6 words in English or 4-16 chars in the user's language, plain text, "
    "no quotes or trailing punctuation), then a newline and your normal response."
)

_LEADING_TITLE_TAG_RE = re.compile(
    r"^[ \t\r\n]*<!--\s*simjecture-title\s*:([^\r\n]*?)-->[ \t]*(?:\r?\n)*",
    re.IGNORECASE,
)
_LEADING_UNCLOSED_TAG_RE = re.compile(
    r"^[ \t\r\n]*<!--\s*simjecture-title\s*:([^\r\n]*)\r?\n+",
    re.IGNORECASE,
)
_UNFINISHED_TITLE_LINE_RE = re.compile(
    r"^[ \t]*<!--[ \t]*simjecture-title[ \t]*(?::[^\r\n]*)?$", re.IGNORECASE
)
_TRAILING_TITLE_TAG_RE = re.compile(
    r"(?:\r?\n)[ \t]*<!--\s*simjecture-title\s*:([^\r\n]*?)-->[ \t\r\n]*$",
    re.IGNORECASE,
)
_LEADING_LABEL_RE = re.compile(
    r"^(?:session\s+title|title|标题|会话标题)\s*[:：]\s*",
    re.IGNORECASE,
)
_LEADING_MD_RE = re.compile(r"^(?:#+\s+|[-*•]\s+)+")
_FENCE_LINE_RE = re.compile(r"^[ ]{0,3}(`{3,}|~{3,})")

_BALANCED_WRAPPERS: tuple[tuple[str, str], ...] = (
    ("**", "**"),
    ("__", "__"),
    ("`", "`"),
    ("*", "*"),
    ('"', '"'),
    ("'", "'"),
    ("\u201c", "\u201d"),
    ("\u2018", "\u2019"),
    ("\u300c", "\u300d"),
    ("\u300e", "\u300f"),
    ("\u300a", "\u300b"),
)

_TRAILING_PUNCT = ".,;:!?。，；：！？…"

_PLACEHOLDER_TITLES = frozenset(
    {
        "short title",
        "session title",
        "title",
        "untitled",
        "untitled research",
        "new chat",
        "new conversation",
        "conversation",
        "n/a",
        "none",
        "null",
        "标题",
        "会话标题",
        "简短标题",
        "新对话",
        "未命名",
    }
)


def is_auto_title_pending(project: Mapping[str, Any] | None) -> bool:
    """Return True iff the conversation is still awaiting an automatic Turn-1 title."""
    if not isinstance(project, Mapping):
        return False
    if project.get("side_chat"):
        return False
    return project.get("title_source") == TITLE_SOURCE_AUTO_PROMPT


def _has_completed_assistant_turn(project: Mapping[str, Any]) -> bool:
    messages = project.get("messages")
    if not isinstance(messages, list):
        return False
    for msg in messages:
        if not isinstance(msg, Mapping):
            continue
        if (
            msg.get("role") == "assistant"
            and msg.get("status") == "complete"
            and isinstance(msg.get("content"), str)
            and msg["content"].strip()
        ):
            return True
    return False


def should_request_auto_title(
    project: Mapping[str, Any] | None,
    *,
    continuing: bool,
    report_campaign: Any = None,
) -> bool:
    """Return True iff Turn 1 should ask the response agent for a hidden session title."""
    if continuing or report_campaign:
        return False
    if not is_auto_title_pending(project):
        return False
    assert project is not None
    return not _has_completed_assistant_turn(project)


def _strip_control_chars(value: str) -> str:
    chars: list[str] = []
    for ch in value:
        code = ord(ch)
        if ch in "\r\n\t":
            chars.append(" ")
        elif code < 32 or code == 127 or ch in "\u0085\u2028\u2029":
            continue
        else:
            chars.append(ch)
    return re.sub(r"\s+", " ", "".join(chars)).strip()


def sanitize_session_title(raw: Any) -> str | None:
    """Validate and normalize a candidate title into clean plain single-line text."""
    if not isinstance(raw, str):
        return None
    cleaned = _strip_control_chars(raw)
    if not cleaned:
        return None
    cleaned = cleaned.replace("<!--", "").replace("-->", "").strip()
    if len(cleaned) > _MAX_SANITIZE_INPUT_CHARS:
        return None
    cleaned = _LEADING_MD_RE.sub("", cleaned).strip()
    cleaned = _LEADING_LABEL_RE.sub("", cleaned).strip()
    for _ in range(4):
        before = cleaned
        cleaned = cleaned.rstrip(_TRAILING_PUNCT).strip()
        for open_tok, close_tok in _BALANCED_WRAPPERS:
            if (
                cleaned.startswith(open_tok)
                and cleaned.endswith(close_tok)
                and len(cleaned) > len(open_tok) + len(close_tok)
            ):
                cleaned = cleaned[len(open_tok) : len(cleaned) - len(close_tok)].strip()
        cleaned = _LEADING_MD_RE.sub("", cleaned).strip()
        cleaned = _LEADING_LABEL_RE.sub("", cleaned).strip()
        if cleaned == before:
            break
    cleaned = cleaned.rstrip(_TRAILING_PUNCT).strip()
    if len(cleaned) < 2 or not any(ch.isalnum() for ch in cleaned):
        return None
    if cleaned.lower() in _PLACEHOLDER_TITLES:
        return None
    if len(cleaned) > MAX_AUTO_TITLE_CHARS:
        cut = cleaned[:MAX_AUTO_TITLE_CHARS]
        space = cut.rfind(" ")
        if space >= 24:
            cut = cut[:space]
        cleaned = cut.rstrip(_TRAILING_PUNCT + " -").strip()
    if len(cleaned) < 2 or cleaned.lower() in _PLACEHOLDER_TITLES:
        return None
    try:
        return str(conversation_name(cleaned))
    except ValueError:
        return None


def fallback_title_from_prompt(message: str | None, *, max_chars: int = 48) -> str | None:
    """Derive a clean, clause-bounded fallback title from the user's Turn-1 prompt."""
    if not isinstance(message, str):
        return None
    first_line = next((line.strip() for line in message.splitlines() if line.strip()), "")
    if not first_line:
        return None
    cleaned = _LEADING_MD_RE.sub("", _strip_control_chars(first_line)).strip()
    if not cleaned:
        return None
    if len(cleaned) > max_chars:
        cut = cleaned[: max_chars - 1]
        space = cut.rfind(" ")
        if space >= max_chars // 2:
            cut = cut[:space]
        cleaned = cut.rstrip(_TRAILING_PUNCT + " -") + "…"
    cleaned = cleaned.rstrip(".,;:。，；：").strip()
    if not cleaned:
        return None
    try:
        return str(conversation_name(cleaned))
    except ValueError:
        return None


def _is_outside_fenced_code(text: str) -> bool:
    fence_char = ""
    fence_len = 0
    for line in text.splitlines():
        match = _FENCE_LINE_RE.match(line)
        if not match:
            continue
        marker = match.group(1)
        if not fence_char:
            fence_char, fence_len = marker[0], len(marker)
        elif marker[0] == fence_char and len(marker) >= fence_len:
            fence_char, fence_len = "", 0
    return not fence_char


_PARTIAL_NAME_RE = re.compile(r"^simjecture-title[ \t]*$", re.IGNORECASE)
_HEADER_WITH_COLON_RE = re.compile(r"^simjecture-title[ \t]*:", re.IGNORECASE)


def _is_partial_tag_prefix(fragment: str, *, min_len: int = 1) -> bool:
    stripped = fragment.lstrip(" \t")
    if len(stripped) < min_len:
        return False
    if "<!--".startswith(stripped):
        return True
    if not stripped.startswith("<!--"):
        return False
    rest = stripped[4:].lstrip(" \t")
    if not rest:
        return True
    low = rest.lower()
    if "simjecture-title".startswith(low) or _PARTIAL_NAME_RE.match(rest):
        return True
    return bool(
        _HEADER_WITH_COLON_RE.match(rest)
        and "-->" not in rest
        and "\n" not in rest
        and "\r" not in rest
        and len(stripped) <= MAX_RAW_TAG_CHARS
    )


def _strip_trailing_tag(text: str, *, streaming: bool) -> tuple[str | None, str]:
    match = _TRAILING_TITLE_TAG_RE.search(text)
    if match and _is_outside_fenced_code(text[: match.start()]):
        title = sanitize_session_title(match.group(1))
        return title, text[: match.start()].rstrip(" \t\r\n")
    last_nl = text.rfind("\n")
    tail = text[last_nl + 1 :]
    if (streaming and _is_partial_tag_prefix(tail, min_len=2)) or (
        "-->" not in tail and _UNFINISHED_TITLE_LINE_RE.fullmatch(tail)
    ):
        prefix = text[:last_nl] if last_nl >= 0 else ""
        if _is_outside_fenced_code(prefix):
            return None, prefix.rstrip(" \t\r\n")
    return None, text


def strip_title_from_stream(raw_text: str) -> tuple[str | None, str]:
    """Strip complete or in-progress hidden title tags from a live streaming preview."""
    if not raw_text:
        return None, ""
    leading = raw_text.lstrip(" \t\r\n")
    if not leading:
        return None, ""

    match = _LEADING_TITLE_TAG_RE.match(raw_text)
    if match:
        title = sanitize_session_title(match.group(1))
        visible = raw_text[match.end() :]
        tail_title, visible = _strip_trailing_tag(visible, streaming=True)
        return title or tail_title, visible

    if _is_partial_tag_prefix(leading, min_len=1):
        return None, ""

    unclosed = _LEADING_UNCLOSED_TAG_RE.match(raw_text)
    if unclosed:
        candidate = sanitize_session_title(unclosed.group(1).rstrip("- "))
        visible = raw_text[unclosed.end() :]
        tail_title, visible = _strip_trailing_tag(visible, streaming=True)
        return candidate or tail_title, visible

    return _strip_trailing_tag(raw_text, streaming=True)


def extract_and_strip_session_title(raw_text: str) -> tuple[str | None, str]:
    """Extract and remove any hidden title marker from a completed agent response."""
    if not raw_text or "simjecture-title" not in raw_text.lower():
        return None, raw_text

    match = _LEADING_TITLE_TAG_RE.match(raw_text)
    if match:
        title = sanitize_session_title(match.group(1))
        visible = raw_text[match.end() :]
        tail_title, visible = _strip_trailing_tag(visible, streaming=False)
        return title or tail_title, visible

    unclosed = _LEADING_UNCLOSED_TAG_RE.match(raw_text)
    if unclosed:
        candidate = sanitize_session_title(unclosed.group(1).rstrip("- "))
        visible = raw_text[unclosed.end() :]
        tail_title, visible = _strip_trailing_tag(visible, streaming=False)
        return candidate or tail_title, visible

    return _strip_trailing_tag(raw_text, streaming=False)


__all__ = [
    "AUTO_TITLE_PROMPT_INSTRUCTION",
    "EMPTY_AGENT_REPLY",
    "MAX_AUTO_TITLE_CHARS",
    "MAX_RAW_TAG_CHARS",
    "TITLE_SOURCE_AUTO_AGENT",
    "TITLE_SOURCE_AUTO_FALLBACK",
    "TITLE_SOURCE_AUTO_PROMPT",
    "TITLE_SOURCE_USER",
    "extract_and_strip_session_title",
    "fallback_title_from_prompt",
    "is_auto_title_pending",
    "sanitize_session_title",
    "should_request_auto_title",
    "strip_title_from_stream",
]
