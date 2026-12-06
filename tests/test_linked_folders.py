"""Tests for Linked Folders (derived Project folders, OS ro, 403/409, git/turn diff, compile)."""

from __future__ import annotations

import hashlib
import subprocess
import threading
from contextlib import contextmanager
from pathlib import Path

import httpx
import pytest

from conjecture_solver.linked_folders import conversation_roots
from conjecture_solver.web.application import SimjectureWebApplication
from conjecture_solver.web.file_viewer import capture_file_baseline, describe_project_files
from conjecture_solver.web.server import create_server
from conjecture_solver.workspace_agent import (
    _resolve_agent_read_path,
    _resolve_agent_write_path,
)


def _tree_hash(root: Path) -> str:
    """Recursive SHA-256 digest of every entry (excluding nothing) under ``root``."""
    h = hashlib.sha256()
    for p in sorted(root.rglob("*")):
        rel = p.relative_to(root).as_posix()
        if p.is_symlink():
            h.update(f"L:{rel}:{p.readlink()}\n".encode())
        elif p.is_dir():
            h.update(f"D:{rel}\n".encode())
        else:
            h.update(f"F:{rel}:{hashlib.sha256(p.read_bytes()).hexdigest()}\n".encode())
    return h.hexdigest()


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


def test_folder_registry_validation_optional_label_and_derived_membership(tmp_path: Path):
    with live_server(tmp_path) as (app, client, headers):
        col = app.workspace.save_collection({"name": "Plasma Paper"})
        cid = col["id"]
        # Pre-existing conversation in the Project before any folders are added
        conv_existing = app.workspace.create({"name": "Existing Conv", "collection": cid})["id"]

        paper_a = tmp_path / "group-a" / "paper"
        paper_b = tmp_path / "group-b" / "paper"
        paper_a.mkdir(parents=True)
        paper_b.mkdir(parents=True)
        (paper_a / "main.tex").write_text("hello\n", encoding="utf-8")
        sym_dir = tmp_path / "sym-escape"
        sym_dir.symlink_to(paper_a)
        runs_sub = tmp_path / "runs" / "nested"
        runs_sub.mkdir(parents=True)

        # Validation rejects broad/system dirs, home, runs root, enclosing dir, symlink, relative
        for bad in [
            "/",
            "/tmp",
            "/etc",
            str(Path.home()),
            str(tmp_path / "runs"),
            str(runs_sub),
            str(tmp_path),
            str(sym_dir),
            "relative/path",
            str(tmp_path / "does-not-exist"),
        ]:
            res = client.post(
                "/api/workspace/folders",
                headers=headers,
                json={"collection_id": cid, "path": bad},
            )
            assert res.status_code == 400, f"Expected 400 for {bad}, got {res.status_code}"

        # Label is optional -> defaults to folder basename, deduplicated across same basenames
        a1 = client.post(
            "/api/workspace/folders",
            headers=headers,
            json={"collection_id": cid, "path": str(paper_a)},
        )
        assert a1.status_code == 200
        assert a1.json()["label"] == "paper"
        assert a1.json()["id"] == "paper"
        assert a1.json()["mode"] == "rw"
        assert a1.json()["writable"] is True

        a2 = client.post(
            "/api/workspace/folders",
            headers=headers,
            json={"collection_id": cid, "path": str(paper_b)},
        )
        assert a2.status_code == 200
        assert a2.json()["label"] == "paper (2)"
        assert a2.json()["id"] == "paper-2"

        # Immediately derived in BOTH existing and newly created Project conversations; #1=primary
        conv_new = app.workspace.create({"name": "New Conv", "collection": cid})["id"]
        for conv_id in (conv_existing, conv_new):
            atts = client.get(
                "/api/workspace/conversation-folders", params={"project_id": conv_id}
            ).json()["attachments"]
            assert [a["folder_id"] for a in atts] == ["paper", "paper-2"]
            assert atts[0]["primary"] is True
            assert atts[1]["primary"] is False
            assert atts[0]["mode"] == "rw"

        # Rename works; legacy defaults endpoint stays backward-compatible no-op
        upd = client.post(
            "/api/workspace/folders/update",
            headers=headers,
            json={"collection_id": cid, "folder_id": "paper", "label": "Main Paper"},
        )
        assert upd.status_code == 200
        assert upd.json()["label"] == "Main Paper"
        assert (
            client.post(
                "/api/workspace/folders/defaults",
                headers=headers,
                json={"collection_id": cid, "defaults": []},
            ).status_code
            == 200
        )

        # Remove detaches from all conversations immediately without deleting disk files
        rem = client.post(
            "/api/workspace/folders/remove",
            headers=headers,
            json={"collection_id": cid, "folder_id": "paper"},
        )
        assert rem.status_code == 200
        assert (paper_a / "main.tex").is_file()
        atts_after = client.get(
            "/api/workspace/conversation-folders", params={"project_id": conv_existing}
        ).json()["attachments"]
        assert [a["folder_id"] for a in atts_after] == ["paper-2"]
        assert atts_after[0]["primary"] is True


def test_adhoc_also_editing_os_ro_403_and_conflict_409(tmp_path: Path):
    folder_rw = tmp_path / "shared-paper"
    folder_rw.mkdir()
    (folder_rw / "paper.tex").write_text("line 1\n", encoding="utf-8")
    folder_ro = tmp_path / "locked-data"
    folder_ro.mkdir()
    (folder_ro / "notes.txt").write_text("immutable\n", encoding="utf-8")
    folder_ro.chmod(0o555)
    try:
        with live_server(tmp_path) as (app, client, headers):
            col = app.workspace.save_collection({"name": "Proj"})
            cid = col["id"]
            f_rw = client.post(
                "/api/workspace/folders",
                headers=headers,
                json={"collection_id": cid, "path": str(folder_rw)},
            ).json()["id"]
            f_ro = client.post(
                "/api/workspace/folders",
                headers=headers,
                json={"collection_id": cid, "path": str(folder_ro)},
            ).json()["id"]

            conv_a = app.workspace.create({"name": "Conv A", "collection": cid})["id"]
            conv_b = app.workspace.create({"name": "Conv B", "collection": cid})["id"]
            conv_free = app.workspace.create({"name": "Standalone"})["id"]

            # Standalone conversation attaches ad-hoc path only (label defaults to basename)
            adhoc = client.post(
                "/api/workspace/conversation-folders",
                headers=headers,
                json={"project_id": conv_free, "attachments": [{"path": str(folder_ro)}]},
            )
            assert adhoc.status_code == 200
            att0 = adhoc.json()["attachments"][0]
            assert att0["adhoc"] is True
            assert att0["label"] == "locked-data"
            assert att0["primary"] is True
            assert att0["mode"] == "ro"

            # also_editing automatically warns across sibling conversations in the same Project
            a_atts = client.get(
                "/api/workspace/conversation-folders", params={"project_id": conv_a}
            ).json()["attachments"]
            rw_att = next(a for a in a_atts if a["folder_id"] == f_rw)
            ro_att = next(a for a in a_atts if a["folder_id"] == f_ro)
            assert any(x["project_id"] == conv_b for x in rw_att["also_editing"])
            assert ro_att["mode"] == "ro"

            # Automatic OS read-only refuses writes with 403
            ro_write = client.post(
                "/api/workspace/writing/file",
                headers=headers,
                json={
                    "project_id": conv_a,
                    "root": f_ro,
                    "path": "notes.txt",
                    "content": "nope",
                },
            )
            assert ro_write.status_code == 403
            ro_seed = client.post(
                "/api/workspace/writing/seed-sample",
                headers=headers,
                json={"project_id": conv_a, "root": f_ro},
            )
            assert ro_seed.status_code == 403

            # Conflict check: external disk edit -> save with stale base_sha256 -> 409
            view = client.get(
                "/api/workspace/file-content",
                params={"id": conv_a, "root": f_rw, "path": "paper.tex"},
            )
            assert view.status_code == 200
            old_sha = view.json()["sha256"]
            (folder_rw / "paper.tex").write_text("external edit!\n", encoding="utf-8")
            conflict = client.post(
                "/api/workspace/writing/file",
                headers=headers,
                json={
                    "project_id": conv_a,
                    "root": f_rw,
                    "path": "paper.tex",
                    "content": "my edit\n",
                    "base_sha256": old_sha,
                },
            )
            assert conflict.status_code == 409
            cbody = conflict.json()
            assert cbody["error"] == "conflict"
            assert cbody["current_sha256"] != old_sha
            assert isinstance(cbody["current_mtime"], float)

            # Overwrite with current_sha256 succeeds
            ok = client.post(
                "/api/workspace/writing/file",
                headers=headers,
                json={
                    "project_id": conv_a,
                    "root": f_rw,
                    "path": "paper.tex",
                    "content": "my edit\n",
                    "base_sha256": cbody["current_sha256"],
                },
            )
            assert ok.status_code == 200
            assert (folder_rw / "paper.tex").read_text(encoding="utf-8") == "my edit\n"
    finally:
        folder_ro.chmod(0o755)


def test_git_head_diff_turn_diff_and_ignore_rules(tmp_path: Path):
    repo = tmp_path / "git-paper"
    repo.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    (repo / "main.tex").write_text("alpha\nbeta\n", encoding="utf-8")
    subprocess.run(["git", "add", "main.tex"], cwd=repo, check=True)
    subprocess.run(
        [
            "git",
            "-c",
            "user.email=test@example.com",
            "-c",
            "user.name=Test",
            "commit",
            "-q",
            "-m",
            "init",
        ],
        cwd=repo,
        check=True,
    )
    (repo / "node_modules").mkdir()
    (repo / "node_modules/x.js").write_text("ignore me\n", encoding="utf-8")
    (repo / "__pycache__").mkdir()
    (repo / "__pycache__/m.pyc").write_bytes(b"\x00\x01")
    (repo / "main.aux").write_text("aux\n", encoding="utf-8")
    (repo / "main.tex").write_text("alpha\ngamma\n", encoding="utf-8")

    before_hash = _tree_hash(repo)
    with live_server(tmp_path) as (app, client, headers):
        conv_id = app.workspace.create({"name": "Git Diff Conv"})["id"]
        att = client.post(
            "/api/workspace/conversation-folders",
            headers=headers,
            json={"project_id": conv_id, "attachments": [{"path": str(repo), "label": "cpl"}]},
        )
        assert att.status_code == 200
        assert att.json()["attachments"][0]["is_git"] is True

        # Listing ignores .git, node_modules, __pycache__, .aux
        proj = client.get("/api/workspace/project", params={"id": conv_id}).json()
        linked_names = [f["name"] for f in proj["files"] if f["root"] == "cpl"]
        assert "main.tex" in linked_names
        assert all(
            "node_modules" not in n and "__pycache__" not in n and not n.endswith(".aux")
            for n in linked_names
        )

        # git:HEAD diff via file-content and writing/diff (read-only)
        fv_git = client.get(
            "/api/workspace/file-content",
            params={"id": conv_id, "root": "cpl", "path": "main.tex", "against": "git:HEAD"},
        )
        assert fv_git.status_code == 200
        gbody = fv_git.json()
        assert gbody["against"] == "git:HEAD"
        assert gbody["diff"]["has_diff"] is True
        g_lines = gbody["diff"]["lines"]
        assert any(line["type"] == "del" and line["text"] == "beta" for line in g_lines)
        assert any(line["type"] == "add" and line["text"] == "gamma" for line in g_lines)

        w_git = client.post(
            "/api/workspace/writing/diff",
            headers=headers,
            json={"project_id": conv_id, "root": "cpl", "path": "main.tex", "against": "git:HEAD"},
        )
        assert w_git.status_code == 200
        assert w_git.json()["changed"] is True

        # Turn baseline on linked root (never writes into repo!)
        conv_dir = app.workspace.directory(conv_id)
        turn_dir = conv_dir / "turns/0001"
        turn_dir.mkdir(parents=True)
        roots = conversation_roots(app.workspace, conv_id)
        capture_file_baseline(conv_dir, turn_dir, linked_roots=roots)
        assert _tree_hash(repo) == before_hash

        # Simulate edit after turn baseline
        (repo / "main.tex").write_text("alpha\ngamma\ndelta\n", encoding="utf-8")
        _, edited = describe_project_files(conv_dir, linked_roots=roots)
        assert any(
            e["root"] == "cpl" and e["name"] == "main.tex" and e["change"] == "modified"
            for e in edited
        )
        fv_turn = client.get(
            "/api/workspace/file-content",
            params={"id": conv_id, "root": "cpl", "path": "main.tex", "against": "turn"},
        )
        assert fv_turn.status_code == 200
        t_lines = fv_turn.json()["diff"]["lines"]
        assert any(line["type"] == "add" and line["text"] == "delta" for line in t_lines)


def test_compile_copies_only_pdf_when_writable_and_out_of_tree_when_os_ro(tmp_path: Path):
    tex_src = (
        "\\documentclass{article}\n"
        "\\begin{document}\n"
        "Hello linked folder.\n"
        "\\end{document}\n"
    )
    rw_paper = tmp_path / "rw-compile"
    ro_paper = tmp_path / "ro-compile"
    rw_paper.mkdir()
    ro_paper.mkdir()
    (rw_paper / "doc.tex").write_text(tex_src, encoding="utf-8")
    (ro_paper / "doc.tex").write_text(tex_src, encoding="utf-8")
    ro_paper.chmod(0o555)
    try:
        with live_server(tmp_path) as (app, client, headers):
            status = client.get("/api/workspace/writing/status").json()
            if not status["can_compile"]:
                pytest.skip("No local TeX engine available")

            col = app.workspace.save_collection({"name": "Compile Proj"})
            cid = col["id"]
            f_rw = client.post(
                "/api/workspace/folders",
                headers=headers,
                json={"collection_id": cid, "path": str(rw_paper)},
            ).json()["id"]
            f_ro = client.post(
                "/api/workspace/folders",
                headers=headers,
                json={"collection_id": cid, "path": str(ro_paper)},
            ).json()["id"]
            conv_id = app.workspace.create({"name": "Compile Conv", "collection": cid})["id"]

            # 1. Writable folder: builds in hidden state dir, copies ONLY final doc.pdf beside .tex
            comp_rw = client.post(
                "/api/workspace/writing/compile",
                headers=headers,
                json={"project_id": conv_id, "root": f_rw, "path": "doc.tex"},
            )
            assert comp_rw.status_code == 200
            rw_body = comp_rw.json()
            assert rw_body["ok"] is True
            assert rw_body["out_of_tree"] is False
            assert sorted(p.name for p in rw_paper.iterdir()) == ["doc.pdf", "doc.tex"]
            if status["can_render_pdf"]:
                assert rw_body["page_count"] >= 1
                png = client.get(rw_body["pages"][0]["url"])
                assert png.status_code == 200
                assert png.content.startswith(b"\x89PNG\r\n\x1a\n")
            dl_rw = client.get(rw_body["pdf_download_url"])
            assert dl_rw.status_code == 200
            assert dl_rw.content.startswith(b"%PDF")

            # 2. OS-read-only folder: stays strictly out-of-tree, ZERO bytes written to folder
            ro_before = _tree_hash(ro_paper)
            comp_ro = client.post(
                "/api/workspace/writing/compile",
                headers=headers,
                json={"project_id": conv_id, "root": f_ro, "path": "doc.tex"},
            )
            assert comp_ro.status_code == 200
            ro_body = comp_ro.json()
            assert ro_body["ok"] is True
            assert ro_body["out_of_tree"] is True
            assert _tree_hash(ro_paper) == ro_before
            assert not (ro_paper / "doc.pdf").exists()
            assert not (ro_paper / ".simjecture_writing").exists()
            if status["can_render_pdf"]:
                png_ro = client.get(ro_body["pages"][0]["url"])
                assert png_ro.status_code == 200
                assert png_ro.content.startswith(b"\x89PNG\r\n\x1a\n")
            dl_ro = client.get(ro_body["pdf_download_url"])
            assert dl_ro.status_code == 200
            assert dl_ro.content.startswith(b"%PDF")
    finally:
        ro_paper.chmod(0o755)


def test_interactive_agent_cwd_prompt_and_os_ro_enforcement(tmp_path: Path, monkeypatch):
    from conjecture_solver.web.workspace import Workspace

    ws = Workspace(tmp_path / "runs/.workspace")
    rw_dir = tmp_path / "rw-paper"
    ro_dir = tmp_path / "ro-data"
    outside_dir = tmp_path / "unrelated"
    for d in (rw_dir, ro_dir, outside_dir):
        d.mkdir()
    (rw_dir / "draft.tex").write_text("draft\n", encoding="utf-8")
    (ro_dir / "table.csv").write_text("x,y\n1,2\n", encoding="utf-8")
    (outside_dir / "secret.txt").write_text("nope\n", encoding="utf-8")
    ro_dir.chmod(0o555)
    try:
        col = ws.save_collection({"name": "Agent Proj"})
        ws.add_folder({"collection_id": col["id"], "path": str(rw_dir), "label": "paper"})
        ws.add_folder({"collection_id": col["id"], "path": str(ro_dir), "label": "data"})
        cid = ws.create({"name": "Agent Test", "collection": col["id"]})["id"]

        # First Project folder is automatically primary; OS-ro folder blocks write_file
        draft = (rw_dir / "draft.tex").resolve()
        table = (ro_dir / "table.csv").resolve()
        assert _resolve_agent_read_path(rw_dir, "draft.tex", cid, ws) == draft
        assert _resolve_agent_read_path(rw_dir, str(table), cid, ws) == table
        assert _resolve_agent_write_path(rw_dir, "draft.tex", cid, ws) == draft
        scratch = ws.directory(cid) / "files"
        tmp_py = (scratch / "tmp.py").resolve()
        assert _resolve_agent_write_path(rw_dir, str(tmp_py), cid, ws) == tmp_py
        with pytest.raises(PermissionError, match="read-only"):
            _resolve_agent_write_path(rw_dir, str(table), cid, ws)
        with pytest.raises(ValueError):
            _resolve_agent_write_path(rw_dir, str(outside_dir / "secret.txt"), cid, ws)
        with pytest.raises(ValueError):
            _resolve_agent_read_path(rw_dir, str(outside_dir / "secret.txt"), cid, ws)

        captured: dict[str, object] = {}

        def fake_spawn(command, directory, log, extra_env=None):
            captured["command"] = list(command)
            return {}

        monkeypatch.setattr("conjecture_solver.web.workspace.spawn", fake_spawn)
        monkeypatch.setattr(ws, "inventory_context", lambda: "")
        ws.save_api(
            {"base_url": "http://127.0.0.1:9999/v1", "api_key": "test", "model": "test-model"}
        )
        ws.select_agent(cid, {"backend": "builtin", "model": "test-model"})
        ws.send(cid, {"message": "Check draft.tex"})
        cmd = captured["command"]
        assert cmd[cmd.index("--cwd") + 1] == str(rw_dir.resolve())
        turns = sorted((ws.directory(cid) / "turns").iterdir())
        prompt_txt = (turns[-1] / "prompt.txt").read_text(encoding="utf-8")
        assert "ATTACHED LINKED FOLDERS" in prompt_txt
        assert str(rw_dir.resolve()) in prompt_txt
        assert "READ-ONLY" in prompt_txt
        assert (turns[-1] / "file_baseline.json").is_file()
    finally:
        ro_dir.chmod(0o755)
