"""Quiet live terminal status formatting and background progress watcher."""

from __future__ import annotations

import shutil
import sys
import threading
import time
from collections import Counter
from pathlib import Path
from typing import Any, TextIO


def _study_status_dynamic(root: str | Path) -> dict[str, Any]:
    facade = sys.modules.get("conjecture_solver.study_status")
    reader = getattr(facade, "study_status", None) if facade is not None else None
    if callable(reader):
        result = reader(root)
        if isinstance(result, dict):
            return result
    from .core import study_status

    return study_status(root)


def status_line(status: dict[str, Any]) -> str:
    counts = status["experiment_counts"]
    placement = ""
    if status.get("execution_backend") == "worker-pool":
        active = Counter(
            e["machine"]
            for e in status["experiments"]
            if e.get("machine") and e["status"] in {"queued", "running"}
        )
        unreachable = sorted(
            {
                e["machine"]
                for e in status["experiments"]
                if e.get("machine") and e.get("transport_status") == "unreachable"
            }
        )
        if active:
            placement += " | workers " + ", ".join(
                f"{name}:{n}" for name, n in sorted(active.items())
            )
        if unreachable:
            placement += " | SSH unreachable " + ", ".join(unreachable)
    swarm_counts = (status.get("swarm") or {}).get("counts") or {}
    if swarm_counts.get("total", 0) > 0:
        placement += (
            f" | swarm {swarm_counts.get('running', 0)} running / "
            f"{swarm_counts.get('succeeded', 0)} done / "
            f"{swarm_counts.get('failed', 0)} failed ({swarm_counts.get('total', 0)} total)"
        )
    return (
        f"{status['mode']} · {status['backend']}/{status['model']} · "
        f"{status.get('execution_backend', 'bubblewrap')} | "
        f"{status['activity']} | {int(status['elapsed']) // 60:02d}:"
        f"{int(status['elapsed']) % 60:02d} elapsed · {int(status['remaining']) // 60}m left | "
        f"jobs {counts.get('running', 0)} running / {counts.get('succeeded', 0)} done / "
        f"{counts.get('failed', 0)} failed | "
        f"reviews {sum(r.get('status') == 'queued' for r in status['reviews'])} queued · "
        f"oversight {status.get('oversight_count', 0)} | "
        f"tokens {status['usage']['input_tokens']:,} in / "
        f"{status['usage']['output_tokens']:,} out · "
        f"provider wait {status.get('provider_wait_seconds', 0) / 60:.1f}m{placement}"
    )


class TerminalProgress:
    def __init__(
        self,
        root: str | Path,
        *,
        quiet: bool = False,
        stream: TextIO | None = None,
    ) -> None:
        self.root = root
        self.quiet = quiet
        self.stream: TextIO = stream or sys.stderr
        self.stop = threading.Event()
        self.thread: threading.Thread | None = None
        self.tty_drawn = False

    def __enter__(self) -> TerminalProgress:
        if not self.quiet:
            self.thread = threading.Thread(target=self._watch, daemon=True)
            self.thread.start()
        return self

    def _watch(self) -> None:
        previous: tuple[Any, ...] | None = None
        last = 0.0
        tty = self.stream.isatty()
        while not self.stop.is_set():
            status = _study_status_dynamic(self.root)
            key = (
                status["activity"],
                status["experiment_counts"],
                [(r.get("id"), r.get("status")) for r in status["reviews"]],
                (status.get("swarm") or {}).get("counts"),
            )
            if tty or key != previous or time.monotonic() - last >= 30:
                line = status_line(status)
                if tty:
                    width = shutil.get_terminal_size((120, 24)).columns
                    usage = status["usage"]
                    accounting = (
                        f"Tokens {usage['input_tokens']:,} in / {usage['output_tokens']:,} out | "
                        f"Retry wait {status.get('provider_wait_seconds', 0) / 60:.1f}m | "
                        f"Requests {status['usage_details']['requests']}"
                    )
                    if self.tty_drawn:
                        self.stream.write("\033[F")
                    self.stream.write("\r\033[K" + line[: max(20, width - 1)] + "\n")
                    self.stream.write("\r\033[K" + accounting[: max(20, width - 1)])
                    self.tty_drawn = True
                else:
                    self.stream.write(line + "\n")
                self.stream.flush()
                previous, last = key, time.monotonic()
            self.stop.wait(1)

    def __exit__(self, *exc: object) -> None:
        self.stop.set()
        if self.thread:
            self.thread.join(timeout=2)
            prefix = "\r\033[K\033[F\033[K" if self.tty_drawn else ""
            self.stream.write(prefix + status_line(_study_status_dynamic(self.root)) + "\n")
            self.stream.write(f"Records: {self.root}\n")
            self.stream.flush()
