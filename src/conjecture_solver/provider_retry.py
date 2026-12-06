"""Provider failure classification and deadline-bounded reconnects."""

from __future__ import annotations

import json
import math
import os
import random
import re
import time
import uuid
from contextlib import suppress
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any

COOLDOWN_FILENAME = "provider_backoff.json"
_RATE_LIMIT_PATTERN = re.compile(
    r"\b429\b|\b529\b|rate[._\-\s]?limit|too[._\-\s]?many[._\-\s]?requests|"
    r"retry[._\-\s]?after|throttl|overloaded[._\-\s]?error|server[._\-\s]?overloaded"
)
_RETRY_AFTER_NUM_PATTERN = re.compile(
    r"(?:retry[._\-\s]*after|try\s+again\s+in|retry\s+in)[\"']?\s*[:=]?\s*"
    r"([0-9]+(?:\.[0-9]+)?)\s*(ms|milliseconds?|s|sec|seconds?|m|min|minutes?)?\b",
    re.IGNORECASE,
)
_RETRY_AFTER_HEADER_PATTERN = re.compile(r"retry-after\s*:\s*([^\r\n\"'}]+)", re.IGNORECASE)


class ProviderFailure(RuntimeError):
    def __init__(
        self,
        category: str = "transient",
        *,
        returncode: int | None = None,
        retry_after: float | None = None,
        rate_limited: bool | None = None,
    ):
        self.category = category
        self.returncode = returncode
        self.retry_after = retry_after
        self.rate_limited = (
            bool(rate_limited) if rate_limited is not None else category == "rate_limit"
        )
        self.retryable = category in {"transient", "rate_limit"}
        super().__init__(f"Provider {category} failure (exit {returncode})")


def _parse_retry_after(text: str) -> float | None:
    match = _RETRY_AFTER_NUM_PATTERN.search(text)
    if match:
        try:
            value = float(match.group(1))
        except ValueError:
            value = -1.0
        if math.isfinite(value) and value >= 0:
            unit = (match.group(2) or "s").lower()
            if unit.startswith("ms") or unit.startswith("millisecond"):
                value /= 1000.0
            elif unit == "m" or unit.startswith("min"):
                value *= 60.0
            return min(3600.0, value)
    header = _RETRY_AFTER_HEADER_PATTERN.search(text)
    if header:
        raw = header.group(1).strip()
        try:
            parsed = parsedate_to_datetime(raw)
        except (TypeError, ValueError):
            return None
        if parsed is not None:
            return min(3600.0, max(0.0, parsed.timestamp() - time.time()))
    return None


def provider_failure(directory, returncode):
    # Only protocol error records and stderr are classified, never assistant prose.
    messages = []
    stderr = directory / "stderr.log"
    if stderr.exists():
        messages.append(stderr.read_text(errors="replace")[-8000:])
    path = directory / "response.json"
    stream_error = False
    completed_turn = False
    if path.exists():
        for line in path.read_text(errors="replace").splitlines():
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if not isinstance(event, dict):
                continue
            if event.get("type") in {"error", "turn.failed"} or event.get("is_error"):
                stream_error = True
                completed_turn = False
                # CLI adapters also put protocol errors in a result field.
                # Successful assistant prose is never inspected as an error.
                messages.extend(
                    json.dumps(event[key]) for key in ("error", "message", "result") if key in event
                )
            elif event.get("type") == "turn.started":
                completed_turn = False
            elif event.get("type") == "turn.completed":
                completed_turn = True
    # Codex can recover after emitting reconnect errors. Its completed turn
    # supersedes those diagnostics only when the CLI also exits successfully.
    if returncode == 0 and completed_turn:
        return None
    if returncode in (0, 124) and not stream_error:
        return None
    raw_text = "\n".join(messages)
    text = raw_text.lower()
    fatal = {
        "authentication": r"\b401\b|invalid.api.key|authentication.error|unauthorized",
        "quota": (
            r"insufficient.quota|quota.exhausted|quota.exceeded|out.of.credits|"
            r"credit.balance|insufficient.balance|payment.required|\b402\b|"
            r"额度.*(?:用尽|耗尽)|余额不足"
        ),
        "permission": r"\b403\b|permission.denied|access.denied|model.not.found|unsupported.model",
    }
    for category, pattern in fatal.items():
        if re.search(pattern, text):
            return ProviderFailure(category, returncode=returncode)
    rate_limited = bool(_RATE_LIMIT_PATTERN.search(text))
    retry_after = _parse_retry_after(raw_text)
    return ProviderFailure(
        "transient",
        returncode=returncode,
        retry_after=retry_after,
        rate_limited=rate_limited,
    )


def _retry_backoff_scale() -> float:
    raw = os.environ.get("SIMJECTURE_RETRY_BACKOFF_SCALE")
    if raw is None or not raw.strip():
        return 1.0
    try:
        value = float(raw)
    except ValueError:
        return 1.0
    if not math.isfinite(value) or value < 0:
        return 1.0
    return value


def retry_delay(attempt: int) -> float:
    return min(60.0, 2.0 ** min(max(attempt, 1), 6)) * _retry_backoff_scale()


def jittered_retry_delay(attempt: int, *, retry_after: float | None = None) -> float:
    base = float(retry_delay(attempt))
    if base <= 0 and retry_after is None:
        return 0.0
    scale = _retry_backoff_scale()
    hint = 0.0 if retry_after is None else min(120.0, max(0.0, float(retry_after))) * scale
    return max(base, hint) * random.uniform(0.5, 1.0)


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    with temp.open("w", encoding="utf-8") as stream:
        json.dump(payload, stream, indent=2, allow_nan=False)
        stream.write("\n")
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temp, path)


def record_provider_cooldown(
    root: Path,
    *,
    delay_seconds: float,
    category: str = "rate_limit",
    source: str = "worker",
) -> float:
    root_path = Path(root)
    path = root_path / COOLDOWN_FILENAME
    now = time.time()
    fatal = category not in {"transient", "rate_limit"}
    clamped = max(0.0, min(300.0, float(delay_seconds)))
    retry_after = now + clamped
    existing_retry_after = 0.0
    existing_fatal = False
    existing_category = None
    if path.is_file():
        with suppress(OSError, ValueError):
            previous = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(previous, dict):
                existing_retry_after = float(previous.get("retry_after") or 0.0)
                existing_fatal = bool(previous.get("fatal", False))
                if isinstance(previous.get("category"), str):
                    existing_category = previous["category"]
    effective_retry_after = max(retry_after, existing_retry_after)
    effective_fatal = fatal or existing_fatal
    effective_category = (
        category if (fatal or not existing_fatal) else (existing_category or category)
    )
    payload = {
        "retry_after": effective_retry_after,
        "category": effective_category,
        "fatal": effective_fatal,
        "source": str(source)[:80],
        "updated_at": now,
    }
    _atomic_write_json(path, payload)
    return effective_retry_after


def provider_cooldown_remaining(root: Path) -> dict[str, Any]:
    default: dict[str, Any] = {
        "remaining_seconds": 0.0,
        "retry_after": 0.0,
        "category": None,
        "fatal": False,
    }
    path = Path(root) / COOLDOWN_FILENAME
    if not path.is_file():
        return default
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default
    if not isinstance(data, dict):
        return default
    retry_after = float(data.get("retry_after") or 0.0)
    fatal = bool(data.get("fatal", False))
    category = data.get("category") if isinstance(data.get("category"), str) else None
    remaining = max(0.0, retry_after - time.time())
    if remaining <= 0.0 and not fatal:
        return default
    return {
        "remaining_seconds": remaining,
        "retry_after": retry_after,
        "category": category,
        "fatal": fatal,
    }


def clear_provider_cooldown(root: Path) -> None:
    with suppress(OSError):
        (Path(root) / COOLDOWN_FILENAME).unlink()


def wait_for_provider(supervisor, error):
    """Keep the absolute deadline and operator controls active during backoff."""
    state = supervisor.state
    root = getattr(supervisor, "root", None)
    state["last_error"] = str(error)
    state["provider_error_category"] = error.category
    if not error.retryable:
        if root is not None:
            record_provider_cooldown(
                root, delay_seconds=0.0, category=error.category, source="supervisor"
            )
        state["status"] = "paused_external_error"
        state["provider_attention"] = {
            "quota": "Provider credit or quota exhausted. Restore credit, then resume this study.",
            "authentication": "Authentication failed. Fix the provider connection, then resume.",
            "permission": "Provider access denied. Check model access, then resume.",
        }.get(error.category, "Provider needs attention before this study can resume.")
        state["activity"] = state["provider_attention"]
        supervisor.event("provider_needs_attention", category=error.category)
        supervisor.save()
        return False
    state["provider_retry_count"] = state.get("provider_retry_count", 0) + 1
    state["provider_consecutive_failures"] = state.get("provider_consecutive_failures", 0) + 1
    delay = jittered_retry_delay(
        state["provider_consecutive_failures"],
        retry_after=getattr(error, "retry_after", None),
    )
    if root is not None:
        if getattr(error, "rate_limited", False) or error.category == "rate_limit":
            record_provider_cooldown(
                root, delay_seconds=delay, category="rate_limit", source="supervisor"
            )
        cooldown = provider_cooldown_remaining(root)
        if cooldown["remaining_seconds"] > delay:
            delay = cooldown["remaining_seconds"]
    delay = min(delay, max(0, state["deadline"] - time.time()))
    state["status"] = "running"
    state["activity"] = "Provider disconnected; waiting to reconnect"
    state["provider_next_retry_at"] = time.time() + delay
    supervisor.event(
        "provider_reconnect_scheduled",
        attempt=state["provider_retry_count"],
        delay_seconds=delay,
        deadline=state["deadline"],
    )
    supervisor.save()
    started = time.monotonic()
    try:
        while (
            time.time() < state["provider_next_retry_at"]
            and not supervisor.boundary()
            and not getattr(supervisor, "finalization_due", lambda: False)()
        ):
            time.sleep(min(0.25, max(0, state["provider_next_retry_at"] - time.time())))
    finally:
        state["provider_wait_seconds"] = (
            state.get("provider_wait_seconds", 0) + time.monotonic() - started
        )
        state.pop("provider_next_retry_at", None)
        supervisor.save()
    return True


def provider_recovered(supervisor):
    root = getattr(supervisor, "root", None)
    if root is not None:
        clear_provider_cooldown(root)
    if supervisor.state.get("provider_consecutive_failures"):
        supervisor.event(
            "provider_reconnected", attempts=supervisor.state["provider_consecutive_failures"]
        )
    supervisor.state["provider_consecutive_failures"] = 0
    supervisor.state.pop("provider_error_category", None)
    supervisor.state.pop("last_error", None)
    supervisor.state.pop("provider_attention", None)
