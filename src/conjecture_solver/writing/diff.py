"""Word-level XSS-safe HTML diff, visual PDF diff, and cached latexdiff compilation."""

from __future__ import annotations

import difflib
import html
import json
import re
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from .compiler import _choose_engine, _run_tex_engine
from .paths import (
    _atomic_write_json,
    _atomic_write_text,
    _sha256_bytes,
    _snapshots_root,
    _state_root,
    _validate_snapshot_name,
    get_compiled_pdf_path,
    resolve_writing_path,
)
from .pdf_render import _render_pdf_file_cached
from .toolchain import detect_writing_toolchain
from .types import (
    DEFAULT_RENDER_DPI,
    MAX_WORD_DIFF_HUNK_TOKENS,
    MAX_WORD_DIFF_TOKENS,
    _facade_attr,
)

_WORD_TOKEN_RE = re.compile(r"\\[A-Za-z@]+|\s+|\w+|[^\s\w]")


def _diff_token_slice(old_tokens: list[str], new_tokens: list[str]) -> tuple[list[str], int, int]:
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
    return parts, added_words, removed_words


def _word_diff_html(old_text: str, new_text: str) -> tuple[str, int, int]:
    """Produce XSS-safe word-level HTML diff with bounded O(N^2) token work."""
    old_tokens = _WORD_TOKEN_RE.findall(old_text)
    new_tokens = _WORD_TOKEN_RE.findall(new_text)
    if len(old_tokens) + len(new_tokens) <= MAX_WORD_DIFF_TOKENS:
        parts, added, removed = _diff_token_slice(old_tokens, new_tokens)
        return "".join(parts), added, removed

    old_lines = old_text.splitlines(keepends=True)
    new_lines = new_text.splitlines(keepends=True)
    line_matcher = difflib.SequenceMatcher(None, old_lines, new_lines, autojunk=True)
    parts = []
    added_words = removed_words = 0
    for tag, i1, i2, j1, j2 in line_matcher.get_opcodes():
        if tag == "equal":
            parts.append(html.escape("".join(old_lines[i1:i2])))
        elif tag == "delete":
            seg = "".join(old_lines[i1:i2])
            removed_words += sum(1 for t in _WORD_TOKEN_RE.findall(seg) if t.strip())
            parts.append(f'<del class="writing-dif-del">{html.escape(seg)}</del>')
        elif tag == "insert":
            seg = "".join(new_lines[j1:j2])
            added_words += sum(1 for t in _WORD_TOKEN_RE.findall(seg) if t.strip())
            parts.append(f'<ins class="writing-dif-add">{html.escape(seg)}</ins>')
        elif tag == "replace":
            old_seg = "".join(old_lines[i1:i2])
            new_seg = "".join(new_lines[j1:j2])
            old_hunk = _WORD_TOKEN_RE.findall(old_seg)
            new_hunk = _WORD_TOKEN_RE.findall(new_seg)
            if len(old_hunk) + len(new_hunk) <= MAX_WORD_DIFF_HUNK_TOKENS:
                hunk_parts, h_add, h_rem = _diff_token_slice(old_hunk, new_hunk)
                parts.extend(hunk_parts)
                added_words += h_add
                removed_words += h_rem
            else:
                removed_words += sum(1 for t in old_hunk if t.strip())
                added_words += sum(1 for t in new_hunk if t.strip())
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
    render_cached = _facade_attr("_render_pdf_file_cached", _render_pdf_file_cached)
    old_meta = render_cached(
        files_root, old_pdf, dpi=dpi, max_pages=30, state_root=state_root
    )
    new_meta = render_cached(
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
    diff_pdf = diff_dir / "diff.pdf"
    meta_path = diff_dir / "meta.json"
    if diff_pdf.is_file() and meta_path.is_file():
        try:
            cached = json.loads(meta_path.read_text(encoding="utf-8"))
            if cached.get("diff_hash") == diff_hash and cached.get("compiled") is True:
                rendered = _render_pdf_file_cached(
                    files_root, diff_pdf, dpi=DEFAULT_RENDER_DPI, state_root=state_root
                )
                return {
                    "available": True,
                    "used": True,
                    "compiled": True,
                    "mode": cached.get("mode", "UNDERLINE"),
                    "render_key": rendered.get("sha256"),
                    "page_count": rendered.get("page_count", 0),
                    "pages": rendered.get("pages", []),
                }
        except (OSError, ValueError):
            pass
    diff_dir.mkdir(parents=True, exist_ok=True)
    last_err = "error"
    for mode in ("UNDERLINE", "CFONT"):
        cmd = [
            perl_bin,
            ld_bin,
            "--math-markup=whole",
            "--encoding=utf8",
            f"--type={mode}",
            str(old_file),
            str(new_file),
        ]
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=30, check=False)
        except subprocess.TimeoutExpired:
            last_err = "latexdiff timed out after 30s"
            continue
        if proc.returncode != 0 or not proc.stdout.strip():
            continue
        diff_tex = diff_dir / "diff.tex"
        _atomic_write_text(diff_tex, proc.stdout)
        chosen_name, chosen_bin = _choose_engine(proc.stdout, "auto", tc)
        if not chosen_name or not chosen_bin:
            return {"available": True, "used": True, "compiled": False, "mode": mode}
        try:
            rc, _, stderr = _run_tex_engine(
                chosen_name, chosen_bin, diff_tex, diff_dir, timeout_seconds=60, tc=tc
            )
        except subprocess.TimeoutExpired:
            last_err = "latexdiff compilation timed out after 60s"
            continue
        if rc == 0 and diff_pdf.is_file():
            rendered = _render_pdf_file_cached(
                files_root, diff_pdf, dpi=DEFAULT_RENDER_DPI, state_root=state_root
            )
            _atomic_write_json(
                meta_path,
                {"diff_hash": diff_hash, "mode": mode, "compiled": True},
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
        from ..linked_folders import read_git_head_file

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
    detect_tc = _facade_attr("detect_writing_toolchain", detect_writing_toolchain)
    tc = detect_tc()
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
