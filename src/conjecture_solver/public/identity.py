"""Visitor-owned projects and verified identities; no provider tokens are retained."""

from __future__ import annotations

import json
import secrets
import time
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ..research_protocols import StoreHostProtocol

    class _IdentitiesBase(StoreHostProtocol):
        pass
else:

    class _IdentitiesBase:
        pass


class Identities(_IdentitiesBase):
    def account(self, owner):
        with self.connect() as db:
            row = db.execute(
                "SELECT a.id,a.github_id,a.login,a.name FROM accounts a JOIN visitors v "
                "ON a.id=v.account_id WHERE v.id=?",
                (owner,),
            ).fetchone()
        return dict(row) if row else None

    def authorize_identity(self, owner, github_id, login, name):
        token, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        with self.connect(write=True) as db:
            visitor = db.execute("SELECT * FROM visitors WHERE id=?", (owner,)).fetchone()
            if not visitor or visitor["account_id"] or visitor["retiring"] or visitor["expired"]:
                raise ValueError("Sign out before connecting another account")
            account = db.execute(
                "SELECT id FROM accounts WHERE github_id=?", (str(github_id),)
            ).fetchone()
            identifier = account[0] if account else secrets.token_hex(16)
            db.execute(
                "INSERT INTO accounts(id,github_id,login,name,created) VALUES(?,?,?,?,?) "
                "ON CONFLICT(github_id) DO UPDATE SET login=excluded.login,name=excluded.name",
                (identifier, str(github_id), login, name, time.time()),
            )
            db.execute(
                "UPDATE visitors SET token_hash=?,csrf=?,account_id=?,created=? WHERE id=?",
                (self.digest(token), csrf, identifier, time.time(), owner),
            )
        return token, self.visitor(token)

    def oauth_start(self, owner):
        state, verifier = secrets.token_urlsafe(32), secrets.token_urlsafe(48)
        with self.connect(write=True) as db:
            row = db.execute(
                "SELECT retiring,expired FROM visitors WHERE id=?", (owner,)
            ).fetchone()
            if not row or row["retiring"] or row["expired"]:
                raise ValueError("Guest session ended; reload before signing in")
            db.execute("DELETE FROM oauth_states WHERE expires<?", (time.time(),))
            db.execute(
                "INSERT INTO oauth_states VALUES(?,?,?,?)",
                (self.digest(state), owner, verifier, time.time() + 600),
            )
        return state, verifier

    def oauth_hold(self, owner):
        with self.connect(write=True) as db:
            visitor = db.execute(
                "SELECT retiring,expired FROM visitors WHERE id=?", (owner,)
            ).fetchone()
            if not visitor or visitor["retiring"] or visitor["expired"]:
                return False
            db.execute(
                "INSERT INTO visitor_leases VALUES(?,?,?) ON CONFLICT(id,visitor) "
                "DO UPDATE SET expires=excluded.expires",
                ("oauth-handoff-lease", owner, time.time() + 120),
            )
        return True

    def oauth_consume(self, state):
        now = time.time()
        digest = self.digest(state)
        with self.connect(write=True) as db:
            row = db.execute(
                "SELECT * FROM oauth_states WHERE digest=? AND expires>?",
                (digest, now),
            ).fetchone()
            db.execute("DELETE FROM oauth_states WHERE digest=?", (digest,))
            if not row:
                return None
            visitor = db.execute(
                "SELECT retiring,expired FROM visitors WHERE id=?", (row["visitor"],)
            ).fetchone()
            if not visitor or visitor["retiring"] or visitor["expired"]:
                return None
            # Atomically transfer lifecycle protection from oauth_states to a
            # short handoff lease so GuestLifecycle.tick() cannot retire the
            # guest between token exchange and authorize_identity().
            db.execute(
                "INSERT INTO visitor_leases VALUES(?,?,?) ON CONFLICT(id,visitor) "
                "DO UPDATE SET expires=excluded.expires",
                ("oauth-handoff-lease", row["visitor"], now + 120),
            )
        return dict(row)

    def create_project(self, owner, name, *, workspace="personal", collection=None,
                       knowledge_sources=None):
        from .organization import Organization

        organization = Organization(self, owner, workspace)
        if collection:
            organization.collection(collection)
        identifier = secrets.token_hex(16)
        with self.connect(write=True) as db:
            count = db.execute(
                "SELECT COUNT(*) FROM projects WHERE " + self.owner_clause(), (owner, owner)
            ).fetchone()[0]
            if count >= 100:
                raise ValueError("Conversation limit reached (100 max)")
            db.execute(
                "INSERT INTO projects(id,owner,name,created,workspace,collection,knowledge_sources)"
                " VALUES(?,?,?,?,?,?,?)",
                (identifier, owner, name, time.time(), workspace, collection,
                 json.dumps(knowledge_sources) if knowledge_sources is not None else None),
            )
        return self.project(identifier, owner)

    def projects(self, owner):
        with self.connect() as db:
            ids = [
                r[0]
                for r in db.execute(
                    "SELECT id FROM projects WHERE "
                    + self.owner_clause()
                    + " AND deleting=0 ORDER BY created DESC",
                    (owner, owner),
                )
            ]
        return [p for identifier in ids if (p := self.project(identifier, owner))]

    def project(self, identifier, owner=None):
        with self.connect() as db:
            row = db.execute(
                "SELECT * FROM projects WHERE id=? AND deleting=0"
                + (" AND " + self.owner_clause() if owner else ""),
                (identifier, owner, owner) if owner else (identifier,),
            ).fetchone()
            if not row:
                return None
            result = dict(row)
            result["brief"] = json.loads(row["brief"]) if row["brief"] else None
            result["messages"] = [
                dict(r)
                for r in db.execute(
                    "SELECT id,job,role,content,created FROM messages WHERE project=? ORDER BY id",
                    (identifier,),
                )
            ]
            result["jobs"] = [
                self.job(r[0])
                for r in db.execute(
                    "SELECT id FROM jobs WHERE project=? ORDER BY created", (identifier,)
                )
            ]
        return result

    def save_brief(self, identifier, brief):
        with self.connect(write=True) as db:
            db.execute(
                "UPDATE projects SET brief=?,brief_launched=0 WHERE id=?",
                (json.dumps(brief, allow_nan=False), identifier),
            )

    def finish_project_job(self, job, summary):
        if not job.get("project"):
            return
        with self.connect(write=True) as db:
            if not db.execute(
                "SELECT id FROM projects WHERE id=? AND deleting=0", (job["project"],)
            ).fetchone():
                return
            if not db.execute(
                "SELECT 1 FROM messages WHERE job=? AND role='assistant'", (job["id"],)
            ).fetchone():
                db.execute(
                    "INSERT INTO messages(project,job,role,content,created) "
                    "VALUES(?,?,'assistant',?,?)",
                    (job["project"], job["id"], summary, time.time()),
                )
