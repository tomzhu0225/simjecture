"""SQLite schema statements, migrations, and limit exceptions for hosted storage."""

from __future__ import annotations

import sqlite3

TERMINAL = {"completed", "failed", "cancelled", "budget_exhausted", "interrupted", "unresolved"}
SCHEMA_VERSION = 4

_HOSTED_SEARCH_STATEMENTS = (
    """CREATE VIRTUAL TABLE IF NOT EXISTS hosted_search
        USING fts5(search_title,search_body,content='knowledge_passages',
                   content_rowid='id',tokenize="porter unicode61 tokenchars '_'")""",
    """CREATE TRIGGER IF NOT EXISTS knowledge_insert AFTER INSERT ON knowledge_passages
        BEGIN
            INSERT INTO hosted_search(rowid,search_title,search_body)
            VALUES(new.id,new.search_title,new.search_body);
        END""",
    """CREATE TRIGGER IF NOT EXISTS knowledge_delete AFTER DELETE ON knowledge_passages
        BEGIN
            INSERT INTO hosted_search(hosted_search,rowid,search_title,search_body)
            VALUES('delete',old.id,old.search_title,old.search_body);
        END""",
    """CREATE TRIGGER IF NOT EXISTS knowledge_update
        AFTER UPDATE OF search_title,search_body ON knowledge_passages
        BEGIN
            INSERT INTO hosted_search(hosted_search,rowid,search_title,search_body)
            VALUES('delete',old.id,old.search_title,old.search_body);
            INSERT INTO hosted_search(rowid,search_title,search_body)
            VALUES(new.id,new.search_title,new.search_body);
        END""",
)

_SCHEMA_STATEMENTS = (
    """CREATE TABLE IF NOT EXISTS accounts (
        id TEXT PRIMARY KEY, github_id TEXT UNIQUE NOT NULL,
        login TEXT NOT NULL, name TEXT NOT NULL, created REAL NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS visitors (
        id TEXT PRIMARY KEY, token_hash TEXT UNIQUE NOT NULL,
        csrf TEXT NOT NULL, created REAL NOT NULL, ip_hash TEXT NOT NULL,
        account_id TEXT REFERENCES accounts(id), last_seen REAL,
        retiring INTEGER NOT NULL DEFAULT 0, expired INTEGER NOT NULL DEFAULT 0)""",
    """CREATE TABLE IF NOT EXISTS projects (
        id TEXT PRIMARY KEY, owner TEXT NOT NULL REFERENCES visitors(id),
        name TEXT NOT NULL, created REAL NOT NULL, brief TEXT,
        brief_launched INTEGER NOT NULL DEFAULT 0,
        deleting INTEGER NOT NULL DEFAULT 0,
        workspace TEXT NOT NULL DEFAULT 'personal',
        collection TEXT, knowledge_sources TEXT,
        agent_model TEXT, reasoning_effort TEXT)""",
    """CREATE TABLE IF NOT EXISTS jobs (
        id TEXT PRIMARY KEY, owner TEXT NOT NULL REFERENCES visitors(id),
        mode TEXT NOT NULL, hypothesis TEXT NOT NULL, status TEXT NOT NULL,
        created REAL NOT NULL, started REAL, finished REAL, deadline REAL,
        wall_seconds INTEGER NOT NULL, pid INTEGER, process_identity TEXT,
        cancel_requested INTEGER NOT NULL DEFAULT 0, summary TEXT NOT NULL DEFAULT '',
        project TEXT REFERENCES projects(id), quota_key TEXT, action TEXT,
        privileged INTEGER NOT NULL DEFAULT 0, study_brief TEXT,
        deleted INTEGER NOT NULL DEFAULT 0, reference_context TEXT,
        agent_model TEXT, reasoning_effort TEXT)""",
    "CREATE INDEX IF NOT EXISTS job_owner ON jobs(owner,created)",
    """CREATE TABLE IF NOT EXISTS messages (
        id INTEGER PRIMARY KEY, project TEXT NOT NULL REFERENCES projects(id),
        job TEXT REFERENCES jobs(id), role TEXT NOT NULL, content TEXT NOT NULL,
        created REAL NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS oauth_states (
        digest TEXT PRIMARY KEY, visitor TEXT NOT NULL REFERENCES visitors(id),
        verifier TEXT NOT NULL, expires REAL NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS oauth_login_states (
        digest TEXT PRIMARY KEY, verifier TEXT NOT NULL,
        ip_hash TEXT NOT NULL, expires REAL NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS events (
        id INTEGER PRIMARY KEY, job TEXT NOT NULL REFERENCES jobs(id),
        created REAL NOT NULL, kind TEXT NOT NULL, body TEXT NOT NULL)""",
    "CREATE INDEX IF NOT EXISTS job_event ON events(job,id)",
    """CREATE TABLE IF NOT EXISTS requests (
        id TEXT PRIMARY KEY, job TEXT NOT NULL REFERENCES jobs(id),
        role TEXT NOT NULL, created REAL NOT NULL, finished REAL,
        status TEXT NOT NULL, input_tokens INTEGER NOT NULL DEFAULT 0,
        output_tokens INTEGER NOT NULL DEFAULT 0,
        model TEXT, provider_request_id TEXT, http_status INTEGER,
        context_bytes INTEGER NOT NULL DEFAULT 0, finish_reason TEXT,
        cached_input_tokens INTEGER NOT NULL DEFAULT 0,
        reasoning_tokens INTEGER NOT NULL DEFAULT 0)""",
    """CREATE TABLE IF NOT EXISTS visitor_leases (
        id TEXT NOT NULL, visitor TEXT NOT NULL REFERENCES visitors(id),
        expires REAL NOT NULL, PRIMARY KEY(id,visitor))""",
    """CREATE TABLE IF NOT EXISTS hosted_workspaces(
        tenant TEXT NOT NULL REFERENCES accounts(id), id TEXT NOT NULL,
        name TEXT NOT NULL, created REAL NOT NULL, knowledge_enabled INTEGER DEFAULT 1,
        PRIMARY KEY(tenant,id))""",
    """CREATE TABLE IF NOT EXISTS hosted_collections(
        id TEXT PRIMARY KEY, tenant TEXT NOT NULL, workspace TEXT NOT NULL,
        name TEXT NOT NULL, description TEXT NOT NULL, instructions TEXT NOT NULL,
        created REAL NOT NULL,
        FOREIGN KEY(tenant,workspace) REFERENCES hosted_workspaces(tenant,id))""",
    """CREATE TABLE IF NOT EXISTS knowledge_passages(
        id INTEGER PRIMARY KEY, document TEXT NOT NULL,
        project TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
        message INTEGER NOT NULL REFERENCES messages(id) ON DELETE CASCADE,
        revision TEXT NOT NULL, ordinal INTEGER NOT NULL, title TEXT NOT NULL,
        body TEXT NOT NULL, search_title TEXT NOT NULL DEFAULT '',
        search_body TEXT NOT NULL DEFAULT '', created REAL NOT NULL, indexed REAL NOT NULL,
        UNIQUE(document,ordinal))""",
    "CREATE INDEX IF NOT EXISTS knowledge_project ON knowledge_passages(project,message)",
)

_MIGRATIONS: dict[str, dict[str, str]] = {
    "requests": {
        "context_bytes": "INTEGER NOT NULL DEFAULT 0",
        "finish_reason": "TEXT",
        "cached_input_tokens": "INTEGER NOT NULL DEFAULT 0",
        "reasoning_tokens": "INTEGER NOT NULL DEFAULT 0",
    },
    "visitors": {
        "account_id": "TEXT REFERENCES accounts(id)",
        "last_seen": "REAL",
        "retiring": "INTEGER NOT NULL DEFAULT 0",
        "expired": "INTEGER NOT NULL DEFAULT 0",
    },
    "jobs": {
        "project": "TEXT REFERENCES projects(id)",
        "quota_key": "TEXT",
        "action": "TEXT",
        "privileged": "INTEGER NOT NULL DEFAULT 0",
        "study_brief": "TEXT",
        "deleted": "INTEGER NOT NULL DEFAULT 0",
        "reference_context": "TEXT",
        "agent_model": "TEXT",
        "reasoning_effort": "TEXT",
    },
    "projects": {
        "deleting": "INTEGER NOT NULL DEFAULT 0",
        "workspace": "TEXT NOT NULL DEFAULT 'personal'",
        "collection": "TEXT",
        "knowledge_sources": "TEXT",
        "agent_model": "TEXT",
        "reasoning_effort": "TEXT",
    },
    "knowledge_passages": {
        "search_title": "TEXT NOT NULL DEFAULT ''",
        "search_body": "TEXT NOT NULL DEFAULT ''",
    },
}


_INDEX_STATEMENTS = (
    "CREATE INDEX IF NOT EXISTS idx_visitors_account ON visitors(account_id) "
    "WHERE account_id IS NOT NULL",
    "CREATE INDEX IF NOT EXISTS idx_visitors_guest_idle ON visitors(last_seen) "
    "WHERE account_id IS NULL AND expired = 0",
    "CREATE INDEX IF NOT EXISTS idx_visitors_ip_created ON visitors(ip_hash, created)",
    "CREATE INDEX IF NOT EXISTS idx_projects_owner_active ON projects(owner, deleting, created)",
    "CREATE INDEX IF NOT EXISTS idx_projects_deleting ON projects(id) WHERE deleting = 1",
    "CREATE INDEX IF NOT EXISTS idx_projects_workspace_collection "
    "ON projects(workspace, collection)",
    "CREATE INDEX IF NOT EXISTS idx_jobs_project_created ON jobs(project, created)",
    "CREATE INDEX IF NOT EXISTS idx_jobs_status_created_id ON jobs(status, created, id)",
    "CREATE INDEX IF NOT EXISTS idx_jobs_quota_started ON jobs(quota_key, started)",
    "CREATE INDEX IF NOT EXISTS idx_jobs_quota_status ON jobs(quota_key, status)",
    "CREATE INDEX IF NOT EXISTS idx_messages_project_id ON messages(project, id)",
    "CREATE INDEX IF NOT EXISTS idx_messages_job_role ON messages(job, role)",
    "CREATE INDEX IF NOT EXISTS idx_requests_job ON requests(job)",
    "CREATE INDEX IF NOT EXISTS idx_requests_created ON requests(created)",
    "CREATE INDEX IF NOT EXISTS idx_oauth_states_visitor_expires ON oauth_states(visitor, expires)",
    "CREATE INDEX IF NOT EXISTS idx_oauth_states_expires ON oauth_states(expires)",
    "CREATE INDEX IF NOT EXISTS idx_oauth_login_states_ip_expires "
    "ON oauth_login_states(ip_hash, expires)",
    "CREATE INDEX IF NOT EXISTS idx_oauth_login_states_expires ON oauth_login_states(expires)",
    "CREATE INDEX IF NOT EXISTS idx_visitor_leases_visitor_expires "
    "ON visitor_leases(visitor, expires)",
    "CREATE INDEX IF NOT EXISTS idx_hosted_collections_tenant_ws "
    "ON hosted_collections(tenant, workspace, created, id)",
)


class LimitReached(ValueError):
    pass


class CapacityUnavailable(LimitReached):
    pass


class RateLimited(LimitReached):
    def __init__(self, delay: float) -> None:
        self.delay = delay
        super().__init__("Waiting for shared model capacity")


def _migrate_hosted_search(db: sqlite3.Connection) -> None:
    row = db.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='hosted_search'"
    ).fetchone()
    if row is None:
        unindexed = db.execute(
            "SELECT id, title, body FROM knowledge_passages "
            "WHERE search_title='' AND search_body='' AND (title!='' OR body!='')"
        ).fetchall()
        if unindexed:
            from ..knowledge_store import index_text

            db.executemany(
                "UPDATE knowledge_passages SET search_title=?, search_body=? WHERE id=?",
                [(index_text(r[1]), index_text(r[2]), r[0]) for r in unindexed],
            )
        for statement in _HOSTED_SEARCH_STATEMENTS:
            db.execute(statement)
        if db.execute("SELECT 1 FROM knowledge_passages LIMIT 1").fetchone() is not None:
            db.execute("INSERT INTO hosted_search(hosted_search) VALUES('rebuild')")
        return
    existing_sql = (row[0] or "").lower()
    needs_table_rebuild = (
        "search_title" not in existing_sql
        or "search_body" not in existing_sql
        or "porter" not in existing_sql
    )
    unindexed = db.execute(
        "SELECT id, title, body FROM knowledge_passages "
        "WHERE search_title='' AND search_body='' AND (title!='' OR body!='')"
    ).fetchall()
    if not needs_table_rebuild and not unindexed:
        for statement in _HOSTED_SEARCH_STATEMENTS:
            db.execute(statement)
        return
    from ..knowledge_store import index_text

    db.execute("DROP TRIGGER IF EXISTS knowledge_insert")
    db.execute("DROP TRIGGER IF EXISTS knowledge_delete")
    db.execute("DROP TRIGGER IF EXISTS knowledge_update")
    if needs_table_rebuild:
        db.execute("DROP TABLE IF EXISTS hosted_search")
    rows = (
        db.execute("SELECT id, title, body FROM knowledge_passages").fetchall()
        if needs_table_rebuild
        else unindexed
    )
    if rows:
        db.executemany(
            "UPDATE knowledge_passages SET search_title=?, search_body=? WHERE id=?",
            [(index_text(r[1]), index_text(r[2]), r[0]) for r in rows],
        )
    for statement in _HOSTED_SEARCH_STATEMENTS:
        db.execute(statement)
    if rows or needs_table_rebuild:
        db.execute("INSERT INTO hosted_search(hosted_search) VALUES('rebuild')")


def initialize_schema(db: sqlite3.Connection) -> None:
    if db.execute("PRAGMA user_version").fetchone()[0] >= SCHEMA_VERSION:
        return
    if db.execute("PRAGMA journal_mode").fetchone()[0].lower() != "wal":
        db.execute("PRAGMA journal_mode=WAL")
    db.execute("BEGIN IMMEDIATE")
    try:
        if db.execute("PRAGMA user_version").fetchone()[0] >= SCHEMA_VERSION:
            db.rollback()
            return
        for statement in _SCHEMA_STATEMENTS:
            db.execute(statement)
        for table, additions in _MIGRATIONS.items():
            columns = {row[1] for row in db.execute(f"PRAGMA table_info({table})")}
            for name, declaration in additions.items():
                if name not in columns:
                    db.execute(f"ALTER TABLE {table} ADD COLUMN {name} {declaration}")
        _migrate_hosted_search(db)
        db.execute(
            "UPDATE jobs SET quota_key='guest:'||(SELECT ip_hash FROM visitors "
            "WHERE visitors.id=jobs.owner) WHERE quota_key IS NULL"
        )
        db.execute("UPDATE visitors SET last_seen=created WHERE last_seen IS NULL")
        for statement in _INDEX_STATEMENTS:
            db.execute(statement)
        db.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
        db.commit()
    except BaseException:
        db.rollback()
        raise
