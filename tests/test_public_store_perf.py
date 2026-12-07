"""Performance, pooling, indexing, zero-write, and batching tests for hosted SQLite store."""

from __future__ import annotations

import shutil
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager

import pytest

from conjecture_solver.public.deletion import ProjectDeletion
from conjecture_solver.public.lifecycle import GuestLifecycle
from conjecture_solver.public.organization import Organization
from conjecture_solver.public.store import SCHEMA_VERSION, Store
from conjecture_solver.public.store_db import close_thread_connections


@contextmanager
def trace_sql(store: Store):
    statements: list[str] = []
    with store.connect() as db:
        db.set_trace_callback(statements.append)
    try:
        yield statements
    finally:
        with store.connect() as db:
            db.set_trace_callback(None)


def _write_statements(statements: list[str]) -> list[str]:
    prefixes = ("BEGIN IMMEDIATE", "INSERT", "UPDATE", "DELETE", "CREATE", "ALTER", "DROP")
    return [s for s in statements if s.lstrip().upper().startswith(prefixes)]


def test_thread_local_pool_pragmas_reentrancy_and_file_replacement(tmp_path):
    store = Store(tmp_path)
    try:
        with store.connect() as db1:
            conn_id_1 = id(db1)
            pragmas = {
                name: db1.execute(f"PRAGMA {name}").fetchone()[0]
                for name in (
                    "foreign_keys",
                    "synchronous",
                    "busy_timeout",
                    "cache_size",
                    "temp_store",
                    "mmap_size",
                    "journal_mode",
                    "user_version",
                )
            }
        assert pragmas == {
            "foreign_keys": 1,
            "synchronous": 1,
            "busy_timeout": 5000,
            "cache_size": -32000,
            "temp_store": 2,
            "mmap_size": 268435456,
            "journal_mode": "wal",
            "user_version": SCHEMA_VERSION,
        }
        with store.connect() as db2:
            assert id(db2) == conn_id_1
            assert not db2.in_transaction

        # Nested write transaction uses savepoint and rolls back cleanly without leaks.
        _, visitor = store.create_visitor("10.0.0.1")
        with store.connect(write=True) as outer:
            outer.execute(
                "INSERT INTO projects(id,owner,name,created) VALUES('outer-p',?,'Outer',?)",
                (visitor["id"], time.time()),
            )
            with (
                pytest.raises(RuntimeError, match="inner fail"),
                store.connect(write=True) as inner,
            ):
                assert inner is outer
                inner.execute(
                    "INSERT INTO projects(id,owner,name,created) VALUES('inner-p',?,'Inner',?)",
                    (visitor["id"], time.time()),
                )
                raise RuntimeError("inner fail")
        with store.connect() as db:
            assert not db.in_transaction
            ids = {r[0] for r in db.execute("SELECT id FROM projects")}
            assert ids == {"outer-p"}
    finally:
        store.close()


def test_pool_reopens_cleanly_when_db_file_is_replaced(tmp_path):
    store = Store(tmp_path)
    try:
        _, v1 = store.create_visitor("10.0.0.2")
        with store.connect() as db1:
            old_conn = db1
            old_ino = store.path.stat().st_ino

        # Replace DB file (+ WAL sidecars) on disk with a fresh initialized database at a new inode.
        replacement = tmp_path / "replacement.sqlite3"
        fresh_store = Store(tmp_path / "fresh")
        _, v2 = fresh_store.create_visitor("10.0.0.3")
        fresh_store.close()
        shutil.copy2(tmp_path / "fresh" / "public.sqlite3", replacement)
        for suffix in ("-wal", "-shm"):
            store.path.with_name(store.path.name + suffix).unlink(missing_ok=True)
        replacement.replace(store.path)
        assert store.path.stat().st_ino != old_ino

        with store.connect() as db2:
            assert db2 is not old_conn
            visitor_ids = {r[0] for r in db2.execute("SELECT id FROM visitors")}
        assert visitor_ids == {v2["id"]}
        assert v1["id"] not in visitor_ids
    finally:
        close_thread_connections()


def test_schema_version_fast_path_and_legacy_migration(tmp_path):
    store = Store(tmp_path)
    try:
        with trace_sql(store) as stmts:
            Store(tmp_path)
        assert _write_statements(stmts) == []

        # initialize=False skips schema initialization completely.
        with trace_sql(store) as stmts:
            uninit = Store(tmp_path, initialize=False)
        assert stmts == []
        assert uninit.path == store.path
    finally:
        store.close()

    # Legacy DB missing migrated columns upgrades cleanly before creating all indexes.
    legacy_dir = tmp_path / "legacy"
    legacy_dir.mkdir()
    legacy_db = legacy_dir / "public.sqlite3"
    conn = sqlite3.connect(legacy_db)
    conn.executescript(
        """
        CREATE TABLE visitors (
            id TEXT PRIMARY KEY, token_hash TEXT UNIQUE NOT NULL,
            csrf TEXT NOT NULL, created REAL NOT NULL, ip_hash TEXT NOT NULL);
        CREATE TABLE projects (
            id TEXT PRIMARY KEY, owner TEXT NOT NULL, name TEXT NOT NULL, created REAL NOT NULL);
        CREATE TABLE jobs (
            id TEXT PRIMARY KEY, owner TEXT NOT NULL, mode TEXT NOT NULL,
            hypothesis TEXT NOT NULL, status TEXT NOT NULL, created REAL NOT NULL,
            started REAL, finished REAL, deadline REAL, wall_seconds INTEGER NOT NULL,
            pid INTEGER, process_identity TEXT, cancel_requested INTEGER NOT NULL DEFAULT 0,
            summary TEXT NOT NULL DEFAULT '');
        CREATE TABLE requests (
            id TEXT PRIMARY KEY, job TEXT NOT NULL, role TEXT NOT NULL,
            created REAL NOT NULL, finished REAL, status TEXT NOT NULL,
            input_tokens INTEGER NOT NULL DEFAULT 0, output_tokens INTEGER NOT NULL DEFAULT 0,
            model TEXT, provider_request_id TEXT, http_status INTEGER);
        INSERT INTO visitors VALUES('v1','tok','csrf',100.0,'ip1');
        INSERT INTO jobs VALUES(
            'j1','v1','interactive','h','completed',100.0,100.0,101.0,NULL,60,NULL,NULL,0,'');
        """
    )
    conn.close()

    migrated = Store(legacy_dir)
    try:
        with migrated.connect() as db:
            assert db.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
            quota_key = db.execute("SELECT quota_key FROM jobs WHERE id='j1'").fetchone()[0]
            assert quota_key == "guest:ip1"
            last_seen = db.execute("SELECT last_seen FROM visitors WHERE id='v1'").fetchone()[0]
            assert last_seen == 100.0
    finally:
        migrated.close()


def test_explain_query_plan_uses_indexes_on_hot_queries(tmp_path):
    store = Store(tmp_path)
    try:
        _, v = store.create_visitor("10.0.0.4")
        _, member = store.authorize_identity(v["id"], 901, "physicist", "Physicist")
        assert member is not None
        p = store.create_project(member["id"], "Index Check")
        j = store.enqueue(member["id"], "interactive", "Test index plan", project=p["id"])
        now = time.time()
        acct = member["account_id"]
        qkey = "account:" + acct
        cases = [
            ("idx_visitors_account", "SELECT id FROM visitors WHERE account_id=?", (acct,)),
            (
                "idx_visitors_guest_idle",
                "SELECT id FROM visitors WHERE account_id IS NULL AND expired=0 AND last_seen<?",
                (now,),
            ),
            (
                "idx_visitors_ip_created",
                "SELECT COUNT(*) FROM visitors WHERE ip_hash=? AND created>?",
                (member["ip_hash"], now - 86400),
            ),
            (
                "idx_projects_owner_active",
                "SELECT id FROM projects WHERE owner=? AND deleting=0 ORDER BY created DESC",
                (member["id"],),
            ),
            ("idx_projects_deleting", "SELECT id FROM projects WHERE deleting=1", ()),
            (
                "idx_projects_workspace_collection",
                "SELECT id FROM projects WHERE workspace=? AND collection=?",
                ("personal", "c1"),
            ),
            (
                "idx_jobs_project_created",
                "SELECT id FROM jobs WHERE project=? ORDER BY created",
                (p["id"],),
            ),
            (
                "idx_jobs_status_created_id",
                "SELECT id FROM jobs WHERE status='queued' ORDER BY created,id LIMIT 1",
                (),
            ),
            (
                "idx_jobs_quota_started",
                "SELECT mode,status FROM jobs WHERE quota_key=? AND started>?",
                (qkey, now - 86400),
            ),
            (
                "idx_jobs_quota_status",
                "SELECT mode,status FROM jobs WHERE quota_key=? AND status='queued'",
                (qkey,),
            ),
            (
                "idx_messages_project_id",
                "SELECT id,content FROM messages WHERE project=? ORDER BY id",
                (p["id"],),
            ),
            (
                "idx_messages_job_role",
                "SELECT 1 FROM messages WHERE job=? AND role='assistant'",
                (j["id"],),
            ),
            ("idx_requests_job", "SELECT COUNT(*) FROM requests WHERE job=?", (j["id"],)),
            ("idx_requests_created", "SELECT COUNT(*) FROM requests WHERE created>?", (now - 60,)),
            (
                "idx_oauth_states_visitor_expires",
                "SELECT 1 FROM oauth_states WHERE visitor=? AND expires>?",
                (member["id"], now),
            ),
            ("idx_oauth_states_expires", "DELETE FROM oauth_states WHERE expires<?", (now,)),
            (
                "idx_visitor_leases_visitor_expires",
                "SELECT 1 FROM visitor_leases WHERE visitor=? AND expires>?",
                (member["id"], now),
            ),
            (
                "idx_hosted_collections_tenant_ws",
                "SELECT id FROM hosted_collections "
                "WHERE tenant=? AND workspace=? ORDER BY created,id",
                (acct, "personal"),
            ),
        ]
        with store.connect() as db:
            for expected_index, sql, params in cases:
                details = " | ".join(
                    r["detail"] for r in db.execute("EXPLAIN QUERY PLAN " + sql, params)
                )
                assert expected_index in details, f"Expected {expected_index} in plan: {details}"
    finally:
        store.close()


def test_organization_init_and_conversation_execute_zero_writes(tmp_path):
    store = Store(tmp_path)
    try:
        _, v = store.create_visitor("10.0.0.5")
        _, member = store.authorize_identity(v["id"], 902, "member", "Member")
        assert member is not None
        p = store.create_project(member["id"], "Read-only org check")

        # Existing signed-in user: 0 write transactions on Organization.__init__ and conversation().
        with trace_sql(store) as stmts:
            org = Organization(store, member["id"], "personal")
            conv = org.conversation(p["id"])
        assert _write_statements(stmts) == []
        assert org.account is not None and org.tenant == member["account_id"]
        assert conv["id"] == p["id"]
        assert "messages" not in conv and "jobs" not in conv
        assert not any("FROM messages" in s or "FROM jobs" in s for s in stmts)

        # Lazy fallback seeds 'personal' only if missing, then returns to 0 writes.
        with store.connect(write=True) as db:
            db.execute(
                "DELETE FROM hosted_workspaces WHERE tenant=? AND id='personal'",
                (org.tenant,),
            )
        with trace_sql(store) as stmts:
            Organization(store, member["id"], "personal")
        assert any("INSERT OR IGNORE INTO hosted_workspaces" in s for s in stmts)
        with trace_sql(store) as stmts:
            Organization(store, member["id"], "personal")
        assert _write_statements(stmts) == []
    finally:
        store.close()


def test_idle_lifecycle_claim_and_deletion_execute_zero_writes(tmp_path, monkeypatch):
    store = Store(tmp_path)
    try:
        _, guest = store.create_visitor("10.0.0.6")
        lifecycle = GuestLifecycle(store, lambda: {"guest_ephemeral": True})
        lifecycle.lease(guest["id"], "active-tab-123456789")
        deletion = ProjectDeletion(store)

        with trace_sql(store) as stmts:
            lifecycle.tick()
            assert store.claim() is None
            deletion.tick()
        assert _write_statements(stmts) == []

        # Also verify claim() does 0 writes when max_active is already saturated.
        p = store.create_project(guest["id"], "Deletion lock test")
        j1 = store.enqueue(guest["id"], "interactive", "First", project=p["id"])
        assert store.claim(max_active=1) is not None
        _, guest2 = store.create_visitor("10.0.0.7")
        store.enqueue(guest2["id"], "interactive", "Second")
        with trace_sql(store) as stmts:
            assert store.claim(max_active=1) is None
        assert _write_statements(stmts) == []

        # Verify deletion.py never holds a SQLite write lock across shutil.rmtree().
        store.update(j1["id"], status="completed", finished=time.time())
        files = store.root / "projects" / p["id"] / "files"
        files.mkdir(parents=True, exist_ok=True)
        (files / "data.txt").write_text("payload")
        real_rmtree = shutil.rmtree
        rmtree_called = []

        def checked_rmtree(path, *args, **kwargs):
            rmtree_called.append(path)
            # If a SQLite write lock were held, another connection's BEGIN IMMEDIATE fails!
            probe = sqlite3.connect(store.path, timeout=0.05, isolation_level=None)
            try:
                probe.execute("BEGIN IMMEDIATE")
                probe.rollback()
            finally:
                probe.close()
            return real_rmtree(path, *args, **kwargs)

        monkeypatch.setattr(shutil, "rmtree", checked_rmtree)
        res = deletion.request(p["id"], guest["id"])
        assert res["pending"] is False
        assert rmtree_called
    finally:
        store.close()


def test_batched_jobs_project_summaries_and_events_for_jobs(tmp_path):
    store = Store(tmp_path)
    try:
        _, v = store.create_visitor("10.0.0.8")
        _, member = store.authorize_identity(v["id"], 903, "batcher", "Batcher")
        assert member is not None
        org = Organization(store, member["id"], "personal")
        space = org.create_workspace({"name": "Lab"})["id"]
        space_org = Organization(store, member["id"], space)
        col = space_org.save_collection({"name": "Col A"})["id"]

        p1 = store.create_project(member["id"], "Personal One", workspace="personal")
        p2 = store.create_project(member["id"], "Lab Study", workspace=space, collection=col)

        # Populate jobs, requests, messages, and events.
        j1 = store.enqueue(
            member["id"], "interactive", "Question 1", project=p1["id"], daily_jobs=20
        )
        store.claim()
        req = store.reserve_request(j1["id"], "researcher", daily=50, rpm=50)
        store.finish_request(req, status="succeeded", input_tokens=120, output_tokens=45)
        store.update(j1["id"], status="completed", finished=time.time(), summary="Answer 1")
        store.finish_project_job(store.job(j1["id"]), "Answer 1")
        store.event(j1["id"], "knowledge_read", {"document": "d1", "revision": "r1", "chunk": 0})

        j2 = store.enqueue(
            member["id"],
            "research",
            "Study question",
            project=p2["id"],
            daily_jobs=20,
            study_brief={"question": "Study question", "hours": 0.1},
        )
        store.event(j2["id"], "knowledge_read", {"document": "d2", "revision": "r2", "chunk": 1})
        store.event(j2["id"], "thinking", {"message": "planning"})

        # Batched store.jobs() and store.project() match store.job() in constant query count.
        with trace_sql(store) as stmts:
            all_jobs = store.jobs(member["id"])
        assert len(all_jobs) == 2
        assert len(stmts) <= 2
        by_id = {j["id"]: j for j in all_jobs}
        assert by_id[j1["id"]] == store.job(j1["id"], owner=member["id"])
        assert by_id[j2["id"]] == store.job(j2["id"], owner=member["id"])
        assert by_id[j1["id"]]["usage"] == {"requests": 1, "input_tokens": 120, "output_tokens": 45}
        assert by_id[j2["id"]]["usage"] == {"requests": 0, "input_tokens": 0, "output_tokens": 0}
        assert by_id[j2["id"]]["queue_position"] == 1
        assert by_id[j2["id"]]["study_brief"] == {"question": "Study question", "hours": 0.1}

        with trace_sql(store) as stmts:
            loaded_p2 = store.project(p2["id"], member["id"])
        assert loaded_p2 is not None
        assert len(stmts) <= 4
        assert loaded_p2["jobs"] == [by_id[j2["id"]]]
    finally:
        store.close()


def test_project_summaries_and_events_for_jobs_shapes_and_batching(tmp_path):
    store = Store(tmp_path)
    try:
        _, v = store.create_visitor("10.0.0.9")
        _, member = store.authorize_identity(v["id"], 904, "summary", "Summary User")
        assert member is not None
        org = Organization(store, member["id"], "personal")
        space = org.create_workspace({"name": "Plasma"})["id"]
        col = Organization(store, member["id"], space).save_collection({"name": "Wake"})["id"]

        p_idle = store.create_project(member["id"], "Idle Chat", workspace="personal")
        p_busy = store.create_project(member["id"], "Active Study", workspace=space, collection=col)
        j_done = store.enqueue(
            member["id"], "interactive", "Done msg", project=p_idle["id"], daily_jobs=20
        )
        store.claim()
        store.update(j_done["id"], status="completed", finished=time.time(), summary="Complete")
        store.finish_project_job(store.job(j_done["id"]), "Complete")
        j_study = store.enqueue(
            member["id"], "research", "Wake study", project=p_busy["id"], daily_jobs=20
        )
        store.event(
            j_done["id"], "knowledge_read", {"document": "docA", "revision": "rev1", "chunk": 0}
        )
        store.event(
            j_study["id"], "knowledge_read", {"document": "docB", "revision": "rev2", "chunk": 2}
        )
        store.event(j_study["id"], "usage", {"tokens": 50})

        # project_summaries: exact shape, filtered or unfiltered, never reads messages table.
        with trace_sql(store) as stmts:
            all_summaries = store.project_summaries(member["id"])
        assert len(stmts) == 2
        assert not any("messages" in s.lower() for s in stmts)
        assert {s["id"] for s in all_summaries} == {p_idle["id"], p_busy["id"]}
        by_pid = {s["id"]: s for s in all_summaries}
        assert by_pid[p_idle["id"]] == {
            "id": p_idle["id"],
            "name": "Idle Chat",
            "running": False,
            "collection": None,
            "workspace": "personal",
            "created_at": by_pid[p_idle["id"]]["created_at"],
            "studies": [],
        }
        assert by_pid[p_busy["id"]] == {
            "id": p_busy["id"],
            "name": "Active Study",
            "running": True,
            "collection": col,
            "workspace": space,
            "created_at": by_pid[p_busy["id"]]["created_at"],
            "studies": [{"campaign": j_study["id"]}],
        }
        space_ids = [s["id"] for s in store.project_summaries(member["id"], workspace=space)]
        assert space_ids == [p_busy["id"]]

        # events_for_jobs: 1 batched query, exact shapes, optional kind filter, empty input.
        assert store.events_for_jobs([]) == {}
        with trace_sql(store) as stmts:
            kr = store.events_for_jobs(
                [j_done["id"], j_study["id"], "missing-job"], kind="knowledge_read"
            )
        assert len(stmts) == 1
        assert set(kr) == {j_done["id"], j_study["id"], "missing-job"}
        assert kr["missing-job"] == []
        assert [e["document"] for e in kr[j_done["id"]]] == ["docA"]
        assert [e["document"] for e in kr[j_study["id"]]] == ["docB"]

        with trace_sql(store) as stmts:
            all_ev = store.events_for_jobs([j_done["id"], j_study["id"]])
        assert len(stmts) == 1
        assert all_ev[j_done["id"]] == store.events(j_done["id"])
        assert all_ev[j_study["id"]] == store.events(j_study["id"])
    finally:
        store.close()


def test_multithreaded_concurrent_reads_and_writes_no_locks_or_leaks(tmp_path):
    store = Store(tmp_path)
    barrier = threading.Barrier(8)
    thread_conn_ids: dict[int, set[int]] = {}
    lock = threading.Lock()

    def worker(idx: int) -> None:
        tid = threading.get_ident()
        seen: set[int] = set()
        try:
            barrier.wait(timeout=5)
            _, visitor = store.create_visitor(f"192.0.2.{idx}", max_per_day=50)
            _, member = store.authorize_identity(
                visitor["id"], 2000 + idx, f"worker{idx}", f"Worker {idx}"
            )
            assert member is not None
            for step in range(4):
                p = store.create_project(member["id"], f"Proj {idx}-{step}")
                j = store.enqueue(
                    member["id"],
                    "interactive",
                    f"H {idx}-{step}",
                    project=p["id"],
                    daily_jobs=50,
                )
                store.event(j["id"], "thinking", {"step": step})
                claimed = store.claim(max_active=8)
                if claimed is not None:
                    store.update(
                        claimed["id"], status="completed", finished=time.time(), summary="ok"
                    )
                store.update(j["id"], status="completed", finished=time.time(), summary="ok")
                # Force an intentional rollback to verify no leaked transactions.
                with pytest.raises(RuntimeError), store.connect(write=True) as db:
                    seen.add(id(db))
                    db.execute("UPDATE projects SET name='aborted' WHERE id=?", (p["id"],))
                    raise RuntimeError("abort")
                org = Organization(store, member["id"], "personal")
                assert org.conversation(p["id"])["name"] == f"Proj {idx}-{step}"
                assert len(store.project_summaries(member["id"])) == step + 1
                assert j["id"] in store.events_for_jobs([j["id"]])
                with store.connect() as db:
                    seen.add(id(db))
                    assert not db.in_transaction
        finally:
            close_thread_connections()
            with lock:
                thread_conn_ids[tid] = seen

    try:
        with ThreadPoolExecutor(max_workers=8) as pool:
            futures = [pool.submit(worker, i) for i in range(8)]
            for fut in futures:
                fut.result()
        assert len(thread_conn_ids) == 8
        # Each worker thread reused a single pooled connection throughout.
        assert all(len(ids) == 1 for ids in thread_conn_ids.values())
    finally:
        store.close()
