"""Tests for conjecture_solver.writing_engine."""

from __future__ import annotations

from pathlib import Path

import pytest

from conjecture_solver import writing_engine as we


def test_resolve_writing_path_blocks_traversal_hidden_and_symlinks(tmp_path: Path) -> None:
    files = tmp_path / "files"
    files.mkdir()
    (files / "main.tex").write_text("hello", encoding="utf-8")
    outside = tmp_path / "secret.txt"
    outside.write_text("secret", encoding="utf-8")
    (files / "link.tex").symlink_to(outside)

    resolved, rel = we.resolve_writing_path(files, "main.tex")
    assert resolved == (files / "main.tex").resolve()
    assert rel == "main.tex"

    bad_paths = (
        "../secret.txt",
        "/etc/passwd",
        ".simjecture_writing/meta.json",
        "a\x00b",
        "link.tex",
    )
    for bad in bad_paths:
        with pytest.raises(ValueError):
            we.resolve_writing_path(files, bad, must_exist=False)


def test_detect_writing_toolchain_structure() -> None:
    tc = we.detect_writing_toolchain(force_refresh=True)
    assert isinstance(tc["ready"], bool)
    assert tc["word_diff_available"] is True
    assert "tectonic" in tc["engines"]
    assert "pdflatex" in tc["engines"]
    assert "perl" in tc["diff_tools"]
    assert "latexdiff" in tc["diff_tools"]
    assert "available" in tc["pdf_renderer"]
    # On this machine tectonic + fitz are present; verify consistency.
    if tc["can_compile"]:
        assert tc["preferred_engine"] in tc["engines"]
        assert tc["engines"][tc["preferred_engine"]]["available"] is True


def test_templates_list_and_create(tmp_path: Path) -> None:
    files = tmp_path / "files"
    templates = we.list_templates()
    ids = {item["id"] for item in templates}
    assert {"blank_article", "physics_paper", "response_letter", "chinese_report"} <= ids

    created = we.create_from_template(files, "blank_article", "draft.tex")
    assert created["path"] == "draft.tex"
    assert (files / "draft.tex").is_file()
    with pytest.raises(ValueError, match="already exists"):
        we.create_from_template(files, "blank_article", "draft.tex")

    with pytest.raises(ValueError, match="Unknown template"):
        we.create_from_template(files, "nonexistent")


def test_parse_latex_log_extracts_errors_and_warnings() -> None:
    log = (
        "./main.tex:18: Undefined control sequence.\n"
        "! Missing $ inserted.\n"
        "l.42 foo_bar\n"
        "LaTeX Warning: Reference `fig:missing' on page 1 undefined on input line 12.\n"
        "Overfull \\hbox (14.2pt too wide) in paragraph at lines 20--25\n"
    )
    errors, warnings = we.parse_latex_log(log, "error: halted on potentially-recoverable error")
    assert any(err["line"] == 18 for err in errors)
    assert any(err["line"] == 42 and "Missing $" in err["message"] for err in errors)
    assert any("halted" in err["message"] for err in errors)
    assert len(warnings) >= 2


def test_seed_compile_render_snapshot_and_diff_end_to_end(tmp_path: Path) -> None:
    tc = we.detect_writing_toolchain()
    if not tc["can_compile"]:
        pytest.skip("No local LaTeX compiler installed")
    files = tmp_path / "files"
    seeded = we.seed_sample_paper(files)
    assert seeded["seeded"] is True
    assert (files / "main.tex").is_file()
    assert (files / "figures/scaling_curve.png").is_file()

    compiled = we.compile_tex(files, "main.tex")
    assert compiled["ok"] is True, compiled["errors"]
    assert compiled["pdf_relpath"] == "main.pdf"
    assert compiled["sha256"] and len(compiled["sha256"]) == 64
    assert (files / "main.pdf").is_file()

    if tc["can_render_pdf"]:
        assert compiled["page_count"] >= 1
        png_path = we.get_rendered_pdf_page(files, "main.pdf", 1)
        assert png_path.read_bytes().startswith(b"\x89PNG\r\n\x1a\n")
        with pytest.raises(ValueError, match="exceeds"):
            we.get_rendered_pdf_page(files, "main.pdf", compiled["page_count"] + 5)

    snap = we.create_snapshot(files, "v1-submitted", description="Submitted PDF + TeX")
    assert snap["name"] == "v1-submitted"
    assert "main.tex" in snap["files"]
    assert "main.pdf" in snap["pdfs"]
    with pytest.raises(ValueError, match="already exists"):
        we.create_snapshot(files, "v1-submitted")

    snaps = we.list_snapshots(files)
    assert [s["name"] for s in snaps][0] == "v1-submitted"

    # Edit main.tex (including HTML special chars to prove XSS escaping in word diff)
    tex_path = files / "main.tex"
    updated = tex_path.read_text(encoding="utf-8").replace(
        "Close wall & 2.0 & 0.42 & 0.85 \\\\",
        "Close wall & 2.0 & 0.45 & 0.88 \\\\ % <script>alert(1)</script>",
    )
    tex_path.write_text(updated, encoding="utf-8")
    recompiled = we.compile_tex(files, "main.tex")
    assert recompiled["ok"] is True, recompiled["errors"]

    diff = we.diff_against_snapshot(files, "main.tex", "v1-submitted")
    assert diff["changed"] is True
    assert diff["stats"]["added_lines"] >= 1
    assert diff["stats"]["added_words"] >= 1
    assert "<script>" not in diff["word_diff_html"]
    assert "&lt;script&gt;" in diff["word_diff_html"]
    assert 'class="writing-dif-add"' in diff["word_diff_html"]

    if tc["can_render_pdf"]:
        vdiff = diff["visual_diff"]
        assert vdiff["available"] is True
        assert vdiff["page_count"] >= 1
        vpng = we.get_render_artifact_path(files, vdiff["render_key"], 1)
        assert vpng.read_bytes().startswith(b"\x89PNG\r\n\x1a\n")


def test_compile_all_templates_and_error_handling(tmp_path: Path) -> None:
    tc = we.detect_writing_toolchain()
    if not tc["can_compile"]:
        pytest.skip("No local LaTeX compiler installed")
    files = tmp_path / "files"
    for tpl_id in ("blank_article", "physics_paper", "response_letter", "chinese_report"):
        created = we.create_from_template(files, tpl_id, f"{tpl_id}.tex")
        result = we.compile_tex(files, created["path"], render_pages=False)
        assert result["ok"] is True, f"{tpl_id} failed: {result['errors']}"

    broken = files / "broken.tex"
    broken.write_text(
        "\\documentclass{article}\n\\begin{document}\n\\undefinedmacroxyz\n\\end{document}\n",
        encoding="utf-8",
    )
    bad_res = we.compile_tex(files, "broken.tex", render_pages=False)
    assert bad_res["ok"] is False
    assert bad_res["errors"]
    assert bad_res["log_excerpt"]


def test_review_comments_ledger_and_scaffold_response_letter(tmp_path: Path) -> None:
    files = tmp_path / "files"
    files.mkdir()
    sample_report = (
        "Reviewer 1:\n"
        "1. Please extend the wall radius ratio scan from r_w/a = 2 to r_w/a = 4 & 6.\n"
        "Also verify 100% energy conservation.\n"
        "2. Clarify the dissipation sensitivity at Pm = 1.\n\n"
        "Reviewer 2:\n"
        "Comment 1: Improve Figure 1 axis labels (add units).\n"
    )
    comments = we.parse_review_comments(sample_report)
    assert len(comments) == 3
    assert comments[0]["id"] == "R1-1"
    assert comments[0]["reviewer"] == "Reviewer 1"
    assert "100% energy conservation" in comments[0]["quote"]
    assert comments[2]["id"] == "R2-1"
    assert comments[2]["reviewer"] == "Reviewer 2"

    # Empty default ledger
    empty = we.load_ledger(files)
    assert empty["exists"] is False
    assert empty["comments"] == []

    saved = we.save_ledger(
        files,
        {"manuscript": "main.tex", "baseline_snapshot": "v1-submitted", "comments": comments},
    )
    assert saved["exists"] is True
    reloaded = we.load_ledger(files)
    assert reloaded["exists"] is True
    assert len(reloaded["comments"]) == 3

    scaffold = we.scaffold_response_letter(files, reloaded)
    assert scaffold["created"] is True
    assert scaffold["path"] == "response_letter.tex"
    assert scaffold["comment_count"] == 3
    assert "% BEGIN_COMMENT R1-1" in scaffold["content"]
    assert r"100\% energy conservation" in scaffold["content"]
    assert r"4 \& 6" in scaffold["content"]

    tc = we.detect_writing_toolchain()
    if tc["can_compile"]:
        res = we.compile_tex(files, "response_letter.tex", render_pages=False)
        assert res["ok"] is True, res["errors"]

    # Extract from a plain text review file inside files/
    (files / "decision.txt").write_text(
        "First paragraph comment on convergence.\n\nSecond paragraph comment on figures.\n",
        encoding="utf-8",
    )
    from_file = we.extract_review_file_comments(files, "decision.txt")
    assert len(from_file) == 2
    assert from_file[0]["source"] == "decision.txt"

    # Extract from a real compiled PDF if available
    if tc["can_compile"] and (files / "response_letter.pdf").is_file():
        from_pdf = we.extract_review_file_comments(files, "response_letter.pdf")
        assert len(from_pdf) >= 1


def test_snapshot_name_validation(tmp_path: Path) -> None:
    files = tmp_path / "files"
    files.mkdir()
    for bad in ("", "../evil", ".hidden", "has space", "a/b"):
        with pytest.raises(ValueError):
            we.create_snapshot(files, bad)
