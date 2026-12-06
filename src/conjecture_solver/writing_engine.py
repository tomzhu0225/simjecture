"""Self-contained scientific writing, LaTeX compile, PDF render, snapshot, and diff engine.

Designed for Overleaf-style editing inside a Simjecture project or conversation
``files/`` directory without requiring extra core PyPI dependencies.
"""

from __future__ import annotations

import difflib
import hashlib
import html
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

from .path_safety import (
    assert_no_symlink_ancestors,
    normalize_relative_path,
    resolve_contained_path,
)

WRITING_STATE_DIR = ".simjecture_writing"
LEDGER_FILENAME = "revision_ledger.json"
MAX_SOURCE_BYTES = 2 * 1024 * 1024
MAX_SNAPSHOT_PDF_BYTES = 20 * 1024 * 1024
MAX_PDF_RENDER_PAGES = 60
DEFAULT_RENDER_DPI = 150
DEFAULT_COMPILE_TIMEOUT = 90

WRITING_TEXT_SUFFIXES = frozenset(
    {".tex", ".bib", ".sty", ".cls", ".bst", ".md", ".txt", ".json", ".csv", ".tsv"}
)
SNAPSHOT_SOURCE_SUFFIXES = frozenset({".tex", ".bib", ".sty", ".cls", ".bst", ".md"})
FIGURE_SUFFIXES = frozenset({".png", ".jpg", ".jpeg", ".pdf", ".eps", ".svg", ".webp"})
_SNAPSHOT_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_CACHE_KEY_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{5,80}$")

_TOOLCHAIN_CACHE: tuple[float, dict[str, Any]] | None = None
_TOOLCHAIN_TTL_SECONDS = 60.0


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _atomic_write_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def _atomic_write_text(path: Path, text: str) -> None:
    _atomic_write_bytes(path, text.encode("utf-8"))


def _atomic_write_json(path: Path, payload: Any) -> None:
    _atomic_write_text(path, json.dumps(payload, indent=2, ensure_ascii=False) + "\n")


def _state_root(files_root: str | Path, state_root: str | Path | None = None) -> Path:
    if state_root is not None:
        sroot = Path(state_root)
        if sroot.is_symlink():
            raise ValueError("Writing state root cannot be a symlink")
        sroot.mkdir(parents=True, exist_ok=True)
        return sroot.resolve()
    root = Path(files_root)
    if root.is_symlink():
        raise ValueError("Workspace files root cannot be a symlink")
    root.mkdir(parents=True, exist_ok=True)
    state_dir = root.resolve() / WRITING_STATE_DIR
    if state_dir.is_symlink():
        raise ValueError("Writing state directory cannot be a symlink")
    return state_dir


def get_compiled_pdf_path(
    files_root: str | Path,
    pdf_relpath: str,
    *,
    state_root: str | Path | None = None,
) -> Path | None:
    """Resolve an out-of-tree compiled PDF inside ``<state_root>/compiled/`` if present."""
    if not isinstance(pdf_relpath, str):
        raise ValueError("Specify a valid relative PDF path")
    rel = normalize_relative_path(
        pdf_relpath.strip().replace("\\", "/"),
        allow_hidden=False,
        allow_root=False,
    )
    compiled_dir = _state_root(files_root, state_root) / "compiled"
    if compiled_dir.is_symlink():
        raise ValueError("Invalid compiled PDF path")
    if not compiled_dir.exists():
        return None
    assert_no_symlink_ancestors(compiled_dir, rel, check_root=True)
    candidate = resolve_contained_path(
        compiled_dir,
        rel,
        allow_root=False,
        allow_hidden=False,
        allow_symlinks=False,
    )
    return candidate if candidate.is_file() else None


def resolve_writing_path(
    files_root: str | Path,
    rel_path: str,
    *,
    must_exist: bool = True,
) -> tuple[Path, str]:
    """Validate and resolve a relative path strictly inside ``files_root``."""
    if not isinstance(rel_path, str) or not rel_path.strip() or "\x00" in rel_path:
        raise ValueError("Specify a valid relative file path")
    cleaned = rel_path.strip().replace("\\", "/")
    while cleaned.startswith("./"):
        cleaned = cleaned[2:]
    if not cleaned:
        raise ValueError("Specify a valid relative file path")
    relative = Path(cleaned)
    if relative.is_absolute() or ".." in relative.parts or not relative.parts:
        raise ValueError("Path must remain inside the workspace files directory")
    if any(part.startswith(".") for part in relative.parts):
        raise ValueError("Hidden files and directories are reserved")
    root = Path(files_root)
    if root.is_symlink():
        raise ValueError("Workspace files root cannot be a symlink")
    root.mkdir(parents=True, exist_ok=True)
    resolved_root = root.resolve()
    cursor = resolved_root
    for part in relative.parts:
        cursor = cursor / part
        if cursor.is_symlink():
            raise ValueError("Symlinked workspace paths are not allowed")
    resolved = cursor.resolve()
    if not resolved.is_relative_to(resolved_root):
        raise ValueError("Path escapes the workspace files directory")
    if must_exist and not resolved.is_file():
        raise ValueError(f"File not found: {relative.as_posix()}")
    return resolved, relative.as_posix()


def _validate_snapshot_name(name: str) -> str:
    cleaned = (name or "").strip()
    if not _SNAPSHOT_NAME_RE.fullmatch(cleaned) or ".." in cleaned:
        raise ValueError(
            "Snapshot name must start with a letter/digit and contain only "
            "letters, digits, '.', '_', or '-' (max 64 chars)"
        )
    return cleaned


def _extra_bin_dirs() -> list[Path]:
    home = Path.home()
    candidates: list[Path] = []
    env_root = os.environ.get("SIMJECTURE_WRITING_ROOT", "").strip()
    if env_root:
        root = Path(env_root)
        candidates.extend([root / "bin", root / "perl/bin"])
        candidates.extend(sorted((root / "texlive/bin").glob("*")))
    candidates.extend(
        [
            home / "miniforge3/bin",
            home / "miniconda3/bin",
            home / "mambaforge/bin",
            home / ".local/bin",
            Path("/Library/TeX/texbin"),
            Path("/usr/local/bin"),
            Path("/usr/bin"),
        ]
    )
    for pattern in (".TinyTeX/bin/*", ".texlive*/bin/*"):
        candidates.extend(sorted(home.glob(pattern)))
    for base in (Path("/usr/local/texlive"), Path("/opt/texlive")):
        if base.is_dir():
            candidates.extend(sorted(base.glob("*/bin/*"), reverse=True))
    return [d for d in candidates if d.is_dir()]


def _find_binary(*names: str) -> str | None:
    extra = _extra_bin_dirs()
    for name in names:
        hit = shutil.which(name)
        if hit:
            return hit
        for directory in extra:
            candidate = directory / name
            if candidate.is_file() and os.access(candidate, os.X_OK):
                return str(candidate)
    return None


def _probe_version(binary: str | None, args: tuple[str, ...] = ("--version",)) -> str | None:
    if not binary:
        return None
    try:
        proc = subprocess.run(
            [binary, *args], capture_output=True, text=True, timeout=5, check=False
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    text = (proc.stdout or "").strip() or (proc.stderr or "").strip()
    for line in text.splitlines():
        cleaned = line.strip()
        if cleaned:
            cleaned = re.sub(r"^tectonic\s+([0-9.]+)Tectonic\s+\1$", r"Tectonic \1", cleaned)
            return cleaned[:160]
    return None


def _detect_cjk_fonts() -> list[str]:
    fc_list = _find_binary("fc-list")
    if not fc_list:
        return []
    try:
        proc = subprocess.run(
            [fc_list, ":lang=zh", "family"], capture_output=True, text=True, timeout=5, check=False
        )
    except (OSError, subprocess.TimeoutExpired):
        return []
    if proc.returncode != 0:
        return []
    families: list[str] = []
    seen: set[str] = set()
    preferred = (
        "Noto Serif CJK SC",
        "Noto Sans CJK SC",
        "FandolSong",
        "Songti SC",
        "SimSun",
        "KaiTi",
    )
    raw = sorted({line.split(",")[0].strip() for line in proc.stdout.splitlines() if line.strip()})
    for fam in preferred:
        if fam in raw and fam not in seen:
            families.append(fam)
            seen.add(fam)
    for fam in raw:
        if fam not in seen and len(families) < 12:
            families.append(fam)
            seen.add(fam)
    return families


def _probe_python_pdf_backend(python_bin: str) -> tuple[str, str] | None:
    """Return ``(lib_name, flag)`` if ``python_bin`` can import pypdfium2 or fitz."""
    for lib in ("pypdfium2", "fitz"):
        for flag in ("-I", "-B"):
            try:
                proc = subprocess.run(
                    [python_bin, flag, "-c", f"import {lib}"],
                    capture_output=True,
                    text=True,
                    timeout=5,
                    check=False,
                )
            except (OSError, subprocess.TimeoutExpired):
                continue
            if proc.returncode == 0:
                return lib, flag
    return None


def _detect_pdf_renderer() -> dict[str, Any]:
    if importlib.util.find_spec("pypdfium2") is not None:
        return {
            "available": True,
            "backend": "inproc-pypdfium2",
            "path": sys.executable,
            "flag": None,
            "detail": "In-process pypdfium2",
        }
    if importlib.util.find_spec("fitz") is not None:
        return {
            "available": True,
            "backend": "inproc-fitz",
            "path": sys.executable,
            "flag": None,
            "detail": "In-process PyMuPDF (fitz)",
        }
    pdftoppm = _find_binary("pdftoppm")
    if pdftoppm:
        return {
            "available": True,
            "backend": "pdftoppm",
            "path": pdftoppm,
            "flag": None,
            "detail": f"Poppler pdftoppm ({pdftoppm})",
        }
    gs = _find_binary("gs", "gswin64c")
    if gs:
        return {
            "available": True,
            "backend": "gs",
            "path": gs,
            "flag": None,
            "detail": f"Ghostscript ({gs})",
        }
    home = Path.home()
    py_candidates = [
        str(home / "miniforge3/bin/python3"),
        str(home / "miniconda3/bin/python3"),
        str(home / "mambaforge/bin/python3"),
        "/usr/bin/python3",
        shutil.which("python3") or "",
    ]
    seen: set[str] = set()
    for py in py_candidates:
        if not py or py in seen or not os.path.isfile(py) or not os.access(py, os.X_OK):
            continue
        seen.add(py)
        found = _probe_python_pdf_backend(py)
        if found:
            lib, flag = found
            return {
                "available": True,
                "backend": f"subprocess-{lib}",
                "path": py,
                "flag": flag,
                "detail": f"{lib} via {py}",
            }
    return {
        "available": False,
        "backend": None,
        "path": None,
        "flag": None,
        "detail": "No PDF-to-PNG rasterizer found (install pypdfium2, pdftoppm, or gs)",
    }


def detect_writing_toolchain(*, force_refresh: bool = False) -> dict[str, Any]:
    """Inspect locally available TeX engines, Perl/latexdiff, PDF renderer, and CJK fonts."""
    global _TOOLCHAIN_CACHE
    now = time.monotonic()
    if (
        not force_refresh
        and _TOOLCHAIN_CACHE
        and now - _TOOLCHAIN_CACHE[0] < _TOOLCHAIN_TTL_SECONDS
    ):
        return json.loads(json.dumps(_TOOLCHAIN_CACHE[1]))
    engine_names = ("tectonic", "pdflatex", "xelatex", "lualatex", "latexmk", "bibtex", "biber")
    engines: dict[str, dict[str, Any]] = {}
    for name in engine_names:
        path = _find_binary(name)
        engines[name] = {
            "available": bool(path),
            "path": path,
            "version": _probe_version(path) if path else None,
        }
    perl_path = _find_binary("perl")
    latexdiff_path = _find_binary("latexdiff-so", "latexdiff")
    latexpand_path = _find_binary("latexpand")
    diff_tools = {
        "perl": {
            "available": bool(perl_path),
            "path": perl_path,
            "version": _probe_version(perl_path, ("-v",)) if perl_path else None,
        },
        "latexdiff": {
            "available": bool(latexdiff_path),
            "path": latexdiff_path,
            "version": _probe_version(latexdiff_path) if latexdiff_path else None,
        },
        "latexpand": {
            "available": bool(latexpand_path),
            "path": latexpand_path,
            "version": None,
        },
    }
    pdf_renderer = _detect_pdf_renderer()
    cjk_fonts = _detect_cjk_fonts()
    preferred = next(
        (
            name
            for name in ("tectonic", "pdflatex", "xelatex", "lualatex")
            if engines[name]["available"]
        ),
        None,
    )
    can_latexdiff = bool(diff_tools["perl"]["available"] and diff_tools["latexdiff"]["available"])
    notes: list[str] = []
    if preferred:
        ver = engines[preferred].get("version") or preferred
        notes.append(f"LaTeX compiler ready: {ver}")
    else:
        notes.append("No LaTeX engine detected (install TinyTeX or Tectonic to compile PDFs).")
    if not can_latexdiff:
        notes.append("latexdiff not installed; built-in word-level HTML & visual PDF diff active.")
    if not pdf_renderer["available"]:
        notes.append("PDF preview rasterizer unavailable; install pypdfium2 or poppler-utils.")
    payload = {
        "ready": bool(preferred),
        "can_compile": bool(preferred),
        "can_render_pdf": bool(pdf_renderer["available"]),
        "can_latexdiff": can_latexdiff,
        "word_diff_available": True,
        "preferred_engine": preferred,
        "engines": engines,
        "diff_tools": diff_tools,
        "pdf_renderer": pdf_renderer,
        "cjk_fonts": cjk_fonts,
        "notes": notes,
    }
    _TOOLCHAIN_CACHE = (now, payload)
    return json.loads(json.dumps(payload))


def _has_revtex42() -> bool:
    tc = detect_writing_toolchain()
    if tc["engines"]["tectonic"]["available"]:
        return True
    kpse = _find_binary("kpsewhich")
    if not kpse:
        return False
    try:
        proc = subprocess.run(
            [kpse, "revtex4-2.cls"], capture_output=True, text=True, timeout=4, check=False
        )
        return proc.returncode == 0 and bool(proc.stdout.strip())
    except (OSError, subprocess.TimeoutExpired):
        return False


def _template_contents() -> dict[str, dict[str, Any]]:
    tc = detect_writing_toolchain()
    cjk_fonts = tc.get("cjk_fonts") or []
    use_revtex = _has_revtex42()
    if use_revtex:
        physics_tex = (
            "\\documentclass[aip,pop,reprint]{revtex4-2}\n"
            "\\usepackage{amsmath,amssymb,graphicx,booktabs,xcolor,hyperref}\n\n"
            "\\begin{document}\n"
            "\\title{Scaling Analysis of Sheared-Flow Plasma Stability}\n"
            "\\author{Author Name}\n"
            "\\affiliation{Simjecture Research Workspace}\n"
            "\\date{\\today}\n\n"
            "\\begin{abstract}\n"
            "Concise summary of the physical question, numerical method, and main scaling result.\n"
            "\\end{abstract}\n"
            "\\maketitle\n\n"
            "\\section{Introduction}\n"
            "We analyze the normalized growth rate $\\gamma \\tau_A$ as a function of\n"
            "dimensionless shear $S = (a / v_A)\\,\\partial v_z / \\partial r$.\n\n"
            "\\section{Numerical Method and Results}\n"
            "\\begin{equation}\n"
            "  \\gamma \\tau_A = \\gamma_0 \\tau_A \\left[1 - (S / S_c)^2\\right]^{1/2}.\n"
            "\\end{equation}\n\n"
            "\\section{Discussion}\n"
            "Insert figures from completed experiments directly from the left panel.\n"
            "\\end{document}\n"
        )
    else:
        physics_tex = (
            "\\documentclass[10pt,twocolumn]{article}\n"
            "\\usepackage[margin=0.8in]{geometry}\n"
            "\\usepackage{amsmath,amssymb,graphicx,booktabs,xcolor,hyperref}\n\n"
            "\\title{\\textbf{Scaling Analysis of Sheared-Flow Plasma Stability}}\n"
            "\\author{Author Name \\\\ \\small Simjecture Research Workspace}\n"
            "\\date{\\today}\n\n"
            "\\begin{document}\n"
            "\\maketitle\n"
            "\\begin{abstract}\n"
            "Concise summary of the physical question, numerical method, and main scaling result.\n"
            "\\end{abstract}\n\n"
            "\\section{Introduction}\n"
            "We analyze the normalized growth rate $\\gamma \\tau_A$ as a function of\n"
            "dimensionless shear $S = (a / v_A)\\,\\partial v_z / \\partial r$.\n\n"
            "\\section{Results}\n"
            "\\begin{equation}\n"
            "  \\gamma \\tau_A = \\gamma_0 \\tau_A \\left[1 - (S / S_c)^2\\right]^{1/2}.\n"
            "\\end{equation}\n"
            "\\end{document}\n"
        )
    if cjk_fonts:
        cjk_font = cjk_fonts[0]
        cjk_tex = (
            "\\documentclass[11pt]{article}\n"
            "\\usepackage[margin=1in]{geometry}\n"
            "\\usepackage{amsmath,amssymb,graphicx,booktabs,hyperref}\n"
            "\\usepackage{xeCJK}\n"
            f"\\setCJKmainfont{{{cjk_font}}}\n\n"
            "\\title{计算物理技术报告}\n"
            "\\author{Simjecture 研究工作台}\n"
            "\\date{\\today}\n\n"
            "\\begin{document}\n"
            "\\maketitle\n"
            "\\section{摘要与背景}\n"
            "本模板使用 \\texttt{xeCJK} 与本机已检测字体 "
            f"\\texttt{{{cjk_font}}} 编译，适用于中文技术报告与实验笔记。\n\n"
            "\\section{数值结果}\n"
            "\\begin{equation}\n"
            "  \\frac{\\partial \\mathbf{B}}{\\partial t} = "
            "\\nabla \\times (\\mathbf{v} \\times \\mathbf{B}) + \\eta \\nabla^2 \\mathbf{B}.\n"
            "\\end{equation}\n"
            "\\end{document}\n"
        )
        cjk_note = f"Uses xeCJK with detected font '{cjk_font}' (requires Tectonic or XeLaTeX)."
    else:
        cjk_tex = (
            "% Note: No system CJK fonts were detected via fc-list.\n"
            "% Install Noto CJK / Fandol fonts and uncomment xeCJK lines below.\n"
            "\\documentclass[11pt]{article}\n"
            "\\usepackage[margin=1in]{geometry}\n"
            "\\usepackage{amsmath,amssymb,graphicx,booktabs,hyperref}\n"
            "% \\usepackage{xeCJK}\n"
            "% \\setCJKmainfont{Noto Serif CJK SC}\n\n"
            "\\title{Technical Note / Chinese Report Template}\n"
            "\\author{Simjecture Research Workspace}\n"
            "\\date{\\today}\n\n"
            "\\begin{document}\n"
            "\\maketitle\n"
            "\\section{Overview}\n"
            "Install a CJK OpenType font and enable \\texttt{xeCJK} for Chinese typesetting.\n"
            "\\end{document}\n"
        )
        cjk_note = "No CJK fonts detected via fc-list; created portable fallback note."
    return {
        "blank_article": {
            "id": "blank_article",
            "name": "Blank Scientific Article",
            "default_filename": "main.tex",
            "description": "Clean single-column article with math, figures, and tables.",
            "note": "Compatible with Tectonic, pdfLaTeX, and XeLaTeX.",
            "content": (
                "\\documentclass[11pt]{article}\n"
                "\\usepackage[margin=1in]{geometry}\n"
                "\\usepackage{amsmath,amssymb,graphicx,booktabs,xcolor,hyperref}\n\n"
                "\\title{Untitled Scientific Article}\n"
                "\\author{Author Name}\n"
                "\\date{\\today}\n\n"
                "\\begin{document}\n"
                "\\maketitle\n"
                "\\begin{abstract}\n"
                "Write a concise summary of your hypothesis, methods, and key findings.\n"
                "\\end{abstract}\n\n"
                "\\section{Introduction}\n"
                "State the scientific problem and prior context.\n\n"
                "\\section{Methods}\n"
                "Describe governing equations, discretization, and validation controls.\n\n"
                "\\section{Results}\n"
                "Summarize quantitative outcomes and reference linked simulation figures.\n\n"
                "\\section{Conclusion}\n"
                "Summarize validated claims and open questions.\n"
                "\\end{document}\n"
            ),
        },
        "physics_paper": {
            "id": "physics_paper",
            "name": "Physics Paper (Two-Column)",
            "default_filename": "paper.tex",
            "description": (
                "Two-column REVTeX 4.2 (AIP) manuscript."
                if use_revtex
                else "Two-column physics article (REVTeX fallback)."
            ),
            "note": "Uses revtex4-2" if use_revtex else "Uses portable two-column article class.",
            "content": physics_tex,
        },
        "response_letter": {
            "id": "response_letter",
            "name": "Response to Reviewers Letter",
            "default_filename": "response_letter.tex",
            "description": "Point-by-point referee response template with quoted comments.",
            "note": "Works with the Reviews drawer.",
            "content": (
                "\\documentclass[11pt]{article}\n"
                "\\usepackage[margin=1in]{geometry}\n"
                "\\usepackage{amsmath,amssymb,xcolor,booktabs,hyperref}\n"
                "\\setlength{\\parindent}{0pt}\n"
                "\\setlength{\\parskip}{0.6em}\n\n"
                "\\definecolor{refquote}{RGB}{75,85,99}\n"
                "\\definecolor{respaccent}{RGB}{67,56,202}\n\n"
                "\\begin{document}\n"
                "{\\Large\\bfseries Response to Reviewers}\\par\n"
                "\\vspace{0.5em}\n"
                "Dear Editor and Reviewers,\\par\n"
                "We thank the reviewers for their constructive comments. Below we address each\n"
                "point verbatim and summarize all corresponding manuscript revisions.\n\n"
                "\\section*{Reviewer 1}\n"
                "\\textbf{Comment 1.1:}\n"
                "{\\color{refquote}\\itshape Paste verbatim referee comment here.}\n\n"
                "\\textbf{\\color{respaccent}Response:}\n"
                "Describe the new simulation, analysis, or text clarification here.\n"
                "\\end{document}\n"
            ),
        },
        "chinese_report": {
            "id": "chinese_report",
            "name": "Technical Note / Chinese Report",
            "default_filename": "report_zh.tex",
            "description": "Chinese/bilingual technical report using xeCJK when fonts exist.",
            "note": cjk_note,
            "content": cjk_tex,
        },
    }


def list_templates() -> list[dict[str, Any]]:
    """Return metadata for built-in scientific document templates."""
    return [
        {
            "id": item["id"],
            "name": item["name"],
            "default_filename": item["default_filename"],
            "description": item["description"],
            "note": item["note"],
        }
        for item in _template_contents().values()
    ]


def create_from_template(
    files_root: str | Path,
    template_id: str,
    filename: str | None = None,
    *,
    overwrite: bool = False,
) -> dict[str, Any]:
    """Create a document inside ``files_root`` from one of the built-in templates."""
    templates = _template_contents()
    if template_id not in templates:
        raise ValueError(f"Unknown template: {template_id!r}")
    tpl = templates[template_id]
    target_name = (filename or tpl["default_filename"]).strip()
    if not target_name.endswith(".tex"):
        target_name += ".tex"
    resolved, clean_rel = resolve_writing_path(files_root, target_name, must_exist=False)
    if resolved.exists() and not overwrite:
        raise ValueError(f"File already exists: {clean_rel}")
    content = tpl["content"]
    _atomic_write_text(resolved, content)
    return {
        "path": clean_rel,
        "template_id": template_id,
        "bytes": len(content.encode("utf-8")),
        "sha256": _sha256_bytes(content.encode("utf-8")),
        "content": content,
    }


def _generate_sample_figure(target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        import matplotlib

        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        import numpy as np

        s = np.linspace(0.0, 1.0, 120)
        g_wall2 = 0.42 * np.sqrt(np.clip(1.0 - (s / 0.85) ** 2, 0.0, 1.0))
        g_wall4 = 0.39 * np.sqrt(np.clip(1.0 - (s / 0.92) ** 2, 0.0, 1.0))
        fig, ax = plt.subplots(figsize=(5.2, 3.2), dpi=160)
        ax.plot(s, g_wall2, color="#4f46e5", lw=2.2, label=r"$r_w/a = 2.0$")
        ax.plot(s, g_wall4, color="#0ea5e9", lw=2.2, ls="--", label=r"$r_w/a = 4.0$")
        ax.set_xlabel(r"Normalized shear $S = (a/v_A)\,\partial v_z/\partial r$")
        ax.set_ylabel(r"Growth rate $\gamma \tau_A$")
        ax.set_title("Sheared-Flow Z-Pinch Stabilization Scan")
        ax.grid(True, alpha=0.25)
        ax.legend(frameon=False)
        fig.tight_layout()
        fig.savefig(target, dpi=160)
        plt.close(fig)
        return
    except Exception:
        pass
    from PIL import Image, ImageDraw

    img = Image.new("RGB", (640, 380), (248, 250, 252))
    draw = ImageDraw.Draw(img)
    draw.rectangle([50, 30, 600, 330], outline=(79, 70, 229), width=2)
    draw.line([(60, 310), (220, 220), (420, 130), (580, 90)], fill=(79, 70, 229), width=4)
    img.save(target, format="PNG")


def seed_sample_paper(files_root: str | Path, *, overwrite: bool = False) -> dict[str, Any]:
    """Create a ready-to-compile sample paper, bibliography, figure, and initial snapshot."""
    tex_path, tex_rel = resolve_writing_path(files_root, "main.tex", must_exist=False)
    bib_path, bib_rel = resolve_writing_path(files_root, "refs.bib", must_exist=False)
    fig_path, fig_rel = resolve_writing_path(
        files_root, "figures/scaling_curve.png", must_exist=False
    )
    if tex_path.exists() and not overwrite:
        return {
            "seeded": False,
            "tex_relpath": tex_rel,
            "files": [tex_rel],
            "note": "main.tex already exists",
        }
    _generate_sample_figure(fig_path)
    bib_text = (
        "@article{shumlak1995,\n"
        "  author = {Shumlak, U. and Hartman, C. W.},\n"
        "  title = {Sheared flow stabilization of the $m=1$ kink mode in Z pinches},\n"
        "  journal = {Phys. Rev. Lett.},\n"
        "  volume = {75},\n"
        "  pages = {3285--3288},\n"
        "  year = {1995}\n"
        "}\n"
    )
    tex_text = (
        "\\documentclass[11pt]{article}\n"
        "\\usepackage[margin=0.95in]{geometry}\n"
        "\\usepackage{amsmath,amssymb,graphicx,booktabs,xcolor,hyperref}\n\n"
        "\\title{Sheared-Flow Z-Pinch Stabilization Across Conducting-Wall Radii}\n"
        "\\author{Simjecture Scientific Writing Preview}\n"
        "\\date{\\today}\n\n"
        "\\begin{document}\n"
        "\\maketitle\n"
        "\\begin{abstract}\n"
        "We evaluate linear kink-mode suppression in sheared-flow Z-pinches as a function\n"
        "of conducting-wall radius ratio $r_w/a$ and velocity shear $S$.\n"
        "\\end{abstract}\n\n"
        "\\section{Introduction}\n"
        "Axial velocity shear stabilizes ideal MHD kink instabilities once the dimensionless\n"
        "shear exceeds a critical threshold $S_c$ \\cite{shumlak1995}.\n\n"
        "\\section{Scaling Model}\n"
        "\\begin{equation}\n"
        "  \\gamma \\tau_A = \\gamma_0 \\tau_A "
        "\\left[1 - \\left(\\frac{S}{S_c}\\right)^2\\right]^{1/2}.\n"
        "\\end{equation}\n\n"
        "\\begin{figure}[h]\n"
        "  \\centering\n"
        "  \\includegraphics[width=0.78\\linewidth]{figures/scaling_curve.png}\n"
        "  \\caption{Normalized kink growth rate versus velocity shear for two wall ratios.}\n"
        "  \\label{fig:scaling}\n"
        "\\end{figure}\n\n"
        "\\section{Summary Table}\n"
        "\\begin{table}[h]\n"
        "  \\centering\n"
        "  \\caption{Baseline simulation parameters.}\n"
        "  \\begin{tabular}{lccc}\n"
        "    \\toprule\n"
        "    Case & $r_w/a$ & $\\gamma_0 \\tau_A$ & $S_c$ \\\\\n"
        "    \\midrule\n"
        "    Close wall & 2.0 & 0.42 & 0.85 \\\\\n"
        "    Wide wall  & 4.0 & 0.39 & 0.92 \\\\\n"
        "    \\bottomrule\n"
        "  \\end{tabular}\n"
        "\\end{table}\n\n"
        "\\bibliographystyle{unsrt}\n"
        "\\bibliography{refs}\n"
        "\\end{document}\n"
    )
    _atomic_write_text(bib_path, bib_text)
    _atomic_write_text(tex_path, tex_text)
    snap = create_snapshot(
        files_root, "v0-initial", description="Initial seeded sample paper", overwrite=True
    )
    return {
        "seeded": True,
        "tex_relpath": tex_rel,
        "files": [tex_rel, bib_rel, fig_rel],
        "snapshot": snap["name"],
    }


_FILE_LINE_ERR_RE = re.compile(r"^(?:\./)?([^:\n]+\.(?:tex|sty|cls|bib)):(\d+):\s*(.+)$")
_TEX_BANG_RE = re.compile(r"^!\s*(.+)$")
_TEX_LINE_RE = re.compile(r"^l\.(\d+)\b")
_TECTONIC_ERR_RE = re.compile(r"^error:\s*(.+)$", re.IGNORECASE)
_WARN_RE = re.compile(
    r"^(?:LaTeX|Package\s+\S+|Class\s+\S+|natbib)\s+Warning:\s*(.+)$"
    r"|^(?:Overfull|Underfull)\s+\\[hv]box\b.*$"
    r"|^warning:\s*(.+)$",
    re.IGNORECASE,
)


def parse_latex_log(
    log_text: str, stderr_text: str = ""
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Parse LaTeX/Tectonic log & stderr into structured errors and warnings."""
    errors: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    seen_err: set[str] = set()
    seen_warn: set[str] = set()
    combined = (stderr_text + "\n" + log_text).splitlines()
    for idx, raw in enumerate(combined):
        line = raw.strip()
        if not line:
            continue
        m_fl = _FILE_LINE_ERR_RE.match(line)
        if m_fl:
            msg = m_fl.group(3).strip()
            key = f"{m_fl.group(1)}:{m_fl.group(2)}:{msg}"
            if key not in seen_err and len(errors) < 40:
                seen_err.add(key)
                errors.append({"file": m_fl.group(1), "line": int(m_fl.group(2)), "message": msg})
            continue
        m_bang = _TEX_BANG_RE.match(line)
        if m_bang:
            msg = m_bang.group(1).strip()
            lineno: int | None = None
            for nxt in combined[idx + 1 : idx + 6]:
                m_ln = _TEX_LINE_RE.match(nxt.strip())
                if m_ln:
                    lineno = int(m_ln.group(1))
                    break
            key = f":{lineno}:{msg}"
            if key not in seen_err and len(errors) < 40:
                seen_err.add(key)
                errors.append({"file": None, "line": lineno, "message": msg})
            continue
        m_tec = _TECTONIC_ERR_RE.match(line)
        if m_tec:
            msg = m_tec.group(1).strip()
            if msg not in seen_err and len(errors) < 40:
                seen_err.add(msg)
                errors.append({"file": None, "line": None, "message": msg})
            continue
        m_w = _WARN_RE.match(line)
        if m_w:
            msg = line[:240]
            if msg not in seen_warn and len(warnings) < 60:
                seen_warn.add(msg)
                warnings.append({"message": msg})
    return errors, warnings


def _choose_engine(
    tex_source: str, requested: str, tc: dict[str, Any]
) -> tuple[str | None, str | None]:
    engines = tc["engines"]
    if requested and requested != "auto":
        info = engines.get(requested)
        if not info or not info.get("available"):
            return None, None
        return requested, info["path"]
    unicode_pat = r"\\usepackage(?:\[[^\]]*\])?\{[^}]*\b(?:xeCJK|fontspec|ctex|unicode-math)\b"
    needs_unicode = bool(re.search(unicode_pat, tex_source))
    order = (
        ("tectonic", "xelatex", "lualatex", "pdflatex")
        if needs_unicode
        else ("pdflatex", "tectonic", "xelatex", "lualatex")
    )
    for name in order:
        info = engines.get(name)
        if info and info.get("available"):
            return name, info["path"]
    return None, None


def _run_tex_engine(
    engine_name: str,
    engine_bin: str,
    tex_path: Path,
    build_dir: Path,
    *,
    timeout_seconds: int,
    tc: dict[str, Any],
) -> tuple[int, str, str]:
    env = os.environ.copy()
    env.update({"openin_any": "p", "openout_any": "p", "shell_escape": "f"})
    if engine_name == "tectonic":
        cmd = [engine_bin, "--untrusted", "--color", "never", "--keep-logs"]
        if os.environ.get("SIMJECTURE_TEX_OFFLINE") == "1":
            cmd.append("--only-cached")
        cmd.extend(["-o", str(build_dir), str(tex_path)])
        proc = subprocess.run(
            cmd, cwd=str(tex_path.parent), env=env, capture_output=True, text=True,
            timeout=timeout_seconds, check=False,
        )
        return proc.returncode, proc.stdout, proc.stderr
    base_cmd = [
        engine_bin,
        "-no-shell-escape",
        "-interaction=nonstopmode",
        "-halt-on-error",
        "-file-line-error",
        f"-output-directory={build_dir}",
        str(tex_path.name),
    ]
    out_all: list[str] = []
    err_all: list[str] = []
    proc = subprocess.run(
        base_cmd, cwd=str(tex_path.parent), env=env, capture_output=True, text=True,
        timeout=timeout_seconds, check=False,
    )
    out_all.append(proc.stdout)
    err_all.append(proc.stderr)
    if proc.returncode != 0:
        return proc.returncode, "\n".join(out_all), "\n".join(err_all)
    aux_path = build_dir / f"{tex_path.stem}.aux"
    bibtex_bin = tc["engines"]["bibtex"].get("path")
    if aux_path.is_file() and bibtex_bin and "\\bibdata{" in aux_path.read_text(errors="replace"):
        bib_env = env | {"BIBINPUTS": f"{tex_path.parent}:{env.get('BIBINPUTS', '')}"}
        bib_proc = subprocess.run(
            [bibtex_bin, str(aux_path.name)], cwd=str(build_dir), env=bib_env,
            capture_output=True, text=True, timeout=min(30, timeout_seconds), check=False,
        )
        out_all.append(bib_proc.stdout)
        err_all.append(bib_proc.stderr)
    for _ in range(2):
        log_file = build_dir / f"{tex_path.stem}.log"
        log_txt = log_file.read_text(errors="replace") if log_file.is_file() else ""
        if "Rerun" not in log_txt and "undefined" not in log_txt and not aux_path.is_file():
            break
        proc = subprocess.run(
            base_cmd, cwd=str(tex_path.parent), env=env, capture_output=True, text=True,
            timeout=timeout_seconds, check=False,
        )
        out_all.append(proc.stdout)
        err_all.append(proc.stderr)
        if proc.returncode != 0:
            break
    return proc.returncode, "\n".join(out_all), "\n".join(err_all)


def compile_tex(
    files_root: str | Path,
    tex_relpath: str,
    *,
    engine: str = "auto",
    timeout_seconds: int = DEFAULT_COMPILE_TIMEOUT,
    render_pages: bool = True,
    dpi: int = DEFAULT_RENDER_DPI,
    state_root: str | Path | None = None,
    build_in_place: bool = True,
) -> dict[str, Any]:
    """Safely compile a ``.tex`` file inside ``files_root`` and render PDF pages."""
    tex_path, clean_tex = resolve_writing_path(files_root, tex_relpath, must_exist=True)
    if tex_path.suffix.lower() != ".tex":
        raise ValueError("Only .tex files can be compiled")
    if tex_path.stat().st_size > MAX_SOURCE_BYTES:
        raise ValueError("Source .tex file exceeds the 2 MiB compilation limit")
    source_text = tex_path.read_text(encoding="utf-8", errors="replace")
    tc = detect_writing_toolchain()
    chosen_name, chosen_bin = _choose_engine(source_text, engine, tc)
    started = time.monotonic()
    if not chosen_name or not chosen_bin:
        return {
            "ok": False,
            "engine": None,
            "tex_relpath": clean_tex,
            "pdf_relpath": None,
            "duration_ms": int((time.monotonic() - started) * 1000),
            "errors": [{"file": clean_tex, "line": None, "message": "No LaTeX engine available"}],
            "warnings": [],
            "log_excerpt": "",
            "page_count": 0,
            "sha256": None,
            "pages": [],
            "compiled_at": time.time(),
        }
    state = _state_root(files_root, state_root)
    build_parent = state / "build"
    build_parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="compile-", dir=build_parent) as td:
        build_dir = Path(td)
        try:
            rc, stdout, stderr = _run_tex_engine(
                chosen_name, chosen_bin, tex_path, build_dir,
                timeout_seconds=timeout_seconds, tc=tc,
            )
        except subprocess.TimeoutExpired:
            return {
                "ok": False,
                "engine": chosen_name,
                "tex_relpath": clean_tex,
                "pdf_relpath": None,
                "duration_ms": int((time.monotonic() - started) * 1000),
                "errors": [
                    {
                        "file": clean_tex,
                        "line": None,
                        "message": f"Compilation timed out after {timeout_seconds}s",
                    }
                ],
                "warnings": [],
                "log_excerpt": "",
                "page_count": 0,
                "sha256": None,
                "pages": [],
                "compiled_at": time.time(),
            }
        log_path = build_dir / f"{tex_path.stem}.log"
        log_text = (
            log_path.read_text(encoding="utf-8", errors="replace")
            if log_path.is_file()
            else ""
        )
        errors, warnings = parse_latex_log(log_text, stderr + "\n" + stdout)
        built_pdf = build_dir / f"{tex_path.stem}.pdf"
        excerpt = (stderr.strip() + "\n" + stdout.strip() + "\n" + log_text[-4000:]).strip()[-8000:]
        if rc != 0 or not built_pdf.is_file():
            if not errors:
                errors.append(
                    {
                        "file": clean_tex,
                        "line": None,
                        "message": f"{chosen_name} exited with code {rc}",
                    }
                )
            return {
                "ok": False,
                "engine": chosen_name,
                "tex_relpath": clean_tex,
                "pdf_relpath": None,
                "duration_ms": int((time.monotonic() - started) * 1000),
                "errors": errors,
                "warnings": warnings,
                "log_excerpt": excerpt,
                "page_count": 0,
                "sha256": None,
                "pages": [],
                "compiled_at": time.time(),
            }
        pdf_rel = str(Path(clean_tex).with_suffix(".pdf").as_posix())
        pdf_bytes = built_pdf.read_bytes()
        pdf_sha = _sha256_bytes(pdf_bytes)
        wrote_in_place = False
        if build_in_place:
            try:
                pdf_dest, clean_pdf = resolve_writing_path(files_root, pdf_rel, must_exist=False)
                _atomic_write_bytes(pdf_dest, pdf_bytes)
                wrote_in_place = True
            except PermissionError:
                if state_root is None:
                    raise
        if not wrote_in_place:
            compiled_root = (state / "compiled").resolve()
            pdf_dest = (compiled_root / pdf_rel).resolve()
            if not pdf_dest.is_relative_to(compiled_root):
                raise ValueError("Invalid compiled PDF destination")
            _atomic_write_bytes(pdf_dest, pdf_bytes)
            clean_pdf = pdf_rel
    rendered = (
        _render_pdf_file_cached(files_root, pdf_dest, dpi=dpi, state_root=state_root)
        if render_pages and tc["can_render_pdf"]
        else {"page_count": 0, "sha256": pdf_sha, "pages": []}
    )
    return {
        "ok": True,
        "engine": chosen_name,
        "tex_relpath": clean_tex,
        "pdf_relpath": clean_pdf,
        "out_of_tree": not wrote_in_place,
        "duration_ms": int((time.monotonic() - started) * 1000),
        "errors": errors,
        "warnings": warnings,
        "log_excerpt": excerpt,
        "page_count": rendered["page_count"],
        "sha256": pdf_sha,
        "pages": rendered["pages"],
        "compiled_at": time.time(),
    }


_SUBPROCESS_FITZ_SCRIPT = "\n".join(
    [
        "import json, sys",
        "from pathlib import Path",
        "import fitz",
        "pdf, out = Path(sys.argv[1]), Path(sys.argv[2])",
        "dpi, limit = int(sys.argv[3]), int(sys.argv[4])",
        "doc = fitz.open(pdf)",
        "total = len(doc)",
        "pages = []",
        "for i in range(min(total, limit)):",
        "    pix = doc[i].get_pixmap(dpi=dpi, alpha=False)",
        "    dest = out / f'page_{i + 1:03d}.png'",
        "    pix.save(str(dest))",
        "    pages.append({",
        "        'page': i + 1, 'width': pix.width,",
        "        'height': pix.height, 'bytes': dest.stat().st_size,",
        "    })",
        "print(json.dumps({'total_pages': total, 'pages': pages}))",
    ]
)

_SUBPROCESS_PDFIUM_SCRIPT = "\n".join(
    [
        "import json, sys",
        "from pathlib import Path",
        "import pypdfium2 as pdfium",
        "pdf, out = Path(sys.argv[1]), Path(sys.argv[2])",
        "dpi, limit = int(sys.argv[3]), int(sys.argv[4])",
        "doc = pdfium.PdfDocument(str(pdf))",
        "total = len(doc)",
        "scale = dpi / 72.0",
        "pages = []",
        "for i in range(min(total, limit)):",
        "    img = doc[i].render(scale=scale).to_pil()",
        "    dest = out / f'page_{i + 1:03d}.png'",
        "    img.save(dest, format='PNG')",
        "    pages.append({",
        "        'page': i + 1, 'width': img.width,",
        "        'height': img.height, 'bytes': dest.stat().st_size,",
        "    })",
        "print(json.dumps({'total_pages': total, 'pages': pages}))",
    ]
)


def _render_pdf_into_dir(
    pdf_path: Path, out_dir: Path, *, dpi: int, max_pages: int, renderer: dict[str, Any]
) -> tuple[int, list[dict[str, Any]]]:
    backend = renderer.get("backend")
    if not backend:
        raise RuntimeError(renderer.get("detail") or "No PDF renderer available")
    out_dir.mkdir(parents=True, exist_ok=True)
    if backend == "inproc-pypdfium2":
        import pypdfium2 as pdfium

        doc = pdfium.PdfDocument(str(pdf_path))
        total = len(doc)
        scale = dpi / 72.0
        pages = []
        for idx in range(min(total, max_pages)):
            img = doc[idx].render(scale=scale).to_pil()
            dest = out_dir / f"page_{idx + 1:03d}.png"
            img.save(dest, format="PNG")
            pages.append(
                {
                    "page": idx + 1,
                    "width": img.width,
                    "height": img.height,
                    "bytes": dest.stat().st_size,
                }
            )
        return total, pages
    if backend == "inproc-fitz":
        import fitz

        doc = fitz.open(pdf_path)
        total = len(doc)
        pages = []
        for idx in range(min(total, max_pages)):
            pix = doc[idx].get_pixmap(dpi=dpi, alpha=False)
            dest = out_dir / f"page_{idx + 1:03d}.png"
            pix.save(str(dest))
            pages.append(
                {
                    "page": idx + 1,
                    "width": pix.width,
                    "height": pix.height,
                    "bytes": dest.stat().st_size,
                }
            )
        return total, pages
    if backend in {"subprocess-fitz", "subprocess-pypdfium2"}:
        script = (
            _SUBPROCESS_FITZ_SCRIPT
            if backend == "subprocess-fitz"
            else _SUBPROCESS_PDFIUM_SCRIPT
        )
        flag = renderer.get("flag") or "-B"
        cmd = [
            renderer["path"], flag, "-c", script,
            str(pdf_path), str(out_dir), str(dpi), str(max_pages),
        ]
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=45, check=False)
        if proc.returncode != 0:
            raise RuntimeError(f"PDF render failed ({backend}): {proc.stderr.strip()[-400:]}")
        parsed = json.loads(proc.stdout.strip().splitlines()[-1])
        return int(parsed["total_pages"]), list(parsed["pages"])
    if backend == "pdftoppm":
        prefix = out_dir / "raw"
        ppm_cmd = [
            renderer["path"], "-png", "-r", str(dpi),
            "-f", "1", "-l", str(max_pages), str(pdf_path), str(prefix),
        ]
        proc = subprocess.run(ppm_cmd, capture_output=True, text=True, timeout=45, check=False)
        if proc.returncode != 0:
            raise RuntimeError(f"pdftoppm failed: {proc.stderr.strip()[-400:]}")
        raw_pngs = sorted(out_dir.glob("raw-*.png"))
    elif backend == "gs":
        pattern = str(out_dir / "raw-%03d.png")
        proc = subprocess.run(
            [
                renderer["path"], "-dSAFER", "-dBATCH", "-dNOPAUSE", "-sDEVICE=png16m",
                f"-r{dpi}", f"-dLastPage={max_pages}", f"-sOutputFile={pattern}", str(pdf_path),
            ],
            capture_output=True, text=True, timeout=45, check=False,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"Ghostscript failed: {proc.stderr.strip()[-400:]}")
        raw_pngs = sorted(out_dir.glob("raw-*.png"))
    else:
        raise RuntimeError(f"Unsupported PDF renderer backend: {backend}")
    from PIL import Image

    pages = []
    for idx, src in enumerate(raw_pngs, 1):
        dest = out_dir / f"page_{idx:03d}.png"
        os.replace(src, dest)
        with Image.open(dest) as img:
            w, h = img.size
        pages.append({"page": idx, "width": w, "height": h, "bytes": dest.stat().st_size})
    return len(pages), pages


def _render_pdf_file_cached(
    files_root: str | Path,
    pdf_path: Path,
    *,
    dpi: int = DEFAULT_RENDER_DPI,
    max_pages: int = MAX_PDF_RENDER_PAGES,
    state_root: str | Path | None = None,
) -> dict[str, Any]:
    dpi = max(72, min(300, int(dpi)))
    max_pages = max(1, min(MAX_PDF_RENDER_PAGES, int(max_pages)))
    pdf_sha = _sha256_file(pdf_path)
    render_dir = _state_root(files_root, state_root) / "renders" / pdf_sha
    meta_path = render_dir / "meta.json"
    if meta_path.is_file():
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            if (
                meta.get("sha256") == pdf_sha
                and meta.get("dpi") == dpi
                and all(
                    (render_dir / f"page_{p['page']:03d}.png").is_file()
                    for p in meta.get("pages", [])
                )
            ):
                return meta
        except (OSError, ValueError, KeyError):
            pass
    tc = detect_writing_toolchain()
    renderer = tc["pdf_renderer"]
    if not renderer.get("available"):
        return {
            "ok": False,
            "sha256": pdf_sha,
            "dpi": dpi,
            "page_count": 0,
            "total_pages": 0,
            "truncated": False,
            "pages": [],
            "backend": None,
            "error": renderer.get("detail") or "PDF renderer unavailable",
        }
    total_pages, pages = _render_pdf_into_dir(
        pdf_path, render_dir, dpi=dpi, max_pages=max_pages, renderer=renderer
    )
    enriched = [p | {"render_key": pdf_sha} for p in pages]
    meta = {
        "ok": True,
        "sha256": pdf_sha,
        "dpi": dpi,
        "page_count": len(enriched),
        "total_pages": total_pages,
        "truncated": total_pages > len(enriched),
        "pages": enriched,
        "backend": renderer.get("backend"),
    }
    _atomic_write_json(meta_path, meta)
    return meta


def render_pdf_pages(
    files_root: str | Path,
    pdf_relpath: str,
    *,
    dpi: int = DEFAULT_RENDER_DPI,
    max_pages: int = MAX_PDF_RENDER_PAGES,
    state_root: str | Path | None = None,
    prefer_compiled: bool = False,
) -> dict[str, Any]:
    """Render any ``.pdf`` inside ``files_root`` (or out-of-tree compiled) to cached PNGs."""
    if not isinstance(pdf_relpath, str):
        raise ValueError("Specify a valid relative PDF path")
    clean_pdf = normalize_relative_path(
        pdf_relpath.strip().replace("\\", "/"),
        allow_hidden=False,
        allow_root=False,
    ).as_posix()
    compiled_pdf = (
        get_compiled_pdf_path(files_root, clean_pdf, state_root=state_root)
        if state_root is not None
        else None
    )
    if prefer_compiled and compiled_pdf is not None:
        pdf_path = compiled_pdf
    else:
        candidate_path, clean_pdf = resolve_writing_path(
            files_root, clean_pdf, must_exist=False
        )
        if candidate_path.is_file():
            pdf_path = candidate_path
        elif compiled_pdf is not None:
            pdf_path = compiled_pdf
        else:
            raise FileNotFoundError(f"File not found: {clean_pdf}")
    if pdf_path.suffix.lower() != ".pdf":
        raise ValueError("Only .pdf files can be rendered")
    meta = _render_pdf_file_cached(
        files_root, pdf_path, dpi=dpi, max_pages=max_pages, state_root=state_root
    )
    return meta | {"pdf_relpath": clean_pdf}


def get_rendered_pdf_page(
    files_root: str | Path,
    pdf_relpath: str,
    page: int,
    *,
    dpi: int = DEFAULT_RENDER_DPI,
    state_root: str | Path | None = None,
    prefer_compiled: bool = False,
) -> Path:
    """Return the validated PNG file path for 1-indexed ``page`` of ``pdf_relpath``."""
    page_num = int(page)
    if page_num < 1 or page_num > MAX_PDF_RENDER_PAGES:
        raise ValueError(f"Page number out of range: {page}")
    meta = render_pdf_pages(
        files_root,
        pdf_relpath,
        dpi=dpi,
        state_root=state_root,
        prefer_compiled=prefer_compiled,
    )
    if not meta.get("ok"):
        raise RuntimeError(meta.get("error") or "Unable to render PDF")
    if page_num > meta["page_count"]:
        raise ValueError(f"Page {page_num} exceeds document page count ({meta['page_count']})")
    return get_render_artifact_path(files_root, meta["sha256"], page_num, state_root=state_root)


def get_render_artifact_path(
    files_root: str | Path,
    render_key: str,
    page: int,
    *,
    state_root: str | Path | None = None,
) -> Path:
    """Return a validated PNG inside ``<state_root>/renders/<render_key>/``."""
    key = (render_key or "").strip()
    if not _CACHE_KEY_RE.fullmatch(key) or ".." in key:
        raise ValueError("Invalid render cache key")
    page_num = int(page)
    if page_num < 1 or page_num > MAX_PDF_RENDER_PAGES:
        raise ValueError(f"Page number out of range: {page}")
    renders_dir = _state_root(files_root, state_root) / "renders"
    if renders_dir.is_symlink():
        raise ValueError("Rendered PDF page not found")
    rel = Path(key) / f"page_{page_num:03d}.png"
    assert_no_symlink_ancestors(renders_dir, rel, check_root=True)
    target = resolve_contained_path(
        renders_dir,
        rel,
        allow_root=False,
        allow_hidden=False,
        allow_symlinks=False,
    )
    if not target.is_file():
        raise ValueError("Rendered PDF page not found")
    return target


def _snapshots_root(files_root: str | Path, state_root: str | Path | None = None) -> Path:
    return _state_root(files_root, state_root) / "snapshots"


def list_snapshots(
    files_root: str | Path, *, state_root: str | Path | None = None
) -> list[dict[str, Any]]:
    """List saved named snapshots sorted newest first."""
    root = _snapshots_root(files_root, state_root)
    if not root.is_dir():
        return []
    entries: list[dict[str, Any]] = []
    for child in root.iterdir():
        manifest_path = child / "manifest.json"
        if not child.is_dir() or child.is_symlink() or not manifest_path.is_file():
            continue
        try:
            data = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        entries.append(
            {
                "name": data.get("name", child.name),
                "description": data.get("description", ""),
                "created_at": float(data.get("created_at") or 0.0),
                "file_count": len(data.get("files") or {}),
                "files": data.get("files") or {},
                "pdfs": data.get("pdfs") or {},
            }
        )
    entries.sort(key=lambda item: item["created_at"], reverse=True)
    return entries


def create_snapshot(
    files_root: str | Path,
    name: str,
    *,
    description: str = "",
    overwrite: bool = False,
    state_root: str | Path | None = None,
) -> dict[str, Any]:
    """Save an immutable snapshot of ``.tex``/``.bib`` sources (and compiled PDFs)."""
    from .linked_folders import iter_workspace_files

    clean_name = _validate_snapshot_name(name)
    root = Path(files_root)
    if root.is_symlink():
        raise ValueError("Workspace files root cannot be a symlink")
    if state_root is None:
        root.mkdir(parents=True, exist_ok=True)
    elif not root.is_dir():
        raise ValueError("Workspace folder does not exist")
    resolved_root = root.resolve()
    snap_dir = _snapshots_root(files_root, state_root) / clean_name
    if snap_dir.exists():
        if not overwrite:
            raise ValueError(f"Snapshot already exists: {clean_name}")
        shutil.rmtree(snap_dir)
    files_copy = snap_dir / "files"
    pdfs_copy = snap_dir / "pdfs"
    files_copy.mkdir(parents=True, exist_ok=True)
    files_manifest: dict[str, dict[str, Any]] = {}
    pdfs_manifest: dict[str, dict[str, Any]] = {}
    for item, rel in iter_workspace_files(resolved_root, limit=1000, ignore_build_artifacts=False):
        suffix = item.suffix.lower()
        rel_str = rel.as_posix()
        size = item.stat().st_size
        if suffix in SNAPSHOT_SOURCE_SUFFIXES and size <= MAX_SOURCE_BYTES:
            data = item.read_bytes()
            dest = files_copy / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(data)
            files_manifest[rel_str] = {"sha256": _sha256_bytes(data), "bytes": len(data)}
        elif suffix == ".pdf" and size <= MAX_SNAPSHOT_PDF_BYTES:
            data = item.read_bytes()
            dest = pdfs_copy / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(data)
            pdfs_manifest[rel_str] = {"sha256": _sha256_bytes(data), "bytes": len(data)}
    # Also snapshot any out-of-tree compiled PDFs stored in state_root/compiled.
    compiled_dir = _state_root(files_root, state_root) / "compiled"
    if compiled_dir.is_dir() and not compiled_dir.is_symlink():
        for pdf_item, rel in iter_workspace_files(
            compiled_dir, limit=200, ignore_build_artifacts=False
        ):
            if (
                pdf_item.suffix.lower() != ".pdf"
                or pdf_item.stat().st_size > MAX_SNAPSHOT_PDF_BYTES
            ):
                continue
            data = pdf_item.read_bytes()
            dest = pdfs_copy / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(data)
            pdfs_manifest[rel.as_posix()] = {"sha256": _sha256_bytes(data), "bytes": len(data)}
    manifest = {
        "schema_version": "0.1.0",
        "name": clean_name,
        "description": (description or "")[:300],
        "created_at": time.time(),
        "file_count": len(files_manifest),
        "files": files_manifest,
        "pdfs": pdfs_manifest,
    }
    _atomic_write_json(snap_dir / "manifest.json", manifest)
    return manifest


_WORD_TOKEN_RE = re.compile(r"\\[A-Za-z@]+|\s+|\w+|[^\s\w]")


def _word_diff_html(old_text: str, new_text: str) -> tuple[str, int, int]:
    """Produce XSS-safe word-level HTML diff with ``<ins>``/``<del>`` spans."""
    old_tokens = _WORD_TOKEN_RE.findall(old_text)
    new_tokens = _WORD_TOKEN_RE.findall(new_text)
    matcher = difflib.SequenceMatcher(None, old_tokens, new_tokens, autojunk=False)
    parts: list[str] = []
    added_words = removed_words = 0
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            parts.append(html.escape("".join(old_tokens[i1:i2])))
        elif tag == "delete":
            seg = "".join(old_tokens[i1:i2])
            removed_words += sum(1 for t in old_tokens[i1:i2] if t.strip())
            parts.append(f'<del class="writing-dif-del">{html.escape(seg)}</del>')
        elif tag == "insert":
            seg = "".join(new_tokens[j1:j2])
            added_words += sum(1 for t in new_tokens[j1:j2] if t.strip())
            parts.append(f'<ins class="writing-dif-add">{html.escape(seg)}</ins>')
        elif tag == "replace":
            old_seg = "".join(old_tokens[i1:i2])
            new_seg = "".join(new_tokens[j1:j2])
            removed_words += sum(1 for t in old_tokens[i1:i2] if t.strip())
            added_words += sum(1 for t in new_tokens[j1:j2] if t.strip())
            parts.append(f'<del class="writing-dif-del">{html.escape(old_seg)}</del>')
            parts.append(f'<ins class="writing-dif-add">{html.escape(new_seg)}</ins>')
    return "".join(parts), added_words, removed_words


def _compute_visual_pdf_diff(
    files_root: str | Path,
    old_pdf: Path,
    new_pdf: Path,
    *,
    dpi: int = 120,
    state_root: str | Path | None = None,
) -> dict[str, Any]:
    try:
        import numpy as np
        from PIL import Image
    except ImportError:
        return {"available": False, "reason": "Pillow/numpy unavailable for visual PDF diff"}
    old_meta = _render_pdf_file_cached(
        files_root, old_pdf, dpi=dpi, max_pages=30, state_root=state_root
    )
    new_meta = _render_pdf_file_cached(
        files_root, new_pdf, dpi=dpi, max_pages=30, state_root=state_root
    )
    if not old_meta.get("ok") or not new_meta.get("ok"):
        return {"available": False, "reason": "Could not render PDFs for visual diff"}
    render_key = f"vdiff-{old_meta['sha256'][:12]}-{new_meta['sha256'][:12]}"
    renders_root = _state_root(files_root, state_root) / "renders"
    out_dir = renders_root / render_key
    meta_path = out_dir / "meta.json"
    if meta_path.is_file():
        try:
            cached = json.loads(meta_path.read_text(encoding="utf-8"))
            if cached.get("render_key") == render_key:
                return cached
        except (OSError, ValueError):
            pass
    out_dir.mkdir(parents=True, exist_ok=True)
    n_pages = max(old_meta["page_count"], new_meta["page_count"])
    pages: list[dict[str, Any]] = []
    for idx in range(1, n_pages + 1):
        old_p = renders_root / old_meta["sha256"] / f"page_{idx:03d}.png"
        new_p = renders_root / new_meta["sha256"] / f"page_{idx:03d}.png"
        old_img = Image.open(old_p).convert("RGB") if old_p.is_file() else None
        new_img = Image.open(new_p).convert("RGB") if new_p.is_file() else None
        ref = new_img or old_img
        if ref is None:
            continue
        w = max(old_img.width if old_img else 0, new_img.width if new_img else 0)
        h = max(old_img.height if old_img else 0, new_img.height if new_img else 0)
        c_old = Image.new("RGB", (w, h), (255, 255, 255))
        c_new = Image.new("RGB", (w, h), (255, 255, 255))
        if old_img:
            c_old.paste(old_img, (0, 0))
            old_img.close()
        if new_img:
            c_new.paste(new_img, (0, 0))
            new_img.close()
        a_old = np.asarray(c_old, dtype=np.int16)
        a_new = np.asarray(c_new, dtype=np.int16)
        g_old = a_old.mean(axis=2)
        g_new = a_new.mean(axis=2)
        diff = np.abs(a_old - a_new).max(axis=2)
        changed_mask = diff > 20
        added_ink = changed_mask & (g_new + 12 < g_old)
        removed_ink = changed_mask & (g_old + 12 < g_new)
        other_diff = changed_mask & ~added_ink & ~removed_ink
        out = (255 - ((255 - a_new) * 0.45)).astype(np.uint8)
        out[removed_ink] = (220, 38, 38)
        out[added_ink] = (37, 99, 235)
        out[other_diff] = (180, 83, 9)
        dest = out_dir / f"page_{idx:03d}.png"
        Image.fromarray(out).save(dest, format="PNG")
        ratio = float(changed_mask.mean()) if changed_mask.size else 0.0
        pages.append(
            {
                "page": idx,
                "width": w,
                "height": h,
                "changed": ratio > 0.0002,
                "changed_ratio": round(ratio, 5),
                "render_key": render_key,
            }
        )
    payload = {
        "available": True,
        "render_key": render_key,
        "page_count": len(pages),
        "pages": pages,
    }
    _atomic_write_json(meta_path, payload)
    return payload


def _try_latexdiff_compile(
    files_root: str | Path,
    old_file: Path,
    new_file: Path,
    tex_relpath: str,
    tc: dict[str, Any],
    *,
    state_root: str | Path | None = None,
) -> dict[str, Any]:
    if not tc["can_latexdiff"]:
        return {
            "available": False,
            "used": False,
            "compiled": False,
            "reason": "latexdiff/perl not installed locally; using built-in word-level diff",
        }
    perl_bin = tc["diff_tools"]["perl"]["path"]
    ld_bin = tc["diff_tools"]["latexdiff"]["path"]
    diff_hash = _sha256_bytes(old_file.read_bytes() + b"\0" + new_file.read_bytes())[:16]
    diff_dir = _state_root(files_root, state_root) / "diffs" / diff_hash
    diff_dir.mkdir(parents=True, exist_ok=True)
    last_err = "error"
    for mode in ("UNDERLINE", "CFONT"):
        cmd = [
            perl_bin, ld_bin, "--math-markup=whole", "--encoding=utf8",
            f"--type={mode}", str(old_file), str(new_file),
        ]
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=30, check=False)
        if proc.returncode != 0 or not proc.stdout.strip():
            continue
        diff_tex = diff_dir / "diff.tex"
        _atomic_write_text(diff_tex, proc.stdout)
        chosen_name, chosen_bin = _choose_engine(proc.stdout, "auto", tc)
        if not chosen_name or not chosen_bin:
            return {"available": True, "used": True, "compiled": False, "mode": mode}
        rc, _, stderr = _run_tex_engine(
            chosen_name, chosen_bin, diff_tex, diff_dir, timeout_seconds=60, tc=tc
        )
        diff_pdf = diff_dir / "diff.pdf"
        if rc == 0 and diff_pdf.is_file():
            rendered = _render_pdf_file_cached(
                files_root, diff_pdf, dpi=DEFAULT_RENDER_DPI, state_root=state_root
            )
            return {
                "available": True,
                "used": True,
                "compiled": True,
                "mode": mode,
                "render_key": rendered.get("sha256"),
                "page_count": rendered.get("page_count", 0),
                "pages": rendered.get("pages", []),
            }
        last_err = stderr.strip()[-300:]
    return {
        "available": True,
        "used": True,
        "compiled": False,
        "reason": f"latexdiff output failed to compile ({tex_relpath}): {last_err}",
    }


def diff_against_snapshot(
    files_root: str | Path,
    tex_relpath: str,
    snapshot_name: str,
    *,
    compile_latexdiff: bool = True,
    include_visual_diff: bool = True,
    state_root: str | Path | None = None,
) -> dict[str, Any]:
    """Compare ``tex_relpath`` against a saved snapshot or ``git:HEAD``."""
    new_path, clean_rel = resolve_writing_path(files_root, tex_relpath, must_exist=True)
    snap_dir: Path | None = None
    if snapshot_name == "git:HEAD":
        from .linked_folders import read_git_head_file

        clean_snap = "git:HEAD"
        head_text, existed_in_snapshot = read_git_head_file(Path(files_root), clean_rel)
        old_text = (head_text or "").replace("\r\n", "\n")
    else:
        clean_snap = _validate_snapshot_name(snapshot_name)
        snap_dir = _snapshots_root(files_root, state_root) / clean_snap
        if not (snap_dir / "manifest.json").is_file():
            raise ValueError(f"Snapshot not found: {clean_snap}")
        old_path = (snap_dir / "files" / clean_rel).resolve()
        snap_files_root = (snap_dir / "files").resolve()
        if not old_path.is_relative_to(snap_files_root) or not old_path.is_file():
            old_text = ""
            existed_in_snapshot = False
        else:
            old_text = old_path.read_text(encoding="utf-8", errors="replace").replace("\r\n", "\n")
            existed_in_snapshot = True
    new_text = new_path.read_text(encoding="utf-8", errors="replace").replace("\r\n", "\n")
    diff_lines = list(
        difflib.unified_diff(
            old_text.splitlines(),
            new_text.splitlines(),
            fromfile=f"{clean_snap}/{clean_rel}",
            tofile=f"current/{clean_rel}",
            lineterm="",
        )
    )
    added_lines = sum(
        1 for line in diff_lines if line.startswith("+") and not line.startswith("+++")
    )
    removed_lines = sum(
        1 for line in diff_lines if line.startswith("-") and not line.startswith("---")
    )
    word_html, added_words, removed_words = _word_diff_html(old_text, new_text)
    tc = detect_writing_toolchain()
    latexdiff_info: dict[str, Any] = {
        "available": tc["can_latexdiff"],
        "used": False,
        "compiled": False,
    }
    if compile_latexdiff and existed_in_snapshot and new_path.suffix.lower() == ".tex":
        if tc["can_latexdiff"]:
            with tempfile.TemporaryDirectory(prefix="ld-norm-") as td:
                o_norm = Path(td) / "old.tex"
                n_norm = Path(td) / "new.tex"
                o_norm.write_text(old_text, encoding="utf-8")
                n_norm.write_text(new_text, encoding="utf-8")
                latexdiff_info = _try_latexdiff_compile(
                    files_root, o_norm, n_norm, clean_rel, tc, state_root=state_root
                )
        else:
            latexdiff_info["reason"] = "latexdiff/perl not installed locally; using word-level diff"
    visual_diff: dict[str, Any] = {"available": False, "reason": "Compiled PDFs not available"}
    if (
        include_visual_diff
        and snap_dir is not None
        and tc["can_render_pdf"]
        and new_path.suffix.lower() == ".tex"
    ):
        pdf_rel = Path(clean_rel).with_suffix(".pdf")
        old_pdf = (snap_dir / "pdfs" / pdf_rel).resolve()
        new_pdf = (
            get_compiled_pdf_path(files_root, pdf_rel.as_posix(), state_root=state_root)
            if state_root is not None
            else None
        ) or new_path.with_suffix(".pdf")
        if old_pdf.is_file() and new_pdf.is_file():
            visual_diff = _compute_visual_pdf_diff(
                files_root, old_pdf, new_pdf, state_root=state_root
            )
    return {
        "snapshot": clean_snap,
        "tex_relpath": clean_rel,
        "existed_in_snapshot": existed_in_snapshot,
        "changed": old_text != new_text,
        "unified_diff": "\n".join(diff_lines),
        "word_diff_html": word_html,
        "stats": {
            "added_lines": added_lines,
            "removed_lines": removed_lines,
            "added_words": added_words,
            "removed_words": removed_words,
        },
        "latexdiff": latexdiff_info,
        "visual_diff": visual_diff,
    }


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
        paragraphs = [p.strip() for p in re.split(r"\n\s*\n", raw_text) if p.strip()]
        if len(paragraphs) > 1:
            items = []
            for idx, para in enumerate(paragraphs, 1):
                first = para.splitlines()[0].strip()
                items.append(
                    {
                        "id": f"R1-{idx}",
                        "reviewer": "Reviewer 1",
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
    from .knowledge_extract import extract as extract_document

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
                cid = str(item.get("id") or "R1-1")
                quote = _latex_escape(str(item.get("quote") or ""))
                notes = _latex_escape(str(item.get("notes") or ""))
                response_body = notes or "TODO: Summarize the new evidence and manuscript changes."
                lines.extend(
                    [
                        f"% BEGIN_COMMENT {cid}",
                        f"\\textbf{{Comment {_latex_escape(cid)}:}} "
                        f"{{\\color{{refquote}}\\itshape {quote}}}",
                        "",
                        f"\\textbf{{\\color{{respaccent}}Response:}} {response_body}",
                        f"% END_COMMENT {cid}",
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
