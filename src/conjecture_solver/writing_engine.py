"""Self-contained scientific writing, LaTeX compile, PDF render, snapshot, and diff engine.

Thin compatibility facade over ``conjecture_solver.writing.*``.
"""

from __future__ import annotations

import html

from .writing.compiler import _choose_engine, _run_tex_engine, compile_tex, parse_latex_log
from .writing.diff import (
    _compute_visual_pdf_diff,
    _try_latexdiff_compile,
    _word_diff_html,
    diff_against_snapshot,
)
from .writing.paths import (
    _atomic_write_bytes,
    _atomic_write_json,
    _atomic_write_text,
    _sha256_bytes,
    _sha256_file,
    _snapshots_root,
    _state_root,
    _validate_snapshot_name,
    get_compiled_pdf_path,
    resolve_writing_path,
)
from .writing.pdf_render import (
    _render_pdf_file_cached,
    _render_pdf_into_dir,
    get_render_artifact_path,
    get_rendered_pdf_page,
    render_pdf_pages,
)
from .writing.reviews import (
    _latex_escape,
    extract_review_file_comments,
    load_ledger,
    parse_review_comments,
    save_ledger,
    scaffold_response_letter,
)
from .writing.snapshots import create_snapshot, list_snapshots
from .writing.templates import (
    _generate_sample_figure,
    _template_contents,
    create_from_template,
    list_templates,
    seed_sample_paper,
)
from .writing.toolchain import (
    _TOOLCHAIN_TTL_SECONDS,
    _detect_cjk_fonts,
    _detect_pdf_renderer,
    _extra_bin_dirs,
    _find_binary,
    _has_revtex42,
    _probe_python_pdf_backend,
    _probe_version,
    detect_writing_toolchain,
)
from .writing.types import (
    DEFAULT_COMPILE_TIMEOUT,
    DEFAULT_RENDER_DPI,
    FIGURE_SUFFIXES,
    GS_SAFER_FLAG,
    LEDGER_FILENAME,
    MAX_PDF_RENDER_PAGES,
    MAX_SNAPSHOT_PDF_BYTES,
    MAX_SOURCE_BYTES,
    SNAPSHOT_SOURCE_SUFFIXES,
    TECTONIC_UNTRUSTED_FLAG,
    TEX_NO_SHELL_ESCAPE_FLAG,
    TEX_SECURITY_ENV,
    WRITING_STATE_DIR,
    WRITING_TEXT_SUFFIXES,
)

_SANDBOX_FLAGS: tuple[str, ...] = (
    TEX_NO_SHELL_ESCAPE_FLAG,
    TECTONIC_UNTRUSTED_FLAG,
    GS_SAFER_FLAG,
)
_SANDBOX_ENV_KEYS: tuple[str, ...] = ("openin_any", "openout_any", "shell_escape")
if (
    TEX_NO_SHELL_ESCAPE_FLAG != "-no-shell-escape"
    or TECTONIC_UNTRUSTED_FLAG != "--untrusted"
    or GS_SAFER_FLAG != "-dSAFER"
    or TEX_SECURITY_ENV.get("shell_escape") != "f"
):
    raise RuntimeError("Writing engine sandbox flags/env contract mismatch")


def _escape_diff_html(text: str) -> str:
    """Escape untrusted text for diff HTML fragments."""
    return html.escape(text)


__all__ = [
    "DEFAULT_COMPILE_TIMEOUT",
    "DEFAULT_RENDER_DPI",
    "FIGURE_SUFFIXES",
    "GS_SAFER_FLAG",
    "LEDGER_FILENAME",
    "MAX_PDF_RENDER_PAGES",
    "MAX_SNAPSHOT_PDF_BYTES",
    "MAX_SOURCE_BYTES",
    "SNAPSHOT_SOURCE_SUFFIXES",
    "TECTONIC_UNTRUSTED_FLAG",
    "TEX_NO_SHELL_ESCAPE_FLAG",
    "TEX_SECURITY_ENV",
    "WRITING_STATE_DIR",
    "WRITING_TEXT_SUFFIXES",
    "_SANDBOX_ENV_KEYS",
    "_SANDBOX_FLAGS",
    "_TOOLCHAIN_TTL_SECONDS",
    "_atomic_write_bytes",
    "_atomic_write_json",
    "_atomic_write_text",
    "_choose_engine",
    "_compute_visual_pdf_diff",
    "_detect_cjk_fonts",
    "_detect_pdf_renderer",
    "_escape_diff_html",
    "_extra_bin_dirs",
    "_find_binary",
    "_generate_sample_figure",
    "_has_revtex42",
    "_latex_escape",
    "_probe_python_pdf_backend",
    "_probe_version",
    "_render_pdf_file_cached",
    "_render_pdf_into_dir",
    "_run_tex_engine",
    "_sha256_bytes",
    "_sha256_file",
    "_snapshots_root",
    "_state_root",
    "_template_contents",
    "_try_latexdiff_compile",
    "_validate_snapshot_name",
    "_word_diff_html",
    "compile_tex",
    "create_from_template",
    "create_snapshot",
    "detect_writing_toolchain",
    "diff_against_snapshot",
    "extract_review_file_comments",
    "get_compiled_pdf_path",
    "get_render_artifact_path",
    "get_rendered_pdf_page",
    "list_snapshots",
    "list_templates",
    "load_ledger",
    "parse_latex_log",
    "parse_review_comments",
    "render_pdf_pages",
    "resolve_writing_path",
    "save_ledger",
    "scaffold_response_letter",
    "seed_sample_paper",
]
