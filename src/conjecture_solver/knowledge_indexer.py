"""Source scanning, extraction, revision/chunk indexing, and background sync worker."""

from __future__ import annotations

import fnmatch
import json
import os
import re
import sqlite3
import subprocess
import sys
import threading
import time
import zipfile
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any

from .knowledge_extract import (
    DOCUMENT_SUFFIXES,
    SPECIAL_NAMES,
    TEXT_SUFFIXES,
    chunks,
    document_title,
    extract,
)
from .knowledge_store import (
    MAX_FILE_BYTES,
    MAX_NOTEBOOK_BYTES,
    MAX_TEXT_FILE_BYTES,
    PARSER_VERSION,
    KnowledgeStore,
    _facade_attr,
    digest,
    read_json,
    tokens,
)

EXCLUDED_DIRS = {
    "node_modules",
    "venv",
    "env",
    "site-packages",
    "__pycache__",
    "build",
    "dist",
    "CMakeFiles",
    "vendor",
    "vendors",
    "third_party",
    "third-party",
    "checkpoints",
    "plotfiles",
    "htmlcov",
    "target",
    "lib",
    "lib64",
}
DEFAULT_EXCLUDES = ["**/plt[0-9]*", "**/chk[0-9]*", "**/*_checkpoint*", "**/output.log"]
MAX_FILES = 20_000
SYNC_BATCH_SIZE = 200
_SECRET_NAME_RE = re.compile(
    r"(^|[_.-])(credentials?|secrets?|tokens?|private[-_]key)([_.-]|$)", re.I
)
_SIM_OUTPUT_DIR_RE = re.compile(r"^(plt|chk)\d")


class KnowledgeIndexerMixin(KnowledgeStore):
    """Scanning, extraction, revision/chunk indexing, and background refresh."""

    def refresh(self) -> dict[str, str]:
        threading_mod = _facade_attr("threading", threading)
        with self._thread_lock:
            if not self._thread or not self._thread.is_alive():
                self._thread = threading_mod.Thread(
                    target=self.sync, kwargs={"force": True}, daemon=True
                )
                self._thread.start()
        return {"message": "Refresh queued"}

    def sync(self, *, force: bool = False) -> None:
        time_mod = _facade_attr("time", time)
        for source in self.sources():
            if not source["enabled"] or (not force and time_mod.time() - source["checked"] < 60):
                continue
            # Shared folders may be attached to several workspaces or CLI clients.
            with self._source_lock(source["id"], blocking=False) as acquired:
                if not acquired:
                    continue
                current = self._source(source["id"])
                if not force and time_mod.time() - current["checked"] < 60:
                    continue
                self._sync_source(source)

    def _folder_records(
        self, source: Mapping[str, Any]
    ) -> list[tuple[Path, dict[str, Any] | None]]:
        root = Path(source["path"])
        if not root.is_dir() or root.is_symlink():
            raise ValueError("Source folder is unavailable; previous indexed versions are retained")
        default_excludes = _facade_attr("DEFAULT_EXCLUDES", DEFAULT_EXCLUDES)
        excluded_dirs = _facade_attr("EXCLUDED_DIRS", EXCLUDED_DIRS)
        text_suffixes = _facade_attr("TEXT_SUFFIXES", TEXT_SUFFIXES)
        document_suffixes = _facade_attr("DOCUMENT_SUFFIXES", DOCUMENT_SUFFIXES)
        special_names = _facade_attr("SPECIAL_NAMES", SPECIAL_NAMES)
        max_files = _facade_attr("MAX_FILES", MAX_FILES)
        eligible_suffixes = text_suffixes | document_suffixes
        compiled_patterns = [
            (p, p.rstrip("/") + "/*") for p in (*default_excludes, *source["excludes"])
        ]

        def ignored(path: Path) -> bool:
            relative = path.relative_to(root).as_posix()
            rel_slash = relative + "/"
            name = path.name
            return any(
                fnmatch.fnmatch(relative, p)
                or fnmatch.fnmatch(rel_slash, p)
                or fnmatch.fnmatch(rel_slash, p_dir)
                or fnmatch.fnmatch(name, p)
                for p, p_dir in compiled_patterns
            )

        def fail(error: OSError) -> None:
            raise error

        collected: list[tuple[Path, dict[str, Any] | None]] = []
        for base, dirs, files in os.walk(root, followlinks=False, onerror=fail):
            parent = Path(base)
            dirs[:] = sorted(
                d
                for d in dirs
                if not d.startswith(".")
                and d not in excluded_dirs
                and not (parent / d).is_symlink()
                and not ignored(parent / d)
                and not _SIM_OUTPUT_DIR_RE.match(d)
            )
            for name in sorted(files):
                if name.startswith("."):
                    continue
                path = parent / name
                if path.suffix.lower() not in eligible_suffixes and name not in special_names:
                    continue
                if _SECRET_NAME_RE.search(name):
                    continue
                if path.is_symlink() or ignored(path):
                    continue
                if len(collected) >= max_files:
                    raise ValueError(
                        f"Source exceeds {max_files:,} eligible files; connect a smaller folder"
                    )
                collected.append((path, None))
        return collected

    def _workspace_records(
        self, source: Mapping[str, Any]
    ) -> Iterator[tuple[Path, dict[str, Any] | None]]:
        read_json_fn = _facade_attr("read_json", read_json)
        chunks_fn = _facade_attr("chunks", chunks)
        root = self.workspace.projects_root
        if not root.exists():
            return
        for directory in sorted(root.iterdir()):
            if not directory.is_dir() or directory.is_symlink():
                continue
            record = read_json_fn(directory / "project.json")
            if not record.get("id"):
                continue
            if source["kind"] == "conversations":
                for turn in sorted((directory / "turns").glob("*")):
                    if not turn.is_dir() or turn.is_symlink():
                        continue
                    request = read_json_fn(turn / "request.json")
                    result: dict[str, Any] | None = None
                    events = turn / "events.jsonl"
                    if events.is_file() and not events.is_symlink():
                        # Results are public events, not provider/private session memory.
                        with events.open("rb") as stream:
                            stream.seek(max(0, events.stat().st_size - 1024**2))
                            for line in stream:
                                try:
                                    event = json.loads(line)
                                    if isinstance(event, dict) and event.get("type") == "result":
                                        result = event
                                except (ValueError, UnicodeDecodeError):
                                    continue
                    if not request.get("message") or not result:
                        continue
                    answer = result.get("result", "")
                    if not isinstance(answer, str):
                        answer = json.dumps(answer, ensure_ascii=False)
                    text = "User:\n" + request["message"] + "\n\nAssistant:\n" + answer
                    yield (
                        turn / "request.json",
                        {
                            "title": record["name"],
                            "kind": "conversations",
                            "sections": list(chunks_fn(text[:500_000], f"Turn {turn.name}")),
                            "conversation": record["id"],
                            "turn": turn.name,
                            "created_at": request.get("created_at"),
                            "warning": "",
                        },
                    )
            else:
                for study in record.get("studies", []):
                    path = Path(study.get("path", ""))
                    if (
                        not path.is_absolute()
                        or not path.resolve().is_relative_to(self.runs_root)
                        or path.is_symlink()
                    ):
                        continue
                    for name in (
                        "research_report.json",
                        "STUDY_LEDGER.md",
                        "RESULTS_INDEX.md",
                        "research/RESULTS.md",
                    ):
                        file = path / name
                        if (
                            file.is_file()
                            and not file.is_symlink()
                            and file.resolve().is_relative_to(path)
                        ):
                            with file.open(errors="replace") as stream:
                                content = stream.read(500_000)
                            yield (
                                file,
                                {
                                    "title": f"{record['name']} · {file.stem}",
                                    "kind": "studies",
                                    "sections": list(chunks_fn(content)),
                                    "conversation": record["id"],
                                    "campaign": study.get("campaign"),
                                    "warning": "",
                                },
                            )

    def _extract_folder_document(
        self,
        path: Path,
        revision: str,
        *,
        db: sqlite3.Connection | None = None,
    ) -> dict[str, Any]:
        document_suffixes = _facade_attr("DOCUMENT_SUFFIXES", DOCUMENT_SUFFIXES)
        document_title_fn = _facade_attr("document_title", document_title)
        extract_fn = _facade_attr("extract", extract)
        subprocess_mod = _facade_attr("subprocess", subprocess)
        if db is not None:
            cached = db.execute(
                "SELECT content FROM versions WHERE revision=? LIMIT 1", (revision,)
            ).fetchone()
        else:
            with self.db() as conn:
                cached = conn.execute(
                    "SELECT content FROM versions WHERE revision=? LIMIT 1", (revision,)
                ).fetchone()
        if cached:
            prepared: dict[str, Any] = json.loads(cached["content"])
            prepared["title"] = document_title_fn(path, prepared["sections"])
            return prepared
        if path.suffix.lower() in document_suffixes:
            # Never hold a SQLite write lock across an external parser subprocess.
            if db is not None and db.in_transaction:
                db.commit()
            process = subprocess_mod.run(
                [
                    sys.executable,
                    "-m",
                    "conjecture_solver.knowledge_extract",
                    str(path),
                ],
                capture_output=True,
                text=True,
                timeout=35,
            )
            try:
                parsed = json.loads(process.stdout)
            except ValueError:
                raise ValueError("Document parser exceeded its resource limit") from None
            if not isinstance(parsed, dict):
                raise ValueError("Document extraction failed")
            if process.returncode or parsed.get("error"):
                raise ValueError(str(parsed.get("error", "Document extraction failed")))
            return parsed
        return dict(extract_fn(path))

    def _finalize_sync(
        self,
        source: Mapping[str, Any],
        key: str,
        seen: set[str],
        issues: list[dict[str, str]],
        complete: bool,
        *,
        db: sqlite3.Connection | None = None,
    ) -> None:
        time_mod = _facade_attr("time", time)

        def _finish(conn: sqlite3.Connection) -> None:
            now = time_mod.time()
            if complete:
                for row in conn.execute(
                    "SELECT id FROM documents WHERE source=? AND active=1", (key,)
                ).fetchall():
                    if row["id"] not in seen:
                        if source["kind"] in {"conversations", "studies"}:
                            # Deleting a conversation must also erase its derived memories.
                            self._purge(conn, row["id"])
                        else:
                            self._deactivate_document(conn, row["id"])
                self._set_state(
                    key,
                    db=conn,
                    state="attention" if issues else "ready",
                    indexed=now,
                    checked=now,
                    progress=len(seen),
                    issues=json.dumps(issues[:30]),
                )
            else:
                self._set_state(
                    key,
                    db=conn,
                    checked=now,
                    progress=len(seen),
                    issues=json.dumps(issues[:30]),
                )

        if db is not None:
            _finish(db)
            return
        with self.db() as conn:
            _finish(conn)

    def _sync_source(self, source: Mapping[str, Any]) -> None:
        time_mod = _facade_attr("time", time)
        digest_fn = _facade_attr("digest", digest)
        parser_version = _facade_attr("PARSER_VERSION", PARSER_VERSION)
        max_file_bytes = _facade_attr("MAX_FILE_BYTES", MAX_FILE_BYTES)
        max_text_file_bytes = _facade_attr("MAX_TEXT_FILE_BYTES", MAX_TEXT_FILE_BYTES)
        max_notebook_bytes = _facade_attr("MAX_NOTEBOOK_BYTES", MAX_NOTEBOOK_BYTES)
        document_suffixes = _facade_attr("DOCUMENT_SUFFIXES", DOCUMENT_SUFFIXES)
        key, now = source["id"], time_mod.time()
        seen: set[str] = set()
        issues: list[dict[str, str]] = []
        complete = False
        with self.db() as db:
            self._set_state(key, db=db, state="indexing", checked=now, error="", progress=0)
            db.commit()
            pending_writes = 0

            def flush_if_needed() -> None:
                nonlocal pending_writes
                if pending_writes >= SYNC_BATCH_SIZE:
                    self._set_state(
                        key, db=db, progress=len(seen), issues=json.dumps(issues[:30])
                    )
                    db.commit()
                    pending_writes = 0

            try:
                records = (
                    self._folder_records(source)
                    if source["kind"] == "folder"
                    else self._workspace_records(source)
                )
                existing: dict[str, dict[str, Any]] = {
                    row["path"]: dict(row)
                    for row in db.execute("SELECT * FROM documents WHERE source=?", (key,))
                }
                existing_by_revision: dict[str, list[dict[str, Any]]] = {}
                for existing_row in existing.values():
                    existing_by_revision.setdefault(existing_row["revision"], []).append(
                        existing_row
                    )
                for path, prepared in records:
                    relative = (
                        str(path.relative_to(Path(source["path"])))
                        if source["kind"] != "studies"
                        else str(path.relative_to(self.runs_root))
                    )
                    document = digest_fn(key + ":" + relative)[:32]
                    seen.add(document)
                    previous = existing.get(relative)
                    try:
                        stat = path.stat()
                        if prepared is not None:
                            revision = digest_fn(
                                json.dumps(prepared, sort_keys=True) + parser_version
                            )
                            stamp = revision + ":" + parser_version
                        else:
                            revision = ""
                            stamp = f"{stat.st_mtime_ns}:{stat.st_size}:{parser_version}"
                        if previous and previous["stamp"] == stamp and previous["active"]:
                            warning = json.loads(previous["metadata"]).get("warning")
                            if warning and source["kind"] == "folder":
                                issues.append({"path": relative, "message": warning})
                            continue
                        suffix = path.suffix.lower()
                        size_limit = (
                            max_file_bytes
                            if suffix in document_suffixes
                            else min(max_file_bytes, max_notebook_bytes)
                            if suffix == ".ipynb"
                            else max_text_file_bytes
                        )
                        if stat.st_size > size_limit:
                            raise ValueError("File exceeds the indexing size limit")
                        if prepared is None:
                            source_root = Path(source["path"])
                            if not path.resolve().is_relative_to(source_root) or path.is_symlink():
                                raise ValueError("File moved outside the source")
                            source_sha256 = digest_fn(path.read_bytes())
                            revision = digest_fn(
                                source_sha256 + ":" + suffix + ":" + parser_version
                            )
                            if previous is None:
                                moved = [
                                    old
                                    for old in existing_by_revision.get(revision, ())
                                    if not (source_root / old["path"]).exists()
                                ]
                                if len(moved) == 1:
                                    seen.discard(document)
                                    previous = moved[0]
                                    document = previous["id"]
                                    seen.add(document)
                            if (
                                previous
                                and previous["path"] == relative
                                and previous["revision"] == revision
                                and previous["active"]
                                and previous["stamp"].endswith(":" + parser_version)
                            ):
                                db.execute(
                                    "UPDATE documents SET stamp=? WHERE id=?", (stamp, document)
                                )
                                pending_writes += 1
                                flush_if_needed()
                                continue
                            prepared = self._extract_folder_document(path, revision, db=db)
                            prepared["source_sha256"] = source_sha256
                            after = path.stat()
                            if (stat.st_mtime_ns, stat.st_size) != (
                                after.st_mtime_ns,
                                after.st_size,
                            ):
                                raise ValueError("File is still changing; it will be retried")
                        self._store(document, key, relative, revision, stamp, prepared, db=db)
                        pending_writes += 1
                        if prepared.get("warning") and source["kind"] == "folder":
                            issues.append({"path": relative, "message": prepared["warning"]})
                    except (
                        OSError,
                        ValueError,
                        subprocess.TimeoutExpired,
                        KeyError,
                        zipfile.BadZipFile,
                    ) as error:
                        issues.append({"path": relative, "message": str(error)[:300]})
                        # Never silently serve an old extraction as the current file.
                        self._deactivate_document(db, document)
                        pending_writes += 1
                    flush_if_needed()
                complete = True
            except (OSError, ValueError) as error:
                if db.in_transaction:
                    db.rollback()
                self._set_state(key, db=db, state="unavailable", error=str(error)[:500])
            finally:
                self._finalize_sync(source, key, seen, issues, complete, db=db)
                db.commit()

    def _store(
        self,
        document: str,
        source: str,
        path: str,
        revision: str,
        stamp: str,
        parsed: dict[str, Any],
        *,
        db: sqlite3.Connection | None = None,
    ) -> None:
        time_mod = _facade_attr("time", time)
        tokens_fn = _facade_attr("tokens", tokens)
        now = time_mod.time()
        parsed = parsed | {"indexed_at": now}
        metadata = {k: v for k, v in parsed.items() if k != "sections"}
        title_tokens = " ".join(tokens_fn(parsed["title"]))
        path_tokens = " ".join(tokens_fn(path))

        def _write(conn: sqlite3.Connection) -> None:
            for row in conn.execute(
                "SELECT id FROM passages WHERE document=?", (document,)
            ).fetchall():
                conn.execute("DELETE FROM search WHERE rowid=?", (row["id"],))
            conn.execute("DELETE FROM passages WHERE document=?", (document,))
            conn.execute(
                "INSERT OR IGNORE INTO versions VALUES(?,?,?)",
                (document, revision, json.dumps(parsed, ensure_ascii=False)),
            )
            conn.execute(
                """
                INSERT INTO documents VALUES(?,?,?,?,?,?,?,?,1,?)
                ON CONFLICT(id) DO UPDATE SET path=excluded.path,title=excluded.title,
                kind=excluded.kind,revision=excluded.revision,
                stamp=excluded.stamp,indexed=excluded.indexed,active=1,metadata=excluded.metadata
            """,
                (
                    document,
                    source,
                    path,
                    parsed["title"],
                    parsed["kind"],
                    revision,
                    stamp,
                    now,
                    json.dumps(metadata),
                ),
            )
            for number, section in enumerate(parsed["sections"]):
                cursor = conn.execute(
                    "INSERT INTO passages(document,ordinal,location,text) VALUES(?,?,?,?)",
                    (document, number, section["location"], section["text"]),
                )
                conn.execute(
                    "INSERT INTO search(rowid,title,path,body) VALUES(?,?,?,?)",
                    (
                        cursor.lastrowid,
                        title_tokens,
                        path_tokens,
                        " ".join(tokens_fn(section["text"])),
                    ),
                )

        if db is not None:
            _write(db)
            return
        with self.db() as conn:
            _write(conn)
