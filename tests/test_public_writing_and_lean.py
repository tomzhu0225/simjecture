"""Tests for hosted Writing (LaTeX & PDF) endpoints, confinement, and Lean registry cards."""

from __future__ import annotations

import base64
import io
import json
import socket
import tempfile
import threading
import zipfile
from pathlib import Path

from fastapi.testclient import TestClient

from conjecture_solver.public.server import create_app
from conjecture_solver.public.worker_native import native_instructions

_MINIMAL_PDF = (
    b"%PDF-1.4\n1 0 obj<< /Type /Catalog /Pages 2 0 R >>endobj\n"
    b"2 0 obj<< /Type /Pages /Kids [3 0 R] /Count 1 >>endobj\n"
    b"3 0 obj<< /Type /Page /Parent 2 0 R /MediaBox [0 0 200 200] >>endobj\n"
    b"xref\n0 4\n0000000000 65535 f \n0000000009 00000 n \n"
    b"0000000058 00000 n \n0000000115 00000 n \n"
    b"trailer<< /Size 4 /Root 1 0 R >>\nstartxref\n182\n%%EOF\n"
)


def _new_session(app):
    client = TestClient(app)
    resp = client.post("/api/session", json={}, headers={"Origin": "http://testserver"})
    assert resp.status_code == 200
    client.headers["Origin"] = "http://testserver"
    client.headers["X-CSRF-Token"] = resp.json()["csrf_token"]
    return client


def test_hosted_writing_is_fail_closed_by_default(tmp_path):
    (tmp_path / "settings.json").write_text(json.dumps({"public_origin": "http://testserver"}))
    app = create_app(tmp_path, dispatch=False, secure_cookies=False)
    client = _new_session(app)
    boot = client.get("/api/workspace/bootstrap").json()
    assert boot["hosting"]["permissions"]["writing"] is False
    assert client.get("/api/workspace/writing/status").status_code == 404
    assert (
        client.post("/api/workspace/writing/seed-sample", json={"project_id": "x"}).status_code
        == 404
    )
    tool_ids = {t["id"] for t in client.get("/api/workspace/tools").json()}
    assert "writing" not in tool_ids


def test_hosted_writing_crud_snapshots_diff_comments_and_tenant_isolation(tmp_path):
    (tmp_path / "settings.json").write_text(
        json.dumps({"public_origin": "http://testserver", "writing_enabled": True})
    )
    app = create_app(tmp_path, dispatch=False, secure_cookies=False)
    alice = _new_session(app)
    bob = _new_session(app)

    boot = alice.get("/api/workspace/bootstrap").json()
    assert boot["hosting"]["permissions"]["writing"] is True
    status = alice.get("/api/workspace/writing/status")
    assert status.status_code == 200
    assert status.json()["enabled"] is True and status.json()["hosted"] is True
    # Tenants cannot disable the shared host Writing plugin.
    assert alice.post("/api/workspace/writing/plugin", json={"enabled": False}).status_code == 403

    proj = alice.post("/api/workspace/projects", json={"name": "Paper draft"}).json()
    pid = proj["id"]
    seeded = alice.post("/api/workspace/writing/seed-sample", json={"project_id": pid})
    assert seeded.status_code == 200
    ws = alice.get("/api/workspace/writing/workspace", params={"project_id": pid}).json()
    assert "main.tex" in ws["active_tex_candidates"]

    # Read, edit with optimistic concurrency, and reject stale base_sha256 with 409.
    file_res = alice.get(
        "/api/workspace/writing/file", params={"project_id": pid, "path": "main.tex"}
    )
    assert file_res.status_code == 200
    orig = file_res.json()
    snap = alice.post("/api/workspace/writing/snapshot", json={"project_id": pid, "name": "v1"})
    assert snap.status_code == 200
    updated = orig["content"] + "\n% Revised paragraph\n"
    save = alice.post(
        "/api/workspace/writing/file",
        json={
            "project_id": pid,
            "path": "main.tex",
            "content": updated,
            "base_sha256": orig["sha256"],
        },
    )
    assert save.status_code == 200
    conflict = alice.post(
        "/api/workspace/writing/file",
        json={
            "project_id": pid,
            "path": "main.tex",
            "content": "stale write",
            "base_sha256": orig["sha256"],
        },
    )
    assert conflict.status_code == 409
    assert conflict.json()["error"] == "conflict"

    # Word diff works against snapshot; git:HEAD and linked folders are rejected in hosted mode.
    diff_res = alice.post(
        "/api/workspace/writing/diff",
        json={
            "project_id": pid,
            "path": "main.tex",
            "snapshot": "v1",
            "compile_latexdiff": False,
            "include_visual_diff": False,
        },
    )
    assert diff_res.status_code == 200
    assert diff_res.json()["stats"]["added_lines"] >= 1
    assert (
        alice.post(
            "/api/workspace/writing/diff",
            json={"project_id": pid, "path": "main.tex", "snapshot": "git:HEAD"},
        ).status_code
        == 400
    )
    assert (
        alice.get(
            "/api/workspace/writing/file",
            params={"project_id": pid, "path": "main.tex", "root": "linked-1"},
        ).status_code
        == 403
    )

    # Reviewer comments work on the tenant's conversation.
    comments = alice.post(
        "/api/workspace/writing/comments",
        json={
            "project_id": pid,
            "action": "import_text",
            "text": "Reviewer 1:\n1. Clarify the boundary condition.\n",
        },
    )
    assert comments.status_code == 200 and comments.json()["added_count"] >= 1

    # Strict cross-tenant isolation: Bob cannot read or mutate Alice's manuscript.
    assert (
        bob.get(
            "/api/workspace/writing/file", params={"project_id": pid, "path": "main.tex"}
        ).status_code
        == 404
    )
    assert (
        bob.post(
            "/api/workspace/writing/file",
            json={"project_id": pid, "path": "main.tex", "content": "hijack"},
        ).status_code
        == 404
    )


def test_hosted_writing_compile_routes_through_lab_broker_and_lean_card_is_exposed(
    tmp_path, monkeypatch
):
    if not hasattr(socket, "AF_UNIX"):
        return
    registry_path = tmp_path / "registry.json"
    registry_path.write_text(
        json.dumps(
            {
                "tools": [
                    {
                        "id": "lean-4.24.0",
                        "name": "Lean 4 · Mathlib",
                        "family": "lean",
                        "runtime_only": True,
                        "qualified": True,
                        "binary": "/opt/simjecture-public/tools/releases/0.9.0/bin/lean-python",
                        "scope": "Lean 4.24.0 and Mathlib formal theorem checker.",
                        "qualification": "Confined Lean health check passed.",
                    }
                ]
            }
        )
    )
    with tempfile.TemporaryDirectory(prefix="sim-tex-") as sock_dir:
        sock_path = Path(sock_dir) / "lab.sock"
        (tmp_path / "settings.json").write_text(
            json.dumps(
                {
                    "public_origin": "http://testserver",
                    "writing_enabled": True,
                    "executor_qualified": True,
                    "executor_socket": str(sock_path),
                    "tools_registry": str(registry_path),
                }
            )
        )
        received = []
        out_buf = io.BytesIO()
        with zipfile.ZipFile(out_buf, "w", compression=zipfile.ZIP_STORED) as zf:
            zf.writestr("tex_out/output.pdf", _MINIMAL_PDF)
            zf.writestr("tex_out/output.log", "This is pdfTeX\nOutput written on main.pdf\n")
            zf.writestr(
                "tex_out/meta.json",
                json.dumps({"returncode": 0, "stdout": "", "stderr": ""}),
            )
        encoded_out = base64.b64encode(out_buf.getvalue()).decode("ascii")

        def serve_once():
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as srv:
                srv.bind(str(sock_path))
                srv.listen(1)
                conn, _ = srv.accept()
                with conn:
                    raw = conn.makefile("rb").readline(16 * 1024**2)
                    req = json.loads(raw)
                    received.append(req)
                    reply = {
                        "returncode": 0,
                        "stop_reason": "",
                        "stdout": "",
                        "stderr": "",
                        "outputs": encoded_out,
                    }
                    conn.sendall(json.dumps(reply).encode("utf-8") + b"\n")

        thread = threading.Thread(target=serve_once, daemon=True)
        thread.start()
        for _ in range(50):
            if sock_path.exists():
                break
            threading.Event().wait(0.02)

        monkeypatch.setattr(
            "conjecture_solver.writing_engine.detect_writing_toolchain",
            lambda force_refresh=False: {
                "ready": True,
                "can_compile": True,
                "can_render_pdf": False,
                "can_latexdiff": False,
                "preferred_engine": "pdflatex",
                "engines": {
                    "pdflatex": {"available": True, "path": "/usr/bin/pdflatex"},
                    "bibtex": {"available": True, "path": "/usr/bin/bibtex"},
                    "biber": {"available": True, "path": "/usr/bin/biber"},
                },
                "aux_tools": {},
                "diff_tools": {},
            },
        )
        app = create_app(tmp_path, dispatch=False, secure_cookies=False)
        client = _new_session(app)
        tools = {t["id"]: t for t in client.get("/api/workspace/tools").json()}
        assert "lean" in tools and tools["lean"]["installed"] is True
        assert "writing" in tools and tools["writing"]["kind"] == "plugin"
        instr = native_instructions(app.state.store)
        assert "lean-4.24.0" in instr and "LaTeX" in instr

        proj = client.post("/api/workspace/projects", json={"name": "Broker TeX"}).json()
        pid = proj["id"]
        assert (
            client.post(
                "/api/workspace/writing/file",
                json={
                    "project_id": pid,
                    "path": "main.tex",
                    "content": "\\documentclass{article}\\begin{document}Hi\\end{document}",
                },
            ).status_code
            == 200
        )
        comp = client.post(
            "/api/workspace/writing/compile",
            json={"project_id": pid, "path": "main.tex", "engine": "pdflatex"},
        )
        thread.join(timeout=5)
        assert comp.status_code == 200
        data = comp.json()
        assert data["ok"] is True and data["pdf_relpath"] == "main.pdf"
        assert received and "python .simjecture-tex-driver.py" in received[0]["command"]
        with zipfile.ZipFile(io.BytesIO(base64.b64decode(received[0]["inputs"]))) as zf:
            job_cfg = json.loads(zf.read(".simjecture-tex-job.json").decode("utf-8"))
        assert job_cfg["bibtex_bin"] == "/usr/bin/bibtex"
        assert job_cfg["biber_bin"] == "/usr/bin/biber"
        assert (app.state.workspace.files_root(pid) / "main.pdf").read_bytes() == _MINIMAL_PDF
        from conjecture_solver.public.workspace_writing import (
            _LATEXDIFF_BROKER_DRIVER,
            _TEX_BROKER_DRIVER,
        )

        assert '".simjecture_diff_tmp.tex"' not in _LATEXDIFF_BROKER_DRIVER
        assert '"simjecture_diff_tmp.tex"' in _LATEXDIFF_BROKER_DRIVER
        assert ".simjecture-tex-build" not in _TEX_BROKER_DRIVER
        assert '"simjecture_tex_build"' in _TEX_BROKER_DRIVER


def test_hosted_pdf_file_content_renders_pages_when_writing_enabled(tmp_path, monkeypatch):
    (tmp_path / "settings.json").write_text(
        json.dumps({"public_origin": "http://testserver", "writing_enabled": True})
    )
    app = create_app(tmp_path, dispatch=False, secure_cookies=False)
    client = _new_session(app)
    proj = client.post("/api/workspace/projects", json={"name": "PDF preview"}).json()
    pid = proj["id"]
    pdf_path = app.state.workspace.files_root(pid) / "generated" / "paper.pdf"
    pdf_path.parent.mkdir(parents=True, exist_ok=True)
    pdf_path.write_bytes(_MINIMAL_PDF)

    monkeypatch.setattr(
        "conjecture_solver.writing.pdf_render._render_pdf_file_cached",
        lambda files_root, path, dpi=150: {
            "ok": True,
            "sha256": "abc123def456",
            "page_count": 1,
            "pages": [{"page": 1, "width": 800, "height": 1000, "bytes": 1234}],
        },
    )
    res = client.get(
        "/api/workspace/file-content", params={"id": pid, "path": "generated/paper.pdf"}
    )
    assert res.status_code == 200
    body = res.json()
    assert body["kind"] == "pdf"
    assert body["total_pages"] == 1
    assert len(body["pages"]) == 1
    assert "/api/workspace/writing/pdf-page?" in body["pages"][0]["url"]
    assert "render_key=abc123def456" in body["pages"][0]["url"]


def test_choose_engine_selects_xelatex_for_ctex_documentclass_and_cjk():
    from conjecture_solver.writing.compiler import _choose_engine

    tc = {
        "engines": {
            "tectonic": {"available": False, "path": None},
            "pdflatex": {"available": True, "path": "/usr/bin/pdflatex"},
            "xelatex": {"available": True, "path": "/usr/bin/xelatex"},
            "lualatex": {"available": True, "path": "/usr/bin/lualatex"},
        }
    }
    assert (
        _choose_engine(r"\documentclass{ctexart}\begin{document}你好\end{document}", "auto", tc)[0]
        == "xelatex"
    )
    assert (
        _choose_engine(r"\documentclass{article}\begin{document}中文\end{document}", "auto", tc)[0]
        == "xelatex"
    )
    assert (
        _choose_engine(r"\documentclass{article}\begin{document}Hello\end{document}", "auto", tc)[0]
        == "pdflatex"
    )
    assert (
        _choose_engine(
            r"\documentclass{article}\usepackage{CJKutf8}\begin{document}中文\end{document}",
            "auto",
            tc,
        )[0]
        == "pdflatex"
    )
