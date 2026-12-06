"""Local LaTeX, latexdiff, PDF rasterizer, and CJK font toolchain detection."""

from __future__ import annotations

import copy
import importlib.util
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from .types import _facade_attr

_TOOLCHAIN_CACHE: tuple[float, dict[str, Any]] | None = None
_TOOLCHAIN_TTL_SECONDS: float = 60.0


def _current_toolchain_ttl() -> float:
    facade = sys.modules.get("conjecture_solver.writing_engine")
    if facade is not None:
        raw = getattr(facade, "_TOOLCHAIN_TTL_SECONDS", None)
        if isinstance(raw, (int, float)):
            return float(raw)
    return _TOOLCHAIN_TTL_SECONDS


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


def _find_binary(*names: str, extra_dirs: list[Path] | None = None) -> str | None:
    extra = _extra_bin_dirs() if extra_dirs is None else extra_dirs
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


def _detect_cjk_fonts(*, extra_dirs: list[Path] | None = None) -> list[str]:
    fc_list = _find_binary("fc-list", extra_dirs=extra_dirs)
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


def _detect_pdf_renderer(*, extra_dirs: list[Path] | None = None) -> dict[str, Any]:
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
    pdftoppm = _find_binary("pdftoppm", extra_dirs=extra_dirs)
    if pdftoppm:
        return {
            "available": True,
            "backend": "pdftoppm",
            "path": pdftoppm,
            "flag": None,
            "detail": f"Poppler pdftoppm ({pdftoppm})",
        }
    gs = _find_binary("gs", "gswin64c", extra_dirs=extra_dirs)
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
    ttl = _current_toolchain_ttl()
    if not force_refresh and _TOOLCHAIN_CACHE and now - _TOOLCHAIN_CACHE[0] < ttl:
        return copy.deepcopy(_TOOLCHAIN_CACHE[1])
    extra_dirs = _facade_attr("_extra_bin_dirs", _extra_bin_dirs)()
    engine_names = ("tectonic", "pdflatex", "xelatex", "lualatex", "latexmk", "bibtex", "biber")
    engines: dict[str, dict[str, Any]] = {}
    for name in engine_names:
        path = _find_binary(name, extra_dirs=extra_dirs)
        engines[name] = {
            "available": bool(path),
            "path": path,
            "version": _probe_version(path) if path else None,
        }
    perl_path = _find_binary("perl", extra_dirs=extra_dirs)
    latexdiff_path = _find_binary("latexdiff-so", "latexdiff", extra_dirs=extra_dirs)
    latexpand_path = _find_binary("latexpand", extra_dirs=extra_dirs)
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
    pdf_renderer = _detect_pdf_renderer(extra_dirs=extra_dirs)
    cjk_fonts = _detect_cjk_fonts(extra_dirs=extra_dirs)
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
    return copy.deepcopy(payload)


def _has_revtex42() -> bool:
    tc = _facade_attr("detect_writing_toolchain", detect_writing_toolchain)()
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
