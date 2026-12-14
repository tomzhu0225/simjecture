"""Background job dispatcher supervising hosted worker subprocesses."""

from __future__ import annotations

import contextlib
import json
import os
import selectors
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from typing import Any

from ..mvp_launch import read_process_identity
from .deletion import ProjectDeletion
from .lifecycle import GuestLifecycle

_REAL_POPEN = subprocess.Popen


class _StandbyWorker:
    """Tracks a pre-imported one-shot worker subprocess waiting for a job id."""

    def __init__(self, proc: subprocess.Popen[Any]) -> None:
        self.proc = proc
        self.ready = threading.Event()
        self.failed = threading.Event()
        self.reader: threading.Thread | None = None


def _close_stream(stream: Any) -> None:
    if stream is not None:
        with contextlib.suppress(Exception):
            stream.close()


def _write_job_handoff(stdin: Any, job_id: str) -> None:
    payload = json.dumps({"job_id": job_id}) + "\n"
    try:
        stdin.write(payload.encode("utf-8"))
    except TypeError:
        stdin.write(payload)
    stdin.flush()
    stdin.close()


def _terminate_process(proc: Any, *, force: bool = False) -> None:
    if proc.poll() is not None:
        return
    pid = getattr(proc, "pid", None)
    sig = signal.SIGKILL if force else signal.SIGTERM
    signalled = False
    if isinstance(proc, _REAL_POPEN) and isinstance(pid, int) and pid > 0 and pid != os.getpid():
        with contextlib.suppress(ProcessLookupError, PermissionError, OSError):
            if os.getpgid(pid) == pid:
                os.killpg(pid, sig)
                signalled = True
    if not signalled:
        with contextlib.suppress(ProcessLookupError, OSError):
            if force:
                proc.kill()
            else:
                proc.terminate()
    with contextlib.suppress(Exception):
        proc.wait(timeout=1.0)


def _drain_and_watch_standby(entry: _StandbyWorker, on_failure: Callable[[], None]) -> None:
    """Wait for the JSON ready marker on stdout, then drain pipes to EOF."""
    proc = entry.proc
    stdout = getattr(proc, "stdout", None)
    stderr = getattr(proc, "stderr", None)
    try:
        if stdout is None:
            entry.failed.set()
            on_failure()
            return
        while True:
            raw_line = stdout.readline()
            if not raw_line:
                if not entry.ready.is_set():
                    entry.failed.set()
                    on_failure()
                return
            text = (
                raw_line.decode("utf-8", errors="replace")
                if isinstance(raw_line, bytes)
                else str(raw_line)
            )
            stripped = text.strip()
            if not stripped:
                continue
            try:
                parsed = json.loads(stripped)
            except json.JSONDecodeError:
                continue
            if isinstance(parsed, dict) and parsed.get("ready") is True:
                entry.ready.set()
                break
        _drain_pipes_until_eof(stdout, stderr)
    except Exception:
        if not entry.ready.is_set():
            entry.failed.set()
            on_failure()
    finally:
        _close_stream(stdout)
        _close_stream(stderr)


def _drain_pipes_until_eof(stdout: Any, stderr: Any) -> None:
    streams = [s for s in (stdout, stderr) if s is not None]
    if not streams:
        return
    fds: dict[int, Any] = {}
    for stream in streams:
        try:
            fd = stream.fileno()
        except Exception:
            fds = {}
            break
        if isinstance(fd, int) and fd >= 0:
            fds[fd] = stream
    if not fds:
        for stream in streams:
            with contextlib.suppress(Exception):
                while stream.read(4096):
                    pass
        return
    with selectors.DefaultSelector() as selector:
        for fd in fds:
            with contextlib.suppress(Exception):
                selector.register(fd, selectors.EVENT_READ)
        while selector.get_map():
            for key, _ in selector.select(timeout=0.5):
                try:
                    chunk = os.read(key.fd, 4096)
                except OSError:
                    chunk = b""
                if not chunk:
                    with contextlib.suppress(Exception):
                        selector.unregister(key.fd)


class Dispatcher:
    def __init__(
        self,
        store: Any,
        settings: dict[str, Any] | Callable[[], dict[str, Any]] | None = None,
        *,
        standby_enabled: bool | None = None,
    ) -> None:
        self.store = store
        self.root = store.root
        self._settings_loader: Callable[[], dict[str, Any]] | None = (
            settings if callable(settings) else None
        )
        self._base_settings: dict[str, Any] = (
            {} if (settings is None or callable(settings)) else dict(settings)
        )
        self._settings_cache_key: tuple[int, int, int] | None = None
        self._settings_cache_data: dict[str, Any] = {}
        self.settings: dict[str, Any] = dict(self._base_settings)
        self.children: dict[int, subprocess.Popen[Any]] = {}
        self.stopping: dict[int, float] = {}
        self._standby_enabled = standby_enabled
        self._standby_lock = threading.Lock()
        self._standby: list[_StandbyWorker] = []
        self._standby_backoff_until = 0.0
        self._closed = False
        if self._settings_loader is not None:
            self.settings = dict(self._settings_loader())

    def current_settings(self) -> dict[str, Any]:
        if self._settings_loader is not None:
            loaded = dict(self._settings_loader())
            self.settings = loaded
            return loaded
        path = self.store.root / "settings.json"
        try:
            st = path.stat()
        except OSError:
            self._settings_cache_key = None
            self._settings_cache_data = {}
            return dict(self.settings)
        key = (st.st_ino, st.st_mtime_ns, st.st_size)
        if key != self._settings_cache_key:
            self._settings_cache_data = json.loads(path.read_text())
            self._settings_cache_key = key
            self.settings = dict(self._base_settings) | self._settings_cache_data
        return dict(self.settings)

    def _is_spawn_overridden(self) -> bool:
        return "spawn" in self.__dict__ or type(self).spawn is not Dispatcher.spawn

    def _standby_target(self, cfg: dict[str, Any]) -> int:
        if self._closed or self._is_spawn_overridden() or self._standby_enabled is False:
            return 0
        explicit = "standby_workers" in cfg
        if subprocess.Popen is not _REAL_POPEN and not explicit:
            return 0
        default = 1 if self._standby_enabled is True else 0
        return max(0, int(cfg.get("standby_workers", default)))

    def _on_standby_failure(self) -> None:
        if subprocess.Popen is _REAL_POPEN:
            with self._standby_lock:
                self._standby_backoff_until = time.monotonic() + 2.0

    def _spawn_standby(self) -> _StandbyWorker | None:
        env = dict(
            os.environ,
            OMP_NUM_THREADS="1",
            OPENBLAS_NUM_THREADS="1",
            MKL_NUM_THREADS="1",
            MPLCONFIGDIR=str(self.store.root / ".mpl-standby"),
        )
        try:
            proc = subprocess.Popen(
                [
                    sys.executable,
                    "-m",
                    "conjecture_solver.public.worker",
                    "--standby",
                    "--root",
                    str(self.store.root),
                ],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                start_new_session=True,
                env=env,
            )
        except Exception:
            self._on_standby_failure()
            return None
        entry = _StandbyWorker(proc)
        reader = threading.Thread(
            target=_drain_and_watch_standby,
            args=(entry, self._on_standby_failure),
            daemon=True,
        )
        entry.reader = reader
        reader.start()
        return entry

    def _shutdown_standby_entries(self, entries: list[_StandbyWorker]) -> None:
        for entry in entries:
            _close_stream(getattr(entry.proc, "stdin", None))
        deadline = time.monotonic() + 1.0
        for entry in entries:
            remaining = max(0.0, deadline - time.monotonic())
            if entry.proc.poll() is None and remaining > 0:
                with contextlib.suppress(Exception):
                    entry.proc.wait(timeout=remaining)
            if entry.proc.poll() is None:
                _terminate_process(entry.proc, force=False)
            if entry.proc.poll() is None:
                _terminate_process(entry.proc, force=True)
            _close_stream(getattr(entry.proc, "stdout", None))
            _close_stream(getattr(entry.proc, "stderr", None))

    def _ensure_standby(self, cfg: dict[str, Any]) -> None:
        to_close: list[_StandbyWorker] = []
        to_spawn = 0
        with self._standby_lock:
            alive: list[_StandbyWorker] = []
            for entry in self._standby:
                if entry.failed.is_set() or entry.proc.poll() is not None:
                    to_close.append(entry)
                else:
                    alive.append(entry)
            self._standby = alive
            target = self._standby_target(cfg)
            if len(self._standby) > target:
                to_close.extend(self._standby[target:])
                self._standby = self._standby[:target]
            elif (
                len(self._standby) < target
                and not self._closed
                and time.monotonic() >= self._standby_backoff_until
            ):
                to_spawn = target - len(self._standby)
        if to_close:
            self._shutdown_standby_entries(to_close)
        for _ in range(to_spawn):
            entry = self._spawn_standby()
            if entry is None:
                break
            close_immediately = False
            with self._standby_lock:
                if self._closed or len(self._standby) >= self._standby_target(cfg):
                    close_immediately = True
                else:
                    self._standby.append(entry)
            if close_immediately:
                self._shutdown_standby_entries([entry])

    def _claim_standby(self, job_id: str) -> subprocess.Popen[Any] | None:
        while True:
            selected: _StandbyWorker | None = None
            with self._standby_lock:
                for idx, entry in enumerate(self._standby):
                    if (
                        entry.ready.is_set()
                        and not entry.failed.is_set()
                        and entry.proc.poll() is None
                    ):
                        selected = self._standby.pop(idx)
                        break
            if selected is None:
                return None
            stdin = getattr(selected.proc, "stdin", None)
            if stdin is None:
                self._shutdown_standby_entries([selected])
                continue
            try:
                _write_job_handoff(stdin, job_id)
                return selected.proc
            except Exception:
                self._shutdown_standby_entries([selected])

    def close(self) -> None:
        with self._standby_lock:
            self._closed = True
            pending = list(self._standby)
            self._standby.clear()
        if pending:
            self._shutdown_standby_entries(pending)

    def spawn(self, job: dict[str, Any]) -> subprocess.Popen[Any]:
        directory = self.store.root / "jobs" / job["id"]
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        standby = self._claim_standby(job["id"])
        if standby is not None:
            self._ensure_standby(self.current_settings())
            return standby
        with (directory / "worker.log").open("a") as log:
            return subprocess.Popen(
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

    def _launch_job(self, job: dict[str, Any]) -> None:
        child: subprocess.Popen[Any] | None = None
        try:
            child = self.spawn(job)
            self.children[child.pid] = child
            identity = read_process_identity(child.pid)
            self.store.update(
                job["id"],
                pid=child.pid,
                process_identity=identity.model_dump_json() if identity else None,
            )
        except Exception:
            if child is not None:
                self.children.pop(child.pid, None)
                self.stopping.pop(child.pid, None)
                _terminate_process(child, force=True)
            with contextlib.suppress(Exception):
                self.store.update(
                    job["id"],
                    status="failed",
                    finished=time.time(),
                    summary="Unable to start this run",
                )

    def tick(self) -> None:
        cfg = self.current_settings()
        for pid, child in list(self.children.items()):
            if child.poll() is not None:
                del self.children[pid]
                self.stopping.pop(pid, None)
        with self.store.connect() as db:
            running = [dict(row) for row in db.execute("SELECT * FROM jobs WHERE status='running'")]
        alive_running_pids: set[int] = set()
        for job in running:
            identity = read_process_identity(job["pid"]) if job["pid"] else None
            expected = json.loads(job["process_identity"]) if job["process_identity"] else None
            actual = identity.model_dump(mode="json") if identity else None
            alive = bool(actual and expected and actual["starttime"] == expected["starttime"])
            if alive and job["pid"]:
                alive_running_pids.add(job["pid"])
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
                    if isinstance(job["pid"], int) and job["pid"] > 1 and job["pid"] != os.getpid():
                        with contextlib.suppress(ProcessLookupError, PermissionError, OSError):
                            os.killpg(job["pid"], signal.SIGTERM)
                    self.stopping[job["pid"]] = time.time()
                elif time.time() - self.stopping[job["pid"]] > 15:
                    if isinstance(job["pid"], int) and job["pid"] > 1 and job["pid"] != os.getpid():
                        with contextlib.suppress(ProcessLookupError, PermissionError, OSError):
                            os.killpg(job["pid"], signal.SIGKILL)
        for pid in list(self.stopping):
            if pid not in alive_running_pids:
                del self.stopping[pid]
        ProjectDeletion(self.store).tick()
        GuestLifecycle(self.store, self.current_settings).tick()
        if not self.store.capacity_available():
            return
        self._ensure_standby(cfg)
        max_active = int(cfg.get("max_active_jobs", 2))
        max_active_interactive = int(cfg.get("max_active_interactive", max(2, max_active)))
        max_active_research = int(cfg.get("max_active_research", max_active))
        claimed_ids: set[str] = set()
        while True:
            if claimed_ids and not self.store.capacity_available():
                break
            job = self.store.claim(
                max_active=max_active,
                max_active_interactive=max_active_interactive,
                max_active_research=max_active_research,
            )
            if not job or job["id"] in claimed_ids:
                break
            claimed_ids.add(job["id"])
            self._launch_job(job)
