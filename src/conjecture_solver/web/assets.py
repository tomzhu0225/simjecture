"""Shared presentation assets for the local and hosted web interfaces."""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import threading
from collections.abc import Callable, Mapping
from datetime import UTC
from email.utils import formatdate, parsedate_to_datetime
from pathlib import Path

PACKAGED_ENGLISH = Path(__file__).with_name("static") / "language/en.json"
ENGLISH_CATALOG_SENTINEL = "/* ENGLISH_CATALOG */ {}"

CACHE_CONTROL_IMMUTABLE = "public, max-age=31536000, immutable"
CACHE_CONTROL_SHORT = "public, max-age=300, stale-while-revalidate=86400"
CACHE_CONTROL_NO_STORE = "no-store"

_ASSET_ATTR_RE = re.compile(
    r"""(?P<prefix>\b(?:src|href)\s*=\s*(?P<quote>["']))"""
    r"""(?P<url>/(?:assets|public-assets)/[^"'?#\s]+)"""
    r"""(?P<tail>(?:\?[^"'#\s]*)?(?:#[^"'\s]*)?)(?P=quote)"""
)

_FileStatKey = tuple[int, int, int, int]
_FileHashKey = tuple[str, int, int, int, int]
_RenderCacheKey = tuple[str, _FileStatKey | None, _FileStatKey, str, _FileStatKey | None]
_HtmlTemplateKey = tuple[str, _FileStatKey, str]
_HtmlRenderKey = tuple[str, _FileStatKey, str, str, str | None, tuple[str | None, ...]]

_CACHE_LOCK = threading.Lock()
_MAX_CACHE_ENTRIES = 64
_MAX_HASH_CACHE_ENTRIES = 512
_PACKAGED_CACHE: dict[tuple[str, _FileStatKey | None], dict[str, str]] = {}
_RENDER_CACHE: dict[_RenderCacheKey, tuple[bytes, str, float]] = {}
_FILE_DIGEST_CACHE: dict[_FileHashKey, str] = {}
_HTML_TEMPLATE_CACHE: dict[_HtmlTemplateKey, tuple[str, tuple[str, ...]]] = {}
_HTML_RENDER_CACHE: dict[_HtmlRenderKey, str] = {}


def _stat_key_from_stat(st: os.stat_result) -> _FileStatKey:
    return (st.st_mtime_ns, st.st_ctime_ns, st.st_size, st.st_ino)


def _stat_key(path: Path) -> _FileStatKey:
    return _stat_key_from_stat(path.stat())


def _optional_stat(path: Path) -> os.stat_result | None:
    try:
        return path.stat()
    except OSError:
        return None


def _optional_stat_key(path: Path) -> _FileStatKey | None:
    st = _optional_stat(path)
    return _stat_key_from_stat(st) if st is not None else None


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


def _render_i18n_entry(static_root: Path) -> tuple[bytes, str, float]:
    root = Path(static_root)
    js_path = root / "i18n-messages.js"
    en_path = root / "language/en.json"
    js_stat = js_path.stat()
    en_stat = _optional_stat(en_path)
    packaged_stat = _optional_stat(PACKAGED_ENGLISH)
    js_sig = _stat_key_from_stat(js_stat)
    en_sig = _stat_key_from_stat(en_stat) if en_stat is not None else None
    packaged_sig = _stat_key_from_stat(packaged_stat) if packaged_stat is not None else None
    cache_key: _RenderCacheKey = (
        str(root.resolve()),
        en_sig,
        js_sig,
        str(PACKAGED_ENGLISH.resolve()),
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
    digest = hashlib.sha256(rendered).hexdigest()
    last_modified = max(st.st_mtime for st in (js_stat, en_stat, packaged_stat) if st is not None)
    entry = (rendered, digest, last_modified)
    with _CACHE_LOCK:
        if len(_RENDER_CACHE) >= _MAX_CACHE_ENTRIES:
            _RENDER_CACHE.clear()
        _RENDER_CACHE[cache_key] = entry
    return entry


def render_i18n_messages_asset(static_root: Path) -> tuple[bytes, str, float]:
    """Return ``(rendered_bytes, sha256_hex, last_modified_ts)`` for ``i18n-messages.js``."""
    return _render_i18n_entry(static_root)


def render_i18n_messages(static_root: Path) -> bytes:
    """Serve one complete default catalog, including on a cold start with damaged assets."""
    return _render_i18n_entry(static_root)[0]


def resolve_safe_static_file(
    root: Path,
    rel_path: str | Path,
) -> tuple[Path, Path, os.stat_result] | None:
    """Resolve a non-symlink regular file strictly contained within ``root``."""
    try:
        rel_input = Path(rel_path)
        if rel_input.is_absolute() or ".." in rel_input.parts:
            return None
        current = root
        for part in rel_input.parts:
            current = current / part
            if current.is_symlink():
                return None
        root_resolved = root.resolve()
        resolved = current.resolve()
        rel_resolved = resolved.relative_to(root_resolved)
        st = current.stat()
    except (OSError, ValueError):
        return None
    if not stat.S_ISREG(st.st_mode):
        return None
    return current, rel_resolved, st


def file_content_digest(path: Path, *, stat_result: os.stat_result | None = None) -> str:
    """Return a process-cached SHA-256 hex digest keyed by resolved path and stat metadata."""
    resolved = path.resolve()
    st = path.stat() if stat_result is None else stat_result
    cache_key: _FileHashKey = (
        str(resolved),
        st.st_mtime_ns,
        st.st_size,
        st.st_ctime_ns,
        st.st_ino,
    )
    with _CACHE_LOCK:
        cached = _FILE_DIGEST_CACHE.get(cache_key)
    if cached is not None:
        return cached
    with resolved.open("rb") as fh:
        digest = hashlib.file_digest(fh, "sha256").hexdigest()
    with _CACHE_LOCK:
        if len(_FILE_DIGEST_CACHE) >= _MAX_HASH_CACHE_ENTRIES:
            _FILE_DIGEST_CACHE.clear()
        _FILE_DIGEST_CACHE[cache_key] = digest
    return digest


def asset_version_hash(path: Path, *, stat_result: os.stat_result | None = None) -> str:
    """Return the 8-character content version hash for ``?v=<hash8>`` URLs."""
    return file_content_digest(path, stat_result=stat_result)[:8]


def format_etag(digest: str, *, weak: bool = False) -> str:
    """Format a strong or weak HTTP ETag from a hex digest."""
    token = digest[:16]
    return f'W/"{token}"' if weak else f'"{token}"'


def format_last_modified(timestamp: float) -> str:
    """Format a POSIX timestamp as an IMF-fixdate ``Last-Modified`` header value."""
    return formatdate(timestamp, usegmt=True)


def etag_matches(if_none_match: str | None, etag: str) -> bool:
    """Weak ETag comparison for ``If-None-Match`` (including Cloudflare ``W/`` tags)."""
    if not if_none_match or not etag:
        return False
    target = etag.strip()
    if target.startswith("W/"):
        target = target[2:]
    if not target:
        return False
    for raw_part in if_none_match.split(","):
        candidate = raw_part.strip()
        if not candidate:
            continue
        if candidate == "*":
            return True
        if candidate.startswith("W/"):
            candidate = candidate[2:]
        if candidate == target:
            return True
    return False


def _header_value(headers: Mapping[str, str], name: str) -> str | None:
    direct = headers.get(name)
    if direct is not None:
        return direct
    target = name.lower()
    for key, value in headers.items():
        if key.lower() == target:
            return value
    return None


def _parse_http_date_seconds(value: str) -> int | None:
    try:
        parsed = parsedate_to_datetime(value)
    except (TypeError, ValueError, IndexError, OverflowError):
        return None
    if parsed is None:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return int(parsed.timestamp())


def is_not_modified(
    request_headers: Mapping[str, str],
    *,
    etag: str,
    last_modified: str | float | None = None,
) -> bool:
    """Evaluate ``If-None-Match`` and ``If-Modified-Since`` per RFC 9110."""
    if_none_match = _header_value(request_headers, "if-none-match")
    if if_none_match is not None and if_none_match.strip():
        return etag_matches(if_none_match, etag)
    if_modified_since = _header_value(request_headers, "if-modified-since")
    if not if_modified_since or last_modified is None:
        return False
    ims_seconds = _parse_http_date_seconds(if_modified_since)
    if ims_seconds is None:
        return False
    if isinstance(last_modified, str):
        resource_seconds = _parse_http_date_seconds(last_modified)
        if resource_seconds is None:
            return False
    else:
        resource_seconds = int(last_modified)
    return resource_seconds <= ims_seconds


def static_cache_control(
    *,
    version: str,
    query_version: str | None = None,
    immutable: bool = False,
) -> str:
    """Return the hosted ``Cache-Control`` policy for a static asset request."""
    if immutable or (query_version is not None and query_version == version):
        return CACHE_CONTROL_IMMUTABLE
    return CACHE_CONTROL_SHORT


def _resolve_asset_url_version(
    url: str,
    *,
    workspace_static: Path,
    public_static: Path | None,
) -> str | None:
    if url.startswith("/assets/"):
        rel = url[len("/assets/") :]
        if rel == "hosted.css":
            if public_static is None:
                return None
            resolved = resolve_safe_static_file(public_static, rel)
            if resolved is None:
                return None
            return asset_version_hash(resolved[0], stat_result=resolved[2])
        resolved = resolve_safe_static_file(workspace_static, rel)
        if resolved is None:
            return None
        if resolved[1].as_posix() == "i18n-messages.js":
            try:
                return render_i18n_messages_asset(workspace_static)[1][:8]
            except (OSError, RuntimeError):
                return None
        return asset_version_hash(resolved[0], stat_result=resolved[2])
    if url.startswith("/public-assets/") and public_static is not None:
        rel = url[len("/public-assets/") :]
        resolved = resolve_safe_static_file(public_static, rel)
        if resolved is None:
            return None
        return asset_version_hash(resolved[0], stat_result=resolved[2])
    return None


def _append_version_query(url: str, tail: str, version: str) -> str:
    query, sep, frag = tail.partition("#")
    fragment = f"#{frag}" if sep else ""
    if query:
        params = [part.split("=", 1)[0] for part in query[1:].split("&") if part]
        if "v" in params:
            return f"{url}{tail}"
        return f"{url}{query}&v={version}{fragment}"
    return f"{url}?v={version}{fragment}"


def _substitute_asset_versions(html: str, versions: Mapping[str, str | None]) -> str:
    def replace(match: re.Match[str]) -> str:
        url = match.group("url")
        version = versions.get(url)
        if not version:
            return match.group(0)
        versioned = _append_version_query(url, match.group("tail"), version)
        return f"{match.group('prefix')}{versioned}{match.group('quote')}"

    return _ASSET_ATTR_RE.sub(replace, html)


def version_hosted_html_urls(
    html: str,
    *,
    workspace_static: Path,
    public_static: Path | None = None,
) -> str:
    """Append ``?v=<hash8>`` to ``/assets/...`` and ``/public-assets/...`` URLs in hosted HTML."""
    urls = tuple(dict.fromkeys(m.group("url") for m in _ASSET_ATTR_RE.finditer(html)))
    if not urls:
        return html
    versions = {
        url: _resolve_asset_url_version(
            url, workspace_static=workspace_static, public_static=public_static
        )
        for url in urls
    }
    return _substitute_asset_versions(html, versions)


def render_hosted_html(
    template_path: Path,
    *,
    workspace_static: Path,
    public_static: Path | None = None,
    transform_key: str = "",
    transform: Callable[[str], str] | None = None,
) -> str:
    """Render and mtime-cache a hosted HTML shell with ``?v=<hash8>`` versioned asset URLs."""
    tpl_resolved = template_path.resolve()
    tpl_sig = _stat_key(template_path)
    tpl_cache_key: _HtmlTemplateKey = (str(tpl_resolved), tpl_sig, transform_key)
    with _CACHE_LOCK:
        tpl_cached = _HTML_TEMPLATE_CACHE.get(tpl_cache_key)
    if tpl_cached is None:
        raw_html = template_path.read_text(encoding="utf-8")
        transformed = transform(raw_html) if transform is not None else raw_html
        urls = tuple(dict.fromkeys(m.group("url") for m in _ASSET_ATTR_RE.finditer(transformed)))
        tpl_cached = (transformed, urls)
        with _CACHE_LOCK:
            if len(_HTML_TEMPLATE_CACHE) >= _MAX_CACHE_ENTRIES:
                _HTML_TEMPLATE_CACHE.clear()
            _HTML_TEMPLATE_CACHE[tpl_cache_key] = tpl_cached

    transformed, urls = tpl_cached
    if not urls:
        return transformed
    versions = {
        url: _resolve_asset_url_version(
            url, workspace_static=workspace_static, public_static=public_static
        )
        for url in urls
    }
    render_key: _HtmlRenderKey = (
        str(tpl_resolved),
        tpl_sig,
        transform_key,
        str(workspace_static.resolve()),
        None if public_static is None else str(public_static.resolve()),
        tuple(versions[url] for url in urls),
    )
    with _CACHE_LOCK:
        rendered = _HTML_RENDER_CACHE.get(render_key)
    if rendered is not None:
        return rendered
    rendered = _substitute_asset_versions(transformed, versions)
    with _CACHE_LOCK:
        if len(_HTML_RENDER_CACHE) >= _MAX_CACHE_ENTRIES:
            _HTML_RENDER_CACHE.clear()
        _HTML_RENDER_CACHE[render_key] = rendered
    return rendered
