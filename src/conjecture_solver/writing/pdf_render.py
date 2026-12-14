"""PDF-to-PNG rasterization, content-addressed render caching, and page retrieval."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from typing import Any

from ..path_safety import (
    assert_no_symlink_ancestors,
    normalize_relative_path,
    resolve_contained_path,
)
from .paths import (
    _atomic_write_json,
    _sha256_file,
    _state_root,
    get_compiled_pdf_path,
    resolve_writing_path,
)
from .toolchain import detect_writing_toolchain
from .types import (
    _CACHE_KEY_RE,
    DEFAULT_RENDER_DPI,
    GS_SAFER_FLAG,
    MAX_PDF_RENDER_PAGES,
    _facade_attr,
)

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
        import pypdfium2 as pdfium  # pyright: ignore[reportMissingImports]

        doc = pdfium.PdfDocument(str(pdf_path))
        try:
            total = len(doc)
            scale = dpi / 72.0
            pages: list[dict[str, Any]] = []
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
        finally:
            doc.close()
    if backend == "inproc-fitz":
        import fitz  # pyright: ignore[reportMissingImports]

        with fitz.open(pdf_path) as doc:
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
            renderer["path"],
            flag,
            "-c",
            script,
            str(pdf_path),
            str(out_dir),
            str(dpi),
            str(max_pages),
        ]
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=45, check=False)
        if proc.returncode != 0:
            raise RuntimeError(f"PDF render failed ({backend}): {proc.stderr.strip()[-400:]}")
        stdout_lines = [ln for ln in proc.stdout.strip().splitlines() if ln.strip()]
        if not stdout_lines:
            raise RuntimeError(f"PDF render failed ({backend}): empty renderer output")
        parsed = json.loads(stdout_lines[-1])
        return int(parsed["total_pages"]), list(parsed["pages"])
    for stale in out_dir.glob("raw-*.png"):
        stale.unlink(missing_ok=True)
    if backend == "pdftoppm":
        prefix = out_dir / "raw"
        ppm_cmd = [
            renderer["path"],
            "-png",
            "-r",
            str(dpi),
            "-f",
            "1",
            "-l",
            str(max_pages),
            str(pdf_path),
            str(prefix),
        ]
        proc = subprocess.run(ppm_cmd, capture_output=True, text=True, timeout=45, check=False)
        if proc.returncode != 0:
            raise RuntimeError(f"pdftoppm failed: {proc.stderr.strip()[-400:]}")
    elif backend == "gs":
        pattern = str(out_dir / "raw-%03d.png")
        proc = subprocess.run(
            [
                renderer["path"],
                GS_SAFER_FLAG,
                "-dBATCH",
                "-dNOPAUSE",
                "-sDEVICE=png16m",
                f"-r{dpi}",
                f"-dLastPage={max_pages}",
                f"-sOutputFile={pattern}",
                str(pdf_path),
            ],
            capture_output=True,
            text=True,
            timeout=45,
            check=False,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"Ghostscript failed: {proc.stderr.strip()[-400:]}")
    else:
        raise RuntimeError(f"Unsupported PDF renderer backend: {backend}")

    def _raw_page_key(path: Path) -> tuple[int, str]:
        suffix = path.stem.rsplit("-", 1)[-1]
        return (int(suffix), path.name) if suffix.isdigit() else (10**9, path.name)

    raw_pngs = sorted(out_dir.glob("raw-*.png"), key=_raw_page_key)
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
                and not (meta.get("truncated") and int(meta.get("page_count", 0)) < max_pages)
                and all(
                    (render_dir / f"page_{p['page']:03d}.png").is_file()
                    for p in meta.get("pages", [])
                )
            ):
                return meta
        except (OSError, ValueError, KeyError):
            pass
    detect_tc = _facade_attr("detect_writing_toolchain", detect_writing_toolchain)
    render_into_dir = _facade_attr("_render_pdf_into_dir", _render_pdf_into_dir)
    tc = detect_tc()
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
    total_pages, pages = render_into_dir(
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
    render_cached = _facade_attr("_render_pdf_file_cached", _render_pdf_file_cached)
    meta = render_cached(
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
