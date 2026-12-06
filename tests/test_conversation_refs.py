"""Tests for cross-conversation @ references, verified promotion, and /btw side chats."""

from __future__ import annotations

import base64
import hashlib
import json
import threading
from contextlib import contextmanager
from pathlib import Path

import httpx

from conjecture_solver.linked_folders import linked_state_root
from conjecture_solver.web.application import SimjectureWebApplication
from conjecture_solver.web.server import STATIC_ASSETS, create_server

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
            timeout=60.0,
        ) as client:
            yield app, client, headers
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_ref_candidates_filtering_and_prioritization(tmp_path: Path):
    assert {"workspace-refs.js", "workspace-refs.css"} <= STATIC_ASSETS

    with live_server(tmp_path) as (app, client, headers):
        col = app.workspace.save_collection({"name": "Z-Pinch"})
        conv_a = app.workspace.create({"name": "Paper Revision", "collection": col["id"]})["id"]
        conv_b = app.workspace.create({"name": "R1 #5 Scan", "collection": col["id"]})["id"]
        conv_other = app.workspace.create({"name": "Unrelated Chat"})["id"]

        # Put a figure in B's files/ and a CSV in a simulation workspace
        b_dir = app.workspace.directory(conv_b)
        (b_dir / "files/scaling_plot.png").write_bytes(PNG_1X1)
        sim_work = b_dir / "simulations/001-scan/workspace"
        sim_work.mkdir(parents=True)
        (b_dir / "simulations/001-scan/request.json").write_text(
            json.dumps({"id": "001-scan", "name": "Scan", "kind": "simulation"}),
            encoding="utf-8",
        )
        (sim_work / "metrics.csv").write_text("r,gamma\n2.0,0.41\n", encoding="utf-8")

        # Save a snapshot version in A
        (app.workspace.directory(conv_a) / "files/main.tex").write_text("v0\n", encoding="utf-8")
        snap = client.post(
            "/api/workspace/writing/snapshot",
            headers=headers,
            json={"project_id": conv_a, "name": "v0-submitted"},
        )
        assert snap.status_code == 200

        res = client.get("/api/workspace/refs/candidates", params={"project_id": conv_a})
        assert res.status_code == 200
        body = res.json()
        # Same-project sibling B comes before unrelated conversation; A itself excluded
        conv_ids = [c["source_project_id"] for c in body["conversations"]]
        assert conv_a not in conv_ids
        assert conv_ids[0] == conv_b
        assert body["conversations"][0]["same_project"] is True
        assert conv_other in conv_ids

        # Artifacts discovered with SHA-256
        art_paths = {(a["source_project_id"], a["root"], a["path"]) for a in body["artifacts"]}
        assert (conv_b, "conversation", "scaling_plot.png") in art_paths
        assert (conv_b, "simulation:001-scan", "metrics.csv") in art_paths
        plot_art = next(a for a in body["artifacts"] if a["path"] == "scaling_plot.png")
        assert plot_art["sha256"] == hashlib.sha256(PNG_1X1).hexdigest()
        assert plot_art["category"] == "image"

        # Versions discovered
        assert any(v["snapshot_name"] == "v0-submitted" for v in body["versions"])

        # Query filtering works cleanly
        filt = client.get(
            "/api/workspace/refs/candidates", params={"project_id": conv_a, "q": "scaling"}
        ).json()
        assert len(filt["artifacts"]) == 1
        assert filt["artifacts"][0]["path"] == "scaling_plot.png"


def test_send_with_conversation_refs_freezes_snapshot_prompt_and_backlinks(tmp_path, monkeypatch):
    import conjecture_solver.web.workspace as ws_mod

    with live_server(tmp_path) as (app, client, headers):
        monkeypatch.setattr(
            app.workspace,
            "project_connection",
            lambda _: {"backend": "builtin", "model": "fixture", "api_key": "fixture"},
        )
        monkeypatch.setattr(app.workspace, "inventory_context", lambda: "")
        monkeypatch.setattr(ws_mod, "spawn", lambda *args: {})

        col = app.workspace.save_collection({"name": "Z-Pinch"})
        conv_a = app.workspace.create({"name": "Paper Revision", "collection": col["id"]})["id"]
        conv_b = app.workspace.create({"name": "R1 #5 Scan", "collection": col["id"]})["id"]

        b_dir = app.workspace.directory(conv_b)
        (b_dir / "files/scaling_plot.png").write_bytes(PNG_1X1)
        b_turn = b_dir / "turns/100"
        b_turn.mkdir()
        (b_turn / "request.json").write_text(
            json.dumps({"message": "Run R1 #5 aspect ratio scan"}), encoding="utf-8"
        )
        (b_turn / "events.jsonl").write_text(
            json.dumps({"type": "result", "result": "Growth rate gamma = 0.412 at R/a = 2.0."})
            + "\n",
            encoding="utf-8",
        )
        (app.workspace.directory(conv_a) / "files/main.tex").write_text("v0\n", encoding="utf-8")
        client.post(
            "/api/workspace/writing/snapshot",
            headers=headers,
            json={"project_id": conv_a, "name": "v0"},
        )

        # Send via /api/workspace/send alias with conversation + artifact + version refs
        send_res = client.post(
            "/api/workspace/send",
            headers=headers,
            json={
                "project_id": conv_a,
                "message": "Update Section 3 using the verified R1 #5 scan.",
                "conversation_refs": [
                    {"kind": "conversation", "source_project_id": conv_b},
                    {
                        "kind": "artifact",
                        "source_project_id": conv_b,
                        "path": "scaling_plot.png",
                        "root": "conversation",
                    },
                    {
                        "kind": "version",
                        "source_project_id": conv_a,
                        "snapshot_name": "v0",
                        "root": "conversation",
                    },
                ],
            },
        )
        assert send_res.status_code == 200

        # Verify frozen conversation_refs.json & prompt formatting
        a_turns = sorted((app.workspace.directory(conv_a) / "turns").iterdir())
        assert len(a_turns) == 1
        frozen = json.loads((a_turns[0] / "conversation_refs.json").read_text(encoding="utf-8"))
        assert len(frozen["refs"]) == 3
        assert all(r["snapshot_sha256"] for r in frozen["refs"])
        prompt_text = (a_turns[0] / "prompt.txt").read_text(encoding="utf-8")
        assert "REFERENCED CONVERSATIONS & ARTIFACTS" in prompt_text
        assert "gamma = 0.412" in prompt_text
        assert "scaling_plot.png" in prompt_text
        assert 'snapshot "v0"' in prompt_text

        # GET /api/workspace/project exposes chips on user message & back-links on B
        proj_a = client.get("/api/workspace/project", params={"id": conv_a}).json()
        assert len(proj_a["messages"][0]["conversation_refs"]) == 3
        proj_b = client.get("/api/workspace/project", params={"id": conv_b}).json()
        assert len(proj_b["referenced_by"]) == 2
        assert all(b["project_id"] == conv_a for b in proj_b["referenced_by"])
        listing = {p["id"]: p for p in app.workspace.projects()}
        assert listing[conv_b]["referenced_by_count"] == 2

        # Also verify /api/workspace/message accepts conversation_refs + rejects > 8 refs
        msg_ok = client.post(
            "/api/workspace/message",
            headers=headers,
            json={
                "project": conv_a,
                "message": "Follow-up with ref",
                "conversation_refs": [{"kind": "conversation", "source_project_id": conv_b}],
            },
        )
        assert msg_ok.status_code == 200
        too_many = client.post(
            "/api/workspace/message",
            headers=headers,
            json={
                "project": conv_a,
                "message": "Too many refs",
                "conversation_refs": [
                    {"kind": "conversation", "source_project_id": conv_b} for _ in range(9)
                ],
            },
        )
        assert too_many.status_code == 400


def test_verified_artifact_promotion_happy_path_conflicts_ro_403_and_provenance(tmp_path):
    paper_dir = tmp_path / "paper_repo"
    paper_dir.mkdir()
    (paper_dir / "main.tex").write_text("\\documentclass{article}\n", encoding="utf-8")
    ro_dir = tmp_path / "ro_archive"
    ro_dir.mkdir()
    (ro_dir / "notes.txt").write_text("archived\n", encoding="utf-8")

    with live_server(tmp_path) as (app, client, headers):
        col = app.workspace.save_collection({"name": "Z-Pinch"})
        conv_a = app.workspace.create({"name": "Paper Revision", "collection": col["id"]})["id"]
        conv_b = app.workspace.create({"name": "R1 #5 Scan", "collection": col["id"]})["id"]

        # Attach paper_dir as primary folder on the Project
        att = client.post(
            "/api/workspace/folders",
            headers=headers,
            json={"collection_id": col["id"], "path": str(paper_dir), "primary": True},
        )
        assert att.status_code == 200
        paper_att_id = att.json()["id"]

        b_dir = app.workspace.directory(conv_b)
        (b_dir / "files/scaling_plot.png").write_bytes(PNG_1X1)
        expected_sha = hashlib.sha256(PNG_1X1).hexdigest()

        # Stale expected_sha256 -> 409 source_sha256_mismatch
        stale = client.post(
            "/api/workspace/refs/promote",
            headers=headers,
            json={
                "project_id": conv_a,
                "source_project_id": conv_b,
                "source_path": "scaling_plot.png",
                "expected_sha256": "0" * 64,
            },
        )
        assert stale.status_code == 409
        assert stale.json()["reason"] == "source_sha256_mismatch"

        # Path traversal rejected with 400
        trav = client.post(
            "/api/workspace/refs/promote",
            headers=headers,
            json={
                "project_id": conv_a,
                "source_project_id": conv_b,
                "source_path": "../project.json",
            },
        )
        assert trav.status_code == 400

        # Happy path promotes into primary linked folder under figures/scaling_plot.png
        promo = client.post(
            "/api/workspace/refs/promote",
            headers=headers,
            json={
                "project_id": conv_a,
                "source_project_id": conv_b,
                "source_path": "scaling_plot.png",
                "expected_sha256": expected_sha,
            },
        )
        assert promo.status_code == 200
        body = promo.json()
        assert body["promoted"] is True
        assert body["target_root"] == paper_att_id
        assert body["target_path"] == "figures/scaling_plot.png"
        assert body["sha256"] == expected_sha
        assert (paper_dir / "figures/scaling_plot.png").read_bytes() == PNG_1X1

        # Zero Simjecture metadata files inside the linked folder; provenance is out-of-tree
        assert not (paper_dir / ".simjecture_writing").exists()
        assert not (paper_dir / "provenance.json").exists()
        prov_path = linked_state_root(app.runs_root, paper_dir) / "provenance.json"
        prov_records = json.loads(prov_path.read_text(encoding="utf-8"))
        assert prov_records[-1]["sha256"] == expected_sha
        assert prov_records[-1]["source_project_id"] == conv_b
        assert prov_records[-1]["target_path"] == "figures/scaling_plot.png"

        # Modify target file -> conflict 409 without overwrite, succeeds with overwrite=True
        (paper_dir / "figures/scaling_plot.png").write_bytes(b"different-bytes")
        conflict = client.post(
            "/api/workspace/refs/promote",
            headers=headers,
            json={
                "project_id": conv_a,
                "source_project_id": conv_b,
                "source_path": "scaling_plot.png",
            },
        )
        assert conflict.status_code == 409
        assert conflict.json()["reason"] == "target_exists"

        overwrite_ok = client.post(
            "/api/workspace/refs/promote",
            headers=headers,
            json={
                "project_id": conv_a,
                "source_project_id": conv_b,
                "source_path": "scaling_plot.png",
                "overwrite": True,
            },
        )
        assert overwrite_ok.status_code == 200
        assert (paper_dir / "figures/scaling_plot.png").read_bytes() == PNG_1X1

        # OS read-only linked folder rejects promotion with 403
        ro_dir.chmod(0o555)
        try:
            ro_att = client.post(
                "/api/workspace/folders",
                headers=headers,
                json={"collection_id": col["id"], "path": str(ro_dir)},
            )
            assert ro_att.status_code == 200
            ro_id = ro_att.json()["id"]
            ro_res = client.post(
                "/api/workspace/refs/promote",
                headers=headers,
                json={
                    "project_id": conv_a,
                    "source_project_id": conv_b,
                    "source_path": "scaling_plot.png",
                    "target_root": ro_id,
                },
            )
            assert ro_res.status_code == 403
        finally:
            ro_dir.chmod(0o755)


def test_btw_side_chat_fork_prompt_sidebar_exclusion_and_concurrent_parent(tmp_path, monkeypatch):
    import conjecture_solver.web.workspace as ws_mod

    paper_dir = tmp_path / "paper_repo"
    paper_dir.mkdir()
    (paper_dir / "main.tex").write_text("\\documentclass{article}\n", encoding="utf-8")

    with live_server(tmp_path) as (app, client, headers):
        monkeypatch.setattr(
            app.workspace,
            "project_connection",
            lambda _: {"backend": "builtin", "model": "fixture", "api_key": "fixture"},
        )
        monkeypatch.setattr(app.workspace, "inventory_context", lambda: "")
        monkeypatch.setattr(ws_mod, "spawn", lambda *args: {})

        col = app.workspace.save_collection({"name": "Z-Pinch"})
        att = client.post(
            "/api/workspace/folders",
            headers=headers,
            json={"collection_id": col["id"], "path": str(paper_dir), "primary": True},
        )
        assert att.status_code == 200
        parent = app.workspace.create({"name": "Paper Revision", "collection": col["id"]})["id"]
        p_dir = app.workspace.directory(parent)

        # Populate two completed turns plus one active live turn on parent
        for idx, (q, a) in enumerate(
            [
                ("Summarize Fig. 2 scaling", "Linear growth scales as (R/a)^(-1/2)."),
                ("What value at R/a = 2.0?", "Measured gamma = 0.412 +/- 0.008."),
            ],
            start=1,
        ):
            t = p_dir / "turns" / f"{100 + idx}"
            t.mkdir()
            (t / "request.json").write_text(json.dumps({"message": q, "created_at": idx}))
            (t / "events.jsonl").write_text(
                json.dumps({"type": "result", "result": a}) + "\n", encoding="utf-8"
            )
        live_turn = p_dir / "turns" / "199"
        live_turn.mkdir()
        (live_turn / "request.json").write_text(json.dumps({"message": "Running long edit"}))
        (live_turn / "process.json").write_text(json.dumps({"pid": 999999, "live_marker": True}))
        monkeypatch.setattr(ws_mod, "alive", lambda rec: bool((rec or {}).get("live_marker")))

        assert client.get("/api/workspace/project", params={"id": parent}).json()["running"] is True

        # Creating /btw works non-blockingly even while parent is actively running!
        created = client.post(
            "/api/workspace/btw/create",
            headers=headers,
            json={
                "parent_project_id": parent,
                "prompt": "Check if the scaling exponent matches 1/2",
            },
        )
        assert created.status_code == 200
        body = created.json()
        assert body["turn_started"] is True
        side_id = body["side_chat"]["project_id"]
        assert body["side_chat"]["forked_message_count"] == 5
        assert body["side_chat"]["title"] == "Check if the scaling exponent matches 1/2"

        # Forked history snapshot + prompt injection before CURRENT USER REQUEST
        s_dir = app.workspace.directory(side_id)
        fork_doc = json.loads((s_dir / "forked_history.json").read_text(encoding="utf-8"))
        assert fork_doc["parent_project_id"] == parent
        assert fork_doc["total_messages"] == 5
        assert fork_doc["snapshot_sha256"]
        s_turns = sorted((s_dir / "turns").iterdir())
        assert len(s_turns) == 1
        prompt_text = (s_turns[0] / "prompt.txt").read_text(encoding="utf-8")
        assert "MAIN CONVERSATION HISTORY (FORKED CONTEXT" in prompt_text
        assert "Measured gamma = 0.412 +/- 0.008." in prompt_text
        assert prompt_text.index("FORKED CONTEXT") < prompt_text.index("CURRENT USER REQUEST:")

        # Side chat is hidden from left sidebar & collection list, and skips also_editing
        assert side_id not in {p["id"] for p in app.workspace.projects()}
        cols = {c["id"]: c for c in app.workspace.collections()}
        assert side_id not in cols[col["id"]]["conversations"]
        parent_proj = client.get("/api/workspace/project", params={"id": parent}).json()
        assert parent_proj["attachments"][0]["also_editing"] == []
        assert len(parent_proj["side_chats"]) == 1
        assert parent_proj["side_chats"][0]["project_id"] == side_id

        # Side chat inherits linked folder and exposes forked preview; nesting resolves to root
        side_proj = client.get("/api/workspace/project", params={"id": side_id}).json()
        assert side_proj["side_chat"] is True
        assert side_proj["parent_project_id"] == parent
        assert side_proj["forked_history_count"] == 5
        assert len(side_proj["forked_history_preview"]) == 5
        assert any(a["label"] == "paper_repo" for a in side_proj["attachments"])

        nested = client.post(
            "/api/workspace/btw/create",
            headers=headers,
            json={"parent_project_id": side_id, "prompt": "", "auto_send": False},
        )
        assert nested.status_code == 200
        assert nested.json()["parent_project_id"] == parent
        listed = client.get("/api/workspace/btw/list", params={"project_id": parent}).json()
        assert len(listed["side_chats"]) == 2

        # Standalone conversation with ad-hoc folder_attachments also passes folders to /btw
        adhoc_dir = tmp_path / "adhoc_notes"
        adhoc_dir.mkdir()
        solo = app.workspace.create({"name": "Solo Draft"})["id"]
        set_att = client.post(
            "/api/workspace/conversation-folders",
            headers=headers,
            json={"project_id": solo, "attachments": [{"path": str(adhoc_dir)}]},
        )
        assert set_att.status_code == 200
        solo_btw = client.post(
            "/api/workspace/btw/create",
            headers=headers,
            json={"parent_project_id": solo, "prompt": "", "auto_send": False},
        )
        assert solo_btw.status_code == 200
        solo_side = client.get(
            "/api/workspace/project", params={"id": solo_btw.json()["project_id"]}
        ).json()
        assert any(a["label"] == "adhoc_notes" for a in solo_side["attachments"])


def test_btw_keyless_fallback_reference_back_promote_and_close(tmp_path, monkeypatch):
    import conjecture_solver.web.workspace as ws_mod

    paper_dir = tmp_path / "paper_repo"
    paper_dir.mkdir()
    (paper_dir / "main.tex").write_text("\\documentclass{article}\n", encoding="utf-8")

    with live_server(tmp_path) as (app, client, headers):
        col = app.workspace.save_collection({"name": "Z-Pinch"})
        client.post(
            "/api/workspace/folders",
            headers=headers,
            json={"collection_id": col["id"], "path": str(paper_dir), "primary": True},
        )
        parent = app.workspace.create({"name": "Paper Revision", "collection": col["id"]})["id"]
        p_turn = app.workspace.directory(parent) / "turns/101"
        p_turn.mkdir()
        (p_turn / "request.json").write_text(json.dumps({"message": "Inspect Eq. 4"}))
        (p_turn / "events.jsonl").write_text(
            json.dumps({"type": "result", "result": "Eq. 4 predicts slope -0.50."}) + "\n",
            encoding="utf-8",
        )

        # Keyless auto_send=True degrades gracefully while keeping prompt & forked prompt.txt
        def _no_api(_proj):
            raise ValueError("Add your API endpoint in Settings, or choose an installed CLI")

        monkeypatch.setattr(app.workspace, "project_connection", _no_api)
        keyless = client.post(
            "/api/workspace/btw/create",
            headers=headers,
            json={"parent_project_id": parent, "prompt": "Check log-log slope"},
        )
        assert keyless.status_code == 200
        kb = keyless.json()
        assert kb["turn_started"] is False
        assert "API endpoint" in kb["send_note"]
        side_id = kb["side_chat"]["project_id"]
        side_proj = client.get("/api/workspace/project", params={"id": side_id}).json()
        assert side_proj["running"] is False
        assert side_proj["messages"][0]["content"] == "Check log-log slope"
        s_dir = app.workspace.directory(side_id)
        s_turns = sorted((s_dir / "turns").iterdir())
        assert "Eq. 4 predicts slope -0.50." in (s_turns[0] / "prompt.txt").read_text("utf-8")

        # Simulate a verified assistant reply + figure produced in the side chat
        (s_dir / "files/btw_plot.png").write_bytes(PNG_1X1)
        t2 = s_dir / "turns/202"
        t2.mkdir()
        (t2 / "request.json").write_text(json.dumps({"message": "Fit exponent"}))
        (t2 / "events.jsonl").write_text(
            json.dumps({"type": "result", "result": "Fitted slope is -0.498 +/- 0.004."}) + "\n",
            encoding="utf-8",
        )

        # Reference side-chat reply back into main conversation with kind="btw"
        monkeypatch.setattr(
            app.workspace,
            "project_connection",
            lambda _: {"backend": "builtin", "model": "fixture", "api_key": "fixture"},
        )
        monkeypatch.setattr(app.workspace, "inventory_context", lambda: "")
        monkeypatch.setattr(ws_mod, "spawn", lambda *args: {})

        sent = client.post(
            "/api/workspace/message",
            headers=headers,
            json={
                "project": parent,
                "message": "Update Section 2 with the verified fit.",
                "conversation_refs": [
                    {
                        "kind": "btw",
                        "source_project_id": side_id,
                        "turn": "202",
                        "message_index": 3,
                    }
                ],
            },
        )
        assert sent.status_code == 200
        main_turns = sorted((app.workspace.directory(parent) / "turns").iterdir())
        latest_turn = main_turns[-1]
        frozen = json.loads((latest_turn / "conversation_refs.json").read_text("utf-8"))
        assert len(frozen["refs"]) == 1
        ref = frozen["refs"][0]
        assert ref["kind"] == "btw"
        assert "Fitted slope is -0.498" in ref["reply_excerpt"]
        assert ref["artifacts"][0]["path"] == "btw_plot.png"
        assert ref["artifacts"][0]["sha256"] == hashlib.sha256(PNG_1X1).hexdigest()
        main_prompt = (latest_turn / "prompt.txt").read_text("utf-8")
        assert "[side-chat]" in main_prompt
        assert "Fitted slope is -0.498" in main_prompt

        # 1-click promote side chat's figure into main's primary linked folder
        promo = client.post(
            "/api/workspace/refs/promote",
            headers=headers,
            json={
                "project_id": parent,
                "source_project_id": side_id,
                "source_path": "btw_plot.png",
                "expected_sha256": hashlib.sha256(PNG_1X1).hexdigest(),
            },
        )
        assert promo.status_code == 200
        assert (paper_dir / "figures/btw_plot.png").read_bytes() == PNG_1X1

        # Close/archive side chat: hidden from active list, files preserved on disk
        closed = client.post(
            "/api/workspace/btw/close",
            headers=headers,
            json={"parent_project_id": parent, "side_chat_id": side_id},
        )
        assert closed.status_code == 200
        assert closed.json()["closed"] is True
        assert closed.json()["side_chats"] == []
        parent_after = client.get("/api/workspace/project", params={"id": parent}).json()
        assert parent_after["side_chats"] == []
        assert (s_dir / "files/btw_plot.png").is_file()
        archived = client.get(
            "/api/workspace/btw/list", params={"project_id": parent, "include_archived": "1"}
        ).json()
        assert len(archived["side_chats"]) == 1
        assert archived["side_chats"][0]["archived"] is True
