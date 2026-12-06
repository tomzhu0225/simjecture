"""Constants, regexes, and security primitives for the scientific writing engine."""

from __future__ import annotations

import re
import sys
from typing import TypeVar

_T = TypeVar("_T")


def _facade_attr(name: str, default: _T) -> _T:
    """Resolve *name* dynamically via ``conjecture_solver.writing_engine`` when loaded."""
    facade = sys.modules.get("conjecture_solver.writing_engine")
    if facade is not None:
        val = getattr(facade, name, None)
        if val is not None:
            return val
    return default

WRITING_STATE_DIR = ".simjecture_writing"
LEDGER_FILENAME = "revision_ledger.json"
MAX_SOURCE_BYTES = 2 * 1024 * 1024
MAX_SNAPSHOT_PDF_BYTES = 20 * 1024 * 1024
MAX_PDF_RENDER_PAGES = 60
DEFAULT_RENDER_DPI = 150
DEFAULT_COMPILE_TIMEOUT = 90
MAX_WORD_DIFF_TOKENS = 24_000
MAX_WORD_DIFF_HUNK_TOKENS = 4_000

WRITING_TEXT_SUFFIXES = frozenset(
    {".tex", ".bib", ".sty", ".cls", ".bst", ".md", ".txt", ".json", ".csv", ".tsv"}
)
SNAPSHOT_SOURCE_SUFFIXES = frozenset({".tex", ".bib", ".sty", ".cls", ".bst", ".md"})
FIGURE_SUFFIXES = frozenset({".png", ".jpg", ".jpeg", ".pdf", ".eps", ".svg", ".webp"})

_SNAPSHOT_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_CACHE_KEY_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{5,80}$")

TEX_NO_SHELL_ESCAPE_FLAG = "-no-shell-escape"
TECTONIC_UNTRUSTED_FLAG = "--untrusted"
GS_SAFER_FLAG = "-dSAFER"
TEX_SECURITY_ENV: dict[str, str] = {
    "openin_any": "p",
    "openout_any": "p",
    "shell_escape": "f",
}
