"""SQLite connection management, visitor sessions, and quota calculation."""

from __future__ import annotations

import hashlib
import json
import secrets
import shutil
import sqlite3
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from .store_schema import LimitReached, initialize_schema


class StoreBase:
    root: Path
    path: Path

    def capacity_available(self) -> bool:
        path = self.root / "settings.json"
        settings = json.loads(path.read_text()) if path.exists() else {}
        return shutil.disk_usage(self.root).free >= settings.get("minimum_free_bytes", 1024**3)

    def __init__(self, root: Path) -> None:
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.path = self.root / "public.sqlite3"
        with self.connect() as db:
            initialize_schema(db)
        self.path.chmod(0o600)

    @contextmanager
    def connect(self, *, write: bool = False) -> Iterator[sqlite3.Connection]:
        db = sqlite3.connect(self.path, timeout=30, isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA synchronous=NORMAL")
        try:
            if write:
                db.execute("BEGIN IMMEDIATE")
            yield db
            if write:
                db.commit()
        except BaseException:
            if write:
                db.rollback()
            raise
        finally:
            db.close()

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
                "SELECT COUNT(*) FROM visitors WHERE ip_hash=? AND created>?",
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
