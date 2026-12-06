"""SQLite storage, locking, source CRUD, receipts, and selection state for local knowledge."""

from __future__ import annotations

import fcntl
import hashlib
import json
import re
import sqlite3
import sys
import threading
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import Any, TypeVar

from .research_storage import dispatch_put

MAX_FILE_BYTES = 64 * 1024**2
PARSER_VERSION = "1"

_KNOWLEDGE_SCHEMA_STATEMENTS: tuple[str, ...] = (
    """CREATE TABLE IF NOT EXISTS sources(
        id TEXT PRIMARY KEY, name TEXT NOT NULL, path TEXT NOT NULL,
        kind TEXT NOT NULL, excludes TEXT NOT NULL DEFAULT '[]',
        state TEXT NOT NULL DEFAULT 'pending', checked REAL NOT NULL DEFAULT 0,
        indexed REAL NOT NULL DEFAULT 0, error TEXT NOT NULL DEFAULT '',
        issues TEXT NOT NULL DEFAULT '[]', progress INTEGER NOT NULL DEFAULT 0)""",
    """CREATE TABLE IF NOT EXISTS bindings(
        scope TEXT NOT NULL, source TEXT NOT NULL, enabled INTEGER NOT NULL DEFAULT 1,
        PRIMARY KEY(scope,source))""",
    """CREATE TABLE IF NOT EXISTS documents(
        id TEXT PRIMARY KEY, source TEXT NOT NULL, path TEXT NOT NULL,
        title TEXT NOT NULL, kind TEXT NOT NULL, revision TEXT NOT NULL,
        stamp TEXT NOT NULL, indexed REAL NOT NULL, active INTEGER NOT NULL DEFAULT 1,
        metadata TEXT NOT NULL)""",
    "CREATE INDEX IF NOT EXISTS documents_source ON documents(source,active)",
    """CREATE TABLE IF NOT EXISTS versions(
        document TEXT NOT NULL, revision TEXT NOT NULL, content TEXT NOT NULL,
        PRIMARY KEY(document,revision))""",
    "CREATE INDEX IF NOT EXISTS versions_revision ON versions(revision)",
    """CREATE TABLE IF NOT EXISTS passages(
        id INTEGER PRIMARY KEY, document TEXT NOT NULL, ordinal INTEGER NOT NULL,
        location TEXT NOT NULL, text TEXT NOT NULL)""",
    "CREATE INDEX IF NOT EXISTS passages_document ON passages(document)",
    "CREATE VIRTUAL TABLE IF NOT EXISTS search USING fts5(title,path,body)",
)

_T = TypeVar("_T")


def _facade_attr(name: str, default: _T) -> _T:
    """Resolve *name* dynamically on ``conjecture_solver.knowledge`` if loaded."""
    facade = sys.modules.get("conjecture_solver.knowledge")
    if facade is not None and hasattr(facade, name):
        return getattr(facade, name)
    return default


def digest(value: str | bytes) -> str:
    return hashlib.sha256(value.encode() if isinstance(value, str) else value).hexdigest()


def tokens(value: str) -> list[str]:
    result = re.findall(r"[a-zA-Z0-9_]+", value.lower())
    result.extend(part for word in result.copy() if "_" in word for part in word.split("_") if part)
    for word in re.findall(r"[\u3400-\u9fff]+", value):
        result.extend(word[i : i + 2] for i in range(max(1, len(word) - 1)))
    return result


def read_json(path: Path, default: Any = None) -> Any:
    if path.is_symlink():
        raise ValueError("Linked research records are not indexed")
    try:
        return json.loads(path.read_text())
    except FileNotFoundError:
        return {} if default is None else default


class KnowledgeStore:
    """SQLite storage, schema lifecycle, source CRUD, receipts, and selection state."""

    workspace: Any
    scope: str
    space: str
    runs_root: Path
    root: Path
    db_path: Path
    _thread: threading.Thread | None
    _thread_lock: threading.Lock

    def __init__(self, workspace: Any) -> None:
        self.workspace = workspace
        self.scope = str(workspace.root.resolve())
        base = workspace.root.parent
        self.space = (
            base.name
            if (base / "space.json").is_file() and base.parent.name == "workspaces"
            else "personal"
        )
        self.runs_root = base.parent.parent if self.space != "personal" else base
        self.root = self.runs_root / ".knowledge"
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.db_path = self.root / "index.sqlite"
        self._thread = None
        self._thread_lock = _facade_attr("threading", threading).Lock()
        digest_fn = _facade_attr("digest", digest)
        schema_statements = _facade_attr(
            "_KNOWLEDGE_SCHEMA_STATEMENTS", _KNOWLEDGE_SCHEMA_STATEMENTS
        )
        with self.db() as db:
            mode_row = db.execute("PRAGMA journal_mode").fetchone()
            if mode_row is None or str(mode_row[0]).lower() != "wal":
                db.execute("PRAGMA journal_mode=WAL")
            db.execute("BEGIN IMMEDIATE")
            for statement in schema_statements:
                db.execute(statement)
            for kind, name in (
                ("conversations", "Workspace conversations"),
                ("studies", "Study reports"),
            ):
                source = digest_fn(self.scope + ":" + kind)[:24]
                db.execute(
                    "INSERT OR IGNORE INTO sources(id,name,path,kind) VALUES(?,?,?,?)",
                    (source, name, str(workspace.projects_root), kind),
                )
                db.execute(
                    "INSERT OR IGNORE INTO bindings(scope,source) VALUES(?,?)",
                    (self.scope, source),
                )

    @contextmanager
    def db(self) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(self.db_path, timeout=30)
        connection.row_factory = sqlite3.Row
        try:
            connection.execute("PRAGMA busy_timeout=30000")
            connection.execute("PRAGMA synchronous=NORMAL")
            with connection:
                yield connection
        finally:
            connection.close()

    @contextmanager
    def _source_lock(self, source_id: str, *, blocking: bool = True) -> Iterator[bool]:
        fcntl_mod = _facade_attr("fcntl", fcntl)
        flags = fcntl_mod.LOCK_EX if blocking else (fcntl_mod.LOCK_EX | fcntl_mod.LOCK_NB)
        with (self.root / (source_id + ".lock")).open("a") as lock:
            try:
                fcntl_mod.flock(lock, flags)
            except BlockingIOError:
                yield False
                return
            try:
                yield True
            finally:
                fcntl_mod.flock(lock, fcntl_mod.LOCK_UN)

    def refresh(self) -> dict[str, str]:
        raise NotImplementedError("KnowledgeStore subclasses must implement refresh()")

    def sources(self) -> list[dict[str, Any]]:
        with self.db() as db:
            return [
                dict(row)
                | {"excludes": json.loads(row["excludes"]), "issues": json.loads(row["issues"])}
                for row in db.execute(
                    """
                        SELECT s.*,b.enabled,
                        (SELECT count(*) FROM documents d
                         WHERE d.source=s.id AND d.active=1) AS documents
                        FROM sources s JOIN bindings b ON b.source=s.id WHERE b.scope=?
                        ORDER BY CASE s.kind WHEN 'folder' THEN 0 ELSE 1 END,s.name
                    """,
                    (self.scope,),
                )
            ]

    def status(self) -> dict[str, Any]:
        return {
            "sources": self.sources(),
            "refresh_seconds": 60,
            "search_mode": "local_full_text",
            "scope": self.space,
            "formats": "Text, code, PDF, PPTX, DOCX and notebooks",
        }

    def _source(self, source: Any) -> dict[str, Any]:
        with self.db() as db:
            row = db.execute(
                "SELECT s.*,b.enabled FROM sources s JOIN bindings b ON b.source=s.id "
                "WHERE b.scope=? AND s.id=?",
                (self.scope, source),
            ).fetchone()
        if not row:
            raise ValueError("Source is not connected to this workspace")
        return dict(row)

    def add(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        raw = payload.get("path")
        if not isinstance(raw, str) or not raw.strip():
            raise ValueError("Enter an absolute folder path on this machine")
        path = Path(raw.strip()).expanduser()
        if not path.is_absolute() or not path.is_dir() or path.is_symlink():
            raise ValueError("Choose an existing absolute folder, not a symbolic link")
        path = path.resolve()
        if path == Path(path.anchor) or path == Path.home():
            raise ValueError(
                "Choose a research folder rather than the whole system or home directory"
            )
        name = payload.get("name") or path.name
        if not isinstance(name, str) or len(name) > 160:
            raise ValueError("Source name must be at most 160 characters")
        excludes = payload.get("excludes", [])
        if (
            not isinstance(excludes, list)
            or len(excludes) > 100
            or any(not isinstance(x, str) or len(x) > 300 for x in excludes)
        ):
            raise ValueError("Exclusions must be a list of at most 100 folder or file patterns")
        excludes = sorted(set(excludes))
        digest_fn = _facade_attr("digest", digest)
        source = digest_fn(json.dumps([str(path), excludes]))[:24]
        with self.db() as db:
            # Reuse only matching filters; a second workspace must not silently
            # inherit a broader index. Retain IDs from earlier local indexes.
            for row in db.execute(
                "SELECT id,excludes FROM sources WHERE path=? AND kind='folder'", (str(path),)
            ):
                if sorted(set(json.loads(row["excludes"]))) == excludes:
                    source = row["id"]
                    break
            db.execute(
                "INSERT OR IGNORE INTO sources(id,name,path,kind,excludes) "
                "VALUES(?,?,?,'folder',?)",
                (source, name.strip(), str(path), json.dumps(excludes)),
            )
            db.execute(
                "INSERT INTO bindings(scope,source,enabled) VALUES(?,?,1) "
                "ON CONFLICT(scope,source) DO UPDATE SET enabled=1",
                (self.scope, source),
            )
        self.refresh()
        return self._source(source)

    def configure(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        source = self._source(payload.get("id"))
        with self.db() as db:
            if payload.get("remove"):
                if source["kind"] != "folder":
                    raise ValueError("Built-in sources can be disabled but not removed")
                db.execute(
                    "DELETE FROM bindings WHERE scope=? AND source=?", (self.scope, source["id"])
                )
            else:
                enabled = payload.get("enabled")
                if not isinstance(enabled, bool):
                    raise ValueError("Specify whether this source is enabled")
                db.execute(
                    "UPDATE bindings SET enabled=? WHERE scope=? AND source=?",
                    (int(enabled), self.scope, source["id"]),
                )
        if payload.get("enabled"):
            self.refresh()
        return self.status()

    def allowed(
        self, selection: list[str] | None = None, conversation: str | None = None
    ) -> list[str]:
        read_json_fn = _facade_attr("read_json", read_json)
        rows = self.sources()
        available = {r["id"] for r in rows if r["enabled"]}
        if conversation:
            record = read_json_fn(self.workspace.directory(conversation) / "project.json")
            configured = record.get("knowledge_sources")
            if configured is not None:
                available &= set(configured)
        if selection is not None:
            if not isinstance(selection, list) or any(not isinstance(x, str) for x in selection):
                raise ValueError("Sources must be a list of source IDs")
            if not set(selection) <= available:
                raise ValueError("One or more sources are disabled or outside this workspace")
            available &= set(selection)
        return sorted(available)

    def set_selection(self, conversation: str, selection: list[str] | None) -> dict[str, Any]:
        if selection is not None:
            self.allowed(selection)
        read_json_fn = _facade_attr("read_json", read_json)
        with self.workspace.lock():
            if self.workspace.project(conversation)["running"]:
                raise ValueError("Wait for the current turn to finish before changing sources")
            path = self.workspace.directory(conversation) / "project.json"
            record = read_json_fn(path)
            record["knowledge_sources"] = selection
            dispatch_put(path, record)
        return {"knowledge_sources": selection}

    def _set_state(self, source: str, **values: Any) -> None:
        with self.db() as db:
            db.execute(
                "UPDATE sources SET " + ",".join(f"{key}=?" for key in values) + " WHERE id=?",
                (*values.values(), source),
            )

    @staticmethod
    def _purge(db: sqlite3.Connection, document: str) -> None:
        for row in db.execute("SELECT id FROM passages WHERE document=?", (document,)).fetchall():
            db.execute("DELETE FROM search WHERE rowid=?", (row["id"],))
        db.execute("DELETE FROM passages WHERE document=?", (document,))
        db.execute("DELETE FROM versions WHERE document=?", (document,))
        db.execute("DELETE FROM documents WHERE id=?", (document,))

    def receipt(self, conversation: str, result: Mapping[str, Any]) -> None:
        """Keep the exact extracted passage used during an agent turn."""
        read_json_fn = _facade_attr("read_json", read_json)
        directory = self.workspace.directory(conversation)
        turn = read_json_fn(directory / "project.json").get("active_turn")
        if not isinstance(turn, str) or not re.fullmatch(r"\d+", turn):
            return
        from .web.workspace import alive

        if not alive(read_json_fn(directory / "turns" / turn / "process.json")):
            return
        target = directory / "turns" / turn / "knowledge-context"
        target.mkdir(exist_ok=True)
        dispatch_put(
            target / f"{result['id']}-{result['revision'][:12]}-{result['chunk']}.json",
            result,
        )

    def forget_conversation(self, conversation: str) -> None:
        for source in self.sources():
            if source["kind"] not in {"conversations", "studies"}:
                continue
            with self._source_lock(source["id"], blocking=True), self.db() as db:
                for row in db.execute(
                    "SELECT id,metadata FROM documents WHERE source=?", (source["id"],)
                ).fetchall():
                    if json.loads(row["metadata"]).get("conversation") == conversation:
                        self._purge(db, row["id"])
