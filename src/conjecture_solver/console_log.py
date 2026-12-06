"""Spool complete command output while rotating the live console view."""

from __future__ import annotations

import contextlib
import gzip
import shutil
import threading
from pathlib import Path
from typing import Any


class ConsoleLog:
    def __init__(
        self,
        source: Any,
        output: Any,
        root: str | Path,
        *,
        segment_bytes: int = 64 * 1024**2,
    ) -> None:
        if segment_bytes <= 0:
            raise ValueError("segment_bytes must be positive")
        self.source = source
        self.output = output
        self.root = Path(root)
        self.segment_bytes = segment_bytes
        self.error: Exception | None = None
        self.thread = threading.Thread(target=self.capture, daemon=True)
        self.thread.start()

    def capture(self) -> None:
        try:
            count = max(
                (
                    int(p.name.split(".")[1])
                    for p in self.root.glob("output.[0-9][0-9][0-9][0-9][0-9][0-9].log.gz")
                ),
                default=0,
            )
            read = getattr(self.source, "read1", self.source.read)
            while block := read(64 * 1024):
                view = memoryview(block)
                while view:
                    room = self.segment_bytes - self.output.tell()
                    if room <= 0:
                        count += 1
                        self.output.flush()
                        self.output.seek(0)
                        target = self.root / f"output.{count:06d}.log.gz"
                        temporary = target.with_name("." + target.name)
                        try:
                            with gzip.GzipFile(
                                filename=temporary, mode="wb", compresslevel=1
                            ) as archive:
                                shutil.copyfileobj(self.output, archive)
                            temporary.replace(target)
                        except BaseException:
                            with contextlib.suppress(OSError):
                                temporary.unlink(missing_ok=True)
                            raise
                        self.output.seek(0)
                        self.output.truncate()
                        room = self.segment_bytes
                    written = self.output.write(view[:room])
                    if written is None:
                        written = len(view[:room])
                    self.output.flush()
                    if written <= 0:
                        raise OSError("Console log output returned zero bytes written")
                    view = view[written:]
        except (OSError, ValueError) as error:
            self.error = error
        finally:
            self.source.close()

    def join(self) -> None:
        self.thread.join()
