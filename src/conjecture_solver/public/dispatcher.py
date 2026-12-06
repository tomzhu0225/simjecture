"""Background job dispatcher supervising hosted worker subprocesses."""

from __future__ import annotations

import contextlib
import json
import os
import signal
import subprocess
import sys
import time
from typing import Any

from ..mvp_launch import read_process_identity
from .deletion import ProjectDeletion
from .lifecycle import GuestLifecycle


class Dispatcher:
    def __init__(self, store: Any, settings: dict[str, Any]) -> None:
        self.store, self.settings = store, settings
        self.children: dict[int, subprocess.Popen[Any]] = {}
        self.stopping: dict[int, float] = {}

    def tick(self) -> None:
        for pid, child in list(self.children.items()):
            if child.poll() is not None:
                del self.children[pid]
        with self.store.connect() as db:
            running = [dict(row) for row in db.execute("SELECT * FROM jobs WHERE status='running'")]
        for job in running:
            identity = read_process_identity(job["pid"]) if job["pid"] else None
            expected = json.loads(job["process_identity"]) if job["process_identity"] else None
            actual = identity.model_dump(mode="json") if identity else None
            alive = bool(actual and expected and actual["starttime"] == expected["starttime"])
            if not alive and time.time() - job["started"] > 5:
                changed = self.store.update(
                    job["id"],
                    expected_status="running",
                    status="cancelled" if job["cancel_requested"] else "interrupted",
                    finished=time.time(),
                    summary="Run interrupted. Completed results are saved.",
                )
                if changed:
                    self.store.event(
                        job["id"],
                        "interrupted",
                        {"message": "Run stopped unexpectedly before finishing."},
                    )
            elif alive and (
                job["cancel_requested"]
                or (job["deadline"] is not None and time.time() > job["deadline"] + 5)
            ):
                if job["pid"] not in self.stopping:
                    with contextlib.suppress(ProcessLookupError):
                        os.killpg(job["pid"], signal.SIGTERM)
                    self.stopping[job["pid"]] = time.time()
                elif time.time() - self.stopping[job["pid"]] > 15:
                    with contextlib.suppress(ProcessLookupError):
                        os.killpg(job["pid"], signal.SIGKILL)
        ProjectDeletion(self.store).tick()
        GuestLifecycle(self.store, lambda: self.settings).tick()
        if not self.store.capacity_available():
            return
        job = self.store.claim(max_active=self.settings.get("max_active_jobs", 2))
        if not job:
            return
        directory = self.store.root / "jobs" / job["id"]
        directory.mkdir(parents=True, mode=0o700)
        try:
            with (directory / "worker.log").open("a") as log:
                child = subprocess.Popen(
                    [
                        sys.executable,
                        "-m",
                        "conjecture_solver.public.worker",
                        "--root",
                        str(self.store.root),
                        "--job",
                        job["id"],
                    ],
                    stdout=log,
                    stderr=log,
                    stdin=subprocess.DEVNULL,
                    start_new_session=True,
                    env=dict(
                        os.environ,
                        OMP_NUM_THREADS="1",
                        OPENBLAS_NUM_THREADS="1",
                        MKL_NUM_THREADS="1",
                        MPLCONFIGDIR=str(directory / ".mpl"),
                    ),
                )
            self.children[child.pid] = child
            identity = read_process_identity(child.pid)
            self.store.update(
                job["id"],
                pid=child.pid,
                process_identity=identity.model_dump_json() if identity else None,
            )
        except Exception:
            self.store.update(
                job["id"],
                status="failed",
                finished=time.time(),
                summary="Unable to start this run",
            )
