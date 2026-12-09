"""LaTeX log parsing, sandboxed TeX engine execution, and manuscript compilation."""

from __future__ import annotations

import os
import re
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any

from .paths import (
    _atomic_write_bytes,
    _sha256_bytes,
    _state_root,
    resolve_writing_path,
)
from .pdf_render import _render_pdf_file_cached
from .toolchain import detect_writing_toolchain
from .types import (
    DEFAULT_COMPILE_TIMEOUT,
    DEFAULT_RENDER_DPI,
    MAX_SOURCE_BYTES,
    TECTONIC_UNTRUSTED_FLAG,
    TEX_NO_SHELL_ESCAPE_FLAG,
    TEX_SECURITY_ENV,
    _facade_attr,
)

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
    unicode_pat = (
        r"\\usepackage(?:\[[^\]]*\])?\{[^}]*\b(?:xeCJK|fontspec|ctex|unicode-math)\b"
        r"|\\documentclass(?:\[[^\]]*\])?\{[^}]*\bctex(?:art|rep|book|beamer)\b"
    )
    has_cjk_chars = bool(re.search(r"[\u3400-\u9fff\uf900-\ufaff]", tex_source))
    explicit_pdftex_cjk = bool(
        re.search(r"\\usepackage(?:\[[^\]]*\])?\{[^}]*\bCJK(?:utf8)?\b", tex_source)
    )
    needs_unicode = bool(re.search(unicode_pat, tex_source)) or (
        has_cjk_chars and not explicit_pdftex_cjk
    )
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


def _needs_tex_rerun(log_txt: str, *, ran_bibtex: bool, pass_idx: int) -> bool:
    if pass_idx == 0 and ran_bibtex:
        return True
    return (
        "Rerun" in log_txt
        or "There were undefined" in log_txt
        or "undefined on input line" in log_txt
    )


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
    env.update(TEX_SECURITY_ENV)
    if engine_name == "tectonic":
        cmd = [engine_bin, TECTONIC_UNTRUSTED_FLAG, "--color", "never", "--keep-logs"]
        if os.environ.get("SIMJECTURE_TEX_OFFLINE") == "1":
            cmd.append("--only-cached")
        cmd.extend(["-o", str(build_dir), str(tex_path)])
        proc = subprocess.run(
            cmd,
            cwd=str(tex_path.parent),
            env=env,
            capture_output=True,
            text=True,
            timeout=timeout_seconds,
            check=False,
        )
        return proc.returncode, proc.stdout, proc.stderr
    base_cmd = [
        engine_bin,
        TEX_NO_SHELL_ESCAPE_FLAG,
        "-interaction=nonstopmode",
        "-halt-on-error",
        "-file-line-error",
        f"-output-directory={build_dir}",
        str(tex_path.name),
    ]
    out_all: list[str] = []
    err_all: list[str] = []
    proc = subprocess.run(
        base_cmd,
        cwd=str(tex_path.parent),
        env=env,
        capture_output=True,
        text=True,
        timeout=timeout_seconds,
        check=False,
    )
    out_all.append(proc.stdout)
    err_all.append(proc.stderr)
    if proc.returncode != 0:
        return proc.returncode, "\n".join(out_all), "\n".join(err_all)
    aux_path = build_dir / f"{tex_path.stem}.aux"
    bibtex_bin = tc["engines"]["bibtex"].get("path")
    ran_bibtex = False
    if aux_path.is_file() and bibtex_bin and "\\bibdata{" in aux_path.read_text(errors="replace"):
        bib_env = env | {"BIBINPUTS": f"{tex_path.parent}:{env.get('BIBINPUTS', '')}"}
        bib_proc = subprocess.run(
            [bibtex_bin, str(aux_path.name)],
            cwd=str(build_dir),
            env=bib_env,
            capture_output=True,
            text=True,
            timeout=min(30, timeout_seconds),
            check=False,
        )
        out_all.append(bib_proc.stdout)
        err_all.append(bib_proc.stderr)
        ran_bibtex = True
    for pass_idx in range(2):
        log_file = build_dir / f"{tex_path.stem}.log"
        log_txt = log_file.read_text(errors="replace") if log_file.is_file() else ""
        if not _needs_tex_rerun(log_txt, ran_bibtex=ran_bibtex, pass_idx=pass_idx):
            break
        proc = subprocess.run(
            base_cmd,
            cwd=str(tex_path.parent),
            env=env,
            capture_output=True,
            text=True,
            timeout=timeout_seconds,
            check=False,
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
    detect_tc = _facade_attr("detect_writing_toolchain", detect_writing_toolchain)
    run_engine = _facade_attr("_run_tex_engine", _run_tex_engine)
    render_cached = _facade_attr("_render_pdf_file_cached", _render_pdf_file_cached)
    tc = detect_tc()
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
            rc, stdout, stderr = run_engine(
                chosen_name,
                chosen_bin,
                tex_path,
                build_dir,
                timeout_seconds=timeout_seconds,
                tc=tc,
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
            log_path.read_text(encoding="utf-8", errors="replace") if log_path.is_file() else ""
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
        pdf_dest: Path | None = None
        clean_pdf = pdf_rel
        if build_in_place:
            try:
                pdf_dest, clean_pdf = resolve_writing_path(files_root, pdf_rel, must_exist=False)
                _atomic_write_bytes(pdf_dest, pdf_bytes)
                wrote_in_place = True
            except PermissionError:
                if state_root is None:
                    raise
        if not wrote_in_place or pdf_dest is None:
            compiled_root = (state / "compiled").resolve()
            pdf_dest = (compiled_root / pdf_rel).resolve()
            if not pdf_dest.is_relative_to(compiled_root):
                raise ValueError("Invalid compiled PDF destination")
            _atomic_write_bytes(pdf_dest, pdf_bytes)
            clean_pdf = pdf_rel
    rendered = (
        render_cached(files_root, pdf_dest, dpi=dpi, state_root=state_root)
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
