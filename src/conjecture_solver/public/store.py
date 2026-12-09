"""Durable visitor ownership, admission, and actual provider-request reservations."""

from __future__ import annotations

import json
import secrets
import shutil
import threading
import time
from collections.abc import Iterable
from typing import Any

from .identity import Identities
from .store_db import JOB_USAGE_SELECT, StoreBase, hydrate_job_rows
from .store_schema import (
    SCHEMA_VERSION,
    TERMINAL,
    CapacityUnavailable,
    LimitReached,
    RateLimited,
)

__all__ = [
    "SCHEMA_VERSION",
    "TERMINAL",
    "CapacityUnavailable",
    "LimitReached",
    "RateLimited",
    "Store",
    "StoreBase",
]


class Store(StoreBase, Identities):
    def capacity_available(self) -> bool:
        lock = getattr(self, "_capacity_lock", None)
        if lock is None:
            lock = threading.Lock()
            self._capacity_lock = lock
            self._capacity_cache: tuple[tuple[int, int, int] | None, int] = (None, 1024**3)
        path = self.root / "settings.json"
        try:
            st = path.stat()
            sig: tuple[int, int, int] | None = (st.st_ino, st.st_mtime_ns, st.st_size)
        except OSError:
            sig = None
        with lock:
            cached_sig, cached_min = self._capacity_cache
            if sig is None:
                self._capacity_cache = (None, 1024**3)
                minimum = 1024**3
            elif cached_sig == sig:
                minimum = cached_min
            else:
                minimum = -1
        if sig is not None and minimum < 0:
            settings = json.loads(path.read_text())
            minimum = int(settings.get("minimum_free_bytes", 1024**3))
            with lock:
                self._capacity_cache = (sig, minimum)
        return shutil.disk_usage(self.root).free >= minimum

    def enqueue(
        self,
        owner,
        mode,
        hypothesis,
        *,
        wall_seconds=600,
        daily_jobs=2,
        max_queue=20,
        limits=None,
        project=None,
        action=None,
        privileged=False,
        study_brief=None,
        reference_context=None,
        agent_model=None,
        reasoning_effort=None,
    ):
        if not self.capacity_available():
            raise CapacityUnavailable("Hosted storage is temporarily full")
        identifier = secrets.token_hex(16)
        with self.connect(write=True) as db:
            visitor = db.execute("SELECT * FROM visitors WHERE id=?", (owner,)).fetchone()
            if not visitor:
                raise ValueError("Unknown visitor")
            if (
                project
                and not db.execute(
                    "SELECT id FROM projects WHERE id=? AND deleting=0 AND " + self.owner_clause(),
                    (project, owner, owner),
                ).fetchone()
            ):
                raise ValueError("Conversation is unavailable or being deleted")
            active = db.execute(
                "SELECT COUNT(*) FROM jobs WHERE "
                + self.owner_clause()
                + " AND status IN ('queued','running')",
                (owner, owner),
            ).fetchone()[0]
            daily = db.execute(
                "SELECT COUNT(*) FROM jobs j JOIN visitors v ON j.owner=v.id "
                "WHERE v.ip_hash=? AND j.created>?",
                (visitor["ip_hash"], time.time() - 86400),
            ).fetchone()[0]
            key = (
                "account:" + visitor["account_id"]
                if visitor["account_id"]
                else "guest:" + visitor["ip_hash"]
            )
            if limits is not None:
                kind = "research" if mode == "research" else "interactive"
                daily = db.execute(
                    "SELECT COUNT(*) FROM jobs WHERE quota_key=? AND "
                    "(mode='research')=? AND (started>? OR status='queued')",
                    (key, int(kind == "research"), time.time() - 86400),
                ).fetchone()[0]
                daily_jobs = limits[kind]
            if (
                project
                and not db.execute(
                    "SELECT id FROM projects WHERE id=? AND " + self.owner_clause(),
                    (project, owner, owner),
                ).fetchone()
            ):
                raise ValueError("Unknown project")
            queued = db.execute("SELECT COUNT(*) FROM jobs WHERE status='queued'").fetchone()[0]
            if active:
                raise LimitReached("Finish or cancel your current investigation first")
            if daily_jobs is not None and daily >= daily_jobs:
                raise LimitReached("Daily investigation limit reached")
            if queued >= max_queue:
                raise LimitReached("The queue is full; please try again later")
            db.execute(
                "INSERT INTO jobs(id,owner,mode,hypothesis,status,created,wall_seconds"
                ",project,quota_key,action,privileged,study_brief,reference_context"
                ",agent_model,reasoning_effort) "
                "VALUES(?,?,?,?,'queued',?,?,?,?,?,?,?,?,?,?)",
                (
                    identifier,
                    owner,
                    mode,
                    hypothesis,
                    time.time(),
                    wall_seconds,
                    project,
                    key,
                    action,
                    int(privileged),
                    json.dumps(study_brief, allow_nan=False) if study_brief else None,
                    json.dumps(reference_context, allow_nan=False) if reference_context else None,
                    agent_model,
                    reasoning_effort,
                ),
            )
            if project and mode == "interactive":
                db.execute(
                    "INSERT INTO messages(project,job,role,content,created) VALUES(?,?,'user',?,?)",
                    (project, identifier, hypothesis, time.time()),
                )
        self.event(identifier, "queued", {"message": "Waiting for an experiment slot"})
        return self.job(identifier, owner=owner)

    def job(self, identifier, *, owner=None):
        with self.connect() as db:
            row = db.execute(
                JOB_USAGE_SELECT
                + "WHERE j.id=?"
                + (" AND j.deleted=0 AND " + self.owner_clause("j.owner") if owner else "")
                + " GROUP BY j.id",
                (identifier, owner, owner) if owner else (identifier,),
            ).fetchone()
            if not row:
                return None
            return hydrate_job_rows(db, [row])[0]

    def jobs(self, owner):
        with self.connect() as db:
            rows = db.execute(
                "WITH selected_jobs AS ("
                "SELECT * FROM jobs WHERE "
                + self.owner_clause()
                + " AND deleted=0 ORDER BY created DESC LIMIT 100"
                ") "
                "SELECT j.*, "
                "COUNT(r.id) AS _usage_requests, "
                "COALESCE(SUM(r.input_tokens), 0) AS _usage_input_tokens, "
                "COALESCE(SUM(r.output_tokens), 0) AS _usage_output_tokens "
                "FROM selected_jobs j LEFT JOIN requests r ON r.job = j.id "
                "GROUP BY j.id ORDER BY j.created DESC",
                (owner, owner),
            ).fetchall()
            return hydrate_job_rows(db, rows)

    def jobs_by_ids(self, identifiers: Iterable[str]) -> list[dict[str, Any]]:
        unique_ids = list(dict.fromkeys(jid for jid in identifiers if jid))
        if not unique_ids:
            return []
        rows: list[Any] = []
        with self.connect() as db:
            for start in range(0, len(unique_ids), 500):
                batch = unique_ids[start : start + 500]
                placeholders = ",".join("?" for _ in batch)
                rows.extend(
                    db.execute(
                        JOB_USAGE_SELECT + f"WHERE j.id IN ({placeholders}) GROUP BY j.id",
                        batch,
                    ).fetchall()
                )
            by_id = {job["id"]: job for job in hydrate_job_rows(db, rows)}
        return [by_id[jid] for jid in unique_ids if jid in by_id]

    def claim(
        self,
        max_active: int = 2,
        *,
        max_active_interactive: int | None = None,
        max_active_research: int | None = None,
    ):
        if max_active_interactive is None and max_active_research is None:
            with self.connect() as db:
                if not db.execute("SELECT 1 FROM jobs WHERE status='queued' LIMIT 1").fetchone():
                    return None
                if (
                    db.execute("SELECT COUNT(*) FROM jobs WHERE status='running'").fetchone()[0]
                    >= max_active
                ):
                    return None
            now = time.time()
            with self.connect(write=True) as db:
                if (
                    db.execute("SELECT COUNT(*) FROM jobs WHERE status='running'").fetchone()[0]
                    >= max_active
                ):
                    return None
                row = db.execute(
                    "SELECT * FROM jobs WHERE status='queued' ORDER BY created,id LIMIT 1"
                ).fetchone()
                if not row:
                    return None
                db.execute(
                    "UPDATE jobs SET status='running',started=?,deadline=? WHERE id=?",
                    (now, now + row["wall_seconds"] if row["wall_seconds"] else None, row["id"]),
                )
            self.event(row["id"], "started", {"message": "Run started"})
            return self.job(row["id"])

        interactive_cap = (
            max(2, max_active) if max_active_interactive is None else max_active_interactive
        )
        research_cap = max_active if max_active_research is None else max_active_research

        def _eligible_clause(db: Any) -> str | None:
            counts = db.execute(
                "SELECT "
                "COALESCE(SUM(CASE WHEN mode='research' THEN 1 ELSE 0 END), 0), "
                "COALESCE(SUM(CASE WHEN mode!='research' THEN 1 ELSE 0 END), 0) "
                "FROM jobs WHERE status='running'"
            ).fetchone()
            can_research = counts[0] < research_cap
            can_interactive = counts[1] < interactive_cap
            if can_interactive and can_research:
                return "ORDER BY CASE WHEN mode='research' THEN 1 ELSE 0 END, created, id"
            if can_interactive:
                return "AND mode!='research' ORDER BY created, id"
            if can_research:
                return "AND mode='research' ORDER BY created, id"
            return None

        with self.connect() as db:
            clause = _eligible_clause(db)
            if clause is None:
                return None
            probe_filter = clause.split("ORDER BY", 1)[0]
            if not db.execute(
                f"SELECT 1 FROM jobs WHERE status='queued' {probe_filter} LIMIT 1"
            ).fetchone():
                return None
        now = time.time()
        with self.connect(write=True) as db:
            clause = _eligible_clause(db)
            if clause is None:
                return None
            row = db.execute(
                f"SELECT * FROM jobs WHERE status='queued' {clause} LIMIT 1"
            ).fetchone()
            if not row:
                return None
            db.execute(
                "UPDATE jobs SET status='running',started=?,deadline=? WHERE id=?",
                (now, now + row["wall_seconds"] if row["wall_seconds"] else None, row["id"]),
            )
        self.event(row["id"], "started", {"message": "Run started"})
        return self.job(row["id"])

    def update(self, identifier, *, expected_status=None, **fields):
        allowed = {"pid", "process_identity", "status", "finished", "summary", "cancel_requested"}
        if not fields or set(fields) - allowed:
            raise ValueError("Invalid job update")
        with self.connect(write=True) as db:
            result = db.execute(
                "UPDATE jobs SET "
                + ",".join(k + "=?" for k in fields)
                + " WHERE id=?"
                + (" AND status=?" if expected_status else ""),
                (*fields.values(), identifier, expected_status)
                if expected_status
                else (*fields.values(), identifier),
            )
            return result.rowcount > 0

    def cancel(self, identifier, owner):
        with self.connect(write=True) as db:
            row = db.execute(
                "SELECT status FROM jobs WHERE id=? AND " + self.owner_clause(),
                (identifier, owner, owner),
            ).fetchone()
            if not row:
                return None
            if row[0] not in TERMINAL:
                db.execute(
                    "UPDATE jobs SET cancel_requested=1,status=CASE WHEN status='queued' "
                    "THEN 'cancelled' ELSE status END,finished=CASE WHEN status='queued' "
                    "THEN ? ELSE finished END WHERE id=?",
                    (time.time(), identifier),
                )
        self.event(identifier, "cancel_requested", {"message": "Cancellation requested"})
        return self.job(identifier, owner=owner)

    def event(self, identifier, kind, body):
        with self.connect(write=True) as db:
            db.execute(
                "INSERT INTO events(job,created,kind,body) VALUES(?,?,?,?)",
                (identifier, time.time(), kind, json.dumps(body, allow_nan=False)),
            )

    def events(self, identifier, *, after=0):
        with self.connect() as db:
            rows = db.execute(
                "SELECT * FROM events WHERE job=? AND id>? ORDER BY id LIMIT 200",
                (identifier, after),
            ).fetchall()
        return [
            {**json.loads(r["body"]), "id": r["id"], "created": r["created"], "kind": r["kind"]}
            for r in rows
        ]

    def events_for_jobs(
        self, job_ids: Iterable[str], kind: str | None = None
    ) -> dict[str, list[dict[str, Any]]]:
        unique_ids = list(dict.fromkeys(jid for jid in job_ids if jid))
        result: dict[str, list[dict[str, Any]]] = {jid: [] for jid in unique_ids}
        if not unique_ids:
            return result
        with self.connect() as db:
            for start in range(0, len(unique_ids), 500):
                batch = unique_ids[start : start + 500]
                placeholders = ",".join("?" for _ in batch)
                sql = f"SELECT id,job,created,kind,body FROM events WHERE job IN ({placeholders})"
                params: list[Any] = list(batch)
                if kind is not None:
                    sql += " AND kind=?"
                    params.append(kind)
                sql += " ORDER BY job,id"
                for r in db.execute(sql, params):
                    result[r["job"]].append(
                        {
                            **json.loads(r["body"]),
                            "id": r["id"],
                            "created": r["created"],
                            "kind": r["kind"],
                        }
                    )
        return result

    def reserve_request(
        self,
        identifier,
        role,
        *,
        daily=50,
        rpm=20,
        per_job=64,
        token_limit=2_000_000,
        context_bytes=0,
    ):
        now = time.time()
        day = int(now // 86400) * 86400
        request = secrets.token_hex(16)
        with self.connect(write=True) as db:
            job = db.execute("SELECT * FROM jobs WHERE id=?", (identifier,)).fetchone()
            if not job or job["cancel_requested"] or job["status"] != "running":
                raise LimitReached("Investigation stopped")
            if job["deadline"] is not None and now >= job["deadline"]:
                raise LimitReached("Time limit reached")
            used = db.execute(
                "SELECT COUNT(*), COALESCE(SUM(input_tokens+output_tokens),0) "
                "FROM requests WHERE job=? AND status!='failed'",
                (identifier,),
            ).fetchone()
            if not job["privileged"] and (used[0] >= per_job or used[1] >= token_limit):
                raise LimitReached("Model budget reached for this run")
            if (
                db.execute("SELECT COUNT(*) FROM requests WHERE created>=?", (day,)).fetchone()[0]
                >= daily
                and not job["privileged"]
            ):
                raise LimitReached("Shared daily model limit reached")
            if (
                db.execute("SELECT COUNT(*) FROM requests WHERE created>?", (now - 60,)).fetchone()[
                    0
                ]
                >= rpm
            ):
                oldest = db.execute(
                    "SELECT MIN(created) FROM requests WHERE created>?", (now - 60,)
                ).fetchone()[0]
                raise RateLimited(max(0.1, oldest + 60.1 - now))
            db.execute(
                "INSERT INTO requests(id,job,role,created,status,context_bytes) "
                "VALUES(?,?,?,?,'started',?)",
                (request, identifier, role, now, context_bytes),
            )
        return request

    def finish_request(
        self,
        request,
        *,
        status,
        input_tokens=0,
        output_tokens=0,
        model=None,
        provider_request_id=None,
        http_status=None,
        finish_reason=None,
        cached_input_tokens=0,
        reasoning_tokens=0,
    ):
        with self.connect(write=True) as db:
            db.execute(
                "UPDATE requests SET finished=?,status=?,input_tokens=?,output_tokens=?,"
                "model=?,provider_request_id=?,http_status=?,finish_reason=?,"
                "cached_input_tokens=?,reasoning_tokens=? WHERE id=? AND status='started'",
                (
                    time.time(),
                    status,
                    input_tokens,
                    output_tokens,
                    model,
                    provider_request_id,
                    http_status,
                    finish_reason,
                    cached_input_tokens,
                    reasoning_tokens,
                    request,
                ),
            )
