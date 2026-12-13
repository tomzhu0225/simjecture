"""Tests for hosted public Showcase Mode (read-only browsing, writing/study/swarm, and cloning)."""

from __future__ import annotations

import json
from pathlib import Path

from fastapi.testclient import TestClient

from conjecture_solver.public.server import create_app


def _make_minimal_showcase(root: Path, slug: str = "iter-demo") -> Path:
    showcase_root = root / "showcase"
    bundle = showcase_root / slug
    files = bundle / "files"
    (files / "report").mkdir(parents=True)
    (files / "lean").mkdir(parents=True)
    (bundle / "simulations" / "sim-1").mkdir(parents=True)
    (bundle / "swarms").mkdir(parents=True)
    for sub in ("experiments", "reviews", "research", "commitments", "methods"):
        (bundle / "study" / sub).mkdir(parents=True)

    tex_v1 = "\\documentclass{article}\n\\begin{document}\nPhase 1 draft.\n\\end{document}\n"
    tex_v2 = (
        "\\documentclass{article}\n\\begin{document}\n"
        "Phase 1-4 complete with Lean 4 proofs.\n\\end{document}\n"
    )
    (files / "report" / "paper.tex").write_text(tex_v2, encoding="utf-8")
    (files / "lean" / "Cert.lean").write_text("theorem ok : True := trivial\n", encoding="utf-8")
    (files / "README.md").write_text("# Demo Showcase\n", encoding="utf-8")

    # Pre-saved writing snapshot for read-only diff.
    snap_dir = files / ".simjecture_writing" / "snapshots" / "v0.1"
    (snap_dir / "files" / "report").mkdir(parents=True)
    (snap_dir / "files" / "report" / "paper.tex").write_text(tex_v1, encoding="utf-8")
    (snap_dir / "manifest.json").write_text(
        json.dumps(
            {
                "name": "v0.1",
                "description": "Initial draft",
                "created_at": 1700000000.0,
                "files": {"report/paper.tex": {"bytes": len(tex_v1)}},
            }
        ),
        encoding="utf-8",
    )

    # Pre-rendered PDF cache + minimal PDF file.
    pdf_bytes = b"%PDF-1.4\n%%EOF\n"
    (files / "report" / "paper.pdf").write_bytes(pdf_bytes)
    import hashlib

    pdf_sha = hashlib.sha256(pdf_bytes).hexdigest()
    render_dir = files / ".simjecture_writing" / "renders" / pdf_sha
    render_dir.mkdir(parents=True)
    png_stub = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
    (render_dir / "page_001.png").write_bytes(png_stub)
    (render_dir / "meta.json").write_text(
        json.dumps(
            {
                "ok": True,
                "sha256": pdf_sha,
                "dpi": 144,
                "page_count": 1,
                "total_pages": 1,
                "pages": [
                    {
                        "page": 1,
                        "width": 100,
                        "height": 140,
                        "bytes": len(png_stub),
                        "render_key": pdf_sha,
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    (bundle / "simulations" / "sim-1" / "summary.json").write_text(
        json.dumps({"dTe_rel": 0.0292}), encoding="utf-8"
    )
    (bundle / "swarms" / "swarm-1.json").write_text(
        json.dumps(
            {
                "id": "swarm-1",
                "title": "Demo Swarm",
                "status": "completed",
                "live": False,
                "counts": {"total": 2, "active": 0, "succeeded": 2, "failed": 0},
                "members": [
                    {
                        "name": "optics-worker",
                        "role": "researcher",
                        "stage": 1,
                        "status": "succeeded",
                    },
                    {
                        "name": "lean-certifier",
                        "role": "verifier",
                        "stage": 2,
                        "status": "succeeded",
                    },
                ],
                "board": [],
            }
        ),
        encoding="utf-8",
    )

    study_id = f"showcase-study:{slug}"
    (bundle / "study" / "research.json").write_text(
        json.dumps(
            {
                "schema_version": 3,
                "study_id": "iter-demo-study",
                "status": "completed",
                "workflow": "minimal",
                "completion_policy": "repair",
                "hypothesis": "Demo hypothesis for ITER PTS showcase test.",
                "created_at": 1700000000.0,
                "deadline": 1700003600.0,
            }
        ),
        encoding="utf-8",
    )
    (bundle / "study" / "STUDY_LEDGER.md").write_text("# Ledger\n- Step 01 ok\n", encoding="utf-8")
    (bundle / "study" / "research" / "RESULTS.md").write_text(
        "# Results\nPassed.\n", encoding="utf-8"
    )
    (bundle / "study" / "experiments" / "exp_1.json").write_text(
        json.dumps(
            {
                "id": "exp_1",
                "key": "phase1",
                "status": "succeeded",
                "created_at": 1700000100.0,
                "started_at": 1700000101.0,
                "binding": {"source": "run.py", "args": [], "inputs": {}},
                "outputs": [],
                "execution": {"returncode": 0, "wall_seconds": 1.2, "stdout": "ok\n", "stderr": ""},
                "artifacts": {},
            }
        ),
        encoding="utf-8",
    )
    (bundle / "study" / "reviews" / "rev_1.json").write_text(
        json.dumps(
            {
                "id": "rev_1",
                "status": "resolved",
                "claim": "root",
                "disposition": "falsified",
                "experiments": ["exp_1"],
                "conclusion": "Falsified baseline design.",
                "verdict": {
                    "claim_id": "root",
                    "decision": "approved",
                    "disposition": "falsified",
                    "rationale": "Checked.",
                },
            }
        ),
        encoding="utf-8",
    )

    meta = {
        "slug": slug,
        "id": f"showcase:{slug}",
        "name": "ITER PTS Demo",
        "name_zh": "ITER PTS 演示",
        "subtitle": "End-to-end world model",
        "quick_jumps": [{"id": "latex", "label": "Paper", "file": "report/paper.tex"}],
    }
    project = {
        "id": f"showcase:{slug}",
        "name": "ITER PTS Demo",
        "messages": [{"role": "assistant", "turn": "t1", "content": "Hello showcase"}],
        "simulations": [
            {
                "id": "sim-1",
                "name": "Phase 1",
                "kind": "simulation",
                "status": "completed",
                "files": [{"path": "summary.json", "size": 19}],
            }
        ],
        "studies": [{"campaign": study_id, "campaign_id": "iter-demo", "question": "Demo?"}],
    }
    (bundle / "meta.json").write_text(json.dumps(meta), encoding="utf-8")
    (bundle / "project.json").write_text(json.dumps(project), encoding="utf-8")
    (showcase_root / "manifest.json").write_text(
        json.dumps({"schema_version": 1, "showcases": [{"slug": slug}]}), encoding="utf-8"
    )
    return bundle


def _origin_headers(csrf: str = "") -> dict[str, str]:
    headers = {"Origin": "http://testserver", "Content-Type": "application/json"}
    if csrf:
        headers["X-CSRF-Token"] = csrf
    return headers


def test_public_showcase_readonly_browsing_writing_study_swarm_and_clone(tmp_path: Path) -> None:
    (tmp_path / "settings.json").write_text(
        json.dumps({"writing_enabled": True, "daily_visitors": 10}), encoding="utf-8"
    )
    _make_minimal_showcase(tmp_path)
    app = create_app(tmp_path, dispatch=False, secure_cookies=False)

    with TestClient(app) as client:
        # 1. Redirect route & anonymous showcase access (no guest cookie required).
        redir = client.get("/showcase/iter-demo", follow_redirects=False)
        assert redir.status_code == 302
        assert redir.headers["location"] == "/workspace#project=showcase%3Aiter-demo"
        assert client.get("/showcase/bad..slug", follow_redirects=False).status_code == 404

        listed = client.get("/api/workspace/showcases")
        assert listed.status_code == 200
        assert listed.json()["showcases"][0]["id"] == "showcase:iter-demo"
        assert "public" in listed.headers.get("cache-control", "")

        proj = client.get("/api/workspace/project?id=showcase:iter-demo")
        assert proj.status_code == 200
        proj_data = proj.json()
        assert proj_data["readonly"] is True
        assert proj_data["showcase"]["slug"] == "iter-demo"
        assert len(proj_data["swarms"]) == 1
        assert any(f["name"] == "report/paper.tex" for f in proj_data["files"])
        assert not any(f["name"].startswith(".") for f in proj_data["files"])

        # Simulation + simulation file.
        sim = client.get("/api/workspace/simulation?id=showcase:iter-demo&simulation=sim-1")
        assert sim.status_code == 200
        assert sim.json()["id"] == "sim-1"
        sim_view = client.get(
            "/api/workspace/file-content?id=showcase:iter-demo&source=simulation&simulation=sim-1&path=summary.json"
        )
        assert sim_view.status_code == 200
        assert "0.0292" in sim_view.json()["content"]

        # File viewer (Lean + PDF pre-rendered cache + path traversal blocked).
        lean_view = client.get(
            "/api/workspace/file-content?id=showcase:iter-demo&path=lean/Cert.lean"
        )
        assert lean_view.status_code == 200
        assert lean_view.json()["editable"] is False
        assert "theorem ok" in lean_view.json()["content"]

        pdf_view = client.get(
            "/api/workspace/file-content?id=showcase:iter-demo&path=report/paper.pdf"
        )
        assert pdf_view.status_code == 200
        pdf_json = pdf_view.json()
        assert pdf_json["kind"] == "pdf"
        assert len(pdf_json["pages"]) == 1
        page_res = client.get(pdf_json["pages"][0]["url"])
        assert page_res.status_code == 200
        assert page_res.headers["content-type"].startswith("image/png")

        bad_path = client.get(
            "/api/workspace/file-content?id=showcase:iter-demo&path=../../settings.json"
        )
        assert bad_path.status_code in {400, 404}

        # Swarm + Study + SSE stream.
        swarm = client.get("/api/workspace/swarm?id=showcase:iter-demo&swarm=swarm-1")
        assert swarm.status_code == 200
        assert len(swarm.json()["members"]) == 2

        study = client.get("/api/workspace/study?id=showcase-study:iter-demo")
        assert study.status_code == 200
        study_data = study.json()
        assert study_data["readonly"] is True
        assert study_data["live"]["swarm"]["counts"]["total"] == 2
        assert (
            study_data["live"]["usage_details"]["cost_note"]
            == "Recorded showcase archive; zero live tokens used."
        )
        assert len(study_data["report"]["reviews"]) == 1

        stream = client.get("/api/workspace/project/stream?id=showcase:iter-demo")
        assert stream.status_code == 200
        assert "event: done" in stream.text

        # Writing GET (workspace, snapshots, file) + read-only diff.
        w_ws = client.get("/api/workspace/writing/workspace?project_id=showcase:iter-demo")
        assert w_ws.status_code == 200
        assert w_ws.json()["mode"] == "ro"
        assert w_ws.json()["snapshots"][0]["name"] == "v0.1"

        w_diff = client.post(
            "/api/workspace/writing/diff",
            json={
                "project_id": "showcase:iter-demo",
                "path": "report/paper.tex",
                "snapshot": "v0.1",
            },
            headers=_origin_headers(),
        )
        assert w_diff.status_code == 200
        assert w_diff.json()["stats"]["added_lines"] >= 1

        # 2. Guest session: bootstrap includes showcases, showcase writes forbidden, clone works.
        sess = client.post("/api/session", json={}, headers=_origin_headers())
        assert sess.status_code == 200
        csrf = sess.json()["csrf_token"]

        boot = client.get("/api/workspace/bootstrap")
        assert boot.status_code == 200
        assert boot.json()["showcases"][0]["slug"] == "iter-demo"

        # Writing save/compile & project message on showcase MUST be rejected with 403.
        save_res = client.post(
            "/api/workspace/writing/file",
            json={
                "project_id": "showcase:iter-demo",
                "path": "report/paper.tex",
                "content": "hack",
            },
            headers=_origin_headers(csrf),
        )
        assert save_res.status_code == 403

        msg_res = client.post(
            "/api/workspace/message",
            json={"project": "showcase:iter-demo", "message": "hello"},
            headers=_origin_headers(csrf),
        )
        assert msg_res.status_code in {403, 503}

        # Clone into personal writable workspace succeeds and preserves files + snapshots.
        cloned = client.post(
            "/api/workspace/showcase-clone",
            json={"id": "showcase:iter-demo"},
            headers=_origin_headers(csrf),
        )
        assert cloned.status_code == 200
        clone_data = cloned.json()
        assert clone_data["copied_files"] >= 3
        new_pid = clone_data["id"]
        assert not new_pid.startswith("showcase:")

        cloned_proj = client.get(f"/api/workspace/project?id={new_pid}")
        assert cloned_proj.status_code == 200
        cp_json = cloned_proj.json()
        assert cp_json.get("readonly") is not True
        assert len(cp_json["messages"]) == 2
        assert any(f["name"] == "report/paper.tex" for f in cp_json["files"])
        assert (
            tmp_path
            / "projects"
            / new_pid
            / "files"
            / ".simjecture_writing"
            / "snapshots"
            / "v0.1"
            / "manifest.json"
        ).is_file()


def test_public_showcase_cost_note_uses_bundle_archive_id(tmp_path: Path) -> None:
    bundle = _make_minimal_showcase(tmp_path, slug="custom-archive")
    meta_path = bundle / "meta.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    meta["archive_id"] = "custom-archive-repro-v2.0"
    meta_path.write_text(json.dumps(meta), encoding="utf-8")

    app = create_app(tmp_path, dispatch=False, secure_cookies=False)
    with TestClient(app) as client:
        study = client.get("/api/workspace/study?id=showcase-study:custom-archive")
        assert study.status_code == 200
        assert (
            study.json()["live"]["usage_details"]["cost_note"]
            == "Recorded archive (custom-archive-repro-v2.0); zero live tokens used."
        )
