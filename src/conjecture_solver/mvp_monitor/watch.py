"""Streaming console watcher for durable MVP runs."""

from __future__ import annotations

import sys
import time
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any, TextIO

from .formatting import format_human_status
from .models import RunPhase, TranscriptCursor, utc_now
from .monitor import MVPRunMonitor


def watch_run(
    run_directory: str | Path,
    *,
    jsonl: bool = False,
    poll_seconds: float = 0.5,
    output: TextIO | None = None,
    sleep: Callable[[float], None] = time.sleep,
    should_stop: Callable[[], bool] | None = None,
    now: Callable[[], datetime] = utc_now,
) -> int:
    """Follow durable records until a terminal report appears.

    Interrupting this viewer does not cancel the scientific campaign.
    """

    stream = output if output is not None else sys.stdout
    monitor = MVPRunMonitor(run_directory)
    last_event_sequence = 0
    last_cursor = TranscriptCursor()
    last_signature: tuple[Any, ...] | None = None
    try:
        while True:
            snapshot = monitor.snapshot(now=now())
            cursor = snapshot.transcript_cursor
            if last_cursor.inode is not None and (
                cursor.inode != last_cursor.inode or cursor.offset < last_cursor.offset
            ):
                last_event_sequence = 0
            last_cursor = cursor
            events = snapshot.recent_events
            new_events = tuple(event for event in events if event.sequence > last_event_sequence)
            if events:
                last_event_sequence = max(
                    last_event_sequence,
                    max(event.sequence for event in events),
                )
            signature = (
                snapshot.phase,
                snapshot.iterations,
                snapshot.current_action.description if snapshot.current_action else None,
                snapshot.latest_heartbeat.age_seconds if snapshot.latest_heartbeat else None,
                len(snapshot.claims),
                snapshot.report.status if snapshot.report else None,
                snapshot.loop_state.stage,
                snapshot.loop_state.role,
                snapshot.loop_state.cycle,
            )
            if jsonl:
                stream.write(snapshot.model_dump_json() + "\n")
                stream.flush()
            elif signature != last_signature or new_events:
                if last_signature is None:
                    stream.write(format_human_status(snapshot))
                else:
                    for event in new_events:
                        stream.write(f"  {event.summary}\n")
                    if signature[0] != last_signature[0] or snapshot.report is not None:
                        stream.write(format_human_status(snapshot))
                stream.flush()
                last_signature = signature
            if snapshot.phase in {
                RunPhase.COMPLETED,
                RunPhase.CANCELLED,
                RunPhase.PROVIDER_FAILED,
                RunPhase.BUDGET_EXHAUSTED,
                RunPhase.PAUSED,
            }:
                return 0
            if should_stop is not None and should_stop():
                return 0
            sleep(max(0.05, poll_seconds))
    except KeyboardInterrupt:
        if not jsonl:
            stream.write("Stopped watching. The study is still running.\n")
            stream.flush()
        return 0
