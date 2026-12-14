"""SQLite storage, locking, source CRUD, receipts, and selection state for local knowledge."""

from __future__ import annotations

import errno
import hashlib
import json
import os
import re
import sqlite3
import sys
import threading
import time
import zlib
from collections.abc import Iterator, Mapping
from contextlib import contextmanager, suppress
from pathlib import Path
from types import ModuleType
from typing import Any, TypeVar

from .knowledge_rbac import (
    RBAC_SCHEMA_STATEMENTS,
    KnowledgeRbacMixin,
    allowed_capabilities,
    contentless_fts_sql,
    delete_fts_rows,
    namespace_fts_table,
    table_is_contentless,
)
from .research_storage import dispatch_put

fcntl: ModuleType | None
try:
    import fcntl as _fcntl
except ImportError:  # pragma: no cover - Windows
    fcntl = None
else:
    fcntl = _fcntl

MAX_FILE_BYTES = 64 * 1024**2
MAX_TEXT_FILE_BYTES = 2 * 1024**2
MAX_NOTEBOOK_BYTES = 32 * 1024**2
PARSER_VERSION = "1"
LOCAL_SCHEMA_VERSION = 3
_ZLIB_MAGIC = b"SJZ1"

_SEARCH_TABLE_SQL = contentless_fts_sql("search")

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
    "CREATE INDEX IF NOT EXISTS documents_source_indexed ON documents(source,active,indexed DESC)",
    """CREATE TABLE IF NOT EXISTS versions(
        document TEXT NOT NULL, revision TEXT NOT NULL, content BLOB NOT NULL,
        PRIMARY KEY(document,revision))""",
    "CREATE INDEX IF NOT EXISTS versions_revision ON versions(revision)",
    """CREATE TABLE IF NOT EXISTS passages(
        id INTEGER PRIMARY KEY, document TEXT NOT NULL, ordinal INTEGER NOT NULL,
        location TEXT NOT NULL, text TEXT NOT NULL)""",
    "CREATE INDEX IF NOT EXISTS passages_document ON passages(document)",
    "CREATE INDEX IF NOT EXISTS passages_document_ordinal ON passages(document,ordinal)",
    _SEARCH_TABLE_SQL,
    *RBAC_SCHEMA_STATEMENTS,
)


def encode_version_content(parsed: Mapping[str, Any]) -> bytes:
    """Serialize and zlib-compress a parsed document version payload."""
    raw = json.dumps(parsed, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return _ZLIB_MAGIC + zlib.compress(raw, level=6)


def decode_version_content(raw: str | bytes | memoryview) -> dict[str, Any]:
    """Decode either legacy uncompressed JSON TEXT or compressed BLOB version payloads."""
    if isinstance(raw, memoryview):
        raw = bytes(raw)
    if isinstance(raw, bytes):
        if raw.startswith(_ZLIB_MAGIC):
            return dict(json.loads(zlib.decompress(raw[len(_ZLIB_MAGIC) :]).decode("utf-8")))
        try:
            return dict(json.loads(raw.decode("utf-8")))
        except (UnicodeDecodeError, ValueError):
            return dict(json.loads(zlib.decompress(raw).decode("utf-8")))
    return dict(json.loads(raw))

_SOURCE_THREAD_LOCKS_GUARD = threading.Lock()
_SOURCE_THREAD_LOCKS: dict[str, threading.Lock] = {}

_T = TypeVar("_T")


def _facade_attr(name: str, default: _T) -> _T:
    """Resolve *name* dynamically on ``conjecture_solver.knowledge`` if loaded."""
    facade = sys.modules.get("conjecture_solver.knowledge")
    if facade is not None and hasattr(facade, name):
        return getattr(facade, name)
    return default


def digest(value: str | bytes) -> str:
    return hashlib.sha256(value.encode() if isinstance(value, str) else value).hexdigest()


_LATEX_WRAPPER_RE = re.compile(
    r"\\(?:mathrm|texttt|textbf|textit|text|mathbf|mathit|mathcal|operatorname)\{([^}]*)\}"
)
_LATEX_SUB_NUM_RE = re.compile(
    r"(?<![A-Za-z0-9_])([A-Za-z]+)_\{?(\d+)\}?([A-Za-z]*)(?![A-Za-z0-9_])"
)
_LATEX_SUB_BRACE_RE = re.compile(
    r"(?<![A-Za-z0-9_])([A-Za-z0-9]+)_\{([A-Za-z0-9]+)\}(?![A-Za-z0-9_])"
)
_COMPOUND_TOKEN_RE = re.compile(r"[A-Za-z0-9_]+(?:-[A-Za-z0-9_]+)*")
_CAMEL_RE = re.compile(r"[A-Z]+(?=[A-Z][a-z]|\d|$)|[A-Z]?[a-z]+|\d+")
_CJK_RE = re.compile(r"[\u3400-\u9fff]+")
_SINGLE_SYMBOL_RE = re.compile(r"^(?:[A-Za-z0-9_.:/\\-]+|[\u3400-\u9fff]+)$")


def _append_segment_tokens(segment: str, out: list[str]) -> None:
    low = segment.lower()
    out.append(low)
    if "_" in segment:
        for part in segment.split("_"):
            if not part:
                continue
            part_low = part.lower()
            if part_low != low:
                out.append(part_low)
            camel = _CAMEL_RE.findall(part)
            if len(camel) > 1:
                for item in camel:
                    item_low = item.lower()
                    if item_low != part_low:
                        out.append(item_low)
    else:
        camel = _CAMEL_RE.findall(segment)
        if len(camel) > 1:
            for item in camel:
                item_low = item.lower()
                if item_low != low:
                    out.append(item_low)


def tokens(value: str) -> list[str]:
    cleaned = _LATEX_WRAPPER_RE.sub(r" \1", value)
    cleaned = _LATEX_SUB_NUM_RE.sub(r"\1\2\3 \1_\2\3", cleaned)
    cleaned = _LATEX_SUB_BRACE_RE.sub(r"\1_\2 \1 \2", cleaned)
    result: list[str] = []
    for raw in _COMPOUND_TOKEN_RE.findall(cleaned):
        if "-" in raw:
            parts = [p for p in raw.split("-") if p]
            if len(parts) > 1:
                result.append("".join(parts).lower())
            for part in parts:
                _append_segment_tokens(part, result)
        else:
            _append_segment_tokens(raw, result)
    for word in _CJK_RE.findall(value):
        result.extend(word[i : i + 2] for i in range(max(1, len(word) - 1)))
    return result


def index_text(value: str) -> str:
    return " ".join(tokens(value))


def is_single_symbol_query(query: str) -> bool:
    stripped = query.strip()
    return bool(stripped and _SINGLE_SYMBOL_RE.fullmatch(stripped))


def read_json(path: Path, default: Any = None) -> Any:
    if path.is_symlink():
        raise ValueError("Linked research records are not indexed")
    try:
        return json.loads(path.read_text())
    except FileNotFoundError:
        return {} if default is None else default


class KnowledgeStore(KnowledgeRbacMixin):
    """SQLite storage, schema lifecycle, source CRUD, receipts, and selection state."""

    workspace: Any
    scope: str
    space: str
    runs_root: Path
    root: Path
    db_path: Path
    _thread: threading.Thread | None
    _thread_lock: threading.Lock

    @staticmethod
    def _encode_version(parsed: Mapping[str, Any]) -> bytes:
        return encode_version_content(parsed)

    @staticmethod
    def _decode_version(raw: str | bytes | memoryview) -> dict[str, Any]:
        return decode_version_content(raw)

    @staticmethod
    def _tokens_fn() -> Any:
        return _facade_attr("tokens", tokens)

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
        migrated_existing = False
        with self.db() as db:
            page_count = db.execute("PRAGMA page_count").fetchone()
            if page_count is not None and int(page_count[0]) == 0:
                db.execute("PRAGMA page_size=8192")
            mode_row = db.execute("PRAGMA journal_mode").fetchone()
            if mode_row is None or str(mode_row[0]).lower() != "wal":
                db.execute("PRAGMA journal_mode=WAL")
            db.execute("BEGIN IMMEDIATE")
            for statement in schema_statements:
                db.execute(statement)
            migrated_existing = self._migrate_local_schema(db)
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
        if migrated_existing:
            self._safe_vacuum()

    def _safe_vacuum(self) -> bool:
        conn = sqlite3.connect(self.db_path, timeout=30, isolation_level=None)
        try:
            conn.execute("PRAGMA busy_timeout=5000")
            conn.execute("VACUUM")
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            return True
        except sqlite3.OperationalError:
            return False
        finally:
            conn.close()

    def _migrate_local_schema(self, db: sqlite3.Connection) -> bool:
        version_row = db.execute("PRAGMA user_version").fetchone()
        current_version = int(version_row[0]) if version_row else 0
        search_row = db.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name='search'"
        ).fetchone()
        search_sql = (search_row[0] or "").lower() if search_row else ""
        is_contentless, _ = table_is_contentless(db, "search")
        has_legacy_versions = (
            db.execute("SELECT 1 FROM versions WHERE typeof(content)='text' LIMIT 1").fetchone()
            is not None
        )
        if (
            current_version >= LOCAL_SCHEMA_VERSION
            and "porter" in search_sql
            and is_contentless
            and not has_legacy_versions
        ):
            return False
        rewrote_data = False
        dead_cur = db.execute(
            "DELETE FROM passages WHERE document IN (SELECT id FROM documents WHERE active=0)"
        )
        if dead_cur.rowcount:
            rewrote_data = True
        has_active = db.execute("SELECT 1 FROM passages LIMIT 1").fetchone() is not None
        if "porter" not in search_sql or not is_contentless or has_active:
            db.execute("DROP TABLE IF EXISTS search")
            db.execute(_SEARCH_TABLE_SQL)
            if has_active:
                tokens_fn = _facade_attr("tokens", tokens)
                rows = db.execute(
                    "SELECT p.id, d.title, d.path, p.text "
                    "FROM passages p JOIN documents d ON d.id = p.document "
                    "WHERE d.active = 1 "
                    "AND d.source NOT IN (SELECT source FROM restricted_sources)"
                ).fetchall()
                db.executemany(
                    "INSERT INTO search(rowid,title,path,body) VALUES(?,?,?,?)",
                    (
                        (
                            row["id"],
                            " ".join(tokens_fn(row["title"])),
                            " ".join(tokens_fn(row["path"])),
                            " ".join(tokens_fn(row["text"])),
                        )
                        for row in rows
                    ),
                )
                rewrote_data = True
        if has_legacy_versions:
            legacy_rows = db.execute(
                "SELECT document, revision, content FROM versions WHERE typeof(content)='text'"
            ).fetchall()
            db.executemany(
                "UPDATE versions SET content=? WHERE document=? AND revision=?",
                (
                    (
                        encode_version_content(decode_version_content(row["content"])),
                        row["document"],
                        row["revision"],
                    )
                    for row in legacy_rows
                ),
            )
            rewrote_data = True
        db.execute(f"PRAGMA user_version = {LOCAL_SCHEMA_VERSION}")
        return rewrote_data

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
        lock_path = self.root / (source_id + ".lock")
        if fcntl_mod is not None:
            flags = fcntl_mod.LOCK_EX if blocking else (fcntl_mod.LOCK_EX | fcntl_mod.LOCK_NB)
            with lock_path.open("a") as lock:
                try:
                    fcntl_mod.flock(lock, flags)
                except BlockingIOError:
                    yield False
                    return
                try:
                    yield True
                finally:
                    fcntl_mod.flock(lock, fcntl_mod.LOCK_UN)
            return
        key = str(lock_path.resolve())
        with _SOURCE_THREAD_LOCKS_GUARD:
            thread_lock = _SOURCE_THREAD_LOCKS.setdefault(key, threading.Lock())
        if not thread_lock.acquire(blocking=blocking):
            yield False
            return
        try:
            try:
                import msvcrt
            except ImportError:
                yield True
                return
            with lock_path.open("a+b") as lock:
                lock.seek(0, os.SEEK_END)
                if lock.tell() == 0:
                    lock.write(b"0")
                    lock.flush()
                busy_errnos = {errno.EACCES, errno.EAGAIN, errno.EDEADLK}
                busy_winerrors = {32, 33, 36}
                while True:
                    lock.seek(0)
                    try:
                        msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
                        break
                    except OSError as error:
                        if not blocking:
                            yield False
                            return
                        if (
                            error.errno in busy_errnos
                            or getattr(error, "winerror", None) in busy_winerrors
                        ):
                            time.sleep(0.01)
                            continue
                        raise
                try:
                    yield True
                finally:
                    with suppress(OSError):
                        lock.seek(0)
                        msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
        finally:
            thread_lock.release()

    def refresh(self) -> dict[str, str]:
        raise NotImplementedError("KnowledgeStore subclasses must implement refresh()")

    def _sources_with_db(self, db: sqlite3.Connection) -> list[dict[str, Any]]:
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

    def sources(self, *, db: sqlite3.Connection | None = None) -> list[dict[str, Any]]:
        if db is not None:
            return self._sources_with_db(db)
        with self.db() as conn:
            return self._sources_with_db(conn)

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

    def _allowed_with_db(
        self,
        db: sqlite3.Connection,
        selection: list[str] | None = None,
        conversation: str | None = None,
        *,
        actor: str | None = None,
        namespace: str | None = None,
        required_capability: str = "read",
    ) -> list[str]:
        read_json_fn = _facade_attr("read_json", read_json)
        caps = allowed_capabilities(required_capability)
        cap_marks = ",".join("?" for _ in caps)
        if namespace is not None:
            if actor is None:
                return []
            rows = db.execute(
                "SELECT b.source FROM bindings b JOIN sources s ON s.id=b.source "
                "WHERE b.scope=? AND b.enabled=1 AND EXISTS ("
                "SELECT 1 FROM source_acl sa JOIN namespace_members nm "
                "ON nm.namespace=sa.namespace "
                f"WHERE sa.source=b.source AND sa.namespace=? AND nm.actor=? "
                f"AND sa.capability IN ({cap_marks}))",
                (self.scope, namespace, actor, *caps),
            ).fetchall()
        elif actor is not None:
            rows = db.execute(
                "SELECT b.source FROM bindings b JOIN sources s ON s.id=b.source "
                "WHERE b.scope=? AND b.enabled=1 AND ("
                "EXISTS (SELECT 1 FROM source_acl sa JOIN namespace_members nm "
                "ON nm.namespace=sa.namespace "
                f"WHERE sa.source=b.source AND nm.actor=? AND sa.capability IN ({cap_marks})) "
                "OR EXISTS (SELECT 1 FROM source_acl sa "
                f"WHERE sa.source=b.source AND sa.classification='public' "
                f"AND sa.capability IN ({cap_marks})) "
                "OR (NOT EXISTS (SELECT 1 FROM restricted_sources rs WHERE rs.source=b.source) "
                "AND NOT EXISTS (SELECT 1 FROM source_acl sa WHERE sa.source=b.source)))",
                (self.scope, actor, *caps, *caps),
            ).fetchall()
        else:
            rows = db.execute(
                "SELECT b.source FROM bindings b JOIN sources s ON s.id=b.source "
                "WHERE b.scope=? AND b.enabled=1 AND ("
                "(NOT EXISTS (SELECT 1 FROM restricted_sources rs WHERE rs.source=b.source) "
                "AND NOT EXISTS (SELECT 1 FROM source_acl sa WHERE sa.source=b.source)) "
                "OR EXISTS (SELECT 1 FROM source_acl sa "
                f"WHERE sa.source=b.source AND sa.classification='public' "
                f"AND sa.capability IN ({cap_marks})))",
                (self.scope, *caps),
            ).fetchall()
        available = {row["source"] for row in rows}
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

    def allowed(
        self,
        selection: list[str] | None = None,
        conversation: str | None = None,
        *,
        db: sqlite3.Connection | None = None,
        actor: str | None = None,
        namespace: str | None = None,
        required_capability: str = "read",
    ) -> list[str]:
        if db is not None:
            return self._allowed_with_db(
                db,
                selection,
                conversation,
                actor=actor,
                namespace=namespace,
                required_capability=required_capability,
            )
        with self.db() as conn:
            return self._allowed_with_db(
                conn,
                selection,
                conversation,
                actor=actor,
                namespace=namespace,
                required_capability=required_capability,
            )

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

    def _set_state(
        self,
        source: str,
        *,
        db: sqlite3.Connection | None = None,
        **values: Any,
    ) -> None:
        sql = "UPDATE sources SET " + ",".join(f"{key}=?" for key in values) + " WHERE id=?"
        params = (*values.values(), source)
        if db is not None:
            db.execute(sql, params)
            return
        with self.db() as conn:
            conn.execute(sql, params)

    @staticmethod
    def _delete_search_rows(db: sqlite3.Connection, document: str) -> None:
        tokens_fn = _facade_attr("tokens", tokens)
        rows = db.execute(
            "SELECT p.id, d.source, d.title, d.path, p.text "
            "FROM passages p LEFT JOIN documents d ON d.id=p.document "
            "WHERE p.document=?",
            (document,),
        ).fetchall()
        if not rows:
            return
        source_id = rows[0]["source"]
        ns_rows = (
            db.execute("SELECT namespace FROM source_acl WHERE source=?", (source_id,)).fetchall()
            if source_id
            else []
        )
        is_restricted = bool(
            source_id
            and db.execute(
                "SELECT 1 FROM restricted_sources WHERE source=? LIMIT 1", (source_id,)
            ).fetchone()
        )
        if ns_rows:
            for ns in ns_rows:
                delete_fts_rows(db, namespace_fts_table(ns["namespace"]), rows, tokens_fn)
        if not ns_rows and not is_restricted:
            delete_fts_rows(db, "search", rows, tokens_fn)

    @classmethod
    def _deactivate_document(cls, db: sqlite3.Connection, document: str) -> None:
        cls._delete_search_rows(db, document)
        db.execute("DELETE FROM passages WHERE document=?", (document,))
        db.execute("UPDATE documents SET active=0 WHERE id=?", (document,))

    @classmethod
    def _purge(cls, db: sqlite3.Connection, document: str) -> None:
        cls._delete_search_rows(db, document)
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
        chunk = result["chunk"]
        chunk_end = result.get("chunk_end")
        span = (
            f"{chunk}-{chunk_end}" if chunk_end is not None and chunk_end != chunk else str(chunk)
        )
        dispatch_put(
            target / f"{result['id']}-{result['revision'][:12]}-{span}.json",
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


    def _collect_pinned_receipts(self) -> set[tuple[str, str]]:
        """Collect (document, revision) pairs pinned by turn receipts or frozen study refs."""
        pinned: set[tuple[str, str]] = set()
        roots: list[Path] = []
        seen_roots: set[Path] = set()
        candidates = [self.workspace.projects_root, self.runs_root / "projects"]
        workspaces_dir = self.runs_root / "workspaces"
        if workspaces_dir.is_dir() and not workspaces_dir.is_symlink():
            for child in workspaces_dir.iterdir():
                if child.is_dir() and not child.is_symlink():
                    candidates.append(child / "projects")
        for root in candidates:
            if not root.is_dir() or root.is_symlink():
                continue
            resolved = root.resolve()
            if resolved not in seen_roots:
                seen_roots.add(resolved)
                roots.append(resolved)

        def _record_item(item: Any) -> None:
            if isinstance(item, dict):
                doc_id, rev = item.get("id"), item.get("revision")
                if isinstance(doc_id, str) and isinstance(rev, str) and doc_id and rev:
                    pinned.add((doc_id, rev))

        for root in roots:
            for path in root.glob("*/turns/*/knowledge-context/*.json"):
                if path.is_symlink() or not path.resolve().is_relative_to(root):
                    continue
                with suppress(OSError, ValueError, TypeError):
                    _record_item(json.loads(path.read_text(encoding="utf-8")))
            for ref_path in root.glob("*/study-context/references.json"):
                if ref_path.is_symlink() or not ref_path.resolve().is_relative_to(root):
                    continue
                with suppress(OSError, ValueError, TypeError):
                    data = json.loads(ref_path.read_text(encoding="utf-8"))
                    if isinstance(data, dict) and isinstance(data.get("sources"), list):
                        for item in data["sources"]:
                            _record_item(item)
            for proj_path in root.glob("*/project.json"):
                if proj_path.is_symlink() or not proj_path.resolve().is_relative_to(root):
                    continue
                with suppress(OSError, ValueError, TypeError):
                    record = json.loads(proj_path.read_text(encoding="utf-8"))
                    for study in record.get("studies", ()) if isinstance(record, dict) else ():
                        if not isinstance(study, dict):
                            continue
                        s_path = Path(str(study.get("path", "")))
                        if (
                            not s_path.is_absolute()
                            or s_path.is_symlink()
                            or not s_path.resolve().is_relative_to(self.runs_root)
                        ):
                            continue
                        for rel in (
                            "references.json",
                            "research/project_context/knowledge/references.json",
                        ):
                            r_file = s_path / rel
                            if r_file.is_file() and not r_file.is_symlink():
                                with suppress(OSError, ValueError, TypeError):
                                    data = json.loads(r_file.read_text(encoding="utf-8"))
                                    if isinstance(data, dict) and isinstance(
                                        data.get("sources"), list
                                    ):
                                        for item in data["sources"]:
                                            _record_item(item)
        return pinned

    def prune_versions(
        self,
        keep_latest: int = 3,
        *,
        prune_inactive: bool = False,
        vacuum: bool = False,
        actor: str | None = None,
    ) -> dict[str, Any]:
        """Retention GC for versions table; preserves active docs, receipts, and latest N."""
        if isinstance(keep_latest, bool) or int(keep_latest) < 1:
            raise ValueError("keep_latest must be an integer >= 1")
        keep_n = int(keep_latest)
        pinned = self._collect_pinned_receipts()
        pruned = 0
        retained = 0
        pinned_retained = 0
        docs_checked = 0
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            active_revs = {
                str(r["id"]): str(r["revision"])
                for r in db.execute("SELECT id, revision FROM documents WHERE active=1")
            }
            published_revs = {
                (str(r["source_document"]), str(r["source_revision"]))
                for r in db.execute(
                    "SELECT source_document, source_revision FROM published_documents "
                    "WHERE revoked=0"
                )
            }
            by_doc: dict[str, list[tuple[float, int, str]]] = {}
            for row in db.execute("SELECT rowid, document, revision, content FROM versions"):
                indexed_at = 0.0
                with suppress(OSError, ValueError, TypeError, zlib.error):
                    parsed = decode_version_content(row["content"])
                    val = parsed.get("indexed_at")
                    if isinstance(val, (int, float)):
                        indexed_at = float(val)
                by_doc.setdefault(str(row["document"]), []).append(
                    (indexed_at, int(row["rowid"]), str(row["revision"]))
                )
            to_delete: list[tuple[str, str]] = []
            for doc_id, entries in by_doc.items():
                docs_checked += 1
                entries.sort(key=lambda item: (item[0], item[1]), reverse=True)
                keep: set[str] = set()
                active_rev = active_revs.get(doc_id)
                if active_rev is not None:
                    keep.add(active_rev)
                for _, _, rev in entries:
                    if (doc_id, rev) in pinned or (doc_id, rev) in published_revs:
                        keep.add(rev)
                        pinned_retained += 1
                if active_rev is not None or not prune_inactive:
                    for _, _, rev in entries[:keep_n]:
                        keep.add(rev)
                for _, _, rev in entries:
                    if rev in keep:
                        retained += 1
                    else:
                        to_delete.append((doc_id, rev))
            if to_delete:
                db.executemany(
                    "DELETE FROM versions WHERE document=? AND revision=?", to_delete
                )
                pruned = len(to_delete)
            if actor is not None:
                self.record_audit(
                    actor=actor,
                    namespace="*",
                    action="prune_versions",
                    outcome="allowed",
                    detail={
                        "keep_latest": keep_n,
                        "prune_inactive": prune_inactive,
                        "pruned_versions": pruned,
                        "retained_versions": retained,
                    },
                    db=db,
                )
        vacuumed = self._safe_vacuum() if (vacuum and pruned > 0) else False
        return {
            "pruned_versions": pruned,
            "retained_versions": retained,
            "pinned_versions": pinned_retained,
            "documents_checked": docs_checked,
            "vacuumed": vacuumed,
        }
