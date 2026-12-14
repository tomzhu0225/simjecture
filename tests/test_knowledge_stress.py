"""Extensive stress, concurrency, fuzzing, corruption, XXE, symlink, and upgrade tests."""

from __future__ import annotations

import json
import sqlite3
import threading
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from conjecture_solver.knowledge_extract import extract
from conjecture_solver.knowledge_store import decode_version_content
from conjecture_solver.workspace_projects import WorkspaceDirectory


def test_corrupted_zip_pdf_json_and_utf16_fuzz_never_breaks_sync(tmp_path: Path):
    pytest.importorskip("pypdf")
    spaces = WorkspaceDirectory(tmp_path / "artifacts")
    kb = spaces.open().knowledge
    folder = tmp_path / "fuzz_corpus"
    folder.mkdir()

    # Valid sentinel file that MUST still get indexed despite every malformed sibling.
    (folder / "healthy.md").write_text("# Healthy\nValid sentinel_healthy_doc_555.\n")
    # Valid UTF-16LE and UTF-16BE files with BOM.
    (folder / "utf16_le.txt").write_bytes("UTF16LE marker_utf16le_101\n".encode("utf-16"))
    (folder / "utf16_be.csv").write_bytes(
        b"\xfe\xff" + "k,v\nmarker_utf16be_102,1\n".encode("utf-16-be")
    )
    # Corrupted odd-byte UTF-16 file (must decode with replacement warning, not crash).
    (folder / "utf16_odd.txt").write_bytes(b"\xff\xfeA\x00B\x00\xd8")
    # Corrupted/truncated ZIP disguised as .docx and .pptx.
    (folder / "corrupt.docx").write_bytes(b"PK\x03\x04truncated_garbage_bytes")
    (folder / "corrupt.pptx").write_bytes(b"not a zip archive at all")
    # Valid ZIP missing expected OOXML parts & malformed XML.
    with zipfile.ZipFile(folder / "missing_parts.docx", "w") as zf:
        zf.writestr("unrelated.txt", "hello")
    with zipfile.ZipFile(folder / "bad_xml.docx", "w") as zf:
        zf.writestr("word/document.xml", "<w:document><unclosed>")
    with zipfile.ZipFile(folder / "bad_slide_ref.pptx", "w") as zf:
        zf.writestr(
            "ppt/presentation.xml",
            '<p:presentation xmlns:p="p" xmlns:r="r"><p:sldIdLst>'
            '<p:sldId id="1" r:id="missing_rel"/><p:sldId id="2"/></p:sldIdLst></p:presentation>',
        )
        zf.writestr("ppt/_rels/presentation.xml.rels", "<Relationships/>")
    # Corrupted PDFs (truncated header, random bytes, empty).
    (folder / "corrupt.pdf").write_bytes(b"%PDF-1.4\n%%EOF\ngarbage")
    (folder / "empty.pdf").write_bytes(b"")
    # Corrupted .ipynb variants.
    (folder / "trunc.ipynb").write_text("{not valid json")
    (folder / "list.ipynb").write_text("[1, 2, 3]")
    (folder / "weird_cells.ipynb").write_text(
        json.dumps(
            {
                "cells": [
                    123,
                    {"cell_type": "code", "source": None},
                    {"cell_type": "markdown", "source": ["ok_nb_cell_303"]},
                ]
            }
        )
    )
    # Raw binary disguised as .md.
    (folder / "null_bin.md").write_bytes(b"hello\x00world")

    src = kb.add({"path": str(folder), "name": "fuzz"})
    kb._thread.join(20)
    info = kb._source(src["id"])
    assert info["state"] in {"ready", "attention"}
    # Healthy siblings & valid UTF-16 & weird_cells notebook all indexed cleanly!
    assert kb.search("sentinel_healthy_doc_555")["results"]
    assert kb.search("marker_utf16le_101")["results"]
    assert kb.search("marker_utf16be_102")["results"]
    assert kb.search("ok_nb_cell_303")["results"]
    with kb.db() as db:
        db.execute("INSERT INTO search(search) VALUES('integrity-check')")


def test_xxe_payloads_zip_bomb_and_symlink_escapes_blocked(tmp_path: Path):
    # 1) XXE in DOCX and across PPTX presentation/rels/slide/notes XML parts.
    xxe_payload = (
        '<?xml version="1.0"?>'
        '<!DOCTYPE foo [<!ENTITY xxe SYSTEM "file:///etc/passwd">]>'
        "<root><p><t>&xxe;</t></p></root>"
    )
    xxe_docx = tmp_path / "xxe.docx"
    with zipfile.ZipFile(xxe_docx, "w") as zf:
        zf.writestr("word/document.xml", xxe_payload)
    with pytest.raises(ValueError, match="entities are not supported"):
        extract(xxe_docx)

    xxe_pptx = tmp_path / "xxe_notes.pptx"
    with zipfile.ZipFile(xxe_pptx, "w") as zf:
        zf.writestr(
            "ppt/presentation.xml",
            '<p:presentation xmlns:p="p" xmlns:r="r"><p:sldIdLst>'
            '<p:sldId id="1" r:id="s1"/></p:sldIdLst></p:presentation>',
        )
        zf.writestr(
            "ppt/_rels/presentation.xml.rels",
            '<Relationships><Relationship Id="s1" Target="slides/slide1.xml"/></Relationships>',
        )
        zf.writestr("ppt/slides/slide1.xml", "<root><p><t>Clean slide</t></p></root>")
        zf.writestr(
            "ppt/slides/_rels/slide1.xml.rels",
            '<Relationships><Relationship Id="n1" Type="example/notesSlide" '
            'Target="../notesSlides/notesSlide1.xml"/></Relationships>',
        )
        zf.writestr("ppt/notesSlides/notesSlide1.xml", xxe_payload)
    with pytest.raises(ValueError, match="entities are not supported"):
        extract(xxe_pptx)

    # 2) Oversized XML ZIP bomb (>8 MiB uncompressed) rejected before parsing.
    bomb_docx = tmp_path / "bomb.docx"
    with zipfile.ZipFile(bomb_docx, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("word/document.xml", "<p><t>" + ("A" * (9 * 1024 * 1024)) + "</t></p>")
    with pytest.raises(ValueError, match="extraction limit"):
        extract(bomb_docx)

    # 3) Symlink escape attempts (folder symlink, file symlink, download swap-to-symlink).
    spaces = WorkspaceDirectory(tmp_path / "artifacts")
    kb = spaces.open().knowledge
    outside = tmp_path / "outside_secret"
    outside.mkdir()
    secret_file = outside / "secret_escape.md"
    secret_file.write_text("# Secret\noutside_symlink_escape_token_888\n")

    linked_root = tmp_path / "linked_root"
    linked_root.symlink_to(outside, target_is_directory=True)
    with pytest.raises(ValueError, match="symbolic link"):
        kb.add({"path": str(linked_root)})

    folder = tmp_path / "safe_folder"
    folder.mkdir()
    (folder / "legit.md").write_text("# Legit\nlegit_safe_token_123\n")
    (folder / "escape_file.md").symlink_to(secret_file)
    (folder / "escape_dir").symlink_to(outside, target_is_directory=True)
    kb.add({"path": str(folder), "name": "safe"})
    kb._thread.join(10)
    assert not kb.search("outside_symlink_escape_token_888")["results"]
    legit = kb.search("legit_safe_token_123")["results"][0]

    # Swap legitimate file to an external symlink before original() download -> must reject!
    (folder / "legit.md").unlink()
    (folder / "legit.md").symlink_to(secret_file)
    with pytest.raises(ValueError, match="no longer available"):
        kb.original(legit["id"], legit["revision"])


def test_multithread_sync_read_delete_and_rbac_audit_concurrency(tmp_path: Path):
    spaces = WorkspaceDirectory(tmp_path / "artifacts")
    kb = spaces.open().knowledge
    folder = tmp_path / "concurrent"
    folder.mkdir()
    for i in range(40):
        (folder / f"doc_{i:02d}.md").write_text(
            f"# Doc {i}\nConcurrent plasma stability token_{i} equilibrium.\n"
        )
    src = kb.add({"path": str(folder), "name": "concurrent"})
    kb._thread.join(10)
    kb.create_namespace("team", "Team", actor="admin")
    kb.add_namespace_member("team", "alice", role="member", granted_by="admin")
    kb.grant_source_acl(src["id"], "team", capability="download", granted_by="admin")

    errors: list[BaseException] = []
    barrier = threading.Barrier(6)

    def writer_worker(idx: int) -> None:
        try:
            barrier.wait(timeout=5)
            for step in range(4):
                target = folder / f"mut_{idx}_{step}.md"
                target.write_text(f"# Mut {idx}-{step}\nDynamic plasma token_{idx}_{step}.\n")
                kb.sync(force=True)
                if step % 2 == 1 and target.exists():
                    target.unlink()
                    kb.sync(force=True)
        except BaseException as exc:
            errors.append(exc)

    def reader_worker(idx: int) -> None:
        try:
            barrier.wait(timeout=5)
            for _ in range(10):
                res = kb.search("plasma equilibrium", actor="alice", namespace="team")["results"]
                if res:
                    doc = res[0]
                    kb.read(
                        doc["id"],
                        revision=doc["revision"],
                        chunk=0,
                        chunk_end=1,
                        actor="alice",
                        namespace="team",
                    )
                    kb.outline(doc["id"], revision=doc["revision"], actor="alice", namespace="team")
                    kb.find_in_doc(
                        doc["id"],
                        "plasma",
                        revision=doc["revision"],
                        actor="alice",
                        namespace="team",
                    )
        except BaseException as exc:
            errors.append(exc)

    with ThreadPoolExecutor(max_workers=6) as pool:
        futs = [pool.submit(writer_worker, i) for i in range(2)] + [
            pool.submit(reader_worker, i) for i in range(4)
        ]
        for fut in futs:
            fut.result()

    assert not errors, f"Concurrency errors observed: {errors!r}"
    assert kb.verify_audit_log()["valid"] is True
    assert kb.verify_audit_log()["entries"] >= 40
    from conjecture_solver.knowledge_rbac import namespace_fts_table

    tbl = namespace_fts_table("team")
    with kb.db() as db:
        db.execute(f"INSERT INTO {tbl}({tbl}) VALUES('integrity-check')")


def test_v1_to_v2_to_v3_upgrade_and_pathological_single_line_doc(tmp_path: Path):
    spaces = WorkspaceDirectory(tmp_path / "artifacts")
    kb = spaces.open().knowledge
    folder = tmp_path / "upgrade"
    folder.mkdir()
    # Pathological 18,000-char single line without newlines + normal doc.
    (folder / "longline.txt").write_text("X" * 9000 + " NEEDLE_TOKEN_777 " + "Y" * 9000)
    (folder / "keep.md").write_text("# Keep\nSteady_State_MHD_404.\n")
    kb.add({"path": str(folder), "name": "upgrade"})
    kb._thread.join(10)

    # Downgrade DB to v1 (user_version=1, old non-porter contentful FTS5, TEXT versions, no RBAC).
    conn = sqlite3.connect(kb.db_path)
    conn.row_factory = sqlite3.Row
    txt_vers = [
        (json.dumps(decode_version_content(r["content"])), r["document"], r["revision"])
        for r in conn.execute("SELECT document, revision, content FROM versions").fetchall()
    ]
    conn.executemany("UPDATE versions SET content=? WHERE document=? AND revision=?", txt_vers)
    conn.executescript(
        """
        DROP TABLE IF EXISTS search;
        DROP TABLE IF EXISTS namespaces;
        DROP TABLE IF EXISTS namespace_members;
        DROP TABLE IF EXISTS source_acl;
        DROP TABLE IF EXISTS restricted_sources;
        DROP TABLE IF EXISTS published_documents;
        DROP TABLE IF EXISTS knowledge_audit_log;
        CREATE VIRTUAL TABLE search USING fts5(title,path,body);
        PRAGMA user_version = 1;
        """
    )
    conn.commit()
    conn.close()

    # Re-open upgrades v1 -> v3 cleanly.
    upgraded = WorkspaceDirectory(tmp_path / "artifacts").open().knowledge
    with upgraded.db() as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == 3
        assert (
            db.execute("SELECT count(*) FROM versions WHERE typeof(content)='text'").fetchone()[0]
            == 0
        )
        db.execute("INSERT INTO search(search) VALUES('integrity-check')")
    found_line = upgraded.search("NEEDLE_TOKEN_777")["results"]
    assert len(found_line) == 1
    span = upgraded.read(found_line[0]["id"], chunk=0, chunk_end=15)
    assert span["chunks"] >= 7 and span["chunk_end"] - span["chunk"] + 1 <= 8
    assert upgraded.find_in_doc(found_line[0]["id"], "NEEDLE_TOKEN_777")["matches"]
    assert upgraded.outline(found_line[0]["id"])["entries"]
    assert upgraded.verify_audit_log()["valid"] is True


def test_multipage_pdf_outline_find_range_and_prune_stress(tmp_path: Path):
    pytest.importorskip("pypdf")
    from pypdf import PdfWriter

    spaces = WorkspaceDirectory(tmp_path / "artifacts")
    kb = spaces.open().knowledge
    folder = tmp_path / "pdfs"
    folder.mkdir()

    # Build a valid 30-page PDF with pypdf + minimal page streams.
    pages_pdf = folder / "report_30p.pdf"
    writer = PdfWriter()
    for pno in range(1, 31):
        # Create a 1-page valid minimal PDF and append its page via PdfReader.
        from io import BytesIO

        from pypdf import PdfReader

        txt = f"Page {pno} Section {pno}.1 Plasma MHD Stability Marker_{pno}"
        escaped = txt.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        stream = f"BT /F1 12 Tf 72 720 Td ({escaped}) Tj ET\n".encode("ascii")
        objs = [
            b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n",
            b"2 0 obj\n<< /Type /Pages /Kids [3 0 R] /Count 1 >>\nendobj\n",
            b"3 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            b"/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>\nendobj\n",
            b"4 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>\nendobj\n",
            f"5 0 obj\n<< /Length {len(stream)} >>\nstream\n".encode("ascii")
            + stream
            + b"endstream\nendobj\n",
        ]
        buf = bytearray(b"%PDF-1.4\n")
        offs = [0]
        for obj in objs:
            offs.append(len(buf))
            buf.extend(obj)
        xref = len(buf)
        buf.extend(f"xref\n0 {len(offs)}\n0000000000 65535 f \n".encode("ascii"))
        for off in offs[1:]:
            buf.extend(f"{off:010d} 00000 n \n".encode("ascii"))
        buf.extend(
            f"trailer\n<< /Size {len(offs)} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode(
                "ascii"
            )
        )
        writer.add_page(PdfReader(BytesIO(bytes(buf))).pages[0])
    with pages_pdf.open("wb") as fh:
        writer.write(fh)

    kb.add({"path": str(folder), "name": "pdfs"})
    kb._thread.join(20)
    doc = kb.search("Marker_27", kind="papers")["results"][0]
    ol = kb.outline(doc["id"])
    assert len([e for e in ol["entries"] if e["kind"] == "page"]) == 30
    found = kb.find_in_doc(doc["id"], r"Marker_2[5-9]", limit=10)
    assert len(found["matches"]) == 5
    span = kb.read(doc["id"], chunk=0, chunk_end=15)
    assert span["chunk_end"] == 7 and span["truncated"] is True


def test_redos_nested_quantifiers_and_repeated_alternations_blocked_fast():
    import time

    from conjecture_solver.knowledge_nav import find_in_sections

    adversarial_sections = [
        {"location": "Lines 1–1", "text": "a" * 40 + "!\ndef solve_mhd(): pass"}
    ]
    evil_patterns = [
        "(a+){2,}$",
        "(a|aa)+$",
        "((a)+)+$",
        "(a{1,5}){2,}$",
        "([a-z]+)+$",
        "(?:a+|b+){2,}$",
    ]
    t0 = time.perf_counter()
    for pat in evil_patterns:
        with pytest.raises(ValueError, match="Nested quantifier"):
            find_in_sections(adversarial_sections, pat, regex=True)
        matches, _, _, mode = find_in_sections(adversarial_sections, pat, regex=None)
        assert mode == "substring" and matches == []
    elapsed = time.perf_counter() - t0
    assert elapsed < 0.1, f"ReDoS guard took {elapsed:.3f}s (expected < 0.1s)"

    # Harmless grouped alternations without outer repetition remain allowed in regex mode.
    ok_matches, _, _, ok_mode = find_in_sections(
        adversarial_sections, r"def\s+(solve|compute)_\w+", regex=True
    )
    assert ok_mode == "regex" and len(ok_matches) == 1
