"""SQLite schema statements, migrations, and limit exceptions for hosted storage."""

from __future__ import annotations

import sqlite3

TERMINAL = {"completed", "failed", "cancelled", "budget_exhausted", "interrupted", "unresolved"}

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
        collection TEXT, knowledge_sources TEXT)""",
    """CREATE TABLE IF NOT EXISTS jobs (
        id TEXT PRIMARY KEY, owner TEXT NOT NULL REFERENCES visitors(id),
        mode TEXT NOT NULL, hypothesis TEXT NOT NULL, status TEXT NOT NULL,
        created REAL NOT NULL, started REAL, finished REAL, deadline REAL,
        wall_seconds INTEGER NOT NULL, pid INTEGER, process_identity TEXT,
        cancel_requested INTEGER NOT NULL DEFAULT 0, summary TEXT NOT NULL DEFAULT '',
        project TEXT REFERENCES projects(id), quota_key TEXT, action TEXT,
        privileged INTEGER NOT NULL DEFAULT 0, study_brief TEXT,
        deleted INTEGER NOT NULL DEFAULT 0, reference_context TEXT)""",
    "CREATE INDEX IF NOT EXISTS job_owner ON jobs(owner,created)",
    """CREATE TABLE IF NOT EXISTS messages (
        id INTEGER PRIMARY KEY, project TEXT NOT NULL REFERENCES projects(id),
        job TEXT REFERENCES jobs(id), role TEXT NOT NULL, content TEXT NOT NULL,
        created REAL NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS oauth_states (
        digest TEXT PRIMARY KEY, visitor TEXT NOT NULL REFERENCES visitors(id),
        verifier TEXT NOT NULL, expires REAL NOT NULL)""",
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
        body TEXT NOT NULL, created REAL NOT NULL, indexed REAL NOT NULL,
        UNIQUE(document,ordinal))""",
    "CREATE INDEX IF NOT EXISTS knowledge_project ON knowledge_passages(project,message)",
    """CREATE VIRTUAL TABLE IF NOT EXISTS hosted_search
        USING fts5(title,body,content='knowledge_passages',content_rowid='id')""",
    """CREATE TRIGGER IF NOT EXISTS knowledge_insert AFTER INSERT ON knowledge_passages
        BEGIN
            INSERT INTO hosted_search(rowid,title,body) VALUES(new.id,new.title,new.body);
        END""",
    """CREATE TRIGGER IF NOT EXISTS knowledge_delete AFTER DELETE ON knowledge_passages
        BEGIN
            INSERT INTO hosted_search(hosted_search,rowid,title,body)
            VALUES('delete',old.id,old.title,old.body);
        END""",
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
    },
    "projects": {
        "deleting": "INTEGER NOT NULL DEFAULT 0",
        "workspace": "TEXT NOT NULL DEFAULT 'personal'",
        "collection": "TEXT",
        "knowledge_sources": "TEXT",
    },
}


class LimitReached(ValueError):
    pass


class CapacityUnavailable(LimitReached):
    pass


class RateLimited(LimitReached):
    def __init__(self, delay: float) -> None:
        self.delay = delay
        super().__init__("Waiting for shared model capacity")


def initialize_schema(db: sqlite3.Connection) -> None:
    if db.execute("PRAGMA journal_mode").fetchone()[0].lower() != "wal":
        db.execute("PRAGMA journal_mode=WAL")
    db.execute("BEGIN IMMEDIATE")
    try:
        for statement in _SCHEMA_STATEMENTS:
            db.execute(statement)
        for table, additions in _MIGRATIONS.items():
            columns = {row[1] for row in db.execute(f"PRAGMA table_info({table})")}
            for name, declaration in additions.items():
                if name not in columns:
                    db.execute(f"ALTER TABLE {table} ADD COLUMN {name} {declaration}")
        db.execute(
            "UPDATE jobs SET quota_key='guest:'||(SELECT ip_hash FROM visitors "
            "WHERE visitors.id=jobs.owner) WHERE quota_key IS NULL"
        )
        db.execute("UPDATE visitors SET last_seen=created WHERE last_seen IS NULL")
        db.commit()
    except BaseException:
        db.rollback()
        raise
