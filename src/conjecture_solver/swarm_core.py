"""Shared domain models, DAG validation, and locked board primitives for swarms.

Used by both interactive workspace swarms (``web/swarm.py``) and autonomous
research study swarms (``research_swarm.py``). Zero imports from ``web/``,
``Workspace``, or ``ResearchService``.
"""

from __future__ import annotations

import contextlib
import fcntl
import json
import os
import re
import time
import uuid
from collections import deque
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

SWARM_STRATEGIES: frozenset[str] = frozenset(
    {"parallel_explore", "divide_and_conquer", "adversarial_verify", "custom"}
)
SWARM_ROLES: frozenset[str] = frozenset(
    {
        "coordinator",
        "explorer",
        "analyst",
        "solver",
        "verifier",
        "falsifier",
        "critic",
        "synthesizer",
        "worker",
    }
)
SWARM_ACTIVE_STATES: frozenset[str] = frozenset({"waiting_deps", "queued", "running"})
SWARM_TERMINAL_STATES: frozenset[str] = frozenset(
    {
        "succeeded",
        "completed",
        "failed",
        "blocked",
        "cancelled",
        "timed_out",
        "interrupted",
        "skipped",
    }
)
SWARM_NON_SUCCESS_TERMINAL: frozenset[str] = frozenset(
    {"failed", "blocked", "cancelled", "timed_out", "interrupted", "skipped"}
)
SWARM_SUCCESS_STATES: frozenset[str] = frozenset({"succeeded", "completed"})
MAX_BOARD_MESSAGE_CHARS: int = 8000
DEFAULT_MAX_CONCURRENT: int | None = None  # None = uncapped (run all ready workers)

_MENTION_RE = re.compile(r"(?<![A-Za-z0-9_])@([A-Za-z0-9][A-Za-z0-9._-]{0,79})")


class SwarmMemberSpec(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    name: str = Field(min_length=2, max_length=80)
    role: str = Field(default="worker", min_length=2, max_length=40)
    task: str = Field(min_length=8, max_length=8000)
    completion_criteria: str = Field(min_length=8, max_length=4000)
    outputs: list[str] = Field(min_length=1, max_length=32)
    input_files: list[str] | None = None
    depends_on: list[str] = Field(default_factory=list)
    timeout_seconds: float = Field(default=600.0, ge=5, le=7200, allow_inf_nan=False)
    backend: str | None = Field(default=None, max_length=30)
    model: str | None = Field(default=None, max_length=200)
    reasoning_effort: str | None = Field(default=None, max_length=20)
    skills: list[str] | None = Field(default=None, max_length=16)


class SwarmSpec(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    title: str = Field(default="Research swarm", min_length=2, max_length=140)
    objective: str = Field(default="", max_length=8000)
    strategy: str = Field(default="parallel_explore", max_length=40)
    members: list[SwarmMemberSpec] = Field(min_length=1)
    max_concurrent: int | None = Field(default=DEFAULT_MAX_CONCURRENT, ge=1)
    wait: bool = False

    @field_validator("max_concurrent", mode="before")
    @classmethod
    def _reject_bool_max_concurrent(cls, value: Any) -> Any:
        if isinstance(value, bool):
            raise ValueError("max_concurrent must be an integer >= 1 or null")
        return value


def _relative_path(name: str) -> Path:
    path = Path(name)
    if (
        not isinstance(name, str)
        or not name
        or path.is_absolute()
        or ".." in path.parts
        or path == Path(".")
    ):
        raise ValueError("Use a nonempty relative file path without parent traversal")
    return path


def _output_path(name: str) -> Path:
    path = _relative_path(name)
    if path.parts[0] == "HELPER_RESULT.json":
        raise ValueError(
            "Do not include HELPER_RESULT.json in outputs; list only deliverable files."
        )
    if path.parts[0] in {"inputs", "CONTEXT.json"}:
        raise ValueError("Helper output must be a new deliverable, not its inputs or handoff file")
    return path


def slugify(value: str, fallback: str = "swarm") -> str:
    cleaned = re.sub(r"[^a-z0-9]+", "-", str(value or "").lower()).strip("-")[:48].rstrip("-")
    return cleaned or fallback


def _clean_member_outputs(member: SwarmMemberSpec) -> list[str]:
    cleaned_outputs = [_output_path(item).as_posix() for item in member.outputs]
    if len(set(cleaned_outputs)) != len(cleaned_outputs):
        raise ValueError(f"Member {member.name!r} outputs must be distinct relative paths")
    return cleaned_outputs


def validate_swarm_spec(payload: dict[str, Any] | SwarmSpec) -> tuple[SwarmSpec, dict[str, int]]:
    raw = payload.model_dump() if isinstance(payload, SwarmSpec) else payload
    spec = SwarmSpec.model_validate(raw)
    if spec.strategy not in SWARM_STRATEGIES:
        raise ValueError(f"Unsupported swarm strategy: {spec.strategy}")
    names: list[str] = []
    seen_lower: set[str] = set()
    for member in spec.members:
        key = member.name.lower()
        if key in seen_lower:
            raise ValueError(f"Duplicate swarm member name: {member.name}")
        seen_lower.add(key)
        names.append(member.name)
        member.outputs = _clean_member_outputs(member)
    name_set = set(names)
    indegree = {name: 0 for name in names}
    children: dict[str, list[str]] = {name: [] for name in names}
    for member in spec.members:
        if len(set(member.depends_on)) != len(member.depends_on):
            raise ValueError(f"Member {member.name!r} lists duplicate dependencies")
        for dep in member.depends_on:
            if dep == member.name:
                raise ValueError(f"Member {member.name!r} cannot depend on itself")
            if dep not in name_set:
                raise ValueError(f"Member {member.name!r} depends on unknown member {dep!r}")
            children[dep].append(member.name)
            indegree[member.name] += 1
    queue = deque(name for name, deg in indegree.items() if deg == 0)
    stages: dict[str, int] = {name: 0 for name in queue}
    visited = 0
    while queue:
        current = queue.popleft()
        visited += 1
        for nxt in children[current]:
            stages[nxt] = max(stages.get(nxt, 0), stages[current] + 1)
            indegree[nxt] -= 1
            if indegree[nxt] == 0:
                queue.append(nxt)
    if visited != len(names):
        raise ValueError("Swarm member dependencies contain a cycle")
    return spec, stages


def validate_added_member(
    existing_members: list[dict[str, Any]],
    member_payload: dict[str, Any] | SwarmMemberSpec,
) -> tuple[SwarmMemberSpec, int]:
    raw = (
        member_payload.model_dump()
        if isinstance(member_payload, SwarmMemberSpec)
        else member_payload
    )
    member_spec = SwarmMemberSpec.model_validate(raw)
    member_spec.outputs = _clean_member_outputs(member_spec)
    if any(str(m.get("name", "")).lower() == member_spec.name.lower() for m in existing_members):
        raise ValueError(f"Duplicate swarm member name: {member_spec.name}")
    if len(set(member_spec.depends_on)) != len(member_spec.depends_on):
        raise ValueError(f"Member {member_spec.name!r} lists duplicate dependencies")
    if member_spec.name in member_spec.depends_on:
        raise ValueError(f"Member {member_spec.name!r} cannot depend on itself")
    known_names = {str(m["name"]): m for m in existing_members if m.get("name")}
    for dep in member_spec.depends_on:
        if dep not in known_names:
            raise ValueError(f"Unknown upstream member: {dep}")
    stage = max(
        (int(known_names[dep].get("stage", 0)) + 1 for dep in member_spec.depends_on),
        default=0,
    )
    return member_spec, stage


def extract_mentions(content: str) -> list[str]:
    text = str(content or "")
    mentions: list[str] = []
    seen: set[str] = set()
    for match in _MENTION_RE.finditer(text):
        token = match.group(1).rstrip(".")
        if not token:
            continue
        key = token.lower()
        if key not in seen:
            seen.add(key)
            mentions.append(token)
    return mentions


def aggregate_swarm_status(
    member_statuses: list[str],
    *,
    saved_status: str = "running",
    live_controller: bool = False,
) -> str:
    if live_controller or any(status in SWARM_ACTIVE_STATES for status in member_statuses):
        return "running"
    if not member_statuses:
        return saved_status
    if saved_status == "cancelled" or all(status == "cancelled" for status in member_statuses):
        return "cancelled"
    if all(status in SWARM_SUCCESS_STATES for status in member_statuses):
        return "completed"
    if any(status in SWARM_SUCCESS_STATES for status in member_statuses) and any(
        status in SWARM_NON_SUCCESS_TERMINAL for status in member_statuses
    ):
        return "partial"
    if any(
        status in {"failed", "blocked", "timed_out", "interrupted"} for status in member_statuses
    ):
        return "failed"
    if all(status in {"cancelled", "skipped"} for status in member_statuses):
        return "cancelled"
    return saved_status


def summarize_member_counts(member_statuses: list[str]) -> dict[str, int]:
    queued = sum(1 for s in member_statuses if s == "queued")
    waiting = sum(1 for s in member_statuses if s == "waiting_deps")
    running = sum(1 for s in member_statuses if s == "running")
    succeeded = sum(1 for s in member_statuses if s in SWARM_SUCCESS_STATES)
    failed = sum(
        1 for s in member_statuses if s in {"failed", "blocked", "timed_out", "interrupted"}
    )
    cancelled = sum(1 for s in member_statuses if s == "cancelled")
    skipped = sum(1 for s in member_statuses if s == "skipped")
    return {
        "total": len(member_statuses),
        "active": queued + waiting + running,
        "queued": queued,
        "waiting": waiting,
        "running": running,
        "succeeded": succeeded,
        "failed": failed,
        "cancelled": cancelled,
        "skipped": skipped,
    }


@contextlib.contextmanager
def swarm_lock(swarm_dir: Path) -> Iterator[None]:
    root = Path(swarm_dir)
    root.mkdir(parents=True, exist_ok=True)
    with (root / ".lock").open("a", encoding="utf-8") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)


def _iter_board_entries_with_head(swarm_dir: Path) -> tuple[int, list[dict[str, Any]]]:
    path = Path(swarm_dir) / "board.jsonl"
    if not path.is_file() or path.is_symlink():
        return 0, []
    entries: list[dict[str, Any]] = []
    seq_cursor = 0
    with path.open("r", encoding="utf-8", errors="replace") as stream:
        for line in stream:
            line = line.strip()
            if not line:
                continue
            try:
                item = json.loads(line)
            except ValueError:
                continue
            if not isinstance(item, dict):
                continue
            raw_seq = item.get("seq")
            if isinstance(raw_seq, int) and not isinstance(raw_seq, bool) and raw_seq > 0:
                seq_cursor = max(seq_cursor, raw_seq)
            else:
                seq_cursor += 1
                item = {**item, "seq": seq_cursor}
            entries.append(item)
    return seq_cursor, entries


def _iter_board_entries(swarm_dir: Path) -> list[dict[str, Any]]:
    return _iter_board_entries_with_head(swarm_dir)[1]


def board_head_seq(swarm_dir: Path) -> int:
    return _iter_board_entries_with_head(swarm_dir)[0]


def read_board_with_head(
    swarm_dir: Path, *, since_seq: int = 0, limit: int = 120
) -> tuple[int, list[dict[str, Any]]]:
    head, entries = _iter_board_entries_with_head(swarm_dir)
    if limit <= 0:
        return head, []
    if since_seq > 0:
        return head, [entry for entry in entries if entry["seq"] > since_seq][:limit]
    return head, entries[-limit:]


def read_board(swarm_dir: Path, *, since_seq: int = 0, limit: int = 120) -> list[dict[str, Any]]:
    if limit <= 0:
        return []
    return read_board_with_head(swarm_dir, since_seq=since_seq, limit=limit)[1]


def append_board(
    swarm_dir: Path,
    *,
    sender: str,
    sender_role: str = "worker",
    content: str,
    recipient: str = "all",
    kind: str = "message",
    attachments: list[str] | None = None,
    lock_held: bool = False,
) -> dict[str, Any]:
    text_body = str(content or "").strip()
    if not text_body or len(text_body) > MAX_BOARD_MESSAGE_CHARS:
        raise ValueError(f"Board message must be 1 to {MAX_BOARD_MESSAGE_CHARS} characters")
    root = Path(swarm_dir)
    board_path = root / "board.jsonl"
    ctx = contextlib.nullcontext() if lock_held else swarm_lock(root)
    with ctx:
        root.mkdir(parents=True, exist_ok=True)
        if board_path.is_symlink():
            raise ValueError("Board file cannot be a symlink")
        next_seq = board_head_seq(root) + 1
        entry: dict[str, Any] = {
            "seq": next_seq,
            "id": "msg_" + uuid.uuid4().hex[:14],
            "timestamp": time.time(),
            "sender": str(sender)[:80],
            "sender_role": str(sender_role or "worker")[:40],
            "recipient": str(recipient or "all")[:80],
            "kind": str(kind or "message")[:32],
            "content": text_body,
            "attachments": [str(a)[:240] for a in (attachments or [])[:16]],
        }
        with board_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
            fh.flush()
            os.fsync(fh.fileno())
    return entry
