"""Temporary guest leases; signed-in projects and billing counters are retained."""

import secrets
import shutil
import time

from .deletion import quiesce_jobs

_EXPIRED_GUESTS_SQL = (
    "SELECT v.id,v.retiring FROM visitors v WHERE v.account_id IS NULL "
    "AND v.expired=0 AND NOT EXISTS(SELECT 1 FROM oauth_states o "
    "WHERE o.visitor=v.id AND o.expires>?) "
    "AND ((EXISTS(SELECT 1 FROM visitor_leases l WHERE l.visitor=v.id) "
    "AND NOT EXISTS(SELECT 1 FROM visitor_leases l "
    "WHERE l.visitor=v.id AND l.expires>?)) "
    "OR (NOT EXISTS(SELECT 1 FROM visitor_leases l WHERE l.visitor=v.id) "
    "AND v.last_seen<?))"
)


class GuestLifecycle:
    def __init__(self, store, settings):
        self.store, self.settings = store, settings

    def lease(self, visitor, identifier, *, leaving=False):
        if not isinstance(identifier, str) or not 16 <= len(identifier) <= 100:
            raise ValueError("Invalid page lease")
        with self.store.connect() as db:
            row = db.execute(
                "SELECT account_id,retiring,expired FROM visitors WHERE id=?", (visitor,)
            ).fetchone()
        if row and row["account_id"]:
            return {"temporary": False}
        if not row or row["expired"] or row["retiring"]:
            raise ValueError("Guest session ended")
        now = time.time()
        settings = self.settings()
        duration = (
            settings.get("guest_leave_grace_seconds", 30)
            if leaving
            else settings.get("guest_lease_seconds", 180)
        )
        with self.store.connect(write=True) as db:
            row = db.execute(
                "SELECT account_id,retiring,expired FROM visitors WHERE id=?", (visitor,)
            ).fetchone()
            if row and row["account_id"]:
                return {"temporary": False}
            if not row or row["expired"] or row["retiring"]:
                raise ValueError("Guest session ended")
            db.execute(
                "INSERT INTO visitor_leases VALUES(?,?,?) ON CONFLICT(id,visitor) "
                "DO UPDATE SET expires=excluded.expires",
                (identifier, visitor, now + duration),
            )
            db.execute("UPDATE visitors SET last_seen=? WHERE id=?", (now, visitor))
        return {"temporary": True, "expires_in": duration}

    def tick(self):
        settings = self.settings()
        if not settings.get("guest_ephemeral", True):
            return
        lease_seconds = settings.get("guest_lease_seconds", 180)
        now = time.time()
        with self.store.connect() as db:
            candidates = db.execute(_EXPIRED_GUESTS_SQL, (now, now, now - lease_seconds)).fetchall()
        if not candidates:
            return
        now = time.time()
        with self.store.connect(write=True) as db:
            # An in-progress OAuth transition protects the guest investigation.
            rows = db.execute(_EXPIRED_GUESTS_SQL, (now, now, now - lease_seconds)).fetchall()
            for row in rows:
                db.execute(
                    "UPDATE visitors SET retiring=1 WHERE id=? AND account_id IS NULL", (row["id"],)
                )
        for row in rows:
            self.retire(row["id"])

    def retire(self, visitor):
        with self.store.connect() as db:
            account_row = db.execute(
                "SELECT account_id FROM visitors WHERE id=?", (visitor,)
            ).fetchone()
            if not account_row or account_row["account_id"]:
                return
            identifiers = [
                r[0] for r in db.execute("SELECT id FROM jobs WHERE owner=?", (visitor,))
            ]
        jobs = self.store.jobs_by_ids(identifiers)
        if quiesce_jobs(self.store, jobs, "Temporary guest session ended"):
            return
        # Reserve final erasure against a concurrent sign-in before deleting paths.
        with self.store.connect(write=True) as db:
            row = db.execute("SELECT account_id FROM visitors WHERE id=?", (visitor,)).fetchone()
            if not row or row["account_id"]:
                return
            db.execute(
                "UPDATE visitors SET expired=1,token_hash=?,csrf='' WHERE id=?",
                (self.store.digest(secrets.token_urlsafe(32)), visitor),
            )
            projects = [
                r[0] for r in db.execute("SELECT id FROM projects WHERE owner=?", (visitor,))
            ]
            for job in jobs:
                db.execute("DELETE FROM events WHERE job=?", (job["id"],))
                db.execute(
                    "UPDATE jobs SET hypothesis='',summary='',project=NULL,study_brief=NULL,"
                    "reference_context=NULL,"
                    "action=NULL WHERE id=?",
                    (job["id"],),
                )
            db.execute(
                "DELETE FROM messages WHERE project IN (SELECT id FROM projects WHERE owner=?)",
                (visitor,),
            )
            db.execute("DELETE FROM projects WHERE owner=?", (visitor,))
            db.execute("DELETE FROM oauth_states WHERE visitor=?", (visitor,))
            db.execute("DELETE FROM visitor_leases WHERE visitor=?", (visitor,))
        for job in jobs:
            shutil.rmtree(self.store.root / "jobs" / job["id"], ignore_errors=True)
        for project in projects:
            shutil.rmtree(self.store.root / "projects" / project, ignore_errors=True)
