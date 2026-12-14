"""Visitor-owned projects and verified identities; no provider tokens are retained."""

from __future__ import annotations

import json
import secrets
import time
from typing import TYPE_CHECKING, Any

from .store_db import JOB_USAGE_SELECT, hydrate_job_rows
from .store_schema import LimitReached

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

    def authorize_identity(self, owner, github_id, login, name, *, ip_hash: str = ""):
        token, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        with self.connect(write=True) as db:
            if owner is not None:
                visitor = db.execute("SELECT * FROM visitors WHERE id=?", (owner,)).fetchone()
                if (
                    not visitor
                    or visitor["account_id"]
                    or visitor["retiring"]
                    or visitor["expired"]
                ):
                    raise ValueError("Sign out before connecting another account")
            account = db.execute(
                "SELECT id FROM accounts WHERE github_id=?", (str(github_id),)
            ).fetchone()
            identifier = account[0] if account else secrets.token_hex(16)
            now = time.time()
            db.execute(
                "INSERT INTO accounts(id,github_id,login,name,created) VALUES(?,?,?,?,?) "
                "ON CONFLICT(github_id) DO UPDATE SET login=excluded.login,name=excluded.name",
                (identifier, str(github_id), login, name, now),
            )
            db.execute(
                "INSERT OR IGNORE INTO hosted_workspaces(tenant,id,name,created) "
                "VALUES(?,'personal','Personal',?)",
                (identifier, now),
            )
            if owner is not None:
                db.execute(
                    "UPDATE visitors SET token_hash=?,csrf=?,account_id=?,created=? WHERE id=?",
                    (self.digest(token), csrf, identifier, now, owner),
                )
            else:
                new_visitor_id = secrets.token_hex(16)
                db.execute(
                    "INSERT INTO visitors("
                    "id,token_hash,csrf,created,ip_hash,account_id,last_seen"
                    ") VALUES(?,?,?,?,?,?,?)",
                    (new_visitor_id, self.digest(token), csrf, now, ip_hash, identifier, now),
                )
        return token, self.visitor(token)

    def oauth_start(
        self,
        owner: str | None = None,
        *,
        ip: str | None = None,
        max_pending_per_ip: int = 20,
    ):
        state, verifier = secrets.token_urlsafe(32), secrets.token_urlsafe(48)
        now = time.time()
        with self.connect(write=True) as db:
            if owner is not None:
                row = db.execute(
                    "SELECT retiring,expired FROM visitors WHERE id=?", (owner,)
                ).fetchone()
                if not row or row["retiring"] or row["expired"]:
                    raise ValueError("Guest session ended; reload before signing in")
                db.execute("DELETE FROM oauth_states WHERE expires<?", (now,))
                pending_count = db.execute(
                    "SELECT COUNT(*) FROM oauth_states WHERE visitor=? AND expires>?",
                    (owner, now),
                ).fetchone()[0]
                if pending_count >= max_pending_per_ip:
                    raise LimitReached(
                        "Too many sign-in attempts for this connection; try again in a few minutes"
                    )
                db.execute(
                    "INSERT INTO oauth_states VALUES(?,?,?,?)",
                    (self.digest(state), owner, verifier, now + 600),
                )
            else:
                ip_hash = self.digest(ip or "unknown")
                db.execute("DELETE FROM oauth_login_states WHERE expires<?", (now,))
                pending_count = db.execute(
                    "SELECT COUNT(*) FROM oauth_login_states WHERE ip_hash=? AND expires>?",
                    (ip_hash, now),
                ).fetchone()[0]
                if pending_count >= max_pending_per_ip:
                    raise LimitReached(
                        "Too many sign-in attempts for this connection; try again in a few minutes"
                    )
                db.execute(
                    "INSERT INTO oauth_login_states VALUES(?,?,?,?)",
                    (self.digest(state), verifier, ip_hash, now + 600),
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
                login_row = db.execute(
                    "SELECT digest,verifier,ip_hash,expires FROM oauth_login_states "
                    "WHERE digest=? AND expires>?",
                    (digest, now),
                ).fetchone()
                db.execute("DELETE FROM oauth_login_states WHERE digest=?", (digest,))
                if not login_row:
                    return None
                return {
                    "digest": login_row["digest"],
                    "visitor": None,
                    "verifier": login_row["verifier"],
                    "ip_hash": login_row["ip_hash"],
                    "expires": login_row["expires"],
                }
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

    def create_project(
        self,
        owner,
        name,
        *,
        workspace="personal",
        collection=None,
        knowledge_sources=None,
        agent_model=None,
        reasoning_effort=None,
    ):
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
                "INSERT INTO projects(id,owner,name,created,workspace,collection,"
                "knowledge_sources,agent_model,reasoning_effort)"
                " VALUES(?,?,?,?,?,?,?,?,?)",
                (
                    identifier,
                    owner,
                    name,
                    time.time(),
                    workspace,
                    collection,
                    json.dumps(knowledge_sources) if knowledge_sources is not None else None,
                    agent_model,
                    reasoning_effort,
                ),
            )
        return self.project(identifier, owner)

    def save_project_agent(self, identifier, owner, *, model=None, reasoning_effort=None):
        with self.connect(write=True) as db:
            result = db.execute(
                "UPDATE projects SET agent_model=?,reasoning_effort=? "
                "WHERE id=? AND deleting=0 AND " + self.owner_clause(),
                (model, reasoning_effort, identifier, owner, owner),
            )
            if result.rowcount == 0:
                raise LookupError("Project not found")

    def project_header(self, identifier, owner=None, *, workspace=None):
        clauses = ["id=?", "deleting=0"]
        params: list[Any] = [identifier]
        if workspace is not None:
            clauses.append("workspace=?")
            params.append(workspace)
        if owner:
            clauses.append(self.owner_clause())
            params.extend((owner, owner))
        with self.connect() as db:
            row = db.execute(
                "SELECT * FROM projects WHERE " + " AND ".join(clauses),
                params,
            ).fetchone()
        if not row:
            return None
        result = dict(row)
        result["brief"] = json.loads(row["brief"]) if row["brief"] else None
        return result

    def project_summaries(self, owner: str, workspace: str | None = None) -> list[dict[str, Any]]:
        clauses = [self.owner_clause(), "deleting=0"]
        params: list[Any] = [owner, owner]
        if workspace is not None:
            clauses.append("workspace=?")
            params.append(workspace)
        with self.connect() as db:
            project_rows = db.execute(
                "SELECT id,name,collection,workspace,created,agent_model,reasoning_effort "
                "FROM projects WHERE "
                + " AND ".join(clauses)
                + " ORDER BY created DESC",
                params,
            ).fetchall()
            if not project_rows:
                return []
            project_ids = [r["id"] for r in project_rows]
            running_projects: set[str] = set()
            studies_by_project: dict[str, list[dict[str, Any]]] = {pid: [] for pid in project_ids}
            for start in range(0, len(project_ids), 500):
                batch = project_ids[start : start + 500]
                placeholders = ",".join("?" for _ in batch)
                for j in db.execute(
                    "SELECT project,id,status,mode FROM jobs "
                    f"WHERE project IN ({placeholders}) "
                    "AND (status IN ('queued','running') OR mode='research') "
                    "ORDER BY created",
                    batch,
                ):
                    pid = j["project"]
                    if j["status"] in {"queued", "running"}:
                        running_projects.add(pid)
                    if j["mode"] == "research":
                        studies_by_project[pid].append({"campaign": j["id"]})
        return [
            {
                "id": r["id"],
                "name": r["name"],
                "running": r["id"] in running_projects,
                "collection": r["collection"],
                "workspace": r["workspace"],
                "created_at": r["created"],
                "studies": studies_by_project[r["id"]],
                **(
                    {"agent_model": r["agent_model"]}
                    if r["agent_model"] is not None
                    else {}
                ),
                **(
                    {"reasoning_effort": r["reasoning_effort"]}
                    if r["reasoning_effort"] is not None
                    else {}
                ),
            }
            for r in project_rows
        ]

    def projects(self, owner):
        with self.connect() as db:
            project_rows = db.execute(
                "SELECT * FROM projects WHERE "
                + self.owner_clause()
                + " AND deleting=0 ORDER BY created DESC",
                (owner, owner),
            ).fetchall()
            if not project_rows:
                return []
            project_ids = [r["id"] for r in project_rows]
            messages_by_project: dict[str, list[dict[str, Any]]] = {pid: [] for pid in project_ids}
            jobs_by_project: dict[str, list[dict[str, Any]]] = {pid: [] for pid in project_ids}
            for start in range(0, len(project_ids), 500):
                batch = project_ids[start : start + 500]
                placeholders = ",".join("?" for _ in batch)
                for m in db.execute(
                    "SELECT project,id,job,role,content,created FROM messages "
                    f"WHERE project IN ({placeholders}) ORDER BY id",
                    batch,
                ):
                    msg = dict(m)
                    pid = msg.pop("project")
                    messages_by_project[pid].append(msg)
                job_rows = db.execute(
                    JOB_USAGE_SELECT
                    + f"WHERE j.project IN ({placeholders}) GROUP BY j.id ORDER BY j.created",
                    batch,
                ).fetchall()
                for job in hydrate_job_rows(db, job_rows):
                    jobs_by_project[job["project"]].append(job)
        results: list[dict[str, Any]] = []
        for row in project_rows:
            item = dict(row)
            item["brief"] = json.loads(row["brief"]) if row["brief"] else None
            item["messages"] = messages_by_project[row["id"]]
            item["jobs"] = jobs_by_project[row["id"]]
            results.append(item)
        return results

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
            job_rows = db.execute(
                JOB_USAGE_SELECT + "WHERE j.project=? GROUP BY j.id ORDER BY j.created",
                (identifier,),
            ).fetchall()
            result["jobs"] = hydrate_job_rows(db, job_rows)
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
