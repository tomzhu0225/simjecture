"""End-to-end HTTP API, security, and file-viewer PDF tests for the Writing workbench."""

from __future__ import annotations

import base64
import json
import os
import threading
from contextlib import contextmanager
from pathlib import Path

import httpx
import pytest

from conjecture_solver.web.application import SimjectureWebApplication
from conjecture_solver.web.file_viewer import read_file_view
from conjecture_solver.web.server import create_server

PNG_1X1 = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8/5+hHgAHggJ/PchI7wAAAABJRU5ErkJggg=="
)


@contextmanager
def live_server(tmp_path: Path):
    app = SimjectureWebApplication(runs_root=tmp_path / "runs", scan_roots=(tmp_path,))
    server = create_server(app, port=0, background_maintenance=False)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        headers = {
            "X-Simjecture-Token": server.control_token,
            "Content-Type": "application/json",
        }
        with httpx.Client(
            base_url=f"http://127.0.0.1:{server.server_port}",
            trust_env=False,
            timeout=120.0,
        ) as client:
            yield app, client, headers
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_replacing_writing_file_preserves_private_mode(tmp_path: Path):
    with live_server(tmp_path) as (app, client, headers):
        pid = app.workspace.create({"name": "Draft"})["id"]
        path = app.workspace.directory(pid) / "files" / "private.tex"
        path.write_text("initial")
        path.chmod(0o600)
        changed = client.post(
            "/api/workspace/writing/file",
            headers=headers,
            json={"project_id": pid, "path": path.name, "content": "revised"},
        )
        assert changed.status_code == 200 and path.read_text() == "revised"
        if os.name == "posix":
            assert path.stat().st_mode & 0o777 == 0o600


def test_writing_status_workspace_templates_and_file_crud(tmp_path: Path):
    with live_server(tmp_path) as (app, client, headers):
        conv = app.workspace.create({"name": "Overleaf Draft"})
        pid = conv["id"]

        st = client.get("/api/workspace/writing/status")
        assert st.status_code == 200
        status_body = st.json()
        assert status_body["word_diff_available"] is True
        assert "engines" in status_body

        ws_res = client.get("/api/workspace/writing/workspace", params={"project_id": pid})
        assert ws_res.status_code == 200
        ws_body = ws_res.json()
        assert ws_body["project_id"] == pid
        assert ws_body["scope"] == "conversation"
        assert len(ws_body["templates"]) >= 4
        assert ws_body["ledger"]["exists"] is False

        # Create from template
        created = client.post(
            "/api/workspace/writing/file",
            headers=headers,
            json={"project_id": pid, "template_id": "blank_article", "filename": "draft.tex"},
        )
        assert created.status_code == 200
        assert created.json()["path"] == "draft.tex"
        assert r"\documentclass" in created.json()["content"]

        # Read back
        read_res = client.get(
            "/api/workspace/writing/file", params={"project_id": pid, "path": "draft.tex"}
        )
        assert read_res.status_code == 200
        orig_sha = read_res.json()["sha256"]

        # Save update with expected_sha256 check
        updated_tex = read_res.json()["content"].replace("Introduction", "Motivation")
        save_res = client.post(
            "/api/workspace/writing/file",
            headers=headers,
            json={
                "project_id": pid,
                "path": "draft.tex",
                "content": updated_tex,
                "expected_sha256": orig_sha,
            },
        )
        assert save_res.status_code == 200
        assert save_res.json()["sha256"] != orig_sha

        # Stale expected_sha256 rejected with 409 conflict
        stale = client.post(
            "/api/workspace/writing/file",
            headers=headers,
            json={
                "project_id": pid,
                "path": "draft.tex",
                "content": "stale write",
                "expected_sha256": orig_sha,
            },
        )
        assert stale.status_code == 409
        assert stale.json()["error"] == "conflict"
        assert stale.json()["current_sha256"] == save_res.json()["sha256"]


def test_seed_compile_pdf_pages_snapshot_diff_and_file_viewer(tmp_path: Path):
    with live_server(tmp_path) as (app, client, headers):
        conv = app.workspace.create({"name": "Compile Preview"})
        pid = conv["id"]

        seeded = client.post(
            "/api/workspace/writing/seed-sample",
            headers=headers,
            json={"project_id": pid},
        )
        assert seeded.status_code == 200
        seed_body = seeded.json()
        assert seed_body["tex_relpath"] == "main.tex"
        assert any(s["name"] == "v0-initial" for s in seed_body["snapshots"])

        status = client.get("/api/workspace/writing/status").json()
        if not status["can_compile"]:
            pytest.skip("No local TeX engine available")

        comp = client.post(
            "/api/workspace/writing/compile",
            headers=headers,
            json={"project_id": pid, "path": "main.tex"},
        )
        assert comp.status_code == 200
        comp_body = comp.json()
        assert comp_body["ok"] is True
        assert comp_body["pdf_relpath"] == "main.pdf"
        assert comp_body["pdf_download_url"]
        if status["can_render_pdf"]:
            assert comp_body["page_count"] >= 1
            first_page = comp_body["pages"][0]
            assert "/api/workspace/writing/pdf-page?" in first_page["url"]

            # Fetch CSP-safe rendered PNG page
            png_res = client.get(first_page["url"])
            assert png_res.status_code == 200
            assert png_res.headers["content-type"] == "image/png"
            assert png_res.headers["x-frame-options"] == "DENY"
            assert png_res.content.startswith(b"\x89PNG\r\n\x1a\n")

            # Also verify path-based pdf-page lookup
            by_path = client.get(
                "/api/workspace/writing/pdf-page",
                params={"project_id": pid, "path": "main.pdf", "page": "1"},
            )
            assert by_path.status_code == 200
            assert by_path.content.startswith(b"\x89PNG\r\n\x1a\n")

            # Verify upgraded file_viewer returns inline PDF pages (not opaque binary)
            fv_res = client.get(
                "/api/workspace/file-content",
                params={"id": pid, "path": "main.pdf"},
            )
            assert fv_res.status_code == 200
            fv = fv_res.json()
            assert fv["kind"] == "pdf"
            assert fv["page_count"] >= 1
            assert fv["pages"][0]["url"].startswith("/api/workspace/writing/pdf-page?")

            # Verify .tex file exposes editable/writer metadata in file_viewer
            tex_fv = read_file_view(app.workspace.directory(pid), pid, "main.tex")
            assert tex_fv["editable"] is True
            assert tex_fv["can_open_in_writer"] is True

        # Snapshot current compiled state, modify main.tex, recompile, and diff
        snap = client.post(
            "/api/workspace/writing/snapshot",
            headers=headers,
            json={"project_id": pid, "name": "v1-compiled", "description": "After compile"},
        )
        assert snap.status_code == 200
        assert snap.json()["snapshot"]["name"] == "v1-compiled"

        cur_tex = client.get(
            "/api/workspace/writing/file", params={"project_id": pid, "path": "main.tex"}
        ).json()["content"]
        edited_tex = cur_tex.replace(r"\end{document}", "\nAdded revision remark.\n\\end{document}")
        assert (
            client.post(
                "/api/workspace/writing/file",
                headers=headers,
                json={"project_id": pid, "path": "main.tex", "content": edited_tex},
            ).status_code
            == 200
        )

        diff = client.post(
            "/api/workspace/writing/diff",
            headers=headers,
            json={"project_id": pid, "path": "main.tex", "snapshot": "v1-compiled"},
        )
        assert diff.status_code == 200
        diff_body = diff.json()
        assert diff_body["changed"] is True
        assert diff_body["stats"]["added_words"] >= 2
        assert "writing-dif-add" in diff_body["word_diff_html"]


def test_artifact_insertion_collection_scope_and_review_comments(tmp_path: Path):
    with live_server(tmp_path) as (app, client, headers):
        # Project collection containing one experiment conversation
        col = app.workspace.save_collection({"name": "Z-Pinch Paper"})
        conv = app.workspace.create({"name": "FLASH Runs", "collection": col["id"]})
        conv_dir = app.workspace.directory(conv["id"])
        sim_work = conv_dir / "simulations/001-scan/workspace"
        sim_work.mkdir(parents=True)
        (conv_dir / "simulations/001-scan/request.json").write_text(
            json.dumps({"id": "001-scan", "name": "Radius scan", "work_directory": str(sim_work)}),
            encoding="utf-8",
        )
        (sim_work / "growth_rate.png").write_bytes(PNG_1X1)

        # Query writing workspace at Project Collection scope
        ws_col = client.get(
            "/api/workspace/writing/workspace",
            params={"project_id": col["id"], "scope": "collection"},
        )
        assert ws_col.status_code == 200
        col_body = ws_col.json()
        assert col_body["scope"] == "collection"
        assert any(a["name"] == "growth_rate.png" for a in col_body["artifacts"])

        # Promote simulation artifact into collection figures/ with provenance
        ins = client.post(
            "/api/workspace/writing/insert-artifact",
            headers=headers,
            json={
                "project_id": col["id"],
                "scope": "collection",
                "source_kind": "simulation",
                "source_id": "001-scan",
                "source_path": "growth_rate.png",
                "conversation_id": conv["id"],
            },
        )
        assert ins.status_code == 200
        ins_body = ins.json()
        assert ins_body["target_path"] == "figures/growth_rate.png"
        assert r"\includegraphics" in ins_body["snippet"]
        assert len(ins_body["sha256"]) == 64
        col_dir = app.workspace.collection_path(col["id"])
        assert (col_dir / "files/figures/growth_rate.png").is_file()
        assert (col_dir / "files/.simjecture_writing/artifact_provenance.json").is_file()

        # Optional review comments import, status update, and response_letter scaffold
        imp = client.post(
            "/api/workspace/writing/comments",
            headers=headers,
            json={
                "project_id": col["id"],
                "scope": "collection",
                "action": "import_text",
                "text": "Reviewer 1:\n1. Clarify boundary conditions.\n2. Show convergence scan.",
            },
        )
        assert imp.status_code == 200
        assert imp.json()["added_count"] == 2
        first_id = imp.json()["ledger"]["comments"][0]["id"]

        upd = client.post(
            "/api/workspace/writing/comments",
            headers=headers,
            json={
                "project_id": col["id"],
                "scope": "collection",
                "action": "update_status",
                "comment_id": first_id,
                "status": "addressed",
                "notes": "Updated Section II.",
            },
        )
        assert upd.status_code == 200
        assert upd.json()["comment"]["status"] == "addressed"

        scaf = client.post(
            "/api/workspace/writing/comments",
            headers=headers,
            json={
                "project_id": col["id"],
                "scope": "collection",
                "action": "scaffold_response_letter",
            },
        )
        assert scaf.status_code == 200
        assert scaf.json()["path"] == "response_letter.tex"
        assert f"BEGIN_COMMENT {first_id}" in scaf.json()["content"]


def test_writing_api_security_auth_and_traversal_rejection(tmp_path: Path):
    with live_server(tmp_path) as (app, client, headers):
        conv = app.workspace.create({"name": "Security Check"})
        pid = conv["id"]
        files_dir = app.workspace.directory(pid) / "files"
        outside = tmp_path / "secret.txt"
        outside.write_text("do-not-read", encoding="utf-8")
        (files_dir / "link.tex").symlink_to(outside)

        # Missing CSRF/control token must fail with 403
        unauth = client.post(
            "/api/workspace/writing/file",
            json={"project_id": pid, "path": "a.tex", "content": "hi"},
        )
        assert unauth.status_code == 403

        # Traversal, hidden paths, and symlinks rejected
        for bad_path in ("../project.json", ".simjecture_writing/x", "link.tex", "/etc/passwd"):
            r_get = client.get(
                "/api/workspace/writing/file", params={"project_id": pid, "path": bad_path}
            )
            assert r_get.status_code == 400
            r_post = client.post(
                "/api/workspace/writing/file",
                headers=headers,
                json={"project_id": pid, "path": bad_path, "content": "x"},
            )
            assert r_post.status_code == 400
            r_pdf = client.get(
                "/api/workspace/writing/pdf-page",
                params={"project_id": pid, "path": bad_path, "page": "1"},
            )
            assert r_pdf.status_code == 400

        # Invalid render_key rejected
        bad_key = client.get(
            "/api/workspace/writing/pdf-page",
            params={"project_id": pid, "render_key": "../../etc", "page": "1"},
        )
        assert bad_key.status_code == 400


def test_writing_plugin_toggle_persistence_and_catalogue_card(tmp_path: Path):
    from conjecture_solver.web.server import STATIC_ASSETS
    from conjecture_solver.web.workspace import Workspace

    expected_assets = {"workspace-plugins.js", "workspace-writing.js", "workspace-writing.css"}
    assert expected_assets <= STATIC_ASSETS

    with live_server(tmp_path) as (app, client, headers):
        conv = app.workspace.create({"name": "Plugin Toggle Check"})
        pid = conv["id"]

        # Defaults to enabled: true
        st0 = client.get("/api/workspace/writing/status")
        assert st0.status_code == 200
        assert st0.json()["enabled"] is True
        assert st0.json()["plugin_id"] == "writing"

        ws0 = client.get("/api/workspace/writing/workspace", params={"project_id": pid})
        assert ws0.status_code == 200
        assert ws0.json()["enabled"] is True

        # Exposed as a plugin card in Research tools (#view-tools / catalogue)
        tools0 = client.get("/api/workspace/tools")
        assert tools0.status_code == 200
        card0 = next(c for c in tools0.json() if c["id"] == "writing")
        assert card0["kind"] == "plugin"
        assert card0["action"] == "plugin"
        assert card0["enabled"] is True
        assert card0["state"] == "enabled"

        # Disable plugin and verify persistence in runs_root/.simjecture_writing_plugin.json
        off = client.post(
            "/api/workspace/writing/plugin",
            headers=headers,
            json={"enabled": False},
        )
        assert off.status_code == 200
        assert off.json()["enabled"] is False
        state_file = tmp_path / "runs" / ".simjecture_writing_plugin.json"
        assert state_file.is_file()
        assert json.loads(state_file.read_text(encoding="utf-8"))["enabled"] is False

        assert client.get("/api/workspace/writing/status").json()["enabled"] is False
        tools1 = client.get("/api/workspace/tools").json()
        card1 = next(c for c in tools1 if c["id"] == "writing")
        assert card1["enabled"] is False
        assert card1["state"] == "disabled"

        # Persists across a fresh Workspace reload
        reloaded = Workspace(tmp_path / "runs" / ".workspace")
        reloaded_card = next(c for c in reloaded.catalogue() if c["id"] == "writing")
        assert reloaded_card["enabled"] is False

        # Re-enable plugin
        on = client.post(
            "/api/workspace/writing/plugin",
            headers=headers,
            json={"enabled": True},
        )
        assert on.status_code == 200
        assert on.json()["enabled"] is True
        assert client.get("/api/workspace/writing/status").json()["enabled"] is True

        # Rejects non-boolean payload and missing auth token
        bad = client.post(
            "/api/workspace/writing/plugin",
            headers=headers,
            json={"enabled": "yes"},
        )
        assert bad.status_code == 400
        unauth = client.post("/api/workspace/writing/plugin", json={"enabled": False})
        assert unauth.status_code == 403


def test_pdf_page_high_dpi_rendering_and_clamping(tmp_path: Path):
    import io

    from PIL import Image

    with live_server(tmp_path) as (app, client, headers):
        conv = app.workspace.create({"name": "DPI Zoom Test"})
        pid = conv["id"]
        status = client.get(f"/api/workspace/writing/status?project_id={pid}").json()
        if not status["can_compile"] or not status["can_render_pdf"]:
            pytest.skip("No local TeX engine or PDF renderer available")
        seeded = client.post(
            "/api/workspace/writing/seed-sample",
            headers=headers,
            json={"project_id": pid},
        )
        assert seeded.status_code == 200
        compiled = client.post(
            "/api/workspace/writing/compile",
            headers=headers,
            json={"project_id": pid, "path": "main.tex"},
        )
        assert compiled.status_code == 200
        assert compiled.json()["ok"] is True

        p150 = client.get(
            f"/api/workspace/writing/pdf-page?project_id={pid}&path=main.pdf&page=1&dpi=150"
        )
        p300 = client.get(
            f"/api/workspace/writing/pdf-page?project_id={pid}&path=main.pdf&page=1&dpi=300"
        )
        p999 = client.get(
            f"/api/workspace/writing/pdf-page?project_id={pid}&path=main.pdf&page=1&dpi=999"
        )
        bad = client.get(
            f"/api/workspace/writing/pdf-page?project_id={pid}&path=main.pdf&page=1&dpi=abc"
        )
        assert p150.status_code == 200 and p300.status_code == 200 and p999.status_code == 200
        assert bad.status_code == 400
        w150, _ = Image.open(io.BytesIO(p150.content)).size
        w300, _ = Image.open(io.BytesIO(p300.content)).size
        w999, _ = Image.open(io.BytesIO(p999.content)).size
        assert w300 > w150 * 1.8
        assert w999 == w300


def test_file_content_diff_against_saved_snapshot(tmp_path: Path):
    from conjecture_solver.web.file_viewer import capture_file_baseline

    with live_server(tmp_path) as (app, client, headers):
        conv = app.workspace.create({"name": "Version Diff Check"})
        pid = conv["id"]
        conv_dir = app.workspace.directory(pid)
        files_dir = conv_dir / "files"

        # Initial manuscript + bibliography + unchanged markdown notes
        (files_dir / "main.tex").write_text("line1\nline2\nline3\n", encoding="utf-8")
        (files_dir / "refs.bib").write_text("@article{a, title={Alpha}}\n", encoding="utf-8")

        # Save named version v1
        snap = client.post(
            "/api/workspace/writing/snapshot",
            headers=headers,
            json={"project_id": pid, "name": "v1"},
        )
        assert snap.status_code == 200
        assert snap.json()["snapshot"]["name"] == "v1"

        # Lightweight snapshots listing returns v1 manifest files and can_latexdiff flag
        snaps = client.get("/api/workspace/writing/snapshots", params={"project_id": pid})
        assert snaps.status_code == 200
        snaps_body = snaps.json()
        assert isinstance(snaps_body["can_latexdiff"], bool)
        assert len(snaps_body["snapshots"]) == 1
        assert snaps_body["snapshots"][0]["name"] == "v1"
        assert "main.tex" in snaps_body["snapshots"][0]["files"]

        # Edit 1 happens BEFORE a turn baseline is captured
        (files_dir / "main.tex").write_text("line1\nline2-edit1\nline3\n", encoding="utf-8")
        turn_dir = conv_dir / "turns" / "0001"
        turn_dir.mkdir(parents=True, exist_ok=True)
        capture_file_baseline(conv_dir, turn_dir)

        # Edit 2 happens AFTER the turn baseline, plus a brand-new post-snapshot file
        (files_dir / "main.tex").write_text(
            "line1\nline2-edit1\nline3\nline4-edit2\n", encoding="utf-8"
        )
        (files_dir / "notes.md").write_text("# Notes\nPost-v1 notes.\n", encoding="utf-8")

        # Default file-content (turn diff) only sees Edit 2
        turn_view = client.get(
            "/api/workspace/file-content", params={"id": pid, "path": "main.tex"}
        )
        assert turn_view.status_code == 200
        tv = turn_view.json()
        assert tv["change"] == "modified"
        assert tv["diff"]["added_lines"] == 1
        assert tv["diff"]["removed_lines"] == 0
        assert "against" not in tv

        # Comparing against v1 sees BOTH Edit 1 and Edit 2 in identical structured diff format
        snap_view = client.get(
            "/api/workspace/file-content",
            params={"id": pid, "path": "main.tex", "against": "v1"},
        )
        assert snap_view.status_code == 200
        sv = snap_view.json()
        assert sv["against"] == "v1"
        assert sv["existed_in_against"] is True
        assert sv["change"] == "modified"
        assert sv["diff"]["has_diff"] is True
        assert sv["diff"]["added_lines"] == 2
        assert sv["diff"]["removed_lines"] == 1
        assert any(r["type"] == "add" and r["text"] == "line2-edit1" for r in sv["diff"]["lines"])
        assert any(r["type"] == "add" and r["text"] == "line4-edit2" for r in sv["diff"]["lines"])

        # Unchanged file against v1 reports no diff
        same_view = client.get(
            "/api/workspace/file-content",
            params={"id": pid, "path": "refs.bib", "against": "v1"},
        )
        assert same_view.status_code == 200
        assert same_view.json()["change"] == "unchanged"
        assert same_view.json()["diff"]["has_diff"] is False

        # File that did not exist in v1 renders entirely as newly added (+2 -0)
        new_view = client.get(
            "/api/workspace/file-content",
            params={"id": pid, "path": "notes.md", "against": "v1"},
        )
        assert new_view.status_code == 200
        nv = new_view.json()
        assert nv["against"] == "v1"
        assert nv["existed_in_against"] is False
        assert nv["change"] == "created"
        assert nv["diff"]["has_diff"] is True
        assert nv["diff"]["added_lines"] == 2
        assert nv["diff"]["removed_lines"] == 0

        # Unknown or traversal snapshot names are rejected with HTTP 400
        for bad_snap in ("missing-v9", "../escape", ".hidden"):
            bad = client.get(
                "/api/workspace/file-content",
                params={"id": pid, "path": "main.tex", "against": bad_snap},
            )
            assert bad.status_code == 400
