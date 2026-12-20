"""Audit owned HTML/JS/TS copy without dependencies or touching runtime content.

This is a conservative source-literal check, not a translation percentage. It
cannot infer whether arbitrary API data or a variable is UI copy. Browser tests
cover those render paths. Use --json for all three classified inventories.
"""

from __future__ import annotations

import argparse
import bisect
import json
import re
from collections import Counter
from html.parser import HTMLParser
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
_DEFAULT_STATIC = ROOT / "src/conjecture_solver/web/static"
STATIC = _DEFAULT_STATIC
_DEFAULT_FRONTEND_SRC = ROOT / "frontend/src"
FRONTEND_SRC = _DEFAULT_FRONTEND_SRC
GENERATED_BANNER_RE = re.compile(r"^\s*/\*\s*@generated\b")
SKIP_I18N_FILES = {"i18n.js", "i18n-messages.js", "i18n.ts", "i18n-messages.ts"}
MARKDOWN_FILES = {"markdown.js", "markdown.ts"}
WORKSPACE_TOOL_FILES = {
    "workspace.js",
    "tools-guides.ts",
    "tools-core.ts",
    "tools-catalog.ts",
}
WORKSPACE_MACHINE_FILES = {"workspace.js", "machines.ts"}
# These are names/units/identifiers, not English UI sentences. Keep this list
# narrow: a new human-facing sentence must not be hidden by an exclusion.
FIXED = {
    "English",
    "Simjecture",
    "SIMJECTURE",
    "GitHub",
    "GitHub ↗",
    "Linux",
    "SSH",
    "CPU",
    "GPU",
    "GPUs",
    "API",
    "JSON",
    "MCP",
    "DSH",
    "CAD",
    "Codex",
    "Codex GLM",
    "Codex / GLM",
    "Grok",
    "Grok CLI",
    "AGY",
    "Antigravity",
    "DeepSeek",
    "DeepSeek Flash",
    "DeepSeek V4 Pro",
    "OpenRouter",
    "GPT-OSS 120B",
    "WarpX · CPU",
    "WarpX · CUDA",
    "FLASH",
    "Conjecture 1",
    "Elmer",
    "FreeCAD",
    "Gmsh",
    "MuJoCo MBD",
    "CAD-FEM",
    "ITER pack",
    "SOLPS-ITER",
    "JOREK",
    "DINA-PS",
    "atoMEC",
    "Singularity-EOS",
    "M-ANEOS",
    "Frankfurt FEOS",
    "Optab",
    "FAC",
    "Optics PRT",
    "Mitsuba Polarized",
    "Quantum ESPRESSO",
    "CST Studio",
    "SOLIDWORKS",
    "Zemax OpticStudio",
    "Lean",
    "LN",  # Lean tool-card monogram.
    "Math",
    "Ctrl+C",
    "Content-Type",
    "X-Simjecture-Token",
    "X-CSRF-Token",
    "POST",
    "GET",
    "HEAD",
    "PUT",
    "PATCH",
    "DELETE",
    "OPTIONS",
    "AbortError",
    "use strict",
    "DOMContentLoaded",
    "Enter",
    "Escape",
    "ArrowRight",
    "ArrowDown",
    "ArrowUp",
    "Tab",
    "ContextMenu",
    "Home",
    "End",
    "replaceState",
    "pushState",
    "zh-CN",
    "ArrowLeft",
    "SUMMARY",
    "LR",
    "UL",
    "TB",
    "viewBox",
    "strokeWidth",
    "clipPath",
    "userSpaceOnUse",
    "currentColor",
    "preserveAspectRatio",
    "KB",
    "MB",
    "GB",
    "B",
    "PY",
    "FE",
    "MS",
    "CF",
    "LB",
    "IT",
    "SP",
    "JK",
    "DN",
    "WX",
    "FL",
    "AT",
    "ES",
    "OP",
    "FA",
    "PR",
    "MP",
    "QE",
    "CS",
    "SW",
    "ZM",
    "RS",
    "C1",
    "noopener noreferrer",
    "noopener,noreferrer",
}
# Raw categories are also option values and filter keys. Their labels are
# localized explicitly with label(category); changing these literals is unsafe.
CATEGORIES = {
    "Workflow assistance",
    "CAD & simulation",
    "Analysis & data",
    "Fluid dynamics",
    "Plasma & MHD",
    "Materials & radiation",
    "Connected tools",
}


# Tokenize comments and JS literals before looking for prose. Templates are
# included in full, so the report also catches English surrounding ${values}.
def literals(source: str):
    """Read literals, ignoring comments/regex and balancing template expressions.

    This deliberately does not evaluate JS or parse research/HTML strings as
    executable code. Offsets remain offsets into the original source.
    """
    embedded = []

    def quoted(pos):
        quote = source[pos]
        pos += 1
        while pos < len(source):
            if source[pos] == "\\":
                pos += 2
            elif source[pos] == quote:
                return pos + 1
            else:
                pos += 1
        return len(source)

    def regex_end(pos):
        pos += 1
        bracket = False
        while pos < len(source):
            char = source[pos]
            if char == "\\":
                pos += 2
                continue
            if char == "[":
                bracket = True
            elif char == "]":
                bracket = False
            elif char == "/" and not bracket:
                pos += 1
                while pos < len(source) and source[pos].isalpha():
                    pos += 1
                return pos
            pos += 1
        return pos

    def template(pos):
        start, parts = pos, []
        pos += 1
        while pos < len(source):
            char = source[pos]
            if char == "\\":
                parts.append(source[pos : pos + 2])
                pos += 2
            elif char == "`":
                return pos + 1, "".join(parts)
            elif source.startswith("${", pos):
                depth, pos = 1, pos + 2
                while pos < len(source) and depth:
                    if source[pos] in "\"'":
                        literal_start = pos
                        pos = quoted(pos)
                        embedded.append((literal_start, pos, source[literal_start + 1 : pos - 1]))
                        continue
                    if source[pos] == "`":
                        literal_start = pos
                        pos, value = template(pos)
                        embedded.append((literal_start, pos, value))
                        continue
                    if source[pos] == "{":
                        depth += 1
                    elif source[pos] == "}":
                        depth -= 1
                    pos += 1
                parts.append("{value}")
            else:
                parts.append(char)
                pos += 1
        return pos, source[start + 1 :]

    regex_preceding = {
        "",
        "(",
        "=",
        "=>",
        ",",
        ":",
        ";",
        "{",
        "}",
        "[",
        "!",
        "|",
        "&",
        "?",
        "return",
        "case",
        "throw",
        "typeof",
        "in",
        "of",
    }
    pos, previous = 0, ""
    while pos < len(source):
        if source.startswith("//", pos):
            newline = source.find("\n", pos)
            pos = newline if newline >= 0 else len(source)
        elif source.startswith("/*", pos):
            end = source.find("*/", pos + 2)
            pos = end + 2 if end >= 0 else len(source)
        elif source[pos] in "\"'`":
            start = pos
            if source[pos] == "`":
                pos, value = template(pos)
            else:
                pos = quoted(pos)
                value = source[start + 1 : pos - 1]
            yield start, pos, value
            yield from sorted(embedded)
            embedded.clear()
            previous = "literal"
        elif source[pos] == "/" and previous in regex_preceding:
            pos = regex_end(pos)
            previous = "regex"
        elif source.startswith("=>", pos):
            previous = "=>"
            pos += 2
        elif source[pos].isalpha() or source[pos] in "_$":
            start = pos
            pos += 1
            while pos < len(source) and (source[pos].isalnum() or source[pos] in "_$"):
                pos += 1
            previous = source[start:pos]
        else:
            if not source[pos].isspace():
                previous = source[pos]
            pos += 1


def technical(value: str) -> str | None:
    if value in FIXED:
        return "fixed name, unit, protocol or code identifier"
    if value in {"GPT-", "GPT ", "Gemini ", "MiMo ", "Grok ", "Claude "}:
        return "model name normalization prefix"
    if value in {"RESULTS_INDEX.md", "STUDY_LEDGER.md", "research/RESULTS.md"}:
        return "durable research record filename"
    if re.fullmatch(r"\((?:prefers-[a-z-]+|min-width|max-width):\s*[^)]+\)", value):
        return "CSS media query"
    if re.fullmatch(r"\{value\} (?:KB|MB|GB|min)", value):
        return "numeric telemetry with fixed units"
    if value in {"quiet load-more-runs", "quiet stop-run", "quiet classify-run"}:
        return "DOM event delegation class markers"
    if value in {" effort", " pareto", " · CUDA"}:
        return "CSS suffix or fixed runtime variant"
    if value.startswith("Simjecture · {value}") or value == "GPU {value}":
        return "product/runtime names and hardware IDs"
    if value in {"enables evidence for", "Qualifies instruments for {value}"}:
        return "raw derived-graph relation/statement; displayed labels are localized"
    if value in CATEGORIES:
        return "raw category/filter value; its displayed label is localized"
    if not re.search(r"[A-Za-z]{2}", value):
        return "no English prose"
    if re.fullmatch(r"[a-z0-9_./:@#?=+*\-]+", value):
        return "identifier, enum, route, path or configuration value"
    if value.startswith(("/", "http:", "https:", "ssh ", "archive/*", "**/")):
        return "path, URL, glob or command"
    if re.fullmatch(r"(?:[\d.]+|\$\{[^}]+\}) ?(?:[BKMGT]B|CPU|GPU|s|h|m|min|%)(?:.*)?", value):
        return "numeric telemetry with fixed units"
    if value.startswith(
        ("var(", "hsl(", "url(", "translate(", "(max-width:", ":scope", ".", "[", "#")
    ):
        return "CSS, SVG geometry or DOM selector"
    return None


class HTMLCopy(HTMLParser):
    VOID_TAGS = {"input", "img", "br", "hr", "meta", "link", "source", "wbr"}

    def __init__(self, filename: str, emit, line_offset: int = 0):
        super().__init__(convert_charrefs=True)
        self.filename, self.emit, self.line_offset = filename, emit, line_offset
        self.stack: list[tuple[str, dict[str, str | None]]] = []

    def _emit_attrs(self, attrs: dict[str, str | None]):
        for name in ["placeholder", "title", "aria-label", "aria-valuetext", "label", "alt"]:
            if attrs.get(name):
                self.emit(
                    self.filename,
                    self.line_offset + self.getpos()[0],
                    attrs[name],
                    "localized" if attrs.get("data-i18n-" + name) else None,
                    f"HTML {name}",
                )

    def handle_starttag(self, tag, attrs):
        mapping = dict(attrs)
        self._emit_attrs(mapping)
        if tag not in self.VOID_TAGS:
            self.stack.append((tag, mapping))

    def handle_startendtag(self, tag, attrs):
        self._emit_attrs(dict(attrs))

    def handle_endtag(self, tag):
        for index in range(len(self.stack) - 1, -1, -1):
            if self.stack[index][0] == tag:
                del self.stack[index:]
                break

    def handle_data(self, data):
        if not data.strip() or any(tag in {"script", "style"} for tag, _ in self.stack):
            return
        marker = any(attrs.get("data-i18n") for _, attrs in self.stack)
        raw = any(tag in {"code", "pre"} for tag, _ in self.stack)
        self.emit(
            self.filename,
            self.line_offset + self.getpos()[0],
            re.sub(r"\s+", " ", data).strip(),
            "localized" if marker else "technical" if raw else None,
            "raw code example" if raw else "HTML text",
        )


def technical_ranges(source):
    """Explicitly reviewed non-UI blocks, independent of JavaScript formatting."""
    ranges = []
    active = None
    for marker in re.finditer(
        r"^\s*// i18n-technical-(start|end)(?:: ([^\n]+))?$", source, re.M
    ):
        kind, reason = marker.groups()
        if kind == "start":
            if active is not None or not reason:
                raise ValueError("i18n technical blocks need a reason and cannot nest")
            active = (marker.end(), reason)
        else:
            if active is None:
                raise ValueError("i18n technical block ends without a start")
            ranges.append((active[0], marker.start(), active[1]))
            active = None
    if active is not None:
        raise ValueError("i18n technical block has no end")
    return ranges


def _iter_audit_files():
    seen: set[Path] = set()
    for path in sorted(STATIC.rglob("*")):
        if (
            "vendor" in path.parts
            or "node_modules" in path.parts
            or path.suffix not in {".html", ".js", ".ts"}
            or path.name.endswith(".d.ts")
        ):
            continue
        seen.add(path.resolve())
        yield path, path.name

    scan_frontend = STATIC == _DEFAULT_STATIC or FRONTEND_SRC != _DEFAULT_FRONTEND_SRC
    if not (scan_frontend and FRONTEND_SRC.is_dir()):
        return
    for path in sorted(FRONTEND_SRC.rglob("*.ts")):
        if (
            path.name.endswith(".d.ts")
            or "vendor" in path.parts
            or "node_modules" in path.parts
        ):
            continue
        rel = path.relative_to(FRONTEND_SRC)
        if "public" in rel.parts or path.name == "public-app.ts":
            continue
        resolved = path.resolve()
        if resolved in seen:
            continue
        seen.add(resolved)
        label = str(path.relative_to(ROOT)) if path.is_relative_to(ROOT) else path.name
        yield path, label


def audit():
    records = []
    css_classes = set()
    for path in STATIC.rglob("*.css"):
        if "vendor" in path.parts:
            continue
        css_classes.update(re.findall(r"\.([a-zA-Z_][\w-]*)", path.read_text()))

    def emit(file, line, value, category=None, reason=""):
        if not re.search(r"[A-Za-z]{2}", value):
            return
        exclusion = technical(value)
        tokens = value.replace("{value}", "").split()
        if (
            tokens
            and all(
                token in css_classes
                or token == "quiet"
                or re.fullmatch(r"[a-z][a-z0-9]*(?:-[a-z0-9]+)+", token)
                for token in tokens
            )
            and any(token in css_classes or "-" in token for token in tokens)
        ):
            exclusion = "CSS class names"
        if re.fullmatch(r"[\w./?:=&${}\-*]+", value) and "{value}" in value:
            exclusion = "templated identifier, route, storage key or path"
        if (
            category is None
            and reason.startswith("HTML")
            and exclusion == "identifier, enum, route, path or configuration value"
            and re.fullmatch(r"[a-z][a-z_-]*", value)
        ):
            category, reason = "unresolved", "HTML display copy"
        if (
            file == "app.js"
            or file.endswith(
                ("/monitor/main.ts", "/monitor/research-trace.ts", "/monitor/state.ts")
            )
        ) and value == "Searching for a counterexample.":
            category = "localized"
            reason = "raw loop fallback localized by explicit known() boundary"
        if value.startswith("panels."):
            category = "localized"
            reason = "parameterized sidebar message key"
        records.append(
            dict(
                file=file,
                line=line,
                text=value,
                category=category or ("technical" if exclusion else "unresolved"),
                reason=reason if category else exclusion or reason,
            )
        )

    for path, file_label in _iter_audit_files():
        source = path.read_text(encoding="utf-8")
        if path.name in SKIP_I18N_FILES:
            # Catalog completeness and all referenced keys are tested separately.
            continue
        if path.suffix == ".js" and GENERATED_BANNER_RE.match(source):
            # Generated bundles are audited directly from their TypeScript sources.
            continue
        if path.suffix == ".html":
            HTMLCopy(file_label, emit).feed(source)
            continue
        line_starts = [0] + [m.end() for m in re.finditer("\n", source)]
        excluded_ranges = technical_ranges(source)
        functions = [
            (m.start(), m.group(1))
            for m in re.finditer(
                r"^(?:export\s+(?:default\s+)?)?(?:async\s+)?function\s+(\w+)\s*(?:<[^>{}()]*>)?\s*\(",
                source,
                re.M,
            )
        ]
        for start, end, value in literals(source):
            value = value.replace(r"\n", "\n").replace(r"\"", '"').replace(r"\'", "'")
            before, after = source[max(0, start - 150) : start], source[end : end + 30]
            line = bisect.bisect_right(line_starts, start)
            active = [name for offset, name in functions if offset < start]
            function = active[-1] if active else ""
            if path.name in MARKDOWN_FILES:
                emit(
                    file_label,
                    line,
                    value,
                    "technical",
                    "scientific Markdown formatter; no owned UI copy",
                )
            elif re.fullmatch(
                r"(?:ui|workspace|monitor|panels|status|time|benchmarks|tools|activity)\.[\w.\-]+",
                value,
            ):
                emit(file_label, line, value, "localized", "message key")
            elif any(left <= start < right for left, right, _ in excluded_ranges):
                reason = next(
                    reason for left, right, reason in excluded_ranges if left <= start < right
                )
                emit(file_label, line, value, "technical", reason)
            elif re.search(
                r"(?:^|[;\n}])\s*(?:import|export)\b[^\n;]*\bfrom\s*$", before
            ) or re.search(r"\bimport\s*\(?\s*$", before):
                emit(file_label, line, value, "technical", "module import/export specifier")
            elif path.name in WORKSPACE_TOOL_FILES and source.rfind(
                "const toolSetupGuides =", 0, start
            ) > source.rfind("function ", 0, start):
                emit(
                    file_label,
                    line,
                    value,
                    "technical",
                    "agent setup instructions, not interface copy",
                )
            elif path.name in WORKSPACE_TOOL_FILES and function in {
                "setupGuideText",
                "prepareToolStudy",
            }:
                emit(
                    file_label,
                    line,
                    value,
                    "technical",
                    "agent request/instructions; preserve research input",
                )
            elif re.search(r"\bprompt\s*:\s*$", before) or re.search(r"\.value\s*=\s*$", before):
                emit(file_label, line, value, "technical", "form/request data, not a display label")
            elif (
                path.name in WORKSPACE_MACHINE_FILES
                and value == "This computer"
                and re.search(r'label\s*:\s*\$\("machine-label-input"\)\.value\s*\|\|\s*$', before)
            ):
                emit(file_label, line, value, "technical", "default machine name in request")
            elif path.name in WORKSPACE_TOOL_FILES and re.search(r"stage_detail:\s*$", before):
                emit(file_label, line, value, "technical", "raw installer stage; display localized")
            elif re.match(r"\s*:", after) and re.search(r"(?:\{|,)\s*$", before):
                emit(file_label, line, value, "technical", "object key")
            elif re.search(
                r"(?:querySelector(?:All)?|getElementById|closest|matches|"
                r"addEventListener|removeEventListener|classList\.\w+|"
                r"getAttribute|removeAttribute|setAttribute|localStorage\.\w+|"
                r"createElement(?:NS)?|execCommand)(?:<[^>\n]+>)?\(\s*$",
                before,
            ):
                emit(
                    file_label,
                    line,
                    value,
                    "technical",
                    "DOM, event, storage or attribute identifier",
                )
            elif re.search(
                r"(?:className|\.style\.\w+|dataset\.\w+)\s*=\s*$", before
            ) or re.search(r"\b(?:class|className)\s*:\s*$", before):
                emit(file_label, line, value, "technical", "class, CSS or data identifier")
            elif value.lstrip().startswith("<"):
                HTMLCopy(file_label, emit, line_offset=line - 1).feed(value)
            elif "{value}" in value and not re.search(r"[A-Za-z]{2}", value.replace("{value}", "")):
                emit(file_label, line, value, "technical", "composed entirely of runtime data")
            else:
                direct_copy = re.search(
                    r"(?:\.(?:textContent|placeholder|title|ariaLabel)\s*=\s*|"
                    r"\b(?:button|field|toast|showToast)(?:<[^>\n]+>)?\(\s*|"
                    r"\b(?:el|node|paragraph)(?:<[^>\n]+>)?\(\s*[\"'][\w-]+[\"']\s*,\s*|"
                    r"\belement(?:<[^>\n]+>)?\(\s*[\"'][\w-]+[\"']\s*,\s*"
                    r"(?:null|[\"'][\w -]+[\"'])\s*,\s*|"
                    r"\.setAttribute\(\s*[\"'](?:aria-label|aria-valuetext|title|placeholder|alt)"
                    r"[\"']\s*,\s*|new Option\(\s*)$",
                    before,
                )
                # A bare word beside a translated expression is still display
                # copy. Do not apply this heuristic to routes or other tokens.
                translated_fallback = re.fullmatch(r"[A-Za-z][A-Za-z _-]+", value) and re.search(
                    r"(?:SimjectureI18n\.label\([^;\n]*\)\s*\|\||"
                    r"SimjectureI18n\.t\([^;\n]*\)\s*:)\s*$",
                    before,
                )
                # Attributes, element tag names and CSS class arguments are
                # handled above; a lowercase word in a text sink is still UI.
                category = (
                    "unresolved"
                    if (direct_copy or translated_fallback) and value not in FIXED
                    else None
                )
                emit(
                    file_label,
                    line,
                    value,
                    category,
                    reason="JS display copy" if category else "JS literal: inspect display context",
                )
    return records


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true", help="include all classified records")
    parser.add_argument("--check", action="store_true", help="fail if unresolved literals remain")
    args = parser.parse_args()
    records = audit()
    counts = dict(Counter(row["category"] for row in records))
    if args.json:
        print(json.dumps(dict(counts=counts, records=records), ensure_ascii=False, indent=2))
    else:
        print(json.dumps(counts, sort_keys=True))
        for row in records:
            if row["category"] == "unresolved":
                print(f"{row['file']}:{row['line']}: {row['text']!r}")
    return int(args.check and bool(counts.get("unresolved")))


if __name__ == "__main__":
    raise SystemExit(main())
