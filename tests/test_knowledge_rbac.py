"""Adversarial multi-subgroup RBAC, pre-ranking ACL pushdown, publishing, and audit tests."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from conjecture_solver.knowledge_rbac import namespace_fts_table
from conjecture_solver.workspace_projects import WorkspaceDirectory


def _setup_two_groups(tmp_path: Path):
    spaces = WorkspaceDirectory(tmp_path / "artifacts")
    workspace = spaces.open()
    kb = workspace.knowledge

    folder_a = tmp_path / "group_a_docs"
    folder_b = tmp_path / "group_b_docs"
    folder_a.mkdir()
    folder_b.mkdir()
    (folder_a / "optics_a.md").write_text(
        "# Group A Optics\nSecret alpha_optics_token_111 and quantum mirror calibration.\n"
    )
    (folder_a / "laser_a.md").write_text(
        "# Group A Laser\nQuantum pulse compression baseline.\n"
    )
    (folder_b / "plasma_b.md").write_text(
        "# Group B Plasma\nConfidential beta_plasma_token_999 and unpublished fusion shot.\n"
    )

    src_a = kb.add({"path": str(folder_a), "name": "Group A"})
    kb._thread.join(10)
    src_b = kb.add({"path": str(folder_b), "name": "Group B"})
    kb._thread.join(10)

    kb.create_namespace("group-a", "Optics Subgroup", classification="subgroup", actor="pi")
    kb.create_namespace("group-b", "Plasma Subgroup", classification="subgroup", actor="pi")
    kb.create_namespace("lab-shared", "Lab Shared", classification="lab", actor="pi")

    kb.add_namespace_member("group-a", "alice", role="member", granted_by="pi")
    kb.add_namespace_member("group-b", "bob", role="subgroup_lead", granted_by="pi")
    kb.add_namespace_member("group-b", "collab_ro", role="collaborator", granted_by="pi")
    kb.add_namespace_member("lab-shared", "alice", role="member", granted_by="pi")
    kb.add_namespace_member("lab-shared", "bob", role="subgroup_lead", granted_by="pi")

    kb.grant_source_acl(src_a["id"], "group-a", capability="download", granted_by="pi")
    kb.grant_source_acl(src_b["id"], "group-b", capability="download", granted_by="pi")
    return kb, folder_a, folder_b, src_a, src_b


def test_cross_tenant_isolation_blocks_search_outline_find_read_and_download(tmp_path: Path):
    kb, _, _, src_a, src_b = _setup_two_groups(tmp_path)

    # Bob finds Group B doc cleanly.
    b_hits = kb.search("beta_plasma_token_999", actor="bob", namespace="group-b")["results"]
    assert len(b_hits) == 1
    doc_b = b_hits[0]
    assert kb.outline(doc_b["id"], actor="bob", namespace="group-b")["entries"]
    assert kb.find_in_doc(doc_b["id"], "beta_plasma", actor="bob", namespace="group-b")["matches"]
    assert "beta_plasma_token_999" in kb.read(doc_b["id"], actor="bob", namespace="group-b")["text"]
    fname, raw = kb.original(doc_b["id"], doc_b["revision"], actor="bob", namespace="group-b")
    assert fname == "plasma_b.md" and b"beta_plasma_token_999" in raw

    # Adversarial checks: Alice (Group A) cannot search, outline, find, read, or download Group B.
    assert kb.search("beta_plasma_token_999", actor="alice")["results"] == []
    assert kb.search("beta_plasma_token_999", actor="alice", namespace="group-a")["results"] == []
    assert kb.search("beta_plasma_token_999", actor="alice", namespace="group-b")["results"] == []
    with pytest.raises(ValueError, match="outside this workspace"):
        kb.search("beta_plasma_token_999", actor="alice", sources=[src_b["id"]])
    with pytest.raises(PermissionError):
        kb.outline(doc_b["id"], actor="alice")
    with pytest.raises(PermissionError):
        kb.outline(doc_b["id"], actor="alice", namespace="group-b")
    with pytest.raises(PermissionError):
        kb.find_in_doc(doc_b["id"], "beta_plasma", actor="alice")
    with pytest.raises(PermissionError):
        kb.read(doc_b["id"], actor="alice")
    with pytest.raises(PermissionError):
        kb.read(doc_b["id"], revision=doc_b["revision"], actor="alice", namespace="group-b")
    with pytest.raises(PermissionError):
        kb.original(doc_b["id"], doc_b["revision"], actor="alice")

    # Anonymous / outsider also cannot access ACL-protected documents (fail-closed).
    assert kb.search("beta_plasma_token_999")["results"] == []
    assert kb.search("alpha_optics_token_111")["results"] == []
    assert kb.search("beta_plasma_token_999", actor="outsider")["results"] == []
    with pytest.raises(PermissionError):
        kb.read(doc_b["id"])
    with pytest.raises(PermissionError):
        kb.read(doc_b["id"], actor="outsider")

    # Every denied attempt is recorded in the hash-chained audit log.
    denied = kb.audit_log(actor="alice", outcome="denied", limit=50)
    denied_actions = {entry["action"] for entry in denied}
    assert {"search", "outline", "find_in_doc", "read", "download"} <= denied_actions
    assert kb.verify_audit_log()["valid"] is True


def test_pre_ranking_acl_pushdown_and_zero_bm25_idf_side_channel(tmp_path: Path):
    kb, _, folder_b, _, _ = _setup_two_groups(tmp_path)
    ns_a_table = namespace_fts_table("group-a")
    ns_b_table = namespace_fts_table("group-b")

    # Protected sources must NOT exist in global un-ACL'd FTS5 table.
    with kb.db() as db:
        assert (
            db.execute(
                "SELECT count(*) FROM search WHERE search MATCH '\"beta_plasma_token_999\"'"
            ).fetchone()[0]
            == 0
        )
        assert (
            db.execute(
                "SELECT count(*) FROM search WHERE search MATCH '\"alpha_optics_token_111\"'"
            ).fetchone()[0]
            == 0
        )
        # Capture exact BM25 score vector in Group A's isolated FTS5 shard BEFORE flooding Group B.
        before_scores = db.execute(
            f"SELECT rowid, bm25({ns_a_table},5,3,1) FROM {ns_a_table} "
            f"WHERE {ns_a_table} MATCH '\"quantum\" OR \"mirror\"' ORDER BY rowid"
        ).fetchall()
        before_vec = [(r[0], float(r[1])) for r in before_scores]
        assert len(before_vec) == 2

    # Flood Group B with 80 documents saturating "quantum" and "mirror".
    for i in range(80):
        (folder_b / f"flood_{i:03d}.md").write_text(
            f"# Flood {i}\nquantum mirror calibration distractor {i}.\n"
        )
    kb.sync(force=True)

    # Group A's isolated FTS5 BM25 scores and results must be bit-for-bit unchanged.
    with kb.db() as db:
        after_scores = db.execute(
            f"SELECT rowid, bm25({ns_a_table},5,3,1) FROM {ns_a_table} "
            f"WHERE {ns_a_table} MATCH '\"quantum\" OR \"mirror\"' ORDER BY rowid"
        ).fetchall()
        after_vec = [(r[0], float(r[1])) for r in after_scores]
        assert after_vec == before_vec
        assert (
            db.execute(
                f"SELECT count(*) FROM {ns_b_table} WHERE {ns_b_table} MATCH '\"quantum\"'"
            ).fetchone()[0]
            >= 80
        )
        db.execute(f"INSERT INTO {ns_a_table}({ns_a_table}) VALUES('integrity-check')")
        db.execute(f"INSERT INTO {ns_b_table}({ns_b_table}) VALUES('integrity-check')")

    a_hits = kb.search("quantum mirror", actor="alice", namespace="group-a")["results"]
    assert len(a_hits) == 2
    assert all(h["source_name"] == "Group A" for h in a_hits)


def test_capability_opt_in_sha256_publishing_and_revocation(tmp_path: Path):
    kb, _, folder_b, _, src_b = _setup_two_groups(tmp_path)

    # Read-only capability permits read/outline/find but blocks original download.
    kb.create_namespace("group-b-ro", "Group B ReadOnly", actor="pi")
    kb.add_namespace_member("group-b-ro", "viewer", role="collaborator", granted_by="pi")
    kb.grant_source_acl(src_b["id"], "group-b-ro", capability="read", granted_by="pi")
    doc_b = kb.search("beta_plasma_token_999", actor="viewer", namespace="group-b-ro")["results"][0]
    ro_read = kb.read(doc_b["id"], actor="viewer", namespace="group-b-ro")
    assert "beta_plasma_token_999" in ro_read["text"]
    with pytest.raises(PermissionError):
        kb.original(doc_b["id"], doc_b["revision"], actor="viewer", namespace="group-b-ro")

    # Publishing without explicit opt_in=True is denied and audited.
    with pytest.raises(PermissionError, match="opt_in=True"):
        kb.publish_document(
            doc_b["id"], target_namespace="lab-shared", actor="bob", opt_in=False
        )

    # Collaborator cannot publish even with opt_in=True; Alice cannot publish Bob's doc.
    with pytest.raises(PermissionError):
        kb.publish_document(
            doc_b["id"], target_namespace="group-b", actor="collab_ro", opt_in=True
        )
    with pytest.raises(PermissionError):
        kb.publish_document(
            doc_b["id"], target_namespace="lab-shared", actor="alice", opt_in=True
        )

    # Secret private key material is blocked from publishing.
    (folder_b / "key_material.md").write_text(
        "# Accident\n-----BEGIN OPENSSH PRIVATE KEY-----\nSECRET\n"
    )
    kb.sync(force=True)
    secret_doc = kb.search("Accident", actor="bob", namespace="group-b")["results"][0]
    with pytest.raises(ValueError, match="private key"):
        kb.publish_document(
            secret_doc["id"], target_namespace="lab-shared", actor="bob", opt_in=True
        )

    # Explicit opt-in publish succeeds with verified SHA-256 and shares ONLY into lab-shared.
    pub = kb.publish_document(
        doc_b["id"],
        target_namespace="lab-shared",
        actor="bob",
        opt_in=True,
        classification="lab",
        source_namespace="group-b",
    )
    assert pub["opt_in_confirmed"] is True and len(pub["source_sha256"]) == 64
    alice_shared = kb.search(
        "beta_plasma_token_999", actor="alice", namespace="lab-shared"
    )["results"]
    assert len(alice_shared) == 1 and alice_shared[0]["id"] == pub["id"]
    # Still isolated from anonymous callers and group-a!
    assert kb.search("beta_plasma_token_999")["results"] == []
    assert kb.search("beta_plasma_token_999", actor="alice", namespace="group-a")["results"] == []

    # Revocation hard-purges the published document from lab-shared.
    kb.revoke_published_document(pub["id"], actor="bob")
    assert (
        kb.search("beta_plasma_token_999", actor="alice", namespace="lab-shared")["results"] == []
    )
    with pytest.raises(PermissionError):
        kb.read(pub["id"], actor="alice", namespace="lab-shared")
    assert kb.verify_audit_log()["valid"] is True


def test_audit_log_append_only_triggers_and_hash_chain_tamper_detection(tmp_path: Path):
    kb, _, _, _, _ = _setup_two_groups(tmp_path)
    kb.search("alpha_optics_token_111", actor="alice", namespace="group-a")
    kb.search("beta_plasma_token_999", actor="alice", namespace="group-b")

    check_ok = kb.verify_audit_log()
    assert check_ok["valid"] is True and check_ok["entries"] >= 8

    # 1) SQLite triggers block direct UPDATE and DELETE on knowledge_audit_log.
    with kb.db() as db:
        with pytest.raises(sqlite3.DatabaseError, match="append-only"):
            db.execute("UPDATE knowledge_audit_log SET outcome='allowed' WHERE seq=1")
        with pytest.raises(sqlite3.DatabaseError, match="append-only"):
            db.execute("DELETE FROM knowledge_audit_log WHERE seq=1")

    # 2) Even if an attacker drops triggers and mutates a row, verify_audit_log detects tampering.
    conn = sqlite3.connect(kb.db_path)
    conn.execute("DROP TRIGGER knowledge_audit_no_update")
    conn.execute("DROP TRIGGER knowledge_audit_no_delete")
    orig_actor = conn.execute("SELECT actor FROM knowledge_audit_log WHERE seq=2").fetchone()[0]
    conn.execute("UPDATE knowledge_audit_log SET actor='spoofed_actor' WHERE seq=2")
    conn.commit()
    conn.close()

    tampered = kb.verify_audit_log()
    assert tampered["valid"] is False
    assert any(err["seq"] == 2 and "tampered" in err["reason"] for err in tampered["errors"])

    # Restore seq=2, then test row deletion detection (sequence gap + broken chain link).
    conn = sqlite3.connect(kb.db_path)
    conn.execute("UPDATE knowledge_audit_log SET actor=? WHERE seq=2", (orig_actor,))
    conn.commit()
    conn.close()
    assert kb.verify_audit_log()["valid"] is True

    conn = sqlite3.connect(kb.db_path)
    conn.execute("DELETE FROM knowledge_audit_log WHERE seq=3")
    conn.commit()
    conn.close()
    deleted = kb.verify_audit_log()
    assert deleted["valid"] is False
    assert any(
        "sequence gap" in err["reason"] or "prev_hash" in err["reason"]
        for err in deleted["errors"]
    )


def test_rbac_revoke_source_acl_fails_closed_and_legacy_compat(tmp_path: Path):
    kb, _, _, _, src_b = _setup_two_groups(tmp_path)
    # Revoking the last ACL on src_b keeps it restricted (fail-closed: never exposed to anonymous).
    kb.revoke_source_acl(src_b["id"], "group-b", actor="pi")
    assert kb.search("beta_plasma_token_999", actor="bob", namespace="group-b")["results"] == []
    assert kb.search("beta_plasma_token_999", actor="bob")["results"] == []
    assert kb.search("beta_plasma_token_999")["results"] == []

    # Revoking twice and re-granting must keep contentless FTS5 indexes 100% consistent.
    assert kb.revoke_source_acl(src_b["id"], "group-b", actor="pi")["removed"] is False
    kb.grant_source_acl(src_b["id"], "group-b", capability="download", granted_by="pi")
    assert kb.search("beta_plasma_token_999", actor="bob", namespace="group-b")["results"]
    ns_b_table = namespace_fts_table("group-b")
    with kb.db() as db:
        db.execute("INSERT INTO search(search) VALUES('integrity-check')")
        db.execute(f"INSERT INTO {ns_b_table}({ns_b_table}) VALUES('integrity-check')")

    # Meanwhile, a fresh legacy folder without ACL continues working with zero RBAC config.
    legacy = tmp_path / "legacy_open"
    legacy.mkdir()
    (legacy / "open.md").write_text("# Open\nUnrestricted legacy_open_token_777.\n")
    kb.add({"path": str(legacy), "name": "Open"})
    kb._thread.join(10)
    assert kb.search("legacy_open_token_777")["results"]
    assert kb.verify_audit_log()["valid"] is True


def test_publish_blocks_cross_namespace_exfiltration_read_only_and_inactive_docs(tmp_path: Path):
    kb, folder_a, folder_b, src_a, src_b = _setup_two_groups(tmp_path)
    doc_a = kb.search("alpha_optics_token_111", actor="alice", namespace="group-a")["results"][0]
    doc_b = kb.search("beta_plasma_token_999", actor="bob", namespace="group-b")["results"][0]

    # 1) Mallory is collaborator on Group A (even with download) and member on Group B:
    #    must NOT be able to exfiltrate Group A's restricted doc into Group B.
    kb.add_namespace_member("group-a", "mallory", role="collaborator", granted_by="pi")
    kb.add_namespace_member("group-b", "mallory", role="member", granted_by="pi")
    with pytest.raises(PermissionError):
        kb.publish_document(
            doc_a["id"],
            target_namespace="group-b",
            actor="mallory",
            opt_in=True,
            source_namespace="group-a",
        )
    assert kb.search("alpha_optics_token_111", actor="bob", namespace="group-b")["results"] == []

    # 2) Read-only source ACL cannot be escalated via publish even by a subgroup_lead.
    kb.create_namespace("group-a-ro", "Group A RO", actor="pi")
    kb.add_namespace_member("group-a-ro", "ro_lead", role="subgroup_lead", granted_by="pi")
    kb.add_namespace_member("group-b", "ro_lead", role="subgroup_lead", granted_by="pi")
    kb.grant_source_acl(src_a["id"], "group-a-ro", capability="read", granted_by="pi")
    with pytest.raises(PermissionError):
        kb.publish_document(
            doc_a["id"],
            target_namespace="group-b",
            actor="ro_lead",
            opt_in=True,
            source_namespace="group-a-ro",
        )
    assert kb.search("alpha_optics_token_111", actor="bob", namespace="group-b")["results"] == []

    # 3) Soft-deleted (inactive) document cannot be published when revision is omitted.
    (folder_b / "plasma_b.md").unlink()
    kb.sync(force=True)
    with pytest.raises(ValueError, match="inactive"):
        kb.publish_document(
            doc_b["id"],
            target_namespace="lab-shared",
            actor="bob",
            opt_in=True,
            classification="lab",
            source_namespace="group-b",
        )

    denied = kb.audit_log(action="publish", outcome="denied", limit=20)
    reasons = {entry["detail"].get("reason") for entry in denied}
    assert {"source_publish_not_authorized", "inactive_document"} <= reasons
    assert kb.verify_audit_log()["valid"] is True
