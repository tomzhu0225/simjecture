"""SQLite connection management, visitor sessions, and quota calculation."""

from __future__ import annotations

import hashlib
import json
import secrets
import shutil
import sqlite3
import threading
import time
from collections import OrderedDict
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import Any

from .store_schema import LimitReached, initialize_schema

_THREAD_LOCAL = threading.local()
_MAX_THREAD_CONNS = 8
_CONNECTION_PRAGMAS = (
    "PRAGMA foreign_keys=ON",
    "PRAGMA synchronous=NORMAL",
    "PRAGMA busy_timeout=5000",
    "PRAGMA cache_size=-32000",
    "PRAGMA temp_store=MEMORY",
    "PRAGMA mmap_size=268435456",
)


class _PooledConnection:
    __slots__ = ("conn", "ino", "depth", "write_depth")

    def __init__(self, conn: sqlite3.Connection, ino: tuple[int, int] | None) -> None:
        self.conn = conn
        self.ino = ino
        self.depth = 0
        self.write_depth = 0


def _path_identity(path: Path) -> tuple[int, int] | None:
    try:
        st = path.stat()
    except FileNotFoundError:
        return None
    return (st.st_dev, st.st_ino)


def _thread_pool() -> OrderedDict[str, _PooledConnection]:
    pool: OrderedDict[str, _PooledConnection] | None = getattr(_THREAD_LOCAL, "pool", None)
    if pool is None:
        pool = OrderedDict()
        _THREAD_LOCAL.pool = pool
    return pool


def _close_quietly(conn: sqlite3.Connection) -> None:
    with suppress(sqlite3.Error):
        conn.close()


def close_thread_connections() -> None:
    """Close and clear all thread-local pooled SQLite connections on the current thread."""
    pool = _thread_pool()
    for entry in list(pool.values()):
        _close_quietly(entry.conn)
    pool.clear()


def hydrate_job_rows(db: sqlite3.Connection, rows: list[sqlite3.Row]) -> list[dict[str, Any]]:
    """Convert joined job+usage rows into standard job dicts with batched queue positions."""
    if not rows:
        return []
    queue_positions: dict[str, int] | None = None
    if any(row["status"] == "queued" for row in rows):
        queued = db.execute(
            "SELECT id FROM jobs WHERE status='queued' ORDER BY created,id"
        ).fetchall()
        queue_positions = {r[0]: idx for idx, r in enumerate(queued, 1)}
    jobs: list[dict[str, Any]] = []
    for row in rows:
        job = dict(row)
        usage = {
            "requests": job.pop("_usage_requests"),
            "input_tokens": job.pop("_usage_input_tokens"),
            "output_tokens": job.pop("_usage_output_tokens"),
        }
        if job["status"] == "queued" and queue_positions is not None:
            pos = queue_positions.get(job["id"])
            if pos is not None:
                job["queue_position"] = pos
        job["usage"] = usage
        job["study_brief"] = json.loads(job["study_brief"]) if job["study_brief"] else None
        job["reference_context"] = (
            json.loads(job["reference_context"]) if job["reference_context"] else None
        )
        jobs.append(job)
    return jobs


JOB_USAGE_SELECT = (
    "SELECT j.*, "
    "COUNT(r.id) AS _usage_requests, "
    "COALESCE(SUM(r.input_tokens), 0) AS _usage_input_tokens, "
    "COALESCE(SUM(r.output_tokens), 0) AS _usage_output_tokens "
    "FROM jobs j LEFT JOIN requests r ON r.job = j.id "
)


class StoreBase:
    root: Path
    path: Path

    def capacity_available(self) -> bool:
        path = self.root / "settings.json"
        settings = json.loads(path.read_text()) if path.exists() else {}
        return shutil.disk_usage(self.root).free >= settings.get("minimum_free_bytes", 1024**3)

    def __init__(self, root: Path, *, initialize: bool = True) -> None:
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.path = self.root / "public.sqlite3"
        self._capacity_lock = threading.Lock()
        self._capacity_cache: tuple[tuple[int, int, int] | None, int] = (None, 1024**3)
        if initialize:
            with self.connect() as db:
                initialize_schema(db)
            if self.path.exists() and (self.path.stat().st_mode & 0o777) != 0o600:
                self.path.chmod(0o600)

    def _acquire_connection(self) -> _PooledConnection:
        pool = _thread_pool()
        path_key = str(self.path)
        entry = pool.get(path_key)
        if entry is not None:
            if entry.depth > 0:
                return entry
            try:
                _ = entry.conn.in_transaction
                alive = True
            except sqlite3.ProgrammingError:
                alive = False
            current_ino = _path_identity(self.path)
            if alive and current_ino is not None and entry.ino == current_ino:
                pool.move_to_end(path_key)
                return entry
            pool.pop(path_key, None)
            _close_quietly(entry.conn)
        if len(pool) >= _MAX_THREAD_CONNS:
            for stale_key, stale_entry in list(pool.items()):
                if stale_entry.depth == 0:
                    pool.pop(stale_key, None)
                    _close_quietly(stale_entry.conn)
                    break
        conn = sqlite3.connect(self.path, timeout=30, isolation_level=None)
        try:
            conn.row_factory = sqlite3.Row
            for pragma in _CONNECTION_PRAGMAS:
                conn.execute(pragma)
        except BaseException:
            _close_quietly(conn)
            raise
        entry = _PooledConnection(conn, _path_identity(self.path))
        pool[path_key] = entry
        return entry

    def close(self) -> None:
        """Close the current thread's pooled SQLite connection for this store."""
        pool = _thread_pool()
        entry = pool.pop(str(self.path), None)
        if entry is not None:
            _close_quietly(entry.conn)

    @staticmethod
    def close_thread_connections() -> None:
        """Close all pooled SQLite connections on the current thread."""
        close_thread_connections()

    @contextmanager
    def connect(self, *, write: bool = False) -> Iterator[sqlite3.Connection]:
        entry = self._acquire_connection()
        db = entry.conn
        entry.depth += 1
        started_txn = False
        savepoint_name: str | None = None
        if write:
            entry.write_depth += 1
        try:
            if write:
                if db.in_transaction:
                    savepoint_name = f"_sp_{entry.depth}"
                    db.execute(f"SAVEPOINT {savepoint_name}")
                else:
                    db.execute("BEGIN IMMEDIATE")
                    started_txn = True
            yield db
            if savepoint_name is not None:
                db.execute(f"RELEASE SAVEPOINT {savepoint_name}")
            elif started_txn and db.in_transaction:
                db.commit()
        except BaseException:
            if savepoint_name is not None:
                try:
                    db.execute(f"ROLLBACK TO SAVEPOINT {savepoint_name}")
                    db.execute(f"RELEASE SAVEPOINT {savepoint_name}")
                except sqlite3.Error:
                    if db.in_transaction:
                        db.rollback()
            elif started_txn and db.in_transaction:
                db.rollback()
            raise
        finally:
            if write:
                entry.write_depth -= 1
            entry.depth -= 1
            if entry.depth == 0:
                try:
                    if db.in_transaction:
                        db.rollback()
                except sqlite3.Error:
                    self.close()

    @staticmethod
    def digest(token: str) -> str:
        return hashlib.sha256(token.encode()).hexdigest()

    def visitor(self, token: str | None) -> dict[str, Any] | None:
        if not token or len(token) > 128:
            return None
        with self.connect() as db:
            row = db.execute(
                "SELECT * FROM visitors WHERE token_hash=? AND created>? "
                "AND expired=0 AND retiring=0",
                (self.digest(token), time.time() - 30 * 86400),
            ).fetchone()
        return dict(row) if row else None

    def create_visitor(self, ip: str, *, max_per_day: int = 10) -> tuple[str, dict[str, Any]]:
        token, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        ip_hash = self.digest(ip)
        identifier = secrets.token_hex(16)
        with self.connect(write=True) as db:
            count = db.execute(
                "SELECT COUNT(*) FROM visitors "
                "WHERE ip_hash=? AND account_id IS NULL AND created>?",
                (ip_hash, time.time() - 86400),
            ).fetchone()[0]
            if count >= max_per_day:
                raise LimitReached("Daily visitor limit reached for this connection")
            db.execute(
                "INSERT INTO visitors(id,token_hash,csrf,created,ip_hash,last_seen) "
                "VALUES(?,?,?,?,?,?)",
                (identifier, self.digest(token), csrf, time.time(), ip_hash, time.time()),
            )
        row = self.visitor(token)
        if row is None:
            raise RuntimeError("Failed to load created visitor")
        return token, row

    def revoke_visitor(self, visitor_id: str) -> None:
        with self.connect(write=True) as db:
            db.execute(
                "UPDATE visitors SET token_hash=?,csrf='',expired=1 WHERE id=?",
                (self.digest(secrets.token_urlsafe(32)), visitor_id),
            )
            db.execute("DELETE FROM oauth_states WHERE visitor=?", (visitor_id,))
            db.execute("DELETE FROM visitor_leases WHERE visitor=?", (visitor_id,))

    @staticmethod
    def owner_clause(column: str = "owner") -> str:
        return (
            f"{column} IN (SELECT id FROM visitors WHERE id=? OR account_id="
            "(SELECT account_id FROM visitors WHERE id=?))"
        )

    def quota(self, owner: str, limits: dict[str, int | None]) -> dict[str, Any]:
        with self.connect() as db:
            visitor = db.execute("SELECT * FROM visitors WHERE id=?", (owner,)).fetchone()
            if not visitor:
                raise PermissionError("Session expired")
            key = (
                "account:" + visitor["account_id"]
                if visitor["account_id"]
                else "guest:" + visitor["ip_hash"]
            )
            rows = db.execute(
                "SELECT mode,status,started FROM jobs WHERE quota_key=? AND "
                "(started>? OR status='queued')",
                (key, time.time() - 86400),
            ).fetchall()
        result: dict[str, Any] = {
            "key": key,
            "tier": "member" if visitor["account_id"] else "guest",
        }
        for kind in ("interactive", "research"):
            matched = [r for r in rows if (r["mode"] == "research") == (kind == "research")]
            used = sum(r["started"] is not None for r in matched)
            reserved = sum(r["status"] == "queued" for r in matched)
            limit_val = limits[kind]
            result[kind] = {
                "limit": limit_val,
                "used": used,
                "reserved": reserved,
                "remaining": max(0, limit_val - used - reserved) if limit_val is not None else None,
            }
        return result
