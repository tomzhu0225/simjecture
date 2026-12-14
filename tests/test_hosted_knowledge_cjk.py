"""Regression tests for hosted CJK search, schema migration, and two-phase ranking."""

from __future__ import annotations

import sqlite3
import time
from pathlib import Path

from conjecture_solver.public.deletion import ProjectDeletion
from conjecture_solver.public.knowledge import HostedKnowledge
from conjecture_solver.public.store import SCHEMA_VERSION, Store


def _create_member_and_turn(
    store: Store,
    *,
    github_id: int,
    login: str,
    title: str,
    prompt: str,
    answer: str,
) -> tuple[dict, dict]:
    _, visitor = store.create_visitor(f"10.0.1.{github_id % 250}")
    _, member = store.authorize_identity(visitor["id"], github_id, login, login)
    assert member is not None
    project = store.create_project(member["id"], title)
    job = store.enqueue(member["id"], "interactive", prompt, project=project["id"], daily_jobs=50)
    claimed = store.claim(max_active=8)
    assert claimed is not None and claimed["id"] == job["id"]
    store.update(job["id"], status="completed", finished=time.time(), summary=answer)
    store.finish_project_job(store.job(job["id"]), answer)
    return member, project


def test_hosted_cjk_five_of_five_and_english_queries(tmp_path: Path) -> None:
    store = Store(tmp_path)
    try:
        member, _ = _create_member_and_turn(
            store,
            github_id=701,
            login="plasma_zh",
            title="托卡马克磁重联实验笔记",
            prompt="分析磁重联过程中的电子加速与等离子体不稳定性",
            answer=(
                "在托卡马克磁重联实验中，观测到显著的电子加速和等离子体电流片撕裂。"
                "Magnetic reconnection accelerates electrons and optimizes plasma stability."
            ),
        )
        other, _ = _create_member_and_turn(
            store,
            github_id=702,
            login="other_user",
            title="Other account",
            prompt="Unrelated topic",
            answer="Nothing relevant here.",
        )

        kb = HostedKnowledge(store, member["id"])
        for query in ("磁重联", "电子加速", "托卡马克", "等离子体", "磁重联实验"):
            hits = kb.search(query)["results"]
            assert hits, f"Expected hosted CJK hit for {query!r}"
            assert "磁重联" in hits[0]["title"]

        for query in ("magnetic reconnection", "reconnection", "optimizing", "accelerate"):
            hits = kb.search(query)["results"]
            assert hits, f"Expected hosted English hit for {query!r}"

        other_kb = HostedKnowledge(store, other["id"])
        assert other_kb.search("磁重联")["results"] == []

        with store.connect() as db:
            db.execute("INSERT INTO hosted_search(hosted_search) VALUES('integrity-check')")
    finally:
        store.close()


def test_hosted_v3_database_migrates_and_rebuilds_cjk_search_on_open(tmp_path: Path) -> None:
    # Simulate an existing live v3 database with untokenized hosted_search(title, body).
    store = Store(tmp_path)
    try:
        member, project = _create_member_and_turn(
            store,
            github_id=703,
            login="legacy_zh",
            title="托卡马克实验",
            prompt="记录磁重联与电子加速",
            answer="在托卡马克磁重联实验中检测到等离子体电子加速现象。Magnetic baseline.",
        )
        HostedKnowledge(store, member["id"]).sync()
    finally:
        store.close()

    # Downgrade schema back to legacy v3 layout (no search_title/search_body, raw FTS5).
    conn = sqlite3.connect(tmp_path / "public.sqlite3")
    conn.executescript(
        """
        PRAGMA foreign_keys=OFF;
        DROP TRIGGER IF EXISTS knowledge_insert;
        DROP TRIGGER IF EXISTS knowledge_delete;
        DROP TRIGGER IF EXISTS knowledge_update;
        DROP TABLE IF EXISTS hosted_search;
        CREATE TABLE knowledge_passages_v3(
            id INTEGER PRIMARY KEY, document TEXT NOT NULL,
            project TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
            message INTEGER NOT NULL REFERENCES messages(id) ON DELETE CASCADE,
            revision TEXT NOT NULL, ordinal INTEGER NOT NULL, title TEXT NOT NULL,
            body TEXT NOT NULL, created REAL NOT NULL, indexed REAL NOT NULL,
            UNIQUE(document,ordinal)
        );
        INSERT INTO knowledge_passages_v3
            SELECT id,document,project,message,revision,ordinal,title,body,created,indexed
            FROM knowledge_passages;
        DROP TABLE knowledge_passages;
        ALTER TABLE knowledge_passages_v3 RENAME TO knowledge_passages;
        CREATE INDEX knowledge_project ON knowledge_passages(project,message);
        CREATE VIRTUAL TABLE hosted_search
            USING fts5(title,body,content='knowledge_passages',content_rowid='id');
        CREATE TRIGGER knowledge_insert AFTER INSERT ON knowledge_passages
            BEGIN
                INSERT INTO hosted_search(rowid,title,body) VALUES(new.id,new.title,new.body);
            END;
        CREATE TRIGGER knowledge_delete AFTER DELETE ON knowledge_passages
            BEGIN
                INSERT INTO hosted_search(hosted_search,rowid,title,body)
                VALUES('delete',old.id,old.title,old.body);
            END;
        INSERT INTO hosted_search(hosted_search) VALUES('rebuild');
        PRAGMA user_version = 3;
        """
    )
    # Confirm legacy v3 FTS5 returns 0 hits for CJK bigram query before migration.
    assert (
        conn.execute(
            'SELECT count(*) FROM hosted_search WHERE hosted_search MATCH \'"磁重" AND "重联"\''
        ).fetchone()[0]
        == 0
    )
    conn.close()

    upgraded = Store(tmp_path)
    try:
        with upgraded.connect() as db:
            assert db.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
            cols = {r[1] for r in db.execute("PRAGMA table_info(knowledge_passages)")}
            assert {"search_title", "search_body"} <= cols
            db.execute("INSERT INTO hosted_search(hosted_search) VALUES('integrity-check')")

        kb = HostedKnowledge(upgraded, member["id"])
        for query in ("磁重联", "电子加速", "托卡马克", "等离子体", "磁重联实验", "Magnetic"):
            assert kb.search(query)["results"], f"Expected migrated hit for {query!r}"

        # Deleting the project cascades cleanly through knowledge_delete trigger.
        ProjectDeletion(upgraded).request(project["id"], member["id"])
        with upgraded.connect() as db:
            assert db.execute("SELECT count(*) FROM knowledge_passages").fetchone()[0] == 0
            assert (
                db.execute(
                    "SELECT count(*) FROM hosted_search WHERE hosted_search MATCH '\"磁重\"'"
                ).fetchone()[0]
                == 0
            )
            db.execute("INSERT INTO hosted_search(hosted_search) VALUES('integrity-check')")
    finally:
        upgraded.close()


def test_hosted_two_phase_and_first_skips_noisy_or_for_single_symbol(tmp_path: Path) -> None:
    store = Store(tmp_path)
    try:
        member, exact_project = _create_member_and_turn(
            store,
            github_id=704,
            login="symbol_user",
            title="Galilean PSATD",
            prompt="Check exact symbol",
            answer="Use apply_galilean_psatd_shift to suppress numerical Cherenkov radiation.",
        )
        for idx in range(5):
            project = store.create_project(member["id"], f"Generic shift note {idx}")
            job = store.enqueue(
                member["id"],
                "interactive",
                f"Apply shift {idx}",
                project=project["id"],
                daily_jobs=50,
            )
            claimed = store.claim(max_active=8)
            assert claimed is not None and claimed["id"] == job["id"]
            text = f"We apply a simple phase shift in step {idx}."
            store.update(job["id"], status="completed", finished=time.time(), summary=text)
            store.finish_project_job(store.job(job["id"]), text)

        kb = HostedKnowledge(store, member["id"])
        hits = kb.search("apply_galilean_psatd_shift")["results"]
        assert len(hits) == 1
        assert hits[0]["conversation"] == exact_project["id"]
    finally:
        store.close()


def test_hosted_range_read_outline_and_find_in_doc(tmp_path: Path) -> None:
    store = Store(tmp_path)
    try:
        long_body = (
            "# Summary\n"
            + ("Hall reconnection paragraph line.\n" * 120)
            + "\n## Conclusion\nFinal key_metric_42 result.\n"
        )
        member, _ = _create_member_and_turn(
            store,
            github_id=705,
            login="nav_user",
            title="Long Conversation",
            prompt="Analyze reconnection",
            answer=long_body,
        )
        kb = HostedKnowledge(store, member["id"])
        doc = kb.search("key_metric_42")["results"][0]
        span = kb.read(doc["id"], revision=doc["revision"], chunk=0, chunk_end=5)
        assert span["chunk"] == 0 and span["chunk_end"] >= 1
        assert "key_metric_42" in span["text"]
        outline = kb.outline(doc["id"], revision=doc["revision"])
        assert any("Summary" in e["title"] for e in outline["entries"])
        assert any("Conclusion" in e["title"] for e in outline["entries"])
        found = kb.find_in_doc(doc["id"], r"key_metric_\d+", revision=doc["revision"])
        assert found["matches"] and "key_metric_42" in found["matches"][0]["match"]
    finally:
        store.close()
