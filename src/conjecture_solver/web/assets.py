"""Shared presentation assets for the local and hosted web interfaces."""

from __future__ import annotations

import json
import threading
from pathlib import Path

PACKAGED_ENGLISH = Path(__file__).with_name("static") / "language/en.json"
ENGLISH_CATALOG_SENTINEL = "/* ENGLISH_CATALOG */ {}"

_FileStatKey = tuple[int, int, int, int]
_RenderCacheKey = tuple[str, _FileStatKey | None, _FileStatKey, str, _FileStatKey | None]

_CACHE_LOCK = threading.Lock()
_MAX_CACHE_ENTRIES = 64
_PACKAGED_CACHE: dict[tuple[str, _FileStatKey | None], dict[str, str]] = {}
_RENDER_CACHE: dict[_RenderCacheKey, bytes] = {}


def _stat_key(path: Path) -> _FileStatKey:
    st = path.stat()
    return (st.st_mtime_ns, st.st_ctime_ns, st.st_size, st.st_ino)


def _optional_stat_key(path: Path) -> _FileStatKey | None:
    try:
        return _stat_key(path)
    except OSError:
        return None


def _read_catalog(path: Path) -> dict[str, str]:
    try:
        entries = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return {}
    if not isinstance(entries, dict):
        return {}
    return {
        key: text
        for key, text in entries.items()
        if isinstance(key, str) and isinstance(text, str) and text
    }


def _packaged_english(
    path: Path | None = None,
    stat_key: _FileStatKey | None = None,
) -> dict[str, str]:
    target = PACKAGED_ENGLISH if path is None else path
    sig = _optional_stat_key(target) if path is None and stat_key is None else stat_key
    cache_key = (str(target), sig)
    with _CACHE_LOCK:
        cached = _PACKAGED_CACHE.get(cache_key)
    if cached is not None:
        return cached
    catalog = _read_catalog(target)
    with _CACHE_LOCK:
        if len(_PACKAGED_CACHE) >= _MAX_CACHE_ENTRIES:
            _PACKAGED_CACHE.clear()
        _PACKAGED_CACHE[cache_key] = catalog
    return catalog


def render_i18n_messages(static_root: Path) -> bytes:
    """Serve one complete default catalog, including on a cold start with damaged assets."""
    root = Path(static_root)
    js_path = root / "i18n-messages.js"
    en_path = root / "language/en.json"
    js_sig = _stat_key(js_path)
    en_sig = _optional_stat_key(en_path)
    packaged_sig = _optional_stat_key(PACKAGED_ENGLISH)
    cache_key: _RenderCacheKey = (
        str(root),
        en_sig,
        js_sig,
        str(PACKAGED_ENGLISH),
        packaged_sig,
    )
    with _CACHE_LOCK:
        cached = _RENDER_CACHE.get(cache_key)
    if cached is not None:
        return cached

    source = js_path.read_text(encoding="utf-8")
    if ENGLISH_CATALOG_SENTINEL not in source:
        raise RuntimeError(f"Missing {ENGLISH_CATALOG_SENTINEL!r} sentinel in {js_path}")
    english = _packaged_english(PACKAGED_ENGLISH, packaged_sig) | _read_catalog(en_path)
    payload = json.dumps(english, separators=(",", ":")).replace("<", "\\u003c")
    rendered = source.replace(ENGLISH_CATALOG_SENTINEL, payload, 1).encode("utf-8")
    with _CACHE_LOCK:
        if len(_RENDER_CACHE) >= _MAX_CACHE_ENTRIES:
            _RENDER_CACHE.clear()
        _RENDER_CACHE[cache_key] = rendered
    return rendered
