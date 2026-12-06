"""Backend, API, and security tests for read-only autonomous study roots in the Files tab."""

from __future__ import annotations

import base64
import json
import threading
import time
from contextlib import contextmanager
from pathlib import Path

import httpx
import pytest

from conjecture_solver.linked_folders import (
    STUDY_ROOT_PREFIX,
    conversation_roots,
    resolve_conversation_root,
    study_roots_for_conversation,
)
from conjecture_solver.research_service import ResearchService, put
from conjecture_solver.web.application import SimjectureWebApplication
from conjecture_solver.web.file_viewer import capture_file_baseline, is_visible_study_file
from conjecture_solver.web.server import create_server

PNG_1X1 = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8/5+hHgAHggJ/PchI7wAAAABJRU5ErkJggg=="
)


@contextmanager
def live_server(tmp_path: Path):
    app = SimjectureWebApplication(runs_root=tmp_path / "runs", scan_roots=(tmp_path,))
    server = create_server(app, port=0)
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
            timeout=30.0,
        ) as client:
            yield app, client, headers
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def _attach_study(
    app: SimjectureWebApplication,
    conv_id: str,
    study_dir: Path,
    *,
    campaign_id: str = "001-convergence",
    question: str = "Verify convergence rate",
) -> str:
    service = ResearchService.create(study_dir, question, wall_seconds=3600)
    token = app.registry.register(service.root)
    conv_dir = app.workspace.directory(conv_id)
    proj_path = conv_dir / "project.json"
    record = json.loads(proj_path.read_text(encoding="utf-8"))
    record.setdefault("studies", []).append(
        {
            "campaign": token,
            "campaign_id": campaign_id,
            "question": question,
            "path": str(study_dir),
            "created_at": time.time(),
        }
    )
    put(proj_path, record)
    return token


def _seed_study_files(study_dir: Path) -> None:
    (study_dir / "research/imported").mkdir(parents=True, exist_ok=True)
    (study_dir / "research/RESULTS.md").write_text("# Results\n\nSecond-order convergence.\n")
    (study_dir / "research/imported/synthesis.json").write_text('{"slope": 2.01}\n')
    (study_dir / "RESULTS_INDEX.md").write_text("# Results Index\n")
    (study_dir / "STUDY_LEDGER.md").write_text("# Study Ledger\n")
    (study_dir / "workspace").mkdir(exist_ok=True)
    (study_dir / "workspace/analysis.py").write_text("print('ok')\n")
    (study_dir / "figures").mkdir(exist_ok=True)
    (study_dir / "figures/curve.png").write_bytes(PNG_1X1)
    (study_dir / "experiments/exp-1/workspace").mkdir(parents=True, exist_ok=True)
    (study_dir / "experiments/exp-1/workspace/output.json").write_text('{"err": 1e-4}\n')
    (study_dir / "swarm_results/swarm-1/worker-1").mkdir(parents=True, exist_ok=True)
    (study_dir / "swarm_results/swarm-1/worker-1/regime.json").write_text('{"cfl": 0.4}\n')
    # Internal plumbing that MUST be hidden and blocked
    (study_dir / "study-launch.json").write_text('{"pid": 1234}\n')
    (study_dir / "supervisor").mkdir(exist_ok=True)
    (study_dir / "supervisor/state.json").write_text('{"status": "running"}\n')
    (study_dir / "director").mkdir(exist_ok=True)
    (study_dir / "director/decision.json").write_text('{"decision": "continue"}\n')
    (study_dir / "experiments/exp-1/request.json").write_text('{"id": "exp-1"}\n')
    (study_dir / "experiments/exp-1/result.json").write_text('{"returncode": 0}\n')
    (study_dir / "experiments/exp-1/stdout.txt").write_text("raw stdout\n")
    (study_dir / ".service.lock").write_text("lock\n")


def test_is_visible_study_file_allowlist_and_plumbing_rejections():
    allowed = [
        "RESULTS_INDEX.md",
        "STUDY_LEDGER.md",
        "claim_summary.md",
        "report.md",
        "research_report.json",
        "research/RESULTS.md",
        "research/imported/synthesis.json",
        "workspace/solver.py",
        "swarm_results/swarm-1/worker-1/regime.json",
        "figures/convergence.png",
        "plots/residual.svg",
        "paper/manuscript.pdf",
        "artifacts/table.csv",
        "deliverables/summary.md",
        "experiments/exp-1/workspace/output.json",
        "experiments/exp_002/workspace/nested/trace.csv",
    ]
    for path in allowed:
        assert is_visible_study_file(path) is True, f"Expected visible: {path}"

    rejected = [
        "",
        "/research/RESULTS.md",
        "research/RESULTS.md/",
        "../research/RESULTS.md",
        "research/../research.json",
        "research/./RESULTS.md",
        "research//RESULTS.md",
        "research\\RESULTS.md",
        "research/RESULTS.md\x00",
        ".service.lock",
        "research/.hidden",
        "workspace/.env",
        "workspace/__pycache__/mod.cpython-312.pyc",
        "workspace/worker.pid",
        "supervisor.pid",
        "research.json",
        "study-launch.json",
        "finalization.json",
        "worker_wait.json",
        "study-mode.json",
        "project-brief.json",
        "manifest.json",
        "supervisor/state.json",
        "director/decision.json",
        "operator_input/001.json",
        "turns/001/events.jsonl",
        "logs/runner.log",
        "experiments/exp-1/request.json",
        "experiments/exp-1/result.json",
        "experiments/exp-1/process.json",
        "experiments/exp-1/events.jsonl",
        "experiments/exp-1/stdout.txt",
        "experiments/exp-1/workspace",
        "experiments/exp-1.json",
        "experiments/exp-1/logs/workspace/leak.txt",
    ]
    for path in rejected:
        assert is_visible_study_file(path) is False, f"Expected rejected: {path}"


def test_study_files_listing_sorting_inline_viewer_and_plumbing_blocked(tmp_path: Path):
    with live_server(tmp_path) as (app, client, _headers):
        conv = app.workspace.create({"name": "Convergence Study"})
        pid = conv["id"]
        conv_dir = app.workspace.directory(pid)
        (conv_dir / "files/notes.md").write_text("# Scratch\n", encoding="utf-8")
        turn_dir = conv_dir / "turns/0001"
        turn_dir.mkdir(parents=True)
        capture_file_baseline(conv_dir, turn_dir)

        study_dir = conv_dir / "studies/001-convergence"
        campaign = _attach_study(app, pid, study_dir)
        _seed_study_files(study_dir)
        expected_root = f"{STUDY_ROOT_PREFIX}{campaign}"

        proj = app.workspace.project(pid)
        study_entries = [f for f in proj["files"] if f["root"] == expected_root]
        study_names = [f["name"] for f in study_entries]
        assert {
            "research/RESULTS.md",
            "research/imported/synthesis.json",
            "RESULTS_INDEX.md",
            "STUDY_LEDGER.md",
            "workspace/analysis.py",
            "figures/curve.png",
            "experiments/exp-1/workspace/output.json",
            "swarm_results/swarm-1/worker-1/regime.json",
        }.issubset(set(study_names))
        assert all(f["mode"] == "ro" and f["editable"] is False for f in study_entries)
        assert all(f["root_label"] == "Study files" for f in study_entries)
        assert all(f["change"] == "unchanged" for f in study_entries)
        assert all(f["root"] != expected_root for f in proj["edited_files"])

        # Primary reports sort ahead of workspace, experiments, and swarm_results
        assert study_names.index("research/RESULTS.md") < study_names.index("RESULTS_INDEX.md")
        assert study_names.index("RESULTS_INDEX.md") < study_names.index("STUDY_LEDGER.md")
        assert study_names.index("research/imported/synthesis.json") < study_names.index(
            "experiments/exp-1/workspace/output.json"
        )
        assert study_names.index("workspace/analysis.py") < study_names.index(
            "swarm_results/swarm-1/worker-1/regime.json"
        )

        # Internal plumbing excluded from listing
        blocked_paths = [
            "research.json",
            "study-launch.json",
            "supervisor/state.json",
            "director/decision.json",
            "experiments/exp-1/request.json",
            "experiments/exp-1/result.json",
            "experiments/exp-1/stdout.txt",
            ".service.lock",
        ]
        for bad in blocked_paths:
            assert bad not in study_names

        # Direct workspace.file_view + HTTP file-content / download / preview work cleanly
        view = app.workspace.file_view(pid, "research/RESULTS.md", root=expected_root)
        assert view["kind"] == "markdown"
        assert view["mode"] == "ro"
        assert view["editable"] is False
        assert view["root"] == expected_root
        assert view["change"] == "unchanged"
        assert "Second-order convergence." in view["content"]

        res_view = client.get(
            "/api/workspace/file-content",
            params={"id": pid, "path": "research/RESULTS.md", "root": expected_root},
        )
        assert res_view.status_code == 200
        assert res_view.json()["mode"] == "ro"
        assert "Second-order convergence." in res_view.json()["content"]

        res_dl = client.get(
            "/api/workspace/file",
            params={"id": pid, "path": "research/RESULTS.md", "root": expected_root},
        )
        assert res_dl.status_code == 200
        assert res_dl.text == "# Results\n\nSecond-order convergence.\n"

        res_prev = client.get(
            "/api/workspace/preview",
            params={"id": pid, "path": "figures/curve.png", "root": expected_root},
        )
        assert res_prev.status_code == 200
        assert res_prev.content == PNG_1X1

        # Internal plumbing rejected by file_view, file-content, file download, and writing GETs
        for bad in blocked_paths:
            with pytest.raises(ValueError, match="not accessible in study files"):
                app.workspace.file_view(pid, bad, root=expected_root)
            for ep, q in [
                ("/api/workspace/file-content", {"id": pid, "path": bad, "root": expected_root}),
                ("/api/workspace/file", {"id": pid, "path": bad, "root": expected_root}),
                (
                    "/api/workspace/writing/file",
                    {"project_id": pid, "path": bad, "root": expected_root},
                ),
                (
                    "/api/workspace/writing/pdf-page",
                    {"project_id": pid, "path": bad, "page": "1", "root": expected_root},
                ),
            ]:
                r = client.get(ep, params=q)
                assert r.status_code == 400, f"Expected 400 for {ep} {bad}, got {r.status_code}"


def test_study_files_security_isolation_symlinks_and_readonly_writes(tmp_path: Path):
    outside_secret = tmp_path / "outside_secret.txt"
    outside_secret.write_text("TOP SECRET\n", encoding="utf-8")

    with live_server(tmp_path) as (app, client, headers):
        conv_a = app.workspace.create({"name": "Owner Conv"})["id"]
        conv_b = app.workspace.create({"name": "Other Conv"})["id"]
        study_dir = app.workspace.directory(conv_a) / "studies/001-owner"
        campaign = _attach_study(app, conv_a, study_dir, campaign_id="001-owner")
        _seed_study_files(study_dir)
        (study_dir / "research/leak_link.md").symlink_to(outside_secret)
        study_root = f"{STUDY_ROOT_PREFIX}{campaign}"

        # Cross-conversation isolation: conv_b cannot resolve or read conv_a's study
        with pytest.raises(ValueError, match="not attached to this conversation"):
            resolve_conversation_root(app.workspace, conv_b, study_root)
        with pytest.raises(ValueError, match="not attached to this conversation"):
            app.workspace.file_view(conv_b, "research/RESULTS.md", root=study_root)
        assert (
            client.get(
                "/api/workspace/file-content",
                params={"id": conv_b, "path": "research/RESULTS.md", "root": study_root},
            ).status_code
            == 400
        )
        assert (
            client.get(
                "/api/workspace/file",
                params={"id": conv_b, "path": "research/RESULTS.md", "root": study_root},
            ).status_code
            == 400
        )

        # Symlinked files inside study dir are hidden from listing and rejected on read/download
        a_files = [
            f["name"]
            for f in app.workspace.project(conv_a)["files"]
            if f["root"] == study_root
        ]
        assert "research/leak_link.md" not in a_files
        with pytest.raises(ValueError):
            app.workspace.file_view(conv_a, "research/leak_link.md", root=study_root)
        assert (
            client.get(
                "/api/workspace/file-content",
                params={"id": conv_a, "path": "research/leak_link.md", "root": study_root},
            ).status_code
            == 400
        )
        assert (
            client.get(
                "/api/workspace/file",
                params={"id": conv_a, "path": "research/leak_link.md", "root": study_root},
            ).status_code
            == 400
        )

        # Write / mutate endpoints reject read-only study roots with 403
        original_results = (study_dir / "research/RESULTS.md").read_text(encoding="utf-8")
        save_res = client.post(
            "/api/workspace/writing/file",
            headers=headers,
            json={
                "project_id": conv_a,
                "root": study_root,
                "path": "research/RESULTS.md",
                "content": "tampered\n",
            },
        )
        assert save_res.status_code == 403
        snap_res = client.post(
            "/api/workspace/writing/snapshot",
            headers=headers,
            json={"project_id": conv_a, "root": study_root, "name": "v1"},
        )
        assert snap_res.status_code == 403
        upload_res = client.post(
            "/api/workspace/upload",
            headers=headers,
            json={
                "project": conv_a,
                "root": study_root,
                "name": "evil.txt",
                "data": base64.b64encode(b"nope").decode("ascii"),
            },
        )
        assert upload_res.status_code == 403
        assert (study_dir / "research/RESULTS.md").read_text(encoding="utf-8") == original_results
        assert not (study_dir / "evil.txt").exists()


def test_multiple_studies_labels_dedup_no_starvation_and_no_study_baseline(tmp_path: Path):
    with live_server(tmp_path) as (app, _client, _headers):
        # 1. Conversation with NO studies keeps identical single-root output
        plain = app.workspace.create({"name": "Plain Conv"})["id"]
        plain_dir = app.workspace.directory(plain)
        (plain_dir / "files/readme.md").write_text("# Plain\n", encoding="utf-8")
        assert study_roots_for_conversation(app.workspace, plain) == []
        plain_proj = app.workspace.project(plain)
        assert [f["name"] for f in plain_proj["files"]] == ["readme.md"]
        assert all(f["root"] == "conversation" for f in plain_proj["files"])
        assert [r["id"] for r in plain_proj["roots"]] == ["conversation"]

        # 2. Multi-study conversation: newest-first ordering, labels, dedup, symlink dir ignored
        multi = app.workspace.create({"name": "Multi Study"})["id"]
        multi_dir = app.workspace.directory(multi)
        s1_dir = multi_dir / "studies/001-first"
        s2_dir = multi_dir / "studies/002-second"
        c1 = _attach_study(app, multi, s1_dir, campaign_id="001-first")
        c2 = _attach_study(app, multi, s2_dir, campaign_id="002-second")
        _seed_study_files(s1_dir)
        _seed_study_files(s2_dir)

        # Flood s2_dir with > 220 internal files to verify they never starve research/RESULTS.md
        (s2_dir / "director").mkdir(exist_ok=True)
        for i in range(230):
            (s2_dir / f"director/dec_{i:03d}.json").write_text("{}", encoding="utf-8")

        # Append duplicate of c2 and a symlinked study directory to project.json
        sym_study = tmp_path / "sym-study"
        sym_study.symlink_to(s1_dir)
        proj_path = multi_dir / "project.json"
        rec = json.loads(proj_path.read_text(encoding="utf-8"))
        rec["studies"].append({"campaign": c2, "campaign_id": "002-second", "path": str(s2_dir)})
        rec["studies"].append({"campaign": "sym-tok", "campaign_id": "sym", "path": str(sym_study)})
        put(proj_path, rec)

        sroots = study_roots_for_conversation(app.workspace, multi)
        assert [r.root_id for r in sroots] == [f"study:{c2}", f"study:{c1}"]
        assert [r.label for r in sroots] == ["Study · 002-second", "Study · 001-first"]
        assert all(r.mode == "ro" and not r.is_linked for r in sroots)

        # conversation_roots() default return value remains strictly untouched
        assert [r.root_id for r in conversation_roots(app.workspace, multi)] == ["conversation"]

        # research/RESULTS.md still surfaces despite 230 internal director files
        multi_proj = app.workspace.project(multi)
        s2_files = [f["name"] for f in multi_proj["files"] if f["root"] == f"study:{c2}"]
        assert s2_files[0] == "research/RESULTS.md"
        assert "experiments/exp-1/workspace/output.json" in s2_files
