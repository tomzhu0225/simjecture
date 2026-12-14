"""Multi-subgroup namespace RBAC, opt-in SHA-256 publishing, and hash-chained audit log."""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import time
from collections.abc import Iterable, Mapping
from typing import Any

GENESIS_AUDIT_HASH = "0" * 64
VALID_ROLES = frozenset({"pi_admin", "subgroup_lead", "member", "collaborator", "auditor"})
VALID_CLASSIFICATIONS = frozenset({"private", "subgroup", "lab", "public"})
VALID_CAPABILITIES = frozenset({"read", "download", "publish", "admin"})
CAPABILITY_RANK: dict[str, int] = {"read": 1, "download": 2, "publish": 3, "admin": 4}
_NAMESPACE_ID_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._:-]{0,63}$")
_PRIVATE_KEY_RE = re.compile(r"-----BEGIN (?:RSA |EC |DSA |OPENSSH )?PRIVATE KEY-----")
_SECRET_PATH_RE = re.compile(
    r"(^|[_.-])(credentials?|secrets?|tokens?|private[-_]key)([_.-]|$)", re.I
)

RBAC_SCHEMA_STATEMENTS: tuple[str, ...] = (
    """CREATE TABLE IF NOT EXISTS namespaces(
        id TEXT PRIMARY KEY,
        name TEXT NOT NULL,
        classification TEXT NOT NULL DEFAULT 'subgroup',
        created REAL NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS namespace_members(
        namespace TEXT NOT NULL,
        actor TEXT NOT NULL,
        role TEXT NOT NULL DEFAULT 'member',
        granted_by TEXT NOT NULL DEFAULT '',
        granted_at REAL NOT NULL,
        PRIMARY KEY(namespace,actor))""",
    "CREATE INDEX IF NOT EXISTS namespace_members_actor ON namespace_members(actor)",
    """CREATE TABLE IF NOT EXISTS source_acl(
        source TEXT NOT NULL,
        namespace TEXT NOT NULL,
        capability TEXT NOT NULL DEFAULT 'download',
        classification TEXT NOT NULL DEFAULT 'subgroup',
        granted_by TEXT NOT NULL DEFAULT '',
        granted_at REAL NOT NULL,
        PRIMARY KEY(source,namespace))""",
    "CREATE INDEX IF NOT EXISTS source_acl_namespace ON source_acl(namespace)",
    "CREATE TABLE IF NOT EXISTS restricted_sources(source TEXT PRIMARY KEY)",
    """CREATE TABLE IF NOT EXISTS published_documents(
        id TEXT PRIMARY KEY,
        source_document TEXT NOT NULL,
        source_revision TEXT NOT NULL,
        source_sha256 TEXT NOT NULL,
        target_namespace TEXT NOT NULL,
        target_source TEXT NOT NULL,
        published_by TEXT NOT NULL,
        published_at REAL NOT NULL,
        opt_in_confirmed INTEGER NOT NULL DEFAULT 1,
        classification TEXT NOT NULL DEFAULT 'subgroup',
        revoked INTEGER NOT NULL DEFAULT 0)""",
    """CREATE TABLE IF NOT EXISTS knowledge_audit_log(
        seq INTEGER PRIMARY KEY,
        timestamp REAL NOT NULL,
        actor TEXT NOT NULL,
        namespace TEXT NOT NULL,
        action TEXT NOT NULL,
        document_id TEXT NOT NULL DEFAULT '',
        revision TEXT NOT NULL DEFAULT '',
        outcome TEXT NOT NULL,
        detail TEXT NOT NULL DEFAULT '{}',
        prev_hash TEXT NOT NULL,
        entry_hash TEXT NOT NULL)""",
    """CREATE TRIGGER IF NOT EXISTS knowledge_audit_no_update
        BEFORE UPDATE ON knowledge_audit_log
        BEGIN
            SELECT RAISE(ABORT, 'knowledge_audit_log is append-only');
        END""",
    """CREATE TRIGGER IF NOT EXISTS knowledge_audit_no_delete
        BEFORE DELETE ON knowledge_audit_log
        BEGIN
            SELECT RAISE(ABORT, 'knowledge_audit_log is append-only');
        END""",
)


def _sha256_hex(value: str | bytes) -> str:
    return hashlib.sha256(value.encode("utf-8") if isinstance(value, str) else value).hexdigest()


def validate_namespace_id(namespace: str) -> str:
    if not isinstance(namespace, str) or not _NAMESPACE_ID_RE.fullmatch(namespace):
        raise ValueError("Invalid namespace identifier")
    return namespace


def validate_actor(actor: str) -> str:
    if not isinstance(actor, str) or not actor.strip() or len(actor) > 128:
        raise ValueError("Invalid actor identifier")
    return actor.strip()


def capability_satisfies(granted: str, required: str) -> bool:
    return CAPABILITY_RANK.get(granted, 0) >= CAPABILITY_RANK.get(required, 99)


def allowed_capabilities(required: str) -> tuple[str, ...]:
    min_rank = CAPABILITY_RANK.get(required, 99)
    return tuple(cap for cap, rank in CAPABILITY_RANK.items() if rank >= min_rank)


def can_publish_role(role: str, classification: str) -> bool:
    if role in {"pi_admin", "subgroup_lead"}:
        return True
    return role == "member" and classification in {"private", "subgroup"}


def namespace_fts_table(namespace: str) -> str:
    validate_namespace_id(namespace)
    return "search_ns_" + _sha256_hex(namespace)[:16]


def contentless_fts_sql(table_name: str) -> str:
    return (
        f"CREATE VIRTUAL TABLE IF NOT EXISTS {table_name} USING fts5("
        "title,path,body,content='',tokenize=\"porter unicode61 tokenchars '_'\")"
    )


def table_is_contentless(db: sqlite3.Connection, table_name: str) -> tuple[bool, bool]:
    """Return (is_contentless, has_contentless_delete) for an FTS5 virtual table."""
    row = db.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (table_name,)
    ).fetchone()
    sql = (row[0] or "").lower().replace(" ", "") if row else ""
    is_contentless = "content=''" in sql or 'content=""' in sql
    has_delete = "contentless_delete=1" in sql
    return is_contentless, has_delete


def fts_table_exists(db: sqlite3.Connection, table_name: str) -> bool:
    return (
        db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table_name,)
        ).fetchone()
        is not None
    )


def delete_fts_rows(
    db: sqlite3.Connection,
    table_name: str,
    rows: Iterable[Mapping[str, Any]],
    tokens_fn: Any,
) -> None:
    """Remove passage rows from either a contentless or contentful FTS5 table."""
    materialized = list(rows)
    if not materialized or not fts_table_exists(db, table_name):
        return
    is_contentless, has_delete = table_is_contentless(db, table_name)
    if is_contentless and not has_delete:
        db.executemany(
            f"INSERT INTO {table_name}({table_name},rowid,title,path,body) "
            "VALUES('delete',?,?,?,?)",
            (
                (
                    row["id"],
                    " ".join(tokens_fn(row["title"] or "")),
                    " ".join(tokens_fn(row["path"] or "")),
                    " ".join(tokens_fn(row["text"] or "")),
                )
                for row in materialized
            ),
        )
    else:
        db.executemany(
            f"DELETE FROM {table_name} WHERE rowid=?",
            ((row["id"],) for row in materialized),
        )


def compute_audit_hash(
    *,
    seq: int,
    timestamp: float,
    actor: str,
    namespace: str,
    action: str,
    document_id: str,
    revision: str,
    outcome: str,
    detail: str,
    prev_hash: str,
) -> str:
    payload = json.dumps(
        {
            "seq": seq,
            "timestamp": timestamp,
            "actor": actor,
            "namespace": namespace,
            "action": action,
            "document_id": document_id,
            "revision": revision,
            "outcome": outcome,
            "detail": detail,
            "prev_hash": prev_hash,
        },
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )
    return _sha256_hex(payload)


def append_audit_entry(
    db: sqlite3.Connection,
    *,
    actor: str,
    namespace: str,
    action: str,
    outcome: str,
    document_id: str = "",
    revision: str = "",
    detail: Mapping[str, Any] | None = None,
    timestamp: float | None = None,
) -> dict[str, Any]:
    """Append one hash-chained entry to knowledge_audit_log inside the active connection."""
    ts = float(time.time() if timestamp is None else timestamp)
    detail_json = json.dumps(
        detail or {}, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    )
    last = db.execute(
        "SELECT seq, entry_hash FROM knowledge_audit_log ORDER BY seq DESC LIMIT 1"
    ).fetchone()
    next_seq = (int(last["seq"]) + 1) if last else 1
    prev_hash = str(last["entry_hash"]) if last else GENESIS_AUDIT_HASH
    entry_hash = compute_audit_hash(
        seq=next_seq,
        timestamp=ts,
        actor=actor,
        namespace=namespace,
        action=action,
        document_id=document_id,
        revision=revision,
        outcome=outcome,
        detail=detail_json,
        prev_hash=prev_hash,
    )
    db.execute(
        "INSERT INTO knowledge_audit_log("
        "seq,timestamp,actor,namespace,action,document_id,revision,outcome,detail,"
        "prev_hash,entry_hash) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
        (
            next_seq,
            ts,
            actor,
            namespace,
            action,
            document_id,
            revision,
            outcome,
            detail_json,
            prev_hash,
            entry_hash,
        ),
    )
    return {
        "seq": next_seq,
        "timestamp": ts,
        "actor": actor,
        "namespace": namespace,
        "action": action,
        "document_id": document_id,
        "revision": revision,
        "outcome": outcome,
        "detail": detail or {},
        "prev_hash": prev_hash,
        "entry_hash": entry_hash,
    }


def verify_audit_chain(db: sqlite3.Connection) -> dict[str, Any]:
    """Verify full sequence continuity and SHA-256 hash chain over knowledge_audit_log."""
    rows = db.execute(
        "SELECT seq,timestamp,actor,namespace,action,document_id,revision,outcome,detail,"
        "prev_hash,entry_hash FROM knowledge_audit_log ORDER BY seq ASC"
    ).fetchall()
    expected_seq = 1
    expected_prev = GENESIS_AUDIT_HASH
    errors: list[dict[str, Any]] = []
    head_hash = GENESIS_AUDIT_HASH
    for row in rows:
        seq = int(row["seq"])
        if seq != expected_seq:
            errors.append(
                {"seq": seq, "reason": f"sequence gap: expected {expected_seq}, got {seq}"}
            )
            expected_seq = seq
        if row["prev_hash"] != expected_prev:
            errors.append({"seq": seq, "reason": "prev_hash mismatch (broken chain link)"})
        recomputed = compute_audit_hash(
            seq=seq,
            timestamp=float(row["timestamp"]),
            actor=str(row["actor"]),
            namespace=str(row["namespace"]),
            action=str(row["action"]),
            document_id=str(row["document_id"]),
            revision=str(row["revision"]),
            outcome=str(row["outcome"]),
            detail=str(row["detail"]),
            prev_hash=str(row["prev_hash"]),
        )
        if recomputed != row["entry_hash"]:
            errors.append({"seq": seq, "reason": "entry_hash mismatch (row tampered)"})
        expected_prev = str(row["entry_hash"])
        head_hash = expected_prev
        expected_seq += 1
    return {
        "valid": not errors,
        "entries": len(rows),
        "head_hash": head_hash,
        "errors": errors,
    }


def check_publish_safety(path: str, sections: Iterable[Mapping[str, Any]]) -> None:
    """Block obvious private keys or secret-named files from accidental publishing."""
    filename = path.rsplit("/", 1)[-1].rsplit("\\", 1)[-1]
    if _SECRET_PATH_RE.search(filename):
        raise ValueError("Refusing to publish a file matching secret naming rules")
    for section in sections:
        if _PRIVATE_KEY_RE.search(str(section.get("text", ""))):
            raise ValueError("Refusing to publish content containing a private key block")


class KnowledgeRbacMixin:
    """Mixin adding namespace RBAC, opt-in publishing, and tamper-evident audit logging."""

    scope: str
    db: Any
    _decode_version: Any
    _encode_version: Any
    _tokens_fn: Any
    _purge: Any
    _allowed_with_db: Any

    def record_audit(
        self,
        *,
        actor: str,
        namespace: str,
        action: str,
        outcome: str,
        document_id: str = "",
        revision: str = "",
        detail: Mapping[str, Any] | None = None,
        db: sqlite3.Connection | None = None,
    ) -> dict[str, Any]:
        if db is not None:
            return append_audit_entry(
                db,
                actor=actor,
                namespace=namespace,
                action=action,
                outcome=outcome,
                document_id=document_id,
                revision=revision,
                detail=detail,
            )
        with self.db() as conn:
            conn.execute("BEGIN IMMEDIATE")
            return append_audit_entry(
                conn,
                actor=actor,
                namespace=namespace,
                action=action,
                outcome=outcome,
                document_id=document_id,
                revision=revision,
                detail=detail,
            )

    def audit_log(
        self,
        *,
        limit: int = 100,
        actor: str | None = None,
        namespace: str | None = None,
        action: str | None = None,
        outcome: str | None = None,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        for col, val in (
            ("actor", actor),
            ("namespace", namespace),
            ("action", action),
            ("outcome", outcome),
        ):
            if val is not None:
                clauses.append(f"{col}=?")
                params.append(val)
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        bounded = max(1, min(1000, int(limit)))
        with self.db() as db:
            rows = db.execute(
                f"SELECT * FROM knowledge_audit_log{where} ORDER BY seq DESC LIMIT ?",
                [*params, bounded],
            ).fetchall()
        return [dict(row) | {"detail": json.loads(row["detail"])} for row in rows]

    def verify_audit_log(self) -> dict[str, Any]:
        with self.db() as db:
            return verify_audit_chain(db)

    def create_namespace(
        self,
        namespace_id: str,
        name: str,
        *,
        classification: str = "subgroup",
        actor: str = "system",
    ) -> dict[str, Any]:
        ns_id = validate_namespace_id(namespace_id)
        if not isinstance(name, str) or not name.strip() or len(name) > 160:
            raise ValueError("Namespace name must be 1 to 160 characters")
        if classification not in VALID_CLASSIFICATIONS:
            raise ValueError("Invalid classification tier")
        now = time.time()
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute(
                "INSERT INTO namespaces(id,name,classification,created) VALUES(?,?,?,?) "
                "ON CONFLICT(id) DO UPDATE SET name=excluded.name,"
                "classification=excluded.classification",
                (ns_id, name.strip(), classification, now),
            )
            db.execute(contentless_fts_sql(namespace_fts_table(ns_id)))
            append_audit_entry(
                db,
                actor=actor,
                namespace=ns_id,
                action="create_namespace",
                outcome="allowed",
                detail={"name": name.strip(), "classification": classification},
            )
            row = db.execute("SELECT * FROM namespaces WHERE id=?", (ns_id,)).fetchone()
        return dict(row)


    def add_namespace_member(
        self,
        namespace_id: str,
        member: str,
        *,
        role: str = "member",
        granted_by: str = "system",
    ) -> dict[str, Any]:
        ns_id = validate_namespace_id(namespace_id)
        actor_id = validate_actor(member)
        if role not in VALID_ROLES:
            raise ValueError("Invalid namespace role")
        now = time.time()
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            if not db.execute("SELECT 1 FROM namespaces WHERE id=?", (ns_id,)).fetchone():
                raise ValueError("Namespace does not exist")
            db.execute(
                "INSERT INTO namespace_members(namespace,actor,role,granted_by,granted_at) "
                "VALUES(?,?,?,?,?) ON CONFLICT(namespace,actor) "
                "DO UPDATE SET role=excluded.role,granted_by=excluded.granted_by,"
                "granted_at=excluded.granted_at",
                (ns_id, actor_id, role, granted_by, now),
            )
            append_audit_entry(
                db,
                actor=granted_by,
                namespace=ns_id,
                action="add_namespace_member",
                outcome="allowed",
                detail={"member": actor_id, "role": role},
            )
            row = db.execute(
                "SELECT * FROM namespace_members WHERE namespace=? AND actor=?",
                (ns_id, actor_id),
            ).fetchone()
        return dict(row)

    def remove_namespace_member(
        self, namespace_id: str, member: str, *, actor: str = "system"
    ) -> dict[str, Any]:
        ns_id = validate_namespace_id(namespace_id)
        actor_id = validate_actor(member)
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            cur = db.execute(
                "DELETE FROM namespace_members WHERE namespace=? AND actor=?", (ns_id, actor_id)
            )
            append_audit_entry(
                db,
                actor=actor,
                namespace=ns_id,
                action="remove_namespace_member",
                outcome="allowed",
                detail={"member": actor_id, "removed": cur.rowcount},
            )
        return {"namespace": ns_id, "actor": actor_id, "removed": bool(cur.rowcount)}

    def list_namespaces(self, *, actor: str | None = None) -> list[dict[str, Any]]:
        with self.db() as db:
            if actor is not None:
                rows = db.execute(
                    "SELECT n.*, m.role FROM namespaces n "
                    "JOIN namespace_members m ON m.namespace=n.id "
                    "WHERE m.actor=? ORDER BY n.id",
                    (actor,),
                ).fetchall()
            else:
                rows = db.execute("SELECT * FROM namespaces ORDER BY id").fetchall()
        return [dict(row) for row in rows]

    def grant_source_acl(
        self,
        source_id: str,
        namespace_id: str,
        *,
        capability: str = "download",
        classification: str = "subgroup",
        granted_by: str = "system",
    ) -> dict[str, Any]:
        ns_id = validate_namespace_id(namespace_id)
        if capability not in VALID_CAPABILITIES:
            raise ValueError("Invalid ACL capability")
        if classification not in VALID_CLASSIFICATIONS:
            raise ValueError("Invalid classification tier")
        now = time.time()
        tokens_fn = self._tokens_fn()
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            if not db.execute("SELECT 1 FROM sources WHERE id=?", (source_id,)).fetchone():
                raise ValueError("Source does not exist")
            if not db.execute("SELECT 1 FROM namespaces WHERE id=?", (ns_id,)).fetchone():
                raise ValueError("Namespace does not exist")
            had_any_acl = (
                db.execute("SELECT 1 FROM source_acl WHERE source=? LIMIT 1", (source_id,))
                .fetchone()
                is not None
            )
            was_restricted = (
                db.execute(
                    "SELECT 1 FROM restricted_sources WHERE source=? LIMIT 1", (source_id,)
                ).fetchone()
                is not None
            )
            already_in_ns = (
                db.execute(
                    "SELECT 1 FROM source_acl WHERE source=? AND namespace=?",
                    (source_id, ns_id),
                ).fetchone()
                is not None
            )
            db.execute("INSERT OR IGNORE INTO restricted_sources(source) VALUES(?)", (source_id,))
            db.execute(
                "INSERT INTO source_acl(source,namespace,capability,classification,"
                "granted_by,granted_at) VALUES(?,?,?,?,?,?) "
                "ON CONFLICT(source,namespace) DO UPDATE SET capability=excluded.capability,"
                "classification=excluded.classification,granted_by=excluded.granted_by,"
                "granted_at=excluded.granted_at",
                (source_id, ns_id, capability, classification, granted_by, now),
            )
            ns_table = namespace_fts_table(ns_id)
            db.execute(contentless_fts_sql(ns_table))
            active_rows = db.execute(
                "SELECT p.id, d.title, d.path, p.text "
                "FROM passages p JOIN documents d ON d.id=p.document "
                "WHERE d.source=? AND d.active=1",
                (source_id,),
            ).fetchall()
            if not had_any_acl and not was_restricted and active_rows:
                # Isolate protected source out of un-ACL'd global FTS5 table immediately.
                delete_fts_rows(db, "search", active_rows, tokens_fn)
            if not already_in_ns and active_rows:
                db.executemany(
                    f"INSERT INTO {ns_table}(rowid,title,path,body) VALUES(?,?,?,?)",
                    (
                        (
                            r["id"],
                            " ".join(tokens_fn(r["title"])),
                            " ".join(tokens_fn(r["path"])),
                            " ".join(tokens_fn(r["text"])),
                        )
                        for r in active_rows
                    ),
                )
            append_audit_entry(
                db,
                actor=granted_by,
                namespace=ns_id,
                action="grant_source_acl",
                outcome="allowed",
                detail={
                    "source": source_id,
                    "capability": capability,
                    "classification": classification,
                },
            )
            row = db.execute(
                "SELECT * FROM source_acl WHERE source=? AND namespace=?", (source_id, ns_id)
            ).fetchone()
        return dict(row)


    def revoke_source_acl(
        self, source_id: str, namespace_id: str, *, actor: str = "system"
    ) -> dict[str, Any]:
        ns_id = validate_namespace_id(namespace_id)
        tokens_fn = self._tokens_fn()
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            cur = db.execute(
                "DELETE FROM source_acl WHERE source=? AND namespace=?", (source_id, ns_id)
            )
            if cur.rowcount:
                active_rows = db.execute(
                    "SELECT p.id, d.title, d.path, p.text "
                    "FROM passages p JOIN documents d ON d.id=p.document "
                    "WHERE d.source=? AND d.active=1",
                    (source_id,),
                ).fetchall()
                delete_fts_rows(db, namespace_fts_table(ns_id), active_rows, tokens_fn)
            append_audit_entry(
                db,
                actor=actor,
                namespace=ns_id,
                action="revoke_source_acl",
                outcome="allowed",
                detail={"source": source_id, "removed": cur.rowcount},
            )
        return {"source": source_id, "namespace": ns_id, "removed": bool(cur.rowcount)}

    def publish_document(
        self,
        document: str,
        *,
        target_namespace: str,
        actor: str,
        revision: str | None = None,
        opt_in: bool = False,
        classification: str = "subgroup",
        source_namespace: str | None = None,
    ) -> dict[str, Any]:
        ns_id = validate_namespace_id(target_namespace)
        actor_id = validate_actor(actor)
        if classification not in VALID_CLASSIFICATIONS:
            raise ValueError("Invalid classification tier")
        if opt_in is not True:
            self.record_audit(
                actor=actor_id,
                namespace=ns_id,
                action="publish",
                outcome="denied",
                document_id=document,
                revision=revision or "",
                detail={"reason": "opt_in_required"},
            )
            raise PermissionError("Publishing requires explicit opt_in=True confirmation")
        tokens_fn = self._tokens_fn()
        now = time.time()
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            ns_row = db.execute("SELECT * FROM namespaces WHERE id=?", (ns_id,)).fetchone()
            if not ns_row:
                append_audit_entry(
                    db,
                    actor=actor_id,
                    namespace=ns_id,
                    action="publish",
                    outcome="denied",
                    document_id=document,
                    revision=revision or "",
                    detail={"reason": "target_namespace_missing"},
                )
                db.commit()
                raise ValueError("Target namespace does not exist")
            member = db.execute(
                "SELECT role FROM namespace_members WHERE namespace=? AND actor=?",
                (ns_id, actor_id),
            ).fetchone()
            if not member or not can_publish_role(str(member["role"]), classification):
                append_audit_entry(
                    db,
                    actor=actor_id,
                    namespace=ns_id,
                    action="publish",
                    outcome="denied",
                    document_id=document,
                    revision=revision or "",
                    detail={"reason": "insufficient_publish_role"},
                )
                db.commit()
                raise PermissionError("Actor is not permitted to publish to this namespace")
            allowed_sources = self._allowed_with_db(
                db, actor=actor_id, namespace=source_namespace, required_capability="read"
            )
            doc_row = db.execute("SELECT * FROM documents WHERE id=?", (document,)).fetchone()
            if not doc_row or doc_row["source"] not in allowed_sources:
                append_audit_entry(
                    db,
                    actor=actor_id,
                    namespace=ns_id,
                    action="publish",
                    outcome="denied",
                    document_id=document,
                    revision=revision or "",
                    detail={"reason": "source_document_not_authorized"},
                )
                db.commit()
                raise PermissionError("Actor cannot access source document for publishing")
            source_is_restricted = (
                db.execute(
                    "SELECT 1 FROM restricted_sources WHERE source=? LIMIT 1",
                    (doc_row["source"],),
                ).fetchone()
                is not None
                or db.execute(
                    "SELECT 1 FROM source_acl WHERE source=? LIMIT 1",
                    (doc_row["source"],),
                ).fetchone()
                is not None
            )
            if source_is_restricted:
                dl_caps = allowed_capabilities("download")
                cap_marks = ",".join("?" for _ in dl_caps)
                src_sql = (
                    "SELECT nm.role FROM source_acl sa JOIN namespace_members nm "
                    "ON nm.namespace=sa.namespace "
                    f"WHERE sa.source=? AND nm.actor=? AND sa.capability IN ({cap_marks})"
                )
                src_params: list[Any] = [doc_row["source"], actor_id, *dl_caps]
                if source_namespace is not None:
                    src_sql += " AND sa.namespace=?"
                    src_params.append(source_namespace)
                role_rows = db.execute(src_sql, src_params).fetchall()
                can_export_source = any(
                    can_publish_role(str(r["role"]), classification) for r in role_rows
                )
                if not can_export_source:
                    append_audit_entry(
                        db,
                        actor=actor_id,
                        namespace=ns_id,
                        action="publish",
                        outcome="denied",
                        document_id=document,
                        revision=revision or "",
                        detail={"reason": "source_publish_not_authorized"},
                    )
                    db.commit()
                    raise PermissionError(
                        "Actor is not permitted to publish from this restricted source"
                    )
            if revision is None and not int(doc_row["active"]):
                append_audit_entry(
                    db,
                    actor=actor_id,
                    namespace=ns_id,
                    action="publish",
                    outcome="denied",
                    document_id=document,
                    revision="",
                    detail={"reason": "inactive_document"},
                )
                db.commit()
                raise ValueError("Cannot publish an inactive document without an explicit revision")
            resolved_rev = revision or str(doc_row["revision"])
            ver_row = db.execute(
                "SELECT content FROM versions WHERE document=? AND revision=?",
                (document, resolved_rev),
            ).fetchone()
            if not ver_row:
                raise ValueError("Source revision is not available")
            parsed = self._decode_version(ver_row["content"])
            try:
                check_publish_safety(str(doc_row["path"]), parsed.get("sections", ()))
            except ValueError as err:
                append_audit_entry(
                    db,
                    actor=actor_id,
                    namespace=ns_id,
                    action="publish",
                    outcome="denied",
                    document_id=document,
                    revision=resolved_rev,
                    detail={"reason": "publish_safety_blocked", "error": str(err)},
                )
                db.commit()
                raise
            payload_sha256 = _sha256_hex(
                json.dumps(parsed.get("sections", []), sort_keys=True, separators=(",", ":"))
            )
            source_sha256 = str(parsed.get("source_sha256") or payload_sha256)
            target_source = _sha256_hex("published:" + ns_id)[:24]
            db.execute(
                "INSERT OR IGNORE INTO sources(id,name,path,kind,state,checked,indexed) "
                "VALUES(?,?,?,'published','ready',?,?)",
                (target_source, f"Published · {ns_row['name']}", f"namespace://{ns_id}", now, now),
            )
            db.execute(
                "INSERT OR IGNORE INTO bindings(scope,source,enabled) VALUES(?,?,1)",
                (self.scope, target_source),
            )
            db.execute(
                "INSERT OR IGNORE INTO restricted_sources(source) VALUES(?)", (target_source,)
            )
            db.execute(
                "INSERT INTO source_acl(source,namespace,capability,classification,"
                "granted_by,granted_at) VALUES(?,?,?,?,?,?) "
                "ON CONFLICT(source,namespace) DO UPDATE SET capability=excluded.capability,"
                "classification=excluded.classification",
                (target_source, ns_id, "download", classification, actor_id, now),
            )
            ns_table = namespace_fts_table(ns_id)
            db.execute(contentless_fts_sql(ns_table))
            pub_id = _sha256_hex(f"pub:{ns_id}:{document}:{resolved_rev}")[:32]
            pub_parsed = dict(parsed) | {
                "indexed_at": now,
                "source_sha256": source_sha256,
                "published_by": actor_id,
                "published_at": now,
                "published_from_document": document,
                "published_from_revision": resolved_rev,
                "target_namespace": ns_id,
                "classification": classification,
            }
            pub_meta = {k: v for k, v in pub_parsed.items() if k != "sections"}
            old_rows = db.execute(
                "SELECT p.id, d.title, d.path, p.text "
                "FROM passages p LEFT JOIN documents d ON d.id=p.document WHERE p.document=?",
                (pub_id,),
            ).fetchall()
            delete_fts_rows(db, ns_table, old_rows, tokens_fn)
            db.execute("DELETE FROM passages WHERE document=?", (pub_id,))
            db.execute(
                "INSERT OR REPLACE INTO versions(document,revision,content) VALUES(?,?,?)",
                (pub_id, resolved_rev, self._encode_version(pub_parsed)),
            )
            db.execute(
                "INSERT INTO documents VALUES(?,?,?,?,?,?,?,?,1,?) "
                "ON CONFLICT(id) DO UPDATE SET path=excluded.path,title=excluded.title,"
                "kind=excluded.kind,revision=excluded.revision,stamp=excluded.stamp,"
                "indexed=excluded.indexed,active=1,metadata=excluded.metadata",
                (
                    pub_id,
                    target_source,
                    doc_row["path"],
                    pub_parsed["title"],
                    pub_parsed["kind"],
                    resolved_rev,
                    f"published:{source_sha256}",
                    now,
                    json.dumps(pub_meta),
                ),
            )
            title_toks = " ".join(tokens_fn(pub_parsed["title"]))
            path_toks = " ".join(tokens_fn(str(doc_row["path"])))
            for number, section in enumerate(pub_parsed["sections"]):
                cur = db.execute(
                    "INSERT INTO passages(document,ordinal,location,text) VALUES(?,?,?,?)",
                    (pub_id, number, section["location"], section["text"]),
                )
                db.execute(
                    f"INSERT INTO {ns_table}(rowid,title,path,body) VALUES(?,?,?,?)",
                    (cur.lastrowid, title_toks, path_toks, " ".join(tokens_fn(section["text"]))),
                )
            db.execute(
                "INSERT OR REPLACE INTO published_documents("
                "id,source_document,source_revision,source_sha256,target_namespace,target_source,"
                "published_by,published_at,opt_in_confirmed,classification,revoked) "
                "VALUES(?,?,?,?,?,?,?,?,1,?,0)",
                (
                    pub_id,
                    document,
                    resolved_rev,
                    source_sha256,
                    ns_id,
                    target_source,
                    actor_id,
                    now,
                    classification,
                ),
            )
            append_audit_entry(
                db,
                actor=actor_id,
                namespace=ns_id,
                action="publish",
                outcome="allowed",
                document_id=pub_id,
                revision=resolved_rev,
                detail={
                    "source_document": document,
                    "source_sha256": source_sha256,
                    "classification": classification,
                },
            )
        return {
            "id": pub_id,
            "source_document": document,
            "source_revision": resolved_rev,
            "source_sha256": source_sha256,
            "target_namespace": ns_id,
            "target_source": target_source,
            "published_by": actor_id,
            "classification": classification,
            "opt_in_confirmed": True,
        }


    def revoke_published_document(self, published_id: str, *, actor: str) -> dict[str, Any]:
        actor_id = validate_actor(actor)
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT * FROM published_documents WHERE id=?", (published_id,)
            ).fetchone()
            if not row:
                raise ValueError("Published document not found")
            ns_id = str(row["target_namespace"])
            member = db.execute(
                "SELECT role FROM namespace_members WHERE namespace=? AND actor=?",
                (ns_id, actor_id),
            ).fetchone()
            allowed_revoke = actor_id == row["published_by"] or (
                member is not None and member["role"] in {"pi_admin", "subgroup_lead"}
            )
            if not allowed_revoke:
                append_audit_entry(
                    db,
                    actor=actor_id,
                    namespace=ns_id,
                    action="revoke_publish",
                    outcome="denied",
                    document_id=published_id,
                    revision=str(row["source_revision"]),
                    detail={"reason": "insufficient_revoke_role"},
                )
                db.commit()
                raise PermissionError("Actor is not permitted to revoke this published document")
            self._purge(db, published_id)
            db.execute("UPDATE published_documents SET revoked=1 WHERE id=?", (published_id,))
            append_audit_entry(
                db,
                actor=actor_id,
                namespace=ns_id,
                action="revoke_publish",
                outcome="allowed",
                document_id=published_id,
                revision=str(row["source_revision"]),
                detail={"source_document": row["source_document"]},
            )
        return {"id": published_id, "target_namespace": ns_id, "revoked": True}
