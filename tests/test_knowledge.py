"""Knowledge lifecycle, provenance, scope and real transport integration."""

import asyncio
import json
import shutil
import sys
import threading
import zipfile

import httpx
import pytest

from conjecture_solver.knowledge_extract import extract
from conjecture_solver.research_service import put
from conjecture_solver.web.application import SimjectureWebApplication
from conjecture_solver.web.server import create_server
from conjecture_solver.workspace_projects import WorkspaceDirectory


@pytest.fixture
def library(tmp_path):
    spaces = WorkspaceDirectory(tmp_path / "artifacts")
    workspace = spaces.open()
    folder = tmp_path / "sources"
    folder.mkdir()
    (folder / "reference.md").write_text(
        "# Radiation baseline\nCooling before stagnation. 磁重联实验\n"
    )
    source = workspace.knowledge.add({"path": str(folder)})
    workspace.knowledge._thread.join(10)
    return spaces, workspace, folder, source


def hit(knowledge, query="stagnation", **kwargs):
    return knowledge.search(query, **kwargs)["results"][0]


def test_incremental_edit_move_delete_and_preserved_citations(library):
    _, workspace, folder, source = library
    knowledge = workspace.knowledge
    first = hit(knowledge)
    knowledge.sync(force=True)
    assert hit(knowledge)["indexed"] == first["indexed"]
    (folder / "reference.md").write_text("# Revised baseline\nCompression after implosion.\n")
    with pytest.raises(ValueError, match="changed"):
        knowledge.original(first["id"], first["revision"])
    knowledge.sync(force=True)
    assert not knowledge.search("stagnation")["results"]
    revised = hit(knowledge, "implosion")
    assert revised["id"] == first["id"]
    historical = knowledge.read(first["id"], revision=first["revision"])
    assert "Cooling" in historical["text"] and historical["current"] is False
    assert historical["title"] == "Radiation baseline"
    (folder / "reference.md").rename(folder / "renamed.md")
    knowledge.sync(force=True)
    moved = hit(knowledge, "implosion")
    assert moved["id"] == first["id"]
    assert moved["path"] == "renamed.md"
    (folder / "renamed.md").unlink()
    knowledge.sync(force=True)
    assert not knowledge.search("implosion")["results"]
    assert knowledge.read(first["id"], revision=first["revision"])["current"] is False


def test_scope_selection_and_shared_source_registration(library):
    spaces, workspace, folder, source = library
    spaces.create({"name": "Other lab", "id": "lab"})
    other = spaces.open("lab").knowledge
    first = hit(workspace.knowledge)
    assert not other.search("stagnation")["results"]
    with pytest.raises(ValueError, match="not available"):
        other.read(first["id"])
    attached = other.add({"path": str(folder)})
    other._thread.join(10)
    assert attached["id"] == source["id"]
    assert hit(other)["id"] == first["id"]
    assert "workspace=lab" in hit(other)["url"]
    conversation = workspace.create({"name": "No knowledge"})
    workspace.knowledge.set_selection(conversation["id"], [])
    assert not workspace.knowledge.search("stagnation", conversation=conversation["id"])["results"]
    with pytest.raises(ValueError, match="not available"):
        workspace.knowledge.read(first["id"], conversation=conversation["id"])
    workspace.knowledge.configure({"id": source["id"], "enabled": False})
    with pytest.raises(ValueError, match="not available"):
        workspace.knowledge.read(first["id"])
    assert hit(other)["id"] == first["id"]


def test_exclusions_symlinks_failure_and_offline_source(library, tmp_path):
    _, workspace, folder, source = library
    knowledge = workspace.knowledge
    for directory in (".private", "build", "node_modules"):
        (folder / directory).mkdir()
        (folder / directory / "private.md").write_text("do_not_index")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "private.md").write_text("do_not_index")
    (folder / "linked").symlink_to(outside, target_is_directory=True)
    (folder / "secret.json").write_text('{"value":"do_not_index"}')
    knowledge.sync(force=True)
    assert not knowledge.search("do_not_index")["results"]
    before = hit(knowledge)
    offline = folder.with_name("offline")
    folder.rename(offline)
    knowledge.sync(force=True)
    assert knowledge._source(source["id"])["state"] == "unavailable"
    assert hit(knowledge)["id"] == before["id"]
    offline.rename(folder)
    (folder / "reference.md").write_bytes(b"\x00binary")
    knowledge.sync(force=True)
    assert not knowledge.search("stagnation")["results"]
    assert knowledge._source(source["id"])["state"] == "attention"
    (folder / "reference.md").write_text("stagnation recovered")
    knowledge.sync(force=True)
    assert hit(knowledge)["id"] == before["id"]


def test_shared_folder_keeps_distinct_exclusions(library):
    spaces, workspace, folder, original = library
    (folder / "omit.txt").write_text("excluded sentinel content")
    workspace.knowledge.sync(force=True)
    assert hit(workspace.knowledge, "sentinel")["path"] == "omit.txt"
    spaces.create({"name": "Filtered workspace", "id": "filtered"})
    filtered = spaces.open("filtered").knowledge
    source = filtered.add({"path": str(folder), "excludes": ["omit.txt"]})
    filtered._thread.join(10)
    assert source["id"] != original["id"]
    assert not filtered.search("sentinel")["results"]
    assert hit(filtered)["path"] == "reference.md"
    assert hit(workspace.knowledge, "sentinel")["path"] == "omit.txt"
    spaces.create({"name": "Same filter", "id": "same-filter"})
    same = spaces.open("same-filter").knowledge
    attached = same.add({"path": str(folder), "excludes": ["omit.txt", "omit.txt"]})
    same._thread.join(10)
    assert attached["id"] == source["id"]
    assert not same.search("sentinel")["results"]


def test_cached_extraction_keeps_each_files_title(library):
    _, workspace, folder, _ = library
    (folder / "alpha.txt").write_text("identical content without a heading")
    (folder / "beta.txt").write_text("identical content without a heading")
    workspace.knowledge.sync(force=True)
    alpha = hit(workspace.knowledge, "alpha")
    beta = hit(workspace.knowledge, "beta")
    assert alpha["title"] == "alpha"
    assert beta["title"] == "beta"
    assert alpha["revision"] == beta["revision"]
    assert workspace.knowledge.read(beta["id"])["title"] == "beta"


def test_structured_conversation_memory_and_deletion(library):
    _, workspace, _, _ = library
    conversation = workspace.create({"name": "Boundary conditions"})
    directory = workspace.directory(conversation["id"])
    turn = directory / "turns" / "1234567890000000000"
    turn.mkdir()
    put(turn / "request.json", {"message": "Why reject periodic walls?", "created_at": 1234567890})
    workspace.knowledge.sync(force=True)
    assert not workspace.knowledge.search("periodic", kind="conversations")["results"]
    (turn / "events.jsonl").write_text(
        json.dumps(
            {"type": "result", "result": "Periodic walls produced an unphysical return flow."}
        )
        + "\n"
    )
    workspace.knowledge.sync(force=True)
    result = hit(workspace.knowledge, "periodic", kind="conversations")
    source = workspace.knowledge.read(result["id"])
    assert source["conversation"] == conversation["id"]
    assert "User:" in source["text"] and "Assistant:" in source["text"]
    assert source["evidence_status"] == "context_only"
    shutil.rmtree(directory)
    workspace.knowledge.forget_conversation(conversation["id"])
    assert not workspace.knowledge.search("periodic", kind="conversations")["results"]
    with pytest.raises(ValueError):
        workspace.knowledge.read(result["id"], revision=result["revision"])


def test_source_selection_and_frozen_context_reach_agent(library, monkeypatch):
    from conjecture_solver.web import workspace as module

    _, workspace, folder, source = library
    conversation = workspace.create({"name": "Use reference", "knowledge_sources": [source["id"]]})
    monkeypatch.setattr(
        workspace,
        "project_connection",
        lambda _: {"backend": "builtin", "model": "fixture", "api_key": "fixture"},
    )
    monkeypatch.setattr(workspace, "inventory_context", lambda: "")
    monkeypatch.setattr(module, "spawn", lambda *args: {})
    result = hit(workspace.knowledge)
    workspace.send(
        conversation["id"], {"message": "Use this reference", "knowledge_refs": [result]}
    )
    directory = workspace.directory(conversation["id"])
    turn = next((directory / "turns").iterdir())
    prompt = (turn / "prompt.txt").read_text()
    assert "Cooling before stagnation" in prompt
    assert "knowledge_search" in prompt
    receipt = next((turn / "knowledge-context").glob("*.json"))
    saved = receipt.read_bytes()
    (folder / "reference.md").write_text("A revised source")
    workspace.knowledge.sync(force=True)
    assert receipt.read_bytes() == saved
    study_context = directory / "study-context"
    assert workspace.knowledge.freeze_references(conversation["id"], study_context) == 1
    assert "Cooling before stagnation" in (study_context / "references.json").read_text()
    assert (
        workspace.project(conversation["id"])["messages"][-1]["knowledge_citations"][0]["revision"]
        == result["revision"]
    )


def test_slide_order_and_speaker_notes(tmp_path):
    path = tmp_path / "talk.pptx"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(
            "ppt/presentation.xml",
            '<p:presentation xmlns:p="p" xmlns:r="r"><p:sldIdLst>'
            '<p:sldId id="9" r:id="two"/><p:sldId id="8" r:id="one"/>'
            "</p:sldIdLst></p:presentation>",
        )
        archive.writestr(
            "ppt/_rels/presentation.xml.rels",
            '<Relationships><Relationship Id="one" Target="slides/slide1.xml"/>'
            '<Relationship Id="two" Target="slides/slide2.xml"/></Relationships>',
        )
        archive.writestr("ppt/slides/slide1.xml", "<root><p><t>Second slide</t></p></root>")
        archive.writestr("ppt/slides/slide2.xml", "<root><p><t>First slide</t></p></root>")
        archive.writestr(
            "ppt/slides/_rels/slide2.xml.rels",
            '<Relationships><Relationship Id="note" Type="example/notesSlide" '
            'Target="../notesSlides/notesSlide1.xml"/></Relationships>',
        )
        archive.writestr(
            "ppt/notesSlides/notesSlide1.xml",
            "<root><p><t>Explain the magnetic topology.</t></p></root>",
        )
    parsed = extract(path)
    assert parsed["kind"] == "slides"
    assert "First slide" in parsed["sections"][0]["text"]
    assert "magnetic topology" in parsed["sections"][0]["text"]
    assert parsed["sections"][0]["location"].startswith("Slide 1")
    assert "Second slide" in parsed["sections"][1]["text"]


def _minimal_pdf(text: str) -> bytes:
    escaped = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    stream = f"BT /F1 12 Tf 72 720 Td ({escaped}) Tj ET\n".encode("ascii")
    objects = [
        b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n",
        b"2 0 obj\n<< /Type /Pages /Kids [3 0 R] /Count 1 >>\nendobj\n",
        b"3 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
        b"/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>\nendobj\n",
        b"4 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>\nendobj\n",
        f"5 0 obj\n<< /Length {len(stream)} >>\nstream\n".encode("ascii")
        + stream
        + b"endstream\nendobj\n",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for obj in objects:
        offsets.append(len(out))
        out.extend(obj)
    xref_pos = len(out)
    out.extend(f"xref\n0 {len(offsets)}\n0000000000 65535 f \n".encode("ascii"))
    for off in offsets[1:]:
        out.extend(f"{off:010d} 00000 n \n".encode("ascii"))
    out.extend(
        f"trailer\n<< /Size {len(offsets)} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode(
            "ascii"
        )
    )
    return bytes(out)


def test_pdf_page_citation_and_chinese_search(library):
    pytest.importorskip("pypdf")

    _, workspace, folder, _ = library
    (folder / "paper.pdf").write_bytes(_minimal_pdf("Magnetic diffusion reference"))
    workspace.knowledge.sync(force=True)
    result = hit(workspace.knowledge, "diffusion", kind="papers")
    assert workspace.knowledge.read(result["id"])["location"].startswith("Page 1")
    assert hit(workspace.knowledge, "磁重联")["kind"] == "documents"


def test_pdf_surrogates_are_reported_and_do_not_break_json(tmp_path, monkeypatch):
    pypdf = pytest.importorskip("pypdf")
    from types import SimpleNamespace

    monkeypatch.setattr(
        pypdf,
        "PdfReader",
        lambda _: SimpleNamespace(
            is_encrypted=False,
            pages=[SimpleNamespace(extract_text=lambda: "Magnetic \udcfe field")],
        ),
    )
    result = extract(tmp_path / "malformed-font.pdf")
    assert "could not be decoded" in result["warning"]
    assert result["sections"][0]["text"] == "Magnetic ? field"
    json.dumps(result, ensure_ascii=False).encode("utf-8")


def test_http_tokens_scope_readonly_and_download(library):
    spaces, workspace, _, source = library
    app = SimjectureWebApplication(runs_root=spaces.root, scan_roots=(spaces.root,))
    server = create_server(app, port=0, background_maintenance=False)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with httpx.Client(
            base_url=f"http://127.0.0.1:{server.server_port}", trust_env=False
        ) as client:
            boot = client.get("/api/workspace/bootstrap").json()
            assert boot["knowledge_available"]
            result = client.get("/api/workspace/knowledge-search?q=stagnation").json()["results"][0]
            params = {"id": result["id"], "revision": result["revision"]}
            assert client.get(
                "/api/workspace/knowledge-original", params=params
            ).content.startswith(b"# Radiation")
            assert client.post("/api/workspace/knowledge-refresh", json={}).status_code == 403
            app.allow_mutations = False
            assert (
                client.post(
                    "/api/workspace/knowledge-refresh",
                    json={},
                    headers={"X-Simjecture-Token": boot["control_token"]},
                ).status_code
                == 403
            )
            assert client.get("/api/workspace/knowledge-read", params=params).status_code == 200
            assert (
                "simjecture-knowledge"
                in client.get("/api/workspace/knowledge-access").json()["mcp"]["mcpServers"]
            )
            assert client.get("/assets/workspace-knowledge.js").status_code == 200
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_real_mcp_search_and_read(library):
    pytest.importorskip("mcp")
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    spaces, _, _, _ = library
    parameters = StdioServerParameters(
        command=sys.executable,
        args=[
            "-m",
            "conjecture_solver.cli",
            "knowledge",
            "--runs-root",
            str(spaces.root),
            "mcp",
        ],
    )

    async def exercise():
        async with (
            stdio_client(parameters) as (reader, writer),
            ClientSession(reader, writer) as session,
        ):
            await session.initialize()
            listing = await session.list_tools()
            assert {t.name for t in listing.tools} == {
                "knowledge_search",
                "knowledge_read",
                "knowledge_outline",
                "knowledge_find_in_doc",
                "knowledge_status",
            }
            response = await session.call_tool(
                "knowledge_search", {"query": "stagnation", "path_glob": "*.md"}
            )
            assert not getattr(response, "is_error", getattr(response, "isError", False))
            data = json.loads(response.content[0].text)
            item = data["results"][0]
            response = await session.call_tool(
                "knowledge_read",
                {"id": item["id"], "revision": item["revision"], "chunk": 0, "chunk_end": 0},
            )
            assert not getattr(response, "is_error", getattr(response, "isError", False))
            assert "Cooling" in response.content[0].text
            outline_resp = await session.call_tool(
                "knowledge_outline", {"id": item["id"], "revision": item["revision"]}
            )
            assert not getattr(outline_resp, "is_error", getattr(outline_resp, "isError", False))
            outline_data = json.loads(outline_resp.content[0].text)
            assert outline_data["entries"][0]["title"] == "Radiation baseline"
            find_resp = await session.call_tool(
                "knowledge_find_in_doc", {"id": item["id"], "pattern": "Cooling.*stagnation"}
            )
            assert not getattr(find_resp, "is_error", getattr(find_resp, "isError", False))
            find_data = json.loads(find_resp.content[0].text)
            assert find_data["matches"] and find_data["matches"][0]["chunk"] == 0

    asyncio.run(exercise())


def test_batched_indexing_500_docs_and_single_connection_search(tmp_path, monkeypatch):
    import time

    folder = tmp_path / "batch500"
    folder.mkdir()
    for i in range(500):
        (folder / f"doc_{i:04d}.md").write_text(
            f"# Plasma run {i}\nMagnetic reconnection stability metric value_{i}.\n"
        )
    spaces = WorkspaceDirectory(tmp_path / "artifacts")
    kb = spaces.open().knowledge
    real_db = kb.db
    sync_opens = 0

    def counting_db():
        nonlocal sync_opens
        sync_opens += 1
        return real_db()

    monkeypatch.setattr(kb, "db", counting_db)
    monkeypatch.setattr(kb, "refresh", lambda: {"message": "deferred"})
    source = kb.add({"path": str(folder), "name": "batch500"})
    sync_opens = 0
    t0 = time.perf_counter()
    kb.sync(force=True)
    elapsed = time.perf_counter() - t0
    assert elapsed < 1.0, f"500-doc batched sync took {elapsed:.3f}s (expected < 1.0s)"
    # sync() touches sources() + _source() + 1 reused connection per source in _sync_source().
    assert sync_opens <= 10
    assert kb.sources()[0]["documents"] == 500

    # Verify kb.search() opens only a single SQLite connection across allowed() + search().
    search_opens = 0

    def counting_search_db():
        nonlocal search_opens
        search_opens += 1
        return real_db()

    monkeypatch.setattr(kb, "db", counting_search_db)
    hits = kb.search("value_499")["results"]
    assert hits and hits[0]["path"] == "doc_0499.md"
    assert search_opens == 1
    assert source["kind"] == "folder"


def test_fail_fast_max_files_leaves_zero_partial_rows(tmp_path, monkeypatch):
    import conjecture_solver.knowledge as knowledge_module

    spaces = WorkspaceDirectory(tmp_path / "artifacts")
    workspace = spaces.open()
    folder = tmp_path / "too_many"
    folder.mkdir()
    for i in range(51):
        (folder / f"item_{i:03d}.md").write_text(f"Document {i}\n")
    kb = workspace.knowledge
    monkeypatch.setattr(knowledge_module, "MAX_FILES", 50)
    monkeypatch.setattr(kb, "refresh", lambda: {"message": "deferred"})
    store_calls = 0
    real_store = kb._store

    def spy_store(*args, **kwargs):
        nonlocal store_calls
        store_calls += 1
        return real_store(*args, **kwargs)

    monkeypatch.setattr(kb, "_store", spy_store)
    source = kb.add({"path": str(folder), "name": "too_many"})
    kb.sync(force=True)
    info = kb._source(source["id"])
    assert info["state"] == "unavailable"
    assert "exceeds 50 eligible files" in info["error"]
    assert store_calls == 0
    with kb.db() as db:
        assert (
            db.execute("SELECT count(*) FROM documents WHERE source=?", (source["id"],)).fetchone()[
                0
            ]
            == 0
        )


def test_soft_delete_purges_passages_and_fts_while_preserving_versions(library):
    _, workspace, folder, _ = library
    kb = workspace.knowledge
    for idx in range(3):
        (folder / f"ephemeral_{idx}.md").write_text(f"# Note {idx}\nUnique deleted_marker_{idx}.\n")
    kb.sync(force=True)
    target = hit(kb, "deleted_marker_1")
    for idx in range(3):
        (folder / f"ephemeral_{idx}.md").unlink()
    kb.sync(force=True)
    assert not kb.search("deleted_marker_1")["results"]
    with kb.db() as db:
        inactive_passages = db.execute(
            "SELECT count(*) FROM passages p JOIN documents d ON d.id=p.document WHERE d.active=0"
        ).fetchone()[0]
        assert inactive_passages == 0
        fts_hits = db.execute(
            "SELECT count(*) FROM search WHERE search MATCH '\"deleted_marker_1\"'"
        ).fetchone()[0]
        assert fts_hits == 0
    historical = kb.read(target["id"], revision=target["revision"])
    assert historical["current"] is False
    assert "deleted_marker_1" in historical["text"]

    # Restoring the file makes it active and searchable again.
    (folder / "ephemeral_1.md").write_text("# Note 1\nUnique deleted_marker_1.\n")
    kb.sync(force=True)
    restored = hit(kb, "deleted_marker_1")
    assert restored["id"] == target["id"]


def test_ipynb_over_2mib_strips_base64_outputs_before_cap(library):
    _, workspace, folder, source = library
    kb = workspace.knowledge
    big_png = "A" * (2_400_000)
    notebook = {
        "nbformat": 4,
        "nbformat_minor": 5,
        "metadata": {},
        "cells": [
            {
                "cell_type": "code",
                "source": ["def compute_dispersion_relation(k):\n", "    return k * k\n"],
                "outputs": [{"output_type": "display_data", "data": {"image/png": big_png}}],
            }
        ],
    }
    nb_path = folder / "inline_plots.ipynb"
    nb_path.write_text(json.dumps(notebook))
    assert nb_path.stat().st_size > 2 * 1024**2
    kb.sync(force=True)
    assert kb._source(source["id"])["state"] == "ready"
    found = hit(kb, "compute_dispersion_relation")
    assert found["path"] == "inline_plots.ipynb"

    # A notebook whose stripped code cells themselves exceed 2 MiB is still rejected.
    huge_code_nb = {
        "nbformat": 4,
        "nbformat_minor": 5,
        "metadata": {},
        "cells": [{"cell_type": "code", "source": ["x = 'a'\n" * 300_000], "outputs": []}],
    }
    (folder / "huge_code.ipynb").write_text(json.dumps(huge_code_nb))
    kb.sync(force=True)
    info = kb._source(source["id"])
    assert info["state"] == "attention"
    assert any(
        item["path"] == "huge_code.ipynb" and "size limit" in item["message"]
        for item in json.loads(info["issues"])
    )


def test_scientific_text_formats_indexed_with_expected_kinds(library):
    _, workspace, folder, _ = library
    kb = workspace.knowledge
    samples = {
        "calibration.csv": (
            "documents",
            "CSV_CALIBRATION_MARKER_991",
            "param,value\nCSV_CALIBRATION_MARKER_991,42.0\n",
        ),
        "spectrum.tsv": (
            "documents",
            "TSV_SPECTRUM_MARKER_992",
            "wl\tflux\nTSV_SPECTRUM_MARKER_992\t1.5\n",
        ),
        "scf.in": (
            "documents",
            "QE_INPUT_MARKER_993",
            "&CONTROL\n  prefix = 'QE_INPUT_MARKER_993'\n/\n",
        ),
        "kernel.cu": (
            "code",
            "CUDA_KERNEL_MARKER_994",
            "__global__ void CUDA_KERNEL_MARKER_994() {}\n",
        ),
        "kernel.cuh": ("code", "CUDA_HEADER_MARKER_995", "void CUDA_HEADER_MARKER_995();\n"),
        "solver.cc": ("code", "CC_SOLVER_MARKER_996", "int CC_SOLVER_MARKER_996() { return 0; }\n"),
        "mesh.cxx": ("code", "CXX_MESH_MARKER_997", "int CXX_MESH_MARKER_997() { return 0; }\n"),
        "fields.hh": ("code", "HH_FIELD_MARKER_998", "struct HH_FIELD_MARKER_998 {};\n"),
        "grid.hxx": ("code", "HXX_GRID_MARKER_999", "struct HXX_GRID_MARKER_999 {};\n"),
        "proof.lean": (
            "code",
            "LEAN_PROOF_MARKER_1000",
            "theorem LEAN_PROOF_MARKER_1000 : True := trivial\n",
        ),
        "config.xml": (
            "documents",
            "XML_CONFIG_MARKER_1001",
            "<cfg><tag>XML_CONFIG_MARKER_1001</tag></cfg>\n",
        ),
        "report.html": (
            "documents",
            "HTML_REPORT_MARKER_1002",
            "<html><body>HTML_REPORT_MARKER_1002</body></html>\n",
        ),
    }
    for name, (_, _, content) in samples.items():
        (folder / name).write_text(content)
    kb.sync(force=True)
    for name, (expected_kind, marker, _) in samples.items():
        found = hit(kb, marker)
        assert found["path"] == name
        assert found["kind"] == expected_kind


def test_porter_camelcase_latex_hyphen_and_two_phase_search(library):
    _, workspace, folder, _ = library
    kb = workspace.knowledge
    (folder / "optics.tex").write_text(
        "\\section{Achromat}\nOptimize achromatic radius with computeWavefrontZernike "
        "and \\mathrm{TiO_2} non-equilibrium coatings.\n"
    )
    (folder / "plasmoid.md").write_text("# Reconnection\nPlasmoid tearing instability rate.\n")
    (folder / "galilean.py").write_text(
        "def apply_galilean_psatd_shift(field):\n    return field\n"
    )
    for i in range(6):
        (folder / f"noise_{i}.md").write_text(f"# Shift {i}\nApply generic phase shift {i}.\n")
    kb.sync(force=True)

    # Porter stemming
    assert hit(kb, "optimizing achromatic radius")["path"] == "optics.tex"
    assert hit(kb, "plasmoids reconnection")["path"] == "plasmoid.md"
    # camelCase / PascalCase splitting
    assert hit(kb, "Wavefront Zernike")["path"] == "optics.tex"
    # LaTeX subscript + hyphen normalization
    assert hit(kb, "TiO2 nonequilibrium")["path"] == "optics.tex"
    # Single exact symbol skips noisy OR fallback
    sym_hits = kb.search("apply_galilean_psatd_shift")["results"]
    assert len(sym_hits) == 1
    assert sym_hits[0]["path"] == "galilean.py"
    # Multi-word query with <5 AND hits falls back to OR while keeping exact AND hit #1
    multi_hits = kb.search("plasmoids tearing unmatched_rare_word")["results"]
    assert multi_hits and multi_hits[0]["path"] == "plasmoid.md"


def test_legacy_local_index_migrates_fts_purges_dead_rows_and_uses_indexes(tmp_path):
    import sqlite3

    spaces = WorkspaceDirectory(tmp_path / "artifacts")
    workspace = spaces.open()
    folder = tmp_path / "legacy_docs"
    folder.mkdir()
    (folder / "active.py").write_text(
        "def computeWavefrontZernike():\n    # optimizing\n    pass\n"
    )
    (folder / "deleted.md").write_text("# Gone\nObsolete dead_fts_token.\n")
    kb = workspace.knowledge
    source = kb.add({"path": str(folder), "name": "legacy"})
    kb._thread.join(10)
    db_path = kb.db_path

    # Simulate a pre-upgrade local index.sqlite (user_version=0, raw FTS5 without porter,
    # missing composite indexes, and dead passages/search rows for an inactive document).
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    dead_doc = conn.execute("SELECT id FROM documents WHERE path='deleted.md'").fetchone()["id"]
    conn.executescript(
        f"""
        DROP INDEX IF EXISTS documents_source_indexed;
        DROP INDEX IF EXISTS passages_document_ordinal;
        DROP TABLE IF EXISTS search;
        CREATE VIRTUAL TABLE search USING fts5(title,path,body);
        UPDATE documents SET active=0 WHERE id='{dead_doc}';
        PRAGMA user_version = 0;
        """
    )
    for row in conn.execute(
        "SELECT p.id, d.title, d.path, p.text FROM passages p JOIN documents d ON d.id=p.document"
    ).fetchall():
        conn.execute(
            "INSERT INTO search(rowid,title,path,body) VALUES(?,?,?,?)",
            (row["id"], row["title"].lower(), row["path"].lower(), row["text"].lower()),
        )
    conn.commit()
    conn.close()

    # Re-opening Knowledge migrates FTS5, creates composite indexes, and purges dead passages.
    migrated = WorkspaceDirectory(tmp_path / "artifacts").open().knowledge
    with migrated.db() as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == 3
        tables = {
            r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        assert "search_content" not in tables
        db.execute("INSERT INTO search(search) VALUES('integrity-check')")
        assert (
            db.execute("SELECT count(*) FROM versions WHERE typeof(content)='text'").fetchone()[0]
            == 0
        )
        assert (
            db.execute("SELECT count(*) FROM passages WHERE document=?", (dead_doc,)).fetchone()[0]
            == 0
        )
        assert (
            db.execute("SELECT count(*) FROM versions WHERE document=?", (dead_doc,)).fetchone()[0]
            == 1
        )
        plan = " | ".join(
            r["detail"]
            for r in db.execute(
                "EXPLAIN QUERY PLAN "
                "SELECT d.*,p.ordinal,p.location,p.text,s.name,s.state "
                "FROM documents d JOIN passages p ON p.document=d.id AND p.ordinal=0 "
                "JOIN sources s ON s.id=d.source "
                "WHERE d.active=1 AND d.source IN (?) ORDER BY d.indexed DESC LIMIT 30",
                (source["id"],),
            )
        )
        assert "documents_source_indexed" in plan
        assert "passages_document_ordinal" in plan

    # Immediately supports camelCase + Porter search without re-syncing.
    assert hit(migrated, "Wavefront Zernike")["path"] == "active.py"
    assert hit(migrated, "optimize")["path"] == "active.py"
    assert not migrated.search("dead_fts_token")["results"]


def test_windows_guards_and_pptx_posix_speaker_notes(tmp_path, monkeypatch):
    import conjecture_solver.knowledge as knowledge_module
    import conjecture_solver.knowledge_extract as extract_module

    # 1) _source_lock falls back cleanly when fcntl is unavailable (Windows).
    spaces = WorkspaceDirectory(tmp_path / "artifacts")
    kb = spaces.open().knowledge
    monkeypatch.setattr(knowledge_module, "fcntl", None)
    with kb._source_lock("win-src", blocking=True) as first:
        assert first is True
        with kb._source_lock("win-src", blocking=False) as second:
            assert second is False
    with kb._source_lock("win-src", blocking=False) as after:
        assert after is True

    # 2) _apply_resource_limits is a safe no-op when resource is unavailable (Windows).
    monkeypatch.setitem(sys.modules, "resource", None)
    extract_module._apply_resource_limits()

    # 3) PPTX speaker notes ZIP lookup uses posixpath (never OS-dependent Path on ZIP members).
    pptx = tmp_path / "windows_notes.pptx"
    with zipfile.ZipFile(pptx, "w") as archive:
        archive.writestr(
            "ppt/presentation.xml",
            '<p:presentation xmlns:p="p" xmlns:r="r"><p:sldIdLst>'
            '<p:sldId id="1" r:id="s1"/></p:sldIdLst></p:presentation>',
        )
        archive.writestr(
            "ppt/_rels/presentation.xml.rels",
            '<Relationships><Relationship Id="s1" Target="slides/slide1.xml"/></Relationships>',
        )
        archive.writestr("ppt/slides/slide1.xml", "<root><p><t>Main slide</t></p></root>")
        archive.writestr(
            "ppt/slides/_rels/slide1.xml.rels",
            '<Relationships><Relationship Id="n1" Type="example/notesSlide" '
            'Target="../notesSlides/notesSlide1.xml"/></Relationships>',
        )
        archive.writestr(
            "ppt/notesSlides/notesSlide1.xml",
            "<root><p><t>POSIX speaker notes marker</t></p></root>",
        )

    real_path = extract_module.Path

    def guard_path(arg):
        if isinstance(arg, str) and arg.startswith("ppt/"):
            raise AssertionError(f"ZIP member lookup must use posixpath, not Path({arg!r})")
        return real_path(arg)

    monkeypatch.setattr(extract_module, "Path", guard_path)
    parsed = extract_module.extract(pptx)
    assert "POSIX speaker notes marker" in parsed["sections"][0]["text"]


def test_tokens_preserve_snake_case_identifiers_and_normalize_latex():
    from conjecture_solver.knowledge_store import tokens

    for ident in ("CSV_CALIBRATION_MARKER_991", "run_2_step_3", "plasma_2d_case_1"):
        toks = tokens(ident)
        assert ident.lower() in toks, f"Expected exact identifier token for {ident}: {toks}"
    assert "tio2" in tokens(r"\mathrm{TiO_2}") and "tio_2" in tokens(r"\mathrm{TiO_2}")
    assert "tio2" in tokens(r"\mathrm{TiO}_{2}")
    assert "sio2" in tokens(r"SiO_{2}") and "sio_2" in tokens(r"SiO_{2}")
    bz = tokens(r"B_{z}")
    assert "b_z" in bz and "b" in bz and "z" in bz
    assert "h2o" in tokens("H_2O") and "h_2o" in tokens("H_2O")


def test_windows_msvcrt_source_lock_contention_and_size(tmp_path, monkeypatch):
    import errno
    from types import SimpleNamespace

    import conjecture_solver.knowledge as knowledge_module
    import conjecture_solver.knowledge_store as store_module

    spaces = WorkspaceDirectory(tmp_path / "artifacts")
    kb = spaces.open().knowledge
    monkeypatch.setattr(knowledge_module, "fcntl", None)

    sleeps: list[float] = []
    monkeypatch.setattr(store_module.time, "sleep", sleeps.append)

    state = {"failures_left": 0, "unlocks": 0}

    def fake_locking(_fd, mode, _nbytes):
        if mode == 2:  # LK_NBLCK
            if state["failures_left"] > 0:
                state["failures_left"] -= 1
                raise OSError(errno.EDEADLK, "Resource deadlock avoided")
        elif mode == 0:  # LK_UNLCK
            state["unlocks"] += 1

    fake_msvcrt = SimpleNamespace(LK_UNLCK=0, LK_LOCK=1, LK_NBLCK=2, locking=fake_locking)
    monkeypatch.setitem(sys.modules, "msvcrt", fake_msvcrt)

    # Non-blocking contention returns False cleanly.
    state["failures_left"] = 1
    with kb._source_lock("msvcrt-src", blocking=False) as acquired:
        assert acquired is False
    assert sleeps == []

    # Blocking contention retries on EDEADLK until lock is acquired, then unlocks on exit.
    state["failures_left"] = 2
    with kb._source_lock("msvcrt-src", blocking=True) as acquired:
        assert acquired is True
    assert len(sleeps) == 2
    assert state["unlocks"] == 1

    # Re-acquiring lock does not grow the 1-byte lock file on "a+b".
    with kb._source_lock("msvcrt-src", blocking=True) as acquired:
        assert acquired is True
    assert state["unlocks"] == 2
    assert (kb.root / "msvcrt-src.lock").stat().st_size == 1


def test_kb04_contentless_fts5_zlib_versions_v2_migration_and_prune(tmp_path):
    import sqlite3

    from conjecture_solver.knowledge_store import decode_version_content

    spaces = WorkspaceDirectory(tmp_path / "artifacts")
    workspace = spaces.open()
    folder = tmp_path / "corpus"
    folder.mkdir()
    doc_path = folder / "evolving.md"
    doc_path.write_text("# Rev 1\nUnique alpha_version_one content.\n" * 40)
    kb = workspace.knowledge
    kb.add({"path": str(folder), "name": "kb04"})
    kb._thread.join(10)

    # Fresh DB uses contentless FTS5 (no search_content) and zlib-compressed BLOB versions.
    with kb.db() as db:
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert "search_content" not in tables
        row = db.execute("SELECT typeof(content), content FROM versions LIMIT 1").fetchone()
        assert row[0] == "blob"
        assert bytes(row[1]).startswith(b"SJZ1")
        db.execute("INSERT INTO search(search) VALUES('integrity-check')")

    rev1 = hit(kb, "alpha_version_one")
    # Pin rev1 in a conversation turn receipt so GC must keep it.
    conv = workspace.create({"name": "Pinned receipt"})
    rcpt_dir = workspace.directory(conv["id"]) / "turns" / "1001" / "knowledge-context"
    rcpt_dir.mkdir(parents=True)
    put(rcpt_dir / "pinned.json", {"id": rev1["id"], "revision": rev1["revision"], "chunk": 0})

    # Edit file 5 more times to create 6 total versions.
    revs = [rev1["revision"]]
    for i in range(2, 7):
        doc_path.write_text(f"# Rev {i}\nUnique alpha_version_{i} content.\n" * 40)
        kb.sync(force=True)
        revs.append(hit(kb, f"alpha_version_{i}")["revision"])

    with kb.db() as db:
        db.execute("INSERT INTO search(search) VALUES('integrity-check')")
        assert (
            db.execute("SELECT count(*) FROM versions WHERE document=?", (rev1["id"],)).fetchone()[
                0
            ]
            == 6
        )

    # Prune keeping latest 2 + active + pinned rev1 -> revs[0], revs[4], revs[5] survive; 3 pruned.
    summary = kb.prune_versions(keep_latest=2, vacuum=True)
    assert summary["pruned_versions"] == 3
    assert summary["retained_versions"] == 3
    assert summary["pinned_versions"] >= 1
    assert summary["vacuumed"] is True
    assert "alpha_version_one" in kb.read(rev1["id"], revision=revs[0])["text"]
    assert "alpha_version_6" in kb.read(rev1["id"], revision=revs[5])["text"]
    with pytest.raises(ValueError, match="revision"):
        kb.read(rev1["id"], revision=revs[1])

    # Simulate an existing v2 DB (contentful porter FTS5 + legacy uncompressed TEXT versions).
    conn = sqlite3.connect(kb.db_path)
    conn.row_factory = sqlite3.Row
    legacy_rows = [
        (json.dumps(decode_version_content(r["content"])), r["document"], r["revision"])
        for r in conn.execute("SELECT document, revision, content FROM versions").fetchall()
    ]
    conn.executemany("UPDATE versions SET content=? WHERE document=? AND revision=?", legacy_rows)
    conn.executescript(
        """
        DROP TABLE IF EXISTS search;
        CREATE VIRTUAL TABLE search USING fts5(
            title,path,body,tokenize="porter unicode61 tokenchars '_'"
        );
        PRAGMA user_version = 2;
        """
    )
    conn.commit()
    conn.close()

    upgraded = WorkspaceDirectory(tmp_path / "artifacts").open().knowledge
    with upgraded.db() as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == 3
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert "search_content" not in tables
        assert (
            db.execute("SELECT count(*) FROM versions WHERE typeof(content)='text'").fetchone()[0]
            == 0
        )
        db.execute("INSERT INTO search(search) VALUES('integrity-check')")
    assert hit(upgraded, "alpha_version_6")["id"] == rev1["id"]
    # Verify delete on migrated contentless FTS5 keeps integrity intact.
    doc_path.unlink()
    upgraded.sync(force=True)
    assert not upgraded.search("alpha_version_6")["results"]
    with upgraded.db() as db:
        db.execute("INSERT INTO search(search) VALUES('integrity-check')")


def test_kb08_persistent_worker_reuse_rotation_crash_and_timeout_recovery(tmp_path):
    import subprocess

    from conjecture_solver.knowledge_indexer import _DocumentExtractWorker

    pytest.importorskip("pypdf")
    pdfs = []
    for i in range(5):
        p = tmp_path / f"doc_{i}.pdf"
        p.write_bytes(_minimal_pdf(f"Persistent worker content marker_{i}"))
        pdfs.append(p)

    # 1) Reuse one worker process across all 5 PDFs and shut down cleanly on exit.
    with _DocumentExtractWorker(max_docs=10) as worker:
        for i, p in enumerate(pdfs):
            parsed = worker.extract(p)
            assert f"marker_{i}" in parsed["sections"][0]["text"]
        assert worker.spawns == 1
        assert worker.restarts == 0
        proc = worker._proc
        assert proc is not None and proc.poll() is None
    assert proc.poll() is not None

    # 2) Rotate cleanly after max_docs=2 documents (5 docs -> 3 spawns, 2 restarts).
    with _DocumentExtractWorker(max_docs=2) as worker:
        for p in pdfs:
            worker.extract(p)
        assert worker.spawns == 3
        assert worker.restarts == 2

    # 3) Crash recovery: worker exits abruptly on trigger file, recovers automatically for next doc.
    crash_script = (
        "import json, sys\n"
        "for line in sys.stdin:\n"
        "    req = json.loads(line)\n"
        "    if 'crash' in req['path']:\n"
        "        sys.exit(137)\n"
        "    out = {'id': req['id'], 'ok': True, 'result': "
        "{'title': 'ok', 'kind': 'papers', "
        "'sections': [{'location': 'Page 1', 'text': 'ok'}], 'warning': ''}}\n"
        "    sys.stdout.write(json.dumps(out) + '\\n')\n"
        "    sys.stdout.flush()\n"
    )
    crash_file = tmp_path / "crash_trigger.pdf"
    crash_file.write_bytes(b"%PDF-1.4\n")
    with _DocumentExtractWorker(cmd=[sys.executable, "-c", crash_script], timeout=5.0) as worker:
        assert worker.extract(pdfs[0])["title"] == "ok"
        with pytest.raises(ValueError, match="resource limit"):
            worker.extract(crash_file)
        # Next document automatically spawns a fresh worker and succeeds.
        assert worker.extract(pdfs[1])["title"] == "ok"
        assert worker.spawns >= 3

    # 4) Timeout recovery: worker stalls on hang file, gets killed, and next doc succeeds cleanly.
    hang_script = (
        "import json, os, select, sys\n"
        "for line in sys.stdin:\n"
        "    req = json.loads(line)\n"
        "    if 'hang' in req['path']:\n"
        "        select.select([], [], [], 30)\n"
        "    out = {'id': req['id'], 'ok': True, 'result': "
        "{'title': 'recovered', 'kind': 'papers', "
        "'sections': [{'location': 'Page 1', 'text': 'ok'}], 'warning': ''}}\n"
        "    sys.stdout.write(json.dumps(out) + '\\n')\n"
        "    sys.stdout.flush()\n"
    )
    hang_file = tmp_path / "hang_trigger.pdf"
    hang_file.write_bytes(b"%PDF-1.4\n")
    with _DocumentExtractWorker(cmd=[sys.executable, "-c", hang_script], timeout=0.35) as worker:
        with pytest.raises(subprocess.TimeoutExpired):
            worker.extract(hang_file)
        assert worker.extract(pdfs[0])["title"] == "recovered"
        assert worker.spawns == 2


def test_kb12_range_read_outline_find_in_doc_and_path_glob(tmp_path):
    pytest.importorskip("pypdf")
    spaces = WorkspaceDirectory(tmp_path / "artifacts")
    workspace = spaces.open()
    folder_a = tmp_path / "src_a"
    folder_b = tmp_path / "src_b"
    (folder_a / "notes").mkdir(parents=True)
    (folder_a / "code").mkdir(parents=True)
    folder_b.mkdir()

    # Long Markdown (>10 chunks, >22k chars) with headings + ignored fenced code heading.
    md_parts = [
        "# Main Title\n\n```python\n# not_a_heading\n```\n",
        "## Methods\n" + ("alpha method line\n" * 320),
        "### Solver Convergence\n" + ("beta convergence line with arr[0] marker\n" * 320),
        "## Results\n" + ("gamma final results line\n" * 320),
    ]
    (folder_a / "notes" / "guide.md").write_text("\n".join(md_parts))
    (folder_a / "notes" / "paper.tex").write_text(
        "\\section{Optics Setup}\nRay trace.\n\\subsection{Achromat}\n"
        "\\begin{theorem}\nF=ma\n\\end{theorem}\n"
    )
    (folder_a / "code" / "solver.py").write_text(
        "class FieldSolver:\n    def step_fields(self, dt):\n        return dt\n\n"
        "def run_all():\n    pass\n"
    )
    (folder_a / "code" / "kernel.cpp").write_text(
        "namespace mhd {\nstruct Grid {};\nvoid advance_flux(double dt) {\n}\n}\n"
    )
    (folder_a / "notes" / "slides.pptx").write_bytes(b"placeholder")
    with zipfile.ZipFile(folder_a / "notes" / "slides.pptx", "w") as zf:
        zf.writestr(
            "ppt/presentation.xml",
            '<p:presentation xmlns:p="p" xmlns:r="r"><p:sldIdLst>'
            '<p:sldId id="1" r:id="s1"/></p:sldIdLst></p:presentation>',
        )
        zf.writestr(
            "ppt/_rels/presentation.xml.rels",
            '<Relationships><Relationship Id="s1" Target="slides/slide1.xml"/></Relationships>',
        )
        zf.writestr("ppt/slides/slide1.xml", "<root><p><t>Tokamak Equilibrium</t></p></root>")
    (folder_a / "notes" / "brief.pdf").write_bytes(_minimal_pdf("Introduction\nPlasma equilibrium"))
    (folder_b / "other.md").write_text("# Other source\nShared convergence keyword.\n")

    kb = workspace.knowledge
    src_a = kb.add({"path": str(folder_a), "name": "src_a"})
    kb._thread.join(10)
    src_b = kb.add({"path": str(folder_b), "name": "src_b"})
    kb._thread.join(10)

    # 1) path_glob + sources filtering
    tex_hits = kb.search("achromat", path_glob="**/*.tex")["results"]
    assert len(tex_hits) == 1 and tex_hits[0]["path"] == "notes/paper.tex"
    src_b_hits = kb.search("convergence", sources=[src_b["id"]])["results"]
    assert len(src_b_hits) == 1 and src_b_hits[0]["source"] == src_b["id"]
    md_a_hits = kb.search("convergence", sources=[src_a["id"]], path_glob="notes/*.md")["results"]
    assert len(md_a_hits) == 1 and md_a_hits[0]["path"] == "notes/guide.md"

    # 2) chunk_end bounded range reading (clamped at <= 8 chunks / <= 20k chars)
    guide = md_a_hits[0]
    span = kb.read(guide["id"], revision=guide["revision"], chunk=0, chunk_end=1)
    assert span["chunk"] == 0 and span["chunk_end"] == 1
    assert span["truncated"] is False and len(span["locations"]) == 2
    clamped = kb.read(guide["id"], revision=guide["revision"], chunk=0, chunk_end=50)
    assert clamped["chunk_end"] - clamped["chunk"] + 1 <= 8
    assert len(clamped["text"]) <= 20_000
    assert clamped["truncated"] is True
    with pytest.raises(ValueError, match="chunk_end"):
        kb.read(guide["id"], chunk=2, chunk_end=1)

    # 3) knowledge_outline across Markdown, LaTeX, Python, C++, PDF, PPTX
    md_outline = kb.outline(guide["id"])
    md_titles = [e["title"] for e in md_outline["entries"]]
    assert "Main Title" in md_titles and "Methods" in md_titles and "Results" in md_titles
    assert "not_a_heading" not in md_titles
    tex_doc = hit(kb, "Achromat", path_glob="*.tex")
    tex_titles = [e["title"] for e in kb.outline(tex_doc["id"])["entries"]]
    assert "Optics Setup" in tex_titles and "Achromat" in tex_titles and "Theorem" in tex_titles
    py_doc = hit(kb, "FieldSolver", path_glob="*.py")
    py_titles = [e["title"] for e in kb.outline(py_doc["id"])["entries"]]
    assert (
        "class FieldSolver" in py_titles
        and "def step_fields" in py_titles
        and "def run_all" in py_titles
    )
    cpp_doc = hit(kb, "advance_flux", path_glob="*.cpp")
    cpp_titles = [e["title"] for e in kb.outline(cpp_doc["id"])["entries"]]
    assert any("Grid" in t for t in cpp_titles) and "advance_flux" in cpp_titles
    pptx_doc = hit(kb, "Tokamak", kind="slides")
    pptx_entries = kb.outline(pptx_doc["id"])["entries"]
    assert any("Slide 1" in e["title"] and "Tokamak" in e["title"] for e in pptx_entries)
    pdf_doc = hit(kb, "equilibrium", kind="papers")
    assert any("Page 1" in e["title"] for e in kb.outline(pdf_doc["id"])["entries"])

    # 4) knowledge_find_in_doc (regex, literal fallback, limit, ReDoS guard)
    rx = kb.find_in_doc(guide["id"], r"beta\s+convergence", limit=5)
    assert rx["match_mode"] == "regex" and len(rx["matches"]) == 5 and rx["truncated"] is True
    lit = kb.find_in_doc(guide["id"], "arr[0]", limit=3)
    assert lit["match_mode"] == "substring" and len(lit["matches"]) == 3
    with pytest.raises(ValueError, match="Invalid regular expression"):
        kb.find_in_doc(guide["id"], "[unclosed", regex=True)
    with pytest.raises(ValueError, match="Nested quantifier"):
        kb.find_in_doc(guide["id"], "(a+)+", regex=True)


def test_kb12_workspace_bridge_and_cli_integration(library, capsys):
    import argparse

    from conjecture_solver.knowledge_cli import configure as configure_cli
    from conjecture_solver.workspace_tools_bridge import workspace_bridge_tools

    spaces, workspace, folder, source = library
    (folder / "model.py").write_text(
        "# Module\nclass PlasmaGrid:\n    def solve_poisson(self):\n        return 42\n"
    )
    workspace.knowledge.sync(force=True)
    conv = workspace.create({"name": "Bridge test"})

    # 1) smolagents workspace_bridge_tools exposes all 4 KB tools cleanly.
    tools = {t.name: t for t in workspace_bridge_tools(conv["id"], workspace)}
    expected_tools = {
        "knowledge_search",
        "knowledge_read",
        "knowledge_outline",
        "knowledge_find_in_doc",
    }
    assert expected_tools <= set(tools)
    sr = json.loads(
        tools["knowledge_search"](query="PlasmaGrid", path_glob="*.py", sources=[source["id"]])
    )
    assert len(sr["results"]) == 1 and sr["results"][0]["path"] == "model.py"
    doc = sr["results"][0]
    ol = json.loads(tools["knowledge_outline"](id=doc["id"], revision=doc["revision"]))
    assert any("solve_poisson" in e["title"] for e in ol["entries"])
    fd = json.loads(tools["knowledge_find_in_doc"](id=doc["id"], pattern="return 42"))
    assert fd["matches"] and fd["matches"][0]["chunk"] == 0
    rd = json.loads(
        tools["knowledge_read"](id=doc["id"], revision=doc["revision"], chunk=0, chunk_end=0)
    )
    assert "solve_poisson" in rd["text"] and rd["chunk_end"] == 0

    # 2) knowledge_cli supports search --path-glob, outline, find, read --chunk-end, prune, audit.
    parser = argparse.ArgumentParser()
    configure_cli(parser)
    for argv, key in (
        (
            ["--runs-root", str(spaces.root), "search", "PlasmaGrid", "--path-glob", "*.py"],
            "results",
        ),
        (["--runs-root", str(spaces.root), "outline", doc["id"]], "entries"),
        (["--runs-root", str(spaces.root), "find", doc["id"], "solve_poisson"], "matches"),
        (
            [
                "--runs-root",
                str(spaces.root),
                "read",
                doc["id"],
                "--chunk",
                "0",
                "--chunk-end",
                "0",
            ],
            "text",
        ),
        (["--runs-root", str(spaces.root), "prune", "--keep-latest", "2"], "pruned_versions"),
        (["--runs-root", str(spaces.root), "audit-verify"], "valid"),
    ):
        args = parser.parse_args(argv)
        assert args.handler(args) == 0
        payload = json.loads(capsys.readouterr().out)
        assert key in payload


def test_kb08_worker_kills_and_recovers_after_oversized_response(tmp_path, monkeypatch):
    import conjecture_solver.knowledge_indexer as indexer_module

    monkeypatch.setattr(indexer_module, "EXTRACT_WORKER_MAX_RESPONSE_BYTES", 2048)
    oversize_script = (
        "import json, sys\n"
        "for line in sys.stdin:\n"
        "    req = json.loads(line)\n"
        "    if 'huge' in req['path']:\n"
        "        sys.stdout.write('{\"id\": ' + str(req['id']) + ', \"ok\": true, \"pad\": \"' "
        "+ ('A' * 8192) + '\"}\\n')\n"
        "    else:\n"
        "        out = {'id': req['id'], 'ok': True, 'result': "
        "{'title': 'clean', 'kind': 'papers', "
        "'sections': [{'location': 'Page 1', 'text': 'clean'}], 'warning': ''}}\n"
        "        sys.stdout.write(json.dumps(out) + '\\n')\n"
        "    sys.stdout.flush()\n"
    )
    huge_file = tmp_path / "huge.pdf"
    good_file = tmp_path / "good.pdf"
    huge_file.write_bytes(b"%PDF-1.4\n")
    good_file.write_bytes(b"%PDF-1.4\n")

    with indexer_module._DocumentExtractWorker(
        cmd=[sys.executable, "-c", oversize_script], timeout=5.0
    ) as worker:
        assert worker.extract(good_file)["title"] == "clean"
        first_proc = worker._proc
        assert first_proc is not None and first_proc.poll() is None
        with pytest.raises(ValueError, match="resource limit"):
            worker.extract(huge_file)
        # Worker must be killed and buffer cleared so the next doc succeeds cleanly.
        assert worker._proc is None
        assert first_proc.poll() is not None
        assert len(worker._read_buf) == 0
        assert worker.extract(good_file)["title"] == "clean"
        assert worker.spawns == 2
        assert worker.restarts == 1
