"""Referee comment parsing, revision ledger persistence, and response-letter scaffolding."""

from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any

from .paths import (
    _atomic_write_json,
    _atomic_write_text,
    _sha256_bytes,
    _state_root,
    resolve_writing_path,
)
from .types import LEDGER_FILENAME

_LATEX_ESCAPES = {
    "\\": r"\textbackslash{}",
    "&": r"\&",
    "%": r"\%",
    "$": r"\$",
    "#": r"\#",
    "_": r"\_",
    "{": r"\{",
    "}": r"\}",
    "~": r"\textasciitilde{}",
    "^": r"\textasciicircum{}",
}


def _latex_escape(text: str) -> str:
    return "".join(_LATEX_ESCAPES.get(ch, ch) for ch in text)


_REVIEWER_HEADER_RE = re.compile(
    r"^\s*(?:#+\s*)?(?:(Reviewer|Referee)\s*#?\s*(\d+|[A-Z])|(Editor|Associate\s+Editor))\b[:\-\s]*$",
    re.IGNORECASE,
)
_COMMENT_START_RE = re.compile(
    r"^\s*(?:(?:Major|Minor)?\s*Comment\s*#?\s*(\d+[a-z]?)|"
    r"Q(\d+[a-z]?)|#(\d+[a-z]?)|\((\d+[a-z]?)\)|(\d+[a-z]?)[.)])\s*[:\-]?\s+(.*)$",
    re.IGNORECASE,
)


def parse_review_comments(text: str, *, source_name: str = "pasted") -> list[dict[str, Any]]:
    """Parse pasted or extracted referee text into verbatim structured comment items."""
    raw_text = (text or "").replace("\r\n", "\n").strip()
    if not raw_text:
        return []
    reviewer = "Reviewer 1"
    reviewer_code = "R1"
    items: list[dict[str, Any]] = []
    cur_num: str | None = None
    cur_lines: list[str] = []

    def flush() -> None:
        nonlocal cur_num, cur_lines
        quote = "\n".join(cur_lines).strip()
        if not quote:
            cur_num, cur_lines = None, []
            return
        num = cur_num or str(len(items) + 1)
        first_line = next((ln.strip() for ln in quote.splitlines() if ln.strip()), quote)
        cid = f"{reviewer_code}-{num}"
        existing_ids = {item["id"] for item in items}
        suffix = 2
        while cid in existing_ids:
            cid = f"{reviewer_code}-{num}-{suffix}"
            suffix += 1
        items.append(
            {
                "id": cid,
                "reviewer": reviewer,
                "number": str(num),
                "title": (first_line[:77] + "...") if len(first_line) > 80 else first_line,
                "quote": quote,
                "category": "B",
                "status": "open",
                "linked_runs": [],
                "notes": "",
                "source": source_name,
            }
        )
        cur_num, cur_lines = None, []
    for line in raw_text.splitlines():
        m_rev = _REVIEWER_HEADER_RE.match(line)
        if m_rev:
            flush()
            if m_rev.group(3):
                reviewer = m_rev.group(3).strip().title()
                reviewer_code = "ED"
            else:
                num_str = m_rev.group(2).strip().upper()
                reviewer = f"Reviewer {num_str}"
                reviewer_code = f"R{num_str}"
            continue
        m_com = _COMMENT_START_RE.match(line)
        if m_com:
            flush()
            cur_num = next(g for g in m_com.groups()[:5] if g is not None)
            cur_lines = [line.strip()]
            continue
        if not line.strip():
            if cur_lines:
                cur_lines.append("")
            continue
        if cur_num is None and not cur_lines:
            cur_lines = [line.strip()]
        else:
            cur_lines.append(line.rstrip())
    flush()
    if (
        len(items) == 1
        and "\n\n" in items[0]["quote"]
        and not _COMMENT_START_RE.match(items[0]["quote"])
    ):
        paragraphs = [p.strip() for p in re.split(r"\n\s*\n", items[0]["quote"]) if p.strip()]
        if len(paragraphs) > 1:
            base_reviewer = items[0]["reviewer"]
            base_code = items[0]["id"].rsplit("-", 1)[0]
            items = []
            for idx, para in enumerate(paragraphs, 1):
                first = para.splitlines()[0].strip()
                items.append(
                    {
                        "id": f"{base_code}-{idx}",
                        "reviewer": base_reviewer,
                        "number": str(idx),
                        "title": (first[:77] + "...") if len(first) > 80 else first,
                        "quote": para,
                        "category": "B",
                        "status": "open",
                        "linked_runs": [],
                        "notes": "",
                        "source": source_name,
                    }
                )
    return items


def extract_review_file_comments(files_root: str | Path, rel_path: str) -> list[dict[str, Any]]:
    """Extract text from an uploaded PDF/DOCX/TXT/MD file and parse review comments."""
    from ..knowledge_extract import extract as extract_document

    resolved, clean_rel = resolve_writing_path(files_root, rel_path, must_exist=True)
    extracted = extract_document(str(resolved))
    sections = extracted.get("sections") or []
    combined = "\n\n".join(str(sec.get("text") or "") for sec in sections if sec.get("text"))
    return parse_review_comments(combined, source_name=clean_rel)


def load_ledger(
    files_root: str | Path, *, state_root: str | Path | None = None
) -> dict[str, Any]:
    """Load ``revision_ledger.json`` from ``files_root`` (or ``state_root`` for linked roots)."""
    if state_root is not None:
        resolved = _state_root(files_root, state_root) / LEDGER_FILENAME
    else:
        resolved, _ = resolve_writing_path(files_root, LEDGER_FILENAME, must_exist=False)
    if not resolved.is_file():
        return {
            "schema_version": "0.1.0",
            "exists": False,
            "manuscript": "",
            "baseline_snapshot": None,
            "updated_at": None,
            "comments": [],
        }
    data = json.loads(resolved.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("Invalid revision_ledger.json format")
    return {
        "schema_version": str(data.get("schema_version") or "0.1.0"),
        "exists": True,
        "manuscript": str(data.get("manuscript") or ""),
        "baseline_snapshot": data.get("baseline_snapshot"),
        "updated_at": data.get("updated_at"),
        "comments": list(data.get("comments") or []),
    }


def save_ledger(
    files_root: str | Path,
    ledger: dict[str, Any],
    *,
    state_root: str | Path | None = None,
) -> dict[str, Any]:
    """Validate and atomically save ``revision_ledger.json``."""
    if not isinstance(ledger, dict):
        raise ValueError("Ledger payload must be a JSON object")
    comments = ledger.get("comments", [])
    if not isinstance(comments, list):
        raise ValueError("Ledger comments must be a list")
    if state_root is not None:
        resolved = _state_root(files_root, state_root) / LEDGER_FILENAME
    else:
        resolved, _ = resolve_writing_path(files_root, LEDGER_FILENAME, must_exist=False)
    payload = {
        "schema_version": "0.1.0",
        "manuscript": str(ledger.get("manuscript") or ""),
        "baseline_snapshot": ledger.get("baseline_snapshot"),
        "updated_at": time.time(),
        "comments": comments,
    }
    _atomic_write_json(resolved, payload)
    return payload | {"exists": True}


def scaffold_response_letter(
    files_root: str | Path,
    ledger: dict[str, Any] | None = None,
    *,
    filename: str = "response_letter.tex",
    overwrite: bool = False,
) -> dict[str, Any]:
    """Generate a ready-to-compile ``response_letter.tex`` from ``revision_ledger.json``."""
    active_ledger = ledger if ledger is not None else load_ledger(files_root)
    comments = list(active_ledger.get("comments") or [])
    target_name = (filename or "response_letter.tex").strip()
    if not target_name.endswith(".tex"):
        target_name += ".tex"
    resolved, clean_rel = resolve_writing_path(files_root, target_name, must_exist=False)
    if resolved.exists() and not overwrite:
        content = resolved.read_text(encoding="utf-8", errors="replace")
        return {
            "path": clean_rel,
            "created": False,
            "comment_count": len(comments),
            "sha256": _sha256_bytes(content.encode("utf-8")),
            "content": content,
        }
    lines = [
        r"\documentclass[11pt]{article}",
        r"\usepackage[margin=1in]{geometry}",
        r"\usepackage{amsmath,amssymb,xcolor,booktabs,hyperref}",
        r"\setlength{\parindent}{0pt}",
        r"\setlength{\parskip}{0.65em}",
        r"\definecolor{refquote}{RGB}{75,85,99}",
        r"\definecolor{respaccent}{RGB}{67,56,202}",
        "",
        r"\begin{document}",
        r"{\Large\bfseries Response to Reviewers}\par",
        r"\vspace{0.4em}",
        r"Dear Editor and Reviewers,\par",
        r"We thank the reviewers for their careful reading and constructive suggestions. "
        r"Below we respond point by point to every comment.",
        "",
    ]
    if not comments:
        lines.extend(
            [
                r"\section*{Reviewer 1}",
                r"% BEGIN_COMMENT R1-1",
                r"\textbf{Comment 1:} {\color{refquote}\itshape Paste reviewer comment here.}",
                "",
                r"\textbf{\color{respaccent}Response:} "
                r"Write your response and revision summary here.",
                r"% END_COMMENT R1-1",
                "",
            ]
        )
    else:
        grouped: dict[str, list[dict[str, Any]]] = {}
        for item in comments:
            rev = str(item.get("reviewer") or "Reviewer 1")
            grouped.setdefault(rev, []).append(item)
        for rev, rev_items in grouped.items():
            lines.append(f"\\section*{{{_latex_escape(rev)}}}")
            for item in rev_items:
                raw_cid = str(item.get("id") or "R1-1")
                safe_marker_cid = re.sub(r"[\r\n\x00-\x1f]+", " ", raw_cid).strip() or "R1-1"
                quote = _latex_escape(str(item.get("quote") or ""))
                notes = _latex_escape(str(item.get("notes") or ""))
                response_body = notes or "TODO: Summarize the new evidence and manuscript changes."
                lines.extend(
                    [
                        f"% BEGIN_COMMENT {safe_marker_cid}",
                        f"\\textbf{{Comment {_latex_escape(safe_marker_cid)}:}} "
                        f"{{\\color{{refquote}}\\itshape {quote}}}",
                        "",
                        f"\\textbf{{\\color{{respaccent}}Response:}} {response_body}",
                        f"% END_COMMENT {safe_marker_cid}",
                        "",
                    ]
                )
    lines.append(r"\end{document}")
    content = "\n".join(lines) + "\n"
    _atomic_write_text(resolved, content)
    return {
        "path": clean_rel,
        "created": True,
        "comment_count": len(comments),
        "sha256": _sha256_bytes(content.encode("utf-8")),
        "content": content,
    }
