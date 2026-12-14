"""Bounded local document extraction. No source code or document macros execute."""

from __future__ import annotations

import json
import posixpath
import sys
import zipfile
from collections.abc import Iterator, Mapping, Sequence
from contextlib import suppress
from pathlib import Path
from typing import Any
from xml.etree import ElementTree as ET

MAX_TEXT = 500_000
MAX_PAGES = 400
MAX_EXTRACTED_NOTEBOOK_BYTES = 2 * 1024**2
TEXT_SUFFIXES = {
    ".md",
    ".rst",
    ".txt",
    ".tex",
    ".bib",
    ".py",
    ".cpp",
    ".c",
    ".h",
    ".hpp",
    ".cc",
    ".cxx",
    ".hh",
    ".hxx",
    ".cu",
    ".cuh",
    ".f90",
    ".f",
    ".sh",
    ".yaml",
    ".yml",
    ".toml",
    ".ini",
    ".cfg",
    ".json",
    ".ipynb",
    ".jl",
    ".m",
    ".rs",
    ".js",
    ".ts",
    ".csv",
    ".tsv",
    ".in",
    ".lean",
    ".xml",
    ".html",
}
DOCUMENT_SUFFIXES = {".pdf", ".pptx", ".docx"}
SPECIAL_NAMES = {"README", "Makefile", "CMakeLists.txt", "Dockerfile"}
CODE_SUFFIXES = {
    ".py",
    ".cpp",
    ".c",
    ".h",
    ".hpp",
    ".cc",
    ".cxx",
    ".hh",
    ".hxx",
    ".cu",
    ".cuh",
    ".f90",
    ".f",
    ".sh",
    ".jl",
    ".m",
    ".rs",
    ".js",
    ".ts",
    ".lean",
}


def chunks(text: str, location: str = "") -> Iterator[dict[str, str]]:
    """Keep lines intact and preserve an addressable parent page/slide."""
    lines = text.splitlines()
    start, pending, size = 1, [], 0
    for number, line in enumerate(lines, 1):
        if pending and size + len(line) > 2500:
            yield {
                "location": f"{location + ' · ' if location else ''}Lines {start}–{number - 1}",
                "text": "\n".join(pending),
            }
            pending, size, start = [], 0, number
        # Pathological generated single lines must not create unbounded tool results.
        for offset in range(0, max(1, len(line)), 2500):
            part = line[offset : offset + 2500]
            pending.append(part)
            size += len(part) + 1
            if size >= 2500:
                yield {
                    "location": f"{location + ' · ' if location else ''}Lines {start}–{number}",
                    "text": "\n".join(pending),
                }
                pending, size, start = [], 0, number + 1
    if pending:
        yield {
            "location": f"{location + ' · ' if location else ''}Lines {start}–{len(lines)}",
            "text": "\n".join(pending),
        }


def _read_xml_part(archive: zipfile.ZipFile, name: str) -> bytes:
    try:
        info = archive.getinfo(name)
    except KeyError as error:
        raise ValueError(f"Missing document XML part: {name}") from error
    if info.file_size > 8 * 1024**2:
        raise ValueError("A document XML part exceeds the extraction limit")
    data = archive.read(name)
    if b"<!DOCTYPE" in data or b"<!ENTITY" in data:
        raise ValueError("Document XML entities are not supported")
    return data


def _parse_xml_part(archive: zipfile.ZipFile, name: str) -> ET.Element:
    data = _read_xml_part(archive, name)
    try:
        return ET.fromstring(data)
    except ET.ParseError as error:
        raise ValueError(f"Malformed document XML: {error}") from error


def xml_text(archive: zipfile.ZipFile, name: str) -> str:
    root = _parse_xml_part(archive, name)
    paragraphs = []
    for paragraph in root.iter():
        if paragraph.tag.rsplit("}", 1)[-1] == "p":
            paragraphs.append(
                " ".join(
                    node.text or ""
                    for node in paragraph.iter()
                    if node.tag.rsplit("}", 1)[-1] == "t"
                )
            )
    return "\n".join(paragraphs)


def document_title(path: str | Path, sections: Sequence[Mapping[str, str]]) -> str:
    path = Path(path)
    title = path.stem.replace("_", " ")
    if path.suffix.lower() in {".md", ".rst", ".txt"}:
        heading = next((s["text"].splitlines()[0] for s in sections if s["text"].strip()), "")
        if heading.startswith("# "):
            title = heading[2:180]
    return title


def extract(path: str | Path) -> dict[str, Any]:
    path = Path(path)
    suffix = path.suffix.lower()
    sections: list[dict[str, str]] = []
    warnings: list[str] = []
    remaining = MAX_TEXT

    def add(text: str, location: str = "") -> None:
        nonlocal remaining
        clean = text.encode("utf-8", errors="replace").decode("utf-8")
        if clean != text:
            warning = "Some characters could not be decoded; inspect the original"
            if warning not in warnings:
                warnings.append(warning)
        text = clean
        if len(text) > remaining and "Text extraction limit reached" not in warnings:
            warnings.append("Text extraction limit reached")
        text = text[:remaining]
        remaining -= len(text)
        sections.extend(chunks(text, location))

    if suffix == ".pdf":
        try:
            from pypdf import PdfReader
        except ImportError as error:
            raise ValueError(
                "PDF support needs the knowledge extra: uv sync --extra knowledge"
            ) from error
        reader = PdfReader(path)
        if reader.is_encrypted and not reader.decrypt(""):
            raise ValueError("Password-protected PDF")
        if len(reader.pages) > MAX_PAGES:
            warnings.append(f"Only the first {MAX_PAGES} pages were indexed")
        for number, page in enumerate(reader.pages[:MAX_PAGES], 1):
            add(page.extract_text() or "", f"Page {number}")
            if not remaining:
                break
        if not any(section["text"].strip() for section in sections):
            raise ValueError("No readable text; this PDF may need OCR")
    elif suffix in {".pptx", ".docx"}:
        with zipfile.ZipFile(path) as archive:
            if suffix == ".docx":
                add(xml_text(archive, "word/document.xml"))
            else:
                # Follow presentation order, which need not match slide filenames.
                pres_root = _parse_xml_part(archive, "ppt/presentation.xml")
                rels_root = _parse_xml_part(archive, "ppt/_rels/presentation.xml.rels")
                targets = {
                    r.attrib["Id"]: r.attrib["Target"]
                    for r in rels_root
                    if "Id" in r.attrib and "Target" in r.attrib
                }
                ids = [n for n in pres_root.iter() if n.tag.endswith("}sldId")]
                names = set(archive.namelist())
                if len(ids) > MAX_PAGES:
                    warnings.append(f"Only the first {MAX_PAGES} slides were indexed")
                for number, item in enumerate(ids[:MAX_PAGES], 1):
                    key = next((v for k, v in item.attrib.items() if k.endswith("}id")), None)
                    if not key or key not in targets:
                        continue
                    target = targets[key]
                    name = posixpath.normpath(
                        target.lstrip("/")
                        if target.startswith("/")
                        else posixpath.join("ppt", target)
                    )
                    content = xml_text(archive, name)
                    slide_dir = posixpath.dirname(name)
                    slide_base = posixpath.basename(name)
                    rel = posixpath.join(slide_dir, "_rels", slide_base + ".rels")
                    if rel in names:
                        for relation in _parse_xml_part(archive, rel):
                            if relation.attrib.get("Type", "").endswith("/notesSlide"):
                                note_target = relation.attrib.get("Target", "")
                                if not note_target:
                                    continue
                                note = posixpath.normpath(
                                    note_target.lstrip("/")
                                    if note_target.startswith("/")
                                    else posixpath.join(slide_dir, note_target)
                                )
                                if note in names:
                                    content += "\nSpeaker notes:\n" + xml_text(archive, note)
                    add(content, f"Slide {number}")
                    if not remaining:
                        break
    else:
        raw = path.read_bytes()
        if raw[:2] in {b"\xff\xfe", b"\xfe\xff"} and raw[:4] not in {
            b"\xff\xfe\x00\x00",
            b"\x00\x00\xfe\xff",
        }:
            text = raw.decode("utf-16", errors="replace")
            if "\x00" in text:
                raise ValueError("Binary file")
            if "\ufffd" in text:
                warnings.append("Some characters could not be decoded; inspect the original")
        else:
            if b"\x00" in raw:
                raise ValueError("Binary file")
            text = raw.decode("utf-8", errors="replace")
        if suffix == ".ipynb":
            data = json.loads(text)
            if not isinstance(data, dict):
                raise ValueError("Invalid notebook JSON")
            # Notebook outputs often contain large encoded images or repeated arrays.
            extracted_cells: list[str] = []
            for i, cell in enumerate(data.get("cells", [])):
                if not isinstance(cell, dict):
                    continue
                src = cell.get("source", [])
                cell_text = (
                    src
                    if isinstance(src, str)
                    else "".join(str(part) for part in src)
                    if isinstance(src, list)
                    else ""
                )
                cell_type = cell.get("cell_type", "text")
                extracted_cells.append(f"Cell {i + 1} ({cell_type})\n{cell_text}")
            text = "\n\n".join(extracted_cells)
            if len(text.encode("utf-8")) > MAX_EXTRACTED_NOTEBOOK_BYTES:
                raise ValueError("File exceeds the indexing size limit")
        add(text)
    if not sections:
        sections = [{"location": "Document", "text": ""}]
    title = document_title(path, sections)
    kind = (
        "papers"
        if suffix == ".pdf"
        else "slides"
        if suffix == ".pptx"
        else "code"
        if suffix in CODE_SUFFIXES
        else "documents"
    )
    return {"title": title, "kind": kind, "sections": sections, "warning": "; ".join(warnings)}


def _apply_resource_limits(*, cpu_seconds: int = 25) -> None:
    try:
        import resource
    except ImportError:  # pragma: no cover - Windows
        return
    if hasattr(resource, "RLIMIT_AS"):
        with suppress(OSError, ValueError):
            resource.setrlimit(resource.RLIMIT_AS, (1536 * 1024**2, 1536 * 1024**2))
    if hasattr(resource, "RLIMIT_CPU"):
        with suppress(OSError, ValueError):
            resource.setrlimit(resource.RLIMIT_CPU, (cpu_seconds, cpu_seconds))


def _run_worker_loop(*, per_doc_timeout: int = 25, worker_cpu_budget: int = 600) -> int:
    """Serve newline-delimited JSON extraction requests inside one isolated subprocess."""
    import signal

    _apply_resource_limits(cpu_seconds=worker_cpu_budget)
    proto_out = sys.stdout
    sys.stdout = sys.stderr

    has_alarm = hasattr(signal, "SIGALRM") and hasattr(signal, "alarm")

    def _on_alarm(_signum: int, _frame: Any) -> None:
        raise TimeoutError("Document parser exceeded its per-document time limit")

    if has_alarm:
        signal.signal(signal.SIGALRM, _on_alarm)

    for raw_line in sys.stdin:
        line = raw_line.strip()
        if not line:
            continue
        req_id: Any = None
        try:
            request = json.loads(line)
            if not isinstance(request, dict):
                raise ValueError("Worker request must be a JSON object")
            if request.get("cmd") == "shutdown":
                return 0
            req_id = request.get("id")
            target = request.get("path")
            if not isinstance(target, str) or not target:
                raise ValueError("Worker request missing path")
            if has_alarm:
                signal.alarm(max(1, int(per_doc_timeout)))
            try:
                result = extract(target)
            finally:
                if has_alarm:
                    signal.alarm(0)
            payload: dict[str, Any] = {"id": req_id, "ok": True, "result": result}
        except Exception as error:
            payload = {
                "id": req_id,
                "ok": False,
                "error": str(error) or type(error).__name__,
            }
        proto_out.write(json.dumps(payload, ensure_ascii=True) + "\n")
        proto_out.flush()
    return 0


if __name__ == "__main__":
    # Expensive parsers run outside the HTTP server and have memory/time budgets.
    if len(sys.argv) >= 2 and sys.argv[1] == "--worker":
        sys.exit(_run_worker_loop())
    _apply_resource_limits()
    try:
        print(json.dumps(extract(sys.argv[1])))
    except Exception as error:
        print(json.dumps({"error": str(error) or type(error).__name__}))
        sys.exit(1)
