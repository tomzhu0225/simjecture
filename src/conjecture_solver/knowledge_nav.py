"""Zero-LLM structured document outlining, in-document search, and path glob matching."""

from __future__ import annotations

import fnmatch
import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

MAX_OUTLINE_ENTRIES = 200
MAX_PATTERN_CHARS = 300
MAX_SNIPPET_CHARS = 300

_MD_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")
_FENCE_RE = re.compile(r"^\s*(?:```|~~~)")
_RST_UNDERLINE_RE = re.compile(r"^([=\-~^*#+`\"'])\1{2,}\s*$")
_TEX_SECTION_RE = re.compile(
    r"\\(part|chapter|section|subsection|subsubsection|paragraph)\*?(?:\[[^\]]*\])?\{([^}]+)\}"
)
_TEX_ENV_RE = re.compile(
    r"\\begin\{(theorem|lemma|proposition|definition|corollary|table|figure)\*?\}"
)
_PY_DEF_RE = re.compile(r"^(\s*)(?:(async\s+def|def|class)\s+([A-Za-z_][A-Za-z0-9_]*))")
_CELL_HEADER_RE = re.compile(r"^Cell\s+(\d+)\s+\((\w+)\)\s*$")
_CPP_TYPE_RE = re.compile(
    r"^\s*(?:template\s*<[^>]*>\s*)?(namespace|class|struct|enum(?:\s+class)?)\s+"
    r"([A-Za-z_][A-Za-z0-9_:]*)"
)
_CPP_FUNC_RE = re.compile(
    r"^(?:(?:__global__|__device__|__host__|static|inline|virtual|extern|constexpr)\s+)*"
    r"[A-Za-z_][A-Za-z0-9_:<>*&\s]{0,60}?\b([A-Za-z_][A-Za-z0-9_:~]*)\s*\([^;{}]*\)\s*"
    r"(?:const\s*)?(?:noexcept\s*)?(?:override\s*)?\{"
)
_CPP_CONTROL = frozenset({"if", "for", "while", "switch", "catch", "else", "do", "return"})
_RUST_RE = re.compile(
    r"^\s*(?:pub(?:\([^)]*\))?\s+)?(?:async\s+)?"
    r"(mod|trait|struct|enum|impl|fn)\s+([A-Za-z_][A-Za-z0-9_<>:]*)"
)
_JSTS_RE = re.compile(
    r"^\s*(?:export\s+)?(?:default\s+)?(?:async\s+)?"
    r"(class|interface|type|function)\s+([A-Za-z_$][A-Za-z0-9_$]*)"
)
_LEAN_RE = re.compile(
    r"^\s*(?:private\s+|protected\s+)?(namespace|section|structure|inductive|class|"
    r"theorem|lemma|def)\s+([A-Za-z_][A-Za-z0-9_.']*)"
)
_FORTRAN_JULIA_RE = re.compile(
    r"^\s*(program|module|subroutine|function|struct|mutable\s+struct)\s+"
    r"([A-Za-z_][A-Za-z0-9_!]*)",
    re.I,
)
_PDF_HEADING_RE = re.compile(
    r"^(?:(\d+(?:\.\d+){0,2})[.)]?\s+([A-Z][^\n]{2,90})|"
    r"(Abstract|Introduction|Background|Methods|Methodology|Results|Discussion|"
    r"Conclusion|Conclusions|Acknowledgments|References|Appendix(?:\s+[A-Z0-9]+)?))\s*$"
)
_PAGE_LOC_RE = re.compile(r"^(Page|Slide)\s+(\d+)\b")
_LINES_LOC_RE = re.compile(r"Lines?\s+(\d+)")
_BRACE_QUANT_RE = re.compile(r"\{(\d+)(?:,(\d*))?\}")
_REGEX_META_RE = re.compile(r"[\\^$.*+?{}\[\]|()]")

_TEX_LEVELS = {
    "part": 1,
    "chapter": 1,
    "section": 1,
    "subsection": 2,
    "subsubsection": 3,
    "paragraph": 4,
}


def match_path_glob(path: str, pattern: str) -> bool:
    """Match a document path against a glob pattern, supporting ** and POSIX separators."""
    norm_path = path.replace("\\", "/").lstrip("/")
    norm_pat = pattern.strip().replace("\\", "/").lstrip("/")
    if not norm_pat:
        return True
    if fnmatch.fnmatchcase(norm_path, norm_pat):
        return True
    if "/" not in norm_pat and fnmatch.fnmatchcase(norm_path.rsplit("/", 1)[-1], norm_pat):
        return True
    if norm_pat.startswith("**/"):
        tail = norm_pat[3:]
        if fnmatch.fnmatchcase(norm_path, tail):
            return True
    if "/**/" in norm_pat:
        collapsed = norm_pat.replace("/**/", "/")
        if fnmatch.fnmatchcase(norm_path, collapsed):
            return True
    return False


def _section_start_line(location: str) -> int:
    match = _LINES_LOC_RE.search(location)
    return int(match.group(1)) if match else 1


def _first_nonempty_line(text: str) -> str:
    for line in text.splitlines():
        stripped = line.strip()
        if stripped:
            return stripped[:120]
    return ""


def build_document_outline(
    path: str,
    kind: str,
    sections: Sequence[Mapping[str, Any]],
    *,
    max_entries: int = MAX_OUTLINE_ENTRIES,
) -> tuple[list[dict[str, Any]], bool]:
    """Extract a structured zero-LLM table of contents mapped to chunk ordinals."""
    suffix = Path(path).suffix.lower()
    entries: list[dict[str, Any]] = []
    truncated = False
    seen_pages: set[tuple[str, int]] = set()
    in_fence = False
    in_md_cell = suffix in {".md", ".markdown"} or kind in {"studies", "conversations"}

    def emit(
        *,
        chunk: int,
        location: str,
        level: int,
        entry_kind: str,
        title: str,
        line: int | None,
    ) -> bool:
        nonlocal truncated
        if len(entries) >= max_entries:
            truncated = True
            return False
        entries.append(
            {
                "chunk": chunk,
                "location": location,
                "level": level,
                "kind": entry_kind,
                "title": title.strip()[:160],
                "line": line,
            }
        )
        return True

    for chunk_idx, section in enumerate(sections):
        location = str(section.get("location", ""))
        text = str(section.get("text", ""))
        base_line = _section_start_line(location)
        lines = text.splitlines()

        page_match = _PAGE_LOC_RE.match(location)
        if page_match:
            page_kind = page_match.group(1)
            page_num = int(page_match.group(2))
            if (page_kind, page_num) not in seen_pages:
                seen_pages.add((page_kind, page_num))
                preview = _first_nonempty_line(text)
                label = f"{page_kind} {page_num}" + (f": {preview}" if preview else "")
                if not emit(
                    chunk=chunk_idx,
                    location=location,
                    level=1,
                    entry_kind=page_kind.lower(),
                    title=label,
                    line=base_line,
                ):
                    break

        for offset, line in enumerate(lines):
            line_no = base_line + offset
            stripped = line.strip()
            if not stripped:
                continue
            if suffix == ".ipynb":
                cell_m = _CELL_HEADER_RE.match(stripped)
                if cell_m:
                    cell_type = cell_m.group(2).lower()
                    in_md_cell = cell_type == "markdown"
                    in_fence = False
                    if not emit(
                        chunk=chunk_idx,
                        location=location,
                        level=1,
                        entry_kind=f"cell_{cell_type}",
                        title=stripped,
                        line=line_no,
                    ):
                        return entries, truncated
                    continue
            if in_md_cell or suffix in {".md", ".markdown"}:
                if _FENCE_RE.match(line):
                    in_fence = not in_fence
                    continue
                if not in_fence:
                    md_m = _MD_HEADING_RE.match(line)
                    if md_m and not emit(
                        chunk=chunk_idx,
                        location=location,
                        level=len(md_m.group(1)),
                        entry_kind="heading",
                        title=md_m.group(2),
                        line=line_no,
                    ):
                        return entries, truncated
            if suffix == ".rst" and offset > 0 and _RST_UNDERLINE_RE.match(stripped):
                prev = lines[offset - 1].strip()
                if prev and not _RST_UNDERLINE_RE.match(prev):
                    lvl = 1 if stripped[0] == "=" else 2 if stripped[0] == "-" else 3
                    if not emit(
                        chunk=chunk_idx,
                        location=location,
                        level=lvl,
                        entry_kind="heading",
                        title=prev,
                        line=line_no - 1,
                    ):
                        return entries, truncated
            if suffix == ".tex":
                tex_m = _TEX_SECTION_RE.search(line)
                if tex_m and not emit(
                    chunk=chunk_idx,
                    location=location,
                    level=_TEX_LEVELS.get(tex_m.group(1), 2),
                    entry_kind=tex_m.group(1),
                    title=tex_m.group(2),
                    line=line_no,
                ):
                    return entries, truncated
                env_m = _TEX_ENV_RE.search(line)
                if env_m and not emit(
                    chunk=chunk_idx,
                    location=location,
                    level=3,
                    entry_kind=env_m.group(1),
                    title=env_m.group(1).capitalize(),
                    line=line_no,
                ):
                    return entries, truncated
            elif suffix == ".py" or (suffix == ".ipynb" and not in_md_cell):
                py_m = _PY_DEF_RE.match(line)
                if py_m:
                    indent = len(py_m.group(1).expandtabs(4))
                    decl = py_m.group(2)
                    name = py_m.group(3)
                    lvl = 1 if indent == 0 else 2
                    if not emit(
                        chunk=chunk_idx,
                        location=location,
                        level=lvl,
                        entry_kind="class" if decl == "class" else "function",
                        title=f"{decl} {name}",
                        line=line_no,
                    ):
                        return entries, truncated
            elif suffix in {
                ".c",
                ".cc",
                ".cpp",
                ".cxx",
                ".h",
                ".hh",
                ".hpp",
                ".hxx",
                ".cu",
                ".cuh",
            }:
                t_m = _CPP_TYPE_RE.match(line)
                if t_m:
                    if not emit(
                        chunk=chunk_idx,
                        location=location,
                        level=1,
                        entry_kind=t_m.group(1).split()[0],
                        title=f"{t_m.group(1)} {t_m.group(2)}",
                        line=line_no,
                    ):
                        return entries, truncated
                else:
                    f_m = _CPP_FUNC_RE.match(line)
                    if (
                        f_m
                        and f_m.group(1) not in _CPP_CONTROL
                        and not emit(
                            chunk=chunk_idx,
                            location=location,
                            level=2,
                            entry_kind="function",
                            title=f_m.group(1),
                            line=line_no,
                        )
                    ):
                        return entries, truncated
            elif suffix == ".rs":
                rs_m = _RUST_RE.match(line)
                if rs_m and not emit(
                    chunk=chunk_idx,
                    location=location,
                    level=1 if rs_m.group(1) in {"mod", "trait", "struct", "enum", "impl"} else 2,
                    entry_kind=rs_m.group(1),
                    title=f"{rs_m.group(1)} {rs_m.group(2)}",
                    line=line_no,
                ):
                    return entries, truncated
            elif suffix in {".js", ".ts"}:
                js_m = _JSTS_RE.match(line)
                if js_m and not emit(
                    chunk=chunk_idx,
                    location=location,
                    level=1 if js_m.group(1) in {"class", "interface", "type"} else 2,
                    entry_kind=js_m.group(1),
                    title=f"{js_m.group(1)} {js_m.group(2)}",
                    line=line_no,
                ):
                    return entries, truncated
            elif suffix == ".lean":
                ln_m = _LEAN_RE.match(line)
                if ln_m and not emit(
                    chunk=chunk_idx,
                    location=location,
                    level=(
                        1 if ln_m.group(1) in {"namespace", "section", "structure", "class"} else 2
                    ),
                    entry_kind=ln_m.group(1),
                    title=f"{ln_m.group(1)} {ln_m.group(2)}",
                    line=line_no,
                ):
                    return entries, truncated
            elif suffix in {".f", ".f90", ".jl"}:
                fj_m = _FORTRAN_JULIA_RE.match(line)
                if fj_m and not emit(
                    chunk=chunk_idx,
                    location=location,
                    level=1 if fj_m.group(1).lower() in {"program", "module", "struct"} else 2,
                    entry_kind=fj_m.group(1).lower(),
                    title=f"{fj_m.group(1)} {fj_m.group(2)}",
                    line=line_no,
                ):
                    return entries, truncated
            elif suffix == ".pdf":
                pdf_m = _PDF_HEADING_RE.match(stripped)
                if pdf_m:
                    title = (
                        f"{pdf_m.group(1)} {pdf_m.group(2)}"
                        if pdf_m.group(1)
                        else pdf_m.group(3)
                    )
                    if not emit(
                        chunk=chunk_idx,
                        location=location,
                        level=2,
                        entry_kind="heading",
                        title=title,
                        line=line_no,
                    ):
                        return entries, truncated
    if not entries:
        for chunk_idx, section in enumerate(sections):
            location = str(section.get("location", f"Chunk {chunk_idx}"))
            preview = _first_nonempty_line(str(section.get("text", "")))
            label = f"{location}: {preview}" if preview else location
            if not emit(
                chunk=chunk_idx,
                location=location,
                level=1,
                entry_kind="section",
                title=label,
                line=_section_start_line(location),
            ):
                break
    return entries, truncated


def _parse_repeat_quantifier(pattern: str, idx: int) -> tuple[bool, int]:
    """Return (repeats_more_than_once, next_index) if a quantifier starts at *idx*."""
    if idx >= len(pattern):
        return False, idx
    ch = pattern[idx]
    if ch in {"+", "*"}:
        end = idx + 1
        if end < len(pattern) and pattern[end] in {"?", "+"}:
            end += 1
        return True, end
    if ch == "{":
        match = _BRACE_QUANT_RE.match(pattern, idx)
        if match:
            low = int(match.group(1))
            high_raw = match.group(2)
            repeats = (
                high_raw == ""
                or (high_raw is not None and int(high_raw) > 1)
                or (high_raw is None and low > 1)
            )
            end = match.end()
            if end < len(pattern) and pattern[end] in {"?", "+"}:
                end += 1
            return repeats, end
    return False, idx


def _has_unsafe_quantifier(pattern: str) -> bool:
    """Detect nested quantifiers or repeated alternations prone to catastrophic backtracking."""
    stack: list[dict[str, bool]] = []
    in_class = False
    i = 0
    n = len(pattern)
    while i < n:
        ch = pattern[i]
        if ch == "\\":
            i += 2
            continue
        if in_class:
            if ch == "]":
                in_class = False
            i += 1
            continue
        if ch == "[":
            in_class = True
            i += 1
            if i < n and pattern[i] == "^":
                i += 1
            if i < n and pattern[i] == "]":
                i += 1
            continue
        if ch == "(":
            stack.append({"has_quant": False, "has_alt": False})
            i += 1
            continue
        if ch == ")":
            i += 1
            if not stack:
                continue
            frame = stack.pop()
            repeats, next_i = _parse_repeat_quantifier(pattern, i)
            if repeats and (frame["has_quant"] or frame["has_alt"]):
                return True
            if stack and (frame["has_quant"] or frame["has_alt"] or repeats):
                stack[-1]["has_quant"] = True
            i = next_i
            continue
        if ch == "|":
            if stack:
                stack[-1]["has_alt"] = True
            i += 1
            continue
        repeats, next_i = _parse_repeat_quantifier(pattern, i)
        if next_i > i:
            if repeats and stack:
                stack[-1]["has_quant"] = True
            i = next_i
            continue
        i += 1
    return False


def _compile_search_pattern(
    pattern: str, *, regex: bool | None, case_sensitive: bool
) -> tuple[re.Pattern[str], str]:
    if not isinstance(pattern, str) or not pattern:
        raise ValueError("Search pattern must be a non-empty string")
    if len(pattern) > MAX_PATTERN_CHARS:
        raise ValueError(f"Search pattern must be at most {MAX_PATTERN_CHARS} characters")
    flags = 0 if case_sensitive else re.IGNORECASE
    if regex is False:
        return re.compile(re.escape(pattern), flags), "substring"
    if _has_unsafe_quantifier(pattern):
        if regex is True:
            raise ValueError("Nested quantifier regex patterns are not permitted")
        return re.compile(re.escape(pattern), flags), "substring"
    try:
        return re.compile(pattern, flags), "regex"
    except re.error as error:
        if regex is True:
            raise ValueError(f"Invalid regular expression: {error}") from None
        return re.compile(re.escape(pattern), flags), "substring"


def _scan_sections(
    sections: Sequence[Mapping[str, Any]],
    compiled: re.Pattern[str],
    max_matches: int,
) -> tuple[list[dict[str, Any]], int, bool]:
    matches: list[dict[str, Any]] = []
    total = 0
    truncated = False
    for chunk_idx, section in enumerate(sections):
        location = str(section.get("location", ""))
        text = str(section.get("text", ""))
        base_line = _section_start_line(location)
        for offset, line in enumerate(text.splitlines()):
            found = compiled.search(line)
            if not found:
                continue
            total += 1
            if len(matches) >= max_matches:
                truncated = True
                continue
            start = max(0, found.start() - 80)
            snippet = line[start : start + MAX_SNIPPET_CHARS]
            if start > 0:
                snippet = "…" + snippet
            if start + MAX_SNIPPET_CHARS < len(line):
                snippet = snippet + "…"
            matches.append(
                {
                    "chunk": chunk_idx,
                    "location": location,
                    "line": base_line + offset,
                    "match": found.group(0)[:120],
                    "snippet": snippet,
                }
            )
    return matches, total, truncated


def find_in_sections(
    sections: Sequence[Mapping[str, Any]],
    pattern: str,
    *,
    limit: int = 20,
    regex: bool | None = None,
    case_sensitive: bool = False,
) -> tuple[list[dict[str, Any]], int, bool, str]:
    """Find matching lines across document sections using regex or literal substring."""
    max_matches = max(1, min(100, int(limit)))
    compiled, mode = _compile_search_pattern(
        pattern, regex=regex, case_sensitive=case_sensitive
    )
    matches, total, truncated = _scan_sections(sections, compiled, max_matches)
    if not matches and regex is None and mode == "regex" and _REGEX_META_RE.search(pattern):
        flags = 0 if case_sensitive else re.IGNORECASE
        lit_compiled = re.compile(re.escape(pattern), flags)
        lit_matches, lit_total, lit_truncated = _scan_sections(sections, lit_compiled, max_matches)
        if lit_matches:
            return lit_matches, lit_total, lit_truncated, "substring"
    return matches, total, truncated, mode
